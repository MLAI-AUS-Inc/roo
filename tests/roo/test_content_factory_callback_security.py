"""Offline callback branch tests, without importing unrelated app startup code.

Execute the actual main.py functions/branches from its AST. This keeps the
security decisions and side-effect ordering under test on Windows, where the
full endpoint suites cannot import the Unix-only payment reminder dependency.
The full ingress tests remain in test_content_factory_article_flow.py and
test_slack_security.py; this harness does not replace those integration checks.
"""
import ast
import asyncio
import copy
import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.responses import JSONResponse

from roo import content_factory_identity as identity
from roo import slack_client
from roo.clients import mlai_backend
from roo.content_factory_progress import normalize_content_factory_domain


MAIN = Path(__file__).resolve().parents[2] / "roo-standalone/roo/main.py"


def load_callback_code(namespace):
    tree = ast.parse(MAIN.read_text(encoding="utf-8"))
    names = {
        "_ContentFactoryActionContext", "_content_factory_thread_context",
        "_resolve_content_factory_action_context", "_enforce_content_factory_action_owner",
        "_content_factory_action_denied_response", "_handle_mention",
        "slack_actions", "_run_background_content_factory_action",
    }
    nodes = [node for node in tree.body if getattr(node, "name", None) in names]
    for node in nodes:
        if getattr(node, "name", None) == "slack_actions":
            node.decorator_list = []
    handler = next(node for node in tree.body if getattr(node, "name", None) == "_handle_slack_action_payload")
    branches = [
        node for node in handler.body if isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name) and node.test.left.id == "action_id"
        and isinstance(node.test.comparators[0], ast.Constant)
        and node.test.comparators[0].value in {"publish_content_pr", "confirm_content_factory"}
    ]
    assert len(branches) == 2
    dispatch = ast.parse('''async def dispatch(payload, user_id):
    actions = payload["actions"]
    action_id = actions[0]["action_id"]
    channel_id = payload["channel"]["id"]
    thread_ts = payload["message"].get("thread_ts") or payload["message"].get("ts")
''').body[0]
    dispatch.body.extend(branches)
    namespace.update(vars(identity))
    namespace.update(__name__="roo._callback_test", __package__="roo", JSONResponse=JSONResponse)
    module = ast.fix_missing_locations(ast.Module(body=nodes + [dispatch], type_ignores=[]))
    exec(compile(module, str(MAIN), "exec"), namespace)
    return SimpleNamespace(**namespace)


@pytest.fixture
def callback(monkeypatch):
    import hashlib
    import json
    from dataclasses import dataclass
    from typing import Any, Optional

    events, scheduled = [], []
    saved = {"requested_by_slack_user_id": "UOWNER", "effective_slack_user_id": "UOWNER"}
    backend = SimpleNamespace(resolve_content_thread=AsyncMock(return_value={
        "resolution": "ready", "job_id": "source-job", "domain": "example.com",
        "requested_by_slack_user_id": "UOWNER", "effective_slack_user_id": "UOWNER",
    }))

    async def resolve(**kwargs):
        events.append("verify")
        return await backend.resolve_content_thread(**kwargs)

    def schedule(coro):
        events.append("schedule")
        scheduled.append(coro)

    resume = AsyncMock()
    async def accepted_handoff(*args, **kwargs):
        context = kwargs.get("callback_context")
        if context is not None and context.publish_submission is not None:
            context.publish_submission.submitted = True
    resume.side_effect = accepted_handoff
    receipt_store = SimpleNamespace(claim_lease=Mock(return_value=1.0), release=Mock())
    remember = Mock(side_effect=lambda *args, **kwargs: events.append("remember"))
    update = Mock(side_effect=lambda **kwargs: events.append("update"))
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: SimpleNamespace(resolve_content_thread=resolve))
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: SimpleNamespace(chat_update=update))
    import asyncio as asyncio_module

    ns = dict(
        json=json, hashlib=hashlib, dataclass=dataclass, Any=Any, Optional=Optional,
        Request=Any, Depends=lambda dependency: None,
        verify_slack_signature=lambda: True,
        get_agent=lambda: SimpleNamespace(
            get_thread_context=lambda *args: saved,
            _thread_context_guard=nullcontext,
            _get_skill_by_name=lambda name: content_skill() if name == "content-factory" else None,
        ),
        get_settings=lambda: SimpleNamespace(
            MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test",
            MLAI_API_KEY="test", SLACK_RECEIPTS_DB_PATH="receipts.db",
            SLACK_RECEIPT_TTL_SECONDS=600,
        ),
        get_slack_receipt_store=lambda path: receipt_store,
        _remember_content_thread_context=remember,
        _content_factory_declared_action_params=lambda: {"domain", "topic", "job_id"},
        _handle_mention_with_context=resume,
        BackendActorContext=lambda **kwargs: kwargs,
        use_backend_actor_context=lambda context: nullcontext(),
        asyncio=SimpleNamespace(create_task=schedule, to_thread=asyncio_module.to_thread),
        start_slack_action=lambda coro: (events.append("tracked"), scheduled.append(coro)),
        _is_duplicate_slack_request=lambda request: bool(
            getattr(getattr(request, "state", None), "slack_duplicate", False)
        ),
        _handle_slack_action_payload=AsyncMock(return_value=JSONResponse(content={})),
        post_ephemeral=Mock(),
        post_message=Mock(), normalize_content_factory_domain=normalize_content_factory_domain,
    )
    code = load_callback_code(ns)
    payload = {
        "channel": {"id": "C123"},
        "message": {"ts": "222.333", "thread_ts": "111.222", "text": "Article ready", "blocks": []},
        "actions": [{"action_id": "publish_content_pr", "value": json.dumps({
            "job_id": "source-job", "domain": "example.com", "slack_user_id": "UOWNER",
            "channel_id": "C123", "thread_ts": "111.222",
        })}],
    }
    context = SimpleNamespace(
        code=code, payload=payload, saved=saved, backend=backend, events=events,
        scheduled=scheduled, remember=remember, update=update, resume=resume, ns=ns,
        receipt_store=receipt_store,
    )
    yield context
    for coro in scheduled:
        coro.close()


