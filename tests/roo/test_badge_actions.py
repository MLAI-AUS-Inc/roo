"""Signed Approve and Skip buttons for badge proposals (badge build R1)."""
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from roo import badge_actions
from roo import main as main_module
from roo.badge_actions import (
    BADGE_PROPOSAL_APPROVE,
    BADGE_PROPOSAL_SKIP,
    BadgeActionTokenError,
    handle_badge_proposal_action,
    issue_badge_action_token,
    verify_badge_action_token,
)
from roo.clients.mlai_backend import MLAIBackendClient
from roo.config import Settings

SECRET = "badge-action-secret-for-tests-0123456789"
PROPOSAL = "5b0f7f0e-8a43-4d6e-9a1e-6f5c2f4f1c11"
NOW = 1_800_000_000


def _settings(**overrides):
    values = dict(
        BADGE_SLACK_ACTIONS_ENABLED=True,
        BADGE_ACTION_SIGNING_SECRET=SECRET,
        MLAI_BACKEND_URL="https://backend.test",
        ROO_API_KEY="roo-key",
        ROO_SURFACE="public",
        ROO_UNIFIED_ADMIN_ROUTING_ENABLED=False,
        SLACK_RECEIPTS_DB_PATH="unused.db",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _token(decision="approve", user="UAPPROVER", now=None, ttl=3600, secret=SECRET):
    return issue_badge_action_token(
        signing_secret=secret,
        proposal_id=PROPOSAL,
        decision=decision,
        recipient_slack_id=user,
        now=now,
        ttl_seconds=ttl,
    )


class FakeClient:
    def __init__(self, response=None, exc=None):
        self.calls = []
        self.response = response
        self.exc = exc

    async def decide_badge_proposal(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc:
            raise self.exc
        return self.response


def _response(status, body):
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://backend.test"))


def _body(response):
    return json.loads(response.body)


async def _click(client, *, action_id=BADGE_PROPOSAL_APPROVE, value=None, user="UAPPROVER", **settings):
    return await handle_badge_proposal_action(
        settings=_settings(**settings),
        action_id=action_id,
        action_value=_token() if value is None else value,
        verified_user_id=user,
        client_factory=lambda: client,
    )


def test_token_round_trip_binds_proposal_decision_and_recipient():
    action = verify_badge_action_token(_token(now=NOW), signing_secret=SECRET, now=NOW + 10)
    assert action.proposal_id == PROPOSAL
    assert action.decision == "approve"
    assert action.recipient_slack_id == "UAPPROVER"
    assert action.expires_at - action.issued_at == 3600


def test_token_rejects_tampering_wrong_key_expiry_and_long_lifetimes():
    token = _token(now=NOW)
    payload, signature = token.split(".")
    forged = badge_actions._urlsafe_encode(
        json.dumps({"d": "approve", "exp": NOW + 60, "iat": NOW, "pid": PROPOSAL,
                    "u": "UOTHER", "v": 1}, separators=(",", ":"), sort_keys=True).encode()
    )
    for bad in (f"{forged}.{signature}", f"{payload}.{signature[:-2]}AA", "nope", "", "a.b" * 2000):
        with pytest.raises(BadgeActionTokenError) as caught:
            verify_badge_action_token(bad, signing_secret=SECRET, now=NOW)
        assert caught.value.code == "invalid_token"
    with pytest.raises(BadgeActionTokenError) as caught:
        verify_badge_action_token(token, signing_secret="another-secret-0123456789abcdef", now=NOW)
    assert caught.value.code == "invalid_token"
    with pytest.raises(BadgeActionTokenError) as caught:
        verify_badge_action_token(token, signing_secret=SECRET, now=NOW + 3600)
    assert caught.value.code == "expired_token"
    with pytest.raises(BadgeActionTokenError) as caught:
        verify_badge_action_token(token, signing_secret="", now=NOW)
    assert caught.value.code == "signing_unavailable"
    with pytest.raises(BadgeActionTokenError):
        _token(ttl=72 * 3600 + 1)
    # A token issued in the future is refused.
    with pytest.raises(BadgeActionTokenError):
        verify_badge_action_token(_token(now=NOW + 120), signing_secret=SECRET, now=NOW)


@pytest.mark.asyncio
async def test_approve_calls_backend_once_with_verified_identity():
    client = FakeClient(_response(200, {"outcome": "awarded"}))
    token = _token()
    response = await _click(client, value=token)
    body = _body(response)
    assert body["response_type"] == "ephemeral"
    assert body["replace_original"] is False
    assert "Approved" in body["text"]
    assert client.calls == [
        {"proposal_id": PROPOSAL, "slack_user_id": "UAPPROVER", "decision": "approve", "token": token}
    ]


@pytest.mark.asyncio
async def test_skip_reports_skipped():
    client = FakeClient(_response(200, {"outcome": "skipped"}))
    response = await _click(client, action_id=BADGE_PROPOSAL_SKIP, value=_token("skip"))
    assert "Skipped" in _body(response)["text"]
    assert client.calls[0]["decision"] == "skip"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"value": "forged.token"}, "couldn't verify"),
        ({"value": "__expired__"}, "expired"),
        ({"user": "UINTRUDER"}, "Only the person this report was sent to"),
        ({"action_id": BADGE_PROPOSAL_SKIP}, "couldn't verify"),  # approve token on Skip
        ({"BADGE_ACTION_SIGNING_SECRET": ""}, "couldn't verify"),
        ({"BADGE_SLACK_ACTIONS_ENABLED": False}, "isn't switched on"),
        ({"ROO_SURFACE": "admin"}, "Badge proposals"),
    ],
)
async def test_untrusted_clicks_get_an_ephemeral_error_and_never_reach_backend(kwargs, expected):
    client = FakeClient(_response(200, {"outcome": "awarded"}))
    if kwargs.get("value") == "__expired__":
        kwargs["value"] = _token(now=time.time() - 3600, ttl=60)
    response = await _click(client, **kwargs)
    body = _body(response)
    assert body["response_type"] == "ephemeral"
    assert expected in body["text"]
    assert client.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, code, expected",
    [
        (403, "self_approval_forbidden", "can't approve a badge for yourself"),
        (403, "nominator_cannot_approve", "someone else on the committee"),
        (409, "already_decided", "already decided"),
        (409, "version_conflict", "already decided"),
        (409, "held_back", "manually revoked"),
        (409, "recognition_reversed", "work approval was reversed"),
        (409, "ineligible", "can't receive this badge right now"),
        (403, "not_permitted", "Only committee members and admins"),
        (403, "invalid_token", "couldn't verify"),
        (404, "not_found", "couldn't find that proposal"),
        (500, "", "couldn't record that decision"),
    ],
)
async def test_backend_refusals_map_to_ephemeral_replies(status, code, expected):
    client = FakeClient(_response(status, {"error": code} if code else {}))
    body = _body(await _click(client))
    assert body["response_type"] == "ephemeral"
    assert expected in body["text"]
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_backend_transport_failure_changes_nothing():
    client = FakeClient(exc=httpx.ConnectError("down"))
    body = _body(await _click(client))
    assert "nothing changed" in body["text"]


