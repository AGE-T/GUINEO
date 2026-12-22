"""Native engine (docs/design/NATIVE_ENGINE_DESIGN.md): choice, fallback,
the child-process protocol and the installer. No GPU, no real model."""

import hashlib
import json
import os
import sys
import tempfile
import textwrap
import time
import types
import unittest
import zipfile
from unittest import mock

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from engine import native_engine, native_pin                # noqa: E402
from engine.errors import ModelLoadFailed, ReferenceAudioMissing  # noqa: E402
from engine.generation_manager import GenerationManager     # noqa: E402
from engine.model_manager import ModelManager               # noqa: E402
from engine.models import (GenerationParameters, GenerationRequest,  # noqa: E402
                           PromptData, VoiceProfile)

# A stand-in for native_worker.py: same protocol, answers with the request.
FAKE_WORKER = textwrap.dedent('''
    import json, os, struct, sys, time
    out = sys.stdout.buffer
    def send(m, data=b""):
        if data: m["bytes"] = len(data)
        out.write(json.dumps(m).encode() + b"\\n" + data); out.flush()
    if os.environ.get("FAKE_FAIL"):
        send({"ok": False, "error": "no CUDA here"}); sys.exit(1)
    print("noise from C++", file=sys.stderr)
    send({"ok": True, "backend": "cuda", "gpu_name": "Fake GPU"})
    for line in sys.stdin.buffer:
        job = json.loads(line)
        with open(os.path.join(os.getcwd(), "jobs.txt"), "a") as f:
            f.write(json.dumps(job) + "\\n")
        if job["text"] == "die": os._exit(7)
        if job["text"] == "slow": time.sleep(30)
        if job["text"] == "bad": send({"ok": False, "error": "bad text"}); continue
        send({"ok": True, "sample_rate": 24000}, struct.pack("<24000f", *[0.25] * 24000))
''')


class _Settings:
    def __init__(self, engine):
        self.engine = engine

    def get(self, section, key, default=None):
        return self.engine if key == "engine" else default


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        worker = os.path.join(self.root, "fake_worker.py")
        with open(worker, "w") as f:
            f.write(FAKE_WORKER)
        p = mock.patch.object(native_engine, "WORKER", worker)
        p.start()
        self.addCleanup(p.stop)

    def model(self):
        m = native_engine.NativeModel(self.root)
        self.addCleanup(m.close)
        return m

    def jobs(self):
        with open(os.path.join(self.root, "jobs.txt")) as f:
            return [json.loads(x) for x in f]


class TestChildProcess(_Base):
    def test_a_take(self):
        m = self.model()
        self.assertEqual(m.gpu_name, "Fake GPU")
        wav = m.generate_speech("Szia, ő az!", temperature=0.9, top_p=0.95,
                                top_k=300, seed=5, reference_path="v.wav",
                                reference_text="hű")
        self.assertEqual((wav.shape, wav.dtype), ((24000,), np.float32))
        job = self.jobs()[0]
        self.assertEqual((job["text"], job["seed"], job["reference_text"]),
                         ("Szia, ő az!", 5, "hű"))

    def test_an_error_keeps_the_engine_alive(self):
        m = self.model()
        with self.assertRaisesRegex(RuntimeError, "bad text"):
            m.generate_speech("bad")
        self.assertEqual(len(m.generate_speech("ok")), 24000)

    def test_a_crash_is_reported_and_the_next_take_restarts(self):
        m = self.model()
        with self.assertRaisesRegex(RuntimeError, "exit code 7"):
            m.generate_speech("die")
        self.assertEqual(len(m.generate_speech("ok")), 24000)

    def test_close_does_not_wait_for_a_running_take(self):
        import threading
        m = self.model()
        seen = []

        def run():
            try:
                m.generate_speech("slow")
            except RuntimeError as exc:
                seen.append(exc)
        t = threading.Thread(target=run)
        t.start()
        while not os.path.exists(os.path.join(self.root, "jobs.txt")):
            time.sleep(0.02)
        start = time.time()
        m.close()
        t.join(5)
        self.assertLess(time.time() - start, 5)
        self.assertEqual(len(seen), 1)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            m.generate_speech("ok")

    def test_temperature_zero_is_greedy(self):
        self.model().generate_speech("x", temperature=0.0, top_k=300)
        self.assertEqual((self.jobs()[0]["temperature"],
                          self.jobs()[0]["top_k"]), (1.0, 1))


