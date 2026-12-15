"""Book Import B5 — .docx / .epub sources and clean-up
(docs/design/BOOK_IMPORT_DESIGN.md §4)."""
import os
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from engine import book_sources as S
from engine.book_import import parse_book

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

STYLES = """<?xml version="1.0" encoding="UTF-8"?>
<w:styles {W}>
 <w:style w:type="paragraph" w:styleId="Cmsor1"><w:name w:val="heading 1"/></w:style>
 <w:style w:type="paragraph" w:styleId="Cmsor2"><w:name w:val="heading 2"/></w:style>
 <w:style w:type="paragraph" w:styleId="Sajat"><w:name w:val="Sajat cim"/>
   <w:basedOn w:val="Cmsor1"/></w:style>
 <w:style w:type="paragraph" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
</w:styles>""".replace("{W}", W)


def _p(text, style=None, num=False):
    ppr = ""
    if style or num:
        ppr = "<w:pPr>{0}{1}</w:pPr>".format(
            '<w:pStyle w:val="{0}"/>'.format(style) if style else "",
            "<w:numPr><w:ilvl w:val=\"0\"/></w:numPr>" if num else "")
    runs = "".join("<w:r><w:t xml:space=\"preserve\">{0}</w:t></w:r>"
                   .format(t) for t in text.split("|"))
    return "<w:p>{0}{1}</w:p>".format(ppr, runs)


def _docx(path, paras):
    body = "".join(paras)
    doc = ('<?xml version="1.0" encoding="UTF-8"?><w:document {0}>'
           "<w:body>{1}</w:body></w:document>").format(W, body)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", doc)
        z.writestr("word/styles.xml", STYLES)


def test_docx_heading_styles_lists_and_runs(tmp_path):
    path = str(tmp_path / "b.docx")
    _docx(path, [
        _p("A könyv címe", "Cmsor1"),
        _p("Előszó |szövege, két runból."),
        _p("Első fejezet", "Sajat"),            # basedOn heading 1
        _p("Alcím", "Cmsor2"),
        _p("Pont egy", num=True),
        _p("Szöveg.<w:footnoteReference w:id=\"1\"/>"),
    ])
    src = S.load_book(path)
    assert src.kind == "docx" and src.notes == []
    assert src.text.split("\n\n") == [
        "# A könyv címe", "Előszó szövege, két runból.", "# Első fejezet",
        "## Alcím", "\u2022 Pont egy", "Szöveg.\n"][:5] + ["Szöveg.\n"]
    # A generic chapter heading takes its sub-heading as the title.
    assert [c.title for c in parse_book(src.text)] == [
        "A könyv címe", "Első fejezet – Alcím"]


def test_docx_without_styles_uses_chapter_lines(tmp_path):
    path = str(tmp_path / "plain.docx")
    _docx(path, [_p("– 1. FEJEZET –"), _p("AZ ELSŐ CÍM"), _p("Szöveg egy."),
                 _p("Még egy bekezdés."),
                 _p("2. fejezet"), _p("Szöveg kettő.")])
    src = S.load_book(path)
    assert "chapter line" in src.notes[0]
    assert [c.title for c in parse_book(src.text)] == [
        "1. fejezet – Az első cím", "2. fejezet"]


def _epub(path, docs, nav=False):
    opf_items = "".join(
        '<item id="d{0}" href="t/{0}.xhtml" media-type="application/'
        'xhtml+xml"/>'.format(i) for i in range(len(docs)))
    if nav:
        opf_items += ('<item id="nav" href="t/nav.xhtml" media-type='
                      '"application/xhtml+xml" properties="nav"/>')
    spine = ("<itemref idref=\"nav\"/>" if nav else "") + "".join(
        '<itemref idref="d{0}"/>'.format(i) for i in range(len(docs)))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container xmlns="urn:oasis:names:'
                   'tc:opendocument:xmlns:container"><rootfiles><rootfile '
                   'full-path="OEBPS/c.opf"/></rootfiles></container>')
        z.writestr("OEBPS/c.opf",
                   '<?xml version="1.0"?><package xmlns="http://www.idpf.org'
                   '/2007/opf"><metadata xmlns:dc="http://purl.org/dc/'
                   'elements/1.1/"><dc:title>Próba könyv</dc:title>'
                   '</metadata><manifest>{0}</manifest><spine>{1}</spine>'
                   '</package>'.format(opf_items, spine))
        if nav:
            z.writestr("OEBPS/t/nav.xhtml", "<html><body><nav>TOC</nav>"
                       "<p>Tartalom</p></body></html>")
        for i, d in enumerate(docs):
            z.writestr("OEBPS/t/{0}.xhtml".format(i),
                       "<html><head><title>x</title><style>p{}</style>"
                       "</head><body>" + d + "</body></html>")


def test_epub_headings_spine_footnotes_and_nav(tmp_path):
    path = str(tmp_path / "b.epub")
    _epub(path, [
        "<h2>Első fejezet</h2><p>Szöveg <a href='n.xhtml#1'>itt.<sup>12"
        "</sup></a> tovább&nbsp;megy.</p><p>Sor<br/>törés</p>",
        "<h2>Második fejezet</h2><h3>Rész</h3><ul><li>pont</li></ul>",
    ], nav=True)
    src = S.load_book(path)
    assert src.title == "Próba könyv"
    assert "Tartalom" not in src.text and "TOC" not in src.text
    assert src.text.split("\n\n") == [
        "# Első fejezet", "Szöveg itt. tovább megy.", "Sor", "törés",
        "# Második fejezet", "## Rész", "\u2022 pont\n"]


