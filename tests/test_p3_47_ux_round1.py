"""
P3.47 — UX round 1.

#1 The active Scene row stays visible in the sidebar lists (Recents and
   the context list), also after a resize; selection is never changed.
"""

import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])

from ui.panels.project_scene_sidebar import Sidebar, _SceneRow  # noqa: E402


def _settle(rounds=4):
    for _ in range(rounds):
        _app.processEvents()


def _scenes(n):
    return [{"id": "s%02d" % i, "name": "Scene %d" % i} for i in range(n)]


def _row_inside_viewport(scroll, row):
    top = row.mapTo(scroll.viewport(), row.rect().topLeft()).y()
    bottom = top + row.height()
    return top >= 0 and bottom <= scroll.viewport().height()


class TestActiveSceneVisible(unittest.TestCase):
    def setUp(self):
        self.bar = Sidebar()
        self.bar.resize(280, 420)
        self.bar.show()
        _settle()

    def tearDown(self):
        self.bar.close()
        self.bar.deleteLater()
        _settle()

    def _context_rows(self):
        layout = self.bar._context_list_layout
        return [layout.itemAt(i).widget() for i in range(layout.count())
                if isinstance(layout.itemAt(i).widget(), _SceneRow)]

    def test_context_list_scrolls_to_far_active_scene(self):
        self.bar._current_recents_context = "Scenes"
        self.bar.set_context_list(_scenes(40), active_id="s35")
        _settle()
        scroll = self.bar._context_scroll
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0,
                           "the test needs an overflowing list")
        row = self.bar._find_row(self.bar._context_list_layout, "s35")
        self.assertIsNotNone(row)
        self.assertTrue(_row_inside_viewport(scroll, row),
                        "active Scene 35 is outside the visible list")
        active = [r._scene_id for r in self._context_rows() if r._is_active] \
            if hasattr(_SceneRow, "_is_active") else None
        if active is not None:
            self.assertEqual(active, ["s35"])

    def test_recents_list_scrolls_to_active_scene(self):
        self.bar.set_scenes(_scenes(40))
        self.bar.set_active_scene("s33")
        _settle()
        scroll = self.bar._scene_scroll
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        row = self.bar._find_row(self.bar._scene_list_layout, "s33")
        self.assertTrue(_row_inside_viewport(scroll, row))
        self.assertEqual(self.bar._active_scene_id, "s33")

    def test_switching_back_to_top_scrolls_up(self):
        self.bar._current_recents_context = "Scenes"
        self.bar.set_context_list(_scenes(40), active_id="s39")
        _settle()
        self.bar.set_context_list(_scenes(40), active_id="s00")
        _settle()
        scroll = self.bar._context_scroll
        row = self.bar._find_row(self.bar._context_list_layout, "s00")
        self.assertTrue(_row_inside_viewport(scroll, row))

    def test_visible_active_row_does_not_move_the_list(self):
        self.bar._current_recents_context = "Scenes"
        self.bar.set_context_list(_scenes(40), active_id="s01")
        _settle()
        bar = self.bar._context_scroll.verticalScrollBar()
        self.assertEqual(bar.value(), 0)
        # A user scroll that keeps the active row visible is respected.
        self.bar.reveal_active_rows()
        _settle()
        self.assertEqual(bar.value(), 0)

    def test_resize_keeps_the_active_row_visible(self):
        self.bar._current_recents_context = "Scenes"
        self.bar.resize(280, 900)
        _settle()
        self.bar.set_context_list(_scenes(40), active_id="s30")
        _settle()
        self.bar.resize(280, 360)
        _settle(6)
        scroll = self.bar._context_scroll
        row = self.bar._find_row(self.bar._context_list_layout, "s30")
        self.assertTrue(_row_inside_viewport(scroll, row),
                        "after shrinking the window the active row is hidden")

    def test_unknown_active_id_is_harmless(self):
        self.bar._current_recents_context = "Scenes"
        self.bar.set_context_list(_scenes(5), active_id="missing")
        self.bar.set_active_scene("also-missing")
        _settle()
        self.bar.reveal_active_rows()


