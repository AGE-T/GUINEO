# Project setup wizard — design (proposal, not built)

Status: **built** (2026-12-15, approved by the user with "Igen,
építsd"). The open questions of §7 were not answered; the proposals were
kept (four kinds, six styles, FRIENDLY gets a banner first). See §8.

## 1. Why

Setting up a book today means touching four places: the voice picker, the
right panel (emotion, style, speed, pitch, delivery, then temperature,
top-p, top-k, seed), *Apply Settings to Scenes…* and Mix & Master. The
FRIENDLY tab was meant to be the easy layer over this, but it is tied to
the single active Scene and is getting stale. The wizard replaces it: one
guided pass that sets up the **whole project** from named choices.

Principle (user, 2026-12-15): **presets first**. Every step is a set of
named cards with one sentence each; exact values live only in a folded
*Fine-tune* section, and touching them shows the card as *Custom*.

## 2. Entry points

| Where | When |
|---|---|
| Book Import, last page | "Set up voices and style" button after the scenes are created (default on) |
| Project menu | *Project Setup…* — any time; opens prefilled from the project |
| Empty project | Card in the centre: "Set up this project" |
| FRIENDLY tab | Becomes a read-only summary of the project setup + *Project setup…* button. Removed in a later release once the wizard has covered it |

Refused (message, no dialog) while *Generate All Scenes* or a single
generation runs — same lock as Apply Settings (`_chain_blocks`).

## 3. Steps

The dialog is ~760 × 560, a step list on the left (done steps ticked,
any step clickable once visited), content on the right, *Back / Next* at
the bottom. *Skip* is allowed on every step but 2; a skipped step changes
nothing.

### Step 1 — What are you making?

Four cards. The choice only sets defaults for the later steps (all of
them can still be changed there).

| Card | Reading style | Dynamics | Loudness | Tone |
|---|---|---|---|---|
| **Audiobook** — one narrator, long chapters | Calm narrator | Natural | Audiobook (ACX) | Natural |
| **Drama** — several characters with their own voices | Lively storyteller | Dramatic | Audiobook (ACX) | Natural |
| **Podcast / talk** — direct, close voice | Conversational | Even | Podcast | Clear |
| **Short story / kids** — warm and slow | Bedtime | Natural | Streaming | Warm |

Below: project name (editable) and a line with what the project already
has ("12 scenes, 4 characters found by Book Import, 3 scenes have audio").

### Step 2 — Voices

- **Narrator**: voice cards from the library (name, duration, a ▶ button
  that plays the reference). One click picks. "Add a voice…" opens the
  existing voice-cloning dialog.
- **Characters** (only if the project has any): one row per character
  with a voice combo and ▶. Default suggestion: *same as narrator*;
  characters with a voice already keep it.
- No raw ids anywhere.

### Step 3 — Reading style

Cards; each sets emotion, style, speed, pitch, delivery **and** the
generation freedom (the existing FRIENDLY *AI Freedom* levels):

| Card | One-line note | Delivery | Speed | Emotion | Freedom |
|---|---|---|---|---|---|
| **Calm narrator** | Even, clear, easy to follow for hours | Normal | Normal | — | Focused |
| **Lively storyteller** | More colour and movement in the voice | Expressive High | Normal | — | Balanced |
| **Conversational** | Natural, like talking to the listener | Normal | Normal | — | Balanced |
| **Bedtime** | Slow, soft and warm | Expressive Low | Slow | Calm | Focused |
| **Documentary** | Factual, steady, no drama | Expressive Low | Normal | — | Strict |
| **Dramatic** | Big emotions, theatrical | Expressive High | Normal | — | Expressive |

*Fine-tune* (folded): pace, pitch, expression, emotion, AI freedom,
fixed seed on/off — the same controls as the right panel, nothing new.

### Step 4 — Listen

Generates a short sample (the first 1–2 sentences of the first scene, or
a sentence the user types) with the chosen voice and style. Two buttons
play *this style* and, for comparison, the *neighbouring* card (e.g.
Calm vs Lively). "Sounds good" → Next; "Try another style" → step 3.

- Needs the model; if it is not loaded the step says so with *Load
  model* (the existing loader) and can be skipped.
- Uses the single-generation path, **never** the batch; the sample is a
  temporary file and is not added to any Scene.

### Step 5 — Scenes

The *Apply Settings to Scenes* table, embedded and preset-first:

- Quick choice cards: **Scenes without audio** (default) · **All
  scenes** · **Choose…** (shows the table with ticks).
- Badges as today: has audio, block overrides kept, locked, no change.
- Scenes that already have audio are never regenerated; they only get
  the *settings changed after the last generation* mark.

### Step 6 — Sound and finish

- **Loudness**, **Voice tone**, **Dynamics** — the Mix & Master preset
  combos, prefilled from step 1.
- Summary of everything that will change ("Narrator → Dori · 4
  characters → 2 voices · Calm narrator on 9 of 12 scenes · Audiobook
  (ACX), Natural tone").
- **Apply** writes it all in one go and offers **Undo** (one snapshot
  across scenes, characters and Mix & Master settings).
- After applying: *Open Generate All Scenes…* opens the existing batch
  window **without starting it** (the batch keeps its own confirmation
  and checks — the wizard never starts a batch by itself).

## 4. Data and engine

- New pure module `engine/project_setup.py`:
  - `PROJECT_KINDS`, `READING_STYLES` (presets above; reading styles
    reuse the FRIENDLY *AI Freedom* table — moved into the engine so
    both use one source);
  - `plan_setup(project, choices)` → what changes per scene / character
    / master (built on `scene_settings_apply.plan_apply`);
  - `apply_setup(project, choices)` → snapshot; `undo_setup(snapshot)`.
- `Project.setup` (optional dict, written only when set): `kind`,
  `reading_style`, `narrator_voice_id`, `completed_at` — used to prefill
  the wizard and to show the FRIENDLY summary. Old projects load as
  before.
- Characters: `Character.voice_profile_id` is set; scenes keep their
  narration blocks and block-level overrides untouched.
- Mix & Master: `Project.mix["master"]` gets the loudness preset, tone and
  dynamics through the existing helpers (`apply_preset`, `tone_eq`,
  `dynamics_value`).

## 5. Safety

- Never touches text, block overrides, generated audio or music.
- Refused during any generation; the batch's Scene stays locked.
- One undo for the whole apply; the project is saved after apply / undo.
- No step needs the model except *Listen*, which can be skipped.

## 6. Build order (after approval)

1. `engine/project_setup.py` + tests (presets, plan, apply, undo).
2. Wizard dialog, steps 1, 2, 3, 5, 6 (no model needed).
3. Step 4 *Listen* (single-generation path, temp file).
4. Entry points: Project menu, Book Import last page, empty project.
5. FRIENDLY tab → summary + button.
6. Real-data check on FUZES and S01, screenshots, docs, related tests.

## 7. Open questions for the user

1. Are the four project kinds (Audiobook, Drama, Podcast, Short story)
   the right set, or should step 1 be dropped and step 3 carry it?
2. Reading styles: are these six cards right (names, how many)?
3. FRIENDLY tab: summary + button now and removal later, or remove it
   right away?

## 8. Implementation record (2026-12-15)

- `engine/project_setup.py` (pure, whitelisted Tier 1): `PROJECT_KINDS`,
  `READING_STYLES`, `FREEDOM_LEVELS` (the FRIENDLY *AI Freedom* table),
  `SetupChoices`, `choices_from_project` (prefill: last wizard run, then
  the project's Mix & Master values, narrator from the active / first
  Scene with a voice), `plan_setup`, `apply_setup`, `undo_setup`,
  `summary`, `project_summary`.
  - Scenes get voice, delivery fields and temperature / top_p / top_k
    only; max tokens, silence and seed are kept. Scenes with audio get
    `settings_changed_at`. The undo snapshot reuses the Apply Settings
    format plus characters, `Project.mix` and `Project.setup`.
- `Project.setup` (dict, written only when set).
- `GenerationRequest.preview` / `GenerationResult.preview`: a Listen
  sample is generated through the normal single path but is **not**
  stored in History, and MainWindow returns before registering it on any
  Scene (also on failure, so no Scene status changes). The file is
  `outputs/_setup_sample_<style>_<n>.wav` and is deleted when the wizard
  closes.
- `ui/panels/setup_wizard_dialog.py`: step list + pages as designed;
  card groups everywhere, Fine-tune folded on the style step (pace,
  pitch — Low / Normal / High, the engine's only values — expression,
  emotion, AI freedom), Listen cards play on click, scenes step with the
  three cards and a badge table, finish step with the three Mix & Master
  combos, summary, Apply → Undo / *Open Generate All Scenes…* / Close.
- Entry points: Project → *Setup Wizard…*; the FRIENDLY tab's new banner
  (project summary + *Setup wizard…*; the per-Scene FRIENDLY controls
  stay below it until FRIENDLY is retired); Book Import's new option
  *Set up voices and style after the import* (default on). The
  empty-project card was **not** built (the app has no empty-project
  view to host it).
- Refused while Generate All Scenes, a batch or a single generation
  runs; the batch's Scene is locked. *Open Generate All Scenes…* closes
  the wizard and opens the existing pre-flight dialog — nothing starts
  without its confirmation.
- After apply / undo MainWindow saves, reloads the active Scene into the
  right panel, refreshes Mix & Master if open, the sidebar voice icons,
  the editor's character list and the banner.
- Screenshots: `WIZARD_1_kind.png` … `WIZARD_6_done.png` (FUZES).
- Tests: `tests/test_project_setup.py` (17).

## One window, and projects that are already set up (2026-12-22)

* *Project setup* has two pages: **Guided setup** (these steps) and
  **Copy from a scene** (SCENE_SETTINGS_APPLY_DESIGN.md). While one has a
  change that can still be undone, the other is off. While audio is
  generated only the copy page works.
* Start values are what the target Scenes and Mix & Master use now. Target
  = Scenes without audio, or all when every Scene has audio. Where they
  differ or are fine-tuned the choice is **Keep as it is** (`KEEP`), which
  writes nothing. Walking through without picking anything changes nothing
  and the last button says *Close*.
* The last page lists what Apply will change. Mix & Master values are
  written one by one, only the ones that differ.
* Before: Scenes with audio were skipped without a word, while the Mix &
  Master settings were overwritten.

## Update 2026-12-22: FRIENDLY is retired

The right panel is one view without tabs (`ui/panels/right_panel.py`,
`ControlsView`). It keeps the project summary with *Project setup…*, the
voice card with its warning, and the AI freedom levels (this document's
`FREEDOM_LEVELS`). Every value has one widget, so the FRIENDLY ↔ ADVANCED
synchronisation is gone. The raw sampling values are folded under
*Fine-tune*.
