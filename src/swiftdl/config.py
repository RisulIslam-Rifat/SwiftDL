"""Application configuration and paths."""

from __future__ import annotations

import json
import secrets
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

from platformdirs import user_data_dir

APP_NAME = "SwiftDL"
APP_VERSION = "1.0.0"

# Native messaging host name (must match browser manifests).
NATIVE_HOST_NAME = "com.swiftdl.host"
# Firefox extension id (must match browser_specific_settings.gecko.id).
FIREFOX_EXTENSION_ID = "swiftdl@swiftdl.local"

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def data_dir() -> Path:
    """Per-user data/config directory (no admin rights required)."""
    p = Path(user_data_dir(APP_NAME, appauthor=False))
    p.mkdir(parents=True, exist_ok=True)
    return p


def default_download_dir() -> Path:
    d = Path.home() / "Downloads"
    if not d.exists():
        d = Path.home()
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class Settings:
    download_dir: str = ""
    max_jobs: int = 3                # concurrent downloads
    connections: int = 8             # connections per download (1..16)
    speed_limit_kbps: int = 0        # 0 = unlimited
    api_port: int = 51337
    api_token: str = ""
    minimize_to_tray: bool = True
    user_agent: str = DEFAULT_UA
    auto_start_queued: bool = True

    def __post_init__(self):
        if not self.download_dir:
            self.download_dir = str(default_download_dir())
        if not self.api_token:
            self.api_token = secrets.token_hex(16)
        self.connections = max(1, min(16, int(self.connections)))
        self.max_jobs = max(1, min(20, int(self.max_jobs)))


class Config:
    """Loads/saves settings.json next to the database."""

    def __init__(self, settings: Settings, path: Path):
        self.settings = settings
        self.path = path

    @property
    def s(self) -> Settings:
        return self.settings

    @property
    def db_path(self) -> Path:
        return data_dir() / "downloads.db"

    @property
    def log_path(self) -> Path:
        return data_dir() / "swiftdl.log"

    @property
    def extension_dir(self) -> Path:
        return data_dir() / "extension"

    @classmethod
    def load(cls) -> "Config":
        path = data_dir() / "settings.json"
        settings = Settings()
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                known = {f: raw[f] for f in settings.__dataclass_fields__ if f in raw}
                settings = Settings(**known)
            except Exception:
                # Corrupt config: keep defaults (do not lose the API token silently,
                # but never crash the app because of it).
                settings = Settings()
        cfg = cls(settings, path)
        cfg.save()
        return cfg

    def save(self) -> None:
        try:
            self.path.write_text(
                json.dumps(asdict(self.settings), indent=2), encoding="utf-8"
            )
        except OSError:
            pass


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def executable_path() -> Path:
    """Path of the running program (EXE when frozen, launcher script otherwise)."""
    if is_frozen():
        return Path(sys.executable)
    return Path(__file__).resolve().parent.parent / "main.py"
