"""Tests for the media subsystems: BitTorrent and video (yt-dlp).

Covers the torrent manager end-to-end against a local seeder (no internet
needed), URL classification, the yt-dlp probe/download path (needs internet)
and the /api/media endpoints.

Run:  python -m pytest tests/test_media.py -q
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import threading
import time
import warnings
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

warnings.filterwarnings("ignore")

from swiftdl.db import Database  # noqa: E402
from swiftdl.utils import classify_url  # noqa: E402

YOUTUBE_URL = "https://youtu.be/KAljnUezZFk?si=qsfra7fbs9NB_lSq"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _make_payload(seed_dir: Path, size: int = 2 * 1024 * 1024) -> tuple[Path, bytes]:
    payload = bytes(range(256)) * (size // 256)
    src = seed_dir / "payload.bin"
    src.write_bytes(payload)
    return src, payload


def _make_torrent(src: Path, out: Path) -> None:
    import libtorrent as lt

    fs = lt.file_storage()
    fs.add_file(src.name, src.stat().st_size)
    ct = lt.create_torrent(fs, 16 * 1024)
    lt.set_piece_hashes(ct, str(src.parent))
    ct.add_tracker("http://127.0.0.1:1/announce")
    out.write_bytes(lt.bencode(ct.generate()))


def _seed_session(src: Path, tfile: Path):
    """Session whose torrent already contains the complete file."""
    import libtorrent as lt

    ses = lt.session({
        "listen_interfaces": "127.0.0.1:0",
        "enable_dht": False, "enable_lsd": False,
        "enable_upnp": False, "enable_natpmp": False,
    })
    ti = lt.torrent_info(lt.bdecode(tfile.read_bytes()))
    h = ses.add_torrent(ti, str(src.parent))
    deadline = time.time() + 30
    while time.time() < deadline:
        if h.status().is_seeding:
            break
        st = h.status()
        if st.state == lt.torrent_status.downloading and st.progress == 0:
            h.force_recheck()
        time.sleep(0.2)
    assert h.status().is_seeding, "seeder failed to verify file"
    return ses, h


def _wait_media(db: Database, mid: int, pred, timeout: float = 60.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = {r["id"]: r for r in db.media_all()}
        row = rows.get(mid)
        if row and pred(row):
            return row
        time.sleep(0.3)
    rows = {r["id"]: r for r in db.media_all()}
    raise AssertionError(f"media {mid} never matched: {rows.get(mid)}")


def _tmpdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="swiftdl-media-"))


# ---------------------------------------------------------------------------
# classification
# ---------------------------------------------------------------------------
def test_classify_url():
    assert classify_url("magnet:?xt=urn:btih:0123&dn=x") == "torrent"
    assert classify_url("https://example.com/file.torrent") == "torrent"
    assert classify_url("https://www.youtube.com/watch?v=abc") == "video"
    assert classify_url("https://youtu.be/abc") == "video"
    assert classify_url("https://m.youtube.com/shorts/xyz") == "video"
    assert classify_url("https://vimeo.com/12345") == "video"
    assert classify_url("https://example.com/a.zip") == "download"
    assert classify_url("/data/local/file.torrent") == "torrent"


def test_err_of_platform_quirks():
    """error_code is always truthy and code 0 reads differently per OS."""
    from swiftdl.torrent import _err_of

    class EC:
        def __init__(self, v: int, m: str):
            self._v, self._m = v, m

        def value(self) -> int:
            return self._v

        def message(self) -> str:
            return self._m

    # unset code 0: POSIX says "Success", Windows says "..." - both no error
    assert _err_of(EC(0, "Success")) == ""
    assert _err_of(EC(0, "The operation completed successfully")) == ""
    # a real error passes through
    assert _err_of(EC(2, "No such file or directory")) == "No such file or directory"
    # exotic objects must never break the polling loop
    assert _err_of(None) == ""
    assert _err_of(object()) == ""


# ---------------------------------------------------------------------------
# torrent manager (offline, local seeder)
# ---------------------------------------------------------------------------
def test_torrent_file_download():
    from swiftdl.torrent import AVAILABLE, TorrentManager

    if not AVAILABLE:
        pytest.skip("libtorrent not installed")
    tmp = _tmpdir()
    seed_dir = tmp / "seed"
    seed_dir.mkdir()
    src, payload = _make_payload(seed_dir)
    tfile = tmp / "payload.torrent"
    _make_torrent(src, tfile)
    ses_seed, _h = _seed_session(src, tfile)
    seed_port = ses_seed.listen_port()

    db = Database(tmp / "t.db")
    events: list[tuple] = []
    mgr = TorrentManager(
        db, on_event=lambda k, j, e: events.append((k, j, e)),
        listen_interfaces="127.0.0.1:0",
    )
    mgr.start()
    try:
        out_dir = tmp / "out"
        jid = mgr.add(str(tfile), str(out_dir))
        mgr.connect_peer(jid, "127.0.0.1", seed_port)
        row = _wait_media(
            db, jid, lambda r: r["status"] in ("completed", "error"), 60
        )
        assert row["status"] == "completed", row["error"]
        out = Path(row["save_path"])
        assert out.exists(), row["save_path"]
        assert hashlib.sha256(out.read_bytes()).digest() == hashlib.sha256(payload).digest()

        snap = {s["id"]: s for s in mgr.snapshot()}
        assert jid in snap and snap[jid]["status"] == "completed"
        assert any(k == "media_completed" for k, _, _ in events)

        # remove (keep file), then again deleting the file
        mgr.remove(jid, delete_file=False)
        assert out.exists()
        jid2 = mgr.add(str(tfile), str(tmp / "out2"))
        mgr.connect_peer(jid2, "127.0.0.1", seed_port)
        _wait_media(db, jid2, lambda r: r["status"] == "completed", 60)
        mgr.remove(jid2, delete_file=True)
        assert not any(r["id"] == jid2 for r in db.media_all("torrent"))
    finally:
        mgr.stop()
        db.close()
        shutil.rmtree(tmp, ignore_errors=True)


def test_torrent_magnet_with_peer_injection():
    from swiftdl.torrent import AVAILABLE, TorrentManager

    if not AVAILABLE:
        pytest.skip("libtorrent not installed")
    tmp = _tmpdir()
    seed_dir = tmp / "seed"
    seed_dir.mkdir()
    src, payload = _make_payload(seed_dir)
    tfile = tmp / "payload.torrent"
    _make_torrent(src, tfile)
    ses_seed, _h = _seed_session(src, tfile)
    port = ses_seed.listen_port()

    db = Database(tmp / "t.db")
    mgr = TorrentManager(
        db, on_event=lambda k, j, e: None,
        listen_interfaces="127.0.0.1:0",
    )
    mgr.start()
    try:
        import libtorrent as lt

        info = lt.torrent_info(lt.bdecode(tfile.read_bytes()))
        magnet = (
            f"magnet:?xt=urn:btih:{str(info.info_hashes().v1)}"
            "&dn=payload.bin"
        )
        jid = mgr.add(magnet, str(tmp / "out"))
        mgr.connect_peer(jid, "127.0.0.1", port)
        row = _wait_media(db, jid, lambda r: r["status"] in ("completed", "error"), 90)
        assert row["status"] == "completed", row["error"]
        out = Path(row["save_path"])
        assert out.exists()
        assert hashlib.sha256(out.read_bytes()).digest() == hashlib.sha256(payload).digest()
    finally:
        mgr.stop()
        db.close()
        shutil.rmtree(tmp, ignore_errors=True)


def test_torrent_pause_resume_remove():
    from swiftdl.torrent import AVAILABLE, TorrentManager

    if not AVAILABLE:
        pytest.skip("libtorrent not installed")
    tmp = _tmpdir()
    db = Database(tmp / "t.db")
    mgr = TorrentManager(db, listen_interfaces="127.0.0.1:0")
    mgr.start()
    try:
        # a magnet with no reachable peers: deterministic idle state
        jid = mgr.add(
            "magnet:?xt=urn:btih:" + "ab" * 20 + "&dn=idle-test",
            str(tmp / "out"),
        )
        _wait_media(db, jid, lambda r: r["status"] in ("downloading", "queued"), 30)
        mgr.pause(jid)
        row = _wait_media(db, jid, lambda r: r["status"] == "paused", 15)
        assert row["status"] == "paused"
        mgr.resume(jid)
        row = _wait_media(db, jid, lambda r: r["status"] in ("queued", "downloading"), 15)
        assert row["status"] in ("queued", "downloading")
        mgr.cancel(jid)
        row = _wait_media(db, jid, lambda r: r["status"] == "canceled", 15)
        assert row["status"] == "canceled"
        mgr.remove(jid, delete_file=False)
        assert not any(r["id"] == jid for r in db.media_all("torrent"))
    finally:
        mgr.stop()
        db.close()
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# video manager (needs internet)
# ---------------------------------------------------------------------------
def test_video_probe():
    from swiftdl.video import AVAILABLE, VideoManager

    if not AVAILABLE:
        pytest.skip("yt-dlp not installed")
    tmp = _tmpdir()
    db = Database(tmp / "v.db")
    mgr = VideoManager(db)
    try:
        info = mgr.probe(YOUTUBE_URL)
        assert info["title"], info
        assert info["formats"], "no formats returned"
        kinds = {f["kind"] for f in info["formats"]}
        assert "audio" in kinds, kinds
        assert info["duration"] and info["duration"] > 0
    finally:
        db.close()
        shutil.rmtree(tmp, ignore_errors=True)


def test_video_download_audio():
    from swiftdl.video import AVAILABLE, VideoManager

    if not AVAILABLE:
        pytest.skip("yt-dlp not installed")
    tmp = _tmpdir()
    db = Database(tmp / "v.db")
    mgr = VideoManager(db, on_event=lambda k, j, e: None)
    mgr.start()
    try:
        jid = mgr.add(YOUTUBE_URL, "ba/b", str(tmp / "out"))
        row = _wait_media(db, jid, lambda r: r["status"] in ("completed", "error"), 180)
        assert row["status"] == "completed", row["error"]
        out = Path(row["save_path"])
        assert out.exists(), row["save_path"]
        assert out.stat().st_size > 100_000, out.stat().st_size
        snap = {s["id"]: s for s in mgr.snapshot()}
        assert snap[jid]["progress"] == 1.0

        mgr.remove(jid, delete_file=True)
        assert not out.exists()
        assert not any(r["id"] == jid for r in db.media_all("video"))
    finally:
        mgr.stop()
        db.close()
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------
def test_api_media_endpoints():
    import asyncio
    import http.client
    import json

    from swiftdl.config import Config, Settings
    from swiftdl.engine import DownloadEngine
    from swiftdl.server import ApiServer
    from swiftdl.torrent import AVAILABLE as TORRENT_OK
    from swiftdl.torrent import TorrentManager

    if not TORRENT_OK:
        pytest.skip("libtorrent not installed")
    tmp = _tmpdir()
    seed_dir = tmp / "seed"
    seed_dir.mkdir()
    src, _payload = _make_payload(seed_dir, 512 * 1024)
    tfile = tmp / "payload.torrent"
    _make_torrent(src, tfile)
    ses_seed, _h = _seed_session(src, tfile)
    seed_port = ses_seed.listen_port()

    cfg = Config.__new__(Config)
    cfg.settings = Settings(download_dir=str(tmp), connections=4, max_jobs=3,
                            api_port=51991, api_token="media-token")
    cfg.path = tmp / "settings.json"
    db = Database(tmp / "api.db")
    eng = DownloadEngine(cfg, db)
    eng.start()
    tm = TorrentManager(db, listen_interfaces="127.0.0.1:0")
    tm.start()
    srv = ApiServer(eng, cfg.settings.api_token, torrent=tm, video=None)
    port = asyncio.run_coroutine_threadsafe(
        srv.start(cfg.settings.api_port), eng.loop
    ).result(10)

    def call(method: str, path: str, payload: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        body = json.dumps(payload) if payload is not None else None
        conn.request(method, path, body=body, headers={
            "X-SwiftDL-Token": cfg.settings.api_token,
            "Content-Type": "application/json",
        })
        resp = conn.getresponse()
        data = json.loads(resp.read().decode() or "{}")
        conn.close()
        return resp.status, data

    try:
        # add a torrent through the API (local .torrent path)
        st, resp = call("POST", "/api/add",
                        {"url": str(tfile), "kind": "torrent", "dir": str(tmp / "out")})
        assert st == 200 and resp.get("ok"), resp
        assert resp.get("kind") == "torrent"
        mid = resp["id"]
        tm.connect_peer(mid, "127.0.0.1", seed_port)

        # it shows up in the unified media list
        deadline = time.time() + 60
        row = None
        while time.time() < deadline:
            st, resp = call("GET", "/api/media")
            assert st == 200 and resp.get("ok"), resp
            row = next((j for j in resp["jobs"] if j["id"] == mid), None)
            if row and row["status"] == "completed":
                break
            time.sleep(0.5)
        assert row and row["status"] == "completed", row

        # pause/resume/cancel/remove dispatch through /api/command
        st, resp = call("POST", "/api/command",
                        {"action": "pause", "kind": "torrent", "id": mid})
        assert st == 200 and resp.get("ok"), resp
        st, resp = call("POST", "/api/command",
                        {"action": "resume", "kind": "torrent", "id": mid})
        assert st == 200 and resp.get("ok"), resp
        st, resp = call("POST", "/api/command",
                        {"action": "remove", "kind": "torrent", "id": mid,
                         "delete_file": True})
        assert st == 200 and resp.get("ok"), resp
        st, resp = call("GET", "/api/media")
        assert not any(j["id"] == mid for j in resp["jobs"])

        # unknown action still reports an error
        st, resp = call("POST", "/api/command",
                        {"action": "teleport", "kind": "torrent", "id": mid})
        assert st == 400 and not resp.get("ok"), resp
    finally:
        asyncio.run_coroutine_threadsafe(srv.stop(), eng.loop).result(5)
        tm.stop()
        eng.stop()
        db.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
