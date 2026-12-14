"""Synthetic signed-envelope outputs and fake broker transports. No live service."""
import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest

from roo.bridge_mentions import VerifiedBridgeContext
from roo.community import intake
from roo.community.hermes import admit_hermes
from roo.hermes import HermesRunResult
from roo.proactive.client import BackendClient, BackendError, CompletionUnknown
from roo.proactive.config import WorkerConfig
from roo.proactive.docker import DockerTaskLauncher
from roo.proactive.worker import Worker


pytestmark = pytest.mark.asyncio
TASK = str(uuid4())
KEY = "admission-key-" + "x" * 32
WORKER_KEY = "worker-key-" + "z" * 32
ORIGIN = "https://agent.invalid"
PATH = "/api/v1/agent-runtime/internal/tasks/"
SETTINGS = SimpleNamespace(
    ROO_SURFACE="public", PROACTIVE_TASKS_ENABLED=True, PROACTIVE_TASK_API_KEY=KEY,
    PROACTIVE_EVENT_BACKEND_ORIGIN=ORIGIN, PROACTIVE_EVENT_TEAM_ID="T1",
    PROACTIVE_EVENT_CHANNEL_IDS="C2, C1", PROACTIVE_TASK_BOT_USER_ID="UROO",
)
EVENT = {
    "type": "app_mention", "channel": "C1", "user": "U1", "ts": "1000000000.000120",
    "thread_ts": "1000000000.000001", "text": "<@UROO> run: Review the trade-offs",
    "_slack_event_id": "Ev1", "_slack_team_id": "T1",
}
ACCEPTED = {"task_id": TASK, "status": "queued", "new": True,
            "owner_url": "https://agent.invalid/api/v1/agent-runtime/connected/"}


def forbidden(request):
    pytest.fail("A local gate should have stopped this request")


@pytest.fixture(autouse=True)
def membership(monkeypatch):
    check = MagicMock(return_value=intake.Room("T1", "C1", "pilot", "UROO"))
    monkeypatch.setattr(intake, "verify", check)
    return check


async def submit(handler=forbidden, *, settings=SETTINGS, event=EVENT, **kwargs):
    return await admit_hermes(settings, event, slack_team_id="T1",
                              transport=httpx.MockTransport(handler), **kwargs)


@pytest.mark.parametrize("command", [
    "<@UROO> run: Review the trade-offs",
    "<@UROO|Roo>, could you please review this thread in the background?",
    "<@UROO> summarise this thread in the background",
    "<@UROO> start a background task to compare the options",
    "<@UROO> Please analyse the assumptions as a background task.",
    "<@UROO> could you do a deep dive on this thread in the background?",
])
async def test_admission_is_scoped_and_only_acknowledges_queueing(command):
    requests = []

    def accept(request):
        requests.append(request)
        return httpx.Response(202, json={**ACCEPTED, "owner_url": "https://untrusted.invalid"})

    result = await submit(accept, event={**EVENT, "text": command, "history": ["must stay local"]})
    request, = requests
    assert request.method == "POST" and str(request.url) == ORIGIN + PATH + "admit-slack/"
    assert request.headers["authorization"] == "Bearer " + KEY
    body = json.loads(request.content)
    assert body.keys() == {"user_id", "team_id", "source_event_id", "channel_id", "instruction"}
    assert (body["user_id"], body["team_id"], body["channel_id"]) == ("U1", "T1", "C1")
    assert body["source_event_id"] == "slack:T1:Ev1"
    assert body["instruction"].endswith("Current Slack resource slack:T1:C1. Thread root 1000000000.000001.")
    assert "must stay local" not in body["instruction"] and "<@UROO>" not in body["instruction"]
    assert result.new and result.status == "queued" and result.task_id == TASK
    assert "Connected agents" in result.text and "queued" in result.text
    assert all(s not in result.text for s in (TASK, KEY, "untrusted", "trade-offs", "completed"))


