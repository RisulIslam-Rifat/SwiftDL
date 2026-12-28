"""Add-URL and Settings dialogs."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..config import Config
from ..engine import DownloadEngine


def _looks_like_url(text: str) -> bool:
    t = text.strip()
    return t.startswith(("http://", "https://", "ftp://")) or (
        "." in t and " " not in t and len(t) > 4
    )


class AddUrlDialog(QDialog):
    """Paste one or more URLs (one per line), choose folder and connections."""

    def __init__(self, cfg: Config, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add download")
        self.setMinimumWidth(560)
        self._cfg = cfg

        root = QVBoxLayout(self)
        root.setSpacing(12)

        title = QLabel("Add download")
        title.setObjectName("title")
        root.addWidget(title)

        root.addWidget(QLabel("URL(s) — one per line:"))
        self.urls_edit = QPlainTextEdit()
        self.urls_edit.setPlaceholderText(
            "https://example.com/file.zip\nhttps://example.com/video.mp4"
        )
        self.urls_edit.setMinimumHeight(96)
        root.addWidget(self.urls_edit)

        # folder row
        folder_row = QHBoxLayout()
        folder_row.addWidget(QLabel("Save to:"))
        self.dir_edit = QLineEdit(cfg.s.download_dir)
        self.dir_edit.setReadOnly(True)
        folder_row.addWidget(self.dir_edit, 1)
        browse = QPushButton("Browse…")
        browse.setObjectName("secondary")
        browse.clicked.connect(self._browse)
        folder_row.addWidget(browse)
        root.addLayout(folder_row)

        # options row
        opt_row = QHBoxLayout()
        opt_row.addWidget(QLabel("Connections:"))
        self.conns_spin = QSpinBox()
        self.conns_spin.setRange(1, 16)
        self.conns_spin.setValue(cfg.s.connections)
        self.conns_spin.setToolTip(
            "How many parallel connections to use for each file "
            "(more connections can mean higher speed)"
        )
        opt_row.addWidget(self.conns_spin)
        opt_row.addStretch(1)
        root.addLayout(opt_row)

        hint = QLabel(
            "Tip: SwiftDL also grabs downloads automatically from your "
            "browser once the extension is installed (Settings → Browser)."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Ok).setText("Download")
        box.accepted.connect(self._validate)
        box.rejected.connect(self.reject)
        root.addWidget(box)

        # prefill from clipboard when it looks like a URL
        try:
            from PySide6.QtWidgets import QApplication

            clip = QApplication.clipboard().text()
            if clip and _looks_like_url(clip) and len(clip) < 4000:
                self.urls_edit.setPlainText(clip.strip())
        except Exception:
            pass

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "Choose download folder", self.dir_edit.text()
        )
        if d:
            self.dir_edit.setText(d)

    def _validate(self) -> None:
        urls = self.urls()
        if not urls:
            from PySide6.QtWidgets import QMessageBox

            QMessageBox.warning(self, "SwiftDL", "Please enter at least one URL.")
            return
        self.accept()

    # -- results ----------------------------------------------------------
    def urls(self) -> list[str]:
        out = []
        for line in self.urls_edit.toPlainText().splitlines():
            line = line.strip().strip('"').strip("'")
            if line and not line.startswith("#"):
                out.append(line)
        return out

    @property
    def save_dir(self) -> str:
        return self.dir_edit.text().strip()

    @property
    def connections(self) -> int:
        return self.conns_spin.value()


class SettingsDialog(QDialog):
    def __init__(self, cfg: Config, engine: DownloadEngine, parent=None):
        super().__init__(parent)
        self.setWindowTitle("SwiftDL Settings")
        self.setMinimumSize(620, 470)
        self._cfg = cfg
        self._engine = engine

        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs)

        tabs.addTab(self._general_tab(), "General")
        tabs.addTab(self._speed_tab(), "Speed")
        tabs.addTab(self._browser_tab(), "Browser integration")
        tabs.addTab(self._about_tab(), "About")

        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(self._save)
        box.rejected.connect(self.reject)
        root.addWidget(box)

    # -- tabs -------------------------------------------------------------
    def _general_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(14)

        g1 = QGroupBox("Downloads")
        f1 = QFormLayout(g1)
        folder_row = QHBoxLayout()
        self.dir_edit = QLineEdit(self._cfg.s.download_dir)
        self.dir_edit.setReadOnly(True)
        folder_row.addWidget(self.dir_edit, 1)
        browse = QPushButton("Browse…")
        browse.setObjectName("secondary")
        browse.clicked.connect(self._browse)
        folder_row.addWidget(browse)
        f1.addRow("Save to:", folder_row)

        self.jobs_spin = QSpinBox()
        self.jobs_spin.setRange(1, 20)
        self.jobs_spin.setValue(self._cfg.s.max_jobs)
        f1.addRow("Simultaneous downloads:", self.jobs_spin)

        self.conns_spin = QSpinBox()
        self.conns_spin.setRange(1, 16)
        self.conns_spin.setValue(self._cfg.s.connections)
        f1.addRow("Connections per file:", self.conns_spin)
        v.addWidget(g1)

        g2 = QGroupBox("Behaviour")
        f2 = QFormLayout(g2)
        self.tray_check = QCheckBox(
            "Keep running in the system tray when the window is closed"
        )
        self.tray_check.setChecked(self._cfg.s.minimize_to_tray)
        f2.addRow(self.tray_check)
        self.autostart_check = QCheckBox(
            "Start queued downloads automatically when SwiftDL opens"
        )
        self.autostart_check.setChecked(self._cfg.s.auto_start_queued)
        f2.addRow(self.autostart_check)
        v.addWidget(g2)
        v.addStretch(1)
        return w

    def _speed_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        g = QGroupBox("Global speed limit")
        f = QFormLayout(g)
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(0, 100 * 1024 * 1024)   # kB/s
        self.limit_spin.setSuffix(" kB/s")
        self.limit_spin.setSpecialValueText("Unlimited")
        self.limit_spin.setValue(self._cfg.s.speed_limit_kbps)
        self.limit_spin.setSingleStep(512)
        f.addRow("Limit:", self.limit_spin)
        hint = QLabel(
            "Applies across all active downloads at once. "
            "0 = unlimited."
        )
        hint.setObjectName("hint")
        f.addRow("", hint)
        v.addWidget(g)
        v.addStretch(1)
        return w

    def _browser_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)

        intro = QLabel(
            "SwiftDL integrates with Chrome, Edge, Brave, Opera, Vivaldi and "
            "Firefox: every download started in the browser is handed to "
            "SwiftDL automatically (or via right-click → “Download with SwiftDL”)."
        )
        intro.setWordWrap(True)
        intro.setObjectName("hint")
        v.addWidget(intro)

        g = QGroupBox("Status")
        f = QFormLayout(g)
        self.reg_label = QLabel("…")
        f.addRow("Native host registered:", self.reg_label)
        self.ext_label = QLabel("…")
        f.addRow("Extension files ready:", self.ext_label)
        v.addWidget(g)

        btn_row = QHBoxLayout()
        install_btn = QPushButton("Install / Repair")
        install_btn.clicked.connect(self._install)
        btn_row.addWidget(install_btn)
        uninstall_btn = QPushButton("Uninstall")
        uninstall_btn.setObjectName("danger")
        uninstall_btn.clicked.connect(self._uninstall)
        btn_row.addWidget(uninstall_btn)
        open_ext = QPushButton("Open extension folder")
        open_ext.setObjectName("secondary")
        open_ext.clicked.connect(self._open_ext)
        btn_row.addWidget(open_ext)
        btn_row.addStretch(1)
        v.addLayout(btn_row)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        v.addWidget(self.log, 1)
        self._refresh_status()
        return w

    def _about_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        title = QLabel("SwiftDL")
        title.setObjectName("title")
        v.addWidget(title)
        ver = QLabel(f"Version {__version__}")
        ver.setObjectName("hint")
        v.addWidget(ver)
        text = QLabel(
            "<p><b>SwiftDL</b> is a free download manager for Windows, Linux "
            "and macOS (Android planned). It speeds up downloads with multiple "
            "parallel connections, supports pause/resume, and integrates with "
            "every major browser.</p>"
            "<p>Works with any site that serves files over HTTP/HTTPS.</p>"
            "<p>Inspired by the feature set of classic download managers, "
            "implemented from scratch as original, open code.</p>"
        )
        text.setWordWrap(True)
        v.addWidget(text)
        v.addStretch(1)
        return w

    # -- actions ----------------------------------------------------------
    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "Choose download folder", self.dir_edit.text()
        )
        if d:
            self.dir_edit.setText(d)

    def _install(self) -> None:
        from ..install_integration import install

        lines = install()
        self.log.setPlainText("\n".join(lines))
        self._refresh_status()

    def _uninstall(self) -> None:
        from ..install_integration import uninstall

        lines = uninstall()
        self.log.setPlainText("\n".join(lines))
        self._refresh_status()

    def _open_ext(self) -> None:
        from ..config import data_dir
        from ..openers import open_path

        p = data_dir() / "extension" / "chromium"
        p.mkdir(parents=True, exist_ok=True)
        open_path(p)

    def _refresh_status(self) -> None:
        from ..install_integration import status

        try:
            st = status()
        except Exception as e:  # noqa: BLE001
            self.reg_label.setText(f"check failed: {e}")
            self.ext_label.setText("—")
            return
        self.reg_label.setText("Yes" if st["registered"] else "No — click Install / Repair")
        self.reg_label.setObjectName("ok" if st["registered"] else "bad")
        self.reg_label.style().unpolish(self.reg_label)
        self.reg_label.style().polish(self.reg_label)
        self.ext_label.setText("Yes" if st["extension_files"] else "No — click Install / Repair")
        self.ext_label.setObjectName("ok" if st["extension_files"] else "bad")
        self.ext_label.style().unpolish(self.ext_label)
        self.ext_label.style().polish(self.ext_label)

    def _save(self) -> None:
        s = self._cfg.s
        s.download_dir = self.dir_edit.text().strip() or s.download_dir
        s.max_jobs = self.jobs_spin.value()
        s.connections = self.conns_spin.value()
        s.speed_limit_kbps = self.limit_spin.value()
        s.minimize_to_tray = self.tray_check.isChecked()
        s.auto_start_queued = self.autostart_check.isChecked()
        self._cfg.save()
        try:
            self._engine.reconfigure()
        except Exception:
            pass
        self.accept()
