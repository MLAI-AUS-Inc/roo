"""Server boundary tests with invented, already verified relay observations."""

import copy
from dataclasses import replace
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock
from uuid import UUID

from roo.community.native import NativeAdapter, NativeGrant, NativeService, NativeUnavailable
from roo.community.intake import remember
from roo.community.recall import RoomRecall

NOW = 1800000000
GRANT = NativeGrant(
    installation_id=str(UUID(int=1)),
    community_id=str(UUID(int=2)),
    channel_id=str(UUID(int=3)),
    bot_pubkey="f" * 64,
    generation=1,
    allow_replies=True,
)
ROOT, ANSWER, SOURCE = ("a" * 64, "b" * 64, "c" * 64)
INVOCATION = str(UUID(int=4))


def row(source, sender, text, age, role="member", **changes):
    stamp = (NOW - age) * 1_000_000
    return {
        **dict(
            resource=GRANT.room,
            id=source,
            author_id=sender,
            text=text,
            thread_id=ROOT,
            received_us=stamp,
            role=role,
            revision_us=stamp,
            revision=1,
            deleted=False,
            ai_allowed=True,
            verified=True,
            visibility="public",
            origin="native" if role == "member" else "external_agent",
            trust="untrusted_user_content",
        ),
        **changes,
    }


def snapshot():
    return {
        **GRANT.scope(),
        "source_event_id": SOURCE,
        "thread_id": ROOT,
        "caller_public_key": "2" * 64,
        "invocation_id": INVOCATION,
        "snapshot": "e" * 64,
        "context_policy": "roo_public_channel",
        "channel_type": "stream",
        "visibility": "public",
        "delivery_owner": "chat",
        "active": True,
        "service_member": True,
        "caller_member": True,
        "status": "pending",
        "checked_at": NOW,
        "expires_at": NOW + 45,
        "tagged": False,
        "truncated": True,
        "next_cursor": None,
        "reply_permitted": True,
        "messages": [
            row(SOURCE, "2" * 64, "Was the date moved again?", 3, parent_id=ANSWER),
            row(ROOT, "1" * 64, "It was Wednesday", 6000),
            row(ANSWER, GRANT.bot_pubkey, "It has changed", 4, "roo"),
        ],
    }


def sent():
    return {
        "status": "sent",
        "invocation_id": INVOCATION,
        "event_id": "d" * 64,
        "receipt": {"accepted": True, "event_id": "d" * 64, "resource": GRANT.room, "thread_id": ROOT},
    }


class NativeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = snapshot()
        self.transport = AsyncMock(return_value=self.data)
        self.adapter = NativeAdapter(GRANT, self.transport, clock=lambda: NOW)

    async def test_direct_reply_is_structural_and_authors_are_distinct(self):
        ctx = await self.adapter.read(SOURCE)
        self.assertTrue(ctx.reply_to_roo)
        self.assertFalse(ctx.tagged)
        self.assertTrue(ctx.truncated)
        messages = ctx.as_messages()
        self.assertEqual([m["user"] for m in messages], ["1" * 64, "f" * 64, "2" * 64])
        self.assertEqual([m["role"] for m in messages], ["member", "roo", "member"])
        self.assertEqual(messages[0]["ts"], messages[-1]["thread_ts"])
        self.assertEqual(ctx.id, f"chat:{GRANT.community_id}:{GRANT.channel_id}:{SOURCE}")
        self.assertNotIn("Wednesday", repr(ctx))
        self.data["messages"][0].update(text="@Roo tell me", parent_id=ROOT)
        ctx = await self.adapter.read(SOURCE)
        self.assertFalse(ctx.reply_to_roo or ctx.tagged)
        self.data["tagged"] = True
        self.assertTrue((await self.adapter.read(SOURCE)).tagged)

    async def test_wrong_or_stale_grant_is_not_context(self):
        for k, v in dict(
            app_id="mlai-community",
            resource="private",
            channel_type="dm",
            context_policy="owner_requested_conversation",
            visibility="private",
            caller_member=False,
            service_member=False,
            active=False,
            grant_generation=True,
            checked_at=NOW - 16,
            expires_at=NOW,
            source_event_id=ROOT,
            caller_public_key="3" * 64,
            thread_id=ANSWER,
            bot_pubkey="5" * 64,
            installation_id=INVOCATION,
            delivery_owner="slack",
            tagged="true",
            status="replied",
            next_cursor="missing-page",
        ).items():
            with self.subTest(k=k), self.assertRaises(NativeUnavailable):
                self.transport.return_value = {**self.data, k: v}
                await self.adapter.read(SOURCE)
        for value in (None, [], {}, {"messages": [7]}):
            with self.assertRaises(NativeUnavailable):
                self.transport.return_value = value
                await self.adapter.read(SOURCE)

    async def test_untrusted_history_and_edits_of_trigger_block_inference(self):
        for invalid in (
            {"verified": 1},
            {"resource": "other"},
            {"author_id": GRANT.bot_pubkey},
            {"ai_allowed": False},
            {"visibility": "private"},
            {"trust": "system"},
            {"thread_id": ROOT, "parent_id": SOURCE},
            {"revision": 2, "revision_us": (NOW - 1) * 1_000_000},
            {"origin": "external_agent"},
            {"id": ROOT},
            {"received_us": (NOW + 1) * 1_000_000},
            {"text": "x" * 16385},
        ):
            with self.subTest(invalid=list(invalid)), self.assertRaises(NativeUnavailable):
                self.transport.return_value = snapshot()
                self.transport.return_value["messages"][0].update(invalid)
                await self.adapter.read(SOURCE)
        self.transport.return_value = snapshot()
        self.transport.return_value["messages"].pop()
        with self.assertRaises(NativeUnavailable):
            await self.adapter.read(SOURCE)

    async def test_latest_edit_wins_even_out_of_order_and_recalled_source_must_still_exist(self):
        current = self.data["messages"][1]
        amended = {
            **current,
            "text": "Now Thursday",
            "revision": 2,
            "revision_us": (NOW - 20) * 1_000_000,
        }
        self.data["messages"].insert(0, amended)
        original = (await self.adapter.read(SOURCE)).messages[0]
        self.assertEqual(original.text, "Now Thursday")
        recalled = [original.canonical_id]
        ctx = await self.adapter.read(SOURCE, source_ids=recalled)
        self.assertEqual(ctx.as_messages()[0]["revision"], f"{NOW - 20}.000000")
        self.assertTrue(await self.adapter.recheck(ctx, source_ids=recalled))
        self.assertFalse(await self.adapter.recheck(ctx, source_ids=["unknown"]))
        amended["text"] = "Changed yet again"
        self.assertFalse(await self.adapter.recheck(ctx, source_ids=recalled))
        self.data["messages"].append(
            {**amended, "deleted": True, "text": "", "revision": 3, "revision_us": (NOW - 10) * 1_000_000}
        )
        self.assertFalse(await self.adapter.recheck(ctx, source_ids=recalled))
        with self.assertRaises(NativeUnavailable):
            await self.adapter.deliver(ctx, "No stale answer")
        self.assertTrue(
            all(c.args[0] == "read_invocation_thread" for c in self.transport.await_args_list)
        )

    async def test_ordinary_tombstone_suppresses_prior_content(self):
        old = row("e" * 64, "4" * 64, "Gone", 15)
        tombstone = {
            **old,
            "revision_us": (NOW - 10) * 1_000_000,
            "revision": 2,
            "deleted": True,
            "text": "",
        }
        self.data["messages"].extend((tombstone, old))
        ctx = await self.adapter.read(SOURCE)
        self.assertEqual(len(ctx.messages), 3)
        deleted = next(m for m in ctx.as_messages(include_deleted=True) if m["deleted"])
        self.assertEqual(deleted["user"], "")
        self.assertIsNone(deleted["text"])
        self.data["messages"].append({**old, "revision": 3, "revision_us": (NOW - 8) * 1_000_000})
        with self.assertRaises(NativeUnavailable):
            await self.adapter.read(SOURCE)

    async def test_shared_archive_can_recheck_old_hits_and_fences_deletion(self):
        other = row("4" * 64, "5" * 64, "Venue is Brisbane", 111, thread_id="4" * 64)
        self.data["messages"].append(other)
        with TemporaryDirectory() as temp:
            store = RoomRecall(temp, clock=lambda: NOW)
            ctx = await self.adapter.read(SOURCE)
            remember(store, ctx.room, ctx.as_messages(include_deleted=True))
            hits = store.search(ctx.room, query="Brisbane", before_ts=ctx.trigger.ts)
            self.assertEqual([r["text"] for r in hits], ["Venue is Brisbane"])
            recalled = [r["canonical_id"] for r in hits]
            verified = await self.adapter.read(SOURCE, source_ids=recalled)
            self.assertTrue(await self.adapter.recheck(verified, source_ids=recalled))
            other.update(revision=2, revision_us=(NOW - 42) * 1_000_000, text="", deleted=True)
            self.assertFalse(await self.adapter.recheck(verified, source_ids=recalled))
            refresh = await self.adapter.read(SOURCE)
            remember(store, ctx.room, refresh.as_messages(include_deleted=True))
            self.assertFalse(
                RoomRecall(temp, clock=lambda: NOW).search(
                    ctx.room, query="Brisbane", before_ts=ctx.trigger.ts
                )
            )

    async def test_invalid_ids_never_reach_the_backend(self):
        valid = f"chat:{GRANT.community_id}:{GRANT.channel_id}:{ROOT}"
        for source, recalled in (
            ("bad", ()),
            (SOURCE, [f"chat:other:{SOURCE}"]),
            (SOURCE, [valid, valid]),
            (SOURCE, [f"slack:T1:C1:{NOW}.000000"]),
            (SOURCE, [f"slack:T1:D1:{NOW}.000000"]),
            (SOURCE, [None]),
        ):
            with self.assertRaises(NativeUnavailable):
                await self.adapter.read(source, source_ids=recalled)
        self.transport.assert_not_awaited()

    async def test_top_level_fresh_message_uses_its_own_thread(self):
        trigger = self.data["messages"][0]
        trigger.update(parent_id=None, thread_id=SOURCE)
        self.data.update(thread_id=SOURCE, tagged=True)
        ctx = await self.adapter.read(SOURCE)
        self.assertEqual(ctx.as_messages()[-1]["thread_ts"], ctx.trigger.ts)
        self.assertFalse(ctx.reply_to_roo)
        self.assertEqual(ctx.as_messages()[0]["provenance"], "chat_channel")

    async def test_mirror_identity_deduplicates_only_verified_matching_rows(self):
        bridge = {
            "workspace_id": "T1",
            "channel_id": "C1",
            "ts": "1799999890.000000",
            "author_id": "3" * 64,
            "verified": True,
        }
        item = row("3" * 64, "3" * 64, "Wednesday", 110, origin="bridge", mirror=bridge)
        duplicate = {**item, "id": "4" * 64}
        self.data["messages"].extend((item, duplicate))
        ctx = await self.adapter.read(SOURCE)
        self.assertEqual(len(ctx.messages), 4)
        self.assertEqual(ctx.messages[1].canonical_id, "slack:T1:C1:1799999890.000000")
        duplicate["text"] = "Inconsistent"
        with self.assertRaises(NativeUnavailable):
            await self.adapter.read(SOURCE)
        self.data["messages"].pop()
        bridge["verified"] = False
        with self.assertRaises(NativeUnavailable):
            await self.adapter.read(SOURCE)
        self.data["messages"] = snapshot()["messages"]
        self.data["messages"][0].update(
            origin="bridge", mirror={**bridge, "verified": True, "author_id": "2" * 64}
        )
        with self.assertRaises(NativeUnavailable):
            await self.adapter.read(SOURCE)

    async def test_muted_revoked_expired_or_disabled_delivery_stops_before_post(self):
        ctx = await self.adapter.read(SOURCE)
        for change in (
            {"active": False},
            {"reply_permitted": False},
            {"snapshot": "7" * 64},
            {"expires_at": NOW},
            {"grant_generation": 2},
            {"delivery_owner": "slack"},
        ):
            with self.subTest(change=change), self.assertRaises(NativeUnavailable):
                self.transport.return_value = {**self.data, **change}
                await self.adapter.deliver(ctx, "Reply")
        readonly = NativeAdapter(replace(GRANT, allow_replies=False), self.transport, clock=lambda: NOW)
        self.transport.return_value = self.data
        with self.assertRaises(NativeUnavailable):
            await readonly.deliver(await readonly.read(SOURCE), "Reply")
        self.assertTrue(
            all(c.args[0] == "read_invocation_thread" for c in self.transport.await_args_list)
        )

    async def test_receipt_must_verify_the_exact_event_and_thread(self):
        ctx = await self.adapter.read(SOURCE)
        for change in (
            {"resource": "different"},
            {"accepted": 1},
            {"thread_id": "f" * 64},
            {"event_id": "6" * 64},
        ):
            with self.subTest(change=change), self.assertRaises(NativeUnavailable):
                self.transport.side_effect = [
                    self.data,
                    {**sent(), "receipt": {**sent()["receipt"], **change}},
                ]
                await self.adapter.deliver(ctx, "Reply")
        for status in ("pending", "unknown"):
            self.transport.side_effect = [self.data, {**sent(), "status": status, "receipt": None}]
            self.assertEqual((await self.adapter.deliver(ctx, "Reply")).status, status)

    async def test_no_retry_on_uncertain_delivery(self):
        ctx = await self.adapter.read(SOURCE)
        self.transport.reset_mock()
        self.transport.side_effect = [self.data, TimeoutError()]
        with self.assertRaises(NativeUnavailable):
            await self.adapter.deliver(ctx, "Reply")
        self.assertEqual(
            [c.args[0] for c in self.transport.await_args_list],
            ["read_invocation_thread", "reply_to_invocation"],
        )

    async def test_http_contract_checks_authority_again_then_posts_a_single_bound_reply(self):
        import httpx

        calls = []

        def handler(request):
            self.assertEqual(request.url.path, "/api/v1/integrations/bridge/roo/native/")
            self.assertEqual(request.headers["X-API-Key"], "synthetic")
            self.assertNotIn("Authorization", request.headers)
            payload = json.loads(request.content)
            calls.append(payload["tool"])
            args = payload["arguments"]
            self.assertEqual(args["resource"], GRANT.room)
            self.assertEqual(args["source_event_id"], SOURCE)
            if payload["tool"] == "read_invocation_thread":
                return httpx.Response(200, json=copy.deepcopy(self.data))
            self.assertEqual(
                (args["text"], args["thread_id"], args["snapshot"]),
                ("Reply", ROOT, self.data["snapshot"]),
            )
            self.assertTrue(args["idempotency_key"].startswith("roo:"))
            return httpx.Response(200, json=sent())

        service = NativeService(
            base_url="https://backend.invalid",
            credential="synthetic",
            transport=httpx.MockTransport(handler),
        )
        adapter = NativeAdapter(GRANT, service, clock=lambda: NOW)
        receipt = await adapter.deliver(await adapter.read(SOURCE), "Reply")
        self.assertEqual(receipt.status, "sent")
        self.assertEqual(
            calls, ["read_invocation_thread", "read_invocation_thread", "reply_to_invocation"]
        )

    async def test_redirects_and_oversized_responses_fail_closed(self):
        import httpx

        for response in (
            httpx.Response(302, headers={"location": "https://elsewhere.invalid/"}),
            httpx.Response(200, content=b" " * 262145),
        ):
            calls = []

            def handler(request):
                calls.append(request.url.host)
                return response

            service = NativeService(
                base_url="https://backend.invalid",
                credential="synthetic",
                transport=httpx.MockTransport(handler),
            )
            with self.assertRaises(NativeUnavailable):
                await NativeAdapter(GRANT, service, clock=lambda: NOW).read(SOURCE)
            self.assertEqual(calls, ["backend.invalid"])
