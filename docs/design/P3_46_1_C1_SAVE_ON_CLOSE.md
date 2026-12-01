# P3.46.1 / C1 – Unsaved work is never lost silently on close

**Baseline:** P3.46.1 / C4 (`d5c2e38`). **Branch:** `p3.46.1-c1-save-on-close`.
**Audit reference:** `GUINEO_P3.45.9_AUDIT_REPORT.md`, finding C1 (critical).

## 1. Defect

- `MainWindow.closeEvent` saved only the window layout. It neither saved the project nor asked.
- `_save_current_scene_state` (run on every Scene switch) captures the editor into the Scene object **in memory** only.
- After a Scene switch and after a project load, the ProjectSceneBar was set unconditionally to "Changes Saved", although nothing had been written to disk.
- `_scene_unsaved` was written in six places but never read.

**Audit scenario:** edit Scene A, switch to Scene B (the bar says "Saved"), close the window. The edits to A were lost without a word.

## 2. Fix

### 2.1 Dirty detection in `ProjectManager` (state comparison, not event counting)

`ProjectManager` stores a fingerprint of each project's state at the moment it was **read from or written to disk** (`_load_from_disk`, `list_projects`, `save_project`).

- `is_dirty(project)` compares the current `to_dict()` with that baseline.
- `dirty_projects()` returns every live session project (the P3.44.1 cache) that has unsaved changes. Edits survive project switches, so more than one project can be dirty.

Comparing state instead of wiring a flag to every mutation catches every kind of change with one mechanism:

- text;
- Narration Blocks;
- renames;
- new Scenes and Characters;
- audio assets;
- voice and parameter overrides.

It also reports "clean" again when an edit is undone.

**Excluded from the comparison** (derived values or pure view state):
- timestamps;
- the Scene `status` (recomputed from `audio_assets`);
- `editor_mode`;
- `selected_block_id`.

The C3 path migration on load is not counted as an edit, because the baseline is taken from the already-migrated object.

**A project the manager never read or wrote** (the in-memory first-run default) counts as dirty only when it holds user work: scene text, blocks, audio or characters. An untouched default never triggers a prompt.

### 2.2 Honest indicator

- Editor `text_changed` / `blocks_changed` → "Unsaved Changes" immediately (a cheap UI update).
- The two false `set_saved()` calls (Scene switch and project load) are replaced by `_refresh_save_indicator()`. It captures the editor and asks `ProjectManager.is_dirty`. It also runs at the end of startup.
- **Load normalisation.** The refresh runs only right after a Scene was loaded into the editor, when the editor still equals the Scene. If the project was clean before, any difference from the capture comes from normalising the load. Example: a Scene saved without generation parameters receives the panel defaults. Such a difference is absorbed into the baseline (`ProjectManager.mark_clean`). Without this, every Scene that has no stored parameters would prompt on an untouched close. If the project was already dirty, nothing is absorbed.

### 2.3 Save / Discard / Cancel on close

`closeEvent` calls `_confirm_close_with_unsaved_work()`:

1. Capture the editor into the active Scene.
2. Collect the unsaved projects: `dirty_projects()`, plus the active project if it is not in the cache.
3. If nothing is unsaved, close **without** a prompt.
4. Otherwise ask with a modal box: Save (default) / Discard / Cancel (Esc). It names the project, or lists all of them when there are several.
   - **Save:** every unsaved project is written (atomically, C4). If any save fails, a critical message lists the failures and **the window stays open**, so no work is lost.
   - **Discard:** close without saving (logged).
   - **Cancel:** `event.ignore()`; the window stays open.

### 2.4 Test harness

The prompt is a modal `exec()`. In the offscreen test suite it would hang every test that closes an edited window. Therefore `tests/conftest.py` sets the session default `MainWindow._ask_unsaved_changes` to answer `"discard"`, which is the pre-C1 close behaviour. The C1 tests patch it explicitly.

## 3. Deliberately not changed

- **`_scene_unsaved`** is kept, because an existing test (`test_p3_34`) reads it. The indicator no longer depends on it.
- **The batch track:** batch queue state and the "Save Dialogue Scene" path are not part of the project dirty state.
- **No autosave and no crash-recovery journal.** They were not requested. C4 already guarantees that a save itself cannot corrupt the files.
- **A generation running at close time** keeps the existing engine shutdown behaviour.

## 4. Tests

`tests/test_p3_46_1_save_on_close.py` (new, 20 tests):

- **ProjectManager:**
  - save → load → edit → save cycle;
  - listed projects start clean;
  - view-state and derived fields are not dirty;
  - every structural change is dirty;
  - the first-run default is dirty only with user work;
  - the C3 migration is not dirty;
  - delete forgets the baseline.
- **Indicator:**
  - a fresh load (Scene without parameters) shows Saved and is not dirty;
  - a blocks-mode Scene round trip is not dirty;
  - a text edit shows Unsaved immediately;
  - the audit scenario (edit, then switch) stays Unsaved and writes nothing to disk;
  - a switch without edits shows Saved.
- **Close:**
  - an untouched close does not prompt;
  - Cancel vetoes the close and leaves the disk untouched;
  - Save writes the edits, including text that is still only in the editor;
  - Discard writes nothing;
  - a save failure keeps the window open and reports the failure;
  - every unsaved project is offered and saved;
  - `closeEvent` itself ignores the event on Cancel.

## 5. Gate

Windows 11, one process: 1972 passed, 1 xfailed (P3.46.0-W1), 35 subtests, 0 failed (8 min 32 s). All five `tools/verify_*.py` PASS (functional integrity 80/80).
