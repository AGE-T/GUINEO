# P3.46.2 / A – Pinned model and codec revisions

**Baseline:** P3.46.1 (`main` @ `c488522`, tag `P3.46.1`). **Branch:** `p3.46.2-updater-model-pin`.
**Audit reference:** `GUINEO_P3.45.9_AUDIT_REPORT.md`, finding H4. Backlog item 11.5 (first half).

## 1. Defect

- `bootstrap.py` downloaded `multimodalart/higgs-audio-v3-tts-4b-transformers` at `revision="main"`.
- The model is loaded with `trust_remote_code=True`. Its two Python files (`configuration_higgs_multimodal_qwen3.py`, `modeling_higgs_multimodal_qwen3.py`) run with the user's rights. Whoever controls the community repository could change that code for every new install.
- A partial re-download could mix code, config and weights from different revisions. Bootstrap only checked that the files *exist*.
- The model's remote code loads a second model lazily, at the first generation: the audio codec `bosonai/higgs-audio-v2-tokenizer` (`config.audio_tokenizer_id`). It also came from `main`, from the network, and its version was not recorded anywhere.

## 2. Fix

### 2.1 Single source of truth: `engine/model_pin.py`

The file uses only the standard library (`hashlib`, `json`, `os`). Bootstrap loads it **by path** with `importlib.util.spec_from_file_location`, so bootstrap still never imports the `engine` package. It holds the following.

| | Model | Codec |
|---|---|---|
| Repository | `multimodalart/higgs-audio-v3-tts-4b-transformers` | `bosonai/higgs-audio-v2-tokenizer` |
| Pinned commit | `30f01593ee6a12efa586c92455afe4b76e45095d` | `815a03f1b57dcb5ae918db415f22cd0c8a6f0f54` |
| Small files, SHA-256 | 2 × `.py`, `config.json`, `model.safetensors.index.json`, `tokenizer.json`, `tokenizer_config.json`, `chat_template.jinja` | `config.json` |
| Weights (size + SHA-256) | `model.safetensors`, 9 309 834 930 B | `model.safetensors`, 805 665 628 B |
| Local folder | `models/higgs-audio-v3/` | `models/higgs-audio-v2-tokenizer/` (new) |

The values come from the working installation:
- The `huggingface_hub` `local_dir` download metadata names commit `30f01593…` for every model file. For the weights it records the LFS SHA-256.
- The hub cache `refs/main` of the codec names `815a03f1…`.
- All hashes were recomputed from the files themselves.

The codec `config.json` has no `auto_map`. It is a native transformers model (`HiggsAudioV2TokenizerModel`) and contains no remote code.

### 2.2 Check helpers

| Helper | What it checks | When |
|---|---|---|
| `check_small_files(dir, expected)` | Full SHA-256 of every small file (about 11.5 MB in total, about 0.04 s) | Every launch and every model load |
| `check_weights(dir, expected, …)` | The size always. The SHA-256 recorded in the download metadata, or in our own marker `.guineo_verified.json` (valid only for the same size and mtime), must equal the pin. If neither exists, a full hash runs once (bootstrap) and is recorded. The model loader never hashes the weights fully (`allow_full_hash=False`). | Bootstrap; the loader for the codec only |
| `full_hash=True` | Complete hash | Right after a download |

### 2.3 `bootstrap.py`

| Step | What happens |
|---|---|
| `ensure_tokenizer` | After the existing presence check, every pinned small file is hashed. A missing or different file is removed together with its download metadata and downloaded again **from the pinned commit**. If it still differs, the bootstrap stops (`RuntimeError`); unverified remote code is never run. |
| `ensure_model_weights` | Weights that are present are checked against the pin. Weights from another revision (metadata SHA-256, size or full hash differ) are removed and downloaded again. A fresh download is hashed completely, once. |
| `validate_downloaded_files` | The presence check is kept, and `check_model_dir` is added after it. |
| `ensure_codec` (new, last) | Places the pinned codec in `models/higgs-audio-v2-tokenizer/`. If the hub cache already holds the same revision (`snapshots/815a03f1…`), it is **copied, not downloaded**, so existing installs download nothing. Otherwise it is downloaded at the pinned commit. Afterwards it gets a full hash; on a mismatch the bootstrap stops. |
| `_download_single_file` | New optional `repo_id`, `revision` and `local_dir` arguments. The defaults keep the old behaviour. |

### 2.4 `engine/model_manager.py`

- `MODEL_ID` comes from `model_pin`.
- **Before** any `import torch` or `transformers` (and so before any remote code runs), `load()` checks the model's small files against the pin. On a mismatch it raises `ModelLoadFailed` ("The model files do not match the pinned revision …; re-run launch.bat").
- `_pinned_codec_kwargs()` checks the local codec. If it is valid, `from_pretrained(..., audio_tokenizer_id=<local codec dir>)` overrides the config value, so the model loads the codec offline and at the pinned revision. If the codec folder is missing or invalid, the old behaviour stays (hub, `main`) with a warning. This is acceptable because the codec carries no remote code.
- New constructor argument `verify_pinned_files=True`. Only the P3.29 unit tests that work with a fake model folder pass `False`.

## 3. Verification

**Real model, Windows 11, the app venv with real `huggingface_hub`, offline (`HF_HUB_OFFLINE=1`):**

| Run | Result |
|---|---|
| `ensure_model_and_tokenizer`, 1st run | Small files OK. Weights OK through the metadata SHA-256. Codec **copied from the hub cache**, then full hash OK. 2.2 s in total, no download. |
| Same, 2nd run | All OK, codec through the marker. 2.7 s. |
| Real `transformers.AutoConfig.from_pretrained(model, trust_remote_code=True, audio_tokenizer_id=<local codec>)` | The config takes the override, nothing is left over. |
| Real `AutoModel.from_pretrained(<local codec>)` | `HiggsAudioV2TokenizerModel` (200 343 777 parameters) loads **offline**. |

**Tests:**
- `tests/test_p3_46_2_model_pin.py`:
  - the manifest;
  - the helpers, including the metadata, marker, tampering and loader modes;
  - ModelManager: refusal before any import, codec kwargs, `from_pretrained` receiving the codec;
  - bootstrap: small-file restore, stop on a persistent mismatch, weights re-downloaded, cache reuse, codec download, stop on a wrong codec, step order.
- The P3.29 fake-folder tests pass `verify_pinned_files=False`.

## 4. Not covered here / residuals

- **A full generation with the pinned codec on the GPU** happens on the user's machine at the next launch. The override path itself is verified with the real transformers (§3).
- **Existing installs downloaded at an older `main`:** if their weights are not `30f01593…`, the next launch downloads the pinned weights again (9.3 GB). On the reference machine the weights already match.
- **Moving the pin forward** is a deliberate step. Edit `engine/model_pin.py` (commit plus all hashes) and record it in the log.
- **The new updater** (H1–H3, H12) is the second half of P3.46.2: `docs/design/P3_46_2_UPDATER.md`.