@pytest.mark.asyncio
async def test_signed_publish_ingress_acknowledges_before_slow_action_and_deduplicates(callback):
    import json

    started = asyncio.Event()
    release = asyncio.Event()
    handled = []

    async def slow_action(request, payload):
        handled.append(payload)
        started.set()
        await release.wait()
        return JSONResponse(content={})

    callback.code.slack_actions.__globals__["_handle_slack_action_payload"] = slow_action
    payload = {
        "actions": [{"action_id": "publish_content_pr", "value": "{}"}],
        "user": {"id": "UOWNER"},
        "channel": {"id": "C123"},
    }

    class FakeRequest:
        def __init__(self, duplicate=False):
            self.state = SimpleNamespace(slack_duplicate=duplicate)

        async def form(self):
            return {"payload": json.dumps(payload)}

    response = await callback.code.slack_actions(FakeRequest())
    assert response.status_code == 200
    assert handled == []
    assert callback.events == ["tracked"]
    assert len(callback.scheduled) == 1

    background = asyncio.ensure_future(callback.scheduled.pop())
    await started.wait()
    assert len(handled) == 1

    duplicate = await callback.code.slack_actions(FakeRequest(duplicate=True))
    assert duplicate.status_code == 200
    assert len(callback.scheduled) == 0
    assert len(handled) == 1

    release.set()
    await background


@pytest.mark.asyncio
async def test_shutdown_drain_tracks_verification_and_executor_handoff(callback):
    import json
    from roo import slack_action_tasks

    verify_gate, handoff_gate = asyncio.Event(), asyncio.Event()
    verifying, handing_off = asyncio.Event(), asyncio.Event()
    ready = callback.backend.resolve_content_thread.return_value

    async def slow_verify(**kwargs):
        verifying.set()
        await verify_gate.wait()
        return ready

    async def slow_handoff(*args, **kwargs):
        handing_off.set()
        await handoff_gate.wait()
        kwargs["callback_context"].publish_submission.submitted = True

    callback.backend.resolve_content_thread.side_effect = slow_verify
    callback.resume.side_effect = slow_handoff
    callback.code.slack_actions.__globals__["start_slack_action"] = slack_action_tasks.start
    callback.code.slack_actions.__globals__["_handle_slack_action_payload"] = (
        lambda request, payload: callback.code.dispatch(payload, payload["user"]["id"])
    )
    callback.payload["user"] = {"id": "UOWNER"}

    class Request:
        state = SimpleNamespace(slack_duplicate=False)

        async def form(self):
            return {"payload": json.dumps(callback.payload)}

    response = await callback.code.slack_actions(Request())
    assert response.status_code == 200
    await asyncio.wait_for(verifying.wait(), 1)
    draining = asyncio.create_task(slack_action_tasks.drain(timeout_seconds=5))
    await asyncio.sleep(0)
    assert not draining.done()
    verify_gate.set()
    await asyncio.wait_for(handing_off.wait(), 1)
    await asyncio.sleep(0)
    assert not draining.done()
    assert callback.update.call_count == 0
    handoff_gate.set()
    await asyncio.wait_for(draining, 1)
    assert callback.update.call_count == 1


@pytest.mark.asyncio
async def test_async_publish_denial_uses_verified_original_thread(callback):
    callback.code.slack_actions.__globals__["_handle_slack_action_payload"] = AsyncMock(
        return_value=JSONResponse(content={"response_type": "ephemeral", "text": "This action is stale."})
    )
    callback.payload["user"] = {"id": "UOWNER"}
    await callback.code._run_background_content_factory_action(object(), callback.payload)
    callback.ns["post_ephemeral"].assert_called_once_with(
        channel="C123", user="UOWNER", text="This action is stale.",
        thread_ts="111.222",
    )


@pytest.mark.asyncio
async def test_publish_verification_cannot_replace_a_newer_workflow(callback):
    async def replace_workflow(**kwargs):
        callback.saved.update(identity_revision=2, active_job_id="newer")
        return callback.backend.resolve_content_thread.return_value

    callback.saved["identity_revision"] = 1
    callback.backend.resolve_content_thread.side_effect = replace_workflow
    response = await callback.code.dispatch(callback.payload, "UOWNER")
    assert b"ephemeral" in response.body
    callback.receipt_store.claim_lease.assert_not_called()
    callback.remember.assert_not_called()
    callback.resume.assert_not_awaited()

@pytest.mark.asyncio
async def test_background_content_factory_failure_reports_safe_ephemeral(callback):
    callback.code.slack_actions.__globals__["_handle_slack_action_payload"] = AsyncMock(
        side_effect=RuntimeError("backend token should never be exposed")
    )
    callback.payload["user"] = {"id": "UOWNER"}

    await callback.code._run_background_content_factory_action(object(), callback.payload)

    callback.ns["post_ephemeral"].assert_called_once_with(
        channel="C123", user="UOWNER",
        text="I couldn't complete that action. Please try again.",
        thread_ts="111.222",
    )


