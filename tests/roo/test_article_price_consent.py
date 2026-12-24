import ast
import asyncio
import json
from copy import deepcopy
from pathlib import Path
from threading import RLock
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, MagicMock

import httpx
import pytest

from roo.clients import mlai_backend
from roo import content_factory_pricing as pricing
from roo.content_factory_progress import build_content_factory_live_cost_text


ORIGIN = {
    "workspace_id": "TMLAI", "channel_id": "C123",
    "thread_ts": "111.222", "message_ts": "111.222",
}
MAIN_PATH = Path(__file__).resolve().parents[2] / "roo-standalone/roo/main.py"
AGENT_PATH = Path(__file__).resolve().parents[2] / "roo-standalone/roo/agent.py"


def _load_price_confirmation_handlers():
    from roo.content_factory_identity import build_content_factory_identity_payload
    from typing import Any, Optional
    from starlette.responses import JSONResponse

    tree = ast.parse(MAIN_PATH.read_text(encoding="utf-8"))
    names = {
        "_content_factory_action_denied_response",
        "_content_factory_thread_context",
        "_content_factory_generation_is_current",
        "_price_confirmation_generation_matches",
        "_show_article_price_confirmation",
        "_handle_article_price_confirmation",
        "_maybe_attach_content_factory_progress",
        "_remember_content_thread_context",
        "_build_confirm_topic_follow_up",
        "_extract_job_id",
        "_build_confirm_follow_up_message",
        "_build_article_delivery_mode_blocks",
        "_stale_content_factory_follow_up_response",
    }
    nodes = [node for node in tree.body if getattr(node, "name", None) in names]
    assert {node.name for node in nodes} == names
    namespace = ModuleType("roo._price_refresh_test")
    namespace.__package__ = "roo"
    namespace.__dict__.update({
        "Any": Any,
        "Optional": Optional,
        "JSONResponse": JSONResponse,
        "asyncio": asyncio,
        "json": json,
        "CONTENT_FACTORY_REQUEST_SOURCE": "roo",
        "_content_factory_identity_payload": build_content_factory_identity_payload,
        "get_agent": None,
        "get_settings": None,
        "post_message": None,
    })
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])),
                 str(MAIN_PATH), "exec"), namespace.__dict__)
    return namespace


def _load_agent_thread_context_type():
    from datetime import datetime, timedelta, timezone
    from threading import RLock
    from typing import Any, Dict, Optional

    tree = ast.parse(AGENT_PATH.read_text(encoding="utf-8"))
    agent_node = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "RooAgent"
    )
    method_names = {
        "_thread_key", "remember_thread_context", "remember_thread_context_if_generation",
        "_get_thread_context", "get_thread_context", "_thread_context_guard",
    }
    methods = [
        node for node in agent_node.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in method_names
    ]
    assert {node.name for node in methods} == method_names
    state_class = ast.ClassDef(
        name="RooAgentThreadContextUnderTest", bases=[], keywords=[], body=methods,
        decorator_list=[],
    )
    namespace = {
        "Any": Any,
        "Dict": Dict,
        "Optional": Optional,
        "datetime": datetime,
        "timezone": timezone,
        "THREAD_CONTEXT_TTL": timedelta(minutes=30),
        "RLock": RLock,
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=[state_class], type_ignores=[])),
                 str(AGENT_PATH), "exec"), namespace)
    return namespace["RooAgentThreadContextUnderTest"]


def bind(card, *, identity_revision=1, **overrides):
    pricing.bind_confirmation_card(card["blocks"], text=card["message"], **{**ORIGIN, **overrides})
    record = pricing._confirmations[token(card)]
    payload = record["payload"]
    requester = payload.get("requested_by_slack_user_id") or payload.get("slack_user_id")
    effective = payload.get("effective_slack_user_id") or payload.get("slack_user_id")
    pricing.bind_confirmation_workflow_generation(
        [token(card)], requested_by_slack_user_id=requester,
        effective_slack_user_id=effective, identity_revision=identity_revision,
    )


def _agent_with_workflow_identity(requester, effective, *, thread_ts="111.222", revision=1):
    from threading import RLock
    from roo.agent import RooAgent

    agent = object.__new__(RooAgent)
    agent._thread_skill_context = {}
    agent._thread_context_lock = RLock()
    for _ in range(revision):
        agent.remember_thread_context(
            "content-factory", "C123", thread_ts,
            requested_by_slack_user_id=requester,
            effective_slack_user_id=effective,
        )
    return agent


@pytest.fixture(autouse=True)
def clear_confirmations():
    pricing._confirmations.clear()
    yield
    pricing._confirmations.clear()


def setup_client(monkeypatch, replies):
    client = mlai_backend.MLAIBackendClient(base_url="https://backend.test", api_key="test")
    calls = []

    async def request(method, endpoint, **kwargs):
        calls.append((endpoint, dict(kwargs["json"])))
        status, data = replies.pop(0)
        return httpx.Response(status, json=data, request=httpx.Request(method, f"https://backend.test{endpoint}"))

    monkeypatch.setattr(client, "_request", request)
    return client, calls


def token(card):
    return card["blocks"][1]["elements"][0]["value"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cost", [0, 6, 12])
async def test_new_article_quotes_requesting_founder_and_only_dispatches_exact_confirmation(monkeypatch, cost):
    client, calls = setup_client(monkeypatch, [(200, {"costPoints": cost}), (200, {"job_id": "new", "status": "queued"})])
    card = await client.trigger_article_generation(
        "UEFFECTIVE", "mlai.au", topic="AI", requested_by_slack_user_id="UFOUNDER",
        client_request_id="stable-123", slack_channel_id="C123", context="Keep this context",
    )
    assert calls == [("/api/v1/content/quote", {
        "domain": "mlai.au", "slack_user_id": "UEFFECTIVE",
        "requested_by_slack_user_id": "UFOUNDER", "client_request_id": "stable-123",
    })]
    assert f"{cost} Roo points" in card["message"]
    bind(card)
    record = pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)
    assert record["payload"]["expected_cost_points"] == cost
    result = await client.submit_article_request(record["endpoint"], record["payload"])
    assert result["job_id"] == "new"
    assert calls[-1][1]["expected_cost_points"] == cost
    assert type(calls[-1][1]["expected_cost_points"]) is int
    assert calls[-1][1]["client_request_id"] == "stable-123"
    assert calls[-1][1]["context"] == "Keep this context"


@pytest.mark.asyncio
async def test_legacy_source_only_confirmation_keeps_source_option_and_backend_key_resolution(monkeypatch):
    client, calls = setup_client(monkeypatch, [(200, {"costPoints": 6})])
    card = await client.confirm_article_topic("research-7", "UFOUNDER", option_index=2)
    assert calls[0] == ("/api/v1/content/quote", {
        "slack_user_id": "UFOUNDER", "source_run_id": "research-7",
    })
    bind(card)
    record = pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)
    assert record["endpoint"] == "/api/v1/content/jobs/research-7/confirm"
    assert record["payload"]["option_index"] == 2
    assert record["payload"]["source_run_id"] == "research-7"
    assert "client_request_id" not in record["payload"]
    assert record["payload"]["expected_cost_points"] == 6


