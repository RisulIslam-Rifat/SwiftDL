"""SQLite persistence for download jobs.

The database may be touched from the GUI thread (startup restore) and from the
engine thread, so every method takes a lock.  In practice the engine owns it.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

# Columns that may be written through update_job().
_COLUMNS = {
    "url", "filename", "save_path", "total", "downloaded", "status",
    "segments", "headers", "referer", "etag", "last_modified",
    "conns", "error", "created", "updated", "auto_name",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    url           TEXT NOT NULL,
    filename      TEXT NOT NULL,
    save_path     TEXT NOT NULL,
    total         INTEGER NOT NULL DEFAULT -1,
    downloaded    INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'queued',
    segments      TEXT NOT NULL DEFAULT '[]',
    headers       TEXT NOT NULL DEFAULT '{}',
    referer       TEXT NOT NULL DEFAULT '',
    etag          TEXT NOT NULL DEFAULT '',
    last_modified TEXT NOT NULL DEFAULT '',
    conns         INTEGER NOT NULL DEFAULT 8,
    error         TEXT NOT NULL DEFAULT '',
    auto_name     INTEGER NOT NULL DEFAULT 1,
    created       REAL NOT NULL DEFAULT 0,
    updated       REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS media (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,               -- 'torrent' | 'video'
    target     TEXT NOT NULL,               -- magnet / .torrent url / webpage url
    title      TEXT NOT NULL DEFAULT '',
    save_path  TEXT NOT NULL DEFAULT '',
    format_id  TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'queued',
    progress   REAL NOT NULL DEFAULT 0,
    downloaded INTEGER NOT NULL DEFAULT 0,
    total      INTEGER NOT NULL DEFAULT 0,
    speed      REAL NOT NULL DEFAULT 0,
    eta        REAL,
    extra      TEXT NOT NULL DEFAULT '{}',  -- json: seed flag, format info, ...
    error      TEXT NOT NULL DEFAULT '',
    created    REAL NOT NULL DEFAULT 0,
    updated    REAL NOT NULL DEFAULT 0
);
"""

_MEDIA_COLUMNS = {
    "kind", "target", "title", "save_path", "format_id", "status",
    "progress", "downloaded", "total", "speed", "eta", "extra",
    "error", "created", "updated",
}


class Database:
    def __init__(self, path: Path | str):
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            for stmt in _SCHEMA.split(";"):
                if stmt.strip():
                    self._conn.execute(stmt)
            self._conn.commit()

    # -- reads ------------------------------------------------------------
    def load_all(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM downloads ORDER BY created ASC"
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["segments"] = json.loads(d.get("segments") or "[]")
            except Exception:
                d["segments"] = []
            try:
                d["headers"] = json.loads(d.get("headers") or "{}")
            except Exception:
                d["headers"] = {}
            out.append(d)
        return out

    # -- writes -----------------------------------------------------------
    def insert_job(
        self,
        *,
        url: str,
        filename: str,
        save_path: str,
        total: int = -1,
        downloaded: int = 0,
        status: str = "queued",
        segments: list | None = None,
        headers: dict | None = None,
        referer: str = "",
        conns: int = 8,
        auto_name: bool = True,
    ) -> int:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO downloads
                   (url, filename, save_path, total, downloaded, status,
                    segments, headers, referer, conns, auto_name, created, updated)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    url, filename, save_path, total, downloaded, status,
                    json.dumps(segments or []), json.dumps(headers or {}),
                    referer, conns, 1 if auto_name else 0, now, now,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def update_job(self, jid: int, **fields: Any) -> None:
        keys = [k for k in fields if k in _COLUMNS]
        if not keys:
            return
        fields = dict(fields)
        fields["updated"] = time.time()
        if "segments" in fields and not isinstance(fields["segments"], str):
            fields["segments"] = json.dumps(fields["segments"])
        if "headers" in fields and not isinstance(fields["headers"], str):
            fields["headers"] = json.dumps(fields["headers"])
        cols = ", ".join(f"{k}=?" for k in keys)
        vals = [fields[k] for k in keys]
        with self._lock:
            self._conn.execute(
                f"UPDATE downloads SET {cols} WHERE id=?", (*vals, jid)
            )
            self._conn.commit()

    def delete_job(self, jid: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM downloads WHERE id=?", (jid,))
            self._conn.commit()

    # -- media jobs (torrents / yt-dlp videos) ---------------------------
    def media_add(
        self,
        *,
        kind: str,
        target: str,
        title: str = "",
        save_path: str = "",
        format_id: str = "",
        status: str = "queued",
        extra: dict | None = None,
    ) -> int:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO media
                   (kind, target, title, save_path, format_id, status,
                    extra, created, updated)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    kind, target, title, save_path, format_id, status,
                    json.dumps(extra or {}), now, now,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def media_update(self, mid: int, **fields: Any) -> None:
        keys = [k for k in fields if k in _MEDIA_COLUMNS]
        if not keys:
            return
        fields = dict(fields)
        fields["updated"] = time.time()
        if "extra" in fields and not isinstance(fields["extra"], str):
            fields["extra"] = json.dumps(fields["extra"])
        cols = ", ".join(f"{k}=?" for k in keys)
        vals = [fields[k] for k in keys]
        with self._lock:
            self._conn.execute(
                f"UPDATE media SET {cols} WHERE id=?", (*vals, mid)
            )
            self._conn.commit()

    def media_all(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if kind:
                rows = self._conn.execute(
                    "SELECT * FROM media WHERE kind=? ORDER BY created ASC",
                    (kind,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM media ORDER BY created ASC"
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["extra"] = json.loads(d.get("extra") or "{}")
            except Exception:
                d["extra"] = {}
            out.append(d)
        return out

    def media_delete(self, mid: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM media WHERE id=?", (mid,))
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass
