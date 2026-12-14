"""Admit a single explicit background request after signed Slack and bridge checks.

Nothing here can run Hermes, use the worker key, inspect another member's
results, read history, or send a message. Public Roo has admission scope only.
"""

import asyncio
from dataclasses import dataclass, field, replace
import json
import re
from uuid import UUID

import httpx

from ..proactive.config import root_url
from . import intake


_PATH = "/api/v1/agent-runtime/internal/tasks/admit-slack/"
# Admission runs in the background while the backend checks live Slack membership.
_TIMEOUT = 12.0
_LIMIT = 16_384
_DIRECT = re.compile(r"^<@([UW][A-Z0-9]{1,29})(?:\|[^<>\r\n|]+)?>[ ,:]+(.+)$", re.S)
_POLITE = r"(?:(?:can|could|would) you )?(?:please )?"
_RUN = re.compile(
    r"^" + _POLITE + r"(?:run\s*:|(?:run|start) a background task(?: to\b| for\b|:))\s*(.*)$", re.I | re.S
)
_ASYNC = re.compile(
    r"^" + _POLITE + r"((?:summari[sz]e|review|analy[sz]e|compare|investigate|prepare|draft|find|recap|"
    r"look into|go through|pull together|research|do a deep dive)\b.+?)"
    r"\s+(?:in the background|as a background task)(?:,? please)?[?.!]*$",
    re.S | re.I,
)
_CONTROLS = re.compile(
    r"^" + _POLITE + r"(?:show|check|cancel|stop|revoke|pause|list)\b.*\b(?:background tasks?|hermes)\b",
    re.I,
)
_UNSUPPORTED = re.compile(
    r"\b(?:send|post|publish|email|notify|dm|message me|book|pay|delete|execute|"
    r"schedule|watch|monitor|remind|every (?:day|week|month|hour|monday|tuesday|wednesday|"
    r"thursday|friday|saturday|sunday)|daily|weekly|monthly|recurring|"
    r"other channels?|private channels?|direct messages?|browse|internet)\b|<#",
    re.I,
)
_STATES = {"queued", "running", "retry", "waiting_approval", "completed", "failed", "cancelled"}
_GUIDE = "Open Connected agents in your MLAI account to see results, cancel a task or revoke access."
_LIMITATION = (
    "I can run a one-off review of this public channel or thread and save a private result. "
    "I haven’t queued anything. Try asking me to summarise this thread in the background."
)
_UNKNOWN = (
    "I couldn’t confirm whether the task was queued. Check Connected agents in your MLAI "
    "account before trying again."
)


@dataclass(frozen=True)
class Admission:
    """A handled request. Only nonempty text is intended for acknowledgement."""

    status: str
    text: str = ""
    task_id: str | None = field(default=None, repr=False)
    new: bool = False


def _owner_link(result, origin):
    # Only the published MLAI account endpoint is suitable for a public acknowledgement.
    # Never copy a private controller origin or an admission response URL into Slack.
    if origin in ("https://api.mlai.au", "https://api.mlai.au/") and "Connected agents" in result.text:
        link = "<https://api.mlai.au/api/v1/agent-runtime/connected/|Connected agents>"
        return replace(result, text=result.text.replace("Connected agents", link))
    return result


def _request(text):
    if not isinstance(text, str) or not (match := _DIRECT.fullmatch(text.strip())):
        return None
    bot, body = match.groups()
    body = body.strip()
    if len(body) > 16_000:
        return (bot, "") if _RUN.match(body) or "background" in body.casefold() else None
    if _CONTROLS.match(body):
        return bot, None
    if request := _RUN.fullmatch(body) or _ASYNC.fullmatch(body):
        return bot, request[1].strip()
    # An incomplete explicit task request must not fall through to an action router.
    if re.match(r"^(?:run\s*:|(?:please )?(?:start|run) a background task\b)", body, re.I):
        return bot, ""
    if not re.match(r"^(?:who|what|when|where|why|how|is|are|was|were)\b", body, re.I) and re.search(
        r"\b(?:in the background|as a background task)\b", body, re.I
    ):
        return bot, ""
    return None


