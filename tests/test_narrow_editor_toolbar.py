"""2026-12-24: the editor's button bar shortens its labels instead of
clipping them, and a removed "No items" row disappears at once."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from PySide6.QtWidgets import QApplication, QLabel

_app = QApplication.instance() or QApplication([])

from ui.font_loader import load_fonts  # noqa: E402
load_fonts()        # the label widths depend on the app's own font


def _settle():
    for _ in range(3):      # nested layouts settle one round at a time
        _app.processEvents()


def _editor(width):
    from ui.panels.narration_editor import NarrationEditor
    ed = NarrationEditor()
    ed.resize(width, 700)
    ed.show()
    ed._analyze_btn.setVisible(True)
    ed._check_btn.setText("\u26a0 12")
    ed._check_btn.setVisible(True)
    _settle()
    return ed


BUTTONS = ("_plain_btn", "_blocks_btn", "_preview_btn", "_raw_mode_cb",
           "_analyze_btn", "_generate_long_btn", "_generate_all_btn")


@pytest.mark.parametrize("width", [1100, 860, 760, 675, 600, 510, 420])
def test_no_label_is_clipped(width):
    ed = _editor(width)
    try:
        for name in BUTTONS:
            b = getattr(ed, name)
            assert b.width() >= b.sizeHint().width(), (name, b.text())
        assert ed._toolbar.width() <= width
    finally:
        ed.close()


def test_full_labels_return():
    ed = _editor(1100)
    try:
        full = [getattr(ed, n).text() for n in BUTTONS]
        assert "Narration Blocks" in full
        ed.resize(600, 700)
        _settle()
        assert [getattr(ed, n).text() for n in BUTTONS] != full
        ed.resize(1100, 700)
        _settle()
        assert [getattr(ed, n).text() for n in BUTTONS] == full
    finally:
        ed.close()


def test_empty_label_hidden_when_rows_arrive():
    from ui.panels.project_scene_sidebar import Sidebar
    side = Sidebar()
    side.show()
    side.set_context_list([])
    side.set_context_list([{"id": "a", "name": "Project A"}])
    shown = [w.text() for w in side._context_container.findChildren(QLabel)
             if not w.isHidden() and w.text().startswith("No ")]
    assert shown == []
    side.close()
