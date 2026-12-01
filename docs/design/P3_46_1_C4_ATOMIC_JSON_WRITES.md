# P3.46.1 / C4 – Crash-safe (atomic) JSON persistence

**Baseline:** P3.46.1 / C3 (`d2b403c`). **Branch:** `p3.46.1-c4-atomic-writes`.
**Audit reference:** `GUINEO_P3.45.9_AUDIT_REPORT.md`, finding C4 (critical).

## 1. Defect

Every persistent JSON store was written in place with `open(path, "w")` + `json.dump`:

- `project_manager.save_project` (`project.json`) and `save_scene` (`scenes/<id>.json`);
- `voice_manager._save_profile` (`profile.json`);
- `history_manager` (one file per entry);
- `preset_manager.save` (YAML or JSON);
- `scene_persistence.DialogueScene.save` (`.scene.json`).

A crash, power loss or full disk during the write left a truncated file. The loaders log the parse error and skip the object, so a whole project, with every scene, text and provenance record, silently disappeared from the list.

`settings_manager` was already atomic (P3.25 SS-H04: temp file + `os.replace`), but it had no `fsync`, and its temp name (`id(self)`) was not unique across processes.

## 2. Fix

### 2.1 Shared helper: `engine/atomic_io.py`

`atomic_write_text(path, text, backup=False)` and `atomic_write_json(path, data, backup=False)` do the following:

1. **Serialise first.** A non-serialisable object raises before any disk access.
2. **Back up (only with `backup=True`).** If the target exists and is valid JSON, it is copied to `<path>.bak`. The copy itself goes through a temp file and `os.replace`. A corrupt current file never overwrites a good backup.
3. **Write a temp file** in the same directory (`<path>.tmp-<pid>-<hex>`), then `flush` and `fsync`.
4. **Replace the target** with `os.replace`. On Windows this is retried up to 6 times on a transient `PermissionError` (antivirus or indexer holding the file).
5. **Clean up and sync.** The temp file is removed on any failure, and the directory is fsync-ed (POSIX only).

A reader therefore sees either the complete old file or the complete new one.

`load_json_with_backup(path, expect_dict=True)` returns `(data, from_backup)`:

- If the primary is unreadable, not JSON or has the wrong root type, it falls back to a valid `.bak`.
- The recovery is recorded. `drain_recovered_files()` returns each recovered path once.
- If there is no usable backup, the original error propagates, so the existing caller error handling is unchanged.

The temp names end in neither `.json` nor `.yaml`, so the existing directory scanners (history listing, presets, projects) never pick them up. The `.bak` files end in `.json.bak` and are ignored for the same reason.

### 2.2 Wiring

| Store | Write | `.bak` | Load fallback |
|---|---|---|---|
| `project.json` | atomic | yes | `_load_from_disk`, `list_projects` |
| `scenes/<id>.json` | atomic | yes | `load_scene` |
| voice `profile.json` | atomic | yes | `_load_profile` |
| history entries | atomic | no (write-once, one file per entry) | – |
| presets | atomic | no | – |
| dialogue `.scene.json` | atomic | no (user-chosen folder, no sibling clutter) | – |
| `settings.json` | atomic via helper (adds `fsync` and a unique temp name) | no (merge-on-write already re-reads the disk) | – |

### 2.3 The user is told

`MainWindow._report_recovered_files()` runs at the end of startup and after every `_load_native_project`. If any file was recovered, it:

- logs a warning;
- shows a status bar message;
- opens a **non-blocking** warning box (`QMessageBox.open()`, not `exec()`) that lists the restored files and says their latest changes may be missing.

Each recovery is shown once.

The UI reads the list through `ProjectManager.drain_recovered_files()`, a static method that delegates to `engine.atomic_io`. `ProjectManager` is an existing UI dependency (architecture manifest §2, tier 2), so the UI gains no new direct engine import and `verify_architecture.py` stays green without a manifest change.

## 3. Deliberately not changed

- **Batch track.** `batch_manager` queue persistence and the batch dialog are deferred and not touched.
- **Export output** (`project_exporter`). It writes a fresh export folder, where a torn export is visible to the user and can simply be repeated.
- **Import of external files.** `.sproj`, `.scene.json` and export folders are user input, so there is no `.bak` logic.
- **`engine/version.py`** (build number). This is a developer tool, not user data.

## 4. Tests

`tests/test_p3_46_1_atomic_writes.py` (new, 20 tests). Nine of them fail on the C3 engine. The helper tests pass there too, because the helper is a new module.

- **Helper behaviour:**
  - backup rotation;
  - Unicode round trip;
  - a serialisation error leaves the old file intact;
  - a simulated crash (`fsync` → ENOSPC) leaves the old file intact;
  - an `os.replace` failure leaves no temp files;
  - a transient `PermissionError` is retried;
  - a corrupt current file never overwrites a good `.bak`;
  - the fallback is reported once;
  - without a backup, the primary error propagates.
- **Acceptance:** after a save interrupted during the write, the previous project is still loadable and still listed. A torn `project.json` is recovered from `.bak`, the project stays in the list, and the recovery is reported. The same is tested for scene files and voice profiles.
- **Other writers:** history, presets, dialogue scenes and settings go through the helper. A static check confirms that no raw in-place writer remains.
- **UI:** the recovery notice is shown once and does not block.

## 5. Gate

Windows 11, one process: 1952 passed, 1 xfailed (P3.46.0-W1), 35 subtests, 0 failed (8 min 33 s). All five `tools/verify_*.py` PASS (functional integrity 80/80).
