# Scene chain: generate every Scene in one run

Status: APPROVED by the user (2026-12-11), decisions in §5; IMPLEMENTED
(branch p3.49-scene-chain), what was built in §6. Backlog item 7, reprioritised by the
user (2026-12-11). User's request, paraphrased: start one long generation
for the already set-up Scenes. Scene 1 is generated with all its blocks,
then Scene 2 starts, and so on, once per Scene. Warn the user if a Scene
is not set up, for example when no voice is selected. A voice icon on
the Scene rows could show whether the Scene has a voice.

This round touches the batch track, which was earlier set aside for
"extra attention". The design therefore reuses the existing single-Scene
batch path unchanged and adds a thin controller around it.

## 1. How a single-Scene batch works today (the facts the design relies on)

- **Generate Long** (`_on_generate_long_narration`) reads the **active**
  Scene from the editor and panels: text, blocks, parameters, default
  voice, emotion and the rest. It shows the modal `LongNarrationDialog`,
  then `_start_long_narration` builds one job per part, opens the
  non-modal Batch window and calls `BatchManager.start()`.
- **"Scene done"** is `BatchManager._finish_batch` → the single
  completion slot → `_on_scene_batch_completed(scene_id, summary)`,
  which computes the final Scene status (COMPLETE / PARTIAL / ERROR).
- **Provenance** (audio assets, versions) is recorded per result by
  `scene_id`, so nothing is overwritten. Every run writes new versions.
- **Voice fallback**: a part gets a random voice when it has no
  Character voice, no speaker-map entry, and the Scene's default voice
  is empty **or deleted**. A deleted Character voice makes the part
  FAIL; it does not fall back to a random voice.
- **Known hazards a chain would amplify** (to fix in this round):
  - Starting Generate Long while another Scene's batch runs clears
    the queue. That Scene's completion handler is replaced, so the
    Scene stays "GENERATING" forever. A start guard is needed.
  - The completion summary cannot tell "finished" from "stopped".
  - Nothing is saved to disk at the end of a batch.
  - Per-asset badge refresh never fires: `getattr` is called on a dict
    (`main_window` ~2944).

## 2. What the user sees

### 2.1 Start

A **"Generate All Scenes…"** entry in two places:
- the Project menu (**Ctrl+Shift+G**);
- a button next to **Generate Long** in the editor toolbar.

### 2.2 Check before starting (pre-flight window)

The pre-flight window lists the project's Scenes in the sidebar order.
Each row has a checkbox, the name and a readiness line:

| Readiness | Meaning | Default |
|---|---|---|
| ✅ Ready | text present, voice OK | checked |
| ⚠ No default voice | lines without a Character voice get a random voice | checked, amber |
| ⛔ Voice deleted | the Scene's voice no longer exists → random voice for lines without a Character voice | checked, red |
| ⛔ Character voice deleted | those lines will FAIL | checked, red |
| — Empty | no text | unchecked, cannot be checked |
| ⛔ Block ranges invalid | the same check Generate Long runs today | unchecked, with a hint to open the Scene |

- A summary line counts the Scenes and the parts (generations), for
  example "5 Scenes, 63 parts".
- **Start** is always possible. If any checked Scene has a warning,
  Start asks once more: "2 Scenes will use a random voice for some
  lines. Start anyway?" This is a warning, not a block, the same as the
  existing Default Voice warning.
- Scenes that are already COMPLETE are also checked. A re-run creates
  **new versions**, and nothing is overwritten. The user can uncheck
  them.

### 2.3 While it runs

- A thin **chain progress bar** sits above the editor: "Scene chain 2 / 5
  · 02 Harbour · part 7 / 14", with **Stop chain**.
- The existing Batch window shows the current Scene, as today.
- The sidebar Scene status badges update as each Scene finishes.
- **Locked for the run:** starting another Generate, Generate Long,
  Combine/Assemble, switching Scenes or editing text or blocks. The
  chain switches Scenes itself; a manual switch would mix states.
  Playback and browsing History stay available.

### 2.4 When a Scene ends with errors

The chain **stops and asks**: "02 Harbour: 3 of 14 parts failed.
Continue with the next Scene / Stop the chain". Finished audio is always
kept. (The user can change this to "skip and continue" on approval.)

### 2.5 End

