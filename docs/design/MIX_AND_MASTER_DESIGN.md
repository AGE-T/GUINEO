# Mix & Master — design record (planned, not started)

Status: design agreed with the user on 2026-12-13; extended 2026-12-14
with the **timeline** and **audiobook export** (§13), which now set the
order of work (§13.8 replaces the M1–M5 order of §9). **T1, T2 and T3
implemented 2026-12-14** (§13.11–13.13); T4–T5 open.

Earlier music decisions (2026-12-01, GUINEO_P3.46_FEJLESZTESI_TERV.md
§P3.50) still apply: music belongs to the Scene (no project-level music
track); clips placed with equal free gaps, or snapped to block starts;
music gain −14 dB re. source, adjustable, default in Settings; music
copied to `projects/<id>/music/`; output 48 kHz stereo, MP3 up to
320 kbps; streaming (chunked) rendering; speech unchanged except the
voice balance decided on 2026-12-13 (§4.1).

## 1. Goal

After a long generation (Generate Long, Generate All Scenes) the user
needs to:

- even out the loudness of different voices / Characters / Scenes (the
  parts are generated separately and come out at different energy);
- add music per Scene, ducked under speech;
- shape the sound (EQ) and finish it to a delivery target (loudness
  preset + true-peak limiter);
- do all of this **afterwards** too, on a combined file that was made
  without normalisation;
- listen while doing it.

Non-goals: a multitrack editor / DAW, per-word editing, effects beyond
EQ / dynamics / ducking, changing generation or the Batch track.

## 2. Current state (2026-12-13)

- `engine/combined_audio.py` `_normalize_to_lufs` is an **RMS
  approximation**, not ITU-R BS.1770 / EBU R128 loudness: no K-weighting,
  no gating. It acts on the whole combined file only. When the gain
  pushes a peak over 0 dBFS it scales the whole file down (a gain change,
  not a limiter).
- The Assemble dialog offers "Normalize to −18 LUFS" (that function) and
  MP3 export (FFmpeg).
- Audio format throughout: 24 kHz, mono, float32 WAV.
- Combined outputs record their provenance (`build_combined_output_entry`:
  `scene_ids`, `audio_asset_ids`, `source_scenes`) — enough to rebuild a
  combined file from its parts (§7).
- `Scene.music_track` is a decision (music belongs to the Scene), not
  code yet.
- The Assemble dialog is **modal** (`dialog.exec()`); the Batch window is
  not. With Assemble open nothing can be played (§6).
- Installed audio libraries: numpy, soundfile, sounddevice. No scipy.

## 3. Placement and workflow

The Assemble window grows into two steps:

1. **Assemble** — today's screen: Scene order, output choice, file name.
2. **Mix & Master** — levelling, music, EQ, limiter, loudness preset,
   preview, meters.

"Assemble" without visiting step 2 keeps working as today (with the
real loudness measurement once M1 lands). Every render writes a new
"Combined vNN" version; sources are never modified (existing rule).
Mix settings are saved with the project (per Scene for music, per
project for the master chain) so a re-render is reproducible.

## 4. Signal chain

Order (per part → per Scene → master):

1. **Voice balance** (decided 2026-12-13, see §4.1): one gain per
   voice to a common speech level (default −18 LUFS), then each part
   pulled towards its voice's level according to its block tags and the
   *Dramatic range* setting. Intentional acting energy (whisper, shout)
   is kept; technical level differences are removed.
2. **Music per Scene** (`Scene.music_track`): file (WAV; MP3 through
   FFmpeg, resampled to 24 kHz), start offset, gain, fade in/out, loop.
   **Ducking**: a speech-activity envelope (from the levelled speech,
   RMS over 50 ms windows with hysteresis) lowers the music by a set
   amount (default −12 dB) with attack 150 ms / release 600 ms.
3. **Master EQ**, 4 bands (RBJ biquads, second-order sections):
   high-pass (default 80 Hz), low shelf, peaking "presence" (default
   3 kHz), high shelf. Default: high-pass on, the rest flat.
4. **Optional gentle compressor** (later; not in M1–M5 unless needed).
5. **True-peak limiter**: ceiling default −1.0 dBTP, look-ahead 5 ms,
   release 50–200 ms (programme dependent), true peak measured with 4×
   oversampling (BS.1770-4 Annex 2).
6. **Final loudness to the preset target** (gain before the limiter,
   iterate once if the limiter changed the loudness by > 0.5 LU).

### 4.1 Voice balance (levelling without flattening the acting)

Two different things must not be mixed up: the **level** of a voice (a
technical difference — one clone came out quieter) and the **acting
energy** of a part (intended — a whisper, a shout). Levelling every part
to the same LUFS would make a whisper as loud as a shout. Therefore:

1. **Measurement.** Speech-gated loudness per part: BS.1770 K-weighting,
   measured only over speech-active segments (energy VAD, 50 ms windows,
   hangover 200 ms), so pauses and short parts do not skew it. Parts
   under 1 s of speech are not measured; they inherit their voice level.
2. **Voice base level.** For each voice (Character voice, else the
   Scene voice — the same precedence as generation) the base level is
   the **median** speech loudness of its *untagged* parts (no Style
   Whispering / Shouting / Singing, no strong Delivery override). If a
   voice has no untagged part, the median of all its parts is used.
3. **Voice gain.** `g_voice = L_target − L_voice_median`, clamped to
   ±12 dB. Every voice now sits at the same speech level.
4. **Part adjustment.** Each part keeps a share of its deviation from
   its intended level:

   ```
   intended = L_voice_median + tag_offset(part)
   g_part   = g_voice + (1 − r) · (intended − L_part)
   ```

   where `r` is the *Dramatic range* (0 = every part exactly at its
   intended level, 1 = raw differences kept; default 0.5) and
   `tag_offset` comes from the block tags: Whispering −6 LU,
   Shouting +3 LU, Singing 0, untagged 0 (table editable in the
   preset; strong emotions may get ±1–2 LU later). The limiter (§4, step 5)
   catches shouted peaks.