@pytest.mark.asyncio
@pytest.mark.parametrize("quote", [{}, {"costPoints": None}, {"costPoints": True}, {"costPoints": "12"}, {"costPoints": -1}, {"costPoints": 6.0}, []])
async def test_malformed_quotes_fail_closed(monkeypatch, quote):
    client, calls = setup_client(monkeypatch, [(200, quote)])
    with pytest.raises(pricing.ArticleQuoteUnavailableError):
        await client.trigger_article_generation("UFOUNDER", "mlai.au", topic="AI")
    assert len(calls) == 1
    assert calls[0][0] == "/api/v1/content/quote"
    assert not pricing._confirmations


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 404, 409, 500, 503])
async def test_quote_errors_never_dispatch_or_fallback(monkeypatch, status):
    client, calls = setup_client(monkeypatch, [(status, {"costPoints": 12})])
    with pytest.raises(pricing.ArticleQuoteUnavailableError):
        await client.confirm_article_topic("job-7", "UFOUNDER", domain="mlai.au")
    assert len(calls) == 1
    assert not pricing._confirmations


@pytest.mark.asyncio
async def test_research_remains_unchanged(monkeypatch):
    client, calls = setup_client(monkeypatch, [(200, {"status": "queued", "job_id": "research"})])
    await client.trigger_article_generation("UFOUNDER", "mlai.au", client_request_id="research-1")
    assert len(calls) == 1
    assert calls[0][0] == "/api/v1/content/generate"
    assert "expected_cost_points" not in calls[0][1]


@pytest.mark.asyncio
async def test_non_price_conflict_is_not_requoted(monkeypatch):
    client, calls = setup_client(monkeypatch, [(409, {"code": "wrong_payer"})])
    with pytest.raises(httpx.HTTPStatusError):
        await client.trigger_article_generation("UFOUNDER", "example.com", topic="AI", expected_cost_points=6)
    assert len(calls) == 1


def test_foreign_expired_and_mutated_confirmations_fail_closed(monkeypatch):
    card = pricing.create_confirmation("/api/v1/content/generate", {"slack_user_id": "UFOUNDER"}, 6)
    with pytest.raises(ValueError, match="requesting user"):
        pricing.get_confirmation(token(card), "UOTHER", **ORIGIN)
    bind(card)
    record = pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)
    record["payload"]["expected_cost_points"] = 0
    assert pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)["payload"]["expected_cost_points"] == 6
    monkeypatch.setattr(pricing.time, "monotonic", lambda: record["expires_at"] + 1)
    with pytest.raises(ValueError, match="expired"):
        pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)


@pytest.mark.asyncio
async def test_slack_price_change_requires_another_click_and_keeps_request_key(monkeypatch):
    from roo import main, slack_client

    client, calls = setup_client(monkeypatch, [
        (200, {"costPoints": 6}),
        (409, {"code": "roo_points_quote_changed", "costPoints": 12}),
        (200, {"costPoints": 12}),
        (200, {"status": "queued", "job_id": "article-1"}),
    ])
    card = await client.trigger_article_generation("UFOUNDER", "example.com", topic="AI", client_request_id="fixed-id")
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: client)
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {"team_id": "TMLAI", "user_id": "UROO"})
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(MLAI_BACKEND_URL="https://backend.test", ROO_API_KEY="test"))
    message = {"user": "UROO", "ts": "111.222", "text": card["message"], "blocks": deepcopy(card["blocks"])}
    agent = _agent_with_workflow_identity("UFOUNDER", "UFOUNDER")
    monkeypatch.setattr(main, "get_agent", lambda: agent)

    def update_message(**kwargs):
        text = kwargs["text"]
        if kwargs.get("parse") != "none":
            text = text.replace("example.com", "<http://example.com|example.com>")
        message.update(text=text, blocks=kwargs["blocks"])
        return {"ok": True, "channel": "C123", "ts": "111.222"}

    update = Mock(side_effect=update_message)
    history = Mock(side_effect=lambda **kwargs: {"ok": True, "messages": [deepcopy(message)]})
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: SimpleNamespace(chat_update=update, conversations_history=history))
    monkeypatch.setattr(main, "_remember_content_thread_context", Mock())
    monkeypatch.setattr(main, "_maybe_schedule_content_factory_watchdog", Mock())
    bind(card)
    action_payload = {
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"}, "message": deepcopy(message),
        "actions": [{"action_id": "confirm_article_price", "value": token(card)}],
    }
    result = await main._handle_article_price_confirmation(action_payload, "UOTHER")
    assert json.loads(result.body)["response_type"] == "ephemeral"
    assert len(calls) == 1
    result = await main._handle_article_price_confirmation(action_payload, "UFOUNDER")
    assert result.status_code == 200
    assert [call[0] for call in calls] == ["/api/v1/content/quote", "/api/v1/content/generate", "/api/v1/content/quote"]
    assert calls[1][1]["expected_cost_points"] == 6
    assert "12 Roo points" in update.call_args.kwargs["text"]
    assert update.call_args.kwargs["attachments"] == []
    with pytest.raises(ValueError, match="expired"):
        pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)
    action_payload["actions"][0]["value"] = update.call_args.kwargs["blocks"][1]["elements"][0]["value"]
    action_payload["message"] = deepcopy(message)
    await main._handle_article_price_confirmation(action_payload, "UFOUNDER")
    assert calls[-1][1]["expected_cost_points"] == 12
    assert {call[1]["client_request_id"] for call in calls} == {"fixed-id"}


@pytest.mark.parametrize("domain", ["mlai.au", "example.com"])
def test_progress_never_invents_price_or_debit(domain):
    text = build_content_factory_live_cost_text(domain)
    assert "free" not in text
    assert "deducted" not in text
    assert "4 Roo" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("action_id", ["confirm_topic", "select_alternative", "confirm_topic_btn_0"])
async def test_all_topic_buttons_display_quote_before_submission(monkeypatch, action_id):
    from roo import main, slack_client

    client, calls = setup_client(monkeypatch, [(200, {"costPoints": 12})])
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: client)
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {"team_id": "TMLAI", "user_id": "UROO"})
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(MLAI_BACKEND_URL="https://backend.test", ROO_API_KEY="test"))
    agent = _agent_with_workflow_identity("UFOUNDER", "UFOUNDER", revision=1)
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    update = Mock(return_value={"ok": True, "channel": "C123", "ts": "111.222"})
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: SimpleNamespace(
        chat_update=update,
        chat_postMessage=Mock(return_value={"ok": True, "channel": "C123", "ts": "111.222"}),
    ))
    watchdog = Mock()
    monkeypatch.setattr(main, "_maybe_schedule_content_factory_watchdog", watchdog)
    action = {"action_id": action_id, "value": "confirm:AI:job-7"}
    if action_id == "select_alternative":
        action["selected_option"] = {"value": action.pop("value")}
    if action_id == "confirm_topic_btn_0":
        action["value"] = "confirm_topic:job-7:0"
    payload = {
        "type": "block_actions", "user": {"id": "UFOUNDER"},
        "channel": {"id": "C123"}, "message": {"ts": "111.222"},
        "actions": [action],
    }
    result = await main._handle_slack_action_payload(SimpleNamespace(headers={}), payload)
    assert result.status_code == 200
    assert len(calls) == 1 and calls[0][0] == "/api/v1/content/quote"
    assert "12 Roo points" in update.call_args.kwargs["text"]
    assert update.call_args.kwargs["blocks"][1]["elements"][0]["action_id"] == "confirm_article_price"
    displayed_token = update.call_args.kwargs["blocks"][1]["elements"][0]["value"]
    assert pricing.get_confirmation(displayed_token, "UFOUNDER", **ORIGIN)["origin"] == ORIGIN
    watchdog.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["workspace", "channel", "thread", "message", "missing_thread", "container", "unbound"])
