"""Mix & Master window — T1 + T2 (MIX_AND_MASTER_DESIGN.md §13).

Non-modal: the main window, the sidebar and the bottom player stay
usable while it is open. It shows the whole Project as one timeline (one
chapter per Scene, in Assemble order), plays from any point through the
bottom player and keeps itself up to date (refresh on activation / after
a combine).

T2 — music: music files are copied into the project and placed as clips
inside a chapter (equal gaps or snapped to block starts); each clip has
gain, fades and loop; the chapter has a music level and ducking. "With
music" plays the chapter mixed (rendered once, then cached); off plays
the raw speech (A/B). Music edits only touch ``Scene.music_track`` —
never the text or the audio — so the main window needs no lock: a text
edit or a new combine only changes the chapter length, and clips are
kept inside it (clamped) when it is rendered.
"""
from __future__ import annotations

import copy
import os
import threading
from typing import Callable, List, Optional, Sequence, Tuple

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel,
    QMenu, QSizePolicy,
    QMessageBox, QPushButton, QScrollArea, QScrollBar, QSlider,
    QStackedWidget,
    QTabBar, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout,
    QWidget,
)

from engine.mix_timeline import (
    STATUS_AUDIO, STATUS_REVIEW, TimelineLayout, build_layout,
    chapter_pause_of, load_or_compute_peaks, project_peaks_dir,
)
from engine.mastering import (
    DYNAMICS_CUSTOM, DYNAMICS_PRESETS, MODE_LUFS, PRESET_ORDER, PRESETS, VOICE_SPREAD_WARN_LU, analyse_chapter,
    apply_preset, apply_user_preset, chapter_parts, delete_user_preset,
    dynamics_value, gain_segments, load_user_presets, match_dynamics,
    master_settings, part_gains,
    preset_mode, save_user_preset, user_presets_path, voice_spread,
    voice_table,
)
from engine.eq import (
    TONE_CUSTOM, TONE_ORDER, TONE_PRESETS, default_eq, describe as describe_eq,
    match_tone, tone_eq,
)
from ui.panels.eq_curve_widget import EqCurveWidget
from engine.music_mix import (
    MUSIC_EXTS, PLACE_BLOCKS, PLACE_EQUAL, PlacementError, auto_place,
    clamp_clip, clip_end, clips_of, ensure_track, import_music, new_clip,
    project_loudness_dir, project_preview_dir, render_preview_file,
    resolve_channels,
)
from ui.panels.master_file_dialog import MasterFilePanel
from ui.panels.mix_timeline_widget import (
    MixTimelineWidget, OverviewStrip, format_time,
)

WINDOW_QSS = """
QWidget#MixMasterWindow { background: #141414; }
QLabel { color: #E8E8E8; }
QLabel#Muted { color: #8C8C8C; }
QLabel#InspectorTitle { color: #FFFFFF; font-size: 13px; font-weight: 600; }
QFrame#Inspector { background: #1C1C1C; border: 1px solid #3A3A3A;
                   border-radius: 10px; }
QPushButton#ToolButton, QToolButton#ToolButton {
    background: #262626; color: #E8E8E8; border: 1px solid #3A3A3A;
    border-radius: 6px; padding: 0 10px; min-height: 28px; }
QPushButton#ToolButton:hover, QToolButton#ToolButton:hover {
    background: #303030; }
QPushButton#PrimaryAction {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #FB923C, stop:1 #F97316);
    color: #1A0F06; border: none; border-radius: 6px;
    padding: 0 14px; min-height: 28px; font-weight: 600; }
QDoubleSpinBox { background: #262626; color: #E8E8E8;
    border: 1px solid #3A3A3A; border-radius: 6px; min-height: 24px;
    padding: 0 4px; }
QCheckBox { color: #E8E8E8; }
QComboBox { background: #262626; color: #E8E8E8; border: 1px solid #3A3A3A;
    border-radius: 6px; min-height: 24px; padding: 0 6px; }
QTabBar::tab { background: transparent; color: #8C8C8C; padding: 4px 10px;
    border: none; border-bottom: 2px solid transparent; }
QTabBar::tab:selected { color: #FFFFFF; border-bottom: 2px solid #F97316; }
QTableWidget { background: #1C1C1C; color: #E8E8E8; border: none;
    gridline-color: #2A2A2A; }
QHeaderView::section { background: #1C1C1C; color: #8C8C8C; border: none;
    padding: 2px 2px; }
QTableWidget::item { padding: 0 2px; }
QLabel#Good { color: #7FD1AE; }
QLabel#Bad { color: #F87171; }
"""

ScenesProvider = Callable[[], Sequence[object]]
PositionProvider = Callable[[], Tuple[str, float, str]]


class _PeakSignals(QObject):
    ready = Signal(int, str, object)    # generation, scene_id, peaks
    # token, scene_id, path, offset (< 0: measure only), report
    rendered = Signal(int, str, str, float, object)
    analysed = Signal(str, object, object, object)  # scene, parts, values,
    #                                                 chapter meters
    analysis_progress = Signal(int, int, int)       # gen, done, total
    # Render all: check generation, {scene_id: up to date} or None
    render_status = Signal(int, object)
    render_progress = Signal(int, int, int)         # run, done, total
    render_done = Signal(int, str, str)             # run, outcome, message


