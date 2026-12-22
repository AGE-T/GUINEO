"""
SpeechStudio Engine - Audio Provenance (P3.28)
===============================================

Pure functions implementing the approved Scene Audio Provenance design
(docs/design/SCENE_AUDIO_PROVENANCE_DESIGN_RECORD.md) as mandated by the
P3.28 directive.

THE PRODUCT RULE (design record §0 — governs everything below):
    The system NEVER attempts to determine whether the user changed text,
    prompt, tokens, or semantics. There is no text diffing, no token
    tracking, no prompt hashing, no automatic invalidation. The system
    only ever records three facts:

      1. Has this generation slot ever been generated successfully?
      2. What audio versions exist for it? (append-only list)
      3. Which output is explicitly selected, where explicit selection
         is required?

    The user alone decides when to regenerate.

    P3.45.8 AMENDMENT (owner-mandated narration-integrity closure —
    recorded here precisely because it touches §0's letter, never its
    spirit): slots and assets now carry a ``content_sha`` content
    identity (SHA-256 over the exact generation prompt + speaker +
    character, see :func:`part_content_sha`). It is used ONLY as a
    fail-closed GATE at the two association points where wrong-text
    audio could previously be attached silently (Scene Combine's slot
    resolution and Re-add Missing's queue repair): a slot whose content
    cannot be PROVEN to match the current text is reported and blocked,
    never automatically matched, never deleted, never regenerated. The
    system still never decides "the user must regenerate" — it only
    refuses to combine audio it cannot prove belongs to the current
    narration, and names the remedy (Generate Long / regenerate the
    affected parts). The append-only asset stream, the version model
    and the explicit-selection model are untouched.

THE ONE AUTHORITATIVE RECORD:
    ``Scene.audio_assets`` — the existing append-only stream. An asset
    exists in it if and only if that generation succeeded. Every question
    below is DERIVED from that single stream with pure functions:

      - generation slot identity + expected slot structure
      - block generated state            (never stored — Rec 5)
      - Scene completeness               (never eagerly mutated — Rec 7)
      - generation run identity          (metadata, no registry — Rec 4)
      - per-slot audio versions          (monotonic max+1 — Rec 6)
      - Scene combined output lineage + staleness (Rec 13–15)
      - Scene output resolution          (Rec 16 + P3.28 §15 correction)

THE ONE WRITER:
    :func:`register_generation_result` is the ONLY function that appends
    a new asset to a Scene. It resolves the Scene by ``result.scene_id``
    (never by "whichever scene is active") — closing defect D-3 — and
    recomputes that Scene's derived coverage state — closing defect D-2.

Scene completeness states (P3.28 §5):
    NOT_GENERATED  no slot has audio (and nothing failed)
    GENERATING     a generation run is currently in flight for the Scene
    PARTIAL        some expected slots are covered, others are not
    COMPLETE       every expected slot has at least one successful asset
    ERROR          zero slots covered AND the last run had failures

    Starting a generation is NEVER completion. A failed regeneration of
    an already covered slot does NOT degrade a COMPLETE Scene, because
    the previous successful version remains valid.

Scene output resolution (P3.28 §15 correction + the accepted follow-up
safety rule):
    1. explicit user selection (a stale selection is honoured but flagged)
    2. latest NON-STALE COMPLETE Scene Combined output (completeness is
       guaranteed by the structural staleness check R2)
    3. a PROVABLY complete full-scene asset — LEGACY scope only: Scenes
       that have no combined outputs at all. A single Part AudioAsset
       is NEVER treated as the complete Scene output (no exceptions,
       not even for a single-slot Scene).
    If all candidates are stale, missing, or only Parts exist the Scene
    REQUIRES USER REVIEW — the application never silently assembles
    stale or partial audio.

This module is pure Python (os/re/datetime only — no Qt, no numpy, no
engine state) and fully unit-testable.
"""

from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from engine.logger import get_logger

logger = get_logger("audio_provenance")


# ---------------------------------------------------------------------------
# Scene completeness state vocabulary (P3.28 §5)
# ---------------------------------------------------------------------------
SCENE_NOT_GENERATED = "not_generated"
SCENE_GENERATING = "generating"
SCENE_PARTIAL = "partial"
SCENE_COMPLETE = "complete"
SCENE_ERROR = "error"

SCENE_STATES = (
    SCENE_NOT_GENERATED, SCENE_GENERATING, SCENE_PARTIAL,
    SCENE_COMPLETE, SCENE_ERROR,
)

# Human-readable labels for UI display (Batch window coverage header,
# sidebar badges, assembly rows).
SCENE_STATE_LABELS = {
    SCENE_NOT_GENERATED: "NOT GENERATED",
    SCENE_GENERATING: "GENERATING",
    SCENE_PARTIAL: "PARTIAL",
    SCENE_COMPLETE: "COMPLETE",
    SCENE_ERROR: "ERROR",
}

# Legacy status values that map onto the new vocabulary on load (Rec 24:
# legacy values recompute — "complete" may honestly downgrade to "partial").
_LEGACY_STATUS_MAP = {
    "draft": SCENE_NOT_GENERATED,
    "ready": SCENE_NOT_GENERATED,
}

# Selected-output kinds (Scene.selected_output)
KIND_SCENE_COMBINED = "scene_combined"
KIND_ASSET = "asset"


# ---------------------------------------------------------------------------
# Slot identity (P3.28 §3 / design record §3.1)
# ---------------------------------------------------------------------------
def block_slot_id(block_id: str, part_of_block: int) -> str:
    """slot_id for a block-derived part: ``{block_id}:{part_of_block}``."""
    return "{0}:{1}".format(block_id, max(1, int(part_of_block)))


def plain_slot_id(part_index: int) -> str:
    """slot_id for a plain / speaker-split part: ``plain:{part_index}``."""
    return "plain:{0}".format(max(1, int(part_index)))


# ---------------------------------------------------------------------------
# Content identity (P3.45.8 — narration-integrity closure)
# ---------------------------------------------------------------------------
#: Version of the content-identity serialization. Baked into the hashed
#: bytes (first line) so a future v2 serialization can never collide with
#: a v1 fingerprint: cross-version comparisons simply fail closed.
CONTENT_IDENTITY_VERSION = 1


def part_content_sha(prompt, speaker=None, character_id=None):
    """Deterministic content identity of ONE generation part (P3.45.8).

    SHA-256 over the canonical, versioned serialization::

        b"1\n" + speaker_utf8 + b"\n" + character_id_utf8 + b"\n" + prompt_utf8

    ``prompt`` is the EXACT text sent to the generator (the fully
    tokenised generation prompt — SplitPart.prompt / GenerationRequest.text
    / GenerationResult.prompt are the same string on the production path).
    No normalisation, no trimming, no case folding: byte-exact UTF-8, so
    meaningfully different generation inputs can never appear equivalent.

    ``speaker`` / ``character_id`` participate because they are
    generation-relevant IDENTITY (a different speaker/character invalidates
    reuse even when the prompt tokens happen to match); ``None`` and the
    empty string canonicalise to the empty string. Generation PARAMETERS
    that alter the audio without altering identity (voice profile, seed,
    temperature) are deliberately NOT hashed — they are the
    versioned-regeneration model's concern, not identity.

    Returns ``None`` for a ``None`` prompt (no identity can be derived).
    """
    if prompt is None:
        return None
    h = hashlib.sha256()
    h.update(("{0}\n".format(CONTENT_IDENTITY_VERSION)).encode("utf-8"))
    h.update((speaker or "").encode("utf-8"))
    h.update(b"\n")
    h.update((character_id or "").encode("utf-8"))
    h.update(b"\n")
    h.update(prompt.encode("utf-8"))
    return h.hexdigest()


