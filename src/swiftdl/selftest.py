"""Built-in self test (``SwiftDL.exe --selftest``).

Exercises the full download stack against a local HTTP server so the packaged
EXE can be verified on any machine without internet access.  Results go to
stdout (when available) and to ``selftest.log`` next to the settings.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import random
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import __version__
from .config import Config, data_dir

LINES: list[str] = []


def _log(msg: str) -> None:
    LINES.append(msg)


# --------------------------------------------------------------------------
# tiny range-capable test server
# --------------------------------------------------------------------------

class _Server:
    def __init__(self):
        self.data = random.randbytes(3 * 1024 * 1024)   # 3 MB
        self.port = 0
        self._loop = asyncio.new_event_loop()
        self._thread: threading.Thread | None = None
        self._runner = None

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
        from aiohttp import web

        async def handler(request: web.Request) -> web.StreamResponse:
            # The engine closes connections when pausing - a reset here is
            # expected test traffic, not an error.
            try:
                return await _serve(request)
            except (ConnectionError, asyncio.CancelledError):
                return web.Response(status=499)

        async def _serve(request: web.Request) -> web.StreamResponse:
            data = self.data
            rng = request.headers.get("Range") or ""
            hdrs = {
                "ETag": f'"{hashlib.md5(data).hexdigest()}"',
                "Accept-Ranges": "bytes",
            }

            async def drip(resp, body: bytes) -> None:
                # slow enough that pause/resume tests can always catch the
                # download mid-flight (~300 KB/s per connection)
                for i in range(0, len(body), 8 * 1024):
                    await resp.write(body[i : i + 8 * 1024])
                    await asyncio.sleep(0.025)

            if rng.startswith("bytes="):
                spec = rng[6:]
                a, _, b = spec.partition("-")
                start = int(a or 0)
                end = int(b) if b else len(data) - 1
                end = min(end, len(data) - 1)
                if start > end or start >= len(data):
                    return web.Response(status=416, headers={"Content-Range": f"bytes */{len(data)}"})
                body = data[start : end + 1]
                hdrs["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
                resp = web.StreamResponse(status=206, headers=hdrs)
                await resp.prepare(request)
                await drip(resp, body)
                await resp.write_eof()
                return resp
            resp = web.StreamResponse(status=200, headers=hdrs)
            await resp.prepare(request)
            await drip(resp, data)
            await resp.write_eof()
            return resp

        app = web.Application()
        app.router.add_get("/file.bin", handler)
        runner = web.AppRunner(app, access_log=None)
        self._runner = runner
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        ready.set()

    def stop(self) -> None:
        async def _cleanup():
            if self._runner:
                await self._runner.cleanup()

        try:
            asyncio.run_coroutine_threadsafe(_cleanup, self._loop).result(5)
        except Exception:
            pass
        # cancel whatever the loop still holds (accept handlers, timers) so
        # stopping does not print "Task was destroyed but it is pending"
        def _cancel_all():
            for t in asyncio.all_tasks(self._loop):
                t.cancel()

        try:
            self._loop.call_soon_threadsafe(_cancel_all)
            time.sleep(0.15)
            self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass
        if self._thread:
            self._thread.join(3)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/file.bin"


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _wait(eng, jid, pred, timeout=60.0) -> dict:
    t0 = time.time()
    snap = None
    while time.time() - t0 < timeout:
        snap = eng.get_job(jid)
        if snap and pred(snap):
            return snap
        time.sleep(0.05)
    raise AssertionError(f"timeout: {snap}")


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


# --------------------------------------------------------------------------
# the tests
# --------------------------------------------------------------------------

def _test_multiconnection(server: _Server, tmp: Path) -> None:
    from .engine import AddSpec, COMPLETED, DownloadEngine
    from .db import Database

    cfg = Config.__new__(Config)
    from .config import Settings

    cfg.settings = Settings(download_dir=str(tmp), connections=8, max_jobs=3)
    cfg.path = tmp / "settings.json"
    db = Database(tmp / "selftest.db")
    eng = DownloadEngine(cfg, db)
    eng.start()
    try:
        jid = eng.add(AddSpec(url=server.url, save_dir=str(tmp), conns=8))
        snap = _wait(eng, jid, lambda s: s["status"] in (COMPLETED, "error"))
        assert snap["status"] == COMPLETED, snap.get("error")
        out = Path(snap["save_path"])
        assert out.exists(), "final file missing"
        assert out.read_bytes() == server.data, "content mismatch"
        rows = db.load_all()
        assert len(rows[0]["segments"]) > 1, "multi-segment layout not used"
        _log(
            f"PASS  multi-connection download ({len(rows[0]['segments'])} "
            f"segments, {len(server.data)} bytes, sha256 ok)"
        )
    finally:
        eng.stop()
        db.close()


def _test_pause_resume(server: _Server, tmp: Path) -> None:
    from .config import Settings
    from .engine import AddSpec, COMPLETED, DownloadEngine, PAUSED
    from .db import Database

    cfg = Config.__new__(Config)
    cfg.settings = Settings(download_dir=str(tmp), connections=4, max_jobs=3)
    cfg.path = tmp / "settings.json"
    db = Database(tmp / "selftest2.db")
    eng = DownloadEngine(cfg, db)
    eng.start()
    try:
        jid = eng.add(AddSpec(url=server.url, save_dir=str(tmp), conns=4))
        _wait(eng, jid, lambda s: s["downloaded"] > 300 * 1024, timeout=30)
        eng.pause(jid)
        snap = _wait(eng, jid, lambda s: s["status"] == PAUSED, timeout=15)
        saved = snap["downloaded"]
        time.sleep(0.5)
        assert eng.get_job(jid)["downloaded"] == saved, "progress moved while paused"
        eng.resume(jid)
        snap = _wait(eng, jid, lambda s: s["status"] in (COMPLETED, "error"), timeout=60)
        assert snap["status"] == COMPLETED, snap.get("error")
        out = Path(snap["save_path"])
        assert out.read_bytes() == server.data, "content mismatch after resume"
        _log(f"PASS  pause/resume (paused at {saved} bytes, resumed, sha256 ok)")
    finally:
        eng.stop()
        db.close()


def _test_api(server: _Server, tmp: Path) -> None:
    import http.client
    import json

    from .config import Settings
    from .db import Database
    from .engine import COMPLETED, DownloadEngine
    from .server import ApiServer

    cfg = Config.__new__(Config)
    cfg.settings = Settings(download_dir=str(tmp), connections=4, max_jobs=3,
                            api_port=51987, api_token="selftest-token")
    cfg.path = tmp / "settings.json"
    db = Database(tmp / "selftest3.db")
    eng = DownloadEngine(cfg, db)
    eng.start()
    srv = ApiServer(eng, cfg.settings.api_token)
    import asyncio as _a

    port = _a.run_coroutine_threadsafe(
        srv.start(cfg.settings.api_port), eng.loop
    ).result(10)
    try:
        # ping (no token needed)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/ping")
        body = conn.getresponse().read().decode()
        conn.close()
        assert '"SwiftDL"' in body, body
        _log("PASS  local API ping")

        # wrong token must be rejected
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/status", headers={"X-SwiftDL-Token": "wrong"})
        assert conn.getresponse().status == 403, "token check failed"
        conn.close()
        _log("PASS  local API token enforcement")

        # add a real download through the API (what the browser host does)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request(
            "POST", "/api/add",
            body=json.dumps({"url": server.url, "conns": 6}),
            headers={
                "X-SwiftDL-Token": cfg.settings.api_token,
                "Content-Type": "application/json",
            },
        )
        resp = json.loads(conn.getresponse().read().decode())
        conn.close()
        assert resp.get("ok"), resp
        jid = resp["id"]
        snap = _wait(eng, jid, lambda s: s["status"] in (COMPLETED, "error"))
        assert snap["status"] == COMPLETED, snap.get("error")
        assert Path(snap["save_path"]).read_bytes() == server.data
        _log(f"PASS  API add -> download completed (job {jid}, sha256 ok)")
    finally:
        _a.run_coroutine_threadsafe(srv.stop(), eng.loop).result(5)
        eng.stop()
        db.close()


def _test_native_framing() -> None:
    from .native_host import read_message, write_message

    buf = io.BytesIO()
    msg = {"action": "download", "url": "https://example.com/a file.zip"}
    write_message(buf, msg)
    buf.seek(0)
    got = read_message(buf)
    assert got == msg, got
    # EOF path
    assert read_message(io.BytesIO(b"")) is None
    # truncated header path
    assert read_message(io.BytesIO(b"\x01\x00")) is None
    _log("PASS  native messaging framing (write/read/EOF)")


def _test_utils() -> None:
    from .utils import parse_content_range, sanitize_filename

    assert sanitize_filename('a<>:"/\\|?*b.txt') == "a_________b.txt"
    assert parse_content_range("bytes 0-99/1000") == (0, 99, 1000)
    _log("PASS  filename sanitising / content-range parsing")


# --------------------------------------------------------------------------

def run_selftest() -> int:
    started = time.time()
    _log(f"SwiftDL {__version__} self test")
    _log(f"python {sys.version.split()[0]}  frozen={bool(getattr(sys, 'frozen', False))}")
    _log("")

    ok = True
    try:
        _test_utils()
    except Exception as e:  # noqa: BLE001
        ok = False
        _log(f"FAIL  utils: {e}")

    try:
        _test_native_framing()
    except Exception as e:  # noqa: BLE001
        ok = False
        _log(f"FAIL  native framing: {e}")

    server = _Server()
    try:
        server.start()
        with tempfile.TemporaryDirectory(prefix="swiftdl-selftest-") as tmp:
            tmp_path = Path(tmp)
            for test in (_test_multiconnection, _test_pause_resume):
                try:
                    test(server, tmp_path)
                except Exception as e:  # noqa: BLE001
                    ok = False
                    _log(f"FAIL  {test.__name__}: {e}")
            try:
                _test_api(server, tmp_path)
            except Exception as e:  # noqa: BLE001
                ok = False
                _log(f"FAIL  _test_api: {e}")
    finally:
        server.stop()

    _log("")
    _log(f"{'ALL TESTS PASSED' if ok else 'SELF TEST FAILED'} "
         f"in {time.time() - started:.1f}s")

    text = "\n".join(LINES) + "\n"
    try:
        (data_dir() / "selftest.log").write_text(text, encoding="utf-8")
    except OSError:
        pass
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except Exception:
        pass
    return 0 if ok else 1
