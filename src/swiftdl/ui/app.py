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

    server = ApiServer(engine, cfg.s.api_token, on_focus=bridge.request_focus)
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

    win = MainWindow(engine, cfg, bridge)
    win.show()

    rc = app.exec()

    # graceful shutdown
    try:
        if server.runner:
            import asyncio as _a

            _a.run_coroutine_threadsafe(server.stop(), engine.loop).result(5)
    except Exception:
        pass
    engine.stop()
    db.close()
    return rc
