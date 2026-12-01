# P3.46.1 / C2 – Text typed at a block boundary belongs to a block

**Baseline:** P3.46.1 / C1 (`4d920d3`). **Branch:** `p3.46.1-c2-block-boundary`.
**Audit reference:** `GUINEO_P3.45.9_AUDIT_REPORT.md`, finding C2 (critical).

## 1. Defect

Narration Blocks generation (Generate Long) synthesizes **block-owned text only**. The single offset transform `NarrationBlockManager._apply_edit_to_blocks` (P3.44.9) left a block untouched when an edit sat exactly at its end (`e <= cs`), and only shifted it when the edit sat at its start (`ce <= s`). Text typed at either boundary was therefore owned by **no block** and was silently never spoken.

**Reproduction (audit, re-run on P3.46.1 / C1):** the text "Első mondat. Második mondat." is one block, `[0, 28)`. After appending " Harmadik mondat.", the block was still `[0, 28)` while the text was 45 characters long.

**The same loss in other places:**
- **Create Block from selection** inside a block: the head truncation (`end_offset = start`) ran first, so the tail branch (`end_offset > end`) could never fire, and the text after the selection lost its owner.
- **Unassigned text in general** (inside a gap, or left behind by Delete Block): a permitted state (`validate_block_ranges` deliberately does not fail on gaps), but it was dropped without any notice.

**What C2 is not about:** Generate Long's part splitting, where a long text is cut into parts and a sentence that does not fit moves to the next part, is unchanged. C2 decides which block owns the text at all. The splitter now simply receives all of it.

## 2. Fix

### 2.1 Boundary ownership in the single transform

For a pure insertion (`cs == ce`, `inserted_len > 0`), applied through every edit path (`on_text_changed`, `on_document_edit`, `on_multi_replace`):

- **Rule 5.** A block that **ends** at `cs` owns the insertion: `[s, e + inserted_len)`. Typing continues the block, including whitespace, so character-by-character typing (" ", "N", "e", "w") stays inside it.
- **Rule 6.** Otherwise, a block that **starts** at `cs` owns it: `[s, e + inserted_len)`. Its SFX and pause anchors move with its text. A **whitespace-only** insertion is not absorbed here, because blank lines pushed in front of a block carry no speech and a block must not start with blank lines. When the inserted text is unknown, rule 6 applies, since absorbing text can never drop it.
- **Adjacent blocks** (one ends where the next starts): the preceding block wins (rule 5), and the next block shifts.
- **An insertion strictly inside a gap** stays unowned (see 2.3).

Replacements and deletions are unchanged (P3.44.9 rules 1–4).

### 2.2 Create Block from selection

A block that spans the whole selection is first split at the selection end (`split_block`, which keeps the properties and the Character). After that, the head truncation leaves head, new block and tail all owned.

### 2.3 Unassigned text is never dropped silently

The new pure function `find_uncovered_text(blocks, text)` returns the non-blank passages owned by no block; whitespace-only gaps are ignored. Generate Long checks it right after the existing `validate_block_ranges` fail-closed gate and before any part is built. If anything is found, `MainWindow._confirm_uncovered_text` shows a modal warning:

- it lists the passages (offsets and snippet);
- **Cancel** is the default and also the Esc action: Generate Long stops;
- **Generate Without It** keeps the previous behaviour.

Unassigned text stays a permitted state, as P3.45.6 decided, but it is never silent. The test session defaults this prompt to "proceed" in `conftest.py`, because the modal `exec()` would hang the offscreen suite; the C2 tests patch it explicitly.

## 3. Deliberately not changed

- **Delete Block** still removes only the block, not its text, and does not hand the text to a neighbour, because that would silently change speaker or voice. The leftover text is reported by 2.3.
- **Re-add Missing** and **Combine** (Batch-track workspace repair) are not touched.
- **SFX/pause insertions on `split_block`.** These are pre-existing behaviour and out of scope.
- **A replacement starting in a gap and swallowing a block's head.** The P3.44.9 rule 4 removal/shift is kept. Any text left unowned is reported by 2.3.

## 4. Tests

`tests/test_p3_46_1_block_boundary_ownership.py` (new, 17 tests). 13 of them fail on the C1 engine and editor; the other 4 pin the deliberately unchanged cases.

- **Boundary ownership:**
  - the audit reproduction;
  - character-by-character typing after the last block;
  - typing at a block end;
  - typing in front of the first block;
  - typing at the start of a block after a gap;
  - adjacent blocks (the preceding block wins);
  - blank lines in front of a block stay outside;
  - text inside a gap stays unowned and is reported;
  - SFX anchors shift with text typed in front;
  - the exact-position path (`on_document_edit`) follows the same rule.
- **`find_uncovered_text`:** whitespace gaps are ignored; leading, middle and trailing passages are found; no blocks means no report.
- **Create Block from selection:** head and tail are kept, the tail keeps the Character, and the ranges are valid.
- **Generate Long:** Cancel stops before any part is built; Generate Without It proceeds; fully covered text does not prompt.

**Updated P3.44.9 tests.** Nine assertions (7 tests) pinned the defect, i.e. "inserted at the block start/end is OUTSIDE the block". They now expect the C2 ownership, and each one carries a P3.46.1 (C2) comment:

- `test_p3_44_9_block_offset_delete_integrity`:
  - `test_insert_at_block_start`
  - `test_insert_at_block_end`
  - `test_insert_before_first_block`
  - `test_insert_after_last_block`
  - `test_insert_delete_insert_delete_sequence`
  - `test_real_editor_typed_sequence`
  - `test_insert_position_sweep` (rows 30 and 60)
- `test_p3_44_9_1_block_gutter_scroll_sync::test_edit_identity_through_offset_engine`
- `test_p3_41_nb_batch_regression::test_edit_text_before_b1`. This is editor-geometry test code; no batch product code was touched.

**C1 hardening found by this gate.** A test uses a stub project manager without `dirty_projects`. `_unsaved_projects` and `_refresh_save_indicator` now treat such a manager as "nothing to save", instead of logging an error and falling back.

`test_insert_between_blocks` and `test_multiline_insertion` stay unchanged and green: blank lines in front of a block are not absorbed. In `test_insert_between_blocks` the inserted "\n\n" sits next to the existing "\n\n". The diff path therefore places the insertion at the start of block B, where whitespace is not absorbed.

## 5. Gate

Windows 11, one process: 1989 passed, 1 xfailed (P3.46.0-W1), 35 subtests, 0 failed (8 min 46 s). All five `tools/verify_*.py` PASS (functional integrity 80/80).
