"""Project setup wizard — presets, plan, apply, undo
(docs/design/SETUP_WIZARD_DESIGN.md). Pure logic, no Qt.

The wizard collects named choices (``SetupChoices``); this module turns
them into concrete settings and writes them in one step:

* every chosen Scene: voice (the narrator), delivery (emotion, style,
  speed, pitch, delivery) and the generation freedom (temperature, top_p,
  top_k — the other generation values and the seed are left alone);
* every Character: its voice;
* Mix & Master: loudness preset, voice tone (EQ) and dynamics;
* ``Project.setup``: the choices, to prefill the wizard next time.

Never touched: text, Narration Blocks and their overrides, generated
audio, music. A Scene with audio only gets ``settings_changed_at``.
``apply_setup`` returns a snapshot that ``undo_setup`` restores exactly.

A project that already has settings (2026-12-22): the start values are
what the Scenes and Mix & Master use now, and ``KEEP`` stands for "leave
it as it is" where they differ or were fine-tuned. Going through the
wizard without picking anything therefore changes nothing.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from engine.eq import TONE_PRESETS, match_tone, tone_eq
from engine.mastering import (
    DYNAMICS_PRESETS, PRESETS, apply_preset, dynamics_value, match_dynamics,
    master_settings,
)
from engine.models import GenerationParameters
from engine.scene_settings_apply import has_audio, undo_apply

# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------
# Generation freedom — the "AI freedom" table of the wizard and the panel.
FREEDOM_LEVELS = (
    # key, label, temperature, top_p, top_k
    ("strict", "Strict", 0.5, 0.80, 50),
    ("focused", "Focused", 0.8, 0.90, 100),
    ("balanced", "Balanced", 1.0, 0.95, 200),
    ("expressive", "Expressive", 1.3, 0.95, 300),
    ("wild", "Wild", 1.5, 1.0, 300),
)
FREEDOM = {k: {"label": l, "temperature": t, "top_p": p, "top_k": k_}
           for k, l, t, p, k_ in FREEDOM_LEVELS}

READING_STYLES: Dict[str, Dict[str, Any]] = {
    "calm": {"label": "Calm narrator",
             "note": "Even, clear and easy to follow for hours.",
             "emotion": None, "style": None, "speed": "Normal",
             "pitch": "Normal", "delivery": "Normal",
             "freedom": "focused"},
    "lively": {"label": "Lively storyteller",
               "note": "More colour and movement in the voice.",
               "emotion": None, "style": None, "speed": "Normal",
               "pitch": "Normal", "delivery": "Expressive High",
               "freedom": "balanced"},
    "conversational": {"label": "Conversational",
                       "note": "Natural, like talking to the listener.",
                       "emotion": None, "style": None, "speed": "Normal",
                       "pitch": "Normal", "delivery": "Normal",
                       "freedom": "balanced"},
    "bedtime": {"label": "Bedtime",
                "note": "Slow, soft and warm.",
                "emotion": "Contentment", "style": None, "speed": "Slow",
                "pitch": "Normal", "delivery": "Expressive Low",
                "freedom": "focused"},
    "documentary": {"label": "Documentary",
                    "note": "Factual and steady, no drama.",
                    "emotion": None, "style": None, "speed": "Normal",
                    "pitch": "Normal", "delivery": "Expressive Low",
                    "freedom": "strict"},
    "dramatic": {"label": "Dramatic",
                 "note": "Big emotions, theatrical.",
                 "emotion": None, "style": None, "speed": "Normal",
                 "pitch": "Normal", "delivery": "Expressive High",
                 "freedom": "expressive"},
}
STYLE_ORDER = ("calm", "lively", "conversational", "bedtime",
               "documentary", "dramatic")
STYLE_CUSTOM = "custom"
KEEP = "keep"                  # leave the current values as they are

PROJECT_KINDS: Dict[str, Dict[str, Any]] = {
    "audiobook": {"label": "Audiobook",
                  "note": "One narrator, long chapters.",
                  "style": "calm", "dynamics": "natural",
                  "loudness": "audiobook", "tone": "natural"},
    "drama": {"label": "Drama",
              "note": "Several characters with their own voices.",
              "style": "lively", "dynamics": "dramatic",
              "loudness": "audiobook", "tone": "natural"},
    "podcast": {"label": "Podcast / talk",
                "note": "A direct, close voice.",
                "style": "conversational", "dynamics": "even",
                "loudness": "podcast", "tone": "clear"},
    "story": {"label": "Short story / kids",
              "note": "Warm and slow.",
              "style": "bedtime", "dynamics": "natural",
              "loudness": "streaming", "tone": "warm"},
}
KIND_ORDER = ("audiobook", "drama", "podcast", "story")
DEFAULT_KIND = "audiobook"

# Scene selection
SCENES_WITHOUT_AUDIO = "without_audio"
SCENES_ALL = "all"
SCENES_CHOSEN = "chosen"

DELIVERY_FIELDS = ("emotion", "style", "speed", "pitch", "delivery")
FREEDOM_FIELDS = ("temperature", "top_p", "top_k")
SAME_AS_NARRATOR = ""          # a Character voice "same as narrator"


@dataclass
class SetupChoices:
    kind: str = DEFAULT_KIND
    narrator_voice_id: Optional[str] = None
    # character id → voice id ("" = same as narrator)
    character_voices: Dict[str, str] = field(default_factory=dict)
    style: str = "calm"
    # Fine-tune: explicit values over the style (None = from the style)
    delivery_override: Dict[str, Any] = field(default_factory=dict)
    freedom_override: Optional[str] = None
    scene_mode: str = SCENES_WITHOUT_AUDIO
    scene_ids: List[str] = field(default_factory=list)   # SCENES_CHOSEN
    loudness: str = "audiobook"
    tone: str = "natural"
    dynamics: str = "natural"
    # The target Scenes had settings of their own when the wizard opened
    configured: bool = False


def kind_defaults(kind: str) -> Dict[str, str]:
    k = PROJECT_KINDS.get(kind) or PROJECT_KINDS[DEFAULT_KIND]
    return {f: k[f] for f in ("style", "dynamics", "loudness", "tone")}


def choices_for_kind(kind: str, base: Optional[SetupChoices] = None
                     ) -> SetupChoices:
    """``base`` with the kind and its defaults (voices are kept)."""
    c = copy.deepcopy(base) if base is not None else SetupChoices()
    c.kind = kind if kind in PROJECT_KINDS else DEFAULT_KIND
    d = kind_defaults(c.kind)
    c.style, c.dynamics, c.loudness, c.tone = (d["style"], d["dynamics"],
                                               d["loudness"], d["tone"])
    c.delivery_override, c.freedom_override = {}, None
    return c


def style_values(choices: SetupChoices) -> Dict[str, Any]:
    """Delivery + freedom fields the chosen style (with fine-tune)
    writes (none for KEEP)."""
    if choices.style == KEEP:
        return {}
    st = READING_STYLES.get(choices.style) or READING_STYLES["calm"]
    vals = {f: st[f] for f in DELIVERY_FIELDS}
    vals.update({k: v for k, v in (choices.delivery_override or {}).items()
                 if k in DELIVERY_FIELDS})
    fr = FREEDOM.get(choices.freedom_override or st["freedom"]) or \
        FREEDOM["balanced"]
    vals.update({f: fr[f] for f in FREEDOM_FIELDS})
    return vals


def style_is_custom(choices: SetupChoices) -> bool:
    if choices.style == KEEP:
        return False
    st = READING_STYLES.get(choices.style)
    if st is None:
        return True
    if choices.freedom_override and choices.freedom_override != st["freedom"]:
        return True
    return any(st.get(k) != v for k, v in
               (choices.delivery_override or {}).items())


def freedom_key(params) -> Optional[str]:
    for k, _l, t, p, kk in FREEDOM_LEVELS:
        if (abs(float(getattr(params, "temperature", -1)) - t) < 1e-6
                and abs(float(getattr(params, "top_p", -1)) - p) < 1e-6
                and int(getattr(params, "top_k", -1)) == kk):
            return k
    return None


# ---------------------------------------------------------------------------
# Prefill
# ---------------------------------------------------------------------------
def scene_values(scene) -> Dict[str, Any]:
    """A Scene's current delivery and freedom values."""
    return {f: _scene_value(scene, f)
            for f in DELIVERY_FIELDS + FREEDOM_FIELDS}


