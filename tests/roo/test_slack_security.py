import asyncio
import hashlib
import hmac
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str((Path(__file__).resolve().parents[2] / "roo-standalone")))

from roo import main as main_module
from roo import slack_client as slack_client_module
from roo.config import Settings, get_settings
from roo.logging_safety import sanitize_log_value
from roo.slack_security import (
    SlackRequestReceiptStore,
    SlackRequestVerificationError,
    get_slack_receipt_store,
    verify_slack_request,
)


def _signature(secret: str, timestamp: int, body: bytes) -> str:
    digest = hmac.new(
        secret.encode("utf-8"),
        b"v0:" + str(timestamp).encode("ascii") + b":" + body,
        hashlib.sha256,
    ).hexdigest()
    return f"v0={digest}"


def _signed_headers(secret: str, timestamp: int, body: bytes, content_type: str):
    return {
        "X-Slack-Request-Timestamp": str(timestamp),
        "X-Slack-Signature": _signature(secret, timestamp, body),
        "Content-Type": content_type,
    }


def _settings(tmp_path, **overrides):
    values = {
        "_env_file": None,
        "SLACK_BOT_TOKEN": "xoxb-synthetic",
        "SLACK_SIGNING_SECRET": "synthetic-signing-secret",
        "SLACK_RECEIPTS_DB_PATH": str(tmp_path / "slack-receipts.db"),
        "OPENAI_API_KEY": "synthetic-openai-key",
    }
    values.update(overrides)
    return Settings(**values)


def test_recursive_log_sanitizer_redacts_keys_values_and_workspace_ids():
    email = "private-link@example.com"
    token = "AUniqueAccountLinkToken_12345678901234567890"
    workspace_id = "TWORKSPACE123"

    sanitized = json.dumps(
        sanitize_log_value(
            {
                email: {
                    token: [workspace_id],
                }
            }
        )
    )

    for sentinel in (email, token, workspace_id):
        assert sentinel not in sanitized


@pytest.fixture(autouse=True)
def clear_receipt_store_cache():
    get_slack_receipt_store.cache_clear()
    slack_client_module.get_slack_app_identity.cache_clear()
    yield
    get_slack_receipt_store.cache_clear()
    slack_client_module.get_slack_app_identity.cache_clear()


def test_slack_app_identity_is_complete_and_cached(monkeypatch):
    calls = []

    class FakeSlackClient:
        def auth_test(self):
            calls.append(True)
            return {
                "ok": True,
                "team_id": "TMLAI",
                "bot_id": "BPUBLICROO",
                "user_id": "UPUBLICROO",
            }

    monkeypatch.setattr(slack_client_module, "get_slack_client", lambda: FakeSlackClient())
    first = slack_client_module.get_slack_app_identity()
    second = slack_client_module.get_slack_app_identity()
    assert first == second == {
        "team_id": "TMLAI", "bot_id": "BPUBLICROO", "user_id": "UPUBLICROO",
    }
    assert calls == [True]


def test_slack_app_identity_rejects_unsuccessful_response(monkeypatch):
    class FakeSlackClient:
        def auth_test(self):
            return {
                "ok": False,
                "team_id": "TMLAI",
                "bot_id": "BPUBLICROO",
                "user_id": "UPUBLICROO",
            }

    monkeypatch.setattr(slack_client_module, "get_slack_client", lambda: FakeSlackClient())
    with pytest.raises(slack_client_module.SlackIdentityLookupError, match="did not succeed"):
        slack_client_module.get_slack_app_identity()
    main_module.app.dependency_overrides.clear()


def test_raw_body_hmac_verification_rejects_tampering_and_old_requests():
    secret = "secret"
    now = 1_700_000_000
    body = b'{"type":"event_callback"}'
    signature = _signature(secret, now, body)

    fingerprint = verify_slack_request(
        signing_secret=secret,
        timestamp=str(now),
        signature=signature,
        raw_body=body,
        now=now,
    )

    assert len(fingerprint) == 64
    with pytest.raises(SlackRequestVerificationError, match="does not match"):
        verify_slack_request(
            signing_secret=secret,
            timestamp=str(now),
            signature=signature,
            raw_body=body + b" ",
            now=now,
        )
    with pytest.raises(SlackRequestVerificationError, match="replay window"):
        verify_slack_request(
            signing_secret=secret,
            timestamp=str(now - 301),
            signature=_signature(secret, now - 301, body),
            raw_body=body,
            now=now,
        )


