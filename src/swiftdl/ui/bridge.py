"""Qt bridge: engine thread -> GUI thread.

The engine runs in its own thread and invokes plain Python callbacks.  Those
callbacks emit Qt signals; because the receivers live in the GUI thread, Qt
queues the delivery automatically (thread-safe).
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class Bridge(QObject):
    # kind, job id, extra payload
    engine_event = Signal(str, int, object)
    # requests that must be handled by the GUI thread
    focus_requested = Signal()
    # background video probe finished: {"url", "save_dir", "info"} | {"error"}
    probe_finished = Signal(object)
    # background job (e.g. .torrent fetch) failed: {"error": str}
    bg_error = Signal(str)

    def emit_engine_event(self, kind: str, jid: int, extra: dict) -> None:
        self.engine_event.emit(kind, jid, extra)

    def request_focus(self) -> None:
        self.focus_requested.emit()