def test_epub_converted_book_promotes_chapter_lines(tmp_path):
    path = str(tmp_path / "c.epub")
    _epub(path, [
        "<p>Cím</p><p>– BEVEZETÉS –</p><p>Bevezető szöveg.</p>",
        "<p>ELSŐ RÉSZ</p><p>AZ ALAPOK</p><p>– 1. FEJEZET –</p>"
        "<p>AZ ATOMI SZOKÁSOK</p><p>Szöveg.</p>",
        "<p>Folytatás a következő fájlban.</p>"
        "<h1>A FEJEZET ÖSSZEFOGLALÁSA</h1><p>Össze.</p>",
        "<p>– 2. FEJEZET –</p><p>Második.</p>",
    ])
    src = S.load_book(path)
    titles = [c.title for c in parse_book(src.text)]
    assert titles == ["Cím", "Bevezetés", "1. fejezet – Az atomi szokások",
                      "2. fejezet"]
    first = parse_book(src.text)[2]
    assert any("Első rész – Az alapok" in s.heading for s in first.sections)
    assert "Folytatás" in "\n".join(s.body for s in first.sections)


# ---------------------------------------------------------------- clean-up
def test_hyphenation():
    t, n = S.cleanup_hyphenation("a fejle-\nsztés és a kis- és nagy, "
                                 "jó-\nkedv, e-mail")
    assert t == "a fejlesztés és a kis- és nagy, jókedv, e-mail" and n == 2


def test_wrapped_lines_keep_headings_and_lists():
    text = ("# Cím\n\nEz egy hosszú sor, amely a mondat közepén\n"
            "törik meg, és itt folytatódik.\n\n• pont egy\n• pont kettő")
    t, n = S.cleanup_wrapped_lines(text)
    assert n == 1
    assert ("Ez egy hosszú sor, amely a mondat közepén törik meg, és itt "
            "folytatódik.") in t
    assert "• pont egy\n• pont kettő" in t and t.startswith("# Cím")


def test_page_numbers_and_running_heads():
    lines = []
    for i in range(10):
        lines += ["James Clear", "Szöveg {0}.".format(i), str(i + 1),
                  "fordítottja"]
    t, n = S.cleanup_page_numbers("\n".join(lines))
    assert "James Clear" not in t and "\n5\n" not in t
    assert t.count("fordítottja") == 10           # lowercase: content
    assert n == 20


def test_quotes_dashes():
    t, n = S.cleanup_quotes_dashes('Azt mondta: "jó" - és -- vége, '
                                   'e-mail, A--B')
    assert t == "Azt mondta: \u201ejó\u201d \u2013 és \u2013 vége, " \
                "e-mail, A\u2013B"
    assert n == 4


def test_defaults_and_apply_order():
    raw = "Szöveg fejle-\nsztés vége.\n12\n"
    assert S.default_cleanups(raw, "markdown") == ["page_numbers",
                                                   "hyphenation"]
    t, counts = S.apply_cleanups(raw, ["page_numbers", "hyphenation"])
    assert "fejlesztés" in t and "12" not in t
    assert counts == {"page_numbers": 1, "hyphenation": 1}
    assert S.default_cleanups('"a" - b', "markdown") == []
    assert S.default_cleanups('"a" - b', "epub") == ["quotes_dashes"]


def test_manifest_keeps_cleanups():
    from engine import book_manifest as M
    m = M.make_manifest("b.epub", "# A\n\nx", parse_book("# A\n\nx"),
                        ["s1"], ["A"], True, ["hyphenation"])
    assert M.from_yaml(M.to_yaml(m))["cleanups"] == ["hyphenation"]


REAL_EPUB = r"F:\KONYVEK\Atomi szokasok\James Clear - Atomi szokások.epub"


@pytest.mark.skipif(not os.path.isfile(REAL_EPUB), reason="local book")
def test_real_epub_chapters():
    from engine.book_import import merge_short_chapters
    src = S.load_book(REAL_EPUB)
    chs = parse_book(src.text)
    merge_short_chapters(chs)
    titles = [c.title for c in chs]
    starts = tuple("{0}. fejezet".format(i) for i in range(1, 21))
    assert sum(t.startswith(starts) for t in titles) == 20
    assert "Bevezetés" in titles


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_import_dialog_cleanup_toggle(qapp):
    from ui.panels.book_import_dialog import BookImportDialog
    raw = "# A\n\nSzöveg fejle-\nsztés.\n\n# B\n\nMásik."
    dlg = BookImportDialog(raw, "b.txt", kind="text",
                           notes=["No heading styles."])
    assert dlg.cleanups() == ["hyphenation"]
    assert "fejlesztés" in dlg.cleaned_text()
    dlg._cleanup_cbs["hyphenation"].setChecked(False)
    assert dlg.cleanups() == [] and "fejle-" in dlg.cleaned_text()
    # Short chapters are merged by default (existing option).
    assert len(dlg.chapters) == 1 and "fejle-" in dlg.chapters[0].sections[
        0].body


def test_hard_wrap_detection():
    wrapped = "\n".join("Ez egy hosszú, keményen tördelt sor, amely itt "
                        "megtörik" for _ in range(12)) + "."
    assert S.looks_hard_wrapped(wrapped)
    verses = "\n".join("Rövid sor" for _ in range(12))
    assert not S.looks_hard_wrapped(verses)
    assert "wrapped_lines" in S.default_cleanups(wrapped, "text")
