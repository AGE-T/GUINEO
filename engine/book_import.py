"""Book Import — split a long text into chapters, one Scene each.

Design: docs/design/BOOK_IMPORT_DESIGN.md (B1 + B3).

Pure functions, no Qt. ``parse_book`` turns a Markdown or plain-text book
into an ordered list of :class:`BookChapter`; ``build_scenes`` turns the
chapters the user kept into new :class:`engine.models.Scene` objects
(text, Narration Blocks, sort order). Nothing is generated and nothing is
saved here — the caller adds the Scenes to a Project and saves it once.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional

from engine.duration_estimation import estimate_speech_seconds

#: A short level-2 heading right before a level-1 heading is a part
#: heading ("Első rész: az alapok.") and opens the NEXT chapter.
PART_HEADING_MAX_BODY = 200
#: Chapters shorter than this are merged into the next one by default.
SHORT_CHAPTER_CHARS = 1000
PAUSE_MARKER = "{long_pause}"

_MD_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t#]*$")

_ORDINALS = (
    "első|második|harmadik|negyedik|ötödik|hatodik|hetedik|nyolcadik|"
    "kilencedik|tizedik|tizenegyedik|tizenkettedik|tizenharmadik|"
    "tizennegyedik|tizenötödik|tizenhatodik|tizenhetedik|tizennyolcadik|"
    "tizenkilencedik|huszadik|huszonegyedik|huszonkettedik|huszonharmadik|"
    "huszonnegyedik|huszonötödik|harmincadik")
#: Plain-text chapter lines (no Markdown).
_PLAIN_CHAPTER = re.compile(
    r"^\s*(?:"
    r"\d{1,3}\.\s*fejezet\b.*"
    r"|(?:" + _ORDINALS + r")\s+(?:fejezet|rész)\b.*"
    r"|[IVXLC]{1,7}\.?\s*(?:fejezet|rész)?\s*"
    r"|chapter\s+(?:\d{1,3}|[ivxlc]{1,7}|[a-z]+)\b.*"
    r"|part\s+(?:\d{1,3}|[ivxlc]{1,7}|[a-z]+)\b.*"
    r"|bevezetés\.?|előszó\.?|utószó\.?|epilógus\.?|prológus\.?"
    r"|függelék\.?|záró gondolatok\.?|introduction\.?|epilogue\.?"
    r")\s*$", re.IGNORECASE)
_GENERIC_CHAPTER = re.compile(
    r"^(?:\d{1,3}\.\s*fejezet|(?:" + _ORDINALS + r")\s+fejezet"
    r"|[IVXLC]{1,7}\.\s*fejezet|chapter\s+\S+)\.?$", re.IGNORECASE)


@dataclass
class BookSection:
    """One heading (level 0 = text before any heading) and its body."""
    level: int
    heading: str
    body: str


@dataclass
class BookChapter:
    """One future Scene."""
    title: str
    sections: List[BookSection] = field(default_factory=list)
    skip: bool = False

    def scene_text(self, pause_after_headings: bool = True) -> str:
        return chapter_text(self, pause_after_headings)

    @property
    def chars(self) -> int:
        return len(self.scene_text(False))

    @property
    def minutes(self) -> float:
        return estimate_speech_seconds(self.scene_text(False)) / 60.0


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------
def detect_format(text: str) -> str:
    """'markdown' when the text has Markdown headings, else 'plain'."""
    for line in text.split("\n"):
        if _MD_HEADING.match(line):
            return "markdown"
    return "plain"


def _sections_markdown(text: str) -> List[BookSection]:
    sections: List[BookSection] = []
    level, heading, body = 0, "", []
    for line in text.split("\n"):
        m = _MD_HEADING.match(line)
        if m and m.group(2).strip():
            sections.append(BookSection(level, heading,
                                        "\n".join(body).strip()))
            level, heading, body = len(m.group(1)), m.group(2).strip(), []
        else:
            body.append(line)
    sections.append(BookSection(level, heading, "\n".join(body).strip()))
    return sections


def _sections_plain(text: str) -> List[BookSection]:
    sections: List[BookSection] = []
    level, heading, body = 0, "", []
    lines = text.split("\n")
    for i, line in enumerate(lines):
        prev_blank = i == 0 or not lines[i - 1].strip()
        if (prev_blank and len(line.strip()) <= 80
                and _PLAIN_CHAPTER.match(line)):
            sections.append(BookSection(level, heading,
                                        "\n".join(body).strip()))
            level, heading, body = 1, line.strip(), []
        else:
            body.append(line)
    sections.append(BookSection(level, heading, "\n".join(body).strip()))
    return sections


def parse_book(text: str, fmt: str = "auto") -> List[BookChapter]:
    """Split a book into chapters (design §3).

    * A level-1 heading starts a chapter.
    * A level-2 heading directly before a level-1 heading whose body is
      empty or one short, non-bulleted line is a part heading: it opens
      the next chapter.
    * Text before the first chapter becomes its own chapter only when it
      is not empty.
    * A Markdown text with no level-1 heading uses its top heading level.
    """
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.lstrip("﻿")
    if fmt == "auto":
        fmt = detect_format(text)
    sections = (_sections_markdown(text) if fmt == "markdown"
                else _sections_plain(text))
    levels = [s.level for s in sections if s.level > 0]
    top = min(levels) if levels else 1

    chapters: List[BookChapter] = []
    pending: List[BookSection] = []
    for i, sec in enumerate(sections):
        if sec.level == 0:
            if sec.body:
                chapters.append(BookChapter(title="", sections=[sec]))
            continue
        if sec.level == top:
            chapters.append(BookChapter(title="", sections=pending + [sec]))
            pending = []
            continue
        nxt = next((s for s in sections[i + 1:] if s.level > 0), None)
        if (sec.level == top + 1 and nxt is not None and nxt.level == top
                and _is_part_heading_body(sec.body)):
            pending.append(sec)
            continue
        if pending:
            pending.append(sec)
            continue
        if chapters:
            chapters[-1].sections.append(sec)
        else:
            chapters.append(BookChapter(title="", sections=[sec]))
    if pending:
        if chapters:
            chapters[-1].sections.extend(pending)
        else:
            chapters.append(BookChapter(title="", sections=pending))
    for ch in chapters:
        ch.title = chapter_title(ch, top)
    return chapters


_BULLETS = ("•", "-", "*", "–", "—", "·")


def _is_part_heading_body(body: str) -> bool:
    """A part heading has no body or one short line (a subtitle such as
    "Miért hoznak nagy változást a kis dolgok?"). A bulleted or
    multi-paragraph body is a real section (e.g. a short chapter
    summary) and stays with its chapter."""
    body = body.strip()
    if not body:
        return True
    return (len(body) < PART_HEADING_MAX_BODY and "\n" not in body
            and not body.startswith(_BULLETS))


def book_title(text: str) -> str:
    """The book's title: the first Markdown level-1 heading, or ''."""
    for line in (text or "").lstrip("\ufeff").split("\n"):
        m = _MD_HEADING.match(line)
        if m and len(m.group(1)) == 1 and m.group(2).strip():
            return _clean_heading(m.group(2))
    return ""