A summary window lists each Scene with its result: complete, partial
(n failed), stopped or not started. It has an **Open Assemble** button
for joining the Scenes into one file. Assemble stays a separate, manual
step.

### 2.6 Voice icon on the Scene rows (also outside the chain)

A small voice icon (`record_voice_over`) on every Scene row, next to the
status badge:
- **green**: the default voice is set and exists;
- **amber**: no default voice;
- **red**: the voice was deleted.

The tooltip states the voice name or the problem. It uses the same
readiness function as the pre-flight window, so the two never disagree.

## 3. How it is built

- **Settings per Scene**: each Scene runs with **its own saved
  settings**: voice, emotion, style, prosody, generation parameters,
  blocks and Characters. Loading the Scene with the existing
  `_switch_to_scene` puts exactly those into the panels. A
  "same settings for every Scene" option (backlog 7, second
  configuration) is left for later.
- **No modal dialog per Scene**: the speaker map comes from the saved
  setting, exactly as the Long Narration dialog would pass it. The
  Scene's own `voice_profile_id` is passed explicitly as the default
  voice. Today the panel combo may temporarily show a selected
  Character's voice; that must not leak into the run.
- **`SceneChainController`** (new UI-layer module, `ui/scene_chain.py`;
  no new engine module):
  1. Save the current Scene and the project.
  2. For each checked Scene:
     - `_switch_to_scene(id)`;
     - build the parts with the **same** code Generate Long uses
       (extracted into one shared helper, without changing behaviour);
     - `_start_long_narration(..., review_mode=False)`.
  3. Wait for that run's completion. The completion slot is
     **chained**: the existing `_on_scene_batch_completed` still runs
     first. The run is recognised by its generation-run id, so a "Generate
     checked" or regen run started later does not advance the chain.
  4. Save the project, then advance on the next event-loop turn (no
     recursion into the batch manager's lock).
  5. Stop: the chain sets its own "stopped by user" flag (Stop chain,
     the Batch window's Stop, closing the Batch window) and does not
     advance.
- **The single-Scene path is unchanged when the chain is not used.**
  Generate Long behaves exactly as today, and the existing batch tests
  must stay green.
- **Fixes included**:
  - The start guard: no new batch while one is running; the button
    explains why.
  - The badge refresh bug.
  - A "stopped" flag in the batch summary, additive.

## 4. Tests (outline)

- **Readiness**: ready / no voice / deleted voice / deleted Character
  voice / empty text / bad ranges.
- **Chain with a fake engine, 3 Scenes**:
  - the Scenes run in sidebar order;
  - each run uses that Scene's voice and settings;
  - every Scene ends COMPLETE;
  - the project is saved between Scenes;
  - no two runs overlap.
- **Error in Scene 2**: the chain stops and asks; Continue runs Scene 3;
  Stop keeps Scenes 1–2's audio.
- **Stop mid-Scene**: no next Scene starts, statuses are correct, and
  nothing stays GENERATING.
- **Locks**: Generate, Generate Long, manual Scene switch and Assemble
  are refused during the chain, and work again after it.
- **Guard**: Generate Long during a running batch is refused (regression
  test for the "stuck in GENERATING" bug).
- **Voice icon**: colour and tooltip for the three states; updates after
  the voice changes or a profile is deleted.
- **Full gate**, with special attention to the batch suites (P3.28,
  P3.40–P3.45).

## 5. Decisions (user, 2026-12-11)

1. Start: Project menu (Ctrl+Shift+G) **and** a button next to
   Generate Long.
2. Errors in a Scene: the chain **stops and asks** (continue / stop).
3. COMPLETE Scenes are **checked** by default (new versions).

## 6. Implementation (2026-12-11)

Screenshots: `P3_49_preflight.png` (pre-flight window, modern-dark),
`P3_49_scene_rows.png` (Scene rows with the voice icon).

| Piece | Where |
|---|---|
| Readiness + voice state (pure) | `ui/scene_chain.py`: `scene_readiness`, `scene_voice_state` |
| Chain controller | `ui/scene_chain.py`: `SceneChainController` (host contract: `chain_start_scene`, `chain_save_project`, `chain_ask_continue`, `chain_finished`) |
| Pre-flight window | `ui/panels/scene_chain_dialog.py`: `SceneChainDialog` |
| Host, locks, progress strip, summary | `ui/main_window.py`: `_on_generate_all_scenes`, `_start_scene_chain`, `chain_*`, `_chain_blocks`, `_set_chain_lock`, `_on_chain_stop` |
| Shared part builder | `MainWindow._split_long_parts` (extracted verbatim from Generate Long) |
| Entry points | Generation/Edit and Project menus "Generate All Scenes…" (Ctrl+Shift+G); "▶▶ All Scenes" button next to Generate Long |
| Voice icon | `_SceneRow(voice_state=, voice_name=)`; MainWindow `_scene_sidebar_entry` / `_scene_voice_info` feed every `set_scenes` / Scenes context list |

Behaviour details settled during implementation:

- The progress indicator is a strip in the status bar
  ("Generate All Scenes 2 / 5 · name" + **Stop chain**), not above the
  editor: the status bar is visible in every layout and does not move
  the editor.
- Stop chain stops the running batch (the normal Stop path) and starts
  no further Scene. The Batch window's own Stop, and closing it, end the
  chain the same way (`BatchSummary.stopped`).
- Locks while the chain runs: Generate, Generate Long, Generate All
  Scenes, manual Scene switch (the sidebar snaps back to the running
  Scene), Assemble, New/Open Project; the editor is read-only. A
  status-bar message explains each refusal.
- A Scene that cannot start (empty text, invalid ranges, speaker syntax
  error) is reported as "not started" in the summary; the chain goes
  on, because nothing was generated there.
- Failed parts in a Scene → "N of M part(s) failed … Continue with the
  next Scene?" (not asked after the last Scene).
- The project is saved quietly after every Scene (no dialog).
- The run id check: the chain advances only for the finished run of
  the Scene it started.
- The voice icon follows the live voice combo for the active Scene
  (unless the combo shows a Character's voice as a display override).

Fixes included:

- **Concurrent start guard: dropped.** Generate Long while a batch runs
  REPLACES the running queue by design (P3.44.1 cross-contamination
  tests: the late result is dropped by the identity guard, the new run
  starts). Refusing would change the single-Scene path, so it stays as
  is. The chain itself refuses to start while a batch runs.
- **Badge refresh**: the per-asset block badge sync used
  `getattr(asset, "scene_id")` on a dict, so it never ran; now
  `asset.get("scene_id")`.
- **`BatchSummary.stopped`** (additive, default False), set when the run
  ended through Stop.

`_start_long_narration` now returns True/False (True only when the batch
started without review mode); existing callers ignore the value.

Tests: `tests/test_p3_49_scene_chain.py` (40): readiness (10), controller
(9), BatchSummary.stopped (3), pre-flight window (4), voice icon (3),
real MainWindow chain (12: order, the Scene's own voice not the display
override, deleted voice → None, locks, Stop, failures ask, empty Scene
reported, pre-flight cancel/accept, refusal while a batch runs, menu and button, sidebar voice states).

## 7. Follow-up after the first user test (2026-12-13)

User test: project FUZES, 3 Scenes, chain ran and the combined audio was
assembled ("Combine Scene Now" once per row in Assemble — accepted as is).

### 7.1 Voice icon ignored Character voices

Blocks assigned to Characters (each with a voice) and no Scene default
voice → the row stayed amber. **Fix**: `scene_voice_coverage` (pure,
`ui/scene_chain.py`) follows the generation voice precedence: Character
voice first, then the Scene default. Green when every line has an
existing voice; amber when lines need the default and none is set; red
when a needed voice (default or Character) was deleted. The active Scene
reads the live editor blocks and voice combo; the icon refreshes 400 ms
after a block change (Character assignment emits `blocks_changed`).

### 7.2 "The generation was extra long" — CPU, not the chain

Log: RTF 14–39 (a 4.8 s part took 154 s). `CUDA: unavailable`,
`PyTorch: 2.15.0+cpu` in the app venv, while the machine has an RTX 5070
(12 GB, driver 621.14). Root cause in `bootstrap.py`
`_detect_driver_cuda_version`: the new nvidia-smi header reads
`KMD Version: 621.14   CUDA UMD Version: 13.5`; the regexes look for
`Driver Version:` / `CUDA Version:`, find nothing, return None → CPU
wheel installed when the venv was created (2026-12-01). Nothing in the
chain changed generation. Fix of the detection: pending the user's
decision (it re-downloads PyTorch).

**CPU fallback is no longer silent** (user request): `ModelStatus.device`
(additive) and a red status-bar pill "⚠ CPU MODE — the GPU is not used,
generation is 15–40× slower" with a tooltip pointing at
`logs/bootstrap.log`. Screenshot: `P3_49_cpu_warning.png`.

### 7.3 Sampling defaults and limits

User decision: defaults = the top of the recommended range; cap the
maximum where a larger value makes no sense; Settings Reset uses the
defaults. Single source: `engine.models.PARAM_LIMITS` + the
`GenerationParameters` defaults.

| Parameter | Old default / range | New default / range | Basis |
|---|---|---|---|
| Temperature | 1.3 / 0.1–2.0 | **1.0 / 0.1–1.5** | vendor 0.8 (voice cloning and the emotion demos); top of 0.6–1.0; probe: at 2.0 30 % of the mass is outside the top 80 codes |
| Top P | 0.95 / 0.1–1.0 | 0.95 / 0.1–1.0 | model README 0.95, SGLang 0.8 |
| Top K | 300 / 1–500 | **80 / 1–300** | vendor 50 (SGLang default 30); top of 30–80; probe: beyond 300 the mass is ≤ 3.7 % at T ≤ 1.5, which top_p 0.95 already removes |
| Max New Tokens | 4096 / 128–8192 | **2048 / 128–4096** | vendor 1024; 25 fps → 2048 ≈ 82 s; trained on 8192 tokens including prompt and reference |
| Append Silence | 0.5 / 0–5 | unchanged | app post-processing |

Probe (real model, CPU, zero-shot, 150 steps × 8 codebooks = 1200
samples; codes sampled at 0.8/50): size of the top_p 0.95 nucleus,
median / p90 — T 0.6: 13 / 46; 0.8: 30 / 115; 1.0: 61 / 205; 1.2: 107 /
304; 1.4: 159 / 391; 1.5: 188 / 433; 2.0: 341 / 603 (of 1024 codes).
Mean mass beyond the top 300 codes: 0.75 % at 1.0, 3.7 % at 1.5, 8.3 % at
2.0.

Where the limits apply: Advanced Generation section
(`control_panel.GenerationSection`, the panel the app shows), Settings,
Batch window, Benchmark, legacy modern panel; `from_dict` clamps saved
values (settings, Scenes, presets, history) into range and keeps values
inside it; `validate()` reports from the same table. Friendly "AI
Freedom" Wild 1.6/1.0/500 → 1.5/1.0/300 (the other levels are within the
limits). Token Guide text updated (the 1.2–1.4 / 300 line was marked
there as an unverified GUINEO observation).

Existing saved settings keep their in-range values (e.g. temperature 1.3
stays 1.3; top_k 300 stays 300; 8192 becomes 4096). Settings → Reset
applies the new defaults.

Not documented anywhere: behaviour above temperature 1.0; the limits
above are measurement plus judgement, not a listening test.

### 7.4 Bootstrap GPU detection fixed (user go-ahead 2026-12-13)

- `_parse_nvidia_smi_header` reads both header formats ("Driver Version
  / CUDA Version" and the new "KMD Version / CUDA UMD Version").
- When no CUDA level is printed: the driver version (header or
  `--query-gpu=driver_version`) is mapped conservatively; if nvidia-smi
  runs but prints nothing recognisable, CUDA 12.6 is assumed — a machine
  with nvidia-smi never silently gets the CPU wheel again.
- Wheel indices: cu132 and cu130 added (measured: cu132 serves torch
  2.15.0 + torchaudio 2.11.1; cu128 stops at 2.11, cu129 at 2.9). CUDA 13
  wheels have no kernels below compute capability 7.5, so such GPUs are
  kept on the newest CUDA 12 index (`--query-gpu=compute_cap`).
- On this machine: driver 621.14 → CUDA 13.5, compute 12.0 → cu132.
- The app venv was switched from `2.15.0+cpu` to `2.15.0+cu132` (same
  versions, exact pins); a fresh install gets it through `ensure_torch`,
  which already replaced a CPU build once an NVIDIA driver is detected.

Tests: `TestBootstrapGpuDetection` (7).

Measured after the switch (real model, RTX 5070, bf16, zero-shot, ~150
characters, 1.0 / 0.95 / 80 / 2048): load 16.7 s, 7.6 GB VRAM (peak 8.5
GB); RTF 2.70 (first run, warm-up), then 1.88 and 1.84. CPU before:
RTF 14–39. About 73 ms per 40 ms audio step, while reading 8 GB of
weights once per step needs about 12 ms on this card: most of the step
time is overhead (Python, kernel launches, a host sync per step in the
sampler). This is the starting point for the inference round (R1).

### 7.5 Rounded corners and the status message (user report 2026-12-13)

- Status bar: a temporary message ("Generating…") was painted by
  QStatusBar under the status labels; labels shown during the message
  covered it. `StatusBar.showMessage/clearMessage/currentMessage` now use
  an own label after the voice label (same API, timeout kept).
- Right panel: layout margins 1/1/1/8 keep the scroll area (content and
  scroll bar) inside the 12 px corners.
- Narration editor: the Block Properties panel is a rounded card
  (`#BlockPropertiesPanel`) instead of a square strip at the bottom; the
  child rows keep their style.
- Tables (theme, e.g. Generate All Scenes): header sections follow the
  top corners (11 px), 1 px side / 8 px bottom padding keeps rows and
  scroll bars inside the bottom corners.

Screenshot: `P3_49_rounded_corners_after.png`. Tests:
`TestRoundedCornersAndStatusMessage` (5).

Buttons (user request, same day): the Assemble dialog's confirm button
uses the sidebar's Assemble Audio style (`ASSEMBLE_BUTTON_QSS`: purple
gradient, waveform icon, CTA font); the *All Scenes* button has white
text and a 2 px orange border.

Gate: 2166 passed, 1 xfailed, 49 subtests (9 min 06 s); all five
tools/verify_*.py PASS. After the button change: the 10 Assemble/button
test files, 382 passed.

### 7.6 Unified editor toolbar (user request 2026-12-13)

One stylesheet (`EDITOR_TOOLBAR_QSS`, `narration_editor.py`) for the bar
above the editor; every control 28 px high, 8 px radius, 12 px text:
- view switch: the three radio buttons became one segmented control
  (checkable buttons in the same exclusive `QButtonGroup`);
- tools on a solid dark grey (#262626) — the ambient background moves,
  transparent buttons were hard to read: Raw (checkable button with a
  code icon, replaces the checkbox), Search (search icon instead of the
  emoji), Re-detect (refresh icon); checked tools turn lavender with a
  dark icon;
- divider, then Generate Long (orange gradient) and All Scenes (dark
  grey, 2 px orange border, white text).
New icons `search.svg` and `code.svg` come from the same Material Symbols
Outlined set as the existing ones. Attribute names and behaviour are
unchanged. Screenshot: `P3_49_editor_toolbar.png`. Checked with the 10
toolbar-related test files (383 passed); the full suite was not rerun
for this style-only change (user's instruction).

## Addendum 2026-12-16 — Continue where it stopped

Bug: after Stop, a restart of Generate All Scenes generated every part of
every checked Scene again (only unchecking finished Scenes helped).

- Pre-flight checkbox **"Continue where it stopped — skip parts that
  already have audio"**, on by default. Off = the original behaviour
  (every part again, as new versions).
- Per Scene (`MainWindow._chain_resume_plan`): the parts are split with
  the same code as before; if `materialize_expected_slots(parts)` is
  EXACTLY the recorded `expected_audio_slots` (slot ids, positions,
  speakers, characters, content fingerprints), the parts whose slot is
  covered are skipped. All covered → the Scene is reported "complete
  (already complete — skipped)" and no batch starts
  (`chain_start_scene` returns `ok=None`, controller result
  `already_done`). Any difference (text edited, blocks re-detected,
  legacy Scene without fingerprints, never generated) → the whole Scene
  is generated, as before, with the note "text changed since the last
  run — generated in full". Fail-closed: an old take is never reused
  for different text.
- `_start_long_narration(..., skip_part_indexes=None)`: skipped parts
  get no job; the structure event, run id and versioning are unchanged.
  Only the chain passes it; Generate Long, Re-run and Re-add Missing are
  untouched.
- Real data: chapters 01–05 of the book are skipped as complete; the
  stopped chapter 06 continues with its 44 missing parts of 98.
- Tests: `tests/test_scene_chain_resume.py`.
