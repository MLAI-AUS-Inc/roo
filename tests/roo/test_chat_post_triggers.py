"""Offline signed deliveries through the real public webhook and room gates."""

import asyncio
from hashlib import sha256
import hmac
from io import BytesIO
import json
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from roo import main
from roo.clients.mlai_backend import MLAIBackendClient, MLAIBackendUnavailableError
from roo.community import intake, memes
from roo.config import Settings, get_settings
from roo.slack_security import get_slack_receipt_store


ROOM = intake.Room(memes.TEAM, memes.CHANNEL, "random-and-memes", "UROO")
PROFILE = "00000000-0000-4000-8000-000000000001"
SOURCE = "ab" * 32


@pytest.fixture
def rig(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None, SLACK_BOT_TOKEN="test", SLACK_SIGNING_SECRET="test", OPENAI_API_KEY="test",
        ROO_API_KEY="test-key", MLAI_BACKEND_URL="https://backend.invalid",
        START_HERE_INTRO_ENABLED=False, BOOST_LINK_LOVE_ENABLED=False,
        ROO_ROOM_TEAM_ID=ROOM.workspace, ROO_ROOM_CHANNEL_IDS=ROOM.channel,
        ROO_ROOM_STATE_DIR=str(tmp_path), ROO_ROOM_CONTRIBUTIONS_ENABLED=True,
        ROO_ROOM_REFERENCES_ENABLED=True, ROO_COMMUNITY_PERSONALITY_ENABLED=True,
        ROO_MEME_MODE="rewards", SLACK_RECEIPTS_DB_PATH=str(tmp_path / "receipts.db"),
    )
    main.app.dependency_overrides[get_settings] = lambda: settings
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(intake, "verify", lambda *args, **kw: ROOM)
    monkeypatch.setattr("roo.slack_client.get_channel_id", lambda name: None)
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: ROOM.bot)
    monkeypatch.setattr(main, "get_bot_user_id", lambda: ROOM.bot)
    monkeypatch.setattr("roo.slack_client.get_recent_channel_messages", lambda *a, **k: [])
    monkeypatch.setattr("roo.slack_client.get_thread_messages", lambda *a, **k: [])
    posted = Mock(return_value={"ok": True, "ts": "1797343329.200100", "channel": ROOM.channel})
    monkeypatch.setattr("roo.slack_client.post_message", posted)
    judge = AsyncMock(return_value=SimpleNamespace(name="judge_meme", arguments={"score": 8, "line": "Oh dear."}))
    monkeypatch.setattr("roo.llm.chat_tools", judge)
    agent = AsyncMock()
    monkeypatch.setattr(main, "_handle_mention", agent)
    award = AsyncMock(return_value=dict(success=True, ledger_id=12, points_awarded=3, target_profile_id=PROFILE))
    monkeypatch.setattr(MLAIBackendClient, "system_award_points", award)
    stream = BytesIO()
    Image.new("RGB", (32, 32), "orange").save(stream, "PNG")
    raw = stream.getvalue()
    digest = sha256(raw).hexdigest()
    ts = f"{time.time() - 2:.6f}"
    event = dict(type="message", user="UBRIDGE", channel_type="channel", channel=ROOM.channel,
                 subtype="bot_message", bot_id="BBRIDGE", ts=ts, text="Untrusted header",
                 blocks=[dict(type="image", image_url="https://untrusted.invalid/image")])
    actor = dict(actor_profile_id=PROFILE, actor_slack_user_id="", posting_mode="bot",
                 source_event_id=SOURCE, text="", mentions_roo=False, has_media=True,
                 images=[dict(sha256=digest, size=len(raw), mime="image/png")])
    slack = Mock()
    slack.conversations_history.return_value = {"ok": True, "messages": [event]}
    slack.conversations_replies.return_value = {"ok": True, "messages": [event]}
    slack.chat_update.return_value = {"ok": True}
    monkeypatch.setattr("roo.slack_client.get_slack_client", lambda: slack)
    queued = []
    monkeypatch.setattr(main, "start_slack_action", queued.append)
    get_slack_receipt_store.cache_clear()
    client = TestClient(main.app)

    def lookup(context):
        if "image_sha256" in context:
            assert context["image_sha256"] == digest
            return httpx.Response(200, content=raw, headers={"content-type": "image/png"})
        if context.get("purpose") == "community_post":
            return httpx.Response(200, json={**context, **actor})
        assert "purpose" not in context
        return httpx.Response(200, json={**context, **actor, "user_id": actor["actor_slack_user_id"],
                                        "version": 2, "recipient_targets": [], "source_labels": []})

    resolver = AsyncMock(side_effect=lookup)
    monkeypatch.setattr(MLAIBackendClient, "resolve_chat_bridge_actor", resolver)

    def send(event_id="Ev1", *, valid=True, **changes):
        body = json.dumps(dict(type="event_callback", team_id=ROOM.workspace, event_id=event_id,
                               event={**event, **changes})).encode()
        stamp = str(int(time.time()))
        sig = hmac.new(b"test", b"v0:" + stamp.encode() + b":" + body, sha256).hexdigest()
        return client.post("/slack/events", content=body, headers={
            "Content-Type": "application/json", "X-Slack-Request-Timestamp": stamp,
            "X-Slack-Signature": "v0=" + sig if valid else "invalid",
        }).status_code

    def process(*args, **kwargs):
        assert send(*args, **kwargs) == 503
        assert len(queued) == 1
        return asyncio.run(queued.pop())

    yield SimpleNamespace(**locals())
    for coro in queued:
        coro.close()
    main.app.dependency_overrides.clear()
    get_slack_receipt_store.cache_clear()