5. **Timbre (optional, with M3).** Long-term average spectrum per voice;
   a smoothed corrective EQ towards a chosen reference voice, capped at
   ±6 dB per band, so a dull and a bright clone sound alike.
6. **Within a part (optional).** Slow, gentle speech compression
   (≈2:1, attack 20 ms, release 250 ms, ≤4 dB gain reduction) so quiet
   word endings are not lost.
7. **Prevention at the source.** Reference samples are levelled to a
   common loudness when imported into the voice library, and noisy or
   very quiet samples are flagged (the model copies the reference
   energy). Existing voices: a one-off "Check voices" report.

**UI — Voice balance table** (Mix step): one row per voice with measured
base level, suggested gain, a manual trim slider (±6 dB), solo preview;
the *Dramatic range* slider above it; a warning when two voices still
differ by more than 3 LU after balancing; tagged parts listed with their
offset under each voice (expandable).

## 5. Presets (user decision 2026-12-13)

Loudness targets are presets, not fixed numbers; the earlier open
"−14 dB" question is answered by choosing a preset.

| Preset | Integrated loudness | True-peak ceiling | Notes |
|---|---|---|---|
| Podcast | −16 LUFS | −1.0 dBTP | common podcast platform target |
| YouTube / streaming | −14 LUFS | −1.0 dBTP | platform normalisation level |
| Audiobook (ACX) | RMS −23 … −18 dB, aim −20 | peak ≤ −3 dBFS | ACX also needs a noise floor ≤ −60 dB; the preset checks and reports it |
| Custom | user value | user value | |

Presets store the whole master chain (EQ, limiter, target, Dramatic
range, tag offsets) and can be
saved by the user like the existing generation presets.

## 6. Listening while assembling (UX)

Today the Batch window is non-modal (the bottom player works during
generation), Assemble is modal (nothing can be played). Proposal:

- **Assemble becomes non-modal.** While it is open, actions that would
  change what it shows are locked (project switch, deleting a Scene,
  starting a generation) — the same mechanism as the Scene-chain lock.
  The bottom player, History and the sidebar stay usable.
- **Preview inside the window**: a ▶ on every Scene row loads that
  Scene's selected output into the bottom player; after a combine the
  new file is loaded there automatically and its name is shown in the
  player (two earlier backlog items).
- **Mix preview**: renders a 20–30 s excerpt around the cursor with the
  current settings in a worker thread; an **A/B** toggle switches between
  processed and raw. Plays through the bottom player.

## 7. Mastering an existing combined file

Entry: a "Master…" action on each Previous Assemblies row (and on
combined entries in History). It opens step 2 with that file as input
and always writes a new version.

- **Preferred path — re-assemble from sources.** The combined entry
  lists the audio assets it was made from; if all files exist, the parts
  are reloaded, levelled per part (§4.1) and re-assembled with the new
  settings. Fixes voice-to-voice differences.
- **Fallback — whole file.** If any source is gone: loudness to target
  plus limiter on the combined file only; the dialog says that voice
  differences cannot be fixed this way.

## 8. UI

- **Left**: track list — Scenes with their voices (level meter, measured
  LUFS, gain applied), a music lane per Scene (file, gain, mute).
- **Centre**: overview waveform (speech + music) with the ducking curve;
  click to place the preview cursor. Not an editor.
- **Right (Master)**: preset selector; EQ curve with 4 draggable points
  (QPainter); limiter ceiling; target loudness; meters before → after:
  integrated LUFS, short-term max, true peak, loudness range (LRA).
- **Report**: per Scene loudness; warning when two voices differ by more
  than 3 LU; ACX checks for the Audiobook preset.
- Style: the unified toolbar style (dark-grey tool buttons, lavender
  checked state, one coloured primary action).

## 9. Milestones

| | Scope | Replaces / delivers |
|---|---|---|
| **M1** | BS.1770 + speech-gated measurement, voice balance (§4.1: voice base level, tag offsets, Dramatic range), Voice balance table, report, reference-sample check on import | replaces the RMS approximation; fixes "voices at different energy" without flattening the acting |
| **M2** | true-peak limiter, loudness presets (§5) | delivery targets; answers the −14 dB question |
| **M3** | 4-band EQ with the curve | |
| **M4** | music per Scene, ducking | `Scene.music_track` in code |
| **M5** | non-modal Assemble, row preview, mix preview with A/B, meters, "Master…" on existing files | §6, §7 |

M1 is useful alone: a "Balance voices" option with the Voice balance
table and the report in the Assemble window.

## 10. Technical choices

- **scipy** (BSD) as a new runtime dependency for `sosfilt` / resampling;
  added to `requirements.txt`, installed by the bootstrap.
- Loudness: own BS.1770 implementation (small, fully testable) or
  `pyloudnorm` (MIT). Decide at M1; own code avoids a second dependency.
- **Not** `pedalboard`: GPLv3.
- All processing in float32/float64 numpy, in a worker thread with
  progress and cancel; the UI thread only draws.
- New engine module (`engine/mastering.py`): pure functions
  (measure, level, eq, limit, duck) taking and returning arrays — the
  Assemble code calls them; no Qt in the engine.

## 11. Tests

- Loudness accuracy against EBU Tech 3341 / 3342 reference signals
  (1 kHz sine at −23 LUFS etc., tolerance ±0.1 LU), synthetic pink noise.
- Voice balance: two voices whose untagged parts sit at −12 and −24 LUFS
  end within ±0.5 LU of each other; with r = 0 every untagged part lands
  on the target ±0.5 LU, with r = 1 the raw differences are unchanged;
  a Whispering part stays 6 LU (±0.5) below its voice; voice gain clamp
  respected; parts under 1 s of speech inherit the voice level; pauses do
  not change the measured level (speech-gated).
- Limiter: no true-peak sample above the ceiling (4× oversampled check);
  silence and DC-free signals stay unchanged.
- EQ: magnitude response at the band centres within ±0.2 dB of the
  design.
- Ducking: music level under speech equals the set reduction ±1 dB.
- Provenance: "Master…" re-assembles from the recorded assets; missing
  asset → fallback path, never a silent skip.
- No change to generation, Generate Long or the Batch track.

## 12. Open points