def materialize_expected_slots(parts: List[Any]) -> List[Dict[str, Any]]:
    """Build the expected slot list from a splitter run's parts.

    Slots are materialised ONLY by the Generate Long structure event —
    never on a keystroke and never on Re-detect (§0; P3.45.5 docstring
    correction: the sole production writer is the Generate Long call in
    ``MainWindow._start_long_narration`` — Re-detect replaces block ids
    and leaves the recorded slot structure unchanged until the next
    Generate Long).

    Each slot dict: {slot_id, block_id, block_label, part_index,
    part_of_block, speaker, character_id, content_sha}. ``block_id`` is
    None for plain/speaker-split parts (slot_id = ``plain:{part_index}``).
    ``content_sha`` (P3.45.8) is the part's content identity
    (:func:`part_content_sha` over the exact generation prompt + speaker +
    character) — the fail-closed join key for Combine validation and
    Re-add Missing's identity check. Additive field: persisted scenes
    without it keep working and simply classify as legacy (unprovable)
    content at the gated operations.
    """
    slots: List[Dict[str, Any]] = []
    for i, part in enumerate(parts):
        part_index = i + 1
        block_id = getattr(part, "source_block_id", None)
        part_of_block = getattr(part, "part_of_block", 1) or 1
        if block_id:
            slot_id = block_slot_id(block_id, part_of_block)
        else:
            slot_id = plain_slot_id(part_index)
        speaker = getattr(part, "speaker", "") or ""
        character_id = getattr(part, "character_id", None)
        slots.append({
            "slot_id": slot_id,
            "block_id": block_id,
            "block_label": getattr(part, "block_label", "") or "",
            "part_index": part_index,
            "part_of_block": int(part_of_block),
            "speaker": speaker,
            "character_id": character_id,
            "content_sha": part_content_sha(
                getattr(part, "prompt", None), speaker, character_id),
        })
    return slots


def _slot_by_part_index(scene: Any) -> Dict[int, Dict[str, Any]]:
    """Index the Scene's expected slots by global part_index."""
    out: Dict[int, Dict[str, Any]] = {}
    for slot in (getattr(scene, "expected_audio_slots", None) or []):
        if not isinstance(slot, dict):
            continue
        try:
            out[int(slot.get("part_index", 0))] = slot
        except (TypeError, ValueError):
            continue
    return out


def _slot_lookup(scene: Any):
    """(slots by part_index, the slot_ids among those slots) — built once
    and shared by every asset of a pass (2026-12-16: rebuilding it per
    asset per slot made the status of a generated chapter cost
    O(slots² × assets) — ~0.1–0.3 s each, a minute for a long book)."""
    by_index = _slot_by_part_index(scene)
    ids = set()
    for slot in by_index.values():
        try:
            ids.add(slot.get("slot_id"))
        except TypeError:               # unhashable (corrupt) id: skip —
            continue                    # it can never equal a str id
    return by_index, ids


def slot_of_asset(asset: Dict[str, Any],
                  scene: Optional[Any] = None,
                  _lookup: Optional[Tuple[Dict[int, Dict[str, Any]], set]]
                  = None) -> Optional[str]:
    """The slot_id an AudioAsset belongs to, or None (legacy scope).

    Join rule (P3.44.6 — identity-first):

    MODERN asset (carries ``slot_id`` — stamped at generation time by
    the ONE writer, ``register_generation_result``):

    * the recorded ``slot_id`` IS the authoritative structural identity.
      When the Scene has an expected slot structure, the asset belongs
      to the expected slot with EXACTLY that slot_id, wherever it now
      sits in the structure — membership is position-independent, so a
      reorder or growth of the structure never breaks a genuinely valid
      membership (the proven positional false-negative class);
    * if no expected slot carries that id, the part no longer exists in
      the current structure → None. A modern asset NEVER falls back to
      positional matching after an identity mismatch — that fallback is
      exactly the defect class that let OLD audio be matched to a
      differently-bounded NEW part (same block, same position, different
      part_of_block: the audited false-positive) while shifted
      positions hid genuinely valid audio.

    LEGACY asset (no ``slot_id`` — every asset recorded before P3.44.6):

    * with a slot structure present: the documented P3.44.5 positional +
      block-aware join, preserved VERBATIM — the asset's ``part_index``
      selects the CANDIDATE slot, and then part identity must AGREE:

      - a block-derived slot (``slot.block_id`` set) qualifies ONLY an
        asset carrying the SAME ``block_id`` — ``part_index`` alone is
        NOT sufficient;
      - a plain slot qualifies only a plain asset (``block_id`` None);
      - a mismatch on either side, or a candidate position that no
        longer exists (the structure shrank), yields None — the asset is
        from a different structure and must not be re-anchored;

    * LEGACY scope (scene without an expected slot structure, or
      ``scene=None`` — pre-P3.28 scenes, external tools): a block asset
      maps to ``{block_id}:{part_index}`` and a plain asset to
      ``plain:{part_index}`` — degraded but unambiguous; such scenes use
      legacy coverage anyway. A MODERN asset in this scope returns its
      recorded ``slot_id`` verbatim (the identity is self-describing — no
      positional synthesis of an identity the asset already carries).
      This is the documented compatibility path for block-less
      historical records: it is preserved.
    """
    if not isinstance(asset, dict):
        return None
    part_index = asset.get("part_index")
    block_id = asset.get("block_id")
    asset_slot_id = asset.get("slot_id")
    if scene is not None:
        slots_by_index, slot_ids = (_lookup if _lookup is not None
                                    else _slot_lookup(scene))
        if slots_by_index:
            if asset_slot_id:
                # MODERN (P3.44.6) identity-first join: the recorded
                # slot_id is the authoritative membership. It must match
                # an expected slot's slot_id EXACTLY, wherever that slot
                # now sits (position-independent). No such slot → the
                # part no longer exists in the current structure. NEVER
                # downgrade a modern identity mismatch to positional
                # matching.
                try:
                    hit = asset_slot_id in slot_ids
                except TypeError:       # unhashable recorded id
                    hit = any(slot.get("slot_id") == asset_slot_id
                              for slot in slots_by_index.values())
                return asset_slot_id if hit else None
            if part_index is None and not block_id:
                return None  # full-scene asset (single Generate) — not a slot
            # LEGACY positional + block-aware join (P3.44.5 §8) — verbatim.
            try:
                slot = slots_by_index.get(int(part_index))
            except (TypeError, ValueError):
                slot = None
            if slot is None:
                # The position does not exist in the current structure —
                # the asset is from a structurally different plan.
                return None
            slot_block = slot.get("block_id")
            if slot_block is not None:
                # Block-derived slot: the SAME block identity is
                # mandatory (P3.44.5 §8).
                if block_id is not None and block_id == slot_block:
                    return slot.get("slot_id")
                return None
            # Plain slot: positional identity, plain asset only.
            if block_id is None:
                return slot.get("slot_id")
            return None
    if asset_slot_id:
        # Modern identity is self-describing — return it verbatim
        # instead of synthesising one from positional coordinates.
        return asset_slot_id
    if part_index is None and not block_id:
        return None  # full-scene asset (single Generate) — not a slot
    if block_id:
        try:
            return block_slot_id(block_id, int(part_index or 1))
        except (TypeError, ValueError):
            return None
    try:
        return plain_slot_id(int(part_index))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Slot → assets / coverage
