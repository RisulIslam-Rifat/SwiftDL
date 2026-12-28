"""BitTorrent support via libtorrent (optional dependency).

The manager owns a dedicated thread with a private libtorrent session and
mirrors the download engine's public surface (add / pause / resume / cancel /
remove / snapshot) so the UI and API can treat both kinds of jobs alike.

If libtorrent is not installed, ``AVAILABLE`` is False and every entry point
degrades with a clear error instead of crashing the app.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .db import Database
from .utils import DownloadError, sanitize_filename, unique_path

log = logging.getLogger("swiftdl.torrent")

try:
    import libtorrent as lt  # type: ignore

    AVAILABLE = True
except Exception:  # noqa: BLE001 - optional dependency
    lt = None  # type: ignore
    AVAILABLE = False

POLL_INTERVAL = 0.5
DB_FLUSH = 2.0
FETCH_TIMEOUT = 15.0


def _state_sets() -> dict[str, set]:
    """libtorrent torrent_status.state groupings (needs libtorrent present)."""
    ts = lt.torrent_status
    return {
        "checking": {
            ts.queued_for_checking, ts.checking_files,
            ts.checking_resume_data, ts.allocating,
        },
        "metadata": {ts.downloading_metadata},
        "downloading": {ts.downloading, ts.finished},
        "seeding": {ts.seeding},
    }


def _err_of(ec: Any) -> str:
    """Error text of a libtorrent error_code, or '' when it is unset.

    error_code has no ``__bool__`` (it is always truthy) and ``message()``
    for code 0 is platform-dependent ("The operation completed successfully"
    on Windows, "Success" on POSIX), so only the numeric value is reliable.
    """
    try:
        if ec is not None and ec.value() != 0:
            return str(ec.message())
    except Exception:  # noqa: BLE001 - never let diagnostics break polling
        return ""
    return ""


class TorrentManager:
    def __init__(
        self,
        db: Database,
        on_event: Callable[[str, int, dict], None] | None = None,
        listen_interfaces: str = "0.0.0.0:6881,[::]:6881",
    ):
        if not AVAILABLE:
            raise RuntimeError("libtorrent is not installed")
        self.db = db
        self._states = _state_sets()
        self.on_event = on_event or (lambda kind, jid, extra: None)
        self._lock = threading.RLock()
        self._items: dict[int, dict[str, Any]] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._session: Any = None
        self._listen = listen_interfaces
        self._speed_limit = 0  # kB/s, 0 = unlimited

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        self._session = lt.session({
            "listen_interfaces": self._listen,
            "enable_dht": True,
            "enable_lsd": True,
            "enable_upnp": True,
            "enable_natpmp": True,
        })
        self._restore()
        self._thread = threading.Thread(
            target=self._run, name="torrent-mgr", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(5)
            self._thread = None
        self._session = None

    def reconfigure(self, speed_limit_kbps: int = 0) -> None:
        with self._lock:
            self._speed_limit = int(speed_limit_kbps or 0)
            if self._session is not None:
                # libtorrent: -1 = unlimited
                limit = self._speed_limit * 1024 if self._speed_limit > 0 else -1
                try:
                    self._session.set_download_limit(limit)
                except Exception:  # noqa: BLE001
                    pass

    def _restore(self) -> None:
        """Re-attach persisted torrents (data files stay on disk)."""
        for row in self.db.media_all("torrent"):
            status = row["status"]
            if status in ("completed", "canceled", "error"):
                continue  # history only; resume() re-attaches on demand
            try:
                self._add_row(
                    row["id"], row["target"], row["save_path"] or self._default_dir(row),
                    paused=(status == "paused"),
                    seed=bool(row["extra"].get("seed")),
                    restore=True,
                )
            except Exception as e:  # noqa: BLE001 - keep restoring the rest
                log.warning("restore torrent %s failed: %s", row["id"], e)
                self.db.media_update(row["id"], status="error", error=str(e))

    def _default_dir(self, row: dict) -> str:
        p = Path(row["save_path"]) if row["save_path"] else None
        if p and p.parent.exists():
            return str(p.parent)
        return str(Path.home() / "Downloads")

    # -- public API ------------------------------------------------------
    def add(
        self,
        target: str,
        save_dir: str,
        seed: bool = False,
        paused: bool = False,
    ) -> int:
        """Add a magnet link, .torrent URL or local .torrent file.

        Blocking (may fetch a .torrent over HTTP) - callers off the GUI
        thread should run this in an executor.
        """
        if not AVAILABLE:
            raise DownloadError("BitTorrent support is not installed (libtorrent missing)")
        target = (target or "").strip()
        if not target:
            raise DownloadError("empty torrent target")
        Path(save_dir).mkdir(parents=True, exist_ok=True)
        with self._lock:
            jid = self.db.media_add(
                kind="torrent", target=target, save_path=save_dir,
                status="queued", extra={"seed": bool(seed)},
            )
        try:
            self._add_row(jid, target, save_dir, seed=seed, paused=paused)
        except Exception as e:
            with self._lock:
                self.db.media_update(jid, status="error", error=str(e))
            self.on_event("media_error", jid, {"kind": "torrent", "error": str(e)})
            raise DownloadError(str(e)) from e
        self.on_event("media_added", jid, {"kind": "torrent"})
        return jid

    def pause(self, jid: int) -> None:
        with self._lock:
            item = self._items.get(jid)
            if item and item["handle"] is not None:
                item["handle"].pause()
                item["status"] = "paused"
                item["_dirty"] = True
                self.db.media_update(jid, status="paused", speed=0, eta=None)
            else:
                self.db.media_update(jid, status="paused")
                row = self._row_of(jid)
                if row:
                    row["status"] = "paused"
        self.on_event("media_state", jid, {"kind": "torrent", "status": "paused"})

    def resume(self, jid: int) -> None:
        with self._lock:
            item = self._items.get(jid)
            if item is None:
                row = self.db.media_all("torrent")
                row = next((r for r in row if r["id"] == jid), None)
                if not row:
                    return
                # re-attach (data on disk gets re-checked)
                try:
                    self._add_row(
                        jid, row["target"],
                        row["save_path"] or self._default_dir(row),
                        paused=False, seed=bool(row["extra"].get("seed")),
                        restore=True,
                    )
                except Exception as e:  # noqa: BLE001
                    self.db.media_update(jid, status="error", error=str(e))
                    self.on_event("media_error", jid, {"kind": "torrent", "error": str(e)})
                    return
                self.db.media_update(jid, status="queued", error="")
                return
            if item["handle"] is None:
                # was canceled: re-add from stored target
                try:
                    self._add_row(
                        jid, item["target"], item["save_dir"],
                        paused=False, seed=item["seed"], restore=True,
                    )
                except Exception as e:  # noqa: BLE001
                    self.db.media_update(jid, status="error", error=str(e))
                    return
                self.db.media_update(jid, status="queued", error="")
                item["status"] = "queued"
                item["_dirty"] = True
                return
            item["handle"].resume()
            item["status"] = "queued"
            item["_dirty"] = True
            self.db.media_update(jid, status="queued", error="")

    def cancel(self, jid: int) -> None:
        with self._lock:
            item = self._items.get(jid)
            if item and item["handle"] is not None:
                # keep partial data on disk; resume() re-attaches later
                try:
                    self._session.remove_torrent(item["handle"])
                except Exception:  # noqa: BLE001
                    pass
                item["handle"] = None
            if item:
                item["status"] = "canceled"
                item["_dirty"] = True
            self.db.media_update(jid, status="canceled")
            self.on_event("media_state", jid, {"kind": "torrent", "status": "canceled"})

    def remove(self, jid: int, delete_file: bool = False) -> None:
        with self._lock:
            item = self._items.pop(jid, None)
            if item and item["handle"] is not None:
                try:
                    if delete_file:
                        self._session.remove_torrent(
                            item["handle"], lt.options_t.delete_files
                        )
                    else:
                        self._session.remove_torrent(item["handle"])
                except Exception:  # noqa: BLE001
                    pass
            save_path = item["save_path"] if item else ""
            if not save_path and delete_file:
                rows = self.db.media_all("torrent")
                r = next((x for x in rows if x["id"] == jid), None)
                save_path = r["save_path"] if r else ""
            self.db.media_delete(jid)
            if delete_file and save_path:
                self._delete_path(save_path)
        self.on_event("media_removed", jid, {"kind": "torrent"})

    @staticmethod
    def _delete_path(p: str) -> None:
        try:
            path = Path(p)
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.exists():
                path.unlink()
        except OSError:
            pass

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for jid, item in sorted(self._items.items()):
                out.append({
                    "id": jid,
                    "kind": "torrent",
                    "url": item["target"],
                    "filename": item["title"] or item["target"][:80],
                    "save_path": item["save_path"],
                    "total": item["total"],
                    "downloaded": item["downloaded"],
                    "status": item["status"],
                    "progress": item["progress"],
                    "speed": item["speed"],
                    "eta": item["eta"],
                    "conns": 0,
                    "seeds": item["seeds"],
                    "peers": item["peers"],
                    "error": item["error"],
                    "created": item["created"],
                })
            # rows that are history-only (completed/canceled/error and not in
            # the session) still belong in the list
            have = set(out_ids := {o["id"] for o in out})
            for row in self.db.media_all("torrent"):
                if row["id"] in have:
                    continue
                out.append({
                    "id": row["id"],
                    "kind": "torrent",
                    "url": row["target"],
                    "filename": row["title"] or row["target"][:80],
                    "save_path": row["save_path"],
                    "total": row["total"],
                    "downloaded": row["downloaded"],
                    "status": row["status"],
                    "progress": row["progress"],
                    "speed": 0.0,
                    "eta": None,
                    "conns": 0,
                    "seeds": 0,
                    "peers": 0,
                    "error": row["error"],
                    "created": row["created"],
                })
            return out

    def connect_peer(self, jid: int, host: str, port: int) -> None:
        """Inject a peer manually (used by tests; harmless otherwise)."""
        with self._lock:
            item = self._items.get(jid)
            if item and item["handle"] is not None:
                item["handle"].connect_peer((host, port))

    def listen_port(self) -> int:
        return self._session.listen_port() if self._session else 0

    # -- internals -------------------------------------------------------
    def _row_of(self, jid: int) -> dict | None:
        for r in self.db.media_all("torrent"):
            if r["id"] == jid:
                return r
        return None

    def _fetch_torrent_bytes(self, target: str) -> bytes:
        if target.startswith(("http://", "https://")):
            req = urllib.request.Request(
                target, headers={"User-Agent": "Mozilla/5.0 SwiftDL"}
            )
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
                data = resp.read(8 * 1024 * 1024 + 1)
            if len(data) > 8 * 1024 * 1024:
                raise DownloadError("torrent file too large (>8 MB)")
            return data
        path = Path(target)
        if path.exists():
            return path.read_bytes()
        raise DownloadError(f"torrent not found: {target}")

    def _add_row(
        self, jid: int, target: str, save_dir: str,
        *, seed: bool = False, paused: bool = False, restore: bool = False,
    ) -> None:
        """Attach a torrent to the session for an existing media row."""
        with self._lock:
            if target.lower().startswith("magnet:"):
                atp = lt.parse_magnet_uri(target)
                atp.save_path = save_dir
                title = sanitize_filename(atp.name) if atp.name else ""
                handle = self._session.add_torrent(atp)
                ti = None
            else:
                raw = self._fetch_torrent_bytes(target)
                ti = lt.torrent_info(lt.bdecode(raw))
                title = sanitize_filename(ti.name())
                # avoid clobbering an existing single-file download
                if ti.num_files() == 1:
                    final = Path(save_dir) / ti.name()
                    if final.exists():
                        unique = unique_path(final)
                        if unique != final:
                            ti.rename_file(0, unique.name)
                            title = unique.name
                handle = self._session.add_torrent(ti, save_dir)

            if paused:
                handle.pause()
            if self._speed_limit > 0:
                try:
                    handle.set_download_limit(self._speed_limit * 1024)
                except Exception:  # noqa: BLE001
                    pass

            # full destination path (file for single-file, dir for multi-file)
            if ti is not None and ti.num_files() == 1:
                save_path = str(Path(save_dir) / ti.file_at(0).path)
            elif ti is not None:
                save_path = str(Path(save_dir) / ti.name())
            else:
                save_path = str(Path(save_dir) / (title or "torrent-download"))

            item = {
                "id": jid, "handle": handle, "target": target,
                "save_dir": save_dir, "save_path": save_path,
                "title": title, "seed": seed,
                "status": "paused" if paused else "queued",
                "progress": 0.0, "downloaded": 0, "total": 0,
                "speed": 0.0, "eta": None, "seeds": 0, "peers": 0,
                "error": "", "created": time.time(),
                "_last_flush": 0.0, "_dirty": False,
            }
            self._items[jid] = item
            fields = {"status": item["status"], "title": title, "save_path": save_path}
            if not restore:
                fields["created"] = item["created"]
            self.db.media_update(jid, **fields)

    def _emit(self, kind: str, jid: int, extra: dict) -> None:
        extra = dict(extra)
        extra.setdefault("kind", "torrent")
        try:
            self.on_event(kind, jid, extra)
        except Exception:  # noqa: BLE001 - listeners must not break the loop
            pass

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._poll()
            except Exception as e:  # noqa: BLE001
                log.exception("torrent poll failed: %s", e)
            self._stop.wait(POLL_INTERVAL)

    def _poll(self) -> None:
        to_detach: list[tuple[dict, bool]] = []  # (item, delete_files)
        with self._lock:
            for jid, item in list(self._items.items()):
                handle = item["handle"]
                if handle is None:
                    continue
                try:
                    st = handle.status()
                except Exception:  # noqa: BLE001 - handle died
                    item["handle"] = None
                    continue

                err = _err_of(st.errc)

                # metadata arrived: learn the real name
                if not item["title"] and st.name:
                    item["title"] = sanitize_filename(st.name)
                    if ti_name := item["title"]:
                        final = Path(item["save_dir"]) / ti_name
                        item["save_path"] = str(final)
                        self.db.media_update(jid, title=ti_name, save_path=str(final))

                total = int(st.total_wanted or 0)
                done = int(st.total_wanted_done or 0)
                progress = float(st.progress or 0.0)
                speed = float(st.download_rate or 0.0)
                eta = int((total - done) / speed) if speed > 0 and total > done else None

                prev = item["status"]
                st_sets = self._states
                if err:
                    status = "error"
                elif st.paused:
                    status = "paused"
                elif st.state in st_sets["checking"]:
                    status = "queued"
                elif progress >= 1.0 or st.state in st_sets["seeding"]:
                    status = "seeding" if item["seed"] else "completed"
                elif st.state in st_sets["metadata"] or st.state in st_sets["downloading"]:
                    status = "downloading"
                else:
                    status = "queued"

                item.update(
                    status=status, progress=progress, downloaded=done,
                    total=total, speed=speed, eta=eta,
                    seeds=int(st.num_seeds or 0), peers=int(st.num_peers or 0),
                    error=err, _dirty=True,
                )

                if status != prev:
                    self.db.media_update(
                        jid, status=status, progress=progress,
                        downloaded=done, total=total, speed=speed, eta=eta,
                        error=err,
                    )
                    item["_last_flush"] = time.time()
                    if status == "completed" and prev not in ("completed", "seeding"):
                        self._emit("media_completed", jid,
                                   {"filename": item["title"], "save_path": item["save_path"]})
                        if not item["seed"]:
                            to_detach.append((item, False))
                    elif status == "error" and prev != "error":
                        self._emit("media_error", jid, {"error": err})
                    else:
                        self._emit("media_state", jid, {"status": status})
                elif status == "downloading" and time.time() - item["_last_flush"] > DB_FLUSH:
                    self.db.media_update(
                        jid, progress=progress, downloaded=done,
                        total=total, speed=speed, eta=eta,
                    )
                    item["_last_flush"] = time.time()

        # completed downloads stop seeding (leave the session, keep files)
        for item, _delete in to_detach:
            with self._lock:
                if item.get("handle") is not None:
                    try:
                        self._session.remove_torrent(item["handle"])
                    except Exception:  # noqa: BLE001
                        pass
                    item["handle"] = None