@pytest.mark.asyncio
async def test_publish_retry_after_verification_timeout_reuses_verified_workflow(callback):
    calls = []

    async def flaky_resolver(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise TimeoutError("backend unavailable")
        return {
            "resolution": "ready", "job_id": "source-job", "domain": "example.com",
            "requested_by_slack_user_id": "UOWNER", "effective_slack_user_id": "UOWNER",
        }

    callback.backend.resolve_content_thread.side_effect = flaky_resolver
    before = copy.deepcopy(callback.saved)

    failed = await callback.code.dispatch(callback.payload, "UOWNER")

    assert b"Try again later" in failed.body
    assert callback.saved == before
    callback.receipt_store.claim_lease.assert_not_called()
    assert not callback.scheduled

    retried = await callback.code.dispatch(callback.payload, "UOWNER")

    assert retried.status_code == 200
    assert len(calls) == 2 and calls[0] == calls[1]
    assert callback.events[-3:] == ["verify", "remember", "update"]
    assert not callback.scheduled
    callback.receipt_store.claim_lease.assert_called_once()
    callback.resume.assert_awaited_once()


@pytest.mark.asyncio
async def test_concurrent_verified_publish_callbacks_share_one_atomic_claim(callback, tmp_path):
    from roo.slack_security import SlackRequestReceiptStore

    store = SlackRequestReceiptStore(str(tmp_path / "callback-receipts.sqlite3"))
    callback.code.dispatch.__globals__["get_slack_receipt_store"] = lambda _path: store
    barrier = asyncio.Barrier(2)

    async def resolve_together(**kwargs):
        await barrier.wait()
        return {
            "resolution": "ready", "job_id": "source-job", "domain": "example.com",
            "requested_by_slack_user_id": "UOWNER", "effective_slack_user_id": "UOWNER",
        }

    callback.backend.resolve_content_thread.side_effect = resolve_together
    async def accepted_submission(*args, **kwargs):
        kwargs["callback_context"].publish_submission.submitted = True
    callback.resume.side_effect = accepted_submission

    responses = await asyncio.gather(
        callback.code.dispatch(copy.deepcopy(callback.payload), "UOWNER"),
        callback.code.dispatch(copy.deepcopy(callback.payload), "UOWNER"),
    )

    assert all(response.status_code == 200 for response in responses)
    assert sum(b"already being processed" in response.body for response in responses) == 1
    assert not callback.scheduled
    callback.remember.assert_called_once()
    callback.update.assert_called_once()
    assert callback.events.count("verify") == 2
    callback.resume.assert_awaited_once()


def test_publish_claim_expires_for_retry_after_worker_loss(tmp_path):
    from roo.slack_security import SlackRequestReceiptStore

    store = SlackRequestReceiptStore(str(tmp_path / "callback-receipts.sqlite3"))
    fingerprint = "a" * 64

    assert store.claim(fingerprint, now=100, ttl_seconds=600)
    assert not store.claim(fingerprint, now=699, ttl_seconds=600)
    assert store.claim(fingerprint, now=700, ttl_seconds=600)


def change_value(callback, **changes):
    import json
    value = json.loads(callback.payload["actions"][0]["value"])
    value.update(changes)
    callback.payload["actions"][0]["value"] = json.dumps(value)


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_authorized_publish_verifies_before_all_effects(callback, legacy):
    if legacy:
        callback.saved.clear()
    else:
        # A child can be cached while the button refers to its source bundle.
        callback.saved["active_job_id"] = "child-publishing-job"
    response = await callback.code.dispatch(callback.payload, "UOWNER")
    assert response.status_code == 200
    assert callback.events == ["verify", "remember", "update"]
    callback.backend.resolve_content_thread.assert_awaited_once_with(
        slack_user_id="UOWNER", slack_channel_id="C123", slack_thread_ts="111.222",
        requested_action="publish_pr", domain="example.com",
    )
    callback.resume.assert_awaited_once()
    event = callback.resume.call_args.args[0]
    trusted = callback.resume.call_args.kwargs["callback_context"]
    assert event["param_overrides"] == {"action": "publish_pr", "domain": "example.com"}
    assert trusted.job_id == "source-job" and trusted.requester_id == "UOWNER"


@pytest.mark.asyncio
async def test_verified_publish_job_is_atomically_reserved_before_side_effects(callback):
    claim_results = iter([True, False])

    def claim(*args, **kwargs):
        callback.events.append("reserve")
        return next(claim_results)

    callback.receipt_store.claim_lease = Mock(side_effect=lambda *args, **kwargs: 1.0 if claim(*args, **kwargs) else None)

    first = await callback.code.dispatch(callback.payload, "UOWNER")
    assert first.status_code == 200
    assert callback.receipt_store.claim_lease.call_count == 1
    first_key = callback.receipt_store.claim_lease.call_args.args[0]
    assert len(first_key) == 64
    assert callback.receipt_store.claim_lease.call_args.kwargs["lease_seconds"] >= 600
    assert callback.events == ["verify", "reserve", "remember", "update"]

    before = copy.deepcopy(callback.saved)
    second = await callback.code.dispatch(callback.payload, "UOWNER")
    assert second.status_code == 200
    assert b"already being processed" in second.body
    assert callback.receipt_store.claim_lease.call_count == 2
    assert callback.receipt_store.claim_lease.call_args.args[0] == first_key
    assert callback.events == ["verify", "reserve", "remember", "update", "verify", "reserve"]
    assert callback.saved == before
    callback.remember.assert_called_once()
    callback.update.assert_called_once()
    assert not callback.scheduled


@pytest.mark.asyncio
async def test_pre_submission_handoff_releases_fenced_claim_for_retry(callback):
    tokens = iter([1.0, 2.0])
    callback.receipt_store.claim_lease.side_effect = lambda *args, **kwargs: next(tokens)
    callback.resume.side_effect = None  # A completed handoff with no backend submission.

    await callback.code.dispatch(callback.payload, "UOWNER")
    callback.receipt_store.release.assert_called_once()
    callback.update.assert_not_called()
    fingerprint = callback.receipt_store.claim_lease.call_args.args[0]
    assert callback.receipt_store.release.call_args.args == (fingerprint,)
    assert callback.receipt_store.release.call_args.kwargs == {"claim_token": 1.0}

    await callback.code.dispatch(callback.payload, "UOWNER")
    assert callback.receipt_store.claim_lease.call_count == 2
    assert callback.resume.await_count == 2


@pytest.mark.asyncio
async def test_definitive_publish_rejection_releases_claim_and_keeps_retry_button(callback):
    callback.payload["message"]["blocks"] = [{
        "type": "actions", "elements": [{"action_id": "publish_content_pr", "value": "source-job"}],
    }]
    async def rejected_handoff(*args, **kwargs):
        kwargs["callback_context"].publish_submission.mark_rejected()

    callback.resume.side_effect = rejected_handoff
    response = await callback.code.dispatch(callback.payload, "UOWNER")

    assert response.status_code == 200
    callback.receipt_store.release.assert_called_once()
    callback.update.assert_called_once()
    updated_blocks = callback.update.call_args.kwargs["blocks"]
    actions = [
        element
        for block in updated_blocks if block.get("type") == "actions"
        for element in block.get("elements", [])
    ]
    assert any(item.get("action_id") == "publish_content_pr" for item in actions)
    context = updated_blocks[-1]["elements"][0]["text"]
    assert "authorization is required" in context
    assert "Publishing" not in context


@pytest.mark.asyncio
async def test_connection_rejection_keeps_retry_button_without_github_auth_guidance(callback):
    callback.payload["message"]["blocks"] = [{
        "type": "actions", "elements": [{"action_id": "publish_content_pr", "value": "source-job"}],
    }]

    async def unavailable_handoff(*args, **kwargs):
        state = kwargs["callback_context"].publish_submission
        state.mark_request_started()
        state.mark_rejected("connection_unavailable")

    callback.resume.side_effect = unavailable_handoff
    response = await callback.code.dispatch(callback.payload, "UOWNER")

    assert response.status_code == 200
    callback.receipt_store.release.assert_called_once()
    callback.update.assert_called_once()
    blocks = callback.update.call_args.kwargs["blocks"]
    assert any(
        element.get("action_id") == "publish_content_pr"
        for block in blocks if block.get("type") == "actions"
        for element in block.get("elements", [])
    )
    status = blocks[-1]["elements"][0]["text"].lower()
    assert "backend connection" in status
    assert "github authorization" not in status
    assert "publishing" not in status


@pytest.mark.asyncio
@pytest.mark.parametrize("publish_failure", ["accepted", "ambiguous_timeout", "connection_interrupted", "auth_required", "connection_refused"])
async def test_real_publish_handoff_retries_after_second_verification_failure(
    callback, publish_executor, monkeypatch, publish_failure,
):
    """Exercise the action branch through RooAgent and both executor layers."""
    from roo.agent import RooAgent
    from roo.router import RouteDecision
    from roo.skills.executor import SkillExecutor

    executor, backend = publish_executor
    from roo.skills.contracts import ContentFactoryCallbackContext, PublishSubmissionState

    # Observe the real SkillRequest handoff without replacing executor behavior.
    observed_contexts = []
    execute_content_factory = executor.execute

    async def observe_real_request(request):
        observed_contexts.append(request.callback_context)
        return await execute_content_factory(request)

    monkeypatch.setattr(executor, "execute", observe_real_request)

    agent = object.__new__(RooAgent)
    agent.skills = [content_skill()]
    agent.skill_executor = SkillExecutor(executors={"content-factory": executor})
    agent._thread_skill_context = {}
    agent._surface = "public"
    agent.remember_thread_context(
        "content-factory", "C123", "111.222", workflow="write",
        requested_by_slack_user_id="UOWNER", effective_slack_user_id="UOWNER",
    )

    async def route(self, text, thread_history, channel_id, thread_ts,
                    event_files=None, *, request_context=None):
        return RouteDecision(skill="content-factory", action="publish_pr",
                             params={"domain": "example.com"})

    monkeypatch.setattr(RooAgent, "_route_v2", route)
    monkeypatch.setattr("roo.agent.get_settings", lambda: SimpleNamespace(ROUTER_V2="on", ROUTER_MODEL="test"))
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr(slack_client, "get_bot_user_id", lambda: "U_ROO_TEST")

    resolutions = 0

    async def resolve(**kwargs):
        nonlocal resolutions
        resolutions += 1
        if resolutions == 2:
            raise TimeoutError("executor verification unavailable")
        return {
            "resolution": "ready", "job_id": "source-job", "domain": "example.com",
            "requested_by_slack_user_id": "UOWNER", "effective_slack_user_id": "UOWNER",
        }

    backend.resolve_content_thread.side_effect = resolve
    callback.code.dispatch.__globals__["get_agent"] = lambda: agent
    callback.code.dispatch.__globals__["get_backend_actor_context"] = lambda: SimpleNamespace(
        slack_team_id="", event_id="",
    )
    callback.code.dispatch.__globals__["get_settings"] = lambda: SimpleNamespace(
        ROO_SURFACE="public", MLAI_BACKEND_URL="http://backend.test",
        ROO_API_KEY="test", MLAI_API_KEY="test", INTERNAL_API_KEY="test",
        SLACK_RECEIPTS_DB_PATH="receipts.db", SLACK_RECEIPT_TTL_SECONDS=600,
    )
    callback.code.dispatch.__globals__["_maybe_handle_manual_jobs_trigger"] = AsyncMock(return_value=False)
    callback.code.dispatch.__globals__["_maybe_attach_content_factory_progress"] = AsyncMock()
    callback.code.dispatch.__globals__["slack_destination_type"] = lambda channel: "channel"
    callback.code.dispatch.__globals__["redact_log_text"] = lambda text, **kwargs: text
    callback.code.dispatch.__globals__["post_message"] = Mock(return_value={"ok": True, "ts": "333.444"})

    tree = ast.parse(MAIN.read_text(encoding="utf-8"))
    mention = next(node for node in tree.body
                   if getattr(node, "name", None) == "_handle_mention_with_context")
    namespace = callback.code.dispatch.__globals__
    # This synthetic Slack event has no verified Community-room context.
    namespace["_community_room"] = lambda settings, event: None
    exec(compile(ast.fix_missing_locations(ast.Module(body=[mention], type_ignores=[])),
                 str(MAIN), "exec"), namespace)

    callback.receipt_store.claim_lease.side_effect = [1.0, 2.0, None]
    first = await callback.code.dispatch(callback.payload, "UOWNER")
    assert first.status_code == 200
    assert resolutions == 2
    assert len(observed_contexts) == 1
    assert isinstance(observed_contexts[0], ContentFactoryCallbackContext)
    assert isinstance(observed_contexts[0].publish_submission, PublishSubmissionState)
    assert observed_contexts[0].publish_submission.outcome == "not_started"
    backend.publish_article_as_pr.assert_not_awaited()
    callback.receipt_store.release.assert_called_once_with(
        callback.receipt_store.claim_lease.call_args.args[0], claim_token=1.0,
    )
    callback.update.assert_not_called()

    if publish_failure == "auth_required":
        import httpx

        async def reject(*args, **kwargs):
            kwargs["on_request_started"]()
            httpx.Response(
                412, json={"error_code": "AUTH_REQUIRED", "pending_intent_stored": True},
                request=httpx.Request("POST", "http://backend.test/publish"),
            ).raise_for_status()

        backend.publish_article_as_pr.side_effect = reject
        callback.payload["message"]["blocks"] = [{
            "type": "actions", "elements": [callback.payload["actions"][0]],
        }]
    elif publish_failure == "connection_refused":
        import httpx

        async def refused_connection(*args, **kwargs):
            kwargs["on_request_started"]()
            raise mlai_backend.MLAIBackendUnavailableError("connection failed") from httpx.ConnectError("refused")

        backend.publish_article_as_pr.side_effect = refused_connection
        callback.payload["message"]["blocks"] = [{
            "type": "actions", "elements": [callback.payload["actions"][0]],
        }]
    elif publish_failure == "ambiguous_timeout":
        async def ambiguous_publish(*args, **kwargs):
            kwargs["on_request_started"]()
            raise mlai_backend.MLAIBackendUnavailableError("publication response lost")

        backend.publish_article_as_pr.side_effect = ambiguous_publish
    elif publish_failure == "connection_interrupted":
        async def interrupted_connection(*args, **kwargs):
            kwargs["on_request_started"]()
            raise mlai_backend.MLAIBackendUnavailableError("connection interrupted after request start")

        backend.publish_article_as_pr.side_effect = interrupted_connection
    second = await callback.code.dispatch(callback.payload, "UOWNER")
    assert second.status_code == 200
    assert resolutions == 4
    if publish_failure in {"auth_required", "connection_refused"}:
        assert observed_contexts[-1].publish_submission.outcome == "rejected"
        assert callback.receipt_store.release.call_count == 2
        assert callback.receipt_store.release.call_args.kwargs == {"claim_token": 2.0}
        blocks = callback.update.call_args.kwargs["blocks"]
        assert blocks[0]["elements"] == callback.payload["actions"]
        assert "Publishing" not in json.dumps(blocks)
        callback.remember.assert_not_called()
        backend.publish_article_as_pr.side_effect = None
        callback.receipt_store.claim_lease.side_effect = [3.0, None]
        await callback.code.dispatch(callback.payload, "UOWNER")
        assert observed_contexts[-1].publish_submission.outcome == "accepted"
        assert b"already being processed" in (await callback.code.dispatch(callback.payload, "UOWNER")).body
        assert backend.publish_article_as_pr.await_count == 2
        return
    assert callback.receipt_store.claim_lease.call_count == 2
    assert callback.receipt_store.release.call_count == 1
    publish_call = backend.publish_article_as_pr.await_args
    assert publish_call.args == ("source-job", "UOWNER")
    assert callable(publish_call.kwargs["on_request_started"])
    callback.update.assert_called_once()
    assert len(observed_contexts) == 2
    callback_context = observed_contexts[-1]
    assert isinstance(callback_context, ContentFactoryCallbackContext)
    assert callback_context.requester_id == "UOWNER"
    assert callback_context.job_id == "source-job"
    assert isinstance(callback_context.publish_submission, PublishSubmissionState)
    updated_blocks = callback.update.call_args.kwargs["blocks"]
    remaining_publish_buttons = [
        element for block in updated_blocks if block.get("type") == "actions"
        for element in block.get("elements", [])
        if element.get("action_id") == "publish_content_pr"
    ]
    if publish_failure == "accepted":
        assert callback_context.publish_submission.outcome == "accepted"
        assert callback_context.publish_submission.job_id == "child-job"
        assert not remaining_publish_buttons
        status_text = json.dumps(updated_blocks).lower()
        assert "publishing this article as a draft pr" in status_text
    else:
        assert callback_context.publish_submission.outcome == "ambiguous"
        assert callback_context.publish_submission.job_id is None
        assert not remaining_publish_buttons
        status_text = json.dumps(updated_blocks).lower()
        assert "unknown" in status_text
        assert "publishing" not in status_text and "accepted" not in status_text

    third = await callback.code.dispatch(callback.payload, "UOWNER")
    assert b"already being processed" in third.body
    assert callback.receipt_store.release.call_count == 1
    backend.publish_article_as_pr.assert_awaited_once()


@pytest.mark.asyncio
async def test_publish_reservation_unavailable_fails_closed_without_leaking_error(callback):
    callback.receipt_store.claim_lease.side_effect = RuntimeError("secret-database-path")
    before = copy.deepcopy(callback.saved)

    response = await callback.code.dispatch(callback.payload, "UOWNER")

    assert response.status_code == 200
    assert b"Nothing was published" in response.body
    assert b"secret-database-path" not in response.body
    assert callback.events == ["verify"]
    assert callback.saved == before
    callback.remember.assert_not_called()
    callback.update.assert_not_called()
    assert not callback.scheduled


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [
    {"resolution": "ready", "job_id": "different-job", "domain": "example.com"},
    {"resolution": "ready", "domain": "example.com"},
    {"resolution": "unknown", "job_id": "source-job", "domain": "example.com"},
    {"resolution": "ready", "job_id": "source-job"},
    {"resolution": "ready", "job_id": "source-job", "domain": "other.example"},
    {"resolution": "ready", "job_id": "source-job", "domain": "example.com", "requested_by_slack_user_id": "UOTHER"},
    {"resolution": "in_progress", "job_id": "source-job", "domain": "example.com"},
    {}, None, [],
])
async def test_inconclusive_or_mismatched_job_has_no_effects(callback, result):
    callback.backend.resolve_content_thread.return_value = result
    before = copy.deepcopy(callback.saved)
    response = await callback.code.dispatch(callback.payload, "UOWNER")
    assert response.status_code == 200 and b"ephemeral" in response.body
    assert callback.events == ["verify"]
    assert callback.saved == before
    callback.remember.assert_not_called()
    callback.update.assert_not_called()
    assert not callback.scheduled


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("offline"), TimeoutError("timeout")])
async def test_unavailable_verification_has_no_effects(callback, error):
    callback.backend.resolve_content_thread.side_effect = error
    response = await callback.code.dispatch(callback.payload, "UOWNER")
    assert b"Try again later" in response.body
    assert callback.events == ["verify"] and not callback.scheduled


