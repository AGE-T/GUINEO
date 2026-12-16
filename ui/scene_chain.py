"""
GUINEO P3.49 — Scene chain: generate every Scene in one run.

Design record: docs/design/P3_49_SCENE_CHAIN.md (approved 2026-12-11).

Two parts, both UI-layer (no new engine module):

* ``scene_readiness`` / ``scene_voice_state`` — PURE checks of a Scene
  model (no widgets). The pre-flight window and the sidebar voice icon
  use the same functions, so they never disagree.
* ``SceneChainController`` — runs the checked Scenes one after another
  through MainWindow's EXISTING single-Scene Generate Long path
  (``_switch_to_scene`` → ``_start_chain_scene`` → the batch manager).
  It never touches the batch manager's internals: MainWindow forwards
  each finished Scene run (``on_scene_finished``) and the controller
  decides the next step on the next event-loop turn.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Optional

from PySide6.QtCore import QObject, QTimer, Signal

# ---------------------------------------------------------------------------
# Readiness (pure)
# ---------------------------------------------------------------------------
OK = "ok"
WARN = "warn"
BLOCK = "block"      # cannot run (empty text / invalid ranges)

VOICE_OK = "ok"
VOICE_MISSING = "missing"
VOICE_DELETED = "deleted"


@dataclass
class Readiness:
    level: str = OK                         # OK / WARN / BLOCK
    problems: List[str] = field(default_factory=list)
    voice_state: str = VOICE_OK
    part_estimate: int = 0                  # blocks, or 1 for plain text

    @property
    def runnable(self) -> bool:
        return self.level != BLOCK

    @property
    def summary(self) -> str:
        if not self.problems:
            return "Ready"
        return "; ".join(self.problems)


def scene_voice_state(voice_id: Optional[str],
                      get_voice: Callable[[str], object]) -> str:
    """"ok" (set and exists), "missing" (not set) or "deleted"."""
    if not voice_id:
        return VOICE_MISSING
    try:
        return VOICE_OK if get_voice(voice_id) else VOICE_DELETED
    except Exception:
        return VOICE_DELETED


VOICE_TOOLTIPS = {
    VOICE_MISSING: ("No default voice — lines without a Character voice "
                    "will get a random voice."),
    VOICE_DELETED: ("This Scene's voice no longer exists — lines without a "
                    "Character voice will get a random voice."),
}


def _scene_blocks(scene, blocks=None):
    """PromptBlocks of ``scene`` (``blocks`` = live editor blocks)."""
    if blocks is not None:
        return list(blocks)
    raw = getattr(scene, "narration_blocks", None) or []
    if not raw:
        return []
    try:
        from engine.narration_blocks import PromptBlock
        return [PromptBlock.from_dict(b) for b in raw]
    except Exception:
        return []


def scene_voice_coverage(scene, project, get_voice,
                         voice_id: Optional[str] = None,
                         blocks=None):
    """Voice coverage of a Scene for the row icon: (state, tooltip).

    Mirrors the generation voice precedence: a block whose Character has
    a voice uses that voice; every other line uses the Scene's default
    voice. So a Scene with NO default voice is still fully voiced when
    every block has a Character voice (user report 2026-12-13: such
    Scenes stayed amber).

      "ok"      every line has an existing voice
      "missing" some lines need the default voice and none is set
      "deleted" a needed voice (default or Character) no longer exists
    """
    effective = (voice_id if voice_id is not None
                 else getattr(scene, "voice_profile_id", None))
    default_state = scene_voice_state(effective, get_voice)
    default_name = ""
    if default_state == VOICE_OK:
        try:
            default_name = getattr(get_voice(effective), "name", "") or ""
        except Exception:
            default_name = ""
    blist = _scene_blocks(scene, blocks)
    needs_default = not blist
    char_names, dead_names = [], []
    for b in blist:
        cid = getattr(b, "character_id", None)
        char = project.get_character(cid) if (cid and project) else None
        cvoice = getattr(char, "voice_profile_id", None) if char else None
        if not cvoice:
            needs_default = True
            continue
        if scene_voice_state(cvoice, get_voice) == VOICE_OK:
            if char.name not in char_names:
                char_names.append(char.name)
        elif char.name not in dead_names:
            dead_names.append(char.name)
    if dead_names:
        return VOICE_DELETED, (
            "Character voice deleted ({0}) \u2014 those lines will "
            "fail.".format(", ".join(dead_names)))
    if needs_default and default_state != VOICE_OK:
        tip = VOICE_TOOLTIPS[default_state]
        if char_names:
            tip += " Character voices: {0}.".format(", ".join(char_names))
        return default_state, tip
    parts = []
    if needs_default:
        parts.append("Default voice: {0}".format(default_name or "set"))
    if char_names:
        parts.append("Character voices: {0}".format(", ".join(char_names)))
    return VOICE_OK, " \u00b7 ".join(parts) or "Voice set"


def scene_readiness(scene, project, get_voice,
                    voice_id: Optional[str] = None) -> Readiness:
    """Check whether ``scene`` can be generated unattended.

    ``voice_id`` overrides ``scene.voice_profile_id`` (the ACTIVE Scene's
    live panel value). Mirrors what Generate Long and the generation
    voice precedence will do; it never changes the Scene.
    """
    r = Readiness()
    text = getattr(scene, "text", "") or ""
    if not text.strip():
        r.level = BLOCK
        r.problems.append("Empty — no text")
        r.voice_state = scene_voice_state(
            voice_id if voice_id is not None
            else getattr(scene, "voice_profile_id", None), get_voice)
        return r

    blocks = []
    raw_blocks = getattr(scene, "narration_blocks", None) or []
    if raw_blocks:
        try:
            from engine.narration_blocks import PromptBlock
            blocks = [PromptBlock.from_dict(b) for b in raw_blocks]
        except Exception:
            blocks = []
    if blocks:
        try:
            from engine.narration_block_manager import validate_block_ranges
            issues = validate_block_ranges(blocks, text)
        except Exception:
            issues = []
        if issues:
            r.level = BLOCK
            r.problems.append(
                "{0} Block range(s) do not match the text — open the "
                "Scene and use Re-detect Blocks".format(len(issues)))
        r.part_estimate = len(blocks)
    else:
        r.part_estimate = 1

    # Voice: which parts would fall back to the Scene's default voice?
    effective = (voice_id if voice_id is not None
                 else getattr(scene, "voice_profile_id", None))
    r.voice_state = scene_voice_state(effective, get_voice)
    needs_default = True
    deleted_chars = []
    if blocks:
        needs_default = False
        for b in blocks:
            cid = getattr(b, "character_id", None)
            char = project.get_character(cid) if (cid and project) else None
            cvoice = getattr(char, "voice_profile_id", None) if char else None
            if not cvoice:
                needs_default = True
                continue
            if scene_voice_state(cvoice, get_voice) != VOICE_OK:
                if char.name not in deleted_chars:
                    deleted_chars.append(char.name)
    if needs_default and r.voice_state != VOICE_OK:
        if r.level != BLOCK:
            r.level = WARN
        r.problems.append(
            "No default voice — some lines get a random voice"
            if r.voice_state == VOICE_MISSING
            else "Voice deleted — some lines get a random voice")
    if deleted_chars:
        if r.level != BLOCK:
            r.level = WARN
        r.problems.append(
            "Character voice deleted ({0}) — those lines will fail".format(
                ", ".join(deleted_chars)))
    return r


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------
# Per-Scene outcome codes (summary window).
RESULT_COMPLETE = "complete"
RESULT_PARTIAL = "partial"        # finished with failed parts
RESULT_STOPPED = "stopped"
RESULT_NOT_STARTED = "not_started"
RESULT_START_FAILED = "start_failed"
# 2026-12-16: "Continue where it stopped" found nothing to generate
# (every expected part of the Scene already has audio).
RESULT_ALREADY_DONE = "already_done"


@dataclass
class ChainItem:
    scene_id: str
    name: str
    result: str = RESULT_NOT_STARTED
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    note: str = ""


class SceneChainController(QObject):
    """Runs Scenes one after another through a host (MainWindow).

    Host contract (duck-typed, so tests can use a fake):
      ``chain_start_scene(scene_id) -> (ok: bool, run_id: str, note: str)``
        (``ok is None``: nothing to generate — the Scene is already
        complete; the chain moves on without a run)
      ``chain_save_project()``
      ``chain_ask_continue(item) -> bool``   (after a Scene with failures)
      ``chain_finished(items, stopped)``      (summary + unlock)
    The host calls ``on_scene_finished(scene_id, run_id, summary)`` when
    a Scene's batch run ends (MainWindow does it from
    ``_on_scene_batch_completed``).
    """

    progress_changed = Signal(int, int, str)   # index (1-based), total, name
    finished = Signal()

    def __init__(self, host, items: List[ChainItem], parent=None):
        super().__init__(parent)
        self._host = host
        self.items = list(items)
        self._index = -1
        self._run_id = ""
        self._running = False
        self._stop_requested = False

    # ---- state ------------------------------------------------------
    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def current(self) -> Optional[ChainItem]:
        if 0 <= self._index < len(self.items):
            return self.items[self._index]
        return None

    @property
    def current_run_id(self) -> str:
        return self._run_id

    # ---- control ----------------------------------------------------
    def start(self) -> None:
        if self._running or not self.items:
            return
        self._running = True
        self._stop_requested = False
        self._index = -1
        self._advance()

    def request_stop(self) -> None:
        """Stop after the current Scene's run has ended (the host stops
        the batch itself; this only prevents the next Scene)."""
        self._stop_requested = True

    def on_scene_finished(self, scene_id: str, run_id: str,
                          summary) -> None:
        item = self.current
        if not self._running or item is None:
            return
        if scene_id != item.scene_id or (self._run_id and run_id
                                         and run_id != self._run_id):
            # Not our run (e.g. a later regen in the Batch window).
            return
        item.completed = int(getattr(summary, "completed", 0) or 0)
        item.failed = int(getattr(summary, "failed", 0) or 0)
        item.skipped = int(getattr(summary, "skipped", 0) or 0)
        stopped = bool(getattr(summary, "stopped", False))
        if stopped:
            item.result = RESULT_STOPPED
            self._stop_requested = True
        elif item.failed:
            item.result = RESULT_PARTIAL
        else:
            item.result = RESULT_COMPLETE
        self._run_id = ""
        # Next step on the next event-loop turn: the batch manager may
        # still be inside its finish path; never re-enter it from here.
        QTimer.singleShot(0, self._after_scene)

    # ---- internals --------------------------------------------------
    def _after_scene(self) -> None:
        if not self._running:
            return
        try:
            self._host.chain_save_project()
        except Exception:
            pass
        item = self.current
        if (not self._stop_requested and item is not None
                and item.result == RESULT_PARTIAL
                and self._index < len(self.items) - 1):
            if not self._host.chain_ask_continue(item):
                self._stop_requested = True
        self._advance()

    def _advance(self) -> None:
        while True:
            if self._stop_requested:
                return self._finish(stopped=True)
            self._index += 1
            item = self.current
            if item is None:
                return self._finish(stopped=False)
            self.progress_changed.emit(self._index + 1, len(self.items),
                                       item.name)
            ok, run_id, note = self._host.chain_start_scene(item.scene_id)
            if ok:
                self._run_id = run_id or ""
                item.note = note or ""
                return
            if ok is None:
                item.result = RESULT_ALREADY_DONE
                item.note = note or ""
                continue
            item.result = RESULT_START_FAILED
            item.note = note or "Could not start"
            # A Scene that cannot start is reported, the chain goes on
            # (nothing was generated, so nothing to ask about).

    def _finish(self, stopped: bool) -> None:
        self._running = False
        try:
            self._host.chain_finished(self.items, stopped)
        finally:
            self.finished.emit()
