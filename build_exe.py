"""将 SnapTrans 打包为无需安装 Python 的绿色免安装 Windows 文件夹 (dist/SnapTrans)。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

from snap_trans.shortcut_helper import APP_ICO_PATH, ensure_app_ico  # noqa: E402

EXCLUDES = [
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtQuick",
    "PySide6.QtQml",
    "PySide6.QtMultimedia",
    "PySide6.QtSensors",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "playwright",
    "langchain_core",
    "langgraph",
    "langsmith",
    "faster_whisper",
    "sherpa_onnx",
    "av",
    "pytest",
    "ruff",
    "paramiko",
    "pymysql",
    "uvicorn",
    "fastapi",
    "starlette",
    "lxml",
    "openpyxl",
    "python_pptx",
    "xlsxwriter",
]


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    _app = QApplication.instance() or QApplication([])
    ico_path = ensure_app_ico(APP_ICO_PATH)

    dist_root = PROJECT_ROOT / "dist"
    build_root = PROJECT_ROOT / "build"
    if (dist_root / "SnapTrans").exists():
        print("dist/SnapTrans 已存在。请先保留原有程序与本地配置，再到干净目录中构建。")
        return 1

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onedir",
        "--windowed",
        "--name",
        "SnapTrans",
        "--icon",
        str(ico_path),
        "--collect-all",
        "rapidocr_onnxruntime",
        "--collect-binaries",
        "ctranslate2",
        "--collect-binaries",
        "onnxruntime",
        "--collect-binaries",
        "tokenizers",
        "--hidden-import",
        "win32com.shell.shell",
        "--hidden-import",
        "win32com.shell.shellcon",
        "--hidden-import",
        "win32timezone",
        "--distpath",
        str(dist_root),
        "--workpath",
        str(build_root),
        "--specpath",
        str(build_root),
    ]
    for mod in EXCLUDES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(PROJECT_ROOT / "main.py"))

    print("Running PyInstaller...")
    res = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    if res.returncode != 0:
        return res.returncode

    out_dir = dist_root / "SnapTrans"
    # 构建目录不携带开发者的模型、词典和任何运行时数据。
    for name in ("COPYRIGHT.md", "THIRD_PARTY_NOTICES.md", "README.md"):
        shutil.copy2(PROJECT_ROOT / name, out_dir / name)

    print(f"Build ready: {out_dir / 'SnapTrans.exe'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
