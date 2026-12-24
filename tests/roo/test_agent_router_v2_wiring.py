"""ROUTER_V2=on wiring through RooAgent.handle_mention (hermetic)."""
import asyncio
import pytest
import sys
import types
import pytest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str((Path(__file__).resolve().parents[2] / "roo-standalone")))
sys.modules.setdefault("frontmatter", SimpleNamespace(load=lambda *args, **kwargs: None))

from roo.agent import RooAgent
from roo.router import RouteDecision
from roo.skills.loader import Skill


@pytest.fixture(autouse=True)
def offline_bot_identity(monkeypatch):
    # Context rendering can look up metadata even on failure paths.
    from roo.request_context import ChannelMetadata

    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "U_ROO_TEST")
    monkeypatch.setattr("roo.slack_client.get_channel_metadata", lambda _: ChannelMetadata())


def _make_agent() -> RooAgent:
    agent = object.__new__(RooAgent)
    agent.skills = [
        Skill(name="mlai-points", description="points", content="", path=Path(".")),
        Skill(name="content-factory", description="content", content="", path=Path(".")),
    ]
    agent.skill_executor = SimpleNamespace()
    agent._thread_skill_context = {}
    return agent


def _on_settings():
    return SimpleNamespace(ROUTER_V2="on", ROUTER_MODEL="test-model")


def test_v2_on_routes_via_router_and_passes_action_params(monkeypatch):
    agent = _make_agent()
    captured = {}

    class FakeExecutor:
        async def execute(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(message="ok", data=None, blocks=None, suppress_post=False)

    agent.skill_executor = FakeExecutor()

    async def fake_route(self, text, thread_history, channel_id, thread_ts, event_files=None, *, request_context=None):
        captured["routed_text"] = text
        return RouteDecision(
            skill="mlai-points", action="book_coworking", params={"date": "2026-06-13"}
        )

    monkeypatch.setattr(RooAgent, "_route_v2", fake_route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda channel, thread_ts: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "U090FV0GTT4")

    result = asyncio.run(
        agent.handle_mention(
            text="<@U090FV0GTT4> book me a coworking spot for friday",
            user_id="U123",
            channel_id="C123",
            thread_ts="1.2",
        )
    )

    assert result["skill_used"] == "mlai-points"
    assert captured["routed_text"] == "book me a coworking spot for friday"
    assert captured["param_overrides"] == {"action": "book_coworking", "date": "2026-06-13"}


def test_room_grant_and_raw_snapshot_never_reach_generic_skill_arguments(monkeypatch):
    from unittest.mock import AsyncMock
    from roo.community.intake import Room
    from roo.community.snapshot import Snapshot

    agent = _make_agent()
    agent._surface = "public"
    settings = _on_settings()
    settings.ROO_SURFACE = "public"
    settings.ROO_ROOM_TEAM_ID = "T1"
    settings.ROO_ROOM_CHANNEL_IDS = "C1"
    settings.ROO_ROOM_ALL_PUBLIC = False
    monkeypatch.setattr("roo.agent.get_settings", lambda: settings)
    agent._route_v2 = AsyncMock(return_value=RouteDecision(skill="mlai-points", action="book_coworking"))
    agent.skill_executor.execute = AsyncMock(return_value=SimpleNamespace(
        message="ok", data=None, blocks=None, suppress_post=False,
    ))
    asyncio.run(agent.handle_mention(
        "Please reserve a desk", "U1", channel_id="C1", thread_ts="2.0",
        slack_team_id="T1", current_message_ts="2.0",
        community_room=Room("T1", "C1", "demo", "UBOT"),
        conversation_snapshot=Snapshot("T1", "C1", "2.0", "2.0", ()),
    ))
    agent.skill_executor.execute.assert_awaited_once()
    kwargs = agent.skill_executor.execute.await_args.kwargs
    assert "community_room" not in kwargs and "conversation_snapshot" not in kwargs


def test_generic_booking_bypasses_model_and_books_coworking_today(monkeypatch):
    agent = _make_agent()
    calls = []

    async def fake_execute_fast_points(user_id, action, **kwargs):
        calls.append((user_id, action, kwargs))
        return {
            "message": "Booked coworking",
            "skill_used": "mlai-points (fast)",
            "data": {"action": action},
        }

    async def router_must_not_run(*args, **kwargs):
        raise AssertionError("generic bookings must not reach the model router")

    monkeypatch.setattr(agent, "_execute_fast_points", fake_execute_fast_points)
    monkeypatch.setattr(agent, "_route_v2", router_must_not_run)
    monkeypatch.setattr(agent, "_get_today", lambda: date(2026, 8, 25))
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda channel, thread_ts: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "U090FV0GTT4")

    result = asyncio.run(
        agent.handle_mention(
            text="<@U090FV0GTT4> book me in for 1pm today",
            user_id="U123",
            channel_id="C123",
            thread_ts="1.2",
        )
    )

    assert result["skill_used"] == "mlai-points (fast)"
    received_context = calls[0][2].pop("request_context")
    assert received_context.channel_id == "C123"
    assert calls == [
        (
            "U123",
            "book_coworking",
            {
                "date": "2026-08-25",
                "channel_id": "C123",
                "thread_ts": "1.2",
            },
        )
    ]


def test_generic_booking_date_and_resource_boundaries(monkeypatch):
    agent = _make_agent()
    monkeypatch.setattr(agent, "_get_today", lambda: date(2026, 8, 25))

    assert agent._match_fast_path("book") == "book_coworking"
    assert agent._match_fast_path("book me in") == "book_coworking"
    assert agent._match_fast_path("book me in tomorrow") == "book_coworking"
    assert agent._match_fast_path("please book me in at 1:30 pm tomorrow") == "book_coworking"
    assert agent._match_fast_path("book me in on 2026-09-01") == "book_coworking"

    assert agent._match_fast_path("book the meeting room at 1pm today") is None
    assert agent._match_fast_path("book the big room") is None
    assert agent._match_fast_path("book a photographer") is None


@pytest.mark.parametrize("text", [
    "don't book in <@UTHIAGO>", "book in @Thiago", "book in <@UTHIAGO>?",
    "book <@UTHIAGO> a meeting room", "book <@UTHIAGO> and <@UOTHER>",
    "book in <@UTHIAGO> tomorrow or Friday", "book in <@BOTHER>",
    "check <@UTHIAGO>", "check in with <@UTHIAGO>", "check in @Thiago",
    "don't check <@UTHIAGO> in", "check in <@UTHIAGO> for the meetup",
    "check <@UTHIAGO> in?", "check in <@UTHIAGO> and a friend",
    "check in <@UTHIAGO> today or tomorrow", "check in <@UTHIAGO> <@BOTHER>",
    "check in <@uthiago>", "book <@Uthiago>",
])
def test_tagged_coworking_shortcut_requires_an_unambiguous_command(text):
    assert _make_agent()._match_fast_path(text) is None


def test_generic_booking_fast_path_preserves_tomorrow_and_iso_dates(monkeypatch):
    agent = _make_agent()
    calls = []

    async def fake_execute_fast_points(user_id, action, **kwargs):
        calls.append(kwargs["date"])
        return {"message": "ok", "data": {"action": action}}

    monkeypatch.setattr(agent, "_execute_fast_points", fake_execute_fast_points)
    monkeypatch.setattr(agent, "_get_today", lambda: date(2026, 8, 25))

    asyncio.run(agent._try_fast_path("book me in tomorrow", "U123"))
    asyncio.run(agent._try_fast_path("book me in on 2026-09-01", "U123"))

    assert calls == ["2026-08-26", "2026-09-01"]


def test_v2_on_clarification_returns_question_directly(monkeypatch):
    agent = _make_agent()

    async def fake_route(self, text, thread_history, channel_id, thread_ts, event_files=None, *, request_context=None):
        return RouteDecision(skill=None, clarification="Linear ticket or points task?")

    monkeypatch.setattr(RooAgent, "_route_v2", fake_route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda channel, thread_ts: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "U090FV0GTT4")

    result = asyncio.run(
        agent.handle_mention(
            text="<@U090FV0GTT4> make a task for the docs",
            user_id="U123",
            channel_id="C123",
            thread_ts="1.2",
        )
    )

    assert result["message"] == "Linear ticket or points task?"
    assert result["skill_used"] is None
    assert result["data"]["clarification"] is True


def test_v2_on_chat_decision_falls_to_general_response(monkeypatch):
    agent = _make_agent()

    async def fake_route(self, text, thread_history, channel_id, thread_ts, event_files=None, *, request_context=None):
        return RouteDecision(skill=None, reason="chitchat")

    async def fake_general(self, text, history=None, *, channel_id=None, request_context=None, fallback_reason="general_chat"):
        assert channel_id == "C123"
        assert request_context.channel_id == channel_id
        assert fallback_reason == "general_chat"
        return "g'day!"

    monkeypatch.setattr(RooAgent, "_route_v2", fake_route)
    monkeypatch.setattr(RooAgent, "_general_response", fake_general)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda channel, thread_ts: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "U090FV0GTT4")

    result = asyncio.run(
        agent.handle_mention(
            text="<@U090FV0GTT4> thanks legend",
            user_id="U123",
            channel_id="C123",
            thread_ts="1.2",
        )
    )

    assert result["skill_used"] is None
    assert result["message"] == "g'day!"


def test_v2_error_returns_unavailable_without_general_chat(monkeypatch):
    """Router failure must produce an unavailable outcome without general chat.

    (The legacy-funnel fallback died with the funnel in Phase 3; the fast path
    still serves exact commands during an outage.)
    """
    agent = _make_agent()

    async def failing_route(self, text, thread_history, channel_id, thread_ts, event_files=None, *, request_context=None):
        return RouteDecision(skill=None, source="error", reason="provider_transport_error")

    async def fake_general(self, *args, **kwargs):
        pytest.fail("Router failure must not invoke general chat")

    monkeypatch.setattr(RooAgent, "_route_v2", failing_route)
    monkeypatch.setattr(RooAgent, "_general_response", fake_general)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda channel, thread_ts: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "U090FV0GTT4")

    result = asyncio.run(
        agent.handle_mention(
            text="<@U090FV0GTT4> whats my balance",
            user_id="U123",
            channel_id="C123",
            thread_ts="1.2",
        )
    )

    assert result["skill_used"] is None
    assert result["data"]["outcome"] == "unavailable"
    assert "hasn't been completed" in result["message"]

@pytest.mark.parametrize(
    "failure_reason",
    [
        "provider_timeout",
        "provider_transport_error",
        "invalid_tool_calls",
    ],
)
def test_router_failures_never_execute_skills_or_general_chat(
    monkeypatch, failure_reason
):
    agent = _make_agent()

    async def failing_route(
        self, text, thread_history, channel_id, thread_ts,
        event_files=None, *, request_context=None,
    ):
        return RouteDecision(
            skill=None,
            source="error",
            reason=failure_reason,
        )

    async def unexpected_general(self, text, history=None):
        pytest.fail("General chat must not run after router failure")

    async def unexpected_execute(**kwargs):
        pytest.fail("Skill execution must not run after router failure")

    agent.skill_executor.execute = unexpected_execute

    monkeypatch.setattr(RooAgent, "_route_v2", failing_route)
    monkeypatch.setattr(RooAgent, "_general_response", unexpected_general)
    monkeypatch.setattr(
        "roo.agent.get_thread_messages",
        lambda channel, thread_ts: [],
    )
    monkeypatch.setattr(
        "roo.slack_client.get_bot_user_id",
        lambda: "U090FV0GTT4",
    )

    result = asyncio.run(
        agent.handle_mention(
            text="<@U090FV0GTT4> whats my balance",
            user_id="U123",
            channel_id="C123",
            thread_ts="1.2",
            current_message_ts="1234567890.123456",
            slack_team_id="T123",
            event_id="Ev123",
        )
    )

    assert result["skill_used"] is None
    assert result["data"]["outcome"] == "unavailable"
    assert "hasn't been completed" in result["message"]
    assert result["data"]["reason_code"] == failure_reason
    assert failure_reason not in result["message"]

def test_v2_on_content_factory_thread_post_fill(monkeypatch):
    agent = _make_agent()
    agent.remember_thread_context(
        "content-factory",
        "C123",
        "1.2",
        domain="birdpsychology.com.au",
        workflow="write",
        active_job_id="job-42",
    )
    captured = {}

    class FakeExecutor:
        async def execute(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(message="ok", data=None, blocks=None, suppress_post=False)

    agent.skill_executor = FakeExecutor()

    async def fake_route(self, text, thread_history, channel_id, thread_ts, event_files=None, *, request_context=None):
        return RouteDecision(skill="content-factory", action="publish_pr", params={})

    monkeypatch.setattr(RooAgent, "_route_v2", fake_route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda channel, thread_ts: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "U090FV0GTT4")

    result = asyncio.run(
        agent.handle_mention(
            text="<@U090FV0GTT4> publish it as a PR",
            user_id="U123",
            channel_id="C123",
            thread_ts="1.2",
        )
    )

    assert result["skill_used"] == "content-factory"
    assert captured["param_overrides"] == {
        "action": "publish_pr",
        "domain": "birdpsychology.com.au",
    }


@pytest.mark.parametrize("execution_succeeds", [True, False])
@pytest.mark.parametrize("callback_driven", [False, True])
def test_new_content_factory_workflow_rebinds_only_after_success(
    monkeypatch, execution_succeeds, callback_driven,
):
    from roo.skills.contracts import ContentFactoryCallbackContext
    agent = _make_agent()
    agent.remember_thread_context(
        "content-factory", "C123", "1.2", workflow="write",
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )

    async def route(self, text, thread_history, channel_id, thread_ts,
                    event_files=None, *, request_context=None):
        return RouteDecision(skill="content-factory", action="write",
                             params={"domain": "new.example"})

    class Executor:
        async def execute(self, **kwargs):
            assert kwargs["user_id"] == "UNEW"
            assert (kwargs["callback_context"] is not None) == callback_driven
            return SimpleNamespace(success=execution_succeeds,
                                   workflow_established=execution_succeeds, message="ok",
                                   data=None, blocks=None, suppress_post=False)

    agent.skill_executor = Executor()
    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    callback_context = (
        ContentFactoryCallbackContext(requester_id="UNEW", channel_id="C123", thread_ts="1.2")
        if callback_driven else None
    )
    asyncio.run(agent.handle_mention(
        text="start a new article for new.example", user_id="UNEW",
        channel_id="C123", thread_ts="1.2", callback_context=callback_context,
    ))

    saved = agent._get_thread_context("C123", "1.2")
    expected_owner = "UNEW" if execution_succeeds and not callback_driven else "UOLD"
    assert saved["requested_by_slack_user_id"] == expected_owner
    assert saved["effective_slack_user_id"] == expected_owner


@pytest.mark.parametrize("delegated", [False, True])
def test_backend_unavailable_string_does_not_rebind_saved_identity(monkeypatch, delegated):
    from roo.clients import mlai_backend
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors import content_factory

    agent = _make_agent()
    agent.remember_thread_context(
        "content-factory", "C123", "1.2", workflow="write",
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )
    agent.skill_executor = SkillExecutor(executors={
        "content-factory": content_factory.ContentFactoryExecutor(),
    })

    class UnavailableBackend:
        async def get_integration(self, *args, **kwargs):
            raise mlai_backend.MLAIBackendUnavailableError("offline")

    async def route(self, text, thread_history, channel_id, thread_ts,
                    event_files=None, *, request_context=None):
        return RouteDecision(skill="content-factory", action="write",
                             params={"domain": "new.example"})

    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: UnavailableBackend())
    monkeypatch.setattr(content_factory, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test",
        MLAI_API_KEY="test", INTERNAL_API_KEY="test",
    ))
    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])

    requester = "U05QPB483K9" if delegated else "UNEW"
    text = "write an article for new.example as <@UTARGET>" if delegated else "start a new article for new.example"
    result = asyncio.run(agent.handle_mention(
        text=text, user_id=requester,
        channel_id="C123", thread_ts="1.2",
    ))
    assert "try again" in result["message"].lower()
    saved = agent._get_thread_context("C123", "1.2")
    assert saved["requested_by_slack_user_id"] == "UOLD"
    assert saved["effective_slack_user_id"] == "UOLD"


@pytest.mark.parametrize("delegated", [False, True])
@pytest.mark.parametrize("delivered", [False, True])
def test_real_first_time_confirmation_rebinds_for_new_requester(monkeypatch, delegated, delivered):
    from unittest.mock import AsyncMock, Mock
    from roo.clients import mlai_backend
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors import content_factory

    agent = _make_agent()
    agent.remember_thread_context(
        "content-factory", "C123", "1.2", workflow="write",
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )
    handler = content_factory.ContentFactoryExecutor()
    handler._save_content_factory_pending_intent = AsyncMock()
    agent.skill_executor = SkillExecutor(executors={"content-factory": handler})
    posted = Mock(return_value={"ok": delivered, "ts": "2.3"})

    class Backend:
        async def get_integration(self, *args, **kwargs):
            return None

    async def route(self, text, thread_history, channel_id, thread_ts,
                    event_files=None, *, request_context=None):
        return RouteDecision(skill="content-factory", action="write",
                             params={"domain": "new.example"})

    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: Backend())
    monkeypatch.setattr(content_factory, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test",
        MLAI_API_KEY="test", INTERNAL_API_KEY="test",
    ))
    monkeypatch.setattr(content_factory, "post_message", posted)
    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])

    requester = "U05QPB483K9" if delegated else "UNEW"
    target = "UTARGET" if delegated else requester
    text = "write an article for new.example as <@UTARGET>" if delegated else "start a new article for new.example"
    result = asyncio.run(agent.handle_mention(
        text=text, user_id=requester,
        channel_id="C123", thread_ts="1.2",
    ))
    assert result["skill_used"] == "content-factory"
    button = posted.call_args.kwargs["blocks"][2]["elements"][0]
    assert button["action_id"] == "confirm_content_factory"
    saved = agent._get_thread_context("C123", "1.2")
    assert saved["requested_by_slack_user_id"] == (requester if delivered else "UOLD")
    assert saved["effective_slack_user_id"] == (target if delivered else "UOLD")


@pytest.mark.parametrize("delivered", [False, True])
def test_github_scan_confirmation_rebinds_only_after_delivery(monkeypatch, delivered):
    import json
    from roo.clients import mlai_backend
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors.github_integration import GithubIntegrationExecutor

    agent = _make_agent()
    agent.skills.append(Skill(name="github-integration", description="github", content="", path=Path(".")))
    agent.remember_thread_context(
        "content-factory", "C123", "1.2", workflow="write",
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )
    agent.skill_executor = SkillExecutor(executors={"github-integration": GithubIntegrationExecutor()})

    class Backend:
        async def get_integration(self, *args, **kwargs):
            return {"domain_github_repo": "owner/repo", "scan_completed": True,
                    "last_scanned_at": "2026-12-01"}

        async def reconnect_content_factory_github(self, **kwargs):
            return {"status": "already_connected"}

    async def route(self, text, thread_history, channel_id, thread_ts,
                    event_files=None, *, request_context=None):
        return RouteDecision(skill="github-integration", action="scan",
                             params={"domain": "new.example"})

    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: Backend())
    monkeypatch.setattr("roo.skills.executors.github_integration.get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test",
        MLAI_API_KEY="test", INTERNAL_API_KEY="test",
    ))
    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])

    result = asyncio.run(agent.handle_mention(
        text="scan new.example again", user_id="UNEW", channel_id="C123", thread_ts="1.2",
    ))
    assert result["skill_used"] == "github-integration"
    button = result["blocks"][1]["elements"][0]
    assert button["action_id"] == "prerequisite_scan"
    assert json.loads(button["value"])["requested_by_slack_user_id"] == "UNEW"
    assert agent._get_thread_context("C123", "1.2")["requested_by_slack_user_id"] == "UOLD"
    binding = result["confirmation_binding"]
    assert binding is not None
    if delivered:
        assert agent.establish_delivered_confirmation(binding)
    saved = agent._get_thread_context("C123", "1.2")
    assert saved["requested_by_slack_user_id"] == ("UNEW" if delivered else "UOLD")


@pytest.mark.parametrize("delivery_succeeds", [False, True])
@pytest.mark.parametrize("delegated", [False, True])
@pytest.mark.parametrize("action", ["write", "scan", "scaffold"])
def test_article_direction_owner_changes_only_after_delivery(monkeypatch, delivery_succeeds, delegated, action):
    import ast
    from pathlib import Path
    from unittest.mock import AsyncMock, Mock
    from roo.clients import mlai_backend
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors import content_factory

    agent = _make_agent()
    agent.remember_thread_context(
        "content-factory", "C123", "1.2", workflow="write",
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )
    handler = content_factory.ContentFactoryExecutor()
    agent.skill_executor = SkillExecutor(executors={"content-factory": handler})

    scaffold_calls = []

    class Backend:
        async def get_integration(self, *args, **kwargs):
            return {"project_scanned": True, "scan_completed": True,
                    "domain_github_repo": "owner/repo"}

        async def reconnect_content_factory_github(self, **kwargs):
            return {"status": "already_connected"}

        async def scaffold_articles(self, **kwargs):
            scaffold_calls.append(kwargs)
            return {"status_code": 202, "data": {"job_id": "new-scaffold-job"}}

    async def route(self, text, thread_history, channel_id, thread_ts,
                    event_files=None, *, request_context=None):
        return RouteDecision(skill="content-factory", action=action,
                             params={"domain": "new.example"})

    seen_during_post = []

    def post_message(**kwargs):
        seen_during_post.append(agent._get_thread_context("C123", "1.2")["requested_by_slack_user_id"])
        if not delivery_succeeds:
            raise RuntimeError("Slack delivery failed")
        return {"ok": True, "ts": "2.3"}

    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: Backend())
    monkeypatch.setattr(content_factory, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test",
        MLAI_API_KEY="test", INTERNAL_API_KEY="test",
    ))
    monkeypatch.setattr(content_factory, "post_message", Mock(return_value={"ok": True}))
    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])

    source = Path(__file__).resolve().parents[2] / "roo-standalone/roo/main.py"
    function = next(node for node in ast.parse(source.read_text(encoding="utf-8")).body
                    if getattr(node, "name", None) == "_handle_mention_with_context")
    namespace = {
        "__name__": "roo._mention_delivery_test", "__package__": "roo",
        # These synthetic Slack events have no verified Community-room context.
        "_community_room": lambda settings, event: None,
        "asyncio": asyncio,
        "get_agent": lambda: agent,
        "get_settings": lambda: SimpleNamespace(ROO_SURFACE="public"),
        "_maybe_handle_manual_jobs_trigger": AsyncMock(return_value=False),
        "get_backend_actor_context": lambda: SimpleNamespace(slack_team_id="", event_id=""),
        "post_message": post_message,
        "_maybe_attach_content_factory_progress": AsyncMock(),
        "slack_destination_type": lambda channel: "channel",
        "redact_log_text": lambda text, **kwargs: text,
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])),
                 str(source), "exec"), namespace)

    requester = "U05QPB483K9" if delegated else "UNEW"
    target = "UTARGET" if delegated else requester
    text = f"{action} {'the codebase' if action == 'scan' else 'the articles directory' if action == 'scaffold' else 'an article'} for new.example"
    if delegated:
        text += " as <@UTARGET>"
    asyncio.run(namespace["_handle_mention_with_context"]({
        "user": requester, "text": text, "channel": "C123", "thread_ts": "1.2",
    }))
    saved = agent._get_thread_context("C123", "1.2")
    established = delivery_succeeds or action == "scaffold"
    assert seen_during_post[0] == (requester if action == "scaffold" else "UOLD")
    assert saved["requested_by_slack_user_id"] == (requester if established else "UOLD")
    assert saved["effective_slack_user_id"] == (target if established else "UOLD")
    assert bool(scaffold_calls) is (action == "scaffold")


def test_late_confirmation_cannot_replace_newer_workflow_owner(monkeypatch):
    from unittest.mock import Mock
    from roo.clients import mlai_backend
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors import content_factory

    agent = _make_agent()
    agent.skill_executor = SkillExecutor(executors={
        "content-factory": content_factory.ContentFactoryExecutor(),
    })
    agent.remember_thread_context(
        "content-factory", "C123", "1.2", workflow="write",
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )

    class Backend:
        async def get_integration(self, *args, **kwargs):
            return {"project_scanned": True}

    async def route(self, text, thread_history, channel_id, thread_ts,
                    event_files=None, *, request_context=None):
        return RouteDecision(skill="content-factory", action="write",
                             params={"domain": "new.example"})

    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: Backend())
    monkeypatch.setattr(content_factory, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test",
        MLAI_API_KEY="test", INTERNAL_API_KEY="test",
    ))
    monkeypatch.setattr(content_factory, "post_message", Mock(return_value={"ok": True}))
    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])

    async def requests():
        return [await agent.handle_mention(
            "write an article for new.example", requester,
            channel_id="C123", thread_ts="1.2",
        ) for requester in ("UFIRST", "USECOND")]

    first, second = asyncio.run(requests())
    assert first["confirmation_binding"] is not None
    assert second["confirmation_binding"] is not None
    assert agent.establish_delivered_confirmation(second["confirmation_binding"])
    assert not agent.establish_delivered_confirmation(first["confirmation_binding"])
    saved = agent._get_thread_context("C123", "1.2")
    assert saved["requested_by_slack_user_id"] == "USECOND"
    assert saved["effective_slack_user_id"] == "USECOND"


def test_real_schema_rejection_preserves_old_workflow_identity(monkeypatch):
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors.content_factory import ContentFactoryExecutor

    agent = _make_agent()
    agent.skills[1].actions = [{"name": "write", "params": {"domain": {"type": "string"}}}]
    agent.remember_thread_context(
        "content-factory", "C123", "1.2", workflow="write",
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )
    agent.skill_executor = SkillExecutor(executors={"content-factory": ContentFactoryExecutor()})

    async def route(self, text, thread_history, channel_id, thread_ts,
                    event_files=None, *, request_context=None):
        return RouteDecision(skill="content-factory", action="write", params={"domain": 42})

    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    result = asyncio.run(agent.handle_mention(
        text="start an article", user_id="UNEW", channel_id="C123", thread_ts="1.2",
    ))
    assert result["message"] == "The requested action has invalid parameters."
    assert agent._get_thread_context("C123", "1.2")["requested_by_slack_user_id"] == "UOLD"


def test_delegated_callback_identity_survives_intervening_skill_routing_hint(monkeypatch):
    from roo.skills.contracts import ContentFactoryCallbackContext
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors.content_factory import ContentFactoryExecutor
    content_skill = Skill(
        name="content-factory", description="content", content="", path=Path("."),
        actions=[{"name": "write", "params": {"domain": {"type": "string"}}}],
    )
    points_skill = Skill(name="mlai-points", description="points", content="", path=Path("."))
    agent = _make_agent()
    agent.skills = [content_skill, points_skill]
    agent.remember_thread_context(
        "content-factory", "C123", "1.2", workflow="write",
        requested_by_slack_user_id="U05QPB483K9",
        effective_slack_user_id="UTARGET",
    )

    resumed = []

    async def resume_content_factory(self, skill, text, params, user_id, channel_id,
                                     thread_ts, *args, **kwargs):
        resumed.append((params, kwargs.get("publish_submission")))
        return "delegated workflow resumed"

    monkeypatch.setattr(
        ContentFactoryExecutor, "_execute_content_factory", resume_content_factory
    )

    class PointsExecutor:
        async def execute(self, request):
            return "unrelated points request handled"

    agent.skill_executor = SkillExecutor(executors={
        "content-factory": ContentFactoryExecutor(),
        "mlai-points": PointsExecutor(),
    })
    decisions = []

    async def route(self, text, thread_history, channel_id, thread_ts,
                    event_files=None, *, request_context=None):
        if "points" in text:
            decisions.append("mlai-points")
            return RouteDecision(skill="mlai-points", action="award", params={})
        decisions.append("content-factory")
        return RouteDecision(
            skill="content-factory", action="scan", params={"domain": "woofya.com.au"}
        )

    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])

    async def run_flow():
        await agent.handle_mention(
            "give me points", "U05QPB483K9", channel_id="C123", thread_ts="1.2"
        )
        assert agent._get_thread_context("C123", "1.2")["skill_name"] == "mlai-points"
        callback = ContentFactoryCallbackContext(
            requester_id="U05QPB483K9", channel_id="C123", thread_ts="1.2",
            confirmed=True, effective_slack_user_id="UTARGET",
            confirmed_action="write", confirmed_params={"domain": "woofya.com.au"},
        )
        return await agent.handle_mention(
            text="write an article for woofya.com.au", user_id="U05QPB483K9",
            channel_id="C123", thread_ts="1.2",
            param_overrides={"action": "write", "domain": "woofya.com.au"},
            callback_context=callback,
        )

    result = asyncio.run(run_flow())

    assert decisions == ["mlai-points"]
    assert result["skill_used"] == "content-factory"
    assert result["message"] == "delegated workflow resumed"
    assert resumed[0][0]["requested_by_slack_user_id"] == "U05QPB483K9"
    assert resumed[0][0]["effective_slack_user_id"] == "UTARGET"


