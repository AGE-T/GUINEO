"""Book Import B4 — the ``book.yaml`` manifest and re-import
(docs/design/BOOK_IMPORT_DESIGN.md §6). Pure logic, no Qt.

The manifest records how a book was split into Scenes, so the split can
be repeated on a changed source:

    version: 1
    source: "atomi_szokasok.md"
    source_path: "F:/KONYVEK/atomi_szokasok.md"
    source_sha256: "…"
    pause_after_headings: true
    chapters:
      - name: "01 – Bevezetés"
        from_heading: "Atomi szokások"     # "" = start of the book
        scene_id: "a1b2c3"                 # null = skipped chapter
        skip: false

It lives in ``Project.book`` (saved with the project) and is also
written as ``book.yaml`` in the project folder. PyYAML is not a runtime
dependency, so this module writes and reads exactly this shape (string
values are JSON-quoted, which is valid YAML).

Re-import (``plan_reimport`` / ``apply_reimport``):

* the new source is split at the saved chapter starts; a chapter start
  in the new source that the manifest does not know becomes a NEW
  chapter;
* a Scene whose text is the same keeps everything (audio included);
* a changed Scene gets the new text and freshly detected blocks — its
  old audio no longer matches the content identity (P3.45.8), so it is
  never combined until regenerated;
* a saved chapter whose start heading is gone is reported and its
  Scene is left alone (nothing is ever deleted);
* new chapters become new Scenes after their predecessor.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from engine.book_import import (
    BookChapter, BookSection, _clean_heading, chapter_text, chapter_title,
    parse_book,
)

MANIFEST_FILE = "book.yaml"
MANIFEST_VERSION = 1

ST_UNCHANGED = "unchanged"
ST_CHANGED = "changed"
ST_NEW = "new"
ST_MISSING = "missing"
ST_SKIPPED = "skipped"
ST_CONFLICT = "conflict"
STATUS_LABELS = {ST_CONFLICT: "Changed in the book AND edited in the app "
                              "— kept unless you tick it",
                 ST_UNCHANGED: "Unchanged — audio kept",
                 ST_CHANGED: "Text changed — needs regenerating",
                 ST_NEW: "New chapter — new scene",
                 ST_MISSING: "Not in the new source — scene kept as is",
                 ST_SKIPPED: "Skipped (as before)"}


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def chapter_headings(ch: BookChapter) -> List[str]:
    """Every heading of the chapter (a merged chapter has several)."""
    return [_clean_heading(s.heading) for s in ch.sections
            if s.level > 0 and s.heading.strip()]


def chapter_key(ch: BookChapter) -> str:
    """The chapter's start: its first heading, or '' (start of book)."""
    for sec in ch.sections:
        if sec.level > 0 and sec.heading.strip():
            return _clean_heading(sec.heading)
        if sec.body.strip():
            return ""
    return ""


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------
def make_manifest(source_path: str, text: str,
                  chapters: Sequence[BookChapter],
                  scene_ids: Sequence[Optional[str]],
                  names: Sequence[str],
                  pause_after_headings: bool = True,
                  cleanups: Sequence[str] = ()) -> Dict[str, Any]:
    """``chapters`` in book order (skipped ones included); ``scene_ids``
    and ``names`` are aligned with the KEPT chapters. ``text_sha256`` is
    the chapter's scene text at import time: it tells a change in the
    book from an edit made in the app."""
    kept = iter(zip(scene_ids, names))
    rows = []
    for ch in chapters:
        if ch.skip:
            rows.append({"name": ch.title, "from_heading": chapter_key(ch),
                         "headings": chapter_headings(ch),
                         "scene_id": None, "skip": True, "text_sha256": ""})
            continue
        sid, name = next(kept, (None, ch.title))
        rows.append({"name": name, "from_heading": chapter_key(ch),
                     "headings": chapter_headings(ch),
                     "scene_id": sid, "skip": False,
                     "text_sha256": sha256_text(
                         chapter_text(ch, pause_after_headings))})
    return {"version": MANIFEST_VERSION,
            "source": os.path.basename(source_path or ""),
            "source_path": source_path or "",
            "source_sha256": sha256_text(text),
            "pause_after_headings": bool(pause_after_headings),
            "cleanups": [str(c) for c in cleanups],
            "chapters": rows}