- ~~Level per part or per Character~~ — decided: per voice, parts
  adjusted by tags and Dramatic range (§4.1). Tag offsets and the default
  r = 0.5 to be checked on real material (FUZES project) at M1.
- Default speech level −18 LUFS before the master target, or level
  straight to the preset target.
- Music sources and licensing are the user's responsibility; the app
  stores only the path (portable path rules apply).

## 13. Timeline and audiobook export (user request 2026-12-14)

> "Első körben a zenei rész kellene timelineal, ezt esetleg fel lehetne
> már készíteni a hangoskönyv exportra, az ajánlott funkciókkal."

The timeline is no longer "last" (P3.46 plan b2): it is the main
surface of the Mix & Master window from the first milestone. The whole
assembly (one Scene = one chapter after Book Import) is laid out end to
end, so the same model drives music placement, preview and the chapter
marks of the audiobook export.

### 13.1 Window

A **non-modal** "Mix & Master" window (§6 rules: while open, actions that
change what it shows are locked; the bottom player keeps working). It
opens from the sidebar Assemble button (step 2 of Assemble) and from
"Master…" on a combined entry (§7).

```
┌ toolbar: ▶/■  position  zoom − / fit / +   Auto-place ▾   Preset ▾   Export… ┐
├──────────────────────────────── timeline ──────────────────────┬ inspector ──┤
│ Chapters  │01 Bevezetés │02 Első fejezet …   │03 Második …  │ │ selection:  │
│ Speech    │▁▃▅▃▂▅▆▃ ▂▃▅ │▃▅▆▅▃▂▃▅▆▃▂▅▆▃▂▃▅▆ │▂▃▅▆▅▃▂▃▅▆▃ │ │ chapter /   │
│  blocks   │ ' '  ' ' '  │ '  ' '  '  ' ' '   │ '  ' '  '   │ │ clip /      │
│ Music     │[intro.mp3]  │      [theme.mp3]   │  [theme.mp3]│ │ master      │
│  ducking  │ ‾‾\_/‾‾     │      ‾\__/‾‾       │  ‾‾\_/‾     │ │             │
├───────────┴─────────────┴────────────────────┴─────────────┤ meters      │
│ overview of the whole book (drag the view window)           │ LUFS / TP   │
└──────────────────────────────────────────────────────────────┴─────────────┘
```

### 13.2 Lanes

1. **Chapters** — one segment per Scene in Assemble order, named after
   the Scene; the gap between segments is the **chapter pause**
   (`inter_scene_silence`, default 2.0 s for audiobooks). These segments
   ARE the export chapter marks (§13.6). Click = select the chapter;
   double-click = zoom to it.
2. **Speech** — waveform overview (min/max peaks) of each Scene's
   selected combined output, or of its selected parts when no combined
   output exists; thin ticks at Narration Block starts (the snap points).
   Read-only: the timeline never edits speech.
3. **Music** — clips, each owned by the Scene it starts in, and kept
   inside it (no clip crosses a chapter boundary — decision 2026-12-01).
   Drag to move (snaps to block starts with Shift held — or always, by a
   toggle), drag the corners for fade in/out, the clip's gain line
   vertically; right-click: replace, delete, loop to fill. The computed
   **ducking curve** is drawn over the music lane.
4. **Overview** — the whole book in one strip with the visible window;
   drag to scroll. A 7-hour book must stay navigable.

Playhead: click anywhere to set it; Space plays from the playhead through
the bottom player (§13.5).

### 13.3 Auto-place

Per Scene or for all Scenes, from the toolbar: **Equal gaps** (default)
or **Snap to block starts** (decision 2026-12-01). Never overlaps,
never leaves the Scene; if the clips do not fit, the Scene is marked and
nothing is placed silently wrong. Placement is deterministic and can be
re-run; manual moves are kept until the user re-runs it.

### 13.4 Data model

- `Scene.music_track` (new, persisted with the Project; POSIX paths;
  absent = no music): `gain_db`, `duck` {`depth_db` −12, `attack_ms` 150,
  `release_ms` 600, `eq_1k`}, `clips` [{`id`, `path` (inside
  `projects/<id>/music/`), `start_s` (Scene-relative), `in_s`, `out_s`,
  `gain_db`, `fade_in_s`, `fade_out_s`, `loop`}].
- `Project.mix` (new): master chain settings (§4, §5 preset), chapter
  pause, and `audiobook` metadata: title (default: the book title from
  Book Import), author, narrator, year, cover image path (copied into
  the project), description.
- Derived, not stored: Scene start times on the timeline (Assemble order
  + durations + chapter pause).
- Cache: waveform peaks per audio file in `projects/<id>/cache/peaks/`
  (keyed by file path + size + mtime), computed in a worker the first
  time; a 7-hour book at 24 kHz is ~600 M samples, so drawing never reads
  audio directly.

### 13.5 Preview

Space / ▶ renders 30 s from the playhead with the current mix settings
(worker thread, streaming renderer) and plays it in the bottom player;
next 30 s pre-rendered while playing. **A/B** switches processed / raw
speech. Clip edits invalidate only the affected window.

### 13.6 Audiobook export

"Export…" opens one dialog with profiles:

| Profile | Output | Notes |
|---|---|---|
| **M4B audiobook** | one `.m4b`, AAC 64–128 kbps (default 96, mono speech-only / stereo with music), chapter marks from §13.2, title/author/narrator/cover | FFmpeg (`ffmetadata` chapters, cover as attached picture). Disabled with a note when FFmpeg is missing. |
| **ACX (Audible)** | one MP3 per chapter, 44.1 kHz, 192 kbps CBR, plus opening/closing credits files if present | room tone 0.5–1 s at the head and 1–5 s at the tail of each file; checks RMS −23…−18 dB, peak ≤ −3 dB, noise floor ≤ −60 dB; report lists any failing chapter |
| **MP3 per chapter** | `NN – Title.mp3`, 48 kHz, up to 320 kbps, ID3 tags (track number = chapter) | |
| **Single file** | WAV 48 kHz stereo or MP3 | today's combined output with the mix |