# ---------------------------------------------------------------------------
def _valid_assets(scene: Any) -> List[Dict[str, Any]]:
    assets = getattr(scene, "audio_assets", None) or []
    return [a for a in assets if isinstance(a, dict)]


def _version_key(asset: Dict[str, Any]) -> int:
    version = asset.get("part_version")
    try:
        return int(version) if version is not None else 0
    except (TypeError, ValueError):
        return 0


def assets_for_slot(scene: Any, slot_id: str) -> List[Dict[str, Any]]:
    """All successful assets of a slot, ordered by (part_version, list pos)."""
    lookup = _slot_lookup(scene) if scene is not None else None
    matched = []
    for pos, asset in enumerate(_valid_assets(scene)):
        if slot_of_asset(asset, scene, lookup) == slot_id:
            matched.append((_version_key(asset), pos, asset))
    matched.sort(key=lambda t: (t[0], t[1]))
    return [a for _v, _p, a in matched]


class _SlotAssets:
    """Every asset of a Scene grouped by its slot in ONE pass — the same
    answers as ``assets_for_slot`` / ``is_slot_covered`` for each slot,
    for the functions that ask about every slot of a Scene."""

    def __init__(self, scene: Any):
        self._scene = scene
        lookup = _slot_lookup(scene) if scene is not None else None
        groups: Dict[Any, list] = {}
        for pos, asset in enumerate(_valid_assets(scene)):
            sid = slot_of_asset(asset, scene, lookup)
            try:
                groups.setdefault(sid, []).append(
                    (_version_key(asset), pos, asset))
            except TypeError:           # unhashable id: never a str slot
                continue
        self._groups = {k: [a for _v, _p, a in
                            sorted(v, key=lambda t: (t[0], t[1]))]
                        for k, v in groups.items()}

    def assets(self, slot_id: Any) -> List[Dict[str, Any]]:
        try:
            return list(self._groups.get(slot_id, ()))
        except TypeError:               # unhashable slot id: exact path
            return assets_for_slot(self._scene, slot_id)

    def covered(self, slot_id: Any) -> bool:
        return bool(self.assets(slot_id))


def is_slot_covered(scene: Any, slot_id: str) -> bool:
    """Has this slot ever been generated successfully? (§0 question 1)"""
    return bool(assets_for_slot(scene, slot_id))


def latest_asset_for_slot(scene: Any, slot_id: str) -> Optional[Dict[str, Any]]:
    """The highest-version asset of a slot (deterministic default)."""
    assets = assets_for_slot(scene, slot_id)
    return assets[-1] if assets else None


def resolved_asset_for_slot(scene: Any, slot_id: str) -> Optional[Dict[str, Any]]:
    """The asset a slot's audio resolves to: explicit selection, else latest.

    Selection map: ``Scene.selected_block_audio`` ({slot_id → asset_id}).
    A selection pointing at a missing asset falls back to latest (nothing
    is ever destroyed by a dangling selection).
    """
    selection = getattr(scene, "selected_block_audio", None) or {}
    wanted = selection.get(slot_id) if isinstance(selection, dict) else None
    if wanted:
        for asset in assets_for_slot(scene, slot_id):
            if asset.get("id") == wanted:
                return asset
    return latest_asset_for_slot(scene, slot_id)


def slot_versions(scene: Any, slot_id: str) -> List[Dict[str, Any]]:
    """Ordered version summary of a slot: [{part_version, id, duration,
    output_path, generated_at, generation_run}]."""
    out = []
    for asset in assets_for_slot(scene, slot_id):
        out.append({
            "part_version": asset.get("part_version"),
            "id": asset.get("id", ""),
            "duration": asset.get("duration", 0.0),
            "output_path": asset.get("output_path", ""),
            "generated_at": asset.get("generated_at", ""),
            "generation_run": asset.get("generation_run"),
            "speaker": asset.get("speaker"),
        })
    return out


# ---------------------------------------------------------------------------
# Block generated state — DERIVED, never stored (P3.28 §4 / Rec 5)
# ---------------------------------------------------------------------------
def block_slot_states(scene: Any) -> List[Dict[str, Any]]:
    """Per-block derived state for the Batch window.

    Returns one entry per block (in expected-slot order), each:
    {block_id, block_label, slots: [slot_id...], covered, total,
     generated, version_count}. A block is ``generated`` iff EVERY
    currently-expected slot of that block has ≥ 1 successful AudioAsset.
    Plain parts are grouped under block_id=None (label "Plain narration").
    """
    blocks: "Dict[Any, Dict[str, Any]]" = {}
    order: List[Any] = []
    grouped = _SlotAssets(scene)
    for slot in (getattr(scene, "expected_audio_slots", None) or []):
        if not isinstance(slot, dict):
            continue
        key = slot.get("block_id")
        if key not in blocks:
            blocks[key] = {
                "block_id": key,
                "block_label": (slot.get("block_label")
                                or ("Plain narration" if not key else "Block")),
                "slots": [],
                "covered": 0,
                "total": 0,
                "version_count": 0,
            }
            order.append(key)
        entry = blocks[key]
        slot_id = slot.get("slot_id", "")
        entry["slots"].append(slot_id)
        entry["total"] += 1
        versions = grouped.assets(slot_id)
        if versions:
            entry["covered"] += 1
        entry["version_count"] += len(versions)
    out = []
    for key in order:
        entry = blocks[key]
        entry["generated"] = (entry["covered"] == entry["total"]
                              and entry["total"] > 0)
        out.append(entry)
    return out


# ---------------------------------------------------------------------------
# Per-slot identity derivation — display projection (P3.45.3)
# ---------------------------------------------------------------------------
# The splitter's automatic block label form ("Block {N}"). A block_label
# matching this pattern is POSITIONAL metadata captured at split time, not
# a user-authored name — display layers derive their own positional "B{N}"
# from the structure and must not repeat the auto label beside it.
_AUTO_BLOCK_LABEL_RE = re.compile(r"Block \d+\Z")


