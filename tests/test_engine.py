"""Engine tests against a local HTTP server (no internet needed).

Run:  pytest tests/test_engine.py -v
"""

from __future__ import annotations

import asyncio
import hashlib
import random
import sys
import threading
import time
from pathlib import Path

import pytest
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from swiftdl.config import Config, Settings  # noqa: E402
from swiftdl.db import Database  # noqa: E402
from swiftdl.engine import (  # noqa: E402
    AddSpec,
    COMPLETED,
    DownloadEngine,
    ERROR,
    PAUSED,
)
from swiftdl.utils import (  # noqa: E402
    filename_from_content_disposition,
    fmt_size,
    parse_content_range,
    part_path,
    sanitize_filename,
    unique_path,
)


# ---------------------------------------------------------------------------
# local test server
# ---------------------------------------------------------------------------

class LocalServer:
    """Serves random files with several behavioural variants:

    /data/{name}     - full Range support, ETag, Content-Disposition
    /slow/{name}     - Range support but drips bytes slowly (pause tests)
    /norange/{name}  - ignores Range (always 200 + full body)
    /liar/{name}     - 206 on the probe, 200 on real range requests
    /chunked/{name}  - no Content-Length (unknown size), ignores Range
    """

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.port = 0
        self._loop = asyncio.new_event_loop()
        self._thread: threading.Thread | None = None
        self._runner: web.AppRunner | None = None

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        ready = threading.Event()

        def _run():
            asyncio.set_event_loop(self._loop)
            self._loop.run_until_complete(self._async_start(ready))
            self._loop.run_forever()

        self._thread = threading.Thread(target=_run, daemon=True)
        self._thread.start()
        ready.wait(10)

    async def _async_start(self, ready: threading.Event) -> None:
        app = web.Application()
        app.router.add_get("/data/{name}", self._h_data)
        app.router.add_get("/slow/{name}", self._h_slow)
        app.router.add_get("/norange/{name}", self._h_norange)
        app.router.add_get("/liar/{name}", self._h_liar)
        app.router.add_get("/chunked/{name}", self._h_chunked)
        app.router.add_get("/missing/{name}", self._h_missing)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        sockets = site._server.sockets
        self.port = sockets[0].getsockname()[1]
        ready.set()

    def stop(self) -> None:
        if self._loop is None:
            return

        async def _cleanup():
            if self._runner:
                await self._runner.cleanup()

        try:
            fut = asyncio.run_coroutine_threadsafe(_cleanup, self._loop)
            fut.result(5)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread:
            self._thread.join(5)

    def url(self, kind: str, name: str) -> str:
        return f"http://127.0.0.1:{self.port}/{kind}/{name}"

    def _cd_name(self, name: str) -> str:
        # Content-Disposition carries the plain file name (e.g. "big.bin")
        return name

    def make_file(self, name: str, size: int) -> bytes:
        data = random.randbytes(size)
        self.files[name] = data
        return data

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def _parse_range(header: str | None, size: int) -> tuple[int, int] | None:
        if not header or not header.startswith("bytes="):
            return None
        rng = header[6:].split(",")[0]
        a, _, b = rng.partition("-")
        try:
            start = int(a)
            end = int(b) if b else size - 1
        except ValueError:
            return None
        end = min(end, size - 1)
        if start > end or start >= size:
            return None
        return start, end

    def _headers(self, name: str, data: bytes) -> dict:
        return {
            "ETag": f'"{hashlib.md5(data).hexdigest()}"',
            "Content-Disposition": f'attachment; filename="{self._cd_name(name)}"',
            "Accept-Ranges": "bytes",
        }

    # -- handlers ---------------------------------------------------------
    async def _h_data(self, request: web.Request) -> web.StreamResponse:
        data = self.files.get(request.match_info["name"])
        if data is None:
            raise web.HTTPNotFound(text="no such file")
        hdrs = self._headers(request.match_info["name"], data)
        rng = self._parse_range(request.headers.get("Range"), len(data))
        if rng:
            start, end = rng
            body = data[start : end + 1]
            hdrs["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
            hdrs["Content-Length"] = str(len(body))
            resp = web.StreamResponse(status=206, headers=hdrs)
            await resp.prepare(request)
            await resp.write(body)
            await resp.write_eof()
            return resp
        resp = web.StreamResponse(status=200, headers=hdrs)
        resp.content_length = len(data)
        await resp.prepare(request)
        await resp.write(data)
        await resp.write_eof()
        return resp

    async def _h_slow(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        data = self.files.get(name)
        if data is None:
            raise web.HTTPNotFound(text="no such file")
        hdrs = self._headers(name, data)
        rng = self._parse_range(request.headers.get("Range"), len(data))
        if rng:
            start, end = rng
            hdrs["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
            hdrs["Content-Length"] = str(end - start + 1)
            resp = web.StreamResponse(status=206, headers=hdrs)
            await resp.prepare(request)
            pos = start
            while pos <= end:
                chunk = data[pos : pos + 16 * 1024]
                await resp.write(chunk)
                pos += len(chunk)
                await asyncio.sleep(0.02)
            await resp.write_eof()
            return resp
        resp = web.StreamResponse(status=200, headers=hdrs)
        resp.content_length = len(data)
        await resp.prepare(request)
        for i in range(0, len(data), 16 * 1024):
            await resp.write(data[i : i + 16 * 1024])
            await asyncio.sleep(0.02)
        await resp.write_eof()
        return resp

    async def _h_norange(self, request: web.Request) -> web.StreamResponse:
        data = self.files.get(request.match_info["name"])
        if data is None:
            raise web.HTTPNotFound(text="no such file")
        hdrs = self._headers(request.match_info["name"], data)
        hdrs.pop("Accept-Ranges", None)
        resp = web.StreamResponse(status=200, headers=hdrs)
        resp.content_length = len(data)
        await resp.prepare(request)
        await resp.write(data)
        await resp.write_eof()
        return resp

    async def _h_liar(self, request: web.Request) -> web.StreamResponse:
        """206 only for the probe range; 200 (full body) for everything else."""
        name = request.match_info["name"]
        data = self.files.get(name)
        if data is None:
            raise web.HTTPNotFound(text="no such file")
        hdrs = self._headers(name, data)
        if request.headers.get("Range") == "bytes=0-16383":
            body = data[:16384]
            hdrs["Content-Range"] = f"bytes 0-{len(body) - 1}/{len(data)}"
            hdrs["Content-Length"] = str(len(body))
            resp = web.StreamResponse(status=206, headers=hdrs)
            await resp.prepare(request)
            await resp.write(body)
            await resp.write_eof()
            return resp
        resp = web.StreamResponse(status=200, headers=hdrs)
        resp.content_length = len(data)
        await resp.prepare(request)
        await resp.write(data)
        await resp.write_eof()
        return resp

    async def _h_chunked(self, request: web.Request) -> web.StreamResponse:
        data = self.files.get(request.match_info["name"])
        if data is None:
            raise web.HTTPNotFound(text="no such file")
        hdrs = self._headers(request.match_info["name"], data)
        hdrs.pop("Accept-Ranges", None)
        # no Content-Length -> chunked transfer, unknown total
        resp = web.StreamResponse(status=200, headers=hdrs)
        await resp.prepare(request)
        for i in range(0, len(data), 32 * 1024):
            await resp.write(data[i : i + 32 * 1024])
        await resp.write_eof()
        return resp

    async def _h_missing(self, request: web.Request) -> None:
        raise web.HTTPNotFound(text="not found")


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def server():
    s = LocalServer()
    s.start()
    yield s
    s.stop()


@pytest.fixture
def engine(tmp_path):
    cfg = Config(Settings(download_dir=str(tmp_path)), tmp_path / "settings.json")
    db = Database(tmp_path / "test.db")
    events: list[tuple] = []
    eng = DownloadEngine(
        cfg, db, on_event=lambda kind, jid, extra: events.append((kind, jid, extra))
    )
    eng.start()
    yield eng, events, tmp_path
    eng.stop()
    db.close()


def wait_for(eng: DownloadEngine, jid: int, pred, timeout: float = 60.0) -> dict:
    t0 = time.time()
    snap = None
    while time.time() - t0 < timeout:
        snap = eng.get_job(jid)
        if snap and pred(snap):
            return snap
        time.sleep(0.05)
    raise AssertionError(f"timeout waiting for job {jid}; last snapshot: {snap}")


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# utils tests
# ---------------------------------------------------------------------------

def test_sanitize_filename():
    assert sanitize_filename("a/b\\c:*.txt") == "a_b_c__.txt"
    assert sanitize_filename("CON.txt") == "_CON.txt"
    assert sanitize_filename("..") == "download"
    assert sanitize_filename("") == "download"
    assert sanitize_filename("x" * 500 + ".zip").endswith(".zip")
    assert len(sanitize_filename("x" * 500 + ".zip")) <= 185


def test_parse_content_range():
    assert parse_content_range("bytes 0-1023/4096") == (0, 1023, 4096)
    assert parse_content_range("bytes 0-10/*") == (0, 10, -1)
    assert parse_content_range("garbage") is None


def test_content_disposition_filename():
    assert (
        filename_from_content_disposition('attachment; filename="report.pdf"')
        == "report.pdf"
    )
    assert (
        filename_from_content_disposition(
            "attachment; filename*=UTF-8''na%C3%AFve%20file.txt"
        )
        == "naïve file.txt"
    )


def test_unique_path(tmp_path):
    p = tmp_path / "file.txt"
    p.write_text("x")
    u = unique_path(p)
    assert u != p and u.name == "file (1).txt"
    # in-progress .part also blocks the name
    p2 = tmp_path / "busy.bin"
    part_path(p2).write_bytes(b"partial")
    assert unique_path(p2).name == "busy (1).bin"


# ---------------------------------------------------------------------------
# engine tests
# ---------------------------------------------------------------------------

def test_multiconnection_download(server, engine):
    eng, events, tmp = engine
    data = server.make_file("big.bin", 5 * 1024 * 1024)   # 5 MB
    jid = eng.add(AddSpec(url=server.url("data", "big.bin"), save_dir=str(tmp), conns=8))
    snap = wait_for(eng, jid, lambda s: s["status"] in (COMPLETED, ERROR))
    assert snap["status"] == COMPLETED, snap["error"]
    out = tmp / "big.bin"
    assert out.exists()
    assert not part_path(out).exists()
    assert out.read_bytes() == data
    assert snap["downloaded"] == len(data)
    assert snap["total"] == len(data)
    # multi-segment layout was used (8 segments persisted)
    rows = eng.db.load_all()
    assert len(rows[0]["segments"]) == 8, rows[0]["segments"]


def test_pause_resume(server, engine):
    eng, events, tmp = engine
    data = server.make_file("slow.bin", 4 * 1024 * 1024)  # drips for ~1.6s/conn
    jid = eng.add(AddSpec(url=server.url("slow", "slow.bin"), save_dir=str(tmp), conns=4))
    wait_for(eng, jid, lambda s: s["downloaded"] > 300 * 1024, timeout=30)
    eng.pause(jid)
    snap = wait_for(eng, jid, lambda s: s["status"] == PAUSED, timeout=15)
    paused_at = snap["downloaded"]
    time.sleep(0.6)
    snap2 = eng.get_job(jid)
    assert snap2["status"] == PAUSED
    assert snap2["downloaded"] == paused_at, "download continued while paused"
    # progress must be persisted for resume
    rows = {r["id"]: r for r in eng.db.load_all()}
    assert rows[jid]["status"] == PAUSED
    assert sum(s[2] for s in rows[jid]["segments"]) > 0

    eng.resume(jid)
    snap = wait_for(eng, jid, lambda s: s["status"] == COMPLETED, timeout=60)
    assert snap["status"] == COMPLETED, snap["error"]
    out = tmp / "slow.bin"
    assert out.read_bytes() == data


def test_no_range_server(server, engine):
    """Server ignores Range: engine must fall back to a single stream."""
    eng, events, tmp = engine
    data = server.make_file("no-range.bin", 2 * 1024 * 1024)
    jid = eng.add(AddSpec(url=server.url("norange", "no-range.bin"), save_dir=str(tmp), conns=8))
    snap = wait_for(eng, jid, lambda s: s["status"] in (COMPLETED, ERROR))
    assert snap["status"] == COMPLETED, snap["error"]
    assert (tmp / "no-range.bin").read_bytes() == data


def test_liar_server_fallback(server, engine):
    """206 on probe but 200 on range requests: single-stream fallback."""
    eng, events, tmp = engine
    data = server.make_file("liar.bin", 3 * 1024 * 1024)
    jid = eng.add(AddSpec(url=server.url("liar", "liar.bin"), save_dir=str(tmp), conns=6))
    snap = wait_for(eng, jid, lambda s: s["status"] in (COMPLETED, ERROR), timeout=60)
    assert snap["status"] == COMPLETED, snap["error"]
    assert (tmp / "liar.bin").read_bytes() == data


def test_unknown_size_chunked(server, engine):
    """No Content-Length: download to EOF, status completed."""
    eng, events, tmp = engine
    data = server.make_file("chunked.bin", 1500 * 1024)
    jid = eng.add(AddSpec(url=server.url("chunked", "chunked.bin"), save_dir=str(tmp), conns=4))
    snap = wait_for(eng, jid, lambda s: s["status"] in (COMPLETED, ERROR), timeout=60)
    assert snap["status"] == COMPLETED, snap["error"]
    assert (tmp / "chunked.bin").read_bytes() == data


def test_http_404_error(server, engine):
    eng, events, tmp = engine
    jid = eng.add(AddSpec(url=server.url("missing", "x.bin"), save_dir=str(tmp)))
    snap = wait_for(eng, jid, lambda s: s["status"] in (ERROR, COMPLETED), timeout=30)
    assert snap["status"] == ERROR
    assert "404" in snap["error"]


def test_duplicate_names_get_unique_paths(server, engine):
    eng, events, tmp = engine
    server.make_file("dup.bin", 1024 * 1024)
    server.make_file("dup2.bin", 1024 * 1024)
    j1 = eng.add(AddSpec(url=server.url("data", "dup.bin"), save_dir=str(tmp), filename="same.txt"))
    j2 = eng.add(AddSpec(url=server.url("data", "dup2.bin"), save_dir=str(tmp), filename="same.txt"))
    wait_for(eng, j1, lambda s: s["status"] == COMPLETED)
    wait_for(eng, j2, lambda s: s["status"] == COMPLETED)
    names = sorted(p.name for p in tmp.glob("*.txt"))
    assert names == ["same (1).txt", "same.txt"], names


def test_cancel_and_restart(server, engine):
    eng, events, tmp = engine
    data = server.make_file("cancelme.bin", 4 * 1024 * 1024)
    jid = eng.add(AddSpec(url=server.url("slow", "cancelme.bin"), save_dir=str(tmp), conns=4))
    wait_for(eng, jid, lambda s: s["downloaded"] > 200 * 1024, timeout=30)
    eng.cancel(jid)
    snap = wait_for(eng, jid, lambda s: s["status"] == "canceled", timeout=15)
    assert snap["status"] == "canceled"
    # restart resumes from persisted offsets and completes
    eng.resume(jid)
    snap = wait_for(eng, jid, lambda s: s["status"] in (COMPLETED, ERROR), timeout=60)
    assert snap["status"] == COMPLETED, snap["error"]
    assert (tmp / "cancelme.bin").read_bytes() == data


def test_remove_deletes_partial(server, engine):
    eng, events, tmp = engine
    server.make_file("removeme.bin", 4 * 1024 * 1024)
    jid = eng.add(AddSpec(url=server.url("slow", "removeme.bin"), save_dir=str(tmp), conns=4))
    wait_for(eng, jid, lambda s: s["downloaded"] > 100 * 1024, timeout=30)
    eng.remove(jid, delete_file=False)
    time.sleep(0.3)
    assert eng.get_job(jid) is None
    assert not (tmp / "removeme.bin").exists()
    assert not part_path(tmp / "removeme.bin").exists()


def test_snapshot_thread_safety(server, engine):
    """Hammer snapshot() from the main thread while downloads run."""
    eng, events, tmp = engine
    for i in range(3):
        server.make_file(f"load{i}.bin", 2 * 1024 * 1024)
        eng.add(AddSpec(url=server.url("data", f"load{i}.bin"), save_dir=str(tmp), conns=4))
    t0 = time.time()
    while time.time() - t0 < 5:
        snap = eng.snapshot()
        assert isinstance(snap, list)
        time.sleep(0.01)
    # all should finish eventually
    time.sleep(1)
    snap = eng.snapshot()
    assert all(s["status"] == COMPLETED for s in snap), snap