@pytest.mark.asyncio
@pytest.mark.parametrize("claims,actor", [
    ({}, "UOTHER"), ({}, None),
    ({"channel_id": "COTHER"}, "UOWNER"),
    ({"thread_ts": "999.999"}, "UOWNER"),
    ({"requested_by_slack_user_id": "UOTHER", "effective_slack_user_id": "UOTHER"}, "UOWNER"),
    ({"requested_by_slack_user_id": "UOWNER", "effective_slack_user_id": "UTARGET"}, "UOWNER"),
])
async def test_wrong_actor_or_conflicting_workflow_is_denied_before_lookup(callback, claims, actor):
    change_value(callback, **claims)
    response = await callback.code.dispatch(callback.payload, actor)
    assert response.status_code == 200 and b"ephemeral" in response.body
    assert callback.events == []
    callback.backend.resolve_content_thread.assert_not_awaited()


@pytest.mark.asyncio
async def test_delegated_publish_uses_saved_target_and_verified_requester(callback):
    callback.saved["effective_slack_user_id"] = "UTARGET"
    change_value(
        callback,
        slack_user_id="UTARGET",
        requested_by_slack_user_id="UOWNER",
        effective_slack_user_id="UTARGET",
    )
    await callback.code.dispatch(callback.payload, "UOWNER")
    assert callback.events == ["verify", "remember", "update"]
    callback.resume.assert_awaited_once()
    trusted = callback.resume.call_args.kwargs["callback_context"]
    assert trusted.effective_slack_user_id == "UTARGET"
    assert callback.backend.resolve_content_thread.call_args.kwargs["slack_user_id"] == "UOWNER"