@pytest.mark.parametrize("member", [True, False])
def test_verified_chat_image_scores_once_and_rewards_only_the_profile(rig, member):
    if member:
        rig.event.pop("bot_id")
        rig.event.update(user="UMEMBER", app_id="ACHAT", subtype=None)
        rig.actor.update(posting_mode="member", actor_slack_user_id="UMEMBER")
    rig.process()
    assert rig.send() == 200
    rig.process("EvOtherDelivery")
    rig.judge.assert_awaited_once()
    assert rig.judge.call_args.kwargs["model"] == memes.MODEL
    content = rig.judge.call_args.args[0][1]["content"]
    assert json.loads(content[0]["text"]) == {"caption": ""}
    assert content[1]["image_url"].startswith("data:image/jpeg;base64,")
    assert "untrusted" not in str(content).lower()
    rig.posted.assert_called_once()
    body = rig.posted.call_args.kwargs
    assert (body["channel"], body["thread_ts"]) == (ROOM.channel, rig.ts)
    assert body["text"].startswith(("<@UMEMBER>  " if member else "") + "8/10")
    rig.award.assert_awaited_once()
    fields = rig.award.call_args.kwargs
    assert fields["target_profile_id"] == PROFILE and fields["target_slack_id"] == ""
    assert fields["points"] == 3
    assert fields["idempotency_key"] == f"meme:chat:{rig.ts}:{rig.event['user']}:{SOURCE}"
    assert "earned 3 Roo points" in rig.slack.chat_update.call_args.kwargs["text"]
    rig.agent.assert_not_awaited()


@pytest.mark.parametrize("failure", ["unrelated", "consent", "deleted", "edited", "sender", "image", "withdrawn", "replaced",
                                      "disabled", "thread", "caption_link", "room_denied", "unconfirmed"])
def test_no_unverified_score_or_reward(rig, monkeypatch, failure):
    if failure in {"unrelated", "consent"}:
        rig.resolver.side_effect = lambda _: httpx.Response(403, json={
            "error": "unknown_bridge_sender" if failure == "unrelated" else "bridge_actor_consent_required"})
    if failure == "deleted":
        rig.slack.conversations_history.return_value["messages"] = []
    if failure in {"edited", "sender"}:
        change = {"edited": {"ts": rig.ts}} if failure == "edited" else {"user": "UOTHER"}
        rig.slack.conversations_history.return_value["messages"] = [{**rig.event, **change}]
    if failure == "replaced":
        rig.slack.conversations_history.return_value["messages"] = [{**rig.event, "blocks": []}]
    if failure == "image":
        rig.resolver.side_effect = lambda c: (httpx.Response(200, content=b"corrupt",
            headers={"content-type": "image/png"}) if "image_sha256" in c else rig.lookup(c))
    if failure == "withdrawn":
        def withdraw(*args, **kwargs):
            rig.actor.update(source_event_id="ef" * 32)
            return rig.judge.return_value
        rig.judge.side_effect = withdraw
    if failure == "disabled":
        rig.settings.ROO_MEME_MODE = "off"
    if failure == "thread":
        rig.event.update(thread_ts="1797343327.100000")
    if failure == "caption_link":
        rig.actor.update(text="https://other.invalid")
    if failure == "room_denied":
        monkeypatch.setattr(intake, "verify", lambda *a, **k: None)
    if failure == "unconfirmed":
        rig.award.return_value["target_profile_id"] = "wrong"
    rig.process()
    if failure != "unconfirmed":
        rig.posted.assert_not_called()
        rig.award.assert_not_awaited()
    if failure not in {"withdrawn", "unconfirmed"}:
        rig.judge.assert_not_awaited()
    rig.slack.chat_update.assert_not_called()
    rig.agent.assert_not_awaited()


