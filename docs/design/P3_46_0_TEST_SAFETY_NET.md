# P3.46.0 – Test safety net (Windows-correct, single-process suite)

**Baseline:** P3.45.9 (`c4161b5`).
**Branch:** `p3.46.0-test-safety-net`.
**Scope:** test code, test infrastructure and `tools/verify_architecture.py` only. **No product (engine/ui) code changed.** The Batch Process product code is out of scope by owner decision.

## 1. Why

The P3.45.9 audit (2026-11-26) found that the suite was not a usable safety net on Windows, the platform the product ships for:

| Symptom (Windows 11, Py 3.11.9, PySide6 6.11.1) | Root cause |
|---|---|
| 111 failures per file (default cp1252 codec) | 151 test `open()` calls read UTF-8 sources with no `encoding` |
| 16 failures in UTF-8 mode | Path-separator, cross-drive and case-insensitive-FS assumptions; offscreen font metrics; real audit defect C3 |
| Single-process run stalls at ~42 % | 70 857 widgets / 3 648 top-level windows still alive; each `apply_theme()` re-polished all of them (> 3 min per theme switch) |
| `test_p3_25_audit_remediation.py` hangs in one process | OPEN_BUGS P3.27B-E1: a real generation with no model opened an unanswered modal `QMessageBox` |
| Results depend on file collection order | 33 modules each `setdefault()` their own torch fake; whichever was imported first won |

## 2. Changes

| # | Change | Files |
|---|---|---|
| 1 | `encoding="utf-8"` inserted into 151 text-mode reads and writes (AST-located, mechanical, no other edits) | 19 test files |
| 2 | Case-sensitive engine-submodule lookup (`from engine import Engine` matched `engine/engine.py` on NTFS); POSIX paths in violation messages | `tools/verify_architecture.py` |
| 3 | Normalised path comparisons where the product joins a POSIX-relative path onto the root | `test_p3_35`, `test_p3_44_history_player_load`, `test_p3_44_4_feedback_format_audit` |
| 4 | `commonpath` across drives (session temp dir on C:, repository on F:) treated as "not inside" | `test_p3_45_6_closeout_notification_icon` |
| 5 | Geometry-persistence tests use sizes above the dialog's minimum width, which is font-dependent | `test_p3_35` |
| 6 | UNC filename case: Windows `ntpath` yields no basename, so `save_wav` rejects the name instead of sanitising it. This is equally safe (nothing is written) and is now asserted per platform | `test_p3_28` |
| 7 | One canonical session-wide torch/transformers fake, installed in `conftest.py` before any test module is collected | `tests/conftest.py` |
| 8 | P3.27B-E1 fixed: SS-M02 stubs `BatchManager.start` instead of submitting a real generation; the dialog and queue are cleaned up | `test_p3_25_audit_remediation` |
| 9 | Module-boundary sweep of all leftover top-level widgets (`trylast`, after class/module finalizers; DeferredDelete flushed with `sendPostedEvents`) | `tests/conftest.py` |
| 10 | Test environment documented | `requirements-dev.txt` (new) |

## 3. Known failures kept visible (`xfail(strict=True)`, Windows only)

These tests are deliberately **not** weakened. They fail on Windows because of real defects. `strict=True` makes the gate fail as soon as the defect is fixed, which forces the marker to be removed.

| Test | Defect | Planned fix |
|---|---|---|
| `test_p3_28 …::test_roundtrip_provenance_and_combined` | Audit C3: writers store `os.sep` paths and export/import rejects backslashes | P3.46.1 |
| `test_p3_43 …::test_export_reimport_roundtrip` | Audit C3 | P3.46.1 |
| `test_p3_43 …::test_edit_mode_replace_and_remove_avatar` | Audit C3 | P3.46.1 |
| `test_p3_30 …::test_batch_dialog_p328_buttons_readable` | P3.46.0-W1: the versions-popover button `sizeHint` is 18 px against a 20 px target with Segoe UI | Batch track (deferred) |

## 4. How to run the gate

```
python -m venv .venv-test
.venv-test\Scripts\python -m pip install -r requirements-dev.txt
.venv-test\Scripts\python -m pytest tests
```

- **Windows:** leave `QT_QPA_PLATFORM` unset (native platform) for pixel-accurate results. The offscreen platform also passes, but it uses different font metrics on Windows.
- **Headless Linux:** set `QT_QPA_PLATFORM=offscreen`.
- **No `--deselect` and no chunking needed:** the whole suite runs in one process.

## 5. Not in scope / follow-ups

- The per-module `setdefault()` torch fakes (now no-ops) and the 18 copied `FakeHiggsModel` classes are left in place to keep this round's diff minimal. Consolidation is a mechanical follow-up.
- Source-pinning tests (~20 %) are unchanged; they are tracked as technical debt in the audit report.
- Pre-existing stderr noise remains in batch-dialog tests whose fake project manager lacks `list_projects`. It is identical with and without this round's changes and harmless.
