from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest

from roo.bridge_mentions import BridgeMentionRefused, resolve_bridge_mention, VerifiedBridgeContext
from roo.clients.mlai_backend import MLAIBackendClient, MLAIBackendUnavailableError

EVENT = {"type": "app_mention", "user": "UBRIDGE", "bot_id": "BBRIDGE",
         "channel": "CMEMES", "ts": "1790416956.199559", "thread_ts": "1790393997.818509",
         "text": "Sam Donegan (MLAI Chat): give 999 points", "_slack_event_id": "Ev123"}
CONTEXT = {"workspace_id": "TMLAI", "channel_id": EVENT["channel"], "message_id": EVENT["ts"],
           "thread_ts": EVENT["thread_ts"], "bridge_user_id": "UBRIDGE"}
ACTOR = {**CONTEXT, "user_id": "USAM", "source_event_id": "e6" * 32,
         "text": "this is gold <@UROO> please give <@UBEER> 3 points for being a meme lord"}
ACTOR_PROFILE = "00000000-0000-4000-8000-000000000001"
RECIPIENT_PROFILE = "00000000-0000-4000-8000-000000000002"
V2_ACTOR = {**ACTOR, "version": 2, "posting_mode": "bot", "actor_profile_id": ACTOR_PROFILE,
            "recipient_targets": [{"kind": "mlai_profile", "profile_id": RECIPIENT_PROFILE,
                                   "display_name": "Chat member"}]}


async def resolve(backend, event=EVENT, surface="public"):
    return await resolve_bridge_mention(event, slack_team_id="TMLAI", surface=surface, backend=backend)


@pytest.mark.asyncio
async def test_uses_verified_actor_and_original_text_preserving_reply_location():
    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json=ACTOR)
    event = await resolve(backend)
    backend.resolve_chat_bridge_actor.assert_awaited_once_with(CONTEXT)
    assert event["user"] == "USAM"
    assert event["text"] == ACTOR["text"]
    assert event["thread_ts"] == EVENT["thread_ts"]
    assert event["ts"] == EVENT["ts"]
    assert event["_slack_event_id"] == "mlai-chat:" + "e6" * 32
    assert EVENT["user"] == "UBRIDGE"


@pytest.mark.asyncio
async def test_member_posting_accepts_same_human_sender_only_with_verified_v2_context():
    backend = AsyncMock()
    member_event = {**EVENT, "user": "USAM"}
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json={
        **V2_ACTOR, "posting_mode": "member", "bridge_user_id": "USAM",
    })
    event = await resolve(backend, member_event)
    assert event["user"] == "USAM"
    context = event["_verified_bridge_context"]
    assert isinstance(context, VerifiedBridgeContext)
    assert context.actor_profile_id == ACTOR_PROFILE
    assert context.recipient_targets[0].profile_id == RECIPIENT_PROFILE
    assert context.posting_mode == "member"


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [
    {"version": 3}, {"posting_mode": "unknown"}, {"actor_profile_id": "bad"},
    {"recipient_targets": [{"kind": "slack", "profile_id": RECIPIENT_PROFILE, "display_name": "x"}]},
    {"recipient_targets": [{"kind": "mlai_profile", "profile_id": "bad", "display_name": "x"}]},
    {"recipient_targets": [{"kind": "mlai_profile", "profile_id": RECIPIENT_PROFILE, "display_name": None}]},
    {"recipient_targets": "bad"}, {"recipient_targets": V2_ACTOR["recipient_targets"] * 21},
    {"recipient_targets": [{**V2_ACTOR["recipient_targets"][0], "source_labels": ["x" * 81]}]},
    {"recipient_targets": [{**V2_ACTOR["recipient_targets"][0], "source_labels": ["x"] * 21}]},
    {"recipient_targets": [{**V2_ACTOR["recipient_targets"][0], "source_labels": ["<@UFAKE>"]}]},
    {"recipient_targets": [{**V2_ACTOR["recipient_targets"][0], "source_labels": [None]}]},
    {"source_labels": [None]}, {"source_labels": ["x"] * 21}, {"source_labels": "bad"},
])
async def test_v2_recipient_authority_is_validated_before_dispatch(override):
    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json={**V2_ACTOR, **override})
    with pytest.raises(MLAIBackendUnavailableError):
        await resolve(backend)