Common rules: every export is a new versioned output; sources and the
speech-only combined outputs are never modified; the export report
(per chapter: duration, integrated loudness, true peak, ACX checks,
limiter activity) is saved next to the files. File names are made safe
by the existing `sanitize_output_filename`.

### 13.7 Ties to Book Import and the parked backlog

- Book Import already names Scenes `NN – <chapter title>`; those names
  become chapter titles and file names without editing.
- The "pause between chapters" of the parked audiobook-export item is
  the chapter-pause setting here.
- The parked QA check (speech recognition) can later mark parts on the
  Speech lane; the timeline reserves a marker row for it.

### 13.8 Milestones (replace the order in §9)

| | Scope | Uses |
|---|---|---|
| **T1** | Non-modal Mix & Master window; Chapters + Speech lanes with cached peaks, block ticks, zoom/scroll/overview, playhead, preview of raw speech in the bottom player; auto-load of the combined file in the bottom player with its file name (two 2026-12-13 backlog items) | §6, §13.1–13.2 |
| **T2** | Music: import into the project, clips on the Music lane (drag, fades, gain), auto-place (equal gaps / block starts), ducking with its curve, mixed preview with A/B; `Scene.music_track` persisted | §4 step 2, §13.3–13.5 (old M4) |
| **T3** | Real loudness (BS.1770, speech-gated), voice balance table, true-peak limiter, presets incl. Audiobook (ACX); meters | old M1 + M2 |
| **T4** | Audiobook export: M4B with chapters and metadata, ACX per-chapter MP3 with room tone and checks, MP3 per chapter, single file; export report | §13.6 |
| **T5** | 4-band EQ with the curve; "Master…" on existing combined files | old M3 + §7 |

Each step is usable on its own: after T1 the book can be reviewed on a
timeline; after T2 it has music; after T4 it is a deliverable audiobook.

### 13.9 Technical choices (additions)

- Timeline widget: one custom `QWidget` with `QPainter` (lanes drawn
  from cached peaks, culled to the visible range), not `QGraphicsView` —
  fewer objects, predictable performance on long books.
- Renderer: `engine/mastering.py` gains a streaming mix renderer
  (chunk = 10 s, overlap for filters/limiter look-ahead) used by preview
  and export alike, so what is heard is what is exported.
- Export encoding: FFmpeg for AAC/M4B and MP3 (already used for MP3);
  the app writes the WAV chunks and an `ffmetadata` file, FFmpeg muxes.

### 13.10 Tests (additions)

- Timeline layout: Scene start times = cumulative durations + chapter
  pause; chapter marks in the M4B metadata equal those times (±1 ms).
- Clip rules: a clip can never cross its Scene's end; auto-place never
  overlaps; manual position survives save/load.
- Peaks cache: invalidated when the file changes; drawing reads no audio.
- Export: per-chapter files count and order; ACX checks on synthetic
  signals (pass and fail cases); room tone length; FFmpeg missing →
  M4B/ACX disabled with a message, WAV still works.
- No change to generation, Generate Long or the Batch track.

### 13.11 T1 implementation record (2026-12-14)

- `engine/mix_timeline.py` (pure): `build_layout` (Scenes in Assemble
  order, audio from `resolve_scene_output`, chapter pause between them;
  a Scene without usable audio keeps its place with an **estimated**
  length and status *not generated* / *needs review*), block marks from
  the Scene Combined lineage (`sources` + `silence_ms`), streamed
  min/max peaks at 50 bins/s cached in `projects/<id>/cache/peaks/`
  (key: path + size + mtime), `reduce_peaks` per pixel column.
  Whitelisted for UI import (architecture manifest Tier 1).
- `Project.mix` (new, written only when set): `chapter_pause_s`
  (default 2.0 s).
- `ui/panels/mix_timeline_widget.py`: ruler, Chapters lane, Speech lane
  (waveform + dashed, labelled block starts), playhead; click = playhead
  + select, double-click = zoom to chapter, wheel = scroll, Ctrl+wheel =
  zoom, Space = play, PageUp/PageDown = previous/next chapter,
  Home/End. `OverviewStrip`: the whole book, drag to move the view.
- `ui/panels/mix_master_window.py`: non-modal window (File → Mix &
  Master…, Ctrl+Shift+M) with toolbar (Play/Pause, Stop, position,
  zoom − / Fit / +, Chapter pause, Refresh), inspector (chapter, start,
  length, audio, blocks, file; Play chapter, Open Scene), summary line.
  Playback = raw speech of the chapter through the bottom player from
  the playhead; at the end of a chapter it continues with the next one
  that has audio; clicking while playing jumps. Peaks load in a
  background thread. The window refreshes on activation (fingerprint of
  Scenes / outputs) and after every combine.
- Deviation from §6: no main-window locks in T1 — the window is
  read-only and refreshes itself; locks come with the editing
  milestones (T2).
- Bottom player: the file name is drawn in the waveform's top-left
  corner (tooltip = full name); after a Scene Combine or an Assemble the
  new file is loaded into the player (no auto-play, never while
  something is playing) — the two 2026-12-13 backlog items.
- Real-data check: AtomiSzokasok S01 (Combined v02, 2:26, blocks at
  0:00 and 0:35) followed by the 23 imported book chapters: 24 chapters,
  7:04:41; peaks 0.22 s first time, 5 ms from cache. Screenshots:
  `MIX_T1_timeline_book.png`, `MIX_T1_timeline_zoom.png`.
- Tests: `tests/test_mix_timeline.py` (17).

### 13.12 T2 implementation record (2026-12-14)

- `Scene.music_track` (new, written only when set): `gain_db` (default
  −14 dB), `duck` {`depth_db` −12, `attack_ms` 150, `release_ms` 600,
  `threshold_db` −35}, `clips` [{`id`, `path` (app-root-relative POSIX),
  `name`, `source_s`, `start_s`, `length_s`, `in_s`, `gain_db`,
  `fade_in_s` (2 s), `fade_out_s` (3 s), `loop`}].
