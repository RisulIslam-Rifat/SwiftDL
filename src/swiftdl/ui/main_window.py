"""Main window: download list, toolbar, tray, notifications."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..config import Config
from ..engine import (
    CANCELED,
    COMPLETED,
    DOWNLOADING,
    ERROR,
    PAUSED,
    QUEUED,
    AddSpec,
    DownloadEngine,
)
from ..openers import open_path, reveal_path
from ..utils import classify_url, fmt_eta, fmt_size, fmt_speed
from .bridge import Bridge
from .dialogs import AddUrlDialog, SettingsDialog, VideoFormatDialog

STATUS_COLORS = {
    DOWNLOADING: "#4da3ff",
    QUEUED: "#9aa0a6",
    PAUSED: "#f0b429",
    COMPLETED: "#2ea86a",
    ERROR: "#ff7a70",
    CANCELED: "#9aa0a6",
    "seeding": "#7c5cff",
}
STATUS_TEXT = {
    DOWNLOADING: "Downloading",
    QUEUED: "Queued",
    PAUSED: "Paused",
    COMPLETED: "Completed",
    ERROR: "Error",
    CANCELED: "Canceled",
    "seeding": "Seeding",
}

# media jobs live in their own tables with their own ids; map them into a
# high range so the unified download list never collides with HTTP job ids
TORRENT_BASE = 100_000_000
VIDEO_BASE = 200_000_000


def _app_icon() -> QIcon:
    from ..resources import app_icon_path

    p = app_icon_path()
    return QIcon(str(p)) if p and p.exists() else QIcon()


class MainWindow(QWidget):
    def __init__(
        self,
        engine: DownloadEngine,
        cfg: Config,
        bridge: Bridge,
        parent=None,
        torrent=None,
        video=None,
    ):
        super().__init__(parent)
        self.engine = engine
        self.cfg = cfg
        self.bridge = bridge
        self.torrent = torrent            # TorrentManager | None
        self.video = video                # VideoManager | None
        self.rows: dict[int, int] = {}          # job id -> row index
        self._snap_by_id: dict[int, dict] = {}  # last unified snapshot
        self._tray_notified = False

        self.setWindowTitle("SwiftDL")
        self.setWindowIcon(_app_icon())
        self.resize(940, 560)
        self.setMinimumSize(640, 340)
        self.setAcceptDrops(True)

        self._build_toolbar()
        self._build_table()
        self._build_statusbar()
        self._build_tray()

        # engine events arrive on the engine thread -> queued to GUI thread
        bridge.engine_event.connect(self.on_engine_event)
        bridge.focus_requested.connect(self.show_and_raise)
        bridge.probe_finished.connect(self.on_probe_finished)
        bridge.bg_error.connect(self.on_bg_error)

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

        for key, slot in (
            ("Ctrl+N", self.add_downloads),
            ("Delete", self.delete_selected),
            ("Ctrl+A", self.table.selectAll),
        ):
            sc = QShortcut(QKeySequence(key), self)
            sc.activated.connect(slot)

        self.refresh()

    # ------------------------------------------------------------------ UI
    def _build_toolbar(self) -> None:
        self.toolbar = QToolBar()
        self.toolbar.setMovable(False)
        self.toolbar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)

        def act(text, slot, tip=""):
            a = QAction(text, self)
            if tip:
                a.setStatusTip(tip)
                a.setToolTip(tip)
            a.triggered.connect(slot)
            self.toolbar.addAction(a)
            return a

        act("➕  Add URL", self.add_downloads, "Add download(s) — files, torrents or videos  (Ctrl+N)")
        act("🎬  Video", self.add_video, "Download a video (YouTube, Vimeo, TikTok, …)")
        act("⏸  Pause all", self.engine.pause_all, "Pause every running download")
        act("▶  Resume all", self.engine.resume_all, "Resume all paused downloads")
        self.toolbar.addSeparator()
        act("🗑  Delete", self.delete_selected, "Remove selected download  (Del)")
        act("⚙  Settings", self.open_settings)
        act("📂  Folder", self.open_downloads_folder, "Open the download folder")
        self.toolbar.addSeparator()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        lay.addWidget(self.toolbar)

    def _build_table(self) -> None:
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Name", "Size", "Progress", "Status", "Speed", "ETA"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setShowGrid(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.itemDoubleClicked.connect(self.on_double_click)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        for col, w in ((1, 92), (2, 180), (3, 240), (4, 96), (5, 84)):
            hdr.setSectionResizeMode(col, QHeaderView.Fixed)
            self.table.setColumnWidth(col, w)

        self.layout().addWidget(self.table, 1)

    def _build_statusbar(self) -> None:
        # QWidget has no QStatusBar; emulate one as a slim footer row
        from PySide6.QtWidgets import QFrame, QHBoxLayout

        footer = QFrame()
        footer.setFixedHeight(26)
        lay = QHBoxLayout(footer)
        lay.setContentsMargins(10, 0, 10, 0)
        self.speed_label = QLabel("↓ 0 B/s")
        self.speed_label.setStyleSheet("color:#4da3ff; font-weight:600;")
        self.counts_label = QLabel("")
        self.counts_label.setStyleSheet("color:#9aa0a6;")
        lay.addWidget(self.speed_label)
        lay.addSpacing(16)
        lay.addWidget(self.counts_label)
        lay.addStretch(1)
        self.hint_label = QLabel("Drag & drop links here, or press Ctrl+N")
        self.hint_label.setStyleSheet("color:#6b6e75; font-size:11px;")
        lay.addWidget(self.hint_label)
        self.layout().addWidget(footer)

    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(_app_icon(), self)
        self.tray.setToolTip("SwiftDL")
        menu = QMenu()
        show = menu.addAction("Show SwiftDL")
        show.triggered.connect(self.show_and_raise)
        menu.addSeparator()
        p = menu.addAction("Pause all")
        p.triggered.connect(self.engine.pause_all)
        r = menu.addAction("Resume all")
        r.triggered.connect(self.engine.resume_all)
        menu.addSeparator()
        quit_action = menu.addAction("Exit")
        quit_action.triggered.connect(QApplication.instance().quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.show_and_raise()
            if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick)
            else None
        )
        self.tray.show()

    # -------------------------------------------------------------- actions
    def add_downloads(self) -> None:
        dlg = AddUrlDialog(self.cfg, self)
        if dlg.exec() != AddUrlDialog.Accepted:
            return
        self._add_urls(dlg.urls(), dlg.save_dir, dlg.connections)

    def _add_urls(self, urls: list[str], save_dir: str, conns: int) -> None:
        errors: list[str] = []
        first_id = None
        for url in urls:
            kind = classify_url(url)
            try:
                if kind == "torrent":
                    if not self.torrent:
                        raise RuntimeError("BitTorrent support is not available")
                    self._start_torrent_add(url, save_dir)
                elif kind == "video":
                    if not self.video:
                        raise RuntimeError("Video support is not available")
                    self._start_probe(url, save_dir)
                else:
                    jid = self.engine.add(
                        AddSpec(url=url, save_dir=save_dir, conns=conns)
                    )
                    first_id = first_id or jid
            except Exception as e:  # noqa: BLE001
                errors.append(f"{url}\n    → {e}")
        if errors:
            QMessageBox.warning(
                self, "SwiftDL",
                "Some URLs could not be added:\n\n" + "\n\n".join(errors[:6]),
            )
        if first_id is not None:
            self.refresh()
            # scroll to the first new job
            row = self.rows.get(first_id)
            if row is not None:
                self.table.scrollToItem(self.table.item(row, 0))

    # ------------------------------------------------- video / torrent add
    def add_video(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        clip = QApplication.clipboard().text().strip()
        prefill = clip if clip.startswith(("http://", "https://")) else ""
        text, ok = QInputDialog.getText(
            self, "Download video", "Video page URL:", text=prefill,
        )
        url = (text or "").strip()
        if not ok or not url:
            return
        if not self.video:
            QMessageBox.warning(self, "SwiftDL", "Video support is not available.")
            return
        self._start_probe(url, self.cfg.s.download_dir)

    def _start_probe(self, url: str, save_dir: str) -> None:
        import threading

        def work() -> None:
            try:
                info = self.video.probe(url)
                self.bridge.probe_finished.emit(
                    {"url": url, "save_dir": save_dir, "info": info}
                )
            except Exception as e:  # noqa: BLE001
                self.bridge.probe_finished.emit(
                    {"url": url, "save_dir": save_dir, "error": str(e)}
                )

        threading.Thread(target=work, name="video-probe", daemon=True).start()

    def on_probe_finished(self, payload: dict) -> None:
        if payload.get("error"):
            QMessageBox.warning(
                self, "SwiftDL",
                f"Could not read this video page:\n\n{payload['error']}",
            )
            return
        info = payload.get("info") or {}
        dlg = VideoFormatDialog(info, payload.get("save_dir") or self.cfg.s.download_dir, self)
        if dlg.exec() != VideoFormatDialog.Accepted:
            return
        try:
            self.video.add(payload["url"], dlg.format_id, dlg.save_dir)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "SwiftDL", f"Could not start download:\n\n{e}")
            return
        self.refresh()

    def _start_torrent_add(self, url: str, save_dir: str) -> None:
        import threading

        def work() -> None:
            try:
                self.torrent.add(url, save_dir, seed=False, paused=False)
            except Exception as e:  # noqa: BLE001
                self.bridge.bg_error.emit(str(e))

        threading.Thread(target=work, name="torrent-add", daemon=True).start()

    def on_bg_error(self, error: str) -> None:
        QMessageBox.warning(self, "SwiftDL", f"Could not add torrent:\n\n{error}")

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.cfg, self.engine, self)
        dlg.exec()
        self.refresh()

    def open_downloads_folder(self) -> None:
        p = Path(self.cfg.s.download_dir)
        p.mkdir(parents=True, exist_ok=True)
        open_path(p)

    # ----------------------------------------------------- unified job ids
    def _kind_of(self, jid: int) -> str:
        if jid >= VIDEO_BASE:
            return "video"
        if jid >= TORRENT_BASE:
            return "torrent"
        return "download"

    def _real_id(self, jid: int) -> int:
        kind = self._kind_of(jid)
        if kind == "video":
            return jid - VIDEO_BASE
        if kind == "torrent":
            return jid - TORRENT_BASE
        return jid

    def _mgr(self, kind: str):
        return self.torrent if kind == "torrent" else self.video

    def _unified_snapshot(self) -> list[dict]:
        snap = list(self.engine.snapshot())
        if self.torrent:
            snap += [
                dict(j, id=int(j["id"]) + TORRENT_BASE)
                for j in self.torrent.snapshot()
            ]
        if self.video:
            snap += [
                dict(j, id=int(j["id"]) + VIDEO_BASE)
                for j in self.video.snapshot()
            ]
        return snap

    def _job(self, jid: int) -> dict | None:
        return self._snap_by_id.get(jid)

    def selected_ids(self) -> list[int]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        out = []
        for r in rows:
            item = self.table.item(r, 0)
            if item is not None:
                jid = item.data(Qt.UserRole)
                if jid is not None:
                    out.append(int(jid))
        return out

    def delete_selected(self) -> None:
        ids = self.selected_ids()
        if not ids:
            return
        snap = {d["id"]: d for d in self._unified_snapshot()}
        # if any completed file is involved, ask whether to delete it too
        delete_files = None
        for jid in ids:
            s = snap.get(jid)
            if s and s["status"] == COMPLETED and Path(s["save_path"]).exists():
                ret = QMessageBox.question(
                    self, "Delete download",
                    f"Delete \"{s['filename']}\" from the list?\n\n"
                    "Yes  = remove the entry AND delete the file from disk\n"
                    "No   = remove the entry only, keep the file\n"
                    "Cancel = do nothing",
                    QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
                    QMessageBox.Cancel,
                )
                if ret == QMessageBox.Cancel:
                    return
                delete_files = ret == QMessageBox.Yes
                break
        for jid in ids:
            try:
                self._apply_one(jid, "remove", bool(delete_files))
            except Exception:
                pass
        self.refresh()

    def on_double_click(self, item) -> None:
        s = self._job(int(item.data(Qt.UserRole) or -1))
        if not s:
            return
        if s["status"] == COMPLETED:
            open_path(s["save_path"])
        else:
            reveal_path(s["save_path"])

    def context_menu(self, pos) -> None:
        ids = self.selected_ids()
        if not ids:
            return
        snap = {d["id"]: d for d in self._unified_snapshot()}
        statuses = {snap[i]["status"] for i in ids if i in snap}

        menu = QMenu(self)

        def add(label, slot, enabled=True):
            a = menu.addAction(label)
            a.setEnabled(bool(enabled))
            a.triggered.connect(slot)
            return a

        can_open = statuses == {COMPLETED}
        add("Open", lambda: self._open_ids(ids), can_open)
        add("Open containing folder", lambda: self._folder_ids(ids))
        menu.addSeparator()
        add("Pause", lambda: self._each(ids, "pause"),
            bool(statuses & {QUEUED, DOWNLOADING, "seeding"}))
        add("Resume", lambda: self._each(ids, "resume"),
            bool(statuses & {PAUSED, ERROR, CANCELED}))
        add("Cancel", lambda: self._each(ids, "cancel"),
            bool(statuses & {QUEUED, DOWNLOADING, PAUSED, "seeding"}))
        menu.addSeparator()
        add("Copy URL", lambda: self._copy_urls(ids))
        menu.addSeparator()
        add("Delete", self.delete_selected, True)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _apply_one(self, jid: int, action: str, delete_file: bool = False) -> None:
        kind = self._kind_of(jid)
        if kind == "download":
            if action == "remove":
                self.engine.remove(jid, delete_file=delete_file)
            else:
                getattr(self.engine, action)(jid)
            return
        mgr = self._mgr(kind)
        if mgr is None:
            return
        if action == "remove":
            mgr.remove(self._real_id(jid), delete_file=delete_file)
        else:
            getattr(mgr, action)(self._real_id(jid))

    def _each(self, ids, action: str) -> None:
        for i in ids:
            try:
                self._apply_one(i, action)
            except Exception:
                pass
        self.refresh()

    def _open_ids(self, ids) -> None:
        for i in ids:
            s = self._job(i)
            if s and s["status"] == COMPLETED:
                open_path(s["save_path"])

    def _folder_ids(self, ids) -> None:
        s = self._job(ids[0]) if ids else None
        if s:
            reveal_path(s["save_path"])

    def _copy_urls(self, ids) -> None:
        urls = []
        for i in ids:
            s = self._job(i)
            if s:
                urls.append(s["url"])
        if urls:
            QApplication.clipboard().setText("\n".join(urls))

    # ------------------------------------------------------------ drag&drop
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        md = event.mimeData()
        urls = []
        if md.hasUrls():
            for u in md.urls():
                if u.scheme() in ("http", "https"):
                    urls.append(u.toString())
        if not urls and md.hasText():
            urls = [
                ln.strip().strip('"')
                for ln in md.text().splitlines()
                if ln.strip().startswith(("http://", "https://"))
            ]
        if urls:
            self._add_urls(urls, self.cfg.s.download_dir, self.cfg.s.connections)
            event.acceptProposedAction()

    # ----------------------------------------------------------- engine I/O
    def on_engine_event(self, kind: str, jid: int, extra: dict) -> None:
        if kind in ("completed", "media_completed") and self.tray:
            name = extra.get("filename", "file")
            self.tray.showMessage(
                "Download complete", str(name), QSystemTrayIcon.Information, 4000
            )
        elif kind in ("error", "media_error") and self.tray:
            self.tray.showMessage(
                "Download failed",
                f"{extra.get('error', 'unknown error')}",
                QSystemTrayIcon.Warning, 5000,
            )
        # table state is refreshed by the timer regardless of the event

    # -------------------------------------------------------------- refresh
    def refresh(self) -> None:
        snap = self._unified_snapshot()
        self._snap_by_id = {d["id"]: d for d in snap}
        seen: set[int] = set()
        downloading = completed = errors = 0
        total_speed = 0.0

        for item in snap:
            jid = item["id"]
            seen.add(jid)
            st = item["status"]
            if st == DOWNLOADING:
                downloading += 1
                total_speed += item["speed"] or 0
            elif st == COMPLETED:
                completed += 1
            elif st == ERROR:
                errors += 1

            row = self.rows.get(jid)
            if row is None:
                row = self.table.rowCount()
                self.table.insertRow(row)
                self.rows[jid] = row
                for col in range(6):
                    self.table.setItem(row, col, QTableWidgetItem(""))
                self.table.item(row, 0).setData(Qt.UserRole, jid)
                # progress bar lives in its own cell widget
                bar = QProgressBar()
                bar.setRange(0, 1000)
                bar.setTextVisible(True)
                bar.setFormat("%p%")
                self.table.setCellWidget(row, 2, bar)
                # remember last status to avoid needless repaints
                self.table.item(row, 0).setData(Qt.UserRole + 1, None)
            self._update_row(row, item)

        # drop rows whose jobs disappeared (highest row index first so
        # earlier indices stay valid while removing)
        missing = [j for j in self.rows if j not in seen]
        if missing:
            for r in sorted((self.rows[j] for j in missing), reverse=True):
                self.table.removeRow(r)
            self.rows = self._rebuild_row_map()

        self.speed_label.setText(f"↓ {fmt_speed(total_speed) or '0 B/s'}")
        parts = [f"{downloading} downloading", f"{completed} completed"]
        if errors:
            parts.append(f"{errors} error")
        self.counts_label.setText("  •  ".join(parts))
        if self.tray:
            self.tray.setToolTip(
                f"SwiftDL — ↓ {fmt_speed(total_speed) or '0 B/s'}"
            )

    def _rebuild_row_map(self) -> dict[int, int]:
        out: dict[int, int] = {}
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item is not None:
                jid = item.data(Qt.UserRole)
                if jid is not None:
                    out[int(jid)] = r
        return out

    def _update_row(self, row: int, s: dict) -> None:
        st = s["status"]

        name_item = self.table.item(row, 0)
        if name_item.text() != s["filename"]:
            name_item.setText(s["filename"])
        name_item.setToolTip(s["url"])

        size_item = self.table.item(row, 1)
        size_text = fmt_size(s["total"]) if s["total"] > 0 else "Unknown"
        if size_item.text() != size_text:
            size_item.setText(size_text)
        size_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

        # status text + colour
        status_item = self.table.item(row, 3)
        if st == ERROR:
            text = f"Error: {s['error']}"
            status_item.setToolTip(s["error"])
        else:
            text = STATUS_TEXT.get(st, st)
            status_item.setToolTip("")
        if status_item.text() != text:
            status_item.setText(text)
            color = STATUS_COLORS.get(st, "#e8eaed")
            status_item.setForeground(QColor(color))

        speed_item = self.table.item(row, 4)
        speed_text = fmt_speed(s["speed"] or 0) if st == DOWNLOADING else "—"
        if speed_item.text() != speed_text:
            speed_item.setText(speed_text)
        speed_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

        eta_item = self.table.item(row, 5)
        eta_text = fmt_eta(s["eta"]) if st == DOWNLOADING and s["eta"] else "—"
        if eta_item.text() != eta_text:
            eta_item.setText(eta_text)
        eta_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

        # progress bar
        bar = self.table.cellWidget(row, 2)
        if isinstance(bar, QProgressBar):
            if s["total"] <= 0 and st == DOWNLOADING:
                if bar.maximum() != 0:
                    bar.setRange(0, 0)          # busy indicator, unknown size
                    bar.setFormat("")
            else:
                if bar.maximum() != 1000:
                    bar.setRange(0, 1000)
                    bar.setFormat("%p%")
                value = int(round(s["progress"] * 10))
                if bar.value() != value:
                    bar.setValue(value)
            state = ""
            if st == COMPLETED:
                state = "complete"
            elif st == ERROR:
                state = "error"
            if bar.property("state") != state:
                bar.setProperty("state", state)
                bar.style().unpolish(bar)
                bar.style().polish(bar)

    # --------------------------------------------------------------- window
    def show_and_raise(self) -> None:
        self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        if self.cfg.s.minimize_to_tray and self.tray is not None:
            event.ignore()
            self.hide()
            if not self._tray_notified:
                self._tray_notified = True
                self.tray.showMessage(
                    "SwiftDL",
                    "Still running in the system tray — right-click the tray "
                    "icon to exit.",
                    QSystemTrayIcon.Information, 5000,
                )
            return
        event.accept()
        QApplication.instance().quit()
