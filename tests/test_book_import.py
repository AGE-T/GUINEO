"""Book Import (docs/design/BOOK_IMPORT_DESIGN.md) — parser, Scene
creation, preview dialog and the main-window import path.

The Markdown fixture copies the heading pattern of the real audiobook
text the design was checked on (front matter with ### definitions,
part headings right before a chapter, chapter title as H2, a long H2
section at the end of a chapter, appendix).
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.book_import import (  # noqa: E402
    PAUSE_MARKER, build_scenes, chapter_text, detect_format,
    merge_short_chapters, merge_with_next, parse_book, read_book_file,
    scene_names, split_chapter,
)

P = ("Ez egy hosszabb bekezdés a teszthez, amely több mondatból áll. "
     "A második mondat is elég hosszú ahhoz, hogy számítson. ")
BODY = (P * 12).strip()          # ~1400 chars: above the merge threshold

BOOK_MD = """# Atomi szokások.

### Atomi.

Első jelentése: végtelenül kis mennyiség.

### Szokás.

Jelentése: rendszeresen elvégzett rutin.

# Bevezetés.

## Az én történetem.

{b}

## Első rész: az alapok.

Miért hoznak nagy változást a kis dolgok?

# Első fejezet.
## Az atomi szokások meglepő ereje.

{b}

## A fejezet összefoglalása.

{b}

## A négy törvény gyakorlati összefoglalása.

{b}

## Az első törvény: tedd nyilvánvalóvá!

# Második fejezet.
## A férfi, aki nem festett jól.

{b}

# Függelék.

## A négy törvény kis tanulságai.

