"""Pronunciation dictionary (PRONUNCIATION_AND_TEXT_CHECK_DESIGN.md §1).
Pure logic, no Qt.

An entry says how a word in the text should be *read*::

    {"word": "ACX", "say": "á-cé-iksz", "match": "start", "note": ""}

Match modes:

* ``start`` (default) — the word at a word start; a following suffix is
  kept (``ACX-et`` → ``á-cé-ikszet``: a hyphen before the suffix is
  dropped);
* ``whole`` — the whole word only (a ``-suffix`` is still joined);
* ``exact`` — like ``whole`` but case-sensitive.

Words without letters or digits (``%``, ``&``, ``°C``) match anywhere and
get a space on the side where they touch a word.

Applied only to spoken text: ``<|token|>``, ``{marker}`` and ``[tag]``
segments are left alone. Longest word first, one pass. Sources merge as
project > my dictionary > packs.

Also here: Hungarian number words (``number_words``, ``ordinal_words``)
and letter spelling (``spell_letters``) — the text check uses them for
its suggestions.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

MATCH_START = "start"
MATCH_WHOLE = "whole"
MATCH_EXACT = "exact"
MATCH_MODES = (MATCH_START, MATCH_WHOLE, MATCH_EXACT)
MATCH_LABELS = {MATCH_START: "Word start (keeps suffixes)",
                MATCH_WHOLE: "Whole word", MATCH_EXACT: "Exact case"}
MY_DICTIONARY_FILE = "pronunciation.json"

# ---------------------------------------------------------------------------
# Packs (built-in, switched on per project)
# ---------------------------------------------------------------------------
def _e(word, say, match=MATCH_WHOLE):
    return {"word": word, "say": say, "match": match, "note": ""}


PACKS: Dict[str, Dict[str, Any]] = {
    "abbreviations": {
        "label": "Common abbreviations",
        "note": "pl., stb., kb., dr., ún. … read in full.",
        "default": True,
        "entries": [
            _e("pl.", "például"), _e("stb.", "és a többi"),
            _e("kb.", "körülbelül"), _e("ill.", "illetve"),
            _e("dr.", "doktor"), _e("ún.", "úgynevezett"),
            _e("vö.", "vesd össze"), _e("ld.", "lásd"),
            _e("ui.", "ugyanis"), _e("uo.", "ugyanott"),
            _e("i. e.", "időszámításunk előtt"),
            _e("i. sz.", "időszámításunk szerint"),
            _e("Kft.", "káefté"), _e("Bt.", "bété"), _e("Zrt.", "zéerté"),
            _e("Nyrt.", "nyereté"), _e("u.", "utca"), _e("krt.", "körút"),
            _e("évf.", "évfolyam"), _e("szerk.", "szerkesztette"),
            _e("ford.", "fordította"), _e("db", "darab"),
            _e("Ft", "forint"), _e("ifj.", "ifjabb"), _e("id.", "idősebb"),
        ],
    },
    "symbols": {
        "label": "Symbols",
        "note": "%, &, §, €, °C … read as words.",
        "default": True,
        "entries": [
            _e("%", "százalék"), _e("&", "és"), _e("§", "paragrafus"),
            _e("€", "euró"), _e("$", "dollár"), _e("°C", "fok Celsius"),
            _e("°", "fok"), _e("=", "egyenlő"), _e("±", "plusz-mínusz"),
        ],
    },
    "units": {
        "label": "Units",
        "note": "km, kg, mp, GB … read in full.",
        "default": False,
        "entries": [
            _e("km", "kilométer"), _e("cm", "centiméter"),
            _e("mm", "milliméter"), _e("kg", "kilogramm"),
            _e("mg", "milligramm"), _e("ml", "milliliter"),
            _e("mp", "másodperc"), _e("km/h", "kilométer per óra"),
            _e("kWh", "kilowattóra"), _e("MB", "megabájt"),
            _e("GB", "gigabájt"),
        ],
    },
}
PACK_ORDER = ("abbreviations", "symbols", "units")
DEFAULT_PACKS = tuple(k for k in PACK_ORDER if PACKS[k]["default"])


def normalise_entry(raw: Any) -> Optional[Dict[str, str]]:
    if not isinstance(raw, dict):
        return None
    word = str(raw.get("word") or "").strip()
    say = str(raw.get("say") or "").strip()
    if not word or not say:
        return None
    match = raw.get("match") if raw.get("match") in MATCH_MODES \
        else MATCH_START
    return {"word": word, "say": say, "match": match,
            "note": str(raw.get("note") or "")}


# ---------------------------------------------------------------------------
# Project settings: Project.pronunciation = {entries, packs, ignore}
# ---------------------------------------------------------------------------
def project_settings(project) -> Dict[str, Any]:
    raw = getattr(project, "pronunciation", None) or {}
    entries = [e for e in (normalise_entry(x)
                           for x in raw.get("entries") or []) if e]
    packs = raw.get("packs")
    packs = [p for p in packs if p in PACKS] if isinstance(packs, list) \
        else list(DEFAULT_PACKS)
    ignore = [w for w in raw.get("ignore") or [] if isinstance(w, str)]
    level = raw.get("check_level") if raw.get("check_level") in (
        "essential", "thorough") else "essential"
    return {"entries": entries, "packs": packs, "ignore": ignore,
            "check_level": level}


def store_project_settings(project, settings: Dict[str, Any]) -> None:
    project.pronunciation = {
        "entries": [e for e in (normalise_entry(x) for x in
                                settings.get("entries") or []) if e],
        "packs": [p for p in settings.get("packs") or [] if p in PACKS],
        "ignore": sorted({w for w in settings.get("ignore") or []
                          if isinstance(w, str) and w}),
        "check_level": settings.get("check_level", "essential"),
    }


def my_dictionary_path(app_root: str) -> str:
    return os.path.join(app_root, "presets", MY_DICTIONARY_FILE)


def load_my_dictionary(path: str) -> List[Dict[str, str]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    items = data.get("entries") if isinstance(data, dict) else None
    return [e for e in (normalise_entry(x) for x in items or []) if e]


def save_my_dictionary(path: str, entries: Sequence[Dict[str, Any]]
                       ) -> List[Dict[str, str]]:
    clean = [e for e in (normalise_entry(x) for x in entries) if e]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "{0}.{1}.tmp".format(path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "entries": clean}, f, ensure_ascii=False,
                  indent=2)
    os.replace(tmp, path)
    return clean


def merged_entries(project_entries: Iterable[Dict[str, Any]],
                   my_entries: Iterable[Dict[str, Any]] = (),
                   packs: Iterable[str] = ()) -> List[Dict[str, str]]:
    """Project > my dictionary > packs (same word = the first wins)."""
    out, seen = [], set()
    sources = [project_entries, my_entries]
    sources += [PACKS[p]["entries"] for p in packs if p in PACKS]
    for src in sources:
        for raw in src:
            e = normalise_entry(raw)
            if not e:
                continue
            key = e["word"] if e["match"] == MATCH_EXACT else \
                e["word"].lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(e)
    return out


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------
_PROTECTED = re.compile(r"<\|[^|]*\|>|\{[^}]*\}|\[[^\]]*\]")
_LETTER = r"[^\W\d_]"


def _is_symbolic(word: str) -> bool:
    return not re.search(r"\w", word)


@dataclass
class Hit:
    start: int          # in the original text
    end: int
    word: str           # as written in the text
    say: str            # what is read instead
    entry: Dict[str, str]


class Dictionary:
    """Compiled entries; ``apply`` / ``hits``."""

    def __init__(self, entries: Iterable[Dict[str, Any]]):
        self.entries = [e for e in (normalise_entry(x) for x in entries)
                        if e]
        self._ci: Dict[str, Dict[str, str]] = {}
        self._cs: Dict[str, Dict[str, str]] = {}
        alts = []
        for e in sorted(self.entries, key=lambda x: -len(x["word"])):
            w = e["word"]
            if e["match"] == MATCH_EXACT:
                self._cs.setdefault(w, e)
            else:
                self._ci.setdefault(w.lower(), e)
            alts.append(self._alt(e))
        self._re = re.compile("|".join(alts), re.IGNORECASE) if alts \
            else None

    @staticmethod
    def _alt(e: Dict[str, str]) -> str:
        w = e["word"]
        core = re.escape(w)
        if _is_symbolic(w):
            body = core + r"(?:-(?={0}))?".format(_LETTER)
        else:
            pre = r"(?<!\w)" if re.match(r"\w", w) else ""
            if e["match"] == MATCH_START:
                post = r"(?:-(?={0}))?".format(_LETTER)
            elif re.search(r"\w$", w):
                post = r"(?:-(?={0})|(?!\w))".format(_LETTER)
            else:
                post = r"(?:-(?={0}))?".format(_LETTER)
            body = pre + core + post
        if e["match"] == MATCH_EXACT:
            return "(?-i:{0})".format(body)
        return "(?:{0})".format(body)

    def _entry_for(self, matched: str) -> Optional[Dict[str, str]]:
        core = matched[:-1] if matched.endswith("-") and len(matched) > 1 \
            else matched
        return self._cs.get(core) or self._ci.get(core.lower())

    def hits(self, text: str) -> List[Hit]:
        if self._re is None or not text:
            return []
        out = []
        pos = 0
        for prot in list(_PROTECTED.finditer(text)) + [None]:
            end = prot.start() if prot is not None else len(text)
            for m in self._re.finditer(text, pos, end):
                e = self._entry_for(m.group(0))
                if e is not None:
                    out.append(Hit(m.start(), m.end(), m.group(0),
                                   e["say"], e))
            if prot is not None:
                pos = prot.end()
        return out

    def apply(self, text: str) -> str:
        hits = self.hits(text)
        if not hits:
            return text
        parts, last = [], 0
        for h in hits:
            parts.append(text[last:h.start])
            say = h.say
            # Sentence start: "Dr. Kovács …" → "Doktor Kovács …".
            if (h.entry["match"] != MATCH_EXACT and h.word[:1].isupper()
                    and say[:1].islower()
                    and _sentence_start(text, h.start)):
                say = say[:1].upper() + say[1:]
            if _is_symbolic(h.entry["word"]):
                before = text[h.start - 1] if h.start > 0 else " "
                after = text[h.end] if h.end < len(text) else " "
                if before.isalnum():
                    say = " " + say
                if after.isalnum() and not h.word.endswith("-"):
                    say = say + " "
            parts.append(say)
            last = h.end
        parts.append(text[last:])
        return "".join(parts)


def _sentence_start(text: str, pos: int) -> bool:
    """True when only spaces / tokens / an opening quote stand between
    ``pos`` and the start of the text or the previous .!?:"""
    before = _PROTECTED.sub("", text[:pos]).rstrip(" \t\n\"'„“(—–-")
    return not before or before[-1] in ".!?:"


def apply_to_prompt(text: str, entries: Iterable[Dict[str, Any]]) -> str:
    return Dictionary(entries).apply(text)


# ---------------------------------------------------------------------------
# Hungarian number words / letter names (suggestions)
# ---------------------------------------------------------------------------
_ONES = ("", "egy", "kettő", "három", "négy", "öt", "hat", "hét", "nyolc",
         "kilenc")
_ONES_PREFIX = ("", "egy", "két", "három", "négy", "öt", "hat", "hét",
                "nyolc", "kilenc")
_TENS = ("", "tíz", "húsz", "harminc", "negyven", "ötven", "hatvan",
         "hetven", "nyolcvan", "kilencven")
_TENS_JOIN = ("", "tizen", "huszon", "harminc", "negyven", "ötven",
              "hatvan", "hetven", "nyolcvan", "kilencven")


def _below_1000(n: int, prefix: bool = False) -> str:
    h, rest = divmod(n, 100)
    t, o = divmod(rest, 10)
    out = ""
    if h:
        out += ("" if h == 1 else _ONES_PREFIX[h]) + "száz"
    if t:
        out += (_TENS_JOIN[t] if o else _TENS[t])
    if o:
        out += (_ONES_PREFIX[o] if prefix else _ONES[o])
    return out


def number_words(n: int) -> str:
    """1984 → 'ezerkilencszáznyolcvannégy', 2024 → 'kétezer-huszonnégy'."""
    if n == 0:
        return "nulla"
    if n < 0:
        return "mínusz " + number_words(-n)
    groups = []
    scale = ("", "ezer", "millió", "milliárd")
    i = 0
    while n and i < len(scale):
        n, g = divmod(n, 1000)
        groups.append((g, scale[i]))
        i += 1
    if n:
        raise ValueError("number too large")
    total_big = any(g for g, s in groups[1:])
    parts = []
    for g, s in reversed(groups):
        if not g:
            continue
        if s == "ezer" and g == 1:
            word = "ezer"
        else:
            word = _below_1000(g, prefix=bool(s)) + s
        parts.append(word)
    value = sum(g * 1000 ** k for k, (g, _s) in enumerate(groups))
    joiner = "-" if value > 2000 and total_big else ""
    return joiner.join(parts)


_ORD_LAST = (("egy", "egyedik"), ("kettő", "kettedik"),
             ("három", "harmadik"), ("négy", "negyedik"),
             ("öt", "ötödik"), ("hat", "hatodik"), ("hét", "hetedik"),
             ("nyolc", "nyolcadik"), ("kilenc", "kilencedik"),
             ("tíz", "tizedik"), ("húsz", "huszadik"),
             ("harminc", "harmincadik"), ("negyven", "negyvenedik"),
             ("ötven", "ötvenedik"), ("hatvan", "hatvanadik"),
             ("hetven", "hetvenedik"), ("nyolcvan", "nyolcvanadik"),
             ("kilencven", "kilencvenedik"), ("száz", "századik"),
             ("ezer", "ezredik"))


def ordinal_words(n: int) -> str:
    """1 → 'első', 2 → 'második', 14 → 'tizennegyedik'."""
    if n == 1:
        return "első"
    if n == 2:
        return "második"
    w = number_words(n)
    for last, ordw in _ORD_LAST:
        if w.endswith(last):
            return w[:-len(last)] + ordw
    return w + "-adik"


_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
ROMAN_RE = re.compile(
    r"^M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})$")


def roman_value(s: str) -> Optional[int]:
    if not s or not ROMAN_RE.match(s):
        return None
    total, prev = 0, 0
    for ch in reversed(s):
        v = _ROMAN[ch]
        total += -v if v < prev else v
        prev = max(prev, v)
    return total or None


_LETTER_NAMES = {"A": "á", "B": "bé", "C": "cé", "D": "dé", "E": "é",
                 "F": "ef", "G": "gé", "H": "há", "I": "í", "J": "jé",
                 "K": "ká", "L": "el", "M": "em", "N": "en", "O": "ó",
                 "P": "pé", "Q": "kú", "R": "er", "S": "es", "T": "té",
                 "U": "ú", "V": "vé", "W": "dupla vé", "X": "iksz",
                 "Y": "ipszilon", "Z": "zé", "Á": "á", "É": "é", "Í": "í",
                 "Ó": "ó", "Ö": "ö", "Ő": "ő", "Ú": "ú", "Ü": "ü",
                 "Ű": "ű"}


def spell_letters(word: str) -> str:
    """'ACX' → 'á-cé-iksz'."""
    return "-".join(_LETTER_NAMES.get(ch.upper(), ch.lower())
                    for ch in word if ch.strip())
