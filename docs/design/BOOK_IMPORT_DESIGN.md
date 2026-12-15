# Book Import — one Scene per chapter (design)

Status: B1–B3 IMPLEMENTED (2026-12-14); B4–B5 open.
Owner request: "Adott egy hosszú szöveges fájl, egy könyv. Ezt … lehetne
sessionökre bontani, nagyobb fejezetenként? És ezt az egészet importálni
az applikációba?"

## 1. Goal

Import a whole book into a Project in one step: one Scene per chapter, in
reading order, with Narration Blocks detected, ready for
**Generate All Scenes** (P3.49 chain).

The old YAML in the app was the Batch queue save/load (a job list with
prompts). It never created Scenes, so it is not the basis here; the
optional `book.yaml` manifest in §6 takes over its "repeatable config"
role.

## 2. Concrete case: *Atomi szokások* (audiobook edition)

Source: `F:\KONYVEK\Atomi szokasok\atomi_szokasok_hangoskonyv_vegso_audit.md`
(413 KB, 2522 lines). Prepared for narration: clean prose, no tables, no
lists apart from a few "•" summary lines, no `{tokens}`, headings end with
a full stop, numbers already written out where they matter.

Structure seen in the file:

| Markdown | Meaning | Example |
|---|---|---|
| `#` | chapter / top section | `# Első fejezet.`, `# Bevezetés.`, `# Függelék.` |
| `##` right after a chapter `#` | chapter title | `## Az atomi szokások meglepő ereje.` |
| `##` inside a chapter | subsection | `## Szokáspontozás.` |
| short `##` just before a `#` | part heading (belongs to the NEXT chapter) | `## Az első törvény: tedd nyilvánvalóvá!` |
| `###` | definition heading (front matter) | `### Atomi.` |

Prototype run (scratch script using the app's own `HeuristicBlockDetector`,
`NarrationSplitter` and `estimate_speech_seconds`):

| # | Scene | chars | blocks | parts | min |
|---|---|---:|---:|---:|---:|
| 01 | Atomi szokások (front matter) | 281 | 5 | 5 | 0.3 |
| 02 | Bevezetés | 18 124 | 56 | 81 | 20.1 |
| 03 | Első fejezet – Az atomi szokások meglepő ereje | 27 001 | 90 | 120 | 30.0 |
| 04 | Második fejezet – Hogyan alakítják a szokásaid az identitásodat … | 22 193 | 76 | 100 | 24.7 |
| … | (Harmadik … Huszadik fejezet) | 9–22 k | 28–82 | 42–97 | 10–24 |
| 23 | Záró gondolatok | 4 863 | 16 | 22 | 5.4 |
| 24 | Függelék | 10 691 | 34 | 41 | 11.9 |
| | **Total: 24 Scenes** | **377 957** | | **1 688** | **≈ 7.0 h** |

Part headings landed correctly at the start of the next chapter
("Első rész: az alapok." → Első fejezet; "Az első törvény…" → Negyedik
fejezet; "Haladó taktikák…" → Tizennyolcadik fejezet). The long
"A négy törvény gyakorlati összefoglalása" section stays at the end of
Tizenhetedik fejezet, where it belongs.

Generation estimate at the measured GPU speed (RTF ≈ 1.85): ≈ 13 hours.
The chain can be stopped and resumed, so this is workable as an
overnight run in two or three sessions.

Note: the front matter (definitions of "Atomi" / "Szokás") already uses
the fix for the reported `{long_pause}` problem (punctuation, numbers as
words), so it should read cleanly.

## 3. Chapter detection rules

1. A level-1 heading starts a new Scene.
2. Scene name: `NN – <H1>`; when the H1 is a generic "… fejezet" /
   "Chapter N" and the next heading is an H2, append it:
   `03 – Első fejezet – Az atomi szokások meglepő ereje`.
3. A level-2 heading whose own body is short (< 200 chars) and which is
   directly followed by an H1 is a **part heading**: it opens the next
   Scene, not the end of the previous one.
4. Text before the first heading becomes its own Scene only if it is not
   empty (the prototype produced an empty Scene 00 — skip it).
5. Very short Scenes (< ~1 minute, e.g. the 281-char front matter) are
   offered for merging with the next Scene in the preview (default:
   merge).