- `engine/music_mix.py` (pure, whitelisted Tier 1):
  - import: the file is copied to `projects/<id>/music/` (same name and
    size = reused, otherwise a numbered name); MP3/WAV/FLAC/OGG/AIFF
    through libsndfile 1.2.2 (MP3 decode included).
  - placement: `auto_place` equal gaps / snapped to block starts (order
    kept, never overlapping, never outside the chapter; refuses without
    change when it does not fit); `move_clip` (drag limits),
    `clamp_clip` (chapter length changed → clip kept inside).
  - ducking: speech activity per 20 ms frame (threshold, 250 ms
    hangover, look-ahead = attack) → linear attack/release ramps to the
    depth; the same curve is drawn from the cached peaks.
  - `render_chapter`: speech only resampled (never changed), music with
    level, clip gain, fades, loop and ducking; safety limiter at
    −1 dBFS (1 ms blocks, vectorised). The report says whether the
    limiter acted and whether the **speech alone** is over the ceiling
    (AtomiSzokasok S01 peaks at +0.2 dBFS → a T3 loudness item, not a
    music problem).
  - `render_preview_file`: whole chapter → 48 kHz mono 16-bit WAV in
    `projects/<id>/cache/mix/`, keyed by speech file + track; 4 kept.
    S01 (2:26, 2 clips): 0.7–1.0 s first time, instant afterwards.
- Timeline: **Music** lane — clips with name, fade ramps and the
  ducking curve; click selects, drag moves inside the chapter
  (neighbours and edges stop it, snaps to block starts within 8 px,
  Esc cancels).
- Window: *Add music…* (to the selected chapter, several files at
  once; if they do not fit, the new clips are shortened evenly to 90 %
  of the chapter, refused below 5 s), *Auto-place* (snap to block
  starts / equal gaps), *With music* (A/B: mixed preview vs raw
  speech), chapter inspector with *Music level* and *Ducking*, clip
  inspector (start, length, gain, fades, loop, Remove; an edit that
  would overlap a neighbour is undone). Changes are saved 0.4 s after
  the last edit (and on close) through `music_changed` → project save.
- Still no main-window lock: music edits touch only `music_track`; a
  text edit / new combine only changes the chapter length and the clips
  are clamped when rendered.
- Screenshots: `MIX_T2_music_clip.png`, `MIX_T2_music_chapter.png`.
- Tests: `tests/test_music_mix.py` (24).

### 13.13 T3 implementation record (2026-12-14)

- `engine/loudness.py` (pure numpy, no scipy in the app): BS.1770-4 /
  EBU R128 — K-weighting (libebur128 biquads for any rate, applied as
  their impulse response with FFT overlap-add; equal to the recursive
  filter within 1e-6), gated integrated loudness, short-term max, LRA
  (Tech 3342), 4× oversampled true peak (128-tap Kaiser windowed sinc,
  only blocks within 6 dB of the loudest sample), RMS, noise floor
  (quietest 0.5 s), and a **true-peak limiter** (1 ms blocks, 5 ms
  look-ahead, 100 ms release, re-checked up to 3 passes — heavy
  limiting otherwise leaves ~0.1 dB inter-sample overs). Reference: a
  1 kHz sine at −23 dBFS reads −26.0 LUFS mono (−23 stereo) at 48 /
  44.1 / 24 kHz. 20 min of 24 kHz audio: all meters ≈ 3.5 s.
- `engine/mastering.py` (pure, whitelisted Tier 1): presets (§5) —
  **Audiobook (ACX)** RMS −20 dB / −3 dBTP with the ACX checks (RMS
  −23…−18, peak ≤ −3, noise floor ≤ −60), **Podcast** −16 LUFS / −1,
  **YouTube / streaming** −14 / −1, **Custom**, **Off** (−1 dB safety
  only). Default for new projects: Audiobook. Settings in
  `Project.mix["master"]` (preset, target, ceiling, voice_balance,
  speech_level_lufs −18, dramatic_range 0.5, tag_offsets, voice_trims).
- Voice balance (§4.1) as designed: parts from the Scene Combined
  lineage (voice = the asset's voice profile, else the Scene voice; tag
  = the block Style Whispering / Shouting / Singing), loudness per part
  (parts < 1 s not measured), voice level = median of untagged parts
  over the **whole book**, gain to the speech level (±12 dB) + manual
  trim, part gain with the Dramatic range formula; gains change at part
  starts (inside the silence) with 10 ms ramps. Part measurements are
  cached per speech file in `projects/<id>/cache/loudness/`; the window
  measures the whole book in the background when it opens.
- Chain per chapter: voice gains → music with ducking from the levelled
  speech → gain to the preset target → true-peak limiter (one more
  iteration when the limiter moved the level by > 0.5). The preview
  report (before/after meters, gain, limiter, checks) is cached next
  to the preview WAV.
- Window: inspector tabs **Chapter / Master / Voices**. Master: preset,
  target and ceiling (editable in Custom), Balance voices, Speech level,
  Dramatic range, meters before → after for the selected chapter with
  the preset checks, *Measure chapter*. Voices: one row per voice
  (level, gain, trim ±6 dB), warning above 3 LU spread. The A/B switch
  is now **Mixed** (whole chain) vs raw speech. The chapter tab shows
  the raw chapter loudness and true peak.
- Not changed: the Combine / generation "normalize to −18 LUFS" (RMS
  approximation, P3.22 §55) stays as it is — changing it would change
  generation and batch outputs; real loudness applies in Mix & Master.
- Deferred: user-saved presets (they store the whole chain incl. EQ →
  T5), timbre matching (§4.1 step 5), in-part compression (step 6),
  reference-sample levelling on import (step 7).
- Real data: S01 raw −18.6 LUFS, **+0.25 dBTP** (the over seen in T2);
  through Audiobook: RMS −20.0, −3.0 dBTP, all ACX checks pass (gain
  −1.5 dB, limiter −2.1 dB); Podcast: −16.2 LUFS, −1.0 dBTP. Measuring
  the chapter (render + meters) 3.2 s. The ACX noise-floor check passes
  on digital silence between parts — ACX wants room tone; the T4 export
  adds it.
- Screenshots: `MIX_T3_master.png`, `MIX_T3_voices.png`.
- Tests: `tests/test_mastering.py` (20).

