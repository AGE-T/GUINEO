"""Book Import B5 — more sources and text clean-up
(docs/design/BOOK_IMPORT_DESIGN.md §4, §7 B5). Pure logic, no Qt, no
extra dependencies (``zipfile`` + ``xml`` + ``html.parser``).

Every source becomes Markdown text that ``engine.book_import.parse_book``
splits as before:

* ``.md`` / ``.txt`` — as read (``read_book_file``);
* ``.docx`` — Word heading styles (Heading 1…6, Title; also localised
  styles through their ``outlineLvl`` / English base name) become ``#``
  headings; list paragraphs get a bullet; footnote marks are dropped;
* ``.epub`` — the spine documents in order; ``h1``–``h6`` become
  headings; footnote reference numbers inside links / ``sup`` are
  dropped. A converted EPUB often has no heading tags and splits
  chapters over several files: then chapter lines ("– 2. FEJEZET –",
  "Első rész", "Chapter 3") are recognised and the ALL-CAPS title lines
  after them become the chapter title.

Clean-up options (``CLEANUPS``, each shown with its count in the import
preview and switchable off): join hard-wrapped lines, undo end-of-line
hyphenation, drop page numbers and repeated running heads, normalise
quotes and dashes.
"""
from __future__ import annotations

import os
import posixpath
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

SOURCE_EXTENSIONS = (".md", ".markdown", ".txt", ".docx", ".epub")
SOURCE_FILTER = ("Books (*.md *.markdown *.txt *.docx *.epub);;"
                 "Markdown / text (*.md *.markdown *.txt);;"
                 "Word (*.docx);;EPUB (*.epub);;All Files (*)")

# A paragraph: (level, text) — level 0 = body, 1..6 = heading,
# -1 = list item.
Para = Tuple[int, str]


@dataclass
class BookSource:
    text: str                       # Markdown
    kind: str                       # "markdown" / "text" / "docx" / "epub"
    notes: List[str] = field(default_factory=list)
    title: str = ""                 # the file's own title (metadata)


def load_book(path: str) -> BookSource:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".docx":
        return docx_to_markdown(path)
    if ext == ".epub":
        return epub_to_markdown(path)
    from engine.book_import import read_book_file
    return BookSource(read_book_file(path),
                      "markdown" if ext in (".md", ".markdown") else "text")


# ---------------------------------------------------------------------------
# Paragraphs → Markdown, chapter-line recognition
# ---------------------------------------------------------------------------
_SPACES = re.compile(r"[ \t  ​]+")
_ORD_WORDS = ("első|második|harmadik|negyedik|ötödik|hatodik|hetedik|"
              "nyolcadik|kilencedik|tizedik|tizenegyedik|tizenkettedik|"
              "tizenharmadik|tizennegyedik|tizenötödik|tizenhatodik|"
              "tizenhetedik|tizennyolcadik|tizenkilencedik|huszadik")
_CHAPTER_LINE = re.compile(
    r"^[\s–—\-*]*(?:"
    r"(?:\d{1,3}|[IVXLC]{1,6})\.?\s*(?:fejezet|rész|könyv)"
    r"|(?:" + _ORD_WORDS + r")\s+(?:fejezet|rész|könyv)"
    r"|(?:fejezet|rész)\s+\d{1,3}"
    r"|(?:chapter|part|book)\s+(?:\d{1,3}|[ivxlc]{1,6}|[a-z]+)"
    r"|(?:előszó|bevezetés|bevezető|utószó|epilógus|prológus|"
    r"függelék|köszönetnyilvánítás|introduction|prologue|epilogue|"
    r"appendix|acknowledg(?:e)?ments)"
    r")[\s–—\-*.:]*$", re.IGNORECASE)


def _clean(text: str) -> str:
    text = text.replace("­", "")              # soft hyphen
    return _SPACES.sub(" ", text).strip()