def slot_identity_summary(scene: Any, slot_id: str) -> Optional[Dict[str, Any]]:
    """P3.45.3: display-oriented identity derivation for ONE expected slot.

    A pure projection of the Scene's expected-slot structure (the same
    authoritative structure the batch queue was built from and Scene
    Combine resolves against) — no new stored identity, no second source
    of truth. The Batch UI renders this; it never re-derives identity
    from queue position.

    Returns ``None`` when ``slot_id`` does not match any expected slot —
    the caller's job is UNLINKED from the current structure (e.g. a queue
    row from an older structure after a re-materialisation). Never a
    fabricated mapping: the caller must present the unlink honestly.

    Otherwise a dict:

    {slot_id, block_id, block_number, block_label, user_label,
     part_of_block, parts_in_block, part_index, speaker, character_id}

    * ``block_number``: 1-based position of the block within the
      structure's distinct-block order. While the structure is current
      this matches the editor gutter's positional "B{N}" (the splitter
      emits parts in block order, so the Nth distinct block_id is the
      Nth block of the document). ``None`` for plain/speaker slots.
    * ``user_label``: the block's recorded label when it is a USER
      label (anything other than the splitter's auto ``Block {N}``
      form), else ``""`` — so display code can show ``B4 · Intro``
      without ever printing ``B4 · Block 4``.
    * ``parts_in_block``: how many expected slots share this block_id
      (the deterministic "Part 2 of 3" denominator). ``0`` for
      plain/speaker slots (turn totals are NOT derivable from the
      structure — consecutive-speaker grouping would be positional
      inference, which this function never performs).
    """
    if not isinstance(slot_id, str) or not slot_id:
        return None
    block_number: Dict[Any, int] = {}
    block_parts: Dict[Any, int] = {}
    target: Optional[Dict[str, Any]] = None
    for slot in (getattr(scene, "expected_audio_slots", None) or []):
        if not isinstance(slot, dict):
            continue
        key = slot.get("block_id")
        if key is not None and key not in block_number:
            block_number[key] = len(block_number) + 1
        if key is not None:
            block_parts[key] = block_parts.get(key, 0) + 1
        if slot.get("slot_id") == slot_id:
            target = slot
    if target is None:
        return None
    block_id = target.get("block_id")
    block_label = str(target.get("block_label") or "")
    user_label = ""
    if block_label and not _AUTO_BLOCK_LABEL_RE.match(block_label):
        user_label = block_label
    return {
        "slot_id": slot_id,
        "block_id": block_id,
        "block_number": block_number.get(block_id) if block_id is not None else None,
        "block_label": block_label,
        "user_label": user_label,
        "part_of_block": int(target.get("part_of_block") or 1),
        "parts_in_block": block_parts.get(block_id, 0)
        if block_id is not None else 0,
        "part_index": target.get("part_index"),
        "speaker": str(target.get("speaker") or ""),
        "character_id": target.get("character_id"),
    }


# ---------------------------------------------------------------------------
# Scene completeness — pure function (P3.28 §5 / Rec 7)
# ---------------------------------------------------------------------------
def coverage_counts(scene: Any) -> Tuple[int, int]:
    """(covered_slots, total_expected_slots).

    Legacy scenes (no expected_audio_slots ever materialised): covered
    ⟺ ≥ 1 asset exists — preserving today's practical semantics until
    the first new-model batch preview materialises slots (Rec 24).
    """
    slots = [s for s in (getattr(scene, "expected_audio_slots", None) or [])
             if isinstance(s, dict)]
    if not slots:
        return (1 if _valid_assets(scene) else 0), 1
    grouped = _SlotAssets(scene)
    covered = sum(1 for s in slots if grouped.covered(s["slot_id"]))
    return covered, len(slots)


def scene_coverage_state(scene: Any, generating: bool = False,
                         last_run_failed: bool = False) -> str:
    """Derive the Scene completeness state (never eagerly mutated).

    Args:
        scene: the Scene model object.
        generating: True while a generation run is in flight for this
            Scene (set at batch start, cleared at batch end).
        last_run_failed: True when the most recent completed run for this
            Scene had ≥ 1 failure (used only for the ERROR state).
    """
    if generating:
        return SCENE_GENERATING
    covered, total = coverage_counts(scene)
    if total > 0 and covered == total:
        return SCENE_COMPLETE
    if covered > 0:
        return SCENE_PARTIAL
    # Zero coverage.
    if last_run_failed:
        return SCENE_ERROR
    return SCENE_NOT_GENERATED


def missing_expected_parts(scene: Any,
                           job_slot_ids: Any) -> List[Dict[str, Any]]:
    """P3.45.6 addendum: expected slots with NEITHER audio NOR a queue row.

    A slot is *missing from the queue* when no live BatchJob carries its
    ``slot_id`` AND no registered asset covers it — exactly the slots the
    user can no longer regenerate from the Batch queue (e.g. after
    ``Remove``, which deletes the generation job only and never touches
    the Scene's recorded structure) while Scene Combine still requires
    their audio (fail-closed against ``expected_audio_slots``).

    ``job_slot_ids``: any iterable of the slot ids currently represented
    by queue jobs (callers pass ``{j.slot_id for j in jobs}``). Slots
    with an audio asset are NEVER missing (Combine resolves them even
    without a row); slots WITH a row are never missing (the regeneration
    path exists). Pure derivation — never mutates the Scene or the queue.
    Returns the missing slot dicts in recorded structure order.
    """
    slots = [s for s in (getattr(scene, "expected_audio_slots", None) or [])
             if isinstance(s, dict)]
    if not slots:
        return []
    have_rows = {sid for sid in job_slot_ids
                 if isinstance(sid, str) and sid}
    missing: List[Dict[str, Any]] = []
    grouped = _SlotAssets(scene)
    for slot in slots:
        slot_id = slot.get("slot_id", "")
        if not slot_id or slot_id in have_rows:
            continue
        if grouped.covered(slot_id):
            continue
        missing.append(slot)
    return missing


def recompute_scene_status(scene: Any, generating: bool = False,
                           last_run_failed: bool = False) -> str:
    """Recompute + store the Scene's derived status. Returns the new value.

    The persisted ``Scene.status`` field keeps the same key with the new
    derived value set (Rec 7), so existing sidebar badges keep working.
    """
    state = scene_coverage_state(scene, generating=generating,
                                 last_run_failed=last_run_failed)
    try:
        scene.status = state
    except Exception:  # pragma: no cover - defensive (plain dict scenes)
        pass
    return state


def normalize_legacy_status(status: str) -> str:
    """Map legacy status strings onto the P3.28 vocabulary (tolerant)."""
    if status in SCENE_STATES:
        return status
    return _LEGACY_STATUS_MAP.get(status or "", SCENE_NOT_GENERATED)


def recompute_all_scene_status(project: Any) -> None:
    """Recompute every Scene's derived status (scene load / project save)."""
    scenes = getattr(project, "scenes", None) or []
    for scene in scenes:
        # A persisted "error" with zero coverage stays ERROR (last run
        # had failures); any other legacy value recomputes honestly.
        failed_hint = (normalize_legacy_status(getattr(scene, "status", ""))
                       == SCENE_ERROR)
        recompute_scene_status(scene, last_run_failed=failed_hint)


# ---------------------------------------------------------------------------
# Generation run identity (P3.28 §6 / Rec 4) — metadata, no registry
# ---------------------------------------------------------------------------
_RUN_RE = re.compile(r"-r(\d+)$")


def allocate_generation_run(scene: Any) -> str:
    """Allocate the next scene-scoped run id: ``{scene8}-r{NNN}``.

    Monotonic max+1 over run ids recorded on the Scene's assets and
    combined outputs. Runs are reconstructible by grouping on
    ``generation_run`` — no run registry exists.
    """
    scene_id = getattr(scene, "id", "") or "scene"
    max_seq = 0
    for asset in _valid_assets(scene):
        run = asset.get("generation_run") or ""
        m = _RUN_RE.search(str(run))
        if m:
            max_seq = max(max_seq, int(m.group(1)))
    for entry in (getattr(scene, "combined_outputs", None) or []):
        if not isinstance(entry, dict):
            continue
        run = entry.get("generation_run") or ""
        m = _RUN_RE.search(str(run))
        if m:
            max_seq = max(max_seq, int(m.group(1)))
    return "{0}-r{1:03d}".format(str(scene_id)[:8], max_seq + 1)


