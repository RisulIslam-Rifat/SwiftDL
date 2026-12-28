"""Locate bundled image resources (works in dev and inside a frozen EXE)."""

from __future__ import annotations

import sys
from pathlib import Path


def app_icon_path() -> Path | None:
    here = Path(__file__).resolve().parent
    candidates = [
        here / "data" / "app_icon.png",                       # packaged data
        here.parent.parent / "build" / "swiftdl_icon.png",     # source tree
    ]
    if getattr(sys, "frozen", False):
        candidates.insert(
            0, Path(getattr(sys, "_MEIPASS", "")) / "swiftdl" / "data" / "app_icon.png"
        )
    for c in candidates:
        try:
            if c.exists():
                return c
        except OSError:
            continue
    return None
