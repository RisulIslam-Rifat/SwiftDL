"""Standalone repro of the selftest's offline torrent roundtrip (no Qt).

Used to reproduce CI failures on Linux/macOS outside a frozen build.

Run:  python tests/repro_torrent_roundtrip.py
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import time
import traceback
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
warnings.filterwarnings("ignore")


def main() -> int:
    from swiftdl.db import Database
    from swiftdl import torrent as _tm

    if not _tm.AVAILABLE:
        print("libtorrent not available")
        return 2

    import libtorrent as lt

    tdir = Path(tempfile.mkdtemp(prefix="swiftdl-repro-"))
    try:
        payload = hashlib.sha256(b"swiftdl").digest() * 32768   # 1 MB
        seed_dir = tdir / "seed"
        seed_dir.mkdir()
        (seed_dir / "payload.bin").write_bytes(payload)
        print("step: creating torrent ...")
        fs = lt.file_storage()
        fs.add_file("payload.bin", len(payload))
        ct = lt.create_torrent(fs, 16 * 1024)
        lt.set_piece_hashes(ct, str(seed_dir))
        ct.add_tracker("http://127.0.0.1:1/announce")
        tfile = tdir / "payload.torrent"
        tfile.write_bytes(lt.bencode(ct.generate()))
        print("step: starting seeder session ...")
        ses = lt.session({
            "listen_interfaces": "127.0.0.1:0",
            "enable_dht": False, "enable_lsd": False,
            "enable_upnp": False, "enable_natpmp": False,
        })
        ti = lt.torrent_info(lt.bdecode(tfile.read_bytes()))
        h_seed = ses.add_torrent(ti, str(seed_dir))
        deadline = time.time() + 30
        while time.time() < deadline and not h_seed.status().is_seeding:
            if h_seed.status().state == lt.torrent_status.downloading \
                    and h_seed.status().progress == 0:
                h_seed.force_recheck()
            time.sleep(0.2)
        print("step: seeder is_seeding =", h_seed.status().is_seeding)
        assert h_seed.status().is_seeding, "seeder not ready"

        print("step: starting TorrentManager ...")
        mdb = Database(tdir / "m.db")
        mgr = _tm.TorrentManager(mdb, listen_interfaces="127.0.0.1:0")
        mgr.start()
        try:
            print("step: manager.add(local .torrent) ...")
            jid = mgr.add(str(tfile), str(tdir / "out"))
            print("step: connect_peer ...")
            mgr.connect_peer(jid, "127.0.0.1", ses.listen_port())
            t0 = time.time()
            row = None
            while time.time() - t0 < 60:
                row = next(
                    (r for r in mdb.media_all("torrent") if r["id"] == jid), None)
                if row and row["status"] in ("completed", "error"):
                    break
                time.sleep(0.3)
            print("step: final row status =", row and row["status"],
                  "error =", row and row.get("error"))
            assert row and row["status"] == "completed", row and row.get("error")
            out = Path(row["save_path"])
            assert out.exists(), "torrent output missing"
            assert hashlib.sha256(out.read_bytes()).digest() \
                == hashlib.sha256(payload).digest(), "torrent sha256 mismatch"
            mgr.remove(jid, delete_file=True)
            print("PASS  torrent roundtrip (local seeder, sha256 ok)")
            return 0
        finally:
            mgr.stop()
            mdb.close()
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        print("FAIL  torrent roundtrip")
        return 1
    finally:
        shutil.rmtree(tdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