# ---------------------------------------------------------------------------
# Per-slot version allocation (P3.28 §7 / Rec 6) — monotonic max+1,
# disk-guarded; never overwrites, never reuses a live filename
# ---------------------------------------------------------------------------
def next_slot_version(scene: Any, slot_id: str, outputs_dir: str,
                      project: str, scene_name: str, part_index: int,
                      speaker: Optional[str] = None,
                      scene_id: Optional[str] = None
                      ) -> Tuple[str, int]:
    """Allocate (filename, version) for the next generation of a slot.

    Start version = 1 + max(part_version among the slot's assets)
    (asset-aware: deleted files never cause version reuse), then the
    output_guard disk-guard bumps upward while the filename exists.
    """
    from engine.output_guard import next_free_part_filename
    start = 1
    for asset in assets_for_slot(scene, slot_id):
        try:
            v = int(asset.get("part_version") or 0)
        except (TypeError, ValueError):
            v = 0
        start = max(start, v + 1)
    return next_free_part_filename(
        outputs_dir, project=project, scene=scene_name,
        part_index=part_index, speaker=speaker, scene_id=scene_id,
        start_version=start)


# ---------------------------------------------------------------------------
# Scene combined outputs (P3.28 §13 / Rec 13–14)
# ---------------------------------------------------------------------------
def build_scene_combined_filename(project: str, scene_name: str,
                                  version: int,
                                  scene_id: Optional[str] = None) -> str:
    """``{Proj}_{Scene}_Combined_v{NN}_{scene8}.wav`` (Rec 2 convention)."""
    from engine.output_guard import normalize_name_component
    base = "{0}_{1}_Combined_v{2:02d}".format(
        normalize_name_component(project or "Project"),
        normalize_name_component(scene_name or "Scene"),
        max(1, int(version)))
    if scene_id:
        base += "_{0}".format(str(scene_id)[:8])
    return base + ".wav"


def next_scene_combined_version(scene: Any, outputs_dir: str,
                                project: str, scene_name: str,
                                scene_id: Optional[str] = None
                                ) -> Tuple[str, int]:
    """Allocate the next Scene Combined version (max+1, disk-guarded)."""
    version = 1
    for entry in (getattr(scene, "combined_outputs", None) or []):
        if not isinstance(entry, dict):
            continue
        try:
            v = int(entry.get("version") or 0)
        except (TypeError, ValueError):
            v = 0
        version = max(version, v + 1)
    while True:
        filename = build_scene_combined_filename(
            project, scene_name, version, scene_id=scene_id)
        if not os.path.exists(os.path.join(outputs_dir, filename)):
            return filename, version
        version += 1


def is_scene_combined_stale(scene: Any, entry: Dict[str, Any],
                            app_root: str = "") -> Tuple[bool, List[str]]:
    """Staleness of a Scene combined output = "no longer represents the
    CURRENT Scene composition" (accepted follow-up R1 + R2).

    stale ⟺
      R2  the recorded slot set ≠ the Scene's current expected slot set
          (the structure changed since the snapshot), OR
      R1  any recorded source's asset id ≠ that slot's currently RESOLVED
          asset id (``resolved_asset_for_slot`` — explicit per-slot
          selection, else latest). A deliberately curated OLDER version
          IS the composition and is therefore NOT stale; a newer version
          merely existing while an older one is selected is NOT staleness, OR
      a referenced source file is missing from disk.

    Stale never means "bad" or "unusable": the snapshot remains
    explicitly selectable (Use Anyway). No timestamps involved (immune
    to defect D-4). Returns (stale, reasons).
    """
    reasons: List[str] = []
    if not isinstance(entry, dict):
        return True, ["malformed combined output entry"]
    expected = [s for s in (getattr(scene, "expected_audio_slots", None) or [])
                if isinstance(s, dict)]
    expected_ids = {s.get("slot_id", "") for s in expected}
    recorded = [s for s in (entry.get("sources") or [])
                if isinstance(s, dict)]
    recorded_ids = {s.get("slot_id", "") for s in recorded}

    # R2 — structural check: the snapshot's slot set must match the
    # Scene's current expected slot set EXACTLY (added or removed slots
    # both count: a snapshot missing a new block's audio must never
    # silently pass as the complete Scene).
    if recorded_ids != expected_ids:
        reasons.append(
            "Scene structure has changed since this Combined output "
            "({0} parts expected, {1} in snapshot)".format(
                len(expected_ids), len(recorded_ids)))

    # R1 — resolved-identity check for every slot that is STILL expected
    # (removed slots are covered by the structural reason above).
    recorded_by_slot: Dict[str, Dict[str, Any]] = {
        s.get("slot_id", ""): s for s in recorded}
    for slot_id in sorted(expected_ids):
        source = recorded_by_slot.get(slot_id)
        if source is None:
            continue  # newly added slot — covered by R2
        label = (source.get("block_label")
                 or source.get("speaker") or slot_id)
        resolved = resolved_asset_for_slot(scene, slot_id)
        if resolved is None:
            # Expected slot with no successful asset at all (hand-edited
            # model or files removed from a copy) — the snapshot cannot
            # represent the current composition.
            reasons.append(
                "'{0}' has no generated audio".format(label))
            continue
        resolved_id = str(resolved.get("id") or "")
        recorded_asset_id = source.get("asset_id")
        current_v = _as_int(resolved.get("part_version"))
        recorded_v = _as_int(source.get("part_version"))
        if recorded_asset_id:
            # Strict identity (real lineage always records asset_id).
            matches = (resolved_id == str(recorded_asset_id))
        else:
            # Tolerant fallback for hand-written / legacy lineage entries
            # that recorded no asset identity: version equality.
            matches = (current_v == recorded_v)
        if matches:
            # Identity matches: only a missing file can still stale it.
            if app_root and resolved.get("output_path"):
                if not _file_exists(app_root, resolved.get("output_path")):
                    reasons.append(
                        "source file missing: {0}".format(os.path.basename(
                            str(resolved.get("output_path")))))
            continue
        # Identity differs — describe the difference by version.
        if current_v > recorded_v:
            # P3.30(f): reason wording per the user's approved copy
            # ("B1 has a newer version: v02") — colon, no parentheses.
            reasons.append(
                "{0} has a newer version: v{1:02d}".format(
                    label, current_v))
        elif current_v < recorded_v:
            # The user deliberately selected an OLDER version than the
            # snapshot contains — the composition moved below it.
            reasons.append(
                "{0}'s selected version (v{1:02d}) differs from this "
                "Combined output (v{2:02d})".format(
                    label, current_v, recorded_v))
        else:
            reasons.append(
                "{0}'s selected audio differs from this Combined "
                "output".format(label))
    return bool(reasons), reasons


def _file_exists(app_root: str, rel_path: Any) -> bool:
    if not rel_path or not isinstance(rel_path, str):
        return False
    full = rel_path if os.path.isabs(rel_path) else os.path.join(
        app_root, rel_path)
    return os.path.isfile(full)


def build_scene_combined_entry(
    scene: Any, version: int, output_path: str, duration: float,
    sources: List[Dict[str, Any]], silence_ms: int,
    generation_run: Optional[str], project_name: str = "",
) -> Dict[str, Any]:
    """Build a Scene.combined_outputs entry with per-slot lineage (§13).

    ``sources`` items carry the resolved per-slot lineage:
    {slot_id, block_id, block_label, part_index, asset_id, part_version,
     speaker, character_id, output_path, duration}.
    """
    import uuid
    return {
        "id": str(uuid.uuid4())[:12],
        "version": int(version),
        "output_path": output_path,
        "duration": float(duration or 0.0),
        "slot_count": len(sources),
        "silence_ms": int(silence_ms),
        "sources": [dict(s) for s in sources],
        "created_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "generation_run": generation_run,
        "project_name": project_name,
    }


