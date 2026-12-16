"""User request 2026-12-15:

1. The left and right panels can be dragged inwards in steps
   (440 → 500 → 600 → 700 → 800); the widths are saved and restored.
2. Switching scenes must not re-lay the scene list out narrow and wide
   again (the right-aligned icons slid right-to-left on every switch).
3. A block label squeezed between two neighbours (two sentence blocks
   on one text line, then a single blank line) must not paint into the
   next block's label.
"""
import os
import sys
import tempfile
import shutil
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEvent, QObject, QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor, QPixmap  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from ui.widgets.snap_splitter import (  # noqa: E402
    EDITOR_MIN_W, PANEL_STEPS, SnapSplitter, fit_widths, snap_width,
)

app = QApplication.instance() or QApplication([])


def _process(n=10):
    for _ in range(n):
        app.processEvents()


class TestSnapMath(unittest.TestCase):
    def test_snap_width(self):
        self.assertEqual(PANEL_STEPS, (440, 500, 600, 700, 800))
        for w, want in ((0, 440), (300, 440), (440, 440), (469, 440),
                        (471, 500), (549, 500), (551, 600), (760, 800),
                        (2000, 800), ("x", 440), (None, 440)):
            self.assertEqual(snap_width(w), want, w)

    def test_fit_widths_steps_the_wider_side_down(self):
        self.assertEqual(fit_widths(800, 800, 3000), (800, 800))
        left, right = fit_widths(800, 600, 1500)
        self.assertGreaterEqual(1500 - left - right, EDITOR_MIN_W)
        self.assertEqual((left, right), (500, 600))
        self.assertEqual(fit_widths(800, 800, 900), (440, 440))


