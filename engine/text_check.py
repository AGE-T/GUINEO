"""Text check before generation (PRONUNCIATION_AND_TEXT_CHECK_DESIGN.md
§2). Pure logic, no Qt.

Finds the places the model is likely to misread — digits, unknown
abbreviations, Roman numerals, symbols, all-caps words, URLs, very long
sentences, unknown ``{markers}``, odd characters — and offers fixes:

* ``replace`` — a suggested reading to put in the text (the editor does
  it as a normal, undoable edit; the app never edits by itself);
* ``dictionary`` — add the word to the pronunciation dictionary with a
  suggested reading (the text stays);
* ``pack`` — switch on a built-in pack that covers it;
* ``ignore`` — ignore this word in the project.

Words the dictionary already covers are not findings; ``dictionary_marks``
lists them for the editor (dotted underline, tooltip "read as …").
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from engine.pronunciation import (
    PACKS, Dictionary, number_words, ordinal_words, roman_value,
    spell_letters,
)

LEVEL_ESSENTIAL = "essential"
LEVEL_THOROUGH = "thorough"
LEVELS = {LEVEL_ESSENTIAL: {"label": "Essential",
                            "note": "Numbers, abbreviations, Roman "
                                    "numerals, symbols, unknown markers "
                                    "and very long sentences."},
          LEVEL_THOROUGH: {"label": "Thorough",
                           "note": "Everything above, plus all-caps "
                                   "words, links and unusual characters."}}

K_NUMBER = "number"
K_ABBREV = "abbreviation"
K_ROMAN = "roman"
K_SYMBOL = "symbol"
K_CAPS = "caps"
K_URL = "url"
K_LONG = "long_sentence"
K_TOKEN = "unknown_marker"
K_CHAR = "odd_character"
ESSENTIAL = (K_NUMBER, K_ABBREV, K_ROMAN, K_SYMBOL, K_LONG, K_TOKEN)
THOROUGH = ESSENTIAL + (K_CAPS, K_URL, K_CHAR)
KIND_LABELS = {K_NUMBER: "Number in digits", K_ABBREV: "Abbreviation",
               K_ROMAN: "Roman numeral", K_SYMBOL: "Symbol",
               K_CAPS: "All-caps word", K_URL: "Link or e-mail",
               K_LONG: "Very long sentence", K_TOKEN: "Unknown marker",
               K_CHAR: "Unusual character"}
LONG_SENTENCE = 400

FIX_REPLACE = "replace"
FIX_DICTIONARY = "dictionary"
FIX_PACK = "pack"
FIX_IGNORE = "ignore"

_PROTECTED = re.compile(r"<\|[^|]*\|>|\{[^}]*\}|\[[^\]]*\]")
_KNOWN_MARKER = re.compile(r"^\{(pause|long_pause|sfx:[^:{}]+:[^{}]*)\}$")
_U = "A-ZÁÉÍÓÖŐÚÜŰ"
_L = "a-záéíóöőúüű"
# "5-én": the hyphen + suffix belongs to the finding (the suffix stays in
# the text; only "5-" is replaced).
_NUMBER = re.compile(r"(?<![\w.,:])(\d+(?:[.,:]\d+)*)(\.?)(-(?=[{0}]))?"
                     r"(?(3)|(?!\w))".format(_L + _U))
_ABBREV = re.compile(r"(?<![\w.])([{0}{1}]{{1,5}})\.(?=\s+[{1}0-9])"
                     .format(_U, _L))
_ROMAN = re.compile(r"(?<![\w.])([IVXLCDM]{{1,7}})(\.)?(?=\s|$|[,;:!?)])"
                    .format())
_CAPS = re.compile(r"(?<![\w])([{0}]{{2,}})(?![\w])".format(_U))
_URL = re.compile(r"(https?://\S+|www\.\S+|[\w.+-]+@[\w-]+\.[\w.]+)")
_SENTENCE_END = re.compile(r"[.!?…]+[\"'”’)]*(?:\s|$)|\n")
_MONTHS = ("január", "február", "március", "április", "május", "június",
           "július", "augusztus", "szeptember", "október", "november",
           "december")
_VOWELS = set("aáeéiíoóöőuúüűAÁEÉIÍOÓÖŐUÚÜŰ")
# Abbreviations that are not in a pack but common in Hungarian books.
_KNOWN_ABBREVIATIONS = {"vö.", "ld.", "ui.", "uo.", "sz.", "szül.", "kiad.",
                        "ny.", "ált.", "ti.", "tkp.", "ford.", "szerk.",
                        "évf.", "kb.", "pl.", "stb.", "ill.", "ún.", "dr.",
                        "id.", "ifj.", "u.", "krt.", "db.", "kft.", "bt.",
                        "zrt.", "nyrt.", "jan.", "febr.", "márc.", "ápr.",
                        "jún.", "júl.", "aug.", "szept.", "okt.", "nov.",
                        "dec.", "fejez.", "o.", "old.", "köv.", "ford."}
_ALLOWED = set(" \t\n\r.,;:!?-–—'\"„”“’‘«»()…/")
_SYMBOL_WORDS = {e["word"] for e in PACKS["symbols"]["entries"]}


@dataclass
class Fix:
    kind: str
    label: str
    value: str = ""          # replacement / reading / pack key / word


@dataclass
class Finding:
    kind: str
    start: int
    end: int
    text: str
    message: str
    fixes: List[Fix] = field(default_factory=list)

    @property
    def label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)


def _spans(text: str) -> List[Tuple[int, int]]:
    """Spoken segments (outside tokens / markers / tags)."""
    out, pos = [], 0
    for m in _PROTECTED.finditer(text):
        if m.start() > pos:
            out.append((pos, m.start()))
        pos = m.end()
    if pos < len(text):
        out.append((pos, len(text)))
    return out


def _covered(start: int, end: int, ranges: Sequence[Tuple[int, int]]
             ) -> bool:
    return any(s < end and start < e for s, e in ranges)


def _pack_for(word: str) -> Optional[str]:
    low = word.lower()
    for key, p in PACKS.items():
        if any(e["word"].lower() == low for e in p["entries"]):
            return key
    return None


def _next_is_lower(text: str, pos: int) -> bool:
    m = re.match(r"\s+([{0}])".format(_L), text[pos:pos + 4])
    return bool(m)


def _next_is_month(text: str, pos: int) -> bool:
    m = re.match(r"\s+(\w+)", text[pos:pos + 16])
    return bool(m) and m.group(1).lower().startswith(_MONTHS)


def _is_abbreviation(word: str) -> bool:
    """Known abbreviation, or letters without a vowel (``vbl.``)."""
    return (word.lower() in _KNOWN_ABBREVIATIONS
            or _pack_for(word) is not None
            or not (set(word[:-1]) & _VOWELS))


def check_text(text: str, dictionary: Optional[Dictionary] = None,
               ignore: Iterable[str] = (), level: str = LEVEL_ESSENTIAL,
               packs_on: Iterable[str] = ()) -> List[Finding]:
    if not text:
        return []
    kinds = set(THOROUGH if level == LEVEL_THOROUGH else ESSENTIAL)
    ignored = {w.lower() for w in ignore}
    packs_on = set(packs_on)
    dict_ranges = [(h.start, h.end) for h in
                   (dictionary.hits(text) if dictionary else [])]
    spans = _spans(text)
    out: List[Finding] = []

    def add(f: Finding) -> None:
        key = f.text.rstrip("-")            # "1984-ben" → "1984"
        if key.lower() in ignored:
            return
        if f.kind != K_LONG and _covered(f.start, f.end, dict_ranges):
            return
        if f.kind not in (K_LONG,):
            f.fixes.append(Fix(FIX_IGNORE, "Ignore “{0}” in this "
                               "project".format(key), key))
        out.append(f)

    for s, e in spans:
        seg = text[s:e]
        if K_NUMBER in kinds:
            for m in _NUMBER.finditer(seg):
                digits, dot, hyph = m.group(1), m.group(2), m.group(3)
                a, b = s + m.start(), s + m.end()
                fixes = []
                if digits.isdigit() and len(digits) <= 12:
                    n = int(digits)
                    # "12. fejezet" is an ordinal; "2024. március" is not
                    # (a year before a month is read as a cardinal).
                    ordinal = (bool(dot) and _next_is_lower(text, s + m.end())
                               and not _next_is_month(text, s + m.end()))
                    word = ordinal_words(n) if ordinal else number_words(n)
                    shown = digits + (dot or "") + (hyph or "")
                    end = a + len(shown)
                    keep_dot = dot if (dot and not ordinal
                                       and not _next_is_month(
                                           text, s + m.end())) else ""
                    fixes.append(Fix(FIX_REPLACE, "Write “{0}”"
                                     .format(word + keep_dot), word
                                     + keep_dot))
                    add(Finding(K_NUMBER, a, end, shown,
                                "Digits are read unreliably — write the "
                                "number out.", fixes))
                else:
                    add(Finding(K_NUMBER, a, a + len(digits), digits,
                                "A decimal, time or date in digits — write "
                                "it out as it should be read.", fixes))
        if K_ROMAN in kinds:
            for m in _ROMAN.finditer(seg):
                roman, dot = m.group(1), m.group(2)
                n = roman_value(roman)
                if n is None or (not dot and len(roman) < 2):
                    continue
                a = s + m.start()
                word = ordinal_words(n) if dot else number_words(n)
                add(Finding(K_ROMAN, a, a + len(roman) + (1 if dot else 0),
                            roman + (dot or ""),
                            "Roman numeral — the model reads the letters.",
                            [Fix(FIX_REPLACE, "Write “{0}”".format(
                                word), word),
                             Fix(FIX_DICTIONARY, "Add to dictionary as "
                                 "“{0}”".format(word), word)]))
        if K_ABBREV in kinds:
            for m in _ABBREV.finditer(seg):
                word = m.group(1) + "."
                if (roman_value(m.group(1)) is not None
                        or not _is_abbreviation(word)):
                    continue
                a = s + m.start()
                fixes = []
                pack = _pack_for(word)
                if pack and pack not in packs_on:
                    fixes.append(Fix(FIX_PACK, "Switch on “{0}”"
                                     .format(PACKS[pack]["label"]), pack))
                fixes.append(Fix(FIX_DICTIONARY, "Add to dictionary…",
                                 ""))
                add(Finding(K_ABBREV, a, a + len(word), word,
                            "Abbreviation — say how it should be read.",
                            fixes))
        if K_SYMBOL in kinds:
            for i, ch in enumerate(seg):
                sym = ch
                if ch == "°" and seg[i + 1:i + 2] == "C":
                    sym = "°C"
                elif ch not in _SYMBOL_WORDS:
                    continue
                a = s + i
                fixes = []
                if "symbols" not in packs_on:
                    fixes.append(Fix(FIX_PACK, "Switch on “Symbols”",
                                     "symbols"))
                say = next((e["say"] for e in PACKS["symbols"]["entries"]
                            if e["word"] == sym), "")
                if say:
                    fixes.append(Fix(FIX_REPLACE, "Write “{0}”"
                                     .format(say), say))
                add(Finding(K_SYMBOL, a, a + len(sym), sym,
                            "A symbol is not read reliably.", fixes))
        if K_CAPS in kinds:
            for m in _CAPS.finditer(seg):
                w = m.group(1)
                if roman_value(w) is not None:
                    continue
                a = s + m.start()
                add(Finding(K_CAPS, a, a + len(w), w,
                            "All-caps: should it be spelled out or read as "
                            "a word?",
                            [Fix(FIX_DICTIONARY, "Spell it out: “{0}”"
                                 .format(spell_letters(w)),
                                 spell_letters(w)),
                             Fix(FIX_DICTIONARY, "Read as a word: “{0}”"
                                 .format(w.capitalize()), w.lower())]))
        if K_URL in kinds:
            for m in _URL.finditer(seg):
                a = s + m.start()
                add(Finding(K_URL, a, a + len(m.group(1)), m.group(1),
                            "A link or e-mail address — write it as it "
                            "should be said.", []))
        if K_CHAR in kinds:
            for i, ch in enumerate(seg):
                if (ch.isalnum() or ch in _ALLOWED or ch in _SYMBOL_WORDS
                        or ch in "°"):
                    continue
                a = s + i
                add(Finding(K_CHAR, a, a + 1, ch,
                            "An unusual character (U+{0:04X}) the model "
                            "may misread.".format(ord(ch)), []))
    if K_TOKEN in kinds:
        for m in re.finditer(r"\{[^}]*\}", text):
            if not _KNOWN_MARKER.match(m.group(0)):
                add(Finding(K_TOKEN, m.start(), m.end(), m.group(0),
                            "Unknown marker — known ones are {pause}, "
                            "{long_pause} and {sfx:Name:Sound}.", []))
    if K_LONG in kinds:
        pos = 0
        for m in list(_SENTENCE_END.finditer(text)) + [None]:
            end = m.end() if m is not None else len(text)
            sentence = text[pos:end]
            spoken = _PROTECTED.sub("", sentence).strip()
            if len(spoken) > LONG_SENTENCE:
                lead = len(sentence) - len(sentence.lstrip())
                add(Finding(K_LONG, pos + lead, end, spoken[:40] + "…",
                            "A sentence of {0} characters without a full "
                            "stop — long sentences can run away or be "
                            "rushed.".format(len(spoken)), []))
            pos = end
    out.sort(key=lambda f: (f.start, f.end))
    return out


def dictionary_marks(text: str, dictionary: Optional[Dictionary]):
    """(start, end, word, say) of the words the dictionary changes."""
    if dictionary is None:
        return []
    return [(h.start, h.end, h.word, h.say) for h in dictionary.hits(text)]


def check_scenes(scenes: Sequence[Any], dictionary: Optional[Dictionary],
                 ignore: Iterable[str] = (), level: str = LEVEL_ESSENTIAL,
                 packs_on: Iterable[str] = ()) -> Dict[str, int]:
    """{scene id: finding count} for scenes with findings."""
    out = {}
    ignore = list(ignore)
    for sc in scenes:
        n = len(check_text(getattr(sc, "text", "") or "", dictionary,
                           ignore, level, packs_on))
        if n:
            out[getattr(sc, "id", "")] = n
    return out


def summary_line(counts: Dict[str, int]) -> str:
    if not counts:
        return "Text check: no findings."
    total = sum(counts.values())
    return "Text check: {0} finding{1} in {2} scene{3}.".format(
        total, "" if total == 1 else "s", len(counts),
        "" if len(counts) == 1 else "s")