def test_receipt_store_deduplicates_across_instances_and_expires(tmp_path):
    fingerprint = "a" * 64
    first_store = SlackRequestReceiptStore(tmp_path / "receipts.db")
    second_store = SlackRequestReceiptStore(tmp_path / "receipts.db")

    assert first_store.claim(fingerprint, now=1000, ttl_seconds=600)
    assert not second_store.claim(fingerprint, now=1001, ttl_seconds=600)
    assert second_store.claim(fingerprint, now=1601, ttl_seconds=600)


def test_event_processing_lease_recovers_crash_and_fences_stale_completion(tmp_path):
    fingerprint = "b" * 64
    store = SlackRequestReceiptStore(tmp_path / "event-receipts.db")

    first_claim = store.claim_lease(fingerprint, now=1000, lease_seconds=45)
    assert first_claim == 1000
    assert store.claim_event(fingerprint, now=1001, lease_seconds=45) == (
        "processing",
        None,
    )
    assert store.renew(
        fingerprint,
        claim_token=first_claim,
        lease_seconds=45,
        now=1030,
    )
    assert store.claim_lease(fingerprint, now=1046, lease_seconds=45) is None

    recovered_claim = store.claim_lease(fingerprint, now=1076, lease_seconds=45)
    assert recovered_claim == 1076
    assert not store.complete(
        fingerprint,
        claim_token=first_claim,
        ttl_seconds=600,
        now=1077,
    )
    assert store.complete(
        fingerprint,
        claim_token=recovered_claim,
        ttl_seconds=600,
        now=1077,
    )
    assert store.claim_event(fingerprint, now=1100, lease_seconds=45) == (
        "completed",
        None,
    )


@pytest.mark.asyncio
async def test_account_link_task_completes_receipt_only_after_work_finishes(tmp_path):
    configured = _settings(tmp_path)
    fingerprint = "c" * 64
    store = get_slack_receipt_store(configured.SLACK_RECEIPTS_DB_PATH)
    claim_token = store.claim_lease(fingerprint, lease_seconds=45)
    request = SimpleNamespace(
        state=SimpleNamespace(
            slack_event_fingerprint=fingerprint,
            slack_event_claim_token=claim_token,
            roo_settings=configured,
        )
    )
    work_finished = False

    async def work():
        nonlocal work_finished
        work_finished = True

    await main_module._start_slack_event_task(request, work())

    assert work_finished
    assert store.claim_lease(fingerprint, lease_seconds=45) is None


@pytest.mark.asyncio
async def test_failed_account_link_task_releases_receipt_for_retry(tmp_path):
    configured = _settings(tmp_path)
    fingerprint = "d" * 64
    store = get_slack_receipt_store(configured.SLACK_RECEIPTS_DB_PATH)
    claim_token = store.claim_lease(fingerprint, lease_seconds=45)
    request = SimpleNamespace(
        state=SimpleNamespace(
            slack_event_fingerprint=fingerprint,
            slack_event_claim_token=claim_token,
            roo_settings=configured,
        )
    )

    async def fail():
        raise RuntimeError("simulated worker failure")

    with pytest.raises(RuntimeError, match="simulated worker failure"):
        await main_module._start_slack_event_task(request, fail())

    assert store.claim_lease(fingerprint, lease_seconds=45) is not None


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ({"type": "message", "user": "U123", "text": "hello"}, True),
        ({"type": "message", "user": "U123", "text": "connect my Roo account"}, True),
        ({"type": "app_mention", "user": "U123", "text": "hello"}, True),
        ({"type": "app_mention", "user": "UBRIDGE", "bot_id": "BBRIDGE", "text": "hello"}, True),
        ({"type": "message", "bot_id": "B123", "text": "hello"}, False),
        ({"type": "reaction_added", "user": "U123"}, False),
    ],
)
def test_all_async_user_message_events_use_recoverable_receipts(event, expected):
    body = json.dumps(
        {
            "type": "event_callback",
            "event_id": "Ev123",
            "team_id": "T123",
            "event": event,
        }
    ).encode()

    fingerprint = main_module._retry_managed_slack_event_fingerprint(
        body,
        "a" * 64,
    )
    assert (fingerprint is not None) is expected
    if expected:
        assert fingerprint == hashlib.sha256(
            b"slack-event:T123:Ev123"
        ).hexdigest()