async def test_wrong_card_origin_cannot_dispatch_or_rewrite_destination(monkeypatch, change):
    from roo import main

    card = pricing.create_confirmation("/api/v1/content/jobs/job-7/confirm", {
        "slack_user_id": "UFOUNDER", "source_run_id": "job-7", "client_request_id": "stable-id",
    }, 6)
    if change != "unbound":
        bind(card, thread_ts="111.000")
    saved = deepcopy(pricing._confirmations[token(card)])
    payload = {
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"},
        "message": {"ts": "111.222", "thread_ts": "111.000"},
        "container": {"channel_id": "C123", "message_ts": "111.222"},
        "actions": [{"action_id": "confirm_article_price", "value": token(card)}],
    }
    if change == "workspace":
        payload["team"]["id"] = "TOTHER"
    elif change == "channel":
        payload["channel"]["id"] = payload["container"]["channel_id"] = "COTHER"
    elif change == "thread":
        payload["message"]["thread_ts"] = "111.999"
    elif change == "message":
        payload["message"]["ts"] = payload["container"]["message_ts"] = "111.999"
    elif change == "missing_thread":
        del payload["message"]["thread_ts"]
    elif change == "container":
        payload["container"]["message_ts"] = "111.999"
    constructor = Mock()
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", constructor)
    result = await main._handle_article_price_confirmation(payload, "UFOUNDER")
    assert json.loads(result.body)["response_type"] == "ephemeral"
    constructor.assert_not_called()
    assert pricing._confirmations[token(card)] == saved


@pytest.mark.parametrize("field,value", [
    ("workspace_id", "TOTHER"), ("channel_id", "COTHER"),
    ("thread_ts", "111.000"), ("message_ts", "111.333"),
])
def test_card_cannot_be_rebound_to_a_copied_origin(field, value):
    card = pricing.create_confirmation("/api/v1/content/generate", {"slack_user_id": "UFOUNDER"}, 6)
    bind(card)
    saved = deepcopy(pricing._confirmations[token(card)])
    with pytest.raises(ValueError, match="already bound"):
        bind(card, **{field: value})
    assert pricing._confirmations[token(card)] == saved


@pytest.mark.parametrize("response", [
    {"ok": False},
    {"ok": True, "channel": "COTHER", "ts": "111.222"},
    {"ok": True, "channel": "C123"},
    {"ok": True, "channel": "C123", "ts": "111.999"},
    {"ok": True, "channel": "C123", "ts": "111.222", "message": {"thread_ts": "111.999"}},
])
def test_unverified_card_delivery_never_activates_token(monkeypatch, response):
    from roo import slack_client

    card = pricing.create_confirmation("/api/v1/content/generate", {"slack_user_id": "UFOUNDER"}, 6)
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {"team_id": "TMLAI", "user_id": "UROO"})
    with pytest.raises(ValueError):
        slack_client.bind_article_price_message(
            response, text=card["message"], blocks=card["blocks"], channel="C123", thread_ts=None, message_ts="111.222",
        )
    with pytest.raises(ValueError, match="original message"):
        pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["slack", "chat"])
@pytest.mark.parametrize("thread_ts", [None, "111.000"])
@pytest.mark.parametrize("change", [None, "price", "topic", "label", "fallback", "attachments", "slack_defaults"])
async def test_delivered_card_content_is_verified_for_slack_and_chat(monkeypatch, transport, thread_ts, change):
    from roo import main, slack_client
    from roo.chat_actions import action_digest, handle_chat_action
    from fastapi import HTTPException

    workflow_thread = thread_ts or "111.222"
    agent = _agent_with_workflow_identity(
        "UFOUNDER", "UFOUNDER", thread_ts=workflow_thread,
    )
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    client, calls = setup_client(monkeypatch, [
        (200, {"costPoints": 12}), (200, {"status": "confirmed", "job_id": "article-1"}),
    ])
    card = await client.confirm_article_topic("job-7", "UFOUNDER", domain="example.com", option_index=1)
    with pytest.raises(ValueError, match="original message"):
        pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)
    message = {"user": "UROO", "ts": "111.222", "text": card["message"], "blocks": card["blocks"]}
    if thread_ts:
        message["thread_ts"] = thread_ts
    slack = MagicMock()
    slack.auth_test.return_value = {"ok": True, "team_id": "TMLAI", "user_id": "UROO", "bot_id": "BROO"}
    def post_message(**kwargs):
        # Slack's default URL parsing would rewrite the retained fallback text.
        text = kwargs["text"]
        if kwargs.get("parse") != "none":
            text = text.replace("example.com", "<http://example.com|example.com>")
        message.update(text=text, blocks=kwargs["blocks"])
        return {"ok": True, "channel": "C123", "ts": "111.222", "message": message}

    slack.chat_postMessage.side_effect = post_message
    slack.conversations_history.side_effect = lambda **kwargs: {"ok": True, "messages": [deepcopy(message)]}
    slack.conversations_replies.side_effect = lambda **kwargs: {"ok": True, "messages": [deepcopy(message)]}

    def update_message(**kwargs):
        message.update(text=kwargs["text"], blocks=kwargs["blocks"])
        return {"ok": True, "channel": "C123", "ts": "111.222"}

    slack.chat_update.side_effect = update_message
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: slack)
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {"team_id": "TMLAI", "user_id": "UROO"})
    # This is the real shared posting boundary used by normal agent replies
    # and internal Chat mentions, with only Slack's transport mocked.
    delivery = slack_client.post_message(
        "C123", card["message"], thread_ts=thread_ts, blocks=card["blocks"],
    )
    origin = {**ORIGIN, "thread_ts": thread_ts or "111.222"}
    from roo.skills.contracts import ContentFactoryConfirmationBinding
    assert delivery["ok"] is True
    assert agent.establish_delivered_confirmation(ContentFactoryConfirmationBinding(
        channel_id="C123", thread_ts=origin["thread_ts"],
        requested_by_slack_user_id="UFOUNDER", effective_slack_user_id="UFOUNDER",
        expected_identity_revision=1, price_confirmation_tokens=(token(card),),
    )) is True
    saved = pricing.get_confirmation(token(card), "UFOUNDER", **origin)
    assert saved["origin"] == origin
    if change == "price":
        message["text"] = message["text"].replace("12 Roo points", "6 Roo points")
        message["blocks"][0]["text"]["text"] = message["blocks"][0]["text"]["text"].replace("12 Roo points", "6 Roo points")
        message["blocks"][1]["elements"][0]["text"]["text"] = "Confirm 6 Roo points"
    elif change == "topic":
        message["blocks"][0]["text"]["text"] = "Generate a different article for another website?"
    elif change == "label":
        message["blocks"][1]["elements"][0]["text"]["text"] = "Confirm 6 Roo points"
    elif change == "fallback":
        message["text"] = message["text"].replace("12 Roo points", "6 Roo points")
    elif change == "attachments":
        message["attachments"] = [{"text": "This article now costs 6 Roo points."}]
    elif change == "slack_defaults":
        message["blocks"][0]["block_id"] = "slack-generated-id"
        message["blocks"][0]["text"]["emoji"] = True
    changed = change not in {None, "slack_defaults"}
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: client)
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(MLAI_BACKEND_URL="https://backend.test", ROO_API_KEY="test"))
    monkeypatch.setattr(main, "_remember_content_thread_context", Mock())
    monkeypatch.setattr(main, "_maybe_schedule_content_factory_watchdog", Mock())
    action = card["blocks"][1]["elements"][0]

    async def dispatch(payload):
        return await main._handle_slack_action_payload(SimpleNamespace(headers={}), payload)

    if transport == "slack":
        result = await dispatch({
            "type": "block_actions", "team": {"id": "TMLAI"}, "user": {"id": "UFOUNDER"},
            "channel": {"id": "C123"}, "message": message, "actions": [action],
            "container": {"channel_id": "C123", "message_ts": "111.222"},
        })
        if changed:
            assert json.loads(result.body)["response_type"] == "ephemeral"
        else:
            assert json.loads(result.body) == {}
    else:
        chat_payload = {
            **origin, "user_id": "UFOUNDER", "action_id": "confirm_article_price",
            "action_hash": action_digest(message, action), "perform": True, "value": "forged-token",
        }
        if changed:
            # A fresh digest of the edited bot-owned source does not establish
            # consent to the original stored price or request.
            with pytest.raises(HTTPException) as error:
                await handle_chat_action(chat_payload, client=slack, dispatch=dispatch)
            assert error.value.status_code == 403
        else:
            result = await handle_chat_action(chat_payload, client=slack, dispatch=dispatch)
            assert "confirmed price of 12 Roo points" in result["message"]["text"]
    if changed:
        assert len(calls) == 1
        slack.chat_update.assert_not_called()
        with pytest.raises(ValueError, match="expired"):
            pricing.get_confirmation(token(card), "UFOUNDER", **origin)
        return
    assert len(calls) == 2
    assert calls[-1][0] == "/api/v1/content/jobs/job-7/confirm"
    assert calls[-1][1] == saved["payload"]
    assert calls[-1][1]["expected_cost_points"] == 12
    assert "client_request_id" not in calls[-1][1]
    assert calls[-1][1]["source_run_id"] == "job-7"
    assert pricing.get_confirmation(token(card), "UFOUNDER", **origin) == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("effective_user", ["UFOUNDER", "UEFFECTIVE"])
