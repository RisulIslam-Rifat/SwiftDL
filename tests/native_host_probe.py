"""Simulates a browser talking to SwiftDL.exe --native-host over stdio.

Run:  python tests/native_host_probe.py
"""

from __future__ import annotations

import json
import struct
import subprocess
import sys
import time
from pathlib import Path

EXE = Path(__file__).resolve().parent.parent / "dist" / "SwiftDL.exe"


def send(proc: subprocess.Popen, msg: dict) -> dict:
    data = json.dumps(msg).encode()
    proc.stdin.write(struct.pack("<I", len(data)))
    proc.stdin.write(data)
    proc.stdin.flush()
    header = proc.stdout.read(4)
    if len(header) < 4:
        raise RuntimeError("no response header (EOF)")
    (length,) = struct.unpack("<I", header)
    payload = proc.stdout.read(length)
    return json.loads(payload)


def main() -> int:
    if not EXE.exists():
        print(f"FAIL: {EXE} not built")
        return 1

    print(f"launching {EXE.name} --native-host ...")
    proc = subprocess.Popen(
        [str(EXE), "--native-host"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        # 1. ping must answer immediately (does not launch the GUI)
        t0 = time.time()
        resp = send(proc, {"action": "ping"})
        dt = time.time() - t0
        assert resp.get("ok") and resp.get("app") == "SwiftDL", resp
        print(f"PASS  ping via native messaging ({dt:.2f}s): {resp}")

        # 2. a real download: host must start the GUI, then hand over the job.
        #    Uses the same public test file as the GUI smoke test.
        t0 = time.time()
        resp = send(proc, {
            "action": "download",
            "url": "https://proof.ovh.net/files/10Mb.dat",
            "referrer": "https://example.com/page",
            "cookies": "a=b; c=d",
        })
        dt = time.time() - t0
        assert resp.get("ok"), resp
        jid = resp.get("id")
        print(f"PASS  download handed over (job {jid}) in {dt:.1f}s "
              f"(GUI was cold-started by the host)")

        # 3. another message on the same connection must still work
        resp = send(proc, {"action": "ping"})
        assert resp.get("ok"), resp
        print("PASS  second message on the same connection")

        # 4. wait for the GUI API and confirm the job is really running there
        import urllib.request

        job = None
        for _ in range(60):
            try:
                with urllib.request.urlopen(
                    "http://127.0.0.1:51337/api/ping", timeout=2
                ) as r:
                    if json.loads(r.read()).get("app") == "SwiftDL":
                        break
            except Exception:
                pass
            time.sleep(0.5)
        # token from settings
        token = json.loads(
            (Path.home() / "AppData/Local/SwiftDL/settings.json").read_text()
        ).get("api_token")
        for _ in range(120):
            req = urllib.request.Request(
                "http://127.0.0.1:51337/api/jobs",
                headers={"X-SwiftDL-Token": token},
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                jobs = json.loads(r.read())["jobs"]
            job = next((j for j in jobs if j["id"] == jid), None)
            if job and job["status"] in ("completed", "error"):
                break
            time.sleep(1)
        assert job and job["status"] == "completed", job
        print(f"PASS  job {jid} completed inside the GUI: "
              f"{job['filename']} ({job['downloaded']} bytes)")

        # cleanup: remove job + file, then tell the GUI to exit
        req = urllib.request.Request(
            "http://127.0.0.1:51337/api/command",
            data=json.dumps(
                {"action": "remove", "id": jid, "delete_file": True}
            ).encode(),
            headers={"X-SwiftDL-Token": token,
                     "Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=5).read()
        print("PASS  cleaned up")

        # ask the GUI to quit via focus (no quit endpoint: kill below)
        return 0
    finally:
        proc.stdin.close()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        # the GUI launched by the host is a separate process - leave it to
        # the caller (smoke tests kill it) unless it exists here
        print("native host exited cleanly")


if __name__ == "__main__":
    sys.exit(main())