def test_semantic_account_link_event_is_retried_until_async_work_completes(
    tmp_path,
    monkeypatch,
):
    configured = _settings(tmp_path)
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    client = TestClient(main_module.app)
    scheduled = []
    handled = []

    async def handle(event):
        handled.append(event["text"])

    monkeypatch.setattr(main_module, "_handle_mention", handle)
    monkeypatch.setattr(main_module, "start_slack_action", scheduled.append)
    body = json.dumps(
        {
            "type": "event_callback",
            "event_id": "EvSemanticLink",
            "team_id": "T123",
            "event": {
                "type": "message",
                "channel_type": "im",
                "channel": "D123",
                "user": "U123",
                "text": "please connect my Roo account",
            },
        },
        separators=(",", ":"),
    ).encode()
    timestamp = int(time.time())
    headers = _signed_headers(
        configured.SLACK_SIGNING_SECRET,
        timestamp,
        body,
        "application/json",
    )

    first = client.post("/slack/events", content=body, headers=headers)
    duplicate_while_processing = client.post(
        "/slack/events",
        content=body,
        headers=headers,
    )

    assert first.status_code == 503
    assert duplicate_while_processing.status_code == 503
    assert len(scheduled) == 1
    asyncio.run(scheduled.pop())

    completed_retry = client.post("/slack/events", content=body, headers=headers)
    assert completed_retry.status_code == 200
    assert handled == ["please connect my Roo account"]


def test_failed_async_event_is_released_for_a_fresh_retry(tmp_path, monkeypatch):
    configured = _settings(tmp_path)
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    client = TestClient(main_module.app)
    scheduled = []
    should_fail = True

    async def handle(_event):
        if should_fail:
            raise RuntimeError("simulated crash")

    monkeypatch.setattr(main_module, "_handle_mention", handle)
    monkeypatch.setattr(main_module, "start_slack_action", scheduled.append)
    body = json.dumps(
        {
            "type": "event_callback",
            "event_id": "EvRetryAfterCrash",
            "team_id": "T123",
            "event": {
                "type": "message",
                "channel_type": "im",
                "channel": "D123",
                "user": "U123",
                "text": "connect my Founder Tools account",
            },
        },
        separators=(",", ":"),
    ).encode()
    timestamp = int(time.time())
    headers = _signed_headers(
        configured.SLACK_SIGNING_SECRET,
        timestamp,
        body,
        "application/json",
    )

    assert client.post("/slack/events", content=body, headers=headers).status_code == 503
    with pytest.raises(RuntimeError, match="simulated crash"):
        asyncio.run(scheduled.pop())

    should_fail = False
    assert client.post("/slack/events", content=body, headers=headers).status_code == 503
    assert len(scheduled) == 1
    asyncio.run(scheduled.pop())
    assert client.post("/slack/events", content=body, headers=headers).status_code == 200


@pytest.mark.parametrize(
    ("path", "body", "content_type"),
    (
        (
            "/slack/events",
            b'{"type":"url_verification","challenge":"challenge-1"}',
            "application/json",
        ),
        (
            "/slack/commands",
            b"command=%2Froo&text=hello&user_id=U123&channel_id=C123",
            "application/x-www-form-urlencoded",
        ),
        (
            "/slack/actions",
            urlencode({"payload": json.dumps({"actions": []})}).encode("utf-8"),
            "application/x-www-form-urlencoded",
        ),
    ),
)
def test_all_slack_endpoints_reject_invalid_signatures(tmp_path, path, body, content_type):
    configured = _settings(tmp_path)
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    client = TestClient(main_module.app)
    timestamp = int(time.time())
    headers = {
        "X-Slack-Request-Timestamp": str(timestamp),
        "X-Slack-Signature": "v0=" + "0" * 64,
        "Content-Type": content_type,
    }

    response = client.post(path, content=body, headers=headers)

    assert response.status_code == 403


def test_signed_url_verification_returns_challenge(tmp_path):
    configured = _settings(tmp_path)
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    client = TestClient(main_module.app)
    body = b'{"type":"url_verification","challenge":"challenge-1"}'
    timestamp = int(time.time())

    response = client.post(
        "/slack/events",
        content=body,
        headers=_signed_headers(
            configured.SLACK_SIGNING_SECRET,
            timestamp,
            body,
            "application/json",
        ),
    )

    assert response.status_code == 200
    assert response.json() == {"challenge": "challenge-1"}


def test_signed_malformed_event_json_returns_bad_request(tmp_path):
    configured = _settings(tmp_path)
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    client = TestClient(main_module.app)
    body = b"{not-json"
    timestamp = int(time.time())

    response = client.post(
        "/slack/events",
        content=body,
        headers=_signed_headers(
            configured.SLACK_SIGNING_SECRET,
            timestamp,
            body,
            "application/json",
        ),
    )

    assert response.status_code == 400


