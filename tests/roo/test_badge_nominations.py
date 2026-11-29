"""`@Roo badge @person <id> for <reason>` committee nominations (badge build R2)."""
import asyncio
import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from roo import badge_nominations as nominations
from roo import main as runtime
from roo.badge_nominations import BadgeNomination, BadgeUsage, parse_command
from roo.clients.mlai_backend import MLAIBackendClient
from roo.config import Settings, get_settings
from roo.slack_security import get_slack_receipt_store

REASON = "welcomed five new members at the meetup"


def _backend_response(status, body):
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://backend.example.test"))


@pytest.fixture
def setup(tmp_path, monkeypatch):
    configured = Settings(
        _env_file=None, SLACK_BOT_TOKEN="xoxb-test", SLACK_SIGNING_SECRET="test-secret",
        OPENAI_API_KEY="test", MLAI_BACKEND_URL="https://backend.example.test",
        ROO_API_KEY="test-roo-key", SLACK_RECEIPTS_DB_PATH=str(tmp_path / "receipts.db"),
        BADGE_NOMINATIONS_ENABLED=True,
    )
    runtime.app.dependency_overrides[get_settings] = lambda: configured
    backend = AsyncMock(return_value=_backend_response(
        201, {"outcome": "proposed", "proposal_id": "5b0f7f0e-8a43-4d6e-9a1e-6f5c2f4f1c11"}
    ))
    monkeypatch.setattr(MLAIBackendClient, "_request", backend)
    monkeypatch.setattr(nominations, "get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr("roo.slack_client.get_channel_id", lambda name: None)
    private = Mock(return_value={"ok": True})
    monkeypatch.setattr(nominations, "post_ephemeral", private)
    public = Mock(side_effect=AssertionError("nominations never post publicly"))
    monkeypatch.setattr("roo.slack_client.post_message", public)
    forbidden = AsyncMock(side_effect=AssertionError("AI/normal routing must not run"))
    for name in ["_handle_app_mention_with_room_choice", "_handle_public_message_with_room_choice", "_handle_mention"]:
        monkeypatch.setattr(runtime, name, forbidden)
    monkeypatch.setattr(runtime, "get_agent", Mock(side_effect=AssertionError("AI must not run")))
    get_slack_receipt_store.cache_clear()
    yield configured, backend, private, forbidden
    runtime.app.dependency_overrides.clear()
    get_slack_receipt_store.cache_clear()


def event(**overrides):
    return {"type": "app_mention", "text": f"<@UBOT> badge <@UMEMBER> community.welcome for {REASON}",
            "channel": "C123", "user": "UCOMMITTEE", "ts": "123.456", **overrides}


def dm(**overrides):
    """The same command sent in a DM to Roo, the only place nominations are accepted."""
    return event(type="message", channel_type="im", channel="D123", **overrides)


async def send(data, *, event_id="Ev1"):
    body = json.dumps({"type": "event_callback", "team_id": "T123", "event_id": event_id, "event": data}).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(b"test-secret", b"v0:" + stamp.encode() + b":" + body, hashlib.sha256).hexdigest()
    headers = {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": "v0=" + sig,
               "Content-Type": "application/json"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app), base_url="http://test") as client:
        result = await client.post("/slack/events", content=body, headers=headers)
        await runtime.drain_slack_actions(timeout_seconds=3)
        return result


@pytest.mark.parametrize(
    "text, expected",
    [
        (f"<@UBOT> badge <@UMEMBER> community.welcome for {REASON}",
         BadgeNomination("UBOT", "UMEMBER", "community.welcome", REASON)),
        ("<@UBOT|roo>  badge <@UMEMBER|sam>  Event.Suggest  FOR  ran the\n  idea  ",
         BadgeNomination("UBOT", "UMEMBER", "event.suggest", "ran the idea")),
        ("<@UBOT> badge", BadgeUsage("UBOT")),
        ("<@UBOT> badge help", BadgeUsage("UBOT")),
        ("<@UBOT> badge <@UMEMBER> community.welcome", BadgeUsage("UBOT")),
        ("<@UBOT> badge <@UMEMBER> for being lovely", BadgeUsage("UBOT")),
        ("<@UBOT> badge sam community.welcome for x", BadgeUsage("UBOT")),
        ("<@UBOT> badges for me", None),
        ("<@UBOT> badge progress?", None),
        ("<@UBOT> badge ideas for the meetup", None),
        ("<@UBOT> what badge should I get?", None),
        ("please <@UBOT> badge <@UMEMBER> community.welcome for x", None),
        ("", None),
    ],
)
def test_parse_command(text, expected):
    assert parse_command(text) == expected


def test_dm_nomination_calls_backend_once_and_replies_privately(setup):
    _, backend, private, forbidden = setup
    first = asyncio.run(send(dm()))
    assert first.status_code == 503  # lease held until delivery completes
    assert asyncio.run(send(dm())).status_code == 200
    backend.assert_awaited_once()
    call = backend.call_args
    assert call.args == ("POST", "/api/v1/community-chat/volunteer/internal/badge-nominations/")
    payload = call.kwargs["json"]
    assert payload["nominator_slack_user_id"] == "UCOMMITTEE"
    assert payload["member_slack_user_id"] == "UMEMBER"
    assert payload["badge_id"] == "community.welcome"
    assert payload["reason"] == REASON
    assert payload["idempotency_key"] == nominations.nomination_idempotency_key(dm())
    assert call.kwargs["headers"] == {"X-API-Key": "test-roo-key"}
    private.assert_called_once()
    reply = private.call_args.kwargs
    assert reply["channel"] == "D123" and reply["user"] == "UCOMMITTEE"
    assert "nominated <@UMEMBER>" in reply["text"]
    # The reason is stored by the backend, never echoed into Slack.
    assert REASON not in reply["text"]
    forbidden.assert_not_called()


