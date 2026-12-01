"""P3.46.1 — audit C2: text typed at a block boundary belongs to a block.

Before P3.46.1 an insertion exactly at a block's end (or start) was owned
by NO block, and Narration Blocks generation (Generate Long) synthesizes
block-owned text only — the typed text was silently never spoken.

Audit reproduction: "Első mondat. Második mondat." is one block [0, 28);
appending " Harmadik mondat." left the block at [0, 28) for 45 chars.

This is NOT the Generate Long part-splitting (long blocks are still split
into parts downstream); it is about which block OWNS the text at all.
"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from engine.narration_block_manager import (  # noqa: E402
    NarrationBlockManager, find_uncovered_text, validate_block_ranges)
from engine.narration_blocks import PromptBlock  # noqa: E402

AUDIT_TEXT = "Első mondat. Második mondat."
TEXT = "First sentence here.\n\nSecond block text here.\n\nThird block text here."
A_TXT, B_TXT, C_TXT = ("First sentence here.", "Second block text here.",
                       "Third block text here.")
A_SPAN = (0, len(A_TXT))
B_SPAN = (TEXT.index(B_TXT), TEXT.index(B_TXT) + len(B_TXT))
C_SPAN = (TEXT.index(C_TXT), TEXT.index(C_TXT) + len(C_TXT))


def make_mgr(text, spans):
    mgr = NarrationBlockManager()
    mgr._blocks = [PromptBlock(start_offset=s, end_offset=e) for s, e in spans]
    mgr._last_text = text
    return mgr


def type_chars(mgr, text, pos, chars):
    """Character-by-character typing through the diff path."""
    for ch in chars:
        text = text[:pos] + ch + text[pos:]
        mgr.on_text_changed(text)
        pos += 1
    return text


def owned(mgr, text):
    return [text[b.start_offset:b.end_offset] for b in mgr.blocks]


# ---------------------------------------------------------------------------
# 1. The engine rule (single authoritative transform)
# ---------------------------------------------------------------------------
class TestBoundaryOwnership(unittest.TestCase):

    def test_audit_reproduction_append_at_document_end(self):
        mgr = NarrationBlockManager()
        mgr.auto_detect(AUDIT_TEXT)
        self.assertEqual([(b.start_offset, b.end_offset)
                          for b in mgr.blocks], [(0, 28)])
        new_text = AUDIT_TEXT + " Harmadik mondat."
        mgr.on_text_changed(new_text)
        self.assertEqual(find_uncovered_text(mgr.blocks, new_text), [],
                         "the appended sentence must belong to a block")
        self.assertEqual("".join(owned(mgr, new_text)), new_text)

    def test_character_by_character_typing_after_last_block(self):
        mgr = make_mgr(TEXT, [A_SPAN, B_SPAN, C_SPAN])
        text = type_chars(mgr, TEXT, len(TEXT), " New end.")
        self.assertEqual(owned(mgr, text)[2], C_TXT + " New end.")
        self.assertEqual(find_uncovered_text(mgr.blocks, text), [])

    def test_typing_at_block_end_continues_that_block(self):
        mgr = make_mgr(TEXT, [A_SPAN, B_SPAN, C_SPAN])
        text = type_chars(mgr, TEXT, A_SPAN[1], " More.")
        self.assertEqual(owned(mgr, text),
                         [A_TXT + " More.", B_TXT, C_TXT])
        self.assertEqual(validate_block_ranges(mgr.blocks, text), [])

    def test_typing_in_front_of_first_block(self):
        mgr = make_mgr(TEXT, [A_SPAN, B_SPAN, C_SPAN])
        text = type_chars(mgr, TEXT, 0, "Intro. ")
        self.assertEqual(owned(mgr, text)[0], "Intro. " + A_TXT)
        self.assertEqual(find_uncovered_text(mgr.blocks, text), [])

    def test_typing_at_start_of_block_after_a_gap(self):
        mgr = make_mgr(TEXT, [A_SPAN, B_SPAN, C_SPAN])
        text = type_chars(mgr, TEXT, B_SPAN[0], "New. ")
        self.assertEqual(owned(mgr, text),
                         [A_TXT, "New. " + B_TXT, C_TXT])

    def test_adjacent_blocks_preceding_block_wins(self):
        """Blocks touching at p: the block ending at p owns the insertion
        (typing continues the previous block); the next one shifts."""
        text = "AAAABBBB"
        mgr = make_mgr(text, [(0, 4), (4, 8)])
        text = type_chars(mgr, text, 4, "xx")
        self.assertEqual(owned(mgr, text), ["AAAAxx", "BBBB"])
        self.assertEqual(validate_block_ranges(mgr.blocks, text), [])

    def test_blank_lines_pushed_in_front_of_a_block_stay_outside(self):
        """Whitespace-only text in front of a block carries no speech; a
        block must not start with blank lines."""
        mgr = make_mgr(TEXT, [A_SPAN, B_SPAN, C_SPAN])
        text = TEXT[:B_SPAN[0]] + "\n\n" + TEXT[B_SPAN[0]:]
        mgr.on_text_changed(text)
        self.assertEqual(owned(mgr, text), [A_TXT, B_TXT, C_TXT])

    def test_typing_inside_a_gap_stays_unowned_and_is_reported(self):
        """Strictly inside a gap there is no owner — this is a permitted
        state, so it is surfaced (find_uncovered_text), never dropped
        silently."""
        mgr = make_mgr(TEXT, [A_SPAN, B_SPAN, C_SPAN])
        pos = A_SPAN[1] + 1                     # between the two newlines
        text = TEXT[:pos] + "Orphan." + TEXT[pos:]
        mgr.on_text_changed(text)
        self.assertEqual(owned(mgr, text), [A_TXT, B_TXT, C_TXT])
        gaps = find_uncovered_text(mgr.blocks, text)
        self.assertEqual(len(gaps), 1)
        self.assertIn("Orphan.", gaps[0][2])

    def test_insertions_shift_with_text_typed_in_front(self):
        from engine.narration_blocks import SfxInsertion
        mgr = make_mgr(TEXT, [A_SPAN, B_SPAN, C_SPAN])
        mgr._blocks[0].sfx_insertions = [SfxInsertion("Sigh", "Ahh", 5)]
        text = TEXT[:0] + "Hi. " + TEXT
        mgr.on_text_changed(text)
        a = mgr.blocks[0]
        self.assertEqual(a.sfx_insertions[0].offset, 9,
                         "the SFX anchor stays on the same word")

    def test_exact_position_path_follows_the_same_rule(self):
        """on_document_edit (QTextDocument.contentsChange) uses the same
        transform."""
        mgr = make_mgr(TEXT, [A_SPAN, B_SPAN, C_SPAN])
        text = TEXT + " tail"
        mgr.on_document_edit(len(TEXT), 0, len(" tail"), text)
        self.assertEqual(owned(mgr, text)[2], C_TXT + " tail")


class TestFindUncoveredText(unittest.TestCase):

    def test_whitespace_gaps_are_ignored(self):
        mgr = make_mgr(TEXT, [A_SPAN, B_SPAN, C_SPAN])
        self.assertEqual(find_uncovered_text(mgr.blocks, TEXT), [])

    def test_leading_middle_and_trailing_passages(self):
        text = "Pre. " + TEXT + " Post."
        off = len("Pre. ")
        spans = [(s + off, e + off) for s, e in (A_SPAN, C_SPAN)]
        gaps = find_uncovered_text(make_mgr(text, spans).blocks, text)
        self.assertEqual([g[2].strip() for g in gaps],
                         ["Pre.", B_TXT, "Post."])

    def test_no_blocks_means_no_report(self):
        """Plain-text mode (no blocks) generates the whole text."""
        self.assertEqual(find_uncovered_text([], "Some text."), [])


# ---------------------------------------------------------------------------
# 2. Create Block from selection keeps the tail of a spanning block
# ---------------------------------------------------------------------------
class TestCreateBlockFromSelection(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from ui.panels.narration_editor import NarrationEditor
        self.ed = NarrationEditor()
        self.ed._plain_btn.setChecked(True)
        self.ed._editor.setPlainText(TEXT)
        self.ed._block_manager._blocks = [
            PromptBlock(start_offset=s, end_offset=e, character_id="chr1")
            for s, e in (A_SPAN, B_SPAN, C_SPAN)]
        self.ed._block_manager._last_text = TEXT
        self.ed._blocks_btn.setChecked(True)

    def tearDown(self):
        self.ed.deleteLater()

    def _select(self, start, end):
        from PySide6.QtGui import QTextCursor
        c = QTextCursor(self.ed._editor.document())
        c.setPosition(start)
        c.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        self.ed._editor.setTextCursor(c)

    def test_selection_inside_a_block_keeps_head_and_tail(self):
        s = B_SPAN[0] + len("Second ")
        e = s + len("block")
        self._select(s, e)
        self.ed._create_block_from_selection()
        text = self.ed._editor.toPlainText()
        blocks = self.ed._block_manager.blocks
        self.assertEqual(owned(self.ed._block_manager, text),
                         [A_TXT, "Second ", "block", " text here.", C_TXT])
        self.assertEqual(find_uncovered_text(blocks, text), [],
                         "the tail after the selection must stay owned")
        self.assertEqual(validate_block_ranges(blocks, text), [])
        # The tail keeps the original block's Character.
        self.assertEqual(blocks[3].character_id, "chr1")


# ---------------------------------------------------------------------------
# 3. Generate Long never drops unassigned text silently
# ---------------------------------------------------------------------------
class TestGenerateLongWarnsAboutUnassignedText(unittest.TestCase):

    def setUp(self):
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        from engine.engine import Engine
        from ui.main_window import MainWindow
        self.tmp = tempfile.mkdtemp(prefix="ss_p3461c2_")
        self.win = MainWindow(Engine(app_root=self.tmp))
        self.win._ask_unsaved_changes = lambda names: "discard"
        ed = self.win._editor
        ed._plain_btn.setChecked(True)
        pos = A_SPAN[1] + 1
        self.text = TEXT[:pos] + "Orphan sentence." + TEXT[pos:]
        ed._editor.setPlainText(self.text)
        shift = len("Orphan sentence.")
        ed._block_manager._blocks = [
            PromptBlock(start_offset=A_SPAN[0], end_offset=A_SPAN[1]),
            PromptBlock(start_offset=B_SPAN[0] + shift,
                        end_offset=B_SPAN[1] + shift)]
        ed._block_manager._last_text = self.text

    def tearDown(self):
        self.win.close()
        self.win.deleteLater()
        self.app.processEvents()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, answer):
        confirm = mock.Mock(return_value=answer)
        self.win._confirm_uncovered_text = confirm
        sentinel = RuntimeError("reached the splitter")
        with mock.patch("engine.narration_splitter.NarrationSplitter.split",
                        side_effect=sentinel):
            try:
                self.win._on_generate_long_narration()
                reached = False
            except RuntimeError as exc:
                reached = exc is sentinel
        return confirm, reached

    def test_cancel_stops_before_any_part_is_built(self):
        confirm, reached = self._run(False)
        confirm.assert_called_once()
        passages = [g[2] for g in confirm.call_args[0][0]]
        self.assertTrue(any("Orphan sentence." in p for p in passages))
        self.assertTrue(any(C_TXT in p for p in passages))
        self.assertFalse(reached, "Cancel must stop Generate Long")

    def test_generate_without_it_proceeds(self):
        confirm, reached = self._run(True)
        confirm.assert_called_once()
        self.assertTrue(reached)

    def test_fully_covered_text_does_not_ask(self):
        ed = self.win._editor
        ed._editor.setPlainText(TEXT)
        ed._block_manager._blocks = [
            PromptBlock(start_offset=s, end_offset=e)
            for s, e in (A_SPAN, B_SPAN, C_SPAN)]
        ed._block_manager._last_text = TEXT
        confirm, reached = self._run(False)
        confirm.assert_not_called()
        self.assertTrue(reached)


if __name__ == "__main__":
    unittest.main()
