# P3.46.1 / C3 – Stored paths are POSIX on every platform

**Baseline:** P3.46.0 (`da6d19e`). **Branch:** `p3.46.1-c3-posix-paths`.
**Audit reference:** `GUINEO_P3.45.9_AUDIT_REPORT.md`, finding C3 (critical).

## 1. Defect

Writers stored `os.path.relpath(...)` verbatim, which produces BACKSLASH paths on Windows:

- `outputs\Proj_..._Part_001.wav`
- `voices\<id>\reference.wav`

The export/import containment checks treat a backslash as illegitimate, deliberately so, because `..\evil` must be rejected on every platform:

- `project_exporter._contained_source_path`
- `project_manager._sanitize_scene_audio_paths`

**Consequence on Windows:**
- Exporting with audio copied **0 files**. Every part, scene-combined output and voice reference was reported as an "unsafe output_path" and skipped.
- Re-import blanked the remaining paths.

The defect was invisible on Linux CI because the test fixtures pre-normalised their paths. P3.46.0 made it visible as three strict Windows xfails.

## 2. Fix

Two halves, so that both new and legacy data converge on one convention.

### 2.1 Writers store `/`
| Writer | Change |
|---|---|
| `AudioManager.save_wav`, `concatenate`, `concatenate_with_silence` | `relpath(...).replace(os.sep, "/")` |
| `VoiceManager.import_reference`, avatar import, P3.43 avatar migration | same |
| `MainWindow._combine_scene` (scene-combined output) and the project-assembly history entry | same |

### 2.2 Loaders migrate legacy `\` values (single choke point)
`engine/models.py` has a new `to_posix_path()` helper. It converts **relative** paths only. Windows-absolute paths (drive, UNC or rooted, detected with `ntpath` so the decision is the same on every platform) are kept verbatim, because absolute paths never take part in the app-root containment checks. The helper is applied in:

- `Scene.from_dict`: `audio_assets[*]` and `combined_outputs[*]` (`output_path`, `mp3_path`);
- `Project.from_dict`: `combined_outputs[*]`;
- `VoiceProfile.from_dict`: `reference_audio_path`, `preview_image`.

`HistoryEntry.output_path` normalises on read.

Every load path (native project load, export-directory import, voice profiles) goes through `from_dict`. Export works from `project.to_dict()` of a loaded object. Downstream consumers therefore always see `/`, and the next save persists the migrated value. Entry dicts are copied, never mutated in place, and entries without a backslash are returned as-is.

### 2.3 Security is unchanged
The backslash rejection in the containment checks stays as defence in depth. Conversion runs **before** containment, so `..\secret.wav` becomes `../secret.wav` and is still rejected; this is pinned by a test. Windows APIs accept `/`, including drive (`D:/…`) and UNC (`//server/…`) forms.

## 3. Deliberately not changed
- **The batch "Merge Completed" writer** (`MainWindow._on_concatenate_requested`, `long_narration_full.wav`) belongs to the deferred Batch track. Its history entry is still written with `os.sep`, but `HistoryEntry.output_path` normalises it on read.
- **Observation, separate from C3:** project-assembly outputs are written to a user-chosen folder and stored as ABSOLUTE paths in `Project.combined_outputs`. The exporter skips absolute paths on every platform by design (containment). Whether assembled outputs inside the app root should be stored relative to it is a product decision and is left for later.

## 4. Tests
- `tests/test_p3_46_1_posix_stored_paths.py` (new, 11 tests, platform-independent: explicit legacy `\` values, not `os.sep`). The original 10 fail on the P3.46.0 engine and pass after the fix; the 11th pins that absolute paths stay verbatim.
  - Writers return `/` paths.
  - Every loader migrates legacy values.
  - Migration survives a round trip.
  - A legacy Windows project on disk exports **both** WAVs and re-imports its links.
  - Traversal is still rejected after conversion.
- The three P3.46.0 strict Windows xfails (`test_p3_28` export round trip and the two `test_p3_43` voice-path tests) now pass, and their markers are removed.
- Three older tests pinned the defective Windows value (`os.path.relpath` with `\`) for `preview_image`. They now expect the POSIX form: `test_p3_23::test_import_voice_avatar_runtime`, `test_p3_43::test_avatar_path_is_app_root_relative` and `test_p3_43::test_legacy_bare_avatar_path_migrates_on_load`.
