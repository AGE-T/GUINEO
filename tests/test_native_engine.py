"""Native engine (docs/design/NATIVE_ENGINE_DESIGN.md): loading, the
child-process protocol and the installer. No GPU, no real model."""

import hashlib
import json
import os
import subprocess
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
from engine.errors import (CudaUnavailable, ModelLoadFailed,  # noqa: E402
                           ModelNotLoaded, ReferenceAudioMissing)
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


class TestModelManager(_Base):
    def manager(self, problems=(), gpu="Fake GPU"):
        for target, name, value in (
                (native_pin, "problems", list(problems)),
                (native_engine, "gpu_name", gpu)):
            p = mock.patch.object(target, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        m = ModelManager(None, self.root)
        self.addCleanup(m.unload)
        return m

    def test_load_and_unload(self):
        m = self.manager()
        status = m.load()
        self.assertEqual((status.model_loaded, status.device,
                          status.cuda_available, status.gpu_name),
                         (True, "cuda", True, "Fake GPU"))
        m.unload()
        self.assertFalse(m.is_loaded)
        with self.assertRaises(ModelNotLoaded):
            m.get_model_and_tokenizer()

    def test_what_is_wrong_is_said(self):
        with mock.patch.dict(os.environ, {"FAKE_FAIL": "1"}):
            with self.assertRaisesRegex(ModelLoadFailed, "no CUDA here"):
                self.manager().load()
        with self.assertRaisesRegex(ModelLoadFailed, "x.dll is missing"):
            self.manager(["x.dll is missing"]).load()
        with self.assertRaisesRegex(CudaUnavailable, "No NVIDIA GPU"):
            self.manager(gpu="").load()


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

    def test_a_failed_model_download_keeps_the_finished_engine(self):
        with mock.patch.object(native_pin, "MODEL_SHA256", "0" * 64):
            with self.assertRaises(RuntimeError):
                native_pin.install(self.root, [self.src])
        self.assertEqual(native_pin.problems(self.root),
                         [native_pin.MODEL_FILE + " is missing"])
        self.assertEqual(native_pin.bytes_needed(self.root), 5)
        os.remove(os.path.join(self.src, "lib.zip"))    # not needed again
        native_pin.install(self.root, [self.src])
        self.assertEqual(native_pin.problems(self.root), [])


@unittest.skipUnless(os.name == "nt", "Windows code pages")
class TestFolderNames(unittest.TestCase):
    def test_c_runtime_opens_a_path_outside_the_code_page(self):
        """An install under C:\\Users\\Győző: the engine must find its model."""
        code = (
            "import ctypes, sys\n"
            "from engine.native_worker import use_utf8_paths\n"
            "assert use_utf8_paths()\n"
            "fopen = ctypes.CDLL('ucrtbase').fopen\n"
            "fopen.restype = ctypes.c_void_p\n"
            "sys.exit(0 if fopen(sys.argv[1].encode('utf-8'), b'rb') else 1)")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "Győző 日本.gguf")
            with open(path, "wb") as f:
                f.write(b"x")
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            done = subprocess.run([sys.executable, "-c", code, path],
                                  cwd=root, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
