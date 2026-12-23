# Native engine: faster generation, any GPU, less Python

Status (2026-12-23): N0 trial done, the user chose **CUDA 16-bit**; **N1/N2 built** (section 11). **N4 built** (section 12), **N5 built: PyTorch is gone** (section 13). N3 batching is open.
Questions: how do we move everything but the UI to native code, as in DENOISER, and how do we make
generation faster and more parallel?

## 1. Summary

- Generation is slow because of **Python overhead, not the GPU**. About 88 of the ~92 ms per audio frame
  goes into launching small GPU operations one by one. The GPU mostly waits.
- A native C++ engine for this exact model already exists: **audio.cpp** (ggml, Apache-2.0; CUDA, Vulkan,
  HIP, CPU). Recommendation: try that first instead of writing our own from zero.
- Parallel generation is worth adding **inside one model** (batching), not with several threads or copies.
- Of our own ~25,700 engine lines, only the audio DSP gains from C++. Project, batch and text logic uses
  almost no computing time; porting it adds risk and no speed.

## 2. What we measured (RTX 5070 12 GB, i9-9900)

RTF = generation time / audio length; lower is better. The model produces 25 frames per audio second, so
40 ms per frame is real time.

| What | Result | Source |
|---|---|---|
| Real generations, 2026-12-18 (333) | median RTF **2.33** | `settings/history` |
| Fit over that day's normal takes | ~**92 ms per frame**, no growth with length | same |
| All 1,719 stored takes | 22.2 h of generation for 8.1 h of audio | same |
| GPU while the app generates | 31-42 % busy, **~65 W of 250 W** | `nvidia-smi dmon` |
| CPU while the app generates | one thread at 95 % of a core | thread times |
| Same 36-layer loop, tiny width (GPU maths ~free) | **70-88 ms per frame** | test A |
| Same, batch of 8 | 87 ms, i.e. no extra launch cost | test A |
| Rewritten lean Python loop | 66-77 ms: rewriting in Python does **not** help | test B |
| Same loop replayed as one CUDA graph | **5-10 ms** | test B |
| Real width, CUDA graph, batch 1 | median 21.6 ms, best 16.0 ms (RTF ~0.4-0.55) | test C |

Test B's three variants gave bit-identical outputs in fp32; a control with one changed prompt vector did
differ, so the comparison is able to fail.

Limits of these numbers:

- The app was open, and generating during part of the tests, so times are pessimistic and noisy.
- Test C reuses one layer's random weights 36 times to fit in the free VRAM. It gives the cost of the maths,
  not a real generation. It leaves out the codec and the delay-pattern bookkeeping.
- Batch 2 at real width gave 58 ms under contention and batch 4 did not finish. **Batch gain on this card is
  not established.**

Two side findings:

- On 2026-12-18 three takes ran at RTF ~11. Cause unknown; VRAM spilling over into system memory is a
  candidate, since the app holds 10.9 GB of 12 GB. A smaller engine would remove that risk.
- The bundled model code passes `past_key_values`, which transformers says it will **remove in 5.40.0**. We
  run 5.25.0, but `requirements.txt` allows anything below 6. Pin `<5.40` until we are off transformers.

## 3. What DENOISER teaches

DENOISER had the same problem: ~1,800 kernel launches per step, 3.9 ms of real GPU work, the rest overhead.

| DENOISER did | Use here |
|---|---|
| Whole step as one fixed-shape graph, explicit state | Yes. This is where the speed comes from |
| State stays on the GPU, bound once | Yes, for the KV cache |
| GPU layer behind one small interface (`gpu.h`), DirectML or CUDA | Same idea; ggml already provides it |
| Inference on its own thread, UI never waits | Yes |
| Every port compared with the Python reference (SNR, max error) | Yes, as the acceptance gate |
| ONNX Runtime + DirectML | **Not first choice**, see below |

Difference in scale: DENOISER's model is 58 M parameters (256 MB); Higgs is a ~4 B Qwen3 (8.5 GB in 16 bit).
With ONNX we would have to export it, solve quantization, and write the sampler, delay pattern, tokenizer and
codec ourselves. ggml runtimes are built for this kind of model and bring 8-bit weights along.

## 4. Engine options

