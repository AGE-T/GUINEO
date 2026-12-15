"""Three-column splitter whose side panels widen in steps.

The left and right panels are 440 px by default and can be dragged
inwards (towards the editor) in steps up to 800 px: 440, 500, 600, 700,
800. The editor in the middle takes the rest. A double-click on a handle
puts that panel back to 440. When the window is too narrow for the
chosen widths the panels are shown narrower (never below 440, the
editor keeps at least ``EDITOR_MIN_W``); the chosen widths are kept and
come back when the window grows again.

Columns: widget 0 = left panel, 1 = editor, 2 = right panel. Qt puts
handle ``i`` before widget ``i``, so handle 1 is the left panel's edge
and handle 2 the right panel's.
"""
from typing import Sequence, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QSplitter, QSplitterHandle

PANEL_STEPS: Tuple[int, ...] = (440, 500, 600, 700, 800)
PANEL_DEFAULT_W = PANEL_STEPS[0]
PANEL_MIN_W = PANEL_STEPS[0]
PANEL_MAX_W = PANEL_STEPS[-1]
EDITOR_MIN_W = 360

LEFT, RIGHT = 0, 1


def snap_width(width, steps: Sequence[int] = PANEL_STEPS) -> int:
    """The step nearest to ``width`` (anything unreadable → default)."""
    try:
        w = float(width)
    except (TypeError, ValueError):
        return PANEL_DEFAULT_W
    return min(steps, key=lambda s: (abs(s - w), s))


def fit_widths(left: int, right: int, available: int,
               editor_min: int = EDITOR_MIN_W,
               steps: Sequence[int] = PANEL_STEPS) -> Tuple[int, int]:
    """The widths to show: ``left`` / ``right`` stepped down (the wider
    one first) until the editor keeps ``editor_min`` — never below the
    first step."""
    left, right = snap_width(left, steps), snap_width(right, steps)
    while left + right + editor_min > available:
        if left <= steps[0] and right <= steps[0]:
            break
        if left >= right and left > steps[0]:
            left = steps[steps.index(left) - 1]
        else:
            right = steps[steps.index(right) - 1]
    return left, right


class _SnapHandle(QSplitterHandle):
    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self._dragging = False
        self.setToolTip("Drag to widen the panel (440–800 px).\n"
                        "Double-click: back to 440 px.")

    def _side(self):
        sp = self.splitter()
        i = sp.indexOf(self)
        if i == 1:
            return LEFT
        if i == sp.count() - 1:
            return RIGHT
        return None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton \
                and self._side() is not None:
            self._dragging = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        side = self._side()
        if not self._dragging or side is None:
            return
        sp = self.splitter()
        x = sp.mapFromGlobal(event.globalPosition().toPoint()).x()
        want = x if side == LEFT else sp.width() - x
        sp.drag_panel(side, want)
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._dragging:
            self._dragging = False
            self.splitter().commit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        side = self._side()
        if side is not None:
            self.splitter().set_panel_width(side, PANEL_DEFAULT_W)
            self.splitter().commit()
            event.accept()


class SnapSplitter(QSplitter):
    """See the module docstring. ``panel_widths_changed(left, right)``
    fires when a drag or double-click ends with new widths."""

    panel_widths_changed = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._wanted = [PANEL_DEFAULT_W, PANEL_DEFAULT_W]
        self._committed = tuple(self._wanted)
        self.setChildrenCollapsible(False)

    def createHandle(self):
        return _SnapHandle(self.orientation(), self)

    # -- widths ------------------------------------------------------------
    def panel_widths(self) -> Tuple[int, int]:
        """The chosen widths (what is saved)."""
        return self._wanted[LEFT], self._wanted[RIGHT]

    def shown_widths(self) -> Tuple[int, int]:
        return fit_widths(self._wanted[LEFT], self._wanted[RIGHT],
                          self._available())

    def set_panel_widths(self, left, right) -> None:
        self._wanted = [snap_width(left), snap_width(right)]
        self._committed = tuple(self._wanted)
        self._apply()

    def set_panel_width(self, side: int, width) -> None:
        self._wanted[side] = snap_width(width)
        self._apply()

    def drag_panel(self, side: int, width) -> None:
        """A drag step: the chosen width follows the cursor in steps, as
        far as the window allows (what you see is what is kept)."""
        w = snap_width(width)
        trial = list(self._wanted)
        trial[side] = w
        shown = fit_widths(trial[LEFT], trial[RIGHT], self._available())
        # Only the dragged side may change; it stops at what fits.
        w = min(w, shown[side]) if shown[1 - side] == trial[1 - side] \
            else self._wanted[side]
        w = max(PANEL_MIN_W, w)
        if w != self._wanted[side]:
            self._wanted[side] = w
            self._apply()

    def commit(self) -> None:
        now = tuple(self._wanted)
        if now != self._committed:
            self._committed = now
            self.panel_widths_changed.emit(*now)

    # -- layout ------------------------------------------------------------
    def _available(self) -> int:
        handles = sum(self.handleWidth() for i in range(1, self.count())
                      if not self.handle(i).isHidden())
        return max(0, self.width() - handles)

    def _apply(self) -> None:
        if self.count() != 3:
            return
        left, right = self.shown_widths()
        editor = max(0, self._available() - left - right)
        self.setSizes([left, editor, right])

    def addWidget(self, widget) -> None:            # noqa: N802 (Qt API)
        super().addWidget(widget)
        i = self.count() - 1
        if i in (0, 2):
            widget.setMinimumWidth(PANEL_MIN_W)
            widget.setMaximumWidth(PANEL_MAX_W)
            self.setStretchFactor(i, 0)
        else:
            self.setStretchFactor(i, 1)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._apply()
