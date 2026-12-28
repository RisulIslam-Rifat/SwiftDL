"""Multi-connection download engine.

Runs in its own thread with a private asyncio loop.  The GUI talks to it
through thread-safe wrappers; progress reaches the GUI via a callback that is
wired to a Qt signal (queued connection), so it is always emitted from the
engine thread and delivered on the GUI thread.

Design notes
------------
* A job is probed once with ``Range: bytes=0-16383`` which tells us in a single
  request whether the server supports ranges, the exact size, and the real
  filename (Content-Disposition).
* When ranges are supported the file is split into N segments that download in
  parallel into one pre-allocated ``.part`` file at their own offsets.
* Progress (per-segment byte counters) is persisted so a paused or interrupted
  download resumes exactly where it stopped, validated by ETag/size when the
  server provides one.
* Pause aborts open connections (so servers do not time out on idle sockets)
  and resume re-issues ranged requests from the saved offsets.
"""

from __future__ import annotations

import asyncio
import os
import random
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import aiohttp

from .config import Config
from .db import Database
from .utils import (
    DownloadError,  # noqa: F401  (re-exported for convenience)
    filename_from_content_disposition,
    filename_from_url,
    parse_content_range,
    part_path,
    sanitize_filename,
    unique_path,
)

CHUNK = 64 * 1024
PROBE_RANGE = "bytes=0-16383"
MAX_RETRIES = 10

QUEUED = "queued"
DOWNLOADING = "downloading"
PAUSED = "paused"
COMPLETED = "completed"
ERROR = "error"
CANCELED = "canceled"


class PauseRequested(Exception):
    """Raised inside workers when the user pauses the job."""


class JobCancelled(Exception):
    """Raised inside workers when the user cancels the job."""


class _RangeIgnored(Exception):
    """Server answered 200 to a ranged request on a multi-segment layout."""


class _StaleLayout(Exception):
    """Server says our stored byte offsets no longer exist (416)."""


# --------------------------------------------------------------------------
# runtime model
# --------------------------------------------------------------------------

@dataclass
class Segment:
    start: int
    end: int            # inclusive; -1 = read until EOF
    done: int = 0

    @property
    def length(self) -> int:
        return -1 if self.end < 0 else self.end - self.start + 1

    def remaining(self) -> int:
        if self.end < 0:
            return -1
        return max(0, self.length - self.done)


class Job:
    def __init__(self, row: dict[str, Any]):
        self.id: int = row["id"]
        self.url: str = row["url"]
        self.filename: str = row["filename"]
        self.save_path: str = row["save_path"]
        self.total: int = int(row.get("total") or -1)
        self.downloaded: int = int(row.get("downloaded") or 0)
        self.status: str = row.get("status") or QUEUED
        self.segs: list[Segment] = [
            Segment(s[0], s[1], s[2]) for s in (row.get("segments") or [])
        ]
        self.headers: dict[str, str] = dict(row.get("headers") or {})
        self.referer: str = row.get("referer") or ""
        self.etag: str = row.get("etag") or ""
        self.last_modified: str = row.get("last_modified") or ""
        self.conns: int = int(row.get("conns") or 8)
        self.error: str = row.get("error") or ""
        self.created: float = float(row.get("created") or time.time())
        self.auto_name: bool = bool(row.get("auto_name", True))

        # runtime-only
        self.ranged: bool = bool(self.segs) and any(s.end >= 0 for s in self.segs) and self.total > 0
        self.speed: float = 0.0
        self._pause = False
        self._cancel = False
        self._task: Optional[asyncio.Task] = None
        self._probe_done = False
        self._force_single = False
        self._fallback_done = False
        self._encoded = False
        self._last_t = time.monotonic()
        self._last_bytes = self.downloaded

    # -- helpers ----------------------------------------------------------
    @property
    def is_active(self) -> bool:
        return self.status in (QUEUED, DOWNLOADING)

    @property
    def part(self) -> Path:
        return part_path(self.save_path)

    def progress(self) -> float:
        if self.total > 0:
            return min(100.0, 100.0 * self.downloaded / self.total)
        return 0.0

    def eta(self) -> float | None:
        if self.total > 0 and self.speed > 0:
            return (self.total - self.downloaded) / self.speed
        return None

    def seg_to_json(self) -> list[list[int]]:
        return [[s.start, s.end, s.done] for s in self.segs]


