"""Child process that runs the Higgs model in audio.cpp (C++, CUDA).

Started by engine/native_engine.py, never imported by the app. A separate
process, so that a GPU driver crash cannot take the unsaved project along.
Needs only the standard library, NumPy and SoundFile: no PyTorch.

Protocol: one JSON object per line on stdin; one JSON line on stdout,
followed by ``bytes`` bytes of float32 audio when that field is there.
EOF on stdin (the app is gone) ends the process.
"""

import ctypes as C
import json
import os
import sys

_P = C.c_void_p
_S = C.c_char_p


class _ModelConfig(C.Structure):
    _fields_ = [("family", _S), ("config", _S), ("weight", _S), ("spec", _S)]


class _BackendConfig(C.Structure):
    _fields_ = [("backend", _S), ("device", C.c_int), ("threads", C.c_int)]


_SIGNATURES = {
    # name: (result type, argument types)
    "abi_version": (C.c_uint32, []),
    "last_error": (_S, []),
    "options_create": (_P, []),
    "options_set": (C.c_int, [_P, _S, _S]),
    "options_free": (None, [_P]),
    "registry_create": (C.c_int, [_S, C.POINTER(_P)]),
    "model_load": (C.c_int, [_P, _S, C.POINTER(_ModelConfig), _P,
                             C.POINTER(_P)]),
    "session_create": (C.c_int, [_P, _S, _S, C.POINTER(_BackendConfig), _P,
                                 C.POINTER(_P)]),
    "session_backend": (C.c_int, [_P, C.POINTER(_S), C.POINTER(C.c_int),
                                  C.POINTER(_S), C.POINTER(_S)]),
    "session_run": (C.c_int, [_P, _P, C.POINTER(_P)]),
    "request_create": (_P, []),
    "request_free": (None, [_P]),
    "request_set_text": (C.c_int, [_P, _S, _S]),
    "request_set_option": (C.c_int, [_P, _S, _S]),
    "request_set_voice_audio": (C.c_int, [_P, C.POINTER(C.c_float),
                                          C.c_size_t, C.c_int, C.c_int]),
    "result_audio": (C.c_int, [_P, C.POINTER(C.POINTER(C.c_float)),
                               C.POINTER(C.c_size_t), C.POINTER(C.c_int),
                               C.POINTER(C.c_int)]),
    "result_free": (None, [_P]),
}


def use_utf8_paths():
    """audio.cpp reads paths in the C runtime's code page. The default one
    cannot hold every folder name (a user called Győző), UTF-8 can.
    LC_CTYPE only: number formats stay as they are."""
    if os.name != "nt":
        return None
    crt = C.CDLL("ucrtbase")
    crt.setlocale.restype, crt.setlocale.argtypes = _S, [C.c_int, _S]
    return crt.setlocale(2, b".UTF-8")