# ---------------------------------------------------------------------------
# #2 Default voice warning + no state leak into a new project
# ---------------------------------------------------------------------------
import shutil  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from unittest.mock import PropertyMock, patch  # noqa: E402


def _process(ms=30):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        _app.processEvents()
        time.sleep(0.004)


class TestDefaultVoiceWarning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from engine.engine import Engine
        from engine.models import VoiceProfile
        from engine.project_manager import ProjectManager
        from engine.recents_manager import RecentsManager
        from ui.main_window import MainWindow
        cls.tmpdir = tempfile.mkdtemp(prefix="guineo_p347_voice_")
        cls.engine = Engine(app_root=cls.tmpdir)
        cls.voice = VoiceProfile(id="v-alice", name="Alice")
        cls._patchers = [
            patch.object(type(cls.engine._model), "is_loaded",
                         new_callable=PropertyMock, return_value=True),
            patch.object(cls.engine, "get_voice",
                         side_effect=lambda vid: cls.voice
                         if vid == "v-alice" else None),
            # MainWindow refreshes the voice list from the engine (also
            # 100 ms after startup); it must contain the test voice.
            patch.object(cls.engine, "list_voices",
                         return_value=[cls.voice]),
        ]
        for p in cls._patchers:
            p.start()
        cls.win = MainWindow(cls.engine)
        cls.win._project_manager = ProjectManager(
            os.path.join(cls.tmpdir, "projects"))
        cls.win._recents_manager = RecentsManager()
        cls.win._refresh_sidebar()
        cls.win._control_panel.populate_voices([cls.voice])
        # MainWindow refreshes the sidebar 100 ms after construction
        # (QTimer.singleShot); let it run before the tests switch Scenes.
        _process(400)

    @classmethod
    def tearDownClass(cls):
        for p in cls._patchers:
            p.stop()
        try:
            cls.win.close()
        except Exception:
            pass
        _process()
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def _scene(self, name, voice_id):
        from engine.models import Scene
        proj = self.win._active_project
        order = max((s.sort_order for s in proj.scenes), default=-1) + 1
        scene = Scene(name=name, project_id=proj.id, text="Hello.",
                      sort_order=order, voice_profile_id=voice_id)
        proj.scenes.append(scene)
        return scene

    def _switch(self, scene):
        self.win._switch_to_scene(scene.id)
        _process()

    def _friendly_warning_visible(self):
        return not self.win._control_panel._friendly._voice_warning.isHidden()

    def test_scene_without_voice_warns(self):
        self._switch(self._scene("NoVoice", None))
        self.assertEqual(self.win._control_panel.voice_warning_kind(), "missing")
        self.assertTrue(self._friendly_warning_visible())

    def test_scene_with_voice_has_no_warning(self):
        self._switch(self._scene("WithVoice", "v-alice"))
        self.assertEqual(self.win._control_panel.voice_warning_kind(), "")
        self.assertFalse(self._friendly_warning_visible())

    def test_scene_with_deleted_voice_warns(self):
        self._switch(self._scene("Deleted", "v-gone"))
        self.assertEqual(self.win._control_panel.voice_warning_kind(), "deleted")
        self.assertIn("no longer exists",
                      self.win._control_panel._friendly._voice_warning_label.text())

    def test_switching_from_warning_to_voice_clears_it(self):
        self._switch(self._scene("A-none", None))
        self.assertTrue(self._friendly_warning_visible())
        self._switch(self._scene("B-alice", "v-alice"))
        self.assertFalse(self._friendly_warning_visible())

    def test_select_voice_button_opens_the_picker_path(self):
        self._switch(self._scene("Pick", None))
        hits = []
        self.win._control_panel.voice_library_requested.connect(
            lambda *a: hits.append(1))
        from ui.panels.voice_picker import VoicePickerDialog
        with patch.object(VoicePickerDialog, "exec", return_value=0):
            self.win._control_panel._friendly._voice_warning_btn.click()
            _process()
        self.assertEqual(hits, [1])

    def test_new_project_inherits_nothing_from_the_previous_scene(self):
        from PySide6.QtWidgets import QInputDialog
        src = self._scene("Rich", "v-alice")
        src.emotion = "Anger"
        src.speed = "Fast"
        self._switch(src)
        self.assertEqual(self.win._control_panel.get_selected_voice_id(),
                         "v-alice")
        with patch.object(QInputDialog, "getText",
                          return_value=("Fresh Project", True)):
            self.win._on_new_project()
        _process()
        new_scene = self.win._active_scene
        self.assertEqual(self.win._active_project.name, "Fresh Project")
        self.assertIsNone(self.win._control_panel.get_selected_voice_id(),
                          "the new project inherited the previous voice")
        self.assertEqual(self.win._control_panel.voice_warning_kind(), "missing")
        self.assertIsNone(self.win._emotion)
        self.assertEqual(self.win._speed, "Normal")
        # ... and the next save does not write the old state into it.
        self.win._save_current_scene_state()
        self.assertIsNone(new_scene.voice_profile_id)
        self.assertIsNone(new_scene.emotion)