def _source(event):
    source = event.get("_slack_event_id")
    if not isinstance(source, str):
        return None
    if event.get("subtype") not in (None, "", "bot_message"):
        return None
    if event.get("bot_id") or event.get("app_id") or event.get("subtype") == "bot_message":
        from ..bridge_mentions import VerifiedBridgeContext

        actor = event.get("_verified_bridge_context")
        if (
            isinstance(actor, VerifiedBridgeContext)
            and actor.posting_mode in {"member", "bot"}
            and re.fullmatch(r"mlai-chat:[0-9a-f]{64}", source)
            and actor.source_event_id == source.removeprefix("mlai-chat:")
        ):
            return source
        return None
    if (
        event.get("_verified_bridge_context") is None
        and not event.get("subtype")
        and re.fullmatch(r"Ev[A-Za-z0-9]{1,98}", source)
    ):
        return source
    return None


def _receipt(data):
    # Never reflect server-provided text or URLs into a Slack acknowledgement.
    if (
        not isinstance(data, dict)
        or type(data.get("new")) is not bool
        or data.get("status") not in _STATES
    ):
        raise ValueError("invalid task receipt")
    task_id = str(UUID(data["task_id"]))
    if task_id != data["task_id"]:
        raise ValueError("invalid task identity")
    if not data["new"]:
        return Admission(data["status"], task_id=task_id)
    if data["status"] != "queued":
        raise ValueError("unexpected task status")
    return Admission("queued", "I’ve queued a private background task. " + _GUIDE, task_id, True)


async def _submit(origin, key, payload, transport):
    async with asyncio.timeout(_TIMEOUT):
        async with httpx.AsyncClient(
            transport=transport, trust_env=False, follow_redirects=False, timeout=_TIMEOUT
        ) as client:
            async with client.stream(
                "POST",
                origin + _PATH,
                json=payload,
                headers={"Authorization": "Bearer " + key, "Accept-Encoding": "identity"},
            ) as response:
                if response.status_code in {400, 401, 403, 404, 409, 429}:
                    return Admission(
                        "declined",
                        "I couldn’t queue this task. Check your channel access "
                        "and task limits in Connected agents.",
                    )
                if (
                    response.status_code != 202
                    or response.headers.get("content-encoding", "identity") != "identity"
                ):
                    return Admission("unknown", _UNKNOWN)
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > _LIMIT:
                        return Admission("unknown", _UNKNOWN)
                    body.extend(chunk)
                return _receipt(json.loads(body))


async def review_room_available(settings, team: str, channel: str) -> bool:
    """Verify the installed bot still belongs to this public room without using cached membership."""
    try:
        async with asyncio.timeout(5):
            room = await asyncio.to_thread(intake.verify, settings, team, channel, fresh=True)
    except Exception as exc:
        print(f"ROOM_ADMISSION_UNAVAILABLE error_type={type(exc).__name__}")
        return False
    return bool(
        room and room.workspace == team and room.channel == channel
        and room.bot == settings.PROACTIVE_TASK_BOT_USER_ID
    )