async def test_paid_source_replay_preserves_original_six_point_quote_without_replacement_key(monkeypatch, effective_user):
    # The trusted backend has verified this source's original six-point debit
    # and persisted original-paid-key, despite the current new-run price of 12.
    # Its source-only contract deliberately does not expose or replace the key.
    client, calls = setup_client(monkeypatch, [
        (200, {"costPoints": 6}),
        (200, {"status": "confirmed", "job_id": "original-paid-article"}),
        (200, {"status": "confirmed", "job_id": "original-paid-article"}),
    ])
    card = await client.confirm_article_topic(
        "legacy-paid-source", effective_user, option_index=0,
        requested_by_slack_user_id="UFOUNDER",
    )
    bind(card)
    if effective_user != "UFOUNDER":
        with pytest.raises(ValueError, match="requesting user"):
            pricing.get_confirmation(token(card), effective_user, **ORIGIN)
    confirmed = pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)
    for _ in range(2):
        result = await client.submit_article_request(confirmed["endpoint"], confirmed["payload"])
        assert result["job_id"] == "original-paid-article"
    assert calls[0] == ("/api/v1/content/quote", {
        "slack_user_id": effective_user, "requested_by_slack_user_id": "UFOUNDER",
        "source_run_id": "legacy-paid-source",
    })
    assert [call[0] for call in calls[1:]] == ["/api/v1/content/jobs/legacy-paid-source/confirm"] * 2
    assert all("client_request_id" not in payload for _, payload in calls)
    assert all(payload["source_run_id"] == "legacy-paid-source" for _, payload in calls)
    assert all(payload["requested_by_slack_user_id"] == "UFOUNDER" for _, payload in calls)
    assert calls[1][1] == calls[2][1] == confirmed["payload"]
    assert calls[1][1]["expected_cost_points"] == 6


@pytest.mark.asyncio
async def test_source_reconfirmation_keeps_authoritative_source_key_resolution(monkeypatch):
    client, calls = setup_client(monkeypatch, [
        (200, {"costPoints": 6}),
        (409, {"code": "roo_points_quote_changed", "costPoints": 12}),
        (200, {"costPoints": 12}),
        (200, {"status": "confirmed", "job_id": "new-article"}),
    ])
    card = await client.confirm_article_topic("research-source", "UFOUNDER")
    bind(card)
    first = pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)
    refreshed = await client.submit_article_request(first["endpoint"], first["payload"])
    assert len(calls) == 3  # Quote refresh does not dispatch the newly priced article.
    assert refreshed["status"] == pricing.PRICE_CONFIRMATION_STATUS
    bind(refreshed)
    second = pricing.get_confirmation(token(refreshed), "UFOUNDER", **ORIGIN)
    await client.submit_article_request(second["endpoint"], second["payload"])
    assert all("client_request_id" not in payload for _, payload in calls)
    assert all(payload["source_run_id"] == "research-source" for _, payload in calls)
    assert calls[1][1]["expected_cost_points"] == 6
    assert calls[3][1]["expected_cost_points"] == 12


@pytest.mark.asyncio
async def test_explicit_original_source_key_is_forwarded_without_rewriting(monkeypatch):
    client, calls = setup_client(monkeypatch, [(200, {"costPoints": 6}), (200, {"status": "confirmed"})])
    card = await client.confirm_article_topic("paid-source", "UFOUNDER", client_request_id="original-paid-key")
    bind(card)
    record = pricing.get_confirmation(token(card), "UFOUNDER", **ORIGIN)
    await client.submit_article_request(record["endpoint"], record["payload"])
    assert all(payload["client_request_id"] == "original-paid-key" for _, payload in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("changed_snapshot", ["clicked", "source"])
async def test_both_click_snapshot_and_fresh_source_must_match_saved_card(monkeypatch, changed_snapshot):
    from roo import main, slack_client

    agent = _agent_with_workflow_identity("UFOUNDER", "UFOUNDER", revision=5)
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    card = pricing.create_confirmation("/api/v1/content/generate", {"slack_user_id": "UFOUNDER"}, 12)
    bind(card, identity_revision=5)
    clicked = {"user": "UROO", "ts": "111.222", "text": card["message"], "blocks": deepcopy(card["blocks"])}
    source = deepcopy(clicked)
    changed = clicked if changed_snapshot == "clicked" else source
    changed["text"] = changed["text"].replace("12 Roo points", "6 Roo points")
    read = Mock(return_value=source)
    monkeypatch.setattr(slack_client, "read_article_price_message", read)
    constructor = Mock()
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", constructor)
    result = await main._handle_article_price_confirmation({
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"}, "message": clicked,
        "actions": [{"action_id": "confirm_article_price", "value": token(card)}],
    }, "UFOUNDER")
    assert json.loads(result.body)["response_type"] == "ephemeral"
    read.assert_called_once_with(ORIGIN)
    constructor.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "author", "thread", "workspace", "api_failure"])
async def test_unverified_fresh_slack_source_never_submits(monkeypatch, failure):
    from roo import main, slack_client

    monkeypatch.setattr(main, "get_agent", lambda: SimpleNamespace(get_thread_context=lambda *args: {
        "requested_by_slack_user_id": "UFOUNDER", "effective_slack_user_id": "UFOUNDER",
        "identity_revision": 1,
    }))
    card = pricing.create_confirmation("/api/v1/content/generate", {"slack_user_id": "UFOUNDER"}, 12)
    bind(card)
    clicked = {"user": "UROO", "ts": "111.222", "text": card["message"], "blocks": deepcopy(card["blocks"])}
    source = deepcopy(clicked)
    if failure == "author":
        source["user"] = "UOTHER"
    elif failure == "thread":
        source["thread_ts"] = "111.000"
    slack = MagicMock()
    slack.conversations_history.return_value = {
        "ok": failure != "api_failure", "messages": [] if failure == "missing" else [source],
    }
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: slack)
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {
        "team_id": "TOTHER" if failure == "workspace" else "TMLAI", "user_id": "UROO",
    })
    constructor = Mock()
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", constructor)
    result = await main._handle_article_price_confirmation({
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"}, "message": clicked,
        "actions": [{"action_id": "confirm_article_price", "value": token(card)}],
    }, "UFOUNDER")
    assert json.loads(result.body)["response_type"] == "ephemeral"
    constructor.assert_not_called()