class TestEngineChoice(_Base):
    def manager(self, choice):
        path = os.path.join(self.root, "models", "higgs-audio-v3")
        m = ModelManager(None, path, _Settings(choice),
                         verify_pinned_files=False)
        self.addCleanup(m.unload)
        return m

    def installed(self, problems=()):
        p = mock.patch.object(native_pin, "problems",
                              return_value=list(problems))
        p.start()
        self.addCleanup(p.stop)

    # No PyTorch model directory here, so reaching the PyTorch path raises
    # "Model directory not found".
    def test_auto_uses_the_installed_native_engine(self):
        self.installed()
        m = self.manager("auto")
        status = m.load()
        self.assertEqual((m.engine_name, status.model_loaded, status.device,
                          status.cuda_available, status.gpu_name),
                         ("native", True, "cuda", True, "Fake GPU"))
        m.unload()
        self.assertEqual((m.is_loaded, m.engine_name), (False, ""))

    def test_auto_without_the_engine_is_pytorch(self):
        self.installed(["the native engine is not installed"])
        with self.assertRaisesRegex(ModelLoadFailed, "directory not found"):
            self.manager("auto").load()

    def test_auto_falls_back_when_the_engine_cannot_start(self):
        self.installed()
        with mock.patch.dict(os.environ, {"FAKE_FAIL": "1"}):
            with self.assertRaisesRegex(ModelLoadFailed, "directory not found"):
                self.manager("auto").load()

    def test_native_is_never_replaced_silently(self):
        self.installed()
        with mock.patch.dict(os.environ, {"FAKE_FAIL": "1"}):
            with self.assertRaisesRegex(ModelLoadFailed, "no CUDA here"):
                self.manager("native").load()
        self.installed(["x.dll is missing"])
        with self.assertRaisesRegex(ModelLoadFailed, "x.dll is missing"):
            self.manager("native").load()

    def test_pytorch_and_cpu_do_not_touch_the_native_engine(self):
        with mock.patch.object(native_pin, "problems") as problems:
            for choice, cuda in (("pytorch", True), ("auto", False)):
                with self.assertRaises(ModelLoadFailed):
                    self.manager(choice).load(use_cuda=cuda)
            problems.assert_not_called()


class TestGenerationManager(_Base):
    def test_seed_and_voice_reach_the_native_engine(self):
        from engine.audio_manager import AudioManager
        os.makedirs(os.path.join(self.root, "voices", "v"))
        ref = os.path.join("voices", "v", "reference.wav")
        with open(os.path.join(self.root, ref), "wb") as f:
            f.write(b"x")
        model = self.model()
        mm = types.SimpleNamespace(
            is_loaded=True, device="cuda", sample_rate=24000,
            status=lambda: types.SimpleNamespace(
                cuda_available=True, gpu_name="Fake GPU", vram_used_mb=1.0),
            get_model_and_tokenizer=lambda: (model, "built in"))
        gm = GenerationManager(mm, AudioManager(
            os.path.join(self.root, "outputs")))
        voice = VoiceProfile(id="v", name="V", reference_audio_path=ref,
                             reference_transcript="szöveg", sample_rate=44100)
        params = GenerationParameters(seed=42, append_silence=0.0,
                                      normalize_output=False)
        request = GenerationRequest(text="Jó", parameters=params)
        prompt = PromptData(final_prompt="Jó", plain_text="Jó",
                            token_preview=[], warnings=[])
        result = gm.generate(request, prompt, voice)
        self.assertTrue(result.success)
        self.assertAlmostEqual(result.output_duration, 1.0)
        job = self.jobs()[0]
        self.assertEqual((job["seed"], job["reference_text"]), (42, "szöveg"))
        self.assertTrue(os.path.samefile(job["reference_path"],
                                         os.path.join(self.root, ref)))
        os.remove(os.path.join(self.root, ref))
        with self.assertRaises(ReferenceAudioMissing):
            gm.generate(request, prompt, voice)


@unittest.skipUnless(sys.platform == "win32", "Windows package")
class TestInstaller(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "app")
        self.src = os.path.join(tmp.name, "dl")
        os.makedirs(self.src)
        archive = os.path.join(self.src, "lib.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("libs/audiocpp.dll", b"dll")
            zf.writestr("../../evil.dll", b"evil")
            zf.writestr("include/audiocpp.h", b"h")
        model = os.path.join(self.src, native_pin.MODEL_FILE)
        with open(model, "wb") as f:
            f.write(b"model")
        sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
        for name, value in (
                ("ARCHIVES", (("https://x/lib.zip", os.path.getsize(archive),
                               sha(archive)),)),
                ("MODEL_SIZE", 5), ("MODEL_SHA256", sha(model))):
            p = mock.patch.object(native_pin, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_install_check_and_damage(self):
        self.assertFalse(native_pin.is_installed(self.root))
        native_pin.install(self.root, [self.src])
        self.assertEqual(native_pin.problems(self.root), [])
        folder = native_pin.engine_dir(self.root)
        self.assertEqual(sorted(os.listdir(folder)),
                         ["audiocpp.dll", "evil.dll", "installed.json"])
        self.assertTrue(os.path.exists(os.path.join(self.src, "lib.zip")))
        with open(native_pin.library_path(self.root), "wb") as f:
            f.write(b"changed")
        self.assertIn("audiocpp.dll", native_pin.problems(self.root)[0])

    def test_a_wrong_hash_is_refused(self):
        with mock.patch.object(native_pin, "MODEL_SHA256", "0" * 64):
            with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                native_pin.install(self.root, [self.src])
        self.assertFalse(native_pin.is_installed(self.root))


if __name__ == "__main__":
    unittest.main()
