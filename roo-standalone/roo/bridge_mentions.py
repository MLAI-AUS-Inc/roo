"""Authenticate a Chat bridge mention and its explicitly selected recipients."""

import asyncio
import hashlib
import logging
import re
from typing import Any
from dataclasses import dataclass
from uuid import UUID

from .clients.mlai_backend import MLAIBackendClient, MLAIBackendUnavailableError

logger = logging.getLogger(__name__)


def attributed(event):
    """Transport hints only. A member poster may have no bot_id."""
    blocks = event.get("blocks")
    return bool(
        event.get("bot_id") or event.get("app_id") or event.get("bot_profile")
        or event.get("subtype") == "bot_message"
        or isinstance(blocks, list) and any(
            isinstance(block, dict) and block.get("type") == "image"
            and "/integrations/bridge/slack-image/" in str(block.get("image_url") or "")
            for block in blocks
        )
    )


def is_chat_dm_candidate(event: dict[str, Any]) -> bool:
    """Select bot-marked DMs for verification, never grant them authority."""
    return (
        event.get("type") == "message" and event.get("channel_type") == "im"
        and bool(re.fullmatch(r"D[A-Z0-9]+", str(event.get("channel") or "")))
        and bool(event.get("bot_id") or event.get("app_id") or event.get("subtype") == "bot_message")
        and event.get("subtype") in (None, "", "bot_message", "file_share")
    )

_TERMINAL_ERRORS = {
    "invalid_bridge_context", "unknown_bridge_sender", "bridge_context_revoked",
    "bridge_actor_unverified", "bridge_actor_consent_required", "roo_not_explicitly_mentioned",
    "invalid_native_mentions", "bridge_actor_slack_unlinked",
}

# The backend issues these only for a genuine, verified Chat delivery whose
# author can fix the gap themselves, so Roo may tell them how. Every other
# refusal stays silent: it may come from a forged or unrelated bot message.
EXPLAINABLE_REFUSALS = {"bridge_actor_slack_unlinked", "bridge_actor_consent_required"}


