# P3.46.2 / B – New updater

**Baseline:** P3.46.2 / A (`2147d3d`). **Branch:** `p3.46.2-updater-model-pin`.
**Audit reference:** `GUINEO_P3.45.9_AUDIT_REPORT.md`, findings H1, H2, H3, H12.

## 1. Defects of the old `update.bat`

| Finding | Problem |
|---|---|
| H1 | `[System.IO.Compression.ZipFile]` was used without `Add-Type`. On stock PowerShell 5.1 every update failed with "Extraction failed". |
| H2 | The `.bat` extracted itself. cmd reads a batch file by byte offset, so after the file changed it ran random line fragments. |
| H3 | Entry names went into `Join-Path` unchecked (zip-slip: `../../Startup/x.bat`). There was no integrity check, and any ZIP renamed to `SpeechStudio_clean.zip` was accepted. |
| H12 | Only `.py .txt .bat .md .yaml .yml` files were taken, so the 77 PNG/SVG/TTF/WEBP assets never updated. Files deleted upstream stayed. The backup folder name depended on the locale and was never verified. There was no rollback. |

## 2. Design

### 2.1 `tools/guineo_update.py` (standard library only)

1. **Find the ZIP:** `GUINEO_*.zip` in the app folder, or `--zip`.
   - Two or more candidates → refused, and the message names them.
   - A folder without `SpeechStudio.py` and `bootstrap.py` → refused.
2. **Integrity:** the SHA-256 must match `<zip>.sha256` (the existing release convention, `sha256sum` format) or a `checksums.txt` line for the ZIP's name. No checksum, a wrong one, or one for another file name → refused.
3. **Staging** (`_update_staging/`). Each entry is checked:
   - These are refused: absolute paths, drive letters, `..`, NUL, Windows-invalid names, trailing dot or space, symlink entries, duplicates (case-insensitive), and a resolved path outside staging.
   - A single wrapping folder (`GUINEO/…`) is stripped.
   - Data folders and `__pycache__` are never taken from the ZIP.
   - The release must contain `SpeechStudio.py`, `bootstrap.py`, `engine/__init__.py` and `ui/main_window.py`.
4. **Plan:**
   - *replace* = install files present in both the install and the release;
   - *add* = new files;
   - *delete* = install files the release no longer ships. A file is deleted only if it sits inside one of the release's own top-level folders (`engine/`, `ui/`, `assets/` …), or the previous install manifest (`.guineo_install_manifest.json`) says it was installed.
   - A user's own top-level file (`my_notes.txt`, the downloaded ZIP) is never removed.
5. **Backup:** every *replace* and *delete* file is **copied** to `_update_backups/<YYYYmmdd-HHMMSS>/`, verified by SHA-256 against the original, and described in `update.json`. A failed verification → refused before any change.
6. **Install:**
   - Every file is written as a temp file, then `os.replace`.
   - Deletions follow, and empty folders are removed.
   - The manifest is written last.
7. **Rollback:** any exception during step 6 restores every touched file from the backup and removes every added file (temp files included).
   - Success → "nothing changed".
   - If the restore itself fails → the message lists what failed and points to the backup; it never claims success.
8. Staging is always removed. Only the last 3 backup runs are kept.

**Never touched:** `settings`, `voices`, `outputs`, `presets`, `models`, `logs`, `temp`, `projects`, `.cache`, `venv`/`.venv`, `.git`, `releases`, `_update_*`.

### 2.2 `update.bat` (thin launcher)

- Picks a Python: `venv\Scripts\python.exe`, then `py -3.11`, then `python`.
- Copies the updater to `%TEMP%\guineo_update_<random>.py` and runs it with `-I` (isolated: no script-folder or CWD imports), `--pause` and `--remove-self`. The temp copy deletes itself; it never deletes the installed `tools\guineo_update.py`.
- **H2:** the run and `exit /b` sit in one parenthesised block as the last lines. cmd parses the whole block before running it, so it never reads `update.bat` again after the updater has replaced it. `exit /b` returns the updater's exit code: 0 = installed, 1 = refused (unchanged), 2 = unexpected error.
- No PowerShell at all.

### 2.3 Transition

The old `update.bat` cannot install the new format, and it fails anyway on PS 5.1 (H1). The READMEs (EN, HU, START_HERE) now say: when coming from P3.46.1 or older, extract the new ZIP over the folder **once**; it contains no data folders. If `update.bat` finds no `tools\guineo_update.py`, it prints the same instruction.

## 3. Verification

**Real Windows end-to-end run through `cmd` (scratchpad `e2e_update.py`):**

1. The shipped **P3.45.9 ZIP** was extracted into a folder whose name contains a space, plus user data (settings, project, voice, model config, output).
2. The new `update.bat` and updater were copied in (the one-time transition).
3. A release ZIP of the current tree was built, with its `.sha256`.
4. `cmd /c update.bat` was run.

| Check | Result |
|---|---|
| Checksum | OK |
| Files | 339 staged; 324 replaced, 15 new |
| Exit code | 0 |
| Release files | all 339 byte-identical to the tree |
| User data | byte-identical |
| Staging | removed |
| Backups | 1 backup folder |
| Temp copy | removed |
| `update.bat` replaced while running | no stray execution (H2) |

**Tests:** `tests/test_p3_46_2_updater.py`, 33 tests and 14 subtests.

| Area | Covered |
|---|---|
| Happy path | full file set incl. assets, upstream deletion, user data, data folders inside the ZIP, prefix strip, `checksums.txt`, backup content, staging cleanup, manifest-based top-level deletion, backup pruning |
| Refusals, install byte-identical | no ZIP, two ZIPs, no checksum, wrong checksum, checksum for another file, damaged ZIP, `..`, absolute, drive and backslash paths, symlink, not a release, incomplete release, not a GUINEO folder |
| Rollback | replace failure → byte-identical restore; delete failure → restore; restore failure → honest report; bad backup → refused before any change |
| Other | `safe_entry_name`, `main` exit codes, `--remove-self` safety, stdlib-only, the static `update.bat` contract |

`tests/test_p3_37_branding_documentation.py`: the old `SpeechStudio_clean.zip` contract pins are replaced by the new contract.

## 4. Residuals

- **A clean-machine test P3.45.9 → P3.46.2** with the real release ZIP is the user's step (plan §P3.46.2 / 3).
- **Locked files:** if GUINEO is still running, Windows locks some files. The install then fails and rolls back, and the message says so. There is no process detection.
- **Release channel:** the ZIPs still live in the repo's `releases/` folder. GitHub Release assets with a `checksums.txt` are supported by the updater, but moving to them is a separate, public step.