class TestSnapSplitter(unittest.TestCase):
    def make(self, width=1900):
        sp = SnapSplitter()
        self.panels = [QWidget(), QWidget(), QWidget()]
        for w in self.panels:
            sp.addWidget(w)
        sp.resize(width, 600)
        sp.show()
        _process()
        self.addCleanup(sp.close)
        return sp

    def drag(self, sp, index, to_x):
        h = sp.handle(index)
        mid = QPoint(h.width() // 2, h.height() // 2)
        QTest.mousePress(h, Qt.MouseButton.LeftButton, pos=mid)
        target = h.mapFrom(sp, QPoint(to_x, h.height() // 2))
        QTest.mouseMove(h, target)
        QTest.mouseRelease(h, Qt.MouseButton.LeftButton, pos=target)
        _process()

    def test_default_and_restored_widths(self):
        sp = self.make()
        self.assertEqual(sp.sizes()[0], 440)
        self.assertEqual(sp.sizes()[2], 440)
        sp.set_panel_widths(620, 790)          # saved values snap
        _process()
        self.assertEqual(sp.panel_widths(), (600, 800))
        self.assertEqual((sp.sizes()[0], sp.sizes()[2]), (600, 800))

    def test_drag_left_and_right_in_steps_and_signal(self):
        sp = self.make()
        got = []
        sp.panel_widths_changed.connect(lambda a, b: got.append((a, b)))
        self.drag(sp, 1, 690)                  # left edge dragged right
        self.assertEqual(sp.panel_widths()[0], 700)
        self.assertEqual(sp.sizes()[0], 700)
        self.drag(sp, 2, sp.width() - 560)     # right edge dragged left
        self.assertEqual(sp.panel_widths(), (700, 600))
        self.assertEqual(got, [(700, 440), (700, 600)])
        self.drag(sp, 1, 1400)                 # beyond the last step
        self.assertEqual(sp.panel_widths()[0], 800)

    def test_double_click_resets_to_440(self):
        sp = self.make()
        sp.set_panel_widths(800, 700)
        got = []
        sp.panel_widths_changed.connect(lambda a, b: got.append((a, b)))
        QTest.mouseDClick(sp.handle(1), Qt.MouseButton.LeftButton)
        _process()
        self.assertEqual(sp.panel_widths(), (440, 700))
        self.assertEqual(got, [(440, 700)])

    def test_narrow_window_fits_and_keeps_the_choice(self):
        sp = self.make(width=1900)
        sp.set_panel_widths(800, 800)
        sp.resize(1400, 600)
        _process()
        left, _, right = sp.sizes()
        self.assertGreaterEqual(sp.sizes()[1], EDITOR_MIN_W - 1)
        self.assertLess(left + right, 1600)
        self.assertEqual(sp.panel_widths(), (800, 800))   # kept
        sp.resize(2200, 600)
        _process()
        self.assertEqual((sp.sizes()[0], sp.sizes()[2]), (800, 800))

    def test_drag_stops_where_the_window_ends(self):
        sp = self.make(width=1400)
        self.drag(sp, 1, 900)
        left, editor, right = sp.sizes()
        self.assertEqual(right, 440)
        self.assertGreaterEqual(editor, EDITOR_MIN_W - 1)
        self.assertEqual(sp.panel_widths()[0], left)       # what you see


class TestSaveLayout(unittest.TestCase):
    def test_widths_saved_with_the_window(self):
        from engine.settings_manager import SettingsManager
        from ui.main_window import MainWindow
        tmp = tempfile.mkdtemp(prefix="ss_layout_")
        self.addCleanup(shutil.rmtree, tmp, True)
        sm = SettingsManager(tmp)
        sp = SnapSplitter()
        for _ in range(3):
            sp.addWidget(QWidget())
        sp.set_panel_widths(700, 500)
        stub = SimpleNamespace(_engine=SimpleNamespace(_settings=sm),
                               width=lambda: 1800, height=lambda: 1000,
                               _h_splitter=sp)
        MainWindow._save_layout(stub)
        self.assertEqual(sm.get("window", "sidebar_width"), 700)
        self.assertEqual(sm.get("window", "control_panel_width"), 500)
        self.assertEqual(sm.get("window", "width"), 1800)


class TestSceneListNoJitter(unittest.TestCase):
    def test_switching_scenes_keeps_the_list_width(self):
        from ui.panels.project_scene_sidebar import Sidebar
        sb = Sidebar()
        sb.resize(440, 900)
        sb.show()
        self.addCleanup(sb.close)
        sb.set_scenes([{"id": "s%d" % i, "name": "Fejezet %d" % i,
                        "status": "complete", "voice_state": "ok",
                        "voice_name": "Ferenc"} for i in range(12)])
        _process()
        widths = []

        class F(QObject):
            def eventFilter(self, o, e):
                if e.type() == QEvent.Type.Resize:
                    widths.append(e.size().width())
                return False

        f = F()
        sb._scene_container.installEventFilter(f)
        for sid in ("s3", "s11", "s0", "s7"):
            sb.set_active_scene(sid)
            _process()
        self.assertEqual(widths, [], "the list was re-laid out narrow/wide")
        self.assertEqual(sb._scene_container.width(),
                         sb._scene_scroll.viewport().width())
        # The active row is still scrolled into view.
        row = sb._find_row(sb._scene_list_layout, "s7")
        top = row.mapTo(sb._scene_scroll.viewport(), QPoint(0, 0)).y()
        self.assertGreaterEqual(top, -1)
        self.assertLessEqual(top + row.height(),
                             sb._scene_scroll.viewport().height() + 1)


class TestSceneListNotRebuilt(unittest.TestCase):
    """2026-12-16: a Scene switch refreshed both lists with the same
    entries — every row was deleted and built again on each click."""

    def setUp(self):
        from ui.panels.project_scene_sidebar import Sidebar, _SceneRow
        self.Row = _SceneRow
        self.sb = Sidebar()
        self.sb.resize(440, 900)
        self.sb.show()
        self.addCleanup(self.sb.close)
        self.sb._current_recents_context = "Scenes"
        _process()

    def rows(self, layout):
        out = []
        for i in range(layout.count()):
            w = layout.itemAt(i).widget()
            if isinstance(w, self.Row):
                out.append(w)
        return out

    def test_context_list_same_entries_keeps_rows(self):
        entries = [{"id": "s%d" % i, "name": "Fejezet %d" % i,
                    "status": "complete"} for i in range(8)]
        self.sb.set_context_list(entries, active_id="s0")
        before = self.rows(self.sb._context_list_layout)
        self.sb.set_context_list(list(entries), active_id="s5")
        _process()
        after = self.rows(self.sb._context_list_layout)
        self.assertEqual([id(r) for r in before], [id(r) for r in after])
        self.assertEqual([r._is_active for r in after],
                         [i == 5 for i in range(8)])
        # A real change (renamed scene) still rebuilds.
        entries[2] = dict(entries[2], name="Új név")
        self.sb.set_context_list(entries, active_id="s5")
        names = [r._scene_name for r in
                 self.rows(self.sb._context_list_layout)]
        self.assertIn("Új név", names)

    def test_recents_reuse_rows_and_only_add_new(self):
        e = lambda i: {"id": "s%d" % i, "name": "Fejezet %d" % i,  # noqa
                       "subtitle": "Könyv"}
        self.sb.set_recents([e(1), e(2), e(3)], "Scenes")
        r1 = {r._scene_id: r for r in self.rows(self.sb._scene_list_layout)}
        # Click on s3: it moves to the top, the rows stay the same.
        self.sb.set_recents([e(3), e(1), e(2)], "Scenes")
        now = self.rows(self.sb._scene_list_layout)
        self.assertEqual([r._scene_id for r in now], ["s3", "s1", "s2"])
        self.assertTrue(all(r is r1[r._scene_id] for r in now))
        # A new scene: one new row, the others reused.
        self.sb.set_recents([e(4), e(3), e(1), e(2)], "Scenes")
        now = self.rows(self.sb._scene_list_layout)
        self.assertEqual([r._scene_id for r in now], ["s4", "s3", "s1", "s2"])
        self.assertTrue(all(r is r1[r._scene_id] for r in now[1:]))
        # Same list again: untouched.
        before = [id(r) for r in now]
        self.sb.set_recents([e(4), e(3), e(1), e(2)], "Scenes")
        self.assertEqual(before, [id(r) for r in
                                  self.rows(self.sb._scene_list_layout)])
        # Clicking a reused row still reports the right scene.
        got = []
        self.sb.recent_item_clicked.connect(lambda c, i: got.append((c, i)))
        now[2].clicked_signal.emit("s1")
        self.assertEqual(got, [("Scenes", "s1")])

    def test_character_voices_refresh_still_rebuilds(self):
        self.sb._current_recents_context = "Characters"
        entries = [{"id": "c1", "name": "Anna", "voice_profile_id": ""}]
        self.sb.set_context_list(entries, active_id=None)
        self.sb._context_sig = ("unchanged",)
        sig_before = self.sb._context_sig
        self.sb.update_voices([{"id": "v1", "name": "Ferenc"}])
        self.assertNotEqual(self.sb._context_sig, sig_before)


class TestSqueezedGutterRow(unittest.TestCase):
    def test_squeezed_label_stays_in_its_band(self):
        from engine.narration_blocks import PromptBlock
        from ui.panels.narration_editor import (
            BlockAwarePlainTextEdit, _BlockGutterWidget)
        a = "Amikor kinyitottam a szememet, emberek bámultak rám. "
        b = "Sokkos és zavarodott állapotomban fel sem fogtam."
        c = "A tanár átkarolta a vállamat."
        text = a + b + "\n\n" + c
        ed = BlockAwarePlainTextEdit()
        ed.setPlainText(text)
        ed.resize(1400, 300)
        ed.show()
        self.addCleanup(ed.close)
        _process()
        blocks = [PromptBlock(start_offset=0, end_offset=len(a) - 1),
                  PromptBlock(start_offset=len(a),
                              end_offset=len(a) + len(b)),
                  PromptBlock(start_offset=len(a) + len(b) + 2,
                              end_offset=len(text))]
        for bl in blocks:
            bl.status = "done"
        ed.set_block_data(blocks, None, {})
        ed.set_show_blocks(True)
        _process()
        g = ed._block_gutter_widget
        # The squeezed geometry of the report (the editor's line height
        # is 17 px with the bundled fonts; set it directly so the test
        # does not depend on the machine's fonts): B2 gets a 10 px band,
        # B3's row starts right below it.
        top = 30
        b2 = (blocks[1], top, top + 10)
        b3_top = top + 11
        self.assertLess(b2[2] - b2[1], _BlockGutterWidget.MIN_ROW_HEIGHT)
        ed._blocks = [blocks[1]]
        g._block_rows = lambda: [b2]
        pm = QPixmap(g.size())
        pm.fill(QColor("#000000"))
        g.render(pm)
        img = pm.toImage()
        bg = img.pixelColor(g.width() - 2, b3_top + 10)
        # Without a usable font the label draws no glyphs at all, and
        # the test would prove nothing (this file sets no font folder on
        # purpose: that would change the font metrics of every later
        # test in the same run).
        inked = any(img.pixelColor(x, y) != img.pixelColor(x, b2[1] + 1)
                    for y in range(b2[1] + 3, b2[2])
                    for x in range(12, 40))
        if not inked:
            self.skipTest("no font glyphs in this offscreen environment")
        for y in range(b3_top + 1, b3_top + 18):
            for x in range(0, g.width()):
                self.assertEqual(img.pixelColor(x, y), bg,
                                 "B2 painted into B3's row at y=%d" % y)


if __name__ == "__main__":
    unittest.main()
