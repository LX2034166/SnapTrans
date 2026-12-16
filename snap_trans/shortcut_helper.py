"""图标生成、桌面快捷方式与开机自启动管理工具。"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap

from .config import PROJECT_ROOT

ASSETS_DIR = PROJECT_ROOT / "assets"
APP_ICO_PATH = ASSETS_DIR / "snap_trans.ico"
DESKTOP_SHORTCUT_NAME = "SnapTrans 截图翻译.lnk"
STARTUP_SHORTCUT_NAME = "SnapTrans.lnk"


def render_brand_pixmap(size: int = 64) -> QPixmap:
    """绘制星夜蓝紫四角星品牌图标。"""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    s = size / 64.0
    p.setPen(QPen(QColor("#8B7CF8"), max(1.5, 3.0 * s)))
    p.setBrush(QColor("#1A1830"))
    p.drawRoundedRect(4 * s, 4 * s, 56 * s, 56 * s, 15 * s, 15 * s)

    p.setPen(
        QPen(
            QColor("#B7ACFF"),
            max(1.5, 3.2 * s),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
        )
    )
    for x, y, dx, dy in (
        (14, 14, 10, 10),
        (50, 14, -10, 10),
        (14, 50, 10, -10),
        (50, 50, -10, -10),
    ):
        p.drawLine(int(x * s), int(y * s), int((x + dx) * s), int(y * s))
        p.drawLine(int(x * s), int(y * s), int(x * s), int((y + dy) * s))

    star = QPainterPath()
    cx, cy, r_out, r_in = 32.0 * s, 32.0 * s, 12.0 * s, 4.0 * s
    star.moveTo(cx, cy - r_out)
    star.quadTo(cx + r_in * 0.4, cy - r_in * 0.4, cx + r_out, cy)
    star.quadTo(cx + r_in * 0.4, cy + r_in * 0.4, cx, cy + r_out)
    star.quadTo(cx - r_in * 0.4, cy + r_in * 0.4, cx - r_out, cy)
    star.quadTo(cx - r_in * 0.4, cy - r_in * 0.4, cx, cy - r_out)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#E3DCFF"))
    p.drawPath(star)
    p.end()
    return pix


def create_app_icon() -> QIcon:
    icon = QIcon()
    for sz in (16, 32, 48, 64):
        icon.addPixmap(render_brand_pixmap(sz))
    return icon


def ensure_app_ico(ico_path: Path = APP_ICO_PATH) -> Path:
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    pix = render_brand_pixmap(128)
    qimg = pix.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = qimg.width(), qimg.height()
    stride = qimg.bytesPerLine()
    raw = bytes(qimg.constBits())
    img = Image.frombytes("RGBA", (w, h), raw, "raw", "RGBA", stride, 1)
    img.save(
        str(ico_path),
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128)],
    )
    return ico_path


def _resolve_pythonw() -> str:
    exe = Path(sys.executable)
    pythonw = exe.parent / "pythonw.exe"
    return str(pythonw) if pythonw.is_file() else str(exe)


def _resolve_launch_command(extra_args: str = "") -> tuple[str, str]:
    """区分源码运行与 PyInstaller 独立 exe 运行的快捷方式目标。"""
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve()), extra_args.strip()
    main_py = PROJECT_ROOT / "main.py"
    args = f'"{main_py}" {extra_args}'.strip()
    return _resolve_pythonw(), args


def get_desktop_dir() -> Path:
    try:
        from win32com.shell import shell, shellcon

        p = shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0)
        if p:
            return Path(p)
    except Exception:  # noqa: BLE001
        pass
    try:
        import win32com.client

        p = win32com.client.Dispatch("WScript.Shell").SpecialFolders("Desktop")
        if p:
            return Path(p)
    except Exception:  # noqa: BLE001
        pass
    return Path.home() / "Desktop"


def get_startup_dir() -> Path:
    try:
        from win32com.shell import shell, shellcon

        p = shell.SHGetFolderPath(0, shellcon.CSIDL_STARTUP, None, 0)
        if p:
            return Path(p)
    except Exception:  # noqa: BLE001
        pass
    try:
        import win32com.client

        p = win32com.client.Dispatch("WScript.Shell").SpecialFolders("Startup")
        if p:
            return Path(p)
    except Exception:  # noqa: BLE001
        pass
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def create_shortcut(
    lnk_path: Path,
    target_exe: str,
    arguments: str,
    work_dir: Path,
    icon_path: Path,
    description: str,
) -> Path:
    import pythoncom
    from win32com.shell import shell

    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    # 使用 Unicode 接口，避免系统代码页无法表示中文文件名或安装路径。
    link = pythoncom.CoCreateInstance(
        shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLinkW
    )
    link.SetPath(str(target_exe))
    link.SetArguments(arguments)
    link.SetWorkingDirectory(str(work_dir))
    if icon_path.is_file():
        link.SetIconLocation(str(icon_path), 0)
    link.SetDescription(description)
    link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(lnk_path.absolute()), True)
    return lnk_path


def create_desktop_shortcut(
    desktop_dir: Optional[Path] = None,
    ico_path: Path = APP_ICO_PATH,
) -> Path:
    target_dir = desktop_dir or get_desktop_dir()
    icon = ensure_app_ico(ico_path)
    target_exe, arguments = _resolve_launch_command("")
    return create_shortcut(
        lnk_path=target_dir / DESKTOP_SHORTCUT_NAME,
        target_exe=target_exe,
        arguments=arguments,
        work_dir=PROJECT_ROOT,
        icon_path=icon,
        description="SnapTrans 离线一键截图翻译",
    )


def is_autostart_enabled(startup_dir: Optional[Path] = None) -> bool:
    target_dir = startup_dir or get_startup_dir()
    return (target_dir / STARTUP_SHORTCUT_NAME).is_file()


def set_autostart_enabled(
    enabled: bool,
    startup_dir: Optional[Path] = None,
    ico_path: Path = APP_ICO_PATH,
) -> Path:
    target_dir = startup_dir or get_startup_dir()
    lnk_path = target_dir / STARTUP_SHORTCUT_NAME
    if enabled:
        icon = ensure_app_ico(ico_path)
        target_exe, arguments = _resolve_launch_command("--minimized")
        return create_shortcut(
            lnk_path=lnk_path,
            target_exe=target_exe,
            arguments=arguments,
            work_dir=PROJECT_ROOT,
            icon_path=icon,
            description="SnapTrans 离线截图翻译 (开机后台常驻)",
        )
    if lnk_path.is_file():
        lnk_path.unlink()
    return lnk_path