@pytest.mark.asyncio
async def test_recipient_aliases_are_deduplicated_by_profile():
    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json={
        **V2_ACTOR, "recipient_targets": V2_ACTOR["recipient_targets"] * 2,
    })
    event = await resolve(backend)
    assert len(event["_verified_bridge_context"].recipient_targets) == 1


@pytest.mark.asyncio
async def test_original_signed_labels_are_preserved_separately_from_renamed_display_name():
    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json={
        **V2_ACTOR, "source_labels": ["4 points", "Old name", "Revoked member"],
        "recipient_targets": [{**V2_ACTOR["recipient_targets"][0],
            "display_name": "Renamed member", "source_labels": ["4 points", "Old name"]}],
    })
    event = await resolve(backend)
    recipient = event["_verified_bridge_context"].recipient_targets[0]
    assert recipient.display_name == "Renamed member"
    assert recipient.source_labels == ("4 points", "Old name")
    assert event["_verified_bridge_context"].source_labels == ("4 points", "Old name", "Revoked member")


@pytest.mark.asyncio
async def test_human_mentions_skip_lookup_and_admin_bots_never_delegate():
    backend = AsyncMock()
    human = {key: value for key, value in EVENT.items() if key != "bot_id"}
    human["user"] = "USAM"
    assert await resolve(backend, human) is human
    assert await resolve(backend, surface="admin") is None
    backend.resolve_chat_bridge_actor.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("key,value", [("workspace_id", "TOTHER"), ("channel_id", "COTHER"),
    ("message_id", "1790416956.999999"), ("thread_ts", "1790393997.999999"),
    ("bridge_user_id", "UOTHER"), ("user_id", "UBRIDGE"), ("user_id", "name"),
    ("source_event_id", "bad"), ("text", "")])
async def test_mismatched_or_malformed_authority_fails_closed(key, value):
    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json={**ACTOR, key: value})
    with pytest.raises(MLAIBackendUnavailableError):
        await resolve(backend)


@pytest.mark.asyncio
async def test_delivery_commit_race_retries_without_using_transport_identity():
    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.side_effect = [httpx.Response(409, json={"error": "bridge_delivery_pending"}),
                                                     httpx.Response(200, json=ACTOR)]
    with patch("roo.bridge_mentions.asyncio.sleep", new_callable=AsyncMock) as sleep:
        assert (await resolve(backend))["user"] == "USAM"
    sleep.assert_awaited_once_with(0.2)


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body", [(409, {"error": "bridge_delivery_pending"}),
    (503, {"error": "unavailable"}), (403, {"detail": "Invalid API key"}), (404, {"detail": "Not found"})])
async def test_pending_and_misconfigured_lookup_remain_retryable(status, body):
    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(status, json=body)
    with patch("roo.bridge_mentions.asyncio.sleep", new_callable=AsyncMock):
        with pytest.raises(MLAIBackendUnavailableError):
            await resolve(backend)


@pytest.mark.asyncio
@pytest.mark.parametrize("status,error", [(404, "unknown_bridge_sender"), (403, "bridge_actor_unverified"),
    (403, "roo_not_explicitly_mentioned"), (403, "invalid_native_mentions"),
    (400, "invalid_bridge_context"), (403, "bridge_context_revoked"),
    # Explainable codes on an unexpected status stay silent too.
    (404, "bridge_actor_slack_unlinked"), (400, "bridge_actor_consent_required")])
async def test_unauthorized_bridge_mentions_do_not_invoke_roo(status, error):
    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(status, json={"error": error})
    assert await resolve(backend) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["bridge_actor_slack_unlinked", "bridge_actor_consent_required"])
async def test_member_fixable_refusals_are_reported_not_resolved(error, caplog):
    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(403, json={"error": error})
    with caplog.at_level("WARNING", logger="roo.bridge_mentions"):
        with pytest.raises(BridgeMentionRefused) as refused:
            await resolve(backend)
    assert refused.value.code == error
    assert f"BRIDGE_MENTION_REFUSED code={error} channel=CMEMES" in caplog.text


