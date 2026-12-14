"""Mix & Master timeline widget (MIX_AND_MASTER_DESIGN.md §13.1–13.2, T1).

One custom QPainter widget, drawn from cached peaks and culled to the
visible range, so a 7-hour book stays smooth. Lanes: time ruler,
Chapters (one segment per Scene), Speech (waveform + Narration Block
ticks). ``OverviewStrip`` shows the whole book with the visible window.

Read-only in T1: the timeline never edits audio. Clicking sets the
playhead and selects the chapter; double-click zooms to a chapter;
wheel scrolls, Ctrl+wheel zooms around the cursor; Space asks to play.
"""
from __future__ import annotations

from typing import Dict, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QPainter, QPen,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from engine.mix_timeline import (
    PEAK_BINS_PER_SEC, STATUS_AUDIO, STATUS_REVIEW, TimelineLayout,
    reduce_peaks,
)

LABEL_W = 78
RULER_H = 22
CHAPTER_H = 30
SPEECH_H = 96
LANE_GAP = 4

C_BG = QColor("#141414")
C_LANE = QColor("#1C1C1C")
C_BORDER = QColor("#3A3A3A")
C_TEXT = QColor("#E8E8E8")
C_MUTED = QColor("#8C8C8C")
C_CHAPTER = QColor("#CDB8F5")
C_CHAPTER_TEXT = QColor("#24183F")
C_CHAPTER_SEL = QColor("#F97316")
C_WAVE = QColor("#9F8BE0")
C_TICK = QColor(205, 184, 245, 120)
C_MISSING = QColor("#3A3A3A")
C_REVIEW = QColor("#B7791F")
C_PLAYHEAD = QColor("#F97316")

_TICK_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600)


