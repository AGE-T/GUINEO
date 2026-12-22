""""Master…" on audio that is already assembled (MIX_AND_MASTER_DESIGN.md
§7, 13.21; Mix & Master T5): the "Finished audio" page of the Mix &
Master window.

Source: a Previous Assemblies entry of the Project (newest first) or any
audio file. The dialog shows how it will be mastered (rebuilt from the
chapter files, or the whole file as it is — with the reason), the preset
(the project's Mix & Master settings, a built-in preset or a saved one),
music on/off and an MP3 copy, then runs ``engine.master_file`` in a
background thread with progress and Cancel. A new file is always
written next to the source; ``mastered(dict)`` hands the new Previous
Assemblies entry to the caller to save.
"""
from __future__ import annotations

import copy
import os
import threading
from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from engine.master_file import (
    METHOD_REBUILD, MasterCancelled, MasterError, entry_label,
    master_existing, master_output_path, plan_for_entry, plan_for_file,
)
from engine.eq import TONE_ORDER, TONE_PRESETS, tone_eq
from engine.mastering import (
    PRESET_ORDER, PRESETS, apply_preset, apply_user_preset,
    load_user_presets, user_presets_path,
)

PANEL_QSS = """
QLabel { color: #E8E8E8; }
QLabel#Muted { color: #8C8C8C; }
QLabel#Warn { color: #E0A040; }
QLabel#Bad { color: #E06060; }
QLabel#Good { color: #7CC48A; }
QCheckBox { color: #E8E8E8; }
"""
PROJECT_SETTINGS = "project"
OTHER_FILE = "__file__"


class _Signals(QObject):
    progress = Signal(str, float)
    finished = Signal(object)
    failed = Signal(str)
    cancelled = Signal()