@pytest.mark.parametrize(
    ("confirmed_action", "confirmed_params", "routed_action", "routed_params"),
    [
        ("scan", {"domain": "example.com"}, "research",
         {"domain": "example.com", "topic": "invented by the later route"}),
        ("write", {"domain": "example.com", "topic": "approved"}, "scan",
         {"domain": "other.example"}),
        ("research", {"domain": "example.com", "topic": "approved"}, "research",
         {"domain": "example.com", "topic": "conflicting"}),
    ],
)
def test_verified_confirmation_executes_only_saved_validated_action(
    monkeypatch, confirmed_action, confirmed_params, routed_action, routed_params
):
    """The real router boundary may disagree, but cannot rewrite a verified click."""
    from roo.llm import ToolCall
    from roo.skills.contracts import ContentFactoryCallbackContext
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors.content_factory import ContentFactoryExecutor
    from roo import router

    skill = Skill(
        name="content-factory", description="content", content="", path=Path("."),
        actions=[
            {"name": "scan", "params": {"domain": {"type": "string", "required": True}}},
            {"name": "research", "params": {
                "domain": {"type": "string", "required": True},
                "topic": {"type": "string", "required": True},
            }},
            {"name": "write", "params": {
                "domain": {"type": "string", "required": True},
                "topic": {"type": "string", "required": True},
            }},
        ],
    )
    agent = _make_agent()
    agent.skills = [skill]
    agent._surface = "public"
    executor = ContentFactoryExecutor()
    seen = []

    async def execute_content_factory(self, skill, text, params, user_id,
                                      channel_id, thread_ts, *args, **kwargs):
        seen.append((dict(params), kwargs.get("publish_submission")))
        return "confirmed action completed"

    monkeypatch.setattr(
        ContentFactoryExecutor, "_execute_content_factory", execute_content_factory,
    )
    agent.skill_executor = SkillExecutor(executors={"content-factory": executor})
    provider_calls = []

    async def disagreeing_provider(messages, tools, **kwargs):
        provider_calls.append((messages, tools))
        return ToolCall(routed_action and "content-factory", {
            "action": routed_action, **routed_params,
        })

    monkeypatch.setattr(router, "chat_tools", disagreeing_provider)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    agent._safe_channel_name = lambda _: None

    # Demonstrate the real router's validated answer for the later text. The
    # callback path must not run a second route and merge these parameters.
    conflicting = asyncio.run(router.route(
        "Continue", skills=[skill], channel_name=None, thread_history=[],
    ))
    assert conflicting.skill == "content-factory"
    assert conflicting.action == routed_action
    assert conflicting.params == routed_params
    provider_calls.clear()

    callback = ContentFactoryCallbackContext(
        requester_id="UOWNER", channel_id="C123", thread_ts="1.2", confirmed=True,
        confirmed_action=confirmed_action, confirmed_params=confirmed_params,
    )
    result = asyncio.run(agent.handle_mention(
        "Continue", "UOWNER", channel_id="C123", thread_ts="1.2",
        param_overrides={"action": confirmed_action, **confirmed_params},
        callback_context=callback,
    ))

    assert result["message"] == "confirmed action completed"
    assert not provider_calls  # Verified continuation bypasses a second route.
    assert seen[0][0]["action"] == confirmed_action
    for key, value in confirmed_params.items():
        assert seen[0][0][key] == value
    assert "topic" not in seen[0][0] or "topic" in confirmed_params
    assert "requested_by_slack_user_id" not in {"action": confirmed_action, **confirmed_params}


def test_confirmed_action_rejects_invalid_saved_arguments(monkeypatch):
    from unittest.mock import AsyncMock
    from roo.llm import ToolCall
    from roo.skills.contracts import ContentFactoryCallbackContext
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors.content_factory import ContentFactoryExecutor
    from roo import router

    skill = Skill(
        name="content-factory", description="content", content="", path=Path("."),
        actions=[{"name": "scan", "params": {"domain": {
            "type": "string", "required": True,
        }}}],
    )
    agent = _make_agent()
    agent.skills = [skill]
    agent._surface = "public"
    executor = ContentFactoryExecutor()
    executor._execute_content_factory = AsyncMock(return_value="should not run")
    agent.skill_executor = SkillExecutor(executors={"content-factory": executor})
    monkeypatch.setattr(router, "chat_tools", AsyncMock(return_value=ToolCall(
        "content-factory", {"action": "scan", "domain": "new.example"},
    )))
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    agent._safe_channel_name = lambda _: None

    result = asyncio.run(agent.handle_mention(
        "Continue", "UOWNER", channel_id="C123", thread_ts="1.2",
        param_overrides={"action": "scan"},
        callback_context=ContentFactoryCallbackContext(
            requester_id="UOWNER", channel_id="C123", thread_ts="1.2", confirmed=True,
            confirmed_action="scan", confirmed_params={},
        ),
    ))
    assert result["message"] == "The requested action has invalid parameters."
    executor._execute_content_factory.assert_not_awaited()


def test_concurrent_first_time_requests_bind_only_the_last_established_owner(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from roo.clients import mlai_backend
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors import content_factory

    agent = _make_agent()
    handler = content_factory.ContentFactoryExecutor()
    handler._save_content_factory_pending_intent = AsyncMock()
    agent.skill_executor = SkillExecutor(executors={"content-factory": handler})
    first_waiting, release_first = asyncio.Event(), asyncio.Event()
    posted = Mock(return_value={"ok": True, "ts": "2.3"})

    class Backend:
        async def get_integration(self, slack_user_id, **kwargs):
            if slack_user_id == "UFIRST":
                first_waiting.set()
                await release_first.wait()
            return None

    async def route(self, text, thread_history, channel_id, thread_ts,
                    event_files=None, *, request_context=None):
        return RouteDecision(skill="content-factory", action="write",
                             params={"domain": "new.example"})

    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: Backend())
    monkeypatch.setattr(content_factory, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test",
        MLAI_API_KEY="test", INTERNAL_API_KEY="test",
    ))
    monkeypatch.setattr(content_factory, "post_message", posted)
    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])

    async def run_both():
        first = asyncio.create_task(agent.handle_mention(
            "write an article for new.example", "UFIRST", channel_id="C123", thread_ts="1.2",
        ))
        await first_waiting.wait()
        second = await agent.handle_mention(
            "write an article for new.example", "USECOND", channel_id="C123", thread_ts="1.2",
        )
        assert agent._get_thread_context("C123", "1.2")["requested_by_slack_user_id"] == "USECOND"
        release_first.set()
        return await first, second

    first, second = asyncio.run(run_both())
    assert first["skill_used"] == second["skill_used"] == "content-factory"
    assert posted.call_count == 2
    saved = agent._get_thread_context("C123", "1.2")
    assert saved["requested_by_slack_user_id"] == "USECOND"
    assert saved["effective_slack_user_id"] == "USECOND"