@pytest.mark.parametrize("where", ["submitted", "receipt"])
def test_changed_card_cannot_establish_initial_binding(where):
    card = pricing.create_confirmation("/api/v1/content/generate", {"slack_user_id": "UFOUNDER"}, 12)
    rendered = {"text": card["message"], "blocks": deepcopy(card["blocks"])}
    receipt = deepcopy(rendered)
    changed = rendered if where == "submitted" else receipt
    changed["blocks"][1]["elements"][0]["text"]["text"] = "Confirm 6 Roo points"
    with pytest.raises(pricing.ArticleConfirmationContentChangedError):
        pricing.bind_confirmation_card(rendered["blocks"], text=rendered["text"], delivered_message=receipt, **ORIGIN)
    assert token(card) not in pricing._confirmations


def test_price_confirmation_is_fenced_to_the_delivered_workflow_generation():
    def deliver(card, requester, effective, revision, message_ts):
        pricing.bind_confirmation_card(
            card["blocks"], text=card["message"], **{
                **ORIGIN, "message_ts": message_ts,
            },
        )
        pricing.bind_confirmation_workflow_generation(
            [token(card)], requested_by_slack_user_id=requester,
            effective_slack_user_id=effective, identity_revision=revision,
        )

    current = {
        "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
        "identity_revision": 5,
    }
    card_a1 = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
        "slack_user_id": "UA", "domain": "a.example", "topic": "A",
    }, 10)
    deliver(card_a1, "UA", "UA", 5, "111.333")
    token_a1 = token(card_a1)
    assert pricing.get_confirmation(
        token_a1, "UA", workflow_context=current,
        **{**ORIGIN, "message_ts": "111.333"},
    )

    # B's card is constructed but its delivery is pending or fails. It has no
    # origin binding, so it cannot supersede A's valid workflow.
    pending_b = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": "UB", "effective_slack_user_id": "UB",
        "slack_user_id": "UB", "domain": "b.example", "topic": "B",
    }, 20)
    with pytest.raises(ValueError, match="not delivered"):
        pricing.bind_confirmation_workflow_generation(
            [token(pending_b)], requested_by_slack_user_id="UB",
            effective_slack_user_id="UB", identity_revision=6,
        )
    assert pricing.get_confirmation(
        token_a1, "UA", workflow_context=current,
        **{**ORIGIN, "message_ts": "111.333"},
    )

    # B retries and receives a new card. Its confirmed delivery advances the
    # workflow generation; A's earlier token must now be stale.
    card_b = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": "UB", "effective_slack_user_id": "UB",
        "slack_user_id": "UB", "domain": "b.example", "topic": "B",
    }, 20)
    deliver(card_b, "UB", "UB", 6, "111.444")
    current = {
        "requested_by_slack_user_id": "UB", "effective_slack_user_id": "UB",
        "identity_revision": 6,
    }
    with pytest.raises(ValueError, match="stale workflow generation"):
        pricing.get_confirmation(
            token_a1, "UA", workflow_context=current,
            **{**ORIGIN, "message_ts": "111.333"},
        )
    assert pricing.get_confirmation(
        token(card_b), "UB", workflow_context=current,
        **{**ORIGIN, "message_ts": "111.444"},
    )["payload"]["requested_by_slack_user_id"] == "UB"

    # A becoming owner again at generation 7 must not revive A's gen-5 token.
    card_a3 = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
        "slack_user_id": "UA", "domain": "a.example", "topic": "A again",
    }, 10)
    deliver(card_a3, "UA", "UA", 7, "111.555")
    current = {
        "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
        "identity_revision": 7,
    }
    with pytest.raises(ValueError, match="stale workflow generation"):
        pricing.get_confirmation(
            token_a1, "UA", workflow_context=current,
            **{**ORIGIN, "message_ts": "111.333"},
        )
    assert pricing.get_confirmation(
        token(card_a3), "UA", workflow_context=current,
        **{**ORIGIN, "message_ts": "111.555"},
    )["payload"]["requested_by_slack_user_id"] == "UA"


@pytest.mark.asyncio
async def test_stale_price_token_is_rejected_before_slack_read_or_backend_submit(monkeypatch):
    import json
    from roo import main, slack_client

    card = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
        "slack_user_id": "UA", "domain": "a.example", "topic": "A",
    }, 10)
    bind(card)
    current_b = {
        "requested_by_slack_user_id": "UB", "effective_slack_user_id": "UB",
        "identity_revision": 2,
    }
    monkeypatch.setattr(main, "get_agent", lambda: SimpleNamespace(
        get_thread_context=lambda *args: current_b,
    ))
    read = Mock()
    monkeypatch.setattr(slack_client, "read_article_price_message", read)
    constructor = Mock()
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", constructor)

    result = await main._handle_article_price_confirmation({
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"},
        "message": {"ts": "111.222", "thread_ts": "111.222", "text": card["message"],
                    "blocks": deepcopy(card["blocks"])},
        "actions": [{"action_id": "confirm_article_price", "value": token(card)}],
    }, "UA")
    assert json.loads(result.body)["response_type"] == "ephemeral"
    read.assert_not_called()
    constructor.assert_not_called()


@pytest.mark.asyncio
async def test_price_handler_accepts_current_owner_and_submits_once(monkeypatch):
    from roo import main, slack_client

    card = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": "UB", "effective_slack_user_id": "UTARGET",
        "slack_user_id": "UTARGET", "domain": "b.example", "topic": "B",
    }, 20)
    pricing.bind_confirmation_card(card["blocks"], text=card["message"], **ORIGIN)
    pricing.bind_confirmation_workflow_generation(
        [token(card)], requested_by_slack_user_id="UB",
        effective_slack_user_id="UTARGET", identity_revision=2,
    )
    context = {
        "requested_by_slack_user_id": "UB", "effective_slack_user_id": "UTARGET",
        "identity_revision": 2,
    }
    monkeypatch.setattr(main, "get_agent", lambda: SimpleNamespace(
        get_thread_context=lambda *args: context,
    ))
    source = {"user": "UROO", "ts": "111.222", "thread_ts": "111.222",
              "text": card["message"], "blocks": deepcopy(card["blocks"])}
    monkeypatch.setattr(slack_client, "read_article_price_message", Mock(return_value=source))
    submit = AsyncMock(return_value={
        "status": "completed", "job_id": "job-b", "domain": "b.example",
    })
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: SimpleNamespace(
        submit_article_request=submit,
    ))
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test", MLAI_API_KEY="test",
    ))
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: SimpleNamespace(
        chat_update=Mock(return_value={"ok": True}),
    ))
    monkeypatch.setattr(main, "_remember_content_thread_context", Mock())
    monkeypatch.setattr(main, "_maybe_schedule_content_factory_watchdog", Mock())

    result = await main._handle_article_price_confirmation({
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"},
        "message": source,
        "actions": [{"action_id": "confirm_article_price", "value": token(card)}],
    }, "UB")
    assert result.status_code == 200
    submit.assert_awaited_once_with("/api/v1/content/generate", pricing._confirmations[token(card)]["payload"])


