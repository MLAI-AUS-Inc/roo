"""Offline native handoff tests. Synthetic callbacks and local files only."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID

from roo.community import inbox
from roo.community.controls import Controls
from roo.community.native import NativeUnavailable
from roo.community.participation import Conversation, Reply


class NativeInboxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.now = 1_800_000_000
        self.enterContext(patch.object(inbox, "time", side_effect=lambda: self.now))
        self.grant = dict(
            installation_id=str(UUID(int=1)),
            channel_id=str(UUID(int=2)),
            community_id=str(UUID(int=3)),
            generation=1,
            bot_pubkey="e" * 64,
            allow_replies=True,
        )
        self.settings = SimpleNamespace(
            ROO_ROOM_STATE_DIR=root, ROO_SURFACE="public", ROO_NATIVE_GRANTS=json.dumps([self.grant])
        )
        self.payload = dict(
            installation_id=self.grant["installation_id"],
            channel_id=self.grant["channel_id"],
            source_event_id="a" * 64,
        )
        event_id = f"chat:{self.grant['community_id']}:{self.grant['channel_id']}:{'a' * 64}"
        self.scene = Conversation(
            "fixture:room",
            "synthetic",
            "private-actor",
            event_id,
            "1.0",
            "1.0",
            "private-message",
            (),
            tagged=True,
        )
        self.controls = Controls(self.settings, self.scene.room)
        self.reply = Reply("answer", "private-response")

    def enqueue(self):
        return inbox.enqueue(self.settings, self.payload)

    async def process(self, handler):
        return await inbox.run(self.settings, self.payload, handler)

    def test_only_metadata_and_current_approved_grants(self):
        for extra in (
            {"text": "private"},
            {"user": "forged"},
            {"op": "delete"},
            {"source_event_id": "bad"},
            {"channel_id": str(UUID(int=6))},
        ):
            with self.subTest(fields=list(extra)), self.assertRaises(NativeUnavailable):
                inbox.enqueue(self.settings, {**self.payload, **extra})
        self.assertTrue(self.enqueue())
        self.assertFalse(self.enqueue())
        (path,) = Path(self.settings.ROO_ROOM_STATE_DIR).glob("native-inbox/*.json")
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        body = path.read_text()
        self.assertIn(self.payload["source_event_id"], body)
        for secret in (self.scene.author, self.scene.text, self.grant["bot_pubkey"], self.reply.text):
            self.assertNotIn(secret, body)

    def test_backpressure_and_corruption_do_not_acknowledge(self):
        with patch.object(inbox, "_CAPACITY", 0), self.assertRaises(inbox.InboxUnavailable):
            self.enqueue()
        with (
            patch.object(inbox, "save", side_effect=OSError()),
            self.assertRaises(inbox.InboxUnavailable),
        ):
            self.enqueue()
        self.assertTrue(self.enqueue())
        (path,) = Path(self.settings.ROO_ROOM_STATE_DIR).glob("native-inbox/*.json")
        path.write_text("{")
        with self.assertRaises(inbox.InboxUnavailable):
            self.enqueue()
        self.assertEqual(path.read_text(), "{")

    async def test_restart_after_acknowledgement_before_first_task(self):
        self.enqueue()
        resumed = asyncio.Event()

        async def received(settings, payload):
            if payload == self.payload:
                resumed.set()
            return "pending"

        # Simulate a fresh worker that sees only the directory and pinned configuration.
        task = asyncio.create_task(inbox.retry_loop(SimpleNamespace(**vars(self.settings)), received))
        try:
            await asyncio.wait_for(resumed.wait(), timeout=2)
            async with asyncio.timeout(2):
                while (
                    self.payload["source_event_id"]
                    in next(
                        Path(self.settings.ROO_ROOM_STATE_DIR).glob("native-inbox/*.json")
                    ).read_text()
                ):
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.now += 91
        self.assertEqual(inbox._due(self.settings), [])

    async def test_duplicate_callbacks_and_workers_share_one_lease(self):
        results = await asyncio.gather(*(asyncio.to_thread(self.enqueue) for _ in range(8)))
        self.assertEqual(results.count(True), 1)
        handler = AsyncMock(return_value="pending")
        statuses = await asyncio.gather(*(self.process(handler) for _ in range(8)))
        self.assertEqual(statuses.count("pending"), 1)
        handler.assert_awaited_once_with(self.settings, self.payload)
        self.assertFalse(self.enqueue())
        self.assertEqual(await self.process(handler), "skipped")

    async def test_restart_after_controls_claim_before_reservation(self):
        self.enqueue()
        claims = []

        async def interrupted(settings, payload):
            claims.append(await asyncio.to_thread(self.controls.claim, self.scene, self.now))
            raise asyncio.CancelledError()

        with self.assertRaises(asyncio.CancelledError):
            await self.process(interrupted)
        self.assertIsNone(inbox.current_lease(self.scene.event_id))
        self.assertEqual(inbox._due(self.settings), [])
        self.now += 91
        self.assertEqual(inbox._due(self.settings), [self.payload])

        async def recovered(settings, payload):
            controls = Controls(settings, self.scene.room)
            claims.append(await asyncio.to_thread(controls.claim, self.scene, self.now))
            claims.append(await asyncio.to_thread(controls.reserve, self.scene, self.reply, self.now))
            return "pending"

        self.assertEqual(await self.process(recovered), "pending")
        self.assertEqual(claims, [True, True, True])
        self.assertEqual(inbox._due(self.settings), [])

    async def test_crash_after_reservation_never_reserves_again(self):
        self.enqueue()
        reservations = []

        async def interrupted(settings, payload):
            if not self.controls.claim(self.scene, self.now):
                return "quiet"
            reservations.append(self.controls.reserve(self.scene, self.reply, self.now))
            raise asyncio.CancelledError()

        with self.assertRaises(asyncio.CancelledError):
            await self.process(interrupted)
        self.now += 91
        self.assertEqual(await self.process(interrupted), "quiet")
        self.assertEqual(reservations, [True])

    async def test_stale_worker_cannot_reserve_or_clear_new_lease(self):
        self.enqueue()
        ready, release = asyncio.Event(), asyncio.Event()
        reservations = []

        async def old_worker(settings, payload):
            self.controls.claim(self.scene, self.now)
            ready.set()
            await release.wait()
            reservations.append(self.controls.reserve(self.scene, self.reply, self.now))
            return "quiet"

        old = asyncio.create_task(self.process(old_worker))
        await asyncio.wait_for(ready.wait(), timeout=2)
        self.now += 91

        async def successor(settings, payload):
            if self.controls.claim(self.scene, self.now):
                release.set()
                await old
                raise asyncio.CancelledError()

        with self.assertRaises(asyncio.CancelledError):
            await self.process(successor)
        self.assertEqual(reservations, [False])
        self.now += 91
        self.assertEqual(inbox._due(self.settings), [self.payload])

    async def test_configuration_changes_and_expired_work_are_never_replayed(self):
        handler = AsyncMock(return_value="sent")
        for n, change in enumerate(
            (
                {"generation": 2},
                {"allow_replies": False},
                {"bot_pubkey": "7" * 64},
                {"community_id": str(UUID(int=9))},
                None,
            ),
            1,
        ):
            self.payload["source_event_id"] = f"{n:064x}"
            self.settings.ROO_NATIVE_GRANTS = json.dumps([self.grant])
            self.enqueue()
            if change is None:
                self.now += 901
            else:
                self.settings.ROO_NATIVE_GRANTS = json.dumps([{**self.grant, **change}])
            self.assertEqual(await self.process(handler), "skipped")
        handler.assert_not_awaited()

    async def test_exception_retries_are_bounded_and_unknown_is_terminal(self):
        self.enqueue()
        handler = AsyncMock(side_effect=TimeoutError())
        for _ in range(6):
            await self.process(handler)
            self.now += 91
        self.assertEqual(handler.await_count, 4)
        self.assertEqual(inbox._due(self.settings), [])
        self.payload["source_event_id"] = "b" * 64
        self.enqueue()
        unknown = AsyncMock(return_value="unknown")
        self.assertEqual(await self.process(unknown), "unknown")
        self.now += 91
        self.assertFalse(self.enqueue())
        self.assertEqual(await self.process(unknown), "skipped")
        unknown.assert_awaited_once()