class MixMasterWindow(QWidget):
    """The Mix & Master window (T1: timeline + raw speech preview)."""

    play_requested = Signal(str, float)      # absolute path, offset (s)
    stop_requested = Signal()
    chapter_pause_changed = Signal(float)
    open_scene_requested = Signal(str)       # scene id
    music_changed = Signal(str)              # scene id (save the project)
    master_changed = Signal(dict)            # Project.mix["master"] (save)
    export_settings_changed = Signal(dict)   # Project.mix["export"] (save)
    file_mastered = Signal(object, dict)     # project, Previous Assemblies entry

    def __init__(self, project, app_root: str,
                 scenes_provider: ScenesProvider,
                 position_provider: Optional[PositionProvider] = None,
                 parent=None, output_provider=None):
        super().__init__(parent)
        # 2026-12-18: Mixed playback streams short windows itself;
        # output_provider() -> (device index or None, volume 0..1).
        self._output_provider = output_provider
        self._wplayer = None
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.setObjectName("MixMasterWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(WINDOW_QSS)
        self.resize(1320, 580)
        self._project = project
        self._app_root = app_root
        self._scenes_provider = scenes_provider
        self._position_provider = position_provider
        self._generation = 0
        self._fingerprint = None
        self._playing_index: Optional[int] = None
        self._last_pos = 0.0
        self._playing_path = ""
        self._render_token = 0
        self._place_mode = PLACE_BLOCKS
        self._sig = _PeakSignals()
        self._sig.ready.connect(self._on_peaks_ready)
        self._sig.rendered.connect(self._on_rendered)
        self._sig.analysed.connect(self._on_analysed)
        self._sig.analysis_progress.connect(self._on_analysis_progress)
        # Render all (13.20): the chapters kept finished on disk.
        self._sig.render_status.connect(self._on_render_status)
        self._sig.render_progress.connect(self._on_render_progress)
        self._sig.render_done.connect(self._on_render_done)
        self._render_run = 0
        self._render_stop: Optional[threading.Event] = None
        self._render_check_gen = 0
        self._rendered: dict = {}      # scene_id -> up to date
        self._analysis_ready = False
        self._render_check_timer = QTimer(self)
        self._render_check_timer.setSingleShot(True)
        self._render_check_timer.setInterval(700)
        self._render_check_timer.timeout.connect(self._check_renders)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.stop_render_all)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self._flush_music_changes)
        self._dirty_scenes: set = set()
        self._master = master_settings(project)
        self._master_dirty = False
        self._analysis: dict = {}      # scene_id -> (parts, values)
        self._chapter_meters: dict = {}  # scene_id -> raw meters
        self._reports: dict = {}       # scene_id -> master report
        self._analysis_gen = 0

        # Two pages (13.21): the book on the timeline, and mastering of
        # audio that is already finished (was a window of its own).
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 10)
        outer.setSpacing(6)
        self._views = QTabBar()
        self._views.setDrawBase(False)
        self._views.setExpanding(False)
        self._views.addTab("Book timeline")
        self._views.addTab("Finished audio")
        self._views.setTabToolTip(
            1, "Master an assembled book or any audio file.")
        outer.addWidget(self._views)
        self._view_stack = QStackedWidget()
        outer.addWidget(self._view_stack, 1)
        book_page = QWidget()
        self._view_stack.addWidget(book_page)
        root = QVBoxLayout(book_page)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # Toolbar
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self._play_btn = QPushButton("▶  Play")
        self._play_btn.setObjectName("PrimaryAction")
        self._play_btn.clicked.connect(self.toggle_play)
        self._stop_btn = QPushButton("■")
        self._stop_btn.setObjectName("ToolButton")
        self._stop_btn.setToolTip("Stop")
        self._stop_btn.clicked.connect(self.stop)
        self._pos_label = QLabel()
        self._pos_label.setMinimumWidth(150)
        self._with_music = QCheckBox("Mixed")
        self._with_music.setChecked(True)
        self._with_music.setToolTip(
            "A/B. On: the chapter as it will sound — voice balance, "
            "music, master preset. Off: the raw speech.")
        self._with_music.toggled.connect(self._on_ab_toggled)
        bar.addWidget(self._play_btn)
        bar.addWidget(self._stop_btn)
        bar.addSpacing(6)
        bar.addWidget(self._pos_label)
        bar.addWidget(self._with_music)
        bar.addSpacing(12)
        # 2026-12-18: Add music had no scope (it silently used the selected
        # chapter); now a menu says where the music goes.
        self._add_music_btn = QToolButton()
        self._add_music_btn.setObjectName("ToolButton")
        self._add_music_btn.setText("Add music")
        self._add_music_btn.setToolTip(
            "Add music files (copied into the project) to the selected "
            "chapter or to every chapter.")
        self._add_music_btn.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        add_menu = QMenu(self._add_music_btn)
        self._add_here_action = add_menu.addAction(
            "To the selected chapter\u2026", self._on_add_music)
        add_menu.addAction("To every chapter\u2026",
                           self._on_add_music_all)
        add_menu.aboutToShow.connect(self._update_music_menus)
        self._add_music_btn.setMenu(add_menu)
        self._clear_music_btn = QToolButton()
        self._clear_music_btn.setObjectName("ToolButton")
        self._clear_music_btn.setText("Clear music")
        self._clear_music_btn.setToolTip(
            "Remove the music clips (the files stay in the project folder).")
        self._clear_music_btn.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        clear_menu = QMenu(self._clear_music_btn)
        self._clear_here_action = clear_menu.addAction(
            "From the selected chapter\u2026",
            lambda: self.clear_music("chapter"))
        self._clear_all_action = clear_menu.addAction(
            "From the whole book\u2026", lambda: self.clear_music("book"))
        clear_menu.addSeparator()
        self._undo_clear_action = clear_menu.addAction(
            "Undo clear", self.undo_clear_music)
        clear_menu.aboutToShow.connect(self._update_music_menus)
        self._clear_music_btn.setMenu(clear_menu)
        self._cleared_tracks: dict = {}
        self._place_btn = QToolButton()
        self._place_btn.setObjectName("ToolButton")
        self._place_btn.setText("Auto-place")
        self._place_btn.setToolTip(
            "Re-place the selected chapter's clips (keeps their order).")
        self._place_btn.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self._place_btn)
        menu.addAction("Snap to block starts",
                       lambda: self.auto_place_selected(PLACE_BLOCKS))
        menu.addAction("Equal gaps",
                       lambda: self.auto_place_selected(PLACE_EQUAL))
        self._place_btn.setMenu(menu)
        bar.addWidget(self._add_music_btn)
        bar.addWidget(self._place_btn)
        bar.addWidget(self._clear_music_btn)
        bar.addSpacing(12)
        self._generation_lock = ""        # P3.51 (set_generation_lock)
        self._lock_tips = {}
        self._render_btn = QPushButton("Render all")
        self._render_btn.setObjectName("ToolButton")
        self._render_btn.setToolTip(
            "Render every chapter in the background and keep it. Export is "
            "then much faster; after an edit only the changed chapters are "
            "rendered again.")
        self._render_btn.clicked.connect(lambda: self.toggle_render_all())
        bar.addWidget(self._render_btn)
        self._export_btn = QPushButton("Export\u2026")
        self._export_btn.setObjectName("ToolButton")
        self._export_btn.setToolTip(
            "Export the audiobook (M4B, ACX, MP3 per chapter, single "
            "file) through the same chain as the Mixed preview.")
        # clicked(bool) would land in show=False: the dialog never appeared.
        self._export_btn.clicked.connect(lambda: self.open_export_dialog())
        bar.addWidget(self._export_btn)
        bar.addStretch(1)
        for text, tip, slot in (
                ("−", "Zoom out (Ctrl+wheel)", lambda: self._tl.zoom(1 / 1.5)),
                ("Fit", "Show the whole book", lambda: self._tl.fit()),
                ("+", "Zoom in (Ctrl+wheel)", lambda: self._tl.zoom(1.5))):
            b = QToolButton()
            b.setObjectName("ToolButton")
            b.setText(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            bar.addWidget(b)
        bar.addSpacing(12)
        pause_lbl = QLabel("Chapter pause")
        pause_lbl.setObjectName("Muted")
        self._pause_spin = QDoubleSpinBox()
        self._pause_spin.setRange(0.0, 10.0)
        self._pause_spin.setSingleStep(0.5)
        self._pause_spin.setDecimals(1)
        self._pause_spin.setSuffix(" s")
        self._pause_spin.setValue(chapter_pause_of(project))
        self._pause_spin.setToolTip(
            "Silence between chapters in the assembled book and the "
            "audiobook export.")
        self._pause_spin.valueChanged.connect(self._on_pause_changed)
        bar.addWidget(pause_lbl)
        bar.addWidget(self._pause_spin)
        refresh = QPushButton("Refresh")
        refresh.setObjectName("ToolButton")
        refresh.clicked.connect(lambda: self.refresh(force=True))
        bar.addWidget(refresh)
        root.addLayout(bar)

        # Timeline + inspector
        body = QHBoxLayout()
        body.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(4)
        self._tl = MixTimelineWidget()
        self._tl.playhead_changed.connect(self._on_playhead_moved)
        self._tl.chapter_selected.connect(self._update_inspector)
        self._tl.chapter_selected.connect(lambda _i: self._update_meters())
        self._tl.play_toggle_requested.connect(self.toggle_play)
        self._tl.view_changed.connect(self._sync_scrollbar)
        self._tl.clip_selected.connect(self._on_clip_selected)
        self._tl.clip_moved.connect(self._on_clip_moved)
        self._scroll = QScrollBar(Qt.Orientation.Horizontal)
        self._scroll.setRange(0, 0)
        self._scroll.valueChanged.connect(self._on_scroll)
        self._overview = OverviewStrip(self._tl)
        left.addWidget(self._tl)
        left.addWidget(self._scroll)
        left.addWidget(self._overview)
        left.addStretch(1)
        body.addLayout(left, 1)

        self._inspector = QFrame()
        self._inspector.setObjectName("Inspector")
        self._inspector.setFixedWidth(356)
        ins = QVBoxLayout(self._inspector)
        ins.setContentsMargins(16, 12, 16, 14)
        ins.setSpacing(8)
        self._ins_title = QLabel()
        self._ins_title.setObjectName("InspectorTitle")
        self._ins_title.setWordWrap(True)
        self._ins_body = QLabel()
        self._ins_body.setObjectName("Muted")
        self._ins_body.setWordWrap(True)
        self._ins_body.setTextFormat(Qt.TextFormat.RichText)
        self._open_scene_btn = QPushButton("Open Scene")
        self._open_scene_btn.setObjectName("ToolButton")
        self._open_scene_btn.clicked.connect(self._on_open_scene)
        self._play_chapter_btn = QPushButton("Play chapter")
        self._play_chapter_btn.setObjectName("ToolButton")
        self._play_chapter_btn.clicked.connect(self._on_play_chapter)
        # Chapter music (level + ducking), shown when it has clips.
        self._track_box = QWidget()
        tf = QFormLayout(self._track_box)
        tf.setContentsMargins(0, 4, 0, 0)
        tf.setSpacing(4)
        self._music_level = self._spin(-40.0, 0.0, 1.0, " dB",
                                       self._on_track_edited)
        self._music_level.setToolTip(
            "Music level relative to the music file (default −14 dB).")
        self._duck_depth = self._spin(-30.0, 0.0, 1.0, " dB",
                                      self._on_track_edited)
        self._duck_depth.setToolTip(
            "How far the music goes down while someone speaks "
            "(0 = no ducking).")
        tf.addRow(self._muted("Music level"), self._music_level)
        tf.addRow(self._muted("Ducking"), self._duck_depth)
        chapter_page = QWidget()
        cp = QVBoxLayout(chapter_page)
        cp.setContentsMargins(0, 0, 0, 0)
        cp.setSpacing(4)
        cp.addWidget(self._ins_title)
        cp.addWidget(self._ins_body)
        cp.addWidget(self._track_box)
        cp.addStretch(1)
        cp.addWidget(self._play_chapter_btn)
        cp.addWidget(self._open_scene_btn)

        clip_page = QWidget()
        kp = QVBoxLayout(clip_page)
        kp.setContentsMargins(0, 0, 0, 0)
        kp.setSpacing(4)
        self._clip_title = QLabel()
        self._clip_title.setObjectName("InspectorTitle")
        self._clip_title.setWordWrap(True)
        self._clip_info = QLabel()
        self._clip_info.setObjectName("Muted")
        form = QFormLayout()
        form.setSpacing(4)
        self._clip_start = self._spin(0.0, 1e6, 0.5, " s",
                                      self._on_clip_edited, decimals=2)
        self._clip_len = self._spin(0.1, 1e6, 0.5, " s",
                                    self._on_clip_edited, decimals=2)
        self._clip_gain = self._spin(-30.0, 12.0, 1.0, " dB",
                                     self._on_clip_edited)
        self._clip_fin = self._spin(0.0, 60.0, 0.5, " s",
                                    self._on_clip_edited)
        self._clip_fout = self._spin(0.0, 60.0, 0.5, " s",
                                     self._on_clip_edited)
        self._clip_loop = QCheckBox("Loop to fill the length")
        self._clip_loop.toggled.connect(self._on_clip_edited)
        form.addRow(self._muted("Start"), self._clip_start)
        form.addRow(self._muted("Length"), self._clip_len)
        form.addRow(self._muted("Gain"), self._clip_gain)
        form.addRow(self._muted("Fade in"), self._clip_fin)
        form.addRow(self._muted("Fade out"), self._clip_fout)
        self._remove_clip_btn = QPushButton("Remove clip")
        self._remove_clip_btn.setObjectName("ToolButton")
        self._remove_clip_btn.clicked.connect(self.remove_selected_clip)
        kp.addWidget(self._clip_title)
        kp.addWidget(self._clip_info)
        kp.addLayout(form)
        kp.addWidget(self._clip_loop)
        kp.addStretch(1)
        kp.addWidget(self._remove_clip_btn)

        self._ins_stack = QStackedWidget()
        self._ins_stack.addWidget(chapter_page)
        self._ins_stack.addWidget(clip_page)

        self._tabs = QTabBar()
        self._tabs.setDrawBase(False)
        for name in ("Chapter", "Master", "Voices"):
            self._tabs.addTab(name)
        self._pages = QStackedWidget()
        self._pages.addWidget(self._ins_stack)
        self._pages.addWidget(self._build_master_page())
        self._pages.addWidget(self._build_voices_page())
        self._tabs.currentChanged.connect(self._pages.setCurrentIndex)
        ins.addWidget(self._tabs)
        ins.addWidget(self._pages)
        body.addWidget(self._inspector)
        root.addLayout(body, 1)

        self._summary = QLabel()
        self._summary.setObjectName("Muted")
        self._render_label = QLabel()
        self._render_label.setObjectName("Muted")
        foot = QHBoxLayout()
        foot.addWidget(self._summary, 1)
        foot.addWidget(self._render_label)
        root.addLayout(foot)

        self._mastering_blocked = lambda: ""
        self._file_panel = MasterFilePanel(
            project, app_root, lambda: self._master,
            loudness_cache=lambda: project_loudness_dir(
                self._app_root, self._project),
            blocked=lambda: self._mastering_blocked())
        self._file_panel.mastered.connect(self.file_mastered)
        self._file_panel.setMaximumWidth(760)
        file_page = QWidget()
        fl = QHBoxLayout(file_page)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.addWidget(self._file_panel, 1)
        fl.addStretch(0)
        self._view_stack.addWidget(file_page)
        self._views.currentChanged.connect(self._on_view_changed)
        if app is not None:
            app.aboutToQuit.connect(self._file_panel.cancel)

        self._poll = QTimer(self)
        self._poll.setInterval(100)
        self._poll.timeout.connect(self._poll_position)
        self._poll.start()

        self.set_project(project)

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------
    @property
    def timeline(self) -> MixTimelineWidget:
        return self._tl

    def _on_view_changed(self, index: int) -> None:
        self._view_stack.setCurrentIndex(index)
        if index == 1:
            self._file_panel.refresh(self._project)

    def show_finished_audio(self, entry_id: Optional[str] = None) -> None:
        """The "Finished audio" page, on one Previous Assemblies entry."""
        self._views.setCurrentIndex(1)
        self._file_panel.refresh(self._project, entry_id)

    def set_mastering_check(self, blocked: Callable[[], str]) -> None:
        self._mastering_blocked = blocked

    def set_project(self, project) -> None:
        if getattr(project, "id", "") != getattr(self._project, "id", ""):
            self.stop_render_all()
            self._render_run += 1       # its last signals are not ours
            self._render_stop = None
            self._show_rendering(False)
        self._project = project
        self._rendered = {}
        self.setWindowTitle("Mix & Master — {0}".format(
            getattr(project, "name", "")))
        self._pause_spin.blockSignals(True)
        self._pause_spin.setValue(chapter_pause_of(project))
        self._pause_spin.blockSignals(False)
        self._master = master_settings(project)
        self._analysis.clear()
        self._chapter_meters.clear()
        self._reports.clear()
        if hasattr(self, "_preset_combo"):
            self._load_master_controls()
        self._tl.select(None, emit=False)
        self.refresh(force=True)
        self._file_panel.refresh(project)

    def _scenes(self) -> List[object]:
        try:
            return list(self._scenes_provider() or [])
        except Exception:
            return []

    def _make_fingerprint(self, scenes) -> tuple:
        fp = []
        for s in scenes:
            combined = getattr(s, "combined_outputs", None) or []
            sel = getattr(s, "selected_output", None) or {}
            fp.append((getattr(s, "id", ""), getattr(s, "name", ""),
                       len(combined), len(getattr(s, "audio_assets", None)
                                          or []),
                       str(sel.get("id") if isinstance(sel, dict) else ""),
                       len(getattr(s, "text", "") or ""),
                       repr(getattr(s, "music_track", None) or {})))
        return (getattr(self._project, "id", ""),
                self._pause_spin.value(), tuple(fp))

    def refresh(self, force: bool = False) -> None:
        scenes = self._scenes()
        fp = self._make_fingerprint(scenes)
        if not force and fp == self._fingerprint:
            return
        self._fingerprint = fp
        layout = build_layout(scenes, self._app_root,
                              self._pause_spin.value())
        self._tl.set_layout(layout)
        self._tl.set_music({getattr(s, "id", ""): getattr(s, "music_track",
                                                          None) or {}
                            for s in scenes})
        self._update_summary()
        sel = self._tl.selected_index
        if sel is None and layout.chapters:
            self._tl.select(0, emit=False)
        self._update_inspector(self._tl.selected_index)
        self._load_peaks(layout)
        self.analyse_book()
        self._update_render_label()
        self._update_position_label()

    def _load_peaks(self, layout: TimelineLayout) -> None:
        self._generation += 1
        gen = self._generation
        todo = [(c.scene_id, c.audio_path) for c in layout.chapters
                if c.has_audio]
        cache_dir = project_peaks_dir(self._app_root, self._project)
        sig = self._sig

        def work():
            for scene_id, path in todo:
                if gen != self._generation:
                    return
                try:
                    peaks = load_or_compute_peaks(path, cache_dir)
                except Exception:
                    peaks = None
                sig.ready.emit(gen, scene_id, peaks)

        threading.Thread(target=work, name="mix-peaks", daemon=True).start()

    def _on_peaks_ready(self, gen: int, scene_id: str, peaks) -> None:
        if gen == self._generation and peaks is not None:
            self._tl.set_peaks(scene_id, peaks)

    # ------------------------------------------------------------------
    # UI updates
    # ------------------------------------------------------------------
    def _update_summary(self) -> None:
        chs = self._tl.timeline.chapters
        done = sum(1 for c in chs if c.status == STATUS_AUDIO)
        review = sum(1 for c in chs if c.status == STATUS_REVIEW)
        rest = len(chs) - done - review
        parts = ["{0} chapters".format(len(chs)),
                 format_time(self._tl.timeline.total_s, True),
                 "{0} with audio".format(done)]
        if rest:
            parts.append("{0} not generated (estimated length)".format(rest))
        if review:
            parts.append("{0} need review".format(review))
        parts.append("Space: play · double-click: zoom to chapter · "
                     "Ctrl+wheel: zoom")
        self._summary.setText("  ·  ".join(parts))

    def _update_inspector(self, index) -> None:
        chs = self._tl.timeline.chapters
        if index is None or not (0 <= index < len(chs)):
            self._ins_title.setText("No chapter selected")
            self._ins_body.setText("")
            self._open_scene_btn.setEnabled(False)
            self._play_chapter_btn.setEnabled(False)
            return
        ch = chs[index]
        hours = self._tl.timeline.total_s >= 3600
        status = {STATUS_AUDIO: ch.audio_label or "Audio",
                  STATUS_REVIEW: "Needs review — no usable audio"}.get(
                      ch.status, "Not generated — estimated length")
        rows = [("Chapter", "{0} of {1}".format(index + 1, len(chs))),
                ("Starts at", format_time(ch.start_s, hours)),
                ("Length", format_time(ch.duration_s, hours)),
                ("Audio", status),
                ("Blocks", str(len(ch.blocks)) if ch.blocks else "—")]
        if ch.audio_path:
            name = os.path.basename(ch.audio_path)
            if len(name) > 34:
                name = name[:15] + "\u2026" + name[-18:]
            rows.append(("File", name))
        meters = self._chapter_meters.get(ch.scene_id)
        if meters:
            rows.append(("Loudness", "{0} · peak {1}".format(
                _db(meters.get("integrated"), "LUFS"),
                _db(meters.get("true_peak"), "dBTP"))))
        if ch.reason and ch.status != STATUS_AUDIO:
            rows.append(("Note", ch.reason))
        html = "".join(
            "<p style='margin:2px 0'>{0}: <span style='color:#E8E8E8'>"
            "{1}</span></p>".format(k, _esc(v)) for k, v in rows)
        self._ins_title.setText(ch.name)
        self._ins_body.setText(html)
        self._open_scene_btn.setEnabled(True)
        self._play_chapter_btn.setEnabled(ch.has_audio)
        scene = self._scene_by_id(ch.scene_id)
        track = getattr(scene, "music_track", None) or {}
        self._track_box.setVisible(bool(track.get("clips")))
        if track.get("clips"):
            self._set_spin(self._music_level, track.get("gain_db", -14.0))
            self._set_spin(self._duck_depth,
                           (track.get("duck") or {}).get("depth_db", -12.0))
        if not self._tl.selected_clip[0]:
            self._ins_stack.setCurrentIndex(0)

    def _update_position_label(self) -> None:
        tl = self._tl.timeline
        hours = tl.total_s >= 3600
        self._pos_label.setText("{0} / {1}".format(
            format_time(self._tl.playhead, hours),
            format_time(tl.total_s, hours)))

    def _sync_scrollbar(self) -> None:
        total = self._tl.timeline.total_s
        span = self._tl.view_span
        self._scroll.blockSignals(True)
        self._scroll.setRange(0, max(0, int((total - span) * 10)))
        self._scroll.setPageStep(max(1, int(span * 10)))
        self._scroll.setValue(int(self._tl.view_start * 10))
        self._scroll.blockSignals(False)

    def _on_scroll(self, value: int) -> None:
        self._tl.scroll_to(value / 10.0)

    def _on_playhead_moved(self, _t: float) -> None:
        self._update_position_label()
        if self._playing_index is not None:
            # Clicking while playing restarts playback at the new point.
            self.play_from(self._tl.playhead)

    def _on_pause_changed(self, value: float) -> None:
        self.chapter_pause_changed.emit(float(value))
        self.refresh(force=True)

    def _on_open_scene(self) -> None:
        idx = self._tl.selected_index
        chs = self._tl.timeline.chapters
        if idx is not None and 0 <= idx < len(chs):
            self.open_scene_requested.emit(chs[idx].scene_id)

    def _on_play_chapter(self) -> None:
        idx = self._tl.selected_index
        chs = self._tl.timeline.chapters
        if idx is not None and 0 <= idx < len(chs):
            self._tl.set_playhead(chs[idx].start_s, emit=False, follow=True)
            self.play_from(chs[idx].start_s)

    # ------------------------------------------------------------------
    # Playback (raw speech through the bottom player)
    # ------------------------------------------------------------------
    def play_from(self, t: float) -> bool:
        tl = self._tl.timeline
        idx, local = tl.chapter_at(t)
        # Skip chapters without audio, forward.
        while idx is not None and idx < len(tl.chapters) and \
                not tl.chapters[idx].has_audio:
            idx += 1
            local = 0.0
        if idx is None or idx >= len(tl.chapters):
            self._playing_index = None
            self._set_play_button(False)
            return False
        ch = tl.chapters[idx]
        self._playing_index = idx
        self._last_pos = local
        self._tl.select(idx, emit=False)
        self._update_inspector(idx)
        self._render_token += 1
        self._playing_path = ""
        self._stop_window_player()
        if self._with_music.isChecked():
            # Mixed preview (voice balance + music + master), 2026-12-18:
            # short windows rendered just ahead of the playhead — sound in
            # about a second, no whole-chapter render.
            self._play_btn.setText("Loading\u2026")
            self._start_window_player(ch, float(local))
            return True
        self._start_path(ch.audio_path, float(local))
        return True

    def _window_source(self, ch):
        from engine.mix_window_preview import WindowSource
        scene = self._scene_by_id(ch.scene_id)
        track = getattr(scene, "music_track", None) or {}
        track = _clamped_track(track, ch.duration_s) if track.get(
            "clips") else None
        settings = self.master_settings()
        loud_cache = project_loudness_dir(self._app_root, self._project)
        analysis = dict(self._analysis)
        root, sig = self._app_root, self._sig
        from engine.audiobook_export import export_settings
        mode = export_settings(self._project).get("channels", "auto")
        book, opts, store = self._render_inputs()

        def rendered_fn(segs):
            from engine import audiobook_export as X
            from engine.chapter_renders import render_key
            mine = next((c for c in book if c.scene.id == ch.scene_id), None)
            if mine is None or opts.profile == X.PROFILE_ACX:
                return None            # ACX is kept at 44.1 kHz: play live
            o = X.resolved_options(opts, book, root)
            hit = store.find(ch.scene_id, render_key(
                mine.speech_path, mine.duration_s, track, root,
                X.EXPORT_SR, o.master, o.n_channels), segs)
            return hit[0] if hit else None

        def segs_fn():
            if not settings.get("voice_balance"):
                return None
            parts = chapter_parts(scene, ch.entry, ch.duration_s,
                                  tuple(settings["tag_offsets"]))
            values = analysis.get(ch.scene_id, (None, None))[1]
            if values is None:
                res = analyse_chapter(ch.audio_path, parts, loud_cache)
                values = res["parts"]
                sig.analysed.emit(ch.scene_id, parts, values,
                                  res["chapter"])
            analysis[ch.scene_id] = (parts, values)
            table = voice_table(list(analysis.values()), settings)
            return gain_segments(parts, part_gains(
                parts, values, table, settings), ch.duration_s)

        return WindowSource(ch.audio_path, ch.duration_s, track, root,
                            settings, channels=resolve_channels(
                                mode, [track], root),
                            cache_dir=loud_cache, segs_fn=segs_fn,
                            rendered_fn=rendered_fn)

    def _start_window_player(self, ch, offset: float) -> None:
        from engine.mix_window_preview import WindowPlayer
        device, volume = None, 1.0
        if self._output_provider is not None:
            try:
                device, volume = self._output_provider()
            except Exception:                # noqa: BLE001
                device, volume = None, 1.0
        self.stop_requested.emit()           # the bottom player stops
        player = WindowPlayer(self._window_source(ch), offset,
                              device=device, volume=volume)
        self._wplayer = player
        self._playing_path = ""
        player.start()

    def _stop_window_player(self) -> None:
        p, self._wplayer = self._wplayer, None
        if p is not None:
            p.stop()

    def _render_chapter(self, ch, offset: float) -> None:
        """Render ``ch`` through the whole chain in a background thread;
        ``offset`` < 0 = measure only (no playback)."""
        token = self._render_token
        scene = self._scene_by_id(ch.scene_id)
        track = getattr(scene, "music_track", None) or {}
        track = _clamped_track(track, ch.duration_s) if track.get(
            "clips") else None
        settings = self.master_settings()
        cache = project_preview_dir(self._app_root, self._project)
        loud_cache = project_loudness_dir(self._app_root, self._project)
        analysis = dict(self._analysis)
        root, sig = self._app_root, self._sig
        # The preview plays what the export makes: stereo when the
        # export's Channels choice resolves to stereo for this chapter.
        from engine.audiobook_export import export_settings
        mode = export_settings(self._project).get("channels", "auto")

        def work():
            try:
                segs = None
                parts = chapter_parts(scene, ch.entry, ch.duration_s,
                                      tuple(settings["tag_offsets"]))
                values = analysis.get(ch.scene_id, (None, None))[1]
                if values is None:
                    res = analyse_chapter(ch.audio_path, parts, loud_cache)
                    values = res["parts"]
                    sig.analysed.emit(ch.scene_id, parts, values,
                                      res["chapter"])
                if settings.get("voice_balance"):
                    analysis[ch.scene_id] = (parts, values)
                    table = voice_table(list(analysis.values()), settings)
                    segs = gain_segments(parts, part_gains(
                        parts, values, table, settings), ch.duration_s)
                path, report = render_preview_file(
                    ch.audio_path, ch.duration_s, track, root, cache,
                    speech_segments=segs, master=settings,
                    channels=resolve_channels(mode, [track], root))
            except Exception as exc:     # noqa: BLE001
                path, report = "", {"error": str(exc)}
            sig.rendered.emit(token, ch.scene_id, path, offset, report)

        threading.Thread(target=work, name="mix-render",
                         daemon=True).start()

    def _start_path(self, path: str, offset: float) -> None:
        self._playing_path = path
        self.play_requested.emit(path, offset)
        self._set_play_button(True)

    def _on_rendered(self, token: int, scene_id: str, path: str,
                     offset: float, report) -> None:
        if path and isinstance(report, dict) and report.get("master"):
            self._reports[scene_id] = report["master"]
            self._update_meters()
        if offset < 0:                     # "Measure chapter"
            self._measure_btn.setEnabled(True)
            self._measure_btn.setText("Measure chapter")
            if not path:
                QMessageBox.warning(self, "Mix & Master",
                                    "Could not measure the chapter:\n"
                                    + str((report or {}).get("error", "")))
            return
        if token != self._render_token or self._playing_index is None:
            return
        if not path:
            self._playing_index = None
            self._set_play_button(False)
            QMessageBox.warning(self, "Mix & Master",
                                "Could not render the preview:\n"
                                + str((report or {}).get("error", "")))
            return
        self._last_render_report = report
        self._start_path(path, offset)

    def toggle_play(self) -> None:
        if self._playing_index is not None:
            self.stop()
        else:
            self.play_from(self._tl.playhead)

    def stop(self) -> None:
        self._render_token += 1
        self._stop_window_player()
        self._playing_index = None
        self._set_play_button(False)
        self.stop_requested.emit()

    def _set_play_button(self, playing: bool) -> None:
        self._play_btn.setText("❚❚  Pause" if playing
                               else "▶  Play")

    def _poll_position(self) -> None:
        if self._wplayer is not None and self._playing_index is not None:
            self._poll_window_player()
            return
        if self._playing_index is None or self._position_provider is None:
            return
        try:
            path, pos, state = self._position_provider()
        except Exception:
            return
        tl = self._tl.timeline
        if not (0 <= self._playing_index < len(tl.chapters)):
            self._playing_index = None
            return
        ch = tl.chapters[self._playing_index]
        if not self._playing_path:
            return                      # still rendering the preview
        if os.path.normcase(path or "") != os.path.normcase(
                self._playing_path):
            # The bottom player was taken over by something else.
            self._playing_index = None
            self._set_play_button(False)
            return
        if state == "playing":
            self._last_pos = pos
            self._tl.set_playhead(ch.start_s + pos, emit=False, follow=True)
            self._update_position_label()
        elif state in ("stopped", "ended"):
            if self._last_pos >= ch.duration_s - 0.6:
                # Chapter finished: continue with the next one.
                nxt = ch.end_s + tl.chapter_pause_s
                self._tl.set_playhead(nxt, emit=False, follow=True)
                if not self.play_from(nxt):
                    self._update_position_label()
            else:
                self._playing_index = None
                self._set_play_button(False)

    def _poll_window_player(self) -> None:
        p = self._wplayer
        tl = self._tl.timeline
        if not (0 <= self._playing_index < len(tl.chapters)):
            self.stop()
            return
        ch = tl.chapters[self._playing_index]
        if p.state == "error":
            msg = p.error
            self.stop()
            QMessageBox.warning(self, "Mix & Master", msg)
            return
        if p.state == "buffering":
            self._play_btn.setText("Loading\u2026")
            return
        if p.state == "playing":
            self._set_play_button(True)
            self._last_pos = p.position_s
            self._tl.set_playhead(ch.start_s + self._last_pos, emit=False,
                                  follow=True)
            self._update_position_label()
        elif p.state == "ended":
            self._stop_window_player()
            nxt = ch.end_s + tl.chapter_pause_s
            self._tl.set_playhead(nxt, emit=False, follow=True)
            if not self.play_from(nxt):
                self._update_position_label()

    # ------------------------------------------------------------------
    # Music (T2)
    # ------------------------------------------------------------------
    def _scene_by_id(self, scene_id: str):
        for s in self._scenes():
            if getattr(s, "id", None) == scene_id:
                return s
        return None

    def _selected_chapter(self):
        idx = self._tl.selected_index
        chs = self._tl.timeline.chapters
        if idx is None or not (0 <= idx < len(chs)):
            return None, None
        ch = chs[idx]
        return ch, self._scene_by_id(ch.scene_id)

    def _on_add_music(self) -> None:
        ch, scene = self._selected_chapter()
        if scene is None:
            QMessageBox.information(self, "Add music",
                                    "Select a chapter first.")
            return
        exts = " ".join("*" + e for e in MUSIC_EXTS)
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add music to “{0}”".format(ch.name), "",
            "Audio ({0})".format(exts))
        if paths:
            self.add_music_files(paths)

    def _import_music(self, paths: Sequence[str]):
        """Copy the files into the project: [(rel path, name, seconds)];
        None (after a warning) when one cannot be read."""
        out = []
        try:
            for src in paths:
                rel, dur = import_music(src, self._app_root, self._project)
                out.append((rel, os.path.splitext(os.path.basename(src))[0],
                            dur))
        except Exception as exc:          # noqa: BLE001
            QMessageBox.warning(self, "Add music",
                                "Could not add the music:\n{0}".format(exc))
            return None
        return out

    def add_music_files(self, paths: Sequence[str]) -> bool:
        """Import the files and add them as clips to the selected chapter,
        then auto-place all its clips (current mode). Nothing changes when
        the music does not fit."""
        ch, scene = self._selected_chapter()
        if scene is None:
            return False
        imported = self._import_music(paths)
        if imported is None:
            return False
        ok, msg, note = self._place_new_music(ch, scene, imported)
        if not ok:
            QMessageBox.information(self, "Add music", msg)
            return False
        self._music_edited(scene.id)
        self._tl.select_clip(scene.id, ok)
        if note:
            self._summary.setText(note)
        return True

    def _on_add_music_all(self) -> None:
        exts = " ".join("*" + e for e in MUSIC_EXTS)
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add music to every chapter", "",
            "Audio ({0})".format(exts))
        if paths:
            self.add_music_to_all(paths)

    def add_music_to_all(self, paths: Sequence[str]) -> int:
        """The same music in every chapter that has audio (each one
        auto-placed on its own). Chapters without room keep what they had
        and are listed. Returns the number of chapters that got music."""
        chs = [c for c in self._tl.timeline.chapters if c.has_audio]
        if not chs:
            QMessageBox.information(self, "Add music",
                                    "No chapter has audio yet.")
            return 0
        imported = self._import_music(paths)
        if imported is None:
            return 0
        done, skipped = [], []
        for ch in chs:
            scene = self._scene_by_id(ch.scene_id)
            if scene is None:
                continue
            ok, msg, _note = self._place_new_music(ch, scene, imported)
            if ok:
                done.append(scene.id)
            else:
                skipped.append(ch.name)
        for sid in done:
            self._dirty_scenes.add(sid)
        if done:
            self._music_edited(done[0])
        text = "Music added to {0} of {1} chapters.".format(len(done),
                                                            len(chs))
        if skipped:
            names = "\n".join("  \u2022 " + n for n in skipped[:12])
            if len(skipped) > 12:
                names += "\n  \u2022 \u2026 and {0} more".format(
                    len(skipped) - 12)
            QMessageBox.information(
                self, "Add music", text + "\n\nNo room in:\n" + names)
        else:
            self._summary.setText(text)
        return len(done)

    def _place_new_music(self, ch, scene, imported):
        """Add ``imported`` as new clips of one chapter and auto-place
        them. Returns (id of the last new clip, or "" when nothing changed;
        reason; note)."""
        added = []
        for rel, name, dur in imported:
            clip = new_clip(rel, name, dur)
            clip["length_s"] = min(dur, ch.duration_s)
            clamp_clip(clip, ch.duration_s)
            added.append(clip)
        track = ensure_track(scene)
        clips = sorted(track["clips"], key=lambda c: c.get("start_s", 0.0))
        trial = copy.deepcopy(clips) + added
        # Too long together: shorten the NEW clips evenly so everything
        # fits in 90 % of the chapter (the existing clips keep their
        # length); refuse when they would get shorter than 5 s.
        old_total = sum(float(c.get("length_s", 0.0)) for c in clips)
        new_total = sum(float(c["length_s"]) for c in added)
        room = ch.duration_s * 0.9 - old_total
        note = ""
        if old_total + new_total > ch.duration_s:
            factor = room / new_total if new_total else 0.0
            if factor <= 0 or min(c["length_s"] for c in added) * factor < 5:
                if not track["clips"]:
                    scene.music_track = {}
                return "", ("There is no room for this music in “{0}” "
                            "({1} long).".format(
                                ch.name, format_time(ch.duration_s))), ""
            for c in added:
                c["length_s"] = c["length_s"] * factor
                clamp_clip(c, ch.duration_s)
            note = ("The new music was shortened to fit the chapter "
                    "(fade-out at the cut).")
        try:
            auto_place(trial, ch.duration_s, self._place_mode,
                       [b.time_s for b in ch.blocks])
        except PlacementError as exc:
            if not track["clips"]:
                scene.music_track = {}
            return "", str(exc), ""
        track["clips"] = trial
        return added[-1]["id"], "", note

    # ---- Clear music (2026-12-18) -------------------------------------
    def _update_music_menus(self) -> None:
        ch, scene = self._selected_chapter()
        name = ch.name if ch is not None else ""
        here = bool(scene is not None and clips_of(scene))
        self._add_here_action.setEnabled(scene is not None)
        self._add_here_action.setText(
            "To “{0}”\u2026".format(name) if name
            else "To the selected chapter\u2026")
        self._clear_here_action.setEnabled(here)
        self._clear_here_action.setText(
            "From “{0}”\u2026".format(name) if name
            else "From the selected chapter\u2026")
        self._clear_all_action.setEnabled(
            any(clips_of(s) for s in self._scenes()))
        self._undo_clear_action.setEnabled(bool(self._cleared_tracks))

    def clear_music(self, scope: str, confirm: bool = True) -> int:
        """Remove every music clip of the selected chapter (``chapter``)
        or of the whole book (``book``). Asks first; Undo clear brings
        them back. Returns the number of clips removed."""
        if scope == "chapter":
            ch, scene = self._selected_chapter()
            scenes = [scene] if scene is not None else []
            where = "“{0}”".format(ch.name) if ch is not None else ""
        else:
            scenes = list(self._scenes())
            where = "the whole book"
        scenes = [s for s in scenes if clips_of(s)]
        n = sum(len(clips_of(s)) for s in scenes)
        if not n:
            return 0
        if confirm:
            answer = QMessageBox.question(
                self, "Clear music",
                "Remove all {0} music clip{1} from {2}?\n\nThe music "
                "files stay in the project; Clear music \u2192 Undo clear "
                "brings the clips back.".format(
                    n, "" if n == 1 else "s", where),
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return 0
        self._cleared_tracks = {s.id: copy.deepcopy(s.music_track)
                                for s in scenes}
        for s in scenes:
            s.music_track = {}
            self._dirty_scenes.add(s.id)
        self._tl.select_clip("", "")
        self._music_edited(scenes[0].id)
        self._summary.setText("{0} music clip{1} removed.".format(
            n, "" if n == 1 else "s"))
        return n

    def undo_clear_music(self) -> bool:
        saved, self._cleared_tracks = self._cleared_tracks, {}
        restored = []
        for sid, track in saved.items():
            scene = self._scene_by_id(sid)
            if scene is not None:
                scene.music_track = track
                self._dirty_scenes.add(sid)
                restored.append(sid)
        if restored:
            self._music_edited(restored[0])
        return bool(restored)

    def auto_place_selected(self, mode: str) -> bool:
        self._place_mode = mode
        ch, scene = self._selected_chapter()
        track = getattr(scene, "music_track", None) or {}
        if not track.get("clips"):
            return False
        clips = sorted(track["clips"], key=lambda c: c.get("start_s", 0.0))
        trial = copy.deepcopy(clips)
        try:
            auto_place(trial, ch.duration_s, mode,
                       [b.time_s for b in ch.blocks])
        except PlacementError as exc:
            QMessageBox.information(self, "Auto-place", str(exc))
            return False
        track["clips"] = trial
        self._music_edited(scene.id)
        return True

    def remove_selected_clip(self) -> None:
        sid, cid = self._tl.selected_clip
        scene = self._scene_by_id(sid)
        track = getattr(scene, "music_track", None) or {}
        clips = track.get("clips") or []
        track["clips"] = [c for c in clips if c.get("id") != cid]
        if not track["clips"]:
            scene.music_track = {}
        self._tl.select_clip("", "")
        self._music_edited(sid)

    def _on_clip_selected(self, scene_id: str, clip_id: str) -> None:
        clip = self._tl.clip_by_id(scene_id, clip_id) if scene_id else None
        if clip is None:
            self._ins_stack.setCurrentIndex(0)
            self._update_inspector(self._tl.selected_index)
            return
        self._ins_stack.setCurrentIndex(1)
        self._fill_clip_inspector(scene_id, clip)

    def _fill_clip_inspector(self, scene_id: str, clip) -> None:
        idx = self._tl.timeline.index_of(scene_id)
        ch = self._tl.timeline.chapters[idx] if idx is not None else None
        self._clip_title.setText(clip.get("name", "Music"))
        src = float(clip.get("source_s", 0.0))
        self._clip_info.setText("{0} · file {1}".format(
            ch.name if ch else "", format_time(src)))
        self._clip_info.setWordWrap(True)
        self._set_spin(self._clip_start, clip.get("start_s", 0.0))
        self._set_spin(self._clip_len, clip.get("length_s", 0.0))
        self._set_spin(self._clip_gain, clip.get("gain_db", 0.0))
        self._set_spin(self._clip_fin, clip.get("fade_in_s", 0.0))
        self._set_spin(self._clip_fout, clip.get("fade_out_s", 0.0))
        self._clip_loop.blockSignals(True)
        self._clip_loop.setChecked(bool(clip.get("loop")))
        self._clip_loop.blockSignals(False)

    def _on_clip_edited(self, *_args) -> None:
        sid, cid = self._tl.selected_clip
        clip = self._tl.clip_by_id(sid, cid) if sid else None
        idx = self._tl.timeline.index_of(sid) if sid else None
        if clip is None or idx is None:
            return
        ch = self._tl.timeline.chapters[idx]
        scene = self._scene_by_id(sid)
        before = dict(clip)
        clip["loop"] = self._clip_loop.isChecked()
        clip["start_s"] = self._clip_start.value()
        clip["length_s"] = self._clip_len.value()
        clip["gain_db"] = self._clip_gain.value()
        clip["fade_in_s"] = self._clip_fin.value()
        clip["fade_out_s"] = self._clip_fout.value()
        clamp_clip(clip, ch.duration_s)
        others = [c for c in clips_of(scene) if c is not clip]
        if any(clip["start_s"] < clip_end(o) - 1e-6
               and o.get("start_s", 0.0) < clip_end(clip) - 1e-6
               for o in others):
            clip.clear()                 # would overlap: undo this edit
            clip.update(before)
        self._fill_clip_inspector(sid, clip)
        self._music_edited(sid)

    def _on_clip_moved(self, scene_id: str, clip_id: str) -> None:
        clip = self._tl.clip_by_id(scene_id, clip_id)
        if clip is not None:
            self._fill_clip_inspector(scene_id, clip)
        self._music_edited(scene_id)

    def _on_track_edited(self, *_args) -> None:
        ch, scene = self._selected_chapter()
        track = getattr(scene, "music_track", None) or {}
        if not track.get("clips"):
            return
        track["gain_db"] = self._music_level.value()
        track.setdefault("duck", {})["depth_db"] = self._duck_depth.value()
        self._music_edited(scene.id)

    def _music_edited(self, scene_id: str) -> None:
        """A music change: redraw, restart a mixed playback, save soon."""
        self._renders_changed()
        self._tl.set_music({getattr(s, "id", ""): getattr(
            s, "music_track", None) or {} for s in self._scenes()})
        self._fingerprint = self._make_fingerprint(self._scenes())
        self._dirty_scenes.add(scene_id)
        self._save_timer.start()
        if self._playing_index is not None and self._with_music.isChecked():
            self.play_from(self._tl.playhead)
        self._update_meters()

    def _flush_music_changes(self) -> None:
        self._save_timer.stop()
        dirty, self._dirty_scenes = self._dirty_scenes, set()
        for sid in dirty:
            self.music_changed.emit(sid)
        if self._master_dirty:
            self._master_dirty = False
            self.master_changed.emit(copy.deepcopy(self._master))

    def _on_ab_toggled(self, _on: bool) -> None:
        if self._playing_index is not None:
            self.play_from(self._tl.playhead)

    # ------------------------------------------------------------------
    # Render all (13.20)
    # ------------------------------------------------------------------
    @property
    def rendering_all(self) -> bool:
        return self._render_stop is not None

    def _render_inputs(self):
        """(chapters, export options, store) as the export would use them
        now; the chapters are a snapshot (safe in a thread)."""
        from engine.audiobook_export import (
            ExportOptions, chapters_from_layout, export_settings,
        )
        from engine.chapter_renders import (
            RenderStore, project_render_dir, snapshot,
        )
        chapters, _skipped = chapters_from_layout(self._tl.timeline,
                                                  self._scenes())
        st = export_settings(self._project)
        opts = ExportOptions(profile=st["profile"],
                             single_format=st["single_format"],
                             channels=st["channels"],
                             master=self.master_settings())
        return snapshot(chapters), opts, RenderStore(
            project_render_dir(self._app_root, self._project))

    def set_generation_lock(self, reason: str = "") -> None:
        """P3.51: no render or export while audio is generated (the
        chapters may still change). Listening goes on; a render that
        already runs can be stopped."""
        if reason == self._generation_lock:
            return
        self._generation_lock = reason
        for btn in (self._render_btn, self._export_btn):
            if btn not in self._lock_tips:
                self._lock_tips[btn] = btn.toolTip()
            btn.setToolTip(reason or self._lock_tips[btn])
        self._export_btn.setEnabled(not reason)
        self._render_btn.setEnabled(not reason or self.rendering_all)

    def toggle_render_all(self) -> None:
        if self._generation_lock and not self.rendering_all:
            return
        if self.rendering_all:
            self.stop_render_all()
            self._render_btn.setEnabled(False)
            self._render_label.setText("Stopping\u2026")
        else:
            self.render_all()

    def render_all(self) -> bool:
        """Render every chapter that is not up to date, in the
        background; playback and editing go on."""
        if self.rendering_all:
            return False
        self._flush_music_changes()
        self.refresh()                 # a combine since the last look
        chapters, opts, store = self._render_inputs()
        if not chapters:
            QMessageBox.information(self, "Render all",
                                    "No chapter has audio to render.")
            return False
        from engine.audiobook_export import ExportCancelled
        from engine.chapter_renders import render_all
        self._render_run += 1
        run, stop = self._render_run, threading.Event()
        self._render_stop = stop
        self._render_check_gen += 1    # a running check is outdated
        root, sig = self._app_root, self._sig
        cache = project_loudness_dir(self._app_root, self._project)
        self._show_rendering(True)
        self._render_label.setText("Render all: measuring voices\u2026")

        def work():
            outcome, message = "done", ""
            try:
                render_all(chapters, opts, root, store, cache,
                           lambda d, n, _s: sig.render_progress.emit(
                               run, d, n), stop.is_set)
            except ExportCancelled:
                outcome = "stopped"
            except Exception as exc:         # noqa: BLE001
                outcome, message = "failed", str(exc) or type(exc).__name__
            try:
                sig.render_done.emit(run, outcome, message)
            except RuntimeError:             # the window is gone
                pass

        threading.Thread(target=work, name="render-all", daemon=True).start()
        return True

    def stop_render_all(self) -> None:
        if self._render_stop is not None:
            self._render_stop.set()

    def _show_rendering(self, on: bool) -> None:
        self._render_btn.setText("Stop render" if on else "Render all")
        self._render_btn.setEnabled(on or not self._generation_lock)

    def _on_render_progress(self, run: int, done: int, total: int) -> None:
        if run != self._render_run or self._render_stop is None or \
                self._render_stop.is_set():
            return
        self._render_label.setText(
            "Rendering\u2026 {0} / {1} chapters done".format(done, total))

    def _on_render_done(self, run: int, outcome: str, message: str) -> None:
        if run != self._render_run:
            return
        self._render_stop = None
        self._show_rendering(False)
        self._render_label.setText("")
        self._check_renders(force=True)
        if outcome == "failed":
            QMessageBox.warning(self, "Render all",
                                "Could not render all chapters:\n" + message)

    def _renders_changed(self) -> None:
        """Something that shapes the sound was edited: look again soon."""
        self._render_check_gen += 1
        self._render_check_timer.start()

    def _check_renders(self, force: bool = False) -> None:
        """Which stored chapters are up to date (in the background)."""
        if self.rendering_all or not (self._analysis_ready or force):
            return
        self._render_check_gen += 1
        gen = self._render_check_gen
        chapters, opts, store = self._render_inputs()
        root, sig = self._app_root, self._sig
        cache = project_loudness_dir(self._app_root, self._project)

        def work():
            from engine.chapter_renders import rendered_scenes
            try:
                res = rendered_scenes(chapters, opts, root, store, cache,
                                      lambda: gen != self._render_check_gen)
            except Exception:                # noqa: BLE001
                res = None                   # outdated or unreadable
            try:
                sig.render_status.emit(gen, res)
            except RuntimeError:
                pass

        threading.Thread(target=work, name="render-check",
                         daemon=True).start()

    def _on_render_status(self, gen: int, res) -> None:
        if gen != self._render_check_gen or res is None:
            return
        self._rendered = dict(res)
        self._update_render_label()

    def _update_render_label(self) -> None:
        if self.rendering_all:
            return
        n = len(self._rendered)
        ok = sum(1 for v in self._rendered.values() if v)
        if not ok:
            text = ""
        elif ok == n:
            text = "All {0} chapters rendered".format(n)
        else:
            text = "{0} of {1} chapters rendered".format(ok, n)
        self._render_label.setText(text)

    # ------------------------------------------------------------------
    # Master + voice balance (T3)
    # ------------------------------------------------------------------
    def open_export_dialog(self, show: bool = True):
        """Export… — the audiobook export dialog for the current book."""
        from engine.audiobook_export import (
            chapters_from_layout, export_settings,
        )
        from ui.panels.audiobook_export_dialog import AudiobookExportDialog
        if self.rendering_all:
            QMessageBox.information(
                self, "Export", "Render all is still running.\n\nWait for "
                "it, or press Stop render first: the finished chapters are "
                "kept and the export uses them.")
            return None
        self._flush_music_changes()     # also saves pending master edits
        scenes = self._scenes()
        layout = build_layout(scenes, self._app_root,
                              self._pause_spin.value())
        chapters, skipped = chapters_from_layout(layout, scenes)
        dlg = AudiobookExportDialog(
            chapters, skipped, export_settings(self._project),
            self.master_settings(), self._app_root,
            project_loudness_dir(self._app_root, self._project),
            self._pause_spin.value(), parent=self,
            render_store=self._render_inputs()[2])
        dlg.settings_changed.connect(self.export_settings_changed.emit)
        dlg.settings_changed.connect(lambda _s: self._renders_changed())
        self._export_dialog = dlg
        if show:
            dlg.open()
        return dlg

    def master_settings(self) -> dict:
        return copy.deepcopy(self._master)

    def _build_master_page(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 12, 12, 4)   # clear of the scroll bar
        v.setSpacing(8)
        # One grid for every row, so the labels and the fields line up. No
        # field may ask for more than the panel has (the page would grow
        # wider than the panel and be cut off on the right).
        grid = self._field_grid()
        self._preset_combo = QComboBox()
        self._user_presets: dict = {}
        self._fill_preset_combo()
        self._preset_combo.currentIndexChanged.connect(self._on_preset)
        self._save_preset_btn = QPushButton("Save\u2026")
        self._save_preset_btn.setObjectName("ToolButton")
        self._save_preset_btn.setToolTip(
            "Save the whole chain (preset, levels, voice balance, EQ) under "
            "a name — available in every project.")
        self._save_preset_btn.clicked.connect(lambda: self.save_user_preset())
        self._delete_preset_btn = QPushButton("Delete")
        self._delete_preset_btn.setObjectName("ToolButton")
        self._delete_preset_btn.setToolTip("Delete the selected saved preset.")
        self._delete_preset_btn.clicked.connect(lambda: self.delete_user_preset())
        self._preset_note = QLabel()
        self._preset_note.setObjectName("Muted")
        self._preset_note.setWordWrap(True)
        self._target_spin = self._spin(-30.0, -6.0, 0.5, " LUFS",
                                       self._on_master_edited)
        self._ceiling_spin = self._spin(-6.0, 0.0, 0.5, " dBTP",
                                        self._on_master_edited)
        self._balance_chk = QCheckBox("Balance voices")
        self._balance_chk.setToolTip(
            "Bring every voice to the same speech level; whispered and "
            "shouted parts keep their intended difference (Voices tab).")
        self._balance_chk.toggled.connect(self._on_master_edited)
        self._speech_spin = self._spin(-30.0, -10.0, 0.5, " LUFS",
                                       self._on_master_edited)
        self._speech_spin.setToolTip(
            "Common speech level of the voices before the preset target.")
        self._range_slider = QSlider(Qt.Orientation.Horizontal)
        self._range_slider.setRange(0, 100)
        self._range_slider.setToolTip(
            "Dramatic range. 0 %: every part exactly at its voice level "
            "(± tag offset). 100 %: the raw differences between parts are "
            "kept.")
        self._range_slider.valueChanged.connect(self._on_master_edited)
        self._range_label = QLabel()
        self._range_label.setObjectName("Muted")
        rng = QHBoxLayout()
        rng.setSpacing(10)
        rng.addWidget(self._range_slider, 1)
        rng.addWidget(self._range_label)
        # Preset-first (user, 2026-12-15): named choices are the main
        # UI; the raw values live folded under "Fine-tune".
        self._add_field(grid, "Loudness", self._preset_combo)
        prow = QHBoxLayout()
        prow.setSpacing(8)
        prow.setContentsMargins(0, 4, 0, 0)
        for b in (self._save_preset_btn, self._delete_preset_btn):
            b.setMinimumWidth(56)
        prow.addWidget(self._save_preset_btn)
        prow.addWidget(self._delete_preset_btn)
        prow.addStretch(1)
        self._add_field(grid, "", self._preset_note)
        self._add_field(grid, "", prow)
        v.addLayout(grid)
        # Voice tone (EQ presets)
        self._tone_combo = QComboBox()
        for key in TONE_ORDER:
            self._tone_combo.addItem(TONE_PRESETS[key]["label"], key)
        self._tone_combo.addItem("Custom (fine-tuned)", TONE_CUSTOM)
        self._tone_combo.setToolTip(
            "The colour of the voices (master EQ), applied before level and "
            "limiter.")
        self._tone_combo.currentIndexChanged.connect(self._on_tone)
        self._tone_note = QLabel()
        self._tone_note.setObjectName("Muted")
        self._tone_note.setWordWrap(True)
        self._tone_note.setMinimumWidth(10)
        self._add_field(grid, "Voice tone", self._tone_combo)
        self._add_field(grid, "", self._tone_note)
        # Voice balance + dynamics
        self._add_field(grid, "Voices", self._balance_chk)
        self._dyn_combo = QComboBox()
        for key, label, _val, _note in DYNAMICS_PRESETS:
            self._dyn_combo.addItem(label, key)
        self._dyn_combo.addItem("Custom (fine-tuned)", DYNAMICS_CUSTOM)
        self._dyn_combo.setToolTip(
            "How much of the loud / quiet difference between parts "
            "(whisper, shout) is kept when the voices are balanced.")
        self._dyn_combo.currentIndexChanged.connect(self._on_dynamics)
        self._dyn_note = QLabel()
        self._dyn_note.setObjectName("Muted")
        self._dyn_note.setWordWrap(True)
        self._dyn_note.setMinimumWidth(10)
        self._add_field(grid, "Dynamics", self._dyn_combo)
        self._add_field(grid, "", self._dyn_note)
        v.addSpacing(10)
        # Fine-tune (folded): the raw values
        self._fine_btn = QToolButton()
        self._fine_btn.setObjectName("ToolButton")
        self._fine_btn.setText("Fine-tune")
        self._fine_btn.setCheckable(True)
        self._fine_btn.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._fine_btn.setArrowType(Qt.ArrowType.RightArrow)
        self._fine_btn.setToolTip(
            "Exact values: target, ceiling, speech level, dramatic range "
            "and the EQ curve. Changing them makes the choice above "
            "\u201cCustom\u201d.")
        self._fine_btn.toggled.connect(self.set_fine_tune_open)
        v.addWidget(self._fine_btn)
        self._fine_box = QWidget()
        fv = QVBoxLayout(self._fine_box)
        fv.setContentsMargins(0, 8, 0, 0)
        fv.setSpacing(12)
        grid2 = self._field_grid()
        self._add_field(grid2, "Target", self._target_spin)
        self._add_field(grid2, "Ceiling", self._ceiling_spin)
        self._add_field(grid2, "Speech level", self._speech_spin)
        self._add_field(grid2, "Range", rng)
        fv.addLayout(grid2)
        eq_row = QHBoxLayout()
        eq_row.setSpacing(6)
        self._eq_label = QLabel()
        self._eq_label.setObjectName("Muted")
        self._eq_label.setWordWrap(True)          # never widens the panel
        self._eq_label.setMinimumWidth(10)
        self._eq_reset = QPushButton("Reset")
        self._eq_reset.setObjectName("ToolButton")
        self._eq_reset.setToolTip("Back to the Natural tone.")
        self._eq_reset.clicked.connect(self._on_eq_reset)
        eq_row.addWidget(self._eq_label, 1)
        eq_row.addWidget(self._eq_reset, 0, Qt.AlignmentFlag.AlignTop)
        self._add_field(grid2, "EQ", eq_row)
        self._eq_curve = EqCurveWidget()
        self._eq_curve.changed.connect(self._on_eq_dragged)
        self._eq_curve.edit_finished.connect(self._on_eq_finished)
        fv.addWidget(self._eq_curve)
        self._fine_box.setVisible(False)
        v.addWidget(self._fine_box)
        self._meters_title = QLabel()
        self._meters_title.setObjectName("InspectorTitle")
        self._meters = QLabel()
        self._meters.setObjectName("Muted")
        self._meters.setTextFormat(Qt.TextFormat.RichText)
        self._meters.setWordWrap(True)
        self._meters.setMinimumWidth(10)
        self._meters_title.setWordWrap(True)
        self._meters_title.setMinimumWidth(10)
        v.addSpacing(12)
        v.addWidget(self._meters_title)
        v.addWidget(self._meters)
        v.addStretch(1)
        self._measure_btn = QPushButton("Measure chapter")
        self._measure_btn.setObjectName("ToolButton")
        self._measure_btn.setToolTip(
            "Render the selected chapter through the chain and show the "
            "meters before → after (also done whenever it is played).")
        self._measure_btn.clicked.connect(self.measure_selected)
        v.addWidget(self._measure_btn)
        self._load_master_controls()
        scroll = QScrollArea()
        scroll.setWidget(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget"
                             " { background: transparent; }")
        return scroll

    def _build_voices_page(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 12, 0, 0)
        v.setSpacing(10)
        self._voices_status = QLabel()
        self._voices_status.setObjectName("Muted")
        self._voices_status.setWordWrap(True)
        self._voices_table = QTableWidget(0, 4)
        self._voices_table.setHorizontalHeaderLabels(
            ["Voice", "Level", "Gain", "Trim"])
        self._voices_table.verticalHeader().setVisible(False)
        self._voices_table.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection)
        self._voices_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self._voices_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c, w in ((1, 60), (2, 56), (3, 66)):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Fixed)
            self._voices_table.setColumnWidth(c, w)
        self._voices_warn = QLabel()
        self._voices_warn.setObjectName("Bad")
        self._voices_warn.setWordWrap(True)
        v.addWidget(self._voices_status)
        v.addWidget(self._voices_table, 1)
        v.addWidget(self._voices_warn)
        return page

    # Presets (T5: + saved user presets) --------------------------------
    def _presets_path(self) -> str:
        return user_presets_path(self._app_root)

    def _fill_preset_combo(self) -> None:
        combo = self._preset_combo
        combo.blockSignals(True)
        combo.clear()
        for key in PRESET_ORDER:
            combo.addItem(PRESETS[key]["label"], key)
        self._user_presets = load_user_presets(self._presets_path())
        if self._user_presets:
            combo.insertSeparator(combo.count())
            for name in sorted(self._user_presets, key=str.lower):
                combo.addItem("\u2605 " + name, "user:" + name)
        combo.blockSignals(False)

    def _select_preset_entry(self) -> None:
        m = self._master
        name = m.get("user_preset") or ""
        key = "user:" + name if name in self._user_presets else m["preset"]
        if not name or name not in self._user_presets:
            m["user_preset"] = ""
        self._preset_combo.blockSignals(True)
        self._preset_combo.setCurrentIndex(
            max(0, self._preset_combo.findData(key)))
        self._preset_combo.blockSignals(False)
        if hasattr(self, "_delete_preset_btn"):
            self._delete_preset_btn.setEnabled(bool(m.get("user_preset")))

    def user_preset_names(self) -> list:
        return sorted(self._user_presets, key=str.lower)

    def save_user_preset(self, name: Optional[str] = None) -> bool:
        if name is None:
            name, ok = QInputDialog.getText(
                self, "Save preset", "Name of the preset:",
                text=self._master.get("user_preset") or "")
            if not ok:
                return False
        name = (name or "").strip()
        if not name:
            return False
        try:
            save_user_preset(self._presets_path(), name, self._master)
        except Exception as exc:          # noqa: BLE001
            QMessageBox.warning(self, "Save preset",
                                "Could not save the preset:\n{0}".format(exc))
            return False
        self._master["user_preset"] = name
        self._fill_preset_combo()
        self._select_preset_entry()
        self._master_edited()
        return True

    def delete_user_preset(self, confirm: bool = True) -> bool:
        name = self._master.get("user_preset") or ""
        if not name:
            return False
        if confirm and QMessageBox.question(
                self, "Delete preset",
                "Delete the saved preset \u201c{0}\u201d?\n\nProjects that "
                "use its settings keep them.".format(name)) != \
                QMessageBox.StandardButton.Yes:
            return False
        delete_user_preset(self._presets_path(), name)
        self._master["user_preset"] = ""
        self._fill_preset_combo()
        self._select_preset_entry()
        self._master_edited()
        return True

    # EQ (T5) ----------------------------------------------------------
    def set_fine_tune_open(self, open_: bool) -> None:
        self._fine_btn.blockSignals(True)
        self._fine_btn.setChecked(bool(open_))
        self._fine_btn.blockSignals(False)
        self._fine_btn.setArrowType(Qt.ArrowType.DownArrow if open_
                                    else Qt.ArrowType.RightArrow)
        self._fine_box.setVisible(bool(open_))

    def _sync_eq_widgets(self) -> None:
        eq = self._master.get("eq") or default_eq()
        off = self._master.get("preset") == "off"
        tone = match_tone(eq)
        self._tone_combo.blockSignals(True)
        self._tone_combo.setCurrentIndex(
            max(0, self._tone_combo.findData(tone)))
        self._tone_combo.blockSignals(False)
        self._tone_combo.setEnabled(not off)
        self._tone_note.setText(
            "Not used with the Off preset." if off else
            TONE_PRESETS[tone]["note"] if tone in TONE_PRESETS else
            "Fine-tuned: " + (describe_eq(eq) if eq.get("enabled")
                              else "off"))
        self._eq_curve.set_eq(eq)
        self._eq_curve.setEnabled(bool(eq.get("enabled")) and not off)
        self._eq_label.setText("not used with Off" if off else
                               describe_eq(eq) if eq.get("enabled")
                               else "off")

    def _eq_edited(self) -> None:
        self._master["user_preset"] = ""
        self._select_preset_entry()
        self._sync_eq_widgets()
        self._master_edited()

    def _on_tone(self, _index: int) -> None:
        key = self._tone_combo.currentData()
        if key == TONE_CUSTOM:              # pick "Custom" = open the curve
            self.set_fine_tune_open(True)
            self._sync_eq_widgets()
            return
        self._master["eq"] = tone_eq(key)
        self._eq_edited()

    def _on_dynamics(self, _index: int) -> None:
        key = self._dyn_combo.currentData()
        if key == DYNAMICS_CUSTOM:
            self.set_fine_tune_open(True)
            self._sync_master_widgets()
            return
        self._range_slider.blockSignals(True)
        self._range_slider.setValue(int(round(dynamics_value(key) * 100)))
        self._range_slider.blockSignals(False)
        self._on_master_edited()

    def _on_eq_dragged(self, eq: dict) -> None:
        self._master["eq"] = eq            # saved / played on release
        self._eq_label.setText(describe_eq(eq))

    def _on_eq_finished(self) -> None:
        self._master["eq"] = self._eq_curve.eq()
        self._eq_edited()

    def _on_eq_reset(self) -> None:
        self._master["eq"] = tone_eq("natural")
        self._eq_edited()

    def _load_master_controls(self) -> None:
        m = self._master
        widgets = (self._preset_combo, self._target_spin, self._ceiling_spin,
                   self._balance_chk, self._speech_spin, self._range_slider)
        for w in widgets:
            w.blockSignals(True)
        self._select_preset_entry()
        self._target_spin.setValue(float(m.get("target") or -18.0))
        self._ceiling_spin.setValue(float(m.get("ceiling_db", -1.0)))
        self._balance_chk.setChecked(bool(m.get("voice_balance")))
        self._speech_spin.setValue(float(m.get("speech_level_lufs", -18.0)))
        self._range_slider.setValue(int(round(
            float(m.get("dramatic_range", 0.5)) * 100)))
        for w in widgets:
            w.blockSignals(False)
        self._sync_master_widgets()
        self._sync_eq_widgets()

    def _sync_master_widgets(self) -> None:
        m = self._master
        preset = PRESETS[m["preset"]]
        mode = preset_mode(m)
        custom = m["preset"] == "custom"
        self._target_spin.setEnabled(custom)
        self._ceiling_spin.setEnabled(custom)
        self._target_spin.setVisible(mode is not None)
        self._target_spin.setSuffix(" LUFS" if mode == MODE_LUFS
                                    else " dB RMS")
        self._preset_note.setText(preset["note"])
        self._speech_spin.setEnabled(bool(m.get("voice_balance")))
        self._range_slider.setEnabled(bool(m.get("voice_balance")))
        self._range_label.setText("{0} %".format(self._range_slider.value()))
        dyn = match_dynamics(float(m.get("dramatic_range", 0.5)))
        self._dyn_combo.blockSignals(True)
        self._dyn_combo.setCurrentIndex(max(0, self._dyn_combo.findData(dyn)))
        self._dyn_combo.blockSignals(False)
        self._dyn_combo.setEnabled(bool(m.get("voice_balance")))
        notes = {k: n for k, _l, _v, n in DYNAMICS_PRESETS}
        self._dyn_note.setText(
            notes.get(dyn) or "Fine-tuned: {0} % of the raw difference "
            "is kept.".format(self._range_slider.value()))
        self._dyn_note.setVisible(bool(m.get("voice_balance")))

    def _on_preset(self, _index: int) -> None:
        data = self._preset_combo.currentData() or ""
        if data.startswith("user:"):
            name = data[5:]
            payload = self._user_presets.get(name)
            if payload is None:
                return
            apply_user_preset(self._master, name, payload)
        else:
            apply_preset(self._master, data)
            self._master["user_preset"] = ""
            if data == "custom":            # custom levels = exact values
                self.set_fine_tune_open(True)
        self._load_master_controls()
        self._master_edited()

    def _on_master_edited(self, *_args) -> None:
        m = self._master
        if m["preset"] == "custom":
            m["target"] = self._target_spin.value()
            m["ceiling_db"] = self._ceiling_spin.value()
        m["voice_balance"] = self._balance_chk.isChecked()
        m["speech_level_lufs"] = self._speech_spin.value()
        m["dramatic_range"] = self._range_slider.value() / 100.0
        m["user_preset"] = ""              # edited: no longer the saved one
        self._select_preset_entry()
        self._sync_master_widgets()
        self._master_edited()

    def _on_trim(self, voice: str, value: float) -> None:
        self._master.setdefault("voice_trims", {})[voice] = round(value, 1)
        self._update_voice_table()
        self._master_edited()

    def _master_edited(self) -> None:
        self._master_dirty = True
        self._save_timer.start()
        self._renders_changed()
        self._reports.clear()           # meters belong to the old settings
        self._update_meters()
        if self._playing_index is not None and self._with_music.isChecked():
            self.play_from(self._tl.playhead)

    # Book analysis ----------------------------------------------------
    def analyse_book(self) -> None:
        """Measure every chapter's parts in the background (cached per
        speech file) to fill the voice table."""
        self._analysis_ready = False
        self._analysis_gen += 1
        gen = self._analysis_gen
        todo = []
        tags = tuple(self._master.get("tag_offsets") or ())
        for ch in self._tl.timeline.chapters:
            if not ch.has_audio:
                continue
            scene = self._scene_by_id(ch.scene_id)
            todo.append((ch.scene_id, ch.audio_path, chapter_parts(
                scene, ch.entry, ch.duration_s, tags)))
        cache = project_loudness_dir(self._app_root, self._project)
        sig = self._sig
        total = len(todo)
        self._on_analysis_progress(gen, 0, total)

        def work():
            for i, (sid, path, parts) in enumerate(todo):
                if gen != self._analysis_gen:
                    return
                try:
                    res = analyse_chapter(path, parts, cache)
                    sig.analysed.emit(sid, parts, res["parts"],
                                      res["chapter"])
                except Exception:          # noqa: BLE001
                    pass
                sig.analysis_progress.emit(gen, i + 1, total)

        threading.Thread(target=work, name="mix-loudness",
                         daemon=True).start()

    def _on_analysed(self, scene_id: str, parts, values, meters) -> None:
        self._analysis[scene_id] = (parts, values)
        self._chapter_meters[scene_id] = meters
        self._update_voice_table()
        idx = self._tl.selected_index
        chs = self._tl.timeline.chapters
        if idx is not None and 0 <= idx < len(chs) and \
                chs[idx].scene_id == scene_id and \
                self._ins_stack.currentIndex() == 0:
            self._update_inspector(idx)

    def _on_analysis_progress(self, gen: int, done: int, total: int) -> None:
        if gen != self._analysis_gen:
            return
        if total == 0:
            text = "No chapter has audio yet."
        elif done < total:
            text = "Measuring chapters\u2026 {0} / {1}".format(done, total)
        else:
            text = "{0} chapter(s) measured. Level = median speech " \
                   "loudness of the voice's untagged parts.".format(total)
            self._analysis_ready = True
            self._renders_changed()
        self._voices_status.setText(text)

    def voice_rows(self) -> dict:
        return voice_table(list(self._analysis.values()), self._master)

    def _update_voice_table(self) -> None:
        table = self.voice_rows()
        tw = self._voices_table
        tw.setRowCount(len(table))
        for row, (voice, t) in enumerate(sorted(table.items())):
            name = QTableWidgetItem(_short_voice(voice))
            name.setToolTip("{0}\n{1} part(s) measured".format(
                voice, t["parts"]))
            tw.setItem(row, 0, name)
            tw.setItem(row, 1, QTableWidgetItem(_db(t["median"], "")))
            tw.setItem(row, 2, QTableWidgetItem(
                "{0:+.1f}".format(t["gain"]).replace("-", "\u2212")))
            trim = QDoubleSpinBox()
            trim.setRange(-6.0, 6.0)
            trim.setSingleStep(0.5)
            trim.setDecimals(1)
            trim.setKeyboardTracking(False)
            trim.setValue(t["trim"])
            trim.setToolTip("Manual trim for this voice (±6 dB).")
            trim.setFixedWidth(62)
            trim.valueChanged.connect(
                lambda val, vv=voice: self._on_trim(vv, val))
            tw.setCellWidget(row, 3, trim)
        spread = voice_spread(table)
        self._voices_warn.setText(
            "Voices still differ by {0:.1f} LU after balancing (trims)."
            .format(spread) if spread > VOICE_SPREAD_WARN_LU else "")

    # Meters -----------------------------------------------------------
    def measure_selected(self) -> None:
        ch, _scene = self._selected_chapter()
        if ch is None or not ch.has_audio:
            return
        self._measure_btn.setEnabled(False)
        self._measure_btn.setText("Measuring\u2026")
        self._render_chapter(ch, -1.0)

    def _update_meters(self) -> None:
        if not hasattr(self, "_meters"):
            return
        ch, _scene = self._selected_chapter()
        if ch is None:
            self._meters_title.setText("")
            self._meters.setText("")
            return
        self._meters_title.setText(ch.name)
        rep = self._reports.get(ch.scene_id)
        self._measure_btn.setEnabled(ch.has_audio)
        if not rep:
            self._meters.setText(
                "Not measured with these settings yet — play the chapter "
                "or press Measure chapter." if ch.has_audio
                else "This chapter has no audio yet.")
            return
        b, a = rep.get("before") or {}, rep.get("after") or {}
        rows = [("Loudness", "integrated", "LUFS"),
                ("Short-term max", "short_term_max", "LUFS"),
                ("True peak", "true_peak", "dBTP"),
                ("RMS", "rms", "dB"),
                ("Range (LRA)", "lra", "LU")]
        html = ["<table cellspacing=0 cellpadding=1>"]
        for label, key, unit in rows:
            html.append("<tr><td>{0}</td><td>&nbsp;{1}</td><td>&nbsp;\u2192"
                        "&nbsp;</td><td style='color:#E8E8E8'>{2}</td></tr>"
                        .format(label, _db(b.get(key), ""),
                                _db(a.get(key), unit)))
        html.append("</table>")
        html.append("<p style='margin:4px 0 0 0'>Gain {0} · limiter {1}</p>"
                    .format(_db(rep.get("gain_db"), "dB", sign=True),
                            _db(-(rep.get("limiter_db") or 0.0), "dB")))
        for name, ok, detail in rep.get("checks") or []:
            html.append("<p style='margin:1px 0'><span style='color:{0}'>"
                        "{1}</span> {2}: {3}</p>".format(
                            "#7FD1AE" if ok else "#F87171",
                            "\u2713" if ok else "\u2717",
                            _esc(name), _esc(detail)))
        self._meters.setText("".join(html))

    # Small widget helpers ---------------------------------------------
    @staticmethod
    def _field_grid() -> QGridLayout:
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        grid.setColumnMinimumWidth(0, 80)
        grid.setColumnStretch(1, 1)
        return grid

    def _add_field(self, grid: QGridLayout, label: str, field) -> None:
        row = grid.rowCount()
        if label:
            if row > 1:                # air between the settings; a note
                grid.setRowMinimumHeight(row, 8)    # stays with its own
                row += 1
            grid.addWidget(self._muted(label), row, 0,
                           Qt.AlignmentFlag.AlignVCenter)
        if isinstance(field, QWidget):
            if isinstance(field, QComboBox):
                field.setSizeAdjustPolicy(
                    QComboBox.SizeAdjustPolicy
                    .AdjustToMinimumContentsLengthWithIcon)
                field.setMinimumContentsLength(8)
                field.setMinimumWidth(80)
                field.setMinimumHeight(30)
                field.setSizePolicy(QSizePolicy.Policy.Expanding,
                                    QSizePolicy.Policy.Fixed)
            elif isinstance(field, QLabel):
                field.setMinimumWidth(10)
            elif isinstance(field, (QDoubleSpinBox, QCheckBox)):
                field.setMinimumWidth(80)
            grid.addWidget(field, row, 1)
        else:
            grid.addLayout(field, row, 1)

    def _spin(self, lo, hi, step, suffix, slot, decimals=1):
        sp = QDoubleSpinBox()
        sp.setRange(lo, hi)
        sp.setSingleStep(step)
        sp.setDecimals(decimals)
        sp.setSuffix(suffix)
        sp.setKeyboardTracking(False)
        sp.valueChanged.connect(slot)
        return sp

    @staticmethod
    def _set_spin(sp, value) -> None:
        sp.blockSignals(True)
        sp.setValue(float(value))
        sp.blockSignals(False)

    @staticmethod
    def _muted(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("Muted")
        return lbl

    # ------------------------------------------------------------------
    # Qt events
    # ------------------------------------------------------------------
    def changeEvent(self, event):
        if (event.type() == QEvent.Type.ActivationChange
                and self.isActiveWindow()):
            self.refresh()
        super().changeEvent(event)

    def closeEvent(self, event):
        self._stop_window_player()
        self._generation += 1          # cancel peak loading
        self._flush_music_changes()
        if self._playing_index is not None:
            self.stop()
        super().closeEvent(event)


def _esc(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _clamped_track(track, scene_s: float):
    """A copy of the track with every clip kept inside the chapter (its
    length may have changed since the clip was placed)."""
    t = copy.deepcopy(track)
    t["clips"] = [clamp_clip(c, scene_s) for c in t.get("clips") or []]
    return t


def _db(value, unit: str, sign: bool = False) -> str:
    """'−20.0 LUFS'; '—' when unknown, '−∞' for silence."""
    if value is None:
        return "\u2014"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "\u2014"
    if v != v:
        return "\u2014"
    if v == float("-inf"):
        text = "\u2212\u221e"
    else:
        text = ("{0:+.1f}" if sign else "{0:.1f}").format(v)
    text = text.replace("-", "\u2212")
    return (text + " " + unit).strip()


def _short_voice(voice_id: str) -> str:
    """'ferenc_higgs_1fabc803' -> 'ferenc_higgs'."""
    parts = str(voice_id).rsplit("_", 1)
    if len(parts) == 2 and len(parts[1]) >= 6 and all(
            c in "0123456789abcdef" for c in parts[1]):
        return parts[0]
    return str(voice_id)