def _is_caps_title(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return (0 < len(text) <= 90 and len(letters) >= 3
            and all(not c.islower() for c in letters))


def _sentence_case(text: str) -> str:
    """'2. FEJEZET' → '2. fejezet', 'AZ ALAPOK' → 'Az alapok'."""
    m = re.match(r"^((?:\d{1,3}|[IVXLC]{1,6})\.\s*)(.*)$", text)
    if m:
        return m.group(1) + m.group(2).lower()
    low = text.lower()
    for i, c in enumerate(low):
        if c.isalpha():
            return low[:i] + c.upper() + low[i + 1:]
    return low


_PART_LINE = re.compile(r"\b(rész|könyv|part|book)\b", re.IGNORECASE)


def chapter_lines(paras: Sequence[Para]) -> int:
    return sum(1 for lv, t in paras
               if lv == 0 and len(t) <= 60 and _CHAPTER_LINE.match(t))


def promote_chapter_lines(paras: Sequence[Para]) -> Tuple[List[Para], int]:
    """A chapter line ("– 2. FEJEZET –") becomes a level-1 heading and
    the ALL-CAPS title lines right after it a level-2 heading (sentence
    case). A part line ("ELSŐ RÉSZ" + title) becomes one level-2 heading
    that opens the next chapter. Headings already in the source go below
    them (level 3+). Returns (paragraphs, chapter lines found)."""
    out: List[Para] = []
    found = 0
    i = 0
    while i < len(paras):
        level, text = paras[i]
        if level == 0 and len(text) <= 60 and _CHAPTER_LINE.match(text):
            head = text.strip(" –—-*")
            head = _sentence_case(head) if _is_caps_title(head) else head
            found += 1
            i += 1
            title = []
            while (i < len(paras) and paras[i][0] == 0
                   and _is_caps_title(paras[i][1])
                   and not _CHAPTER_LINE.match(paras[i][1])):
                title.append(paras[i][1])
                i += 1
            title_text = _sentence_case(" ".join(title)) if title else ""
            if _PART_LINE.search(head):
                out.append((2, head + (" \u2013 " + title_text
                                       if title_text else "")))
            else:
                out.append((1, head))
                if title_text:
                    out.append((2, title_text))
            continue
        out.append((min(level + 2, 6) if level > 0 else level, text))
        i += 1
    return out, found


def paras_to_markdown(paras: Sequence[Para]) -> str:
    blocks: List[str] = []
    for level, text in paras:
        text = _clean(text)
        if not text:
            continue
        if level > 0:
            blocks.append("#" * min(level, 6) + " " + text)
        elif level < 0:
            blocks.append("• " + text)
        else:
            blocks.append(text)
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _meta_title(root) -> str:
    for el in root.iter():
        if el.tag.endswith("}title") and (el.text or "").strip():
            return _clean(el.text)
    return ""


def _finish(paras: List[Para], kind: str) -> BookSource:
    notes = []
    has_heads = any(lv > 0 for lv, _t in paras)
    if chapter_lines(paras) >= 2:
        paras, n = promote_chapter_lines(paras)
        notes.append("{0} chapter line{1} recognised (e.g. \u201c2. "
                     "fejezet\u201d){2}.".format(
                         n, "" if n == 1 else "s",
                         "; the source's own headings are kept as "
                         "sub-headings" if has_heads else ""))
    elif not has_heads:
        paras, n = promote_chapter_lines(paras)
        if n:
            notes.append("No heading styles: {0} chapter line{1} "
                         "recognised (e.g. “2. fejezet”)."
                         .format(n, "" if n == 1 else "s"))
        else:
            notes.append("No headings found: the book will be one scene "
                         "unless you split it in the preview.")
    return BookSource(paras_to_markdown(paras), kind, notes)


# ---------------------------------------------------------------------------
# .docx
# ---------------------------------------------------------------------------
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_styles(z: zipfile.ZipFile) -> Dict[str, int]:
    """styleId → heading level (0 = none)."""
    out: Dict[str, int] = {}
    try:
        root = ET.fromstring(z.read("word/styles.xml"))
    except (KeyError, ET.ParseError):
        return out
    raw: Dict[str, Tuple[int, Optional[str]]] = {}
    for st in root.iter(_W + "style"):
        sid = st.get(_W + "styleId") or ""
        name_el = st.find(_W + "name")
        name = (name_el.get(_W + "val") if name_el is not None else "") or ""
        level = 0
        m = re.match(r"^heading\s*(\d)$", name.strip(), re.IGNORECASE)
        if m:
            level = int(m.group(1))
        elif name.strip().lower() == "title":
            level = 1
        else:
            ol = st.find(_W + "pPr/" + _W + "outlineLvl")
            if ol is not None and (ol.get(_W + "val") or "").isdigit():
                v = int(ol.get(_W + "val"))
                level = v + 1 if v < 6 else 0
        based = st.find(_W + "basedOn")
        raw[sid] = (level, based.get(_W + "val") if based is not None
                    else None)
    for sid in raw:
        seen, cur, level = set(), sid, 0
        while cur and cur not in seen:
            seen.add(cur)
            lv, base = raw.get(cur, (0, None))
            if lv:
                level = lv
                break
            cur = base
        out[sid] = level
    return out


def docx_to_markdown(path: str) -> BookSource:
    with zipfile.ZipFile(path) as z:
        styles = _docx_styles(z)
        root = ET.fromstring(z.read("word/document.xml"))
        try:
            title = _meta_title(ET.fromstring(z.read("docProps/core.xml")))
        except (KeyError, ET.ParseError):
            title = ""
    paras: List[Para] = []
    body = root.find(_W + "body")
    for p in (body.iter(_W + "p") if body is not None else []):
        ppr = p.find(_W + "pPr")
        level = 0
        if ppr is not None:
            ps = ppr.find(_W + "pStyle")
            if ps is not None:
                level = styles.get(ps.get(_W + "val") or "", 0)
            ol = ppr.find(_W + "outlineLvl")
            if not level and ol is not None and (
                    ol.get(_W + "val") or "").isdigit():
                v = int(ol.get(_W + "val"))
                level = v + 1 if v < 6 else 0
            if not level and ppr.find(_W + "numPr") is not None:
                level = -1
        parts: List[str] = []
        for el in p.iter():
            tag = el.tag
            if tag == _W + "t" and el.text:
                parts.append(el.text)
            elif tag == _W + "tab":
                parts.append(" ")
            elif tag in (_W + "br", _W + "cr"):
                parts.append("\n")
            elif tag == _W + "noBreakHyphen":
                parts.append("-")
        text = "".join(parts)
        if level == 0 and "\n" in text:
            for line in text.split("\n"):
                paras.append((0, line))
        else:
            paras.append((level, text.replace("\n", " ")))
    src = _finish(paras, "docx")
    src.title = title
    return src


# ---------------------------------------------------------------------------
# .epub
# ---------------------------------------------------------------------------
class _XhtmlParas(HTMLParser):
    _BLOCK = {"p", "div", "li", "blockquote", "h1", "h2", "h3", "h4", "h5",
              "h6", "tr", "dd", "dt", "pre", "section", "article", "td"}
    _SKIP = {"script", "style", "head", "title", "nav"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.paras: List[Para] = []
        self._buf: List[str] = []
        self._level = 0
        self._skip = 0
        self._link_note = 0          # inside <a href="#…"> or <sup>

    def _flush(self) -> None:
        text = "".join(self._buf)
        self._buf = []
        for line in text.split("\n"):
            if line.strip():
                self.paras.append((self._level, line))
        self._level = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self._SKIP:
            self._skip += 1
            return
        if tag in self._BLOCK:
            self._flush()
            if re.fullmatch(r"h[1-6]", tag):
                self._level = int(tag[1])
            elif tag == "li":
                self._level = -1
        elif tag == "br":
            self._buf.append("\n")
        elif tag == "sup" or (tag == "a" and "#" in (a.get("href") or "")
                              and not (a.get("href") or "").startswith(
                                  "http")):
            self._link_note += 1

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if tag in self._BLOCK:
            self._flush()
        elif tag in ("sup", "a") and self._link_note:
            self._link_note -= 1

    def handle_data(self, data):
        if self._skip:
            return
        # Footnote reference numbers ("részt.52") are not read.
        if self._link_note and re.fullmatch(r"\s*[\d,\s*†]+\s*", data):
            return
        self._buf.append(data.replace("\n", " "))

    def close(self):
        super().close()
        self._flush()


def _epub_spine(z: zipfile.ZipFile) -> Tuple[List[str], str]:
    container = ET.fromstring(z.read("META-INF/container.xml"))
    rootfile = next((el.get("full-path") for el in container.iter()
                     if el.tag.endswith("rootfile")), None)
    if not rootfile:
        raise ValueError("EPUB: no package file")
    opf = ET.fromstring(z.read(rootfile))
    title = _meta_title(opf)
    base = posixpath.dirname(rootfile)
    items: Dict[str, Tuple[str, str, str]] = {}
    for el in opf.iter():
        if el.tag.endswith("}item") or el.tag == "item":
            items[el.get("id") or ""] = (el.get("href") or "",
                                         el.get("media-type") or "",
                                         el.get("properties") or "")
    out = []
    for el in opf.iter():
        if el.tag.endswith("}itemref") or el.tag == "itemref":
            href, mtype, props = items.get(el.get("idref") or "",
                                           ("", "", ""))
            if not href or "nav" in props.split():
                continue
            if "html" not in mtype and not href.lower().endswith(
                    (".html", ".xhtml", ".htm")):
                continue
            out.append(posixpath.normpath(posixpath.join(base, href)))
    return out, title


def epub_to_markdown(path: str) -> BookSource:
    paras: List[Para] = []
    with zipfile.ZipFile(path) as z:
        spine, title = _epub_spine(z)
        for name in spine:
            try:
                raw = z.read(name)
            except KeyError:
                continue
            p = _XhtmlParas()
            p.feed(raw.decode("utf-8", errors="replace"))
            p.close()
            paras.extend(p.paras)
    # The top heading level used becomes level 1.
    levels = [lv for lv, _t in paras if lv > 0]
    if levels and min(levels) > 1:
        shift = min(levels) - 1
        paras = [(lv - shift if lv > 0 else lv, t) for lv, t in paras]
    src = _finish(paras, "epub")
    src.title = title
    return src


# ---------------------------------------------------------------------------
# Clean-up (§4)
# ---------------------------------------------------------------------------
# A running head repeats on (nearly) every page; fewer repeats are
# usually real content (table rows, refrains).
RUNNING_HEAD_MIN = 8
_HEADING_OR_LIST = re.compile(r"^\s*(#{1,6}\s|[•\-*–]\s|\d+[.)]\s)")
_END = re.compile(r"[.!?…:;\"”’)]$")


def _paragraphs(text: str) -> List[str]:
    return re.split(r"\n\s*\n", text)


def cleanup_hyphenation(text: str) -> Tuple[str, int]:
    """'fejle-\\nsztés' / 'fejle- sztés' → 'fejlesztés' (not 'kis- és')."""
    pat = re.compile(r"(\w{2,})-[ \t]*\n?[ \t]*(?!(?:és|vagy|illetve|"
                     r"ill\.|meg|or|and)\b)([a-záéíóöőúüű]\w*)")
    hits = 0

    def fix(m):
        nonlocal hits
        if "\n" not in m.group(0) and " " not in m.group(0):
            return m.group(0)            # a real hyphenated word
        hits += 1
        return m.group(1) + m.group(2)
    return pat.sub(fix, text), hits


def cleanup_wrapped_lines(text: str) -> Tuple[str, int]:
    """Join the lines of a hard-wrapped paragraph (headings and list
    items stay on their own lines)."""
    hits = 0
    out = []
    for para in _paragraphs(text):
        lines = para.split("\n")
        if len(lines) < 2:
            out.append(para)
            continue
        joined = [lines[0]]
        for line in lines[1:]:
            prev = joined[-1]
            if (line.strip() and prev.strip()
                    and not _HEADING_OR_LIST.match(line)
                    and not _HEADING_OR_LIST.match(prev)
                    and (not _END.search(prev.strip())
                         or len(prev) >= 55)):
                joined[-1] = prev.rstrip() + " " + line.strip()
                hits += 1
            else:
                joined.append(line)
        out.append("\n".join(joined))
    return "\n\n".join(out), hits


def cleanup_page_numbers(text: str) -> Tuple[str, int]:
    """Drop lines that are only a page number, and short lines repeated
    3+ times (running heads)."""
    lines = text.split("\n")
    counts = Counter(l.strip() for l in lines
                     if 0 < len(l.strip()) <= 60
                     and not l.lstrip().startswith("#"))
    running = {k for k, n in counts.items()
               if n >= RUNNING_HEAD_MIN and k[:1].isupper()
               and not _CHAPTER_LINE.match(k)
               and not k.startswith(("•", "-", "*", "{"))}
    page = re.compile(r"^\s*[-–—]?\s*(\d{1,4}|[ivxlc]{1,6})\s*[-–—]?\s*"
                      r"(\.?\s*oldal)?\s*$", re.IGNORECASE)
    keep, hits = [], 0
    for line in lines:
        s = line.strip()
        if s and (page.match(s) or s in running):
            hits += 1
            continue
        keep.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(keep)), hits


def cleanup_quotes_dashes(text: str) -> Tuple[str, int]:
    """Straight quotes → „…”, ' - ' / '--' → ' – '."""
    hits = 0

    def q(m):
        nonlocal hits
        hits += 1
        return "„" + m.group(1) + "”"
    out = re.sub(r'"([^"\n]{1,400})"', q, text)
    out, n = re.subn(r"(?<=\s)(?:--|-)(?=\s)", "–", out)
    hits += n
    out, n = re.subn(r"(?<=\w)--(?=\w)", "–", out)
    return out, hits + n


@dataclass(frozen=True)
class Cleanup:
    key: str
    label: str
    note: str
    fn: Callable[[str], Tuple[str, int]]


CLEANUPS: Tuple[Cleanup, ...] = (
    Cleanup("page_numbers", "Drop page numbers and running heads",
            "Lines that are only a page number, and short lines repeated "
            "on every page.", cleanup_page_numbers),
    Cleanup("hyphenation", "Undo end-of-line hyphenation",
            "fejle-↵sztés → fejlesztés.", cleanup_hyphenation),
    Cleanup("wrapped_lines", "Join hard-wrapped lines",
            "Lines broken in the middle of a sentence become one "
            "paragraph.", cleanup_wrapped_lines),
    Cleanup("quotes_dashes", "Normalise quotes and dashes",
            "\"…\" → „…”, ' - ' → ' – '.",
            cleanup_quotes_dashes),
)
CLEANUP_KEYS = tuple(c.key for c in CLEANUPS)


def apply_cleanups(text: str, keys: Sequence[str]
                   ) -> Tuple[str, Dict[str, int]]:
    """Apply the chosen clean-ups (in the fixed order). Returns the text
    and {key: changes}."""
    counts: Dict[str, int] = {}
    for c in CLEANUPS:
        if c.key in keys:
            text, counts[c.key] = c.fn(text)
    return text, counts


def cleanup_counts(text: str) -> Dict[str, int]:
    """What each clean-up would change on its own (for the preview)."""
    return {c.key: c.fn(text)[1] for c in CLEANUPS}


def looks_hard_wrapped(text: str) -> bool:
    """Most body lines run on into the next line of the same paragraph
    and are long (a fixed line width) — not intentional line breaks
    such as lists or verses."""
    body = [l for l in text.split("\n")
            if l.strip() and not _HEADING_OR_LIST.match(l)]
    if len(body) < 10:
        return False
    _t, joins = cleanup_wrapped_lines(text)
    lengths = sorted(len(l) for l in body)
    return joins >= 0.4 * len(body) and lengths[len(lengths) // 2] >= 45


def default_cleanups(text: str, kind: str) -> List[str]:
    """On by default when they find something (joining lines only when
    the text looks hard-wrapped); quotes / dashes only for sources that
    are not prepared Markdown."""
    counts = cleanup_counts(text)
    keys = [k for k in ("page_numbers", "hyphenation") if counts.get(k)]
    if counts.get("wrapped_lines") and looks_hard_wrapped(text):
        keys.append("wrapped_lines")
    if kind != "markdown" and counts.get("quotes_dashes"):
        keys.append("quotes_dashes")
    return keys
