"""Full local torrent e2e proof: seed a file, leech it over 127.0.0.1,
verify the bytes match.  Validates every libtorrent API the manager will use.

Run:  python tests/probe_torrent.py
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
import libtorrent as lt  # noqa: E402


def make_torrent(src_file: Path, out_torrent: Path) -> None:
    fs = lt.file_storage()
    fs.add_file(src_file.name, src_file.stat().st_size)
    ct = lt.create_torrent(fs, 16 * 1024)
    lt.set_piece_hashes(ct, str(src_file.parent))
    ct.add_tracker("http://127.0.0.1:1/announce")  # dummy, unused
    out_torrent.write_bytes(lt.bencode(ct.generate()))


def session() -> lt.session:
    return lt.session({
        "listen_interfaces": "127.0.0.1:0",
        "enable_dht": False,
        "enable_lsd": False,
        "enable_upnp": False,
        "enable_natpmp": False,
    })


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="swiftdl-torrent-"))
    try:
        # 1. create a 2 MB test file + its .torrent
        seed_dir = tmp / "seed"
        seed_dir.mkdir()
        payload = bytes(range(256)) * 8192  # 2 MB
        src = seed_dir / "payload.bin"
        src.write_bytes(payload)
        torrent_file = tmp / "payload.torrent"
        make_torrent(src, torrent_file)
        print(f"PASS  torrent created ({torrent_file.stat().st_size} bytes)")

        # 2. SEED: add torrent where the complete file already lives
        ses_a = session()
        ti_seed = lt.torrent_info(lt.bdecode(torrent_file.read_bytes()))
        h_seed = ses_a.add_torrent(ti_seed, str(seed_dir))
        port = ses_a.listen_port()
        print(f"PASS  seeder added, listening on 127.0.0.1:{port}")

        # wait until the seeder has checked the file and is seeding
        deadline = time.time() + 30
        while time.time() < deadline:
            st = h_seed.status()
            if st.is_seeding:
                break
            if st.state in (lt.torrent_status.checking_files,):
                time.sleep(0.2)
                continue
            # force a recheck if it went straight to downloading
            if st.state == lt.torrent_status.downloading and st.progress == 0:
                h_seed.force_recheck()
            time.sleep(0.2)
        st = h_seed.status()
        assert st.is_seeding, f"seeder not seeding: state={st.state} progress={st.progress}"
        print(f"PASS  seeder verified file and is seeding (progress={st.progress:.2f})")

        # 3. LEECH: same torrent into an empty dir, inject the seeder as peer
        leech_dir = tmp / "leech"
        leech_dir.mkdir()
        ses_b = session()
        ti_leech = lt.torrent_info(lt.bdecode(torrent_file.read_bytes()))
        h_leech = ses_b.add_torrent(ti_leech, str(leech_dir))
        h_leech.connect_peer(("127.0.0.1", port))
        print("PASS  leecher added, peer injected")

        # 4. wait for completion
        deadline = time.time() + 60
        last = -1.0
        while time.time() < deadline:
            st = h_leech.status()
            if st.progress != last:
                print(f"  ... progress {st.progress * 100:5.1f}%  "
                      f"peers={st.num_peers} dl={st.download_rate // 1024} KB/s")
                last = st.progress
            if st.is_seeding or st.progress >= 1.0:
                break
            if st.errc and st.errc.message() not in ("", "The operation completed successfully"):
                print(f"FAIL  leech error: {st.errc.message()}")
                return 1
            time.sleep(0.5)
        st = h_leech.status()
        assert st.progress >= 1.0, f"not complete: {st.progress}"
        print(f"PASS  download complete in-session (progress={st.progress:.2f})")

        # 5. verify bytes
        out = leech_dir / "payload.bin"
        assert out.exists(), "output file missing"
        got = out.read_bytes()
        assert hashlib.sha256(got).digest() == hashlib.sha256(payload).digest(), "hash mismatch"
        print(f"PASS  sha256 verified ({len(got)} bytes)")

        # 6. pause / resume on the leecher (API the manager uses)
        h_leech.pause()
        assert h_leech.status().paused
        h_leech.resume()
        assert not h_leech.status().paused
        print("PASS  pause/resume")

        # 7. remove with delete_files (the manager's delete path)
        ses_b.remove_torrent(h_leech, lt.options_t.delete_files)
        time.sleep(0.5)
        assert not out.exists(), "file not deleted by delete_files"
        print("PASS  remove with delete_files")

        print("\nALL TORRENT API CHECKS PASSED")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