def format_time(seconds: float, with_hours: Optional[bool] = None) -> str:
    s = max(0, int(round(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if with_hours or (with_hours is None and h):
        return "{0}:{1:02d}:{2:02d}".format(h, m, sec)
    return "{0}:{1:02d}".format(m, sec)


class MixTimelineWidget(QWidget):
    playhead_changed = Signal(float)
    chapter_selected = Signal(int)
    play_toggle_requested = Signal()
    view_changed = Signal()

    MIN_PX_PER_S = 0.002
    MAX_PX_PER_S = 400.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = TimelineLayout()
        self._peaks: Dict[str, object] = {}
        self._view_start = 0.0
        self._pps = 1.0               # pixels per second
        self._playhead = 0.0
        self._selected: Optional[int] = None
        self._fitted = True
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(RULER_H + CHAPTER_H + SPEECH_H + 3 * LANE_GAP)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)
        self.setFixedHeight(RULER_H + CHAPTER_H + SPEECH_H + 3 * LANE_GAP)

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------
    @property
    def timeline(self) -> TimelineLayout:
        return self._layout

    def set_layout(self, layout: TimelineLayout) -> None:
        self._layout = layout
        if self._selected is not None and self._selected >= len(
                layout.chapters):
            self._selected = None
        self._playhead = min(self._playhead, layout.total_s)
        if self._fitted:
            self.fit()
        else:
            self._clamp_view()
        self.update()
        self.view_changed.emit()

    def set_peaks(self, scene_id: str, peaks) -> None:
        self._peaks[scene_id] = peaks
        self.update()

    def peaks_for(self, scene_id: str):
        return self._peaks.get(scene_id)

    # ------------------------------------------------------------------
    # View
    # ------------------------------------------------------------------
    def track_width(self) -> float:
        return max(10.0, float(self.width() - LABEL_W - 8))

    @property
    def view_start(self) -> float:
        return self._view_start

    @property
    def view_span(self) -> float:
        return self.track_width() / self._pps

    @property
    def playhead(self) -> float:
        return self._playhead

    @property
    def selected_index(self) -> Optional[int]:
        return self._selected

    def x_of(self, t: float) -> float:
        return LABEL_W + (t - self._view_start) * self._pps

    def t_of(self, x: float) -> float:
        return self._view_start + (x - LABEL_W) / self._pps

    def fit(self) -> None:
        total = max(self._layout.total_s, 1.0)
        self._pps = self.track_width() / total
        self._view_start = 0.0
        self._fitted = True
        self.update()
        self.view_changed.emit()

    def zoom(self, factor: float, anchor_t: Optional[float] = None) -> None:
        if anchor_t is None:
            anchor_t = self._view_start + self.view_span / 2.0
        ax = self.x_of(anchor_t)
        self._pps = min(self.MAX_PX_PER_S,
                        max(self.MIN_PX_PER_S, self._pps * factor))
        self._view_start = anchor_t - (ax - LABEL_W) / self._pps
        self._fitted = False
        self._clamp_view()
        self.update()
        self.view_changed.emit()

    def zoom_to(self, start: float, end: float) -> None:
        span = max(1.0, end - start)
        self._pps = min(self.MAX_PX_PER_S, self.track_width() / span)
        self._view_start = start
        self._fitted = False
        self._clamp_view()
        self.update()
        self.view_changed.emit()

    def scroll_to(self, start: float) -> None:
        self._view_start = start
        self._fitted = False
        self._clamp_view()
        self.update()
        self.view_changed.emit()

    def _clamp_view(self) -> None:
        total = self._layout.total_s
        span = self.view_span
        self._view_start = max(0.0, min(self._view_start,
                                        max(0.0, total - span)))

    def set_playhead(self, t: float, emit: bool = True,
                     follow: bool = False) -> None:
        self._playhead = max(0.0, min(t, self._layout.total_s))
        if follow:
            span = self.view_span
            if not (self._view_start <= self._playhead
                    <= self._view_start + span * 0.95):
                self._view_start = self._playhead - span * 0.1
                self._clamp_view()
                self.view_changed.emit()
        self.update()
        if emit:
            self.playhead_changed.emit(self._playhead)

    def select(self, index: Optional[int], emit: bool = True) -> None:
        self._selected = index
        self.update()
        if emit and index is not None:
            self.chapter_selected.emit(index)

    def resizeEvent(self, event):
        if self._fitted:
            self.fit()
        else:
            self._clamp_view()
        super().resizeEvent(event)

    # ------------------------------------------------------------------
    # Input
    # ------------------------------------------------------------------
    def _lane_rects(self):
        w = self.width()
        y = 0
        ruler = QRectF(0, y, w, RULER_H)
        y += RULER_H + LANE_GAP
        chap = QRectF(0, y, w, CHAPTER_H)
        y += CHAPTER_H + LANE_GAP
        speech = QRectF(0, y, w, SPEECH_H)
        return ruler, chap, speech

    def mousePressEvent(self, event):
        x = event.position().x()
        if x < LABEL_W:
            return
        t = self.t_of(x)
        idx, _local = self._layout.chapter_at(t)
        if idx is not None:
            self.select(idx)
        self.set_playhead(t)
        self.setFocus()

    def mouseDoubleClickEvent(self, event):
        x = event.position().x()
        if x < LABEL_W:
            return
        idx, _ = self._layout.chapter_at(self.t_of(x))
        if idx is not None:
            ch = self._layout.chapters[idx]
            pad = ch.duration_s * 0.02
            self.zoom_to(max(0.0, ch.start_s - pad), ch.end_s + pad)

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.angleDelta().x()
        if not delta:
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            anchor = self.t_of(event.position().x())
            self.zoom(1.25 if delta > 0 else 0.8, anchor)
        else:
            self.scroll_to(self._view_start
                           - delta / 120.0 * self.view_span * 0.1)
        event.accept()

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Space:
            self.play_toggle_requested.emit()
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom(1.5, self._playhead)
        elif key == Qt.Key.Key_Minus:
            self.zoom(1 / 1.5, self._playhead)
        elif key == Qt.Key.Key_Home:
            self.set_playhead(0.0, follow=True)
        elif key == Qt.Key.Key_End:
            self.set_playhead(self._layout.total_s, follow=True)
        elif key in (Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
            idx, _ = self._layout.chapter_at(self._playhead)
            if idx is not None:
                idx += 1 if key == Qt.Key.Key_PageDown else -1
                idx = max(0, min(idx, len(self._layout.chapters) - 1))
                self.select(idx)
                self.set_playhead(self._layout.chapters[idx].start_s,
                                  follow=True)
        else:
            super().keyPressEvent(event)

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), C_BG)
        ruler, chap, speech = self._lane_rects()
        font = QFont(self.font())
        font.setPointSizeF(8.5)
        p.setFont(font)
        self._paint_ruler(p, ruler)
        self._paint_lane_bg(p, chap, "Chapters")
        self._paint_lane_bg(p, speech, "Speech")
        p.save()
        p.setClipRect(QRectF(LABEL_W, 0, self.track_width() + 4,
                             self.height()))
        self._paint_chapters(p, chap)
        self._paint_speech(p, speech)
        self._paint_playhead(p)
        p.restore()
        p.end()

    def _paint_lane_bg(self, p, rect, label):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(C_LANE)
        p.drawRoundedRect(QRectF(rect.left() + 2, rect.top(),
                                 rect.width() - 4, rect.height()), 6, 6)
        p.setPen(C_MUTED)
        p.drawText(QRectF(10, rect.top(), LABEL_W - 12, rect.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   label)

    def _paint_ruler(self, p, rect):
        span = self.view_span
        step = next((s for s in _TICK_STEPS if s * self._pps >= 90),
                    _TICK_STEPS[-1])
        hours = self._layout.total_s >= 3600
        first = int(self._view_start // step) * step
        p.setPen(QPen(C_BORDER, 1))
        t = first
        end = self._view_start + span
        while t <= end + step:
            x = self.x_of(t)
            if x >= LABEL_W:
                p.setPen(QPen(C_BORDER, 1))
                p.drawLine(QPointF(x, rect.bottom() - 6),
                           QPointF(x, rect.bottom()))
                p.setPen(C_MUTED)
                p.drawText(QPointF(x + 3, rect.bottom() - 8),
                           format_time(t, hours))
            t += step

    def _paint_chapters(self, p, rect):
        fm = QFontMetrics(p.font())
        v0, v1 = self._view_start, self._view_start + self.view_span
        for i, ch in enumerate(self._layout.chapters):
            if ch.end_s < v0 or ch.start_s > v1:
                continue
            x0, x1 = self.x_of(ch.start_s), self.x_of(ch.end_s)
            r = QRectF(x0, rect.top() + 3, max(2.0, x1 - x0),
                       rect.height() - 6)
            if ch.status == STATUS_AUDIO:
                p.setBrush(C_CHAPTER)
                p.setPen(Qt.PenStyle.NoPen)
                text_col = C_CHAPTER_TEXT
            else:
                col = C_REVIEW if ch.status == STATUS_REVIEW else C_MISSING
                p.setBrush(QBrush(col, Qt.BrushStyle.BDiagPattern))
                p.setPen(QPen(col, 1))
                text_col = C_TEXT
            p.drawRoundedRect(r, 5, 5)
            if i == self._selected:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(C_CHAPTER_SEL, 2))
                p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 5, 5)
            if r.width() > 24:
                p.setPen(text_col)
                tr = r.adjusted(6, 0, -4, 0)
                p.drawText(tr, Qt.AlignmentFlag.AlignVCenter
                           | Qt.AlignmentFlag.AlignLeft,
                           fm.elidedText(ch.name, Qt.TextElideMode.ElideRight,
                                         int(tr.width())))

    def _paint_speech(self, p, rect):
        mid = rect.center().y()
        half = rect.height() / 2.0 - 8
        v0, v1 = self._view_start, self._view_start + self.view_span
        for ch in self._layout.chapters:
            if ch.end_s < v0 or ch.start_s > v1:
                continue
            x0 = max(LABEL_W, self.x_of(ch.start_s))
            x1 = min(LABEL_W + self.track_width(), self.x_of(ch.end_s))
            if x1 - x0 < 1:
                continue
            peaks = self._peaks.get(ch.scene_id)
            if not ch.has_audio or peaks is None:
                p.setPen(QPen(C_BORDER, 1, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(x0, mid), QPointF(x1, mid))
                if x1 - x0 > 120:
                    p.setPen(C_MUTED)
                    msg = ("loading waveform…" if ch.has_audio
                           else "not generated — estimated length"
                           if ch.status != STATUS_REVIEW
                           else "needs review — no usable audio")
                    p.drawText(QRectF(x0 + 6, mid - 18, x1 - x0 - 12, 14),
                               Qt.AlignmentFlag.AlignLeft, msg)
                continue
            t0 = self.t_of(x0) - ch.start_s
            t1 = self.t_of(x1) - ch.start_s
            cols = int(x1 - x0)
            red = reduce_peaks(peaks, int(t0 * PEAK_BINS_PER_SEC),
                               int(t1 * PEAK_BINS_PER_SEC) + 1, cols)
            if not len(red):
                continue
            p.setPen(QPen(C_WAVE, 1))
            n = len(red)
            scale = (x1 - x0) / float(n)
            for k in range(n):
                lo, hi = float(red[k][0]), float(red[k][1])
                x = x0 + k * scale
                p.drawLine(QPointF(x, mid - max(hi, 0.004) * half),
                           QPointF(x, mid - min(lo, -0.004) * half))
            # Narration Block starts: a thin dashed line over the lane,
            # labelled when there is room.
            fm = QFontMetrics(p.font())
            last_label_x = -1e9
            for b in ch.blocks:
                bx = self.x_of(ch.start_s + b.time_s)
                if not (x0 <= bx <= x1):
                    continue
                p.setPen(QPen(C_TICK, 1, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(bx, rect.top() + 3),
                           QPointF(bx, rect.bottom() - 3))
                if b.label and bx - last_label_x > fm.horizontalAdvance(
                        b.label) + 12:
                    p.setPen(C_CHAPTER)
                    p.drawText(QPointF(bx + 3, rect.top() + 12), b.label)
                    last_label_x = bx

    def _paint_playhead(self, p):
        x = self.x_of(self._playhead)
        if LABEL_W <= x <= LABEL_W + self.track_width() + 2:
            p.setPen(QPen(C_PLAYHEAD, 1.5))
            p.drawLine(QPointF(x, 0), QPointF(x, self.height()))


class OverviewStrip(QWidget):
    """The whole book in one strip; the visible window is a frame.
    Click or drag to move the view."""

    def __init__(self, timeline: MixTimelineWidget, parent=None):
        super().__init__(parent)
        self._tl = timeline
        self.setFixedHeight(26)
        timeline.view_changed.connect(self.update)
        timeline.playhead_changed.connect(lambda _t: self.update())

    def _x(self, t: float) -> float:
        total = max(self._tl.timeline.total_s, 1.0)
        return LABEL_W + t / total * (self.width() - LABEL_W - 8)

    def _t(self, x: float) -> float:
        total = max(self._tl.timeline.total_s, 1.0)
        return (x - LABEL_W) / max(1.0, self.width() - LABEL_W - 8) * total

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), C_BG)
        font = QFont(self.font())
        font.setPointSizeF(8.5)
        p.setFont(font)
        p.setPen(C_MUTED)
        p.drawText(QRectF(10, 0, LABEL_W - 12, self.height()),
                   Qt.AlignmentFlag.AlignVCenter, "Overview")
        h = self.height()
        for i, ch in enumerate(self._tl.timeline.chapters):
            x0, x1 = self._x(ch.start_s), self._x(ch.end_s)
            col = C_CHAPTER if ch.has_audio else C_MISSING
            if i % 2:
                col = col.darker(115)
            p.fillRect(QRectF(x0, 6, max(1.0, x1 - x0), h - 12), col)
        span = self._tl.view_span
        vx0 = self._x(self._tl.view_start)
        vx1 = self._x(self._tl.view_start + span)
        p.setPen(QPen(C_CHAPTER_SEL, 1.5))
        p.setBrush(QColor(249, 115, 22, 40))
        p.drawRoundedRect(QRectF(vx0, 2, max(4.0, vx1 - vx0), h - 4), 4, 4)
        px = self._x(self._tl.playhead)
        p.setPen(QPen(C_PLAYHEAD, 1))
        p.drawLine(QPointF(px, 0), QPointF(px, h))
        p.end()

    def _center_at(self, x: float) -> None:
        self._tl.scroll_to(self._t(x) - self._tl.view_span / 2.0)

    def mousePressEvent(self, event):
        self._center_at(event.position().x())

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._center_at(event.position().x())
