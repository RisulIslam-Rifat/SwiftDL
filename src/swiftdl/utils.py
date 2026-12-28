"""Small shared helpers: filename handling, formatting, HTTP parsing."""

from __future__ import annotations

import os
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

class DownloadError(Exception):
    """A user-facing download failure (bad URL, HTTP error, etc.)."""


_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"COM{i}" for i in range(1, 10)
} | {f"LPT{i}" for i in range(1, 10)}


def sanitize_filename(name: str, max_len: int = 180) -> str:
    """Make a string safe to use as a file name on Windows/POSIX."""
    name = unicodedata.normalize("NFC", name or "").strip()
    name = _INVALID.sub("_", name)
    name = name.rstrip(". ")          # Windows dislikes trailing dots/spaces
    name = re.sub(r"\s+", " ", name)
    if not name:
        return "download"
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.upper() in _RESERVED:
        stem = "_" + stem
    if len(stem) > max_len:
        stem = stem[:max_len]
    result = f"{stem}.{ext}" if ext else stem
    return result or "download"


def filename_from_url(url: str) -> str:
    try:
        path = unquote(urlsplit(url).path)
        name = os.path.basename(path)
    except Exception:
        name = ""
    return sanitize_filename(name) if name else "download"


def unique_path(path: Path) -> Path:
    """Return `path`, or `name (1).ext`, `name (2).ext`... if it is taken.

    Considers both the final file and an in-progress .part sibling so two
    queued downloads never fight over the same file.
    """
    if not path.exists() and not part_path(path).exists():
        return path
    for i in range(1, 10000):
        cand = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not cand.exists() and not part_path(cand).exists():
            return cand
    return path.with_name(f"{path.stem} ({int(time.time())}){path.suffix}")


def part_path(final: Path | str) -> Path:
    """Temporary file used while a download is in progress."""
    return Path(str(final) + ".part")


def fmt_size(n: int | float) -> str:
    if n is None or n < 0:
        return "Unknown"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(n)} B"
            return f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


def fmt_speed(bps: float) -> str:
    if not bps or bps <= 0:
        return ""
    return fmt_size(bps) + "/s"


def fmt_eta(seconds: float | None) -> str:
    if seconds is None or seconds <= 0 or seconds == float("inf"):
        return ""
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    if seconds < 86400:
        return f"{seconds // 3600}h {(seconds % 3600) // 60}m"
    return f"{seconds // 86400}d {(seconds % 86400) // 3600}h"


def parse_content_range(value: str) -> tuple[int, int, int] | None:
    """Parse `bytes 0-1023/4096` -> (start, end, total) or None."""
    if not value:
        return None
    m = re.match(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", value.strip(), re.I)
    if not m:
        return None
    start, end, total = int(m.group(1)), int(m.group(2)), m.group(3)
    if total == "*":
        return start, end, -1
    return start, end, int(total)


def filename_from_content_disposition(header: str | None) -> str | None:
    """Best-effort Content-Disposition filename extraction (RFC 5987 aware)."""
    if not header:
        return None
    # filename*=UTF-8''percent-encoded
    m = re.search(r"filename\*\s*=\s*([^']*)'[^']*'([^;]+)", header, re.I)
    if m:
        try:
            from urllib.parse import unquote as _u

            name = _u(m.group(2).strip().strip('"'))
            if name:
                return sanitize_filename(name)
        except Exception:
            pass
    m = re.search(r'filename\s*=\s*"([^"]+)"', header, re.I)
    if m:
        return sanitize_filename(m.group(1))
    m = re.search(r"filename\s*=\s*([^;]+)", header, re.I)
    if m:
        return sanitize_filename(m.group(1).strip().strip('"'))
    return None


# ---------------------------------------------------------------------------
# URL classification: what should handle a given link?
# ---------------------------------------------------------------------------

VIDEO_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtube-nocookie.com", "www.youtube-nocookie.com", "youtu.be",
    "vimeo.com", "www.vimeo.com", "player.vimeo.com",
    "dailymotion.com", "www.dailymotion.com", "dai.ly",
    "facebook.com", "www.facebook.com", "fb.watch",
    "twitter.com", "x.com", "www.twitter.com", "www.x.com",
    "instagram.com", "www.instagram.com",
    "tiktok.com", "www.tiktok.com", "vm.tiktok.com",
    "reddit.com", "www.reddit.com", "redd.it", "v.redd.it",
    "twitch.tv", "www.twitch.tv", "clips.twitch.tv",
    "soundcloud.com", "www.soundcloud.com", "on.soundcloud.com",
    "bilibili.com", "www.bilibili.com", "b23.tv",
    "nicovideo.jp", "www.nicovideo.jp",
    "ok.ru", "www.ok.ru", "vk.com", "www.vk.com",
    "metacafe.com", "www.metacafe.com",
    "streamable.com", "www.streamable.com",
    "wistia.com", "www.wistia.com", "wi.st",
    "brightcove.com", "players.brightcove.net",
    "ted.com", "www.ted.com",
    "kick.com", "www.kick.com",
    "rumble.com", "www.rumble.com",
    "archive.org", "www.archive.org",
}


def is_magnet(s: str) -> bool:
    return s.strip().lower().startswith("magnet:?")


def is_torrent_target(s: str) -> bool:
    """Magnet links, .torrent URLs and local .torrent files."""
    t = s.strip().lower()
    if is_magnet(t):
        return True
    if t.endswith(".torrent"):
        return True
    return False


def is_video_site(url: str) -> bool:
    """True when the link points at a site yt-dlp can extract media from."""
    try:
        from urllib.parse import urlparse

        host = (urlparse(url.strip()).hostname or "").lower()
    except Exception:
        return False
    if not host:
        return False
    if host in VIDEO_HOSTS:
        return True
    # subdomains: shorts.youtube.com, m.facebook.com, ...
    parts = host.split(".")
    for i in range(len(parts) - 1):
        if ".".join(parts[i:]) in VIDEO_HOSTS:
            return True
    return False


def classify_url(s: str) -> str:
    """'torrent' | 'video' | 'download' - which subsystem handles this URL."""
    t = s.strip()
    if is_torrent_target(t):
        return "torrent"
    if t.startswith(("http://", "https://")) and is_video_site(t):
        return "video"
    return "download"


def fmt_duration(seconds: float | int | None) -> str:
    if not seconds or seconds <= 0:
        return ""
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"