# ---------------------------------------------------------------------------
# #4 Icons (HiDPI), click targets, keyboard access
# ---------------------------------------------------------------------------
from PySide6.QtCore import QSize, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402


class TestIconsAndKeyboard(unittest.TestCase):
    def test_icons_carry_sharp_rasters_for_each_scale(self):
        from ui.icon_registry import IconRegistry
        IconRegistry.clear_cache()
        icon = IconRegistry.icon("edit", 20, "#ffffff")
        for dpr in (1.0, 1.5, 2.0):
            pm = icon.pixmap(QSize(20, 20), dpr)
            self.assertAlmostEqual(pm.devicePixelRatio(), dpr)
            self.assertEqual(pm.width(), int(round(20 * dpr)),
                             "icon upscaled instead of rendered at %sx" % dpr)
            # Logical size stays 20.
            self.assertAlmostEqual(pm.width() / pm.devicePixelRatio(), 20, 1)

    def test_placeholder_is_also_multi_scale(self):
        from ui.icon_registry import IconRegistry
        icon = IconRegistry.icon("definitely_not_an_icon_name", 16, "#fff")
        self.assertEqual(icon.pixmap(QSize(16, 16), 2.0).width(), 32)

    def test_row_action_buttons_meet_the_click_target(self):
        from ui.panels import project_scene_sidebar as sb
        self.assertGreaterEqual(sb.ROW_ACTION_BTN_PX, 28)
        row = sb._SceneRow("s1", "Scene", renameable=True)
        self.assertGreaterEqual(row._rename_btn.width(), 28)
        self.assertGreaterEqual(row._rename_btn.height(), 28)
        crow = sb._CharacterRow("c1", "Narrator", [])
        self.assertGreaterEqual(crow._delete_btn.width(), 28)
        self.assertGreaterEqual(crow._delete_btn.height(), 28)
        from ui.panels.project_scene_bar import ProjectSceneBar
        bar = ProjectSceneBar()
        self.assertGreaterEqual(bar._edit_btn.width(), 28)
        self.assertGreaterEqual(bar._edit_btn.height(), 28)

    def test_scene_row_keyboard(self):
        from ui.panels.project_scene_sidebar import _SceneRow
        row = _SceneRow("s7", "Scene 7", renameable=True)
        self.assertEqual(row.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        opened, renamed = [], []
        row.clicked_signal.connect(opened.append)
        row.rename_requested.connect(renamed.append)
        row.show()
        _settle()
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            QTest.keyClick(row, key)
        QTest.keyClick(row, Qt.Key.Key_F2)
        self.assertEqual(opened, ["s7", "s7", "s7"])
        self.assertEqual(renamed, ["s7"])
        row.close()

    def test_non_renameable_scene_row_ignores_f2(self):
        from ui.panels.project_scene_sidebar import _SceneRow
        row = _SceneRow("s8", "Recent", renameable=False)
        renamed = []
        row.rename_requested.connect(renamed.append)
        QTest.keyClick(row, Qt.Key.Key_F2)
        self.assertEqual(renamed, [])

    def test_character_row_keyboard_and_escape_cancels_rename(self):
        from ui.panels.project_scene_sidebar import _CharacterRow
        row = _CharacterRow("c1", "Narrator", [])
        self.assertEqual(row.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        selected, renamed = [], []
        row.selected.connect(selected.append)
        row.rename_requested.connect(lambda cid, n: renamed.append(n))
        row.show()
        _settle()
        QTest.keyClick(row, Qt.Key.Key_Return)
        self.assertEqual(selected, ["c1"])
        QTest.keyClick(row, Qt.Key.Key_F2)
        self.assertTrue(row._editing)
        row._name_edit.setText("Changed")
        QTest.keyClick(row._name_edit, Qt.Key.Key_Escape)
        _settle()
        self.assertFalse(row._editing)
        self.assertTrue(row._name_edit.isHidden())
        self.assertEqual(renamed, [], "Esc must not commit the rename")
        row.close()


# ---------------------------------------------------------------------------
# P3.48 follow-up: the pencils stayed tiny under the real theme
# ---------------------------------------------------------------------------
def _glyph_size(widget):
    """Bounding box of the pixels that differ from the corner pixel."""
    img = widget.grab().toImage()
    bg = img.pixelColor(1, 1)
    xs, ys = [], []
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                    + abs(c.blue() - bg.blue())) > 40:
                xs.append(x)
                ys.append(y)
    if not xs:
        return (0, 0)
    return (max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


class TestIconsUnderTheme(unittest.TestCase):
    """The theme's global ``QToolButton { padding: 6px 8px }`` left an
    8-12 px content box on the 28 px buttons, so Qt shrank the 18-20 px
    pencil (user report: "extrém pici a ceruza ikon"). Rendered inside a
    container that carries the REAL theme QSS."""

    def _themed(self, widget):
        from PySide6.QtWidgets import QVBoxLayout, QWidget
        from ui.theme import THEMES, generate_qss
        host = QWidget()
        host.setStyleSheet(generate_qss(THEMES["modern-dark"]))
        QVBoxLayout(host).addWidget(widget)
        host.resize(600, 60)
        host.show()
        _settle()
        self.addCleanup(host.close)
        return widget

    def _assert_glyph(self, btn, minimum):
        w, h = _glyph_size(btn)
        self.assertGreaterEqual(
            max(w, h), minimum,
            "icon rendered at %sx%s px on a %sx%s button" % (
                w, h, btn.width(), btn.height()))

    def test_scene_bar_pencil(self):
        from ui.panels.project_scene_bar import ProjectSceneBar
        bar = self._themed(ProjectSceneBar())
        self.assertEqual(bar._edit_btn.iconSize().width(), 20)
        self._assert_glyph(bar._edit_btn, 14)

    def test_scene_row_pencil(self):
        from ui.panels.project_scene_sidebar import _SceneRow
        row = self._themed(_SceneRow("s1", "Scene", renameable=True))
        self._assert_glyph(row._rename_btn, 14)

    def test_character_delete_icon(self):
        from ui.panels.project_scene_sidebar import _CharacterRow
        row = self._themed(_CharacterRow("c1", "Narrator", []))
        self._assert_glyph(row._delete_btn, 11)


if __name__ == "__main__":
    unittest.main()
