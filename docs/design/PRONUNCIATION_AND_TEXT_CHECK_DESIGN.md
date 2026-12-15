# Pronunciation dictionary and text check — design (proposal)

Status: **built** (§4) — **approved with changes** (2026-12-15, user: use it at the
entry, no after-the-fact tracking; highlight the findings in the scene
editor and fix them in the block, where sentences / blocks can still be
regenerated). Order agreed with the user:
dictionary → text check → Book Import B4 → B5 → stereo music.

Constraints that shape this design:
- The book file is never edited; pronunciation fixes go through the
  dictionary (user decision, earlier).
- Presets first: named packs and one-click fixes; typing a "say as"
  spelling is the fine-tune.
- Batch needs extra care: the dictionary must act in **one** place that
  single, Long and batch generation all pass through, with no change to
  how the batch queues jobs.

## 1. Pronunciation dictionary

### 1.1 Entries

| Field | Meaning |
|---|---|
| Word | what is in the text: `ACX`, `Dr.`, `Kovács`, `iPhone` |
| Say as | how it should be read: `á-cé-iksz`, `doktor`, `Kovács` (stress), `ájfón` |
| Match | **Word start** (default — keeps Hungarian suffixes: `ACX-et` → `á-cé-ikszet`), **Whole word**, **Exact case** |
| Note | optional |

Applied only to spoken text — never inside `{tokens}` or `[tags]`.
Longest match first; one pass (a replacement is never replaced again).

### 1.2 Where entries live

- **Project dictionary** (`Project.pronunciation`, saved with the
  project) — names and words of this book.
- **My dictionary** (`APP_ROOT/presets/pronunciation.json`) — words
  you want in every project.
- **Packs** (built-in, switch on per project, preset-first):
  - *Common abbreviations* — `pl.` → például, `stb.` → és a többi, `kb.`
    → körülbelül, `ill.` → illetve, `dr.` → doktor, `ún.` → úgynevezett …
  - *Symbols* — `%` → százalék, `&` → és, `§` → paragrafus, `€` → euró,
    `°C` → fok Celsius …
  - *Units* — `km` → kilométer, `kg` → kilogramm, `perc`, `mp` →
    másodperc …
  Project beats My dictionary beats packs.

### 1.3 Where it acts (one place)

`Engine.set_pronunciation(entries)` — MainWindow sends the merged list
when a project opens and whenever it changes. The engine applies it in
`_execute_generation` right before the prompt is built, so single, Long
and batch generation are covered by the same code; the batch queue and
`BatchJob` are not touched. The Scene text is never changed.

The History entry records the dictionary-applied text next to the
original (`spoken_text`) so a result can always be explained.

### 1.4 UI

- Project → **Pronunciation Dictionary…**: three tabs (This project ·
  My dictionary · Packs). Table: Word · Say as · Match · ▶ · Note.
  ▶ generates a 2-second *preview* sample of the word in a short
  sentence (same preview path as the setup wizard: no History, no Scene).
  Packs are cards with on/off and a "show words" list.
- Editor: right-click a word → **Add to pronunciation dictionary…**
  (word prefilled, Say as focused, ▶ to test).
- Text check findings (§2) offer **Add to dictionary** as their fix.

### 1.5 Existing audio (decided)

Nothing is tracked after the fact: a dictionary change acts on the next
generation only. Audio that already exists is neither marked nor made
stale ("utólag már ne okozzunk magunknak fejfájást"). The place to act
is the entry (import, the editor before generation) — §2.

## 2. Text check

### 2.1 What it finds

| Check | Example | Fix offered |
|---|---|---|
| Numbers in digits | `1984`, `3,5`, `12:30` | Add to dictionary · Show in text |
| Abbreviations not in any dictionary | `vö.`, `Kft.` | Add to dictionary (suggested reading) |
| Roman numerals | `XIV. Lajos`, `II. rész` | Add to dictionary |
| Symbols | `%`, `&`, `/`, `+` | Switch on the Symbols pack |
| ALL CAPS words | `NASA`, `FONTOS` | Add to dictionary (spell out / read as word) |
| URL, e-mail | `www…`, `…@…` | Show in text |
| Very long sentence | > 400 characters without `.!?` | Show in text (risk of runaway generation) |
| Unknown `{token}` | `{longpause}` | Show in text |
| Characters the model may misread | emoji, `→`, `…` runs, odd quotes | Show in text |
| Empty block / block without text | — | Show in text |