@pytest.mark.asyncio
async def test_backend_publish_button_shape_resolves_against_saved_delegated_identity(callback):
    callback.saved.update(
        requested_by_slack_user_id="UOWNER",
        effective_slack_user_id="UTARGET",
    )
    # This is the payload emitted by mlai-backend@299bf339: slack_user_id is
    # the run's effective actor; requested_by is recovered from the source job.
    change_value(
        callback,
        slack_user_id="UTARGET",
        requested_by_slack_user_id="UOWNER",
    )

    response = await callback.code.dispatch(callback.payload, "UOWNER")

    assert response.status_code == 200
    assert callback.events == ["verify", "remember", "update"]
    callback.backend.resolve_content_thread.assert_awaited_once_with(
        slack_user_id="UOWNER", slack_channel_id="C123", slack_thread_ts="111.222",
        requested_action="publish_pr", domain="example.com",
    )
    callback.resume.assert_awaited_once()
    trusted = callback.resume.call_args.kwargs["callback_context"]
    assert trusted.requester_id == "UOWNER"
    assert trusted.effective_slack_user_id == "UTARGET"


@pytest.mark.asyncio
async def test_backend_publish_button_cannot_switch_saved_effective_actor(callback):
    callback.saved.update(
        requested_by_slack_user_id="UOWNER",
        effective_slack_user_id="UTARGET",
    )
    change_value(
        callback,
        slack_user_id="UATTACKER",
        requested_by_slack_user_id="UOWNER",
    )
    before = copy.deepcopy(callback.saved)

    response = await callback.code.dispatch(callback.payload, "UOWNER")

    assert response.status_code == 200 and b"ephemeral" in response.body
    assert callback.events == []
    assert callback.saved == before
    callback.backend.resolve_content_thread.assert_not_awaited()
    callback.remember.assert_not_called()
    callback.update.assert_not_called()
    assert not callback.scheduled


