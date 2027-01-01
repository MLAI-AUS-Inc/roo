"""Private Luma setup. The model can prepare a preview, never authorise a write."""
from __future__ import annotations

import asyncio
import re

import httpx

from .backend_identity import get_backend_actor_context
from .bridge_mentions import VerifiedBridgeContext
from .clients.mlai_backend import MLAIBackendClient, MLAIBackendUnavailableError
from .config import get_settings

# Only match the original signed DM. Slack link labels, quotes, router arguments
# and historical messages must never become commands through normalisation.
CONFIRMATION = re.compile(r"(?:<@([UW][A-Z0-9]+)> )?(create|publish) event ([0-9a-f]{16})")
# Keep quotes and pasted Slack links containing a command away from the model.
EMBEDDED_CONFIRMATION = re.compile(r"\b(?:create|publish)\s+event\s+[0-9a-f]{16}\b", re.I)
PRIVATE_ONLY = "Please DM me directly in Slack or MLAI Chat to set up an event on Luma."
_FIELDS = {
    **dict.fromkeys((
        "name", "start_at", "end_at", "timezone", "venue", "meeting_url",
        "summary", "speaker", "agenda", "cover_url", "banner_url", "cutoff",
    ), str),
    **dict.fromkeys((
        "capacity", "standard_cents", "early_cents", "late_cents",
        "early_count", "standard_count", "late_count",
    ), int),
    "free": bool,
    "continue_draft": bool,
}


def _private_actor(user_id, channel_id, thread_ts, metadata):
    actor = get_backend_actor_context()
    if (actor is None or metadata.get("implicit_addressing")
            or actor.acting_slack_user_id != user_id
            or actor.slack_channel_id != (channel_id or "")
            or actor.slack_thread_ts != (thread_ts or "")
            or actor.slack_team_id != metadata.get("slack_team_id")
            or actor.event_id != metadata.get("event_id")
            or not re.fullmatch(r"T[A-Z0-9]+", actor.slack_team_id)
            or not re.fullmatch(r"[UW][A-Z0-9]+", user_id)):
        return None
    bridge = metadata.get("verified_bridge_context")
    if actor.event_id.startswith("mlai-chat:") or bridge is not None:
        if (not isinstance(bridge, VerifiedBridgeContext)
                or bridge.posting_mode != "member"
                or not re.fullmatch(r"[0-9a-f]{64}", bridge.source_event_id)
                or actor.event_id != f"mlai-chat:{bridge.source_event_id}"):
            return None
        # handle_private_command has already verified the private source and
        # does not expose a Slack channel or thread. Never infer this from text.
        if not channel_id and not thread_ts:
            return actor
    elif not re.fullmatch(r"Ev[A-Za-z0-9]+", actor.event_id):
        return None
    if re.fullmatch(r"D[A-Z0-9]+", channel_id or "") and thread_ts:
        return actor
    return None


async def handle_luma_setup(*, user_id, channel_id, thread_ts, metadata,
                            params: dict | None = None,
                            confirmation: re.Match[str] | None = None) -> dict:
    """Accept either a preview from the skill or an exact command from ingress."""
    def reply(message):
        return {"message": message, "data": {"action": "setup_event"}}

    actor = _private_actor(user_id, channel_id, thread_ts, metadata)
    if actor is None:
        return reply(PRIVATE_ONLY)
    settings = get_settings()
    if (settings.ROO_SURFACE != "public" or not settings.MLAI_BACKEND_URL
            or not (settings.ROO_API_KEY or "").strip()):
        return reply("Event setup is unavailable. Ask an MLAI admin to check Roo’s backend connection.")

    if confirmation is not None:
        if params is not None or metadata.get("event_files"):
            return reply("Send the exact confirmation command on its own, without attachments.")
        addressed_to, action, token = confirmation.groups()
        # The authenticated Chat composer requires Roo to be picked. Its
        # backend emits this one extra prefix even in a private conversation.
        if addressed_to:
            from .slack_client import get_bot_user_id

            if not actor.event_id.startswith("mlai-chat:"):
                return reply("Send just the exact confirmation command in our DM.")
            try:
                bot = await asyncio.to_thread(get_bot_user_id)
            except Exception:
                bot = None
            if addressed_to != bot:
                return reply("I couldn’t verify the Roo mention. Choose Roo in the mention picker.")
        args = {"action": action, "token": token}
    else:
        details = {key: value for key, value in (params or {}).items() if key in _FIELDS}
        # Strict checks keep a malformed price or free flag from changing the
        # intended ticket plan through coercion. The backend validates ranges.
        if any(type(value) is not _FIELDS[key] for key, value in details.items()):
            return reply("I couldn’t read all the event details. Please resend them with prices and headcounts.")
        args = {"action": "preview", "details": details}

    client = MLAIBackendClient(
        base_url=settings.MLAI_BACKEND_URL, api_key=settings.ROO_API_KEY,
        surface=settings.ROO_SURFACE, actor_context=actor,
    )
    try:
        message = await client.setup_luma_event(**args)
    except (MLAIBackendUnavailableError, httpx.HTTPError, ValueError):
        if confirmation is not None:
            return reply("I couldn’t verify the result. Check the Australian AI Events calendar before trying again.")
        return reply("I couldn’t prepare the event preview. No Luma changes were requested.")
    return reply(message)
