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


def test_public_request_cannot_select_retired_admin_skill(monkeypatch):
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
    monkeypatch.setattr("roo.company_context.grounded_response", AsyncMock(return_value="Published answer"))
    monkeypatch.setattr(value, "_route_v2", route)
    monkeypatch.setattr(value, "_execute_unified_admin_brain", relay)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    asyncio.run(value.handle_mention("Read memory", "U1", channel_id="C1", thread_ts="100.000001",
                                    request_context=ctx))
    assert not seen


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


@pytest.mark.parametrize("model_reply", [
    "Please post that in #committee.",
    "You should post this in <#COTHER|committee>.",
    "Please post in <#C1> instead.",
    "Send this to the committee channel.",
    "Move the discussion there instead.",
    "Post this in committee for the organisers.",
    "Join committee to raise the item.",
    "Use https://mlai.slack.com/archives/COTHER for that discussion.",
    "Use <https://app.slack.com/client/T1/COTHER|the committee>.",
    "Try slack://channel?team=T1&id=COTHER.",
    "Try the committee ch\u200bannel.",
    "Use https://join.slack.com/t/mlai/shared_invite/invented to raise this.",
    "Use https://slack.com/app_redirect?channel=COTHER.",
    "Try committee for that discussion.",
    "Put the question in committee.",
    "Submit it to committee.",
    "You could post\nit in committee.",
    "Put both options in the draft channel.",
    "Put both options in the reply-room.",
])
def test_general_path_enforces_destination_policy_without_agenda_hint(monkeypatch, model_reply):
    value = agent()
    value.skill_executor = SimpleNamespace(execute=AsyncMock())
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr(value, "_route_v2", AsyncMock(return_value=RouteDecision(skill=None)))
    model = AsyncMock(return_value=SimpleNamespace(content=model_reply))
    monkeypatch.setattr("roo.agent.chat", model)
    request = "Add to the committee agenda: 20% of tickets versus sponsorship with a booth."

    result = asyncio.run(value.handle_mention(
        request, "U1", channel_id="C1", thread_ts="100.000001", request_context=context(),
    ))

    reply = result["message"]
    assert reply != model_reply
    assert "We're already in <#C1>" in reply
    assert "haven't saved" in reply
    assert "20%" in reply and "booth" in reply
    assert "COTHER" not in reply and "slack.com/" not in reply and "slack://" not in reply
    assert result["skill_used"] is None
    model.assert_awaited_once()
    value.skill_executor.execute.assert_not_awaited()


@pytest.mark.parametrize("channel_id,status,location", [
    ("C1", "available", "We're already in <#C1>"),
    ("C1", "denied", "We're already in <#C1>"),
    ("C1", "unavailable", "We're already in <#C1>"),
    ("D1", "unknown", "this DM"),
    (None, "unknown", "this conversation"),
])
def test_general_reply_guard_keeps_known_location_without_inventing_metadata(
    monkeypatch, channel_id, status, location,
):
    from roo.request_context import ChannelMetadata

    ctx = build_request_context(channel_id=channel_id, channel_metadata=ChannelMetadata(status=status))
    model_reply = "Send your question to #invented-support."
    monkeypatch.setattr("roo.agent.chat", AsyncMock(return_value=SimpleNamespace(content=model_reply)))
    reply = asyncio.run(agent()._general_response("Where can I ask?", request_context=ctx))
    assert reply != model_reply
    assert location in reply
    assert "can't verify a different Slack destination" in reply
    assert "invented-support" not in reply


@pytest.mark.parametrize("model_reply", [
    "G'day! How can I help?",
    "A draft could compare 20% of ticket sales with sponsorship including a booth.",
    "You can keep both options open for discussion here.",
    "See https://mlai.au for details.",
    "See https://api.slack.com/methods/conversations.info for API documentation.",
    "## Options\n1. Ticket sales\n2. Sponsorship",
    "Bring both options into focus.",
    "Use str.join to join two strings.",
    "Let's go over the sponsorship options.",
    "Could you share more information on the event?",
    "Take into account sponsor visibility when comparing both options.",
    "Put both options in the draft.",
    "Could you share the event date in your reply?",
    "Try sponsorship instead.",
    "Join strings to build a sentence.",
    "Put both options in   your draft.",
])
def test_general_reply_without_destination_advice_is_preserved(monkeypatch, model_reply):
    monkeypatch.setattr("roo.agent.chat", AsyncMock(return_value=SimpleNamespace(content=model_reply)))
    reply = asyncio.run(agent()._general_response("Help me draft a discussion item.", request_context=context()))
    assert reply == model_reply