| | A. CUDA graph inside PyTorch | B. audio.cpp | C. Own engine (ONNX or ggml) |
|---|---|---|---|
| Expected RTF | ~0.4-0.6 (test C) | 0.10-0.11 Q8, 0.15-0.16 16-bit **as published, GPU not named** | like B at best |
| Non-NVIDIA | no | Vulkan / HIP builds; **not confirmed for Higgs** | yes, with work |
| VRAM | ~as now | published peak 5.9 GB (Q8), 9.1 GB (16-bit) | like B |
| PyTorch still needed | yes | no | no |
| Cancel mid-take | yes, own loop | not in the pinned v0.9.9 library (ABI 0.7) | yes |
| Several takes at once | we write it | **not in its Higgs code today** | we write it |
| Work / risk | small / low | small to try, medium to integrate / young project | large / high |

Memory speed sets a floor on this card: every frame reads all weights once, so roughly 11 ms (RTF ~0.27) in
16 bit and 6 ms (RTF ~0.15) in Q8 for a single take. Do not expect the published numbers here for one take.

**Recommendation: B, with A as the fallback** if B fails on sound quality or stability.
C only if both fail.

Things to respect with B:

- It is a new framework, so it needs the explicit approval `requirements.txt` asks for.
- Pin one release and check SHA-256 for DLL and GGUF, as `model_pin.py` does now. It releases often.
- The model licence stays the same with any engine: Boson **research and non-commercial**.
- Same seed will **not** give the same take as today. Old audio stays valid; regenerating gives a new take.
- Its defaults differ from ours (temperature 0.8, top-p 0.8, top-k 30). Always send our own values.
- It cuts long text itself. Our splitter must stay the only one, so its chunking has to be disabled or set
  above our largest part.
- It fails a take that hits the token limit. We need `allow_incomplete_generation=true`, so `output_guard`
  keeps judging such takes as now.

## 5. Parallel generation

More threads or a second model copy do not help: there is one GPU, and a second copy does not fit. audio.cpp's
own report on another model (OmniVoice, RTX 4090) also found a second instance lowered throughput by 5-7 %.

The way is **batching**: one model computes a frame for several parts in the same step. Published for Higgs v3
on an H100: 1 request 6.9 audio s/s, 4 requests 22.8, 8 requests 37.4. An H100 has far more bandwidth, so take
the direction from this, not the ratio.

- Memory: the KV cache costs ~147 MB per 1,000 frames (40 s) per take in 16 bit. With Q8, 4 takes at once
  should fit in 12 GB; to be measured.
- Good fit: Generate Long, Render all, chapters. No gain for a single take.
- `BatchManager` is single-flight on purpose (P3.44.1). Batching must go **below** it: it hands over up to N
  jobs, and each job keeps its own block, slot, run and seed.
- Results are registered one by one, in queue order, through the existing `register_generation_result`.
- Stop keeps finished takes and drops unfinished ones. Pause lets the running group finish.
- One bad take must not fail the others.
- Single-Scene Generate Long keeps its present path until batching is proven.

Also available without a new engine: encode the reference voice once and reuse it. Today every part re-encodes
the same clip.

## 6. What moves to native code

| Part | Lines | Native? | Why |
|---|---:|---|---|
| Model, sampler, tokenizer, codec (PyTorch side) | external | **yes, N1-N2** | nearly all the time |
| `loudness`, `eq`, `mastering`, `music_mix` DSP | ~2,000 | **yes, N4** | real computing, easy to compare |
| Decode, resample, peaks in `audio_manager` | part of 1,106 | **yes, N4** | same |
| Chapter render / export stream | ~1,500 | later, N5 | mostly DSP and disk; its core moves in N4 |
| `batch_manager`, `workers`, `engine` | ~2,400 | no | waits for the GPU |
| Projects, provenance, voices | ~3,000 | no | JSON and rules; an error here costs user data |
| Splitter, prompts, blocks, book import | ~4,000 | no | text logic, milliseconds per scene |

DSP today (5 min mono): measuring 1.2 s, true-peak limiter 1.9 s, warm EQ 0.2 s. Already 150x real time or
better, so N4 makes long exports quicker but does not change generation. If the goal is "no Python at all", the
UI has to be rewritten too (15,000 lines of PySide6); that is a different project and brings no speed.

Target layout:

```
PySide6 UI + project / batch / text logic (Python)
        |  EngineBackend interface: load, generate, generate_many, cancel, status
        |-- TorchBackend     today's path, kept as reference and fallback
        `-- NativeBackend    ctypes -> audiocpp.dll (CUDA or Vulkan), in a child process