def test_duplicate_signed_command_is_acknowledged_without_reexecution(tmp_path):
    configured = _settings(tmp_path)
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    client = TestClient(main_module.app)
    body = b"command=%2Froo&text=hello&user_id=U123&channel_id=C123"
    timestamp = int(time.time())
    headers = _signed_headers(
        configured.SLACK_SIGNING_SECRET,
        timestamp,
        body,
        "application/x-www-form-urlencoded",
    )

    first = client.post("/slack/commands", content=body, headers=headers)
    second = client.post("/slack/commands", content=body, headers=headers)

    assert first.status_code == 200
    assert "received" in first.json()["text"]
    assert second.status_code == 200
    assert second.json() == {}


def test_admin_surface_ignores_signed_event_outside_allowlist(tmp_path, monkeypatch):
    configured = _settings(
        tmp_path,
        ROO_SURFACE="admin",
        ROO_ALLOWED_CHANNEL_IDS="GADMIN123",
    )
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    client = TestClient(main_module.app)
    scheduled = []

    def fake_create_task(coro):
        coro.close()
        scheduled.append(coro)

    monkeypatch.setattr(main_module.asyncio, "create_task", fake_create_task)
    body = json.dumps(
        {
            "type": "event_callback",
            "event": {
                "type": "app_mention",
                "channel": "CPUBLIC123",
                "user": "UADMIN123",
                "ts": "1.2",
                "text": "hello",
            },
        },
        separators=(",", ":"),
    ).encode("utf-8")
    timestamp = int(time.time())

    response = client.post(
        "/slack/events",
        content=body,
        headers=_signed_headers(
            configured.SLACK_SIGNING_SECRET,
            timestamp,
            body,
            "application/json",
        ),
    )

    assert response.status_code == 200
    assert scheduled == []


def test_internal_mention_endpoint_is_disabled_or_bearer_authenticated(tmp_path, monkeypatch):
    configured = _settings(tmp_path, INTERNAL_MENTION_API_KEY="internal-mention-key")
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    client = TestClient(main_module.app)
    captured = {}

    class FakeAgent:
        async def handle_mention(self, **kwargs):
            captured.update(kwargs)
            return {"message": "ok", "skill_used": None}

    monkeypatch.setattr(main_module, "get_agent", lambda: FakeAgent())
    payload = {"text": "hello", "user_id": "UADMIN123", "channel_id": "C123"}

    denied = client.post("/api/mention", json=payload)
    allowed = client.post(
        "/api/mention",
        json=payload,
        headers={"Authorization": "Bearer internal-mention-key"},
    )

    assert denied.status_code == 401
    assert allowed.status_code == 200
    assert captured["user_id"] == "UADMIN123"

    admin_settings = _settings(
        tmp_path,
        ROO_SURFACE="admin",
        ROO_ALLOWED_DM_USER_IDS="UADMIN123",
        INTERNAL_MENTION_API_KEY="internal-mention-key",
    )
    main_module.app.dependency_overrides[get_settings] = lambda: admin_settings
    admin_response = client.post(
        "/api/mention",
        json=payload,
        headers={"Authorization": "Bearer internal-mention-key"},
    )
    assert admin_response.status_code == 404


@pytest.mark.asyncio
async def test_account_link_mention_ingress_logs_no_identity_or_token_sentinels(
    monkeypatch,
    capsys,
):
    token = "AUniqueAccountLinkToken_12345678901234567890"
    email = "private-link@example.com"
    slack_user_id = "UACCOUNT123"
    channel_id = "CSECRET123"
    thread_ts = "1758000000.123456"
    text = (
        "<@UROOBOT123> link https://mlai.au/founder-tools/link-roo?token="
        f"{token} for {email} <@{slack_user_id}>"
    )

    class FakeAgent:
        async def handle_mention(self, **kwargs):
            assert kwargs["user_id"] == slack_user_id
            assert kwargs["channel_id"] == channel_id
            return {
                "message": "",
                "skill_used": "mlai-points",
                "data": {"action": "link_founder_account"},
                "suppress_post": True,
            }

    monkeypatch.setattr(main_module, "get_agent", lambda: FakeAgent())

    result = await main_module._handle_mention(
        {
            "user": slack_user_id,
            "channel": channel_id,
            "thread_ts": thread_ts,
            "ts": thread_ts,
            "text": text,
        }
    )

    assert result["result"]["data"]["action"] == "link_founder_account"
    output = capsys.readouterr().out
    for sentinel in (token, email, slack_user_id, channel_id, thread_ts):
        assert sentinel not in output
    assert "destination_type=channel" in output
    assert "[url]" in output


