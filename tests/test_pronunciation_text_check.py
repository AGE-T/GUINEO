"""Pronunciation dictionary + text check
(docs/design/PRONUNCIATION_AND_TEXT_CHECK_DESIGN.md)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from engine import pronunciation as P
from engine import text_check as T
from engine.models import GenerationResult, Project


def _d(entries=(), packs=P.DEFAULT_PACKS):
    return P.Dictionary(P.merged_entries(list(entries), [], packs))


# ---------------------------------------------------------------- dictionary
def test_word_start_keeps_hungarian_suffix():
    d = _d([{"word": "ACX", "say": "á-cé-iksz"}], packs=())
    assert d.apply("Az ACX-et és az ACX-nek") == \
        "Az á-cé-ikszet és az á-cé-iksznek"


def test_whole_word_does_not_touch_longer_words():
    d = _d([{"word": "kb", "say": "kilobájt", "match": "whole"}], packs=())
    assert d.apply("kb és kbx") == "kilobájt és kbx"


def test_exact_case():
    d = _d([{"word": "Kovács", "say": "Kováccs", "match": "exact"}],
           packs=())
    assert d.apply("Kovács és kovács") == "Kováccs és kovács"


def test_tokens_markers_and_tags_are_left_alone():
    d = _d([{"word": "pause", "say": "SZÜNET"},
            {"word": "awe", "say": "X"}], packs=())
    text = "<|emotion:awe|>A pause {pause} [pause] pause."
    assert d.apply(text) == "<|emotion:awe|>A SZÜNET {pause} [pause] SZÜNET."


def test_symbols_get_spaces_and_suffixes():
    d = _d()
    assert d.apply("20%-kal és 50% és 1&2") == \
        "20 százalékkal és 50 százalék és 1 és 2"


def test_sentence_start_capitalised_only_there():
    d = _d()
    assert d.apply("Dr. Nagy és a 20 Ft-ot. Pl. ez.") == \
        "Doktor Nagy és a 20 forintot. Például ez."


def test_longest_word_first_and_one_pass():
    d = _d([{"word": "km", "say": "kilométer"},
            {"word": "km/h", "say": "kilométer per óra"},
            {"word": "kilométer", "say": "NEM"}], packs=())
    assert d.apply("50 km/h") == "50 kilométer per óra"


def test_merge_order_project_beats_mine_beats_packs():
    out = P.merged_entries([{"word": "pl.", "say": "PROJEKT"}],
                           [{"word": "pl.", "say": "SAJAT"},
                            {"word": "stb.", "say": "SAJAT"}],
                           ["abbreviations"])
    by = {e["word"]: e["say"] for e in out}
    assert by["pl."] == "PROJEKT" and by["stb."] == "SAJAT"


def test_project_settings_round_trip():
    p = Project(name="x")
    assert P.project_settings(p)["packs"] == list(P.DEFAULT_PACKS)
    P.store_project_settings(p, {"entries": [{"word": "A", "say": "b"},
                                             {"word": "", "say": "x"}],
                                 "packs": ["units", "nope"],
                                 "ignore": ["NBA"]})
    q = Project.from_dict(p.to_dict())
    st = P.project_settings(q)
    assert st["entries"][0]["word"] == "A" and len(st["entries"]) == 1
    assert st["packs"] == ["units"] and st["ignore"] == ["NBA"]
    assert "pronunciation" not in Project(name="y").to_dict()


def test_my_dictionary_file(tmp_path):
    path = P.my_dictionary_path(str(tmp_path))
    assert P.load_my_dictionary(path) == []
    P.save_my_dictionary(path, [{"word": "GUINEO", "say": "gíneó"}])
    assert P.load_my_dictionary(path)[0]["say"] == "gíneó"


@pytest.mark.parametrize("n,word", [
    (0, "nulla"), (2, "kettő"), (12, "tizenkettő"), (22, "huszonkettő"),
    (101, "százegy"), (1000, "ezer"), (1984, "ezerkilencszáznyolcvannégy"),
    (2000, "kétezer"), (2024, "kétezer-huszonnégy"),
    (2500000, "kétmillió-ötszázezer")])
def test_number_words(n, word):
    assert P.number_words(n) == word


@pytest.mark.parametrize("n,word", [
    (1, "első"), (2, "második"), (3, "harmadik"), (12, "tizenkettedik"),
    (14, "tizennegyedik"), (20, "huszadik"), (100, "századik")])
def test_ordinal_words(n, word):
    assert P.ordinal_words(n) == word


def test_roman_and_spelling():
    assert P.roman_value("XIV") == 14 and P.roman_value("IIII") is None
    assert P.spell_letters("ACX") == "á-cé-iksz"


# ---------------------------------------------------------------- engine hook
class _FakeGen:
    def __init__(self):
        self.seen = None

    def generate(self, request, prompt_data, voice):
        self.seen = prompt_data.final_prompt
        return GenerationResult(success=True, prompt=prompt_data.final_prompt)


def test_engine_applies_dictionary_once_and_keeps_identity():
    from engine.engine import Engine
    eng = Engine.__new__(Engine)
    eng._pronunciation = None
    assert eng._apply_pronunciation("pl. ez") == "pl. ez"
    assert eng.set_pronunciation(P.merged_entries([], [], ["abbreviations"])) > 0
    assert eng._apply_pronunciation("<|emotion:awe|>pl. ez") == \
        "<|emotion:awe|>például ez"
    assert eng.set_pronunciation([]) == 0 and eng._pronunciation is None


# ---------------------------------------------------------------- text check
def _kinds(text, **kw):
    return [(f.kind, f.text) for f in T.check_text(text, _d(), **kw)]


def test_numbers_ordinals_and_dates():
    fs = T.check_text("2024. március 5-én, a 12. fejezetben, 1984.", _d())
    got = {f.text: [x.value for x in f.fixes if x.kind == T.FIX_REPLACE]
           for f in fs}
    assert got["2024."] == ["kétezer-huszonnégy"]
    assert got["5-"] == ["öt"]
    assert got["12."] == ["tizenkettedik"]
    assert got["1984."] == ["ezerkilencszáznyolcvannégy."]


def test_dictionary_words_are_not_findings():
    assert _kinds("Ez pl. sok% és stb.") == []
    d = _d([{"word": "1984", "say": "ezerkilencszáznyolcvannégy"}])
    assert T.check_text("Az 1984-ben", d) == []


def test_abbreviations_only_real_ones():
    kinds = _kinds("Ez a módja. nem az. Lásd vbl. részt.", packs_on=())
    assert kinds == [(T.K_ABBREV, "vbl.")]
    f = T.check_text("Lásd ld. itt.", _d(packs=()), packs_on=())[0]
    assert f.fixes[0].kind == T.FIX_PACK and f.fixes[0].value == \
        "abbreviations"


def test_roman_markers_long_and_levels():
    assert (T.K_ROMAN, "XIV.") in _kinds("XIV. Lajos volt.")
    assert (T.K_TOKEN, "{longpause}") in _kinds("A {longpause} b.")
    assert _kinds("A {long_pause} b {sfx:Laughter:Haha}.") == []
    assert _kinds("szó " * 120)[0][0] == T.K_LONG
    assert _kinds("A NASA → ok.") == []
    th = _kinds("A NASA → ok.", level=T.LEVEL_THOROUGH)
    assert (T.K_CAPS, "NASA") in th and (T.K_CHAR, "→") in th


def test_ignore_and_newline_breaks_long_sentence():
    assert _kinds("A NASA ok.", level=T.LEVEL_THOROUGH,
                  ignore=["nasa"]) == []
    assert _kinds(("szó " * 60 + "\n") * 3) == []


def test_offsets_point_at_the_text():
    text = "<|emotion:awe|>Az 1984-ben XIV. Lajos"
    for f in T.check_text(text, _d()):
        assert text[f.start:f.end] == f.text


def test_scene_counts_and_summary():
    class S:
        def __init__(self, i, t):
            self.id, self.text = i, t
    counts = T.check_scenes([S("a", "1984"), S("b", "ok."), S("c", "1 2")],
                            _d())
    assert counts == {"a": 1, "c": 2}
    assert T.summary_line(counts) == "Text check: 3 findings in 2 scenes."
    assert T.summary_line({}) == "Text check: no findings."


# ---------------------------------------------------------------- UI
@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _checker():
    d = _d([{"word": "ACX", "say": "á-cé-iksz"}])

    def check(text):
        return (T.check_text(text, d, [], T.LEVEL_THOROUGH, P.DEFAULT_PACKS),
                T.dictionary_marks(text, d))
    return check


def test_editor_underlines_fix_and_undo(qapp):
    from PySide6.QtWidgets import QMenu
    from ui.panels.narration_editor import NarrationEditor
    ed = NarrationEditor()
    text = "Az 1984-ben az ACX és a NASA."
    ed.set_text(text)
    ed.set_text_checker(_checker())
    assert [f.text for f in ed._editor.text_findings()] == ["1984-", "NASA"]
    assert ed._editor._dict_marks[0][2:] == ("ACX", "á-cé-iksz")
    menu = QMenu()
    ed._add_text_check_actions(menu, text.index("1984") + 1)
    [a for a in menu.actions() if a.text().startswith("Write")][0].trigger()
    assert ed.get_text().startswith("Az ezerkilencszáznyolcvannégyben")
    assert ed.text_finding_count() == 1
    ed._editor.undo()
    assert ed.get_text() == text
    got = []
    ed.dictionary_add_requested.connect(lambda w, s: got.append((w, s)))
    ed.ignore_word_requested.connect(lambda w: got.append(w))
    ed.refresh_text_check()
    menu = QMenu()
    ed._add_text_check_actions(menu, text.index("NASA") + 1)
    for a in menu.actions():
        if a.text().startswith(("Spell", "Ignore")):
            a.trigger()
    assert got == [("NASA", "en-á-es-á"), "NASA"]
    ed.set_text_checker(None)
    assert ed.text_finding_count() == 0


def test_editor_raw_mode_has_no_findings(qapp):
    from ui.panels.narration_editor import NarrationEditor
    ed = NarrationEditor()
    ed.set_text("Az 1984-ben")
    ed._raw_mode = True
    ed.set_text_checker(_checker())
    assert ed.text_finding_count() == 0


def test_dialogs_return_entries(qapp):
    from ui.panels.pronunciation_dialog import (
        SCOPE_MINE, AddWordDialog, PronunciationDialog,
    )
    a = AddWordDialog("NASA", "", can_listen=False)
    assert not a._ok.isEnabled()
    a.say_edit.setText("en-á-es-á")
    a.mine_rb.setChecked(True)
    assert a.entry()["say"] == "en-á-es-á" and a.scope() == SCOPE_MINE
    p = Project(name="x")
    P.store_project_settings(p, {"entries": [{"word": "ACX", "say": "x"}],
                                 "packs": ["symbols"], "ignore": ["MLB"]})
    dlg = PronunciationDialog(P.project_settings(p), [])
    dlg._pack_boxes["units"].setChecked(True)
    dlg.level_cards.set_current(T.LEVEL_THOROUGH)
    st = dlg.settings()
    assert st["packs"] == ["symbols", "units"]
    assert st["check_level"] == T.LEVEL_THOROUGH and st["ignore"] == ["MLB"]
    assert st["entries"][0]["word"] == "ACX"


def test_scene_chain_dialog_shows_text_check_line(qapp):
    from ui.panels.scene_chain_dialog import SceneChainDialog
    import inspect
    src = inspect.getsource(SceneChainDialog.__init__)
    assert "text_check_label" in src
    dlg = SceneChainDialog.__new__(SceneChainDialog)
    from PySide6.QtWidgets import QLabel
    dlg.text_check_label = QLabel()
    SceneChainDialog.set_text_check_line(dlg, "Text check: no findings.")
    assert dlg.text_check_label.isHidden()
    SceneChainDialog.set_text_check_line(
        dlg, "Text check: 3 findings in 2 scenes.")
    assert "3 findings" in dlg.text_check_label.text()