{b}
""".format(b=BODY)


class TestParser(unittest.TestCase):

    def setUp(self):
        self.ch = parse_book(BOOK_MD)

    def test_one_chapter_per_h1(self):
        self.assertEqual([c.title for c in self.ch], [
            "Atomi szokások", "Bevezetés",
            "Első fejezet – Az atomi szokások meglepő ereje",
            "Második fejezet – A férfi, aki nem festett jól",
            "Függelék"])

    def test_part_heading_opens_next_chapter(self):
        first = chapter_text(self.ch[2], False)
        self.assertTrue(first.startswith("Első rész: az alapok."))
        self.assertNotIn("Első rész", chapter_text(self.ch[1], False))
        second = chapter_text(self.ch[3], False)
        self.assertTrue(second.startswith(
            "Az első törvény: tedd nyilvánvalóvá!"))

    def test_long_h2_before_part_heading_stays(self):
        self.assertIn("A négy törvény gyakorlati összefoglalása.",
                      chapter_text(self.ch[2], False))

    def test_headings_read_without_hash_and_joined(self):
        t = chapter_text(self.ch[3], True)
        self.assertNotIn("#", t)
        first_para = t.split("\n\n")[0]
        self.assertIn("Második fejezet." + PAUSE_MARKER, first_para)
        self.assertIn("A férfi, aki nem festett jól." + PAUSE_MARKER,
                      first_para)

    def test_no_pause_option(self):
        self.assertNotIn(PAUSE_MARKER, chapter_text(self.ch[3], False))

    def test_no_text_lost(self):
        words = sum(len(chapter_text(c, False).split()) for c in self.ch)
        src = BOOK_MD.replace("#", " ").split()
        self.assertEqual(words, len(src))

    def test_empty_preamble_gives_no_chapter(self):
        self.assertNotEqual(self.ch[0].title, "")
        self.assertEqual(len(parse_book("\n\n" + BOOK_MD)), len(self.ch))

    def test_merge_short_front_matter(self):
        merged = merge_short_chapters(self.ch)
        self.assertEqual(merged, 1)
        self.assertEqual(self.ch[0].title, "Bevezetés")
        self.assertTrue(chapter_text(self.ch[0], False)
                        .startswith("Atomi szokások."))

    def test_merge_and_split_round_trip(self):
        n = len(self.ch)
        merge_with_next(self.ch, 3)
        self.assertEqual(len(self.ch), n - 1)
        idx = next(i for i, s in enumerate(self.ch[3].sections)
                   if s.heading == "Függelék.")
        split_chapter(self.ch, 3, idx)
        self.assertEqual(len(self.ch), n)
        self.assertEqual(self.ch[4].title, "Függelék")

    def test_scene_names_skip_and_number(self):
        self.ch[0].skip = True
        names = scene_names(self.ch)
        self.assertEqual(len(names), 4)
        self.assertTrue(names[0].startswith("01 – Bevezetés"))


class TestPlainText(unittest.TestCase):

    def test_plain_chapter_lines(self):
        text = ("Előszó\n\n{b}\n\n1. fejezet\n\n{b}\n\nMásodik fejezet\n\n"
                "{b}\n\nXII.\n\n{b}\n").format(b=BODY)
        self.assertEqual(detect_format(text), "plain")
        ch = parse_book(text)
        self.assertEqual([c.title for c in ch],
                         ["Előszó", "1. fejezet", "Második fejezet", "XII"])

    def test_inline_mention_is_not_a_chapter(self):
        text = "Bevezetés\n\n{b} Az 1. fejezet szerint ez így van.\n".format(
            b=BODY)
        self.assertEqual(len(parse_book(text)), 1)

    def test_read_cp1250_fallback(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "b.txt")
            with open(p, "wb") as fh:
                fh.write("Első fejezet\n\nŐsz és ű.".encode("cp1250"))
            self.assertIn("Ősz és ű.", read_book_file(p))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestBuildScenes(unittest.TestCase):

    def test_scenes_in_blocks_mode_with_valid_blocks(self):
        ch = parse_book(BOOK_MD)
        merge_short_chapters(ch)
        scenes = build_scenes(ch, start_order=5, voice_profile_id="v1")
        self.assertEqual(len(scenes), 4)
        for i, s in enumerate(scenes):
            self.assertEqual(s.sort_order, 5 + i)
            self.assertEqual(s.editor_mode, "blocks")
            self.assertEqual(s.status, "draft")
            self.assertEqual(s.voice_profile_id, "v1")
            self.assertTrue(s.narration_blocks)
            prev = 0
            for b in s.narration_blocks:
                self.assertGreaterEqual(b["start_offset"], prev)
                self.assertLessEqual(b["end_offset"], len(s.text))
                prev = b["end_offset"]
        from engine.narration_block_manager import validate_block_ranges
        from engine.narration_blocks import PromptBlock
        for s in scenes:
            blocks = [PromptBlock.from_dict(b) for b in s.narration_blocks]
            self.assertFalse(validate_block_ranges(blocks, s.text))

    def test_existing_names_get_suffix(self):
        ch = parse_book(BOOK_MD)
        names = {"01 – Atomi szokások"}
        scenes = build_scenes(ch, existing_names=names)
        self.assertEqual(scenes[0].name, "01 – Atomi szokások (2)")


class _QtCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)


class TestPreviewDialog(_QtCase):

    def test_rows_totals_and_actions(self):
        from PySide6.QtCore import Qt
        from ui.panels.book_import_dialog import BookImportDialog, COL_INCLUDE
        dlg = BookImportDialog(BOOK_MD, "C:/books/Atomi.md",
                               has_current_project=True,
                               current_project_name="P")
        self.assertEqual(dlg._table.rowCount(), 4)     # front matter merged
        self.assertEqual(dlg.new_project_name(), "Atomi szokások")
        self.assertIn("4 Scenes", dlg._totals.text())
        dlg._table.item(0, COL_INCLUDE).setCheckState(Qt.CheckState.Unchecked)
        self.assertEqual(len(dlg.kept_chapters()), 3)
        self.assertIn("3 Scenes", dlg._totals.text())
        dlg._table.selectRow(1)
        dlg._on_merge()
        self.assertEqual(dlg._table.rowCount(), 3)
        dlg._merge_cb.setChecked(False)                # re-parse
        self.assertEqual(dlg._table.rowCount(), 5)
        dlg._current_project_rb.setChecked(True)
        self.assertIsNone(dlg.new_project_name())
        dlg.close()


class TestMainWindowImport(_QtCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ss_book_")
        from engine.engine import Engine
        from ui.main_window import MainWindow
        self.engine = Engine(app_root=self.tmp)
        self.win = MainWindow(self.engine)
        self.saved = []
        saved = self.saved
        self.win._project_manager = type(
            "PM", (), {"save_project": lambda _s, p: saved.append(p),
                       "list_projects": lambda _s: []})()

    def tearDown(self):
        self.win._is_dirty = lambda *a, **k: False
        self.win.hide()
        self.win.deleteLater()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_new_project_created_and_opened(self):
        ch = parse_book(BOOK_MD)
        merge_short_chapters(ch)
        scenes = self.win.import_book_chapters(ch, "Atomi szokások")
        proj = self.win._active_project
        self.assertEqual(proj.name, "Atomi szokások")
        self.assertEqual([s.id for s in proj.scenes], [s.id for s in scenes])
        self.assertIs(self.win._active_scene, proj.scenes[0])
        self.assertTrue(self.win._editor.get_text().startswith(
            "Atomi szokások."))
        self.assertTrue(self.saved and self.saved[-1] is proj)

    def test_append_to_current_project(self):
        from engine.models import Project, Scene
        proj = Project(name="Mine")
        first = Scene(name="01 Untitled", sort_order=0)
        proj.add_scene(first)
        self.win._load_native_project(proj)
        before = self.win._active_scene
        ch = parse_book(BOOK_MD)
        scenes = self.win.import_book_chapters(ch, None)
        self.assertIs(self.win._active_project, proj)
        self.assertIs(self.win._active_scene, before)
        self.assertEqual(len(proj.scenes), 1 + len(scenes))
        self.assertEqual(scenes[0].sort_order, 1)
        self.assertTrue(scenes[0].name.startswith("02 – "))


if __name__ == "__main__":
    unittest.main()


class TestShortSummaryStays(unittest.TestCase):
    """Found on the real book: a short bulleted chapter summary right
    before the next chapter must stay with its own chapter."""

    def test_bulleted_summary_not_a_part_heading(self):
        text = ("# Ötödik fejezet.\n## Cím.\n\n{b}\n\n"
                "## A fejezet összefoglalása.\n\n• Rövid összegzés.\n\n"
                "# Hatodik fejezet.\n## Másik.\n\n{b}\n").format(b=BODY)
        ch = parse_book(text)
        self.assertIn("A fejezet összefoglalása.",
                      chapter_text(ch[0], False))
        self.assertTrue(chapter_text(ch[1], False)
                        .startswith("Hatodik fejezet."))
