"""`@Roo badge @person <badge id> for <reason>`: committee nominations for Confirm badges.

The command is matched exactly, before Roo's conversational routing, and every
reply is ephemeral to the nominator. Nominations are accepted only in a DM to
Roo: a channel message would show the nomination and its reason to the whole
channel and notify the member before anyone approved it, so in a channel Roo
only asks for a DM and sends nothing to the backend. The reason goes only to
the backend, which stores it on the proposal; Roo never posts it anywhere. The backend decides who
may nominate (committee, admin or superuser) and which badges accept
nominations, so Roo only checks the shape of the command.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any, Optional
from uuid import NAMESPACE_URL, uuid5

import httpx

from .config import Settings
from .slack_client import get_bot_user_id, post_ephemeral

MIN_REASON_LENGTH = 3
MAX_REASON_LENGTH = 500

# Leading Slack mention, then the exact word "badge". Anything after it is
# parsed strictly below, so "@Roo badges" or "@Roo badge-ish" never match.
_PREFIX = re.compile(r"\A\s*<@([UW][A-Z0-9]+)(?:\|[^>]*)?>\s+badge(?=\s|\Z)(.*)\Z", re.DOTALL)
_ARGUMENTS = re.compile(
    r"\A\s+<@([UW][A-Z0-9]+)(?:\|[^>]*)?>\s+([a-z][a-z0-9_]*\.[a-z0-9_]+)\s+for\s+(.+?)\s*\Z",
    re.DOTALL | re.IGNORECASE,
)
_SLACK_TOKENS = re.compile(r"<[!@#][^>]*>")
# A question such as "@Roo badge progress?" is not an attempt at the command and
# keeps Roo's normal routing. The usage text is only for attempts: nothing after
# "badge", "help", a leading person mention, or a badge id such as `event.lead`.
_ATTEMPT = re.compile(r"\A\s*(?:help\s*)?\Z|\A\s*<@|\b[a-z][a-z0-9_]*\.[a-z0-9_]+\b", re.IGNORECASE)

USAGE = (
    "To nominate someone for a badge, use "
    "`@Roo badge @person <badge id> for <reason>`, for example "
    "`@Roo badge @Sam community.welcome for helping new members at the meetup`, "
    "in a DM to me. Only committee members and admins can nominate."
)

CHANNEL_REFUSAL = (
    "Badge nominations are private, so please send this to me in a DM instead. "
    "Nothing was nominated. You may want to delete your message from this channel."
)

# Not every refusal may say why: the backend resolves both accounts before it
# checks the nominator's role, so a distinct "no linked account" reply would let
# anyone learn whether another member has linked MLAI Chat. Role and lookup
# refusals share one reply.
_NOT_NOMINATED = (
    "Nothing was nominated. Only committee members and admins can nominate people "
    "for badges, and the person needs an MLAI Chat account linked to Slack."
)

_REPLIES = {
    "proposed": (
        "Thanks, I've nominated {member} for `{badge}`. Another committee member will "
        "review it from the morning badge report. Your reason went only to the "
        "proposal, for committee members and admins to read."
    ),
    "exists": (
        "{member} already has `{badge}` or a nomination waiting for it, so nothing new was added."
    ),
    "not_permitted": _NOT_NOMINATED,
    "not_authorised": _NOT_NOMINATED,
    "nominator_not_found": (
        "I couldn't match your Slack account to an MLAI admin account, so nothing was nominated."
    ),
    "member_not_found": _NOT_NOMINATED,
    "unknown_badge": "I don't know a badge called `{badge}`. Check the id in the badge list.",
    "not_confirm_badge": (
        "`{badge}` isn't a badge people are nominated for. It's awarded another way."
    ),
    "ineligible": "{member} can't receive `{badge}` right now, so nothing was nominated.",
    "self_nomination_forbidden": "You can't nominate yourself for a badge.",
    "invalid_reason": (
        f"Please give a reason of {MIN_REASON_LENGTH} to {MAX_REASON_LENGTH} characters."
    ),
    "badges_disabled": "Badge nominations are switched off right now.",
}


@dataclass(frozen=True)
class BadgeNomination:
    bot_user_id: str
    member_slack_id: str
    badge_id: str
    reason: str


@dataclass(frozen=True)
class BadgeUsage:
    """The command started with `@Roo badge` but did not parse."""

    bot_user_id: str


def parse_command(text: str) -> BadgeNomination | BadgeUsage | None:
    """Return a nomination, a usage marker, or None when this is not the command."""

    prefix = _PREFIX.fullmatch(str(text or ""))
    if prefix is None:
        return None
    bot_user_id, rest = prefix.group(1), prefix.group(2)
    arguments = _ARGUMENTS.fullmatch(rest)
    if arguments is None:
        if _ATTEMPT.search(rest) is None:
            return None
        return BadgeUsage(bot_user_id=bot_user_id)
    member, badge_id, reason = arguments.groups()
    reason = " ".join(reason.split())
    return BadgeNomination(
        bot_user_id=bot_user_id,
        member_slack_id=member,
        badge_id=badge_id.lower(),
        reason=reason,
    )


async def command_for_roo(text: str) -> BadgeNomination | BadgeUsage | None:
    """Parse the command and keep it only when its leading mention is this Roo.

    The event intercept uses this before claiming an event, so a message that
    starts by mentioning someone else keeps Roo's normal routing. If the bot
    identity lookup fails, the command is claimed and the handler, which
    checks again, stays silent; a nomination is never handed to AI routing.
    """

    parsed = parse_command(text)
    if parsed is None:
        return None
    try:
        bot_id = await asyncio.to_thread(get_bot_user_id)
    except Exception as exc:
        print(f"BADGE_NOMINATION_BOT_ID_FAILED exc_type={exc.__class__.__name__}")
        return parsed
    return parsed if bot_id and parsed.bot_user_id == bot_id else None


def is_direct_message(event: dict) -> bool:
    return event.get("type") == "message" and event.get("channel_type") == "im"


def _plain_reason(reason: str) -> str:
    """Drop Slack mention, channel and broadcast tokens from the stored reason."""

    return " ".join(_SLACK_TOKENS.sub(" ", reason).split())


def _backend_body(response: httpx.Response) -> dict:
    try:
        body: Any = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _code(body: dict) -> str:
    for key in ("outcome", "error", "code"):
        value = body.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def nomination_idempotency_key(event: dict) -> str:
    """One key per Slack message, so a redelivered event cannot nominate twice."""

    return str(
        uuid5(
            NAMESPACE_URL,
            "roo-badge-nomination:"
            f"{event.get('team') or ''}:{event.get('channel') or ''}:{event.get('ts') or ''}",
        )
    )


async def reply_for(
    parsed: BadgeNomination | BadgeUsage,
    *,
    nominator_slack_id: str,
    idempotency_key: str,
    client: Any,
) -> str:
    """Build the private reply text, calling the backend at most once."""

    if isinstance(parsed, BadgeUsage):
        return USAGE
    member = f"<@{parsed.member_slack_id}>"
    values = {"member": member, "badge": parsed.badge_id}
    if parsed.member_slack_id == nominator_slack_id:
        return _REPLIES["self_nomination_forbidden"]
    if parsed.member_slack_id == parsed.bot_user_id:
        return USAGE
    reason = _plain_reason(parsed.reason)
    if not MIN_REASON_LENGTH <= len(reason) <= MAX_REASON_LENGTH:
        return _REPLIES["invalid_reason"]
    try:
        response = await client.nominate_badge(
            nominator_slack_user_id=nominator_slack_id,
            member_slack_user_id=parsed.member_slack_id,
            badge_id=parsed.badge_id,
            reason=reason,
            idempotency_key=idempotency_key,
        )
    except Exception as exc:
        print(f"BADGE_NOMINATION_FAILED exc_type={exc.__class__.__name__}")
        return "I couldn't reach the MLAI backend, so nothing was nominated. Try again in a moment."
    body = _backend_body(response)
    code = _code(body)
    if 200 <= response.status_code < 300:
        template = _REPLIES["exists"] if code == "exists" else _REPLIES["proposed"]
        return template.format(**values)
    print(
        "BADGE_NOMINATION_REFUSED "
        f"status={response.status_code} code={code[:40] or 'none'}"
    )
    template = _REPLIES.get(code)
    if template is None:
        return "The backend couldn't record that nomination, so nothing was nominated."
    return template.format(**values)


async def handle_mention(event: dict, settings: Settings, *, client: Optional[Any] = None) -> None:
    """Handle one exact `@Roo badge` command and answer only the nominator."""

    parsed = parse_command(str(event.get("text") or ""))
    if parsed is None:
        return
    # The bot ID comes from this deployment's own token, never from message text.
    bot_id = await asyncio.to_thread(get_bot_user_id)
    if not bot_id or parsed.bot_user_id != bot_id:
        return
    nominator = str(event.get("user") or "")
    if not settings.BADGE_NOMINATIONS_ENABLED or settings.ROO_SURFACE != "public":
        text = _REPLIES["badges_disabled"]
    elif not is_direct_message(event):
        text = CHANNEL_REFUSAL
    elif not settings.ROO_API_KEY or not settings.MLAI_BACKEND_URL:
        text = "Badge nominations aren't set up on this Roo yet."
    else:
        if client is None:
            from .clients.mlai_backend import MLAIBackendClient

            client = MLAIBackendClient(
                base_url=settings.MLAI_BACKEND_URL,
                api_key=settings.ROO_API_KEY,
                surface=settings.ROO_SURFACE,
            )
        text = await reply_for(
            parsed,
            nominator_slack_id=nominator,
            idempotency_key=nomination_idempotency_key(event),
            client=client,
        )
    response = await asyncio.to_thread(
        post_ephemeral,
        channel=event["channel"],
        user=nominator,
        text=text,
        thread_ts=event.get("thread_ts"),
        redact_logs=True,
    )
    if not response.get("ok"):
        # Release the event lease so Slack retries; the idempotency key keeps
        # the backend from creating a second proposal.
        raise RuntimeError("Badge nomination reply failed")
