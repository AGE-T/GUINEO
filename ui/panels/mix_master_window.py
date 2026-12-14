"""Mix & Master window — T1 (MIX_AND_MASTER_DESIGN.md §13).

Non-modal: the main window, the sidebar and the bottom player stay
usable while it is open. T1 is read-only — it shows the whole Project as
one timeline (one chapter per Scene, in Assemble order), plays raw
speech from any point through the bottom player, and keeps itself up to
date (refresh on activation / after a combine). Because nothing is
edited here yet, no lock on the main window is needed (design §6 locks
come with the editing milestones).
"""
from __future__ import annotations

import os
import threading
from typing import Callable, List, Optional, Sequence, Tuple

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollBar,
    QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from engine.mix_timeline import (
    STATUS_AUDIO, STATUS_REVIEW, TimelineLayout, build_layout,
    chapter_pause_of, load_or_compute_peaks, project_peaks_dir,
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
    border: 1px solid #3A3A3A; border-radius: 6px; min-height: 26px;
    padding: 0 4px; }
"""

ScenesProvider = Callable[[], Sequence[object]]
PositionProvider = Callable[[], Tuple[str, float, str]]


class _PeakSignals(QObject):
    ready = Signal(int, str, object)    # generation, scene_id, peaks


class MixMasterWindow(QWidget):
    """The Mix & Master window (T1: timeline + raw speech preview)."""

    play_requested = Signal(str, float)      # absolute path, offset (s)
    stop_requested = Signal()
    chapter_pause_changed = Signal(float)
    open_scene_requested = Signal(str)       # scene id

    def __init__(self, project, app_root: str,
                 scenes_provider: ScenesProvider,
                 position_provider: Optional[PositionProvider] = None,
                 parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.setObjectName("MixMasterWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(WINDOW_QSS)
        self.resize(1280, 330)
        self._project = project
        self._app_root = app_root
        self._scenes_provider = scenes_provider
        self._position_provider = position_provider
        self._generation = 0
        self._fingerprint = None
        self._playing_index: Optional[int] = None
        self._last_pos = 0.0
        self._sig = _PeakSignals()
        self._sig.ready.connect(self._on_peaks_ready)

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
        bar.addWidget(self._play_btn)
        bar.addWidget(self._stop_btn)
        bar.addSpacing(6)
        bar.addWidget(self._pos_label)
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
        ins.addWidget(self._ins_title)
        ins.addWidget(self._ins_body)
        ins.addStretch(1)
        ins.addWidget(self._play_chapter_btn)
        ins.addWidget(self._open_scene_btn)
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
                       len(getattr(s, "text", "") or "")))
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
        self.play_requested.emit(ch.audio_path, float(local))
        self._set_play_button(True)
        return True

    def toggle_play(self) -> None:
        if self._playing_index is not None:
            self.stop()
        else:
            self.play_from(self._tl.playhead)

    def stop(self) -> None:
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
        if os.path.normcase(path or "") != os.path.normcase(ch.audio_path):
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
    # Qt events
    # ------------------------------------------------------------------
    def changeEvent(self, event):
        if (event.type() == QEvent.Type.ActivationChange
                and self.isActiveWindow()):
            self.refresh()
        super().changeEvent(event)

    def closeEvent(self, event):
        self._generation += 1          # cancel peak loading
        if self._playing_index is not None:
            self.stop()
        super().closeEvent(event)


def _esc(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))
