"""Packages the PyInstaller output into a release archive (used by CI).

Environment:
    VER   release version, with or without a leading 'v' (e.g. "v1.0.0")
    PLAT  platform tag: win64 | linux-x64 | linux-arm64 | macos-x64 | macos-arm64
    PKG   archive format: zip | targz

Creates ``SwiftDL-<ver>-<plat>.<ext>`` in the current directory and removes
the staging folder afterwards (so CI's ``SwiftDL-*`` upload glob only matches
the archive).
"""

from __future__ import annotations

import os
import pathlib
import shutil
import stat
import sys


def main() -> int:
    ver = os.environ.get("VER", "0.0.0").lstrip("v")
    plat = os.environ.get("PLAT", "")
    pkg = os.environ.get("PKG", "zip")
    if not plat:
        print("PLAT environment variable is required", file=sys.stderr)
        return 1

    stage = pathlib.Path(f"SwiftDL-{ver}-{plat}")
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir()

    for name in ("README.md", "requirements.txt", "LICENSE"):
        shutil.copy(name, stage / name)
    shutil.copytree("extension", stage / "extension")

    binname = "SwiftDL.exe" if plat.startswith("win") else "SwiftDL"
    src = pathlib.Path("dist") / binname
    if not src.exists():
        print(f"ERROR: {src} not found - did the build run?", file=sys.stderr)
        return 1
    dst = stage / binname
    shutil.copy(src, dst)
    if not binname.endswith(".exe"):
        dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    fmt = "zip" if pkg == "zip" else "gztar"
    out = pathlib.Path(shutil.make_archive(str(stage), fmt, stage.parent, stage.name))
    shutil.rmtree(stage)  # leave only the archive for the upload step
    print(f"created {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