def is_configured(scene) -> bool:
    """Does the Scene have a voice or a delivery / freedom of its own?"""
    if getattr(scene, "voice_profile_id", None):
        return True
    default = GenerationParameters()
    now = scene_values(scene)
    if any(now[f] not in (None, "", "Normal") for f in DELIVERY_FIELDS):
        return True
    return any(not _same(now[f], getattr(default, f))
               for f in FREEDOM_FIELDS)


def common_style(scenes: Sequence[Any]) -> str:
    """The reading style every one of ``scenes`` has now, else KEEP."""
    now = [scene_values(s) for s in scenes]
    for key in STYLE_ORDER:
        want = style_values(SetupChoices(style=key))
        if now and all(_same(v[f], want[f]) for v in now for f in want):
            return key
    return KEEP


def current_loudness(m: Dict[str, Any]) -> str:
    """The loudness preset in use, KEEP when it is off, custom, one of
    the user's own presets or fine-tuned."""
    key = m.get("preset")
    if key not in PRESETS or key in ("custom", "off") or m.get(
            "user_preset"):
        return KEEP
    ref = apply_preset(copy.deepcopy(m), key)
    same = all(_same(ref.get(f), m.get(f)) for f in ("target",
                                                     "ceiling_db"))
    return key if same else KEEP


