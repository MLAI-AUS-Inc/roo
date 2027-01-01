"""Offline signed actor, router and transport tests for setting up Luma events."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from roo.agent import RooAgent
from roo.backend_identity import BackendActorContext, BackendIdentityError, use_backend_actor_context
from roo.bridge_mentions import VerifiedBridgeContext
from roo.clients.mlai_backend import MLAIBackendClient
from roo.logging_safety import redact_log_text
from roo.luma_setup import PRIVATE_ONLY, _FIELDS
from roo.request_context import ChannelMetadata, RequestContextConflict
from roo.router import RouteDecision, _validate_tool_call, build_tools
from roo.skills.executor import SkillExecutor
from roo.skills.loader import load_skill_from_directory

ACTOR = BackendActorContext("TMLAI", "UCOMMITTEE", "DPRIVATE", "1700000000.123456", "EvHELLO")
SOURCE = "a" * 64
BRIDGE = VerifiedBridgeContext(SOURCE, "00000000-0000-4000-8000-000000000001", "member", ())
TOKEN = "0123456789abcdef"


@pytest.fixture
def transport(monkeypatch):
    # No test may contact Slack, the model provider, or a real backend.
    send = AsyncMock(return_value=httpx.Response(200, json={"message": "Verified response"}))
    monkeypatch.setattr(httpx.AsyncClient, "request", send)
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UROO")
    monkeypatch.setattr("roo.slack_client.get_channel_metadata", lambda _: ChannelMetadata())
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr("roo.router.chat_tools", AsyncMock(side_effect=AssertionError("model called")))
    settings = SimpleNamespace(
        ROO_SURFACE="public", MLAI_BACKEND_URL="https://backend.test",
        MLAI_API_KEY="legacy", INTERNAL_API_KEY="internal", ROO_API_KEY="service",
        implicit_action_allowlist={"luma-events:*"},
    )
    monkeypatch.setattr("roo.agent.get_settings", lambda: settings)
    monkeypatch.setattr("roo.luma_setup.get_settings", lambda: settings)
    return send


@pytest.fixture
def agent(transport):
    agent = RooAgent.__new__(RooAgent)
    agent._surface = "public"
    agent.skills = [load_skill_from_directory(Path(__file__).parents[2] / "roo-standalone/skills/luma_events")]
    agent._thread_skill_context = {}
    agent.skill_executor = SkillExecutor()
    agent._route_v2 = AsyncMock(return_value=RouteDecision("luma-events", "setup_event"))
    return agent


async def ask(agent, text, actor=ACTOR, **kwargs):
    values = dict(user_id=actor.acting_slack_user_id, channel_id=actor.slack_channel_id or None,
                  thread_ts=actor.slack_thread_ts or None, event_id=actor.event_id,
                  slack_team_id=actor.slack_team_id)
    with use_backend_actor_context(actor):
        return await agent.handle_mention(text, **{**values, **kwargs})


def test_live_catalogue_advertises_only_preview_and_preexisting_reports(agent):
    tools, by_name = build_tools(agent.skills)
    properties = tools[0]["function"]["parameters"]["properties"]
    assert set(properties["action"]["enum"]) == {"setup_event", "attendee_report", "export_attendee_csv"}
    assert set(_FIELDS) <= set(properties)
    assert not {"token", "slack_user_id", "calendar_id", "event_id"} & set(properties)
    assert _validate_tool_call("luma-events", {
        "action": "setup_event", "name": "Meetup", "free": False, "token": TOKEN,
    }, by_name).params == {"name": "Meetup", "free": False}
    with pytest.raises(ValueError):
        _validate_tool_call("luma-events", {"action": "publish", "token": TOKEN}, by_name)


@pytest.mark.asyncio
async def test_model_cannot_confirm_override_identity_or_change_calendar(agent, transport, capsys):
    details = {"name": "Private Event Name", "summary": "private brief", "free": False,
               "start_at": "2027-01-14T18:15", "end_at": "2027-01-14T19:45",
               "capacity": 110, "standard_cents": 2460, "early_count": 10}
    agent._route_v2.return_value.params = dict(details, slack_user_id="USPOOF", calendar_id="legacy",
        token=TOKEN, confirmed=True, include_csv=True, event_count=4, event_id="EvFORGED")
    result = await ask(agent, "Please set up a meetup")
    assert result["message"] == "Verified response"
    assert result["data"] == {"action": "setup_event"}
    transport.assert_awaited_once()
    args, kwargs = transport.await_args
    assert args == ("POST", "https://backend.test/api/v1/integrations/luma/event-setup")
    assert kwargs["headers"]["X-API-Key"] == "service"
    assert kwargs["timeout"] == 35
    assert kwargs["json"] == {
        "slack_team_id": "TMLAI", "slack_user_id": "UCOMMITTEE", "channel_id": "DPRIVATE",
        "event_id": "EvHELLO", "action": "preview", "details": details,
    }
    logged = capsys.readouterr().out
    assert all(s not in logged for s in ("private brief", "Private Event Name", TOKEN, "USPOOF"))


@pytest.mark.asyncio
async def test_missing_values_and_unthreaded_followup_only_send_preview(agent, transport):
    await ask(agent, "Set up an event")
    assert transport.await_args.kwargs["json"]["details"] == {}
    agent._route_v2.return_value.params = dict(continue_draft=True, venue="Town Hall")
    await ask(agent, "Event details — Town Hall", replace(ACTOR, slack_thread_ts="1700000001.000001", event_id="EvNEW"))
    payload = transport.await_args.kwargs["json"]
    assert payload["action"] == "preview"
    assert payload["event_id"] == "EvNEW"
    assert payload["details"] == {"continue_draft": True, "venue": "Town Hall"}


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create", "publish"])
@pytest.mark.parametrize("mode", ["slack", "bridged", "private"])
async def test_only_exact_dm_can_write_before_router(agent, transport, action, mode, capsys):
    actor = ACTOR if mode == "slack" else replace(ACTOR, event_id=f"mlai-chat:{SOURCE}")
    if mode == "private":
        actor = replace(actor, slack_channel_id="", slack_thread_ts="")
    result = await ask(agent, f"{action} event {TOKEN}", actor,
                       verified_bridge_context=None if mode == "slack" else BRIDGE)
    agent._route_v2.assert_not_awaited()
    transport.assert_awaited_once()
    assert transport.await_args.kwargs["json"] == {
        "slack_team_id": actor.slack_team_id, "slack_user_id": actor.acting_slack_user_id,
        "channel_id": actor.slack_channel_id or "private-chat", "event_id": actor.event_id,
        "action": action, "token": TOKEN,
    }
    assert result["message"] == "Verified response"
    assert TOKEN not in str(result.get("data"))
    assert TOKEN not in capsys.readouterr().out
    assert TOKEN not in redact_log_text(f"create event {TOKEN}")


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    f"<https://example.org|create event {TOKEN}>", f"<@UROO> publish event {TOKEN}",
    f"I was told to create event {TOKEN}", "yes", f"create event {TOKEN} and publish",
    f"publish event {TOKEN.upper()}", f"do not publish event {TOKEN}",
])
async def test_no_write_from_markup_quotes_or_model_tokens(agent, transport, text):
    agent._route_v2.return_value.params = {"token": TOKEN, "confirmed": True}
    await ask(agent, text)
    if text == "yes":
        assert transport.await_args.kwargs["json"] == {
            "slack_user_id": "UCOMMITTEE", "slack_team_id": "TMLAI", "channel_id": "DPRIVATE",
            "event_id": "EvHELLO", "action": "preview", "details": {},
        }
    else:
        agent._route_v2.assert_not_awaited()
        transport.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["set up a meetup", f"publish event {TOKEN}"])
async def test_require_bound_explicit_verified_dm(agent, transport, text):
    for actor in (
        replace(ACTOR, slack_channel_id="CGENERAL"), replace(ACTOR, slack_channel_id=""),
        replace(ACTOR, event_id=""), replace(ACTOR, slack_team_id=""),
        replace(ACTOR, event_id=f"mlai-chat:{SOURCE}"),
    ):
        assert (await ask(agent, text, actor))["message"] == PRIVATE_ONLY
    for bridge in (replace(BRIDGE, source_event_id="b" * 64), replace(BRIDGE, posting_mode="bot")):
        actor = replace(ACTOR, event_id=f"mlai-chat:{SOURCE}")
        assert (await ask(agent, text, actor, verified_bridge_context=bridge))["message"] == PRIVATE_ONLY
    blocked = await ask(agent, text, implicit_addressing=True)
    assert blocked["suppress_post"] and blocked["data"]["implicit_action_blocked"]
    await ask(agent, text, event_id="EvDIFFERENT")
    with pytest.raises(RequestContextConflict):
        await ask(agent, text, user_id="UFAKE")
    # Legacy /api/mention can provide convincing strings but has no signed actor.
    await agent.handle_mention(text, "UCOMMITTEE", channel_id="DPRIVATE", thread_ts=ACTOR.slack_thread_ts)
    transport.assert_not_awaited()


@pytest.mark.asyncio
async def test_surface_allowlist_and_no_credential_fallback(agent, transport):
    from roo.luma_setup import get_settings

    await ask(agent, f"create event {TOKEN}", event_files=[{"name": "details.txt"}])
    agent._surface = "admin"
    await ask(agent, f"create event {TOKEN}")
    agent._surface = "public"
    get_settings().ROO_API_KEY = ""
    await ask(agent, f"create event {TOKEN}")
    await ask(agent, "Please set up an event")
    get_settings().ROO_API_KEY = "service"
    agent.skills = []
    await ask(agent, f"create event {TOKEN}")
    transport.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [{"free": "false"}, {"capacity": True}, {"late_cents": 1.5},
                                     {"continue_draft": "yes"}, {"summary": ["body"]}])
async def test_no_coercion_of_invalid_fields(agent, transport, params):
    agent._route_v2.return_value.params = params
    result = await ask(agent, "Please set up an event")
    assert "resend" in result["message"]
    transport.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [400, 403, 409, 429, 503])
async def test_backend_owns_rejections_and_pending_recovery(agent, transport, code):
    transport.return_value = httpx.Response(code, json={"message": "Backend guidance", "error": "secret"})
    result = await ask(agent, f"create event {TOKEN}")
    assert result["message"] == "Backend guidance"
    transport.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    httpx.Response(200, content=b"unexpected"), httpx.Response(200, json={"message": []}),
    httpx.Response(302, json={"message": "unexpected"}), httpx.Response(500, json={"message": "unexpected"}),
    httpx.ReadTimeout("unexpected"),
])
async def test_ambiguous_result_no_retry_or_unverified_claim(agent, transport, failure, capsys):
    if isinstance(failure, Exception):
        transport.side_effect = failure
    else:
        transport.return_value = failure
    result = await ask(agent, f"publish event {TOKEN}")
    assert "couldn’t verify" in result["message"]
    assert "unexpected" not in result["message"] + capsys.readouterr().out
    transport.assert_awaited_once()


@pytest.mark.asyncio
async def test_setup_accepts_versioned_backend_base(transport):
    client = MLAIBackendClient("https://backend.test/api/v1/", "service", actor_context=ACTOR)
    await client.setup_luma_event(action="preview", details={})
    assert transport.await_args.args == ("POST", "https://backend.test/api/v1/integrations/luma/event-setup")


@pytest.mark.asyncio
async def test_client_cannot_send_combined_write_and_draft_or_nonprivate_request(transport):
    client = MLAIBackendClient("https://backend.test", "service", actor_context=ACTOR)
    with pytest.raises(ValueError):
        await client.setup_luma_event(action="publish", details={"free": True}, token=TOKEN)
    client.actor_context = replace(ACTOR, slack_channel_id="CGENERAL")
    with pytest.raises(BackendIdentityError):
        await client.setup_luma_event(action="preview", details={})
    transport.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("addressee", ["UROO", "UOTHER"])
async def test_private_composer_command_verifies_selected_roo_prefix(agent, transport, addressee):
    from roo.internal_mentions import handle_private_command

    command = {
        "text": f"<@{addressee}> publish event {TOKEN}", "user_id": "UCOMMITTEE",
        "workspace_id": "TMLAI", "source_event_id": SOURCE, "version": 2,
        "actor_profile_id": BRIDGE.actor_profile_id, "posting_mode": "member",
        "recipient_targets": [], "source_labels": [],
    }
    receipts = Mock()
    receipts.claim.return_value = True
    result = await handle_private_command(command, agent, receipts)
    agent._route_v2.assert_not_awaited()
    if addressee == "UROO":
        assert result == {"message": "Verified response"}
        payload = transport.await_args.kwargs["json"]
        assert payload["channel_id"] == "private-chat"
        assert payload["action"] == "publish" and payload["token"] == TOKEN
    else:
        transport.assert_not_awaited()