def test_account_link_button_click_log_excludes_slack_identity(tmp_path, capsys):
    configured = _settings(tmp_path, FOUNDER_ACCOUNT_LINK_ENABLED=True)
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    client = TestClient(main_module.app)
    slack_user_id = "UACCOUNTLINKSENTINEL"
    payload = {
        "type": "block_actions",
        "user": {"id": slack_user_id},
        "channel": {"id": "DPRIVATE123"},
        "team": {"id": "TWORKSPACE123"},
        "message": {"ts": "1758000000.123456"},
        "actions": [{"action_id": "roo_link_founder_account"}],
    }
    body = urlencode({"payload": json.dumps(payload)}).encode("utf-8")
    timestamp = int(time.time())

    response = client.post(
        "/slack/actions",
        content=body,
        headers=_signed_headers(
            configured.SLACK_SIGNING_SECRET,
            timestamp,
            body,
            "application/x-www-form-urlencoded",
        ),
    )

    assert response.status_code == 200
    output = capsys.readouterr().out
    assert "FOUNDER_ACCOUNT_LINK_BUTTON_CLICKED" in output
    assert slack_user_id not in output


@pytest.mark.parametrize(
    "channel_payload",
    [
        {"id": "CPUBLIC123"},
        {"id": "GPRIVATE123"},
        {"id": ""},
        None,
        "DFAKE123",
    ],
)
def test_send_dm_never_posts_to_a_non_dm_channel(monkeypatch, channel_payload):
    class FakeSlackClient:
        def conversations_open(self, **kwargs):
            return {"ok": True, "channel": channel_payload}

    posted = []
    monkeypatch.setattr(
        slack_client_module,
        "get_slack_client",
        lambda: FakeSlackClient(),
    )
    monkeypatch.setattr(
        slack_client_module,
        "post_message",
        lambda *args, **kwargs: posted.append((args, kwargs)),
    )

    result = slack_client_module.send_dm("U123", "private")

    assert result is None
    assert posted == []


def test_send_dm_posts_only_after_validating_a_dm_channel(monkeypatch):
    class FakeSlackClient:
        def conversations_open(self, **kwargs):
            return {"ok": True, "channel": {"id": "DPRIVATE123"}}

    posted = []
    monkeypatch.setattr(
        slack_client_module,
        "get_slack_client",
        lambda: FakeSlackClient(),
    )
    monkeypatch.setattr(
        slack_client_module,
        "post_message",
        lambda *args, **kwargs: posted.append((args, kwargs)) or {"ok": True},
    )

    result = slack_client_module.send_dm("U123", "private", blocks=[])

    assert result == {"ok": True}
    assert posted == [
        (
            ("DPRIVATE123", "private"),
            {"redact_logs": False, "_redact_destination": True, "blocks": []},
        )
    ]


def test_send_dm_open_failure_logs_no_identity_or_external_error(monkeypatch, capsys):
    class FakeSlackClient:
        def conversations_open(self, **kwargs):
            raise RuntimeError("Slack failed for UPRIVATE1 private@example.com\nforged")

    monkeypatch.setattr(
        slack_client_module,
        "get_slack_client",
        lambda: FakeSlackClient(),
    )

    assert slack_client_module.send_dm("UPRIVATE1", "private") is None

    output = capsys.readouterr().out
    assert "UPRIVATE1" not in output
    assert "private@example.com" not in output
    assert "forged" not in output
    assert "error_type=RuntimeError" in output


def test_send_dm_post_failure_logs_no_dm_channel_or_error_payload(
    monkeypatch,
    capsys,
):
    class FakeSlackClient:
        def conversations_open(self, **kwargs):
            return {"ok": True, "channel": {"id": "DPRIVATE123"}}

        def chat_postMessage(self, **kwargs):
            return {
                "ok": False,
                "error": "ratelimited UPRIVATE1 private@example.com\nforged",
            }

    monkeypatch.setattr(
        slack_client_module,
        "get_slack_client",
        lambda: FakeSlackClient(),
    )

    response = slack_client_module.send_dm("UPRIVATE1", "private")

    assert response["ok"] is False
    output = capsys.readouterr().out
    assert "DPRIVATE123" not in output
    assert "UPRIVATE1" not in output
    assert "private@example.com" not in output
    assert "ratelimited" not in output
    assert "forged" not in output
    assert "reason_code=slack_api_error" in output


