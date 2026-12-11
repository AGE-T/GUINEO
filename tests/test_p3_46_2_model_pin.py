"""
P3.46.2 — pinned model / codec revisions and file hashes (audit H4, 11.5).

Covers:
* engine/model_pin.py: the manifest shape and the check helpers
  (small files, weights with download metadata, the verified marker);
* ModelManager: refuses to load unpinned remote code; points the model at
  the pinned local codec via ``audio_tokenizer_id``;
* bootstrap.py: restores tampered small files, re-downloads weights from
  another revision, places the codec (cache reuse, download, failure).
"""

import ast
import hashlib
import importlib.util
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from engine import model_pin  # noqa: E402

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def _write_metadata(directory, name, sha, commit="c" * 40):
    meta = os.path.join(directory, ".cache", "huggingface", "download",
                        name + ".metadata")
    os.makedirs(os.path.dirname(meta), exist_ok=True)
    with open(meta, "w", encoding="utf-8") as handle:
        handle.write("{0}\n{1}\n1700000000.0\n".format(commit, sha))


def _load_bootstrap():
    """Import bootstrap.py without leaking its HF env vars into the suite."""
    saved = dict(os.environ)
    try:
        spec = importlib.util.spec_from_file_location(
            "guineo_bootstrap_under_test", os.path.join(_ROOT, "bootstrap.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        os.environ.clear()
        os.environ.update(saved)


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="guineo_p3462_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------
class TestManifest(unittest.TestCase):
    def test_revisions_are_commit_shas_not_branches(self):
        self.assertRegex(model_pin.MODEL_REVISION, _COMMIT_RE)
        self.assertRegex(model_pin.CODEC_REVISION, _COMMIT_RE)

    def test_every_hash_is_sha256(self):
        for table in (model_pin.MODEL_FILE_SHA256, model_pin.CODEC_FILE_SHA256):
            for name, sha in table.items():
                self.assertRegex(sha, _SHA_RE, name)
        for table in (model_pin.MODEL_WEIGHTS, model_pin.CODEC_WEIGHTS):
            for name, (size, sha) in table.items():
                self.assertGreater(size, 0, name)
                self.assertRegex(sha, _SHA_RE, name)

    def test_remote_code_files_are_pinned(self):
        for name in ("configuration_higgs_multimodal_qwen3.py",
                     "modeling_higgs_multimodal_qwen3.py", "config.json"):
            self.assertIn(name, model_pin.MODEL_FILE_SHA256)

    def test_bootstrap_required_files_are_all_pinned(self):
        tree = ast.parse(open(os.path.join(_ROOT, "bootstrap.py"),
                              encoding="utf-8").read())
        required = []
        for node in tree.body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id in ("TOKENIZER_FILES",
                                               "MODEL_CONFIG_FILES")):
                required += ast.literal_eval(node.value)
        self.assertGreaterEqual(len(required), 7)
        for name in required:
            self.assertIn(name, model_pin.MODEL_FILE_SHA256, name)

    def test_model_pin_is_stdlib_only(self):
        tree = ast.parse(open(os.path.join(_ROOT, "engine", "model_pin.py"),
                              encoding="utf-8").read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertLessEqual(imported, {"hashlib", "json", "os"})

    def test_bootstrap_uses_the_pin_and_no_main_revision(self):
        src = open(os.path.join(_ROOT, "bootstrap.py"), encoding="utf-8").read()
        self.assertNotIn('MODEL_REVISION = "main"', src)
        self.assertIn("MODEL_REVISION = model_pin.MODEL_REVISION", src)
        self.assertIn("CODEC_REVISION = model_pin.CODEC_REVISION", src)
        self.assertNotIn("import engine", src)
        self.assertNotIn("from engine", src)

    def test_model_manager_id_comes_from_the_pin(self):
        from engine import model_manager
        self.assertEqual(model_manager.MODEL_ID, model_pin.MODEL_ID)

    def test_codec_dir_sits_next_to_the_model(self):
        model_dir = os.path.join("x", "models", "higgs-audio-v3")
        self.assertEqual(
            model_pin.codec_dir_for(model_dir),
            os.path.join(os.path.abspath(os.path.join("x", "models")),
                         model_pin.CODEC_DIR_NAME))


# ---------------------------------------------------------------------------
# Check helpers
# ---------------------------------------------------------------------------
class TestSmallFiles(_Base):
    def test_ok_missing_and_mismatch(self):
        _write(os.path.join(self.tmp, "a.py"), b"good")
        _write(os.path.join(self.tmp, "b.json"), b"tampered")
        expected = {"a.py": _sha(b"good"), "b.json": _sha(b"orig"),
                    "c.json": _sha(b"x")}
        self.assertEqual(model_pin.check_small_files(self.tmp, expected),
                         [("b.json", "hash mismatch"), ("c.json", "missing")])
        self.assertEqual(
            model_pin.check_small_files(self.tmp, {"a.py": _sha(b"good")}), [])


class TestWeights(_Base):
    def setUp(self):
        super().setUp()
        self.data = b"weights" * 100
        self.path = os.path.join(self.tmp, "w.safetensors")
        _write(self.path, self.data)
        self.expected = {"w.safetensors": (len(self.data), _sha(self.data))}

    def test_missing_and_size_mismatch(self):
        self.assertEqual(model_pin.check_weights(self.tmp, {"x": (1, "0" * 64)}),
                         [("x", "missing")])
        bad = {"w.safetensors": (len(self.data) + 1, _sha(self.data))}
        self.assertEqual(model_pin.check_weights(self.tmp, bad),
                         [("w.safetensors", "size mismatch")])

    def test_download_metadata_is_trusted_without_hashing(self):
        _write_metadata(self.tmp, "w.safetensors", _sha(self.data))
        with mock.patch.object(model_pin, "sha256_file",
                               side_effect=AssertionError("hashed")):
            self.assertEqual(model_pin.check_weights(self.tmp, self.expected), [])

    def test_metadata_from_another_revision_is_rejected(self):
        _write_metadata(self.tmp, "w.safetensors", "e" * 64)
        self.assertEqual(model_pin.check_weights(self.tmp, self.expected),
                         [("w.safetensors", "revision mismatch")])

    def test_no_record_full_hash_then_marker(self):
        self.assertEqual(model_pin.check_weights(self.tmp, self.expected,
                                                 record=True), [])
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, model_pin.VERIFIED_MARKER)))
        with mock.patch.object(model_pin, "sha256_file",
                               side_effect=AssertionError("hashed")):
            self.assertEqual(model_pin.check_weights(self.tmp, self.expected), [])

    def test_marker_invalid_after_the_file_changes(self):
        model_pin.check_weights(self.tmp, self.expected, record=True)
        same_size = b"X" * len(self.data)
        _write(self.path, same_size)
        st = os.stat(self.path)
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
        self.assertEqual(model_pin.check_weights(self.tmp, self.expected),
                         [("w.safetensors", "hash mismatch")])

    def test_loader_mode_accepts_size_only_without_hashing(self):
        with mock.patch.object(model_pin, "sha256_file",
                               side_effect=AssertionError("hashed")):
            self.assertEqual(model_pin.check_weights(
                self.tmp, self.expected, allow_full_hash=False), [])

    def test_full_hash_detects_same_size_tampering(self):
        _write_metadata(self.tmp, "w.safetensors", _sha(self.data))
        _write(self.path, b"Y" * len(self.data))
        self.assertEqual(model_pin.check_weights(self.tmp, self.expected,
                                                 full_hash=True),
                         [("w.safetensors", "hash mismatch")])