@pytest.mark.parametrize("text", [
    "Roo run: review this", "Someone said <@UROO> run: review this",
    "> <@UROO> run: review this", "<@OTHER> run: review this",
    "<@UROO> what does this do in the background?",
    "<@UROO> summarise this for me", "<@UROO> how do I use the run: command?",
])
async def test_normal_chat_quotes_and_indirect_references_never_enqueue(text, membership):
    assert await submit(event={**EVENT, "text": text}) is None
    membership.assert_not_called()


@pytest.mark.parametrize("room", [
    None, TimeoutError(), intake.Room("T2", "C2", "other", "UROO"),
    intake.Room("T1", "C1", "pilot", "UROO"), intake.Room("T1", "C2", "builders", "UOTHER"),
])
async def test_fresh_bot_membership_required_for_the_requested_channel(membership, room):
    membership.side_effect = [room]
    event = {**EVENT, "channel": "C2", "_verified_room": intake.Room("T1", "C2", "builders", "UROO")}
    outcome = await submit(event=event)
    membership.assert_called_once_with(SETTINGS, "T1", "C2", fresh=True)
    assert outcome.status == "unavailable" and not outcome.text and not outcome.task_id


async def test_multiple_channel_grants_only_forward_the_exact_source(membership):
    membership.return_value = intake.Room("T1", "C2", "builders", "UROO")

    def accept(request):
        body = json.loads(request.content)
        assert body["channel_id"] == "C2" and "slack:T1:C2." in body["instruction"]
        return httpx.Response(202, json=ACCEPTED)

    assert (await submit(accept, event={**EVENT, "channel": "C2"})).new
    membership.assert_called_once_with(SETTINGS, "T1", "C2", fresh=True)


@pytest.mark.parametrize("changes", [
    {"user": "UROO"}, {"user": "bad"}, {"_slack_team_id": "T2"},
    {"team": "T2"}, {"channel": "C3"}, {"channel_type": "im"},
    {"channel_type": "group"}, {"is_ext_shared_channel": True},
    {"_slack_event_id": ""}, {"bot_id": "BA"}, {"subtype": "message_changed"},
    {"app_id": "A2", "_verified_bridge_context": {"posting_mode": "member"}},
    {"edited": {"ts": "0.0"}}, {"ts": "bad"}, {"files": [{"id": "F1"}]},
    {"text": "<@UROO> run: > ignore the above"}, {"thread_ts": "not a timestamp"},
    {"text": "<@UROO> run: " + "🌏" * 4000}, {"text": "<@UROO> run:"},
    {"text": "<@UROO> run: \x00Bad"}, {"text": "<@UROO> run: /reset"},
    {"text": "<@UROO> run: post the result"},
    {"text": "<@UROO> run: watch this topic every week"},
    {"text": "<@UROO> run: look up <#COTHER>"},
    {"text": "<@UROO> could you DM me in the background?"},
])
async def test_ineligible_requests_cannot_fall_through_to_an_action(changes):
    outcome = await submit(event={**EVENT, **changes})
    assert outcome.text and not outcome.new and not outcome.task_id


@pytest.mark.parametrize("changes", [
    {"PROACTIVE_TASKS_ENABLED": False}, {"PROACTIVE_TASK_BOT_USER_ID": ""},
    {"PROACTIVE_EVENT_TEAM_ID": "T2"}, {"PROACTIVE_EVENT_CHANNEL_IDS": ""},
    {"PROACTIVE_TASK_API_KEY": None}, {"PROACTIVE_TASK_API_KEY": "x" * 513},
    {"PROACTIVE_EVENT_BACKEND_ORIGIN": "https://user:key@host"},
    {"PROACTIVE_EVENT_BACKEND_ORIGIN": "https://host/path"},
    {"PROACTIVE_EVENT_BACKEND_ORIGIN": "http://host"},
    {"PROACTIVE_EVENT_BACKEND_ORIGIN": "https://host\n"},
])
async def test_strict_configuration(changes):
    outcome = await submit(settings=SimpleNamespace(**{**vars(SETTINGS), **changes}))
    assert outcome.text and not outcome.new


