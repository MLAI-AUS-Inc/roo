"""Signed Approve and Skip buttons for badge proposals in the daily badge report.

The backend issues each button value when it builds the report. Roo checks the
signature, the expiry and that the person clicking is the person the report was
sent to, then asks the backend to decide. The backend checks the token again,
resolves the clicker to an account and re-checks their admin role, so a valid
token on its own never grants anything.

Token format (shared with the backend, keep the two in step):

    <base64url(payload JSON)>.<base64url(HMAC-SHA256(key, encoded payload))>

    key     = HMAC-SHA256(BADGE_ACTION_SIGNING_SECRET, b"mlai-badge-proposal-action-v1")
    payload = {"d": "approve"|"skip", "exp": int, "iat": int,
               "pid": "<proposal uuid>", "u": "<recipient Slack user id>", "v": 1}

JSON is serialised with sorted keys and no spaces. Tokens live at most 72 hours.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Optional
from uuid import UUID

import httpx
from fastapi.responses import JSONResponse

BADGE_PROPOSAL_APPROVE = "badge_proposal_approve"
BADGE_PROPOSAL_SKIP = "badge_proposal_skip"
BADGE_PROPOSAL_ACTION_IDS = frozenset({BADGE_PROPOSAL_APPROVE, BADGE_PROPOSAL_SKIP})
BADGE_ACTION_TOKEN_MAX_TTL_SECONDS = 72 * 60 * 60

_ACTION_DECISIONS = {BADGE_PROPOSAL_APPROVE: "approve", BADGE_PROPOSAL_SKIP: "skip"}
_SIGNING_CONTEXT = b"mlai-badge-proposal-action-v1"
_SLACK_USER_ID = re.compile(r"^[UW][A-Z0-9]+$")
_MAX_TOKEN_LENGTH = 2000

_OPEN_PROPOSALS = "Open Badge proposals in the admin app to decide it there."

_BACKEND_REPLIES = {
    "awarded": "Approved. The badge is now on their profile.",
    "approved": "Approved. The badge is now on their profile.",
    "skipped": "Skipped. Nothing was awarded.",
    "already_decided": "Someone has already decided this proposal, so nothing changed.",
    "version_conflict": "Someone has already decided this proposal, so nothing changed.",
    "held_back": "This badge was manually revoked. The proposal stays open for review in MLAI Chat.",
    "recognition_reversed": "The original work approval was reversed. The proposal stays open for review in MLAI Chat.",
    "ineligible": "They can't receive this badge right now, so nothing was awarded.",
    "self_approval_forbidden": "You can't approve a badge for yourself.",
    "nominator_cannot_approve": (
        "You nominated this person, so someone else on the committee needs to decide it."
    ),
    "not_permitted": "Only committee members and admins can decide badge proposals.",
    "not_authorised": "Only committee members and admins can decide badge proposals.",
    "account_not_found": (
        "I couldn't match your Slack account to an MLAI admin account. " + _OPEN_PROPOSALS
    ),
    "not_found": "I couldn't find that proposal. It may have been withdrawn.",
    "proposal_not_found": "I couldn't find that proposal. It may have been withdrawn.",
    "expired_token": "That button has expired. " + _OPEN_PROPOSALS,
    "invalid_token": "I couldn't verify that button. " + _OPEN_PROPOSALS,
    "badges_disabled": "Badge approvals are switched off right now. " + _OPEN_PROPOSALS,
}


class BadgeActionTokenError(ValueError):
    """Raised when a badge proposal button value cannot be trusted."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class BadgeProposalAction:
    proposal_id: str
    decision: str
    recipient_slack_id: str
    issued_at: int
    expires_at: int


def _urlsafe_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _urlsafe_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    try:
        return base64.b64decode(value + padding, altchars=b"-_", validate=True)
    except (ValueError, TypeError) as exc:
        raise BadgeActionTokenError("invalid_token") from exc


def _signing_key(signing_secret: str) -> bytes:
    secret = str(signing_secret or "").strip().encode("utf-8")
    if not secret:
        raise BadgeActionTokenError("signing_unavailable")
    return hmac.new(secret, _SIGNING_CONTEXT, hashlib.sha256).digest()


def _signature(signing_secret: str, encoded_payload: str) -> bytes:
    return hmac.new(
        _signing_key(signing_secret), encoded_payload.encode("ascii"), hashlib.sha256
    ).digest()


def issue_badge_action_token(
    *,
    signing_secret: str,
    proposal_id: str,
    decision: str,
    recipient_slack_id: str,
    now: Optional[float] = None,
    ttl_seconds: int = BADGE_ACTION_TOKEN_MAX_TTL_SECONDS,
) -> str:
    """Sign a button value. The backend owns issuing; this mirrors it for tests."""

    if decision not in {"approve", "skip"}:
        raise BadgeActionTokenError("invalid_decision")
    if not _SLACK_USER_ID.fullmatch(str(recipient_slack_id or "")):
        raise BadgeActionTokenError("invalid_user")
    if not 1 <= int(ttl_seconds) <= BADGE_ACTION_TOKEN_MAX_TTL_SECONDS:
        raise BadgeActionTokenError("invalid_expiry")
    issued_at = int(time.time() if now is None else now)
    payload = {
        "d": decision,
        "exp": issued_at + int(ttl_seconds),
        "iat": issued_at,
        "pid": str(UUID(str(proposal_id))),
        "u": recipient_slack_id,
        "v": 1,
    }
    encoded = _urlsafe_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    return f"{encoded}.{_urlsafe_encode(_signature(signing_secret, encoded))}"