def current_tone(m: Dict[str, Any]) -> str:
    key = match_tone(m.get("eq"))
    return key if key in TONE_PRESETS else KEEP


def current_dynamics(m: Dict[str, Any]) -> str:
    key = match_dynamics(float(m.get("dramatic_range", 0.5)))
    return key if key in {k for k, *_ in DYNAMICS_PRESETS} else KEEP


def master_todo(m: Dict[str, Any], choices: SetupChoices) -> List[str]:
    """Which of loudness / tone / dynamics the choices change."""
    return [name for name, now, want in (
        ("loudness", current_loudness(m), choices.loudness),
        ("tone", current_tone(m), choices.tone),
        ("dynamics", current_dynamics(m), choices.dynamics))
        if want != KEEP and want != now]


def choices_from_project(project, active_scene=None) -> SetupChoices:
    """Start values. The target Scenes are the ones without audio, or all
    when every Scene has audio. Do they have settings already: exactly
    those (KEEP where they differ). Otherwise: the last wizard choices,
    else the kind defaults with the narrator taken from the active / first
    Scene with a voice. Mix & Master: always the values in use now."""
    setup = getattr(project, "setup", None) or {}
    c = choices_for_kind(setup.get("kind") or DEFAULT_KIND)
    if setup.get("style") in READING_STYLES:
        c.style = setup["style"]
    for attr in ("loudness", "tone", "dynamics"):
        if setup.get(attr):
            setattr(c, attr, setup[attr])
    m = master_settings(project)
    c.loudness = current_loudness(m)
    c.tone = current_tone(m)
    c.dynamics = current_dynamics(m)
    scenes = list(getattr(project, "scenes", None) or [])
    targets = [s for s in scenes if not has_audio(s)]
    if scenes and not targets:
        targets = scenes
        c.scene_mode = SCENES_ALL
    c.configured = any(is_configured(s) for s in targets)
    if c.configured:
        if setup.get("kind") not in PROJECT_KINDS:
            c.kind = ""
        c.style = common_style(targets)
        voices = {getattr(s, "voice_profile_id", None) or None
                  for s in targets}
        c.narrator_voice_id = voices.pop() if len(voices) == 1 else None
        for ch in getattr(project, "characters", None) or []:
            v = getattr(ch, "voice_profile_id", None)
            c.character_voices[ch.id] = (
                KEEP if not v else
                SAME_AS_NARRATOR if v == c.narrator_voice_id else v)
        return c
    narrator = setup.get("narrator_voice_id")
    if not narrator:
        for s in ([active_scene] if active_scene is not None else []) + \
                list(getattr(project, "scenes", None) or []):
            if s is not None and getattr(s, "voice_profile_id", None):
                narrator = s.voice_profile_id
                break
    c.narrator_voice_id = narrator or None
    for ch in getattr(project, "characters", None) or []:
        v = getattr(ch, "voice_profile_id", None)
        c.character_voices[ch.id] = "" if not v or v == narrator else v
    return c


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------
@dataclass
class SceneRow:
    scene_id: str
    name: str
    has_audio: bool
    locked: bool
    lock_reason: str
    changes: List[str]
    chosen: bool

    @property
    def will_change(self) -> bool:
        return self.chosen and bool(self.changes) and not self.locked


@dataclass
class SetupPlan:
    scenes: List[SceneRow]
    characters: List[Any]          # (character, old voice, new voice)
    master_changes: List[str]

    @property
    def changed_scenes(self) -> List[SceneRow]:
        return [r for r in self.scenes if r.will_change]


def _params(scene) -> GenerationParameters:
    p = getattr(scene, "parameters", None)
    return p if isinstance(p, GenerationParameters) else \
        GenerationParameters()


def _scene_value(scene, f: str):
    if f in FREEDOM_FIELDS:
        return getattr(_params(scene), f)
    v = getattr(scene, f, None)
    if f in ("speed", "pitch", "delivery") and not v:
        return "Normal"
    return v