async def admit_hermes(
    settings, event, *, slack_team_id: str, bot_user_id: str | None = None, transport=None
) -> Admission | None:
    """Only call on authenticated, allowed Slack events after any bridge actor resolution.

    The caller owns the Slack receipt. A message copy must never claim a job,
    even when it races app_mention. The backend owns durable task idempotency.
    """
    if (
        getattr(settings, "ROO_SURFACE", "") != "public"
        or not isinstance(event, dict)
        or event.get("type") not in ("app_mention", "message")
    ):
        return None
    choice = _request(event.get("text"))
    if choice is None:
        return None
    bot, instruction = choice
    configured = getattr(settings, "PROACTIVE_TASK_BOT_USER_ID", "")
    if (bot_user_id or configured) and bot != (bot_user_id or configured):
        return None
    if event["type"] == "message":
        return Admission("copy") if (bot_user_id or configured) == bot else None
    if bot != configured or getattr(settings, "PROACTIVE_TASKS_ENABLED", False) is not True:
        return Admission("disabled", "Background tasks aren’t enabled here. I haven’t queued anything.")
    channel = event.get("channel")
    user = event.get("user")
    allowed = {s.strip() for s in (getattr(settings, "PROACTIVE_EVENT_CHANNEL_IDS", "") or "").split(",")}
    if (
        not isinstance(slack_team_id, str)
        or not re.fullmatch(r"T[A-Z0-9]{1,29}", slack_team_id)
        or slack_team_id != getattr(settings, "PROACTIVE_EVENT_TEAM_ID", "")
        or event.get("_slack_team_id") != slack_team_id
        or event.get("team", slack_team_id) != slack_team_id
        or not isinstance(channel, str)
        or not re.fullmatch(r"C[A-Z0-9]{1,29}", channel)
        or channel not in allowed
        or event.get("channel_type") not in (None, "channel")
        or event.get("is_ext_shared_channel")
        or event.get("edited")
        or not isinstance(user, str)
        or not re.fullmatch(r"[UW][A-Z0-9]{1,29}", user)
        or user == bot
    ):
        return Admission("unavailable", "I can only queue tasks from an approved public channel.")
    source = _source(event)
    if (
        source is None
        or not isinstance(event.get("ts"), str)
        or not re.fullmatch(r"[0-9]{1,20}\.[0-9]{1,9}", event["ts"])
    ):
        return Admission("unverified", "I couldn’t verify this request. I haven’t queued anything.")
    if instruction is None:
        return _owner_link(
            Admission("controls", _GUIDE), getattr(settings, "PROACTIVE_EVENT_BACKEND_ORIGIN", "")
        )
    thread = event.get("thread_ts") or event.get("ts")
    if (
        not isinstance(thread, str)
        or not re.fullmatch(r"[0-9]{1,20}\.[0-9]{1,9}", thread)
        or not instruction
        or "\x00" in instruction
        or _UNSUPPORTED.search(instruction)
        or instruction.startswith((">", "/", "<@", "\x60"))
        or event.get("files")
    ):
        return Admission("unsupported", _LIMITATION)
    # The broker accepts no thread field. Preserve the exact trusted anchor in
    # the instruction instead of asking the model to guess it from channel text.
    instruction += f"\n\nCurrent Slack resource slack:{slack_team_id}:{channel}. Thread root {thread}."
    try:
        if len(instruction.encode()) > 16_000:
            return Admission("unsupported", _LIMITATION)
    except UnicodeError:
        return Admission("unsupported", _LIMITATION)
    key = getattr(settings, "PROACTIVE_TASK_API_KEY", None)
    try:
        origin = root_url(getattr(settings, "PROACTIVE_EVENT_BACKEND_ORIGIN", ""))
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]{32,512}", key):
            raise ValueError("missing admission credential")
    except (ValueError, TypeError, AttributeError):
        return Admission(
            "unconfigured", "Background tasks aren’t available here. I haven’t queued anything."
        )
    if not await review_room_available(settings, slack_team_id, channel):
        return Admission("unavailable")
    payload = {
        "team_id": slack_team_id,
        "user_id": user,
        "channel_id": channel,
        "source_event_id": f"slack:{slack_team_id}:{source}",
        "instruction": instruction,
    }
    try:
        result = await _submit(origin, key, payload, transport)
    except (
        httpx.HTTPError,
        TimeoutError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ):
        result = Admission("unknown", _UNKNOWN)
    return _owner_link(result, origin)