@pytest.mark.parametrize("delivery_ok", [False, True])
def test_direct_requirements_card_binds_only_after_confirmed_delivery(monkeypatch, delivery_ok):
    from unittest.mock import AsyncMock, Mock
    from roo.clients import mlai_backend
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors import content_factory

    skill = Skill(
        name="content-factory", description="content", content="", path=Path("."),
        actions=[{"name": "write", "params": {"domain": {
            "type": "string", "required": True,
        }}}],
    )
    agent = _make_agent()
    agent.skills = [skill]
    agent._surface = "public"
    agent.remember_thread_context(
        "content-factory", "C123", "1.2", workflow="write",
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )
    before = agent._get_thread_context("C123", "1.2")
    executor = content_factory.ContentFactoryExecutor()
    executor._save_content_factory_pending_intent = AsyncMock()
    agent.skill_executor = SkillExecutor(executors={"content-factory": executor})

    class Backend:
        async def get_integration(self, *args, **kwargs):
            return None

    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: Backend())
    monkeypatch.setattr(content_factory, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test",
        MLAI_API_KEY="test", INTERNAL_API_KEY="test",
    ))
    post = Mock(return_value={"ok": delivery_ok})
    monkeypatch.setattr(content_factory, "post_message", post)

    async def route(self, *args, **kwargs):
        return RouteDecision(
            skill="content-factory", action="write", params={"domain": "example.com"},
        )

    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UROO")

    asyncio.run(agent.handle_mention(
        "write an article for example.com", "UNEW", channel_id="C123", thread_ts="1.2",
    ))

    assert post.call_count == 1
    saved = agent._get_thread_context("C123", "1.2")
    assert saved["requested_by_slack_user_id"] == ("UNEW" if delivery_ok else "UOLD")
    assert saved["effective_slack_user_id"] == ("UNEW" if delivery_ok else "UOLD")
    assert saved["identity_revision"] == before["identity_revision"] + int(delivery_ok)


@pytest.mark.asyncio
async def test_direct_card_binding_exception_wakes_delivery_waiters(monkeypatch):
    agent = _make_agent()
    agent._surface = "public"
    captured = []
    class Executor:
        async def execute(self, **kwargs):
            captured.extend(agent._pending_content_factory_card_deliveries.values())
            return SimpleNamespace(
                message="card sent", data=None, blocks=[], suppress_post=False,
                workflow_confirmation_delivered=True, workflow_established=False,
            )
    agent.skill_executor = Executor()
    async def route(self, *args, **kwargs):
        return RouteDecision(skill="content-factory", action="scaffold", params={})
    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", _on_settings)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    def fail_binding(binding):
        raise RuntimeError("binding failed")
    monkeypatch.setattr(agent, "bind_content_factory_workflow", fail_binding)
    with pytest.raises(RuntimeError, match="binding failed"):
        await agent.handle_mention("scaffold", "U1", channel_id="C123", thread_ts="1.2")
    assert len(captured) == 1 and captured[0].is_set()
    assert agent._pending_content_factory_card_deliveries == {}


@pytest.mark.parametrize("invalid_action", ["fly", None], ids=["unknown", "missing"])
def test_two_invalid_router_actions_never_reach_skill_execution(
    monkeypatch, invalid_action
):
    from roo import router
    from roo.llm import ToolCall

    agent = _make_agent()
    agent.skills[0].actions = [{"name": "balance"}]
    provider_calls = []
    execution_calls = []

    async def invalid_tool_call(messages, tools, **kwargs):
        provider_calls.append(messages)
        return ToolCall(name="mlai-points", arguments={"action": invalid_action})

    async def capture_execute(**kwargs):
        execution_calls.append(kwargs)
        return SimpleNamespace(
            message="unexpected execution", data=None, blocks=None, suppress_post=False
        )

    async def unexpected_general(*args, **kwargs):
        pytest.fail("Invalid router actions must not invoke general chat")

    agent.skill_executor.execute = capture_execute
    monkeypatch.setattr(router, "chat_tools", invalid_tool_call)
    monkeypatch.setattr(agent, "_general_response", unexpected_general)
    monkeypatch.setattr(agent, "_safe_channel_name", lambda channel: "general")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args, **kwargs: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "U090FV0GTT4")

    result = asyncio.run(
        agent.handle_mention(
            text="<@U090FV0GTT4> whats my balance",
            user_id="U123",
            channel_id="C123",
            thread_ts="1.2",
        )
    )

    assert execution_calls == [], "Invalid router actions reached skill execution"
    assert len(provider_calls) == 2
    assert result["skill_used"] is None
    assert result["data"]["outcome"] == "unavailable"
    assert "hasn't been completed" in result["message"]


@pytest.mark.parametrize("surface", ["public", "admin"])
@pytest.mark.parametrize(
    ("implicit_addressing", "chat_allowed", "should_suppress"),
    [
        (True, False, True),
        (True, True, False),
        (False, False, False),
        (False, True, False),
    ],
    ids=["implicit-blocked", "implicit-allowed", "explicit-chat-disabled", "explicit-chat-enabled"],
)
def test_router_unavailable_preserves_response_suppression(
    monkeypatch, surface, implicit_addressing, chat_allowed, should_suppress
):
    agent = _make_agent()
    agent._surface = surface

    async def failed_route(*args, **kwargs):
        return RouteDecision(skill=None, source="error", reason="provider timeout")

    async def unexpected_execution(*args, **kwargs):
        pytest.fail("Router failure must not execute skills or generate chat")

    agent.skill_executor.execute = unexpected_execution
    monkeypatch.setattr(agent, "_route_v2", failed_route)
    monkeypatch.setattr(agent, "_general_response", unexpected_execution)
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args, **kwargs: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "U090FV0GTT4")
    monkeypatch.setattr(
        "roo.agent.get_settings",
        lambda: SimpleNamespace(
            implicit_action_allowlist=frozenset(
                {"respond_in_chat"} if chat_allowed else {"mlai-points:balance"}
            )
        ),
    )

    result = asyncio.run(
        agent.handle_mention(
            text="whats my balance",
            user_id="U123",
            channel_id="C123",
            thread_ts="1.2",
            implicit_addressing=implicit_addressing,
        )
    )

    assert bool(result.get("suppress_post")) is should_suppress
    if should_suppress:
        assert result["message"] is None
        assert result["data"]["implicit_action_blocked"] is True
    else:
        assert result["skill_used"] is None
        assert result["data"]["outcome"] == "unavailable"
        assert "hasn't been completed" in result["message"]



PHASE2_SECRET = "synthetic-provider-secret request-body-sentinel"


