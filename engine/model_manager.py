"""
GUINEO Engine - Model Manager
=============================

Owns the only model instance: load, warm up, unload, report status. The
model runs in the native engine (audio.cpp, C++) in a child process; see
engine/native_engine.py and docs/design/NATIVE_ENGINE_DESIGN.md. Never
builds prompts, never manages voices, never writes audio files.
"""

from __future__ import annotations
import threading
from typing import Optional, Tuple

from engine import native_engine, native_pin
from engine.logger import get_logger
from engine.errors import CudaUnavailable, ModelLoadFailed, ModelNotLoaded
from engine.models import ModelStatus
from engine.events import EventBus, EventType, Event

logger = get_logger("model_manager")

MODEL_ID = native_pin.MODEL_ID
HIGGS_SAMPLE_RATE = 24000  # Output is mono 24 kHz (verified from model card).
# audio.cpp tokenizes by itself; callers still get a (model, tokenizer) pair.
_BUILT_IN_TOKENIZER = "built in"


class ModelManager:
    """Owns the single model instance; it stays loaded until unload().

    Two locks (P3.29, the frozen "Loading Model" dialog):
      * ``_state_lock`` guards the fields and is held for microseconds, so
        ``status()`` / ``is_loaded`` never block the GUI thread;
      * ``_load_lock`` serializes whole load() / unload() / warmup() calls
        and is never taken by status readers.
    """

    def __init__(self, event_bus: Optional[EventBus], app_root: str):
        self._event_bus = event_bus
        self._app_root = app_root
        self._state_lock = threading.RLock()
        self._load_lock = threading.Lock()
        self._model = None
        self._loading = False
        self._phase = ""          # shown by the load dialog

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------
    def load(self) -> ModelStatus:
        """Load the model. Takes seconds: call it on a worker thread.

        Raises CudaUnavailable without an NVIDIA GPU and ModelLoadFailed
        when the engine is not installed or cannot start.
        """
        with self._load_lock:
            if self.is_loaded:
                logger.info("Model already loaded; skipping.")
                return self.status()
            problems = native_pin.problems(self._app_root)
            if problems:
                raise ModelLoadFailed(
                    "The speech engine cannot be used: {0}.".format(
                        "; ".join(problems)),
                    "Close GUINEO and start it again; the missing files are "
                    "downloaded at the start.")
            if not native_engine.gpu_name():
                raise CudaUnavailable("No NVIDIA GPU was found.")

            with self._state_lock:
                self._loading = True
                self._phase = "Loading the speech engine..."
            self._emit_status_changed()
            try:
                model = native_engine.NativeModel(self._app_root)
            except Exception as exc:
                logger.exception("Model load failed: %s", exc)
                with self._state_lock:
                    self._loading = False
                    self._phase = ""
                raise ModelLoadFailed(
                    "The speech engine failed to start: {0}".format(exc),
                ) from exc
            with self._state_lock:
                self._model = model
                self._loading = False
                self._phase = ""
            if self._event_bus is not None:
                self._event_bus.emit(Event(EventType.MODEL_LOADED,
                                           self.status()))
            return self.status()

    @property
    def is_installed(self) -> bool:
        """The speech engine and its model file are on the disk."""
        return native_pin.is_installed(self._app_root)

    def warmup(self) -> None:
        """Run one very short take, so that the first real one is not
        slower. A failure is logged only."""
        with self._load_lock:
            model, tokenizer = self.get_model_and_tokenizer()
            logger.info("Warming up model with a short test generation ...")
            try:
                model.generate_speech("Warmup.", tokenizer,
                                      max_new_tokens=128)
                logger.info("Model warmup complete.")
            except Exception as exc:
                logger.warning("Warmup failed (non-fatal): %s", exc)

    def unload(self) -> None:
        """Release the model (application shutdown)."""
        with self._load_lock:
            with self._state_lock:
                model, self._model = self._model, None
                self._phase = ""
            if model is None:
                return
            logger.info("Unloading the model ...")
            model.close()
            if self._event_bus is not None:
                self._event_bus.emit(Event(EventType.MODEL_UNLOADED))
            logger.info("Model unloaded.")

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------
    def status(self) -> ModelStatus:
        """A snapshot of the state. Called from the GUI thread, also while
        a load is running: it must stay fast and never raise."""
        with self._state_lock:
            model, loading, phase = self._model, self._loading, self._phase
        gpu = (model.gpu_name if model is not None
               else native_engine.gpu_name())
        status = ModelStatus(
            model_loaded=model is not None,
            tokenizer_loaded=model is not None,
            loading=loading,
            model_id=MODEL_ID,
            dtype="bfloat16",
            phase=phase,
            device="cuda" if model is not None else "",
        )
        if gpu:
            status.cuda_available = True
            status.gpu_name = gpu
            status.gpu_count = 1
            used, status.vram_total_mb = native_engine.gpu_memory_mb()
            if model is not None:
                status.vram_used_mb = used
        return status

    def _emit_status_changed(self) -> None:
        if self._event_bus is not None:
            self._event_bus.emit(Event(EventType.ENGINE_STATUS_CHANGED,
                                       self.status()))

    # ------------------------------------------------------------------
    # Access (read-only - used by GenerationManager)
    # ------------------------------------------------------------------
    def get_model_and_tokenizer(self) -> Tuple:
        """Return (model, tokenizer), raising if not loaded. Only the
        GenerationManager calls this, and only to generate_speech()."""
        with self._state_lock:
            if self._model is None:
                raise ModelNotLoaded("The model is not loaded yet.")
            return self._model, _BUILT_IN_TOKENIZER

    @property
    def is_loaded(self) -> bool:
        with self._state_lock:
            return self._model is not None

    @property
    def sample_rate(self) -> int:
        """The model's output sample rate (24 kHz for Higgs V3)."""
        return HIGGS_SAMPLE_RATE