6. Heading lines are kept in the Scene text and read aloud, without the
   `#`. Optional (default on): insert `{long_pause}` after each heading so
   the chapter title is followed by a clear pause.
7. Plain text (`.txt`) without Markdown: fall back to line patterns —
   "N. fejezet", "Első fejezet", "I. RÉSZ", "Chapter N", a Roman numeral on
   its own line, short all-caps lines.

## 4. Text clean-up (optional, for unprepared sources)

Not needed for this book; needed for PDF/EPUB extracts:
- join hard-wrapped lines into paragraphs;
- undo end-of-line hyphenation (`fejle-\nsztés`);
- drop page numbers and repeated running heads;
- normalise quotes and dashes.
Every clean-up is shown in the preview and can be switched off.

## 5. UI

File → **Import Book…** (`.md`, `.txt`; `.docx` and `.epub` later):

1. Pick the file; choose *new Project* (default, named after the book) or
   *current Project* (Scenes appended after the last one).
2. **Preview dialog** — one row per Scene: name (editable), chars,
   estimated minutes, parts; actions Merge with next, Split here,
   Skip; total duration and estimated generation time at the bottom.
3. Import: Scenes created with `sort_order`, `editor_mode = blocks`,
   Narration Blocks auto-detected, the Project's default voice, status
   `draft`. One Project save at the end.
4. Afterwards the sidebar shows the Scenes; **Generate All Scenes** runs
   the book.

## 6. `book.yaml` manifest (optional)

Saved next to the Project (and loadable at import) so the split is
repeatable and editable outside the app:

```yaml
source: atomi_szokasok_hangoskonyv_vegso_audit.md
source_sha256: <hash>
scenes:
  - name: "01 – Bevezetés"
    from_heading: "Atomi szokások."     # first heading of the Scene
    voice: null                         # null = Project default
  - name: "03 – Első fejezet – Az atomi szokások meglepő ereje"
    from_heading: "Első rész: az alapok."
```

Re-import with a changed source: Scenes whose text is unchanged keep
their audio; changed Scenes are updated through the normal text-change
path (content identity, P3.45.8), so stale audio is never combined.

## 7. Implementation plan

| Step | Content |
|---|---|
| B1 | `engine/book_import.py`: parse Markdown/plain text → `BookChapter` list (rules §3), pure, unit-tested on a trimmed copy of this book's structure |
| B2 | Preview dialog (merge / split / skip / rename, totals) |
| B3 | Scene creation in the Project (one save; undo = delete the new Scenes) |
| B4 | `book.yaml` save/load and re-import |
| B5 | `.docx` (heading styles) and `.epub` (one XHTML per chapter) sources; clean-up options §4 |

## 8. Tests

- Parser: the §2 table reproduced on a fixture with the same heading
  pattern (part headings, front matter, appendix).
- Empty preamble → no Scene; short Scene merge default.
- Plain-text fallback patterns.
- Import creates N Scenes in order, blocks detected, Project saved once;
  nothing generated.

## 9. Implementation record (2026-12-14, B1–B3)

- `engine/book_import.py`: `parse_book`, `chapter_text`, `book_title`,
  `merge_short_chapters`, `merge_with_next`, `split_chapter`,
  `scene_names`, `build_scenes`, `read_book_file` (UTF-8, cp1250
  fallback). Whitelisted for UI import (architecture manifest Tier 1).
- Rule refinement found on the real book: a part heading's body must be
  empty or ONE short, non-bulleted line. A short bulleted chapter
  summary ("A fejezet összefoglalása. • …") right before the next
  chapter stays with its own chapter (it was moved before the fix).
- `ui/panels/book_import_dialog.py`: preview with include checkbox,
  editable names, Merge with next, Split at heading…, Reset, totals and
  generation estimate. New Project name defaults to the book's first
  H1. Screenshot: `BOOK_IMPORT_preview.png`.
- File → Import Book…; `MainWindow.import_book_chapters` creates the
  Scenes (Narration Blocks mode, detected blocks, current voice),
  saves the Project once, opens a new Project or appends to the
  current one without switching the active Scene.
- Decisions taken with the proposed defaults: front matter merged
  into Bevezetés, `{long_pause}` after headings (option), long
  chapters stay one Scene.
- Real-book check (offscreen app): 23 Scenes, 1 save, 0.16 s import;
  Első fejezet = 89 blocks, 119 parts, longest prompt 395 chars.
