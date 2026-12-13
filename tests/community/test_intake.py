"""Verified room intake and revocation using fake Slack data only."""

from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch, MagicMock
from tempfile import TemporaryDirectory
from roo.community import intake


class IntakeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = SimpleNamespace(
            ROO_SURFACE="public",
            ROO_ROOM_TEAM_ID="T1",
            ROO_ROOM_CHANNEL_IDS="C1,C2",
            ROO_ROOM_ALL_PUBLIC=False,
            ROO_ROOM_HISTORY_ENABLED=True,
            ROO_ROOM_RETENTION_DAYS=30,
            ROO_ROOM_STATE_DIR=temp.name,
        )
        self.store = intake.archive(self.settings)
        intake._seen.clear()
        self.addCleanup(intake._seen.clear)
        self.channel = dict(
            id="C1",
            is_private=False,
            is_shared=False,
            is_member=True,
            is_archived=False,
            is_channel=True,
            name="builders",
        )
        self.client = MagicMock()
        self.client.conversations_info.return_value = {"ok": True, "channel": self.channel}
        for path, value in [("get_slack_client", self.client), ("get_bot_user_id", "UROO")]:
            p = patch("roo.slack_client." + path, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        self.now = int(time.time())
        self.stamp = f"{self.now - 60}.001"
        self.event = dict(
            user="UA", type="message", channel="C1", text="Earlier", channel_type="channel", ts=self.stamp
        )

    async def receive(self, event=None, team="T1"):
        return await intake.observe(
            self.settings, dict(team_id=team, event_id="Ev1", event=event or self.event)
        )

    def rows(self, room="T1:C1"):
        return self.store.search(room, query="", before_ts=f"{self.now}.99")

    async def test_copy_edit_delete_and_replay(self):
        self.assertEqual((await self.receive()).key, "T1:C1")
        await self.receive(dict(self.event, type="app_mention"))
        self.assertEqual(len(self.rows()), 1)
        changed = dict(self.event, text="Correction", edited={"ts": f"{self.now - 1}.002"})
        self.assertIsNone(
            await self.receive(dict(self.event, subtype="message_changed", message=changed))
        )
        await self.receive()
        self.assertEqual(self.rows()[0]["text"], "Correction")
        self.assertIsNone(
            await self.receive(dict(self.event, subtype="message_deleted", deleted_ts=self.stamp))
        )
        await self.receive()
        self.assertEqual(self.rows(), [])

    async def test_never_store_unverified_bots_private_rooms_or_other_workspaces(self):
        for kwargs in (
            dict(channel="C3"),
            dict(channel="G1"),
            dict(channel_type="im"),
            dict(bot_id="B1"),
            dict(app_id="A2"),
            dict(team="T2"),
        ):
            self.assertIsNone(await self.receive(dict(self.event, **kwargs)))
        self.assertIsNone(await self.receive(team="T2"))
        self.settings.ROO_SURFACE = "admin"
        self.assertIsNone(await self.receive())
        self.assertEqual(self.rows(), [])

    async def test_all_public_requires_actual_membership_and_excludes_shared(self):
        self.settings.ROO_ROOM_ALL_PUBLIC = True
        self.channel["id"] = "C3"
        for key in ("is_private", "is_ext_shared", "is_archived", "is_shared"):
            self.channel[key] = True
            self.assertIsNone(await self.receive(dict(self.event, channel="C3")))
            self.channel[key] = False
        self.channel["is_member"] = False
        self.assertIsNone(await self.receive(dict(self.event, channel="C3")))
        self.assertEqual(self.rows("T1:C3"), [])
        self.channel.update(id="C4", is_member=True)
        self.assertEqual((await self.receive(dict(self.event, channel="C4"))).channel, "C4")

    async def test_removal_forgets_and_fences_older_messages(self):
        await self.receive()
        await self.receive(dict(self.event, type="member_left_channel", user="UROO"))
        await self.receive()
        self.assertEqual(self.rows(), [])

    async def test_store_never_invents_a_speaker(self):
        self.assertIsNone(await self.receive(dict(self.event, bot_id="B", user="UROO")))
        self.assertEqual(self.rows()[0]["role"], "roo")
        room = await self.receive(dict(self.event, user="UB", ts=f"{self.now - 20}.001", text="second"))
        self.assertEqual([row["user"] for row in self.rows(room.key)], ["UROO", "UB"])
        self.assertEqual(self.client.conversations_info.call_count, 1)

    async def test_retention_is_independent(self):
        self.settings.ROO_ROOM_HISTORY_ENABLED = False
        self.assertIsNotNone(await self.receive())
        self.assertEqual(self.rows(), [])

    async def test_counter_update_does_not_tombstone_the_thread(self):
        await self.receive()
        await self.receive(
            dict(
                self.event,
                subtype="message_changed",
                previous_message=self.event,
                message=dict(self.event, reply_count=1),
            )
        )
        self.assertEqual(self.rows()[0]["text"], "Earlier")
        await self.receive(
            dict(
                self.event,
                subtype="message_changed",
                previous_message=self.event,
                message=dict(self.event, text="withdrawn"),
            )
        )
        self.assertEqual(self.rows(), [])
