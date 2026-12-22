# P3.47 #3 — "Applies to" scope indicator (design, awaiting approval)

Status: IMPLEMENTED 2026-12-22 (approved by the user). As built:

- `ScopeStrip` in `ui/panels/right_panel.py`, under the panel header, with
  the same height in every state so the controls never move.
- One button per state: *Whole scene* (block) or *Make a block* (text
  selected in the block). Esc drops the text selection first, then the
  block scope.
- The block state also lists the block's own settings. The tooltip says
  that the voice and the generation settings always belong to the Scene.
- A selection that ends exactly at the end of a block now belongs to that
  block, not to the next one.
- Found on the way and fixed: after a block with a Character, the
  Character's voice stayed in the dropdown and could be saved as the
  Scene's voice (`_scene_voice_id`, `_voice_before_display`).
- Tests: `tests/test_scope_strip.py`.

> 2026-12-22: the Friendly / Advanced tabs are gone. If this is built, the
> strip goes under the panel header.

## 1. Problem (as the code behaves today)

- A Narration Block (`PromptBlock`, `engine/narration_blocks.py`)
  carries five semantic overrides: emotion, style, speed, pitch and
  delivery. There is **no** selection-scoped or sentence-scoped
  override anywhere. BUG-004 records that the token state flattens per
  category.
- In Blocks mode, a click or a text drag selects the block under the
  cursor. A later Emotion, Style or Prosody change, in Friendly or
  Advanced, writes an override on the **whole block**
  (`_update_block_override`). The text selection is ignored, and
  nothing says so. This is the "where do I click / what will this
  change" confusion.
- The only scope hint is a small tab-bar label that shows emotion only
  ("Emotion: Block Override" / "Emotion: Global Default"). The voice
  indicator reuses the same label, so the two overwrite each other.
- Esc never clears the block or text selection.

## 2. Proposal

An always-visible **APPLIES TO** strip directly under the
Friendly / Advanced tab bar. It is shared by both tabs, because both
tabs route through the same scope. It has three states:

| State | When | Strip | Action button |
|---|---|---|---|
| Whole Scene | Plain mode, or no valid block scope (`_block_scope_valid_id()` is None) | neutral grey: "Whole Scene (defaults)" | none |
| Block | Valid block scope, no text selection inside it | purple: "Block 2 · "Then a small light…"" | "Scene defaults (Esc)": clears the block scope |
| Selection in block | Valid block scope and a non-empty text selection inside that block | amber: "Block 2 — whole block", plus a note that changes still apply to the WHOLE block | "Whole block (Esc)": clears the text selection; "Make a block from the selection": the existing context-menu action |

Decisions in this proposal (each can be changed on approval):

1. **No automatic splitting.** A text selection never creates a block
   by itself. Making a block stays an explicit click, through the
   existing `_create_block_from_selection`, which carries the P3.46.1
   C2 split rules. Automatic splitting on every control change would
   create surprise blocks and touch the most sensitive code path.
2. **No new "selection override" model.** Real span overrides would
   reopen BUG-004 territory: model, prompt builder and persistence.
   They are out of scope for a UX round.
3. **Esc ladder** (after the existing MainWindow priorities: stop
   generation, exit fullscreen, close search):
   1. a text selection exists → clear it (state: Block);
   2. a block scope exists → clear the scope (state: Whole Scene).
4. The **tab-bar source label** stops showing emotion scope (the strip
   replaces it). It keeps only the voice source ("Voice: Character: …").
   `test_p3_39_token_integrity.test_source_indicator_shows_block_vs_global`
   is updated to assert the strip instead.
5. **Name format:** "Block N" uses the block's 1-based position. A
   custom block `label`, if set, wins. A quoted snippet of up to about
   18 characters is shown when the panel is wide enough (it is elided).

## 3. Invariants kept (P3.25 / P3.26 / P3.39)

- The strip only **reads** scope: `_block_scope_valid_id()` stays the
  single source of truth. No new write path.
- Phantom scope is impossible by construction. Every path that already
  emits `block_selected` (mode switch, Re-detect, delete, merge,
  create, Scene load) also refreshes the strip.
- "Scene defaults (Esc)" goes through the existing
  `block_selected(None)` route, not a new reset.
- Existing guards stay green: `TestB1FirstClick`,
  `TestGlobalVsBlockEmotion`, `TestStaleBlockScopeCleared`,
  `TestSceneStatePersistence`.

## 4. Implementation outline (after approval)

- `ui/panels/right_panel.py`: `ScopeStrip` widget under the tab bar;
  `RightPanel.set_scope(kind, block_name, snippet)`;
  `scope_clear_requested` and `make_block_requested` signals.
- `ui/panels/narration_editor.py`: a `selection_in_block_changed(bool)`
  signal from `selectionChanged`, and a public
  `clear_text_selection()`.
- `ui/main_window.py`: `_refresh_scope_strip()` called from
  `_on_block_selected` and on the selection signal; Esc ladder entries
  in `keyPressEvent`; the strip signals are wired to
  `block_selected(None)` and `_create_block_from_selection`.
- Tests: the three states; every invalidation path returns to Whole
  Scene; the Esc ladder; "Make a block" creates the block and switches
  the strip to Block; a selection drag across blocks reports the
  cursor-end block (current behaviour, kept).
- Batch track untouched.

## 5. Prototype

`docs/design/P3_47_3_scope_prototype.png` is the real MainWindow with a
mock strip inserted, shown top to bottom in the three states: Whole
Scene, Block 2, text selected inside Block 2. The editor tint in the
first frame comes from the mock (block 1 auto-selected after
detection); it is not part of the design.