@pytest.mark.asyncio
async def test_backend_publish_button_allows_signed_non_delegated_legacy_identity(callback):
    callback.saved.clear()
    change_value(
        callback,
        slack_user_id="UOWNER",
        requested_by_slack_user_id="UOWNER",
    )

    response = await callback.code.dispatch(callback.payload, "UOWNER")

    assert response.status_code == 200
    assert callback.events == ["verify", "remember", "update"]
    callback.backend.resolve_content_thread.assert_awaited_once_with(
        slack_user_id="UOWNER", slack_channel_id="C123", slack_thread_ts="111.222",
        requested_action="publish_pr", domain="example.com",
    )


@pytest.mark.asyncio
async def test_payload_alone_cannot_establish_delegated_target(callback):
    callback.saved.clear()
    change_value(callback, requested_by_slack_user_id="UOWNER", effective_slack_user_id="UTARGET")
    response = await callback.code.dispatch(callback.payload, "UOWNER")
    assert b"ephemeral" in response.body
    assert callback.events == []


@pytest.mark.asyncio
async def test_delegation_needs_backend_original_requester(callback):
    callback.saved["effective_slack_user_id"] = "UTARGET"
    callback.backend.resolve_content_thread.return_value.pop("requested_by_slack_user_id")
    await callback.code.dispatch(callback.payload, "UOWNER")
    assert callback.events == ["verify"] and not callback.scheduled


@pytest.mark.asyncio
async def test_backend_verification_unavailable_has_distinct_message_and_no_mutation(callback):
    callback.backend.resolve_content_thread.side_effect = TimeoutError("secret-token-value")
    before = copy.deepcopy(callback.saved)
    response = await callback.code.dispatch(callback.payload, "UOWNER")
    assert b"Try again later" in response.body
    assert b"secret-token-value" not in response.body
    assert callback.events == ["verify"]
    assert callback.saved == before
    callback.remember.assert_not_called()
    callback.update.assert_not_called()
    assert not callback.scheduled


@pytest.mark.asyncio
async def test_callback_effective_identity_must_match_saved_workflow(callback):
    from roo.skills.contracts import ContentFactoryCallbackContext, SkillRequest
    from roo.skills.executors.content_factory import ContentFactoryExecutor

    callback.saved.update(
        requested_by_slack_user_id="UOWNER",
        effective_slack_user_id="UTRUSTED",
        skill_name="content-factory",
    )
    request = SkillRequest(
        skill=content_skill(), text="publish this article as a PR", user_id="UOWNER",
        channel_id="C123", thread_ts="111.222",
        params={"action": "publish_pr", "domain": "example.com"},
        metadata={"content_factory_identity": identity.resolve_content_factory_identity_context(
            requester_slack_user_id="UOWNER",
            requested_by_slack_user_id="UOWNER",
            effective_slack_user_id="UTRUSTED",
        )},
        callback_context=ContentFactoryCallbackContext(
            requester_id="UOWNER", channel_id="C123", thread_ts="111.222",
            job_id="source-job", effective_slack_user_id="UATTACKER",
        ),
    )
    executor = ContentFactoryExecutor()
    executor._execute_content_factory = AsyncMock()
    with pytest.raises(ValueError, match="callback identity mismatch"):
        await executor.execute(request)
    executor._execute_content_factory.assert_not_awaited()


@pytest.mark.asyncio
async def test_callback_claim_alone_cannot_establish_delegated_target():
    from roo.skills.contracts import ContentFactoryCallbackContext, SkillRequest
    from roo.skills.executors.content_factory import ContentFactoryExecutor

    request = SkillRequest(
        skill=content_skill(), text="publish this article as a PR", user_id="UOWNER",
        channel_id="C123", thread_ts="111.222",
        params={"action": "publish_pr", "domain": "example.com"},
        callback_context=ContentFactoryCallbackContext(
            requester_id="UOWNER", channel_id="C123", thread_ts="111.222",
            job_id="source-job", effective_slack_user_id="UATTACKER",
        ),
    )
    executor = ContentFactoryExecutor()
    executor._execute_content_factory = AsyncMock()
    with pytest.raises(ValueError, match="callback identity mismatch"):
        await executor.execute(request)
    executor._execute_content_factory.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_publish_child_does_not_schedule_another_promotion(callback):
    callback.backend.resolve_content_thread.return_value.update(
        resolution="in_progress", promoted_publish_job_id="child-job",
    )
    response = await callback.code.dispatch(callback.payload, "UOWNER")
    assert b"already has a publishing run" in response.body
    assert callback.events == ["verify"] and not callback.scheduled


@pytest.mark.asyncio
async def test_article_confirmation_keeps_privileged_state_out_of_schema(callback):
    change_value(callback, text="write an article", params={
        "action": "write", "domain": "example.com", "confirmed": True,
        "client_request_id": "request-123",
        "requested_by_slack_user_id": "UOWNER",
        "effective_slack_user_id": "UOWNER",
    })
    callback.payload["actions"][0]["action_id"] = "confirm_content_factory"
    await callback.code.dispatch(callback.payload, "UOWNER")
    await callback.scheduled.pop()
    event = callback.resume.call_args.args[0]
    trusted = callback.resume.call_args.kwargs["callback_context"]
    assert event["param_overrides"] == {"action": "write", "domain": "example.com"}
    assert trusted.confirmed and trusted.effective_slack_user_id == "UOWNER"
    assert trusted.client_request_id == "request-123"
    assert trusted.confirmed_action == "write"
    assert trusted.confirmed_params == {"domain": "example.com"}


