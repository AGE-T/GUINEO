# P3.51 Locks during generation, opening projects, and the player

Status: implemented 2026-12-22 (user request).

## Why

During Generate All Scenes the top project list, Recents and the left lists
could still load another project. The chain works on the active project, so it
could get stuck or save the wrong one. Projects also switched on any click.

## Opening a project

A click selects a project; **Open**, a double click or Enter switches to it.
This holds for the top project list, Recents, All Projects, and Recents Scenes
and Characters that belong to another project. Scenes of the open project are
still one click. The open project is never reloaded.

## Locks

| Action | One Scene / Batch | Generate All Scenes |
|---|---|---|
| Switch, create or import a project, export it | locked | locked |
| Switch, create, move or rename a Scene | free | locked |
| Text, blocks and settings of the Scene being generated | read-only | read-only |
| Other Scenes | free | locked |
| Delete, setup wizard, Assemble, render, export | locked | locked |
| Playback, History, voice profiles | free | free |

- `MainWindow._generation_state()` is the only source: chain, batch, single
  or nothing. A voice sample (`preview`) locks nothing. A paused batch counts.
- `_refresh_generation_lock()` applies it. It runs on start, end and Scene
  load, and every 400 ms while something runs, so a lost event cannot leave
  the window locked.
- Handlers also check (`_busy_blocks`, `_edit_blocks`, `_chain_blocks`), so
  shortcuts and signals are covered, not only the greyed buttons.
- `GENERATION_STARTED` is emitted inside the worker pool's lock. The refresh
  is therefore a queued signal; a direct call would deadlock.
- From the right panel, "Apply settings to scenes" still works on Scenes that
  are not being generated.
- The strip in the project bar shows the Scene, the part and **Stop**.

## Player

New audio loads by itself only when nothing is playing or paused. Otherwise
"New part ready" appears; pressing it loads the newest file. It also holds
back auto-play.
