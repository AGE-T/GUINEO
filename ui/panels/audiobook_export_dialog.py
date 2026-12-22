"""Audiobook export dialog — T4 (MIX_AND_MASTER_DESIGN.md §13.14).

Opened from the Mix & Master window (Export…). Picks a profile (M4B,
ACX, MP3 per chapter, single file), takes the book metadata and runs
``engine.audiobook_export.export_audiobook`` in a background thread with
a progress bar and Cancel. The book chain is the same one the window
previews (voice balance, music, master preset); the dialog only adds the
delivery format. The chosen values are handed back through
``settings_changed`` so the window can keep them in ``Project.mix``.
"""
from __future__ import annotations

import os
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QProgressBar, QPushButton, QRadioButton,
    QVBoxLayout, QWidget,
)

from engine.audiobook_export import (
    PROFILE_ACX, PROFILE_M4B, PROFILE_MP3, PROFILE_ORDER, PROFILE_SINGLE,
    PROFILES, ExportCancelled, ExportChapter, ExportOptions,
    chapter_channels, export_audiobook, export_folder, ffmpeg_available,
)
from engine.music_mix import CHANNEL_LABELS, CHANNEL_MODES

DIALOG_QSS = """
QDialog#AudiobookExportDialog { background: #141414; }
QLabel { color: #E8E8E8; }
QLabel#Muted { color: #8C8C8C; }
QLabel#Warn { color: #E0A040; }
QLabel#Bad { color: #E06060; }
QLabel#Good { color: #7CC48A; }
QLabel#Section { color: #FFFFFF; font-weight: 600; }
QRadioButton { color: #E8E8E8; }
QRadioButton:disabled { color: #6A6A6A; }
"""

BITRATES = {PROFILE_M4B: (64, 96, 128), PROFILE_MP3: (128, 192, 256),
            PROFILE_SINGLE: (128, 192, 256)}
DEFAULT_BITRATE = {PROFILE_M4B: 96, PROFILE_MP3: 192, PROFILE_SINGLE: 192}