@pytest.mark.asyncio
async def test_owner_change_during_price_source_check_blocks_backend_submission(monkeypatch):
    from roo import main, slack_client

    card = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
        "slack_user_id": "UA", "domain": "a.example", "topic": "A",
    }, 10)
    bind(card)
    current = {
        "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
        "identity_revision": 1,
    }
    monkeypatch.setattr(main, "get_agent", lambda: SimpleNamespace(
        get_thread_context=lambda *args: current,
    ))
    source = {"user": "UROO", "ts": "111.222", "thread_ts": "111.222",
              "text": card["message"], "blocks": deepcopy(card["blocks"])}
    def read_source(origin):
        current.update(
            requested_by_slack_user_id="UB", effective_slack_user_id="UB",
            identity_revision=2,
        )
        return source
    monkeypatch.setattr(slack_client, "read_article_price_message", read_source)
    submit = AsyncMock(return_value={"status": "completed", "job_id": "job-a"})
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: SimpleNamespace(
        submit_article_request=submit,
    ))
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test", MLAI_API_KEY="test",
    ))

    result = await main._handle_article_price_confirmation({
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"},
        "message": source,
        "actions": [{"action_id": "confirm_article_price", "value": token(card)}],
    }, "UA")
    assert result.status_code == 200
    assert json.loads(result.body)["response_type"] == "ephemeral"
    submit.assert_not_awaited()


def _make_workflow_price_card(owner, effective, revision, message_ts):
    card = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": owner,
        "effective_slack_user_id": effective,
        "slack_user_id": effective,
        "domain": "example.com",
        "topic": "A paid article",
    }, 12)
    pricing.bind_confirmation_card(
        card["blocks"], text=card["message"], **{
            **ORIGIN, "message_ts": message_ts,
        },
    )
    pricing.bind_confirmation_workflow_generation(
        [token(card)], requested_by_slack_user_id=owner,
        effective_slack_user_id=effective, identity_revision=revision,
    )
    return card


def _workflow_generation(agent):
    saved = agent.get_thread_context("C123", "111.222")
    return {
        key: saved[key] for key in (
            "requested_by_slack_user_id", "effective_slack_user_id", "identity_revision",
        )
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("new_owner", ["UA", "UB"], ids=["same-user", "different-user"])
async def test_price_refresh_cannot_rebind_when_workflow_changes_during_backend_wait(
    monkeypatch, new_owner,
):
    from roo import slack_client

    main = _load_price_confirmation_handlers()
    agent_type = _load_agent_thread_context_type()
    agent = object.__new__(agent_type)
    agent._thread_skill_context = {}
    agent._thread_context_lock = RLock()
    for _ in range(5):
        agent.remember_thread_context(
            "content-factory", "C123", "111.222",
            requested_by_slack_user_id="UA", effective_slack_user_id="UA",
        )
    assert _workflow_generation(agent)["identity_revision"] == 5

    original = _make_workflow_price_card("UA", "UA", 5, "111.222")
    refreshed = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
        "slack_user_id": "UA", "domain": "example.com", "topic": "A paid article",
    }, 18, changed=True)
    source = {
        "user": "UROO", "ts": "111.222", "thread_ts": "111.222",
        "text": original["message"], "blocks": deepcopy(original["blocks"]),
    }
    assert pricing.get_confirmation(
        token(original), "UA", workflow_context=_workflow_generation(agent), **ORIGIN,
    )
    assert pricing.verify_confirmation_content(
        token(original), "UA", clicked_message=source, source_message=source,
        workflow_context=_workflow_generation(agent), **ORIGIN,
    )
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    def read_source(origin):
        return source
    monkeypatch.setattr(slack_client, "read_article_price_message", read_source)
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {
        "team_id": "TMLAI", "user_id": "UROO",
    })
    update = Mock(return_value={"ok": True, "channel": "C123", "ts": "111.222"})
    get_slack_client = Mock(return_value=SimpleNamespace(chat_update=update))
    monkeypatch.setattr(slack_client, "get_slack_client", get_slack_client)
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test", MLAI_API_KEY="test",
    ))
    backend_started = asyncio.Event()
    finish_backend = asyncio.Event()

    async def submit_article_request(*args, **kwargs):
        backend_started.set()
        await finish_backend.wait()
        return refreshed

    submit = AsyncMock(side_effect=submit_article_request)
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: SimpleNamespace(
        submit_article_request=submit,
    ))

    task = asyncio.create_task(main._handle_article_price_confirmation({
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"}, "message": source,
        "actions": [{"action_id": "confirm_article_price", "value": token(original)}],
    }, "UA"))
    try:
        await asyncio.wait_for(backend_started.wait(), timeout=5)
    except asyncio.TimeoutError:
        completed = await task
        pytest.fail(f"price callback ended before backend submission: {completed.body!r}")
        raise
    agent.remember_thread_context(
        "content-factory", "C123", "111.222",
        requested_by_slack_user_id=new_owner,
        effective_slack_user_id=new_owner,
    )
    newer_generation = _workflow_generation(agent)
    assert newer_generation["identity_revision"] == 6
    finish_backend.set()

    result = await task
    assert json.loads(result.body)["response_type"] == "ephemeral"
    submit.assert_awaited_once()
    get_slack_client.assert_not_called()
    assert _workflow_generation(agent) == newer_generation
    assert token(refreshed) not in pricing._confirmations
    with pytest.raises(ValueError):
        pricing.get_confirmation(
            token(refreshed), new_owner, workflow_context=newer_generation, **ORIGIN,
        )