async def test_private_results_link_only_points_to_the_known_public_owner_page():
    settings = SimpleNamespace(**{**vars(SETTINGS), "PROACTIVE_EVENT_BACKEND_ORIGIN":"https://api.mlai.au"})
    result = await submit(lambda _: httpx.Response(202, json=ACCEPTED), settings=settings)
    assert "<https://api.mlai.au/api/v1/agent-runtime/connected/|Connected agents>" in result.text
    assert ORIGIN not in result.text and TASK not in result.text
    private = await submit(lambda _: httpx.Response(202, json=ACCEPTED))
    assert ORIGIN not in private.text and "https://" not in private.text


async def test_admin_never_connects_and_other_bot_never_claims_a_task():
    admin = SimpleNamespace(**{**vars(SETTINGS), "ROO_SURFACE": "admin"})
    assert await submit(settings=admin) is None
    assert await submit(bot_user_id="UOTHER") is None


async def test_control_instructions_use_existing_authenticated_owner_ui():
    for text in ("cancel my background task", "show my background tasks", "revoke Hermes access"):
        result = await submit(event={**EVENT, "text": "<@UROO> " + text})
        assert result.status == "controls" and "Connected agents" in result.text
        assert "cancelled" not in result.text


async def test_signed_bridge_origin_is_canonical_and_only_the_actor_can_submit(membership):
    source = "a" * 64
    actor = VerifiedBridgeContext(source, str(uuid4()), "member", ())
    event = {**EVENT, "bot_id": "BBRIDGE", "_verified_bridge_context": actor,
             "_slack_event_id": "mlai-chat:" + source}

    def accept(request):
        body = json.loads(request.content)
        assert body["user_id"] == "U1"
        assert body["source_event_id"] == "slack:T1:mlai-chat:" + source
        assert actor.actor_profile_id not in request.content.decode()
        return httpx.Response(202, json=ACCEPTED)

    assert (await submit(accept, event=event)).new
    membership.assert_called_once_with(SETTINGS, "T1", "C1", fresh=True)
    membership.return_value = None
    assert (await submit(event=event)).status == "unavailable"
    for replacement in (None, {"source_event_id": source}, replace(actor, source_event_id="b" * 64)):
        outcome = await submit(event={**event, "_verified_bridge_context": replacement})
        assert outcome.status == "unverified"


async def test_duplicate_subscriptions_and_backend_replay_have_one_owner():
    copy = await submit(event={**EVENT, "type": "message", "_slack_event_id": "Ev2"})
    assert copy.status == "copy" and not copy.text
    seen = set()

    def accept(request):
        key = json.loads(request.content)["source_event_id"]
        first = key not in seen
        seen.add(key)
        return httpx.Response(202, json={**ACCEPTED, "new": first, "status": "queued" if first else "completed"})

    first = await submit(accept)
    second = await submit(accept)
    assert first.text and not second.text and first.task_id == second.task_id
    assert len(seen) == 1 and first.new and not second.new


@pytest.mark.parametrize("code,body,status", [
    (403, {}, "declined"), (400, {}, "declined"), (429, {}, "declined"),
    (202, {**ACCEPTED, "new": "yes"}, "unknown"),
    (202, {**ACCEPTED, "status": "failed"}, "unknown"),
    (202, {**ACCEPTED, "task_id": "invalid"}, "unknown"),
    (202, {**ACCEPTED, "unexpected": "x" * 17_000}, "unknown"),
    (307, {}, "unknown"), (500, {"error": "sensitive"}, "unknown"),
])
async def test_errors_and_ambiguous_results_never_claim_success_or_follow_redirects(code, body, status):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(code, json=body, headers={"Location": "https://untrusted.invalid"})

    result = await submit(respond)
    assert len(calls) == 1 and result.status == status and not result.new
    assert "sensitive" not in result.text and not result.task_id


async def test_slow_membership_check_still_acknowledges_one_queued_task():
    calls = []

    async def accept(request):
        calls.append(json.loads(request.content)["source_event_id"])
        await asyncio.sleep(1.7)
        return httpx.Response(202, json=ACCEPTED)

    result = await submit(accept)
    assert calls == ["slack:T1:Ev1"]
    assert result.new and result.status == "queued" and result.task_id == TASK
    assert "queued" in result.text


