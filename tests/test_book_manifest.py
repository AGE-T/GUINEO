"""Book Import B4 — book.yaml manifest and re-import
(docs/design/BOOK_IMPORT_DESIGN.md §6)."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from engine import book_manifest as M
from engine.book_import import build_scenes, merge_short_chapters, parse_book
from engine.models import Project

BOOK = """# A könyv

Előszó szövege, elég hosszú ahhoz, hogy maradjon.

# Első fejezet

Az első fejezet szövege. Itt kezdődik a történet.

## Alfejezet

Alfejezet szövege.

# Második fejezet

A második fejezet szövege.

# Harmadik fejezet

A harmadik fejezet szövege.

# Függelék

Jegyzetek.
"""


def _imported(text=BOOK, skip_last=True):
    chs = parse_book(text)
    if skip_last:
        chs[-1].skip = True
    p = Project(name="B")
    scenes = build_scenes(chs)
    for s in scenes:
        p.add_scene(s)
    p.book = M.make_manifest("C:/b/book.md", text, chs,
                             [s.id for s in scenes],
                             [s.name for s in scenes])
    return p, scenes


def _status(plan):
    return [(r.status, r.name) for r in plan.rows]


def test_yaml_round_trip_and_comments(tmp_path):
    p, _ = _imported()
    y = M.to_yaml(p.book)
    assert y.startswith("# GUINEO book manifest")
    assert M.from_yaml(y) == M.normalise_manifest(p.book)
    path = M.manifest_path(str(tmp_path))
    M.write_manifest(path, p.book)
    assert M.read_manifest(path) == M.normalise_manifest(p.book)
    with pytest.raises(ValueError):
        M.from_yaml("chapters:\n  oops\n")


def test_project_book_persists():
    p, _ = _imported()
    q = Project.from_dict(json.loads(json.dumps(p.to_dict())))
    assert q.book == p.book
    assert "book" not in Project(name="x").to_dict()


def test_same_source_is_unchanged():
    p, _ = _imported()
    plan = M.plan_reimport(p, p.book, BOOK)
    assert not plan.has_changes
    assert plan.count(M.ST_UNCHANGED) == 4 and plan.count(M.ST_SKIPPED) == 1


def test_merged_chapter_headings_are_not_new():
    chs = parse_book(BOOK)
    merge_short_chapters(chs, min_chars=10_000)   # everything into one
    p = Project(name="B")
    scenes = build_scenes(chs)
    for s in scenes:
        p.add_scene(s)
    p.book = M.make_manifest("b.md", BOOK, chs, [s.id for s in scenes],
                             [s.name for s in scenes])
    assert not M.plan_reimport(p, p.book, BOOK).has_changes


def test_changed_new_missing_and_apply_undo():
    p, scenes = _imported()
    before = json.dumps(p.to_dict(), sort_keys=True)
    new = (BOOK.replace("A második fejezet szövege.",
                        "A második fejezet ÚJ szövege.")
           .replace("# Harmadik fejezet",
                    "# Beszúrt fejezet\n\nÚj.\n\n# Harmadik fejezet")
           .replace("# Első fejezet\n", "Első fejezet címe nélkül\n"))
    plan = M.plan_reimport(p, p.book, new)
    st = dict((r.name, r.status) for r in plan.rows)
    assert st[scenes[2].name] == M.ST_CHANGED
    assert st["Beszúrt fejezet"] == M.ST_NEW
    assert st[scenes[1].name] == M.ST_MISSING
    snap = M.apply_reimport(p, plan)
    order = [s.name for s in sorted(p.scenes, key=lambda s: s.sort_order)]
    assert order.index("Beszúrt fejezet") == order.index(scenes[2].name) + 1
    assert "ÚJ" in scenes[2].text and scenes[2].narration_blocks
    assert scenes[1] in p.scenes                    # never deleted
    again = M.plan_reimport(p, p.book, new)
    assert not again.has_changes and again.count(M.ST_MISSING) == 1
    M.undo_reimport(p, snap)
    assert json.dumps(p.to_dict(), sort_keys=True) == before


def test_app_edit_kept_and_conflict_off_by_default():
    p, scenes = _imported()
    scenes[0].text += " Szerkesztve az appban."          # app edit only
    plan = M.plan_reimport(p, p.book, BOOK)
    assert not plan.has_changes                         # edit is kept
    new = BOOK.replace("Előszó szövege", "Előszó MÁS szövege")
    plan = M.plan_reimport(p, p.book, new)
    row = next(r for r in plan.rows if r.scene_id == scenes[0].id)
    assert row.status == M.ST_CONFLICT and row.apply is False
    M.apply_reimport(p, plan)
    assert scenes[0].text.endswith("Szerkesztve az appban.")
    # Not taken: the next re-import still reports the conflict.
    plan = M.plan_reimport(p, p.book, new)
    row = next(r for r in plan.rows if r.scene_id == scenes[0].id)
    assert row.status == M.ST_CONFLICT
    row.apply = True
    M.apply_reimport(p, plan)
    assert "MÁS" in scenes[0].text


def test_unticked_new_chapter_is_not_created():
    p, _ = _imported()
    new = BOOK.replace("# Harmadik fejezet",
                       "# Beszúrt\n\nÚj.\n\n# Harmadik fejezet")
    plan = M.plan_reimport(p, p.book, new)
    next(r for r in plan.rows if r.status == M.ST_NEW).apply = False
    n = len(p.scenes)
    M.apply_reimport(p, plan)
    assert len(p.scenes) == n


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_reimport_dialog_ticks(qapp):
    from PySide6.QtCore import Qt
    from ui.panels.book_reimport_dialog import BookReimportDialog
    p, scenes = _imported()
    new = BOOK.replace("A második fejezet szövege.", "Más.")
    plan = M.plan_reimport(p, p.book, new)
    dlg = BookReimportDialog(plan)
    i = next(i for i, r in enumerate(plan.rows)
             if r.status == M.ST_CHANGED)
    assert dlg.apply_btn.isEnabled()
    dlg.table.item(i, 0).setCheckState(Qt.CheckState.Unchecked)
    assert plan.rows[i].apply is False and not dlg.apply_btn.isEnabled()
    assert dlg.table.isRowHidden(next(
        j for j, r in enumerate(plan.rows) if r.status == M.ST_UNCHANGED))
