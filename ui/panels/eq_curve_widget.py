"""Master EQ curve — 4 draggable points (MIX_AND_MASTER_DESIGN.md §8;
Mix & Master T5).

Log frequency (20 Hz – 20 kHz) across, gain (±12 dB) up. Drag a point:
sideways = frequency (inside the band's range), up / down = gain (not
for the high-pass). Wheel over a point = Q (high-pass and presence).
Double-click = reset that band, right-click = band on / off. Emits
``changed(dict)`` with the whole EQ while dragging (the window debounces
the save) and ``edit_finished`` on release.
"""
from __future__ import annotations

import copy
import math
from typing import Any, Dict, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from engine.eq import (
    BAND_LABELS, DEFAULT_EQ, FREQ_RANGE, GAIN_RANGE, HIGHPASS, PEAK, Q_RANGE,
    normalise_eq, response_db,
)

F_MIN, F_MAX = 20.0, 20000.0
DB_RANGE = 12.0
POINT_R = 6
BAND_COLORS = ("#8C8C8C", "#C9A0FF", "#E0A040", "#6FC3DF")


class EqCurveWidget(QWidget):
    changed = Signal(dict)
    edit_finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(160, 130)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)
        self.setFixedHeight(140)
        self.setMouseTracking(True)
        self.setToolTip(
            "Drag a point: sideways = frequency, up/down = gain.\n"
            "Wheel = width (Q). Double-click = reset. Right-click = on/off.")
        self._eq: Dict[str, Any] = normalise_eq(DEFAULT_EQ)
        self._drag: Optional[int] = None
        self._hover: Optional[int] = None

    # ------------------------------------------------------------------
    def set_eq(self, eq: Dict[str, Any]) -> None:
        self._eq = normalise_eq(eq)
        self.update()

    def eq(self) -> Dict[str, Any]:
        return copy.deepcopy(self._eq)

    # geometry -----------------------------------------------------------
    def _plot(self) -> QRectF:
        return QRectF(28, 6, max(10, self.width() - 34),
                      max(10, self.height() - 22))

    def _x(self, f: float) -> float:
        r = self._plot()
        t = (math.log10(f) - math.log10(F_MIN)) / (
            math.log10(F_MAX) - math.log10(F_MIN))
        return r.left() + t * r.width()

    def _f(self, x: float) -> float:
        r = self._plot()
        t = min(1.0, max(0.0, (x - r.left()) / r.width()))
        return 10 ** (math.log10(F_MIN) + t * (math.log10(F_MAX)
                                                - math.log10(F_MIN)))

    def _y(self, db: float) -> float:
        r = self._plot()
        db = max(-DB_RANGE, min(DB_RANGE, db))
        return r.center().y() - db / DB_RANGE * r.height() / 2

    def _db(self, y: float) -> float:
        r = self._plot()
        return (r.center().y() - y) / (r.height() / 2) * DB_RANGE

    def point(self, i: int) -> QPointF:
        b = self._eq["bands"][i]
        gain = -3.0 if b["kind"] == HIGHPASS else float(b.get("gain", 0.0))
        return QPointF(self._x(b["freq"]), self._y(gain))

    def _hit(self, pos) -> Optional[int]:
        best, best_d = None, 12.0
        for i in range(len(self._eq["bands"])):
            p = self.point(i)
            d = math.hypot(p.x() - pos.x(), p.y() - pos.y())
            if d <= best_d:
                best, best_d = i, d
        return best

    # painting -----------------------------------------------------------
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self._plot()
        p.fillRect(self.rect(), QColor("#181818"))
        enabled = bool(self._eq.get("enabled"))
        small = QFont(self.font())
        small.setPointSizeF(max(7.0, small.pointSizeF() - 2))
        p.setFont(small)
        grid = QPen(QColor("#2A2A2A"))
        p.setPen(grid)
        for f in (50, 100, 200, 500, 1000, 2000, 5000, 10000):
            x = self._x(f)
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
        for db in (-12, -6, 6, 12):
            y = self._y(db)
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        p.setPen(QPen(QColor("#3A3A3A")))
        p.drawLine(QPointF(r.left(), self._y(0)), QPointF(r.right(),
                                                          self._y(0)))
        p.setPen(QColor("#6A6A6A"))
        for f, text in ((100, "100"), (1000, "1k"), (10000, "10k")):
            p.drawText(QPointF(self._x(f) - 8, r.bottom() + 13), text)
        for db in (-12, 0, 12):
            p.drawText(QPointF(2, self._y(db) + 4), "{0:+d}".format(db)
                       if db else "0")
        # curve
        n = 160
        freqs = [10 ** (math.log10(F_MIN) + k / (n - 1)
                        * (math.log10(F_MAX) - math.log10(F_MIN)))
                 for k in range(n)]
        resp = response_db(self._eq, freqs) if enabled else [0.0] * n
        path = QPainterPath()
        for k, (f, d) in enumerate(zip(freqs, resp)):
            pt = QPointF(self._x(f), self._y(float(d)))
            if k == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        p.setPen(QPen(QColor("#B7A6F0" if enabled else "#555555"), 2))
        p.drawPath(path)
        # points
        for i, b in enumerate(self._eq["bands"]):
            c = QColor(BAND_COLORS[i])
            if not (b.get("on") and enabled):
                c = QColor("#4A4A4A")
            pt = self.point(i)
            p.setPen(QPen(QColor("#FFFFFF") if i in (self._drag, self._hover)
                          else c.darker(150), 1.5))
            p.setBrush(c)
            p.drawEllipse(pt, POINT_R, POINT_R)
        p.end()

    # interaction --------------------------------------------------------
    def _set_from_pos(self, i: int, pos) -> None:
        b = self._eq["bands"][i]
        lo, hi = FREQ_RANGE[b["kind"]]
        b["freq"] = round(min(hi, max(lo, self._f(pos.x()))), 1)
        if b["kind"] != HIGHPASS:
            g = round(self._db(pos.y()) * 2) / 2.0         # 0.5 dB steps
            b["gain"] = min(GAIN_RANGE[1], max(GAIN_RANGE[0], g))
        self.update()
        self.changed.emit(self.eq())
        QToolTip.showText(self.mapToGlobal(pos.toPoint()),
                          self.band_text(i), self)

    def band_text(self, i: int) -> str:
        b = self._eq["bands"][i]
        f = b["freq"]
        fs = "{0:.1f} kHz".format(f / 1000) if f >= 1000 else \
            "{0:.0f} Hz".format(f)
        if b["kind"] == HIGHPASS:
            return "{0}: {1}{2}".format(BAND_LABELS[b["kind"]], fs,
                                        "" if b["on"] else " (off)")
        q = ", Q {0:.2f}".format(b["q"]) if "q" in b else ""
        return "{0}: {1:+.1f} dB at {2}{3}{4}".format(
            BAND_LABELS[b["kind"]], b["gain"], fs, q,
            "" if b["on"] else " (off)")

    def mousePressEvent(self, event) -> None:
        i = self._hit(event.position())
        if i is None:
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._eq["bands"][i]["on"] = not self._eq["bands"][i]["on"]
            self.update()
            self.changed.emit(self.eq())
            self.edit_finished.emit()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = i
            self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None:
            self._set_from_pos(self._drag, event.position())
            return
        hover = self._hit(event.position())
        if hover != self._hover:
            self._hover = hover
            self.setCursor(Qt.CursorShape.SizeAllCursor if hover is not None
                           else Qt.CursorShape.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, _event) -> None:
        if self._drag is not None:
            self._drag = None
            self.update()
            self.edit_finished.emit()

    def mouseDoubleClickEvent(self, event) -> None:
        i = self._hit(event.position())
        if i is None:
            return
        self._eq["bands"][i] = copy.deepcopy(DEFAULT_EQ["bands"][i])
        self.update()
        self.changed.emit(self.eq())
        self.edit_finished.emit()

    def wheelEvent(self, event) -> None:
        i = self._hit(event.position())
        if i is None or "q" not in self._eq["bands"][i]:
            event.ignore()
            return
        b = self._eq["bands"][i]
        step = 1.12 if event.angleDelta().y() > 0 else 1 / 1.12
        b["q"] = round(min(Q_RANGE[1], max(Q_RANGE[0], b["q"] * step)), 3)
        self.update()
        self.changed.emit(self.eq())
        self.edit_finished.emit()
        event.accept()

    def leaveEvent(self, _event) -> None:
        if self._hover is not None:
            self._hover = None
            self.update()
