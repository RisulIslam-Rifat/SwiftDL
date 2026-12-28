"""Video / audio downloads via yt-dlp (optional dependency).

Probes a page for available formats, then downloads the chosen one with
yt-dlp running in a worker thread.  Progress is mirrored into the media
table so the UI and API see torrents, videos and HTTP downloads alike.

Pause/resume works because yt-dlp continues partial ``.part`` files with
HTTP range requests; cancel just stops the attempt (data stays on disk).
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .db import Database
from .utils import DownloadError, fmt_duration, sanitize_filename

log = logging.getLogger("swiftdl.video")

try:
    import yt_dlp  # type: ignore

    AVAILABLE = True
except Exception:  # noqa: BLE001 - optional dependency
    yt_dlp = None  # type: ignore
    AVAILABLE = False


class _Cancel(Exception):
    """Raised from a progress hook to abort the current attempt."""


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


class VideoManager:
    def __init__(
        self,
        db: Database,
        on_event: Callable[[str, int, dict], None] | None = None,
    ):
        if not AVAILABLE:
            raise RuntimeError("yt-dlp is not installed")
        self.db = db
        self.on_event = on_event or (lambda kind, jid, extra: None)
        self._lock = threading.RLock()
        self._workers: dict[int, threading.Thread] = {}
        self._cancel: dict[int, threading.Event] = {}
        self._live: dict[int, dict[str, Any]] = {}  # running progress

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:  # nothing persistent to boot
        for row in self.db.media_all("video"):
            if row["status"] == "downloading":
                # an interrupted run: mark as paused so the user can resume
                self.db.media_update(row["id"], status="paused", speed=0, eta=None)

    def stop(self) -> None:
        with self._lock:
            for ev in self._cancel.values():
                ev.set()
        for t in list(self._workers.values()):
            t.join(5)

    # -- probing ---------------------------------------------------------
    def probe(self, url: str) -> dict[str, Any]:
        """Extract title, duration and downloadable formats (blocking)."""
        if not AVAILABLE:
            raise DownloadError("yt-dlp is not installed")
        opts = self._base_opts()
        opts.update({"skip_download": True, "quiet": True})
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as e:  # noqa: BLE001
            raise DownloadError(f"could not read this page: {e}") from e
        if not info:
            raise DownloadError("no media found on this page")
        if info.get("_type") == "playlist":
            entries = info.get("entries") or []
            if not entries:
                raise DownloadError("empty playlist")
            info = entries[0]

        formats = []
        for f in info.get("formats") or []:
            v = f.get("vcodec") or "none"
            a = f.get("acodec") or "none"
            if f.get("ext") == "mhtml" or f.get("format_note") == "storyboard":
                continue
            if v == "none" and a == "none":
                continue
            if f.get("filesize") is None and f.get("filesize_approx") is None:
                # still useful (DASH video streams often lack size)
                pass
            kind = (
                "progressive" if v != "none" and a != "none"
                else "video" if v != "none" else "audio"
            )
            formats.append({
                "id": str(f.get("format_id")),
                "ext": f.get("ext") or "",
                "height": f.get("height"),
                "width": f.get("width"),
                "fps": f.get("fps"),
                "vcodec": v,
                "acodec": a,
                "tbr": f.get("tbr"),
                "filesize": f.get("filesize") or f.get("filesize_approx"),
                "kind": kind,
                "note": f.get("format_note") or "",
                "abr": f.get("abr"),
            })
        formats.sort(
            key=lambda x: (
                0 if x["kind"] == "progressive" else 1 if x["kind"] == "video" else 2,
                -(x["height"] or 0), -(x["filesize"] or 0),
            )
        )
        return {
            "title": info.get("title") or "video",
            "duration": info.get("duration"),
            "duration_text": fmt_duration(info.get("duration")),
            "extractor": info.get("extractor_key") or "",
            "thumbnail": info.get("thumbnail") or "",
            "webpage_url": info.get("webpage_url") or url,
            "formats": formats,
            "ffmpeg": ffmpeg_available(),
        }

    # -- jobs ------------------------------------------------------------
    def add(self, url: str, format_id: str, save_dir: str) -> int:
        if not AVAILABLE:
            raise DownloadError("yt-dlp is not installed")
        url = (url or "").strip()
        if not url:
            raise DownloadError("empty url")
        Path(save_dir).mkdir(parents=True, exist_ok=True)
        jid = self.db.media_add(
            kind="video", target=url, save_path=save_dir,
            format_id=format_id or "best", status="queued",
            extra={"dir": save_dir},
        )
        self._spawn(jid, url, format_id or "best", save_dir)
        self._emit("media_added", jid, {"kind": "video"})
        return jid

    def pause(self, jid: int) -> None:
        with self._lock:
            ev = self._cancel.get(jid)
            if ev:
                ev.set()
            self._live.pop(jid, None)
        self.db.media_update(jid, status="paused", speed=0, eta=None)
        self._emit("media_state", jid, {"kind": "video", "status": "paused"})

    def resume(self, jid: int) -> None:
        row = self._row(jid)
        if not row:
            return
        if row["status"] == "completed":
            return
        if jid in self._workers and self._workers[jid].is_alive():
            return
        self._spawn(jid, row["target"], row["format_id"] or "best",
                    row["extra"].get("dir") or row["save_path"] or "")
        self.db.media_update(jid, status="queued", error="")
        self._emit("media_state", jid, {"kind": "video", "status": "queued"})

    def cancel(self, jid: int) -> None:
        with self._lock:
            ev = self._cancel.get(jid)
            if ev:
                ev.set()
            self._live.pop(jid, None)
        self.db.media_update(jid, status="canceled", speed=0, eta=None)
        self._emit("media_state", jid, {"kind": "video", "status": "canceled"})

    def remove(self, jid: int, delete_file: bool = False) -> None:
        self.cancel(jid)
        row = self._row(jid)
        if delete_file and row:
            target = row["extra"].get("file") or row["save_path"]
            p = Path(target) if target else None
            if p and p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass
            # partial downloads
            for part in p.parent.glob(p.name + ".*") if p and p.parent.exists() else []:
                if part.suffix in (".part", ".ytdl", ".tmp"):
                    try:
                        part.unlink()
                    except OSError:
                        pass
        self.db.media_delete(jid)
        self._emit("media_removed", jid, {"kind": "video"})

    def snapshot(self) -> list[dict[str, Any]]:
        out = []
        with self._lock:
            live = {k: dict(v) for k, v in self._live.items()}
        for row in self.db.media_all("video"):
            d = {
                "id": row["id"],
                "kind": "video",
                "url": row["target"],
                "filename": row["title"] or row["target"],
                "save_path": row["save_path"],
                "total": row["total"],
                "downloaded": row["downloaded"],
                "status": row["status"],
                "progress": row["progress"],
                "speed": row["speed"],
                "eta": row["eta"],
                "conns": 0,
                "seeds": 0,
                "peers": 0,
                "error": row["error"],
                "created": row["created"],
                "format_id": row["format_id"],
            }
            d.update(live.get(row["id"], {}))
            out.append(d)
        return out

    # -- internals -------------------------------------------------------
    def _row(self, jid: int) -> dict | None:
        for r in self.db.media_all("video"):
            if r["id"] == jid:
                return r
        return None

    @staticmethod
    def _base_opts() -> dict[str, Any]:
        opts: dict[str, Any] = {
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "continuedl": True,
            "retries": 5,
            "fragment_retries": 10,
            "js_runtimes": {"deno": {}, "node": {}},
            "remote_components": ["ejs:github"],
        }
        if shutil.which("ffmpeg"):
            opts["ffmpeg_location"] = shutil.which("ffmpeg")
        return opts

    @staticmethod
    def _fmt_selector(format_id: str) -> str:
        if format_id in ("best", "", None):
            # merged high-quality stream when ffmpeg exists, else single file
            return "bv*+ba/b" if ffmpeg_available() else "b"
        if format_id == "audio":
            return "ba/b"
        if format_id == "best-mp4":
            return "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b" if ffmpeg_available() else "b[ext=mp4]/b"
        return format_id  # a concrete format id from probe()

    def _spawn(self, jid: int, url: str, format_id: str, save_dir: str) -> None:
        ev = threading.Event()
        with self._lock:
            self._cancel[jid] = ev
        t = threading.Thread(
            target=self._run, name=f"video-{jid}",
            args=(jid, url, format_id, save_dir, ev), daemon=True,
        )
        with self._lock:
            self._workers[jid] = t
        t.start()

    def _run(
        self, jid: int, url: str, format_id: str, save_dir: str,
        cancel: threading.Event,
    ) -> None:
        finished_paths: list[str] = []
        state: dict[str, Any] = {"downloaded": 0, "total": 0, "speed": 0.0, "eta": None}

        def hook(d: dict) -> None:
            if cancel.is_set():
                raise _Cancel()
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                done = d.get("downloaded_bytes") or 0
                state.update(
                    downloaded=int(done), total=int(total),
                    speed=float(d.get("speed") or 0.0),
                    eta=int(d["eta"]) if d.get("eta") is not None else None,
                )
                with self._lock:
                    self._live[jid] = {
                        "downloaded": state["downloaded"],
                        "total": state["total"],
                        "speed": state["speed"],
                        "eta": state["eta"],
                        "progress": (done / total) if total else 0.0,
                    }
                self.db.media_update(
                    jid, status="downloading", downloaded=state["downloaded"],
                    total=state["total"], speed=state["speed"], eta=state["eta"],
                    progress=(done / total) if total else 0.0,
                )
                self._emit("media_progress", jid, dict(self._live[jid], kind="video"))
            elif d.get("status") == "finished":
                if fn := d.get("filename"):
                    finished_paths.append(fn)

        def pp_hook(d: dict) -> None:
            if cancel.is_set():
                raise _Cancel()
            if d.get("status") == "finished":
                info = d.get("info_dict") or {}
                if fp := info.get("filepath"):
                    finished_paths.append(fp)

        opts = self._base_opts()
        opts.update({
            "format": self._fmt_selector(format_id),
            "outtmpl": {"default": str(Path(save_dir) / "%(title)s [%(id)s].%(ext)s")},
            "progress_hooks": [hook],
            "postprocessor_hooks": [pp_hook],
            "overwrites": False,
            "merge_output_format": "mp4" if ffmpeg_available() else None,
            "windowsfilenames": True,
        })
        opts = {k: v for k, v in opts.items() if v is not None}

        self.db.media_update(jid, status="downloading", error="")
        self._emit("media_state", jid, {"kind": "video", "status": "downloading"})
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if info and info.get("_type") == "playlist":
                    info = (info.get("entries") or [None])[0]
            # locate the final file
            final = ""
            if info and info.get("filepath") and Path(info["filepath"]).exists():
                final = info["filepath"]
            else:
                candidates = [
                    Path(p) for p in finished_paths
                    if Path(p).exists() and not p.endswith((".part", ".ytdl"))
                ]
                if candidates:
                    final = str(max(candidates, key=lambda p: Path(p).stat().st_size))
            if not final:
                raise DownloadError("download finished but the output file was not found")
            title = sanitize_filename(Path(final).stem)
            self.db.media_update(
                jid, status="completed", progress=1.0, title=title,
                save_path=final, speed=0, eta=None,
                extra={"dir": save_dir, "file": final},
            )
            with self._lock:
                self._live.pop(jid, None)
            self._emit("media_completed", jid, {
                "kind": "video", "filename": Path(final).name, "save_path": final,
            })
        except _Cancel:
            self.db.media_update(jid, status="paused", speed=0, eta=None)
            with self._lock:
                self._live.pop(jid, None)
            self._emit("media_state", jid, {"kind": "video", "status": "paused"})
        except Exception as e:  # noqa: BLE001
            if cancel.is_set():
                self.db.media_update(jid, status="canceled", speed=0, eta=None)
                self._emit("media_state", jid, {"kind": "video", "status": "canceled"})
            else:
                msg = str(e) or e.__class__.__name__
                self.db.media_update(jid, status="error", error=msg, speed=0, eta=None)
                with self._lock:
                    self._live.pop(jid, None)
                self._emit("media_error", jid, {"kind": "video", "error": msg})
                log.warning("video job %s failed: %s", jid, msg)
        finally:
            with self._lock:
                self._workers.pop(jid, None)
                self._cancel.pop(jid, None)

    def _emit(self, kind: str, jid: int, extra: dict) -> None:
        extra = dict(extra)
        extra.setdefault("kind", "video")
        try:
            self.on_event(kind, jid, extra)
        except Exception:  # noqa: BLE001
            pass
