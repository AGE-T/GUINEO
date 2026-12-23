"""The native engine as seen by the app: a model object that lives in a
child process (engine/native_worker.py).

``NativeModel.generate_speech`` has the keyword arguments of the PyTorch
model's method, except that the voice is given as a file path and the seed
is an argument. ModelManager owns the single instance.
"""

import ctypes
import json
import os
import subprocess
import sys
import threading
from typing import Optional

from engine import native_pin
from engine.logger import get_logger

logger = get_logger("native_engine")

SETTING_CHOICES = ("auto", "native", "pytorch")
WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "native_worker.py")


def app_root_for(model_path: str) -> str:
    """<root>/models/higgs-audio-v3 -> <root>"""
    return os.path.dirname(os.path.dirname(os.path.abspath(model_path)))


def _nvml():
    """(library, first GPU), OSError if there is no NVIDIA driver or GPU.
    nvml.dll comes with the driver; a query takes under a millisecond."""
    try:
        nvml, handle = ctypes.CDLL("nvml.dll"), ctypes.c_void_p()
        if not _nvml_ready:
            if nvml.nvmlInit_v2() != 0:
                raise OSError("nvmlInit failed")
            _nvml_ready.append(True)
        if nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)):
            raise OSError("no NVIDIA GPU")
        return nvml, handle
    except AttributeError as exc:
        raise OSError(str(exc)) from exc


def gpu_name():
    """The first NVIDIA GPU, "" if there is none. Does not need torch."""
    try:
        nvml, handle = _nvml()
        name = ctypes.create_string_buffer(96)
        if nvml.nvmlDeviceGetName(handle, name, 96):
            return ""
        return name.value.decode("utf-8", "replace")
    except OSError:
        return ""


def will_be_used(app_root, choice):
    """True if loading the model is going to start the native engine."""
    return (choice != "pytorch" and native_pin.is_installed(app_root)
            and bool(gpu_name()))


def gpu_memory_mb():
    """(used, total) of the first NVIDIA GPU in MiB, (0, 0) if unknown.
    The model is in another process, so torch cannot tell."""
    class _Memory(ctypes.Structure):
        _fields_ = [("total", ctypes.c_ulonglong),
                    ("free", ctypes.c_ulonglong),
                    ("used", ctypes.c_ulonglong)]
    try:
        nvml, handle = _nvml()
        memory = _Memory()
        if nvml.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(memory)):
            return 0.0, 0.0
        return memory.used / 1048576.0, memory.total / 1048576.0
    except OSError:
        return 0.0, 0.0


_nvml_ready = []


class NativeModel:
    is_native = True

    def __init__(self, app_root: str, backend: str = "cuda"):
        self.gpu_name = ""
        self._lock = threading.Lock()
        self._app_root = app_root
        self._backend = backend
        self._proc: Optional[subprocess.Popen] = None
        self._log = None
        self._closed = False
        self._start()

    # -- process -----------------------------------------------------------
    def _start(self) -> None:
        logs = os.path.join(self._app_root, "logs")
        os.makedirs(logs, exist_ok=True)
        self._log_path = os.path.join(logs, "native_engine.log")
        self._log = open(self._log_path, "wb")
        self._proc = subprocess.Popen(
            [sys.executable, "-u", WORKER,
             native_pin.library_path(self._app_root),
             native_pin.model_path(self._app_root), self._backend],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log,
            cwd=self._app_root,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            hello = self._read()
        except Exception:
            self._stop()
            raise
        self.gpu_name = hello.get("gpu_name", "")
        logger.info("Native engine ready: audio.cpp %s, %s, %s",
                    native_pin.VERSION, hello.get("backend"), self.gpu_name)

    def _read(self) -> dict:
        line = self._proc.stdout.readline()
        if not line:
            code = self._proc.wait(timeout=10)
            raise RuntimeError("the native engine stopped unexpectedly "
                               "(exit code {0}); see {1}".format(
                                   code, self._log_path))
        message = json.loads(line)
        if not message.get("ok"):
            raise RuntimeError(message.get("error") or "native engine error")
        size = message.get("bytes", 0)
        if size:
            data = self._proc.stdout.read(size)
            if len(data) != size:
                raise RuntimeError("the native engine stopped while sending "
                                   "audio; see " + self._log_path)
            message["data"] = data
        return message

    def _stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            for stream in (proc.stdin, proc.stdout):
                try:
                    stream.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        if self._log is not None:
            self._log.close()
            self._log = None

    def close(self) -> None:
        """End the child process; a running take is abandoned. Does not
        wait for the lock a running take holds, so shutdown never hangs."""
        self._closed = True
        proc = self._proc
        if proc is not None and proc.poll() is None and self._lock.locked():
            proc.kill()
        with self._lock:
            self._stop()

    # -- generation --------------------------------------------------------
    def generate_speech(self, text, tokenizer=None, *, reference_path=None,
                        reference_text=None, max_new_tokens=2048,
                        temperature=1.0, top_p=None, top_k=None, seed=None):
        """One take as mono float32 samples at 24 kHz."""
        import numpy as np
        if temperature <= 1e-5:           # greedy, as in the PyTorch model
            temperature, top_k = 1.0, 1
        job = {"text": text, "temperature": temperature,
               "top_p": 1.0 if top_p is None else top_p,
               "top_k": 1026 if not top_k else top_k,
               "max_new_tokens": max_new_tokens, "seed": seed,
               "reference_path": reference_path,
               "reference_text": reference_text}
        with self._lock:
            if self._closed:
                raise RuntimeError("the native engine is closed")
            if self._proc is None or self._proc.poll() is not None:
                logger.warning("Native engine is not running; restarting it")
                self._stop()
                self._start()
            try:
                self._proc.stdin.write(
                    json.dumps(job).encode("utf-8") + b"\n")
                self._proc.stdin.flush()
            except OSError as exc:
                raise RuntimeError("the native engine stopped unexpectedly; "
                                   "see " + self._log_path) from exc
            message = self._read()
        return np.frombuffer(message.get("data", b""), dtype=np.float32)