### 13.14 T4 implementation record (2026-12-14)

- `engine/audiobook_export.py` (no Qt, whitelisted Tier 1): the four
  profiles of §13.6 through the same chain as the *Mixed* preview
  (voice balance over the whole book → music with ducking → master
  preset → true-peak limiter), rendered at the export rate.
  - **M4B**: one `.m4b`, AAC mono 64/96/128 kbps (default 96), chapter
    marks from the exact rendered lengths (FFmpeg `ffmetadata`,
    `-map_chapters`), title / author / narrator (composer) / year /
    genre "Audiobook", cover as attached picture.
  - **ACX**: one MP3 per chapter, 44.1 kHz, 192 kbps CBR, 0.75 s head
    and 2 s tail with **room tone** (−72 dB RMS, deterministic noise)
    under the whole file, so the noise floor is real and ≤ −60; ACX
    checks re-measured on the padded file; > 120 min flagged.
  - **MP3 per chapter**: `NN – Title.mp3`, 48 kHz, ID3 (track n/N).
  - **Single file**: WAV 48 kHz 16-bit (works without FFmpeg) or MP3,
    chapter pauses included. Mono at T4; stereo since §13.16.
- Sources (speech and music) are resampled by **FFmpeg with soxr**
  into a work folder before mixing (the preview's linear resampler is
  never used for an export; without FFmpeg the single WAV falls back to
  it and the report says so).
- **Codec safety**: lossy files are mastered 0.5 dB under the preset
  ceiling, then **decoded and measured after encoding** (streamed in
  30 s chunks); the report lists the encoded true peak per file and
  fails the check if it is over the ceiling. This caught a real defect:
  FFmpeg's native AAC encoder with its default *twoloop* coder put a
  +1 dB click (6 samples) into the S01 export at 96 kbps; the *fast*
  coder (now used) does not, at −3.3 dBTP for a −3.0 ceiling.
- Every export is a new folder `outputs/exports/<book>_<profile>_vNN`
  with `export_report.json` + `.txt` (per chapter: length, LUFS, true
  peak, gain, limiter, checks; encoded peaks; resampler). Cancel or an
  error removes the folder; nothing outside it is written.
- Dialog (`ui/panels/audiobook_export_dialog.py`, *Export…* in the
  window toolbar): profile radios with notes (FFmpeg profiles disabled
  without FFmpeg), metadata, cover, bitrate / file type, the chapters
  left out (no usable audio), background export with progress bar and
  Cancel, result line and *Open folder*. The values are kept in
  `Project.mix["export"]` (book title defaults to the project name).
- Speed-ups found on the way (loudness): true-peak oversampling uses
  FFT convolution over runs of candidate blocks (one pass for dense,
  limited audio); a chapter through the whole chain ≈ 2.5 s for 2:26.
- Real data (S01 twice + music clip + cover): M4B 10.6 s, ACX 13.6 s,
  MP3 11.1 s, single WAV 8.0 s for 4:51; ffprobe shows the chapters
  (0 / 147.66 s), tags, cover, 44.1 kHz 192 kbps for ACX; decoded ACX
  file −20.1 LUFS, −3.2 dBTP, noise floor −73 dB; all checks pass.
- Screenshots: `MIX_T4_export.png`, `MIX_T4_export_done.png`.
- Tests: `tests/test_audiobook_export.py` (19).

### 13.15 T5 implementation record (2026-12-15)

- **Master EQ** (`engine/eq.py`, pure, whitelisted Tier 1): four
  RBJ biquad bands — high-pass (default 80 Hz, Q 0.707, on), low shelf
  200 Hz, presence peak 3 kHz, high shelf 8 kHz (all 0 dB) — gains
  ±12 dB, frequency ranges per band. Flat bands are skipped; the whole
  EQ becomes one cached impulse response applied by FFT convolution
  (chunk-continuous with `context`). `response_db` draws the curve and
  matches the filtered sine levels exactly (band centres within 0.01
  dB; high-pass −3.01 dB at its corner).
- **In the chain**: `DEFAULT_MASTER["eq"]`; `master_finish` applies the
  EQ first, then measures again, so the gain still lands on the preset
  target (an EQ boost cannot push the chapter off target). The *Off*
  preset skips the EQ as well. The preview cache key contains the
  master settings, so an EQ change re-renders the preview.