def verify_badge_action_token(
    token: str,
    *,
    signing_secret: str,
    now: Optional[float] = None,
) -> BadgeProposalAction:
    """Verify and decode a button value without trusting any of its fields."""

    raw = str(token or "")
    if len(raw) > _MAX_TOKEN_LENGTH:
        raise BadgeActionTokenError("invalid_token")
    try:
        encoded_payload, encoded_signature = raw.split(".", 1)
    except ValueError as exc:
        raise BadgeActionTokenError("invalid_token") from exc
    if not encoded_payload or not encoded_signature:
        raise BadgeActionTokenError("invalid_token")
    try:
        encoded_payload.encode("ascii")
    except UnicodeEncodeError as exc:
        raise BadgeActionTokenError("invalid_token") from exc

    expected = _signature(signing_secret, encoded_payload)
    if not hmac.compare_digest(_urlsafe_decode(encoded_signature), expected):
        raise BadgeActionTokenError("invalid_token")

    try:
        payload = json.loads(_urlsafe_decode(encoded_payload).decode("utf-8"))
        proposal_id = str(UUID(str(payload["pid"])))
        decision = str(payload["d"])
        recipient = str(payload["u"])
        issued_at = int(payload["iat"])
        expires_at = int(payload["exp"])
        version = int(payload["v"])
    except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BadgeActionTokenError("invalid_token") from exc

    if version != 1 or decision not in {"approve", "skip"}:
        raise BadgeActionTokenError("invalid_token")
    if not _SLACK_USER_ID.fullmatch(recipient):
        raise BadgeActionTokenError("invalid_token")
    if not 1 <= expires_at - issued_at <= BADGE_ACTION_TOKEN_MAX_TTL_SECONDS:
        raise BadgeActionTokenError("invalid_token")
    current = int(time.time() if now is None else now)
    if issued_at > current + 30:
        raise BadgeActionTokenError("invalid_token")
    if current >= expires_at:
        raise BadgeActionTokenError("expired_token")
    return BadgeProposalAction(
        proposal_id=proposal_id,
        decision=decision,
        recipient_slack_id=recipient,
        issued_at=issued_at,
        expires_at=expires_at,
    )


def _reply(text: str) -> JSONResponse:
    """Answer privately and leave the report message as it is."""

    return JSONResponse(
        status_code=200,
        content={"response_type": "ephemeral", "replace_original": False, "text": text},
    )


def _backend_code(response: httpx.Response) -> str:
    try:
        body: Any = response.json()
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    for key in ("error", "code", "outcome"):
        value = body.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


async def handle_badge_proposal_action(
    *,
    settings: Any,
    action_id: str,
    action_value: str,
    verified_user_id: Optional[str],
    client_factory=None,
) -> JSONResponse:
    """Check a signed Approve or Skip click and pass it to the backend once."""

    if not getattr(settings, "BADGE_SLACK_ACTIONS_ENABLED", False):
        return _reply("Approving from Slack isn't switched on yet. " + _OPEN_PROPOSALS)
    if getattr(settings, "ROO_SURFACE", "public") != "public":
        return _reply(_OPEN_PROPOSALS)
    expected_decision = _ACTION_DECISIONS.get(str(action_id or ""))
    if expected_decision is None:
        return _reply(_BACKEND_REPLIES["invalid_token"])

    try:
        action = verify_badge_action_token(
            action_value,
            signing_secret=str(getattr(settings, "BADGE_ACTION_SIGNING_SECRET", "") or ""),
        )
    except BadgeActionTokenError as exc:
        if exc.code == "expired_token":
            return _reply(_BACKEND_REPLIES["expired_token"])
        return _reply(_BACKEND_REPLIES["invalid_token"])

    if action.decision != expected_decision:
        return _reply(_BACKEND_REPLIES["invalid_token"])
    if str(verified_user_id or "") != action.recipient_slack_id:
        return _reply("Only the person this report was sent to can use these buttons.")

    if client_factory is None:
        from .clients.mlai_backend import MLAIBackendClient

        def client_factory():
            return MLAIBackendClient(
                base_url=settings.MLAI_BACKEND_URL,
                api_key=settings.ROO_API_KEY,
                surface="public",
            )

    try:
        client = client_factory()
        response = await client.decide_badge_proposal(
            proposal_id=action.proposal_id,
            slack_user_id=action.recipient_slack_id,
            decision=action.decision,
            token=str(action_value),
        )
    except Exception as exc:
        print(f"BADGE_PROPOSAL_DECISION_FAILED exc_type={exc.__class__.__name__}")
        return _reply(
            "I couldn't reach the MLAI backend, so nothing changed. Try again in a moment, "
            "or open Badge proposals in the admin app."
        )

    code = _backend_code(response)
    if 200 <= response.status_code < 300:
        if code in {"awarded", "approved", "skipped", "already_decided"}:
            return _reply(_BACKEND_REPLIES[code])
        return _reply("Done. The decision was recorded.")
    print(
        "BADGE_PROPOSAL_DECISION_REFUSED "
        f"status={response.status_code} code={code[:40] or 'none'}"
    )
    if code in _BACKEND_REPLIES:
        return _reply(_BACKEND_REPLIES[code])
    return _reply("The backend couldn't record that decision, so nothing changed. " + _OPEN_PROPOSALS)
