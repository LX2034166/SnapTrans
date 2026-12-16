"""统一日志、API 密钥脱敏与崩溃/Qt 警告落盘模块。"""

from __future__ import annotations

import atexit
import faulthandler
import logging
import os
import re
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional, TextIO

from PySide6.QtCore import QtMsgType, qInstallMessageHandler

from .config import PROJECT_ROOT

LOGS_DIR = PROJECT_ROOT / "logs"
LOG_FILE_NAME = "snap_trans.log"
FAULT_FILE_NAME = "native_fault.log"

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE)
_SK_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9._\-]{6,}\b")
_API_KEY_KV_RE = re.compile(
    r"((?:api[_-]?key|authorization)\s*[:=]\s*['\"]?(?:Bearer\s+)?)"
    r"(?!Bearer\b|sk-<REDACTED>|<REDACTED>)([^'\",\s}]+)",
    re.IGNORECASE,
)

_MAX_LOG_BYTES = 2 * 1024 * 1024
_BACKUP_COUNT = 3
_MAX_FAULT_BYTES = 1024 * 1024

_state_lock = threading.Lock()
_initialized = False
_log_dir: Optional[Path] = None
_file_handler: Optional[RotatingFileHandler] = None
_fault_file: Optional[TextIO] = None
_prev_sys_hook = None
_prev_thread_hook = None
_prev_qt_handler = None
_atexit_registered = False


def redact_secrets(text: str) -> str:
    """脱敏日志中的 API Key 与 Bearer 凭据，防止明文落盘。"""
    if not text:
        return ""
    masked = _BEARER_RE.sub(r"\1<REDACTED>", text)
    masked = _SK_KEY_RE.sub("sk-<REDACTED>", masked)
    masked = _API_KEY_KV_RE.sub(r"\1<REDACTED>", masked)
    return masked


class _RedactFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return redact_secrets(formatted)


def get_logger(name: str = "snap_trans") -> logging.Logger:
    if name == "snap_trans" or name.startswith("snap_trans."):
        return logging.getLogger(name)
    return logging.getLogger(f"snap_trans.{name}")


def _on_sys_exception(exc_type, exc_value, exc_tb) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        if _prev_sys_hook is not None:
            _prev_sys_hook(exc_type, exc_value, exc_tb)
        return
    get_logger("crash").critical(
        "主线程未捕获异常",
        exc_info=(exc_type, exc_value, exc_tb),
    )


def _on_thread_exception(args: threading.ExceptHookArgs) -> None:
    if issubclass(args.exc_type, KeyboardInterrupt):
        return
    thread_name = args.thread.name if args.thread is not None else "unknown"
    get_logger("crash").critical(
        "后台线程未捕获异常 (%s)",
        thread_name,
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


def _qt_message_handler(mode: QtMsgType, context, message: str) -> None:
    try:
        if mode == QtMsgType.QtDebugMsg:
            return
        level = {
            QtMsgType.QtInfoMsg: logging.INFO,
            QtMsgType.QtWarningMsg: logging.WARNING,
            QtMsgType.QtCriticalMsg: logging.ERROR,
            QtMsgType.QtFatalMsg: logging.CRITICAL,
        }.get(mode, logging.WARNING)
        if level < logging.WARNING:
            return
        cat = getattr(context, "category", "") or "qt"
        get_logger(f"qt.{cat}").log(level, "%s", message)
    except Exception:  # noqa: BLE001
        pass


def _open_fault_log(fault_path: Path) -> Optional[TextIO]:
    try:
        if fault_path.is_file() and fault_path.stat().st_size > _MAX_FAULT_BYTES:
            fault_path.write_text("", encoding="utf-8")
        return fault_path.open("a", encoding="utf-8")
    except OSError:
        return None


def init_logging(
    log_dir: Path = LOGS_DIR,
    level: int = logging.INFO,
    enable_fault_handler: bool = True,
    install_hooks: bool = True,
) -> Path:
    """初始化 SnapTrans 滚动文件日志、脱敏过滤器与全局异常/Qt 钩子。"""
    global _initialized, _log_dir, _file_handler, _fault_file
    global _prev_sys_hook, _prev_thread_hook, _prev_qt_handler, _atexit_registered

    with _state_lock:
        if _initialized and _log_dir == Path(log_dir):
            return Path(log_dir) / LOG_FILE_NAME

        if _initialized:
            _shutdown_locked()

        target_dir = Path(log_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        log_path = target_dir / LOG_FILE_NAME

        root_logger = logging.getLogger("snap_trans")
        root_logger.setLevel(level)
        root_logger.propagate = False

        handler = RotatingFileHandler(
            log_path,
            maxBytes=_MAX_LOG_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        handler.setLevel(level)
        handler.setFormatter(
            _RedactFormatter(
                fmt="%(asctime)s [%(levelname)s] [%(threadName)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        root_logger.addHandler(handler)
        _file_handler = handler
        _log_dir = target_dir

        if enable_fault_handler:
            fault_file = _open_fault_log(target_dir / FAULT_FILE_NAME)
            if fault_file is not None:
                _fault_file = fault_file
                try:
                    faulthandler.enable(file=fault_file, all_threads=True)
                except Exception:  # noqa: BLE001
                    pass

        if install_hooks:
            _prev_sys_hook = sys.excepthook
            sys.excepthook = _on_sys_exception
            _prev_thread_hook = threading.excepthook
            threading.excepthook = _on_thread_exception
            _prev_qt_handler = qInstallMessageHandler(_qt_message_handler)

        if not _atexit_registered:
            atexit.register(shutdown_logging)
            _atexit_registered = True

        _initialized = True
        return log_path


def _shutdown_locked() -> None:
    global _initialized, _log_dir, _file_handler, _fault_file
    global _prev_sys_hook, _prev_thread_hook, _prev_qt_handler

    if _prev_qt_handler is not None or _initialized:
        try:
            qInstallMessageHandler(_prev_qt_handler)
        except Exception:  # noqa: BLE001
            pass
        _prev_qt_handler = None

    if _prev_sys_hook is not None:
        sys.excepthook = _prev_sys_hook
        _prev_sys_hook = None

    if _prev_thread_hook is not None:
        threading.excepthook = _prev_thread_hook
        _prev_thread_hook = None

    if _fault_file is not None:
        try:
            if faulthandler.is_enabled():
                faulthandler.disable()
        except Exception:  # noqa: BLE001
            pass
        try:
            _fault_file.flush()
            _fault_file.close()
        except OSError:
            pass
        _fault_file = None

    root_logger = logging.getLogger("snap_trans")
    if _file_handler is not None:
        root_logger.removeHandler(_file_handler)
        try:
            _file_handler.flush()
            _file_handler.close()
        except OSError:
            pass
        _file_handler = None

    _log_dir = None
    _initialized = False


def shutdown_logging() -> None:
    with _state_lock:
        _shutdown_locked()


def current_log_path() -> Optional[Path]:
    with _state_lock:
        if _log_dir is None:
            return None
        return _log_dir / LOG_FILE_NAME
