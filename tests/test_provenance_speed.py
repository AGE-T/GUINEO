"""2026-12-16: the Scene status of a generated chapter rebuilt the slot
index for every asset of every slot (O(slots² × assets)); a project with
many generated chapters took up to a minute to open. The lookup is now
built once per call. Same answers, linear time.
"""
import os
import sys
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import audio_provenance as A  # noqa: E402


def _scene(n_slots=120, versions=3, legacy_every=4):
    slots, assets = [], []
    for i in range(1, n_slots + 1):
        block = "b%d" % ((i - 1) // 4)
        sid = A.block_slot_id(block, (i - 1) % 4 + 1)
        slots.append({"slot_id": sid, "block_id": block, "part_index": i,
                      "block_label": "Block %d" % ((i - 1) // 4 + 1)})
        for v in range(1, versions + 1):
            a = {"id": "a%d_%d" % (i, v), "part_index": i, "block_id": block,
                 "part_version": v}
            if i % legacy_every:
                a["slot_id"] = sid          # modern
            assets.append(a)
    # Strays: a vanished modern slot, a wrong-block legacy asset, a
    # full-scene asset, a position beyond the structure.
    assets += [{"id": "x1", "slot_id": "gone:1", "part_index": 1},
               {"id": "x2", "part_index": 2, "block_id": "other"},
               {"id": "x3"},
               {"id": "x4", "part_index": 999, "block_id": "b0"}]
    # Leave a few slots without audio.
    keep = [a for a in assets if a.get("part_index") not in (7, 8, 50)]
    return SimpleNamespace(expected_audio_slots=slots, audio_assets=keep,
                           selected_block_audio={}, status="")


class TestSameAnswers(unittest.TestCase):
    def test_grouped_equals_per_slot_queries(self):
        s = _scene()
        g = A._SlotAssets(s)
        for slot in s.expected_audio_slots + [{"slot_id": "gone:1"}]:
            sid = slot["slot_id"]
            self.assertEqual([a["id"] for a in g.assets(sid)],
                             [a["id"] for a in A.assets_for_slot(s, sid)])
            self.assertEqual(g.covered(sid), A.is_slot_covered(s, sid))

    def test_counts_and_states(self):
        s = _scene()
        self.assertEqual(A.coverage_counts(s), (117, 120))
        self.assertEqual(A.scene_coverage_state(s), "partial")
        blocks = A.block_slot_states(s)
        self.assertEqual(sum(b["covered"] for b in blocks), 117)
        self.assertEqual(blocks[0]["version_count"], 4 * 3)
        missing = A.missing_expected_parts(s, [])
        self.assertEqual([m["part_index"] for m in missing], [7, 8, 50])
        # Versions stay ordered; the modern stray is never matched.
        self.assertEqual([a["id"] for a in A.assets_for_slot(
            s, s.expected_audio_slots[0]["slot_id"])], ["a1_1", "a1_2", "a1_3"])
        self.assertIsNone(A.slot_of_asset({"slot_id": "gone:1"}, s))

    def test_unhashable_ids_do_not_crash(self):
        s = _scene(n_slots=8)
        s.audio_assets.append({"id": "bad", "slot_id": ["x"],
                               "part_index": 1})
        s.expected_audio_slots.append({"slot_id": ["y"], "part_index": 77})
        self.assertIsNone(A.slot_of_asset(s.audio_assets[-1], s))
        A.coverage_counts(s)
        A.block_slot_states(s)


class TestSpeed(unittest.TestCase):
    def test_long_generated_chapter_is_fast(self):
        s = _scene(n_slots=150, versions=4)
        t = time.perf_counter()
        for _ in range(5):
            A.scene_coverage_state(s)
            A.block_slot_states(s)
        per_call = (time.perf_counter() - t) / 5
        # Before: ~1.5 s for this scene; now a few ms.
        self.assertLess(per_call, 0.1, "status took %.3f s" % per_call)


if __name__ == "__main__":
    unittest.main()