@pytest.mark.asyncio
async def test_price_refresh_keeps_original_generation_and_invalidates_old_quote(monkeypatch):
    from roo import slack_client

    main = _load_price_confirmation_handlers()
    agent_type = _load_agent_thread_context_type()
    agent = object.__new__(agent_type)
    agent._thread_skill_context = {}
    agent._thread_context_lock = RLock()
    for _ in range(5):
        agent.remember_thread_context(
            "content-factory", "C123", "111.222",
            requested_by_slack_user_id="UA", effective_slack_user_id="UA",
        )
    original = _make_workflow_price_card("UA", "UA", 5, "111.222")
    refreshed = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
        "slack_user_id": "UA", "domain": "example.com", "topic": "A paid article",
    }, 18, changed=True)
    source = {
        "user": "UROO", "ts": "111.222", "thread_ts": "111.222",
        "text": original["message"], "blocks": deepcopy(original["blocks"]),
    }
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    monkeypatch.setattr(slack_client, "read_article_price_message", Mock(return_value=source))
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {
        "team_id": "TMLAI", "user_id": "UROO",
    })
    update = Mock(return_value={"ok": True, "channel": "C123", "ts": "111.222"})
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: SimpleNamespace(chat_update=update))
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test", MLAI_API_KEY="test",
    ))
    submit = AsyncMock(return_value=refreshed)
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: SimpleNamespace(
        submit_article_request=submit,
    ))

    result = await main._handle_article_price_confirmation({
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"}, "message": source,
        "actions": [{"action_id": "confirm_article_price", "value": token(original)}],
    }, "UA")
    assert result.status_code == 200
    submit.assert_awaited_once()
    update.assert_called_once()
    assert _workflow_generation(agent)["identity_revision"] == 5
    assert token(original) not in pricing._confirmations
    assert pricing.get_confirmation(
        token(refreshed), "UA", workflow_context=_workflow_generation(agent), **ORIGIN,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("late_change", [False, True], ids=["failed-delivery", "late-delivery"])
async def test_price_refresh_delivery_failure_or_late_binding_cannot_change_owner(
    monkeypatch, late_change,
):
    from roo import slack_client

    main = _load_price_confirmation_handlers()
    agent_type = _load_agent_thread_context_type()
    agent = object.__new__(agent_type)
    agent._thread_skill_context = {}
    agent._thread_context_lock = RLock()
    for _ in range(5):
        agent.remember_thread_context(
            "content-factory", "C123", "111.222",
            requested_by_slack_user_id="UA", effective_slack_user_id="UA",
        )
    original_generation = _workflow_generation(agent)
    original = _make_workflow_price_card("UA", "UA", 5, "111.222")
    refreshed = pricing.create_confirmation("/api/v1/content/generate", {
        "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
        "slack_user_id": "UA", "domain": "example.com", "topic": "A paid article",
    }, 18, changed=True)
    source = {
        "user": "UROO", "ts": "111.222", "thread_ts": "111.222",
        "text": original["message"], "blocks": deepcopy(original["blocks"]),
    }
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    monkeypatch.setattr(slack_client, "read_article_price_message", Mock(return_value=source))
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {
        "team_id": "TMLAI", "user_id": "UROO",
    })
    if late_change:
        def update(**kwargs):
            agent.remember_thread_context(
                "content-factory", "C123", "111.222",
                requested_by_slack_user_id="UB", effective_slack_user_id="UB",
            )
            return {"ok": True, "channel": "C123", "ts": "111.222"}
        update_message = Mock(side_effect=update)
    else:
        update_message = Mock(return_value={"ok": False})
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: SimpleNamespace(
        chat_update=update_message,
    ))
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test", MLAI_API_KEY="test",
    ))
    submit = AsyncMock(return_value=refreshed)
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: SimpleNamespace(
        submit_article_request=submit,
    ))

    result = await main._handle_article_price_confirmation({
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"}, "message": source,
        "actions": [{"action_id": "confirm_article_price", "value": token(original)}],
    }, "UA")
    assert json.loads(result.body)["response_type"] == "ephemeral"
    update_message.assert_called_once()
    assert token(refreshed) not in pricing._confirmations
    if late_change:
        assert _workflow_generation(agent) == {
            "requested_by_slack_user_id": "UB", "effective_slack_user_id": "UB",
            "identity_revision": 6,
        }
    else:
        assert _workflow_generation(agent) == original_generation


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "new_workflows",
    [
        (("UB", "job-b-new"),),
        (("UA", "job-a-new"),),
        (("UB", "job-b-new"), ("UA", "job-a-newer")),
    ],
    ids=["different-user", "same-user", "aba"],
)
@pytest.mark.parametrize(
    "backend_result",
    [
        {"status": "queued", "job_id": "job-a-old", "domain": "a.example"},
        {"status": "awaiting_delivery_mode", "job_id": "job-a-old", "domain": "a.example"},
    ],
    ids=["informational-result", "actionable-delivery-follow-up"],
)
async def test_delayed_accepted_price_response_cannot_overwrite_newer_thread_workflow(
    monkeypatch, new_workflows, backend_result,
):
    from roo import slack_client

    main = _load_price_confirmation_handlers()
    agent_type = _load_agent_thread_context_type()
    agent = object.__new__(agent_type)
    agent._thread_skill_context = {}
    agent._thread_context_lock = RLock()
    for _ in range(5):
        agent.remember_thread_context(
            "content-factory", "C123", "111.222",
            requested_by_slack_user_id="UA", effective_slack_user_id="UA",
        )
    original = _make_workflow_price_card("UA", "UA", 5, "111.222")
    source = {
        "user": "UROO", "ts": "111.222", "thread_ts": "111.222",
        "text": original["message"], "blocks": deepcopy(original["blocks"]),
    }
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    monkeypatch.setattr(slack_client, "read_article_price_message", Mock(return_value=source))
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {
        "team_id": "TMLAI", "user_id": "UROO",
    })
    update = Mock(return_value={"ok": True, "channel": "C123", "ts": "111.222"})
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: SimpleNamespace(chat_update=update))
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test", MLAI_API_KEY="test",
    ))
    backend_started = asyncio.Event()
    finish_backend = asyncio.Event()

    async def submit_article_request(*args, **kwargs):
        backend_started.set()
        await finish_backend.wait()
        return backend_result

    submit = AsyncMock(side_effect=submit_article_request)
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: SimpleNamespace(
        submit_article_request=submit,
    ))
    main._maybe_schedule_content_factory_watchdog = Mock()

    task = asyncio.create_task(main._handle_article_price_confirmation({
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"}, "message": source,
        "actions": [{"action_id": "confirm_article_price", "value": token(original)}],
    }, "UA"))
    await asyncio.wait_for(backend_started.wait(), timeout=5)

    # Another authorized request establishes a different workflow while the
    # old paid request is in flight. This advances the real agent revision.
    for index, (new_owner, new_job) in enumerate(new_workflows):
        agent.remember_thread_context(
            "content-factory", "C123", "111.222", domain=f"new-{index}.example",
            workflow="scan", active_job_id=new_job,
            requested_by_slack_user_id=new_owner, effective_slack_user_id=new_owner,
        )
    newer = dict(agent.get_thread_context("C123", "111.222"))
    assert newer["identity_revision"] == 5 + len(new_workflows)
    finish_backend.set()

    result = await task
    current = agent.get_thread_context("C123", "111.222")
    assert current == newer
    assert result.status_code == 200
    assert json.loads(result.body)["response_type"] == "ephemeral"
    assert "earlier workflow" in json.loads(result.body)["text"].lower()
    if backend_result["status"] == "awaiting_delivery_mode":
        assert "accepted" in json.loads(result.body)["text"].lower()
        assert "delivery details" in json.loads(result.body)["text"].lower()
    else:
        assert "generating article" in json.loads(result.body)["text"].lower()
    update.assert_not_called()
    main._maybe_schedule_content_factory_watchdog.assert_not_called()
    with pytest.raises(ValueError, match="confirmation"):
        pricing.get_confirmation(
            token(original), "UA", workflow_context=newer, **ORIGIN,
        )


@pytest.mark.asyncio
async def test_current_price_response_records_job_and_delivery_prompt(monkeypatch):
    from roo import slack_client

    main = _load_price_confirmation_handlers()
    agent_type = _load_agent_thread_context_type()
    agent = object.__new__(agent_type)
    agent._thread_skill_context = {}
    agent._thread_context_lock = RLock()
    for _ in range(5):
        agent.remember_thread_context(
            "content-factory", "C123", "111.222",
            requested_by_slack_user_id="UA", effective_slack_user_id="UA",
        )
    original = _make_workflow_price_card("UA", "UA", 5, "111.222")
    source = {
        "user": "UROO", "ts": "111.222", "thread_ts": "111.222",
        "text": original["message"], "blocks": deepcopy(original["blocks"]),
    }
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    monkeypatch.setattr(slack_client, "read_article_price_message", Mock(return_value=source))
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {
        "team_id": "TMLAI", "user_id": "UROO",
    })
    update = Mock(return_value={"ok": True, "channel": "C123", "ts": "111.222"})
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: SimpleNamespace(chat_update=update))
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test", MLAI_API_KEY="test",
    ))
    submit = AsyncMock(return_value={
        "status": "awaiting_delivery_mode", "job_id": "job-a", "domain": "a.example",
    })
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: SimpleNamespace(
        submit_article_request=submit,
    ))
    main._maybe_schedule_content_factory_watchdog = Mock()

    result = await main._handle_article_price_confirmation({
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"}, "message": source,
        "actions": [{"action_id": "confirm_article_price", "value": token(original)}],
    }, "UA")

    current = agent.get_thread_context("C123", "111.222")
    assert result.status_code == 200
    assert current["requested_by_slack_user_id"] == "UA"
    assert current["effective_slack_user_id"] == "UA"
    assert current["identity_revision"] == 5
    assert current["workflow"] == "awaiting_delivery_mode"
    assert current["active_job_id"] == "job-a"
    update.assert_called_once()
    action_values = [
        json.loads(element["value"])
        for block in update.call_args.kwargs["blocks"]
        if block.get("type") == "actions"
        for element in block.get("elements", [])
    ]
    assert len(action_values) == 2
    assert all(value["requested_by_slack_user_id"] == "UA" for value in action_values)
    assert all(value["effective_slack_user_id"] == "UA" for value in action_values)
    assert all(value["identity_revision"] == 5 for value in action_values)