@pytest.mark.parametrize("outcome", ["success", "api_error", "exception"])
def test_shared_message_logging_never_exposes_destination_or_transport_payload(
    monkeypatch,
    capsys,
    outcome,
):
    channel_id = "CSECRET123"
    thread_ts = "1758000000.123456"
    slack_user_id = "UACCOUNT123"
    email = "private-link@example.com"
    token = "AUniqueAccountLinkToken_12345678901234567890"

    class FakeSlackClient:
        def chat_postMessage(self, **kwargs):
            if outcome == "success":
                return {"ok": True}
            if outcome == "api_error":
                return {
                    "ok": False,
                    "error": f"failed {slack_user_id} {email} {token}",
                }
            raise RuntimeError(f"failed {slack_user_id} {email} {token}")

    monkeypatch.setattr(
        slack_client_module,
        "get_slack_client",
        lambda: FakeSlackClient(),
    )

    if outcome == "exception":
        with pytest.raises(RuntimeError):
            slack_client_module.post_message(
                channel_id,
                "sensitive body",
                thread_ts=thread_ts,
            )
    else:
        slack_client_module.post_message(
            channel_id,
            "sensitive body",
            thread_ts=thread_ts,
        )

    output = capsys.readouterr().out
    for sentinel in (
        channel_id,
        thread_ts,
        slack_user_id,
        email,
        token,
    ):
        assert sentinel not in output
    assert "destination_type=channel" in output or "Slack message failed" in output


def test_shared_ephemeral_logging_never_exposes_identity_or_error_payload(
    monkeypatch,
    capsys,
):
    channel_id = "CSECRET123"
    slack_user_id = "UACCOUNT123"
    thread_ts = "1758000000.123456"
    token = "AUniqueAccountLinkToken_12345678901234567890"

    class FakeSlackClient:
        def chat_postEphemeral(self, **kwargs):
            return {
                "ok": False,
                "error": f"failed {slack_user_id} {token}",
            }

    monkeypatch.setattr(
        slack_client_module,
        "get_slack_client",
        lambda: FakeSlackClient(),
    )

    slack_client_module.post_ephemeral(
        channel_id,
        slack_user_id,
        "private text",
        thread_ts=thread_ts,
    )

    output = capsys.readouterr().out
    for sentinel in (channel_id, slack_user_id, thread_ts, token):
        assert sentinel not in output
    assert "reason_code=slack_api_error" in output


def test_channel_context_failure_logs_no_destination_or_error_payload(
    monkeypatch,
    capsys,
):
    channel_id = "CSECRETCONTEXT123"
    slack_user_id = "UACCOUNT123"
    token = "AUniqueAccountLinkToken_12345678901234567890"

    class FakeSlackClient:
        def conversations_info(self, **kwargs):
            raise RuntimeError(f"failed {slack_user_id} {token}")

    slack_client_module._channel_context_cache.clear()
    monkeypatch.setattr(
        slack_client_module,
        "get_slack_client",
        lambda: FakeSlackClient(),
    )

    assert slack_client_module.get_channel_context(channel_id) == {}

    output = capsys.readouterr().out
    for sentinel in (channel_id, slack_user_id, token):
        assert sentinel not in output
    assert "error_type=RuntimeError" in output


