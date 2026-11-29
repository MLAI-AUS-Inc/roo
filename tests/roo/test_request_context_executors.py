"""Explicit executor/helper forwarding without backend or Slack calls."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from roo.request_context import build_request_context
from roo.skills.contracts import SkillRequest
from roo.skills.executor import SkillExecutor
from roo.skills.executors.prompt import PromptExecutor
from roo.skills.executors.connect_users import ConnectUsersExecutor
from roo.skills.executors.watt_the_hack import WattTheHackExecutor
from roo.skills.executors.tone_of_voice import ToneOfVoiceExecutor
from roo.skills.executors.mlai_points import MlaiPointsExecutor
from roo.skills.loader import Skill


def request(name="test"):
    ctx = build_request_context(requester_id="U1", workspace_id="T1", channel_id="C1",
                                thread_ts="100.000001", current_message_ts="100.000003",
                                history=[{"user": "U1", "ts": "100.000002", "text": "HISTORY_SENTINEL"}])
    assert "request_context" in SkillRequest.__dataclass_fields__, "Explicit skill context is missing"
    return SkillRequest(Skill(name, "Description", "Reviewed instructions", Path(".")), "Question", "U1",
                        params={"text": "Original source"}, channel_id="C1", thread_ts="100.000001",
                        request_context=ctx)


@pytest.mark.parametrize("cls", [PromptExecutor, ConnectUsersExecutor, WattTheHackExecutor])
def test_shared_prompt_helpers_receive_context(cls):
    req = request()
    model = AsyncMock(return_value=SimpleNamespace(content="Answer"))
    value = cls(chat_fn=model)
    assert asyncio.run(value.execute(req)) == "Answer"
    messages = model.call_args.args[0]
    users = "\n".join(m["content"] for m in messages if m["role"] == "user")
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    assert "100.000003" in users and "C1" in users and "HISTORY_SENTINEL" in users
    assert "HISTORY_SENTINEL" not in system


def test_tone_custom_prompt_preserves_options_and_receives_context():
    req = request()
    client = SimpleNamespace(chat=AsyncMock(return_value=SimpleNamespace(content="Rewritten")))
    value = ToneOfVoiceExecutor(client_factory=lambda provider: client)
    assert asyncio.run(value.execute(req)) == "Rewritten"
    messages = client.chat.call_args.args[0]
    assert messages[0]["role"] == "system"
    assert messages[0]["content"].startswith("Reviewed instructions\n\n")
    assert "100.000003" in str(messages[1:]) and messages[-1]["content"].endswith("Original source")
    assert client.chat.call_args.kwargs["model"] == "gpt-6.2-sol"


def test_coordinator_preserves_legacy_request_id_metadata_and_business_result():
    req = request()
    fake = SimpleNamespace(execute=AsyncMock(return_value={"message": "Completed",
                            "data": {"receipt": "r1"}, "blocks": [{"type": "divider"}], "suppress_post": True}))
    result = asyncio.run(SkillExecutor(executors={"test": fake}).execute(
        req.skill, req.text, req.user_id, channel_id=req.channel_id, thread_ts=req.thread_ts,
        request_context=req.request_context, event_id="Ev1", current_message_ts="100.000003"))
    passed = fake.execute.call_args.args[0]
    assert passed.request_context is req.request_context
    assert passed.metadata == {"event_id": "Ev1", "current_message_ts": "100.000003"}
    assert result.message == "Completed" and result.data == {"receipt": "r1"}
    assert result.blocks == [{"type": "divider"}] and result.suppress_post


def test_points_direct_prompt_fallback_gets_context():
    req = request("mlai-points")
    model = AsyncMock(return_value=SimpleNamespace(content="Answer"))
    value = MlaiPointsExecutor(chat_fn=model)
    assert asyncio.run(value._handle_points_action(None, "unknown", {}, "Question", "U1",
                                                  "C1", "100.000001", req.skill,
                                                  request_context=req.request_context)) == "Answer"
    assert "100.000003" in str(model.call_args.args[0])


def test_skill_request_rejects_conflicting_explicit_context():
    req = request()
    from dataclasses import replace
    from roo.request_context import RequestContextConflict
    with pytest.raises(RequestContextConflict):
        replace(req, channel_id="OTHER")


def test_watt_knowledge_qa_includes_request_context(monkeypatch, tmp_path):
    (tmp_path / "knowledge.md").write_text("Reviewed event facts", encoding="utf-8")
    req = request("watt-the-hack")
    req.skill.path = tmp_path
    client = SimpleNamespace(chat=AsyncMock(return_value=SimpleNamespace(content="Answer")))
    monkeypatch.setattr("roo.skills.executors.watt_the_hack.get_llm_client", lambda provider: client)
    value = WattTheHackExecutor()
    assert asyncio.run(value.execute(req)) == "Answer"
    messages = client.chat.call_args.args[0]
    assert "100.000003" in str(messages[1:])
    assert "HISTORY_SENTINEL" not in messages[0]["content"]


