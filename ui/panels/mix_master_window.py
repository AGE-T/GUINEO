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

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QMenu, QMessageBox, QPushButton, QScrollBar,
    QStackedWidget, QToolButton, QVBoxLayout, QWidget,
)

from engine.mix_timeline import (
    STATUS_AUDIO, STATUS_REVIEW, TimelineLayout, build_layout,
    chapter_pause_of, load_or_compute_peaks, project_peaks_dir,
)
from engine.music_mix import (
    MUSIC_EXTS, PLACE_BLOCKS, PLACE_EQUAL, PlacementError, auto_place,
    clamp_clip, clip_end, clips_of, ensure_track, import_music, new_clip,
    project_preview_dir, render_preview_file,
)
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
"""

ScenesProvider = Callable[[], Sequence[object]]
PositionProvider = Callable[[], Tuple[str, float, str]]


class _PeakSignals(QObject):
    ready = Signal(int, str, object)    # generation, scene_id, peaks
    rendered = Signal(int, str, float, object)  # token, path, offset, report


class MixMasterWindow(QWidget):
    """The Mix & Master window (T1: timeline + raw speech preview)."""

    play_requested = Signal(str, float)      # absolute path, offset (s)
    stop_requested = Signal()
    chapter_pause_changed = Signal(float)
    open_scene_requested = Signal(str)       # scene id
    music_changed = Signal(str)              # scene id (save the project)

    def __init__(self, project, app_root: str,
                 scenes_provider: ScenesProvider,
                 position_provider: Optional[PositionProvider] = None,
                 parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.setObjectName("MixMasterWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(WINDOW_QSS)
        self.resize(1280, 420)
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
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self._flush_music_changes)
        self._dirty_scenes: set = set()

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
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
        self._with_music = QCheckBox("With music")
        self._with_music.setChecked(True)
        self._with_music.setToolTip(
            "On: play the chapter mixed with its music. Off: the raw "
            "speech (A/B).")
        self._with_music.toggled.connect(self._on_ab_toggled)
        bar.addWidget(self._play_btn)
        bar.addWidget(self._stop_btn)
        bar.addSpacing(6)
        bar.addWidget(self._pos_label)
        bar.addWidget(self._with_music)
        bar.addSpacing(12)
        self._add_music_btn = QPushButton("Add music\u2026")
        self._add_music_btn.setObjectName("ToolButton")
        self._add_music_btn.setToolTip(
            "Add music files to the selected chapter (copied into the "
            "project).")
        self._add_music_btn.clicked.connect(self._on_add_music)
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
        body.addLayout(left, 1)

        self._inspector = QFrame()
        self._inspector.setObjectName("Inspector")
        self._inspector.setFixedWidth(260)
        ins = QVBoxLayout(self._inspector)
        ins.setContentsMargins(12, 10, 12, 10)
        ins.setSpacing(4)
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
        ins.addWidget(self._ins_stack)
        body.addWidget(self._inspector)
        root.addLayout(body, 1)

        self._summary = QLabel()
        self._summary.setObjectName("Muted")
        root.addWidget(self._summary)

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

    def set_project(self, project) -> None:
        self._project = project
        self.setWindowTitle("Mix & Master — {0}".format(
            getattr(project, "name", "")))
        self._pause_spin.blockSignals(True)
        self._pause_spin.setValue(chapter_pause_of(project))
        self._pause_spin.blockSignals(False)
        self._tl.select(None, emit=False)
        self.refresh(force=True)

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
        scene = self._scene_by_id(ch.scene_id)
        track = getattr(scene, "music_track", None) or {}
        if self._with_music.isChecked() and track.get("clips"):
            # Mixed preview: render the chapter once (cached), then play.
            token = self._render_token
            self._play_btn.setText("Rendering\u2026")
            track = _clamped_track(track, ch.duration_s)
            cache = project_preview_dir(self._app_root, self._project)
            root, sig = self._app_root, self._sig

            def work():
                try:
                    path, report = render_preview_file(
                        ch.audio_path, ch.duration_s, track, root, cache)
                except Exception as exc:     # noqa: BLE001
                    path, report = "", {"error": str(exc)}
                sig.rendered.emit(token, path, float(local), report)

            threading.Thread(target=work, name="mix-render",
                             daemon=True).start()
            return True
        self._start_path(ch.audio_path, float(local))
        return True

    def _start_path(self, path: str, offset: float) -> None:
        self._playing_path = path
        self.play_requested.emit(path, offset)
        self._set_play_button(True)

    def _on_rendered(self, token: int, path: str, offset: float,
                     report) -> None:
        if token != self._render_token or self._playing_index is None:
            return
        if not path:
            self._playing_index = None
            self._set_play_button(False)
            QMessageBox.warning(self, "Mix & Master",
                                "Could not render the music preview:\n"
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
        self._playing_index = None
        self._set_play_button(False)
        self.stop_requested.emit()

    def _set_play_button(self, playing: bool) -> None:
        self._play_btn.setText("❚❚  Pause" if playing
                               else "▶  Play")

    def _poll_position(self) -> None:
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

    def add_music_files(self, paths: Sequence[str]) -> bool:
        """Import the files and add them as clips to the selected chapter,
        then auto-place all its clips (current mode). Nothing changes when
        the music does not fit."""
        ch, scene = self._selected_chapter()
        if scene is None:
            return False
        added = []
        try:
            for src in paths:
                rel, dur = import_music(src, self._app_root, self._project)
                clip = new_clip(rel, os.path.splitext(
                    os.path.basename(src))[0], dur)
                clip["length_s"] = min(dur, ch.duration_s)
                clamp_clip(clip, ch.duration_s)
                added.append(clip)
        except Exception as exc:          # noqa: BLE001
            QMessageBox.warning(self, "Add music",
                                "Could not add the music:\n{0}".format(exc))
            return False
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
                QMessageBox.information(
                    self, "Add music",
                    "There is no room for this music in “{0}” "
                    "({1} long).".format(ch.name,
                                         format_time(ch.duration_s)))
                if not track["clips"]:
                    scene.music_track = {}
                return False
            for c in added:
                c["length_s"] = c["length_s"] * factor
                clamp_clip(c, ch.duration_s)
            note = ("The new music was shortened to fit the chapter "
                    "(fade-out at the cut).")
        try:
            auto_place(trial, ch.duration_s, self._place_mode,
                       [b.time_s for b in ch.blocks])
        except PlacementError as exc:
            QMessageBox.information(self, "Add music", str(exc))
            if not track["clips"]:
                scene.music_track = {}
            return False
        track["clips"] = trial
        self._music_edited(scene.id)
        self._tl.select_clip(scene.id, added[-1]["id"])
        if note:
            self._summary.setText(note)
        return True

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
        self._tl.set_music({getattr(s, "id", ""): getattr(
            s, "music_track", None) or {} for s in self._scenes()})
        self._fingerprint = self._make_fingerprint(self._scenes())
        self._dirty_scenes.add(scene_id)
        self._save_timer.start()
        if self._playing_index is not None and self._with_music.isChecked():
            self.play_from(self._tl.playhead)

    def _flush_music_changes(self) -> None:
        self._save_timer.stop()
        dirty, self._dirty_scenes = self._dirty_scenes, set()
        for sid in dirty:
            self.music_changed.emit(sid)

    def _on_ab_toggled(self, _on: bool) -> None:
        if self._playing_index is not None:
            self.play_from(self._tl.playhead)

    # Small widget helpers ---------------------------------------------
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
