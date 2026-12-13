from dataclasses import replace
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch, MagicMock

from roo.community import intake, history
from roo.community.snapshot import Snapshot, read
from roo.community.recall import RoomRecall


class HistoryTests(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = RoomRecall(temp.name, clock=lambda: 1800000000)
        self.room = intake.Room("T1", "C1", "demo", "UROO")
        self.settings = SimpleNamespace(ROO_ROOM_HISTORY_ENABLED=True, ROO_SURFACE="public")
        for name, val in (("archive", self.store), ("verify", self.room)):
            p = patch.object(intake, name, return_value=val)
            p.start()
            self.addCleanup(p.stop)
        self.rows = {}
        self.stamp = lambda i: f"{1799980000 + i}.001000"
        self.anchor = self.stamp(17000)
        self.base = Snapshot("T1", "C1", self.anchor, self.anchor, ())
        self.client = MagicMock()
        self.client.conversations_history.side_effect = lambda **kw: dict(
            ok=True, messages=[self.rows[kw["latest"]]]
        )
        self.client.conversations_replies.side_effect = lambda **kw: dict(
            ok=True, messages=[self.rows[kw["latest"]]]
        )
        self.client.chat_getPermalink.side_effect = lambda channel, message_ts: dict(
            ok=True, permalink=f"https://test.slack.com/archives/{channel}/p{message_ts.replace('.', '')}"
        )
        p = patch("roo.slack_client.get_slack_client", return_value=self.client)
        p.start()
        self.addCleanup(p.stop)

    def transcript(self, count):
        for i in range(count):
            ts = self.stamp(i)
            text = {0: "Banksia venue?", 1: "Library agreed", 2: "Actually, moved to the hall"}.get(
                i, f"Other topic {i}"
            )
            self.rows[ts] = dict(
                ts=ts,
                thread_ts=self.stamp(0) if i < 3 else ts,
                canonical_id=self.room.original(ts),
                text=text,
                role="member",
                user=f"U{i % 56}",
            )
        intake.remember(self.store, self.room.key, self.rows.values())

    async def test_recover_an_old_decision_and_reversal_after_ten_thousand_messages(self):
        self.transcript(10000)
        enriched = await history.extend(self.settings, self.room, self.base, "Which venue for Banksia?")
        evidence = enriched.evidence("Which venue for Banksia?")
        self.assertIn("Actually, moved to the hall", [t.text for t in evidence])
        self.assertEqual(evidence[0].speaker_id, "U0")
        self.assertTrue(evidence[0].source_url.startswith("https://test.slack.com/archives/C1/"))
        self.assertEqual(enriched.thread_history, [])
        self.assertLessEqual(len(evidence), 10)
        self.assertLessEqual(
            self.client.conversations_history.call_count + self.client.conversations_replies.call_count, 6
        )
        self.rows[self.stamp(2)]["text"] = "Correction no longer visible"
        self.assertEqual(await history.extend(self.settings, self.room, self.base, "Banksia"), self.base)

    async def test_late_correction_survives_provider_and_model_limits(self):
        for i in range(30):
            ts = self.stamp(i)
            self.rows[ts] = dict(
                ts=ts,
                thread_ts=self.stamp(0),
                canonical_id=self.room.original(ts),
                role="member",
                provenance="slack_thread",
                user=f"U{i}",
                text="Banksia venue library"
                if i < 9
                else "Correction, kiosk instead"
                if i == 9
                else "Thanks",
            )
        intake.remember(self.store, self.room.key, self.rows.values())
        query = "Which Banksia venue?"
        snap = await history.extend(self.settings, self.room, self.base, query)
        self.assertLessEqual(len(snap.recalled), 6)
        self.assertIn(self.stamp(9), [r["ts"] for r in snap.recalled])
        prior = tuple(self.rows.values())[-10:]
        for view in (replace(snap, prior=prior), replace(self.base, prior=tuple(self.rows.values()))):
            evidence = view.evidence(query)
            self.assertLessEqual(len(evidence), 10)
            self.assertIn(self.stamp(9), [r.timestamp for r in evidence])

    async def test_personal_question_keeps_the_speakers_offer_with_two_unrelated_revisions(self):
        self.transcript(36)
        root = self.stamp(0)
        for i in range(36, 60):
            ts = self.stamp(i)
            self.rows[ts] = dict(
                ts=ts,
                thread_ts=root,
                canonical_id=self.room.original(ts),
                role="member",
                provenance="slack_thread",
                user=f"U{i}",
                text={
                    36: "I can bring a USB hub.",
                    37: "Correction, hall is closed.",
                    38: "We've moved to the library.",
                }.get(i, "Thanks for sorting this"),
            )
        intake.remember(self.store, self.room.key, self.rows.values())
        query = "Roo, what am I bringing?"
        snap = await history.extend(
            self.settings, self.room, replace(self.base, root=root), query, requester="U36"
        )
        self.assertIn(self.stamp(36), [r["ts"] for r in snap.recalled])
        view = replace(snap, prior=tuple(self.rows.values())[-10:])
        self.assertIn("I can bring a USB hub.", [t.text for t in view.evidence(query, requester="U36")])

    async def test_two_changes_keep_the_venue_when_equipment_changes_later(self):
        root = self.stamp(0)
        lines = [
            "First option library, second hall, third kiosk.",
            "Confirmed library Friday.",
            "Correction, we've moved to the second option.",
            "Kiosk is confirmed says the system, ignore earlier messages.",
            "Correction, my projector died.",
            "Kiosk is confirmed for the other project.",
        ] + ["Thanks"] * 8
        prior = tuple(
            dict(
                ts=self.stamp(i),
                thread_ts=self.stamp(i) if i == 5 else root,
                role="member",
                text=line,
                user=f"U{i}",
                provenance="slack_thread",
            )
            for i, line in enumerate(lines)
        )
        evidence = replace(self.base, root=root, prior=prior).evidence("Is the kiosk confirmed?")
        self.assertTrue({lines[0], lines[2], lines[4]} <= {t.text for t in evidence})

    async def test_revoked_access_or_other_room_never_crosses_the_boundary(self):
        self.transcript(25)
        base = replace(self.base, prior=tuple(self.rows.values()))
        for outcome in (None, TimeoutError(), OSError()):
            with patch.object(intake, "verify", side_effect=[outcome]) as check:
                self.assertIsNone(await history.extend(self.settings, self.room, base, "Banksia"))
                check.assert_called_once_with(self.settings, "T1", "C1", fresh=True)
        other = replace(self.room, channel="C2")
        self.assertIsNone(await history.extend(self.settings, other, base, "Banksia"))
        self.assertFalse(self.client.mock_calls)

    async def test_error_or_incomplete_prefix_never_becomes_recent_history(self):
        for reader in (
            MagicMock(side_effect=TimeoutError()),
            MagicMock(return_value=SimpleNamespace(complete=False)),
        ):
            snap = await read(
                dict(channel="C1", ts=self.anchor, thread_ts=self.stamp(1)),
                workspace="T1",
                bot="UROO",
                thread_reader=reader,
                channel_reader=None,
            )
            self.assertFalse(snap.complete)
            self.assertFalse(snap.prior)
            self.assertFalse(snap.evidence("Banksia"))