def test_threaded_internal_reply_requires_public_service_credential(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from roo import internal_mentions

    configured = _settings(tmp_path, INTERNAL_MENTION_API_KEY="synthetic-mention-key")
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    agent = Mock()
    agent.handle_mention = AsyncMock(return_value={"message": "Booking request received"})
    post = Mock(return_value={"ok": True})
    monkeypatch.setattr(main_module, "get_agent", lambda: agent)
    monkeypatch.setattr(internal_mentions, "post_message", post)
    client = TestClient(main_module.app)
    payload = {
        "text": "Please book me in on 2026-09-08.",
        "user_id": "UMEMBER", "channel_id": "CCOWORK", "thread_ts": "123.456",
        "post_reply": True, "request_id": "49ef0a0b-bdf4-4aa4-a184-20644cd4e758",
    }
    denied = client.post("/api/mention", json=payload)
    assert denied.status_code == 401
    agent.handle_mention.assert_not_called()
    post.assert_not_called()
    allowed = client.post("/api/mention", json=payload,
                          headers={"Authorization": "Bearer synthetic-mention-key"})
    assert allowed.status_code == 200
    assert allowed.json()["reply_delivered"] is True
    post.assert_called_once()


def test_retired_coworking_slash_command_only_gives_mention_guidance(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from roo.clients.mlai_backend import MLAIBackendClient

    configured = _settings(tmp_path)
    main_module.app.dependency_overrides[get_settings] = lambda: configured
    backend = AsyncMock(side_effect=AssertionError("Retired slash command must not call backend"))
    monkeypatch.setattr(MLAIBackendClient, '_request', backend)
    # Even unrelated command text must not escape into the old GitHub handler.
    body = urlencode({'command':'/coworking-today','text':'connect github',
                      'user_id':'UADMIN','channel_id':'C123'}).encode()
    headers = _signed_headers(configured.SLACK_SIGNING_SECRET, int(time.time()), body,
                              'application/x-www-form-urlencoded')
    response = TestClient(main_module.app).post('/slack/commands', content=body, headers=headers)
    assert response.json()['response_type'] == 'ephemeral'
    assert '@Roo coworking-today' in response.json()['text']
    backend.assert_not_called()


@pytest.mark.parametrize("command,threaded,admin,outcome,day", [
    ("book in <@UTHIAGO>", True, {"role": "committee"}, "booked", "2026-12-22"),
    ("book <@UTHIAGO>", False, {"role": "admin"}, "booked", "2026-12-22"),
    ("book <@UTHIAGO>", False, {"role": "committee"}, "booked", "2026-12-22"),
    ("book <@UTHIAGO>", True, {"role": "committee"}, "booked", "2026-12-22"),
    ("book in <@UTHIAGO>", True, {"role": "admin"}, "booked", "2026-12-22"),
    ("check in <@UTHIAGO>", True, {"role": "committee"}, "booked", "2026-12-22"),
    ("Check <@UTHIAGO|Thiago> in tomorrow!", False, {"role": "admin"}, "booked", "2026-12-23"),
    ("please check <@UTHIAGO> in for coworking", True, {"role": "admin"}, "booked", "2026-12-22"),
    ("Book <@UTHIAGO> on 2026-12-23 please", True, {"role": "committee"}, "booked", "2026-12-23"),
    ("check in <@UTHIAGO>", True, {"role": "committee", "is_active": False}, "denied", None),
    ("check <@UTHIAGO> in", False, None, "denied", None),
    ("book <@UTHIAGO|Thiago> in tomorrow", True, {"role": "portfolio_lead"}, "booked", "2026-12-23"),
    ("book in <@UTHIAGO>", True, None, "denied", None),
    ("book in <@UTHIAGO>", True, {"role": "admin", "is_active": False}, "denied", None),
    ("book in <@UTHIAGO>", True, {"role": "admin", "slack_user_id": "UROOT"}, "denied", None),
    ("book <@UTHIAGO>", False, {"role": "partner"}, "denied", None),
    ("book in <@UTHIAGO>", True, {"role": "committee"}, "shortfall", "2026-12-22"),
])
def test_signed_tagged_coworking_booking(tmp_path, monkeypatch, command, threaded, admin, outcome, day):
    """Exercise the actual Slack receipt, routing, Points client and reply formatters."""
    from datetime import date
    from unittest.mock import AsyncMock, Mock

    import httpx
    from roo import agent, config, router
    from roo.backend_identity import get_backend_actor_context
    from roo.clients.mlai_backend import MLAIBackendClient
    from roo.coworking_booking_intents import build_coworking_operation_id
    from roo.llm import ToolCall
    from roo.request_context import ChannelMetadata
    from roo.skills.executors import mlai_points

    configured = _settings(tmp_path, MLAI_BACKEND_URL="http://127.0.0.1:8001", ROO_API_KEY="test")
    monkeypatch.setattr(config, "_settings", configured)
    monkeypatch.setitem(main_module.app.dependency_overrides, get_settings, lambda: configured)
    monkeypatch.setattr(main_module, "get_agent", agent.RooAgent)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")
    monkeypatch.setattr(slack_client_module, "get_channel_metadata", lambda _: ChannelMetadata(
        status="available", name="cowork-and-chill-melbourne"))
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 12, 22))
    root = "1797922000.000001"
    history = [
        {"ts": root, "user": "UROOT", "text": "<@UROO> book <@UTHIAGO>"},
        {"ts": "1797922001.000001", "user": "UROO", "text": "They need to book themselves."},
        {"ts": "1797922002.000001", "user": "UROOT", "text": "<@UREPLY> why!"},
    ]
    monkeypatch.setattr(agent, "get_thread_messages", lambda *_: history if threaded else [])
    model = AsyncMock(return_value=ToolCall(name="respond_in_chat", arguments={}))
    monkeypatch.setattr(router, "chat_tools", model)
    monkeypatch.setattr(agent.RooAgent, "_general_response", AsyncMock(return_value="Chat fallback"))
    scheduled, requests = [], []
    post, dm = Mock(return_value={"ok": True}), Mock(return_value={"ok": True})
    monkeypatch.setattr(main_module, "start_slack_action", scheduled.append)
    monkeypatch.setattr(main_module, "post_message", post)
    monkeypatch.setattr(mlai_points, "send_dm", dm)
    actor = "UREPLY" if threaded else "UROOT"
    booking = {
        "id": "00000000-0000-4000-8000-000000000001", "date": day,
        "status": "booked", "points_cost": 8, "standard_points_cost": 8,
        "monthly_update_discount_applied": False, "founder_tools_account_linked": False,
        "founder_tools_connection_type": None, "founder_tools_explicitly_linked": False,
    }
    store = Mock()
    store.record_intent.return_value = {"id": 1}
    store.reserve_for_processing.return_value = {"id": 1, "locked_by": "test", "idempotency_key": "op"}
    store.reserve_notification.side_effect = lambda *a, **kw: {
        **store.record_intent.call_args.kwargs, "id": 1, "notification_locked_by": "test",
        "status": "confirmed", "backend_result_json": json.dumps(booking),
    }
    monkeypatch.setattr(mlai_points, "get_coworking_intent_store", lambda: store)

    async def backend(self, method, path, **kwargs):
        requests.append((method, path, kwargs, get_backend_actor_context()))
        status = 200
        if path.endswith(f"/admins/{actor}/"):
            status = 200 if admin else 404
            data = {"slack_user_id": actor, "is_active": True, **(admin or {})}
        elif path.endswith("/coworking/book/"):
            data = booking
            if outcome == "shortfall":
                status, data = 400, {"error": "Insufficient balance: 3 < 8 required"}
        elif path.endswith("/coworking/my-bookings/"):
            data = [booking]
        elif path.endswith("/users/UTHIAGO/balance/"):
            data = {"balance": 137}
        else:
            pytest.fail(f"Unexpected backend call {path}")
        return httpx.Response(status, json=data, request=httpx.Request(method, path))

    monkeypatch.setattr(MLAIBackendClient, "_request", backend)
    event = {"type": "app_mention", "channel": "CCOWORK", "channel_type": "channel",
             "text": f"<@UROO> {command} ", "user": actor, "ts": root}
    if threaded:
        event.update(thread_ts=root, ts="1797922003.000001")
    body = json.dumps({"type": "event_callback", "event_id": "EvBooking",
                       "team_id": "TMLAI", "event": event}).encode()
    headers = _signed_headers(configured.SLACK_SIGNING_SECRET, int(time.time()), body, "application/json")
    client = TestClient(main_module.app)
    assert client.post("/slack/events", content=body, headers=headers).status_code == 503
    assert client.post("/slack/events", content=body, headers=headers).status_code == 503
    asyncio.run(scheduled.pop())
    assert client.post("/slack/events", content=body, headers=headers).status_code == 200
    assert not scheduled
    model.assert_not_awaited()
    assert requests[0][:2] == ("GET", f"/api/v1/points/admins/{actor}/")
    assert requests[0][2]["params"] == {"purpose": "coworking_checkin", "slack_team_id": "TMLAI"}
    assert all(ctx.acting_slack_user_id == actor and ctx.event_id == "EvBooking"
               for _, _, _, ctx in requests)
    post.assert_called_once()
    reply = post.call_args.kwargs
    assert reply["thread_ts"] == root and reply["channel"] == "CCOWORK"
    assert "137" not in reply["text"]
    if outcome == "denied":
        assert "full Points Admin" in reply["text"]
        if (admin or {}).get("role") != "partner":
            assert "admins, committee members and portfolio leads" in reply["text"]
        assert len(requests) == 1
        store.record_intent.assert_not_called()
        store.record_batch_intent.assert_not_called()
        dm.assert_not_called()
        return

    store.record_intent.assert_called_once_with(
        slack_user_id="UTHIAGO", requested_by_slack_id=actor, booking_date=day,
        channel_id="CCOWORK", thread_ts=root,
    )
    assert [path for method, path, *_ in requests if method == "POST"] == ["/api/v1/points/coworking/book/"]
    payload = requests[1][2]["json"]
    assert payload["admin_slack_user_id"] == actor
    assert payload["slack_user_id"] == "UTHIAGO" and payload["date"] == day
    assert payload["operation_id"] == build_coworking_operation_id("op")
    if outcome == "shortfall":
        assert "Not enough Roo Points" in reply["text"]
        assert "3" not in reply["text"] and "8" not in reply["text"]
        dm.assert_not_called()
    else:
        assert f"Checked <@UTHIAGO> in for **{day}**" in reply["text"]
        dm.assert_called_once()
        assert dm.call_args.args[0] == "UTHIAGO" and "137" in dm.call_args.args[1]