def _phase2_agent(monkeypatch, surface="public"):
    agent = _make_agent()
    agent._surface = surface
    agent.skills[0].actions = [{"name": "balance"}]
    monkeypatch.setattr(agent, "_safe_channel_name", lambda channel: "general")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args, **kwargs: [])
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "U090FV0GTT4")
    return agent


@pytest.mark.parametrize("surface", ["public", "admin"])
@pytest.mark.parametrize(
    ("kind", "expected_code", "expected_calls"),
    [("timeout", "provider_timeout", 1), ("connection", "provider_transport_error", 1),
     ("malformed", "invalid_tool_calls", 2), ("unknown", "unexpected_failure", 1)],
)
def test_phase2_real_routing_failure_has_safe_agent_disposition(
    monkeypatch, capsys, surface, kind, expected_code, expected_calls
):
    from roo import router
    from roo.llm import ToolCallParseError
    from roo.backend_identity import (
        BackendActorContext, get_backend_actor_context, use_backend_actor_context,
    )

    agent = _phase2_agent(monkeypatch, surface)
    calls = []

    async def provider(*args, **kwargs):
        calls.append(True)
        errors = {"timeout": TimeoutError, "connection": ConnectionResetError,
                  "malformed": ToolCallParseError, "unknown": RuntimeError}
        raise errors[kind](PHASE2_SECRET)

    async def unexpected_execution(*args, **kwargs):
        pytest.fail("Routing failure must not dispatch skills, mutate backends or generate chat")

    agent.skill_executor.execute = unexpected_execution
    monkeypatch.setattr(agent, "_general_response", unexpected_execution)
    monkeypatch.setattr(router, "chat_tools", provider)
    context = BackendActorContext("T123", "U123", "C123", "1.2", "Ev123")
    with use_backend_actor_context(context):
        result = asyncio.run(agent.handle_mention(
            text="whats my balance", user_id="U123", channel_id="C123", thread_ts="1.2",
            slack_team_id="T123", current_message_ts="3.4", event_id="Ev123",
        ))
        assert get_backend_actor_context() == context

    assert result["data"]["reason_code"] == expected_code
    assert result["data"]["outcome"] == "unavailable"
    assert result["skill_used"] is None
    assert "hasn't been completed" in result["message"]
    assert len(calls) == expected_calls
    assert agent._thread_skill_context == {}
    assert PHASE2_SECRET not in repr(result) + capsys.readouterr().out


@pytest.mark.parametrize("kind", ["exception", "none", "invalid_source", "untrusted_reason"])
def test_phase2_agent_routing_boundary_fails_closed(monkeypatch, capsys, kind):
    agent = _phase2_agent(monkeypatch)

    async def bad_route(*args, **kwargs):
        if kind == "exception":
            raise RuntimeError(PHASE2_SECRET)
        if kind == "none":
            return None
        if kind == "invalid_source":
            return RouteDecision(skill="mlai-points", source=PHASE2_SECRET)
        return RouteDecision(skill="mlai-points", source="error", reason=PHASE2_SECRET)

    async def no_execution(*args, **kwargs):
        pytest.fail("Untrusted routing failure must not dispatch or generate chat")

    monkeypatch.setattr(agent, "_route_v2", bad_route)
    monkeypatch.setattr(agent, "_general_response", no_execution)
    agent.skill_executor.execute = no_execution
    result = asyncio.run(agent.handle_mention(text="hello", user_id="U123"))
    assert result["data"]["outcome"] == "unavailable"
    assert result["data"]["reason_code"] == "unexpected_failure"
    assert PHASE2_SECRET not in repr(result) + capsys.readouterr().out


@pytest.mark.parametrize(
    ("reason", "expected"),
    [("unsupported_capability", "unsupported_capability"),
     (PHASE2_SECRET, "general_chat"), (["unsupported_capability"], "general_chat")],
)
def test_phase2_bounded_fallback_context_reaches_renderer(monkeypatch, capsys, reason, expected):
    agent = _phase2_agent(monkeypatch)
    captured = {}

    async def route(*args, **kwargs):
        return RouteDecision(skill=None, reason=reason)

    async def render(text, history=None, **kwargs):
        captured.update(kwargs)
        return "existing conversational reply"

    monkeypatch.setattr(agent, "_route_v2", route)
    monkeypatch.setattr(agent, "_general_response", render)
    result = asyncio.run(agent.handle_mention(text="hello", user_id="U123"))
    assert captured["fallback_reason"] == expected
    assert result["message"] == "existing conversational reply"
    if expected == "unsupported_capability":
        assert result["data"] == {"router": "v2", "fallback_reason": "unsupported_capability"}
        assert result["data"].get("outcome") != "unavailable"
    else:
        assert result["data"] is None
    assert PHASE2_SECRET not in repr(result) + repr(captured) + capsys.readouterr().out


def test_phase2_unsupported_hint_cannot_bypass_admin_boundary(monkeypatch):
    from roo.admin_brain import ADMIN_BRAIN_UNAVAILABLE_MESSAGE
    agent = _phase2_agent(monkeypatch, "admin")

    async def route(*args, **kwargs):
        return RouteDecision(skill=None, reason="unsupported_capability")

    async def no_chat(*args, **kwargs):
        pytest.fail("An unsupported hint must not enable Admin generic chat")

    monkeypatch.setattr(agent, "_route_v2", route)
    monkeypatch.setattr(agent, "_general_response", no_chat)
    result = asyncio.run(agent.handle_mention(text="hello", user_id="U123"))
    assert result["message"] == ADMIN_BRAIN_UNAVAILABLE_MESSAGE
    assert result["data"]["reason"] == "no_authorised_memory_route"


def test_phase2_unsupported_hint_respects_implicit_suppression(monkeypatch):
    agent = _phase2_agent(monkeypatch)

    async def route(*args, **kwargs):
        return RouteDecision(skill=None, reason="unsupported_capability")

    async def no_chat(*args, **kwargs):
        pytest.fail("Disallowed implicit fallback must not render")

    monkeypatch.setattr(agent, "_route_v2", route)
    monkeypatch.setattr(agent, "_general_response", no_chat)
    monkeypatch.setattr("roo.agent.get_settings", lambda: SimpleNamespace(
        implicit_action_allowlist=frozenset({"mlai-points:balance"}),
    ))
    result = asyncio.run(agent.handle_mention(
        text="hello", user_id="U123", implicit_addressing=True,
    ))
    assert result["message"] is None and result["suppress_post"] is True


@pytest.mark.parametrize("reason", ["unsupported_capability", PHASE2_SECRET])
def test_phase2_renderer_uses_fixed_context_not_model_reason(monkeypatch, reason):
    agent = _phase2_agent(monkeypatch)
    captured = []

    async def chat(messages, **kwargs):
        captured.extend(messages)
        return SimpleNamespace(content="existing reply")

    monkeypatch.setattr("roo.agent.chat", chat)
    result = asyncio.run(agent._general_response("hello", fallback_reason=reason))
    assert result == "existing reply"
    assert PHASE2_SECRET not in repr(captured)
    if reason == "unsupported_capability":
        assert "do not describe this as a temporary outage" in captured[0]["content"]


