# GUINEO

<p align="center">
  <img src="assets/brand/guineo_logo.png" alt="GUINEO logo" width="180"/>
</p>

**GUINEO** is a portable desktop application for local speech synthesis, built
on the Higgs TTS 3 (Higgs Audio V3) model from Boson AI. All processing
happens on your machine — no cloud, no telemetry.

![The GUINEO main window](docs/screenshots/guineo-main-window.png)

[🇭🇺 Magyar dokumentáció](README_HU.md) ·
[GitHub repository](https://github.com/AGE-T/GUINEO) ·
[Releases](https://github.com/AGE-T/GUINEO/releases) ·
[**☕ Support**](#support)

<table align="center">
<tr><td align="center">

<h3>☕ Do you like GUINEO?</h3>

If you find this project helpful and want to support my work, feel free to buy me a coffee!

<a href="https://revolut.me/hojsz?currency=EUR&amp;amount=500&amp;note=5eur"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee%20%285%20%E2%82%AC%29-0666EB?style=for-the-badge&amp;logo=revolut&amp;logoColor=white" alt="Revolut" height="42"/></a>
&nbsp;
<a href="https://ko-fi.com/thomashoysgameaudio"><img src="https://img.shields.io/badge/Support%20me%20on%20Ko--fi-FF5E5B?style=for-the-badge&amp;logo=kofi&amp;logoColor=white" alt="Ko-fi" height="42"/></a>

<sub>Revolut opens with 5 € filled in and you can change the amount. No Revolut account needed: a bank card, Apple Pay or Google Pay works too.</sub>

</td></tr>
</table>

---

<a id="english"></a>

<a id="whats-new"></a>
## What's new in P3.52

- **Installer.** `GUINEO_P3.52_Setup.exe` installs GUINEO without
  administrator rights and brings its own Python 3.11; the first start
  downloads the speech engine and the model.
- **Native speech engine only.** Generation runs in audio.cpp (C++),
  about 6–7× faster than before; PyTorch is no longer installed or used.
  An NVIDIA GPU is required.
- **Audio processing in C.** Chapter renders are 5–6× faster with the
  same sound.
- **`GUINEO.exe`** starts the app without a console window, and a start
  takes a few seconds when nothing has changed.
- **Mix & Master.** One window for new and existing audio, *Render all*,
  playback without a render, stereo music, your own presets.
- **Projects.** Setup Wizard, Pronunciation dictionary, import of `.docx`
  and `.epub` books, continuing a stopped *Generate All Scenes*, and locks
  on whatever would conflict with a running generation.

Older release notes: every phase has its full implementation record under
`docs/design/` and the dated history in `DEVELOPMENT_LOG.txt`; the
[release history](#release-history) table summarises the recent phases.

## Contents

1. [What's new in P3.52](#whats-new)
2. [What is GUINEO?](#what-is-guineo)
3. [Installation](#installation)
4. [Updating](#updating)
5. [Hardware requirements](#hardware-requirements)
6. [Getting started — a quick tour](#getting-started)
7. [The workspace at a glance](#the-workspace-at-a-glance)
8. [Projects](#projects)
9. [Importing a book](#book-import)
10. [Scenes](#scenes)
11. [Characters](#characters)
12. [Voice Profiles](#voice-profiles)
13. [Narration Blocks and editor modes](#narration-blocks)
14. [Control panel](#control-panel)
15. [Project setup](#project-setup)
16. [Pronunciation and text check](#pronunciation)
17. [Generating speech](#generating-speech)
18. [Long Generation](#long-generation)
19. [Generate All Scenes](#generate-all-scenes)
20. [Batch Generation — two workflows, one system](#batch-generation-en)
21. [Versions and the Scene audio composition](#audio-composition)
22. [STALE — the outdated output](#stale-en)
23. [Project Assembly](#project-assembly)
24. [Mix & Master — music, mastering, audiobook export](#mix-and-master)
25. [Exporting](#exporting)
26. [History](#history)
27. [Recents and Context Lists](#recents-en)
28. [Themes, fullscreen, volume](#themes)
29. [The model and supported languages](#the-model-en)
30. [Generation anomaly detection](#anomaly-detection)
31. [Error handling and path safety](#error-handling)
32. [Persistence — what survives a restart?](#persistence)
33. [Keyboard shortcuts](#keyboard-shortcuts)
34. [Menus](#menus)
35. [Settings](#settings)
36. [Version and build information](#version-info)
37. [Release history](#release-history)
38. [Higgs TTS 3 Licensing](#higgs-licensing)
39. [Troubleshooting](#troubleshooting)
40. [For developers — repository and tests](#for-developers)

<a id="what-is-guineo"></a>
## What is GUINEO?

GUINEO is a **portable, local-first desktop application for speech
synthesis** on Windows. It is built on the **Higgs TTS 3** (also known as
Higgs Audio V3) open-weight 4-billion-parameter audio language model from
Boson AI, running on your own NVIDIA GPU. The application:

- organises your text into **Projects, Scenes and Narration Blocks**,
- manages **Characters**, each with its own voice and colour identity,
- performs **zero-shot voice cloning** from short reference clips
  (Voice Profiles),
- automatically splits and **batch-generates long texts**,
- **imports whole books** (`.md`, `.txt`, `.docx`, `.epub`), one Scene per
  chapter,
- keeps every scene's audio in a **versioned, fully traceable provenance
  system**, and
- **mixes and masters** the result with music, and exports it as an M4B
  audiobook, ACX-ready MP3s or a single file.

All processing is local: no cloud, no telemetry — generated files stay on
your disk. The application downloads the model weights (~9 GB) once on
first run and works offline afterwards.

<a id="installation"></a>
## Installation

**Requirements:** Windows 10/11 (64-bit), an NVIDIA GPU (GTX 16xx, RTX 20xx
or newer) with driver 580 or newer, about 12 GB of free disk space, and an
internet connection for the first run.

### With the installer (recommended)

1. Download `GUINEO_P3.52_Setup.exe` from the
   [Releases page](https://github.com/AGE-T/GUINEO/releases) and run it. It
   is not signed, so Windows may show “Windows protected your PC”: choose
   *More info → Run anyway*. No administrator rights and no separate Python
   are needed.
2. Start GUINEO from the Start menu. The first start downloads the rest.

A newer installer can be run over the installed version. Uninstalling
(*Windows Settings → Apps*) removes the program, the speech engine and the
model, and keeps your projects, voices, recordings, presets and settings.

### From the ZIP

1. Download `GUINEO_P3.52_current.zip` (and its `.sha256` checksum file)
   from the same page or the `releases/` folder of the
   [GitHub repository](https://github.com/AGE-T/GUINEO) and extract it to any
   location (e.g. `C:\GUINEO`).
2. Install **Python 3.11** (exactly this version) from
   [python.org](https://www.python.org/downloads/release/python-3119/) —
   tick “Add Python to PATH” during installation.
3. Double-click **`GUINEO.exe`** (or `launch.bat`, which does the same in a
   console window). The exe must stay in the GUINEO folder; for the desktop,
   create a shortcut to it. It is not signed, so Windows may ask once.

The first run performs the entire setup automatically:

- it creates a private virtual environment (`venv\`),
- installs PySide6 and the few other Python packages,
- downloads the speech engine and the Higgs TTS 3 model (9.3 GB, one-time), and
- starts the GUINEO window.

**The first download takes time** (10–60 minutes depending on your
connection) but is **resumable** — if it is interrupted, simply run
`launch.bat` again. Every subsequent start is fast and needs no internet:
while nothing has changed, the package checks are skipped. `launch.bat --full`
runs them all again.

If `launch.bat` reports that Python was not found (ZIP only), install version 3.11
from the link above and make sure “Add Python to PATH” is ticked.

<a id="updating"></a>
## Updating

To update to a new version **without losing your data**:

If you used the installer, close GUINEO and run the new installer. With the
ZIP:

1. Download the new release ZIP (`GUINEO_<version>_current.zip`) **and its
   checksum file** (`GUINEO_<version>_current.zip.sha256`) from the
   repository's `releases/` folder on [GitHub](https://github.com/AGE-T/GUINEO).
   Do not rename them.
2. Place both in the GUINEO folder (next to `SpeechStudio.py`).
3. Close GUINEO if it is running.
4. Run **`update.bat`**.

The updater (`tools\guineo_update.py`, started by `update.bat`):

- verifies the ZIP's SHA-256 checksum and refuses a damaged or unknown file;
- installs the **complete** release, including icons, fonts and other
  assets, and removes program files the new version no longer ships;
- keeps a verified backup of every replaced or removed file in
  `_update_backups\` (the last 3 updates) and restores it automatically if
  anything goes wrong.

All personal data is preserved: `settings\`, `voices\`, `projects\`,
`outputs\`, `presets\`, `logs\`, `models\` and the `venv\`.

**Updating from P3.46.1 or older (once):** the old `update.bat` cannot
install the new format. Close GUINEO and extract the new ZIP over the
GUINEO folder once, replacing the files (the ZIP contains no data
folders). From then on, use `update.bat`.

**Never delete the whole folder and re-extract** — always use `update.bat`.

<a id="hardware-requirements"></a>
## Hardware requirements

| Level | Requirement |
|---|---|
| **Minimum** | Windows 10/11 64-bit, an NVIDIA GPU of the GTX 16xx / RTX 20xx generation or newer with driver 580+, ~12 GB free disk space; Python 3.11 only for the ZIP. Without such a GPU the app starts, but cannot generate speech. |
| **Recommended** | A modern NVIDIA RTX GPU with ~10 GB of free VRAM (the model uses roughly 10 GB of VRAM at bfloat16 precision). Development and testing were done on a GeForce RTX 5070. |
| **Large / long generation** | Long texts are split into many short parts, so the VRAM requirement **does not grow** with text length — the practical limits are time and disk space. The status bar and History show the measured real-time factor (RTF). |

<a id="getting-started"></a>
## Getting started

A complete round trip in five minutes:

1. **Launch** `GUINEO.exe`. On first start the application offers to load
   the model (about 10 seconds, ~10 GB of VRAM). If you skip it, it
   loads automatically when you press **Generate**.
2. **Type something** in the editor (a short Hungarian sample text is
   pre-loaded on the very first run).
3. **Pick a voice**: in the right panel under **VOICE**, pick one from the
   list or press *Browse…*, or import a reference clip (see [Voice Profiles](#voice-profiles)).
4. Press **Ctrl+Enter** (or click the orange **GENERATE** button).
5. The finished audio appears in the **waveform player** at the bottom —
   click or drag on the waveform to seek; adjust loudness with the volume
   slider.

The generated file lands in `outputs\` (24,000 Hz mono WAV). Every
generation is recorded in **History** (Ctrl+H), from which the full
settings can be restored later.

**For a whole book:** [import the manuscript](#book-import), choose the
voices in [Project setup](#project-setup), start
[Generate All Scenes](#generate-all-scenes), then finish it in
[Mix & Master](#mix-and-master).

<a id="the-workspace-at-a-glance"></a>
## The workspace at a glance

- **Left sidebar**: Projects / Scenes / History / Characters navigation,
  a RECENTS panel, context lists (ALL PROJECTS, ALL SCENES, ALL
  CHARACTERS, ALL HISTORY), and the pinned **Mix & Master** and
  **Assemble Audio** buttons at the bottom.
- **Centre**: the text editor (Plain Text / Narration Blocks / Preview
  modes) with **Generate Long** and **All Scenes** above it, and the
  waveform transport underneath.
- **Right panel**: voice, emotion, style, prosody, sound effects and
  generation settings in one view, with **GENERATE** at the bottom.
- **Top**: the official **GUINEO logo** (white wordmark) in the left
  corner, navigation menus (File, Edit, View, Project, Help),
  undo/redo, save, export, History, Voice Profiles, Assemble Audio and the
  GENERATE button.
- **Side panels**: drag the edge to make them wider; a double-click restores
  the width.
- **Bottom**: the status bar — model state, CUDA/GPU, generation state,
  active voice, measured generation time (RTF) and the version.

<a id="projects"></a>
## Projects

A **Project** is the top-level container: scenes, characters, blocks,
audio and history travel together. `Ctrl+N` creates a new one, `Ctrl+O`
opens, `Ctrl+S` saves. Projects live in the `projects\` folder
(`project.json`) and are saved automatically on scene switches and exit.
The Projects dropdown renames and deletes projects; the sidebar switches
between them quickly. The **Recents** list keeps the last five.

<a id="book-import"></a>
### Importing a book

**File → Import Book…** turns a manuscript into Scenes, one per chapter.
It reads `.md`, `.txt`, `.docx` and `.epub`.

- The preview shows the chapters before anything is created: leave some
  out, rename, merge or split them.
- Clean-up removes page numbers, joins hyphenated and hard-wrapped lines,
  and tidies the quotation marks.
- **File → Re-import Book…** compares a changed manuscript with the
  project, chapter by chapter (unchanged, changed, conflict, new, missing).
  You decide what to take over. No Scene or audio is deleted, and it can
  be undone.

<a id="scenes"></a>
## Scenes

A **Scene** is a self-contained text and audio unit inside a project —
for example a chapter, a dialogue, or one scene of a screenplay.

- **Create**: File → New Scene (`Ctrl+Shift+N`), or the Scene dropdown /
  sidebar buttons.
- **Rename**: the pencil icon next to every scene row, or the Scene menu →
  Rename Scene.
- **Order**: Scene menu → **Move Up / Move Down** (the order persists).
- **Editing**: click a scene — its text, blocks, characters and voice
  settings are all stored per scene.
- **Status** (derived from coverage, never hand-set):
  - **NOT GENERATED** — no audio yet,
  - **GENERATING** — generation is running,
  - **PARTIAL** — some blocks have audio,
  - **COMPLETE** — every expected block has audio,
  - **ERROR** — the last run failed (previously generated audio stays
    intact).

A scene's audio is generated in the **Batch Generation — Scene** window
(see below), where you can select versions, regenerate parts, and
**Combine Scene**. The scene's status and resolved output update
automatically.

**Saving / loading to a file**: File → Save Dialogue Scene / Load Dialogue
Scene (`*.scene.json`) — saves a dialogue scene to a standalone file and
loads it back into the Batch Queue window.

<a id="characters"></a>
## Characters

A **Character** is a voice personality within a project:

- **Name** — appears in the sidebar, next to blocks, in batch rows and in
  History.
- **Voice Profile** — the voice assigned to the character (may be empty).
  Assign it in Character Management or the sidebar's CHARACTERS context.
- **Colour identity** — GUINEO automatically assigns every character a
  **stable colour** (a 12-colour palette derived from the character's id),
  identical everywhere: sidebar dot, block markers, batch rows.
- **Block-level assignment** — an individual narration block can carry its
  own character in the block properties panel. Blocks without a character
  inherit the scene's global voice.

**Voice resolution** during generation:

1. A plain **Generate** uses the voice selected in the scene/control panel.
2. For **per-block generation (Generate Long)** the chain is:
   ① the block's **character's** voice → ② the speaker mapping
   (multi-speaker text) → ③ the default voice from the panel.

Lines of the form `$SPEAKER:` (an ALL-CAPS name) are recognised, and each
speaker is generated with its own reference audio.

<a id="voice-profiles"></a>
## Voice Profiles

A voice profile is a **zero-shot voice-cloning reference**: a short
(5–15 seconds, WAV) sample plus an optional transcript.

- **Voice Profiles**: `Ctrl+L` or Project → Voice Profiles — manage
  (create/import/edit/export/delete) voice profiles.
- **Import**: File → Import Voice — choose a WAV file; the profile is
  stored in `voices\` (reference + metadata).
- **Export**: File → Export Voice — move a profile to another machine.
- References longer than 30 seconds trigger a warning (5–15 s is optimal).
- Assign profiles to characters, or directly to the scene.

<a id="narration-blocks"></a>
## Narration Blocks

The central editor has three modes (switched with the radio buttons at
the top):

- **Plain Text** — a simple text area; long generation splits it
  automatically.
- **Narration Blocks** — the text can be broken into **blocks**
  (paragraph- and sentence-level heuristics). Each block can have its own
  character, overridden emotion/style, lock flag; blocks can be merged,
  split, deleted; **Re-detect** rebuilds them (locked and manually edited
  blocks are preserved). After generation, blocks carry done/generating
  badges and per-block versions. Twelve built-in templates are available
  (YouTube Intro, Product Description, and so on).
- **Preview** — a read-only, syntax-highlighted view of the final prompt
  with tokens.

With **Raw Mode** you own the prompt yourself: tokens are sent literally
(with a confirmation dialog).

### Projects, and working during generation

Click a project to select it; **Open**, a double click or Enter switches to
it. While audio is generated, a strip at the top shows the Scene, the part and
a **Stop** button. The Scene being generated is read-only, and switching
projects, deleting, assembling, rendering and exporting wait until it ends.
During *Generate All Scenes* the other Scenes are locked too. You can listen
all the time: when a new part is finished, *New part ready* loads it.

<a id="control-panel"></a>
## Control panel

The right panel is one view, top to bottom:

- **Applies to** shows what a change of emotion, style and prosody
  affects: the whole scene or the selected block. If you select a few
  words, *Make a block* turns them into a block of their own.
- **Project setup…** opens the setup wizard for the whole project.
- **VOICE**: the voice of the Scene; *Browse…* picks one with search and
  listening. A warning shows when the Scene has no voice.
- **EMOTION**: Neutral and 8 common emotions, the other 13 under *More
  emotions*. **STYLE**: Singing / Whispering / Shouting.
- **PROSODY**: five speed levels, pitch and expression.
- **INSERT AT CURSOR**: pauses and sound effects; *Use sound effects*
  switches the effects off without deleting them.
- **GENERATION**: **AI freedom** (Recommended, Strict → Wild), seed, and
  automatic playback. The raw values (temperature, top_p, top_k, max
  tokens, appended silence, normalisation) are under *Fine-tune*.
- **DETAILS**: reference audio and a live **prompt preview**.

**The token system** (the Token Guide in the Help menu provides a full
description, in Hungarian): the controls insert `<|category:tag|>` tokens
into the prompt (for example `<|emotion:fear|>`, `<|prosody:speed_slow|>`,
`<|sfx:laughter|>Haha`). Sentence-start tokens apply to the whole
sentence; inline tokens apply at the exact position; SFX tokens carry an
onomatopoeia.

<a id="project-setup"></a>
## Project setup

**Project → Project Setup…** (also at the top of the right panel) sets up a
whole project in six steps: what you are making (audiobook, drama, podcast,
short story), voices, reading style, a sample to listen to, scenes, and
sound.

![Project setup](docs/screenshots/guineo-project-setup.png)

- **Copy from a scene** gives one Scene's settings to others.
- Nothing changes until you press *Apply*, and *Undo* takes it back.
- The setup never starts the generation of your Scenes.

<a id="pronunciation"></a>
## Pronunciation and text check

**Project → Pronunciation Dictionary…** tells GUINEO how to read a word:
*word* → *read as*. Your text stays as you wrote it; only what the model
receives changes.

- Three levels, the first one wins: the project's list, your own list for
  every project, and the built-in packs (abbreviations, symbols, units; the
  packs read them in Hungarian).
- The editor underlines what is likely to be read wrongly, such as numbers
  and abbreviations. The **⚠** button above the text shows how many there
  are; right-click a word to fix or ignore it.
- Changes apply from the next generation; existing audio is not touched.

<a id="generating-speech"></a>
## Generating speech

- **Ctrl+Enter / the GENERATE button**: generates the current text in one
  call (the model loads automatically if needed).
- **Esc**: stop a running generation (finished files are kept), leave
  fullscreen, or close the search bar.
- **Replay** (Edit menu): replay the most recent audio.
- Output: **24,000 Hz mono, 32-bit float WAV** in `outputs\`, with an
  automatic timestamped name (suffixed on collision).
- The status bar shows the measured time and the real-time factor (RTF).

<a id="long-generation"></a>
## Long Generation

**Generate Long** (`Ctrl+Shift+Return`, or the editor button) is designed
for long texts:

1. The text is split into **safe parts** (a target of roughly 400
   characters at sentence boundaries), `$SPEAKER:` lines are recognised,
   and a duration estimate is shown.
2. In the **Long Narration Generator** dialog you can review the parts,
   map speakers to voices, and enable **Review before generating**
   (off by default; when enabled, the batch window opens in review mode
   and only starts once you press **GENERATE CHECKED**).
3. The parts run in sequence in the **Batch Generation — Scene** window
   (with 0.5 s of trailing silence). Closing the batch window stops the
   running batch, so do not close it accidentally while generating.
4. When the run finishes, the scene's status updates automatically
   (COMPLETE / PARTIAL / ERROR). Use **Combine Scene** to produce a
   single listenable output from the parts (see
   [Audio composition](#audio-composition)).

<a id="generate-all-scenes"></a>
## Generate All Scenes

**All Scenes** above the editor (or `Ctrl+Shift+G`) generates the whole
project, Scene after Scene, each with its own settings.

![Generate All Scenes](docs/screenshots/guineo-generate-all-scenes.png)

- The list shows each Scene's state and what is missing, for example a
  voice, before you start.
- **Continue where it stopped** (on by default) skips the parts that already
  have audio, so a stopped run can go on later. A Scene whose text has
  changed since is generated in full.
- Earlier audio is never overwritten.

<a id="batch-generation-en"></a>
## Batch Generation

GUINEO has **one Batch Generation system** — one window, one batch
manager (BatchManager), one generation backend — that exposes **two valid
workflows** depending on where you open it from:

| | **Batch Generation — Scene mode** | **Batch Queue (manual mode)** |
|---|---|---|
| **Entry point** | Generate Long (`Ctrl+Shift+Return`), or File → Load Dialogue Scene | Project → Batch Generation… |
| **Purpose** | Covering a scene's blocks, version management, combining | Queuing arbitrary audio jobs, independent of Scenes |
| **Title** | “Batch Generation — <Scene name>” | “Batch Queue” |
| **Table** | 7 columns: number, checkbox, file name, Generated (versions), status, duration, actions | 5 columns: number, file name, status, duration, actions |
| **Header** | Coverage (e.g. “coverage: PARTIAL (3/4)”) and a run id | — |
| **Actions** | All/None selection, **GENERATE CHECKED (N)** (generates exactly the checked rows), per-row Play / Stop playback / **Regen** (new version), **Combine Scene**, **Export Audio…**, a version picker (“N versions ▾”) | **+ Add / Edit / Duplicate / Remove / Up / Down**, **Save Queue… / Load Queue…** (YAML) / Clear, **START BATCH**, per-row Play / Stop playback / Regen, **Merge Completed Parts** |
| **Scene outputs** | SCENE COMBINED OUTPUTS section: resolved output, versions, STALE badge, Use as output / Clear | none (the output is not linked to a Scene) |

**Shared behaviour:**

- **Only one batch window is live at a time.** Opening the same mode again
  simply focuses the existing window; requesting the other mode closes the
  old window cleanly (a running batch keeps running) and opens the new
  mode.
- **Review Before Generating** (in the long narration dialog): jobs stay
  PENDING until you press the generate button.
- **Pause**: the batch stops picking up new jobs; the current job
  finishes. Press the start button again to continue.
- **Stop**: waiting jobs become SKIPPED immediately; the running job is
  cancelled at the next safe checkpoint; audio already written to disk is
  preserved.
- **Regen**: in scene mode it creates a **new versioned** file after
  confirmation (the previous version is kept); in manual mode it
  overwrites the file in place.
- **Merge Completed Parts** (manual mode only): merges the completed jobs
  in queue order into one WAV (300 ms of silence between parts by
  default — optionally randomised; a crossfade applies only at 0 ms
  silence). This output is **not linked to a Scene** and does not affect
  Project Assembly.

<a id="audio-composition"></a>
## Audio composition

GUINEO's provenance system records exactly **which block versions** make
up a scene:

1. **Block versions**: every generation produces a new version
   (`v01`, `v02`, `v03`…). If you explicitly select an older one, that
   choice stands — a newer generation alone never overrides it. Without
   an explicit selection the **latest valid version** is used.
2. **Scene composition**: the scene's current composition is a **derived
   mapping** — which version belongs to each block right now. For
   example:

   ```
   B1 → v02    B2 → v01    B3 → v04    B4 → v01
   ```

3. **Combine Scene**: produces an **immutable snapshot** of the
   composition — a Combined output, also versioned (`Combined v01`,
   `v02`…) — recording exactly which block version each slot used. Older
   combined outputs remain available and selectable.

   ```
   Scene composition:           Combine Scene
   B1 → v02                     ───────────▶   Combined v01
   B2 → v01                                     (immutable snapshot)
   B3 → v04
   B4 → v01
   ```

The SCENE COMBINED OUTPUTS section of the Batch Generation — Scene window
shows the resolved output, the version list (with durations), the STALE
badge, and **Use as output** / clear-explicit-selection. The dialog's
geometry and column configuration (widths, order, visibility) are
remembered and restored after a restart.

<a id="stale-en"></a>
## STALE

The **STALE** badge means that a combined output **no longer reflects the
scene's current composition**. It does **not** mean the file is corrupt,
broken or unusable — it is intact, playable and selectable.

Example:

```
Combined v01 contains:     The scene's CURRENT composition:
  B1 → v02                   B1 → v02
  B2 → v01                   B2 → v01
  B3 → v01                   B3 → v02   ← a new version was generated
```

Because B3 now has a newer version, Combined v01 is **STALE**.

A combined output also becomes STALE when a **new block** is added to the
scene, a block is **removed**, or a source **file is missing** from disk.

**Explicit stale selection**: an outdated output can deliberately be
chosen as the scene's output — GUINEO warns and asks for a “Use Anyway”
confirmation. **Combine Scene** always produces a fresh snapshot and
takes over as the output.

<a id="project-assembly"></a>
## Project Assembly

**Assemble Audio** (bottom of the sidebar, or `Ctrl+Shift+A`) stitches
the finished audio of several scenes into one file:

1. The dialog lists **one row per scene** with the resolved output
   (“Combined v02”, “Latest audio”, “Selected · CUSTOM”) and STALE /
   MISSING badges. Rows can be reordered (Move Up / Down); each row's
   output can be overridden with **Choose Output…**.
2. Settings: output file name, folder (default `outputs\combined`), the
   **gap between scenes** (0–3 s, default 0.5 s), **normalisation to
   −18 LUFS** (on by default), and an optional **MP3 copy** (requires
   FFmpeg — see [Exporting](#exporting)).
3. Output: WAV (+ optionally MP3); the assembly is recorded in History
   and in the project's `combined_outputs` lineage.

**Safety rule**: the system will **never silently use a single part
(block) audio as a whole scene's output**. If no valid complete scene
output exists, the row shows **REVIEW REQUIRED** — with the named
remedies: **Combine Scene Now** or **Choose Output**. If a source file is
missing, the assembly stops with an error naming the scene — nothing is
silently skipped.

<a id="mix-and-master"></a>
## Mix & Master

**Mix & Master** (bottom of the sidebar, or `Ctrl+Shift+M`) turns the
finished chapters into a book: music, balanced voices, final loudness and
export, on one timeline.

![Mix & Master](docs/screenshots/guineo-mix-master.png)

- **Listen first.** With *Mixed* on, playback already has the music and the
  mastering, without a render.
- **Music.** Add it to one chapter or to all of them. *Auto-place* arranges
  it, and it becomes quieter under the speech. *Clear music* can be undone.
- **Master.** Choose presets for *Loudness* (Audiobook/ACX, Podcast,
  YouTube/streaming), *Voice tone* (Natural, Warm, Clear, Bright, …) and
  *Dynamics* (Even, Natural, Dramatic). Exact values and the EQ curve are
  under *Fine-tune*, and you can save your own presets.
- **Voices.** Brings the different voices to the same level, with a trim for
  each.
- **Render all** prepares every chapter in advance, so that the export is
  quick. It can be stopped, and finished chapters are kept.
- **Finished audio.** This tab masters any existing audio file and saves the
  result as a new `…_Mastered_v01.wav`; the original is not touched.

**Export…** makes the final files, in mono or stereo:

| Format | Result |
|---|---|
| **M4B audiobook** | One file with chapter marks, title, author, narrator and cover |
| **ACX (Audible)** | One MP3 per chapter to the ACX specification, with a check per file |
| **MP3 per chapter** | Numbered, tagged MP3 files |
| **Single file** | The whole book as one WAV or MP3 |

Everything except the WAV needs [FFmpeg](https://ffmpeg.org/) on the PATH.

<a id="exporting"></a>
## Exporting

The finished book is exported in [Mix & Master](#mix-and-master). The two
exports below copy the raw parts and the project itself.

**Batch Audio Export** (Batch Generation — Scene window,
**Export Audio…**) — four precisely defined scopes:

| Scope | What it copies |
|---|---|
| **Selected rows (N)** | the outputs of the checked rows |
| **All generated parts** | the outputs of every job that is a scene part |
| **Scene combined outputs** | **all** combined outputs of the scene (every version) |
| **Everything in this batch** | the parts **and** the combined outputs together |

The export is a **copy without transcoding** (WAV, provenance file
names); collisions get an automatic “(2)” suffix; missing files are
listed in the summary dialog.

**Project Export** (File → Export Project…, `Ctrl+Shift+E`) creates a
**folder** (not a ZIP) at the destination you choose:

```
<ProjectName>/
├─ project.json              ← scene index, characters, combined lineage
├─ scenes/<Scene>/
│   ├─ scene.json            ← text, blocks, versions, provenance
│   └─ audio/001.wav …       ← the scene's audio (optional: “Include
│                               Generated Audio”, on by default)
├─ characters/<Character>/character.json
├─ references/voices/<Profile>/   ← reference audio + transcripts
│                                 (optional: “Include Referenced Voice
│                                  Assets”, on by default)
└─ combined_outputs/         ← combined WAVs (+ project-level MP3)
```

All internal paths are **relative**. Model files are **not** part of the
export. Limitation: the current build has **no user-facing command to
reimport** an exported project directory — File → Open Project opens the
native `projects\` directory and the legacy `*.sproj` format.

<a id="history"></a>
## History

**Ctrl+H** or Project → History. Every generation — single, long,
combined, assembled — creates a **reproducible JSON entry** in
`settings\history\`: the full prompt, parameters, voice profile, measured
timings, GPU, warnings, scene/character/block context and the output
path. Clicking an entry selects it (the Recent Audio list refreshes); the
ALL HISTORY header icon opens the detailed view, from which settings can
be restored and audio played or exported. The list can be filtered by
project and scene. Entries can be deleted
(deletion is containment-checked within the history directory).

<a id="recents-en"></a>
## Recents

- **The RECENTS panel** (left sidebar): the last 5 projects / scenes /
  characters / history entries, depending on the context. A “+” button
  creates new items.
- **Context Lists**: ALL PROJECTS / ALL SCENES / ALL CHARACTERS / ALL
  HISTORY — a quick overview of everything. Every ALL SCENES row has a
  pencil icon for instant renaming.

<a id="themes"></a>
## Themes

- **Five themes**: Modern Dark (the default), Dark, Light, Synthwave and
  Retro Console — switchable from the View → Theme menu, persisted
  immediately.
- **Fullscreen**: **F11** toggles; Esc also leaves fullscreen.
- **Volume**: the transport slider (0–100); the value **persists** across
  restarts.
- **Reset Layout** (View menu): restores the default layout.
- Window geometry and the batch window's size and column configuration
  are remembered as well.

<a id="the-model-en"></a>
## The model

- **Model**: Higgs TTS 3 (Higgs Audio V3) by Boson AI. It runs in the
  C++ engine [audio.cpp](https://github.com/0xShug0/audio.cpp), in a separate
  process, from a 16-bit GGUF file (the original: `bosonai/higgs-tts-3-4b`).
- **Loading**: at startup the application offers to load it (“Load the
  model now?…”); otherwise Generate loads it automatically. While loading,
  a dialog with the **GUINEO animation** runs (phase messages and an
  elapsed timer) and can be cancelled.
- **Precision**: bfloat16, the precision of the published model.
- **Languages**: 102 languages — 85 at production quality (Tier 1,
  including **Hungarian**) and 17 usable (Tier 2). The full list: Help →
  Supported Languages.
- **Local processing**: after the first download everything runs locally;
  there is no telemetry and no cloud.

<a id="anomaly-detection"></a>
## Anomaly detection

During long generation GUINEO **conservatively detects** pathological
outputs (the P3.27B protection):

- a runaway **trailing silence** (tail ≥ 10 s **and** ≥ 50% of the total
  length),
- an output far **longer than expected** (≥ 3× the estimate **and** ≥
  estimate + 20 s),
- a **silent** output (no audible speech in ≥ 5 s).

**Important**: detection is advisory — the file is **never trimmed or
deleted**. Affected rows show a ⚠ marker next to the duration in the
batch window (with a detailed breakdown), History records the anomaly,
and the audio can be **regenerated** at any time (as a new version; the
old one is kept). The model cannot guarantee the absence of excessive
trailing silence — this protection mitigates, but does not eliminate,
the effect.

<a id="error-handling"></a>
## Error handling

Every error surfaces with a **readable message** (dialog plus status
bar), with a suggested action where possible: for example “the model is
not loaded — press Generate”, “not enough VRAM (~10 GB required)”,
“reference audio missing”. Errors are logged to `logs\`
(`application.log`, `engine.log`, `crash.log`, `bootstrap.log`). A failure
never crashes the application, and a failed regeneration never degrades
existing audio.

**Path safety**: output file names are always contained inside
`outputs\`; imported projects are stripped of escaping
(relative/absolute/traversal) paths; history deletion is
containment-checked.

<a id="persistence"></a>
## Persistence

| What | Where | Survives restart? |
|---|---|---|
| Theme, volume, window and batch-window geometry, columns | `settings\settings.json` | ✅ |
| Build counter | `settings\build.json` | ✅ (+1 on every launch) |
| History | `settings\history\*.json` | ✅ |
| Projects, scenes, characters, versions, provenance | `projects\<id>\project.json` | ✅ |
| Voice profiles | `voices\` | ✅ |
| Generated audio | `outputs\` | ✅ |
| Presets | `presets\` | ✅ |
| Model file (8.5 GB) | `models\higgs-audio-v3-native\` | ✅ (never re-downloaded) |
| Logs | `logs\` | ✅ |

After a restart everything above returns; the model must be loaded into
VRAM again (about 10 s). The `update.bat` update path always preserves
these folders.

<a id="keyboard-shortcuts"></a>
## Keyboard shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+Enter` | Generate speech |
| `Ctrl+Shift+Enter` | Generate Long Narration |
| `Ctrl+Shift+G` | Generate All Scenes |
| `Ctrl+Shift+M` | Mix & Master |
| `Esc` | Stop generation / leave fullscreen / close the search bar |
| `Space` | Play / pause (when the editor is not focused) |
| `Ctrl+N` / `Ctrl+Shift+N` | New project / new scene |
| `Ctrl+O` / `Ctrl+S` | Open / save project |
| `Ctrl+Shift+E` | Export project |
| `Ctrl+Shift+A` | Assemble scenes |
| `Ctrl+L` | Voice Profiles |
| `Ctrl+H` | History |
| `F11` | Fullscreen |
| `Ctrl+Q` | Exit |

<a id="menus"></a>
## Menus

- **File**: New Project, New Scene, Open Project, Save Project, Export
  Project…, Import Book…, Re-import Book…, Save / Load Dialogue Scene,
  Import / Export Voice Profile, Import / Export Preset, Exit
  *(Assembly is not a menu item: the pinned **Assemble Audio** button at
  the bottom of the sidebar — or `Ctrl+Shift+A` — opens it; see
  [Project Assembly](#project-assembly).)*
- **Edit**: Generate, Generate Long Narration, Generate All Scenes…, Stop,
  Replay, Clear
- **View**: Theme (five themes), Reset Layout, Fullscreen, Show Prompt
  Blocks
- **Project**: Generate All Scenes…, Mix & Master…, Project Setup…,
  Pronunciation Dictionary…, Batch Generation…, Voice Profiles…, History,
  Preset Manager…, Open Output Folder
- **Help**: Documentation, Token Guide…, Supported Languages…, Copy Debug
  Information, Font Status…, About, ─, Settings, Benchmark

The right side of the top bar holds undo/redo, save, export, History,
Voice Profiles, Assemble Audio and the GENERATE button.

<a id="settings"></a>
## Settings

Help → Settings:

- **General**: what happens at startup.
- **Generation**: the starting values of new Scenes, auto-play, output
  normalisation.
- **Paths**: the output folder.
- **Audio**: output device, playback volume, silence between dialogue lines.
- **Performance**: shows the installed speech engine.
- **Appearance**: theme and panel widths.

<a id="version-info"></a>
## Version info

GUINEO is a development build: the version is `v1.0.0` and the **build
number increments on every launch** (`settings\build.json`), shown in the
status bar and the Help → About dialog. About also displays the full
environment (Python, Qt, GPU, model, speech engine) and offers a **Copy Debug Info** button.

The current development phase is **P3.52** (installer, native engine)
— see [Release history](#release-history).

<a id="release-history"></a>
## Release history

A concise summary of the recent development phases. The complete, dated
history is [`DEVELOPMENT_LOG.txt`](DEVELOPMENT_LOG.txt) (in Hungarian), and
the most recent release ZIPs (with their `.sha256` checksum files) are
kept in the repository's `releases/` folder on [GitHub](https://github.com/AGE-T/GUINEO).

| Phase | Focus |
|---|---|
| **P3.52** (current) | Installer with its own Python; native speech engine (audio.cpp) instead of PyTorch; audio processing in C; `GUINEO.exe`, fast start; P3.50–P3.51: one right panel, scope strip, locks during generation, Mix & Master in one window |
| P3.49 | Scene chain (Generate All Scenes), Scene voice icon, CPU-mode warning, GPU detection for new NVIDIA drivers (CUDA 13 wheels), sampling defaults/limits; P3.48: output device, top-bar icons, Settings/Assemble fixes; P3.47: active Scene visible, default-voice warning, HiDPI icons + keyboard |
| P3.46.2 | Stability round: save on close + honest saved state, crash-safe JSON with `.bak` recovery, block-boundary text ownership, portable stored paths, pinned model/codec revisions (SHA-256), new updater (checksum, full file set, backup + rollback); 2050-test suite green on Windows |
| P3.45.9 | Success-icon display size 48 → 80 logical px (focused correction; artwork verbatim, mechanism unchanged; 20-test icon suite) |
| P3.45.8 | Narration-integrity closure: `content_sha` fingerprints, fail-closed Re-add Missing + Scene Combine covered-slot validation; `tests/test_p3_45_8_content_identity_integrity.py` (35 regressions) |
| P3.45.7 | Success-icon artwork swap (ok3 badge, verbatim) |
| P3.45.6 | Final stability & narration integrity: stop race, block-range gate, startup restoration, gutter layout, preview/token parity; release cleanup, Combine A–D regressions, notification success icon |
| P3.44.5 | Stabilisation / integrity: batch-window lifecycle fix (Issues B+D), block-aware provenance join, 29-test regression suite |
| P3.44.4 | Batch execution-run semantics; feedback-format regression suite |
| P3.44.3 | Feedback dialog fixes |
| P3.44.2 | SFX pipeline fixes |
| P3.44.1 | Batch state synchronisation fixes |
| P3.44 | Batch playback integrity; history player load; sidebar scale |
| P3.43 | Voice unification (library, picker, import, editor) |
| P3.41 | Block deletion and editor interaction fixes |
| P3.40 | Batch row rendering; DPI and visual audit fixes |
| P3.39 | Token integrity (no phantom token emission) |
| P3.38 | GUINEO wordmark and brand assets |
| P3.37 | GUINEO rebrand; complete bilingual documentation |
| ≤ P3.36 | Earlier phases — see the development log |

<a id="higgs-licensing"></a>
## Higgs TTS 3 Licensing

GUINEO uses **Higgs TTS 3 from Boson AI**. The model is provided under
the **Boson Higgs TTS 3 Research and Non-Commercial License** — this is
**not an open source licence**:

- **Research and non-commercial use** is free of charge.
- The current licence includes a **Creator Use Grant**: digital creators
  may create, publish and **monetise creative content** (podcasts,
  videos, audiobooks, social-media posts and similar) on channels they
  own or control, provided they **credit Boson AI's Higgs Audio** — for
  example, “This audio was created with Boson AI's Higgs Audio —
  https://www.boson.ai/higgs-audio” in the description or in the audio
  itself.
- **Commercial use** — production deployment, hosted API use, embedding
  the model in a product or application, redistribution or reselling the
  model — **requires the appropriate commercial licence**:
  <https://boson.ai> · contact@boson.ai.
- Being able to download the model weights does **not** grant any
  commercial redistribution right.
- The licence also prohibits, among other things: voice cloning or
  impersonation of real people without explicit, verifiable consent;
  deceptive or fraudulent use; and using outputs to train non-Boson
  generative models.

The complete official licence text ships with the project:
[`LICENSE_HIGGS_TTS_3.txt`](LICENSE_HIGGS_TTS_3.txt). Third-party licences
and attribution: [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md).

<a id="troubleshooting"></a>
## Troubleshooting

| Symptom | What to do |
|---|---|
| **Model not found / not downloaded** | Start GUINEO again — it detects the missing model and downloads it (resumable). Details: `logs\bootstrap.log`. The model lives in `models\higgs-audio-v3-native\`. |
| **Download errors** | GUINEO uses only a public model and never needs an authentication token. Behind a firewall or proxy, check HTTPS connectivity; start GUINEO again and the download continues where it stopped. |
| **Missing voice profile** | Open Voice Profiles (`Ctrl+L`) and check that the profile exists and that its reference WAV is really inside `voices\`. Re-import it if needed (File → Import Voice Profile). |
| **A generated file is missing** | The History entry shows the path (`outputs\…`). If the file was deleted manually, the scene output becomes MISSING — regenerate the part, or choose another version/output. |
| **STALE scene output** | Not an error: the combined output no longer reflects the current composition. Remedies: **Combine Scene** (a fresh snapshot) or **Choose Output** (a deliberate selection, confirmed with “Use Anyway”). |
| **Generation anomaly (⚠)** | The file was kept and merely flagged. Listen to it; if it is wrong, regenerate the row — a new version is created and the old one is kept. |
| **GPU / CUDA issues** | Install the latest NVIDIA driver. The model uses ~10 GB of VRAM — close other VRAM-heavy applications. Speech generation needs an NVIDIA GPU (GTX 16xx / RTX 20xx or newer, driver 580+). The status bar shows the CUDA state. |
| **OpenGL / display issues** | The animated background falls back automatically through GPU → static CPU → plain dark; the application remains usable. Updating the graphics driver usually helps. |
| **Fullscreen** | Enter with `F11`; leave with `F11` or `Esc`. |
| **No sound / playback silent** | Playback uses the system audio device; check the Windows volume and *Help → Settings → Audio → Output Device*. If the playback library is unavailable, GUINEO still writes the files — it simply cannot play them. |
| **Export errors** | MP3 and M4B need **FFmpeg** (install it and put it on PATH); without it only WAV can be made. Ensure a few GB of free space on the target drive. |
| **Generate does nothing** | Wait for the model to finish loading (status bar / `logs\application.log`: “Model loaded”), then try again. |
| **White/empty model-load window on first run** | A known historical defect, fixed in the current build; if you ever see it, update your graphics driver and send `logs\crash.log` to the developer. |

Further logs: `logs\application.log`, `logs\engine.log`,
`logs\bootstrap.log`, `logs\crash.log`.
<a id="for-developers"></a>
## For developers — repository and tests

The complete source code lives on GitHub:
<https://github.com/AGE-T/GUINEO>. The repository contains the same tree
that ships in the runnable ZIPs (see the `releases/` folder), so the
application can be built and studied directly from a checkout. The supported
end-user setup path is `launch.bat` / `bootstrap.py` (Windows), which creates
the virtual environment, installs the dependencies and downloads the model —
see [Installation](#installation).

**Running the test suite.** The tests are pure offscreen runs — no GPU, no
model download:

```
QT_QPA_PLATFORM=offscreen python -m pytest tests/ -q
```

Dependencies: PySide6, NumPy, SoundFile, sounddevice (the speech engine is
faked, no GPU is needed). On headless Linux, the EGL/GL runtime libraries
must be present for the Qt import.

**Verification scripts** (`tools/`): `verify_compile.py`,
`verify_architecture.py`, `verify_integration.py`,
`verify_functional_integrity.py`, `verify_feature_gate.py`,
`verify_transport_gl.py`.

**Layout**: `engine/` — backend (model manager, prompt builder, audio,
batch, provenance, persistence); `ui/` — PySide6 frontend; `tests/` —
pytest regression suites; `tools/` — verification scripts; `docs/` — design
records, audits and governance; `spec/` — the original specifications;
`research/` — upstream reference documentation; `assets/` — fonts, icons,
brand; `presets/` — saved presets.

**Governance**: development rules in
[`docs/governance/DEVELOPMENT_RULES.md`](docs/governance/DEVELOPMENT_RULES.md);
the known-issues register in
[`docs/governance/OPEN_BUGS.md`](docs/governance/OPEN_BUGS.md); the full
phase history in [`DEVELOPMENT_LOG.txt`](DEVELOPMENT_LOG.txt).

---

<a id="support"></a>
## ☕ Support

<table align="center">
<tr><td align="center">

<h3>☕ Do you like GUINEO?</h3>

If you find this project helpful and want to support my work, feel free to buy me a coffee!

<a href="https://revolut.me/hojsz?currency=EUR&amp;amount=500&amp;note=5eur"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee%20%285%20%E2%82%AC%29-0666EB?style=for-the-badge&amp;logo=revolut&amp;logoColor=white" alt="Revolut" height="42"/></a>
&nbsp;
<a href="https://ko-fi.com/thomashoysgameaudio"><img src="https://img.shields.io/badge/Support%20me%20on%20Ko--fi-FF5E5B?style=for-the-badge&amp;logo=kofi&amp;logoColor=white" alt="Ko-fi" height="42"/></a>

<sub>Revolut opens with 5 € filled in and you can change the amount. No Revolut account needed: a bank card, Apple Pay or Google Pay works too.</sub>

</td></tr>
</table>