- **Saved presets**: `APP_ROOT/presets/master_presets.json`, app-wide,
  `{version, presets: {name: …}}`. A preset keeps base preset, target,
  ceiling, voice balance, speech level, dramatic range, tag offsets
  and EQ — **not** the voice trims (they belong to a project's voices).
  They appear with ★ under the built-in presets; any edit clears the
  `user_preset` marker; *Save…* / *Delete* next to the combo.
- **Master page UI** (`ui/panels/eq_curve_widget.py`): EQ on/off,
  description, *Reset*, and the curve — log 20 Hz–20 kHz × ±12 dB, four
  draggable points (sideways = frequency, up/down = gain in 0.5 dB
  steps), wheel = Q, double-click = reset that band, right-click = band
  on/off. Saved and replayed on release.
- **Master… on existing files** (`engine/master_file.py`, §7): source =
  a Previous Assemblies entry or any audio file; always a **new** file
  `<name>_Mastered_vNN.wav` next to the source + a JSON report, the
  source is never changed.
  - *Rebuild* (every chapter file of the assembly exists): each
    chapter goes through `audiobook_export.render_final` — voice
    balance over the whole book, the Scene's music with ducking
    (optional), EQ, gain, limiter — joined with the assembly's own
    silence. Fixes voice-to-voice differences.
  - *Whole file* (a chapter file is gone, or a plain file): streamed in
    30 s chunks — pass 1 measures (new `loudness.StreamMeter`, equal to
    `measure` to 0.01 on S01), pass 2 EQ + one gain + true-peak limiter
    with 1 s of history and 50 ms look-ahead across chunk joins; if the
    limiter pulled the level > 0.5 dB off target, one more pass. The
    plan says why it fell back and that voice differences can't be
    fixed.
  - A new Previous Assemblies entry with `mastered_from`,
    `mastered_from_path` and `master` (method, preset, LUFS, TP); the
    source entry stays.
- **Dialog** (`ui/panels/master_file_dialog.py`): source (newest first,
  mastered ones tagged) + *Browse…*, preset (project settings / built-in
  / saved), method line in green (rebuild) or amber (whole file),
  music on/off, MP3 copy (FFmpeg), output name, background run with
  progress and Cancel (nothing written), result line, *Open folder*.
  Entry points: *Master…* on every Previous Assemblies row of the
  Assemble dialog, and Project → *Master Existing Audio…*. Refused while
  generation or Generate All Scenes runs.
- Real data (FUZES, 3 chapters, 1:46): rebuild 5.5 s, −19.6 LUFS /
  RMS −20.3 dB / −3.0 dBTP, ACX checks pass; whole-file podcast 1.6 s,
  −16.5 LUFS / −1.0 dBTP.
- **Preset-first UI** (user decision, 2026-12-15: the main UX must not
  be raw values). The Master page shows named choices with a one-line
  note each:
  - *Loudness*: the §13.4 presets + saved ★ presets;
  - *Voice tone* (`eq.TONE_PRESETS`): Natural (default, HP 80 Hz only),
    Warm, Clear, Bright, Less boom, Less harsh, Broadcast, No EQ — all
    gentle (≤ 3.5 dB above 300 Hz);
  - *Dynamics* (`mastering.DYNAMICS_PRESETS`): Even 25 %, Natural 50 %,
    Dramatic 80 % of the raw part differences.
  The exact values (target, ceiling, speech level, dramatic range, EQ
  curve) sit under a folded **Fine-tune** section; a manual change shows
  the choice as *Custom (fine-tuned)* (`match_tone` / `match_dynamics`
  recognise the presets from the stored values, no schema change);
  picking *Custom* opens Fine-tune. The Master… dialog has the same
  *Voice tone* choice ("As in Mix & Master" by default).
- Stereo music: done in §13.16.
- Screenshots: `MIX_T5_master_eq.png` (presets), `MIX_T5_master_finetune.png`
  (Fine-tune open), `MIX_T5_master_file.png`, `MIX_T5_master_file_done.png`.
- Tests: `tests/test_eq_master.py` (21).

### 13.16 Stereo music (2026-12-15)

- **Choice** (export dialog, *Channels*, stored in
  `Project.mix["export"]["channels"]`): **Auto — stereo when the music
  is stereo** (default) / Mono / Stereo. A note beside it says what the
  book will be ("→ stereo (the music is stereo)"). One format for the
  whole book (`chapter_channels`: Auto = stereo when any used music clip
  is a stereo file — `music_mix.resolve_channels`).
- **Mix** (`render_chapter(..., channels=2)`): the voice stays mono and
  sits in the centre (the same signal on both sides); the music is read
  in stereo (`music_mix._read`; a mono music file goes to both sides,
  more than two channels → the first two). Ducking, fades and gain are
  the same on both sides. The average of the two sides equals the mono
  mix exactly.
- **Meters** (`loudness`): every function takes 1-D (mono, unchanged)
  or (n, 2). Loudness = BS.1770 sum of the K-weighted channel energies
  (weight 1.0 for L/R), so a centred voice reads +3 LU in stereo — the
  way players and platforms measure it; the LUFS presets level to the
  target either way. RMS and the noise floor use the channel mean of
  x² (a centred voice reads the same RMS as mono — the ACX/RMS presets
  give the same RMS in both). Peaks and true peak = the louder channel.
  `StreamMeter` keeps (samples, channels) internally and stays equal to
  `measure` (tested chunked).
- **Limiter / EQ**: `true_peak_limit` and `music_mix.safety_limit` are
  **linked** (one gain curve from the louder channel — the image never
  moves); `apply_eq` runs per channel. The mono path is bit-identical
  (tested).
- **Export**: the FFmpeg writer takes `-ac 2` (interleaved 16-bit), the
  WAV writer `channels=2`, the chapter pause and the ACX head/tail are
  stereo silence, the ACX room tone is the same on both sides; the
  source cache converts the music with `-ac 2` (the voice always
  `-ac 1`); the post-encode peak check decodes stereo (no downmix);
  the report has `"channels"`.
- **Master…**: a rebuild follows the export's Channels choice; a
  whole-file master keeps the source's channels (stereo stays stereo,
  linked limiter).
- **Preview** plays what the export makes: the window resolves the
  export choice per chapter; a stereo preview has its own cache key
  (`"stereo"` added), mono preview keys are unchanged (no re-render of
  existing caches).
- Unchanged: generation, Long, batch, the Combine/RMS normalize — this
  is only the Mix & Master chain.
- Real check (S01 voice + *Brisa de Tarde*, stereo MP3, 90 s,
  Audiobook preset): M4B 48 kHz / 2 ch, RMS −20.07 dB, TP −3.10 dB after
  AAC; single WAV 2 ch, L–R correlation 0.999 (music stereo under a
  centred voice). The noise-floor check fails the same way in mono
  (music under the voice), not a stereo effect.
- Screenshot: `MIX_STEREO_export.png`. Tests: `tests/test_stereo_mix.py`
  (19).

### 13.17 Open bugs (reported by the user 2026-12-18, not fixed yet)

Recorded only; to be investigated and fixed later. Project: "Atomi
szokások_a_konyv" (8:12:18 total).

1. **Add music only places clips in the first chapter.** After
   Add music… the Music lane has clips only under "01 – Bevezetés"; the
   later chapters get nothing.
   Screenshot: `MIX_BUG_music_first_chapter.png`.
   Finding: `add_music_files` adds the files to the SELECTED chapter only
   (by design since T2), and the first chapter is selected when the
   window opens. Nothing in the UI says so, and there is no way to give
   music to the whole book in one step. To decide: a scope choice
   (this chapter / every chapter) or a clear label.
2. **Preview render fails with an out-of-memory error.** While the
   preview was rendering (around 0:05:21), the error box said:
   "Could not render the preview: Unable to allocate 528. MiB for an
   array with shape (69165056,) and data type float64".
   69,165,056 samples is about 24 minutes at 48 kHz mono, held as
   float64, so the preview seems to build a long span in memory at once.
   Screenshot: `MIX_BUG_preview_memory.png`.