def test_phase2_chat_provider_failure_does_not_log_exception_text(monkeypatch, capsys):
    agent = _phase2_agent(monkeypatch)

    async def chat(*args, **kwargs):
        raise TimeoutError(PHASE2_SECRET)

    monkeypatch.setattr("roo.agent.chat", chat)
    result = asyncio.run(agent._general_response("hello"))
    assert result == "G'day! Sorry, I'm having a bit of trouble at the moment. Mind trying again? 🦘"
    output = capsys.readouterr().out
    assert PHASE2_SECRET not in result + output
    assert "provider_timeout" in output



@pytest.mark.parametrize(
    ("kind", "expected_code", "expected_calls"),
    [("timeout", "provider_timeout", 1), ("connection", "provider_transport_error", 1),
     ("invalid_json", "invalid_tool_calls", 2), ("invalid_action", "invalid_tool_calls", 2),
     ("parse_then_timeout", "provider_timeout", 2)],
)
def test_phase2_sdk_adapter_failure_reaches_agent(
    monkeypatch, capsys, kind, expected_code, expected_calls
):
    import httpx
    import json
    import openai
    from roo import llm

    agent = _phase2_agent(monkeypatch)
    calls = []
    request = httpx.Request("POST", "https://provider.invalid", headers={"Authorization": PHASE2_SECRET})

    async def create(**kwargs):
        calls.append(kwargs)
        if kind == "timeout" or (kind == "parse_then_timeout" and len(calls) == 2):
            raise openai.APITimeoutError(request=request)
        if kind == "connection":
            raise openai.APIConnectionError(message=PHASE2_SECRET, request=request)
        arguments = json.dumps({"action": PHASE2_SECRET}) if kind == "invalid_action" else "{"
        return SimpleNamespace(
            output=[SimpleNamespace(type="function_call", name="mlai-points", arguments=arguments)],
            model="gpt-6.2-sol",
        )

    async def no_execution(*args, **kwargs):
        pytest.fail("SDK/parser failures must stop before skill execution and general chat")

    client = llm.OpenAIClient.__new__(llm.OpenAIClient)
    client.model = "gpt-6.2-sol"
    client.client = SimpleNamespace(responses=SimpleNamespace(create=create))
    monkeypatch.setattr(llm, "_default_client", client)
    monkeypatch.setattr("roo.config.get_settings", lambda: SimpleNamespace(ROUTER_MODEL="gpt-6.2-sol"))
    monkeypatch.setattr(agent, "_general_response", no_execution)
    agent.skill_executor.execute = no_execution
    result = asyncio.run(agent.handle_mention(text="whats my balance", user_id="U123"))
    assert result["data"]["reason_code"] == expected_code
    assert result["data"]["outcome"] == "unavailable"
    assert len(calls) == expected_calls
    assert PHASE2_SECRET not in repr(result) + capsys.readouterr().out


def test_price_confirmation_tokens_follow_delivered_agent_identity_revision():
    from roo.content_factory_pricing import (
        bind_confirmation_card, create_confirmation, get_confirmation,
    )
    from roo.skills.contracts import ContentFactoryConfirmationBinding

    agent = _make_agent()
    agent.remember_thread_context(
        "content-factory", "C123", "1.2",
        requested_by_slack_user_id="UA", effective_slack_user_id="UA",
    )

    def card(owner, domain, message_ts):
        result = create_confirmation("/api/v1/content/generate", {
            "requested_by_slack_user_id": owner, "effective_slack_user_id": owner,
            "slack_user_id": owner, "domain": domain, "topic": "AI",
        }, 10)
        bind_confirmation_card(
            result["blocks"], text=result["message"], workspace_id="T_TEST",
            channel_id="C123", thread_ts="1.2", message_ts=message_ts,
        )
        return result

    card_a = card("UA", "a.example", "2.1")
    revision_a = agent.get_thread_context("C123", "1.2")["identity_revision"]
    binding_a = ContentFactoryConfirmationBinding(
        channel_id="C123", thread_ts="1.2", requested_by_slack_user_id="UA",
        effective_slack_user_id="UA", expected_identity_revision=revision_a,
        price_confirmation_tokens=(card_a["blocks"][1]["elements"][0]["value"],),
    )
    assert agent.establish_delivered_confirmation(binding_a)
    context_a = agent.get_thread_context("C123", "1.2")
    assert get_confirmation(
        binding_a.price_confirmation_tokens[0], "UA",
        workflow_context={key: context_a[key] for key in (
            "requested_by_slack_user_id", "effective_slack_user_id", "identity_revision",
        )}, workspace_id="T_TEST", channel_id="C123", thread_ts="1.2", message_ts="2.1",
    )

    card_b = card("UB", "b.example", "2.2")
    revision_b_pending = context_a["identity_revision"]
    binding_b = ContentFactoryConfirmationBinding(
        channel_id="C123", thread_ts="1.2", requested_by_slack_user_id="UB",
        effective_slack_user_id="UB", expected_identity_revision=revision_b_pending,
        price_confirmation_tokens=(card_b["blocks"][1]["elements"][0]["value"],),
    )
    # Construction alone does not transfer ownership or authorize B's token.
    with pytest.raises(ValueError, match="stale workflow generation"):
        get_confirmation(
            binding_b.price_confirmation_tokens[0], "UB",
            workflow_context={key: context_a[key] for key in (
                "requested_by_slack_user_id", "effective_slack_user_id", "identity_revision",
            )}, workspace_id="T_TEST", channel_id="C123", thread_ts="1.2", message_ts="2.2",
        )
    assert agent.get_thread_context("C123", "1.2")["requested_by_slack_user_id"] == "UA"

    assert agent.establish_delivered_confirmation(binding_b)
    context_b = agent.get_thread_context("C123", "1.2")
    current_b = {key: context_b[key] for key in (
        "requested_by_slack_user_id", "effective_slack_user_id", "identity_revision",
    )}
    with pytest.raises(ValueError, match="stale workflow generation"):
        get_confirmation(
            binding_a.price_confirmation_tokens[0], "UA", workflow_context=current_b,
            workspace_id="T_TEST", channel_id="C123", thread_ts="1.2", message_ts="2.1",
        )
    assert get_confirmation(
        binding_b.price_confirmation_tokens[0], "UB", workflow_context=current_b,
        workspace_id="T_TEST", channel_id="C123", thread_ts="1.2", message_ts="2.2",
    )["payload"]["requested_by_slack_user_id"] == "UB"

    # A delayed delivery captured against A's earlier revision cannot take
    # ownership after B has established the newer workflow.
    card_late = card("UA", "a.example", "2.3")
    late_binding = ContentFactoryConfirmationBinding(
        channel_id="C123", thread_ts="1.2", requested_by_slack_user_id="UA",
        effective_slack_user_id="UA", expected_identity_revision=revision_b_pending,
        price_confirmation_tokens=(card_late["blocks"][1]["elements"][0]["value"],),
    )
    assert not agent.establish_delivered_confirmation(late_binding)
    with pytest.raises(ValueError, match="stale workflow generation"):
        get_confirmation(
            late_binding.price_confirmation_tokens[0], "UA", workflow_context=current_b,
            workspace_id="T_TEST", channel_id="C123", thread_ts="1.2", message_ts="2.3",
        )
