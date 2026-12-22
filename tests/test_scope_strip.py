"""P3.50: the APPLIES TO strip, and the Scene voice while a Character's
voice is shown (docs/design/P3_47_3_SCOPE_INDICATOR.md)."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest

from test_p3_39_token_integrity import _MWHarness, process

TEXT = "The night was quiet. Then a small light appeared on the water."
CUT = TEXT.index("Then")


class TestScopeStrip(_MWHarness, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._boot()

    @classmethod
    def tearDownClass(cls):
        cls._shutdown()

    def setUp(self):
        from engine.narration_blocks import PromptBlock
        self.win._emotion = None
        self.ed = self._editor()
        self.ed._set_mode(self.ed.MODE_PLAIN)
        self.ed.set_text(TEXT)
        self.ed._set_mode(self.ed.MODE_BLOCKS)
        self.ed.set_scene_blocks(
            [PromptBlock(start_offset=0, end_offset=CUT),
             PromptBlock(start_offset=CUT, end_offset=len(TEXT))], TEXT)
        process()
        self.strip = self._panel()._scope

    def select(self, start, end):
        c = self.ed._editor.textCursor()
        c.setPosition(start)
        c.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        self.ed._editor.setTextCursor(c)
        process()

    def esc(self):
        QTest.keyClick(self.ed._editor, Qt.Key.Key_Escape)
        process()

    def test_three_states_and_the_esc_ladder(self):
        s = self.strip
        self.assertEqual(s.state, s.SCENE)
        self.assertTrue(s._btn.isHidden())
        self.select(CUT + 7, CUT + 12)
        self.assertEqual(s.state, s.PARTIAL)
        self.assertIn("Block 2", s._title.full_text)
        self.esc()
        self.assertEqual(s.state, s.BLOCK)
        self.assertIn("Then a small", s._title.full_text)
        self.esc()
        self.assertEqual(s.state, s.SCENE)
        self.assertIsNone(self.win._block_scope_valid_id())
        self._emotion_buttons()._buttons["Awe"].click()
        self.assertEqual(self.win._emotion, "Awe")
        self.assertTrue(all(b.emotion is None for b in self._blocks()))

    def test_whole_block_selected_is_not_partial(self):
        for a, b, name in ((CUT, len(TEXT), "Block 2"), (0, CUT, "Block 1")):
            self.select(a, b)
            self.assertEqual(self.strip.state, self.strip.BLOCK)
            self.assertIn(name, self.strip._title.full_text)

    def test_esc_at_the_end_of_the_text_keeps_the_block(self):
        self.select(CUT + 7, len(TEXT))
        self.assertEqual(self.strip.state, self.strip.PARTIAL)
        self.esc()
        self.assertEqual(self.strip.state, self.strip.BLOCK)

    def test_height_is_constant(self):
        h = [self.strip.height()]
        self.select(CUT + 7, CUT + 12)
        h.append(self.strip.height())
        self.assertEqual(len(set(h)), 1)

    def test_whole_scene_button(self):
        self.select(CUT + 7, CUT + 7)
        self.assertEqual(self.strip.state, self.strip.BLOCK)
        self.strip._btn.click()
        self.assertEqual(self.strip.state, self.strip.SCENE)
        self.assertIsNone(self.ed._selected_block_id)

    def test_make_a_block_then_change_only_that(self):
        start = TEXT.index("small")
        self.select(start, start + 5)
        self.strip._btn.click()
        process()
        self.assertEqual(self.strip.state, self.strip.BLOCK)
        self.assertEqual(
            [TEXT[b.start_offset:b.end_offset] for b in self._blocks()],
            [TEXT[:CUT], "Then a ", "small", " light appeared on the water."])
        self._emotion_buttons()._buttons["Awe"].click()
        self.assertEqual([b.emotion for b in self._blocks()],
                         [None, None, "Awe", None])
        self.assertIn("emotion", self.strip._note.full_text)

    def test_every_way_out_returns_to_the_scene(self):
        s = self.strip
        self.select(CUT + 7, CUT + 7)
        self.ed._set_mode(self.ed.MODE_PLAIN)
        self.assertEqual(s.state, s.SCENE)
        self.ed._set_mode(self.ed.MODE_BLOCKS)
        self.select(3, 3)
        self.assertEqual(s.state, s.BLOCK)
        self.ed._do_delete(self.ed._selected_block_id)
        self.assertEqual(s.state, s.SCENE)

    def test_plain_text_selection_is_whole_scene(self):
        self.ed._set_mode(self.ed.MODE_PLAIN)
        self.select(3, 8)
        self.assertEqual(self.strip.state, self.strip.SCENE)

    # The Scene voice behind a Character's voice ------------------------
    def test_character_voice_never_becomes_the_scene_voice(self):
        win, panel = self.win, self._panel()
        voices = {v: SimpleNamespace(
            id=v, name=v, gender="", duration=1.0, sample_rate=24000,
            channels=1, reference_transcript="", avatar_path="",
            has_reference=False) for v in ("scene", "hero")}
        hero = SimpleNamespace(name="Hero", voice_profile_id="hero")
        project = SimpleNamespace(get_character=lambda _id: hero)
        blocks = self._blocks()
        blocks[0].character_id = "c1"
        panel.populate_voices(list(voices.values()))
        panel.set_selected_voice_id("scene")
        with patch.object(win, "_active_project", project), \
                patch.object(win, "_engine",
                             SimpleNamespace(get_voice=voices.get,
                                             is_generating=False)):
            self._select_block(0)
            self.assertEqual(panel.get_selected_voice_id(), "hero")
            self.assertEqual(win._scene_voice_id(), "scene")
            self._select_block(1)
            self.assertEqual(panel.get_selected_voice_id(), "scene")
            self._select_block(0)
            self._deselect_block()
            self.assertEqual(panel.get_selected_voice_id(), "scene")
            self.assertFalse(win._voice_display_overridden)


if __name__ == "__main__":
    unittest.main()