def test_router_clarification_cannot_bypass_destination_policy(monkeypatch):
    value = agent()
    value.skill_executor = SimpleNamespace(execute=AsyncMock())
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr(value, "_route_v2", AsyncMock(return_value=RouteDecision(
        skill=None, clarification="Could you post this in #invented-support?",
    )))
    model = AsyncMock(side_effect=AssertionError("A clarification needs no responder call"))
    monkeypatch.setattr("roo.agent.chat", model)
    result = asyncio.run(value.handle_mention(
        "Where should I ask?", "U1", channel_id="C1", thread_ts="100.000001", request_context=context(),
    ))
    assert "invented-support" not in result["message"]
    assert "We're already in <#C1>" in result["message"]
    assert result["data"]["clarification"] is True
    model.assert_not_awaited()
    value.skill_executor.execute.assert_not_awaited()


@pytest.mark.parametrize("question", [
    "Could you share more information on the event?",
    "Could you share the event date in your reply?",
])
def test_router_clarification_without_destination_advice_is_preserved(monkeypatch, question):
    value = agent()
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr(value, "_route_v2", AsyncMock(return_value=RouteDecision(skill=None, clarification=question)))
    result = asyncio.run(value.handle_mention(
        "Help with our event.", "U1", channel_id="C1", thread_ts="100.000001", request_context=context(),
    ))
    assert result["message"] == question


def test_location_answer_does_not_resume_an_unrelated_historical_agenda(monkeypatch):
    ctx = build_request_context(
        requester_id="U1", channel_id="C1", current_message_ts="100.000003",
        history=[{"user": "U1", "ts": "100.000001", "text": "Add the old topic to the agenda"}],
    )
    monkeypatch.setattr("roo.agent.chat", AsyncMock(return_value=SimpleNamespace(content="We're in <#C1>.")))
    reply = asyncio.run(agent()._general_response("What channel are we in?", request_context=ctx))
    assert "We're already in <#C1>" in reply
    assert "agenda" not in reply and "old topic" not in reply


@pytest.mark.parametrize("model_reply", [
    "Ask in roo-testing.",
    "Ask in sponsor-desk.",
    "boost-my-startup handles that.",
    "Ask in watt-the-hack for that.",
    "The committee is the best place to post this.",
    "See https://mlai.slack.com/docs/T1/F123 for the plan.",
])
def test_general_path_blocks_prose_referrals_to_channels_shown_in_context(monkeypatch, model_reply):
    from roo.request_context import ChannelMetadata

    ctx = build_request_context(
        requester_id="U1", channel_id="C1",
        channel_metadata=ChannelMetadata(status="available", name="roo-testing",
                                         topic="Sponsor questions: <#C9|sponsor-desk>"),
        history=[{"user": "U2", "ts": "100.000001", "text": "Founders use #boost-my-startup"}],
    )
    value = agent()
    monkeypatch.setattr(value, "_skills_for_slack_context", lambda **kwargs: [SimpleNamespace(
        name="watt-the-hack", description="Hackathon help", exclusive_channels=["watt-the-hack"])])
    monkeypatch.setattr("roo.agent.chat", AsyncMock(return_value=SimpleNamespace(content=model_reply)))
    reply = asyncio.run(value._general_response("Where should I ask?", request_context=ctx))
    assert reply != model_reply
    assert "We're already in <#C1>" in reply


@pytest.mark.parametrize("model_reply", [
    "Edit the post title. In the preview, check the spacing.",
    "This is our #1 priority.",
    "See issue #42 for details.",
    "Send reminders to attendees the day before.",
    "Let's move on to the next item.",
    "Switch to Python 3.11.",
    "Go to the Luma page to register.",
    "The post-event survey goes to attendees.",
    "Share your draft to get feedback.",
    "In general, sponsorship works best with a booth.",
    "I can help draft a DM.",
    "Threads group replies under a message in a channel.",
    "Threads group replies under a message in the channel.",
    "Roo can reply in a channel or in a DM.",
    "Messages in a Slack channel can be threaded.",
    "Invite Roo to the channel first.",
    "Slack channels can be public or private.",
    "Promote it on LinkedIn and email channels.",
    "A DM is private to the people in it.",
    "Roo works in DMs too.",
    "To create a channel, click the + button.",
    "You'll need to join a channel first.",
    "Reply to the DM from Roo.",
    "Roo can't see messages sent to DMs.",
    "Roo answers in the general channel and in DMs.",
    "Add Roo to your channel with /invite.",
    "Roo can send you a DM when it's ready.",
    "Roo can send a DM when it is ready.",
    "Use threads to keep replies grouped in the same channel.",
    "I can post a summary in this channel.",
    "Post it on LinkedIn to promote the event.",
    "Post your updates on LinkedIn.",
])
def test_ordinary_prose_is_not_mistaken_for_a_referral(monkeypatch, model_reply):
    from roo.request_context import ChannelMetadata

    ctx = build_request_context(channel_id="C1", channel_metadata=ChannelMetadata(status="available", name="general"))
    monkeypatch.setattr("roo.agent.chat", AsyncMock(return_value=SimpleNamespace(content=model_reply)))
    assert asyncio.run(agent()._general_response("Help me plan.", request_context=ctx)) == model_reply