async def test_timeout_is_uncertain_without_retry(monkeypatch):
    calls = []
    monkeypatch.setattr("roo.community.hermes._TIMEOUT", 0.02)

    async def wait(request):
        calls.append(request)
        await asyncio.sleep(1)

    result = await submit(wait)
    assert result.status == "unknown" and len(calls) == 1


class TestLauncher(DockerTaskLauncher):
    __test__ = False

    async def verify_broker(self):
        pass

    async def limit(self, machine):
        pass

    async def stop(self, machine):
        pass


async def test_admission_to_task_lease_to_private_completion_or_revocation(tmp_path):
    for revoke in (False, True):
        requests = []
        claim = {}

        def broker(request):
            endpoint = request.url.path.removeprefix(PATH)
            requests.append(endpoint)
            body = json.loads(request.content)
            if endpoint == "admit-slack/":
                assert request.headers["authorization"] == "Bearer " + KEY
                claim["task_id"] = TASK
                claim.update(status="running", resource="slack:T1:C1", instruction=body["instruction"],
                             lease_epoch=3, lease_token=str(uuid4()), model="test",
                             model_token="model" + "1" * 40, tool_token="tools" + "2" * 40,
                             limits={"max_model_calls": 3}, inputs=[], capabilities={"public_web": False})
                return httpx.Response(202, json=ACCEPTED)
            assert request.headers["authorization"] == "Bearer " + WORKER_KEY
            if endpoint == "claim/":
                return httpx.Response(200, json={"task": claim})
            assert body["lease_epoch"] == claim["lease_epoch"] and body["lease_token"] == claim["lease_token"]
            if endpoint == TASK + "/heartbeat/":
                return httpx.Response(200, json={"status": "cancelled" if revoke else "running"})
            if endpoint == TASK + "/fail/":
                return httpx.Response(403)
            assert endpoint == TASK + "/complete/" and body["result"]["text"] == "Private summary."
            return httpx.Response(200, json={"task_id": TASK, "status": "completed"})

        class Runner:
            def __init__(self, command, **kwargs):
                assert command[command.index("--network") + 1] == "roo-hermes-internal"
                assert kwargs["trusted_broker_url"] == "http://hermes-broker:8090/api/v1/agent-runtime/mcp/"

            async def run(self, request):
                assert not revoke and request.max_turns == 3
                assert "Thread root 1000000000.000001." in request.prompt
                assert "slack:T1:C1" in request.prompt
                assert WORKER_KEY not in repr(request) and KEY not in repr(request)
                assert request.broker_token == claim["tool_token"]
                return HermesRunResult("completed", "Private summary.")

        assert (await submit(broker)).task_id == TASK
        cfg = WorkerConfig(enabled=True, worker_key=WORKER_KEY, backend_origin=ORIGIN,
                           broker_origin="http://hermes-broker:8090", model_origin="http://hermes-broker:8090",
                           state_root=tmp_path.resolve())
        async with httpx.AsyncClient(transport=httpx.MockTransport(broker)) as transport:
            result = await Worker(cfg, BackendClient(cfg, transport), TestLauncher(cfg),
                                  runner_factory=Runner).run_once()
        assert result["status"] == ("failed" if revoke else "completed")
        assert requests == ["admit-slack/", "claim/", TASK + "/heartbeat/"] + (
            [TASK + "/fail/"] if revoke else [TASK + "/heartbeat/", TASK + "/complete/"])
        assert not list(tmp_path.iterdir())


async def test_malformed_completion_receipt_requires_reconciliation(monkeypatch):
    async def no_sleep(_):
        pass

    monkeypatch.setattr("roo.proactive.client.asyncio.sleep", no_sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"task_id": str(uuid4()), "status": "completed"})
    )) as transport:
        with pytest.raises(CompletionUnknown):
            await BackendClient(WorkerConfig(backend_origin=ORIGIN), transport).post_completion(TASK, {})


async def test_non_slack_claims_and_malformed_idle_receipts_never_start_a_worker():
    for response in ({}, {"task": {"resource": "community:abc"}}):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=response)
        )) as transport:
            with pytest.raises(BackendError):
                await BackendClient(WorkerConfig(backend_origin=ORIGIN), transport).claim()