def _hms(seconds: float) -> str:
    s = int(round(seconds))
    return "{0}:{1:02d}:{2:02d}".format(s // 3600, s % 3600 // 60, s % 60)


class _Signals(QObject):
    progress = Signal(str, float)
    finished = Signal(object)          # ExportResult
    failed = Signal(str)
    cancelled = Signal()


class AudiobookExportDialog(QDialog):
    """Export the book; ``settings_changed(dict)`` carries the values to
    keep in ``Project.mix["export"]``."""

    settings_changed = Signal(dict)

    def __init__(self, chapters: Sequence[ExportChapter],
                 skipped: Sequence[Tuple[str, str]],
                 settings: Dict[str, Any], master: Dict[str, Any],
                 app_root: str, loudness_cache: str,
                 chapter_pause_s: float, parent=None, render_store=None):
        super().__init__(parent)
        self._render_store = render_store    # finished chapters to reuse
        self.setObjectName("AudiobookExportDialog")
        self.setWindowTitle("Export audiobook")
        self.setStyleSheet(DIALOG_QSS)
        self.setMinimumWidth(560)
        self._chapters = list(chapters)
        self._skipped = list(skipped)
        self._master = dict(master)
        self._app_root = app_root
        self._loud_cache = loudness_cache
        self._pause = float(chapter_pause_s)
        self._ffmpeg = ffmpeg_available()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._result = None
        self._sig = _Signals()
        self._sig.progress.connect(self._on_progress)
        self._sig.finished.connect(self._on_finished)
        self._sig.failed.connect(self._on_failed)
        self._sig.cancelled.connect(self._on_cancelled)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Profile
        t = QLabel("Format")
        t.setObjectName("Section")
        root.addWidget(t)
        self._group = QButtonGroup(self)
        self._radios: Dict[str, QRadioButton] = {}
        for key in PROFILE_ORDER:
            info = PROFILES[key]
            rb = QRadioButton(info["label"])
            rb.setProperty("profile", key)
            if info.get("ffmpeg") and not self._ffmpeg:
                rb.setEnabled(False)
                rb.setToolTip("Needs FFmpeg on the PATH.")
            self._group.addButton(rb)
            self._radios[key] = rb
            root.addWidget(rb)
        self._group.buttonToggled.connect(self._on_profile)
        self._note = QLabel()
        self._note.setObjectName("Muted")
        self._note.setWordWrap(True)
        root.addWidget(self._note)

        # Metadata
        form = QFormLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)
        self._title = QLineEdit(settings.get("book_title", ""))
        self._author = QLineEdit(settings.get("author", ""))
        self._narrator = QLineEdit(settings.get("narrator", ""))
        self._year = QLineEdit(str(settings.get("year", "") or ""))
        self._year.setMaxLength(10)
        self._cover = QLineEdit(settings.get("cover_path", ""))
        self._cover.setPlaceholderText("JPG or PNG, square, ≥ 1400 px")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse_cover)
        cover_row = QHBoxLayout()
        cover_row.addWidget(self._cover, 1)
        cover_row.addWidget(browse)
        cover_w = QWidget()
        cover_w.setLayout(cover_row)
        cover_row.setContentsMargins(0, 0, 0, 0)
        self._bitrate = QComboBox()
        self._format = QComboBox()
        self._format.addItem("WAV (48 kHz, 16-bit)", "wav")
        self._format.addItem("MP3", "mp3")
        if not self._ffmpeg:
            self._format.model().item(1).setEnabled(False)
        i = self._format.findData(settings.get("single_format", "wav"))
        self._format.setCurrentIndex(max(0, i))
        self._format.currentIndexChanged.connect(self._sync_fields)
        form.addRow("Title", self._title)
        form.addRow("Author", self._author)
        form.addRow("Narrator", self._narrator)
        form.addRow("Year", self._year)
        form.addRow("Cover", cover_w)
        self._format_label = QLabel("File")
        form.addRow(self._format_label, self._format)
        self._bitrate_label = QLabel("Bitrate")
        form.addRow(self._bitrate_label, self._bitrate)
        # Channels (preset choice): Auto = stereo when the music is.
        self._channels = QComboBox()
        for m in CHANNEL_MODES:
            self._channels.addItem(CHANNEL_LABELS[m], m)
        self._channels.setCurrentIndex(max(0, self._channels.findData(
            settings.get("channels", "auto"))))
        self._channels_note = QLabel()
        self._channels_note.setObjectName("Muted")
        self._channels.currentIndexChanged.connect(self._sync_channels)
        ch_row = QHBoxLayout()
        ch_row.setContentsMargins(0, 0, 0, 0)
        ch_row.addWidget(self._channels)
        ch_row.addWidget(self._channels_note, 1)
        ch_w = QWidget()
        ch_w.setLayout(ch_row)
        form.addRow("Channels", ch_w)
        root.addLayout(form)
        self._sync_channels()

        # Chapters
        total = sum(c.duration_s for c in self._chapters)
        self._summary = QLabel("{0} chapter{1} · {2} · preset: {3}".format(
            len(self._chapters), "" if len(self._chapters) == 1 else "s",
            _hms(total), self._master.get("preset", "—")))
        root.addWidget(self._summary)
        self._skip_label = QLabel()
        self._skip_label.setObjectName("Warn")
        self._skip_label.setWordWrap(True)
        if self._skipped:
            names = ", ".join(n for n, _r in self._skipped[:6])
            more = len(self._skipped) - 6
            if more > 0:
                names += " (+{0})".format(more)
            self._skip_label.setText(
                "Left out — no usable audio ({0}): {1}".format(
                    len(self._skipped), names))
        self._skip_label.setVisible(bool(self._skipped))
        root.addWidget(self._skip_label)

        # Progress
        self._bar = QProgressBar()
        self._bar.setRange(0, 1000)
        self._bar.setTextVisible(False)
        self._bar.setVisible(False)
        self._status = QLabel()
        self._status.setObjectName("Muted")
        self._status.setWordWrap(True)
        root.addWidget(self._bar)
        root.addWidget(self._status)

        # Buttons
        row = QHBoxLayout()
        self._open_btn = QPushButton("Open folder")
        self._open_btn.setVisible(False)
        self._open_btn.clicked.connect(self._open_folder)
        row.addWidget(self._open_btn)
        row.addStretch(1)
        self._close_btn = QPushButton("Close")
        self._close_btn.clicked.connect(self.reject)
        self._export_btn = QPushButton("Export")
        self._export_btn.setObjectName("PrimaryAction")
        self._export_btn.setDefault(True)
        self._export_btn.clicked.connect(self.start_export)
        row.addWidget(self._close_btn)
        row.addWidget(self._export_btn)
        root.addLayout(row)

        prof = settings.get("profile", PROFILE_M4B)
        if not self._radios.get(prof) or not self._radios[prof].isEnabled():
            prof = PROFILE_SINGLE
        self._settings_bitrate = int(settings.get("bitrate_kbps", 0) or 0)
        self._radios[prof].setChecked(True)
        self._on_profile()
        if not self._chapters:
            self._export_btn.setEnabled(False)
            self._status.setText("No chapter has usable audio yet.")

    # ------------------------------------------------------------------
    def profile(self) -> str:
        b = self._group.checkedButton()
        return b.property("profile") if b is not None else PROFILE_M4B

    def _on_profile(self, *_args) -> None:
        prof = self.profile()
        self._note.setText(PROFILES[prof]["note"])
        self._bitrate.blockSignals(True)
        self._bitrate.clear()
        for k in BITRATES.get(prof, ()):
            self._bitrate.addItem("{0} kbps".format(k), k)
        want = self._settings_bitrate or DEFAULT_BITRATE.get(prof, 96)
        i = self._bitrate.findData(want)
        if i < 0:
            i = self._bitrate.findData(DEFAULT_BITRATE.get(prof, 96))
        self._bitrate.setCurrentIndex(max(0, i))
        self._bitrate.blockSignals(False)
        self._settings_bitrate = 0
        self._sync_fields()

    def _sync_fields(self, *_args) -> None:
        prof = self.profile()
        single = prof == PROFILE_SINGLE
        self._format.setVisible(single)
        self._format_label.setVisible(single)
        show_rate = prof in (PROFILE_M4B, PROFILE_MP3) or (
            single and self._format.currentData() == "mp3")
        self._bitrate.setVisible(show_rate)
        self._bitrate_label.setVisible(show_rate)

    def _browse_cover(self) -> None:
        path, _f = QFileDialog.getOpenFileName(
            self, "Cover image", os.path.dirname(self._cover.text()),
            "Images (*.jpg *.jpeg *.png)")
        if path:
            self._cover.setText(path)

    def options(self) -> ExportOptions:
        prof = self.profile()
        return ExportOptions(
            profile=prof, book_title=self._title.text().strip(),
            author=self._author.text().strip(),
            narrator=self._narrator.text().strip(),
            year=self._year.text().strip(),
            cover_path=self._cover.text().strip(),
            bitrate_kbps=int(self._bitrate.currentData() or
                             DEFAULT_BITRATE.get(prof, 96)),
            single_format=self._format.currentData() or "wav",
            chapter_pause_s=self._pause, master=dict(self._master),
            channels=self._channels.currentData() or "auto")

    def settings(self) -> Dict[str, Any]:
        o = self.options()
        return {"profile": o.profile, "book_title": o.book_title,
                "author": o.author, "narrator": o.narrator, "year": o.year,
                "cover_path": o.cover_path, "bitrate_kbps": o.bitrate_kbps,
                "single_format": o.single_format, "channels": o.channels}

    def _sync_channels(self) -> None:
        """What this book will be: '→ stereo (the music is stereo)'."""
        mode = self._channels.currentData() or "auto"
        try:
            n = chapter_channels(self._chapters, mode, self._app_root)
        except Exception:                # noqa: BLE001
            n = 1
        why = ""
        if mode == "auto":
            why = (" (the music is stereo)" if n == 2
                   else " (no stereo music)")
        self._channels_note.setText("\u2192 {0}{1}".format(
            "stereo" if n == 2 else "mono", why))

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def result(self):
        return self._result

    # ------------------------------------------------------------------
    def start_export(self) -> bool:
        if self.running or not self._chapters:
            return False
        opts = self.options()
        if not opts.book_title:
            self._status.setObjectName("Bad")
            self._status.setText("The book needs a title.")
            self._restyle(self._status)
            self._title.setFocus()
            return False
        if opts.cover_path and not os.path.isfile(opts.cover_path):
            self._status.setObjectName("Bad")
            self._status.setText("The cover image was not found.")
            self._restyle(self._status)
            return False
        self.settings_changed.emit(self.settings())
        self._stop.clear()
        self._result = None
        self._set_busy(True)
        self._status.setObjectName("Muted")
        self._restyle(self._status)
        self._status.setText("Starting…")
        folder = export_folder(self._app_root, opts.book_title, opts.profile)
        chapters, root, cache = self._chapters, self._app_root, \
            self._loud_cache
        sig, stop, store = self._sig, self._stop, self._render_store

        def work():
            try:
                res = export_audiobook(
                    chapters, opts, root, loudness_cache=cache,
                    progress=lambda text, frac: sig.progress.emit(
                        text, float(frac)),
                    cancel=stop.is_set, folder=folder, store=store)
            except ExportCancelled:
                sig.cancelled.emit()
                return
            except Exception as exc:    # noqa: BLE001
                sig.failed.emit(str(exc) or exc.__class__.__name__)
                return
            sig.finished.emit(res)

        self._thread = threading.Thread(target=work, name="audiobook-export",
                                        daemon=True)
        self._thread.start()
        return True

    def cancel_export(self) -> None:
        if self.running:
            self._stop.set()
            self._status.setText("Cancelling…")
            self._export_btn.setEnabled(False)

    def _set_busy(self, busy: bool) -> None:
        self._bar.setVisible(busy or self._bar.value() > 0)
        if busy:
            self._bar.setValue(0)
            self._open_btn.setVisible(False)
        for w in list(self._radios.values()) + [
                self._title, self._author, self._narrator, self._year,
                self._cover, self._bitrate, self._format]:
            w.setEnabled(not busy and (
                not isinstance(w, QRadioButton) or self._ffmpeg
                or not PROFILES[w.property("profile")].get("ffmpeg")))
        self._export_btn.setText("Cancel" if busy else "Export")
        try:
            self._export_btn.clicked.disconnect()
        except (RuntimeError, TypeError):
            pass
        self._export_btn.clicked.connect(
            self.cancel_export if busy else self.start_export)
        self._export_btn.setEnabled(True)
        self._close_btn.setEnabled(not busy)

    @staticmethod
    def _restyle(w) -> None:
        w.style().unpolish(w)
        w.style().polish(w)

    def _on_progress(self, text: str, frac: float) -> None:
        if self._stop.is_set():
            return
        self._bar.setValue(int(max(0.0, min(1.0, frac)) * 1000))
        self._status.setText(text)

    def _on_finished(self, res) -> None:
        self._result = res
        self._set_busy(False)
        self._bar.setValue(1000)
        files = len(res.files)
        msg = "Done in {0:.0f} s — {1} file{2} in {3}".format(
            res.seconds, files, "" if files == 1 else "s",
            os.path.basename(res.folder))
        if res.failed_checks:
            msg += "\n{0} check{1} failed — see export_report.txt.".format(
                res.failed_checks, "" if res.failed_checks == 1 else "s")
            self._status.setObjectName("Warn")
        else:
            msg += "\nAll checks passed."
            self._status.setObjectName("Good")
        self._restyle(self._status)
        self._status.setText(msg)
        self._open_btn.setVisible(True)

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self._bar.setVisible(False)
        self._status.setObjectName("Bad")
        self._restyle(self._status)
        self._status.setText("Export failed: " + message)

    def _on_cancelled(self) -> None:
        self._set_busy(False)
        self._bar.setVisible(False)
        self._bar.setValue(0)
        self._status.setObjectName("Muted")
        self._restyle(self._status)
        self._status.setText("Cancelled — nothing was kept.")

    def _open_folder(self) -> None:
        if self._result is not None:
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(self._result.folder))

    # ------------------------------------------------------------------
    def reject(self) -> None:
        if self.running:
            self.cancel_export()
            return                       # closes after the thread stops
        super().reject()

    def closeEvent(self, event) -> None:
        if self.running:
            self.cancel_export()
            event.ignore()
            return
        super().closeEvent(event)

    def wait(self, timeout: float = 60.0) -> bool:
        """Block until the export thread ends (tests)."""
        if self._thread is not None:
            self._thread.join(timeout)
        return not self.running