@dataclass
class AddSpec:
    url: str
    filename: str = ""
    save_dir: str = ""
    referer: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    conns: int = 0            # 0 = use settings default
    auto_name: bool = True


@dataclass
class ProbeInfo:
    total: int = -1
    ranged: bool = False
    etag: str = ""
    last_modified: str = ""
    cd_filename: str | None = None
    final_url: str = ""
    encoded: bool = False


# --------------------------------------------------------------------------
# token bucket for the global speed limit
# --------------------------------------------------------------------------

class _Bucket:
    def __init__(self) -> None:
        self.rate = 0            # bytes/second, 0 = unlimited
        self.tokens = 0.0
        self.ts = time.monotonic()
        self._lock = asyncio.Lock()

    def configure(self, rate_bps: int) -> None:
        self.rate = max(0, int(rate_bps))

    async def take(self, n: int) -> None:
        if self.rate <= 0:
            return
        async with self._lock:
            burst = max(self.rate, CHUNK)
            while True:
                now = time.monotonic()
                self.tokens = min(burst, self.tokens + (now - self.ts) * self.rate)
                self.ts = now
                if self.tokens >= n:
                    self.tokens -= n
                    return
                need = (n - self.tokens) / max(self.rate, 1)
                await asyncio.sleep(min(max(need, 0.01), 0.25))


# --------------------------------------------------------------------------
# engine
# --------------------------------------------------------------------------

