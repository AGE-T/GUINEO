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
