"""Application-owned agenda limitations, driven by typed routing intent."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from roo import router
from roo.llm import ToolCall


@pytest.mark.parametrize("surface,enabled,reason,expect_style", [
    ("public", False, "general_chat", False),
    ("public", True, "general_chat", True),
    ("public", True, "unsupported_capability", False),
    ("admin", True, "general_chat", False),
])
def test_community_humour_only_styles_eligible_chat(monkeypatch, surface, enabled, reason, expect_style):
    from roo.agent import RooAgent
    from roo.community.intake import Room
    from roo.request_context import build_request_context
    from roo.config import Settings

    settings = Settings(
        _env_file=None, SLACK_BOT_TOKEN="test", SLACK_SIGNING_SECRET="test", OPENAI_API_KEY="test",
        ROO_COMMUNITY_PERSONALITY_ENABLED=enabled,
        ROO_ROOM_TEAM_ID="T1", ROO_ROOM_CHANNEL_IDS="C123",
    )
    monkeypatch.setattr("roo.agent.get_settings", lambda: settings)
    value = object.__new__(RooAgent)
    value._surface = surface
    value.skills = []
    model = AsyncMock(return_value=SimpleNamespace(content="Post in #invented-room."))
    monkeypatch.setattr("roo.agent.chat", model)
    reply = asyncio.run(value._general_response(
        "SYNTHETIC_MEMBER_TEXT", channel_id="C123", fallback_reason=reason,
        request_context=build_request_context(workspace_id="T1", channel_id="C123"),
        community_room=Room("T1", "C123", "demo", "UBOT"),
    ))
    model.assert_awaited_once()
    system = model.call_args.args[0][0]["content"]
    assert ("Community Roo" in system) is expect_style
    if expect_style:
        assert "sarcastic" in system and "Never make a member the punchline" in system
    assert "SYNTHETIC_MEMBER_TEXT" not in system
    assert "does not execute actions" in system
    assert "invented-room" not in reply and "can't verify" in reply


@pytest.mark.parametrize("implicit,allowed,suppressed", [
    (False, False, False), (True, False, True), (True, True, False),
])
def test_owned_agenda_reply_preserves_chat_gate_and_logs_disposition(monkeypatch, capsys, implicit, allowed, suppressed):
    from roo.agent import RooAgent
    from roo.request_context import build_request_context
    value = object.__new__(RooAgent)
    value._surface = "public"
    value._thread_skill_context = {}
    value.skills = []
    value.skill_executor = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("No agenda writes")))
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr(value, "_route_v2", AsyncMock(return_value=router.RouteDecision(
        skill=None, requested_resource="committee_agenda")))
    monkeypatch.setattr(value, "_is_implicit_action_allowed", lambda skill, action: allowed)
    monkeypatch.setattr(value, "_general_response", AsyncMock(side_effect=AssertionError("No model reply")))
    ctx = build_request_context(requester_id="U1", channel_id="C1", timezone_name="UTC")
    result = asyncio.run(value.handle_mention("Add discussion to the committee agenda", "U1",
        channel_id="C1", request_context=ctx, implicit_addressing=implicit))
    if suppressed:
        assert result["suppress_post"] is True and result["message"] is None
    else:
        assert "I haven't saved" in result["message"]
        logs = [json.loads(line.removeprefix("ROUTING_DECISION "))
                for line in capsys.readouterr().out.splitlines() if line.startswith("ROUTING_DECISION ")]
        assert len(logs) == 1
        assert logs[0]["layer"] == "v2-unsupported"
        assert logs[0]["requested_resource"] == "committee_agenda"
    value.skill_executor.execute.assert_not_awaited()


def test_agenda_intent_is_explicit_and_does_not_authorize_a_skill(monkeypatch):
    async def tools(messages, declared, **kwargs):
        chat = next(tool for tool in declared if tool["function"]["name"] == router.RESPOND_IN_CHAT)
        assert "committee_agenda" in chat["function"]["parameters"]["properties"]["resource"]["enum"]
        return ToolCall(name=router.RESPOND_IN_CHAT,
                        arguments={"resource": "committee_agenda", "reason": "Done, I added it"})
    monkeypatch.setattr(router, "chat_tools", tools)
    decision = asyncio.run(router.route("Add this to the agenda", skills=[], model="test"))
    assert decision.skill is None and decision.requested_resource == "committee_agenda"
    assert decision.reason == "general_chat"


def test_unknown_resource_hint_is_not_accepted():
    with pytest.raises(ValueError):
        router._validate_tool_call(router.RESPOND_IN_CHAT,
                                   {"resource": "invented_authority"}, {})


def test_agenda_clarification_uses_same_resource_contract():
    decision = router._validate_tool_call(router.ASK_CLARIFICATION,
                                         {"question": "Post in #committee", "resource": "committee_agenda"},
                                         {})
    assert decision.requested_resource == "committee_agenda"


def test_new_agenda_request_is_not_replaced_with_an_older_goal():
    from roo.conversation_replies import render_unsupported_agenda
    from roo.request_context import build_request_context
    ctx = build_request_context(requester_id="U1", current_message_ts="100.000003",
        history=[{"user": "U1", "ts": "100.000001", "text": "Add old topic to the agenda"}])
    reply = render_unsupported_agenda("Add the new budget topic to the agenda", ctx)
    assert "new budget topic" in reply


def test_unknown_speaker_is_not_quoted_as_the_requester():
    from roo.conversation_replies import render_unsupported_agenda
    from roo.request_context import build_request_context
    # No requester and no speaker ID: None == None must not count as "you".
    ctx = build_request_context(history=[{"ts": "100.000001", "text": "Put sponsorship on the agenda"}])
    reply = render_unsupported_agenda("Add this to the agenda", ctx)
    assert "you supplied" not in reply


def test_real_agent_router_path_uses_owned_reply_and_never_generates_success(monkeypatch):
    from roo.agent import RooAgent
    from roo.request_context import build_request_context
    value = object.__new__(RooAgent)
    value._surface = "public"
    value._thread_skill_context = {}
    value.skills = []
    value.skill_executor = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("No agenda writes")))
    model = AsyncMock(side_effect=AssertionError("No second model call for unsupported agenda"))
    monkeypatch.setattr("roo.agent.chat", model)
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr(value, "_safe_channel_name", lambda channel: None)
    async def tools(*args, **kwargs):
        return ToolCall(name=router.RESPOND_IN_CHAT,
                        arguments={"resource": "committee_agenda", "reason": "Done, saved"})
    monkeypatch.setattr(router, "chat_tools", tools)
    original = "Add to the agenda: 20% of tickets versus sponsorship with a booth"
    ctx = build_request_context(requester_id="U1", channel_id="C1", current_message_ts="100.000003",
        history=[{"user": "U1", "ts": "100.000001", "text": original}])
    result = asyncio.run(value.handle_mention("It's in this channel", "U1", channel_id="C1", request_context=ctx))
    assert "20%" in result["message"] and "booth" in result["message"]
    assert "haven't saved" in result["message"]
    assert "Done, saved" not in result["message"]
    model.assert_not_awaited()
    value.skill_executor.execute.assert_not_awaited()
