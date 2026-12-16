"""SnapTrans 启动入口：DPI 策略对齐、单实例互斥锁与托盘事件循环。"""

from __future__ import annotations

import argparse
import ctypes
import os
import sys

# pythonw.exe 无控制台模式下 stdout/stderr 为 None，避免 tqdm/onnxruntime 写入崩溃
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from snap_trans.config import load_config
from snap_trans.hotkey import broadcast_show_main_window
from snap_trans.logger import get_logger, init_logging, shutdown_logging
from snap_trans.tray_app import TrayApp, ensure_models_interactive

_MUTEX_NAME = "Global\\SnapTrans_SingleInstance_Mutex"
_ERROR_ALREADY_EXISTS = 183


def _acquire_single_instance_mutex():
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    if not handle:
        return None
    if kernel32.GetLastError() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SnapTrans 离线截图翻译")
    parser.add_argument("--self-test", action="store_true", help="仅检查导入和 Qt 初始化，不联网、不读写配置")
    parser.add_argument("--minimized", action="store_true", help="启动后仅驻留系统托盘，不弹窗")
    args = parser.parse_args(argv)

    if args.self_test:
        app = QApplication.instance() or QApplication(sys.argv[:1])
        app.processEvents()
        return 0

    init_logging()
    log = get_logger("main")
    log.info(
        "SnapTrans 启动 (python=%s, frozen=%s, minimized=%s, self_test=%s)",
        sys.version.split()[0],
        getattr(sys, "frozen", False),
        args.minimized,
        args.self_test,
    )

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("SnapTrans")

    mutex_handle = _acquire_single_instance_mutex()
    if mutex_handle is None:
        log.info("检测到已有运行实例，退出当前进程 (minimized=%s)", args.minimized)
        if not args.minimized:
            broadcast_show_main_window()
        shutdown_logging()
        return 0

    try:
        if not ensure_models_interactive():
            log.warning("离线资源初始化未完成或被取消，程序退出")
            return 1

        cfg = load_config()
        controller = TrayApp(
            app,
            cfg,
            start_minimized=args.minimized,
        )

        rc = app.exec()
        log.info("事件循环退出 (exit_code=%s)", rc)
        return rc
    except Exception:  # noqa: BLE001
        log.exception("主流程发生未预期异常")
        return 1
    finally:
        if mutex_handle is not None:
            ctypes.windll.kernel32.CloseHandle(mutex_handle)
        shutdown_logging()


if __name__ == "__main__":
    raise SystemExit(main())