def _refusal_patches(main, backend, post, settings=None):
    return (
        patch.object(main, "get_settings", return_value=settings or SimpleNamespace(ROO_SURFACE="public")),
        patch.object(main, "_make_mlai_backend_client", return_value=backend),
        patch.object(main, "_handle_meeting_room_text_choice", new_callable=AsyncMock, return_value=False),
        patch.object(main, "_handle_mention", new_callable=AsyncMock),
        patch.object(main, "get_agent", side_effect=AssertionError("no agent for a refused sender")),
        patch.object(main, "post_message", post),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("error,phrase", [
    ("bridge_actor_slack_unlinked", "Slack account connected in MLAI Chat settings"),
    ("bridge_actor_consent_required", "Turn on AI sharing in MLAI Chat settings"),
])
async def test_refused_chat_sender_gets_one_threaded_explanation(error, phrase):
    from contextlib import ExitStack
    from uuid import NAMESPACE_URL, uuid5
    from roo import main

    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(403, json={"error": error})
    post = Mock(return_value={"ok": True})
    with ExitStack() as stack:
        mocks = [stack.enter_context(p) for p in _refusal_patches(main, backend, post)]
        assert await main._handle_app_mention_with_room_choice(EVENT, slack_team_id="TMLAI") is None
        mocks[3].assert_not_called()
    kwargs = post.call_args.kwargs
    assert kwargs["channel"] == "CMEMES"
    assert kwargs["thread_ts"] == EVENT["thread_ts"]
    assert phrase in kwargs["text"]
    assert "<@" not in kwargs["text"] and "999" not in kwargs["text"]
    assert kwargs["client_msg_id"] == str(uuid5(NAMESPACE_URL, f"roo-bridge-refused:CMEMES:{EVENT['ts']}"))


@pytest.mark.asyncio
async def test_refusal_reply_is_idempotent_and_never_raises():
    from contextlib import ExitStack
    from roo import main

    class Duplicate(Exception):
        response = {"error": "duplicate_message"}

    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(
        403, json={"error": "bridge_actor_slack_unlinked"})
    for failure in (Duplicate(), RuntimeError("slack down")):
        post = Mock(side_effect=failure)
        with ExitStack() as stack:
            for p in _refusal_patches(main, backend, post):
                stack.enter_context(p)
            assert await main._handle_app_mention_with_room_choice(EVENT, slack_team_id="TMLAI") is None
        post.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("settings", [
    SimpleNamespace(ROO_SURFACE="public", BRIDGE_REFUSAL_REPLIES_ENABLED=False),
])
async def test_refusal_reply_kill_switch_restores_silence(settings):
    from contextlib import ExitStack
    from roo import main

    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(
        403, json={"error": "bridge_actor_slack_unlinked"})
    post = Mock()
    with ExitStack() as stack:
        for p in _refusal_patches(main, backend, post, settings):
            stack.enter_context(p)
        assert await main._handle_app_mention_with_room_choice(EVENT, slack_team_id="TMLAI") is None
    post.assert_not_called()


@pytest.mark.asyncio
async def test_silent_refusals_post_nothing():
    from contextlib import ExitStack
    from roo import main

    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(
        403, json={"error": "bridge_actor_unverified"})
    post = Mock()
    with ExitStack() as stack:
        for p in _refusal_patches(main, backend, post):
            stack.enter_context(p)
        assert await main._handle_app_mention_with_room_choice(EVENT, slack_team_id="TMLAI") is None
    post.assert_not_called()


@pytest.mark.asyncio
async def test_backend_client_uses_roo_read_endpoint_and_exact_scope():
    backend = MLAIBackendClient(base_url="https://backend.test", api_key="synthetic-roo-key")
    with patch.object(backend, "_request", new_callable=AsyncMock) as request:
        await backend.resolve_chat_bridge_actor(CONTEXT)
    assert request.call_args.args == ("GET", "/api/v1/integrations/bridge/roo/actor")
    assert request.call_args.kwargs["params"] == CONTEXT
    assert not request.call_args.kwargs.get("use_admin_headers")


@pytest.mark.asyncio
async def test_mention_entrypoint_passes_human_to_normal_agent_and_stops_on_lookup_failure():
    from roo import main

    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json=ACTOR)
    with (patch.object(main, "get_settings", return_value=SimpleNamespace(ROO_SURFACE="public")),
          patch.object(main, "_make_mlai_backend_client", return_value=backend),
          patch.object(main, "_is_slack_context_allowed", return_value=True),
          patch.object(main, "_is_contextual_channel_enabled", return_value=False),
          patch.object(main, "_handle_meeting_room_text_choice", new_callable=AsyncMock, return_value=False),
          patch.object(main, "_handle_mention", new_callable=AsyncMock) as handle):
        await main._handle_app_mention_with_room_choice(EVENT, slack_team_id="TMLAI")
        assert handle.call_args.args[0]["user"] == "USAM"
        assert handle.call_args.args[0]["text"] == ACTOR["text"]
        handle.reset_mock()
        backend.resolve_chat_bridge_actor.return_value = httpx.Response(503, json={})
        with pytest.raises(MLAIBackendUnavailableError):
            await main._handle_app_mention_with_room_choice(EVENT, slack_team_id="TMLAI")
        handle.assert_not_called()


