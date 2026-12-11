# P3.47 — UX round 1 (design record)

Scope: development plan P3.47 items #1, #2 and #4. Item #3 (Selection /
Whole Block scope) needs its own design document and a screenshot
prototype approved by the user before implementation; it is not part of
this round. The batch track (`engine/batch_manager.py`,
`ui/panels/batch_generation.py`, batch orchestration in `main_window`)
is untouched, as agreed.

## #1 The active Scene is always visible in the sidebar

**Problem**: in a long Scene list (context list and Recents) the active
row could sit outside the scroll viewport after switching Scenes,
rebuilding the list, or resizing the window. The user lost track of
which Scene they were editing.

**Change** (`ui/panels/project_scene_sidebar.py`, `Sidebar`):

- `reveal_active_rows()` finds the active row in both lists (Scene id,
  or Character id in the Character context list) and calls
  `QScrollArea.ensureWidgetVisible(row, 0, 6)`. A row already in view
  does not move the list.
- `_schedule_reveal_active()` reveals immediately and once more on the
  next event-loop turn (a single child `QTimer(0)`), after the layout
  has settled. It is called from `set_active_scene`, from
  `set_context_list`, and on a Resize of either scroll viewport (event
  filter).
- An unknown or missing active id does nothing.

## #2 Default-voice warning, and no state leak into a new project

**Problem A**: a Scene without a default voice (or one pointing at a
deleted voice profile) gave no hint. Generation then falls back, for
lines without a Character voice, to no reference at all, i.e. a random
voice per run.

**Change** (`ui/panels/right_panel.py`, `FriendlyView`): a warning row
under the Selected Speaker card, driven by `set_voice_info` (all paths
that load a Scene's voice call `set_selected_voice_id` first, then
`set_voice_info`):

| state | text |
|---|---|
| voice profile found | hidden |
| id set, profile missing | "This Scene's voice no longer exists. …" (`deleted`) |
| no id | "No default voice for this Scene. …" (`missing`) |

The "Select Voice" button emits the same `change_voice_clicked` as
"Change" (the lightweight voice picker). `voice_warning_kind()` exposes
the state (`""`, `"missing"`, `"deleted"`) on `FriendlyView` and the
`RightPanel` facade. Amber, not red: generation still works.

**Problem B** (audit, state leak): `_on_new_project` and the no-Scenes
branch of `_load_native_project` created the first Scene and only
called `clear_text()`. The previous Scene's voice, emotion, style,
prosody, parameters and blocks stayed in the panels, and the next save
wrote them into the new project.

**Change** (`ui/main_window.py`): both paths now call
`_load_scene_state(scene)` like New Scene does; the new project's first
Scene inherits only the editor mode (workflow continuity, same as New
Scene).

## #4 Icons, click targets, keyboard

- **HiDPI icons** (`ui/icon_registry.py`, `_render`): every icon now
  carries a raster for 1.0, 1.5, 2.0 and each connected screen's own
  device-pixel ratio, each tagged with `setDevicePixelRatio`. Before,
  a single `size × size` pixmap was upscaled (blurred) at 150 % / 200 %
  Windows scaling. Logical size is unchanged.
- **Click targets**: `ROW_ACTION_BTN_PX = 28` for the small row action
  buttons; the Character row's delete button grows from 26 to 28 px.
  The Scene rename pencil and the Scene bar edit button were already
  28 px; tests now hold all three at ≥ 28 px.
- **Keyboard** (`_SceneRow`, `_CharacterRow`): rows take focus
  (`StrongFocus`, Tab order); Enter / Return / Space opens the Scene or
  selects the Character; F2 renames (Scene rows only where renaming is
  offered); Esc in the Character inline rename cancels without
  committing. A focused row uses the hover style, so focus is visible.

## Tests

`tests/test_p3_47_ux_round1.py` (18 tests): 6 for #1, 6 for #2 on a
real `MainWindow` (the new-project test fails on the old code: the
previous Scene's emotion survived), 6 for #4. The #1 and #2 tests were
checked against the old code and fail there.
`tests/test_p3_44_4_sidebar_scale.py`: the scope guard that pinned the
Character delete button at 26 px now expects 28 px (intended change).

Gate (Windows 11, one process): 2068 passed, 1 xfailed, 49 subtests,
0 failed; all five `tools/verify_*.py` PASS.
