# Mix & Master — design record (planned, not started)

Status: design agreed with the user on 2026-12-13; phase number to be
assigned when work starts. Code: none yet. Implementation runs in
milestones M1–M5 (§9), each usable and testable on its own.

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