def _same(a, b) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) < 1e-9
        except (TypeError, ValueError):
            return False
    return a == b


def scene_targets(choices: SetupChoices) -> Dict[str, Any]:
    vals = {"voice_profile_id": choices.narrator_voice_id}
    vals.update(style_values(choices))
    return vals


def is_chosen(scene, choices: SetupChoices) -> bool:
    if choices.scene_mode == SCENES_ALL:
        return True
    if choices.scene_mode == SCENES_CHOSEN:
        return getattr(scene, "id", "") in set(choices.scene_ids)
    return not has_audio(scene)


def character_voice(choices: SetupChoices, char_id: str) -> Optional[str]:
    v = choices.character_voices.get(char_id, SAME_AS_NARRATOR)
    if v == KEEP:
        return None
    return v or choices.narrator_voice_id


def _label(f: str, v) -> str:
    names = {"voice_profile_id": "voice", "temperature": "temp"}
    if v is None or v == "":
        v = "none"
    elif isinstance(v, float):
        v = "{0:g}".format(round(v, 3))
    return "{0} {1}".format(names.get(f, f), v)


def plan_setup(project, choices: SetupChoices,
               locked: Optional[Dict[str, str]] = None,
               voice_name=None) -> SetupPlan:
    locked = locked or {}
    targets = scene_targets(choices)
    rows = []
    for s in getattr(project, "scenes", None) or []:
        changes = []
        for f, v in targets.items():
            if f == "voice_profile_id" and not v:
                continue                     # no narrator chosen: keep
            if not _same(_scene_value(s, f), v):
                shown = voice_name(v) if (f == "voice_profile_id"
                                          and voice_name) else v
                changes.append(_label(f, shown))
        sid = getattr(s, "id", "")
        rows.append(SceneRow(sid, getattr(s, "name", "") or sid,
                             has_audio(s), sid in locked,
                             locked.get(sid, ""), changes,
                             is_chosen(s, choices)))
    chars = []
    for ch in getattr(project, "characters", None) or []:
        new = character_voice(choices, ch.id)
        if new and new != getattr(ch, "voice_profile_id", None):
            chars.append((ch, ch.voice_profile_id, new))
    m = master_settings(project)
    mch = []
    todo = master_todo(m, choices)
    if "loudness" in todo:
        mch.append("loudness " + PRESETS.get(choices.loudness, {}).get(
            "label", choices.loudness))
    if "tone" in todo:
        mch.append("tone " + TONE_PRESETS.get(choices.tone, {}).get(
            "label", choices.tone))
    if "dynamics" in todo:
        mch.append("dynamics " + {k: l for k, l, *_ in DYNAMICS_PRESETS}
                   .get(choices.dynamics, choices.dynamics))
    return SetupPlan(rows, chars, mch)


# ---------------------------------------------------------------------------
# Apply / undo
# ---------------------------------------------------------------------------
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def apply_setup(project, choices: SetupChoices,
                locked: Optional[Dict[str, str]] = None,
                now: Optional[str] = None) -> Dict[str, Any]:
    """Write the choices. Returns the undo snapshot."""
    locked = locked or {}
    stamp = now or _now()
    targets = scene_targets(choices)
    snap: Dict[str, Any] = {"scenes": {}, "changed": [], "characters": {},
                            "mix": copy.deepcopy(getattr(project, "mix", {})
                                                 or {}),
                            "setup": copy.deepcopy(getattr(project, "setup",
                                                           {}) or {}),
                            "at": stamp}
    for s in getattr(project, "scenes", None) or []:
        sid = getattr(s, "id", "")
        if sid in locked or not is_chosen(s, choices):
            continue
        todo = {f: v for f, v in targets.items()
                if not (f == "voice_profile_id" and not v)
                and not _same(_scene_value(s, f), v)}
        if not todo:
            continue
        snap["scenes"][sid] = {
            "voice_profile_id": getattr(s, "voice_profile_id", None),
            **{f: getattr(s, f, None) for f in DELIVERY_FIELDS},
            "parameters": copy.deepcopy(getattr(s, "parameters", None)),
            "settings_changed_at": getattr(s, "settings_changed_at", None),
        }
        params = None
        for f, v in todo.items():
            if f in FREEDOM_FIELDS:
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
    for ch in getattr(project, "characters", None) or []:
        new = character_voice(choices, ch.id)
        if new and new != ch.voice_profile_id:
            snap["characters"][ch.id] = ch.voice_profile_id
            ch.voice_profile_id = new
    # Mix & Master
    mix = dict(getattr(project, "mix", None) or {})
    m = master_settings(project)
    todo = master_todo(m, choices)
    snap["master"] = todo
    if "loudness" in todo:
        apply_preset(m, choices.loudness)
    if "tone" in todo:
        m["eq"] = tone_eq(choices.tone)
    if "dynamics" in todo:
        m["dramatic_range"] = dynamics_value(choices.dynamics)
    if todo:
        m["user_preset"] = ""
        mix["master"] = m
        project.mix = mix
    project.setup = {"kind": choices.kind, "style": choices.style
                     if not style_is_custom(choices) else STYLE_CUSTOM,
                     "narrator_voice_id": choices.narrator_voice_id,
                     "loudness": choices.loudness, "tone": choices.tone,
                     "dynamics": choices.dynamics, "completed_at": stamp}
    return snap


