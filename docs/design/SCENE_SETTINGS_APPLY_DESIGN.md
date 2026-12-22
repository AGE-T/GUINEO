# Apply settings to scenes — design and implementation record

Status: implemented 2026-12-15.

## Problem

The right panel always belongs to the active Scene: every Scene keeps its
own voice (`voice_profile_id`), delivery (emotion, style, speed, pitch,
delivery) and generation parameters. A Project has no settings of its
own. After a Book Import (24+ Scenes) the user wants to set the voice and
the token settings once and use them in every Scene — without breaking
what is already set or generated.

## Decision

A one-shot, previewed, undoable copy — not a silent overwrite and not
(yet) an inheritance model.

* Source: the active Scene (= what the right panel shows; it is saved
  first).
* Groups, each with a checkbox: **Voice**, **Delivery**, **Generation**
  (temperature, top_p, top_k, max_new_tokens, append_silence), **Seed**.
  Default: Voice + Generation.
* Targets: every other Scene of the Project, each with a checkbox and a
  preview of what would change (`temp 1 → 0.8 · voice anna → ferenc`),
  a badge (has audio / no audio / N overrides / no change / locked) and
  quick selection (all / no audio / none).
* Never changed: the text, Narration Blocks and their own overrides (a
  block's Character voice, a block's emotion / style / prosody — the row
  says how many keep their own), generated audio, combined outputs,
  music.
* Scenes with audio get `Scene.settings_changed_at`; while it is newer
  than the newest audio, the Scene row's voice icon tooltip says the
  settings changed after the last generation. Regenerating clears it
  (by time, no flag to reset).
* Locks: the whole action is refused while Generate All Scenes runs
  (`_chain_blocks`). While a batch / generation runs, the Scene bound
  to the batch dialog is shown locked and skipped. The active Scene is
  the source and is never a target.
* Undo: the dialog keeps the snapshot of every changed Scene (voice,
  delivery fields, parameters object, marker) and restores it exactly;
  both Apply and Undo save the project.

## Entry points

* Project menu → **Project Setup…** → *Copy from a scene* (since
  2026-12-22; no window of its own any more, and any Scene can be the
  source)
* The copy icon at the top of the right panel (next to the
  FRIENDLY / ADVANCED tabs).

## Code

* `engine/scene_settings_apply.py` — pure (Tier 1 whitelisted):
  `plan_apply`, `apply_settings`, `undo_apply`, `describe_change`,
  `block_overrides`, `settings_newer_than_audio`.
* `engine/models.py` — `Scene.settings_changed_at` (written only when
  set, tolerant read).
* `ui/panels/apply_scene_settings_dialog.py` — the dialog.
* `ui/main_window.py` — `_on_apply_scene_settings`, locks, save, the
  voice-icon tooltip note; `ui/panels/right_panel.py` — the icon button;
  menu entries in `menu_bar.py` / `top_navigation.py`.

## Later (not in this step)

Project defaults with inheritance (a field either follows the Project or
is the Scene's own; new Scenes start from the Project) — a larger model
change; the one-shot apply covers the need now.

Screenshots: `APPLY_SETTINGS_preview.png`, `APPLY_SETTINGS_done.png`.
Tests: `tests/test_scene_settings_apply.py` (14).