def _clean_heading(h: str) -> str:
    return h.strip().rstrip(".").strip()


def chapter_title(ch: BookChapter, top: int = 1) -> str:
    """'Első fejezet – Az atomi szokások meglepő ereje' style title."""
    idx = next((i for i, s in enumerate(ch.sections) if s.level == top),
               None)
    if idx is None:
        first = next((s for s in ch.sections if s.level > 0), None)
        if first is not None:
            return _clean_heading(first.heading)
        words = " ".join(ch.sections[0].body.split()[:6]) if ch.sections else ""
        return words or "Untitled"
    main = _clean_heading(ch.sections[idx].heading)
    if (_GENERIC_CHAPTER.match(main + ".") or _GENERIC_CHAPTER.match(main)):
        nxt = ch.sections[idx + 1] if idx + 1 < len(ch.sections) else None
        if (nxt is not None and nxt.level == top + 1
                and not ch.sections[idx].body):
            return "{0} – {1}".format(main, _clean_heading(nxt.heading))
    return main


# ---------------------------------------------------------------------------
# Scene text
# ---------------------------------------------------------------------------
def _heading_line(heading: str) -> str:
    h = heading.strip()
    if h and h[-1] not in ".!?…:":
        h += "."
    return h


def chapter_text(ch: BookChapter, pause_after_headings: bool = True) -> str:
    """The Scene text: headings are read aloud (without '#').

    Consecutive headings with no body between them are joined into ONE
    paragraph so a chapter title never becomes a tiny one-word part.
    With ``pause_after_headings`` a ``{long_pause}`` follows each heading.
    """
    paras: List[str] = []
    heads: List[str] = []
    for sec in ch.sections:
        if sec.heading:
            h = _heading_line(sec.heading)
            heads.append(h + PAUSE_MARKER if pause_after_headings else h)
        if sec.body:
            if heads:
                paras.append(" ".join(heads))
                heads = []
            paras.append(re.sub(r"\n{3,}", "\n\n", sec.body))
    if heads:
        paras.append(" ".join(heads))
    return "\n\n".join(paras)