@pytest.mark.asyncio
async def test_latest_workflow_owner_cannot_authorize_another_confirmation(callback):
    # Two first-time requests may race in one Slack thread. Only the owner
    # independently saved for the latest workflow may use its confirmation.
    callback.saved.update(
        requested_by_slack_user_id="USECOND", effective_slack_user_id="USECOND",
    )
    callback.payload["actions"][0]["action_id"] = "confirm_content_factory"
    change_value(callback, text="write an article", params={"action": "write", "domain": "example.com"},
                 slack_user_id="UFIRST", requested_by_slack_user_id="UFIRST",
                 effective_slack_user_id="UFIRST")
    denied = await callback.code.dispatch(callback.payload, "UFIRST")
    assert denied.status_code == 200
    assert callback.resume.await_count == 0 and not callback.scheduled

    change_value(callback, slack_user_id="USECOND", requested_by_slack_user_id="USECOND",
                 effective_slack_user_id="USECOND")
    accepted = await callback.code.dispatch(callback.payload, "USECOND")
    assert accepted.status_code == 200
    assert len(callback.scheduled) == 1
    await callback.scheduled.pop()
    assert callback.resume.call_args.kwargs["callback_context"].requester_id == "USECOND"


@pytest.mark.asyncio
async def test_ordinary_event_cannot_supply_callback_confirmation(callback):
    await callback.code._handle_mention({
        "user": "UOWNER", "channel": "C123", "thread_ts": "111.222",
        "callback_context": {"confirmed": True}, "confirmed": True,
    })
    assert callback.resume.call_args.kwargs["callback_context"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [
    {"requested_by_slack_user_id": "UOWNER"},
    {"effective_slack_user_id": "UOWNER"},
])
async def test_partial_saved_identity_cannot_fall_back_to_button_claims(callback, saved):
    callback.saved.clear()
    callback.saved.update(saved)
    await callback.code.dispatch(callback.payload, "UOWNER")
    assert callback.events == [] and not callback.scheduled


@pytest.mark.asyncio
async def test_missing_job_is_denied_without_slack_or_thread_mutation(callback):
    change_value(callback, job_id=None)
    await callback.code.dispatch(callback.payload, "UOWNER")
    assert callback.events == [] and not callback.scheduled
    callback.ns["post_message"].assert_not_called()


@pytest.mark.asyncio
async def test_confirmation_cannot_redirect_workflow(callback):
    change_value(callback, text="write an article", channel_id="COTHER")
    callback.payload["actions"][0]["action_id"] = "confirm_content_factory"
    await callback.code.dispatch(callback.payload, "UOWNER")
    assert not callback.scheduled


def content_skill():
    import frontmatter
    from roo.skills.loader import Skill
    path = MAIN.parents[1] / "skills/content_factory/SKILL.md"
    data = frontmatter.load(path)
    return Skill("content-factory", "Content Factory", data.content, path, actions=data["actions"])


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("confirmed", True), ("callback_context", {"confirmed": True}),
    ("workflow_confirmation_pending", True),
    ("content_factory_identity", {"effective_slack_user_id": "UTARGET"}),
    ("requested_by_slack_user_id", "UOTHER"), ("effective_slack_user_id", "UTARGET"),
    ("channel_id", "COTHER"), ("thread_ts", "999.999"),
])
async def test_model_arguments_cannot_inject_privileged_fields(field, value):
    from roo.skills.executor import SkillExecutor
    handler = SimpleNamespace(execute=AsyncMock())
    coordinator = SkillExecutor(executors={"content-factory": handler})
    result = await coordinator.execute(
        content_skill(), "publish this article as a PR", "UOWNER",
        channel_id="C123", thread_ts="111.222",
        param_overrides={"action": "publish_pr", "domain": "example.com", field: value},
    )
    assert not result.success and result.error == "invalid_action_parameters"
    handler.execute.assert_not_awaited()


@pytest.fixture
def publish_executor(monkeypatch):
    from roo.skills.executors import content_factory, publishing_support
    executor = content_factory.ContentFactoryExecutor()
    backend = SimpleNamespace(
        resolve_content_thread=AsyncMock(return_value={
            "resolution": "ready", "job_id": "source-job", "domain": "example.com",
            "requested_by_slack_user_id": "UOWNER",
        }),
        reconnect_content_factory_github=AsyncMock(return_value={"status": "already_connected"}),
        publish_article_as_pr=AsyncMock(return_value={"job_id": "child-job", "domain": "example.com"}),
    )
    monkeypatch.setattr(mlai_backend, "MLAIBackendClient", lambda **kwargs: backend)
    monkeypatch.setattr(content_factory, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="http://backend.test", ROO_API_KEY="test", MLAI_API_KEY="test", INTERNAL_API_KEY="test",
    ))
    monkeypatch.setattr(publishing_support, "post_message", Mock())
    executor._save_content_factory_pending_intent = AsyncMock()
    return executor, backend


@pytest.mark.asyncio
@pytest.mark.parametrize("delegated", [False, True])
async def test_verified_callback_reaches_publish_child_through_real_schema(publish_executor, delegated):
    from roo.skills.executor import SkillExecutor
    from roo.skills.contracts import ContentFactoryCallbackContext, PublishSubmissionState
    executor, backend = publish_executor
    target = "UTARGET" if delegated else "UOWNER"
    coordinator = SkillExecutor(executors={"content-factory": executor})
    submission = PublishSubmissionState()
    result = await coordinator.execute(
        content_skill(), "publish this article as a PR", "UOWNER",
        channel_id="C123", thread_ts="111.222",
        param_overrides={"action": "publish_pr", "domain": "example.com"},
        callback_context=ContentFactoryCallbackContext(
            requester_id="UOWNER", channel_id="C123", thread_ts="111.222",
            job_id="source-job", effective_slack_user_id=target,
            publish_submission=submission,
        ),
        content_factory_identity=(
            identity.resolve_content_factory_identity_context(
                requester_slack_user_id="UOWNER",
                requested_by_slack_user_id="UOWNER",
                effective_slack_user_id=target,
            )
            if delegated else None
        ),
    )
    assert result.success and result.data["content_factory_progress_job_id"] == "child-job"
    assert submission.submitted is True
    backend.resolve_content_thread.assert_awaited_once_with(
        slack_user_id="UOWNER", slack_channel_id="C123", slack_thread_ts="111.222",
        requested_action="publish_pr", domain="example.com",
    )
    expected = {"requested_by_slack_user_id": "UOWNER"} if delegated else {}
    publish_call = backend.publish_article_as_pr.await_args
    assert publish_call.args == ("source-job", target)
    assert {key: value for key, value in publish_call.kwargs.items()
            if key != "on_request_started"} == expected
    assert callable(publish_call.kwargs["on_request_started"])
    assert backend.reconnect_content_factory_github.call_args.kwargs["slack_user_id"] == target


@pytest.mark.asyncio
async def test_model_supplied_job_cannot_skip_workflow_verification(publish_executor):
    from roo.skills.executor import SkillExecutor
    executor, backend = publish_executor
    result = await SkillExecutor(executors={"content-factory": executor}).execute(
        content_skill(), "publish this article as a PR", "UOWNER",
        channel_id="C123", thread_ts="111.222",
        param_overrides={"action": "publish_pr", "domain": "example.com", "job_id": "other-job"},
    )
    assert "can't be resumed safely" in result.message
    backend.resolve_content_thread.assert_awaited_once()
    backend.reconnect_content_factory_github.assert_not_awaited()
    backend.publish_article_as_pr.assert_not_awaited()