def test_channel_nomination_asks_for_a_dm_and_never_reaches_backend(setup):
    _, backend, private, forbidden = setup
    asyncio.run(send(event()))
    backend.assert_not_awaited()
    private.assert_called_once()
    reply = private.call_args.kwargs
    assert reply["channel"] == "C123" and reply["user"] == "UCOMMITTEE"
    assert "in a DM" in reply["text"] and "Nothing was nominated" in reply["text"]
    assert REASON not in reply["text"]
    forbidden.assert_not_called()


def test_thread_reply_stays_in_thread(setup):
    _, _, private, _ = setup
    asyncio.run(send(dm(thread_ts="100.001")))
    assert private.call_args.kwargs["thread_ts"] == "100.001"


@pytest.mark.parametrize(
    "status, body, expected",
    [
        (403, {"error": "not_permitted"}, "Only committee members and admins can nominate"),
        # Same reply as not_permitted, so a non-committee sender can't learn
        # whether another member has linked MLAI Chat.
        (404, {"error": "member_not_found"}, "Only committee members and admins can nominate"),
        (400, {"error": "not_confirm_badge"}, "isn't a badge people are nominated for"),
        (404, {"error": "unknown_badge"}, "I don't know a badge called `community.welcome`"),
        (200, {"outcome": "exists"}, "already has `community.welcome`"),
        (422, {"error": "ineligible"}, "can't receive"),
        (503, {}, "couldn't record that nomination"),
    ],
)
def test_backend_outcomes_map_to_private_replies(setup, status, body, expected):
    _, backend, private, _ = setup
    backend.return_value = _backend_response(status, body)
    asyncio.run(send(dm()))
    text = private.call_args.kwargs["text"]
    assert expected in text
    assert REASON not in text
    assert private.call_args.kwargs["user"] == "UCOMMITTEE"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("<@UBOT> badge help", "To nominate someone for a badge"),
        ("<@UBOT> badge <@UMEMBER> oops", "To nominate someone for a badge"),
        (f"<@UBOT> badge <@UCOMMITTEE> community.welcome for {REASON}", "can't nominate yourself"),
        ("<@UBOT> badge <@UMEMBER> community.welcome for " + "x" * 501, "3 to 500 characters"),
        ("<@UBOT> badge <@UMEMBER> community.welcome for <!channel>", "Please give a reason"),
        # The backend requires 3 to 500 characters after normalising whitespace.
        ("<@UBOT> badge <@UMEMBER> community.welcome for ok", "3 to 500 characters"),
    ],
)
def test_local_refusals_never_reach_backend(setup, text, expected):
    _, backend, private, _ = setup
    asyncio.run(send(dm(text=text)))
    backend.assert_not_awaited()
    assert expected in private.call_args.kwargs["text"]


def test_reason_has_slack_broadcast_and_mention_tokens_removed(setup):
    _, backend, _, _ = setup
    asyncio.run(send(dm(text="<@UBOT> badge <@UMEMBER> community.welcome for helping <!here> and <@UOTHER> out")))
    assert backend.call_args.kwargs["json"]["reason"] == "helping and out"


def test_backend_transport_failure_replies_privately(setup):
    _, backend, private, _ = setup
    backend.side_effect = httpx.ConnectError("down")
    asyncio.run(send(dm()))
    assert "nothing was nominated" in private.call_args.kwargs["text"]


def test_mention_of_another_bot_is_ignored_and_keeps_normal_routing(setup):
    _, backend, private, forbidden = setup
    forbidden.side_effect = None
    asyncio.run(send(dm(text=f"<@UOTHERBOT> badge <@UMEMBER> community.welcome for {REASON}")))
    backend.assert_not_awaited()
    private.assert_not_called()
    forbidden.assert_awaited_once()


def test_leading_mention_of_someone_else_keeps_normal_routing(setup):
    _, backend, private, forbidden = setup
    forbidden.side_effect = None
    asyncio.run(send(event(text=f"<@USAM> badge ideas? cc <@UBOT> community.welcome for {REASON}")))
    backend.assert_not_awaited()
    private.assert_not_called()
    forbidden.assert_awaited_once()


def test_badge_question_keeps_normal_routing(setup):
    _, backend, private, forbidden = setup
    forbidden.side_effect = None
    asyncio.run(send(event(text="<@UBOT> badge progress?")))
    backend.assert_not_awaited()
    private.assert_not_called()
    forbidden.assert_awaited_once()


def test_flag_off_leaves_normal_routing_untouched(setup):
    configured, backend, private, forbidden = setup
    disabled = configured.model_copy(update={"BADGE_NOMINATIONS_ENABLED": False})
    runtime.app.dependency_overrides[get_settings] = lambda: disabled
    forbidden.side_effect = None
    asyncio.run(send(event()))
    backend.assert_not_awaited()
    private.assert_not_called()
    forbidden.assert_awaited_once()


def test_channel_message_copy_is_not_handled_twice(setup):
    _, backend, private, _ = setup
    asyncio.run(send(event(type="message", channel_type="channel")))
    backend.assert_not_awaited()
    private.assert_not_called()


def test_nominations_require_public_surface():
    base = dict(_env_file=None, SLACK_BOT_TOKEN="x", SLACK_SIGNING_SECRET="x", OPENAI_API_KEY="x")
    with pytest.raises(ValueError):
        Settings(**base, BADGE_NOMINATIONS_ENABLED=True)  # no backend configured