Each finding: scene, block, a short quote with the word highlighted, and
the fixes. *Show in text* jumps to the place in the editor (for the user
to decide — the app never edits the text itself). *Ignore* hides one
finding; *Ignore this word* hides it everywhere in the project.

### 2.2 When and where it runs (decided: at the entry)

- **In the scene editor**: findings are underlined in the text (wavy
  amber underline; dictionary words get a dotted underline whose tooltip
  says how they will be read). Hover = what is wrong. Right-click on a
  finding = the fixes:
  - *Replace with …* (the suggested reading, e.g. `%` → `százalék`) —
    edits the block's text in the editor like typing would (Ctrl+Z
    undoes it); the block then needs regenerating like any edited block;
  - *Add to pronunciation dictionary…* — the text stays as it is;
  - *Ignore this word in the project*.
  A count in the editor toolbar ("⚠ 7") jumps to the next finding.
- **After Book Import**: the last step shows the count per scene ("12
  findings in 4 scenes — open the first scene").
- **Generate All Scenes pre-flight**: one line with the count; it never
  blocks the run.
- The app never changes the text by itself, and the book file is never
  touched.

### 2.3 Presets

Check level cards: **Essential** (numbers, abbreviations, unknown
tokens, long sentences — default) · **Thorough** (everything above) ·
**Custom** (Fine-tune: tick the checks).

## 3. Build order

1. `engine/pronunciation.py` (pure: entries, packs, matching with
   Hungarian suffixes, apply, merge) + tests.
2. Engine hook + `spoken_text` in History + MainWindow sync.
3. Dictionary dialog, editor context menu, preview ▶.
4. `engine/text_check.py` (pure) + tests on the *Atomi szokások* text.
5. Editor highlights + right-click fixes + toolbar count; pre-flight
   line and Book Import count.
6. Real-data check on the book, screenshots, docs, related tests,
   commit.

## 4. Implementation record (2026-12-15)

- `engine/pronunciation.py` — entries, packs (abbreviations, symbols,
  units), `Dictionary` (`hits`, `apply`), project settings
  (`Project.pronunciation`: entries, packs, ignore, check_level), My
  dictionary (`presets/pronunciation.json`), Hungarian number / ordinal
  words, Roman numerals, letter spelling.
- `engine/engine.py` — `set_pronunciation(entries)`; `_execute_generation`
  applies it to the request text before `PromptData` (single, Long,
  batch, previews). `GenerationResult.prompt` stays the request text
  (content identity, P3.45.8); `GenerationResult.spoken_text` holds the
  applied text when it differs.
- `engine/text_check.py` — `check_text`, `dictionary_marks`,
  `check_scenes`, `summary_line`; levels Essential / Thorough.
- `ui/panels/narration_editor.py` — underlines (wave = finding, dotted =
  dictionary word) merged into the editor's extra selections, tooltips,
  `⚠ N` toolbar button (next finding), right-click fixes (Write …,
  Add to dictionary…, switch on pack, Ignore); signals
  `dictionary_add_requested`, `pack_enable_requested`,
  `ignore_word_requested`. Off in Raw mode.
- `ui/panels/pronunciation_dialog.py` — `AddWordDialog` (▶ Listen via
  the wizard's preview path, keys `dict…`), `PronunciationDialog`.
- `ui/main_window.py` — sync on project load / switch, the checker,
  Project → Pronunciation Dictionary…, Book Import status line, Generate
  All Scenes dialog line (`SceneChainDialog.set_text_check_line`).
- Side fix: setup wizard samples are now compiled with
  `CanonicalPromptCompiler.compile_for_generate` (they were sent as raw
  text).
- Real book (*Atomi szokások*, 24 chapters): Essential finds 253 numbers,
  2 Roman numerals, 1 long list; Thorough adds 37 all-caps words and 81
  bullets. Checking the whole book takes ~0.3 s.
- Screenshots: `TEXTCHECK_editor.png`, `TEXTCHECK_add_word.png`,
  `TEXTCHECK_dictionary.png`, `TEXTCHECK_packs.png`.
- Tests: `tests/test_pronunciation_text_check.py` (40).
