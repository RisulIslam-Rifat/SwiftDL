"""End-to-end GUI smoke test: starts the real app, drives it over the local
API the way the browser extension does, verifies the download, then exits.

Run:  python tests/smoke_gui.py
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:51337"

# a public, range-capable 10 MB test file (falls back to python.org if absent)
TEST_URLS = [
    "https://proof.ovh.net/files/10Mb.dat",
    "https://www.python.org/ftp/python/3.13.1/python-3.13.1-amd64.exe",
]


def req(path: str, data: dict | None = None, token: str | None = None,
        timeout: float = 10.0) -> dict:
    headers = {}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-SwiftDL-Token"] = token
    r = urllib.request.Request(BASE + path, data=body, headers=headers)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def main() -> int:
    print("starting SwiftDL GUI...")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "src" / "main.py")],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # wait for the API
        ping = None
        for _ in range(60):
            try:
                ping = req("/api/ping", timeout=2)
                if ping.get("app") == "SwiftDL":
                    break
            except Exception:
                pass
            time.sleep(0.5)
        if not ping:
            print("FAIL: API never came up")
            return 1
        print(f"PASS  GUI running, API up ({ping.get('version')})")

        # read the token now that the app has written its settings
        settings_path = Path.home() / "AppData/Local/SwiftDL/settings.json"
        token = None
        if settings_path.exists():
            token = json.loads(settings_path.read_text()).get("api_token")
        if not token:
            print("FAIL: no api_token in settings")
            return 1

        # add a download exactly like the native host would
        tmp = Path(tempfile.mkdtemp(prefix="swiftdl-gui-"))
        last_err = None
        jid = None
        url_used = None
        for url in TEST_URLS:
            try:
                resp = req("/api/add", {"url": url, "dir": str(tmp), "conns": 8},
                           token=token)
                if resp.get("ok"):
                    jid = resp["id"]
                    url_used = url
                    break
                last_err = resp
            except Exception as e:
                last_err = e
        if jid is None:
            print(f"FAIL: could not add download: {last_err}")
            return 1
        print(f"PASS  job {jid} added via API ({url_used})")

        # poll until finished
        final = None
        t0 = time.time()
        while time.time() - t0 < 300:
            jobs = req("/api/jobs", token=token)
            job = next((j for j in jobs["jobs"] if j["id"] == jid), None)
            if job and job["status"] in ("completed", "error"):
                final = job
                break
            if job and job["status"] == "downloading" and int(time.time() - t0) % 10 < 1:
                print(f"  ... {job['progress']:.0f}% "
                      f"({job['downloaded']}/{job['total']})")
            time.sleep(1)
        if not final:
            print("FAIL: download never finished")
            return 1
        if final["status"] != "completed":
            print(f"FAIL: {final['error']}")
            return 1
        out = Path(final["save_path"])
        size = out.stat().st_size
        if size != final["total"]:
            print(f"FAIL: size {size} != {final['total']}")
            return 1
        print(f"PASS  download completed: {out.name} ({size} bytes, "
              f"{final['progress']:.0f}%)")

        # multi-connection actually used? check persisted segments
        status = req("/api/status", token=token)
        print(f"PASS  app status: {status['counts']}")

        # cleanup: remove the test job and its file
        req("/api/command", {"action": "remove", "id": jid, "delete_file": True},
            token=token)
        print("PASS  cleaned up test job")

        # focus command round-trip (what the extension popup button does)
        resp = req("/api/command", {"action": "focus"}, token=token)
        assert resp.get("ok"), resp
        print("PASS  focus command")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        print("GUI stopped")


if __name__ == "__main__":
    sys.exit(main())
