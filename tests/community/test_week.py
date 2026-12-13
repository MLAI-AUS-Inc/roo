"""Exercise the real shared policy over seven invented days with a scripted judge."""

import unittest
from pathlib import Path
import json

from tests.evals.community.week import run_week
from tests.evals.community import long_room


class WeekExercise(unittest.IsolatedAsyncioTestCase):
    async def test_twenty_model_packets_preserve_decisions_and_speaker_identity(self):
        recorded = json.loads(Path(long_room.__file__).with_name("long-decisions.json").read_text())
        packet = await long_room.run(recorded)

        def offsets(number):
            turns = packet["cases"][number - 1]["user"]["turns"]
            self.assertLessEqual(len(turns), 10)
            return {int(t["ts"].split(".")[0]) - 1800000000 for t in turns}

        for case in range(1, 21):
            self.assertNotIn(92, offsets(case))
        self.assertTrue({1, 4, 37} <= offsets(1))
        self.assertIn(37, offsets(2))
        self.assertTrue({3, 150} <= offsets(3))
        self.assertIn(2, offsets(4))
        self.assertIn(6, offsets(5))
        self.assertIn(5, offsets(6))
        self.assertIn(8001, offsets(7))
        self.assertEqual({9876, 9877, 9878}, offsets(9))
        self.assertEqual(
            [a["choice"] for a in recorded["answers"]],
            ["answer"] * 10 + ["silent", "answer", "silent", "help"] + ["silent"] * 5 + ["answer"],
        )

    async def test_bounded_room_week(self):
        result = await run_week()
        self.assertEqual(result["days"], 7)
        self.assertEqual(result["incoming_turns"], 7 * (1440 + 1))  # one intervention each day
        self.assertEqual(result["human_speakers"], 128)
        self.assertEqual(result["sampled_turns"], 77)
        self.assertEqual(result["scripted_calls"], 49)
        self.assertLess(result["temporary_bytes_at_end"], 12_000_000)

        outcomes = result["outcomes"]
        for case in ("tag", "reference", "followup", "help", "mute", "muted_tag"):
            with self.subTest(case=case):
                self.assertEqual(outcomes[f"{case}_sent"], 7)
        for case in ("overnight", "aside", "interrupted", "cooldown", "muted_reference", "duplicate"):
            with self.subTest(case=case):
                self.assertEqual(outcomes[f"{case}_quiet"], 7)
        self.assertEqual(result["unique_posts"], 42)
        self.assertEqual(result["duplicate_posts"], 0)
        self.assertEqual(result["intervening_human_replies"], 7)
        self.assertEqual(result["grace_windows"], 14)
        self.assertEqual(result["simulated_wait_seconds"], 14 * 45)

        self.assertEqual(result["quoted_corrections"], 7)
        self.assertEqual(result["followups_with_prior_roo"], 7)
        self.assertEqual(result["correction_probes"], 35)
        self.assertGreater(result["longest_recall_minutes"], 9000)
        # An earlier bot quote must never displace the member's original update.
        self.assertEqual(result["corrections_in_packet"], 35)
        self.assertEqual(result["tag_fallbacks"], 0)