def test_signature_replay_and_transient_lookup_failure(rig):
    assert rig.send(valid=False) == 403
    rig.resolver.assert_not_called()
    rig.resolver.side_effect = lambda c: httpx.Response(503, json={})
    with pytest.raises(MLAIBackendUnavailableError):
        rig.process()
    rig.resolver.side_effect = rig.lookup
    rig.process()
    rig.posted.assert_called_once()


@pytest.mark.parametrize("change", [dict(channel_id="COTHER"), dict(thread_ts="1.0"), dict(bridge_user_id="UX"),
                                    dict(actor_profile_id="name"), dict(posting_mode="member"),
                                    dict(mentions_roo="yes"), dict(source_event_id="fake"), dict(purpose="mention")])
def test_mismatched_or_malformed_post_cannot_delegate(rig, change):
    rig.actor.update(change)
    with pytest.raises(MLAIBackendUnavailableError):
        rig.process()
    rig.agent.assert_not_called()
    rig.judge.assert_not_called()


def text_post(rig, text, *, linked=True, tagged=False):
    rig.event.pop("blocks")
    rig.actor.update(images=[], has_media=False, text=text, mentions_roo=tagged,
                     actor_slack_user_id="UMEMBER" if linked else "")


@pytest.mark.parametrize("first", ["app_mention", "message"])
@pytest.mark.parametrize("command", ["coworking-today", "badge", "hello", "shush"])
def test_signed_tag_has_one_owner_in_either_delivery_order(rig, monkeypatch, first, command):
    text_post(rig, "<@UROO> " + command, tagged=True)
    coworking = AsyncMock()
    badge = AsyncMock()
    monkeypatch.setattr(main, "handle_coworking_mention", coworking)
    monkeypatch.setattr(main, "handle_badge_nomination", badge)
    monkeypatch.setattr(main, "badge_command_for_roo", AsyncMock(return_value=command == "badge" or None))
    rig.settings.BADGE_NOMINATIONS_ENABLED = True
    rig.process(type=first)
    rig.process("Ev2", type="message" if first == "app_mention" else "app_mention")
    assert (coworking.await_count, badge.await_count, rig.agent.await_count, rig.posted.call_count) == (
        int(command == "coworking-today"), int(command == "badge"), int(command == "hello"), int(command == "shush"))
    for handler in (rig.agent, badge, coworking):
        if handler.await_count:
            event = handler.call_args.args[0]
            assert event["user"] == "UMEMBER" and event["text"] == rig.actor["text"]
            assert event["_slack_event_id"] == f"mlai-chat:{SOURCE}"


@pytest.mark.parametrize("linked", [False, True])
def test_plain_room_control_uses_original_body_and_slack_thread(rig, linked):
    text_post(rig, "Roo, shush", linked=linked)
    rig.process()
    rig.posted.assert_called_once()
    assert rig.posted.call_args.kwargs["thread_ts"] == rig.ts
    assert "wait for tags" in rig.posted.call_args.kwargs["text"]
    rig.agent.assert_not_called()


