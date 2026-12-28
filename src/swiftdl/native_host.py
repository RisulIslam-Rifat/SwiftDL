"""Native messaging host - the bridge between browser extensions and SwiftDL.

Launched by Chrome/Edge/Firefox as ``SwiftDL.exe --native-host``.  Speaks the
native messaging protocol (4-byte little-endian length + JSON) on stdin/stdout
and forwards every message to the local API of the running SwiftDL instance,
starting the GUI first if it is not running.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .config import Config, is_frozen

log = logging.getLogger("swiftdl.nativehost")

PING_TIMEOUT = 1.0
LAUNCH_WAIT = 25.0          # seconds to wait for a freshly started GUI


# --------------------------------------------------------------------------
# native messaging framing
# --------------------------------------------------------------------------

def read_message(stream) -> dict[str, Any] | None:
    """Read one length-prefixed JSON message; None on EOF."""
    header = stream.read(4)
    if len(header) < 4:
        return None
    (length,) = struct.unpack("<I", header)
    if length > 64 * 1024 * 1024:
        return None
    payload = b""
    while len(payload) < length:
        chunk = stream.read(length - len(payload))
        if not chunk:
            return None
        payload += chunk
    try:
        return json.loads(payload.decode("utf-8"))
    except Exception:
        return None


def write_message(stream, obj: dict[str, Any]) -> None:
    data = json.dumps(obj).encode("utf-8")
    stream.write(struct.pack("<I", len(data)))
    stream.write(data)
    stream.flush()


# --------------------------------------------------------------------------
# talking to the running app
# --------------------------------------------------------------------------

def _request(cfg: Config, method: str, path: str, body: dict | None = None,
             timeout: float = 5.0) -> dict[str, Any] | None:
    """Tiny stdlib HTTP client (fast startup, no aiohttp import cost)."""
    conn = http.client.HTTPConnection("127.0.0.1", cfg.s.api_port, timeout=timeout)
    try:
        headers = {"X-SwiftDL-Token": cfg.s.api_token}
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        if not raw:
            return None
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def ping(cfg: Config, timeout: float = PING_TIMEOUT) -> dict[str, Any] | None:
    conn = http.client.HTTPConnection("127.0.0.1", cfg.s.api_port, timeout=timeout)
    try:
        conn.request("GET", "/api/ping")
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        if data.get("app") == "SwiftDL":
            return data
        return None
    except Exception:
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def launch_app(cfg: Config) -> None:
    """Start the SwiftDL GUI in the background (detached)."""
    if is_frozen():
        cmd = [sys.executable]
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            )
            kwargs["close_fds"] = True
        else:
            kwargs["start_new_session"] = True
            kwargs["stdout"] = subprocess.DEVNULL
            kwargs["stderr"] = subprocess.DEVNULL
            kwargs["stdin"] = subprocess.DEVNULL
        subprocess.Popen(cmd, **kwargs)
    else:
        # development: pythonw when available so no console pops up
        exe = Path(sys.executable)
        pythonw = exe.with_name("pythonw.exe" if os.name == "nt" else "pythonw")
        interpreter = str(pythonw) if pythonw.exists() else sys.executable
        subprocess.Popen(
            [interpreter, "-m", "swiftdl"],
            cwd=str(Path(__file__).resolve().parent.parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=(os.name != "nt"),
        )


def ensure_app_running(cfg: Config) -> bool:
    """Ping the app; launch it and wait if it is not running."""
    if ping(cfg):
        return True
    launch_app(cfg)
    deadline = time.time() + LAUNCH_WAIT
    while time.time() < deadline:
        if ping(cfg, timeout=1.5):
            return True
        time.sleep(0.3)
    return False


# --------------------------------------------------------------------------
# message handling
# --------------------------------------------------------------------------

def handle_message(cfg: Config, msg: dict[str, Any]) -> dict[str, Any]:
    action = msg.get("action") or "download"

    if action == "ping":
        return {"ok": True, "app": "SwiftDL"}

    if action == "focus":
        if not ensure_app_running(cfg):
            return {"ok": False, "error": "SwiftDL is not running"}
        resp = _request(cfg, "POST", "/api/command", {"action": "focus"})
        return resp or {"ok": False, "error": "no response from SwiftDL"}

    # default: hand a download to the app
    url = (msg.get("url") or "").strip()
    if not url:
        return {"ok": False, "error": "no url"}

    if not ensure_app_running(cfg):
        return {
            "ok": False,
            "error": "SwiftDL is installed but not running and could not be started",
        }

    body: dict[str, Any] = {"url": url}
    for key in ("filename", "referrer", "referer", "cookies", "dir", "conns"):
        if msg.get(key):
            body[key] = msg[key]
    if isinstance(msg.get("headers"), dict):
        body["headers"] = msg["headers"]

    resp = _request(cfg, "POST", "/api/add", body, timeout=15)
    if resp is None:
        return {"ok": False, "error": "no response from SwiftDL"}
    return resp


def _binary_stdio() -> tuple | None:
    """Get (stdin, stdout) as binary streams.

    In a frozen windowed EXE ``sys.stdin``/``sys.stdout`` may be None even
    though the browser handed us pipes as standard handles, so fall back to
    the raw file descriptors.
    """
    stdin = getattr(sys.stdin, "buffer", None)
    stdout = getattr(sys.stdout, "buffer", None)
    if stdin is None:
        try:
            stdin = os.fdopen(os.dup(0), "rb", buffering=0)
        except Exception:
            stdin = None
    if stdout is None:
        try:
            stdout = os.fdopen(os.dup(1), "wb", buffering=0)
        except Exception:
            stdout = None
    if stdin is None or stdout is None:
        return None
    return stdin, stdout


def run() -> int:
    """Main loop: one message in, one response out, until stdin closes."""
    cfg = Config.load()
    streams = _binary_stdio()
    if streams is None:
        return 1
    stdin, stdout = streams
    try:
        while True:
            msg = read_message(stdin)
            if msg is None:
                break
            try:
                resp = handle_message(cfg, msg)
            except Exception as e:  # noqa: BLE001 - never crash the host
                resp = {"ok": False, "error": str(e)}
            try:
                write_message(stdout, resp)
            except Exception:
                break
    except Exception:
        return 1
    return 0
