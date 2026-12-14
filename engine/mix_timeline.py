"""Mix & Master timeline model (MIX_AND_MASTER_DESIGN.md §13, T1).

Pure, Qt-free. ``build_layout`` lays the Project's Scenes end to end in
Assemble order — one chapter each, separated by the chapter pause — using
the audio that Project Assembly would use (``resolve_scene_output``). A
Scene without usable audio still gets its place on the timeline with an
estimated duration, so a freshly imported book can be reviewed before
generation.

``load_or_compute_peaks`` provides min/max waveform peaks per audio file,
cached on disk, so the timeline never reads audio while drawing.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

DEFAULT_CHAPTER_PAUSE_S = 2.0
PEAK_BINS_PER_SEC = 50          # 20 ms resolution
_READ_BLOCK = 24000 * 30        # 30 s at 24 kHz per read

STATUS_AUDIO = "audio"          # resolved Scene output exists
STATUS_REVIEW = "review"        # outputs exist but none is usable
STATUS_NONE = "none"            # not generated yet (estimated length)


@dataclass
class BlockMark:
    """A Narration Block start inside a chapter (chapter-relative)."""
    time_s: float
    label: str = ""


@dataclass
class TimelineChapter:
    scene_id: str
    name: str
    start_s: float
    duration_s: float
    status: str = STATUS_NONE
    audio_path: str = ""        # absolute, "" when no audio
    audio_label: str = ""       # e.g. "Combined v03"
    reason: str = ""
    blocks: List[BlockMark] = field(default_factory=list)
    # The Scene Combined entry behind the audio (lineage: sources,
    # silence_ms) — the T3 voice balance reads its parts from it.
    entry: Dict[str, Any] = field(default_factory=dict)

    @property
    def end_s(self) -> float:
        return self.start_s + self.duration_s

    @property
    def has_audio(self) -> bool:
        return self.status == STATUS_AUDIO and bool(self.audio_path)


@dataclass
class TimelineLayout:
    chapters: List[TimelineChapter] = field(default_factory=list)
    chapter_pause_s: float = DEFAULT_CHAPTER_PAUSE_S

    @property
    def total_s(self) -> float:
        return self.chapters[-1].end_s if self.chapters else 0.0

    def chapter_at(self, t: float) -> Tuple[Optional[int], float]:
        """(index, chapter-relative seconds) at timeline time ``t``.

        A time inside a chapter pause belongs to the NEXT chapter at 0 s
        (pressing play there starts that chapter)."""
        for i, ch in enumerate(self.chapters):
            if t < ch.start_s:
                return i, 0.0
            if t < ch.end_s:
                return i, t - ch.start_s
        if self.chapters:
            last = self.chapters[-1]
            return len(self.chapters) - 1, last.duration_s
        return None, 0.0

    def index_of(self, scene_id: str) -> Optional[int]:
        return next((i for i, c in enumerate(self.chapters)
                     if c.scene_id == scene_id), None)


def chapter_pause_of(project: Any) -> float:
    mix = getattr(project, "mix", None) or {}
    try:
        return max(0.0, float(mix.get("chapter_pause_s",
                                      DEFAULT_CHAPTER_PAUSE_S)))
    except (TypeError, ValueError):
        return DEFAULT_CHAPTER_PAUSE_S


def _audio_duration(path: str) -> float:
    try:
        import soundfile as sf
        info = sf.info(path)
        return float(info.frames) / float(info.samplerate or 1)
    except Exception:
        return 0.0


def _block_marks(entry: Any) -> List[BlockMark]:
    """Block starts from a Scene Combined entry's per-slot lineage:
    parts are concatenated in order with ``silence_ms`` between them."""
    if not isinstance(entry, dict):
        return []
    sources = [s for s in (entry.get("sources") or []) if isinstance(s, dict)]
    if not sources:
        return []
    gap = max(0, int(entry.get("silence_ms") or 0)) / 1000.0
    marks: List[BlockMark] = []
    t = 0.0
    prev_block = object()
    for i, src in enumerate(sources):
        if i:
            t += gap
        block = src.get("block_id") or src.get("slot_id")
        if block != prev_block:
            marks.append(BlockMark(round(t, 3), src.get("block_label") or ""))
            prev_block = block
        t += float(src.get("duration") or 0.0)
    return marks


def _estimated_seconds(scene: Any) -> float:
    from engine.duration_estimation import estimate_speech_seconds
    return float(estimate_speech_seconds(getattr(scene, "text", "") or ""))


def build_layout(scenes: Sequence[Any], app_root: str,
                 chapter_pause_s: float = DEFAULT_CHAPTER_PAUSE_S
                 ) -> TimelineLayout:
    """Lay ``scenes`` (already in Assemble order) out on one timeline."""
    from engine.audio_provenance import resolve_scene_output
    layout = TimelineLayout(chapter_pause_s=max(0.0, float(chapter_pause_s)))
    t = 0.0
    for i, scene in enumerate(scenes):
        if i:
            t += layout.chapter_pause_s
        try:
            res = resolve_scene_output(scene, app_root)
        except Exception as exc:  # defensive: never break the view
            res = {"requires_review": True, "reason": str(exc)}
        path = res.get("path") or ""
        ch = TimelineChapter(scene_id=getattr(scene, "id", ""),
                             name=getattr(scene, "name", ""),
                             start_s=t, duration_s=0.0)
        if path and os.path.isfile(path):
            entry = res.get("entry") or {}
            dur = float(entry.get("duration") or 0.0) if isinstance(
                entry, dict) else 0.0
            ch.duration_s = dur if dur > 0 else _audio_duration(path)
            ch.status = STATUS_AUDIO
            ch.audio_path = path
            ch.audio_label = res.get("label") or ""
            ch.reason = res.get("reason") or ""
            ch.blocks = _block_marks(entry)
            ch.entry = entry if isinstance(entry, dict) else {}
        else:
            ch.duration_s = _estimated_seconds(scene)
            has_any = bool(getattr(scene, "audio_assets", None)
                           or getattr(scene, "combined_outputs", None))
            ch.status = (STATUS_REVIEW
                         if res.get("requires_review") and has_any
                         else STATUS_NONE)
            ch.reason = res.get("reason") or ""
        ch.duration_s = max(ch.duration_s, 0.5)
        layout.chapters.append(ch)
        t += ch.duration_s
    return layout


# ---------------------------------------------------------------------------
# Waveform peaks
# ---------------------------------------------------------------------------
def compute_peaks(path: str, bins_per_sec: int = PEAK_BINS_PER_SEC):
    """(n, 2) float32 array of [min, max] per bin, streamed from disk."""
    import numpy as np
    import soundfile as sf
    out = []
    with sf.SoundFile(path) as f:
        bin_len = max(1, int(round(f.samplerate / float(bins_per_sec))))
        block = max(bin_len, (_READ_BLOCK // bin_len) * bin_len)
        rest = np.zeros(0, dtype=np.float32)
        while True:
            data = f.read(block, dtype="float32", always_2d=True)
            if not len(data):
                break
            mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
            buf = np.concatenate([rest, mono])
            n = len(buf) // bin_len
            if n:
                frames = buf[:n * bin_len].reshape(n, bin_len)
                out.append(np.stack([frames.min(axis=1),
                                     frames.max(axis=1)], axis=1))
            rest = buf[n * bin_len:]
        if len(rest):
            out.append(np.array([[rest.min(), rest.max()]],
                                dtype=np.float32))
    if not out:
        return np.zeros((0, 2), dtype=np.float32)
    return np.concatenate(out).astype(np.float32)


def peaks_cache_file(cache_dir: str, path: str,
                     bins_per_sec: int = PEAK_BINS_PER_SEC) -> str:
    """Cache file name keyed by path + size + mtime (+ resolution)."""
    try:
        st = os.stat(path)
        key = "{0}|{1}|{2}|{3}".format(os.path.abspath(path).lower(),
                                       st.st_size, int(st.st_mtime_ns),
                                       bins_per_sec)
    except OSError:
        key = os.path.abspath(path).lower()
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]
    return os.path.join(cache_dir, digest + ".npy")


def load_or_compute_peaks(path: str, cache_dir: Optional[str] = None,
                          bins_per_sec: int = PEAK_BINS_PER_SEC):
    """Peaks for ``path``; read from / written to ``cache_dir`` when given.
    A changed file (size or mtime) gets a new cache entry."""
    import numpy as np
    cache = (peaks_cache_file(cache_dir, path, bins_per_sec)
             if cache_dir else "")
    if cache and os.path.isfile(cache):
        try:
            return np.load(cache)
        except Exception:
            pass
    peaks = compute_peaks(path, bins_per_sec)
    if cache:
        try:
            os.makedirs(cache_dir, exist_ok=True)
            tmp = cache + ".tmp.npy"
            np.save(tmp, peaks)
            os.replace(tmp, cache)
        except OSError:
            pass
    return peaks


def project_peaks_dir(app_root: str, project: Any) -> str:
    return os.path.join(app_root, "projects", getattr(project, "id", "x"),
                        "cache", "peaks")


def reduce_peaks(peaks, start_bin: int, end_bin: int, columns: int):
    """Min/max per pixel column for bins [start_bin, end_bin)."""
    import numpy as np
    start_bin = max(0, int(start_bin))
    end_bin = min(len(peaks), int(end_bin))
    if columns <= 0 or end_bin <= start_bin:
        return np.zeros((0, 2), dtype=np.float32)
    seg = peaks[start_bin:end_bin]
    if len(seg) <= columns:
        return seg
    edges = np.linspace(0, len(seg), columns + 1).astype(int)[:-1]
    mins = np.minimum.reduceat(seg[:, 0], edges)
    maxs = np.maximum.reduceat(seg[:, 1], edges)
    return np.stack([mins, maxs], axis=1)
