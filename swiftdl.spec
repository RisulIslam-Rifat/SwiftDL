# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for SwiftDL (single-file Windows EXE).

Build:  pyinstaller --noconfirm --clean swiftdl.spec
Output: dist/SwiftDL.exe
"""

from pathlib import Path

root = Path(SPECPATH)  # directory containing this spec

datas = [
    (str(root / "src" / "swiftdl" / "integration"), "swiftdl/integration"),
    (str(root / "src" / "swiftdl" / "data"), "swiftdl/data"),
]

a = Analysis(
    [str(root / "src" / "main.py")],
    pathex=[str(root / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=[],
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
    console=False,           # GUI app: no console window
    disable_windowed_traceback=False,
    icon=str(root / "build" / "swiftdl.ico"),
)