def undo_setup(project, snapshot: Dict[str, Any]) -> int:
    """Restore everything ``apply_setup`` changed; returns the number of
    Scenes restored."""
    n = undo_apply(getattr(project, "scenes", None) or [], snapshot)
    by_id = {c.id: c for c in getattr(project, "characters", None) or []}
    for cid, old in (snapshot.get("characters") or {}).items():
        if cid in by_id:
            by_id[cid].voice_profile_id = old
    project.mix = copy.deepcopy(snapshot.get("mix") or {})
    project.setup = copy.deepcopy(snapshot.get("setup") or {})
    return n


def summary(project, choices: SetupChoices, plan: SetupPlan,
            voice_name=None) -> str:
    """One line for the last page and the FRIENDLY summary."""
    vn = (voice_name or (lambda v: v or "none"))
    parts = ["Narrator " + vn(choices.narrator_voice_id)
             if choices.narrator_voice_id else "Each scene keeps its voice"]
    if plan.characters:
        parts.append("{0} character voice{1}".format(
            len(plan.characters), "" if len(plan.characters) == 1 else "s"))
    st = "Current reading style" if choices.style == KEEP else \
        READING_STYLES.get(choices.style, {}).get("label", "Custom")
    if style_is_custom(choices):
        st += " (fine-tuned)"
    parts.append("{0} on {1} of {2} scenes".format(
        st, len(plan.changed_scenes), len(plan.scenes)))
    parts.append(_sound_text(choices.loudness, choices.tone))
    return " · ".join(parts)


def _sound_text(loudness, tone) -> str:
    return "{0}, {1}".format(
        PRESETS.get(loudness, {}).get("label", "own loudness"),
        TONE_PRESETS[tone]["label"] + " tone" if tone in TONE_PRESETS
        else "own tone")


def change_lines(project, choices: SetupChoices, plan: SetupPlan,
                 voice_name=None) -> List[str]:
    """What Apply would do, one line per item; empty = nothing."""
    vn = (voice_name or (lambda v: v or "none"))
    out = []
    rows = plan.changed_scenes
    if rows:
        out.append("{0} scene{1}: {2}".format(
            len(rows), "" if len(rows) == 1 else "s",
            ", ".join(r.name for r in rows[:4])
            + (" and {0} more".format(len(rows) - 4) if len(rows) > 4
               else "")))
        audio = sum(1 for r in rows if r.has_audio)
        if audio:
            out.append("{0} of them ha{1} finished audio: it stays as it is "
                       "until you generate the scene again".format(
                           audio, "s" if audio == 1 else "ve"))
    for ch, _old, new in plan.characters:
        out.append("{0}: voice {1}".format(ch.name or ch.id, vn(new)))
    if plan.master_changes:
        out.append("Mix & Master: " + ", ".join(plan.master_changes))
    return out


def project_summary(project, voice_name=None) -> Optional[str]:
    """FRIENDLY tab text for a project the wizard has set up, else None."""
    setup = getattr(project, "setup", None) or {}
    if not setup.get("completed_at"):
        return None
    vn = voice_name or (lambda v: v or "none")
    kind = PROJECT_KINDS.get(setup.get("kind"), {}).get("label", "Project")
    style = READING_STYLES.get(setup.get("style"), {}).get(
        "label", "each scene's own style" if setup.get("style") == KEEP
        else "Custom style")
    voice = setup.get("narrator_voice_id")
    return "{0} · {1} · {2} · {3}".format(
        kind, "narrator " + vn(voice) if voice else "each scene's own voice",
        style, _sound_text(setup.get("loudness"), setup.get("tone")))