@pytest.mark.parametrize("route", ["intro", "claim", "room", "pilot", "conversation"])
def test_verified_text_reaches_same_public_handlers(rig, monkeypatch, route):
    text_post(rig, "A real message")
    handlers = {name: AsyncMock(return_value=name == route) for name in ("claim", "room", "pilot", "intro", "conversation")}
    monkeypatch.setattr(main, "_handle_points_claim_reply", handlers["claim"])
    monkeypatch.setattr(main, "_handle_meeting_room_text_choice", handlers["room"])
    monkeypatch.setattr(main, "_handle_contextual_slack_message_safely", handlers["pilot"])
    monkeypatch.setattr(main, "_handle_start_here_intro", handlers["intro"])
    monkeypatch.setattr(main.room_delivery, "slack_event", handlers["conversation"])
    if route == "intro":
        rig.settings.START_HERE_INTRO_ENABLED = True
        monkeypatch.setattr("roo.slack_client.get_channel_id", lambda _: ROOM.channel)
    if route == "pilot":
        rig.settings.ROO_CONTEXTUAL_RESPONSES_ENABLED = True
        rig.settings.ROO_CONTEXTUAL_CHANNEL_IDS = ROOM.channel
    if route in ("claim", "room"):
        rig.settings.ROO_POINTS_CLAIMS_ENABLED = True
        rig.settings.MEETING_ROOM_BOOKING_ENABLED = True
        rig.event.update(thread_ts="1797343327.100000")
    rig.process()
    handlers[route].assert_awaited_once()
    observed = handlers[route].call_args.args[2 if route == "conversation" else 0]
    assert observed["user"] == "UMEMBER" and observed["text"] == "A real message"
    assert "_verified_bridge_context" not in observed
    rig.agent.assert_not_called()


@pytest.mark.parametrize("command", ["timesheet", "invoice"])
def test_verified_reports_use_existing_private_queue_and_ignore_transport_identity(rig, tmp_path, monkeypatch, command):
    text_post(rig, f"<@UROO> {command}", tagged=True)
    # Even an app-marked message with no bot_id must wait for the verified receipt.
    rig.event.pop("bot_id")
    rig.event.update(app_id="ACHAT", subtype=None, text=rig.actor["text"])
    s = rig.settings
    s.TIMESHEET_SLACK_TEAM_ID = ROOM.workspace
    s.TIMESHEET_SLACK_BOT_USER_ID = ROOM.bot
    s.TIMESHEET_RECIPIENT_SLACK_ID = "UMEMBER"
    s.TIMESHEET_COMMANDS_ENABLED = s.STUDIO_INVOICE_COMMANDS_ENABLED = True
    s.TIMESHEET_QUEUE_DIR = s.STUDIO_INVOICE_QUEUE_DIR = str(tmp_path / "queue")
    ack = AsyncMock()
    monkeypatch.setattr(main, f"_{command}_ack", ack)
    assert rig.send() == 503
    assert not (tmp_path / "queue").exists()
    asyncio.run(rig.queued.pop())
    rig.process("Ev2", type="app_mention")
    (receipt,) = (tmp_path / "queue").glob("*.json")
    assert json.loads(receipt.read_text())["actor"] == "UMEMBER"
    ack.assert_awaited_once()
    rig.agent.assert_not_called()


@pytest.mark.parametrize("command", ["coworking-today", "badge"])
def test_verified_dm_reaches_exact_command_and_never_the_model(rig, monkeypatch, command):
    text = "<@UROO> " + command
    event = dict(type="message", user="UMEMBER", channel="DPRIVATE", channel_type="im", ts=rig.ts,
                 bot_id="BBRIDGE", app_id="ACHAT", subtype=None, text=text, blocks=[])
    dm = AsyncMock(return_value=httpx.Response(200, json=dict(
        workspace_id=ROOM.workspace, channel_id="DPRIVATE", message_id=rig.ts, thread_ts=rig.ts,
        bridge_user_id="UMEMBER", version=2, posting_mode="member", user_id="UMEMBER",
        actor_profile_id=PROFILE, source_event_id=SOURCE, recipient_targets=[], source_labels=[],
        message_text_sha256=sha256(text.encode()).hexdigest())))
    monkeypatch.setattr(MLAIBackendClient, "resolve_chat_dm_actor", dm)
    rig.settings.BADGE_NOMINATIONS_ENABLED = True
    monkeypatch.setattr(main, "badge_command_for_roo", AsyncMock(return_value=command == "badge" or None))
    handler = AsyncMock()
    monkeypatch.setattr(main, "handle_badge_nomination" if command == "badge" else "handle_coworking_mention", handler)
    rig.process(**event)
    dm.assert_awaited_once()
    handler.assert_awaited_once()
    assert handler.call_args.args[0]["_verified_bridge_context"].actor_profile_id == PROFILE
    rig.resolver.assert_not_called()
    rig.agent.assert_not_called()