3. **Choppy, robotic sound during playback, now and then.** Not yet
   reproduced; the cause is not known. It may be linked to #2 (memory
   pressure or render work blocking the audio feed).
4. **No way to start the music over.** The placed music is saved with
   the project (`Scene.music_track`), so reopening the window shows the
   same clips. The only removal is Remove clip, one clip at a time in the
   clip panel. Missing: "Clear music" for the chapter and for the whole
   book (with Undo or a confirm).

### 13.18 Fixes for 13.17 (2026-12-18)

1. **Add music scope.** Add music is a menu: "To “<selected chapter>”…"
   or "To every chapter…". Every chapter: the files are imported once,
   then added to every chapter with audio and auto-placed per chapter;
   chapters without room keep what they had and are listed.
2. **Out of memory.** Measured on the real book: the whole-chapter path
   peaked at 9–16 GB (24–35 min chapters, mono/stereo). New
   `engine/chapter_stream.py`: chapters longer than 10 min are rendered
   in 30 s windows (each rendered 50 ms past its end and trimmed, so the
   resampler sees across the seam) into a float temp file, metered with
   `StreamMeter`, then EQ + gain + true-peak limiter chunk by chunk
   (`master_file._write_whole`, the "Master…" chain) with the same
   "limiter moved the level > 0.5 → once more" rule. Peak 0.3–0.5 GB.
   Same integrated loudness, LRA, gain and limiter values; true peak
   within 0.02 dB; sample difference −75 dB (synthetic signals:
   identical). Used by the preview and by the export (`render_final`);
   chapters up to 10 min keep the whole-array path unchanged.
3. **Choppy playback.** The limiters' per-block release loop (Python,
   ~0.6 s per pass on 24 min, several passes) held the interpreter and
   starved the playback callback while a render or measurement ran.
   `loudness.release_ramp` does it vectorised (same values within
   2e-6). The output stream opens with `latency='high'`.
4. **Clear music.** "Clear music" menu: from the selected chapter / from
   the whole book (asks first), "Undo clear" restores the clips. The
   music files stay in the project folder.

Screenshot: `MIX_FIX_music_menus.png`. Tests: `tests/test_mix_fixes_1218.py`.

### 13.19 Request (user, 2026-12-18): listen without full renders — done, see 13.20

User's words (summary): in Mix & Master the user wants to listen to the
material after any change WITHOUT waiting for a long render. Could a
render cover only a small part (around the playhead) and playback use
that, so a change does not start rendering everything? Could GPU
acceleration speed up long renders? A **RENDER ALL** button is wanted.

Notes for the design (not decided):
- Today the mixed preview renders the WHOLE current chapter (24–35 min
  on the book: about 1 min since the chunked path, §13.18) and restarts
  after any music or master change.
- Window preview: `chapter_stream` already renders any 30 s window. The
  preview could render the window at the playhead (+ the next ones ahead
  while playing) and cache windows by a key of (speech, track, voice
  balance, master). Catch: the master gain to the target needs the whole
  chapter's loudness. It can come from one cached measurement pass (or
  the existing loudness cache) so windows start in about a second; the
  true-peak limiter is local and works per window with context.
- Changes then only invalidate the windows they touch (a music clip
  edit → the windows under that clip; a master change → every window,
  but lazily, only when played).
- RENDER ALL: render every chapter's preview in the background, with
  progress and cancel, so later playback is instant everywhere.
- GPU: torch/CUDA is available (the TTS model uses it), and the FFT
  convolutions (K-weighting, EQ), oversampling and resampling would run
  much faster there. But the GPU is busy while generating, and part of
  the time is file reading and Python glue. Window rendering + caching
  + several CPU chunks in parallel may give most of the gain first; GPU
  as an option to measure after that.

### 13.20 Render all (2026-12-22)

13.19's first half (listen without a full render) was the windowed
playback (`engine/mix_window_preview.py`, 2026-12-18). This is the second.

- **Render all** (toolbar, next to Export) runs every chapter that is not
  up to date through the export chain in the background (up to 4 at once)
  and keeps it: 24-bit FLAC + JSON in `projects/<id>/cache/renders`
  (`engine/chapter_renders.py`). The button becomes **Stop render**;
  finished chapters are kept and the next run goes on from there. The
  footer shows "Rendering… n / m" and later "n of m chapters rendered".
- It renders for the export settings last used (profile → codec margin
  on the ceiling, sample rate, channels). Changing between lossy profiles
  keeps the renders; ACX (44.1 kHz) or WAV needs its own.
- **Export** reads the up-to-date chapters and renders only the rest. It
  never writes to the store. ACX room tone is added at export.
- **Mixed playback** reads its windows from an up-to-date chapter (48 kHz
  profiles), otherwise renders them live as before.
- **What makes a chapter outdated:** speech file, music track or music
  files, master settings, length, sample rate, channels, or a
  voice-balance gain that moved by more than 0.1 dB. The tolerance is
  needed because the voice levels are book-wide medians: without it one
  re-recorded chapter would outdate the whole book.
- Export is refused while Render all runs (both use up to 4 chapters'
  worth of memory). Rendering goes on when the window is closed; it stops
  when another project is opened or the app quits.
- Scratch files are written without a forced disk sync
  (`chapter_stream.open_scratch`): on the user's disk the sync took about
  half of the render time, in exports too.
- GPU: not used. Not measured.

### 13.21 One window with Master Existing Audio (2026-12-22)

- Two pages: **Book timeline** and **Finished audio** (§7, a dialog of its
  own before; `MasterFilePanel`). "Master…" in the Assemble window closes
  it and opens the second page on that entry. The Project menu entry
  *Master Existing Audio…* is gone.
- Opened from the **Mix & Master** button above *Assemble Audio* in the
  left panel, the Project menu or Ctrl+Shift+M.
- A mastered file goes to the project it was started for, also when
  another project was opened meanwhile.
- Right panel: one grid of labels and fields; no field may ask for more
  width than the panel has (the page used to be cut off on the right).