@pytest.mark.asyncio
async def test_client_posts_to_internal_decision_route_with_strict_roo_key(monkeypatch):
    captured = {}

    async def fake_request(self, method, endpoint, **kwargs):
        captured.update(method=method, endpoint=endpoint, **kwargs)
        return _response(200, {"outcome": "awarded"})

    monkeypatch.setattr(MLAIBackendClient, "_request", fake_request)
    client = MLAIBackendClient(base_url="https://backend.test", api_key="roo-key", surface="public")
    await client.decide_badge_proposal(
        proposal_id=PROPOSAL.upper(), slack_user_id="UAPPROVER", decision="skip", token="t"
    )
    assert captured["method"] == "POST"
    assert captured["endpoint"] == (
        f"/api/v1/community-chat/volunteer/internal/badge-proposals/{PROPOSAL}/decision/"
    )
    assert captured["json"] == {"slack_user_id": "UAPPROVER", "decision": "skip", "token": "t"}
    assert captured["headers"] == {"X-API-Key": "roo-key"}
    with pytest.raises(ValueError):
        await client.decide_badge_proposal(
            proposal_id="../../points", slack_user_id="U1", decision="skip", token="t"
        )


@pytest.mark.asyncio
async def test_slack_action_endpoint_routes_both_buttons_with_verified_user(monkeypatch):
    captured = []

    async def handle(**kwargs):
        captured.append(kwargs)
        return badge_actions._reply("handled")

    monkeypatch.setattr(main_module, "handle_badge_proposal_action", handle)
    settings = _settings()
    for action_id in (BADGE_PROPOSAL_APPROVE, BADGE_PROPOSAL_SKIP):
        payload = {
            "type": "block_actions",
            "user": {"id": "UAPPROVER"},
            "channel": {"id": "DREPORT"},
            "actions": [{"action_id": action_id, "value": "signed"}],
        }

        class FakeRequest:
            state = SimpleNamespace(slack_duplicate=False, roo_settings=settings)

            async def form(self):
                return {"payload": json.dumps(payload)}

        response = await main_module.slack_actions(FakeRequest(), _verified=True)
        assert _body(response)["text"] == "handled"
    assert [call["action_id"] for call in captured] == [BADGE_PROPOSAL_APPROVE, BADGE_PROPOSAL_SKIP]
    assert all(call["verified_user_id"] == "UAPPROVER" for call in captured)
    assert all(call["action_value"] == "signed" for call in captured)


def test_settings_default_off_and_validate_when_enabled():
    base = dict(_env_file=None, SLACK_BOT_TOKEN="x", SLACK_SIGNING_SECRET="x", OPENAI_API_KEY="x")
    configured = Settings(**base)
    assert configured.BADGE_SLACK_ACTIONS_ENABLED is False
    assert configured.BADGE_NOMINATIONS_ENABLED is False
    assert configured.BADGE_ACTION_SIGNING_SECRET == ""
    with pytest.raises(ValueError):
        Settings(**base, BADGE_SLACK_ACTIONS_ENABLED=True, BADGE_ACTION_SIGNING_SECRET="short",
                 MLAI_BACKEND_URL="https://b.test", ROO_API_KEY="k")
    with pytest.raises(ValueError):
        Settings(**base, BADGE_SLACK_ACTIONS_ENABLED=True, BADGE_ACTION_SIGNING_SECRET=SECRET)
    enabled = Settings(**base, BADGE_SLACK_ACTIONS_ENABLED=True, BADGE_ACTION_SIGNING_SECRET=SECRET,
                       MLAI_BACKEND_URL="https://b.test", ROO_API_KEY="k")
    assert enabled.BADGE_SLACK_ACTIONS_ENABLED is True