class DownloadEngine:
    def __init__(
        self,
        cfg: Config,
        db: Database,
        on_event: Callable[[str, int, dict], None] | None = None,
    ):
        self.cfg = cfg
        self.db = db
        self.on_event = on_event or (lambda kind, jid, extra: None)

        self.loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._jobs: dict[int, Job] = {}
        self._lock = threading.RLock()
        self._stopping = False
        self.session: aiohttp.ClientSession | None = None
        self._bucket = _Bucket()
        self._persist_task: asyncio.Task | None = None
        self._scheduler_task: asyncio.Task | None = None

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._thread_main, name="engine", daemon=True)
        self._thread.start()
        # wait until the loop is up
        while self.loop is None:
            time.sleep(0.01)

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        try:
            loop.run_until_complete(self._boot())
            loop.run_forever()
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()

    async def _boot(self) -> None:
        timeout = aiohttp.ClientTimeout(total=None, connect=20, sock_connect=20, sock_read=90)
        self.session = aiohttp.ClientSession(
            timeout=timeout,
            trust_env=True,
            headers={"User-Agent": self.cfg.s.user_agent},
        )
        self._restore()
        self._bucket.configure(self.cfg.s.speed_limit_kbps * 1024)
        self._scheduler_task = asyncio.create_task(self._scheduler())
        self._persist_task = asyncio.create_task(self._periodic_persist())

    def stop(self, timeout: float = 5.0) -> None:
        if self.loop is None:
            return
        self._stopping = True
        closed = threading.Event()

        def _shut() -> None:
            for t in (self._scheduler_task, self._persist_task):
                if t:
                    t.cancel()
            for j in list(self._jobs.values()):
                j._pause = True
                j._cancel = True
                if j._task and not j._task.done():
                    j._task.cancel()

            async def _close_session() -> None:
                if self.session:
                    await self.session.close()
                closed.set()

            asyncio.ensure_future(_close_session())

        try:
            self.loop.call_soon_threadsafe(_shut)
            closed.wait(timeout)
            deadline = time.time() + timeout
            while time.time() < deadline and any(
                j._task and not j._task.done() for j in self._jobs.values()
            ):
                time.sleep(0.05)
        finally:
            try:
                self.loop.call_soon_threadsafe(self.loop.stop)
            except RuntimeError:
                pass
            if self._thread:
                self._thread.join(timeout=3)

    def _call(self, coro, timeout: float = 10.0):
        """Run a coroutine on the engine loop from another thread."""
        if self.loop is None:
            raise RuntimeError("engine not started")
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    # -- restore ----------------------------------------------------------
    def _restore(self) -> None:
        rows = self.db.load_all()
        with self._lock:
            for row in rows:
                if row.get("auto_name") is None:
                    row["auto_name"] = True
                job = Job(row)
                if job.status == DOWNLOADING:
                    # app died mid-download: offer it paused
                    job.status = PAUSED
                    job._pause = True
                if job.status == QUEUED and not self.cfg.s.auto_start_queued:
                    job.status = PAUSED
                    job._pause = True
                # recompute downloaded from segments (source of truth)
                if job.segs and job.status not in (COMPLETED,):
                    job.downloaded = sum(s.done for s in job.segs)
                self._jobs[job.id] = job
                if job.status in (PAUSED, ERROR, CANCELED, QUEUED):
                    self.db.update_job(job.id, status=job.status, downloaded=job.downloaded)

    # -- thread-safe public API ------------------------------------------
    def add(self, spec: AddSpec) -> int:
        return self._call(self._add(spec))

    # async variants for callers already running ON the engine loop (the API
    # server) - the blocking wrappers above would deadlock there.
    async def add_async(self, spec: AddSpec) -> int:
        return await self._add(spec)

    async def pause_async(self, jid: int) -> None:
        await self._pause(jid)

    async def resume_async(self, jid: int) -> None:
        await self._resume(jid)

    async def cancel_async(self, jid: int) -> None:
        await self._cancel(jid)

    async def pause_all_async(self) -> None:
        await self._pause_all()

    async def resume_all_async(self) -> None:
        await self._resume_all()

    def pause(self, jid: int) -> None:
        self._call(self._pause(jid))

    def resume(self, jid: int) -> None:
        self._call(self._resume(jid))

    def cancel(self, jid: int) -> None:
        self._call(self._cancel(jid))

    def remove(self, jid: int, delete_file: bool = False) -> None:
        self._call(self._remove(jid, delete_file))

    def pause_all(self) -> None:
        self._call(self._pause_all())

    def resume_all(self) -> None:
        self._call(self._resume_all())

    def reconfigure(self) -> None:
        """Apply changed settings (speed limit) on the engine loop."""
        self._call(self._reconfigure())

    def snapshot(self) -> list[dict[str, Any]]:
        """GUI-friendly view of all jobs; safe to call from any thread."""
        now = time.monotonic()
        with self._lock:
            out = []
            for j in self._jobs.values():
                # speed = smoothed throughput measured between snapshots
                dt = now - j._last_t
                if dt >= 0.3:
                    inst = (j.downloaded - j._last_bytes) / dt
                    inst = max(0.0, inst)
                    j.speed = inst if j.speed <= 0 else (0.65 * j.speed + 0.35 * inst)
                    j._last_t = now
                    j._last_bytes = j.downloaded
                elif j.status not in (DOWNLOADING,) and j.speed > 0:
                    j.speed = 0.0
                out.append(
                    {
                        "id": j.id,
                        "url": j.url,
                        "filename": j.filename,
                        "save_path": j.save_path,
                        "total": j.total,
                        "downloaded": j.downloaded,
                        "status": j.status,
                        "progress": j.progress(),
                        "speed": j.speed,
                        "eta": j.eta(),
                        "conns": j.conns if j.status == DOWNLOADING else 0,
                        "error": j.error,
                        "created": j.created,
                    }
                )
        out.sort(key=lambda d: d["created"])
        return out

    def total_speed(self) -> float:
        with self._lock:
            return sum(j.speed for j in self._jobs.values() if j.status == DOWNLOADING)

    def get_job(self, jid: int) -> dict[str, Any] | None:
        snap = {d["id"]: d for d in self.snapshot()}
        return snap.get(jid)

    # -- commands (loop thread) ------------------------------------------
    def _reserve_path(self, save_dir: Path, filename: str) -> Path:
        """Choose a file name that no existing job or file on disk is using.

        Must run on the engine loop (single-threaded) so two adds can never
        claim the same name between check and use.  An empty ``.part`` file is
        created immediately as a physical reservation.
        """
        taken = {Path(j.save_path).name.lower() for j in self._jobs.values()}
        stem, dot, ext = filename.rpartition(".")
        if not dot:
            stem, ext = filename, ""
        stem = stem or "download"
        cand = save_dir / filename
        i = 0
        while True:
            name_l = cand.name.lower()
            if (
                not cand.exists()
                and not part_path(cand).exists()
                and name_l not in taken
            ):
                taken.add(name_l)
                try:
                    part_path(cand).touch()   # reserve the name now
                except OSError:
                    pass
                return cand
            i += 1
            suffix = f".{ext}" if ext else ""
            cand = save_dir / f"{stem} ({i}){suffix}"

    async def _add(self, spec: AddSpec) -> int:
        url = (spec.url or "").strip()
        if not url:
            raise ValueError("URL is empty")
        if "://" not in url:
            url = "https://" + url
        scheme = url.split("://", 1)[0].lower()
        if scheme not in ("http", "https"):
            raise ValueError(f"Unsupported URL scheme: {scheme}")

        headers = {k: v for k, v in (spec.headers or {}).items()}
        filename = sanitize_filename(spec.filename) if spec.filename else filename_from_url(url)
        auto_name = not bool(spec.filename)
        save_dir = Path(spec.save_dir or self.cfg.s.download_dir)
        save_dir.mkdir(parents=True, exist_ok=True)
        save_path = self._reserve_path(save_dir, filename)

        conns = spec.conns or self.cfg.s.connections
        conns = max(1, min(16, int(conns)))

        jid = self.db.insert_job(
            url=url,
            filename=save_path.name,
            save_path=str(save_path),
            status=QUEUED,
            headers=headers,
            referer=spec.referer or "",
            conns=conns,
            auto_name=auto_name,
        )
        row = {
            "id": jid, "url": url, "filename": save_path.name,
            "save_path": str(save_path), "total": -1, "downloaded": 0,
            "status": QUEUED, "segments": [], "headers": headers,
            "referer": spec.referer or "", "etag": "", "last_modified": "",
            "conns": conns, "error": "", "created": time.time(),
            "auto_name": auto_name,
        }
        job = Job(row)
        with self._lock:
            self._jobs[jid] = job
        self.on_event("added", jid, {"filename": job.filename})
        return jid

    async def _pause(self, jid: int) -> None:
        with self._lock:
            j = self._jobs.get(jid)
            if not j or j.status in (COMPLETED,):
                return
            j._pause = True
            if j.status == QUEUED:
                j.status = PAUSED
                self.db.update_job(jid, status=PAUSED)
                self.on_event("state", jid, {"status": PAUSED})
            # running jobs flip to paused when their workers notice the flag

    async def _resume(self, jid: int) -> None:
        with self._lock:
            j = self._jobs.get(jid)
            if not j or j.status == COMPLETED:
                return
            if j.status == DOWNLOADING:
                # pause requested but workers have not noticed yet: undo it
                if j._pause:
                    j._pause = False
                return
            if j.status == QUEUED:
                return
            j._pause = False
            j._cancel = False
            j.error = ""
            j.status = QUEUED
            self.db.update_job(jid, status=QUEUED, error="")
            self.on_event("state", jid, {"status": QUEUED})

    async def _cancel(self, jid: int) -> None:
        with self._lock:
            j = self._jobs.get(jid)
            if not j or j.status in (COMPLETED, CANCELED):
                return
            j._cancel = True
            j._pause = False
            if j.status == QUEUED:
                j.status = CANCELED
                self.db.update_job(jid, status=CANCELED)
                self.on_event("state", jid, {"status": CANCELED})
            # running jobs flip when workers raise JobCancelled

    async def _remove(self, jid: int, delete_file: bool) -> None:
        with self._lock:
            j = self._jobs.get(jid)
            if not j:
                return
            j._cancel = True
            j._pause = False
            task = j._task
        if task and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5)
            except Exception:
                task.cancel()
        with self._lock:
            self._jobs.pop(jid, None)
        self.db.delete_job(jid)
        try:
            p = part_path(j.save_path)
            if p.exists():
                p.unlink()
            if delete_file:
                f = Path(j.save_path)
                if f.exists():
                    f.unlink()
        except OSError:
            pass
        self.on_event("removed", jid, {})

    async def _pause_all(self) -> None:
        with self._lock:
            ids = [j.id for j in self._jobs.values() if j.is_active]
        for jid in ids:
            await self._pause(jid)

    async def _resume_all(self) -> None:
        with self._lock:
            ids = [
                j.id for j in self._jobs.values()
                if j.status in (PAUSED, CANCELED, ERROR)
            ]
        for jid in ids:
            await self._resume(jid)

    async def _reconfigure(self) -> None:
        self._bucket.configure(self.cfg.s.speed_limit_kbps * 1024)

    # -- scheduler / persistence -----------------------------------------
    async def _scheduler(self) -> None:
        while True:
            await asyncio.sleep(0.35)
            if self._stopping:
                continue
            with self._lock:
                active = [j for j in self._jobs.values() if j.status == DOWNLOADING]
                queued = [
                    j for j in self._jobs.values()
                    if j.status == QUEUED and not j._pause and not j._cancel
                ]
                queued.sort(key=lambda x: x.created)
                slots = max(0, self.cfg.s.max_jobs - len(active))
                to_start = queued[:slots]
                for j in to_start:
                    j.status = DOWNLOADING
                    j._probe_done = False
            for j in to_start:
                self.db.update_job(j.id, status=DOWNLOADING)
                self.on_event("state", j.id, {"status": DOWNLOADING})
                j._task = asyncio.create_task(self._run(j))

    async def _periodic_persist(self) -> None:
        while True:
            await asyncio.sleep(2)
            with self._lock:
                jobs = [j for j in self._jobs.values() if j.status == DOWNLOADING]
            for j in jobs:
                self.db.update_job(
                    j.id,
                    downloaded=j.downloaded,
                    segments=j.seg_to_json(),
                    total=j.total,
                    status=j.status,
                )

    # -- job execution ----------------------------------------------------
    async def _run(self, j: Job) -> None:
        try:
            await self._download(j)
            j.status = COMPLETED
            j.error = ""
            j.speed = 0.0
            self.db.update_job(
                j.id, status=COMPLETED, error="", total=j.total,
                downloaded=j.downloaded, segments=j.seg_to_json(),
                filename=j.filename, save_path=j.save_path,
            )
            self.on_event("completed", j.id, {"filename": j.filename, "save_path": j.save_path})
        except PauseRequested:
            j.status = PAUSED
            self.db.update_job(
                j.id, status=PAUSED, downloaded=j.downloaded,
                segments=j.seg_to_json(), total=j.total,
            )
            self.on_event("state", j.id, {"status": PAUSED})
        except JobCancelled:
            j.status = CANCELED
            self.db.update_job(
                j.id, status=CANCELED, downloaded=j.downloaded,
                segments=j.seg_to_json(), total=j.total,
            )
            self.on_event("state", j.id, {"status": CANCELED})
        except asyncio.CancelledError:
            j.status = PAUSED
            self.db.update_job(
                j.id, status=PAUSED, downloaded=j.downloaded,
                segments=j.seg_to_json(), total=j.total,
            )
            self.on_event("state", j.id, {"status": PAUSED})
        except Exception as e:  # noqa: BLE001 - jobs must never kill the loop
            j.status = ERROR
            j.error = str(e) or e.__class__.__name__
            self.db.update_job(
                j.id, status=ERROR, error=j.error, downloaded=j.downloaded,
                segments=j.seg_to_json(), total=j.total,
            )
            self.on_event("error", j.id, {"error": j.error})
        finally:
            j._task = None
            j._pause = j._pause and j.status == PAUSED

    async def _download(self, j: Job) -> None:
        assert self.session is not None
        info: ProbeInfo | None = None

        if not j.segs:
            info = await self._probe(j, use_range=not j._force_single)
        elif j.etag and not j._probe_done:
            # resuming: validate that the remote file has not changed
            info = await self._probe(j, use_range=not j._force_single)
            changed = False
            if info.etag and j.etag and info.etag != j.etag:
                changed = True
            elif info.total > 0 and j.total > 0 and info.total != j.total:
                changed = True
            if changed:
                j.segs = []
                j.downloaded = 0
                info = await self._probe(j, use_range=not j._force_single)
        j._probe_done = True

        if info is not None:
            self._apply_probe(j, info)

        if not j.segs:
            raise DownloadError("Could not determine how to download this file")

        part = j.part
        self._ensure_part(j, part)

        sem = asyncio.Semaphore(max(1, j.conns))
        workers = [
            self._seg_worker(j, s, sem, part)
            for s in (j.segs if (j.ranged and len(j.segs) > 1) else j.segs[:1])
        ]
        results = await asyncio.gather(*workers, return_exceptions=True)

        # classify worker outcomes
        errors: list[BaseException] = []
        for r in results:
            if r is None:
                continue
            if isinstance(r, (PauseRequested, JobCancelled, asyncio.CancelledError)):
                raise r
            if isinstance(r, BaseException):
                errors.append(r)

        # one-shot recovery for servers whose real behaviour differs from probe
        special = next(
            (e for e in errors if isinstance(e, (_RangeIgnored, _StaleLayout))), None
        )
        if special is not None and not j._fallback_done:
            j._fallback_done = True
            if isinstance(special, _RangeIgnored):
                # server ignored Range on a multi-segment layout: restart as a
                # single plain stream (probe without Range this time)
                j._force_single = True
            j.segs = []
            j.downloaded = 0
            j.ranged = False
            self.db.update_job(j.id, segments=[], downloaded=0, total=j.total)
            try:
                if part.exists():
                    part.unlink()
            except OSError:
                pass
            return await self._download(j)

        if errors:
            raise errors[0]

        if j.total > 0 and j.downloaded != j.total:
            raise DownloadError(
                f"Incomplete download ({j.downloaded} of {j.total} bytes)"
            )
        self._finalize(j)

    # -- probe ------------------------------------------------------------
    async def _probe(self, j: Job, use_range: bool = True) -> ProbeInfo:
        assert self.session is not None
        hdrs = self._base_headers(j)
        if use_range:
            hdrs["Range"] = PROBE_RANGE
        timeout = aiohttp.ClientTimeout(total=60, sock_connect=20)
        async with self.session.get(
            j.url, headers=hdrs, timeout=timeout,
            allow_redirects=True, auto_decompress=False,
        ) as resp:
            status = resp.status
            h = resp.headers
            if status in (401, 403):
                raise DownloadError(
                    f"Access denied (HTTP {status}). The site may require login "
                    "or blocks direct downloads."
                )
            if status >= 400:
                raise DownloadError(f"Server returned HTTP {status}")

            info = ProbeInfo()
            info.cd_filename = filename_from_content_disposition(h.get("Content-Disposition"))
            info.etag = h.get("ETag") or ""
            info.last_modified = h.get("Last-Modified") or ""
            info.final_url = str(resp.url)
            enc = (h.get("Content-Encoding") or "identity").lower()
            info.encoded = enc not in ("identity", "")

            if status == 206 and use_range:
                cr = parse_content_range(h.get("Content-Range") or "")
                if cr and cr[2] > 0:
                    info.ranged = True
                    info.total = cr[2]
                try:
                    await resp.read()          # tiny ranged body: reuse the conn
                except Exception:
                    pass
            else:
                cl = h.get("Content-Length") or ""
                if cl.isdigit():
                    info.total = int(cl)
                # full body: do not download it just to probe - drop the conn
                resp.close()

            if info.encoded:
                info.ranged = False
                info.total = -1
        return info

    def _apply_probe(self, j: Job, info: ProbeInfo) -> None:
        if info.etag:
            j.etag = info.etag
        if info.last_modified:
            j.last_modified = info.last_modified
        if info.total > 0:
            j.total = info.total
        j._encoded = info.encoded

        # adopt a better filename while nothing has been written yet
        part = j.part
        if (
            info.cd_filename
            and j.auto_name
            and j.downloaded == 0
            and not part.exists()
            and info.cd_filename != j.filename
        ):
            save_dir = Path(j.save_path).parent
            # the placeholder .part created at add-time must go first so the
            # reservation logic sees the name as free for *this* job
            try:
                if part.exists() and part.stat().st_size == 0:
                    part.unlink()
            except OSError:
                pass
            new_path = self._reserve_path(save_dir, info.cd_filename)
            if new_path != Path(j.save_path):
                j.filename = new_path.name
                j.save_path = str(new_path)
                part = j.part

        if not j.segs:
            j.ranged = bool(info.ranged) and info.total > 0
            if j.ranged:
                j.segs = self._split(info.total, j.conns)
            else:
                end = info.total - 1 if info.total > 0 else -1
                j.segs = [Segment(0, end, 0)]
                j.ranged = False

    @staticmethod
    def _split(total: int, conns: int) -> list[Segment]:
        conns = max(1, min(conns, 16))
        if total < conns * 65536:          # too small for many connections
            conns = max(1, min(conns, max(1, total // 65536)))
        base, rem = divmod(total, conns)
        segs: list[Segment] = []
        off = 0
        for i in range(conns):
            size = base + (1 if i < rem else 0)
            if size <= 0:
                continue
            segs.append(Segment(off, off + size - 1, 0))
            off += size
        return segs or [Segment(0, total - 1, 0)]

    def _ensure_part(self, j: Job, part: Path) -> None:
        total = j.total
        if not part.exists():
            with open(part, "w+b") as f:
                if total > 0:
                    f.seek(total - 1)
                    f.write(b"\0")
            return
        size = part.stat().st_size
        if total > 0:
            if size == total:
                return
            if j.downloaded == 0:
                with open(part, "w+b") as f:
                    f.seek(total - 1)
                    f.write(b"\0")
                return
            raise DownloadError(
                "The partial file on disk does not match the server file "
                "(the file may have changed). Delete the entry and retry."
            )
        # unknown total (plain stream): trust what is actually on disk
        if j.segs and j.segs[0].done > size:
            j.segs[0].done = size
            j.downloaded = size

    # -- segment worker ---------------------------------------------------
    def _base_headers(self, j: Job) -> dict[str, str]:
        hdrs: dict[str, str] = {
            "User-Agent": self.cfg.s.user_agent,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
        }
        if j.referer:
            hdrs["Referer"] = j.referer
        for k, v in (j.headers or {}).items():
            if k.lower() not in ("host", "content-length", "range", "accept-encoding"):
                hdrs[k] = v
        return hdrs

    def _check(self, j: Job) -> None:
        if j._cancel:
            raise JobCancelled()
        if j._pause:
            raise PauseRequested()

    async def _seg_worker(
        self, j: Job, seg: Segment, sem: asyncio.Semaphore, part: Path
    ) -> None:
        assert self.session is not None
        async with sem:
            retries = 0
            while True:
                self._check(j)
                start = seg.start + seg.done
                hdrs = self._base_headers(j)
                if j.ranged:
                    hdrs["Range"] = (
                        f"bytes={start}-{seg.end}" if seg.end >= 0 else f"bytes={start}-"
                    )
                try:
                    timeout = aiohttp.ClientTimeout(
                        total=None, connect=20, sock_connect=20, sock_read=90
                    )
                    async with self.session.get(
                        j.url, headers=hdrs, timeout=timeout,
                        allow_redirects=True, auto_decompress=j._encoded,
                    ) as resp:
                        st = resp.status
                        if st == 416 and j.ranged:
                            if seg.end >= 0 and start >= seg.end + 1:
                                return                      # already complete
                            raise _StaleLayout()
                        if st in (401, 403):
                            raise DownloadError(
                                f"Access denied (HTTP {st}). The site may require "
                                "login or blocks direct downloads."
                            )
                        if st >= 500:
                            raise aiohttp.ClientResponseError(
                                resp.request_info, resp.history,
                                status=st, message=f"HTTP {st}",
                            )
                        if st >= 400:
                            raise DownloadError(f"Server returned HTTP {st}")
                        if j.ranged and st != 206:
                            if not (len(j.segs) == 1 and seg.start == 0):
                                raise _RangeIgnored()
                            # single segment from byte 0: a plain 200 body is fine

                        mode = "r+b" if part.exists() else "w+b"
                        with open(part, mode) as f:
                            f.seek(start)
                            async for chunk in resp.content.iter_chunked(CHUNK):
                                self._check(j)
                                f.write(chunk)
                                seg.done += len(chunk)
                                with self._lock:
                                    j.downloaded += len(chunk)
                                await self._bucket.take(len(chunk))
                    # request finished without error
                    if seg.end >= 0 and seg.done >= seg.length:
                        return                              # segment complete
                    if seg.end < 0:
                        return                              # EOF stream complete
                    # server closed early -> fall through and retry the rest
                    retries += 1
                    if retries > MAX_RETRIES:
                        raise DownloadError("Connection lost repeatedly")
                    await asyncio.sleep(min(2 ** min(retries, 5), 30) + random.random())

                except (PauseRequested, JobCancelled, asyncio.CancelledError):
                    raise
                except _RangeIgnored:
                    raise
                except _StaleLayout:
                    raise
                except DownloadError:
                    raise
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                    retries += 1
                    if retries > MAX_RETRIES:
                        raise DownloadError(
                            f"Download failed after {MAX_RETRIES} retries: {e}"
                        )
                    await asyncio.sleep(min(2 ** min(retries, 5), 30) + random.random())

    # -- finalize ---------------------------------------------------------
    def _finalize(self, j: Job) -> None:
        part = j.part
        final = Path(j.save_path)
        if final.exists():
            # another file took this name while we were downloading
            final = unique_path(final)
            j.save_path = str(final)
            j.filename = final.name
        os.replace(part, final)


# re-export for tests / callers
__all__ = [
    "DownloadEngine", "AddSpec", "Job", "Segment",
    "QUEUED", "DOWNLOADING", "PAUSED", "COMPLETED", "ERROR", "CANCELED",
]