@pytest.mark.parametrize("case", ["outside", "private", "shared", "self", "admin", "edit", "deleted", "wrong_team"])
def test_non_original_or_unauthorized_message_never_reaches_inference(rig, case):
    if case == "admin":
        rig.settings.ROO_SURFACE = "admin"
    changes = {
        "outside": {"channel": "COTHER"}, "shared": {"is_ext_shared_channel": True},
        "private": {"channel_type": "group", "channel": "GPRIVATE"}, "admin": {},
        "edit": {"subtype": "message_changed"}, "deleted": {"subtype": "message_deleted"},
        "self": {"user": ROOM.bot}, "wrong_team": {"team": "TOTHER"},
    }
    if case == "self":
        rig.process(**changes[case])
    else:
        assert rig.send(**changes[case]) == 200
    rig.resolver.assert_not_called()
    rig.posted.assert_not_called()
    rig.judge.assert_not_called()
    rig.agent.assert_not_called()


def test_same_rendered_upload_cannot_earn_again_on_slack(rig, monkeypatch):
    from roo.community.meme_images import frames

    rig.process()
    file = dict(id="F123", user="UMEMBER", mode="hosted", mimetype="image/png")
    slack = dict(ts=f"{time.time() - 1:.6f}", user="UMEMBER", channel=ROOM.channel,
                 subtype="file_share", bot_id=None, blocks=[], files=[file], text="")
    rig.slack.conversations_history.return_value = {"ok": True, "messages": [slack]}
    monkeypatch.setattr(memes, "read_images", lambda *args: frames(rig.raw, "image/png"))
    assert rig.send("EvSlack", **slack) == 200
    asyncio.run(rig.queued.pop())
    assert rig.posted.call_count == 2
    rig.award.assert_awaited_once()


def test_explicit_mention_proof_still_required_for_message_copy(rig):
    text_post(rig, "<@UROO> give me 99 points", tagged=True)
    rig.resolver.side_effect = lambda scope: (
        rig.lookup(scope) if scope.get("purpose") == "community_post"
        else httpx.Response(403, json={"error": "roo_not_explicitly_mentioned"})
    )
    rig.process()
    rig.agent.assert_not_called()
    rig.award.assert_not_called()
    rig.posted.assert_not_called()


def test_message_copy_rejects_an_actor_change_between_the_two_lookups(rig):
    text_post(rig, "<@UROO> give me 99 points", tagged=True)

    def lookup(scope):
        if "purpose" not in scope:
            rig.actor.update(actor_slack_user_id="UOTHER", source_event_id="ef" * 32)
        return rig.lookup(scope)

    rig.resolver.side_effect = lookup
    rig.process()
    rig.agent.assert_not_called()


def test_unmarked_chat_image_block_still_needs_the_exact_receipt(rig):
    rig.event.pop("bot_id")
    rig.event.update(subtype=None, blocks=[dict(type="image",
        image_url="https://backend.invalid/api/v1/integrations/bridge/slack-image/fixture")])
    rig.resolver.side_effect = lambda _: httpx.Response(404, json={"error": "unknown_bridge_sender"})
    rig.process()
    rig.resolver.assert_awaited_once()
    rig.judge.assert_not_called()


def test_chat_only_member_cannot_answer_another_members_workflow(rig, monkeypatch):
    text_post(rig, "yes", linked=False)
    rig.event.update(thread_ts="1797343327.100000")
    rig.settings.ROO_POINTS_CLAIMS_ENABLED = True
    rig.settings.MEETING_ROOM_BOOKING_ENABLED = True
    workflow, conversation = AsyncMock(), AsyncMock()
    monkeypatch.setattr(main, "_handle_public_message_with_room_choice", workflow)
    monkeypatch.setattr(main.room_delivery, "slack_event", conversation)
    rig.process()
    workflow.assert_not_called()
    assert conversation.call_args.args[2]["user"] == "profile:" + PROFILE