class BridgeMentionRefused(Exception):
    """A verified Chat sender Roo cannot act for, with a member-fixable reason."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class BridgeRecipient:
    """A canonical recipient supplied only by the verified backend resolver."""

    profile_id: str
    display_name: str
    source_labels: tuple[str, ...] = ()
    slack_user_id: str | None = None


@dataclass(frozen=True)
class VerifiedBridgeContext:
    """Immutable authority kept outside model-extracted skill parameters."""

    source_event_id: str
    actor_profile_id: str
    posting_mode: str
    recipient_targets: tuple[BridgeRecipient, ...]
    source_labels: tuple[str, ...] | None = None


def _profile_id(value: Any) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("Invalid canonical profile ID")
    return value


def _source_labels(value: Any) -> tuple[str, ...]:
    if (not isinstance(value, list) or len(value) > 20
            or any(not isinstance(label, str) or not label or len(label) > 80
                   or re.search(r"[\x00-\x1f\x7f-\x9f`<>@]", label) for label in value)):
        raise ValueError("Invalid bridge source labels")
    return tuple(dict.fromkeys(value))


def _verified_context(actor: dict[str, Any]) -> VerifiedBridgeContext | None:
    if "version" not in actor:
        return None  # Rolling deployment: legacy bot actor responses still work.
    if actor.get("version") != 2 or actor.get("posting_mode") not in {"member", "bot"}:
        raise ValueError("Unsupported bridge context")
    targets = actor.get("recipient_targets")
    if not isinstance(targets, list) or len(targets) > 20:
        raise ValueError("Invalid bridge recipients")
    recipients = {}
    for target in targets:
        if (not isinstance(target, dict) or target.get("kind") != "mlai_profile"
                or not isinstance(target.get("display_name"), str)
                or len(target["display_name"]) > 200):
            raise ValueError("Invalid bridge recipient")
        profile_id = _profile_id(target.get("profile_id"))
        labels = _source_labels(target.get("source_labels", []))
        slack_user_id = target.get("slack_user_id")
        if slack_user_id is not None and (not isinstance(slack_user_id, str)
                or not re.fullmatch(r"[UW][A-Z0-9]{1,63}", slack_user_id)):
            raise ValueError("Invalid canonical Slack alias")
        previous = recipients.get(profile_id)
        if previous and previous.slack_user_id != slack_user_id:
            raise ValueError("Conflicting canonical Slack aliases")
        combined_labels = tuple(dict.fromkeys((previous.source_labels if previous else ()) + tuple(labels)))
        if len(combined_labels) > 20:
            raise ValueError("Too many bridge source labels")
        recipients[profile_id] = BridgeRecipient(profile_id, target["display_name"], combined_labels, slack_user_id)
    return VerifiedBridgeContext(
        source_event_id=actor["source_event_id"],
        actor_profile_id=_profile_id(actor.get("actor_profile_id")),
        posting_mode=actor["posting_mode"],
        recipient_targets=tuple(recipients.values()),
        source_labels=_source_labels(actor["source_labels"]) if "source_labels" in actor else None,
    )


async def resolve_bridge_mention(
    event: dict[str, Any], *, slack_team_id: str, surface: str,
    backend: MLAIBackendClient,
) -> dict[str, Any] | None:
    """Replace bot identity only with a scope-matched backend message record.

    Resolution happens before agent execution. Transient failures propagate to
    the Slack delivery wrapper, which releases its receipt for a safe retry.
    """
    if not attributed(event):
        return event
    if surface != "public":
        return None
    context = {
        "workspace_id": slack_team_id,
        "channel_id": str(event.get("channel") or ""),
        "message_id": str(event.get("ts") or ""),
        "thread_ts": str(event.get("thread_ts") or event.get("ts") or ""),
        "bridge_user_id": str(event.get("user") or ""),
    }
    # A Slack callback can beat the posting worker's link commit by milliseconds.
    # Bound local retries, then leave the durable Slack receipt retryable.
    for attempt in range(4):
        response = await backend.resolve_chat_bridge_actor(context)
        if response.status_code == 409 and attempt < 3:
            await asyncio.sleep(0.2 * (2 ** attempt))
            continue
        break
    try:
        actor = response.json()
    except ValueError as exc:
        raise MLAIBackendUnavailableError("Invalid bridge actor response") from exc
    if response.status_code != 200:
        if isinstance(actor, dict) and response.status_code in {400, 403, 404} and actor.get("error") in _TERMINAL_ERRORS:
            # Fixed token, no personal data, so refusals can be counted.
            logger.warning("BRIDGE_MENTION_REFUSED code=%s channel=%s",
                           actor["error"], context["channel_id"])
            if response.status_code == 403 and actor["error"] in EXPLAINABLE_REFUSALS:
                raise BridgeMentionRefused(actor["error"])
            return None
        raise MLAIBackendUnavailableError("Bridge actor lookup is not ready")
    if (not isinstance(actor, dict)
            or any(actor.get(key) != value for key, value in context.items())
            or not isinstance(actor.get("user_id"), str)
            or not re.fullmatch(r"[UW][A-Z0-9]+", actor["user_id"])
            or (actor["user_id"] == context["bridge_user_id"]
                and not (actor.get("version") == 2 and actor.get("posting_mode") == "member"))
            or not isinstance(actor.get("source_event_id"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", actor["source_event_id"])
            or not isinstance(actor.get("text"), str) or not actor["text"].strip()):
        raise MLAIBackendUnavailableError("Bridge actor response has mismatched scope")
    try:
        verified_context = _verified_context(actor)
    except (TypeError, ValueError, AttributeError) as exc:
        raise MLAIBackendUnavailableError("Invalid bridge recipient context") from exc
    return {
        **event,
        "user": actor["user_id"],
        "text": actor["text"],
        # Keep mutations stable if Slack redelivers the same bridged source.
        "_slack_event_id": f"mlai-chat:{actor['source_event_id']}",
        "_verified_bridge_context": verified_context,
    }


async def resolve_chat_dm(
    event: dict[str, Any], *, slack_team_id: str, surface: str, backend: MLAIBackendClient,
) -> dict[str, Any] | None:
    """Bind a signed Slack DM to its exact acknowledged private Chat delivery."""
    if surface != "public" or not is_chat_dm_candidate(event):
        return None
    context = {
        "workspace_id": slack_team_id, "channel_id": str(event.get("channel") or ""),
        "message_id": str(event.get("ts") or ""),
        "thread_ts": str(event.get("thread_ts") or event.get("ts") or ""),
        "bridge_user_id": str(event.get("user") or ""),
    }
    for attempt in range(4):
        response = await backend.resolve_chat_dm_actor(context)
        if response.status_code == 409 and attempt < 3:
            await asyncio.sleep(0.2 * (2 ** attempt))
            continue
        break
    try:
        actor = response.json()
    except ValueError as exc:
        raise MLAIBackendUnavailableError("Invalid private bridge actor response") from exc
    if response.status_code != 200:
        if isinstance(actor, dict) and response.status_code in {400, 403, 404} and actor.get("error") in _TERMINAL_ERRORS:
            logger.info("Ignoring unauthorized Chat DM: %s", actor["error"])
            return None
        raise MLAIBackendUnavailableError("Private bridge actor lookup is not ready")
    text = event.get("text")
    if (not isinstance(actor, dict) or any(actor.get(key) != value for key, value in context.items())
            or actor.get("version") != 2 or actor.get("posting_mode") != "member"
            or actor.get("user_id") != context["bridge_user_id"]
            or not re.fullmatch(r"[UW][A-Z0-9]+", context["bridge_user_id"])
            or not isinstance(actor.get("source_event_id"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", actor["source_event_id"])
            or not isinstance(text, str) or not text.strip()
            or actor.get("message_text_sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest()
            or actor.get("recipient_targets") != [] or actor.get("source_labels") != []):
        raise MLAIBackendUnavailableError("Private bridge actor response has mismatched scope")
    try:
        verified_context = _verified_context(actor)
    except (TypeError, ValueError, AttributeError) as exc:
        raise MLAIBackendUnavailableError("Invalid private bridge actor context") from exc
    return {**event, "_slack_event_id": f"mlai-chat:{actor['source_event_id']}",
            "_verified_bridge_context": verified_context}


async def resolve_link_love_reply(event, *, slack_team_id, backend):
    """Verify a reward reply without granting general mention authority."""
    context = {
        "workspace_id": slack_team_id, "channel_id": str(event.get("channel") or ""),
        "message_id": str(event.get("ts") or ""), "thread_ts": str(event.get("thread_ts") or ""),
        "bridge_user_id": str(event.get("user") or ""), "purpose": "link_love",
    }
    for attempt in range(4):
        response = await backend.resolve_chat_bridge_actor(context)
        if response.status_code == 409 and attempt < 3:
            await asyncio.sleep(0.2 * (2 ** attempt))
            continue
        break
    try:
        actor = response.json()
    except ValueError as exc:
        raise MLAIBackendUnavailableError("Invalid reward actor response") from exc
    if response.status_code != 200:
        if isinstance(actor, dict) and response.status_code in {400, 403, 404} and actor.get("error") in _TERMINAL_ERRORS:
            return None
        raise MLAIBackendUnavailableError("Reward actor lookup is not ready")
    try:
        if not isinstance(actor, dict) or any(actor.get(k) != v for k, v in context.items()):
            raise ValueError("Mismatched reward scope")
        profile = _profile_id(actor.get("actor_profile_id"))
        slack_id = actor.get("actor_slack_user_id")
        if (not isinstance(actor.get("text"), str) or not actor["text"].strip()
                or not isinstance(actor.get("source_event_id"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", actor["source_event_id"])
                or type(actor.get("is_root_author")) is not bool
                or not isinstance(slack_id, str)
                or slack_id and not re.fullmatch(r"[UW][A-Z0-9]+", slack_id)):
            raise ValueError("Invalid reward authority")
    except (TypeError, ValueError, AttributeError) as exc:
        raise MLAIBackendUnavailableError("Invalid reward actor context") from exc
    return {**event, "user": f"profile:{profile}", "text": actor["text"],
            "_link_love_actor_slack_id": slack_id, "_link_love_root_author": actor["is_root_author"]}


async def resolve_thread_award_recipient(backend, *, workspace, channel, thread_ts, message_ts, sender):
    """Resolve an app-attributed reply to its author, without granting command authority."""
    context = {
        "purpose": "thread_award_recipient", "workspace_id": workspace,
        "channel_id": channel, "thread_ts": thread_ts, "message_id": message_ts,
        "bridge_user_id": sender,
    }
    response = await backend.resolve_chat_bridge_actor(context)
    body = response.json()
    if response.status_code == 404 and isinstance(body, dict) and body.get("error") == "unknown_bridge_sender":
        return None  # An unrelated Slack app posted the reply.
    if (response.status_code != 200 or not isinstance(body, dict)
            or any(body.get(k) != v for k, v in context.items())):
        raise ValueError("Could not verify the bridged thread reply")
    profile_id = _profile_id(body.get("actor_profile_id"))
    alias, name = body.get("actor_slack_user_id"), body.get("display_name")
    if (not isinstance(alias, str) or (alias and not re.fullmatch(r"[UW][A-Z0-9]+", alias))
            or not isinstance(name, str) or not name.strip() or len(name) > 200):
        raise ValueError("Invalid bridged commenter")
    return BridgeRecipient(profile_id, name, slack_user_id=alias or None)