@pytest.mark.asyncio
async def test_executor_stops_before_reconnect_when_verification_is_unavailable(publish_executor):
    from roo.skills.contracts import PublishSubmissionState
    executor, backend = publish_executor
    backend.resolve_content_thread.side_effect = TimeoutError("offline")
    submission = PublishSubmissionState()
    result = await executor._execute_content_factory(
        None, "publish this article as a PR",
        {"action": "publish_pr", "job_id": "source-job", "domain": "example.com"},
        "UOWNER", "C123", "111.222",
        publish_submission=submission,
    )
    assert "try again later" in result
    assert submission.submitted is False
    backend.reconnect_content_factory_github.assert_not_awaited()
    backend.publish_article_as_pr.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "expected", "release_claim"),
    [
        ("pre_send", "not_started", True),
        ("auth_required", "rejected", True),
        ("connect_error", "rejected", True),
        ("connect_timeout", "rejected", True),
        ("pool_timeout", "rejected", True),
        ("read_timeout", "ambiguous", False),
        ("timeout", "ambiguous", False),
        ("accepted_without_id", "accepted", False),
    ],
)
async def test_publish_outcome_fences_retry_claim_by_backend_evidence(
    publish_executor, outcome, expected, release_claim
):
    import httpx
    from roo.skills.contracts import PublishSubmissionState

    executor, backend = publish_executor
    submission = PublishSubmissionState()

    async def publish(*args, **kwargs):
        if outcome == "pre_send":
            raise ValueError("configuration rejected before request")
        kwargs["on_request_started"]()
        if outcome in {"connect_refused", "connect_error", "connect_timeout", "pool_timeout", "read_timeout"}:
            failure_type = {
                "connect_refused": httpx.ConnectError,
                "connect_error": httpx.ConnectError,
                "connect_timeout": httpx.ConnectTimeout,
                "pool_timeout": httpx.PoolTimeout,
                "read_timeout": httpx.ReadTimeout,
            }[outcome]
            raise mlai_backend.MLAIBackendUnavailableError("transport failure") from failure_type("offline")
        if outcome == "auth_required":
            response = httpx.Response(
                412, json={"error_code": "AUTH_REQUIRED", "message": "Reconnect"},
                request=httpx.Request("POST", "http://backend.test/publish"),
            )
            raise httpx.HTTPStatusError("precondition", request=response.request, response=response)
        if outcome == "timeout":
            raise TimeoutError("response lost after request start")
        return {}

    backend.publish_article_as_pr.side_effect = publish
    result = await executor._publish_content_bundle_as_pr(
        backend, job_id="source-job", domain="example.com",
        requested_by_slack_user_id="UOWNER", effective_slack_user_id="UOWNER",
        channel_id="C123", thread_ts="1.2", text="publish", params={},
        publish_submission=submission,
    )

    assert isinstance(result, (str, dict))
    assert submission.outcome == expected
    assert submission.release_claim is release_claim
    assert submission.submitted is (not release_claim)
    if outcome in {"connect_error", "connect_timeout", "pool_timeout"}:
        assert submission.rejection_reason == "connection_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("delegated", [False, True])
async def test_github_reconnect_keeps_pending_publish_and_stops_publication(publish_executor, delegated):
    executor, backend = publish_executor
    backend.reconnect_content_factory_github.return_value = {
        "status": "auth_started", "auth_url": "https://github.test/reconnect", "message": "Reconnect GitHub",
    }
    target = "UTARGET" if delegated else "UOWNER"
    result = await executor._execute_content_factory(
        None, "publish this article as a PR",
        {"action": "publish_pr", "job_id": "source-job", "domain": "example.com",
         "requested_by_slack_user_id": "UOWNER", "effective_slack_user_id": target},
        "UOWNER", "C123", "111.222",
    )
    backend.publish_article_as_pr.assert_not_awaited()
    if delegated:
        assert "UTARGET" in result
        executor._save_content_factory_pending_intent.assert_not_awaited()
    else:
        executor._save_content_factory_pending_intent.assert_awaited_once()
        assert result["suppress_post"] is True


@pytest.mark.asyncio
async def test_runtime_delegation_survives_real_schema_without_confirmation(monkeypatch):
    from roo.agent import RooAgent
    from roo.router import RouteDecision
    from roo.skills.executor import SkillExecutor
    from roo.skills.executors.content_factory import ContentFactoryExecutor
    executor = ContentFactoryExecutor()
    executor._execute_content_factory = AsyncMock(return_value="Scan queued")
    agent = object.__new__(RooAgent)
    agent.skills = [content_skill()]
    agent.skill_executor = SkillExecutor(executors={"content-factory": executor})
    agent._thread_skill_context = {}
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UROO")
    monkeypatch.setattr("roo.agent.get_thread_messages", lambda *args: [])
    monkeypatch.setattr(RooAgent, "_route_v2", AsyncMock(return_value=RouteDecision(
        skill="content-factory", action="scan", params={"domain": "example.com"},
    )))
    result = await agent.handle_mention(
        "scan example.com as <@UTARGET>", "U05QPB483K9", channel_id="C123", thread_ts="111.222",
    )
    assert result["message"] == "Scan queued"
    delivered = executor._execute_content_factory.call_args.args[2]
    assert delivered["requested_by_slack_user_id"] == "U05QPB483K9"
    assert delivered["effective_slack_user_id"] == "UTARGET"
    assert "confirmed" not in delivered


def test_signature_dependency_and_hmac_replay_checks_remain_intact():
    import hashlib
    import hmac
    from roo.slack_security import verify_slack_request, SlackRequestVerificationError
    tree = ast.parse(MAIN.read_text(encoding="utf-8"))
    endpoint = next(node for node in tree.body if getattr(node, "name", None) == "slack_actions")
    assert any(ast.unparse(default) == "Depends(verify_slack_signature)" for default in endpoint.args.defaults)
    body, stamp, secret = b"payload=offline-callback", "1000", "test-secret"
    signature = "v0=" + hmac.new(secret.encode(), b"v0:1000:" + body, hashlib.sha256).hexdigest()
    assert verify_slack_request(signing_secret=secret, timestamp=stamp, signature=signature, raw_body=body, now=1000)
    for changed_body, now in [(b"payload=forged-job", 1000), (body, 1400)]:
        with pytest.raises(SlackRequestVerificationError):
            verify_slack_request(signing_secret=secret, timestamp=stamp, signature=signature, raw_body=changed_body, now=now)
