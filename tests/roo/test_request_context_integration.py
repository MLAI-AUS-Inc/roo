"""Request identity and prompt trust integration, without service clients."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from roo.agent import RooAgent
from roo.config import Settings
from roo.backend_identity import BackendActorContext, use_backend_actor_context
from roo.request_context import RequestContextConflict, build_request_context
from roo.router import RouteDecision


def agent():
    value = object.__new__(RooAgent)
    value._surface = "public"
    value._thread_skill_context = {}
    value.skills = []
    value.skill_executor = SimpleNamespace()
    return value


def context():
    return build_request_context(
        workspace_id="T1", requester_id="U1", channel_id="C1", thread_ts="100.000001",
        current_message_ts="100.000003", timezone_name="Australia/Sydney",
        history=[{"user": "U1", "ts": "100.000002", "text": "F11_HISTORY_SENTINEL"}],
    )


def test_general_response_keeps_history_out_of_system(monkeypatch):
    value = agent()
    model = AsyncMock(return_value=SimpleNamespace(content="Safe reply"))
    monkeypatch.setattr("roo.agent.chat", model)
    asyncio.run(value._general_response("Current message", request_context=context()))
    messages = model.call_args.args[0]
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    users = "\n".join(m["content"] for m in messages if m["role"] == "user")
    assert "F11_HISTORY_SENTINEL" not in system
    assert "F11_HISTORY_SENTINEL" in users
    assert "100.000003" in users and "C1" in users
    assert "point them to that skill's home channel" not in system


def test_conflict_fails_before_mention_cleaning_or_other_slack_reads(monkeypatch):
    value = agent()
    def forbidden(*args, **kwargs):
        pytest.fail("Identity conflict must fail before Slack lookup")
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", forbidden)
    actor = BackendActorContext("T1", "U1", "C1", "100.000001", "Ev1")
    with use_backend_actor_context(actor), pytest.raises(RequestContextConflict):
        asyncio.run(value.handle_mention("Hello", "OTHER", channel_id="C1", thread_ts="100.000001"))


@pytest.mark.parametrize("status", ["unknown", "denied", "unavailable"])
def test_fallback_prompt_distinguishes_catalog_channels_from_verified_destinations(monkeypatch, status):
    from dataclasses import replace
    from roo.request_context import ChannelMetadata
    from roo.skills.loader import Skill

    value = agent()
    value.skills = [Skill("example", "Example", "", Path("."),
                          exclusive_channels=["catalog-only-channel"])]
    model = AsyncMock(return_value=SimpleNamespace(content="Synthetic reply"))
    monkeypatch.setattr("roo.agent.chat", model)
    ctx = replace(context(), channel_metadata=ChannelMetadata(status=status))
    asyncio.run(value._general_response("Where should I post?", request_context=ctx))
    messages = model.call_args.args[0]
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    packet = json.loads(messages[1]["content"].split("\n", 1)[1])
    assert "catalog-only-channel" in system  # Display metadata remains available.
    assert "No verified alternative destination is supplied" in system
    assert "Catalog channel names do not verify a referral destination" in system
    assert "explicitly state that limitation" in system
    assert packet["channel_metadata"]["status"] == status
    assert packet["channel_metadata"]["name"] is None
    assert packet["identity"]["channel_id"] == "C1"


def test_agent_routes_and_executes_same_context_without_victor(monkeypatch):
    from roo.skills.loader import Skill
    value = agent()
    value.skills = [Skill("example", "Example", "", Path("."))]
    ctx = context()
    captured = {}
    async def route(*args, **kwargs):
        captured["routed"] = kwargs["request_context"]
        return RouteDecision(skill="example")
    async def execute(**kwargs):
        captured["executed"] = kwargs["request_context"]
        return SimpleNamespace(message="Executed", data={"receipt": "r1"}, blocks=[{"type": "divider"}], suppress_post=True)
    monkeypatch.setattr(value, "_route_v2", route)
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    value.skill_executor = SimpleNamespace(execute=execute)
    result = asyncio.run(value.handle_mention("Example", "U1", channel_id="C1", thread_ts="100.000001",
                                              request_context=ctx, event_id="Ev1"))
    assert captured["routed"] is ctx and captured["executed"] is ctx
    assert result["data"] == {"receipt": "r1"}
    assert result["blocks"] == [{"type": "divider"}] and result["suppress_post"]


def test_router_initial_and_retry_system_exclude_untrusted_values(monkeypatch):
    from roo import router
    from roo.llm import ToolCall
    calls = []
    async def tools(messages, declared, **kwargs):
        calls.append([dict(m) for m in messages])
        if len(calls) == 1:
            return ToolCall(name="F11_MODEL_SENTINEL", arguments={})
        return ToolCall(name=router.RESPOND_IN_CHAT, arguments={})
    monkeypatch.setattr(router, "chat_tools", tools)
    asyncio.run(router.route("Hello", skills=[], model="test", channel_name="F11_CHANNEL_SENTINEL",
                             request_context=context(), thread_hint={"domain": "F11_HINT_SENTINEL"}))
    for call in calls:
        system = "\n".join(m["content"] for m in call if m["role"] == "system")
        assert all(s not in system for s in ("F11_MODEL_SENTINEL", "F11_CHANNEL_SENTINEL",
                                            "F11_HINT_SENTINEL", "F11_HISTORY_SENTINEL"))
    users = "\n".join(m["content"] for m in calls[0] if m["role"] == "user")
    assert "100.000003" in users and "F11_HISTORY_SENTINEL" in users


def test_fast_command_passes_context_to_direct_helper(monkeypatch):
    value = agent()
    seen = {}
    async def execute(user_id, action, **kwargs):
        seen.update(kwargs)
        return {"message": "Balance", "data": {"action": action}}
    monkeypatch.setattr(value, "_execute_fast_points", execute)
    ctx = context()
    asyncio.run(value._try_fast_path("balance", "U1", "C1", "100.000001", request_context=ctx))
    assert seen.get("request_context") is ctx


def test_denied_metadata_is_not_retried_as_a_name_lookup(monkeypatch):
    from dataclasses import replace
    from roo import router
    from roo.request_context import ChannelMetadata
    value = agent()
    def forbidden(*args, **kwargs):
        pytest.fail("Denied descriptive lookup must not be retried")
    monkeypatch.setattr(value, "_safe_channel_name", forbidden)
    async def route(*args, **kwargs):
        return RouteDecision(skill=None)
    monkeypatch.setattr(router, "route", route)
    ctx = replace(context(), channel_metadata=ChannelMetadata(status="denied"))
    asyncio.run(value._route_v2("Hello", [], "C1", "100.000001", request_context=ctx))


def test_two_interleaved_requests_keep_separate_context(monkeypatch):
    value = agent()
    async def route(*args, **kwargs):
        await asyncio.sleep(0)
        return RouteDecision(skill=None)
    async def model(messages, **kwargs):
        await asyncio.sleep(0)
        payload = json.loads(messages[1]["content"].split("\n", 1)[1])
        identity = payload["identity"]
        return SimpleNamespace(content=f"{identity['channel_id']}:{identity['requester_id']}")
    monkeypatch.setattr(value, "_route_v2", route)
    monkeypatch.setattr("roo.agent.chat", model)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    async def exercise():
        return await asyncio.gather(*[
            value.handle_mention("Hello", f"U{n}", channel_id=f"C{n}", request_context=build_request_context(
                requester_id=f"U{n}", channel_id=f"C{n}", current_message_ts=f"100.00000{n}"))
            for n in (1, 2)])
    results = asyncio.run(exercise())
    assert [r["message"] for r in results] == ["C1:U1", "C2:U2"]


def test_context_aware_linear_builder_does_not_invent_source_from_root(monkeypatch):
    from roo import linear_context
    monkeypatch.setattr(linear_context, "get_channel_context", lambda *args: {})
    monkeypatch.setattr(linear_context, "_safe_user_info", lambda *args: {})
    ctx = build_request_context(requester_id="U1", channel_id="C1", thread_ts="100.000001")
    packet = linear_context.build_linear_slack_context(
        text="Create a task", requester_user_id="U1", channel_id="C1", thread_ts="100.000001",
        current_message_ts=None, thread_history=[], request_context=ctx)
    assert packet["request"]["message_ts"] == ""
    assert packet["request"]["local_datetime"] == ""


@pytest.mark.parametrize("supplied_timezone,expected_timezone", [
    (None, "Australia/Sydney"), ("UTC", "UTC"), ("Not/AZone", "Not/AZone"),
])
def test_partial_explicit_context_is_completed_from_known_ingress_fields(monkeypatch, supplied_timezone, expected_timezone):
    value = agent()
    seen = {}
    async def route(*args, **kwargs):
        seen["context"] = kwargs["request_context"]
        return RouteDecision(skill=None)
    async def response(*args, **kwargs):
        return "Reply"
    monkeypatch.setattr(value, "_route_v2", route)
    monkeypatch.setattr(value, "_general_response", response)
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr("roo.agent.get_settings", lambda: SimpleNamespace(
        TIMEZONE="Australia/Sydney", ROO_UNIFIED_ADMIN_ROUTING_ENABLED=False))
    partial = build_request_context(timezone_name=supplied_timezone,
        history=[{"user": "U1", "ts": "100.000004", "text": "later"}])
    asyncio.run(value.handle_mention("Hello", "U1", channel_id="C1", thread_ts="100.000001",
                                    current_message_ts="100.000003", slack_team_id="T1",
                                    request_context=partial))
    ctx = seen["context"]
    assert ctx.requester_id == "U1" and ctx.workspace_id == "T1" and ctx.current_message_ts == "100.000003"
    assert ctx.evidence == ()
    assert ctx.timezone_name == expected_timezone
    from roo.request_context import source_time
    assert source_time(ctx)["status"] == ("unavailable" if supplied_timezone == "Not/AZone" else "available")


def test_channel_priority_policy_survives_without_raw_metadata_in_system(monkeypatch):
    from roo import router
    from roo.llm import ToolCall
    from roo.skills.loader import Skill
    priority = Skill("priority-skill", "Priority", "", Path("."), priority_channels=["CHANNEL_SENTINEL"])
    seen = {}
    async def tools(messages, declared, **kwargs):
        seen["system"] = messages[0]["content"]
        return ToolCall(name=router.RESPOND_IN_CHAT, arguments={})
    monkeypatch.setattr(router, "chat_tools", tools)
    asyncio.run(router.route("Hello", skills=[priority], channel_name="CHANNEL_SENTINEL", model="test"))
    assert "home channel of the 'priority-skill'" in seen["system"]
    assert "CHANNEL_SENTINEL" not in seen["system"]


def test_public_admin_relay_receives_context_without_replacing_actor_authority(monkeypatch):
    from roo.skills.loader import Skill
    value = agent()
    value.skills = [Skill("admin-brain", "Read-only Admin route", "", Path("."))]
    ctx = context()
    seen = {}
    async def route(*args, **kwargs):
        return RouteDecision(skill="admin-brain")
    async def relay(**kwargs):
        seen.update(kwargs)
        return {"message": "Unavailable", "skill_used": "admin-brain"}
    monkeypatch.setattr(value, "_route_v2", route)
    monkeypatch.setattr(value, "_execute_unified_admin_brain", relay)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    asyncio.run(value.handle_mention("Read memory", "U1", channel_id="C1", thread_ts="100.000001",
                                    request_context=ctx))
    assert seen.get("request_context") is ctx


def test_legacy_admin_relay_retains_bounded_denial_response(monkeypatch):
    value = agent()
    monkeypatch.setattr("roo.agent.get_settings", lambda: SimpleNamespace(ROO_UNIFIED_ADMIN_ROUTING_ENABLED=False))
    actor = BackendActorContext("T1", "U1", "C1", "100.000001", "Ev1")
    with use_backend_actor_context(actor):
        result = asyncio.run(value._execute_unified_admin_brain(
            text="Read memory", params={}, user_id="OTHER", channel_id="C1", thread_ts="100.000001"))
    assert result["skill_used"] == "admin-brain"
    assert "unavailable" in result["message"].lower() or "can't" in result["message"].lower()


@pytest.mark.parametrize("channel,status,name", [("C1", "available", "committee"),
    ("C1", "denied", None), ("C1", "unavailable", None), ("D1", "available", None)])
def test_native_context_keeps_ids_across_metadata_and_dm_cases(monkeypatch, channel, status, name):
    from roo.request_context import ChannelMetadata
    value = agent()
    captured = {}
    lookups = []
    def metadata(channel_id):
        lookups.append(channel_id)
        return ChannelMetadata(status=status, name=name)
    async def route(*args, **kwargs):
        captured["router"] = kwargs["request_context"]
        return RouteDecision(skill=None)
    async def response(*args, **kwargs):
        captured["responder"] = kwargs["request_context"]
        return "Reply"
    monkeypatch.setattr("roo.slack_client.get_channel_metadata", metadata)
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr(value, "_route_v2", route)
    monkeypatch.setattr(value, "_general_response", response)
    actor = BackendActorContext("T1", "U1", channel, "100.000001", "Ev1")
    with use_backend_actor_context(actor):
        asyncio.run(value.handle_mention("Hello", "U1", channel_id=channel, thread_ts="100.000001",
                                        current_message_ts="100.000003", event_id="Ev1"))
    ctx = captured["router"]
    assert ctx is captured["responder"] and ctx.workspace_id == "T1"
    assert ctx.channel_id == channel and ctx.current_message_ts == "100.000003"
    assert ctx.channel_metadata.status == status and ctx.channel_metadata.name == name
    assert lookups == [channel]


def test_fallback_model_receives_current_channel_identity(monkeypatch):
    settings = Settings(
        _env_file=None,
        ROO_ENVIRONMENT="development",
        SLACK_BOT_TOKEN="test",
        SLACK_SIGNING_SECRET="test",
        OPENAI_API_KEY="test",
        GOOGLE_API_KEY=None,
        ANTHROPIC_API_KEY=None,
        FOUNDER_TOOLS_LINK_ORIGINS="https://mlai.au",
    )

    monkeypatch.setattr("roo.agent.get_settings", lambda: settings)
    monkeypatch.setattr(
        "roo.slack_client.get_bot_user_id",
        lambda: "UROOBOT",
    )
    monkeypatch.setattr(
        "roo.agent.get_thread_messages",
        lambda *args: [],
    )

    agent = object.__new__(RooAgent)
    agent._surface = "public"
    agent._thread_skill_context = {}
    agent.skills = []
    agent.skill_executor = SimpleNamespace()

    async def no_agenda_route(*args, **kwargs):
        return RouteDecision(
            skill=None,
            reason="No agenda capability",
        )

    captured = {}

    async def fake_chat(messages, **kwargs):
        captured["messages"] = messages
        return SimpleNamespace(content="Synthetic reply.")

    monkeypatch.setattr(agent, "_route_v2", no_agenda_route)
    monkeypatch.setattr("roo.agent.chat", fake_chat)

    asyncio.run(
        agent.handle_mention(
            text="Add this to next Thursday's committee meeting agenda.",
            user_id="UF01TEST",
            channel_id="CF01TEST",
            thread_ts="1700000000.123456",
            current_message_ts="1700000000.123456",
            slack_team_id="TF01TEST",
            event_id="EvF01TEST",
        )
    )

    system_prompt = next(
        message["content"]
        for message in captured["messages"]
        if message["role"] == "system"
    )

    descriptive_context = "\n".join(message["content"] for message in captured["messages"]
                                     if message["role"] == "user")
    assert "CF01TEST" in descriptive_context
    assert "1700000000.123456" in descriptive_context
    assert "CF01TEST" not in system_prompt
