# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for SwiftDL (single-file executable).

Cross-platform: builds on Windows, Linux and macOS.

Build:  pyinstaller --noconfirm --clean swiftdl.spec
Output: dist/SwiftDL.exe (Windows) or dist/SwiftDL (Linux/macOS)
"""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH)  # directory containing this spec

datas = [
    (str(root / "src" / "swiftdl" / "integration"), "swiftdl/integration"),
    (str(root / "src" / "swiftdl" / "data"), "swiftdl/data"),
]

# yt-dlp loads its extractors lazily by name, so PyInstaller cannot see them
# statically - pull the whole package in explicitly.
hiddenimports = collect_submodules("yt_dlp")

a = Analysis(
    [str(root / "src" / "main.py")],
    pathex=[str(root / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # keep the bundle lean: never pulled in by SwiftDL, but some hooks
        # can drag them in
        "tkinter",
        "matplotlib",
        "numpy",
        "torch",
        "IPython",
        "setuptools",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SwiftDL",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    # Windows: windowed (no console). POSIX: keep the console so stdout
    # (e.g. --selftest) works when run from a terminal.
    console=(sys.platform != "win32"),
    disable_windowed_traceback=False,
    # Windows-only resource; other platforms use their own icon handling
    icon=(str(root / "build" / "swiftdl.ico") if sys.platform == "win32" else None),
)