# ---------------------------------------------------------------------------
# ModelManager
# ---------------------------------------------------------------------------
class TestModelManagerPin(_Base):
    def _layout(self, model_files, codec_files=None):
        model_dir = os.path.join(self.tmp, "models", "higgs-audio-v3")
        for name, data in model_files.items():
            _write(os.path.join(model_dir, name), data)
        if codec_files is not None:
            codec_dir = os.path.join(self.tmp, "models",
                                     model_pin.CODEC_DIR_NAME)
            for name, data in codec_files.items():
                _write(os.path.join(codec_dir, name), data)
        return model_dir

    def _manager(self, model_dir):
        from engine.events import EventBus
        from engine.model_manager import ModelManager
        return ModelManager(EventBus(), model_dir)

    def test_tampered_remote_code_refuses_to_load_before_any_import(self):
        model_dir = self._layout({"config.json": b"{}",
                                  "modeling_x.py": b"evil()"})
        pins = {"config.json": _sha(b"{}"), "modeling_x.py": _sha(b"orig()")}
        from engine.errors import ModelLoadFailed
        sentinel = object()
        with mock.patch.dict(model_pin.MODEL_FILE_SHA256, pins, clear=True), \
                mock.patch.dict(sys.modules, {"transformers": sentinel}):
            mgr = self._manager(model_dir)
            with self.assertRaises(ModelLoadFailed) as ctx:
                mgr.load(use_cuda=False)
        self.assertIn("pinned revision", str(ctx.exception))
        self.assertIn("modeling_x.py", str(ctx.exception))
        self.assertFalse(mgr.status().loading)

    def _codec_pins(self):
        cfg, weights = b'{"model_type": "codec"}', b"codec-weights"
        return ({"config.json": cfg, "model.safetensors": weights},
                {"config.json": _sha(cfg)},
                {"model.safetensors": (len(weights), _sha(weights))})

    def test_valid_local_codec_is_passed_as_audio_tokenizer_id(self):
        files, small, weights = self._codec_pins()
        model_dir = self._layout({"config.json": b"{}"}, files)
        with mock.patch.dict(model_pin.CODEC_FILE_SHA256, small, clear=True), \
                mock.patch.dict(model_pin.CODEC_WEIGHTS, weights, clear=True):
            kwargs = self._manager(model_dir)._pinned_codec_kwargs()
        self.assertEqual(kwargs, {"audio_tokenizer_id":
                                  model_pin.codec_dir_for(model_dir)})

    def test_missing_or_tampered_codec_falls_back_to_default(self):
        files, small, weights = self._codec_pins()
        model_dir = self._layout({"config.json": b"{}"})
        with mock.patch.dict(model_pin.CODEC_FILE_SHA256, small, clear=True), \
                mock.patch.dict(model_pin.CODEC_WEIGHTS, weights, clear=True):
            self.assertEqual(self._manager(model_dir)._pinned_codec_kwargs(), {})
            files["config.json"] = b'{"model_type": "evil"}'
            self._layout({}, files)
            self.assertEqual(self._manager(model_dir)._pinned_codec_kwargs(), {})

    def test_load_passes_the_codec_to_from_pretrained(self):
        from tests.test_p3_29_model_load_freeze import (
            _FakeMLModules, _FakeTransformers)
        files, small, weights = self._codec_pins()
        model_dir = self._layout({"config.json": b"{}"}, files)
        fake = _FakeTransformers(tokenizer_delay=0, weights_delay=0,
                                 to_device_delay=0)
        seen = {}
        original = fake.module.AutoModelForCausalLM.from_pretrained

        def spy(path, **kw):
            seen.update(kw)
            return original(path, **kw)

        fake.module.AutoModelForCausalLM.from_pretrained = staticmethod(spy)
        with mock.patch.dict(model_pin.MODEL_FILE_SHA256,
                             {"config.json": _sha(b"{}")}, clear=True), \
                mock.patch.dict(model_pin.CODEC_FILE_SHA256, small, clear=True), \
                mock.patch.dict(model_pin.CODEC_WEIGHTS, weights, clear=True), \
                _FakeMLModules(fake):
            status = self._manager(model_dir).load(use_cuda=False)
        self.assertTrue(status.model_loaded)
        self.assertTrue(seen.get("trust_remote_code"))
        self.assertEqual(seen.get("audio_tokenizer_id"),
                         model_pin.codec_dir_for(model_dir))