def resolved_slot_sources(scene: Any, app_root: str,
                          current_block_ids: Any = None,
                          current_parts: Any = None) -> Tuple[
        List[Dict[str, Any]], List[str]]:
    """Resolve the per-slot audio sources for a Scene Combine operation.

    Uses ``resolved_asset_for_slot`` (explicit per-slot selection, else
    latest version) for EVERY expected slot in slot order. Combined
    outputs are structurally NEVER sources (double-inclusion protection,
    P3.28 §14): the combine input set is exactly the expected slot set.

    Returns (sources, blockers). ``blockers`` names uncovered slots,
    missing files and — P3.45.8 — slots whose audio cannot be PROVEN to
    belong to the current narration; the caller must NOT silently skip
    them (§52).

    P3.45.6 addendum — truthful classification of UNCOVERED slots
    (read-only; the structure is never mutated here): when
    ``current_block_ids`` is provided (the ids of the blocks that exist
    in the CURRENT text/structure), an uncovered slot whose ``block_id``
    is no longer among them is reported as a STALE STRUCTURE REFERENCE
    with the Generate Long remedy, instead of the legacy "no generated
    audio yet" message that would demand audio for content the user has
    already deleted. An EMPTY set is positive evidence of an empty
    current structure (all blocks deleted) — every block-derived slot is
    then stale.

    P3.45.8 — COVERED-slot content integrity (the narration-integrity
    closure): an existing audio file is no longer treated as proof that
    the audio belongs to the current narration. Two evidence tiers:

    * ``current_parts`` (the CURRENT decomposition's per-part identities,
      ``[{slot_id, block_id, part_of_block, content_sha}]`` — derived by
      the caller from ONE splitter pass over the current text, the same
      authoritative engine Generate Long uses): FULL identity
      validation. A covered slot is a valid source only when its recorded
      ``content_sha`` matches the current part at the same slot position
      AND the resolved asset's ``content_sha`` matches too (the audio was
      generated for exactly that content). A slot whose slot_id no longer
      exists in the current decomposition may still be reconciled when
      its content fingerprint UNAMBIGUOUSLY matches exactly one current
      part (a provable block-ID replacement, e.g. after Re-detect over
      unchanged text). Slots whose recorded content differs from the
      current text, whose audio predates the recorded content, whose
      provenance is missing (legacy projects), or whose text now appears
      more than once are BLOCKED with the precise reason and remedy.
      ``current_parts=[]`` (an empty list) is POSITIVE evidence of an
      empty current decomposition.

    * ``current_parts=None`` but ``current_block_ids`` provided: the
      structure-evidence tier — a covered slot whose Block provably no
      longer exists is blocked (orphaned audio); a covered slot whose
      Block still exists is accepted WITHOUT content proof (the caller
      could not provide a trustworthy decomposition — e.g. the by-id
      combine path for a non-active Scene, where the per-scene generation
      settings needed to re-run the splitter are not persisted). The
      precise constraint is documented in the P3.45.8 design record.

    * Both ``None`` (the default): the exact legacy behaviour for every
      pre-existing caller — no classification at all.

    Read-only in every tier: the recorded structure, the asset stream and
    the queue are never mutated here; blocked audio is never deleted.
    """
    ids: Optional[set] = None
    if current_block_ids is not None:
        ids = {i for i in current_block_ids
               if isinstance(i, str) and i}
    parts: Optional[List[Dict[str, Any]]] = None
    if current_parts is not None:
        parts = [e for e in current_parts
                 if isinstance(e, dict) and e.get("slot_id")]
        if ids is None:
            # The decomposition IS the structure evidence when no
            # explicit id set was given (an empty list yields the
            # positive-empty set, never "no evidence").
            ids = {e.get("block_id") for e in parts if e.get("block_id")}
    parts_by_slot: Dict[str, Dict[str, Any]] = {}
    if parts is not None:
        for e in parts:
            parts_by_slot.setdefault(e["slot_id"], e)

    def _source(slot: Dict[str, Any], asset: Dict[str, Any],
                rel: str) -> Dict[str, Any]:
        return {
            "slot_id": slot.get("slot_id", ""),
            "block_id": slot.get("block_id"),
            "block_label": slot.get("block_label", ""),
            "part_index": slot.get("part_index"),
            "asset_id": asset.get("id", ""),
            "part_version": asset.get("part_version"),
            "speaker": asset.get("speaker") or slot.get("speaker") or None,
            "character_id": asset.get("character_id")
                            or slot.get("character_id") or None,
            "output_path": rel,
            "duration": asset.get("duration", 0.0),
        }

    slots = [s for s in (getattr(scene, "expected_audio_slots", None) or [])
             if isinstance(s, dict)]
    sources: List[Dict[str, Any]] = []
    blockers: List[str] = []
    for slot in slots:
        slot_id = slot.get("slot_id", "")
        label = (slot.get("block_label")
                 or (slot.get("speaker") if slot.get("speaker") else "")
                 or "Part {0}".format(slot.get("part_index", "?")))
        asset = resolved_asset_for_slot(scene, slot_id)
        if asset is None:
            block_id = slot.get("block_id")
            if (ids is not None and block_id
                    and block_id not in ids):
                blockers.append(
                    "'{0}' is still expected by the recorded structure, "
                    "but its Block no longer exists in the current text "
                    "— run Generate Long to re-materialise the "
                    "structure".format(label))
            else:
                blockers.append(
                    "'{0}' has no generated audio yet".format(label))
            continue
        rel = asset.get("output_path", "")
        if not rel or not _file_exists(app_root, rel):
            blockers.append(
                "'{0}': audio file missing ({1})".format(label, rel or "?"))
            continue
        # ------------------------------------------------------------
        # P3.45.8: covered-slot integrity. An existing file is NOT
        # proof — validate the slot against the current structure and
        # (when the caller provided the current decomposition) the
        # content identity chain slot -> current part -> asset.
        # ------------------------------------------------------------
        if parts is None:
            # Structure-evidence tier: the only provable failure here is
            # a Block that no longer exists in the current text.
            block_id = slot.get("block_id")
            if ids is not None and block_id and block_id not in ids:
                blockers.append(
                    "'{0}' still has audio, but its Block no longer "
                    "exists in the current text — the audio cannot be "
                    "used. Run Generate Long to re-materialise the "
                    "structure".format(label))
                continue
            sources.append(_source(slot, asset, rel))
            continue
        slot_sha = slot.get("content_sha")
        asset_sha = asset.get("content_sha")
        entry = parts_by_slot.get(slot_id)
        if entry is not None:
            cur_sha = entry.get("content_sha")
            if (slot_sha and cur_sha and slot_sha == cur_sha
                    and asset_sha == cur_sha):
                # Proven: unchanged position, unchanged expected content,
                # audio generated for exactly that content.
                sources.append(_source(slot, asset, rel))
            elif not slot_sha:
                blockers.append(
                    "'{0}' was recorded before content-identity "
                    "provenance existed — its audio cannot be proven to "
                    "match the current text. Run Generate Long (review "
                    "mode re-materialises the structure) and regenerate "
                    "this part".format(label))
            elif slot_sha != cur_sha:
                blockers.append(
                    "'{0}' — the current text at this part's position no "
                    "longer matches the recorded generation content. "
                    "Regenerate this part (or run Generate Long)".format(
                        label))
            elif asset_sha is None:
                blockers.append(
                    "'{0}' — the existing audio predates content-identity "
                    "provenance and cannot be proven to match the current "
                    "text. Regenerate this part".format(label))
            else:
                blockers.append(
                    "'{0}' — the existing audio was generated for a "
                    "different text than the Scene's current text. "
                    "Regenerate this part — or, if the part was edited "
                    "in the batch queue (Edit…), open Edit… on it and "
                    "press OK to write the edited text back to the "
                    "Scene".format(label))
            continue
        # The slot's position no longer exists in the current
        # decomposition (deleted block, re-detect replacing ids, changed
        # decomposition). Reconcile ONLY on an unambiguous content match.
        if not slot_sha:
            blockers.append(
                "'{0}' was recorded before content-identity provenance "
                "existed — its audio cannot be proven to match the "
                "current text. Run Generate Long (review mode "
                "re-materialises the structure) and regenerate this "
                "part".format(label))
            continue
        if asset_sha is None or asset_sha != slot_sha:
            if asset_sha is None:
                blockers.append(
                    "'{0}' — the existing audio predates content-identity "
                    "provenance and cannot be proven to match the current "
                    "text. Run Generate Long".format(label))
            else:
                blockers.append(
                    "'{0}' — the existing audio was generated for a previous "
                    "version of this text and its Block no longer exists. "
                    "Run Generate Long".format(label))
            continue
        matches = [e for e in parts
                   if e.get("content_sha") == slot_sha]
        if len(matches) == 1:
            # Uniquely provable block-ID replacement (e.g. Re-detect over
            # unchanged text): the audio IS this content.
            sources.append(_source(slot, asset, rel))
        elif not matches:
            blockers.append(
                "'{0}' — the recorded content no longer exists in the "
                "current text. Run Generate Long to re-materialise the "
                "structure".format(label))
        else:
            blockers.append(
                "'{0}' — the same text now appears more than once in the "
                "current structure, so the existing audio cannot be "
                "matched unambiguously. Run Generate Long".format(label))
    return sources, blockers


