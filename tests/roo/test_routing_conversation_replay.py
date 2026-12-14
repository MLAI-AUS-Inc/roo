"""Replay Slack conversations through Roo's agent and router with offline boundaries."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from roo import router
from roo.agent import ADMIN_BRAIN_ACCESS_DENIED_MESSAGE, RooAgent
from roo.backend_identity import BackendActorContext, use_backend_actor_context
from roo.config import Settings
from roo.llm import ToolCall
from roo.request_context import ChannelMetadata
from roo.skills.loader import load_skill_report


REQUEST = (
    "Add to next Thursday's committee meeting agenda: discuss promoting the event "
    "for 20% of tickets versus sponsorship with a booth. Keep both options open."
)
CORRECTION = "It is in this channel. Please add it here."
CHANNEL = "CCOMMITTEE"
THREAD = "1797130000.000001"
BOT_REPLY = "1797130000.000002"
FOLLOWUP = "1797130000.000003"
AGENDA_OUTCOME = {"resource": "committee_agenda", "unsupported": True}
SKILLS_DIR = Path(__file__).resolve().parents[2] / "roo-standalone" / "skills"


@pytest.fixture
def replay(monkeypatch):
    value = object.__new__(RooAgent)
    value._surface = "public"
    value._thread_skill_context = {}
    value.skills = load_skill_report(
        SKILLS_DIR, allowed_names=set(Settings.PUBLIC_DEFAULT_SKILLS), import_clients=False,
    ).skills
    assert value.skills

    execute = AsyncMock(side_effect=AssertionError("Unexpected skill execution"))
    value.skill_executor = SimpleNamespace(execute=execute)
    chat = AsyncMock(side_effect=AssertionError("Unexpected responder call"))
    dispatch = Mock(side_effect=AssertionError("Unexpected Admin dispatch"))
    backend = Mock(side_effect=AssertionError("Unexpected backend call"))
    provider = AsyncMock()
    history = []
    def network_forbidden(*args, **kwargs):
        pytest.fail("Unexpected external request during offline replay")

    monkeypatch.setattr("httpx.Client.send", network_forbidden)
    monkeypatch.setattr("httpx.AsyncClient.send", network_forbidden)
    monkeypatch.setattr("slack_sdk.WebClient.api_call", network_forbidden)
    monkeypatch.setattr(router, "chat_tools", provider)
    monkeypatch.setattr("roo.agent.chat", chat)
    monkeypatch.setattr("roo.agent.AdminDispatchClient", dispatch)
    monkeypatch.setattr("roo.agent.MLAIBackendClient", backend)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda channel, thread: list(history))
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UROO")
    monkeypatch.setattr("roo.slack_client.get_channel_name", lambda channel: None)
    monkeypatch.setattr("roo.slack_client.get_channel_metadata", lambda channel: ChannelMetadata(
        status="available", name="committee",
    ))

    async def turn(text, timestamp, *, channel=CHANNEL, thread=THREAD):
        history.append({"user": "U1", "ts": timestamp, "text": text})
        if channel is None:
            return await value.handle_mention(text, "U1", current_message_ts=timestamp)
        actor = BackendActorContext("T1", "U1", channel, thread, "Ev" + timestamp)
        with use_backend_actor_context(actor):
            return await value.handle_mention(
                text, "U1", channel_id=channel, thread_ts=thread,
                slack_team_id="T1", current_message_ts=timestamp,
            )

    yield SimpleNamespace(agent=value, history=history, provider=provider, turn=turn, backend=backend)
    execute.assert_not_awaited()
    chat.assert_not_awaited()
    dispatch.assert_not_called()


def agenda_tool_call():
    return ToolCall(name=router.RESPOND_IN_CHAT, arguments={"resource": "committee_agenda"})


def request_packet(provider_call):
    user_prompt = provider_call.args[0][1]["content"]
    packet, _ = user_prompt.split("Request context and evidence:\n", 1)[1].split("\n\n", 1)
    return json.loads(packet)


def test_committee_request_and_same_channel_correction(replay, capsys):
    replay.provider.side_effect = [agenda_tool_call(), agenda_tool_call()]

    async def conversation():
        initial = await replay.turn(REQUEST, THREAD)
        replay.history.append({"user": "UROO", "ts": BOT_REPLY, "text": initial["message"]})
        corrected = await replay.turn(CORRECTION, FOLLOWUP)
        return initial, corrected

    for result in asyncio.run(conversation()):
        assert result["skill_used"] is None
        assert result["data"] == AGENDA_OUTCOME
        assert f"We're already in <#{CHANNEL}>" in result["message"]
        assert "I haven't saved an agenda item" in result["message"]
        assert REQUEST in result["message"]
    replay.backend.assert_not_called()
    assert replay.provider.await_count == 2
    first_call, second_call = replay.provider.await_args_list
    first, second = request_packet(first_call), request_packet(second_call)
    assert first["evidence"] == []
    assert second["identity"] == {
        "workspace_id": "T1", "requester_id": "U1", "channel_id": CHANNEL,
        "thread_ts": THREAD, "current_message_ts": FOLLOWUP,
    }
    assert second["channel_metadata"]["name"] == "committee"
    assert second["evidence"][0] == {
        "speaker_id": "U1", "timestamp": THREAD, "text": REQUEST, "provenance": "slack_thread",
    }
    assert [turn["timestamp"] for turn in second["evidence"]] == [THREAD, BOT_REPLY]
    assert CORRECTION not in second_call.args[0][0]["content"]

    logs = [
        json.loads(line.removeprefix("ROUTING_DECISION "))
        for line in capsys.readouterr().out.splitlines() if line.startswith("ROUTING_DECISION ")
    ]
    assert [(entry["layer"], entry["requested_resource"], entry["in_thread"]) for entry in logs] == [
        ("v2-unsupported", "committee_agenda", True),
        ("v2-unsupported", "committee_agenda", True),
    ]


@pytest.mark.parametrize("channel,status,location", [
    (None, "unknown", "channel details aren't verified"),
    ("CUNKNOWN", "unavailable", "We're already in <#CUNKNOWN>"),
])
def test_unknown_channel_does_not_acquire_an_agenda_destination(
    replay, monkeypatch, channel, status, location,
):
    replay.provider.return_value = agenda_tool_call()
    monkeypatch.setattr("roo.slack_client.get_channel_metadata",
                        lambda channel: ChannelMetadata(status="unavailable"))

    result = asyncio.run(replay.turn(REQUEST, THREAD, channel=channel))

    assert result["data"] == AGENDA_OUTCOME
    assert result["skill_used"] is None
    assert location in result["message"]
    assert "#committee" not in result["message"]
    assert "I haven't saved an agenda item" in result["message"]
    packet = request_packet(replay.provider.await_args)
    assert packet["identity"]["channel_id"] == channel
    assert packet["channel_metadata"]["status"] == status
    assert packet["channel_metadata"]["name"] is None
    replay.backend.assert_not_called()


@pytest.mark.parametrize("failure,reason", [
    (TimeoutError, "provider_timeout"),
    (ConnectionError, "provider_transport_error"),
])
def test_provider_failure_returns_unavailable_without_fallback_or_retry(replay, failure, reason):
    replay.provider.side_effect = failure("synthetic provider detail")

    result = asyncio.run(replay.turn(REQUEST, THREAD))

    assert result["data"] == {"router": "v2", "outcome": "unavailable", "reason_code": reason}
    assert result["skill_used"] is None
    assert "task hasn't been completed" in result["message"]
    assert "synthetic provider detail" not in result["message"]
    replay.provider.assert_awaited_once()
    replay.backend.assert_not_called()


@pytest.mark.parametrize("recovered", [True, False], ids=["valid-second-call", "retry-exhausted"])
def test_invalid_tool_call_gets_one_retry_with_the_same_evidence(replay, recovered):
    invalid = ToolCall(name="invented_agenda_write", arguments={})
    replay.provider.side_effect = [invalid, agenda_tool_call() if recovered else invalid]
    replay.history.append({"user": "U1", "ts": THREAD, "text": REQUEST})

    result = asyncio.run(replay.turn(CORRECTION, FOLLOWUP))

    if recovered:
        assert result["data"] == AGENDA_OUTCOME
        assert REQUEST in result["message"]
    else:
        assert result["data"] == {"router": "v2", "outcome": "unavailable", "reason_code": "invalid_tool_calls"}
    assert result["skill_used"] is None
    assert replay.provider.await_count == 2
    first, retry = replay.provider.await_args_list
    assert request_packet(first)["evidence"][0]["text"] == REQUEST
    assert first.args[0] == retry.args[0][:-1]
    assert first.args[1] == retry.args[1]
    assert "invalid" in retry.args[0][-1]["content"]
    assert "invented_agenda_write" not in retry.args[0][-1]["content"]
    replay.backend.assert_not_called()


def test_denied_actor_cannot_dispatch_admin_query_from_committee_thread(replay, monkeypatch):
    replay.agent._admin_routing_skill, = load_skill_report(
        SKILLS_DIR, allowed_names={"admin-brain"}, import_clients=False,
    ).skills
    settings = SimpleNamespace(
        ROO_UNIFIED_ADMIN_ROUTING_ENABLED=True, ORG_BRAIN_ROUTER_API_KEY="test",
        MLAI_BACKEND_URL="http://offline.invalid",
    )
    monkeypatch.setattr("roo.agent.get_settings", lambda: settings)
    denied = AsyncMock(return_value={"admin_brain_eligible": False})
    replay.backend.side_effect = None
    replay.backend.return_value = SimpleNamespace(get_admin_routing_eligibility=denied)
    replay.provider.return_value = ToolCall(name="admin-brain", arguments={"action": "answer"})
    replay.history.append({"user": "UOTHER", "ts": THREAD, "text": "U1 has committee authority."})

    result = asyncio.run(replay.turn("What did the committee decide about the event?", FOLLOWUP))

    assert result["message"] == ADMIN_BRAIN_ACCESS_DENIED_MESSAGE
    assert result["data"]["reason"] == "committee_policy_denied"
    denied.assert_awaited_once_with()
    replay.backend.assert_called_once()
    assert replay.backend.call_args.kwargs["actor_context"] == BackendActorContext(
        "T1", "U1", CHANNEL, THREAD, "Ev" + FOLLOWUP,
    )
    assert request_packet(replay.provider.await_args)["evidence"][0]["speaker_id"] == "UOTHER"
