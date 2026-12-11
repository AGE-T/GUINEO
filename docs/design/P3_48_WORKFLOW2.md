# P3.48 — Workflow round 2 (design record)

Scope: backlog items #8 (playback output device) and #9 (quick icons),
plus the audit findings the plan assigns to the same dialogs. The batch
track is untouched.

## #8 Playback output device

- **Setting**: `audio.output_device` = `{"name", "hostapi"}` or `null`
  (System default). It is stored by name, not by PortAudio index,
  because indices change between restarts and when devices are plugged
  in or out.
- **Applied from the next playback**: `Engine.play_audio` and
  `play_audio_from_position` read the setting each time, so no restart
  or extra wiring is needed. The current playback is not interrupted
  (backlog open decision: "next playback" chosen as the safer option).
- **One clean list** (`AudioManager.list_output_devices`): on Windows
  every device appears 3–4 times (MME with names cut at 31 characters,
  DirectSound, WASAPI, WDM-KS). The list shows the DirectSound entries:
  they have full names and resample GUINEO's 24 kHz mono stream.
  WASAPI shared mode refuses 24 kHz (`Invalid sample rate`, measured on
  the reference machine). "Primary Sound Driver" and the MME "Sound
  Mapper" aliases are hidden. On other systems the default device's host
  API is used. The current Windows default is marked (prefix match,
  because of the truncated MME name).
- **Missing device**: if the saved device is not present, playback uses
  the system default, and the status bar says so for 8 s. If the device
  is present but refuses to open (busy, format), playback retries once
  on the default with the same notice. A saved but disconnected device
  stays selected in Settings ("— not connected"), so opening and saving
  Settings does not silently drop the user's choice.

## #9 Quick icons (top bar)

The user chose the top icon row (option B in `P3_48_9_icon_location.png`).
Two `IconButton`s are placed after Export, behind a separator:
Generation History (clock, Ctrl+H) and Assemble Scenes → Combined Audio
(sound wave, Ctrl+Shift+A). They call the existing
`MainWindow._focus_history` (HistoryViewDialog) and
`_on_assemble_scenes` (AssembleScenesDialog). No second implementation
exists; the sidebar History header, the menus and the sidebar Assemble
Audio button keep working.

## Audit fixes in the same dialogs

- **Settings Save reset hidden parameters**: Save built a fresh
  `GenerationParameters`, so the seed went back to random and Allow SFX
  to its default. It now starts from `get_generation_parameters()` via
  `dataclasses.replace`.
- **Output Directory**: the editable field was never read. Every write,
  provenance record and Assemble lookup uses `<app>/outputs`, and the
  app root is derived from it. Its Browse button also computed the app
  root as `ui/`. Wiring a configurable folder would touch provenance,
  the output guard and the batch writer, so the field is now read-only,
  shows the real folder, and has an Open Folder button.
- **Reset to Defaults** also resets the device and the dialogue-silence
  keys.
- **Assemble filename**:
  - Windows-forbidden characters (`< > : " | ? *`) and control
    characters are replaced, and trailing dots and spaces are dropped.
  - Device names (`CON`, `NUL`, `COM1` …, also as `con.wav`) get a `_`
    prefix.
  - The never-overwrite-a-source guard compares paths with
    `normcase(realpath())`, so `Scene01.WAV` equals `scene01.wav` on
    Windows.

## Follow-up fix in this round: tiny pencil icons

User report: the pencil next to the Scene name and on the Scene rows
was extremely small. The theme's global `QToolButton { padding: 6px 8px }`,
plus a 4 px margin on the top-bar button, left an 8–12 px content box on
the 28 px buttons, so Qt shrank the 18–20 px icon. P3.47 #4's tests ran
without the theme and missed it. The three small icon buttons now set
padding 0. `TestIconsUnderTheme` renders them inside the real theme QSS.

## Tests

`tests/test_p3_48_workflow2.py` (28, fake `sounddevice`, no hardware) and
`TestIconsUnderTheme` (3) in `tests/test_p3_47_ux_round1.py`.