# ---------------------------------------------------------------------------
# bootstrap.py
# ---------------------------------------------------------------------------
class TestBootstrapPin(_Base):
    def setUp(self):
        super().setUp()
        self.boot = _load_bootstrap()
        self.log = mock.Mock()
        self.model_dir = os.path.join(self.tmp, "models", "higgs-audio-v3")
        self.codec_dir = os.path.join(self.tmp, "models",
                                      model_pin.CODEC_DIR_NAME)
        self.hub = os.path.join(self.tmp, "hub")
        for name, value in (("MODEL_LOCAL_DIR", self.model_dir),
                            ("CODEC_LOCAL_DIR", self.codec_dir),
                            ("HUB_CACHE_DIR", self.hub),
                            ("MODELS_DIR", os.path.dirname(self.model_dir))):
            patcher = mock.patch.object(self.boot, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.downloads = []
        self.remote = {}   # (local_dir, name) -> bytes the "hub" serves

        def fake_download(name, logger, max_retries=5, repo_id=None,
                          revision=None, local_dir=None):
            local_dir = local_dir or self.model_dir
            self.downloads.append((repo_id or self.boot.MODEL_ID,
                                   revision or self.boot.MODEL_REVISION, name))
            _write(os.path.join(local_dir, name), self.remote[(local_dir, name)])
            return os.path.join(local_dir, name)

        patcher = mock.patch.object(self.boot, "_download_single_file",
                                    side_effect=fake_download)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_bootstrap_loads_the_same_pin_module_values(self):
        self.assertEqual(self.boot.MODEL_REVISION, model_pin.MODEL_REVISION)
        self.assertEqual(self.boot.CODEC_REVISION, model_pin.CODEC_REVISION)
        self.assertEqual(self.boot.model_pin.MODEL_FILE_SHA256,
                         model_pin.MODEL_FILE_SHA256)

    def test_tampered_small_file_is_restored_from_the_pinned_revision(self):
        pins = {"config.json": _sha(b"{}"), "modeling_x.py": _sha(b"orig()")}
        _write(os.path.join(self.model_dir, "config.json"), b"{}")
        _write(os.path.join(self.model_dir, "modeling_x.py"), b"evil()")
        self.remote[(self.model_dir, "modeling_x.py")] = b"orig()"
        with mock.patch.dict(self.boot.model_pin.MODEL_FILE_SHA256, pins,
                             clear=True), \
                mock.patch.object(self.boot, "_is_tokenizer_cached",
                                  return_value=True):
            self.boot.ensure_tokenizer(self.log)
        self.assertEqual(self.downloads, [(model_pin.MODEL_ID,
                                           model_pin.MODEL_REVISION,
                                           "modeling_x.py")])
        with open(os.path.join(self.model_dir, "modeling_x.py"), "rb") as h:
            self.assertEqual(h.read(), b"orig()")

    def test_small_file_still_wrong_after_download_stops_the_bootstrap(self):
        pins = {"modeling_x.py": _sha(b"orig()")}
        _write(os.path.join(self.model_dir, "modeling_x.py"), b"evil()")
        self.remote[(self.model_dir, "modeling_x.py")] = b"still-evil()"
        with mock.patch.dict(self.boot.model_pin.MODEL_FILE_SHA256, pins,
                             clear=True), \
                mock.patch.object(self.boot, "_is_tokenizer_cached",
                                  return_value=True):
            with self.assertRaises(RuntimeError):
                self.boot.ensure_tokenizer(self.log)

    def test_weights_from_another_revision_are_downloaded_again(self):
        good = b"pinned-weights"
        other = b"other-weights"[:len(good)].ljust(len(good), b"!")
        _write(os.path.join(self.model_dir, "model.safetensors"), other)
        # Same size, but the download metadata names another revision.
        _write_metadata(self.model_dir, "model.safetensors", _sha(other))
        self.remote[(self.model_dir, "model.safetensors")] = good
        weights = {"model.safetensors": (len(good), _sha(good))}
        with mock.patch.dict(self.boot.model_pin.MODEL_WEIGHTS, weights,
                             clear=True), \
                mock.patch.object(self.boot, "_get_file_size",
                                  return_value=len(good)):
            self.boot.ensure_model_weights(self.log)
        self.assertEqual([d[2] for d in self.downloads], ["model.safetensors"])
        self.assertEqual(model_pin.check_weights(self.model_dir, weights), [])

    def test_matching_weights_are_not_downloaded(self):
        good = b"pinned-weights"
        _write(os.path.join(self.model_dir, "model.safetensors"), good)
        _write_metadata(self.model_dir, "model.safetensors", _sha(good))
        weights = {"model.safetensors": (len(good), _sha(good))}
        with mock.patch.dict(self.boot.model_pin.MODEL_WEIGHTS, weights,
                             clear=True):
            self.boot.ensure_model_weights(self.log)
        self.assertEqual(self.downloads, [])

    def _codec_pins(self):
        cfg, weights = b'{"model_type": "codec"}', b"codec-weights"
        return (cfg, weights, {"config.json": _sha(cfg)},
                {"model.safetensors": (len(weights), _sha(weights))})

    def test_codec_is_reused_from_the_hub_cache_without_download(self):
        cfg, weights, small, wpins = self._codec_pins()
        snap = os.path.join(self.hub, "models--" + model_pin.CODEC_ID.replace(
            "/", "--"), "snapshots", model_pin.CODEC_REVISION)
        _write(os.path.join(snap, "config.json"), cfg)
        _write(os.path.join(snap, "model.safetensors"), weights)
        with mock.patch.dict(self.boot.model_pin.CODEC_FILE_SHA256, small,
                             clear=True), \
                mock.patch.dict(self.boot.model_pin.CODEC_WEIGHTS, wpins,
                                clear=True):
            self.boot.ensure_codec(self.log)
            self.assertEqual(self.downloads, [])
            self.assertEqual(
                self.boot.model_pin.check_codec_dir(self.codec_dir), [])

    def test_codec_is_downloaded_at_the_pinned_revision(self):
        cfg, weights, small, wpins = self._codec_pins()
        self.remote[(self.codec_dir, "config.json")] = cfg
        self.remote[(self.codec_dir, "model.safetensors")] = weights
        with mock.patch.dict(self.boot.model_pin.CODEC_FILE_SHA256, small,
                             clear=True), \
                mock.patch.dict(self.boot.model_pin.CODEC_WEIGHTS, wpins,
                                clear=True):
            self.boot.ensure_codec(self.log)
        self.assertEqual(sorted(self.downloads), sorted([
            (model_pin.CODEC_ID, model_pin.CODEC_REVISION, "config.json"),
            (model_pin.CODEC_ID, model_pin.CODEC_REVISION, "model.safetensors"),
        ]))

    def test_wrong_codec_download_stops_the_bootstrap(self):
        cfg, weights, small, wpins = self._codec_pins()
        self.remote[(self.codec_dir, "config.json")] = b'{"evil": 1}'
        self.remote[(self.codec_dir, "model.safetensors")] = weights
        with mock.patch.dict(self.boot.model_pin.CODEC_FILE_SHA256, small,
                             clear=True), \
                mock.patch.dict(self.boot.model_pin.CODEC_WEIGHTS, wpins,
                                clear=True):
            with self.assertRaises(RuntimeError):
                self.boot.ensure_codec(self.log)

    def test_codec_step_runs_after_model_validation(self):
        src = open(os.path.join(_ROOT, "bootstrap.py"), encoding="utf-8").read()
        body = src[src.index("def ensure_model_and_tokenizer"):]
        body = body[:body.index("\n\n\n")]
        order = [body.index(s) for s in ("ensure_tokenizer(", "ensure_model_weights(",
                                         "validate_downloaded_files(",
                                         "ensure_codec(")]
        self.assertEqual(order, sorted(order))


if __name__ == "__main__":
    unittest.main()
