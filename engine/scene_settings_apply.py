"""Apply settings to scenes — copy the active Scene's right-panel settings
to other Scenes of the Project in one step (SCENE_SETTINGS_APPLY_DESIGN.md).

Pure logic, no Qt. The caller (MainWindow) saves the active Scene first,
so the source is that Scene's stored state (= what the right panel
shows). Only the chosen groups are copied:

* ``voice``      — the Scene voice (``voice_profile_id``)
* ``delivery``   — emotion, style, speed, pitch, delivery
* ``generation`` — temperature, top_p, top_k, max_new_tokens,
                   append_silence
* ``seed``       — the seed (a fixed seed or random)

Never touched: the text, the Narration Blocks and their own overrides
(a block's Character voice, a block's emotion / style), generated audio
and combined outputs. A Scene that already has audio gets
``settings_changed_at`` so the sidebar can say its audio was made with
older settings. ``apply_settings`` returns a snapshot that
``undo_apply`` restores exactly.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from engine.models import GenerationParameters

GROUP_VOICE = "voice"
GROUP_DELIVERY = "delivery"
GROUP_GENERATION = "generation"
GROUP_SEED = "seed"
GROUP_ORDER = (GROUP_VOICE, GROUP_DELIVERY, GROUP_GENERATION, GROUP_SEED)
GROUP_LABELS = {GROUP_VOICE: "Voice", GROUP_DELIVERY: "Delivery",
                GROUP_GENERATION: "Generation", GROUP_SEED: "Seed"}
DEFAULT_GROUPS = (GROUP_VOICE, GROUP_GENERATION)

DELIVERY_FIELDS = ("emotion", "style", "speed", "pitch", "delivery")
GENERATION_FIELDS = ("temperature", "top_p", "top_k", "max_new_tokens",
                     "append_silence")
# Short labels for the change preview.
FIELD_LABELS = {"voice_profile_id": "voice", "emotion": "emotion",
                "style": "style", "speed": "speed", "pitch": "pitch",
                "delivery": "delivery", "temperature": "temp",
                "top_p": "top_p", "top_k": "top_k",
                "max_new_tokens": "tokens", "append_silence": "silence",
                "seed": "seed"}
# Scene-level prosody fields default to "Normal" when unset.
_NORMAL_DEFAULT = {"speed", "pitch", "delivery"}


def group_fields(group: str) -> Tuple[str, ...]:
    if group == GROUP_VOICE:
        return ("voice_profile_id",)
    if group == GROUP_DELIVERY:
        return DELIVERY_FIELDS
    if group == GROUP_GENERATION:
        return GENERATION_FIELDS
    if group == GROUP_SEED:
        return ("seed",)
    return ()


def _params(scene) -> GenerationParameters:
    p = getattr(scene, "parameters", None)
    return p if isinstance(p, GenerationParameters) else \
        GenerationParameters()


def read_value(scene, name: str):
    """The effective value of one field on ``scene``."""
    if name in GENERATION_FIELDS or name == "seed":
        return getattr(_params(scene), name)
    value = getattr(scene, name, None)
    if name in _NORMAL_DEFAULT and not value:
        return "Normal"
    return value


def source_values(scene, groups: Iterable[str]) -> Dict[str, Any]:
    return {f: read_value(scene, f) for g in groups for f in group_fields(g)}


def _same(a, b) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) < 1e-9
        except (TypeError, ValueError):
            return False
    return a == b


def has_audio(scene) -> bool:
    return bool(getattr(scene, "audio_assets", None)
                or getattr(scene, "combined_outputs", None))


def block_overrides(scene, groups: Iterable[str]) -> int:
    """How many Narration Blocks keep their own value for these groups
    (a block Character voice; a block emotion / style / prosody)."""
    groups = set(groups)
    n = 0
    for b in getattr(scene, "narration_blocks", None) or []:
        get = b.get if isinstance(b, dict) else (
            lambda k, _b=b: getattr(_b, k, None))
        if GROUP_VOICE in groups and get("character_id"):
            n += 1
        elif GROUP_DELIVERY in groups and any(
                get(f) for f in DELIVERY_FIELDS):
            n += 1
    return n


@dataclass
class ScenePlan:
    """One row of the preview."""
    scene_id: str
    name: str
    changes: List[Tuple[str, Any, Any]] = field(default_factory=list)
    has_audio: bool = False
    overrides: int = 0
    locked: bool = False
    lock_reason: str = ""

    @property
    def will_change(self) -> bool:
        return bool(self.changes) and not self.locked


def plan_apply(source_scene, scenes: Sequence[Any], groups: Iterable[str],
               locked: Optional[Dict[str, str]] = None) -> List[ScenePlan]:
    """The preview: per target Scene (the source itself is left out) the
    fields that would change, whether it has audio, how many blocks keep
    their own value, and whether it is locked (``locked``: id → reason,
    e.g. it is being generated now)."""
    groups = [g for g in GROUP_ORDER if g in set(groups)]
    src = source_values(source_scene, groups)
    locked = locked or {}
    out = []
    for s in scenes:
        sid = getattr(s, "id", "")
        if s is source_scene or sid == getattr(source_scene, "id", None):
            continue
        changes = [(f, read_value(s, f), v) for f, v in src.items()
                   if not _same(read_value(s, f), v)]
        out.append(ScenePlan(sid, getattr(s, "name", "") or sid, changes,
                             has_audio(s), block_overrides(s, groups),
                             sid in locked, locked.get(sid, "")))
    return out


def describe_change(name: str, old, new,
                    voice_name=None) -> str:
    """'temp 1.0 → 0.8' / 'voice anna → ferenc'."""
    def fmt(v):
        if name == "voice_profile_id":
            if not v:
                return "none"
            return voice_name(v) if voice_name else str(v)
        if name == "seed":
            return "random" if v is None else str(v)
        if v is None or v == "":
            return "none"
        if isinstance(v, float):
            return "{0:g}".format(round(v, 3))
        return str(v)
    return "{0} {1} → {2}".format(FIELD_LABELS.get(name, name),
                                      fmt(old), fmt(new))


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def apply_settings(source_scene, scenes: Sequence[Any],
                   groups: Iterable[str], scene_ids: Iterable[str],
                   locked: Optional[Dict[str, str]] = None,
                   now: Optional[str] = None) -> Dict[str, Any]:
    """Copy the chosen groups from ``source_scene`` to the Scenes in
    ``scene_ids`` (locked ones and the source are skipped). Returns the
    undo snapshot ``{"scenes": {id: {...old state...}}, "changed": [ids],
    "groups": [...], "at": ts}``."""
    groups = [g for g in GROUP_ORDER if g in set(groups)]
    src = source_values(source_scene, groups)
    wanted = set(scene_ids)
    locked = locked or {}
    stamp = now or _now()
    snap: Dict[str, Any] = {"scenes": {}, "changed": [], "groups": groups,
                            "at": stamp}
    for s in scenes:
        sid = getattr(s, "id", "")
        if (sid not in wanted or sid in locked or s is source_scene
                or sid == getattr(source_scene, "id", None)):
            continue
        if all(_same(read_value(s, f), v) for f, v in src.items()):
            continue
        snap["scenes"][sid] = {
            "voice_profile_id": getattr(s, "voice_profile_id", None),
            **{f: getattr(s, f, None) for f in DELIVERY_FIELDS},
            "parameters": copy.deepcopy(getattr(s, "parameters", None)),
            "settings_changed_at": getattr(s, "settings_changed_at", None),
        }
        params = None
        for f, v in src.items():
            if f in GENERATION_FIELDS or f == "seed":
                if params is None:
                    params = copy.deepcopy(_params(s))
                setattr(params, f, v)
            else:
                setattr(s, f, v)
        if params is not None:
            s.parameters = params
        if has_audio(s):
            s.settings_changed_at = stamp
        snap["changed"].append(sid)
    return snap


def undo_apply(scenes: Sequence[Any], snapshot: Dict[str, Any]) -> int:
    """Restore the Scenes saved in ``snapshot``; returns how many."""
    by_id = {getattr(s, "id", ""): s for s in scenes}
    n = 0
    for sid, old in (snapshot or {}).get("scenes", {}).items():
        s = by_id.get(sid)
        if s is None:
            continue
        s.voice_profile_id = old.get("voice_profile_id")
        for f in DELIVERY_FIELDS:
            setattr(s, f, old.get(f))
        s.parameters = copy.deepcopy(old.get("parameters"))
        s.settings_changed_at = old.get("settings_changed_at")
        n += 1
    return n


def _parse_time(text) -> Optional[datetime]:
    if not text or not isinstance(text, str):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y%m%d_%H%M%S",
                "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[:26], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def latest_audio_time(scene) -> Optional[datetime]:
    times = [_parse_time(a.get("generated_at"))
             for a in getattr(scene, "audio_assets", None) or []
             if isinstance(a, dict)]
    times += [_parse_time(c.get("created_at"))
              for c in getattr(scene, "combined_outputs", None) or []
              if isinstance(c, dict)]
    times = [t for t in times if t is not None]
    return max(times) if times else None


def settings_newer_than_audio(scene) -> bool:
    """True when the Scene's settings were changed by Apply after its
    newest audio was made (the sidebar notes it)."""
    changed = _parse_time(getattr(scene, "settings_changed_at", None))
    if changed is None or not has_audio(scene):
        return False
    audio = latest_audio_time(scene)
    return audio is None or changed > audio