guineo_dsp.dll (C++)         loudness, limiter, EQ, resampler; NumPy version kept as reference
```

A child process is used so that a GPU driver crash cannot take the unsaved project with it.

## 7. Phases

Each phase stops at a gate and can be shipped alone.

**N0 - Trial, outside the app.** Download the audio.cpp Windows CUDA and Vulkan builds and the Q8 (5.1 GB) and
BF16 (8.5 GB) models into a separate folder. Generate the same ~10 texts (Hungarian and English, with and without
voice cloning, with style tags) through the present path and through both models. Record RTF, VRAM, load time.
The app must be closed for this.
*Gate:* the user prefers or accepts the sound; tags and Hungarian work; at least 3x faster than now.
Repeat with Vulkan: that shows whether non-NVIDIA is realistic. A real AMD/Intel card still has to be tested.

**N1 - Backend interface.** Put today's code behind `EngineBackend` with no change in behaviour, and cache the
encoded reference voice. *Gate:* same seed gives the same audio as before.

**N2 - Native backend.** `NativeBackend`, engine choice in settings (default stays PyTorch at first), model
download with checksum, cancel in the middle of a take, automatic GPU choice.
*Gate:* reference codes match the Python ones, 50 takes without a crash, provenance records unchanged.

**N3 - Batching.** Extend audio.cpp's Higgs code to several sequences, or run option A's graph with a batch
dimension. Measure 1/2/4/8 first; build the scheduler part only if 4 gives at least 1.5x.
*Gate:* each take in a group equals the same take generated alone, within rounding.

**N4 - `guineo_dsp.dll`.** One function at a time, each compared with NumPy (target: difference below -120 dB).
-18 LUFS normalization must stay unchanged.

**N5 - Remove PyTorch** from the default install, once N2 has been the default for a while.

If N0 fails its gate: do option A inside today's code, then N3 on top of it, and stay NVIDIA-only.

## 8. What it could mean for a 10-hour audiobook

| | RTF | Generation time |
|---|---:|---:|
| Today | 2.33 | ~23 h |
| Option A estimate (test C) | ~0.5 | ~5 h |
| Native Q8, one take at a time, assumed | 0.2-0.3 | ~2-3 h |

Only the first row is measured on real generations. N0 replaces the other two with real numbers.

## 9. Sources

- audio.cpp: <https://github.com/0xShug0/audio.cpp> - `docs/models/higgs_audio_tts.md`, `docs/c_api.md`,
  `docs/reports/gguf_q8_performance.md`, `docs/reports/omnivoice_concurrency_benchmark.md`
- Models: <https://huggingface.co/audio-cpp/audio.cpp-gguf>
- Higgs v3 batching on H100: <https://www.lmsys.org/blog/2026-06-04-higgs-audio-v3-tts>
- CUDA graph gains on a similar model: <https://pypi.org/project/faster-qwen3-tts/0.3.1/>
- DENOISER: `F:\DENOISER\RESULTS.md`

## 10. N0 trial results (2026-12-23)

audio.cpp v0.9.9 (release files and both GGUF models checked by SHA-256), app closed, RTX 5070. The same ten
texts (7 Hungarian, 3 English; two cloned voices and no voice; four with style, emotion or prosody tags), with GUINEO's own sampling
values. Files and scripts: `F:\AI_HIGGS_V3\native_trial` (outside the repository).

| Engine | RTF, ten takes | Against today | Peak VRAM above idle | Mean GPU power |
|---|---:|---:|---:|---:|
| Today (PyTorch) | 2.60 | 1x | 11.3 GB | 64 W |
| Native CUDA, 16-bit | 0.38 | 6.9x | 10.0 GB | 158 W |
| Native CUDA, Q8 | 0.25-0.26 | ~10x | 6.7-6.8 GB | 151-157 W |
| Native Vulkan, Q8 | 0.30 | 8.6x | 6.6-7.2 GB | 137-143 W |

- **Speed gate (3x): passed** by all three.
- No failed take. Levels, pauses and speaking rate are in the same range as today's; that says nothing about
  how it sounds or whether every word is right.
- Vulkan's very first run was slow for its first three takes (RTF ~1), then normal; the second run was normal
  from the start (0.30, used in the table; the first run was 0.56). Probably one-time shader preparation.
- Same seed gave byte-identical files in a repeated run, on CUDA and on Vulkan.
- Vulkan was tested on an NVIDIA card only. AMD and Intel are still unproven.
- In Q8 about 78 % of the time is the model graph itself, so further speed has to come from batching (N3).
- **Sound gate:** the user chose the CUDA 16-bit engine after the blind test page was handed over.

## 11. What was built (N1 + N2, 2026-12-23)

| File | Role |
|---|---|
| `engine/native_worker.py` | child process: ctypes around `audiocpp.dll`, JSON lines in, float32 audio out |
| `engine/native_engine.py` | `NativeModel`, the model object the app sees; restarts the child after a crash |
| `engine/native_pin.py` | release, sizes, SHA-256, installer |
| `tools/install_native_engine.py`, `install_native_engine.bat` | installation, 9.3 GB, resumable |
| `engine/model_manager.py`, `generation_manager.py` | choice of engine; everything after the model call is shared |

Decisions:

- Setting `performance.engine`: `auto` (default: native when installed and able to start, otherwise PyTorch),
  `native` (a problem is an error, never a silent change), `pytorch`. It is read when the model loads.
- **Always 16-bit GGUF.** 32-bit gains nothing: the published language model weights are BF16.
- `reference_prefill_mode=full`: a seed gives the same samples whatever was generated before it. The default
  mode depends on what is cached. Encoded reference voices are still cached (8).
- One request is one take; audio.cpp's own text cutting is switched off through a large chunk size.
- **Stop is unchanged**: the running take finishes and is kept. The pinned library has no cancel. Closing the app
  ends the child at once.
- The folder of the DLLs goes on the child's PATH; without that ggml-cuda does not find cuBLAS and only the CPU
  backend loads.

Measured through the Engine facade: load 9.4 s, RTF 0.34-0.41, VRAM ~10.1 GB in use on the whole card, PyTorch
not imported by generation. Same seed: identical samples, also after another voice and after a crash restart.

Both engines shorten texts far above 30 s (849 characters gave 23-42 s native, 27 s PyTorch; normal speed would be
~54 s). That is the model, not the engine; the splitter keeps parts at about 30 s.

Open points: Vulkan is not packaged; the codec in the GGUF is 16-bit while the PyTorch path uses the 32-bit one,
audible difference not measured.

## 12. What was built (N4, 2026-12-23)

`engine/guineo_dsp.dll` (C, source and build script in `tools/dsp`, static runtime, no other dependency) and its
ctypes wrapper `engine/dsp_native.py`. The NumPy code stays in place: it is the reference in the tests and runs when
the DLL is missing or `GUINEO_DSP=numpy` is set.

In C: K-weighting and EQ (recursive filter), window energies, streaming meter sums, 4x true peak, true-peak limiter,
safety limiter, linear resampler, frame peaks, ducking, adding music with fades. AVX2 is used for the true peak when
the CPU has it; plain C otherwise. Decoding was already native (libsndfile), MP3 is FFmpeg's.

| Stereo chapter with music, EQ, limiter | NumPy | C |
|---|---:|---:|
| 5 min (in memory) | 12.5 s | 2.4 s |
| 20 min (in chunks, on disk) | 60 s | 10.4 s |

Comparison on 12 real recordings (280 s, EQ + gain + limiter): largest sample difference -113 dBFS, meters equal to
0.00001 dB/LU, 99.3 % of the 16-bit samples identical, the rest one step apart. Resampling and ducking are
bit-identical. The -18 LUFS / RMS normalization of Combine is not part of this and was not touched.

What is left in a long chapter is mostly the filters and reading and writing the temporary files.

## 13. What was built (N5, 2026-12-23): no PyTorch

The user decided against keeping PyTorch, also as a fallback. Removed: the PyTorch path in ModelManager and
GenerationManager, the engine and precision settings, the CPU mode warning, `engine/model_pin.py`, the PyTorch /
Transformers / Hugging Face steps of `bootstrap.py` (1,390 -> 500 lines) and the separate native installer.

- `bootstrap.py` is one process now (standard library only). It installs five packages (PyYAML used to come with
  Transformers, so it is listed now) and calls
  `native_pin.install()`: interrupted downloads continue, five attempts, disk space checked first, SHA-256 at the end.
  The model URL is pinned to a commit. It warns about a missing or too old GPU / driver (compute capability 7.5,
  driver 580) but still starts the app.
- `ModelManager.load()` has one engine. No GPU: `CudaUnavailable`; not installed or cannot start: `ModelLoadFailed`.
- The tests block `torch`, `torchaudio` and `transformers`; one test checks that no file imports them.

Checked in an empty folder with a new virtual environment (751 MB instead of ~4 GB): full bootstrap, the end of the
model file downloaded and verified, model load 10 s, a take without and one with a cloned voice, main window opened.
The two engine archives were not downloaded again in this test, only their addresses and sizes were checked.

Lost: generation without an NVIDIA GPU, and repeating old PyTorch takes from their seed. Updating leaves the old
packages in `venv` and `models/higgs-audio-v3`, `models/higgs-audio-v2-tokenizer` on the disk; they can be deleted.