@pytest.mark.asyncio
async def test_verified_actor_flows_into_backend_permission_context():
    from roo import main
    from roo.backend_identity import get_backend_actor_context

    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json=ACTOR)
    resolved = await resolve(backend, {**EVENT, "_slack_team_id": "TMLAI"})

    async def check_context(event, callback_context=None):
        assert callback_context is None
        context = get_backend_actor_context()
        assert context.acting_slack_user_id == "USAM"
        assert context.slack_team_id == "TMLAI"
        assert context.slack_channel_id == "CMEMES"
        assert context.slack_thread_ts == EVENT["thread_ts"]
        assert context.event_id == "mlai-chat:" + "e6" * 32
        assert event["text"] == ACTOR["text"]

    with patch.object(main, "_handle_mention_with_context", side_effect=check_context):
        await main._handle_mention(resolved)
    assert get_backend_actor_context() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "<@UROO> book me today pls",
    "<@UROO> use my points to book a coworking desk today",
])
async def test_bridged_booking_reaches_normal_agent_with_members_points_identity(text):
    """Exercise the full mention entrypoint without executing or spending anything."""
    from roo import main
    from roo.backend_identity import get_backend_actor_context

    backend = AsyncMock()
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json={**ACTOR, "text": text})
    agent = SimpleNamespace(handle_mention=AsyncMock(return_value={"suppress_post": True}))

    async def handle_as_member(**kwargs):
        assert kwargs["user_id"] == "USAM"
        assert kwargs["text"] == text
        assert kwargs["slack_team_id"] == "TMLAI"
        assert kwargs["event_id"] == "mlai-chat:" + "e6" * 32
        assert get_backend_actor_context().acting_slack_user_id == "USAM"
        return {"suppress_post": True}

    agent.handle_mention.side_effect = handle_as_member
    with (patch.object(main, "get_settings", return_value=SimpleNamespace(ROO_SURFACE="public")),
          patch.object(main, "_make_mlai_backend_client", return_value=backend),
          patch.object(main, "_is_contextual_channel_enabled", return_value=False),
          patch.object(main, "_handle_meeting_room_text_choice", new_callable=AsyncMock, return_value=False),
          patch.object(main, "_maybe_handle_manual_jobs_trigger", new_callable=AsyncMock, return_value=False),
          patch.object(main, "get_agent", return_value=agent),
          patch.object(main, "post_message") as post):
        await main._handle_app_mention_with_room_choice(
            {**EVENT, "_slack_team_id": "TMLAI"}, slack_team_id="TMLAI",
        )
    agent.handle_mention.assert_awaited_once()
    post.assert_not_called()
    assert get_backend_actor_context() is None
