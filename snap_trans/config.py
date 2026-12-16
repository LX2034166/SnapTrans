"""配置持久化与校验模块（含专业文体、智能路由、术语表与 API 参数）。"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from pathlib import Path
from typing import Literal, Optional

if getattr(sys, "frozen", False):
    PROJECT_ROOT = Path(sys.executable).resolve().parent
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = PROJECT_ROOT / "models"
DICTS_DIR = PROJECT_ROOT / "dicts"
CONFIG_PATH = PROJECT_ROOT / "config.json"

VALID_DISPLAY_MODES = ("card", "overlay")
VALID_ENGINES = ("offline", "deepseek")
VALID_OCR_LANGS = ("auto", "ja", "ko")
VALID_DEVICES = ("cpu", "cuda")
VALID_PROFILES = (
    "general_pro",
    "academic",
    "legal",
    "business",
    "literary",
    "casual_offline",
)
VALID_PROVIDERS = ("deepseek", "siliconflow", "custom")


@dataclass
class AppConfig:
    hotkey_capture: str = "Alt+Q"
    hotkey_recapture: str = "Alt+W"
    default_display_mode: Literal["card", "overlay"] = "card"
    default_engine: Literal["offline", "deepseek"] = "offline"
    ocr_lang: Literal["auto", "ja", "ko"] = "auto"
    compute_device: Literal["cpu", "cuda"] = "cpu"
    auto_copy: bool = False
    show_startup_tip: bool = True
    close_to_tray: bool = True
    show_floating_ball: bool = False
    floating_ball_pos: Optional[list[int]] = None
    notified_hide_tip: bool = False

    # 专业翻译扩展配置
    onboarding_done: bool = False
    user_profile: str = "general_pro"
    smart_routing: bool = False
    review_mode: bool = False
    api_provider: str = "deepseek"
    api_key: str = field(default="", repr=False)
    api_base_url: str = "https://api.deepseek.com"
    api_model: str = "deepseek-chat"
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_estimated_cny: float = 0.0

    def validate(self) -> "AppConfig":
        if not self.hotkey_capture or not isinstance(self.hotkey_capture, str):
            self.hotkey_capture = "Alt+Q"
        if not self.hotkey_recapture or not isinstance(self.hotkey_recapture, str):
            self.hotkey_recapture = "Alt+W"
        if self.default_display_mode not in VALID_DISPLAY_MODES:
            self.default_display_mode = "card"
        if self.default_engine not in VALID_ENGINES:
            self.default_engine = "offline"
            self.smart_routing = False
        if self.ocr_lang not in VALID_OCR_LANGS:
            self.ocr_lang = "auto"
        if self.compute_device not in VALID_DEVICES:
            self.compute_device = "cpu"
        if self.user_profile not in VALID_PROFILES:
            self.user_profile = "general_pro"
        if self.api_provider not in VALID_PROVIDERS:
            self.api_provider = "deepseek"
        if not isinstance(self.api_key, str):
            self.api_key = ""
        if not isinstance(self.api_base_url, str) or not self.api_base_url.strip():
            self.api_base_url = "https://api.deepseek.com"
            self.smart_routing = False
            self.default_engine = "offline"
        if not isinstance(self.api_model, str) or not self.api_model.strip():
            self.api_model = "deepseek-chat"
        self.auto_copy = bool(self.auto_copy)
        self.show_startup_tip = bool(self.show_startup_tip)
        self.close_to_tray = bool(self.close_to_tray)
        self.show_floating_ball = bool(self.show_floating_ball)
        self.notified_hide_tip = bool(self.notified_hide_tip)
        self.onboarding_done = bool(self.onboarding_done)
        self.smart_routing = self.smart_routing is True
        self.review_mode = bool(self.review_mode)
        self.total_prompt_tokens = max(0, int(self.total_prompt_tokens or 0))
        self.total_completion_tokens = max(0, int(self.total_completion_tokens or 0))
        self.total_estimated_cny = max(0.0, float(self.total_estimated_cny or 0.0))
        if (
            isinstance(self.floating_ball_pos, list)
            and len(self.floating_ball_pos) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) for v in self.floating_ball_pos)
        ):
            self.floating_ball_pos = [self.floating_ball_pos[0], self.floating_ball_pos[1]]
        else:
            self.floating_ball_pos = None
        return self


def valid_service_url(value: str) -> bool:
    """只接受 HTTPS 或回环地址，不允许把凭据放在 URL 中。"""
    try:
        url = urlsplit(value)
        if not url.hostname or url.username is not None or url.password is not None:
            return False
        if any(char in value for char in "?#\\") or any(c.isspace() for c in value):
            return False
        if url.port == 0:
            return False
        return url.scheme == "https" or (
            url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"}
        )
    except (TypeError, ValueError):
        return False


def _read_object(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        raise ValueError(f"无法读取 {path.name}，请检查文件格式和权限") from None
    if not isinstance(obj, dict):
        raise ValueError(f"{path.name} 应为 JSON 对象")
    return obj


def _write_object(path: Path, data: dict) -> None:
    # 同一文件系统内原子替换。写入期间凭据也只存在于名为 settings.json 的文件中。
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".snaptrans-", dir=path.parent) as folder:
        staged = Path(folder) / path.name
        staged.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(staged, path)


def migrate_legacy_key(path: Path = CONFIG_PATH) -> bool:
    """迁移前检查冲突，回读验证后仅去掉旧配置的凭据字段。可安全重复执行。"""
    prefs = _read_object(path)
    if "api_key" not in prefs:
        return False
    target = path.with_name("settings.json")
    if path == target:
        raise ValueError("偏好文件与凭据文件必须分开")
    legacy = prefs["api_key"]
    if not isinstance(legacy, str):
        raise ValueError("旧凭据格式错误，保留原文件")
    if legacy:
        private = _read_object(target)
        if private.get("api_key") not in (None, "", legacy):
            raise ValueError("两份配置的凭据不一致，保留原文件")
        if private.get("api_key") != legacy:
            _write_object(target, {**private, "api_key": legacy})
        if _read_object(target).get("api_key") != legacy:
            raise OSError("迁移验证失败，保留原文件")
    if _read_object(path) != prefs:
        raise OSError("迁移期间配置发生变化，请重试")
    del prefs["api_key"]
    _write_object(path, prefs)
    return True


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    migrate_legacy_key(path)
    prefs = _read_object(path)
    private = _read_object(path.with_name("settings.json"))
    filtered = {k: v for k, v in prefs.items() if k in AppConfig.__dataclass_fields__}
    filtered["api_key"] = private.get("api_key", "")
    cfg = AppConfig(**filtered).validate()
    if not path.exists():
        save_config(cfg, path)
    return cfg


def save_config(cfg: AppConfig, path: Path = CONFIG_PATH) -> None:
    if path.name.lower() == "settings.json":
        raise ValueError("偏好文件与凭据文件必须分开")
    cfg.validate()
    migrate_legacy_key(path)
    target = path.with_name("settings.json")
    prefs = _read_object(path)
    private = _read_object(target)
    values = asdict(cfg)
    key = values.pop("api_key")
    if not valid_service_url(cfg.api_base_url):
        raise ValueError("服务地址无效")
    if private.get("api_key", "") != key:
        _write_object(target, {**private, "api_key": key})
    _write_object(path, {**prefs, **values})
