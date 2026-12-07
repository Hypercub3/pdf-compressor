"""PyInstaller build script for packaging PDF Compressor as a lean standalone Windows `.exe`."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENTRY = ROOT / "src" / "pdf_compressor" / "__main__.py"
ASSETS_DIR = ROOT / "src" / "pdf_compressor" / "assets"
ICON_FILE = ASSETS_DIR / "app_icon.ico"

# Exclude heavy third-party packages and unused PySide6 modules (GUI only uses QtCore/QtGui/QtWidgets)
EXCLUDED_MODULES = [
    # Heavy scientific / test / unused stdlib modules
    "cv2",
    "scipy",
    "matplotlib",
    "pandas",
    "IPython",
    "tkinter",
    "pytest",
    "pydoc",
    "doctest",
    # Unused PySide6 modules (dramatically shrinks bundle & speeds up hook analysis)
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender",
    "PySide6.QtBluetooth",
    "PySide6.QtCharts",
    "PySide6.QtConcurrent",
    "PySide6.QtDataVisualization",
    "PySide6.QtDBus",
    "PySide6.QtDesigner",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "PySide6.QtHelp",
    "PySide6.QtHttpServer",
    "PySide6.QtLocation",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtNetwork",
    "PySide6.QtNetworkAuth",
    "PySide6.QtNfc",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtPrintSupport",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuickWidgets",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSensors",
    "PySide6.QtSerialBus",
    "PySide6.QtSerialPort",
    "PySide6.QtSpatialAudio",
    "PySide6.QtSql",
    "PySide6.QtStateMachine",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtTest",
    "PySide6.QtTextToSpeech",
    "PySide6.QtUiTools",
    "PySide6.QtWebChannel",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebSockets",
    "PySide6.QtXml",
]


def build(onefile: bool = False) -> int:
    """Build Windows executable using PyInstaller in local Temp, then sync cleanly into `dist/`."""
    # Stage BOTH workpath and distpath in local Temp so cloud-sync tools (Dropbox/OneDrive)
    # cannot trigger WinError 32 directory-lock failures during PyInstaller's COLLECT step.
    temp_root = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "Temp"
    local_work = temp_root / "PDFCompressor_pyi_build"
    local_dist = temp_root / "PDFCompressor_pyi_dist"
    shutil.rmtree(local_dist, ignore_errors=True)
    local_work.mkdir(parents=True, exist_ok=True)
    local_dist.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name",
        "PDFCompressor",
        "--paths",
        str(ROOT / "src"),
        "--workpath",
        str(local_work),
        "--distpath",
        str(local_dist),
        "--collect-binaries",
        "pymupdf",
        "--collect-submodules",
        "pymupdf",
        "--collect-binaries",
        "pikepdf",
        "--collect-submodules",
        "pikepdf",
        "--hidden-import",
        "pymupdf._extra",
        "--hidden-import",
        "pymupdf._mupdf",
        "--hidden-import",
        "pymupdf.mupdf",
        "--hidden-import",
        "pikepdf._core",
        "--hidden-import",
        "PIL._imaging",
        "--hidden-import",
        "PIL.Jpeg2KImagePlugin",
        "--hidden-import",
        "PIL.TiffImagePlugin",
    ]
    for mod in EXCLUDED_MODULES:
        cmd.extend(["--exclude-module", mod])

    if ICON_FILE.is_file():
        cmd.extend(["--icon", str(ICON_FILE)])
    if ASSETS_DIR.is_dir():
        cmd.extend(["--add-data", f"{ASSETS_DIR}{os.pathsep}pdf_compressor/assets"])

    cmd.append("--onefile" if onefile else "--onedir")
    cmd.append(str(ENTRY))

    print("Building PDFCompressor (.exe)...")
    print(f"Staging workdir: {local_work}")
    print(f"Staging distdir: {local_dist}")
    rc = subprocess.call(cmd, cwd=str(ROOT))
    if rc != 0:
        return rc

    final_dist = ROOT / "dist"
    final_dist.mkdir(parents=True, exist_ok=True)
    if onefile:
        src_exe = local_dist / "PDFCompressor.exe"
        dst_exe = final_dist / "PDFCompressor.exe"
        shutil.copy2(src_exe, dst_exe)
        print(f"Built standalone executable: {dst_exe}")
    else:
        src_dir = local_dist / "PDFCompressor"
        dst_dir = final_dist / "PDFCompressor"
        # Overlay into dist\PDFCompressor without tripping over Dropbox/Explorer locks on the parent dir
        shutil.copytree(src_dir, dst_dir, dirs_exist_ok=True)
        print(f"Built standalone app folder: {dst_dir / 'PDFCompressor.exe'}")
    return 0


if __name__ == "__main__":
    use_onefile = "--onefile" in sys.argv
    raise SystemExit(build(onefile=use_onefile))
