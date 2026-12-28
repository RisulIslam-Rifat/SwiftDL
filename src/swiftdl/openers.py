"""Open files/folders in the OS file manager (cross-platform)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def open_path(path: Path | str) -> None:
    """Open a file with its default application, or a folder in the manager."""
    p = str(path)
    try:
        if sys.platform == "win32":
            os.startfile(p)  # noqa: S606 - deliberate OS integration
        elif sys.platform == "darwin":
            subprocess.Popen(["open", p])
        else:
            subprocess.Popen(["xdg-open", p])
    except OSError:
        pass


def reveal_path(path: Path | str) -> None:
    """Open the file manager with the file selected (where supported)."""
    p = Path(path)
    try:
        if sys.platform == "win32":
            if p.exists():
                subprocess.Popen(["explorer", "/select,", str(p)])
            else:
                open_path(p.parent if p.parent.exists() else p)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(p)])
        else:
            open_path(p.parent if p.parent.exists() else p)
    except OSError:
        pass