@pytest.mark.asyncio
async def test_late_progress_attachment_cannot_replace_newer_thread_workflow(monkeypatch):
    from roo.clients import mlai_backend

    handlers = _load_price_confirmation_handlers()
    agent_type = _load_agent_thread_context_type()
    agent = object.__new__(agent_type)
    agent._thread_skill_context = {}
    agent._thread_context_lock = RLock()
    agent.remember_thread_context(
        "content-factory", "C123", "111.222", domain="old.example",
        workflow="write", active_job_id="old-job",
        requested_by_slack_user_id="UA", effective_slack_user_id="UA",
    )
    old_context = agent.get_thread_context("C123", "111.222")
    expected_generation = {
        key: old_context[key]
        for key in (
            "requested_by_slack_user_id", "effective_slack_user_id", "identity_revision",
        )
    }
    attach_started = asyncio.Event()
    finish_attach = asyncio.Event()
    attached = []

    class SlowBackend:
        def __init__(self, **kwargs):
            pass

        async def attach_content_progress_message(self, job_id, **kwargs):
            attached.append((job_id, kwargs))
            attach_started.set()
            await finish_attach.wait()

    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", SlowBackend)
    monkeypatch.setattr(handlers, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test", MLAI_API_KEY="test",
    ))
    monkeypatch.setattr(handlers, "get_agent", lambda: agent)

    attach_task = asyncio.create_task(handlers._maybe_attach_content_factory_progress(
        {
            "content_factory_progress_job_id": "old-job",
            "content_factory_domain": "old.example",
            "content_factory_workflow": "write",
        },
        {"ok": True, "ts": "222.333"},
        channel_id="C123",
        thread_ts="111.222",
        expected_generation=expected_generation,
    ))
    await attach_started.wait()
    agent.remember_thread_context(
        "content-factory", "C123", "111.222", domain="new.example",
        workflow="research", active_job_id="new-job",
        requested_by_slack_user_id="UB", effective_slack_user_id="UB",
    )
    newer_context = agent.get_thread_context("C123", "111.222")
    finish_attach.set()
    await attach_task

    assert len(attached) == 1 and attached[0][0] == "old-job"
    assert agent.get_thread_context("C123", "111.222") == newer_context


@pytest.mark.asyncio
async def test_slack_update_failure_after_acceptance_keeps_idempotent_retry(monkeypatch):
    from roo import slack_client

    main = _load_price_confirmation_handlers()
    agent_type = _load_agent_thread_context_type()
    agent = object.__new__(agent_type)
    agent._thread_skill_context = {}
    agent._thread_context_lock = RLock()
    for _ in range(5):
        agent.remember_thread_context(
            "content-factory", "C123", "111.222",
            requested_by_slack_user_id="UA", effective_slack_user_id="UA",
        )
    original = _make_workflow_price_card("UA", "UA", 5, "111.222")
    source = {
        "user": "UROO", "ts": "111.222", "thread_ts": "111.222",
        "text": original["message"], "blocks": deepcopy(original["blocks"]),
    }
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    monkeypatch.setattr(slack_client, "read_article_price_message", Mock(return_value=source))
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {
        "team_id": "TMLAI", "user_id": "UROO",
    })
    update = Mock(side_effect=[RuntimeError("offline"), {"ok": True}])
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: SimpleNamespace(chat_update=update))
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test", MLAI_API_KEY="test",
    ))
    accepted = {"status": "queued", "job_id": "job-a", "domain": "a.example"}
    submit = AsyncMock(return_value=accepted)
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: SimpleNamespace(
        submit_article_request=submit,
    ))
    main._maybe_schedule_content_factory_watchdog = Mock()
    payload = {
        "team": {"id": "TMLAI"}, "channel": {"id": "C123"}, "message": source,
        "actions": [{"action_id": "confirm_article_price", "value": token(original)}],
    }

    first = await main._handle_article_price_confirmation(payload, "UA")
    assert first.status_code == 200
    assert json.loads(first.body)["response_type"] == "ephemeral"
    assert "could not refresh" in json.loads(first.body)["text"]
    current = agent.get_thread_context("C123", "111.222")
    assert current["active_job_id"] == "job-a"
    assert current["identity_revision"] == 5
    assert pricing.get_confirmation(
        token(original), "UA", workflow_context={
            "requested_by_slack_user_id": "UA", "effective_slack_user_id": "UA",
            "identity_revision": 5,
        }, **ORIGIN,
    )

    second = await main._handle_article_price_confirmation(payload, "UA")
    assert second.status_code == 200
    assert submit.await_count == 2
    assert submit.await_args_list[0].args == submit.await_args_list[1].args
    assert submit.await_args_list[0].kwargs == submit.await_args_list[1].kwargs
    assert update.call_count == 2


def test_generation_conditional_context_update_is_atomic_with_new_owner_establishment():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    agent_type = _load_agent_thread_context_type()
    agent = object.__new__(agent_type)
    agent._thread_skill_context = {}
    agent._thread_context_lock = RLock()
    agent.remember_thread_context(
        "content-factory", "C123", "111.222", domain="a.example",
        workflow="quote", requested_by_slack_user_id="UA",
        effective_slack_user_id="UA",
    )
    expected = dict(agent.get_thread_context("C123", "111.222"))
    barrier = Barrier(2)

    def apply_old_completion():
        barrier.wait()
        return agent.remember_thread_context_if_generation(
            "C123", "111.222", expected_generation=expected,
            domain="old.example", workflow="write", active_job_id="job-old",
        )

    def establish_new_owner():
        barrier.wait()
        agent.remember_thread_context(
            "content-factory", "C123", "111.222", domain="b.example",
            workflow="scan", active_job_id="job-new",
            requested_by_slack_user_id="UB", effective_slack_user_id="UB",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        old = pool.submit(apply_old_completion)
        new = pool.submit(establish_new_owner)
        old.result(timeout=5)
        new.result(timeout=5)

    current = agent.get_thread_context("C123", "111.222")
    assert current["requested_by_slack_user_id"] == "UB"
    assert current["effective_slack_user_id"] == "UB"
    assert current["identity_revision"] == expected["identity_revision"] + 1
    assert current["workflow"] == "scan"
    assert current["active_job_id"] == "job-new"
    assert agent.remember_thread_context_if_generation(
        "C123", "111.222", expected_generation=expected,
        domain="old.example", workflow="write", active_job_id="job-old",
    ) is False