# ---------------------------------------------------------------------------
# Complete-scene asset proof + Scene output resolution
# (P3.28 §15 correction + accepted follow-up safety rule)
# ---------------------------------------------------------------------------
# Legacy part-file naming conventions (pre-P3.28 Generate Long parts:
# "{Proj}_{Scene}_Part_NN..." / P3.28+ "..._Long_vNN_Part_NNN...").
# Used ONLY as the NEGATIVE proof below — identity always lives in the
# model ids, never parsed from filenames (design record §20).
_LEGACY_PART_NAME_RE = re.compile(r"_part_\d+|_long_v\d+", re.IGNORECASE)


def is_complete_scene_asset(asset: Any) -> bool:
    """True only when the asset is PROVABLY a full-Scene output, never a Part.

    Proof: the asset carries NO slot provenance (no block_id, no
    part_index, no part_version, no slot_id — i.e. it was produced by a
    full-scene Single Generate or a pre-P3.28 generation) AND its
    filename does not carry a legacy part marker ("_Part_NN" /
    "_Long_vNN").

    A Part AudioAsset NEVER passes this proof — no exceptions, not even
    for a Scene with a single slot. Automatic resolution must never
    present one Part as the whole Scene's audio (accepted follow-up
    safety rule). P3.44.6: ``slot_id`` (the authoritative modern slot
    identity) is part of the same negative proof — an asset that carries
    a slot identity is definitionally a Part.
    """
    if not isinstance(asset, dict):
        return False
    if (asset.get("block_id")
            or asset.get("part_index") is not None
            or asset.get("part_version") is not None
            or asset.get("slot_id")):
        return False  # explicit slot provenance — it is a Part
    name = os.path.basename(str(asset.get("output_path") or ""))
    if _LEGACY_PART_NAME_RE.search(name):
        return False  # legacy part-file naming — it is a Part
    return True


def resolve_scene_output(scene: Any, app_root: str = "") -> Dict[str, Any]:
    """Resolve which audio represents this Scene (the ONLY thing Project
    Assembly consumes).

    Resolution chain (P3.28 §15 + accepted follow-up safety rule):
      1. explicit ``Scene.selected_output`` (kind+id) when it resolves to
         an existing file → label "Selected · CUSTOM". An explicitly
         selected STALE output is honoured but flagged (the user chose it
         deliberately and receives a clear warning).
      2. latest NON-STALE COMPLETE Scene Combined output → label
         "Combined vNN" (completeness is guaranteed by the structural
         staleness check R2: a snapshot whose slot set differs from the
         current expected slots is stale).
      3. a PROVABLY complete full-scene asset (``is_complete_scene_asset``)
         — LEGACY scope ONLY: Scenes that have NO combined outputs at
         all. A single Part AudioAsset is NEVER treated as the complete
         Scene output.
      If candidates exist but ALL are stale, missing, or only Parts →
      ``requires_review=True`` — the Scene requires user review; the
      application must NEVER silently assemble stale or partial audio.

    Returns a dict: {kind, id, path (absolute or ""), rel_path, label,
    stale, missing, custom, requires_review, reason, entry?}.
    """
    result: Dict[str, Any] = {
        "kind": None, "id": "", "path": "", "rel_path": "", "label": "",
        "stale": False, "missing": False, "custom": False,
        "requires_review": False, "reason": "",
    }
    combined = [e for e in (getattr(scene, "combined_outputs", None) or [])
                if isinstance(e, dict)]

    # --- Rule 1: explicit selection -----------------------------------
    selected = getattr(scene, "selected_output", None)
    if isinstance(selected, dict) and selected.get("kind") and selected.get("id"):
        kind = selected.get("kind")
        want_id = selected.get("id")
        if kind == KIND_SCENE_COMBINED:
            for entry in combined:
                if entry.get("id") == want_id:
                    rel = entry.get("output_path", "")
                    if _file_exists(app_root, rel):
                        stale, reasons = is_scene_combined_stale(
                            scene, entry, app_root)
                        result.update({
                            "kind": KIND_SCENE_COMBINED, "id": want_id,
                            "rel_path": rel, "path": _abs(app_root, rel),
                            "label": "Selected \u00b7 Combined v{0:02d}".format(
                                _as_int(entry.get("version"))),
                            "custom": True, "stale": stale,
                            "reason": ("; ".join(reasons) if stale else ""),
                            "entry": entry,
                        })
                        return result
                    # selected but file gone → fall through to review
                    result["requires_review"] = True
                    result["reason"] = (
                        "The selected combined output's file is missing.")
                    break
        elif kind == KIND_ASSET:
            for asset in reversed(_valid_assets(scene)):
                if asset.get("id") == want_id:
                    rel = asset.get("output_path", "")
                    if _file_exists(app_root, rel):
                        result.update({
                            "kind": KIND_ASSET, "id": want_id,
                            "rel_path": rel, "path": _abs(app_root, rel),
                            "label": "Selected \u00b7 CUSTOM",
                            "custom": True, "stale": False,
                            "entry": asset,
                        })
                        return result
                    result["requires_review"] = True
                    result["reason"] = (
                        "The selected audio asset's file is missing.")
                    break

    # --- Rule 2: latest NON-STALE Scene Combined -----------------------
    # Scan versions newest-first; skip stale or missing entries.
    ordered = sorted(
        combined, key=lambda e: _as_int(e.get("version")), reverse=True)
    stale_candidates: List[str] = []
    for entry in ordered:
        rel = entry.get("output_path", "")
        if not rel or not _file_exists(app_root, rel):
            continue
        stale, reasons = is_scene_combined_stale(scene, entry, app_root)
        if stale:
            stale_candidates.append("; ".join(reasons) or "stale")
            continue
        result.update({
            "kind": KIND_SCENE_COMBINED, "id": entry.get("id", ""),
            "rel_path": rel, "path": _abs(app_root, rel),
            "label": "Combined v{0:02d}".format(
                _as_int(entry.get("version"))),
            "entry": entry,
        })
        return result

    # P3.30(g) AUDIT CORRECTION: a Scene that HAS combined outputs but
    # whose combined outputs are ALL stale/missing must NEVER silently
    # fall through to Rule 3. For block-based Scenes the latest
    # audio_asset is ONE PART's WAV — the old fall-through made Project
    # Assembly consume a single part as the whole Scene's audio without
    # a word (the "behaves strangely" report). Such a Scene requires
    # review: the user either re-combines (one click) or explicitly
    # chooses the stale combined output (Use Anyway). Rule 3 remains
    # EXACTLY as designed for its purpose: LEGACY scenes that have no
    # combined outputs at all.
    if combined:
        result["requires_review"] = True
        if not result["reason"]:
            if stale_candidates:
                result["reason"] = (
                    "All combined outputs are stale: "
                    + " | ".join(stale_candidates[:3]))
            else:
                result["reason"] = (
                    "All combined output files are missing from disk.")
        return result

    # --- Rule 3: PROVABLE full-scene asset (LEGACY scope ONLY: Scenes
    # that have no combined outputs at all — never a fallback from a
    # failed Combined resolution). Accepted safety rule: an asset
    # resolves here only when it is provably a COMPLETE-Scene output;
    # a single Part AudioAsset is NEVER the Scene's audio.
    if not combined:
        for asset in reversed(_valid_assets(scene)):
            if not is_complete_scene_asset(asset):
                continue
            rel = asset.get("output_path", "")
            if not rel or not _file_exists(app_root, rel):
                continue
            result.update({
                "kind": KIND_ASSET, "id": asset.get("id", ""),
                "rel_path": rel, "path": _abs(app_root, rel),
                "label": "Latest audio", "entry": asset,
            })
            return result

    # --- All candidates stale, missing, or only Parts → user review ----
    result["requires_review"] = True
    if not result["reason"]:
        if stale_candidates:
            result["reason"] = (
                "All combined outputs are stale: "
                + " | ".join(stale_candidates[:3]))
        elif combined:
            result["reason"] = (
                "All combined output files are missing from disk.")
        elif _valid_assets(scene):
            if any(is_complete_scene_asset(a) for a in _valid_assets(scene)):
                result["reason"] = (
                    "All Scene audio files are missing from disk.")
            else:
                result["reason"] = (
                    "This Scene has only part audio — a Part is never used "
                    "as the Scene output automatically. Combine the Scene, "
                    "or choose an output explicitly.")
        else:
            result["reason"] = "This Scene has no generated audio yet."
    return result