class MasterFilePanel(QWidget):
    # The project it was started for, its new Previous Assemblies entry
    mastered = Signal(object, dict)

    def __init__(self, project, app_root: str,
                 settings: Callable[[], Dict[str, Any]],
                 loudness_cache: Callable[[], Optional[str]] = lambda: None,
                 blocked: Callable[[], str] = lambda: "",
                 entry_id: Optional[str] = None, parent=None):
        """``settings()``: the project's current master settings;
        ``blocked()``: why mastering cannot start now ("" = it can)."""
        super().__init__(parent)
        self.setObjectName("MasterFilePanel")
        self.setStyleSheet(PANEL_QSS)
        self._project = project
        self._run_project = None
        self._app_root = app_root
        self._settings = settings
        self._loud = loudness_cache
        self._blocked = blocked
        self._file = ""
        self._plan = None
        self._result = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._sig = _Signals()
        self._sig.progress.connect(self._on_progress)
        self._sig.finished.connect(self._on_finished)
        self._sig.failed.connect(self._on_failed)
        self._sig.cancelled.connect(self._on_cancelled)
        self._user = load_user_presets(user_presets_path(app_root))

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 8, 4, 4)
        root.setSpacing(10)
        intro = QLabel("Master a book that is already assembled, or any "
                       "audio file, with the settings of this window. A "
                       "new file is written; the source stays.")
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        root.addWidget(intro)
        form = QFormLayout()
        form.setVerticalSpacing(8)
        self._source = QComboBox()
        self._source.setMinimumContentsLength(20)
        self._source.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._source.setSizePolicy(QSizePolicy.Policy.Expanding,
                                   QSizePolicy.Policy.Fixed)
        self._fill_sources(entry_id)
        self._source.currentIndexChanged.connect(self._on_source)
        self._browse = QPushButton("Browse\u2026")
        self._browse.clicked.connect(self.browse)
        src_row = QHBoxLayout()
        src_row.addWidget(self._source, 1)
        src_row.addWidget(self._browse)
        form.addRow("Source", src_row)
        self._preset = QComboBox()
        self._fill_presets()
        form.addRow("Preset", self._preset)
        self._tone = QComboBox()
        self._tone.addItem("As on the Master tab", PROJECT_SETTINGS)
        for key in TONE_ORDER:
            self._tone.addItem(TONE_PRESETS[key]["label"], key)
        self._tone.setToolTip("\n".join(
            "{0}: {1}".format(TONE_PRESETS[k]["label"], TONE_PRESETS[k]["note"])
            for k in TONE_ORDER))
        form.addRow("Voice tone", self._tone)
        root.addLayout(form)
        self._method = QLabel()
        self._method.setWordWrap(True)
        root.addWidget(self._method)
        opts = QHBoxLayout()
        self._music = QCheckBox("Include the chapters' music")
        self._music.setChecked(True)
        self._mp3 = QCheckBox("Also an MP3 copy")
        opts.addWidget(self._music)
        opts.addWidget(self._mp3)
        opts.addStretch(1)
        root.addLayout(opts)
        self._out = QLabel()
        self._out.setObjectName("Muted")
        self._out.setWordWrap(True)
        root.addWidget(self._out)
        self._bar = QProgressBar()
        self._bar.setRange(0, 1000)
        self._bar.setTextVisible(False)
        self._bar.setVisible(False)
        root.addWidget(self._bar)
        self._status = QLabel()
        self._status.setObjectName("Muted")
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        row = QHBoxLayout()
        self._open_btn = QPushButton("Open folder")
        self._open_btn.setVisible(False)
        self._open_btn.clicked.connect(self._open_folder)
        row.addWidget(self._open_btn)
        row.addStretch(1)
        self._go_btn = QPushButton("Master")
        self._go_btn.setObjectName("PrimaryAction")
        self._go_btn.clicked.connect(self.start)
        row.addWidget(self._go_btn)
        root.addLayout(row)
        root.addStretch(1)
        from engine.audiobook_export import ffmpeg_available
        if not ffmpeg_available():
            self._mp3.setEnabled(False)
            self._mp3.setToolTip("Needs FFmpeg on the PATH.")
        self._make_plan()

    # ------------------------------------------------------------------
    def _fill_sources(self, keep: Optional[str]) -> None:
        self._source.blockSignals(True)
        self._source.clear()
        entries = list(getattr(self._project, "combined_outputs", None)
                       or [])
        for e in reversed(entries):
            if isinstance(e, dict) and e.get("output_path"):
                tag = "  [mastered]" if e.get("mastered_from") else ""
                self._source.addItem(entry_label(e) + tag, e.get("id", ""))
        self._source.addItem(os.path.basename(self._file) if self._file
                             else "Other audio file…", OTHER_FILE)
        i = self._source.findData(keep) if keep else -1
        self._source.setCurrentIndex(max(0, i))
        self._source.blockSignals(False)

    def _fill_presets(self) -> None:
        keep = self._preset.currentData()
        self._user = load_user_presets(user_presets_path(self._app_root))
        self._preset.clear()
        self._preset.addItem("As on the Master tab", PROJECT_SETTINGS)
        for key in PRESET_ORDER:
            self._preset.addItem(PRESETS[key]["label"], key)
        if self._user:
            self._preset.insertSeparator(self._preset.count())
            for name in sorted(self._user, key=str.lower):
                self._preset.addItem("★ " + name, "user:" + name)
        self._preset.setCurrentIndex(max(0, self._preset.findData(keep)))

    def refresh(self, project=None, entry_id: Optional[str] = None) -> None:
        """Show the project's assemblies and presets as they are now. A
        running master keeps its own project and is left alone."""
        if self.running:
            return
        if project is not None and project is not self._project:
            self._project = project
            self._file = ""
            self._bar.setVisible(False)
            self._open_btn.setVisible(False)
            self._status.setText("")
        self._fill_sources(entry_id or self._source.currentData())
        self._fill_presets()
        self._make_plan()

    def _entry(self, entry_id: str) -> Optional[Dict[str, Any]]:
        for e in getattr(self._project, "combined_outputs", None) or []:
            if isinstance(e, dict) and e.get("id") == entry_id:
                return e
        return None

    def set_file(self, path: str) -> None:
        """Use a plain audio file (tests / Other audio file…)."""
        self._file = path
        self._source.blockSignals(True)
        i = self._source.findData(OTHER_FILE)
        self._source.setItemText(i, os.path.basename(path) if path
                                 else "Other audio file\u2026")
        self._source.setCurrentIndex(i)
        self._source.blockSignals(False)
        self._make_plan()

    def browse(self) -> None:
        path, _f = QFileDialog.getOpenFileName(
            self, "Audio file to master",
            os.path.dirname(self._file) or self._app_root,
            "Audio (*.wav *.flac *.mp3 *.ogg)")
        if path:
            self.set_file(path)

    def _on_source(self, *_args) -> None:
        if self._source.currentData() == OTHER_FILE and not self._file:
            self.browse()
            return
        self._make_plan()

    def _make_plan(self) -> None:
        data = self._source.currentData()
        self._plan = None
        try:
            if data == OTHER_FILE:
                if self._file:
                    self._plan = plan_for_file(self._file)
                else:
                    self._method.setObjectName("Muted")
                    self._restyle(self._method)
                    self._method.setText("Choose an audio file (Browse…).")
            else:
                e = self._entry(data)
                if e is not None:
                    self._plan = plan_for_entry(e, self._project)
        except MasterError as exc:
            self._method.setObjectName("Bad")
            self._restyle(self._method)
            self._method.setText(str(exc))
        plan = self._plan
        if plan is not None:
            rebuild = plan.method == METHOD_REBUILD
            self._method.setObjectName("Good" if rebuild else "Warn")
            self._restyle(self._method)
            self._method.setText(("Rebuild — " if rebuild else
                                  "Whole file — ") + plan.note)
            has_music = rebuild and any(
                (getattr(c.scene, "music_track", None) or {}).get("clips")
                for c in plan.chapters)
            self._music.setEnabled(has_music)
            self._music.setChecked(has_music)
            out = master_output_path(plan.source_path)
            self._out.setText("Writes a new file next to the source: "
                              "{0}".format(os.path.basename(out)))
            self._out.setToolTip(out)
        else:
            self._out.setText("")
            self._music.setEnabled(False)
        self._go_btn.setEnabled(plan is not None)

    @staticmethod
    def _restyle(w) -> None:
        w.style().unpolish(w)
        w.style().polish(w)

    def chosen_settings(self) -> Dict[str, Any]:
        data = self._preset.currentData() or PROJECT_SETTINGS
        st = copy.deepcopy(self._settings())
        if data.startswith("user:"):
            name = data[5:]
            apply_user_preset(st, name, self._user.get(name, {}))
        elif data != PROJECT_SETTINGS:
            st["user_preset"] = ""
            apply_preset(st, data)
        tone = self._tone.currentData() or PROJECT_SETTINGS
        if tone != PROJECT_SETTINGS:
            st["eq"] = tone_eq(tone)
        return st

    @property
    def plan(self):
        return self._plan

    @property
    def result(self):
        return self._result

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------------
    def start(self) -> bool:
        if self.running or self._plan is None:
            return False
        why = self._blocked()
        if why:
            self._status.setObjectName("Warn")
            self._restyle(self._status)
            self._status.setText(why)
            return False
        plan, st = self._plan, self.chosen_settings()
        self._run_project = self._project
        music, mp3 = self._music.isChecked(), self._mp3.isChecked()
        root, loud, sig, stop = self._app_root, self._loud(), self._sig, \
            self._stop
        # A rebuild follows the export's Channels choice.
        from engine.audiobook_export import export_settings
        channels = export_settings(self._project).get("channels", "auto")
        stop.clear()
        self._result = None
        self._set_busy(True)

        def work():
            try:
                res = master_existing(
                    plan, st, root, loudness_cache=loud,
                    include_music=music, mp3=mp3, channels=channels,
                    progress=lambda t, f: sig.progress.emit(t, float(f)),
                    cancel=stop.is_set)
            except MasterCancelled:
                sig.cancelled.emit()
                return
            except Exception as exc:     # noqa: BLE001
                sig.failed.emit(str(exc) or exc.__class__.__name__)
                return
            sig.finished.emit(res)

        self._thread = threading.Thread(target=work, name="master-file",
                                        daemon=True)
        self._thread.start()
        return True

    def cancel(self) -> None:
        if self.running:
            self._stop.set()
            self._status.setText("Cancelling…")
            self._go_btn.setEnabled(False)

    def _set_busy(self, busy: bool) -> None:
        for w in (self._source, self._browse, self._preset, self._tone,
                  self._music,
                  self._mp3):
            w.setEnabled(not busy)
        if not busy:
            self._make_plan()
        self._bar.setVisible(True if busy else self._bar.isVisible())
        if busy:
            self._bar.setValue(0)
            self._open_btn.setVisible(False)
            self._status.setObjectName("Muted")
            self._restyle(self._status)
            self._status.setText("Starting…")
        self._go_btn.setText("Cancel" if busy else "Master")
        try:
            self._go_btn.clicked.disconnect()
        except (RuntimeError, TypeError):
            pass
        self._go_btn.clicked.connect(self.cancel if busy else self.start)
        self._go_btn.setEnabled(True)

    def _on_progress(self, text: str, frac: float) -> None:
        if not self._stop.is_set():
            self._bar.setValue(int(max(0.0, min(1.0, frac)) * 1000))
            self._status.setText(text)

    def _on_finished(self, res) -> None:
        self._result = res
        self._set_busy(False)
        self._bar.setValue(1000)
        a = res.after
        bad = [c for c in res.checks if not c[1]]
        msg = ("Done in {0:.0f} s — {1}\n{2:.1f} LUFS · RMS {3:.1f} dB · "
               "true peak {4:.1f} dBTP").format(
                   res.seconds, os.path.basename(res.path),
                   a.get("integrated", float("nan")),
                   a.get("rms", float("nan")),
                   a.get("true_peak", float("nan")))
        if bad:
            msg += "\nFailed: " + "; ".join("{0} ({1})".format(c[0], c[2])
                                            for c in bad)
        self._status.setObjectName("Warn" if bad else "Good")
        self._restyle(self._status)
        self._status.setText(msg)
        self._open_btn.setVisible(True)
        if res.entry is not None:
            self.mastered.emit(self._run_project, res.entry)
            self.refresh(entry_id=self._source.currentData())

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self._bar.setVisible(False)
        self._status.setObjectName("Bad")
        self._restyle(self._status)
        self._status.setText("Mastering failed: " + message)

    def _on_cancelled(self) -> None:
        self._set_busy(False)
        self._bar.setVisible(False)
        self._status.setObjectName("Muted")
        self._restyle(self._status)
        self._status.setText("Cancelled — nothing was written.")

    def _open_folder(self) -> None:
        if self._result is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(
                os.path.dirname(self._result.path)))

    def wait(self, timeout: float = 120.0) -> bool:
        if self._thread is not None:
            self._thread.join(timeout)
        return not self.running