- Tests: `tests/test_book_import.py` (19).

## 10. Open points

- B4 `book.yaml` manifest and re-import; B5 `.docx` / `.epub` sources
  and the clean-up options (§4).

## 10. Implementation record (2026-12-15, B4)

- `engine/book_manifest.py` (pure): `make_manifest`, `to_yaml` /
  `from_yaml` (own reader/writer for this shape — PyYAML is not a
  runtime dependency; strings are JSON-quoted, valid YAML),
  `write_manifest` / `read_manifest`, `resplit`, `plan_reimport`,
  `apply_reimport`, `undo_reimport`.
- Each chapter row stores `from_heading`, all its `headings` (a merged
  chapter has several — without them a merged-away heading looked like
  a new chapter on the real book), `scene_id`, `skip` and `text_sha256`
  (the scene text at import).
- `text_sha256` separates a change in the book from an edit made in the
  app: book unchanged → the scene is left alone even if edited (e.g. a
  text check fix); book changed, scene not edited → replaced (ticked);
  both changed → **conflict**, unticked by default; an untaken conflict
  keeps its old hash so the next re-import still reports it.
- A saved chapter whose start is gone is reported ("not found") and its
  scene is kept; nothing is ever deleted. New chapters become scenes
  right after their predecessor. Changed scenes get freshly detected
  blocks; their old audio no longer matches the content identity, so it
  is not combined.
- Stored in `Project.book` and written as `book.yaml` in the project
  folder (`ProjectManager.project_dir`). Written on Import Book when the
  project holds only this book.
- UI: File → Re-import Book… (`ui/panels/book_reimport_dialog.py`):
  table with ticks, "Show only what changes", summary; Apply; Undo in
  the result message. Refused while generating or during Generate All
  Scenes. A project without a saved split can load a `book.yaml`.
- Real book (*Atomi szokások*): same source → 22 unchanged, 1 skipped;
  one edited chapter + one inserted chapter → 1 changed, 1 new; apply
  then undo restores the project exactly.
- Screenshot `BOOK_B4_reimport.png`. Tests `tests/test_book_manifest.py`
  (8).

## 11. Implementation record (2026-12-15, B5)

- `engine/book_sources.py` (pure, no new dependency — `zipfile`, `xml`,
  `html.parser`): `load_book(path)` → `BookSource(text, kind, notes,
  title)`; every source becomes Markdown for `parse_book`.
  - `.docx`: heading styles via `styles.xml` (English base name
    "heading N" / "Title", `basedOn` chains, `outlineLvl`), so localised
    styles such as "Cmsor1" work; list paragraphs → "• "; tabs, breaks,
    footnote marks handled; title from `docProps/core.xml`.
  - `.epub`: spine order from the OPF, `nav` documents skipped,
    `h1`–`h6` (top level shifted to 1); footnote numbers inside internal
    links / `sup` dropped; title from `dc:title`.
  - Chapter lines: converted books (e.g. calibre/PDF-derived EPUBs)
    have no heading tags for chapters and split a chapter over several
    files. Lines such as "– 2. FEJEZET –", "ELSŐ RÉSZ", "Bevezetés",
    "Chapter 3" become headings, the ALL-CAPS lines after them the
    title (sentence case); a part line + title becomes a part heading.
    The source's own headings go below them. The real EPUB's table of
    contents was unusable (PDF page labels), so the TOC is not used.
- Clean-up (`CLEANUPS`, preview shows each count, each switchable):
  page numbers + running heads (a capitalised short line repeated 8+
  times — fewer repeats were table rows in the real book), end-of-line
  hyphenation (not "kis- és"), hard-wrapped lines (on by default only
  when the text looks hard-wrapped), quotes and dashes (on by default
  only for non-Markdown sources).
- The manifest stores `cleanups`; Re-import uses the same conversion
  and clean-ups.
- Real data: the *Atomi szokások* EPUB → 20 numbered chapters +
  Bevezetés, Függelék, Köszönetnyilvánítás with their real titles,
  0.12 s. The Markdown book re-wrapped at 68 columns with page numbers
  and running heads → after clean-up word-for-word identical to the
  original (52 776 words), same 23 chapters.
- Screenshots `BOOK_B5_import_txt.png`, `BOOK_B5_import_epub.png`.
  Tests `tests/test_book_sources.py` (14).
