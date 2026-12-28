"""GUI bootstrap: engine thread + API server + main window."""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from ..config import Config
from ..db import Database
from ..engine import DownloadEngine
from ..native_host import ping as host_ping
from ..native_host import _request
from ..server import ApiServer
from .bridge import Bridge
from .main_window import MainWindow
from .theme import DARK_QSS

log = logging.getLogger("swiftdl.gui")


def _focus_running_instance(cfg: Config) -> bool:
    """True when another SwiftDL owns the API port: ask it to show itself."""
    if not host_ping(cfg):
        return False
    _request(cfg, "POST", "/api/command", {"action": "focus"}, timeout=3)
    return True


def run_gui() -> int:
    logging.basicConfig(
        level=logging.INFO,
        filename=str(Config.load().log_path),
        filemode="a",
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = Config.load()

    # single instance: focus the running one and exit
    if _focus_running_instance(cfg):
        return 0

    app = QApplication(sys.argv)
    app.setApplicationName("SwiftDL")
    app.setOrganizationName("SwiftDL")
    app.setStyle("Fusion")
    app.setStyleSheet(DARK_QSS)
    app.setQuitOnLastWindowClosed(False)   # tray owns the lifetime

    bridge = Bridge()
    db = Database(cfg.db_path)
    engine = DownloadEngine(cfg, db, on_event=bridge.emit_engine_event)
    engine.start()

    # optional subsystems: torrents (libtorrent) and videos (yt-dlp)
    torrent = None
    video = None
    try:
        from .. import torrent as _torrent_mod

        if _torrent_mod.AVAILABLE:
            torrent = _torrent_mod.TorrentManager(
                db, on_event=bridge.emit_engine_event
            )
            torrent.start()
    except Exception as e:  # noqa: BLE001 - app works without torrents
        log.warning("torrent support disabled: %s", e)
        torrent = None
    try:
        from .. import video as _video_mod

        if _video_mod.AVAILABLE:
            video = _video_mod.VideoManager(db, on_event=bridge.emit_engine_event)
            video.start()
    except Exception as e:  # noqa: BLE001 - app works without video
        log.warning("video support disabled: %s", e)
        video = None

    server = ApiServer(
        engine, cfg.s.api_token, on_focus=bridge.request_focus,
        torrent=torrent, video=video,
    )
    try:
        from PySide6.QtCore import QTimer

        # bind on the engine loop without blocking Qt's startup for long
        import asyncio
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            port = pool.submit(
                lambda: asyncio.run_coroutine_threadsafe(
                    server.start(cfg.s.api_port), engine.loop
                ).result(timeout=10)
            ).result(timeout=12)
        if port != cfg.s.api_port:
            cfg.s.api_port = port
            cfg.save()
    except Exception as e:  # noqa: BLE001 - app must still open without the API
        print(f"warning: local API not started: {e}", file=sys.stderr)

    win = MainWindow(engine, cfg, bridge, torrent=torrent, video=video)
    win.show()

    rc = app.exec()

    # graceful shutdown
    try:
        if server.runner:
            import asyncio as _a

            _a.run_coroutine_threadsafe(server.stop(), engine.loop).result(5)
    except Exception:
        pass
    for mgr in (video, torrent):
        try:
            if mgr:
                mgr.stop()
        except Exception:
            pass
    engine.stop()
    db.close()
    return rc