def _abs(app_root: str, rel: str) -> str:
    return rel if os.path.isabs(rel) else os.path.join(app_root, rel)


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# THE ONE registration writer (P3.28 §23 / design record §6)
# ---------------------------------------------------------------------------
def register_generation_result(project: Any, result: Any,
                               scene_fallback: Any = None,
                               ) -> Optional[Dict[str, Any]]:
    """Register a successful generation result — the ONLY asset writer.

    - Resolves the Scene by ``result.scene_id`` (never by whichever Scene
      happens to be active) — closes defect D-3. Falls back to
      ``scene_fallback`` only for legacy results without a scene_id.
    - Appends the asset dict (with block_id / part_index / part_version /
      generation_run provenance, and — P3.44.6 — the authoritative
      slot_id structural identity) to that Scene's append-only stream.
    - Recomputes that Scene's derived coverage state (D-2: the Scene
      never flips to COMPLETE merely because a part finished — with a run
      in flight the caller passes generating=True).

    Returns the appended asset dict, or None when the result has no Scene
    context (single generations outside any Scene).
    """
    scene = None
    scene_id = getattr(result, "scene_id", None)
    if scene_id and project is not None:
        scene = project.get_scene(scene_id)
    if (scene is None and scene_fallback is not None
            and (not scene_id
                 or getattr(scene_fallback, "id", None) == scene_id)):
        # Audit H8: never another Scene when the result names one.
        scene = scene_fallback
    if scene is None:
        return None

    import uuid
    asset = {
        "id": str(uuid.uuid4())[:12],
        "scene_id": getattr(scene, "id", ""),
        "output_path": getattr(result, "output_path", "") or "",
        "duration": float(getattr(result, "output_duration", 0.0) or 0.0),
        "speaker": getattr(result, "speaker", None),
        "character_id": getattr(result, "character_id", None),
        "voice_profile_id": (
            result.voice_profile.id if getattr(result, "voice_profile", None)
            else None),
        "generated_at": getattr(result, "timestamp", None),
        # P3.28 provenance (additive; None for legacy full-scene assets):
        "block_id": getattr(result, "block_id", None),
        "part_index": getattr(result, "part_index", None),
        "part_version": getattr(result, "part_version", None),
        "generation_run": getattr(result, "generation_run", None),
        # P3.44.6: the authoritative modern structural slot identity
        # (None for legacy results / manual / full-scene generations).
        # Stamped HERE, at the single write point, from the request →
        # result passthrough — the asset never re-derives membership.
        "slot_id": getattr(result, "slot_id", None),
        # P3.45.8: the content identity of the generation input actually
        # sent (result.prompt IS the final tokenised prompt the Engine
        # received — Engine sets it verbatim from the request). The asset
        # side of the fail-closed Combine/Re-add identity gate: proves the
        # audio was generated for the SAME content the slot expects.
        # None for results without a prompt (legacy/manual).
        "content_sha": part_content_sha(
            getattr(result, "prompt", None),
            getattr(result, "speaker", None),
            getattr(result, "character_id", None)),
    }
    assets = getattr(scene, "audio_assets", None)
    if assets is None:
        scene.audio_assets = assets = []
    assets.append(asset)

    # Recompute the derived coverage state. While a batch run is in
    # flight for this Scene the state must stay GENERATING (D-2); the
    # caller signals this via the scene's status already being
    # "generating" — preserve it, the final recompute happens at batch
    # end.
    generating = (normalize_legacy_status(
        getattr(scene, "status", "")) == SCENE_GENERATING)
    failed_hint = (normalize_legacy_status(
        getattr(scene, "status", "")) == SCENE_ERROR)
    recompute_scene_status(scene, generating=generating,
                           last_run_failed=failed_hint)
    logger.info(
        "P3.28: asset registered on scene '%s' (path=%s, part=%s v%s, "
        "run=%s) -> status=%s",
        getattr(scene, "name", "?"), asset["output_path"],
        asset["part_index"], asset["part_version"],
        asset["generation_run"], getattr(scene, "status", "?"))
    return asset


# ---------------------------------------------------------------------------
# Timestamp parsing (D-4 fix — used by combined_audio.is_combined_output_stale)
# ---------------------------------------------------------------------------
_TS_FORMATS = ("%Y-%m-%dT%H:%M:%S", "%Y%m%d_%H%M%S")


def parse_any_timestamp(value: Any) -> Optional[datetime]:
    """Parse an ISO or compact timestamp; None when unparseable.

    Fixes defect D-4: ``is_combined_output_stale`` previously compared an
    ISO ``created_at`` against a compact ``generated_at`` LEXICOGRAPHICALLY
    (always True for any non-empty value).
    """
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    for fmt in _TS_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None