# ---------------------------------------------------------------------------
# Editing helpers used by the preview dialog
# ---------------------------------------------------------------------------
def merge_with_next(chapters: List[BookChapter], index: int) -> None:
    """Merge chapter ``index`` into the following one (keeps the next
    chapter's title unless the merged one is the only real title)."""
    if not 0 <= index < len(chapters) - 1:
        return
    a, b = chapters[index], chapters[index + 1]
    b.sections = a.sections + b.sections
    chapters.pop(index)


def split_chapter(chapters: List[BookChapter], index: int,
                  section_index: int) -> None:
    """Split a chapter so ``section_index`` starts a new chapter."""
    ch = chapters[index]
    if not 0 < section_index < len(ch.sections):
        return
    tail = BookChapter(title=_clean_heading(
        ch.sections[section_index].heading) or "Untitled",
        sections=ch.sections[section_index:])
    ch.sections = ch.sections[:section_index]
    chapters.insert(index + 1, tail)


def merge_short_chapters(chapters: List[BookChapter],
                         min_chars: int = SHORT_CHAPTER_CHARS) -> int:
    """Merge chapters shorter than ``min_chars`` into the next one.
    Returns the number of merges (design §3 rule 5 default)."""
    merged = 0
    i = 0
    while i < len(chapters) - 1:
        if chapters[i].chars < min_chars:
            merge_with_next(chapters, i)
            merged += 1
        else:
            i += 1
    return merged


def scene_names(chapters: List[BookChapter], start_number: int = 1
                ) -> List[str]:
    """'01 – Title' names for the chapters that are not skipped."""
    kept = [c for c in chapters if not c.skip]
    width = max(2, len(str(start_number + len(kept) - 1)))
    return ["{0:0{w}d} – {1}".format(start_number + i, c.title, w=width)
            for i, c in enumerate(kept)]


# ---------------------------------------------------------------------------
# Scene creation (B3)
# ---------------------------------------------------------------------------
def build_scenes(chapters: List[BookChapter], *, start_order: int = 0,
                 start_number: int = 1, pause_after_headings: bool = True,
                 voice_profile_id: Optional[str] = None,
                 existing_names: Optional[set] = None):
    """New Scene objects for the kept chapters (not added, not saved).

    Each Scene is in Narration Blocks mode with blocks detected by the
    same detector the editor uses, status ``draft``.
    """
    from engine.block_detector import HeuristicBlockDetector
    from engine.models import Scene

    detector = HeuristicBlockDetector()
    taken = set(existing_names or ())
    kept = [c for c in chapters if not c.skip]
    names = scene_names(chapters, start_number)
    scenes = []
    for i, (ch, name) in enumerate(zip(kept, names)):
        base, n = name, 2
        while name in taken:
            name = "{0} ({1})".format(base, n)
            n += 1
        taken.add(name)
        text = chapter_text(ch, pause_after_headings)
        blocks = detector.detect(text)
        scene = Scene(name=name, status="draft", text=text,
                      sort_order=start_order + i)
        scene.narration_blocks = [b.to_dict() for b in blocks]
        scene.editor_mode = "blocks"
        if voice_profile_id:
            scene.voice_profile_id = voice_profile_id
        scenes.append(scene)
    return scenes


def read_book_file(path: str) -> str:
    """Read a .md / .txt book (UTF-8, with a cp1250 fallback)."""
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "cp1250"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