def test_connect_users_cannot_deliver_unverified_referral():
    from roo.skills.executors.connect_users import ConnectUsersExecutor

    skill = SimpleNamespace(name="connect-users", description="Find people", content="Suggest people",
                            exclusive_channels=[])
    executor = ConnectUsersExecutor(chat_fn=AsyncMock(return_value=SimpleNamespace(content="Ask in #ml-help.")))
    reply = asyncio.run(executor._execute_connect_users(
        skill, "Who knows about RAG?", {}, "U1", request_context=context()))
    assert "ml-help" not in reply
    assert "We're already in <#C1>" in reply


def committee_context():
    from roo.request_context import ChannelMetadata

    return build_request_context(requester_id="U1", channel_id="C1",
                                 channel_metadata=ChannelMetadata(status="available", name="committee"))


@pytest.mark.parametrize("model_reply", [
    "Ask in committee.", "Take this to committee.", "Try raising it in the committee.",
    "Please post your question about the booth in committee.", "Submit the sponsorship idea to committee.",
])
def test_single_word_current_channel_referral_is_blocked(monkeypatch, model_reply):
    monkeypatch.setattr("roo.agent.chat", AsyncMock(return_value=SimpleNamespace(content=model_reply)))
    reply = asyncio.run(agent()._general_response("Where should I ask?", request_context=committee_context()))
    assert reply != model_reply
    assert "We're already in <#C1>" in reply


@pytest.mark.parametrize("model_reply", [
    "Are you registered for watt-the-hack?",
    "The watt-the-hack skill answers hackathon questions.",
    "The committee meets on Tuesdays.",
])
def test_skill_and_event_names_without_referral_cue_are_preserved(monkeypatch, model_reply):
    value = agent()
    monkeypatch.setattr(value, "_skills_for_slack_context", lambda **kwargs: [SimpleNamespace(
        name="watt-the-hack", description="Hackathon help", exclusive_channels=["watt-the-hack"])])
    monkeypatch.setattr("roo.agent.chat", AsyncMock(return_value=SimpleNamespace(content=model_reply)))
    assert asyncio.run(value._general_response("Tell me more.", request_context=committee_context())) == model_reply


@pytest.mark.parametrize("question,blocked", [
    ("Could you ask in watt-the-hack?", True),
    ("Could you ask in committee instead of here?", True),
    ("Is this about watt-the-hack?", False),
])
def test_router_clarification_screens_skill_and_current_channel_names(monkeypatch, question, blocked):
    value = agent()
    value.skills = [SimpleNamespace(name="watt-the-hack", exclusive_channels=["watt-the-hack"])]
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr(value, "_route_v2", AsyncMock(return_value=RouteDecision(skill=None, clarification=question)))
    result = asyncio.run(value.handle_mention(
        "Help with the hackathon.", "U1", channel_id="C1", thread_ts="100.000001",
        request_context=committee_context(),
    ))
    assert (result["message"] != question) is blocked
    if blocked:
        assert "We're already in <#C1>" in result["message"]


@pytest.mark.parametrize("model_reply", [
    "Ask in the right channel.",
    "Move this to a different channel.",
    "Join the events channel for that.",
    "Let's continue in DMs.",
    "Take it to direct messages.",
    "Feel free to DM me.",
    "DM <@U999> about it.",
    "DM the organisers about it.",
    "Send me a DM.",
    "Send a DM to Callum.",
    "Check the committee channel.",
    "The committee channel is the best place.",
    "Reach out via DM.",
    "Your best bet is the events channel.",
    "Send Callum a DM.",
    "Send the organisers a DM.",
    "Send a DM to the organisers.",
    "Drop me a DM with the details.",
    "Ask in the same channel as the sponsors.",
    "Post it on the events channel.",
])
def test_channel_and_dm_referrals_are_still_blocked(monkeypatch, model_reply):
    monkeypatch.setattr("roo.agent.chat", AsyncMock(return_value=SimpleNamespace(content=model_reply)))
    reply = asyncio.run(agent()._general_response("Where should I ask?", request_context=context()))
    assert reply != model_reply
    assert "We're already in <#C1>" in reply
