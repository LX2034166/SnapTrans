"""Windows 全局热键注册与事件监听（Win32 RegisterHotKey + QAbstractNativeEventFilter）。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Callable, Dict, Optional, Tuple

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QTimer, Signal

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_KEY_MAP: Dict[str, int] = {
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): ord(str(d)) for d in range(0, 10)},
    **{f"F{i}": 0x70 + i - 1 for i in range(1, 13)},
    "SPACE": 0x20,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "ESC": 0x1B,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "`": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    "\\": 0xDC,
}

_user32 = ctypes.windll.user32
SHOW_MAIN_WINDOW_MSG = _user32.RegisterWindowMessageW("SnapTrans_ShowMainWindow")


def broadcast_show_main_window() -> None:
    """唤醒已在后台运行的 SnapTrans 实例打开主控面板。"""
    if SHOW_MAIN_WINDOW_MSG:
        _user32.PostMessageW(0xFFFF, SHOW_MAIN_WINDOW_MSG, 0, 0)


def parse_hotkey(spec: str) -> Optional[Tuple[int, int]]:
    """把 'Alt+Q' / 'Ctrl+Shift+X' 转成 (modifiers, vk)。"""
    if not spec or not isinstance(spec, str):
        return None
    parts = [p.strip().upper() for p in spec.split("+") if p.strip()]
    if not parts:
        return None

    mods = MOD_NOREPEAT
    vk: Optional[int] = None
    for token in parts:
        if token in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif token == "ALT":
            mods |= MOD_ALT
        elif token == "SHIFT":
            mods |= MOD_SHIFT
        elif token in ("WIN", "SUPER", "META"):
            mods |= MOD_WIN
        elif token in _KEY_MAP:
            vk = _KEY_MAP[token]
        else:
            return None

    if vk is None:
        return None
    return mods, vk


class _WinHotkeyFilter(QAbstractNativeEventFilter):
    def __init__(
        self,
        on_hotkey: Callable[[int], None],
        on_show_main: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__()
        self._on_hotkey = on_hotkey
        self._on_show_main = on_show_main

    def nativeEventFilter(self, eventType, message):  # noqa: N802
        if eventType == b"windows_generic_MSG":
            msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
            if msg.message == WM_HOTKEY:
                hk_id = int(msg.wParam)
                QTimer.singleShot(0, lambda hid=hk_id: self._on_hotkey(hid))
                return True, 0
            if SHOW_MAIN_WINDOW_MSG and msg.message == SHOW_MAIN_WINDOW_MSG:
                if self._on_show_main is not None:
                    QTimer.singleShot(0, self._on_show_main)
                return True, 0
        return False, 0


class GlobalHotkeyManager(QObject):
    """管理全局快捷键注册，并在冲突时返回可读错误。"""

    triggered = Signal(str)
    show_main_requested = Signal()

    def __init__(self, app, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._app = app
        self._next_id = 100
        self._id_to_name: Dict[int, str] = {}
        self._name_to_id: Dict[str, int] = {}
        self._filter = _WinHotkeyFilter(self._dispatch, self.show_main_requested.emit)
        self._app.installNativeEventFilter(self._filter)

    def _dispatch(self, hotkey_id: int) -> None:
        name = self._id_to_name.get(hotkey_id)
        if name:
            self.triggered.emit(name)

    def register(self, name: str, spec: str) -> Tuple[bool, str]:
        self.unregister(name)
        parsed = parse_hotkey(spec)
        if parsed is None:
            return False, f"无效的快捷键格式: {spec}"

        mods, vk = parsed
        hk_id = self._next_id
        self._next_id += 1
        ok = bool(_user32.RegisterHotKey(None, hk_id, mods, vk))
        if not ok:
            return False, f"快捷键 {spec} 可能已被其他程序占用"

        self._id_to_name[hk_id] = name
        self._name_to_id[name] = hk_id
        return True, ""

    def unregister(self, name: str) -> None:
        hk_id = self._name_to_id.pop(name, None)
        if hk_id is not None:
            self._id_to_name.pop(hk_id, None)
            _user32.UnregisterHotKey(None, hk_id)

    def unregister_all(self) -> None:
        for name in list(self._name_to_id.keys()):
            self.unregister(name)
        self._app.removeNativeEventFilter(self._filter)