def normalise_manifest(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict) or not isinstance(raw.get("chapters"),
                                                   list):
        return None
    rows = []
    for r in raw["chapters"]:
        if not isinstance(r, dict):
            continue
        heads = r.get("headings")
        heads = [str(h) for h in heads] if isinstance(heads, list) else []
        fh = str(r.get("from_heading") or "")
        if fh and fh not in heads:
            heads.insert(0, fh)
        rows.append({"name": str(r.get("name") or ""),
                     "from_heading": fh, "headings": heads,
                     "scene_id": (str(r["scene_id"]) if r.get("scene_id")
                                  else None),
                     "skip": bool(r.get("skip")),
                     "text_sha256": str(r.get("text_sha256") or "")})
    return {"version": MANIFEST_VERSION,
            "source": str(raw.get("source") or ""),
            "source_path": str(raw.get("source_path") or ""),
            "source_sha256": str(raw.get("source_sha256") or ""),
            "pause_after_headings": bool(raw.get("pause_after_headings",
                                                 True)),
            "cleanups": [str(c) for c in raw.get("cleanups") or []
                         if isinstance(c, str)],
            "chapters": rows}


def _scalar(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return json.dumps([str(x) for x in v], ensure_ascii=False)
    return json.dumps(str(v), ensure_ascii=False)


def to_yaml(manifest: Dict[str, Any]) -> str:
    m = normalise_manifest(manifest) or {"chapters": []}
    lines = ["# GUINEO book manifest — how the book is split into scenes.",
             "# Edit names or remove a chapter line to re-split; "
             "Project → Re-import Book… uses it."]
    for key in ("version", "source", "source_path", "source_sha256",
                "pause_after_headings", "cleanups"):
        lines.append("{0}: {1}".format(key, _scalar(m.get(key))))
    lines.append("chapters:")
    for r in m["chapters"]:
        lines.append("  - name: {0}".format(_scalar(r["name"])))
        for key in ("from_heading", "headings", "scene_id", "skip",
                    "text_sha256"):
            lines.append("    {0}: {1}".format(key, _scalar(r[key])))
    return "\n".join(lines) + "\n"


def _parse_scalar(s: str) -> Any:
    s = s.strip()
    if s in ("null", "~", ""):
        return None
    if s in ("true", "false"):
        return s == "true"
    if s.startswith(('"', "[")):
        return json.loads(s)
    if s.startswith("'") and s.endswith("'") and len(s) >= 2:
        return s[1:-1].replace("''", "'")
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return s


_KV = re.compile(r"^(\s*)(-\s+)?([A-Za-z_][\w]*)\s*:\s*(.*)$")


def from_yaml(text: str) -> Optional[Dict[str, Any]]:
    """Read the shape ``to_yaml`` writes (comments allowed)."""
    top: Dict[str, Any] = {}
    rows: List[Dict[str, Any]] = []
    in_list = False
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _KV.match(line)
        if not m:
            raise ValueError("book.yaml: cannot read line: " + line)
        indent, dash, key, val = m.groups()
        if not indent and not dash:
            in_list = key == "chapters"
            if not in_list:
                top[key] = _parse_scalar(val)
            continue
        if not in_list:
            raise ValueError("book.yaml: unexpected line: " + line)
        if dash:
            rows.append({})
        if not rows:
            raise ValueError("book.yaml: chapter value before '-': " + line)
        rows[-1][key] = _parse_scalar(val)
    top["chapters"] = rows
    return normalise_manifest(top)


def manifest_path(project_dir: str) -> str:
    return os.path.join(project_dir, MANIFEST_FILE)


def write_manifest(path: str, manifest: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = "{0}.{1}.tmp".format(path, os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(to_yaml(manifest))
    os.replace(tmp, path)


def read_manifest(path: str) -> Optional[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as f:
        return from_yaml(f.read())


# ---------------------------------------------------------------------------
# Re-split a (changed) source with a saved manifest
# ---------------------------------------------------------------------------
def _flat_sections(text: str) -> Tuple[List[BookSection], set]:
    """All sections in order + the keys of the parser's chapter starts."""
    chapters = parse_book(text)
    secs: List[BookSection] = []
    starts = set()
    for ch in chapters:
        if ch.sections:
            starts.add(id(ch.sections[0]))
        secs.extend(ch.sections)
    return secs, starts


def _key_of(sec: BookSection) -> str:
    return _clean_heading(sec.heading) if sec.level > 0 else ""


@dataclass
class SplitChapter:
    chapter: BookChapter
    row: Optional[Dict[str, Any]]       # the manifest row, None = new


def resplit(text: str, manifest: Dict[str, Any]
            ) -> Tuple[List[SplitChapter], List[Dict[str, Any]]]:
    """Split ``text`` at the manifest's chapter starts. Returns the
    chapters (each with its manifest row, or None for a new one) and the
    manifest rows whose start was not found."""
    rows = list(manifest.get("chapters") or [])
    secs, parser_starts = _flat_sections(text)
    known = {h for r in rows for h in (r.get("headings") or [])}
    known |= {r["from_heading"] for r in rows}
    # Where each manifest row starts (in order, never backwards).
    starts: Dict[int, Dict[str, Any]] = {}
    missing = []
    pos = 0
    for r in rows:
        key = r["from_heading"]
        found = None
        if key == "":
            if secs and secs[0].level == 0 and pos == 0:
                found = 0
        else:
            for i in range(pos, len(secs)):
                if secs[i].level > 0 and _key_of(secs[i]) == key:
                    found = i
                    break
        if found is None or found in starts:
            missing.append(r)
            continue
        starts[found] = r
        pos = found + 1
    # A chapter start of the new parse the manifest does not know = new.
    for i, sec in enumerate(secs):
        if (id(sec) in parser_starts and i not in starts
                and _key_of(sec) not in known):
            starts[i] = None
    out: List[SplitChapter] = []
    cur: Optional[SplitChapter] = None
    for i, sec in enumerate(secs):
        if i in starts or cur is None:
            cur = SplitChapter(BookChapter(title="", sections=[]),
                               starts.get(i))
            out.append(cur)
        cur.chapter.sections.append(sec)
    levels = [s.level for s in secs if s.level > 0]
    top = min(levels) if levels else 1
    for sc in out:
        sc.chapter.title = chapter_title(sc.chapter, top)
        if sc.row is not None:
            sc.chapter.skip = bool(sc.row.get("skip"))
    return out, missing


@dataclass
class ReimportRow:
    status: str
    name: str
    scene_id: Optional[str] = None
    new_text: str = ""
    old_chars: int = 0
    new_chars: int = 0
    chapter: Optional[BookChapter] = None
    after_scene_id: Optional[str] = None    # NEW: insert after this scene
    apply: bool = False                     # changed / new: on; conflict: off

    @property
    def label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)


@dataclass
class ReimportPlan:
    rows: List[ReimportRow] = field(default_factory=list)
    manifest: Dict[str, Any] = field(default_factory=dict)
    source_path: str = ""
    source_sha256: str = ""

    def count(self, status: str) -> int:
        return sum(1 for r in self.rows if r.status == status)

    @property
    def has_changes(self) -> bool:
        return any(r.status in (ST_CHANGED, ST_NEW, ST_CONFLICT)
                   for r in self.rows)

    def summary(self) -> str:
        parts = []
        for st, word in ((ST_UNCHANGED, "unchanged"),
                         (ST_CHANGED, "changed"), (ST_NEW, "new"),
                         (ST_CONFLICT, "edited in both"),
                         (ST_MISSING, "not found"),
                         (ST_SKIPPED, "skipped")):
            n = self.count(st)
            if n:
                parts.append("{0} {1}".format(n, word))
        return ", ".join(parts) or "nothing to do"


def plan_reimport(project, manifest: Dict[str, Any], text: str,
                  source_path: str = "") -> ReimportPlan:
    manifest = normalise_manifest(manifest) or {"chapters": []}
    pause = manifest.get("pause_after_headings", True)
    scenes = {s.id: s for s in getattr(project, "scenes", []) or []}
    split, missing = resplit(text, manifest)
    plan = ReimportPlan(manifest=manifest,
                        source_path=source_path or manifest.get(
                            "source_path", ""),
                        source_sha256=sha256_text(text))
    last_scene: Optional[str] = None
    for sc in split:
        new_text = chapter_text(sc.chapter, pause)
        row = sc.row
        if row is not None and row.get("skip"):
            plan.rows.append(ReimportRow(ST_SKIPPED, row["name"] or
                                         sc.chapter.title,
                                         chapter=sc.chapter))
            continue
        scene = scenes.get(row["scene_id"]) if row and row.get(
            "scene_id") else None
        if scene is None:
            plan.rows.append(ReimportRow(
                ST_NEW, sc.chapter.title, new_text=new_text,
                new_chars=len(new_text), chapter=sc.chapter,
                after_scene_id=last_scene, apply=True))
            continue
        old = scene.text or ""
        at_import = row.get("text_sha256") or ""
        book_same = (sha256_text(new_text) == at_import if at_import
                     else old == new_text)
        edited = bool(at_import) and sha256_text(old) != at_import
        if old == new_text or book_same:
            status = ST_UNCHANGED       # an edit made in the app is kept
        elif edited:
            status = ST_CONFLICT
        else:
            status = ST_CHANGED
        plan.rows.append(ReimportRow(status, scene.name, scene.id,
                                     new_text, len(old), len(new_text),
                                     sc.chapter,
                                     apply=status == ST_CHANGED))
        last_scene = scene.id
    for r in missing:
        if r.get("skip"):
            continue
        scene = scenes.get(r.get("scene_id") or "")
        plan.rows.append(ReimportRow(
            ST_MISSING, scene.name if scene is not None else r["name"],
            r.get("scene_id"),
            old_chars=len(scene.text or "") if scene is not None else 0))
    return plan


def apply_reimport(project, plan: ReimportPlan) -> Dict[str, Any]:
    """Apply the plan (changed texts, new scenes) and refresh the
    manifest. Returns an undo snapshot."""
    from engine.block_detector import HeuristicBlockDetector
    from engine.book_import import build_scenes

    detector = HeuristicBlockDetector()
    scenes = {s.id: s for s in project.scenes}
    snap = {"texts": {}, "added": [],
            "book": json.loads(json.dumps(getattr(project, "book", {})
                                          or {})),
            "orders": {s.id: s.sort_order for s in project.scenes}}
    pause = plan.manifest.get("pause_after_headings", True)
    for r in plan.rows:
        if r.status not in (ST_CHANGED, ST_CONFLICT) or not r.apply:
            continue
        sc = scenes.get(r.scene_id)
        if sc is None:
            continue
        snap["texts"][sc.id] = {
            "text": sc.text,
            "narration_blocks": json.loads(json.dumps(
                getattr(sc, "narration_blocks", []) or [])),
            "editor_mode": getattr(sc, "editor_mode", None)}
        sc.text = r.new_text
        sc.narration_blocks = [b.to_dict() for b in
                               detector.detect(r.new_text)]
        sc.editor_mode = "blocks"
    # New scenes: placed after their predecessor; later scenes move down.
    new_rows = [r for r in plan.rows if r.status == ST_NEW and r.apply]
    names = {s.name for s in project.scenes}
    created: Dict[int, Any] = {}
    for r in new_rows:
        made = build_scenes([r.chapter], pause_after_headings=pause,
                            existing_names=names)
        if not made:
            continue
        s = made[0]
        s.name = r.chapter.title if r.chapter.title not in names \
            else s.name
        names.add(s.name)
        created[id(r)] = s
    if created:
        order = sorted(project.scenes, key=lambda s: s.sort_order)
        for r in new_rows:
            s = created.get(id(r))
            if s is None:
                continue
            idx = next((i + 1 for i, x in enumerate(order)
                        if x.id == r.after_scene_id), 0) \
                if r.after_scene_id else 0
            order.insert(idx, s)
            r.scene_id = s.id
        for i, s in enumerate(order):
            s.sort_order = i
        for s in created.values():
            project.add_scene(s)
            snap["added"].append(s.id)
    # Refresh the manifest (missing rows stay, so a later re-import can
    # still find them).
    old_rows = {x.get("scene_id"): x for x in plan.manifest["chapters"]
                if x.get("scene_id")}
    rows = []
    for r in plan.rows:
        if r.status == ST_MISSING or (r.status == ST_NEW and not r.apply):
            continue
        took = r.apply and r.status in (ST_CHANGED, ST_CONFLICT, ST_NEW)
        if took or r.status == ST_SKIPPED:
            sha = sha256_text(r.new_text) if r.new_text else ""
        elif r.status == ST_CONFLICT:
            # Not taken: the next re-import still sees the book change.
            sha = (old_rows.get(r.scene_id) or {}).get("text_sha256", "")
        else:
            sha = sha256_text(r.new_text)
        rows.append({"name": r.name, "from_heading": chapter_key(r.chapter)
                     if r.chapter else "",
                     "headings": chapter_headings(r.chapter)
                     if r.chapter else [], "scene_id": r.scene_id,
                     "skip": r.status == ST_SKIPPED, "text_sha256": sha})
    for r in plan.rows:
        if r.status == ST_MISSING:
            old = next((x for x in plan.manifest["chapters"]
                        if x.get("scene_id") == r.scene_id), None)
            if old is not None:
                rows.append(dict(old))
    project.book = {
        "version": MANIFEST_VERSION,
        "source": os.path.basename(plan.source_path),
        "source_path": plan.source_path,
        "source_sha256": plan.source_sha256,
        "pause_after_headings": pause,
        "cleanups": list(plan.manifest.get("cleanups") or []),
        "chapters": rows}
    return snap


def undo_reimport(project, snap: Dict[str, Any]) -> None:
    added = set(snap.get("added") or [])
    project.scenes = [s for s in project.scenes if s.id not in added]
    for s in project.scenes:
        old = (snap.get("texts") or {}).get(s.id)
        if old is not None:
            s.text = old["text"]
            s.narration_blocks = old["narration_blocks"]
            s.editor_mode = old["editor_mode"]
        if s.id in (snap.get("orders") or {}):
            s.sort_order = snap["orders"][s.id]
    project.book = snap.get("book") or {}