class Native:
    def __init__(self, library: str, model: str, backend: str):
        folder = os.path.dirname(os.path.abspath(library))
        self._dll_dir = os.add_dll_directory(folder)
        # ggml-cuda.dll is a plugin loaded by plain name: Windows looks for
        # its cuBLAS / cudart in the program folder (python.exe) and PATH.
        os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
        use_utf8_paths()
        lib = C.CDLL(os.path.abspath(library))
        self.f = {}
        for name, (res, args) in _SIGNATURES.items():
            fn = getattr(lib, "audiocpp_" + name)
            fn.restype, fn.argtypes = res, args
            self.f[name] = fn
        if self.f["abi_version"]() >> 16 != 0:
            raise RuntimeError("unexpected audio.cpp ABI version")
        self._voice = (None, None, 0)      # last decoded reference file

        registry, handle, session = _P(), _P(), _P()
        self._ok(self.f["registry_create"](None, C.byref(registry)))
        config = _ModelConfig(b"higgs_audio_tts", None, None, None)
        self._ok(self.f["model_load"](registry, model.encode("utf-8"),
                                      C.byref(config), None,
                                      C.byref(handle)))
        options = self.f["options_create"]()
        for key, value in (
                # "full": the prompt is always computed from scratch, so a
                # seed gives the same take whatever was generated before it.
                ("higgs_audio_tts.reference_prefill_mode", "full"),
                # encoded reference voices kept (a dialogue uses several)
                ("higgs_audio_tts.reference_cache_slots", "8")):
            self._ok(self.f["options_set"](options, key.encode(),
                                           value.encode()))
        self._ok(self.f["session_create"](
            handle, b"clon", b"offline",
            C.byref(_BackendConfig(backend.encode(), 0, 4)), options,
            C.byref(session)))
        self.f["options_free"](options)
        self.session = session
        self._keep = (registry, handle)

    def _ok(self, status: int) -> None:
        if status:
            detail = (self.f["last_error"]() or b"").decode("utf-8", "replace")
            raise RuntimeError(detail or "audio.cpp error %d" % status)

    def device(self) -> dict:
        backend, index = _S(), C.c_int()
        name, desc = _S(), _S()
        self._ok(self.f["session_backend"](
            self.session, C.byref(backend), C.byref(index), C.byref(name),
            C.byref(desc)))
        text = lambda v: (v.value or b"").decode("utf-8", "replace")
        return {"backend": text(backend), "gpu_name": text(desc) or text(name)}

    def generate(self, job: dict):
        import numpy as np
        request = self.f["request_create"]()
        result = _P()
        try:
            text = job["text"]
            self._ok(self.f["request_set_text"](request, text.encode("utf-8"),
                                                b""))
            options = {
                "temperature": job["temperature"],
                "top_p": job["top_p"], "top_k": job["top_k"],
                "max_tokens": job["max_new_tokens"],
                # GUINEO splits the text itself; one request = one take.
                "text_chunk_size": max(4000, 4 * len(text)),
                # A take that hits the limit comes back; output_guard judges
                # it, as with the PyTorch engine.
                "allow_incomplete_generation": "true",
            }
            if job.get("seed") is not None:
                options["seed"] = int(job["seed"]) & 0xFFFFFFFF
            if job.get("reference_path"):
                samples, rate = self._reference(job["reference_path"])
                self._ok(self.f["request_set_voice_audio"](
                    request, samples.ctypes.data_as(C.POINTER(C.c_float)),
                    len(samples), rate, 1))
                if job.get("reference_text"):
                    options["reference_text"] = job["reference_text"]
            for key, value in options.items():
                self._ok(self.f["request_set_option"](
                    request, key.encode(), str(value).encode("utf-8")))
            self._ok(self.f["session_run"](self.session, request,
                                           C.byref(result)))
            data, frames = C.POINTER(C.c_float)(), C.c_size_t()
            rate, channels = C.c_int(), C.c_int()
            self._ok(self.f["result_audio"](
                result, C.byref(data), C.byref(frames), C.byref(rate),
                C.byref(channels)))
            count = frames.value * channels.value
            audio = (np.ctypeslib.as_array(data, (count,)).copy()
                     if count else np.zeros(0, np.float32))
            if channels.value > 1:
                audio = audio.reshape(-1, channels.value).mean(axis=1)
            return audio.astype(np.float32), rate.value
        finally:
            if result:
                self.f["result_free"](result)
            self.f["request_free"](request)

    def _reference(self, path: str):
        """Mono float32 samples of a voice file, decoded once per change."""
        import numpy as np
        import soundfile as sf
        info = os.stat(path)
        key = (path, info.st_mtime_ns, info.st_size)
        if self._voice[0] != key:
            x, rate = sf.read(path, dtype="float32", always_2d=True)
            self._voice = (key, np.ascontiguousarray(x.mean(axis=1)), rate)
        return self._voice[1], self._voice[2]


def main() -> int:
    # The C++ code may print; keep the real stdout for the protocol only.
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)

    def send(message: dict, payload: bytes = b"") -> None:
        if payload:
            message["bytes"] = len(payload)
        out.write(json.dumps(message).encode("utf-8") + b"\n" + payload)
        out.flush()

    try:
        native = Native(*sys.argv[1:4])
        send(dict(native.device(), ok=True))
    except Exception as exc:
        send({"ok": False, "error": str(exc)})
        return 1
    for line in sys.stdin.buffer:
        try:
            audio, rate = native.generate(json.loads(line))
            send({"ok": True, "sample_rate": rate}, audio.tobytes())
        except Exception as exc:
            send({"ok": False, "error": str(exc)})
    return 0


if __name__ == "__main__":
    code = main()
    sys.stderr.flush()
    # Skip the C++ static destructors: the driver frees the GPU memory.
    os._exit(code)
