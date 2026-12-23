from __future__ import annotations

"""
Roo Standalone - FastAPI Application

Main entrypoint for the Roo AI agent service.
"""
import asyncio
import hashlib
import json
import hmac
import re
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import date
from typing import Any, Optional
from urllib.parse import urljoin, urlparse
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
import httpx

from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.responses import JSONResponse

from .config import get_settings, Settings, validate_runtime_security
from .timesheet_commands import enqueue as enqueue_timesheet, enqueue_event as enqueue_timesheet_event
from .invoice_commands import enqueue as enqueue_invoice, enqueue_event as enqueue_invoice_event
from .agent import RooAgent, get_agent
from . import committee_agenda, manual_time
from .points_confirmation_delivery import points_confirmation_retry_loop
from .addressing import (
    candidate_reason_for_message,
    contains_bot_mention,
    decide_addressing,
)
from .conversation_sessions import get_contextual_conversation_store
from .community import snapshot as conversation
from .community import bridge_posts, diagnostics, inbox, intake
from .community import delivery as room_delivery
from .community import memes
from .community.controls import Controls, command as room_command
from .community.hermes import admit_hermes, review_room_available
from .content_factory_pricing import ArticleQuoteUnavailableError
from .content_factory_progress import (
    CONTENT_FACTORY_REQUEST_SOURCE,
    build_live_status_blocks,
    normalize_content_factory_domain,
)
from .content_factory_identity import (
    CONTENT_FACTORY_STALE_ACTION_TEXT,
    ContentFactoryIdentityResolutionError,
    ResolvedContentFactoryIdentity,
    build_content_factory_identity_payload as _content_factory_identity_payload,
    clean_slack_user_id as _clean_slack_user_id,
    is_delegated_content_factory_request as _is_delegated_content_factory_request,
    resolve_content_factory_action_identity,
    resolve_content_factory_callback_location,
    verify_content_factory_publish_job,
)
from .points_request_approval import (
    APPROVAL_REACTION_NAMES,
    forget_points_request_summary,
    get_points_request_record_from_message,
    get_remembered_points_request_summary,
    remember_points_request_summary,
)
from .points_flex import (
    POINTS_FLEX_ACTION_ID,
    POINTS_FLEX_DELETE_ACTION_ID,
    PointsFlexTokenError,
    format_points_flex_public_message,
    get_points_flex_store,
    parse_lifetime_earned,
    verify_points_flex_confirmation,
    verify_points_flex_deletion,
)
from .slack_client import (
    delete_message,
    get_bot_user_id,
    get_message,
    get_recent_channel_messages,
    get_thread_messages,
    post_ephemeral,
    post_message,
    send_dm,
)
from .coworking_snapshot_mentions import (
    parse_command as parse_coworking_mention,
    handle_mention as handle_coworking_mention,
)
from .badge_actions import (
    BADGE_PROPOSAL_ACTION_IDS,
    handle_badge_proposal_action,
)
from .badge_nominations import (
    command_for_roo as badge_command_for_roo,
    handle_mention as handle_badge_nomination,
)
from .coworking_booking_intents import (
    coworking_booking_retry_loop,
    get_coworking_intent_store,
)
from .boost_moderation import (
    boost_post_retry_loop,
    handle_boost_recheck_reaction,
    handle_boost_root_edit,
    handle_boost_root_post,
    mark_boost_root_removed,
)
from . import event_photos
from .link_love import handle_link_love_reply, link_love_retry_loop
from .logging_safety import redact_log_text, slack_destination_type
from .bridge_mentions import attributed, is_chat_dm_candidate, resolve_chat_dm, resolve_link_love_reply
from .slack_moderation import validate_slack_moderator_configuration
from .start_here_introductions import (
    handle_start_here_intro,
    normalize_intro_event,
    start_here_intro_retry_loop,
)
from .slack_security import (
    SlackRequestVerificationError,
    get_slack_receipt_store,
    verify_slack_request,
)
from .slack_action_tasks import drain as drain_slack_actions
from .slack_action_tasks import start as start_slack_action
from .utils import get_current_date
from .backend_identity import (
    BackendActorContext,
    get_backend_actor_context,
    use_backend_actor_context,
)
from .admin_dispatch import AdminDispatchClient
from .admin_brain import (
    ADMIN_ACTION_APPROVE,
    ADMIN_ACTION_REJECT,
    ADMIN_BRAIN_FEEDBACK_ACTIONS,
    ADMIN_BRAIN_INCORRECT_ACTION,
    ADMIN_BRAIN_INCORRECT_CALLBACK,
    build_admin_action_reject_modal,
    build_admin_action_response,
    build_incorrect_feedback_modal,
    parse_admin_action_reject_submission,
    parse_admin_action_value,
    parse_feedback_value,
    parse_incorrect_feedback_submission,
)
from .meeting_room_booking import (
    BOOK_ACTION_ID as MEETING_ROOM_BOOK_ACTION_ID,
    CANCEL_ACTION_ID as MEETING_ROOM_CANCEL_ACTION_ID,
    CHOOSE_ROOM_ACTION_ID as MEETING_ROOM_CHOOSE_ROOM_ACTION_ID,
    CHOOSE_ROOM_ACTION_IDS as MEETING_ROOM_CHOOSE_ROOM_ACTION_IDS,
    MeetingRoomInputError,
    backend_error_message as meeting_room_backend_error_message,
    booking_preview as meeting_room_booking_preview,
    confirmation_expired as meeting_room_confirmation_expired,
    format_admin_target_notification as format_meeting_room_admin_target_notification,
    format_booking_result as format_meeting_room_booking_result,
    format_cancellation_result as format_meeting_room_cancellation_result,
    parse_action_value as parse_meeting_room_action_value,
    parse_backend_timestamp as parse_meeting_room_backend_timestamp,
    room_choice_already_selected_message as meeting_room_choice_already_selected_message,
    room_choice_action_id as meeting_room_private_choice_action_id,
    room_choice_expired as meeting_room_choice_expired,
)
from .meeting_room_actions import (
    MeetingRoomActionResult,
    action_retry_exhausted,
    get_meeting_room_action_store,
    meeting_room_action_retry_loop,
    process_meeting_room_action,
)
from .meeting_room_clarifications import (
    PUBLIC_ROOM_CHOICE_ACTION_ID as MEETING_ROOM_PUBLIC_CHOOSE_ROOM_ACTION_ID,
    PUBLIC_ROOM_CHOICE_ACTION_IDS as MEETING_ROOM_PUBLIC_CHOOSE_ROOM_ACTION_IDS,
    get_meeting_room_clarification_store,
    parse_public_room_choice_action_value,
    public_room_choice_action_id as meeting_room_public_choice_action_id,
    room_choice_from_reply,
)

# Pending intents for auto-continue after prerequisite steps complete.
# Key: "{requester}:{effective_user}:{domain}" → {"action": "write", "topic": "...", "channel_id": "...", "thread_ts": "..."}
_pending_intents: dict = {}
_pending_intents_by_job: dict[str, str] = {}
# Keep only the job ID for a short time after consumption or replacement.
# Otherwise a retry looks like a standalone job and can rebind the thread.
_retired_prerequisite_jobs: dict[str, float] = {}
PENDING_INTENT_TTL_SECONDS = 30 * 60
APP_MENTION_DEDUPE_TTL_SECONDS = 10 * 60
_recent_app_mention_events: dict[str, float] = {}
CONTENT_FACTORY_WATCHDOG_POLL_SECONDS = 120
CONTENT_FACTORY_WATCHDOG_STOP_STATUSES = {
    "awaiting_confirmation",
    "awaiting_delivery_mode",
    "awaiting_approval",
    "approval_required",
    "auth_required",
    "completed",
    "failed",
    "error",
    "blocked",
    "blocked_verification",
    "denied",
    "cancelled",
}


def _is_duplicate_slack_request(request: Request) -> bool:
    state = getattr(request, "state", None)
    return bool(getattr(state, "slack_duplicate", False))


def _request_settings(request: Request) -> Settings:
    state = getattr(request, "state", None)
    return getattr(state, "roo_settings", None) or get_settings()


def _is_chat_link_love_candidate(event: dict, settings: Settings) -> bool:
    return bool(
        event.get("type") == "message" and getattr(settings, "ROO_SURFACE", "public") == "public"
        and attributed(event) and event.get("subtype") in (None, "", "bot_message", "file_share")
        and getattr(settings, "BOOST_LINK_LOVE_ENABLED", False)
        and event.get("channel") == getattr(settings, "BOOST_LINK_LOVE_CHANNEL_ID", "")
        and event.get("channel") and event.get("thread_ts") and event.get("thread_ts") != event.get("ts")
    )


def _retry_managed_slack_event_fingerprint(
    raw_body: bytes,
    request_fingerprint: str,
    settings: Optional[Settings] = None,
) -> Optional[str]:
    """Return a durable identity for messages, mentions, and event photo approvals."""

    try:
        payload = json.loads(raw_body)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    event = payload.get("event") if isinstance(payload, dict) else None
    if not isinstance(event, dict):
        return None
    team_id = str(payload.get("team_id") or payload.get("team") or "").strip()
    if event.get("type") not in {"app_mention", "message"} and not (
        settings and event_photos.is_approval_reaction(event, settings, team_id)
    ):
        return None
    if (event.get("bot_id") and event.get("type") != "app_mention" and not is_chat_dm_candidate(event)
            and not (settings and (_is_chat_link_love_candidate(event, settings)
                                   or bridge_posts.candidate(settings, team_id, event)))):
        return None
    event_id = str(payload.get("event_id") or "").strip()
    if not event_id:
        return request_fingerprint
    return hashlib.sha256(
        f"slack-event:{team_id}:{event_id}".encode("utf-8")
    ).hexdigest()


def _slack_event_disposition(request: Request) -> str:
    state = getattr(request, "state", None)
    return str(getattr(state, "slack_event_disposition", "") or "")


def _slack_event_response(request: Request, *, work_pending: bool = False) -> JSONResponse:
    """Keep Slack retrying until durable receipt completion is observable."""

    if work_pending and _slack_event_disposition(request) in {"claimed", "processing"}:
        return JSONResponse(
            status_code=503,
            content={},
            headers={"Retry-After": "3"},
        )
    return JSONResponse(status_code=200, content={})


async def _complete_slack_event_receipt(request: Request) -> None:
    state = getattr(request, "state", None)
    fingerprint = getattr(state, "slack_event_fingerprint", None)
    claim_token = getattr(state, "slack_event_claim_token", None)
    settings = getattr(state, "roo_settings", None)
    if fingerprint is None or claim_token is None or settings is None:
        return
    store = get_slack_receipt_store(str(settings.SLACK_RECEIPTS_DB_PATH))
    await asyncio.to_thread(
        store.complete,
        fingerprint,
        claim_token=claim_token,
        ttl_seconds=settings.SLACK_RECEIPT_TTL_SECONDS,
    )


async def _release_slack_event_receipt(request: Request) -> None:
    state = getattr(request, "state", None)
    fingerprint = getattr(state, "slack_event_fingerprint", None)
    claim_token = getattr(state, "slack_event_claim_token", None)
    settings = getattr(state, "roo_settings", None)
    if fingerprint is None or claim_token is None or settings is None:
        return
    store = get_slack_receipt_store(str(settings.SLACK_RECEIPTS_DB_PATH))
    await asyncio.to_thread(
        store.release,
        fingerprint,
        claim_token=claim_token,
    )


@asynccontextmanager
async def _event_lease(settings, fingerprint, token):
    """Renew a claimed delivery or logical source until its handler finishes."""
    if token is None:
        yield
        return
    store = get_slack_receipt_store(str(settings.SLACK_RECEIPTS_DB_PATH))
    seconds = settings.SLACK_EVENT_PROCESSING_LEASE_SECONDS

    async def renew():
        while True:
            await asyncio.sleep(max(1.0, seconds / 3))
            if not await asyncio.to_thread(store.renew, fingerprint, claim_token=token, lease_seconds=seconds):
                return

    renewal = asyncio.create_task(renew())
    try:
        yield
    except BaseException:
        await asyncio.to_thread(store.release, fingerprint, claim_token=token)
        raise
    else:
        await asyncio.to_thread(store.complete, fingerprint, claim_token=token, ttl_seconds=settings.SLACK_RECEIPT_TTL_SECONDS)
    finally:
        renewal.cancel()
        with suppress(asyncio.CancelledError):
            await renewal


def _start_slack_event_task(request: Request, coro: Any) -> asyncio.Task[Any]:
    """Keep a durable lease until async work finishes, then mark it complete."""

    async def run_with_receipt() -> Any:
        state = getattr(request, "state", None)
        async with _event_lease(_request_settings(request), getattr(state, "slack_event_fingerprint", None),
                                getattr(state, "slack_event_claim_token", None)):
            return await coro

    return start_slack_action(run_with_receipt())


def _is_slack_context_allowed(
    settings: Settings,
    *,
    channel_id: Optional[str],
    user_id: Optional[str],
    channel_type: Optional[str] = None,
) -> bool:
    if getattr(settings, "ROO_SURFACE", "public") == "public":
        return True
    checker = getattr(settings, "is_slack_context_allowed", None)
    if not callable(checker):
        return False
    return bool(
        checker(
            channel_id=channel_id,
            user_id=user_id,
            channel_type=channel_type,
        )
    )


def _is_contextual_channel_enabled(settings: Settings, channel_id: Optional[str]) -> bool:
    """Return true only for explicitly allowlisted Public Roo pilot channels."""

    if getattr(settings, "ROO_SURFACE", "public") != "public":
        return False
    if not bool(getattr(settings, "ROO_CONTEXTUAL_RESPONSES_ENABLED", False)):
        return False
    configured = getattr(settings, "contextual_channel_ids", frozenset())
    return bool(channel_id and channel_id in configured)


def _log_addressing_decision(
    *,
    event: dict[str, Any],
    decision: str,
    candidate_reason: Optional[str],
    source: str,
    confidence: Optional[float] = None,
    reason: Optional[str] = None,
    shadow_mode: bool = False,
) -> None:
    """Emit metadata-only addressing telemetry; never log channel message text."""

    payload = {
        "event": "addressing_decision",
        "decision": decision,
        "candidate_reason": candidate_reason,
        "source": source,
        "confidence": confidence,
        "reason": reason,
        "shadow_mode": shadow_mode,
        "channel_id": event.get("channel"),
        "thread_ts": event.get("thread_ts"),
        "message_ts": event.get("ts"),
        "user_id": event.get("user"),
    }
    print("ADDRESSING_DECISION " + json.dumps(payload, ensure_ascii=True, default=str))


def _community_room(settings: Settings, event: dict[str, Any]) -> intake.Room | None:
    """The signed intake result is specific to this installation and event."""
    room = event.get("_verified_room")
    if (isinstance(room, intake.Room) and room.bot and event.get("_slack_event_id")
            and event.get("type") in ("app_mention", "message")
            and event.get("_slack_team_id") == event.get("team", room.workspace) == room.workspace
            and event.get("channel") == room.channel and event.get("channel_type") in (None, "channel")
            and not event.get("is_ext_shared_channel") and not event.get("_verified_bridge_context")
            and intake.permitted(settings, room.workspace, room.channel)):
        return room
    return None


def _task_channel_enabled(settings: Settings, event: dict[str, Any], team: str) -> bool:
    """Task admission has a separate grant. Never intercept other conversations."""
    return bool(
        getattr(settings, "PROACTIVE_TASKS_ENABLED", False)
        and settings.ROO_SURFACE == "public"
        and team and team == event.get("_slack_team_id") == settings.PROACTIVE_EVENT_TEAM_ID
        and event.get("channel_type") in (None, "channel") and not event.get("is_ext_shared_channel")
        and event.get("channel") and event["channel"] in {
            item.strip() for item in settings.PROACTIVE_EVENT_CHANNEL_IDS.split(",")
        }
    )


async def _get_addressing_history(event: dict[str, Any]) -> conversation.Snapshot | list[dict] | None:
    settings = get_settings()
    room = _community_room(settings, event)
    if room is None:
        # Original requester-specific pilot. Its classifier uses a short list
        # and the agent still reads its ordinary thread independently.
        channel_id = str(event.get("channel") or "")
        thread_ts = str(event.get("thread_ts") or "")
        if not channel_id:
            return []
        if thread_ts:
            return await asyncio.to_thread(get_thread_messages, channel_id, thread_ts)
        return await asyncio.to_thread(
            get_recent_channel_messages, channel_id, before_ts=event.get("ts") or None,
            limit=8, lookback_hours=1,
        )
    from .community.history import admitted, extend

    if not await admitted(settings, room):
        return None
    snapshot = await conversation.read(
        event, workspace=room.workspace, bot=room.bot,
        thread_reader=get_thread_messages, channel_reader=get_recent_channel_messages,
    )
    return await extend(settings, room, snapshot, event.get("text", ""), requester=event.get("user"))


def _linear_meeting_followup_decision(text: str) -> Optional[str]:
    """Recognise only explicit, low-ambiguity decisions for a pending batch."""

    normalized = re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower())
    normalized = " ".join(normalized.split())
    if normalized in {
        "yes",
        "approve",
        "approve all",
        "go ahead",
        "create them",
        "create all",
        "do it",
    }:
        return "approve"
    if normalized in {
        "no",
        "reject",
        "reject all",
        "skip them",
        "cancel",
        "cancel them",
    }:
        return "reject"
    return None


def _linear_meeting_batch_summary(batch: dict[str, Any]) -> str:
    counts = batch.get("counts") if isinstance(batch.get("counts"), dict) else {}
    approved = int(counts.get("created", counts.get("approved")) or 0)
    already_tracked = int(counts.get("alreadyTracked") or 0)
    rejected = int(counts.get("rejected") or 0)
    failed = int(counts.get("failed") or 0)
    message = (
        f"Linear meeting actions updated: {approved} created, "
        f"{rejected} rejected, {failed} failed."
    )
    if already_tracked:
        message += f" {already_tracked} already tracked in Linear."
    for item in batch.get("items") or []:
        if not isinstance(item, dict) or item.get("status") != "approved":
            continue
        issue = item.get("issue") if isinstance(item.get("issue"), dict) else {}
        display = item.get("display") if isinstance(item.get("display"), dict) else {}
        label = issue.get("identifier") or issue.get("title") or display.get("title")
        if issue.get("url"):
            message += f"\n- <{issue['url']}|{label}>"
    for item in batch.get("items") or []:
        if not isinstance(item, dict) or item.get("status") != "failed":
            continue
        display = item.get("display") if isinstance(item.get("display"), dict) else {}
        message += (
            f"\n- {display.get('title') or 'Action item'}: "
            f"{item.get('error') or 'creation failed'}"
        )
    return message


async def _maybe_handle_linear_meeting_followup(
    event: dict[str, Any],
    *,
    session: Any,
    explicit_mention: bool,
) -> Optional[dict[str, Any]]:
    """Apply an untagged decision only inside the requester's pending thread."""

    if explicit_mention or session is None:
        return None
    if (
        getattr(session, "workflow", "") != "linear-meeting-actions"
        or getattr(session, "state", "") != "awaiting_linear_approval"
        or not getattr(session, "reference_id", None)
        or str(getattr(session, "requester_user_id", "") or "")
        != str(event.get("user") or "")
    ):
        return None
    decision = _linear_meeting_followup_decision(str(event.get("text") or ""))
    if decision is None:
        return None

    skill = get_agent()._get_skill_by_name("linear-meeting-actions")
    ClientClass = skill.get_client_class("LinearMeetingActionsClient") if skill else None
    if ClientClass is None:
        raise RuntimeError("Linear meeting actions client is unavailable")
    try:
        batch = await ClientClass().decide_action_batch(
            batch_id=session.reference_id,
            requested_by_slack_user_id=str(event.get("user") or ""),
            decision=decision,
            item_ids=None,
        )
        message = _linear_meeting_batch_summary(batch)
        session_state = (
            "completed"
            if str(batch.get("status") or "")
            in {"completed", "rejected", "expired"}
            else "awaiting_linear_approval"
        )
    except Exception as exc:
        print(
            "LINEAR_MEETING_UNTAGGED_DECISION_FAILED "
            f"batch_id={session.reference_id} reason={exc.__class__.__name__}"
        )
        message = (
            "I couldn't finish that saved Linear review just now. "
            "It is still available, so please try again."
        )
        session_state = "awaiting_linear_approval"
    thread_ts = str(event.get("thread_ts") or event.get("ts") or "")
    response = post_message(
        channel=str(event.get("channel") or ""),
        thread_ts=thread_ts,
        text=message,
    )
    return {
        "result": {
            "message": message,
            "skill_used": "linear-meeting-actions",
            "data": {
                "review_batch_id": session.reference_id,
                "contextual_session_state": session_state,
            },
        },
        "post_response": response,
        "thread_ts": thread_ts,
    }


@dataclass
class _ContextDispatch:
    started: bool = False


async def _handle_contextual_slack_message(
    event: dict[str, Any],
    *,
    slack_team_id: str,
    trigger_source: str,
    dispatch: _ContextDispatch | None = None,
) -> Optional[dict[str, Any]]:
    """Gate one pilot-channel message before handing it to the existing agent."""

    settings = get_settings()
    team_id = str(slack_team_id or event.get("team") or "").strip()
    channel_id = str(event.get("channel") or "").strip()
    message_ts = str(event.get("ts") or "").strip()
    user_id = str(event.get("user") or "").strip()
    thread_ts = str(event.get("thread_ts") or "").strip() or None
    if not team_id or not channel_id or not message_ts or not user_id:
        return None

    # Resolve the cached bot identity before claiming the logical receipt. If
    # this Slack call fails, an app_mention delivery can still use its fallback.
    bot_user_id = await asyncio.to_thread(get_bot_user_id)
    room = _community_room(settings, event)
    if room and trigger_source != "app_mention" and contains_bot_mention(
        event.get("text"), bot_user_id, aliases=True
    ):
        return None  # The room's app_mention owns this turn.
    store = get_contextual_conversation_store(settings.SLACK_CONTEXTUAL_STATE_DB_PATH)
    claimed = await asyncio.to_thread(
        store.claim_message,
        team_id=team_id,
        channel_id=channel_id,
        message_ts=message_ts,
        ttl_seconds=settings.ROO_CONTEXTUAL_MESSAGE_RECEIPT_TTL_SECONDS,
    )
    if not claimed:
        _log_addressing_decision(
            event=event,
            decision="ignore",
            candidate_reason=None,
            source="logical_dedupe",
            reason="duplicate_logical_message",
            shadow_mode=settings.ROO_CONTEXTUAL_SHADOW_MODE,
        )
        return None

    explicit_mention = trigger_source == "app_mention" or contains_bot_mention(
        str(event.get("text") or ""),
        bot_user_id,
    )
    session = await asyncio.to_thread(
        store.find_session,
        team_id=team_id,
        channel_id=channel_id,
        requester_user_id=user_id,
        thread_ts=thread_ts,
    )
    candidate_reason = candidate_reason_for_message(
        text=str(event.get("text") or ""),
        explicit_mention=explicit_mention,
        thread_ts=thread_ts,
        session=session,
    )
    if (room and not explicit_mention
            and not settings.ROO_CONTEXTUAL_SHADOW_MODE):
        # A multi-person conversation has no authority over an active workflow.
        control = room_command(event.get("text", ""), room.bot)
        if not control:
            muted = await asyncio.to_thread(
                Controls(settings, room.key).muted, thread_ts or message_ts, time.time())
            if muted:
                return None
        if control or (session is None and (not candidate_reason or settings.ROO_ROOM_REFERENCES_ENABLED)):
            if not thread_ts:
                await asyncio.to_thread(store.break_channel_adjacency, team_id=team_id, channel_id=channel_id)
            await room_delivery.slack_event(settings, room, event)
            return None
    if not candidate_reason:
        _log_addressing_decision(
            event=event,
            decision="ignore",
            candidate_reason=None,
            source="prefilter",
            reason="not_addressing_candidate",
            shadow_mode=settings.ROO_CONTEXTUAL_SHADOW_MODE,
        )
        if not thread_ts:
            await asyncio.to_thread(
                store.break_channel_adjacency,
                team_id=team_id,
                channel_id=channel_id,
            )
        return None

    snapshot = await _get_addressing_history(event)
    if snapshot is None:
        return None
    history = snapshot.prior if isinstance(snapshot, conversation.Snapshot) else snapshot
    address_decision = await decide_addressing(
        text=str(event.get("text") or ""),
        user_id=user_id,
        bot_user_id=bot_user_id,
        history=history,
        current_message_ts=message_ts,
        candidate_reason=candidate_reason,
        explicit_mention=explicit_mention,
        min_implicit_confidence=settings.ROO_CONTEXTUAL_MIN_CONFIDENCE,
        model=(settings.ROO_CONTEXTUAL_MODEL or None),
        classifier_timeout_seconds=settings.ROO_CONTEXTUAL_CLASSIFIER_TIMEOUT_SECONDS,
        community=room is not None,
    )
    shadow_mode = settings.ROO_CONTEXTUAL_SHADOW_MODE
    _log_addressing_decision(
        event=event,
        decision="respond" if address_decision.should_respond else "ignore",
        candidate_reason=candidate_reason,
        source=address_decision.source,
        confidence=address_decision.confidence,
        reason=address_decision.reason,
        shadow_mode=shadow_mode,
    )

    # Shadow mode observes implicit decisions but preserves direct-mention
    # behaviour and never sends an untagged reply.
    should_process = explicit_mention if shadow_mode else address_decision.should_respond
    if not should_process:
        if not thread_ts:
            await asyncio.to_thread(
                store.break_channel_adjacency,
                team_id=team_id,
                channel_id=channel_id,
            )
        return None

    if dispatch is not None:
        dispatch.started = True
    followup_outcome = await _maybe_handle_linear_meeting_followup(
        event,
        session=session,
        explicit_mention=explicit_mention,
    )
    if followup_outcome is not None:
        outcome = followup_outcome
    else:
        routed_event = dict(event)
        if room and isinstance(snapshot, conversation.Snapshot):
            routed_event["_conversation_snapshot"] = snapshot
        routed_event["implicit_addressing"] = not explicit_mention
        routed_event["contextual_candidate_reason"] = candidate_reason
        routed_event["contextual_session_workflow"] = (
            getattr(session, "workflow", "") if session is not None else ""
        )
        routed_event["contextual_session_state"] = (
            getattr(session, "state", "") if session is not None else ""
        )
        routed_event["contextual_session_reference_id"] = (
            getattr(session, "reference_id", None) if session is not None else None
        )
        outcome = await _handle_mention(routed_event)

    post_response = (outcome or {}).get("post_response") or {}
    bot_message_ts = str(post_response.get("ts") or "").strip()
    if bot_message_ts:
        result = (outcome or {}).get("result") or {}
        result_data = result.get("data") if isinstance(result.get("data"), dict) else {}
        workflow = str(result.get("skill_used") or "")
        reference_id = str(result_data.get("review_batch_id") or "").strip() or None
        session_state = str(result_data.get("contextual_session_state") or "").strip()
        if not session_state:
            session_state = (
                "awaiting_linear_approval"
                if workflow == "linear-meeting-actions" and reference_id
                else "active"
            )
        await asyncio.to_thread(
            store.record_roo_response,
            team_id=team_id,
            channel_id=channel_id,
            requester_user_id=user_id,
            thread_ts=str((outcome or {}).get("thread_ts") or thread_ts or message_ts),
            bot_message_ts=bot_message_ts,
            adjacency_seconds=settings.ROO_CONTEXTUAL_ADJACENCY_SECONDS,
            thread_ttl_seconds=settings.ROO_CONTEXTUAL_THREAD_TTL_SECONDS,
            state=session_state,
            workflow=workflow,
            reference_id=reference_id,
        )
    elif not thread_ts:
        await asyncio.to_thread(
            store.break_channel_adjacency,
            team_id=team_id,
            channel_id=channel_id,
        )
    return outcome


async def _handle_contextual_slack_message_safely(
    event: dict[str, Any],
    *,
    slack_team_id: str,
    trigger_source: str,
) -> Optional[dict[str, Any]]:
    """Protect direct mentions from failures in the optional context layer."""

    dispatch = _ContextDispatch()
    try:
        return await _handle_contextual_slack_message(
            event,
            slack_team_id=slack_team_id,
            trigger_source=trigger_source,
            dispatch=dispatch,
        )
    except Exception as exc:
        # A skill, post or session write may already have happened. Never
        # dispatch the same request a second time as a context-free fallback.
        if dispatch.started:
            print(f"CONTEXT_DISPATCH_UNCONFIRMED error_type={type(exc).__name__}")
            return None
        _log_addressing_decision(
            event=event,
            decision="respond" if trigger_source == "app_mention" else "ignore",
            candidate_reason="explicit_mention" if trigger_source == "app_mention" else None,
            source="pipeline_error",
            reason=exc.__class__.__name__,
            shadow_mode=getattr(get_settings(), "ROO_CONTEXTUAL_SHADOW_MODE", True),
        )
        if trigger_source == "app_mention":
            return await _handle_mention(event)
        return None


async def _post_meeting_room_public_reply(
    *,
    channel_id: str,
    thread_ts: str,
    text: str,
) -> bool:
    try:
        response = await asyncio.to_thread(
            post_message,
            channel=channel_id,
            text=text,
            thread_ts=thread_ts,
        )
        delivered = _slack_delivery_succeeded(response)
    except Exception as exc:
        delivered = False
        reason = exc.__class__.__name__
    else:
        reason = "delivery_rejected"
    if not delivered:
        print(
            "MEETING_ROOM_PUBLIC_REPLY_FAILED "
            f"reason={reason} channel_id={channel_id} thread_ts={thread_ts}"
        )
    return delivered


async def _finish_meeting_room_text_choice(
    store: Any,
    record_id: int,
    *,
    success: bool,
) -> bool:
    try:
        return bool(
            await asyncio.to_thread(
                store.finish,
                record_id,
                success=success,
            )
        )
    except Exception as exc:
        print(
            "MEETING_ROOM_PUBLIC_CHOICE_STATE_FAILED "
            f"reason={exc.__class__.__name__} record_id={record_id}"
        )
        return False


async def _handle_meeting_room_text_choice(
    event: dict[str, Any],
    *,
    slack_team_id: str,
) -> bool:
    """Handle an exact room reply only inside its persisted public thread."""

    settings = get_settings()
    channel_id = str(event.get("channel") or "").strip()
    thread_ts = str(event.get("thread_ts") or "").strip()
    actor_user_id = str(event.get("user") or "").strip()
    message_ts = str(event.get("ts") or "").strip()
    team_id = str(slack_team_id or event.get("team") or "").strip()
    if (
        getattr(settings, "ROO_SURFACE", "public") != "public"
        or not bool(getattr(settings, "MEETING_ROOM_BOOKING_ENABLED", False))
        or not team_id
        or not channel_id
        or channel_id.startswith("D")
        or not thread_ts
        or not actor_user_id
        or not message_ts
    ):
        return False

    store = get_meeting_room_clarification_store(
        settings.SLACK_RECEIPTS_DB_PATH
    )
    pending = await asyncio.to_thread(
        store.find,
        team_id=team_id,
        channel_id=channel_id,
        thread_ts=thread_ts,
        owner_user_id=actor_user_id,
    )
    room_slug = room_choice_from_reply(str(event.get("text") or ""))
    if pending is None:
        if room_slug is None:
            return False
        another_owner = await asyncio.to_thread(
            store.find,
            team_id=team_id,
            channel_id=channel_id,
            thread_ts=thread_ts,
        )
        if another_owner is None or str(
            another_owner.get("status") or ""
        ) not in {"awaiting_choice", "processing", "expired"}:
            return False
        print(
            "MEETING_ROOM_PUBLIC_CHOICE_REJECTED "
            "reason=wrong_owner "
            f"channel_id={channel_id} thread_ts={thread_ts}"
        )
        return True
    if str(pending.get("choice_mode") or "text") != "text":
        if room_slug is not None:
            await _post_meeting_room_public_reply(
                channel_id=channel_id,
                thread_ts=thread_ts,
                text="Please use the Big or Small Meeting Room button above.",
            )
            return True
        return False
    if room_slug is None:
        return False
    if (
        str(pending.get("status") or "") in {"completed", "failed"}
        and str(pending.get("choice_message_ts") or "") != message_ts
    ):
        return False

    try:
        claim = await asyncio.to_thread(
            store.claim_choice,
            team_id=team_id,
            channel_id=channel_id,
            thread_ts=thread_ts,
            actor_user_id=actor_user_id,
            room_slug=room_slug,
            choice_message_ts=message_ts,
        )
    except Exception as exc:
        print(
            "MEETING_ROOM_PUBLIC_CHOICE_STATE_FAILED "
            f"reason={exc.__class__.__name__} "
            f"channel_id={channel_id} thread_ts={thread_ts}"
        )
        await _post_meeting_room_public_reply(
            channel_id=channel_id,
            thread_ts=thread_ts,
            text=(
                "I couldn't safely keep track of that room choice. "
                "Ask Roo to start the booking again."
            ),
        )
        return True
    disposition = str(claim.get("disposition") or "missing")
    record = claim.get("record") or pending
    if disposition in {"duplicate", "wrong_owner", "missing"}:
        return True
    if disposition in {"processing", "already_selected", "completed"}:
        await _post_meeting_room_public_reply(
            channel_id=channel_id,
            thread_ts=thread_ts,
            text="I'm already handling the first room choice. Check your Roo DM.",
        )
        return True
    if disposition == "expired":
        await _post_meeting_room_public_reply(
            channel_id=channel_id,
            thread_ts=thread_ts,
            text="That room choice expired. Ask Roo to start the booking again.",
        )
        return True
    if disposition in {"failed", "unsupported_room"}:
        await _post_meeting_room_public_reply(
            channel_id=channel_id,
            thread_ts=thread_ts,
            text="I couldn't use that room choice. Ask Roo to start the booking again.",
        )
        return True
    if disposition != "claimed":
        return False

    context = BackendActorContext(
        slack_team_id=team_id,
        acting_slack_user_id=actor_user_id,
        slack_channel_id=channel_id,
        slack_thread_ts=thread_ts,
        event_id=str(
            event.get("_slack_event_id")
            or event.get("client_msg_id")
            or message_ts
        ),
    )
    try:
        with use_backend_actor_context(context):
            result = await get_agent().skill_executor.complete_meeting_room_room_choice(
                user_id=actor_user_id,
                channel_id=channel_id,
                room_slug=room_slug,
                starts_at=str(record.get("starts_at") or ""),
                ends_at=str(record.get("ends_at") or ""),
                booking_client_request_id=str(
                    record.get("booking_client_request_id") or ""
                ),
                target_slack_user_id=(
                    str(record.get("target_user_id") or "").strip() or None
                ),
            )
    except Exception as exc:
        await _finish_meeting_room_text_choice(
            store,
            int(record["id"]),
            success=False,
        )
        print(
            "MEETING_ROOM_PUBLIC_CHOICE_FAILED "
            f"reason={exc.__class__.__name__} "
            f"channel_id={channel_id} thread_ts={thread_ts}"
        )
        await _post_meeting_room_public_reply(
            channel_id=channel_id,
            thread_ts=thread_ts,
            text=(
                "I couldn't finish that room choice. No booking was created; "
                "ask Roo to start again."
            ),
        )
        return True

    result_data = result.get("data") or {}
    delivered_privately = (
        result_data.get("delivery") == "direct_message"
        and not result_data.get("delivery_failed")
    )
    await _finish_meeting_room_text_choice(
        store,
        int(record["id"]),
        success=delivered_privately,
    )
    public_message = str(result.get("message") or "").strip()
    if public_message:
        await _post_meeting_room_public_reply(
            channel_id=channel_id,
            thread_ts=thread_ts,
            text=public_message,
        )
    return True


_BRIDGE_REFUSAL_REPLIES = {
    "bridge_actor_slack_unlinked": (
        "I can't act on this one yet. Requests sent from MLAI Chat need a Slack "
        "account connected in MLAI Chat settings. To book coworking, use the "
        "*Book today* button in MLAI Chat, which works without Slack."
    ),
    "bridge_actor_consent_required": (
        "I can't act on this one yet. Turn on AI sharing in MLAI Chat settings, "
        "then send it again."
    ),
}


async def _explain_bridge_refusal(event: dict[str, Any], code: str, settings: Settings) -> bool:
    """Tell a verified Chat sender, once per message, why Roo cannot act.

    Only called for refusals the backend issues for a genuine Chat delivery.
    Runs no skill, model call or backend write, mentions nobody and never
    echoes the sender's text. A stable client_msg_id makes redelivery a no-op.
    """
    text = _BRIDGE_REFUSAL_REPLIES.get(code)
    channel_id = str(event.get("channel") or "")
    message_ts = str(event.get("ts") or "")
    if (
        not text
        or not channel_id
        or not message_ts
        or getattr(settings, "ROO_SURFACE", "public") != "public"
        or not getattr(settings, "BRIDGE_REFUSAL_REPLIES_ENABLED", True)
    ):
        return False
    try:
        response = await asyncio.to_thread(
            post_message,
            channel=channel_id,
            text=text,
            thread_ts=str(event.get("thread_ts") or message_ts),
            client_msg_id=str(uuid5(NAMESPACE_URL, f"roo-bridge-refused:{channel_id}:{message_ts}")),
            redact_logs=True,
        )
    except Exception as exc:
        slack_error = getattr(exc, "response", None)
        if slack_error is not None and slack_error.get("error") == "duplicate_message":
            return True
        print(f"BRIDGE_REFUSAL_REPLY_FAILED code={code} error_type={exc.__class__.__name__}")
        return False
    return bool(response and response.get("ok"))


async def _handle_points_claim_reply(event: dict[str, Any], *, slack_team_id: str, source: str) -> bool:
    """Give an open points claim the first look at its owner's thread reply."""
    from .points_claims import handle_thread_reply
    from .thread_awards import is_thread_award_request

    if is_thread_award_request(str(event.get("text") or "")):
        return False
    try:
        return await handle_thread_reply(get_settings(), event, team_id=slack_team_id)
    except Exception as exc:
        print(f"POINTS_CLAIM_REPLY_FAILED reason={exc.__class__.__name__} source={source}")
        return False


async def _chat_exact_command(settings, event):
    """Run exact commands only on a backend-verified explicit mention or owner DM."""
    text = str(event.get("text") or "")
    if event.get("subtype") in (None, "", "bot_message"):
        # Call the same queue admissions, with the verified human and the
        # original Slack timestamp so cross-delivery retries share one key.
        args = dict(team=event.get("_slack_team_id"), actor=event["user"], channel=event["channel"],
                    source_id=event["ts"], thread_ts=event.get("thread_ts") or event["ts"],
                    text=text, dm=event.get("channel_type") == "im")
        for enqueue, ack in ((enqueue_invoice, _invoice_ack), (enqueue_timesheet, _timesheet_ack)):
            queued = await asyncio.to_thread(enqueue, settings, **args)
            if queued.get("handled"):
                if queued.get("new") and queued.get("text"):
                    await ack(event, queued["text"])
                return True
    if parse_coworking_mention(text) is not None:
        await handle_coworking_mention(event, settings)
        return True
    if getattr(settings, "BADGE_NOMINATIONS_ENABLED", False) and await badge_command_for_roo(text) is not None:
        await handle_badge_nomination(event, settings)
        return True
    return False


async def _handle_app_mention_with_room_choice(
    event: dict[str, Any],
    *,
    slack_team_id: str,
    observed_post: bridge_posts.Post | None = None,
) -> Optional[dict[str, Any]]:
    settings = get_settings()
    if attributed(event):
        transport = event
        from .bridge_mentions import BridgeMentionRefused, resolve_bridge_mention

        try:
            event = await resolve_bridge_mention(
                event, slack_team_id=slack_team_id,
                surface=getattr(settings, "ROO_SURFACE", "public"),
                backend=_make_mlai_backend_client(),
            )
        except BridgeMentionRefused as refused:
            await _explain_bridge_refusal(event, refused.code, settings)
            return None
        if event is None or not _is_slack_context_allowed(
            settings, channel_id=event.get("channel"), user_id=event.get("user"),
            channel_type=event.get("channel_type"),
        ):
            return None
        if observed_post:
            context = event.get("_verified_bridge_context")
            if (not context or context.actor_profile_id != observed_post.profile
                    or context.source_event_id != observed_post.source
                    or event["user"] != observed_post.alias or event["text"] != observed_post.text):
                return None
        # Slack may emit both message and app_mention, or only the message.
        # Only the explicit signed mention resolver above can authorise either.
        if getattr(settings, "SLACK_RECEIPTS_DB_PATH", None):
            key = hashlib.sha256(f"chat-mention:{slack_team_id}:{event['_slack_event_id']}".encode()).hexdigest()
            store = get_slack_receipt_store(str(settings.SLACK_RECEIPTS_DB_PATH))
            token = await asyncio.to_thread(store.claim_lease, key, lease_seconds=settings.SLACK_EVENT_PROCESSING_LEASE_SECONDS)
            if token is None:
                return None
            async with _event_lease(settings, key, token):
                return await _dispatch_chat_mention(settings, transport, event, slack_team_id)
        return await _dispatch_chat_mention(settings, transport, event, slack_team_id)
    return await _dispatch_mention(settings, event, slack_team_id)


async def _dispatch_chat_mention(settings, transport, event, team):
    if await _chat_exact_command(settings, event):
        return None
    if (intake.permitted(settings, team, event["channel"]) and not event.get("is_ext_shared_channel")
            and event.get("channel_type") in (None, "channel") and not event.get("edited")):
        room = await asyncio.to_thread(intake.verify, settings, team, event["channel"])
        if room and room_command(event["text"], room.bot):
            post = await bridge_posts.resolve(_make_mlai_backend_client(), team, transport)
            if (post and post.tagged and post.alias == event["user"] and post.text == event["text"]
                    and event["_slack_event_id"] == f"mlai-chat:{post.source}"):
                await room_delivery.slack_event(settings, room, dict(post.event(room), type="app_mention"))
            return None
    return await _dispatch_mention(settings, event, team)


async def _dispatch_mention(settings, event, slack_team_id):
    room = _community_room(settings, event)
    if room and room_command(event.get("text", ""), room.bot):
        await room_delivery.slack_event(settings, room, event)
        return None
    admission = None
    if _task_channel_enabled(settings, event, slack_team_id):
        admission = await admit_hermes(settings, event, slack_team_id=slack_team_id,
                                       bot_user_id=room.bot if room else None)
    if admission is not None:
        if admission.text and await review_room_available(settings, slack_team_id, event["channel"]):
            await asyncio.to_thread(
                post_message, channel=event["channel"], text=admission.text,
                thread_ts=event.get("thread_ts") or event["ts"], redact_logs=True,
                client_msg_id=str(uuid5(NAMESPACE_URL, "hermes:" + str(event.get("_slack_event_id")))),
            )
        return None
    if await _handle_points_claim_reply(event, slack_team_id=slack_team_id, source="app_mention"):
        return None
    try:
        handled = await _handle_meeting_room_text_choice(
            event,
            slack_team_id=slack_team_id,
        )
    except Exception as exc:
        handled = False
        print(
            "MEETING_ROOM_PUBLIC_CHOICE_GATE_FAILED "
            f"reason={exc.__class__.__name__} source=app_mention"
        )
    if handled:
        return None
    settings = get_settings()
    if _is_contextual_channel_enabled(settings, event.get("channel")):
        return await _handle_contextual_slack_message_safely(
            event,
            slack_team_id=slack_team_id,
            trigger_source="app_mention",
        )
    return await _handle_mention(event)


async def _handle_public_message_with_room_choice(
    event: dict[str, Any],
    *,
    slack_team_id: str,
) -> Optional[dict[str, Any]]:
    settings = get_settings()
    room = _community_room(settings, event)
    if room and contains_bot_mention(event.get("text"), room.bot, aliases=True):
        return None  # app_mention owns this turn, including task and mute commands
    if _task_channel_enabled(settings, event, slack_team_id) and await admit_hermes(
            settings, event, slack_team_id=slack_team_id) is not None:
        return None
    if await _handle_points_claim_reply(event, slack_team_id=slack_team_id, source="channel_message"):
        return None
    try:
        handled = await _handle_meeting_room_text_choice(
            event,
            slack_team_id=slack_team_id,
        )
    except Exception as exc:
        handled = False
        print(
            "MEETING_ROOM_PUBLIC_CHOICE_GATE_FAILED "
            f"reason={exc.__class__.__name__} source=channel_message"
        )
    if handled:
        return None
    settings = get_settings()
    if _is_contextual_channel_enabled(settings, event.get("channel")):
        return await _handle_contextual_slack_message_safely(
            event,
            slack_team_id=slack_team_id,
            trigger_source="channel_message",
        )
    if isinstance(room, intake.Room):
        await room_delivery.slack_event(settings, room, event)
    return None


def _looks_like_linear_meeting_file_request(text: str, has_files: bool = False) -> bool:
    text_lower = str(text or "").lower()
    has_linear = bool(re.search(r"\blinear\b", text_lower))
    has_source = bool(
        re.search(r"\b(file|pdf|docx?|document|image|screenshot|meeting|transcript|notes?|to-?dos?|action\s+items?)\b", text_lower)
    ) or has_files
    has_action = bool(re.search(r"\b(send|sync|turn|extract|create|add|tasks?|tickets?|issues?)\b", text_lower))
    return has_linear and has_source and has_action


def _is_manual_jobs_trigger_request(text: str) -> bool:
    normalized = " ".join(str(text or "").strip().lower().split())
    if not normalized:
        return False

    patterns = (
        r"\b(?:run|trigger|start)\b(?:\s+the)?\s+(?:daily\s+)?(?:ai\s+and\s+startup\s+)?jobs(?:\s+scrape)?(?:\s+now)?\b",
        r"\b(?:scrape|collect|fetch)\b(?:\s+the)?\s+(?:daily\s+)?(?:ai\s+and\s+startup\s+)?jobs(?:\s+now)?\b",
        r"\b(?:post|publish)\b(?:\s+the)?\s+(?:daily|today(?:'s)?)\s+(?:ai\s+and\s+startup\s+)?jobs(?:\s+now)?\b",
    )
    return any(re.search(pattern, normalized) for pattern in patterns)


def _app_mention_event_key(payload: dict[str, Any], event: dict[str, Any]) -> Optional[str]:
    team_id = (
        payload.get("team_id")
        or payload.get("team")
        or event.get("team")
        or ""
    )
    channel_id = str(event.get("channel") or "").strip()
    user_id = str(event.get("user") or "").strip()
    message_ts = str(event.get("ts") or "").strip()
    if not channel_id or not user_id or not message_ts:
        return None
    return f"{team_id}:{channel_id}:{user_id}:{message_ts}"


def _mark_app_mention_event_seen(
    payload: dict[str, Any],
    event: dict[str, Any],
    *,
    now: Optional[float] = None,
) -> bool:
    current_time = now if now is not None else time.monotonic()
    expired_keys = [
        key
        for key, recorded_at in _recent_app_mention_events.items()
        if current_time - recorded_at >= APP_MENTION_DEDUPE_TTL_SECONDS
    ]
    for key in expired_keys:
        _recent_app_mention_events.pop(key, None)
    if expired_keys:
        print(f"🧹 Slack app_mention dedupe TTL expired count={len(expired_keys)}")

    dedupe_key = _app_mention_event_key(payload, event)
    if not dedupe_key:
        return True

    if dedupe_key in _recent_app_mention_events:
        print(f"↩️ Slack app_mention dedupe hit key={dedupe_key}")
        return False

    _recent_app_mention_events[dedupe_key] = current_time
    return True


def _with_slack_delivery_context(event: dict, payload: dict) -> dict:
    """Attach envelope IDs only when Slack supplied both verified values."""

    team_id = str(
        payload.get("team_id") or payload.get("team") or event.get("team") or ""
    ).strip()
    event_id = str(payload.get("event_id") or "").strip()
    if not team_id or not event_id:
        return event
    return {
        **event,
        **({"is_ext_shared_channel": True} if payload.get("is_ext_shared_channel") else {}),
        "_slack_team_id": team_id,
        "_slack_event_id": event_id,
    }


def _pending_intent_key(slack_user_id: Optional[str], domain: Optional[str]) -> Optional[str]:
    return _pending_intent_identity_key(slack_user_id, None, domain)


def _pending_intent_identity_key(
    requested_by_slack_user_id: Optional[str],
    effective_slack_user_id: Optional[str],
    domain: Optional[str],
) -> Optional[str]:
    if not requested_by_slack_user_id or not domain:
        return None
    effective_user = effective_slack_user_id or requested_by_slack_user_id
    return f"{requested_by_slack_user_id}:{effective_user}:{domain}"


def _retire_prerequisite_job(job_id: str) -> None:
    _pending_intents_by_job.pop(job_id, None)
    _retired_prerequisite_jobs[job_id] = time.monotonic() + PENDING_INTENT_TTL_SECONDS


def _pop_pending_intent_by_key(intent_key: Optional[str]) -> Optional[dict[str, Any]]:
    if not intent_key:
        return None
    pending = _pending_intents.pop(intent_key, None)
    if not pending:
        return None
    pending_job_id = pending.get("job_id")
    if pending_job_id and _pending_intents_by_job.get(pending_job_id) == intent_key:
        _retire_prerequisite_job(pending_job_id)
    return pending


def _prune_pending_intents(now: Optional[float] = None) -> None:
    monotonic_now = time.monotonic()
    # All entries use the same TTL, so insertion order is expiry order.
    while _retired_prerequisite_jobs:
        oldest = next(iter(_retired_prerequisite_jobs))
        if _retired_prerequisite_jobs[oldest] > monotonic_now:
            break
        del _retired_prerequisite_jobs[oldest]
    current_time = now if now is not None else time.time()
    for intent_key, pending in list(_pending_intents.items()):
        expires_at = pending.get("expires_at")
        if expires_at is not None and expires_at <= current_time:
            _pop_pending_intent_by_key(intent_key)


def _content_factory_client_request_id(raw_value: Any) -> str:
    """Return a stable request id, generating one for older Slack buttons."""
    client_request_id = str(raw_value or "").strip()
    if client_request_id:
        return client_request_id
    return f"content-factory-{uuid4().hex}"


def _is_registry_driven_publish_target(target: Any) -> bool:
    if not isinstance(target, dict):
        return False
    strategy = target.get("registration_strategy")
    if not isinstance(strategy, dict):
        strategy = {}
    return (
        str(target.get("kind") or "").strip() == "registry_driven_seo"
        or str(target.get("delivery_adapter") or "").strip() == "registry_entry"
        or str(strategy.get("type") or "").strip() == "registry_entry_patch"
    )


def _registry_target_readiness(target: Any) -> dict[str, bool]:
    if not _is_registry_driven_publish_target(target):
        return {
            "structure_ready": False,
            "mapping_ready": False,
            "routing_ready": False,
            "safety_ready": False,
        }
    strategy = target.get("registration_strategy") if isinstance(target, dict) else {}
    if not isinstance(strategy, dict):
        strategy = {}
    readiness = target.get("readiness") if isinstance(target, dict) else {}
    if not isinstance(readiness, dict):
        readiness = strategy.get("readiness") if isinstance(strategy.get("readiness"), dict) else {}
    status = str(
        (target or {}).get("registry_status")
        or (target or {}).get("status")
        or readiness.get("status")
        or ""
    ).strip()
    all_ready = status == "publish_ready" or bool(readiness.get("publish_ready"))
    return {
        key: bool(readiness.get(key) or all_ready)
        for key in ("structure_ready", "mapping_ready", "routing_ready", "safety_ready")
    }


def _registry_target_publish_ready(target: Any) -> bool:
    if not _is_registry_driven_publish_target(target):
        return False
    return all(_registry_target_readiness(target).values())


def _registry_target_from_article_system(article_system: Any) -> Optional[dict]:
    if not isinstance(article_system, dict):
        return None
    if str(article_system.get("system_type") or "").strip() != "registry_driven_seo":
        return None
    registry = article_system.get("registry") if isinstance(article_system.get("registry"), dict) else {}
    mutation_target = article_system.get("publish_mutation_target")
    mutation_target_path = (
        mutation_target.get("registry_path")
        or mutation_target.get("path")
        or mutation_target.get("file")
        if isinstance(mutation_target, dict)
        else mutation_target
    )
    content_source = article_system.get("content_source")
    content_source_path = (
        content_source.get("path")
        or content_source.get("registry_path")
        or content_source.get("file")
        if isinstance(content_source, dict)
        else content_source
    )
    registry_path = (
        registry.get("path")
        or mutation_target_path
        or content_source_path
        or article_system.get("directory_path")
        or article_system.get("directory_name")
    )
    return {
        "kind": "registry_driven_seo",
        "delivery_adapter": "registry_entry",
        "readiness": article_system.get("readiness") if isinstance(article_system.get("readiness"), dict) else {},
        "diagnostics": article_system.get("diagnostics") if isinstance(article_system.get("diagnostics"), dict) else {},
        "observability": article_system.get("observability") if isinstance(article_system.get("observability"), dict) else {},
        "registration_strategy": {
            "type": "registry_entry_patch",
            "registry_path": registry_path,
            "route_template": article_system.get("route_template") or "",
        },
    }


def _best_registry_driven_target(*sources: Any) -> Optional[dict]:
    targets: list[dict] = []
    for source in sources:
        if not source:
            continue
        if isinstance(source, list):
            candidates = source
        elif isinstance(source, dict):
            candidates = source.get("publish_targets") or source.get("targets") or []
            if _is_registry_driven_publish_target(source):
                candidates = [source, *list(candidates or [])]
            else:
                direct_target = _registry_target_from_article_system(source)
                nested_target = _registry_target_from_article_system(source.get("article_system"))
                synthesized = [target for target in (direct_target, nested_target) if target]
                if synthesized:
                    candidates = [*list(candidates or []), *synthesized]
        else:
            candidates = []
        for candidate in candidates:
            if isinstance(candidate, dict) and _is_registry_driven_publish_target(candidate):
                targets.append(candidate)
    if not targets:
        return None
    return next((target for target in targets if _registry_target_publish_ready(target)), None) or targets[0]


def _registry_target_path(target: Optional[dict], article_system: Optional[dict] = None) -> str:
    target = target or {}
    article_system = article_system or {}
    strategy = target.get("registration_strategy") if isinstance(target.get("registration_strategy"), dict) else {}
    registry = article_system.get("registry") if isinstance(article_system.get("registry"), dict) else {}
    return str(
        strategy.get("registry_path")
        or target.get("registry_path")
        or target.get("content_source")
        or registry.get("path")
        or article_system.get("directory_path")
        or article_system.get("directory_name")
        or "the detected registry"
    ).strip()


def _registry_target_issues(target: Optional[dict], article_system: Optional[dict] = None) -> list[str]:
    issues: list[str] = []
    target = target or {}
    article_system = article_system or {}
    strategy = target.get("registration_strategy") if isinstance(target.get("registration_strategy"), dict) else {}
    for key, ready in _registry_target_readiness(target).items():
        if not ready:
            issues.append(f"{key.replace('_', ' ')} is not proven")
    for source in (
        target.get("diagnostics"),
        strategy.get("diagnostics"),
        article_system.get("diagnostics"),
        target.get("observability"),
        article_system.get("observability"),
    ):
        if not isinstance(source, dict):
            continue
        for key in ("issues", "blocking_issues", "fallback_reasons"):
            raw_items = source.get(key)
            if isinstance(raw_items, str):
                raw_items = [raw_items]
            for item in raw_items or []:
                text = str(item or "").strip()
                if text and text not in issues:
                    issues.append(text)
        fallback_reason = str(source.get("fallback_reason") or "").strip()
        if fallback_reason and fallback_reason not in issues:
            issues.append(fallback_reason)
    return issues


def _registry_target_summary(
    *,
    domain: Optional[str],
    target: Optional[dict],
    article_system: Optional[dict] = None,
) -> str:
    registry_path = _registry_target_path(target, article_system)
    if _registry_target_publish_ready(target):
        return (
            f"I found a registry-driven SEO system at `{registry_path}`. "
            "Roo can publish new SEO pages by adding typed registry entries through the existing page structure."
        )
    issues = _registry_target_issues(target, article_system)
    issue_text = ""
    if issues:
        issue_text = "\n\nBlockers:\n" + "\n".join(f"- {item}" for item in issues[:6])
    return (
        f"I found a registry-driven SEO system for *{domain or 'this domain'}* at `{registry_path}`, "
        f"but it is not safe to patch automatically yet."
        f"{issue_text}\n\n"
        "Use content-only delivery for now, or add/confirm a `.content-factory/target.yml` hook after the registry target is proven."
    )


def _delegated_content_factory_auth_error_text(
    *,
    effective_slack_user_id: Optional[str],
    domain: Optional[str],
) -> str:
    target = f"<@{effective_slack_user_id}>" if effective_slack_user_id else "that user"
    domain_label = normalize_content_factory_domain(domain) or domain or "this domain"
    return (
        f"❌ GitHub auth for {target} isn't available for *{domain_label}*. "
        f"Ask them to reconnect GitHub, then retry the delegated run."
    )


def _content_factory_action_denied_response(text: str) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={
            "response_type": "ephemeral",
            "text": text,
        },
    )


def _points_flex_action_response(
    text: str,
    *,
    replace_original: bool = True,
) -> JSONResponse:
    """Replace the private confirmation card with a private status message."""

    return JSONResponse(
        status_code=200,
        content={
            "response_type": "ephemeral",
            "replace_original": replace_original,
            "text": text,
        },
    )


async def _handle_points_flex_confirmation_action(
    *,
    settings: Settings,
    action_value: str,
    verified_user_id: Optional[str],
    verified_channel_id: Optional[str],
) -> JSONResponse:
    """Revalidate consent and publish one lifetime-earned total at most once."""

    try:
        confirmation = verify_points_flex_confirmation(
            action_value,
            signing_secret=settings.SLACK_SIGNING_SECRET,
        )
    except PointsFlexTokenError as exc:
        if exc.code == "expired_token":
            return _points_flex_action_response(
                "That sharing confirmation has expired. Run `@Roo flex my points` again."
            )
        return _points_flex_action_response(
            "I couldn't verify that sharing confirmation. Run `@Roo flex my points` again."
        )

    if str(verified_user_id or "") != confirmation.slack_user_id:
        return _points_flex_action_response(
            "Only the member who requested this flex can confirm it.",
            replace_original=False,
        )
    if str(verified_channel_id or "") != confirmation.channel_id:
        return _points_flex_action_response(
            "This confirmation only works in the channel where it was requested.",
            replace_original=False,
        )

    store = get_points_flex_store(settings.SLACK_RECEIPTS_DB_PATH)
    owner = f"roo-flex-{uuid4()}"
    try:
        claim = store.claim(confirmation, owner=owner)
    except Exception as exc:
        print(
            "Points flex confirmation state failed "
            f"exc_type={exc.__class__.__name__}"
        )
        return _points_flex_action_response(
            "I couldn't safely confirm that share, so nothing was posted. Try again in a moment.",
            replace_original=False,
        )

    claim_state = claim.get("state")
    if claim_state == "shared":
        return _points_flex_action_response("Your Roo Points flex was already shared.")
    if claim_state == "processing":
        return _points_flex_action_response(
            "Your Roo Points flex is already being shared.",
            replace_original=False,
        )
    if claim_state == "expired":
        return _points_flex_action_response(
            "That sharing confirmation has expired. Run `@Roo flex my points` again."
        )
    if claim_state != "claimed":
        return _points_flex_action_response(
            "I couldn't verify that sharing confirmation, so nothing was posted."
        )

    from .clients.mlai_backend import MLAIBackendClient

    try:
        client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY,
            internal_api_key=(
                settings.INTERNAL_API_KEY
                or settings.ROO_API_KEY
                or settings.MLAI_API_KEY
            ),
        )
        balance_data = await client.get_balance(confirmation.slack_user_id)
        lifetime_earned = parse_lifetime_earned(balance_data)
    except Exception as exc:
        print(
            "Points flex total refresh failed "
            f"exc_type={exc.__class__.__name__}"
        )
        try:
            store.release(
                confirmation.request_id,
                owner=owner,
                error_code="backend_unavailable",
            )
        except Exception as release_exc:
            print(
                "Points flex claim release failed "
                f"exc_type={release_exc.__class__.__name__}"
            )
        return _points_flex_action_response(
            "I couldn't refresh your contribution total, so nothing was posted. Try the button again in a moment.",
            replace_original=False,
        )

    public_message = format_points_flex_public_message(
        slack_user_id=confirmation.slack_user_id,
        lifetime_earned=lifetime_earned,
    )
    try:
        post_response = post_message(
            channel=confirmation.channel_id,
            text=public_message,
            thread_ts=confirmation.thread_ts,
            client_msg_id=confirmation.request_id,
        )
        post_succeeded = bool(
            post_response
            and (
                post_response.get("ok")
                or post_response.get("error") == "duplicate_message"
            )
        )
    except Exception as exc:
        print(
            "Points flex public post failed "
            f"exc_type={exc.__class__.__name__}"
        )
        post_response = None
        post_succeeded = False

    if not post_succeeded:
        try:
            store.release(
                confirmation.request_id,
                owner=owner,
                error_code="slack_post_failed",
            )
        except Exception as release_exc:
            print(
                "Points flex claim release failed "
                f"exc_type={release_exc.__class__.__name__}"
            )
        return _points_flex_action_response(
            "I couldn't post your Roo Points flex, so nothing was shared. Try the button again.",
            replace_original=False,
        )

    try:
        store.mark_shared(
            confirmation.request_id,
            owner=owner,
            message_ts=str((post_response or {}).get("ts") or "") or None,
        )
    except Exception as exc:
        # The deterministic Slack client_msg_id still protects a retry from
        # creating another message if state persistence fails after posting.
        print(
            "Points flex shared-state persistence failed "
            f"exc_type={exc.__class__.__name__}"
        )

    return _points_flex_action_response("Shared your lifetime-earned Roo Points in this thread.")


def _points_flex_slack_error_code(
    response: Any = None,
    exc: Optional[Exception] = None,
) -> str:
    """Extract only Slack's bounded machine error code."""

    candidates = [response, getattr(exc, "response", None)]
    for candidate in candidates:
        try:
            code = str(candidate.get("error") or "").strip()
        except Exception:
            continue
        if re.fullmatch(r"[a-z0-9_]{1,64}", code):
            return code
    return "slack_delete_failed"


async def _handle_points_flex_delete_action(
    *,
    settings: Settings,
    action_value: str,
    verified_user_id: Optional[str],
    verified_channel_id: Optional[str],
) -> JSONResponse:
    """Delete exactly one stored flex owned by the verified Slack actor."""

    try:
        deletion = verify_points_flex_deletion(
            action_value,
            signing_secret=settings.SLACK_SIGNING_SECRET,
        )
    except PointsFlexTokenError as exc:
        if exc.code == "expired_token":
            return _points_flex_action_response(
                "That delete button has expired. Run `@Roo delete my flex` again."
            )
        return _points_flex_action_response(
            "I couldn't verify that delete request. Run `@Roo delete my flex` again."
        )

    if str(verified_user_id or "") != deletion.slack_user_id:
        return _points_flex_action_response(
            "Only the member who shared this flex can delete it.",
            replace_original=False,
        )
    if str(verified_channel_id or "") != deletion.interaction_channel_id:
        return _points_flex_action_response(
            "This delete button only works in the conversation where it was requested.",
            replace_original=False,
        )

    store = get_points_flex_store(settings.SLACK_RECEIPTS_DB_PATH)
    owner = f"roo-flex-delete-{uuid4()}"
    try:
        claim = store.claim_delete(deletion, owner=owner)
    except Exception as exc:
        print(
            "Points flex delete state failed "
            f"exc_type={exc.__class__.__name__}"
        )
        return _points_flex_action_response(
            "I couldn't safely delete that flex. Nothing was changed; try again in a moment.",
            replace_original=False,
        )

    state = claim.get("state")
    if state == "deleted":
        return _points_flex_action_response("That Roo Points flex was already deleted.")
    if state == "deleting":
        return _points_flex_action_response(
            "That Roo Points flex is already being deleted.",
            replace_original=False,
        )
    if state in {"not_found", "unavailable"}:
        return _points_flex_action_response(
            "I couldn't find that active Roo Points flex. It may already be gone."
        )
    if state != "claimed":
        return _points_flex_action_response(
            "I couldn't safely verify that flex, so nothing was deleted."
        )

    record = claim.get("record") or {}
    # The Slack target comes only from the ownership-checked store record. It
    # is intentionally absent from the signed button value.
    stored_message_ts = str(record.get("message_ts") or "").strip()
    slack_response = None
    slack_exc = None
    try:
        slack_response = delete_message(
            channel=deletion.channel_id,
            message_ts=stored_message_ts,
        )
        deleted = bool(slack_response and slack_response.get("ok"))
    except Exception as exc:
        slack_exc = exc
        deleted = False
    error_code = _points_flex_slack_error_code(slack_response, slack_exc)
    already_missing = error_code == "message_not_found"

    if deleted or already_missing:
        try:
            store.mark_deleted(deletion.request_id, owner=owner)
        except Exception as exc:
            # A stale delete lease can safely retry: Slack returns
            # message_not_found, which finalises the same record.
            print(
                "Points flex deleted-state persistence failed "
                f"exc_type={exc.__class__.__name__}"
            )
            return _points_flex_action_response(
                "The flex is gone from Slack, but I couldn't finish recording it. "
                "You can safely try the same delete button again.",
                replace_original=False,
            )
        if already_missing:
            return _points_flex_action_response(
                "That Roo Points flex was already gone, so I marked it deleted."
            )
        return _points_flex_action_response("Deleted your Roo Points flex.")

    try:
        store.release_delete(
            deletion.request_id,
            owner=owner,
            error_code=error_code,
        )
    except Exception as exc:
        print(
            "Points flex delete release failed "
            f"exc_type={exc.__class__.__name__}"
        )
    return _points_flex_action_response(
        "I couldn't delete that flex from Slack. Nothing else was changed; try the button again.",
        replace_original=False,
    )


@dataclass(frozen=True)
class _ContentFactoryActionContext:
    msg_channel: Optional[str]
    msg_ts: Optional[str]
    reply_channel: Optional[str]
    reply_thread_ts: Optional[str]
    requested_by_slack_user_id: str
    effective_slack_user_id: str
    identity: ResolvedContentFactoryIdentity
    identity_revision: int = 0


def _content_factory_action_generation(
    action_context: _ContentFactoryActionContext,
) -> dict[str, Any]:
    return {
        "requested_by_slack_user_id": action_context.requested_by_slack_user_id,
        "effective_slack_user_id": action_context.effective_slack_user_id,
        "identity_revision": action_context.identity_revision,
    }


def _saved_content_factory_generation(
    channel_id: Optional[str], thread_ts: Optional[str],
) -> Optional[dict[str, Any]]:
    saved = _content_factory_thread_context(channel_id, thread_ts)
    if not saved:
        return None
    return {
        "requested_by_slack_user_id": saved.get("requested_by_slack_user_id"),
        "effective_slack_user_id": saved.get("effective_slack_user_id"),
        "identity_revision": saved.get("identity_revision"),
    }


def _content_factory_generation_is_current(
    channel_id: Optional[str],
    thread_ts: Optional[str],
    expected_generation: Optional[dict[str, Any]],
) -> bool:
    if not channel_id or not thread_ts or not isinstance(expected_generation, dict):
        return False
    requester = expected_generation.get("requested_by_slack_user_id")
    effective = expected_generation.get("effective_slack_user_id")
    revision = expected_generation.get("identity_revision")
    if not requester or not effective or type(revision) is not int or revision < 0:
        return False
    current = _content_factory_thread_context(channel_id, thread_ts)
    return bool(current) and all(
        current.get(key) == expected_generation.get(key)
        for key in (
            "requested_by_slack_user_id", "effective_slack_user_id", "identity_revision",
        )
    )


def _content_factory_thread_context(
    channel_id: Optional[str],
    thread_ts: Optional[str],
) -> Optional[dict[str, Any]]:
    if not channel_id or not thread_ts:
        return None
    try:
        thread_context = get_agent().get_thread_context(channel_id, thread_ts) or {}
    except Exception:
        return None
    return thread_context if isinstance(thread_context, dict) else None


def _content_factory_declared_action_params() -> set[str]:
    """Return Content Factory parameters declared by its loaded action schema."""
    agent = get_agent()
    skill = next(
        (item for item in getattr(agent, "skills", []) if item.name == "content-factory"),
        None,
    )
    if skill is None or not skill.action_names():
        raise ValueError("Content Factory action schema is unavailable")
    return {
        name
        for action in skill.actions
        for name in (action.get("params") or {})
    }


def _resolve_content_factory_action_context(
    *,
    payload: dict[str, Any],
    value_data: Optional[dict[str, Any]],
    acting_slack_user_id: Optional[str],
    denial_text: str,
    stale_action_text: str = CONTENT_FACTORY_STALE_ACTION_TEXT,
    require_source_message_context: bool = False,
    require_identity_revision: bool = False,
    claim_prerequisite: bool = False,
) -> tuple[Optional[_ContentFactoryActionContext], Optional[JSONResponse]]:
    message = payload.get("message", {})
    msg_channel = payload.get("channel", {}).get("id")
    msg_ts = message.get("ts")
    resolved_value_data = value_data if isinstance(value_data, dict) else {}
    reply_channel = resolved_value_data.get("channel_id") or msg_channel
    reply_thread_ts = (
        resolved_value_data.get("thread_ts")
        or message.get("thread_ts")
        or msg_ts
    )
    require_identity_revision = require_identity_revision or "prerequisite_card_id" in resolved_value_data
    if require_source_message_context or require_identity_revision:
        try:
            reply_channel, reply_thread_ts = resolve_content_factory_callback_location(
                value_data=resolved_value_data,
                channel_id=msg_channel,
                thread_ts=message.get("thread_ts") or msg_ts,
            )
        except ContentFactoryIdentityResolutionError as exc:
            return None, _content_factory_action_denied_response(str(exc))
        if not acting_slack_user_id:
            return None, _content_factory_action_denied_response(stale_action_text)
    thread_context = _content_factory_thread_context(
        reply_channel or msg_channel,
        reply_thread_ts,
    )
    if require_identity_revision and "identity_revision" not in resolved_value_data:
        return None, _content_factory_action_denied_response(stale_action_text)
    if require_identity_revision:
        card_id = resolved_value_data.get("prerequisite_card_id")
        if not isinstance(card_id, str) or not card_id or not thread_context or card_id != thread_context.get("prerequisite_card_id"):
            return None, _content_factory_action_denied_response(stale_action_text)
    if "identity_revision" in resolved_value_data:
        callback_revision = resolved_value_data.get("identity_revision")
        if (
            type(callback_revision) is not int
            or not thread_context
            or callback_revision != thread_context.get("identity_revision")
        ):
            return None, _content_factory_action_denied_response(stale_action_text)

    try:
        identity = resolve_content_factory_action_identity(
            value_data=resolved_value_data,
            thread_context=thread_context,
        )
    except ContentFactoryIdentityResolutionError as exc:
        return None, _content_factory_action_denied_response(
            str(exc) or stale_action_text
        )

    if require_source_message_context and identity.is_delegated and identity.source != "thread_context":
        return None, _content_factory_action_denied_response(stale_action_text)

    owner_error = _enforce_content_factory_action_owner(
        acting_slack_user_id=acting_slack_user_id,
        requested_by_slack_user_id=identity.requested_by_slack_user_id,
        denial_text=denial_text,
    )
    if owner_error is not None:
        return None, owner_error

    if claim_prerequisite and require_identity_revision:
        if not get_agent().claim_content_factory_prerequisite(reply_channel, reply_thread_ts, card_id):
            return None, _content_factory_action_denied_response(stale_action_text)

    return (
        _ContentFactoryActionContext(
            msg_channel=msg_channel,
            msg_ts=msg_ts,
            reply_channel=reply_channel,
            reply_thread_ts=reply_thread_ts,
            requested_by_slack_user_id=identity.requested_by_slack_user_id,
            effective_slack_user_id=identity.effective_slack_user_id,
            identity=identity,
            identity_revision=int((thread_context or {}).get("identity_revision", 0)),
        ),
        None,
    )


def _enforce_content_factory_action_owner(
    *,
    acting_slack_user_id: Optional[str],
    requested_by_slack_user_id: Optional[str],
    denial_text: str,
) -> Optional[JSONResponse]:
    if (
        requested_by_slack_user_id
        and acting_slack_user_id
        and acting_slack_user_id != requested_by_slack_user_id
    ):
        return _content_factory_action_denied_response(denial_text)
    return None


def _content_factory_delegated_backend_kwargs(
    requested_by_slack_user_id: Optional[str],
    effective_slack_user_id: Optional[str],
) -> dict[str, str]:
    if _is_delegated_content_factory_request(
        requested_by_slack_user_id,
        effective_slack_user_id,
    ):
        return {
            "requested_by_slack_user_id": str(requested_by_slack_user_id or "").strip()
        }
    return {}


def _remember_pending_intent(
    slack_user_id: Optional[str],
    domain: Optional[str],
    *,
    effective_slack_user_id: Optional[str] = None,
    intent_data: Optional[dict[str, Any]] = None,
    channel_id: Optional[str] = None,
    thread_ts: Optional[str] = None,
    wait_for: str,
    job_id: Optional[str] = None,
    clear_job_id: bool = False,
) -> Optional[dict[str, Any]]:
    _prune_pending_intents()
    requested_by_slack_user_id = str(slack_user_id or "").strip() or None
    effective_slack_user_id = (
        str(effective_slack_user_id or "").strip() or requested_by_slack_user_id
    )
    intent_key = _pending_intent_identity_key(
        requested_by_slack_user_id,
        effective_slack_user_id,
        domain,
    )
    if not intent_key:
        return None

    existing = _pending_intents.get(intent_key, {})
    previous_job_id = existing.get("job_id")
    if job_id and (
        job_id in _retired_prerequisite_jobs
        or _pending_intents_by_job.get(job_id, intent_key) != intent_key
    ):
        return None
    if (previous_job_id and (job_id or clear_job_id) and previous_job_id != job_id
            and _pending_intents_by_job.get(previous_job_id) == intent_key):
        _retire_prerequisite_job(previous_job_id)

    now = time.time()
    # A new request must not inherit a previous article's topic or request ID.
    # Stage transitions pass the complete previous intent explicitly.
    pending = {} if clear_job_id or (job_id and job_id != previous_job_id) else dict(existing)
    if intent_data:
        pending.update(intent_data)
    # Approval may consume the scan intent before requeueing it as a scaffold.
    # Its scan button cannot identify the next stage.
    if pending.get("wait_for") and pending["wait_for"] != wait_for:
        pending.pop("prerequisite_card_id", None)
    if channel_id is not None:
        pending["channel_id"] = channel_id
    if thread_ts is not None:
        pending["thread_ts"] = thread_ts
    pending["requested_by_slack_user_id"] = requested_by_slack_user_id
    pending["effective_slack_user_id"] = effective_slack_user_id
    pending["wait_for"] = wait_for
    pending["created_at"] = pending.get("created_at", now)
    pending["updated_at"] = now
    pending["expires_at"] = now + PENDING_INTENT_TTL_SECONDS
    if job_id:
        pending["job_id"] = job_id
        _pending_intents_by_job[job_id] = intent_key
    elif clear_job_id:
        pending.pop("job_id", None)

    _pending_intents[intent_key] = pending
    return pending


def _get_pending_intent(
    slack_user_id: Optional[str],
    domain: Optional[str],
    *,
    effective_slack_user_id: Optional[str] = None,
    job_id: Optional[str] = None,
    wait_for: Optional[str] = None,
    consume: bool = False,
) -> Optional[dict[str, Any]]:
    _prune_pending_intents()

    intent_key = _pending_intent_identity_key(
        str(slack_user_id or "").strip() or None,
        str(effective_slack_user_id or "").strip() or None,
        domain,
    )
    if not intent_key:
        return None
    pending = _pending_intents.get(intent_key)
    if not pending:
        return None
    if job_id:
        # Job lookup is a consistency check, never a substitute for the
        # requester, effective user and domain. Legacy intents can lack a job.
        indexed = _pending_intents_by_job.get(job_id)
        if indexed is not None and indexed != intent_key:
            return None
        if pending.get("job_id") and pending["job_id"] != job_id:
            return None
    if wait_for and pending.get("wait_for") != wait_for:
        return None
    return _pop_pending_intent_by_key(intent_key) if consume else pending


def _consume_scan_decision(
    context: _ContentFactoryActionContext, domain: str, previous: Optional[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Consume only the scan that was pending before the backend decision."""
    if previous is None:
        return None
    _prune_pending_intents()
    if context.identity_revision and not _content_factory_generation_is_current(
        context.reply_channel, context.reply_thread_ts, _content_factory_action_generation(context),
    ):
        return None
    key = _pending_intent_identity_key(
        context.requested_by_slack_user_id, context.effective_slack_user_id, domain,
    )
    if _pending_intents.get(key) is not previous:
        return None
    return _pop_pending_intent_by_key(key)


def _matches_pending_callback(
    payload: dict, event_type: str, requester: Optional[str], effective: Optional[str],
) -> bool:
    """Check correlation before any thread write, notification or continuation."""
    stage = payload.get("stage") if event_type == "generation_failed" else event_type.split("_")[0]
    if stage not in ("scan", "scaffold"):
        return True
    job = _extract_job_id(payload)
    pending = _get_pending_intent(requester, payload.get("domain"), effective_slack_user_id=effective)
    if job in _retired_prerequisite_jobs:
        return False
    if not pending:
        # A standalone operation may have no continuation. A job indexed to
        # another requester or domain cannot be treated as standalone.
        return job not in _pending_intents_by_job
    if pending["wait_for"] != f"{stage}_complete":
        return False
    if pending.get("job_id") and pending["job_id"] != job:
        return False
    if job in _pending_intents_by_job and _pending_intents.get(_pending_intents_by_job[job]) is not pending:
        return False
    for key in ("channel_id", "thread_ts"):
        if pending.get(key) and payload.get(key) and pending[key] != payload[key]:
            return False
    if pending.get("prerequisite_card_id"):
        current = _content_factory_thread_context(pending.get("channel_id"), pending.get("thread_ts"))
        return bool(current and current.get("prerequisite_card_id") == pending["prerequisite_card_id"])
    return True


def _extract_job_id(payload: Optional[dict[str, Any]]) -> Optional[str]:
    if not isinstance(payload, dict):
        return None

    for key in ("job_id", "run_id"):
        value = payload.get(key)
        if value:
            return str(value)

    nested_data = payload.get("data")
    if isinstance(nested_data, dict):
        nested_job_id = _extract_job_id(nested_data)
        if nested_job_id:
            return nested_job_id

    nested_job = payload.get("job")
    if isinstance(nested_job, dict):
        nested_job_id = _extract_job_id(nested_job)
        if nested_job_id:
            return nested_job_id

    return None


async def _watch_content_factory_quiet_run(job_id: str) -> None:
    from .clients.mlai_backend import MLAIBackendClient

    settings = get_settings()
    client = MLAIBackendClient(
        base_url=settings.MLAI_BACKEND_URL,
        api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY,
    )
    consecutive_failures = 0

    while True:
        await asyncio.sleep(CONTENT_FACTORY_WATCHDOG_POLL_SECONDS)
        try:
            status_data = await client.check_generation_status(job_id)
            consecutive_failures = 0
            status_value = str(status_data.get("status") or "").strip().lower()
            if status_value in {"blocked", "blocked_verification"}:
                print(
                    "⏸️ Quiet-run watchdog stopping "
                    f"job_id={job_id} status={status_value} "
                    f"step={status_data.get('current_step') or status_data.get('blocked_step') or ''} "
                    f"error_code={status_data.get('error_code') or ''}"
                )
                return
            if not status_value or status_value in CONTENT_FACTORY_WATCHDOG_STOP_STATUSES:
                return
            await client.maybe_send_content_still_working(
                job_id,
                request_source=CONTENT_FACTORY_REQUEST_SOURCE,
            )
        except Exception as exc:
            consecutive_failures += 1
            print(f"⚠️ Quiet-run watchdog failed for {job_id} ({consecutive_failures}/5): {exc}")
            if consecutive_failures >= 5:
                return


async def _maybe_attach_content_factory_progress(
    result_data: Any,
    post_response: Optional[dict],
    *,
    channel_id: Optional[str],
    thread_ts: Optional[str],
    expected_generation: Optional[dict[str, Any]],
) -> None:
    if not isinstance(result_data, dict):
        return

    job_id = str(result_data.get("content_factory_progress_job_id") or "").strip()
    if not job_id:
        return

    message_ts = str((post_response or {}).get("ts") or "").strip()
    if not message_ts:
        return

    workflow = str(
        result_data.get("content_factory_workflow")
        or result_data.get("content_factory_watchdog_mode")
        or ""
    ).strip() or None
    domain = str(result_data.get("content_factory_domain") or "").strip() or None
    from .clients.mlai_backend import MLAIBackendClient

    settings = get_settings()
    client = MLAIBackendClient(
        base_url=settings.MLAI_BACKEND_URL,
        api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY,
    )
    try:
        await client.attach_content_progress_message(
            job_id,
            progress_message_ts=message_ts,
            slack_channel_id=channel_id,
            slack_thread_ts=thread_ts,
            slack_root_message_ts=thread_ts,
            request_source=CONTENT_FACTORY_REQUEST_SOURCE,
        )
    except Exception as exc:
        print(f"⚠️ Failed to attach progress message {message_ts} to job {job_id}: {exc}")
        return

    # Attaching the progress message is an external operation and may yield.
    # Only update thread routing/workflow state if the owner generation that
    # initiated this request is still current afterward.
    if isinstance(expected_generation, dict):
        get_agent().remember_thread_context_if_generation(
            channel_id,
            thread_ts,
            expected_generation=expected_generation,
            domain=domain,
            workflow=workflow or "write",
            active_job_id=job_id,
        )

    if result_data.get("content_factory_watchdog"):
        asyncio.create_task(_watch_content_factory_quiet_run(job_id))


def _price_confirmation_generation_matches(
    channel_id: str,
    thread_ts: str | None,
    expected_generation: Optional[dict[str, Any]],
) -> bool:
    if not channel_id or not thread_ts or not isinstance(expected_generation, dict):
        return False
    requester = expected_generation.get("requested_by_slack_user_id")
    effective = expected_generation.get("effective_slack_user_id")
    revision = expected_generation.get("identity_revision")
    if not requester or not effective or type(revision) is not int or revision < 1:
        return False
    current = _content_factory_thread_context(channel_id, thread_ts)
    return bool(current) and all(
        current.get(key) == expected_generation.get(key)
        for key in (
            "requested_by_slack_user_id", "effective_slack_user_id", "identity_revision",
        )
    )


def _show_article_price_confirmation(
    result: dict,
    *,
    channel_id: str,
    message_ts: str | None,
    thread_ts: str | None,
    expected_generation: Optional[dict[str, Any]] = None,
) -> bool:
    if result.get("status") != "awaiting_price_confirmation":
        return False
    if not channel_id:
        raise ValueError("An article price confirmation needs a conversation.")
    from .content_factory_pricing import (
        bind_confirmation_workflow_generation, confirmation_tokens,
        invalidate_confirmation,
    )
    tokens = confirmation_tokens(result.get("blocks") or [])
    workflow_thread = thread_ts or message_ts
    if tokens and not _price_confirmation_generation_matches(
        channel_id, workflow_thread, expected_generation,
    ):
        for token in tokens:
            invalidate_confirmation(token)
        raise ValueError("The article price quote belongs to a stale workflow generation.")
    try:
        if message_ts:
            from .slack_client import bind_article_price_message, get_slack_client
            response = get_slack_client().chat_update(
                channel=channel_id, ts=message_ts, text=result["message"], blocks=result["blocks"],
                parse="none", attachments=[],
            )
            bind_article_price_message(
                response, text=result["message"], blocks=result["blocks"], channel=channel_id,
                thread_ts=thread_ts, message_ts=message_ts,
            )
        else:
            post_message(
                channel_id, result["message"], thread_ts=thread_ts, blocks=result["blocks"],
            )
        if tokens:
            # Slack delivery is synchronous here, but the revision is checked
            # again at the binding boundary. A late card may remain visible;
            # its token is invalidated and cannot authorize any submission.
            if not _price_confirmation_generation_matches(
                channel_id, workflow_thread, expected_generation,
            ):
                raise ValueError("The article price quote belongs to a stale workflow generation.")
            bind_confirmation_workflow_generation(
                tokens,
                requested_by_slack_user_id=expected_generation["requested_by_slack_user_id"],
                effective_slack_user_id=expected_generation["effective_slack_user_id"],
                identity_revision=expected_generation["identity_revision"],
            )
    except Exception:
        for token in tokens:
            invalidate_confirmation(token)
        raise
    return True


async def _handle_article_price_confirmation(payload: dict, user_id: str) -> JSONResponse:
    from .content_factory_pricing import get_confirmation, invalidate_confirmation, verify_confirmation_content
    from .clients.mlai_backend import MLAIBackendClient
    from .slack_client import get_slack_client, read_article_price_message

    token = str(payload["actions"][0].get("value") or "")
    message = payload.get("message") or {}
    origin = {
        "workspace_id": (payload.get("team") or {}).get("id"),
        "channel_id": (payload.get("channel") or {}).get("id"),
        "message_ts": message.get("ts"),
        "thread_ts": message.get("thread_ts") or message.get("ts"),
    }
    container = payload.get("container") or {}
    if (
        (container.get("channel_id") and container["channel_id"] != origin["channel_id"])
        or (container.get("message_ts") and container["message_ts"] != origin["message_ts"])
        or (container.get("thread_ts") and container["thread_ts"] != origin["thread_ts"])
    ):
        return _content_factory_action_denied_response("Reopen the original article price confirmation message.")
    try:
        agent = get_agent()
        saved_workflow = agent.get_thread_context(origin["channel_id"], origin["thread_ts"])
        if not saved_workflow or not saved_workflow.get("requested_by_slack_user_id") or not saved_workflow.get("effective_slack_user_id"):
            raise ValueError("This article price confirmation has no current workflow owner.")
        workflow_context = {
            "requested_by_slack_user_id": saved_workflow["requested_by_slack_user_id"],
            "effective_slack_user_id": saved_workflow["effective_slack_user_id"],
            "identity_revision": saved_workflow.get("identity_revision"),
        }
        record = get_confirmation(
            token, user_id, workflow_context=workflow_context, **origin,
        )
        source_message = await asyncio.to_thread(read_article_price_message, record["origin"])
        record = verify_confirmation_content(
            token, user_id, clicked_message=message, source_message=source_message,
            workflow_context=workflow_context, **origin,
        )
    except ValueError as exc:
        return _content_factory_action_denied_response(str(exc))
    except Exception:
        return _content_factory_action_denied_response("I couldn't verify the original article price card. Please try again.")
    confirmed = record["payload"]
    channel = record["origin"]["channel_id"]
    message_ts = record["origin"]["message_ts"]
    thread_ts = record["origin"]["thread_ts"]
    settings = get_settings()
    client = MLAIBackendClient(base_url=settings.MLAI_BACKEND_URL, api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY)
    backend_response_received = False
    try:
        # The source-message read above yields to the event loop. Recheck the
        # trusted generation immediately before starting the backend request.
        current = get_agent().get_thread_context(channel, thread_ts)
        if not current or any(
            current.get(key) != workflow_context.get(key)
            for key in ("requested_by_slack_user_id", "effective_slack_user_id", "identity_revision")
        ):
            raise ValueError("This article price confirmation belongs to a stale workflow generation.")
        result = await client.submit_article_request(record["endpoint"], confirmed)
        backend_response_received = True
        if result.get("status") == "awaiting_price_confirmation":
            # The old click cannot authorize the refreshed price, even if this
            # card update fails and the user retries the old button.
            invalidate_confirmation(token)
            _show_article_price_confirmation(
                result, channel_id=channel, message_ts=message_ts, thread_ts=thread_ts,
                expected_generation=workflow_context,
            )
            return JSONResponse(status_code=200, content={})
        follow_up = _build_confirm_topic_follow_up(result, default_domain=confirmed.get("domain"))
        if follow_up.get("requires_delivery_mode"):
            blocks = _build_article_delivery_mode_blocks(
                domain=follow_up["domain"], job_id=follow_up["active_job_id"],
                recommended_delivery_mode=follow_up.get("recommended_delivery_mode"),
                requested_by_slack_user_id=user_id,
                effective_slack_user_id=confirmed["slack_user_id"],
                identity_revision=workflow_context["identity_revision"],
            )
            text = f"Choose delivery mode for {follow_up['domain']}"
        else:
            text = _build_confirm_follow_up_message(follow_up)
            if follow_up["status"] not in {"blocked", "blocked_verification", "auth_required", "completed"}:
                text = f"Article request accepted at the confirmed price of {confirmed['expected_cost_points']} Roo points."
            blocks = [{"type": "section", "text": {"type": "plain_text", "text": text}}]
        agent = get_agent()
        if not agent.remember_thread_context_if_generation(
            channel,
            thread_ts,
            expected_generation=workflow_context,
            domain=follow_up["domain"],
            workflow=(
                "awaiting_delivery_mode"
                if follow_up.get("requires_delivery_mode") else "write"
            ),
            active_job_id=follow_up.get("active_job_id"),
        ):
            # The backend response is real, but its initiating workflow is no
            # longer current. Never replace the newer thread card or make an
            # old job's follow-up actionable under the new owner's identity.
            invalidate_confirmation(token)
            return _stale_content_factory_follow_up_response(follow_up)

        try:
            slack_response = get_slack_client().chat_update(
                channel=channel, ts=message_ts, text=text, blocks=blocks,
            )
            if slack_response is None or (
                hasattr(slack_response, "get") and slack_response.get("ok") is False
            ):
                raise RuntimeError("Slack did not confirm the message update")
        except Exception:
            # Backend state is already recorded. Keep the same idempotent price
            # payload available for a safe UI retry; do not report rejection.
            print("⚠️ Article request response recorded; Slack confirmation update failed")
            return JSONResponse(status_code=200, content={
                "response_type": "ephemeral",
                "text": (
                    "The article request response was received, but Slack could not "
                    "refresh its confirmation message. Retrying uses the same confirmed request."
                ),
            })
        _maybe_schedule_content_factory_watchdog(follow_up.get("active_job_id"), follow_up["status"])
        # Keep the same confirmed payload for safe retries after ambiguous UI
        # delivery; the backend owns charge/provider idempotency.
        return JSONResponse(status_code=200, content={})
    except Exception:
        if backend_response_received:
            return JSONResponse(status_code=200, content={
                "response_type": "ephemeral",
                "text": (
                    "The backend returned a response, but Roo could not safely finish "
                    "updating this workflow. No follow-up action was issued; check the "
                    "existing request status before retrying."
                ),
            })
        return _content_factory_action_denied_response("I couldn't complete this article request. Retry this confirmation to keep the same request and price.")


async def _trigger_article_generation_from_pending(
    pending: dict[str, Any],
    *,
    requested_by_slack_user_id: str,
    effective_slack_user_id: str,
    domain: str,
    fallback_channel_id: Optional[str] = None,
    fallback_thread_ts: Optional[str] = None,
) -> bool:
    intent_channel = pending.get("channel_id") or fallback_channel_id
    intent_thread = pending.get("thread_ts") or fallback_thread_ts
    topic = pending.get("topic")
    include_decision_stage = not bool(topic)

    print(f"🔄 Auto-continuing: triggering article generation for {domain} (topic: {topic})")

    progress_message_ts = None
    if intent_channel:
        topic_note = f" for *{topic}*" if topic else ""
        summary_text = (
            f"Articles directory is ready. Starting article generation{topic_note}. I'll keep this message updated."
            if topic
            else "Articles directory is ready. Starting discovery to find the best article opportunity. I'll keep this message updated."
        )
        response = post_message(
            channel=intent_channel,
            thread_ts=intent_thread,
            text=f"Starting Content Factory for {domain}",
            blocks=build_live_status_blocks(
                domain,
                summary_text=summary_text,
                include_decision_stage=include_decision_stage,
                current_stage="preparing",
            ),
        )
        progress_message_ts = str((response or {}).get("ts") or "").strip() or None

    _remember_content_thread_context(
        intent_channel,
        intent_thread,
        domain,
        "research" if include_decision_stage else "write",
        requested_by_slack_user_id=requested_by_slack_user_id,
        effective_slack_user_id=effective_slack_user_id,
    )
    price_workflow_generation = _saved_content_factory_generation(
        intent_channel, intent_thread,
    )

    from .clients.mlai_backend import MLAIBackendClient
    from .slack_client import get_user_info
    settings = get_settings()
    backend_client = MLAIBackendClient(
        base_url=settings.MLAI_BACKEND_URL,
        api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
    )
    try:
        slack_info = get_user_info(requested_by_slack_user_id)
        real_name = str(slack_info.get("real_name") or "").strip()
        name_parts = real_name.split(" ", 1) if real_name else []
        delegated_backend_kwargs = _content_factory_delegated_backend_kwargs(
            requested_by_slack_user_id,
            effective_slack_user_id,
        )
        result = await backend_client.trigger_article_generation(
            slack_user_id=effective_slack_user_id,
            domain=domain,
            topic=topic,
            target_keyword=pending.get("target_keyword"),
            slack_channel_id=intent_channel,
            slack_thread_ts=intent_thread,
            progress_message_ts=progress_message_ts,
            client_request_id=pending.get("client_request_id"),
            request_source=CONTENT_FACTORY_REQUEST_SOURCE,
            user_email=str(slack_info.get("email") or "").strip().lower() or None,
            user_first_name=name_parts[0] if name_parts else None,
            user_last_name=name_parts[1] if len(name_parts) > 1 else None,
            user_avatar_url=str(slack_info.get("image_192") or "").strip() or None,
            **delegated_backend_kwargs,
        )
        if _show_article_price_confirmation(
            result, channel_id=intent_channel, message_ts=progress_message_ts,
            thread_ts=intent_thread, expected_generation=price_workflow_generation,
        ):
            return True
        print(f"✅ Auto-generation triggered for {domain}")
        if result.get("job_id") or result.get("run_id"):
            job_id = result.get("job_id") or result.get("run_id")
            if intent_channel and intent_thread and not get_agent().remember_thread_context_if_generation(
                intent_channel,
                intent_thread,
                expected_generation=price_workflow_generation,
                domain=domain,
                workflow="research" if include_decision_stage else "write",
                active_job_id=job_id,
            ):
                print("⚠️ Article job started for an earlier workflow; current thread state was preserved")
                return True
            asyncio.create_task(_watch_content_factory_quiet_run(job_id))
        return True
    except Exception as e:
        print(f"❌ Auto-generation failed: {e}")
        if intent_channel:
            post_message(
                channel=intent_channel,
                thread_ts=intent_thread,
                text=f"❌ Error starting article generation: {e}"
            )
        return False


def _remember_content_thread_context(
    channel_id: str | None,
    thread_ts: str | None,
    domain: str | None,
    workflow: str,
    *,
    active_job_id: str | None = None,
    requested_by_slack_user_id: str | None = None,
    effective_slack_user_id: str | None = None,
) -> None:
    """Keep content-factory as the active skill for follow-ups in this thread."""
    if not channel_id or not thread_ts:
        return

    try:
        context_kwargs: dict[str, Any] = {
            "domain": domain,
            "workflow": workflow,
            "active_job_id": active_job_id,
        }
        if requested_by_slack_user_id is not None:
            context_kwargs["requested_by_slack_user_id"] = requested_by_slack_user_id
        if effective_slack_user_id is not None:
            context_kwargs["effective_slack_user_id"] = effective_slack_user_id
        get_agent().remember_thread_context(
            "content-factory",
            channel_id,
            thread_ts,
            **context_kwargs,
        )
    except Exception as e:
        print(f"⚠️ Failed to persist content thread context: {e}")


def _build_article_delivery_mode_blocks(
    *,
    domain: str,
    job_id: str,
    topic: Optional[str] = None,
    recommended_delivery_mode: Optional[str] = None,
    requested_by_slack_user_id: Optional[str] = None,
    effective_slack_user_id: Optional[str] = None,
    identity_revision: Optional[int] = None,
) -> list[dict]:
    topic_line = f"*Topic:* {topic}\n" if topic else ""
    recommended_line = ""
    if recommended_delivery_mode == "content_only":
        recommended_line = "\n_Recommended right now: content-only._"
    elif recommended_delivery_mode == "publish_code":
        recommended_line = "\n_Recommended right now: publish via code._"

    buttons = [
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Content Only", "emoji": True},
            "value": json.dumps(
                _content_factory_identity_payload(
                    requested_by_slack_user_id=requested_by_slack_user_id,
                    effective_slack_user_id=effective_slack_user_id,
                    **({"identity_revision": identity_revision} if identity_revision is not None else {}),
                    job_id=job_id,
                    domain=domain,
                    delivery_mode="content_only",
                )
            ),
            "action_id": "select_article_delivery_mode",
        },
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Publish Via Code", "emoji": True},
            "value": json.dumps(
                _content_factory_identity_payload(
                    requested_by_slack_user_id=requested_by_slack_user_id,
                    effective_slack_user_id=effective_slack_user_id,
                    **({"identity_revision": identity_revision} if identity_revision is not None else {}),
                    job_id=job_id,
                    domain=domain,
                    delivery_mode="publish_code",
                )
            ),
            "action_id": "select_article_delivery_mode",
        },
    ]
    if recommended_delivery_mode == "publish_code":
        buttons[1]["style"] = "primary"
    else:
        buttons[0]["style"] = "primary"

    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"Choose how you want me to deliver the article for *{domain}*.\n\n"
                    f"{topic_line}"
                    "• *Content-only*: research and write the article for manual upload.\n"
                    "• *Publish via code*: continue through the repo/PR flow."
                    f"{recommended_line}"
                ),
            },
        },
        {
            "type": "actions",
            "block_id": "article_delivery_mode_actions",
            "elements": buttons,
        },
    ]


def _build_confirm_topic_follow_up(
    result: Any,
    *,
    default_domain: Optional[str] = None,
) -> dict[str, Any]:
    if not isinstance(result, dict):
        result = {}

    cf_response = result.get("cf_response")
    if not isinstance(cf_response, dict):
        cf_response = {}

    top_level_status = str(result.get("status") or "").strip().lower()
    callback_status = str(cf_response.get("status") or "").strip().lower()
    requires_delivery_mode = "awaiting_delivery_mode" in {top_level_status, callback_status}
    if requires_delivery_mode:
        status_value = "awaiting_delivery_mode"
    elif callback_status in {"blocked", "blocked_verification", "auth_required"}:
        status_value = callback_status
    else:
        status_value = top_level_status or callback_status
    active_job_id = _extract_job_id(result) or _extract_job_id(cf_response)
    domain = str(result.get("domain") or cf_response.get("domain") or default_domain or "this domain").strip() or "this domain"

    return {
        "status": status_value,
        "active_job_id": active_job_id,
        "domain": domain,
        "message": (
            result.get("message")
            or result.get("error")
            or cf_response.get("message")
            or cf_response.get("error")
        ),
        "error_code": (
            result.get("error_code")
            or cf_response.get("error_code")
        ),
        "auth_url": (
            result.get("auth_url")
            or cf_response.get("auth_url")
        ),
        "recommended_delivery_mode": (
            result.get("recommended_delivery_mode")
            or cf_response.get("recommended_delivery_mode")
        ),
        "requires_delivery_mode": bool(active_job_id and requires_delivery_mode),
    }


def _maybe_schedule_content_factory_watchdog(active_job_id: Optional[str], status_value: str) -> None:
    if not active_job_id:
        return
    if status_value and status_value in CONTENT_FACTORY_WATCHDOG_STOP_STATUSES:
        return
    asyncio.create_task(_watch_content_factory_quiet_run(active_job_id))


def _stale_content_factory_follow_up_response(follow_up: dict[str, Any]) -> JSONResponse:
    if follow_up.get("requires_delivery_mode"):
        status_text = (
            "The earlier article request was accepted and is waiting for delivery details."
        )
    else:
        status_text = _build_confirm_follow_up_message(follow_up)
    return JSONResponse(status_code=200, content={
        "response_type": "ephemeral",
        "text": (
            f"{status_text} This result belongs to an earlier workflow; the newer "
            "workflow remains active, and no follow-up buttons were issued."
        ),
    })


def _confirm_topic_json_response(
    keyword: str,
    follow_up: dict[str, Any],
    *,
    requested_by_slack_user_id: Optional[str] = None,
    effective_slack_user_id: Optional[str] = None,
    channel_id: Optional[str] = None,
    thread_ts: Optional[str] = None,
    expected_generation: Optional[dict[str, Any]] = None,
) -> JSONResponse:
    if expected_generation is not None and not _content_factory_generation_is_current(
        channel_id, thread_ts, expected_generation,
    ):
        return _stale_content_factory_follow_up_response(follow_up)
    if follow_up.get("requires_delivery_mode"):
        return JSONResponse(status_code=200, content={
            "response_type": "ephemeral",
            "replace_original": True,
            "text": f"Choose delivery mode for {keyword}",
            "blocks": _build_article_delivery_mode_blocks(
                domain=follow_up["domain"],
                job_id=follow_up["active_job_id"],
                topic=keyword,
                recommended_delivery_mode=follow_up.get("recommended_delivery_mode"),
                requested_by_slack_user_id=requested_by_slack_user_id,
                effective_slack_user_id=effective_slack_user_id,
                identity_revision=(expected_generation or {}).get("identity_revision"),
            ),
        })

    status_value = str(follow_up.get("status") or "").strip().lower()
    if status_value in {"blocked", "blocked_verification"}:
        message = str(
            follow_up.get("message")
            or "This article run is blocked right now. Roo will retry when the dependency path recovers."
        ).strip()
        return JSONResponse(status_code=200, content={
            "response_type": "ephemeral",
            "replace_original": True,
            "text": f"⏸️ {message}",
            "blocks": [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"⏸️ {message}",
                    },
                }
            ],
        })

    if status_value == "auth_required":
        if _is_delegated_content_factory_request(
            requested_by_slack_user_id,
            effective_slack_user_id,
        ):
            message = _delegated_content_factory_auth_error_text(
                effective_slack_user_id=effective_slack_user_id,
                domain=follow_up.get("domain"),
            )
            block_text = message
        else:
            message = str(
                follow_up.get("message")
                or "GitHub authentication is required before Roo can continue this article."
            ).strip()
            auth_url = str(follow_up.get("auth_url") or "").strip()
            block_text = f"🔐 {message}"
            if auth_url:
                block_text = f"{block_text}\n<{auth_url}|Reconnect GitHub>"
        return JSONResponse(status_code=200, content={
            "response_type": "ephemeral",
            "replace_original": True,
            "text": f"🔐 {message}",
            "blocks": [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": block_text,
                    },
                }
            ],
        })

    _maybe_schedule_content_factory_watchdog(
        follow_up.get("active_job_id"),
        status_value,
    )
    return JSONResponse(status_code=200, content={
        "response_type": "ephemeral",
        "replace_original": True,
        "text": f"⏳ Queued generation for `{keyword}`. No additional Roo points will be charged for this confirmation.",
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"⏳ Queued generation for `{keyword}`.\n_No additional Roo points will be charged for topic confirmation._"
                }
            }
        ]
    })


async def _resolve_confirm_follow_up_after_failure(
    client: Any,
    *,
    slack_user_id: str,
    slack_channel_id: Optional[str],
    slack_thread_ts: Optional[str],
    domain: Optional[str],
    job_id: str,
    requested_by_slack_user_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    resolved_channel_id = str(slack_channel_id or "").strip()
    resolved_thread_ts = str(slack_thread_ts or "").strip()
    resolved_domain = str(domain or "").strip() or None

    if resolved_channel_id and resolved_thread_ts:
        try:
            delegated_backend_kwargs = _content_factory_delegated_backend_kwargs(
                requested_by_slack_user_id,
                slack_user_id,
            )
            resolution = await client.resolve_content_thread(
                slack_user_id=slack_user_id,
                slack_channel_id=resolved_channel_id,
                slack_thread_ts=resolved_thread_ts,
                requested_action="confirm_topic",
                domain=resolved_domain,
                job_id=job_id,
                **delegated_backend_kwargs,
            )
        except Exception as exc:
            print(f"⚠️ Failed to resolve confirm thread after error for {job_id}: {exc!r}")
        else:
            follow_up = _build_confirm_topic_follow_up(
                resolution,
                default_domain=resolved_domain,
            )
            if str(follow_up.get("status") or "").strip().lower() in {
                "queued",
                "generating",
                "awaiting_delivery_mode",
                "blocked",
                "blocked_verification",
                "auth_required",
                "completed",
            }:
                return follow_up

    try:
        status_result = await client.check_generation_status(job_id)
    except Exception as exc:
        print(f"⚠️ Failed to load confirm status after error for {job_id}: {exc!r}")
        return None

    follow_up = _build_confirm_topic_follow_up(
        status_result,
        default_domain=resolved_domain,
    )
    if str(follow_up.get("status") or "").strip().lower() in {
        "queued",
        "generating",
        "awaiting_delivery_mode",
        "blocked",
        "blocked_verification",
        "auth_required",
        "completed",
    }:
        return follow_up
    return None


def _build_confirm_follow_up_message(follow_up: dict[str, Any]) -> str:
    status_value = str(follow_up.get("status") or "").strip().lower()
    if status_value in {"blocked", "blocked_verification"}:
        return str(
            follow_up.get("message")
            or "⏸️ Article generation is blocked right now. Roo will resume when the dependency path recovers."
        ).strip()
    if status_value == "auth_required":
        return str(
            follow_up.get("message")
            or "🔐 GitHub authentication is required before Roo can continue this article."
        ).strip()
    if status_value == "completed":
        return "✅ This article run is already complete."
    return "✅ Generating article. No additional Roo points will be charged for this confirmation."


def _build_jobs_status_url(base_api_url: str, status_url: Optional[str]) -> Optional[str]:
    cleaned_status_url = str(status_url or "").strip()
    if not cleaned_status_url:
        return None
    if cleaned_status_url.startswith("http://") or cleaned_status_url.startswith("https://"):
        return cleaned_status_url
    if cleaned_status_url.startswith("/"):
        parsed_base = urlparse(base_api_url)
        if parsed_base.scheme and parsed_base.netloc:
            return f"{parsed_base.scheme}://{parsed_base.netloc}{cleaned_status_url}"
    return urljoin(base_api_url.rstrip("/") + "/", cleaned_status_url.lstrip("/"))


def _build_jobs_trigger_payload(settings: Settings) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "collect_live": settings.JOBS_COLLECT_LIVE,
        "post_to_slack": settings.JOBS_POST_TO_SLACK,
        "post_to_notion": settings.JOBS_POST_TO_NOTION,
        "max_pages": settings.JOBS_MAX_PAGES,
        "per_keyword_limit": settings.JOBS_PER_KEYWORD_LIMIT,
    }
    if settings.JOBS_SLACK_CHANNEL:
        payload["slack_channel"] = settings.JOBS_SLACK_CHANNEL
    return payload


def _make_mlai_backend_client():
    from .clients.mlai_backend import MLAIBackendClient

    settings = get_settings()
    return MLAIBackendClient(
        base_url=settings.MLAI_BACKEND_URL,
        api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY,
        internal_api_key=settings.INTERNAL_API_KEY or settings.ROO_API_KEY or settings.MLAI_API_KEY,
    )


def _validate_jobs_trigger_settings(settings: Settings) -> None:
    if not settings.JOBS_API_URL:
        raise ValueError("JOBS_API_URL must be configured for Roo jobs triggers")
    parsed = urlparse(settings.JOBS_API_URL)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("JOBS_API_URL must be a valid http(s) URL for Roo jobs triggers")
    if not settings.JOBS_TRIGGER_TOKEN or not settings.JOBS_TRIGGER_TOKEN.strip():
        raise ValueError("JOBS_TRIGGER_TOKEN must be configured for Roo jobs triggers")


def _validate_jobs_scheduler_settings(settings: Settings) -> None:
    _validate_jobs_trigger_settings(settings)
    if not 0 <= settings.JOBS_SCHEDULE_HOUR <= 23:
        raise ValueError("JOBS_SCHEDULE_HOUR must be between 0 and 23")
    if not 0 <= settings.JOBS_SCHEDULE_MINUTE <= 59:
        raise ValueError("JOBS_SCHEDULE_MINUTE must be between 0 and 59")
    if settings.JOBS_RETRY_ATTEMPTS < 1:
        raise ValueError("JOBS_RETRY_ATTEMPTS must be at least 1")
    if settings.JOBS_RETRY_DELAY_SECONDS < 1:
        raise ValueError("JOBS_RETRY_DELAY_SECONDS must be at least 1")
    if settings.JOBS_FAILURE_STOP_AFTER_DAYS < 1:
        raise ValueError("JOBS_FAILURE_STOP_AFTER_DAYS must be at least 1")
    if settings.JOBS_POST_TO_SLACK and not settings.JOBS_SLACK_CHANNEL:
        print("Warning: JOBS_POST_TO_SLACK is enabled but JOBS_SLACK_CHANNEL is not set; backend default channel will be used")


async def _trigger_jobs_daily_run_request() -> dict[str, Any]:
    settings = get_settings()
    _validate_jobs_trigger_settings(settings)
    url = settings.JOBS_API_URL.rstrip("/") + "/jobs/daily-run"
    headers: dict[str, str] = {}
    if settings.JOBS_TRIGGER_TOKEN:
        headers["X-API-Key"] = settings.JOBS_TRIGGER_TOKEN

    payload = _build_jobs_trigger_payload(settings)

    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(url, json=payload, headers=headers)
        response.raise_for_status()
        return response.json()


async def _trigger_jobs_daily_run() -> bool:
    settings = get_settings()
    try:
        data = await _trigger_jobs_daily_run_request()
        print(
            "Jobs scheduler triggered daily run "
            f"run_id={data.get('run_id')} status={data.get('status')} "
            f"status_url={_build_jobs_status_url(settings.JOBS_API_URL, data.get('status_url'))}"
        )
        return True
    except Exception as exc:
        print(f"Jobs scheduler trigger failed: {exc}")
        return False


async def _maybe_handle_manual_jobs_trigger(event: dict[str, Any]) -> bool:
    user_id = str(event.get("user") or "").strip()
    text = str(event.get("text") or "")
    channel_id = str(event.get("channel") or "").strip()
    message_ts = event.get("thread_ts") or event.get("ts")
    if not user_id or not channel_id or not message_ts or not _is_manual_jobs_trigger_request(text):
        return False

    is_dm = event.get("channel_type") == "im" or channel_id.startswith("D")
    response_thread_ts = None if is_dm else message_ts

    try:
        client = _make_mlai_backend_client()
        if not await client.is_admin(user_id):
            post_message(
                channel=channel_id,
                thread_ts=response_thread_ts,
                text="Sorry mate, only Points Admins can run the daily jobs scrape manually.",
            )
            return True
    except Exception as exc:
        print(f"⚠️ Manual jobs admin check failed for {user_id}: {exc}")
        post_message(
            channel=channel_id,
            thread_ts=response_thread_ts,
            text="I couldn't verify your admin access with the backend just now, so I didn't trigger the jobs run.",
        )
        return True

    settings = get_settings()
    try:
        data = await _trigger_jobs_daily_run_request()
    except Exception as exc:
        print(f"⚠️ Manual jobs trigger failed for {user_id}: {exc}")
        post_message(
            channel=channel_id,
            thread_ts=response_thread_ts,
            text=f"I couldn't trigger the daily jobs run: {exc}",
        )
        return True

    run_id = data.get("run_id") or "unknown"
    status = data.get("status") or "queued"
    lines = [
        "Queued the daily jobs run.",
        f"Run ID: `{run_id}`",
    ]
    if status and status != "queued":
        lines.append(f"Current status: `{status}`")
    lines.append("This usually takes a few minutes.")
    if settings.JOBS_POST_TO_SLACK:
        lines.append("If matches are found, the backend will post the final jobs roundup separately when the run finishes.")
    else:
        lines.append("Slack posting is off for this run, so this message is only confirming the trigger.")
    post_message(
        channel=channel_id,
        thread_ts=response_thread_ts,
        text="\n".join(lines),
    )
    return True


async def _jobs_daily_run_loop() -> None:
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    settings = get_settings()
    tz = ZoneInfo(settings.TIMEZONE)
    consecutive_failed_days = 0
    last_attempted_day: Optional[date] = None

    await asyncio.sleep(10)

    while True:
        try:
            now = datetime.now(tz)
            next_run = now.replace(
                hour=settings.JOBS_SCHEDULE_HOUR,
                minute=settings.JOBS_SCHEDULE_MINUTE,
                second=0,
                microsecond=0,
            )
            if now >= next_run:
                next_run += timedelta(days=1)

            sleep_seconds = max(1.0, (next_run - now).total_seconds())
            print(
                "Jobs scheduler waiting "
                f"{sleep_seconds / 3600:.2f} hours until {next_run.isoformat()}"
            )
            await asyncio.sleep(sleep_seconds)
            scheduled_day = next_run.date()
            if last_attempted_day == scheduled_day:
                continue

            success = False
            for attempt in range(1, settings.JOBS_RETRY_ATTEMPTS + 1):
                success = await _trigger_jobs_daily_run()
                if success:
                    consecutive_failed_days = 0
                    last_attempted_day = scheduled_day
                    break

                if attempt < settings.JOBS_RETRY_ATTEMPTS:
                    print(
                        "Jobs scheduler retrying "
                        f"attempt {attempt + 1}/{settings.JOBS_RETRY_ATTEMPTS} in "
                        f"{settings.JOBS_RETRY_DELAY_SECONDS} seconds"
                    )
                    await asyncio.sleep(settings.JOBS_RETRY_DELAY_SECONDS)

            if not success:
                last_attempted_day = scheduled_day
                consecutive_failed_days += 1
                print(
                    "Jobs scheduler exhausted retries "
                    f"for {scheduled_day.isoformat()} "
                    f"(consecutive failed days: {consecutive_failed_days})"
                )
                if consecutive_failed_days >= settings.JOBS_FAILURE_STOP_AFTER_DAYS:
                    print(
                        "Jobs scheduler stopped after repeated failures. "
                        "Please inspect JOBS_API_URL, JOBS_TRIGGER_TOKEN, and the jobs service."
                    )
                    return
        except Exception as exc:
            print(f"Jobs scheduler loop error: {exc}")
            await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler for startup/shutdown."""
    settings = get_settings()
    validate_runtime_security(settings)
    app.state.startup_complete = False
    coworking_retry_task: Optional[asyncio.Task] = None
    boost_post_retry_task: Optional[asyncio.Task] = None
    event_photo_task: Optional[asyncio.Task] = None
    link_love_task: Optional[asyncio.Task] = None
    start_here_intro_task: Optional[asyncio.Task] = None
    meeting_room_action_retry_task: Optional[asyncio.Task] = None
    jobs_scheduler_task: Optional[asyncio.Task] = None
    points_confirmation_task: Optional[asyncio.Task] = None
    manual_time_task: Optional[asyncio.Task] = None
    room_inbox_task: Optional[asyncio.Task] = None
    print(f"🦘 Roo Standalone starting...")
    print(f"   Surface: {settings.ROO_SURFACE}")
    print(f"   LLM Provider: {settings.default_llm_provider}")
    print(f"   Skills Dir: {settings.SKILLS_DIR}")

    # Initialize agent on startup
    agent = get_agent()
    print(f"   Loaded {len(agent.skills)} skills")
    if settings.ROO_SURFACE == "public":
        # Read-only validation keeps readiness false until the separately
        # approved one-shot schema migration has completed.
        get_coworking_intent_store().validate_schema()
        app.state.coworking_retry_health = {
            "status": "starting",
            "consecutive_failures": 0,
        }

        def report_coworking_retry_health(health: dict[str, Any]) -> None:
            app.state.coworking_retry_health = dict(health)

        coworking_retry_task = asyncio.create_task(
            coworking_booking_retry_loop(
                health_reporter=report_coworking_retry_health,
            )
        )
        app.state.coworking_retry_task = coworking_retry_task
        if manual_time.enabled(settings):
            manual_time_task = asyncio.create_task(manual_time.delivery_loop(settings))
        if _points_confirmation_recovery_enabled(settings):
            points_confirmation_task = asyncio.create_task(
                points_confirmation_retry_loop(_make_mlai_backend_client())
            )
        if settings.MEETING_ROOM_BOOKING_ENABLED:
            meeting_room_action_store = get_meeting_room_action_store(
                settings.SLACK_RECEIPTS_DB_PATH
            )
            meeting_room_action_retry_task = asyncio.create_task(
                meeting_room_action_retry_loop(
                    store=meeting_room_action_store,
                    processor=_process_meeting_room_action_record,
                )
            )
            app.state.meeting_room_action_retry_task = meeting_room_action_retry_task
        if getattr(settings, "EVENT_PHOTO_SLACK_CHANNEL_ID", ""):
            event_photo_task = asyncio.create_task(event_photos.reward_loop(settings))
        if settings.BOOST_LINK_LOVE_ENABLED:
            link_love_task = asyncio.create_task(link_love_retry_loop())
            app.state.link_love_task = link_love_task
        if getattr(settings, "BOOST_POST_MODERATION_ENABLED", False):
            if getattr(settings, "BOOST_POST_AUTO_DELETE_ENABLED", False):
                moderator_status = await asyncio.to_thread(
                    validate_slack_moderator_configuration,
                    settings=settings,
                )
                print(
                    "   Slack boost moderator verified "
                    f"team_id={moderator_status['team_id']} "
                    f"user_id={moderator_status['user_id']}"
                )
            boost_post_retry_task = asyncio.create_task(boost_post_retry_loop())
            app.state.boost_post_retry_task = boost_post_retry_task
        if getattr(settings, "START_HERE_INTRO_ENABLED", True):
            start_here_intro_task = asyncio.create_task(start_here_intro_retry_loop())
            app.state.start_here_intro_task = start_here_intro_task
        if settings.JOBS_SCHEDULER_ENABLED:
            _validate_jobs_scheduler_settings(settings)
            jobs_scheduler_task = asyncio.create_task(_jobs_daily_run_loop())
            app.state.jobs_scheduler_task = jobs_scheduler_task
            print(
                "   Started jobs daily scheduler "
                f"for {settings.JOBS_SCHEDULE_HOUR:02d}:{settings.JOBS_SCHEDULE_MINUTE:02d} "
                f"{settings.TIMEZONE}"
            )
    else:
        print("   Public Roo background workflows disabled on Admin surface")
    if settings.ROO_SURFACE == "public" and getattr(settings, "ROO_NATIVE_GRANTS", ""):
        room_inbox_task = asyncio.create_task(inbox.retry_loop(settings, room_delivery.native_event))
    app.state.startup_complete = True

    try:
        yield
    finally:
        if manual_time_task:
            manual_time_task.cancel()
            with suppress(asyncio.CancelledError):
                await manual_time_task
        if points_confirmation_task:
            points_confirmation_task.cancel()
            with suppress(asyncio.CancelledError):
                await points_confirmation_task
        if meeting_room_action_retry_task:
            meeting_room_action_retry_task.cancel()
            with suppress(asyncio.CancelledError):
                await meeting_room_action_retry_task
        if room_inbox_task:
            room_inbox_task.cancel()
            with suppress(asyncio.CancelledError):
                await room_inbox_task
        await drain_slack_actions()
        if jobs_scheduler_task:
            jobs_scheduler_task.cancel()
            with suppress(asyncio.CancelledError):
                await jobs_scheduler_task
        if coworking_retry_task:
            coworking_retry_task.cancel()
            with suppress(asyncio.CancelledError):
                await coworking_retry_task
        if boost_post_retry_task:
            boost_post_retry_task.cancel()
            with suppress(asyncio.CancelledError):
                await boost_post_retry_task
        if event_photo_task:
            event_photo_task.cancel()
            with suppress(asyncio.CancelledError):
                await event_photo_task
        if link_love_task:
            link_love_task.cancel()
            with suppress(asyncio.CancelledError):
                await link_love_task
        if start_here_intro_task:
            start_here_intro_task.cancel()
            with suppress(asyncio.CancelledError):
                await start_here_intro_task

    # Cancel the background task on shutdown (disabled)
    print("🦘 Roo Standalone shutting down...")


_docs_enabled = not get_settings().is_production

app = FastAPI(
    title="Roo Standalone",
    description="AI Agent Service with Skills-based Architecture",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)


async def verify_slack_signature(
    request: Request,
    settings: Settings = Depends(get_settings)
) -> bool:
    """Verify every internet-facing Slack webhook before parsing its body."""
    raw_body = await request.body()
    try:
        fingerprint = verify_slack_request(
            signing_secret=settings.SLACK_SIGNING_SECRET,
            raw_body=raw_body,
            timestamp=request.headers.get("X-Slack-Request-Timestamp", ""),
            signature=request.headers.get("X-Slack-Signature", ""),
            max_age_seconds=settings.SLACK_REQUEST_MAX_AGE_SECONDS,
        )
    except SlackRequestVerificationError:
        raise HTTPException(status_code=403, detail="unauthorized")
    store = get_slack_receipt_store(str(settings.SLACK_RECEIPTS_DB_PATH))
    event_fingerprint = None
    if request.url.path == "/slack/events":
        event_fingerprint = _retry_managed_slack_event_fingerprint(
            raw_body,
            fingerprint,
            settings,
        )
    if event_fingerprint is not None:
        disposition, claim_token = store.claim_event(
            event_fingerprint,
            lease_seconds=settings.SLACK_EVENT_PROCESSING_LEASE_SECONDS,
        )
        is_duplicate = disposition != "claimed"
        request.state.slack_event_disposition = disposition
        if claim_token is not None:
            request.state.slack_event_fingerprint = event_fingerprint
            request.state.slack_event_claim_token = claim_token
    else:
        is_duplicate = not store.claim(
            fingerprint,
            ttl_seconds=settings.SLACK_RECEIPT_TTL_SECONDS,
        )
    request.state.slack_duplicate = is_duplicate
    request.state.slack_request_fingerprint = fingerprint
    request.state.roo_settings = settings
    return True


def require_public_surface(
    settings: Settings = Depends(get_settings),
) -> Settings:
    """Hide Public Roo-only HTTP capabilities from the Admin deployment."""
    if settings.ROO_SURFACE != "public":
        raise HTTPException(status_code=404, detail="not found")
    return settings


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "ok",
        "service": "roo",
        "surface": get_settings().ROO_SURFACE,
        "message": "G'day! Roo is awake and ready 🦘"
    }


@app.get("/healthz/ready")
async def readiness_check():
    if not getattr(app.state, "startup_complete", False):
        return JSONResponse(
            {
                "status": "not_ready",
                "service": "roo",
            },
            status_code=503,
        )
    settings = get_settings()
    if settings.ROO_SURFACE == "public":
        retry_health = getattr(app.state, "coworking_retry_health", None)
        if retry_health is not None and retry_health.get("status") != "ok":
            return JSONResponse(
                {
                    "status": "not_ready",
                    "service": "roo",
                    "component": "coworking_booking_retry_worker",
                    "component_status": retry_health.get("status", "unknown"),
                    "consecutive_failures": int(
                        retry_health.get("consecutive_failures", 0)
                    ),
                },
                status_code=503,
            )
    payload = {
        "status": "ok",
        "service": "roo",
        "surface": settings.ROO_SURFACE,
        "message": "Roo startup complete",
    }
    if settings.ROO_SURFACE == "admin":
        payload.update(
            {
                "enabled_skills": sorted(settings.enabled_skill_names),
                "org_brain_enabled": settings.ORG_BRAIN_ENABLED,
                "org_brain_actions_enabled": settings.ORG_BRAIN_ACTIONS_ENABLED,
                "contextual_shadow_mode": settings.ROO_CONTEXTUAL_SHADOW_MODE,
            }
        )
    else:
        payload.update(
            {
                "unified_admin_routing_enabled": (
                    settings.ROO_UNIFIED_ADMIN_ROUTING_ENABLED
                ),
                "contextual_shadow_mode": settings.ROO_CONTEXTUAL_SHADOW_MODE,
            }
        )
    if payload["status"] != "ok":
        return JSONResponse(payload, status_code=503)
    return payload


@app.get("/healthz/dependencies")
async def dependency_health_check():
    if not getattr(app.state, "startup_complete", False):
        return JSONResponse(
            {
                "status": "not_ready",
                "service": "roo",
                "dependencies": {},
            },
            status_code=503,
        )

    settings = get_settings()
    backend_status: dict[str, Any] = {
        "status": "unconfigured",
    }

    if settings.MLAI_BACKEND_URL:
        from .clients.mlai_backend import MLAIBackendClient

        backend_status = {
            "status": "degraded",
            "base_url": settings.MLAI_BACKEND_URL,
        }
        client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY,
            internal_api_key=settings.INTERNAL_API_KEY or settings.ROO_API_KEY or settings.MLAI_API_KEY,
        )

        try:
            backend_status["readiness"] = await client.get_backend_readiness()
        except Exception as exc:
            backend_status["readiness_error"] = f"{exc.__class__.__name__}: {exc}"

        try:
            backend_status["points"] = await client.get_points_health()
        except Exception as exc:
            backend_status["points_error"] = f"{exc.__class__.__name__}: {exc}"

        if settings.FOUNDER_ACCOUNT_LINK_ENABLED:
            try:
                backend_status[
                    "founder_account_link"
                ] = await client.get_founder_account_link_health()
            except Exception as exc:
                backend_status[
                    "founder_account_link_error"
                ] = f"{exc.__class__.__name__}: {exc}"

        founder_link_ready = (
            not settings.FOUNDER_ACCOUNT_LINK_ENABLED
            or backend_status.get("founder_account_link")
            == {"status": "ok", "contract": "slack-founder-link-v1"}
        )
        if (
            backend_status.get("readiness", {}).get("status") == "ok"
            and backend_status.get("points", {}).get("status") == "ok"
            and founder_link_ready
        ):
            backend_status["status"] = "ok"

    dependency_status = "ok" if backend_status.get("status") in {"ok", "unconfigured"} else "degraded"
    return {
        "status": dependency_status,
        "service": "roo",
        "dependencies": {
            "mlai_backend": backend_status,
        },
    }


@app.post("/slack/events")
async def slack_events(
    request: Request,
    _verified: bool = Depends(verify_slack_signature),
):
    """
    Slack Events API webhook.

    Handles:
    - url_verification challenges
    - app_mention events
    - direct messages
    - reaction approvals
    """
    try:
        payload = await request.json()
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    # Handle URL verification challenge
    if payload.get("type") == "url_verification":
        print("✅ Slack URL verification challenge")
        return {"challenge": payload.get("challenge")}

    # Resume this durable handoff even when the generic signature receipt exists:
    # a previous attempt may have failed to persist the command before its 200.
    timesheet_event = payload.get("event") or {}
    timesheet_settings = _request_settings(request)
    if not attributed(timesheet_event) and _is_slack_context_allowed(
        timesheet_settings, channel_id=timesheet_event.get("channel"),
        user_id=timesheet_event.get("user"), channel_type=timesheet_event.get("channel_type"),
    ):
        try:
            queued = await asyncio.to_thread(enqueue_invoice_event, timesheet_settings, payload)
            acknowledgement = _invoice_ack if queued.get("handled") else _timesheet_ack
            if not queued.get("handled"):
                queued = await asyncio.to_thread(enqueue_timesheet_event, timesheet_settings, payload)
        except Exception:
            await _release_slack_event_receipt(request)
            raise HTTPException(status_code=503, detail="Private report request could not be saved; retry")
        if queued.get("handled"):
            # The queue is the durable owner now; finish the generic event lease.
            await _complete_slack_event_receipt(request)
            if queued.get("new") and queued.get("text"):
                asyncio.create_task(acknowledgement(timesheet_event, queued["text"]))
            return JSONResponse(status_code=200, content={})

    if _is_duplicate_slack_request(request):
        disposition = _slack_event_disposition(request)
        if disposition == "processing":
            print("↩️ Slack event is still processing; requesting a retry")
            return _slack_event_response(request, work_pending=True)
        print("↩️ Ignoring completed duplicate signed Slack event request")
        return JSONResponse(status_code=200, content={})

    # Handle events
    event = payload.get("event", {}) or {}
    event_type = event.get("type")
    settings = _request_settings(request)

    if not _is_slack_context_allowed(
        settings,
        channel_id=event.get("channel"),
        user_id=event.get("user"),
        channel_type=event.get("channel_type"),
    ):
        print("🔒 Ignoring Slack event outside the deployment context allowlist")
        await _complete_slack_event_receipt(request)
        return JSONResponse(status_code=200, content={})

    scope = await intake.observe(settings, payload)
    if scope is not None:
        event = {**event, "_verified_room": scope}

    if is_chat_dm_candidate(event):
        if getattr(settings, "ROO_SURFACE", "public") != "public":
            await _complete_slack_event_receipt(request)
            return JSONResponse(status_code=200, content={})
        _start_slack_event_task(
            request,
            _handle_chat_dm(_with_slack_delivery_context(event, payload)),
        )
        return _slack_event_response(request, work_pending=True)

    if committee_agenda.candidate(settings, payload):
        _start_slack_event_task(request, committee_agenda.handle(settings, payload))
        return _slack_event_response(request, work_pending=True)

    team = str(payload.get("team_id") or payload.get("team") or "").strip()
    if (_is_chat_link_love_candidate(event, settings) and payload.get("event_id")
            and not payload.get("is_ext_shared_channel") and bridge_posts.candidate(settings, team, event)):
        _start_slack_event_task(request, _handle_chat_link_love(_with_slack_delivery_context(event, payload)))
        return _slack_event_response(request, work_pending=True)

    if (event_type == "message" and attributed(event)
            and event.get("subtype") in (None, "", "bot_message", "file_share")
            and event.get("channel_type") in (None, "channel")):
        if (payload.get("event_id") and not payload.get("is_ext_shared_channel")
                and bridge_posts.candidate(settings, team, event)
                and await _chat_post_enabled(settings, team, event)):
            _start_slack_event_task(request, _handle_chat_post(settings, team, _with_slack_delivery_context(event, payload)))
            return _slack_event_response(request, work_pending=True)
        await _complete_slack_event_receipt(request)
        return JSONResponse(status_code=200, content={})

    # Resolve the original sender and signed mention before inspecting exact
    # commands. The Slack rendering can include an unrelated display header.
    if event_type == "app_mention" and attributed(event):
        if (payload.get("event_id") and not payload.get("is_ext_shared_channel")
                and bridge_posts.candidate(settings, team, event)):
            _start_slack_event_task(request, _handle_app_mention_with_room_choice(
                _with_slack_delivery_context(event, payload), slack_team_id=team,
            ))
            return _slack_event_response(request, work_pending=True)
        await _complete_slack_event_receipt(request)
        return JSONResponse(status_code=200, content={})

    if event_type in {"app_mention", "message"} and parse_coworking_mention(str(event.get("text") or "")) is not None:
        # Channel message subscriptions can deliver the same mention separately.
        # app_mention owns channel requests; message.im owns explicit DM requests.
        if (
            not event.get("bot_id") and not event.get("subtype")
            and event.get("user") and event.get("channel")
            and (event_type == "app_mention" or event.get("channel_type") == "im")
        ):
            _start_slack_event_task(request, handle_coworking_mention(event, settings))
            return _slack_event_response(request, work_pending=True)
        await _complete_slack_event_receipt(request)
        return JSONResponse(status_code=200, content={})

    if (
        event_type in {"app_mention", "message"}
        and getattr(settings, "BADGE_NOMINATIONS_ENABLED", False)
        and getattr(settings, "ROO_SURFACE", "public") == "public"
        and await badge_command_for_roo(str(event.get("text") or "")) is not None
    ):
        # Same ownership rule as coworking-today: app_mention owns channels,
        # message.im owns DMs, so one command never runs twice.
        if (
            not event.get("bot_id") and not event.get("subtype")
            and event.get("user") and event.get("channel")
            and (event_type == "app_mention" or event.get("channel_type") == "im")
        ):
            _start_slack_event_task(request, handle_badge_nomination(event, settings))
            return _slack_event_response(request, work_pending=True)
        await _complete_slack_event_receipt(request)
        return JSONResponse(status_code=200, content={})

    if getattr(settings, "ROO_SURFACE", "public") == "admin":
        is_admin_dm = (
            event_type == "message"
            and event.get("channel_type") == "im"
        )
        if event_type != "app_mention" and not is_admin_dm:
            print(f"🔒 Admin Roo ignored unsupported Slack event type: {event_type}")
            await _complete_slack_event_receipt(request)
            return JSONResponse(status_code=200, content={})

    print(f"📨 Received Slack event: {event_type}")

    # Quests disabled for now
    # try:
    #     from .quests import handle_quests
    #     import asyncio
    #     asyncio.create_task(handle_quests(event))
    # except Exception as e:
    #     print(f"⚠️ Quest processing failed: {e}")

    if event_type == "app_mention":
        routed_event = _with_slack_delivery_context(event, payload)
        _start_slack_event_task(
            request,
            _handle_app_mention_with_room_choice(
                routed_event,
                slack_team_id=str(payload.get("team_id") or ""),
            )
        )
        return _slack_event_response(request, work_pending=True)

    if event_type == "reaction_added":
        item = event.get("item") or {}
        if (event.get("reaction") in ("-1", "thumbsdown") and event.get("user")
                and item.get("type") == "message" and item.get("ts")
                and intake.permitted(settings, team, item.get("channel"))):
            controls = Controls(settings, f"{team}:{item['channel']}")
            await asyncio.to_thread(controls.feedback, item["ts"], time.time())
        if event_photos.is_approval_reaction(event, settings, team):
            _start_slack_event_task(
                request, _handle_event_photo_reaction(event, settings, team)
            )
            return _slack_event_response(request, work_pending=True)
        _start_slack_event_task(request, _handle_reaction_added(event))
        return JSONResponse(status_code=200, content={})

    if event_type == "message" and event_photos.in_channel(settings, team, event.get("channel")):
        if event_photos.is_member_message(event):
            _start_slack_event_task(request, _handle_shared_boost_message(event, settings, team))
            return _slack_event_response(request, work_pending=True)
        if event.get("app_id") and event.get("subtype") in (None, "", "file_share") and not event.get("thread_ts"):
            await _complete_slack_event_receipt(request)
            return JSONResponse(status_code=200, content={})

    if event_type == "message" and event.get("subtype") == "message_deleted":
        boost_channel_id = str(
            getattr(settings, "BOOST_LINK_LOVE_CHANNEL_ID", "") or ""
        )
        deleted_ts = str(event.get("deleted_ts") or "")
        if (
            getattr(settings, "BOOST_POST_MODERATION_ENABLED", False)
            and boost_channel_id
            and event.get("channel") == boost_channel_id
            and deleted_ts
        ):
            mark_boost_root_removed(boost_channel_id, deleted_ts)
        await _complete_slack_event_receipt(request)
        return JSONResponse(status_code=200, content={})

    if event_type == "message" and event.get("subtype") == "message_changed":
        from .slack_client import get_channel_id

        boost_channel_id = str(
            getattr(settings, "BOOST_LINK_LOVE_CHANNEL_ID", "") or ""
        )
        if (event_photos.in_channel(settings, team, event.get("channel"))
                and isinstance(event.get("message"), dict) and event["message"].get("attachments")):
            _start_slack_event_task(request, _handle_shared_boost_edit(event, settings, team))
            return _slack_event_response(request, work_pending=True)
        if (
            getattr(settings, "BOOST_POST_MODERATION_ENABLED", False)
            and boost_channel_id
            and event.get("channel") == boost_channel_id
        ):
            _start_slack_event_task(request, handle_boost_root_edit(event))
            return _slack_event_response(request, work_pending=True)

        try:
            settings = get_settings()
            intro_enabled = bool(getattr(settings, "START_HERE_INTRO_ENABLED", True))
            intro_channel_name = str(
                getattr(settings, "START_HERE_INTRO_CHANNEL_NAME", "_start-here")
            )
        except Exception:
            intro_enabled = True
            intro_channel_name = "_start-here"
        start_here_id = get_channel_id(intro_channel_name) if intro_enabled else None
        if start_here_id and event.get("channel") == start_here_id:
            if normalize_intro_event(event) is not None:
                _start_slack_event_task(request, _handle_start_here_intro(event))
                return _slack_event_response(request, work_pending=True)
            else:
                await _complete_slack_event_receipt(request)
            return JSONResponse(status_code=200, content={})
    # Only the reward handler receives these verified bot-authored replies.
    # All other bot traffic retains the normal filtering and addressing gates.
    if _is_chat_link_love_candidate(event, settings):
        _start_slack_event_task(request, _handle_chat_link_love(_with_slack_delivery_context(event, payload)))
        return _slack_event_response(request, work_pending=True)

    if (
        event_type == "message"
        and not event.get("bot_id")
        and (not event.get("subtype") or event.get("subtype") == "file_share")
    ):
        from .slack_client import get_channel_id

        try:
            settings = get_settings()
            intro_enabled = bool(getattr(settings, "START_HERE_INTRO_ENABLED", True))
            intro_channel_name = str(
                getattr(settings, "START_HERE_INTRO_CHANNEL_NAME", "_start-here")
            )
        except Exception:
            intro_enabled = True
            intro_channel_name = "_start-here"
        start_here_id = get_channel_id(intro_channel_name) if intro_enabled else None
        if start_here_id and event.get("channel") == start_here_id:
            if event.get("thread_ts"):
                print(f"🧵 Ignoring thread reply in #_start-here from {event.get('user')}")
                await _complete_slack_event_receipt(request)
                return JSONResponse(status_code=200, content={})

            _start_slack_event_task(request, _handle_start_here_intro(event))
            return _slack_event_response(request, work_pending=True)

        try:
            settings = get_settings()
            boost_link_love_enabled = settings.BOOST_LINK_LOVE_ENABLED
            boost_channel_name = settings.BOOST_LINK_LOVE_CHANNEL_NAME
            configured_boost_channel_id = str(
                getattr(settings, "BOOST_LINK_LOVE_CHANNEL_ID", "") or ""
            )
        except Exception as exc:
            print(f"⚠️ Link-love config unavailable; skipping boost channel routing: {exc}")
            boost_link_love_enabled = False
            boost_channel_name = "boost-my-startup"
            configured_boost_channel_id = ""

        if boost_link_love_enabled:
            boost_channel_id = configured_boost_channel_id or get_channel_id(
                boost_channel_name
            )
            if boost_channel_id and event.get("channel") == boost_channel_id:
                thread_ts = str(event.get("thread_ts") or "")
                message_ts = str(event.get("ts") or "")
                if not message_ts:
                    await _complete_slack_event_receipt(request)
                    return JSONResponse(status_code=200, content={})
                if thread_ts and thread_ts != message_ts:
                    _start_slack_event_task(request, handle_link_love_reply(event))
                elif boost_channel_id == getattr(settings, "EVENT_PHOTO_SLACK_CHANNEL_ID", ""):
                    # Only the shared, workspace-bound member classifier can admit a paid root here.
                    await _complete_slack_event_receipt(request)
                    return JSONResponse(status_code=200, content={})
                else:
                    _start_slack_event_task(
                        request,
                        handle_boost_root_post(
                            event,
                            workspace_id=str(
                                payload.get("team_id") or payload.get("team") or ""
                            ),
                        )
                    )
                return _slack_event_response(request, work_pending=True)

        is_dm = event.get("channel_type") == "im"
        if is_dm:
            event_files = event.get("files") if isinstance(event.get("files"), list) else []
            if event.get("subtype") == "file_share" and not _looks_like_linear_meeting_file_request(
                event.get("text", ""),
                has_files=bool(event_files),
            ):
                await _complete_slack_event_receipt(request)
                return JSONResponse(status_code=200, content={})
            print("📨 Received Slack DM")
            _start_slack_event_task(
                request,
                _handle_mention(_with_slack_delivery_context(event, payload))
            )
            return _slack_event_response(request, work_pending=True)

        if isinstance(scope, intake.Room) and memes.candidate(settings, scope, event):
            await _complete_slack_event_receipt(request)
            start_slack_action(memes.rate(settings, scope, _with_slack_delivery_context(event, payload)))
            return _slack_event_response(request)

        workflow = _public_workflow_enabled(settings, event)
        if not event.get("subtype") and isinstance(scope, intake.Room) and not workflow:
            # A signed observation has already been processed. Never solicit
            # redeliveries while a best-effort conversational reply waits.
            await _complete_slack_event_receipt(request)
            if (settings.ROO_ROOM_REFERENCES_ENABLED or settings.ROO_ROOM_CONTRIBUTIONS_ENABLED
                    or room_command(event.get("text", ""), scope.bot)):
                start_slack_action(room_delivery.slack_event(
                    settings, scope, _with_slack_delivery_context(event, payload)))
            return _slack_event_response(request)
        if not event.get("subtype") and workflow:
            _start_slack_event_task(
                request,
                _handle_public_message_with_room_choice(
                    _with_slack_delivery_context(event, payload),
                    slack_team_id=str(payload.get("team_id") or ""),
                )
            )
            return _slack_event_response(request, work_pending=True)

    await _complete_slack_event_receipt(request)
    return JSONResponse(status_code=200, content={})


def _public_workflow_enabled(settings, event):
    return _is_contextual_channel_enabled(settings, event.get("channel")) or (
        (getattr(settings, "MEETING_ROOM_BOOKING_ENABLED", False)
         or getattr(settings, "ROO_POINTS_CLAIMS_ENABLED", False))
        and event.get("thread_ts")
    )


async def _intro_channel(settings, channel):
    from .slack_client import get_channel_id

    return (getattr(settings, "START_HERE_INTRO_ENABLED", False)
            and channel == await asyncio.to_thread(get_channel_id, settings.START_HERE_INTRO_CHANNEL_NAME))


async def _chat_post_enabled(settings, team, event):
    channel = event["channel"]
    # Chat admission, recap review and link-love already have independent
    # owners here. A mirror must not start a second charge or review.
    if (event_photos.in_channel(settings, team, channel)
            or channel == getattr(settings, "BOOST_LINK_LOVE_CHANNEL_ID", "")):
        return False
    return (intake.permitted(settings, team, channel)
            or _public_workflow_enabled(settings, event)
            or "<@" in str(event.get("text") or "")
            or (not event.get("thread_ts") and await _intro_channel(settings, channel)))


async def _handle_chat_post(settings, team, event):
    """Dispatch only the verified source, leaving unrelated bots silent."""
    channel = event["channel"]
    room = None
    if intake.permitted(settings, team, channel):
        room = await asyncio.to_thread(intake.verify, settings, team, channel, fresh=False)
        if room and event["user"] == room.bot:
            return
    post = await bridge_posts.resolve(_make_mlai_backend_client(), team, event)
    if post is None or not _is_slack_context_allowed(
        settings, channel_id=channel, user_id=post.author, channel_type="channel",
    ):
        return
    diagnostics.record("chat_post_verified")
    if post.tagged:
        # Do not give an observation authority to run a command. Require the
        # signed mention and its own verified actor/recipient contract as well.
        return await _handle_app_mention_with_room_choice(
            dict(event, type="app_mention"), slack_team_id=team, observed_post=post,
        )
    observed = post.event(room)
    if await _intro_channel(settings, channel):
        if post.alias and post.root == post.ts:
            await _handle_start_here_intro(observed)
        return
    if post.has_media:
        if memes.candidate(settings, room, observed):
            await memes.rate(settings, room, observed)
        return
    if not post.text.strip():
        return
    if post.alias and _public_workflow_enabled(settings, observed):
        return await _handle_public_message_with_room_choice(observed, slack_team_id=team)
    if room:
        await room_delivery.slack_event(settings, room, observed)


async def _handle_chat_dm(event: dict):
    """Verify private Chat ownership before entering normal Roo skill routing."""
    settings = get_settings()
    resolved = await resolve_chat_dm(
        event, slack_team_id=str(event.get("_slack_team_id") or ""),
        surface=getattr(settings, "ROO_SURFACE", "public"), backend=_make_mlai_backend_client(),
    )
    if resolved is None or not _is_slack_context_allowed(
        settings, channel_id=resolved.get("channel"), user_id=resolved.get("user"),
        channel_type=resolved.get("channel_type"),
    ):
        return None
    if await _chat_exact_command(settings, resolved):
        return None
    return await _handle_mention(resolved)


async def _handle_chat_link_love(event: dict):
    settings = get_settings()
    resolved = await resolve_link_love_reply(
        event, slack_team_id=str(event.get("_slack_team_id") or ""), backend=_make_mlai_backend_client(),
    )
    if resolved is None or not _is_slack_context_allowed(
        settings, channel_id=resolved.get("channel"), user_id=resolved.get("_link_love_actor_slack_id") or resolved.get("user"),
        channel_type=resolved.get("channel_type"),
    ):
        return None
    if await event_photos.owns_thread(
        settings, str(event.get("_slack_team_id") or ""), resolved["channel"], str(resolved.get("thread_ts") or "")
    ):
        return await event_photos.handle_chat_support(
            resolved, settings, str(event.get("_slack_team_id") or "")
        )
    return await handle_link_love_reply(resolved)


async def _native_boost_route(event: dict, settings: Settings, team: str) -> str | None:
    if not getattr(settings, "EVENT_PHOTO_NATIVE_ROUTE_ENABLED", False):
        return None
    ts = event.get("ts")
    if not ts or event.get("thread_ts") not in (None, "", ts) or not event_photos.is_member_message(event):
        return None
    # An exception releases the Slack receipt lease and lets Slack retry. Never
    # create a paid admission or a recap review while the native route is unknown.
    return await _make_mlai_backend_client().get_native_boost_route(
        workspace_id=team,
        channel_id=event["channel"],
        root_message_ts=ts,
        poster_slack_id=event["user"],
    )


async def _handle_shared_boost_message(event: dict, settings: Settings, team: str) -> None:
    route = await _native_boost_route(event, settings, team)
    if route == "recap":
        return
    if route is None and await event_photos.handle_message(event, settings, team):
        return
    if not getattr(settings, "BOOST_LINK_LOVE_ENABLED", False):
        return
    channel = getattr(settings, "BOOST_LINK_LOVE_CHANNEL_ID", "")
    if not channel:
        from .slack_client import get_channel_id

        channel = await asyncio.to_thread(get_channel_id, settings.BOOST_LINK_LOVE_CHANNEL_NAME)
    if event["channel"] != channel or not event.get("ts"):
        return
    if event.get("thread_ts") and event["thread_ts"] != event["ts"]:
        await handle_link_love_reply(event)
    else:
        await handle_boost_root_post(event, workspace_id=team)


async def _handle_shared_boost_edit(event: dict, settings: Settings, team: str) -> None:
    if (getattr(settings, "BOOST_POST_MODERATION_ENABLED", False)
            and event["channel"] == getattr(settings, "BOOST_LINK_LOVE_CHANNEL_ID", "")):
        await handle_boost_root_edit(event)
    root = event.get("message")
    if isinstance(root, dict):
        route = await _native_boost_route({**root, "channel": event["channel"]}, settings, team)
        if route is None:
            await event_photos.handle_preview_change(event, settings, team)


async def _handle_event_photo_reaction(event: dict, settings: Settings, team: str) -> None:
    if not await event_photos.handle_approval(event, settings, team, client=_make_mlai_backend_client()):
        await _handle_reaction_added(event)


async def _handle_start_here_intro(event: dict):
    """Delegate a #_start-here message event to the introduction skill."""
    return await handle_start_here_intro(event)


async def _handle_slack_mention(
    event: dict,
    *,
    slack_team_id: str,
    event_id: str,
):
    """Bind trusted Slack envelope identity to this task and its backend calls."""
    context = BackendActorContext(
        slack_team_id=slack_team_id,
        acting_slack_user_id=str(event.get("user") or ""),
        slack_channel_id=str(event.get("channel") or ""),
        slack_thread_ts=str(event.get("thread_ts") or event.get("ts") or ""),
        event_id=event_id,
    )
    with use_backend_actor_context(context):
        return await _handle_mention(event)


async def _timesheet_ack(event: dict, text: str):
    """Fixed acknowledgement only; report content is delivered by the worker."""
    try:
        channel = str(event.get("channel") or "")
        if re.fullmatch(r"D[A-Z0-9]+", channel):
            await asyncio.to_thread(post_message, channel=channel, text=text)
        elif re.fullmatch(r"[CG][A-Z0-9]+", channel):
            await asyncio.to_thread(post_ephemeral, channel=channel, user=event.get("user"), text=text)
    except Exception:
        # The durable request remains queued if its cosmetic acknowledgement fails.
        pass


async def _invoice_ack(event: dict, text: str):
    """Show the fixed invoice acknowledgement in the requesting channel thread."""
    try:
        channel = str(event.get("channel") or "")
        if re.fullmatch(r"D[A-Z0-9]+", channel):
            await asyncio.to_thread(post_message, channel=channel, text=text)
        elif re.fullmatch(r"[CG][A-Z0-9]+", channel):
            thread_ts = str(event.get("thread_ts") or event.get("ts") or "")
            if re.fullmatch(r"\d+\.\d+", thread_ts):
                await asyncio.to_thread(post_message, channel=channel, text=text, thread_ts=thread_ts)
    except Exception:
        # Cosmetic acknowledgement failures cannot undo the durable request.
        pass


async def _handle_mention(
    event: dict,
    *,
    callback_context=None,
):
    """Bind trusted Slack envelope identity to one routed task."""
    context = BackendActorContext(
        slack_team_id=str(event.get("_slack_team_id") or ""),
        acting_slack_user_id=str(event.get("user") or ""),
        slack_channel_id=str(event.get("channel") or ""),
        slack_thread_ts=str(
            event.get("thread_ts") or event.get("ts") or ""
        ),
        event_id=str(
            event.get("_slack_event_id")
            or event.get("client_msg_id")
            or event.get("ts")
            or ""
        ),
    )
    with use_backend_actor_context(context):
        return await _handle_mention_with_context(
            event,
            callback_context=callback_context,
        )


async def _handle_mention_with_context(
    event: dict,
    *,
    callback_context=None,
):
    """Handle one Slack message that has passed the addressing gate."""
    retry_bridge_award = False
    thread_award_outcome = None
    try:
        user_id = event.get("user")
        text = event.get("text", "")
        channel_id = event.get("channel")
        thread_ts = event.get("thread_ts") or event.get("ts")
        param_overrides = event.get("param_overrides")
        event_files = event.get("files") if isinstance(event.get("files"), list) else None

        print(
            "\n🦘 ROO MENTION: "
            f"destination_type={slack_destination_type(channel_id)}"
        )
        print(f"   Text: {redact_log_text(text, max_length=100)}...")

        settings = get_settings()
        if (
            settings.ROO_SURFACE == "public"
            and not event.get("implicit_addressing")
            and await _maybe_handle_manual_jobs_trigger(event)
        ):
            return

        agent = get_agent()
        room = _community_room(settings, event)
        snapshot = event.get("_conversation_snapshot") if room else None
        if room and not isinstance(snapshot, conversation.Snapshot) and event.get("type") == "app_mention":
            snapshot = await _get_addressing_history(event)
            if snapshot is None:
                return None
        result = await agent.handle_mention(
            text=text,
            user_id=user_id,
            channel_id=channel_id,
            thread_ts=thread_ts,
            **({"conversation_snapshot": snapshot, "community_room": room}
               if room and isinstance(snapshot, conversation.Snapshot) else {}),
            param_overrides=param_overrides if isinstance(param_overrides, dict) else None,
            current_message_ts=event.get("ts"),
            event_files=event_files,
            implicit_addressing=bool(event.get("implicit_addressing")),
            contextual_candidate_reason=event.get("contextual_candidate_reason"),
            contextual_session_workflow=event.get("contextual_session_workflow"),
            contextual_session_state=event.get("contextual_session_state"),
            contextual_session_reference_id=event.get("contextual_session_reference_id"),
            callback_context=callback_context,
            slack_team_id=get_backend_actor_context().slack_team_id,
            event_id=get_backend_actor_context().event_id,
            verified_bridge_context=event.get("_verified_bridge_context"),
        )

        result_data = result.get("data") or {}
        retry_bridge_award = (
            event.get("_verified_bridge_context") is not None
            and result.get("skill_used") == "mlai-points"
            and isinstance(result_data, dict)
            and result_data.get("action") in {"award", "award_points"}
        )

        if (result.get("skill_used") == "mlai-points (fast)"
                and result_data.get("action") == "award_thread_points"):
            thread_award_outcome = f"roo-thread-outcome:{event.get('_slack_team_id')}:{channel_id}:{event.get('ts')}"

        response = None
        if result.get("message") and not result.get("suppress_post"):
            if (room and isinstance(snapshot, conversation.Snapshot)
                    and (snapshot.recalled or not result.get("skill_used"))):
                from .community.history import confirm_rows
                try:
                    async with asyncio.timeout(4):
                        sources = snapshot.recalled
                        if not result.get("skill_used"):
                            # Include the signed question, even for an empty thread.
                            # Batch with recent evidence from the same Slack window.
                            trigger = dict(
                                ts=event["ts"], thread_ts=thread_ts, user=user_id, text=text,
                                role="member", provenance=("slack_thread" if thread_ts != event["ts"]
                                                           else "slack_channel"),
                            )
                            sources = (*snapshot.delivery_rows(text, user_id), trigger)
                        current = await asyncio.to_thread(confirm_rows, settings, room, sources)
                except Exception as exc:
                    print(f"ROOM_VALIDATION_UNAVAILABLE error_type={type(exc).__name__}")
                    current = False
                if not current:
                    print("ROOM_RECALL_WITHDRAWN")
                    return None
            post_kwargs = {
                "channel": channel_id,
                "text": result["message"],
                "thread_ts": thread_ts,
            }
            if result.get("blocks"):
                post_kwargs["blocks"] = result["blocks"]
            bridge_context = event.get("_verified_bridge_context") if retry_bridge_award else None
            outcome_key = (
                f"roo-chat-outcome:{bridge_context.source_event_id}" if bridge_context is not None
                else thread_award_outcome
            )
            if outcome_key:
                post_kwargs["client_msg_id"] = str(uuid5(NAMESPACE_URL, outcome_key))
            try:
                response = await asyncio.to_thread(post_message, **post_kwargs)
            except Exception as exc:
                slack_error = getattr(exc, "response", None)
                if not outcome_key or slack_error is None or slack_error.get("error") != "duplicate_message":
                    raise
                response = {"error": "duplicate_message"}
            if outcome_key and (not response or not (
                response.get("ok") or response.get("error") == "duplicate_message"
            )):
                if thread_award_outcome:
                    raise RuntimeError("Award outcome notification was not confirmed")
                raise RuntimeError("Chat outcome notification was not confirmed")
            binding = result.get("confirmation_binding")
            binding_established = False
            if binding is not None and response and response.get("ok") is True:
                binding_established = agent.establish_delivered_confirmation(binding)
            workflow_generation = result.get("content_factory_workflow_generation")
            if binding is not None and not binding_established:
                workflow_generation = None
            await _maybe_attach_content_factory_progress(
                result.get("data"),
                response,
                channel_id=channel_id,
                thread_ts=thread_ts,
                expected_generation=workflow_generation,
            )

        print(f"✅ Mention handled successfully (skill: {result.get('skill_used')})")
        return {
            "result": {key: value for key, value in result.items()
                       if key not in {
                           "confirmation_binding", "content_factory_workflow_generation",
                       }},
            "post_response": response,
            "thread_ts": thread_ts,
        }

    except Exception as e:
        print(f"❌ Error handling mention error_type={e.__class__.__name__}")
        from .points_awards import ChatAwardRetryableError

        if thread_award_outcome:
            # A ledger operation may already have committed. Release the receipt
            # for redelivery of this command instead of inviting a new award.
            raise
        if event.get("_verified_bridge_context") is not None and (
            retry_bridge_award or isinstance(e, ChatAwardRetryableError)
        ):
            # Release the durable Slack receipt on notification failure. The
            # source-bound award key makes the next execution an award replay.
            if isinstance(e, ChatAwardRetryableError):
                try:
                    post_message(
                        channel=event.get("channel"),
                        thread_ts=event.get("thread_ts") or event.get("ts"),
                        text=("I couldn't confirm this award yet. Please wait for a "
                              "confirmed outcome before sending another award."),
                        client_msg_id=str(uuid5(
                            NAMESPACE_URL,
                            f"roo-chat-pending:{event['_verified_bridge_context'].source_event_id}",
                        )),
                    )
                except Exception:
                    pass  # The original command remains retryable either way.
            raise

        try:
            post_message(
                channel=event.get("channel"),
                text="Sorry mate, I ran into a bit of trouble. Mind trying again? 🤔",
                thread_ts=event.get("thread_ts") or event.get("ts")
            )
        except Exception:
            pass
        return {
            "error": e.__class__.__name__,
            "thread_ts": event.get("thread_ts") or event.get("ts"),
        }


async def _resume_intent(user_id: str, intent: dict):
    """Resume a pending intent after authentication."""
    try:
        text = intent.get("text")
        channel_id = intent.get("channel")
        thread_ts = intent.get("ts")

        print(
            "🔄 Resuming intent "
            f"destination_type={slack_destination_type(channel_id)} "
            f"text={redact_log_text(text, max_length=50)}"
        )

        if channel_id:
            post_message(channel_id, "✅ You're connected! Resuming your request...", thread_ts)

        agent = get_agent()
        result = await agent.handle_mention(
            text=text,
            user_id=user_id,
            channel_id=channel_id,
            thread_ts=thread_ts
        )

        if result.get("message") and not result.get("suppress_post"):
            post_kwargs = {
                "channel": channel_id,
                "text": result["message"],
                "thread_ts": thread_ts,
            }
            if result.get("blocks"):
                post_kwargs["blocks"] = result["blocks"]
            response = post_message(**post_kwargs)
            binding = result.get("confirmation_binding")
            binding_established = False
            if binding is not None and response and response.get("ok") is True:
                binding_established = agent.establish_delivered_confirmation(binding)
            workflow_generation = result.get("content_factory_workflow_generation")
            if binding is not None and not binding_established:
                workflow_generation = None
            await _maybe_attach_content_factory_progress(
                result.get("data"),
                response,
                channel_id=channel_id,
                thread_ts=thread_ts,
                expected_generation=workflow_generation,
            )

    except Exception as e:
        print(f"❌ Error resuming intent error_type={e.__class__.__name__}")
        if intent.get("channel"):
            post_message(intent["channel"], "Sorry, I had trouble resuming your request.", intent.get("ts"))


def _extract_backend_error_message(exc: Exception) -> str:
    """Pull the most useful error message from a backend exception."""
    try:
        import httpx

        if isinstance(exc, httpx.HTTPStatusError):
            try:
                payload = exc.response.json()
                if isinstance(payload, dict):
                    return payload.get("error") or payload.get("detail") or str(exc)
            except Exception:
                pass
    except Exception:
        pass

    return str(exc)


async def _resolve_points_request_for_reaction(
    client: Any,
    *,
    channel_id: str,
    message_ts: str,
) -> Optional[dict[str, Any]]:
    """Resolve a pending points request from backend, cache, or Slack metadata."""
    try:
        request_record = await client.get_points_request_by_slack_message(channel_id, message_ts)
    except Exception as exc:
        print(
            "⚠️ Points request lookup by summary message failed; checking fallback sources: "
            f"channel={channel_id} message_ts={message_ts} error={exc!r}"
        )
        request_record = None

    if request_record:
        return request_record

    remembered_request = get_remembered_points_request_summary(channel_id, message_ts)
    if remembered_request:
        print(f"🧾 Using cached points request mapping for {channel_id}:{message_ts}")
        return remembered_request

    message = get_message(channel_id, message_ts)
    metadata_request = get_points_request_record_from_message(message)
    if metadata_request:
        remember_points_request_summary(channel_id, message_ts, metadata_request)
        print(f"🧾 Using Slack message metadata for points request {channel_id}:{message_ts}")
        return metadata_request

    return None


def _points_confirmation_recovery_enabled(settings: Settings) -> bool:
    return bool(
        getattr(settings, "ROO_POINTS_SLACK_APPROVAL_RECOVERY_ENABLED", False)
        and settings.ROO_SURFACE == "public"
        and settings.ROO_API_KEY
    )


async def _handle_reaction_added(event: dict):
    """Handle Slack emoji approvals for pending points requests."""
    reactor_user_id = event.get("user")
    reaction = event.get("reaction")
    item = event.get("item", {})
    channel_id = item.get("channel")
    message_ts = item.get("ts")

    if reaction not in APPROVAL_REACTION_NAMES:
        return
    if not reactor_user_id or item.get("type") != "message" or not channel_id or not message_ts:
        return

    print(f"✅ Reaction approval attempt from {reactor_user_id} on {channel_id}:{message_ts}")

    try:
        current_settings = get_settings()
        if (manual_time.enabled(current_settings)
                and channel_id == current_settings.ROO_MANUAL_TIME_SLACK_REVIEW_CHANNEL_ID):
            if await manual_time.approve_reaction(current_settings, event):
                return
        from .points_claims import approve_reaction as approve_points_claim

        if await approve_points_claim(current_settings, event):
            return
        boost_recheck = await handle_boost_recheck_reaction(event)
        if boost_recheck.get("handled"):
            return

        import httpx
        from .clients.mlai_backend import MLAIBackendClient

        settings = get_settings()
        client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY,
            internal_api_key=settings.INTERNAL_API_KEY or settings.ROO_API_KEY or settings.MLAI_API_KEY,
        )

        request_record = await _resolve_points_request_for_reaction(
            client,
            channel_id=channel_id,
            message_ts=message_ts,
        )
        if not request_record:
            return

        if request_record.get("status") not in (None, "", "pending"):
            forget_points_request_summary(channel_id, message_ts)
            return

        request_id = request_record.get("id")
        if not request_id:
            return

        try:
            if _points_confirmation_recovery_enabled(settings):
                result = await client.approve_points_request(
                    int(request_id), reactor_user_id, recover_slack_confirmation=True,
                )
            else:
                result = await client.approve_points_request(int(request_id), reactor_user_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (404, 409):
                forget_points_request_summary(channel_id, message_ts)
                return
            send_dm(
                reactor_user_id,
                (
                    "I couldn't approve that points request. "
                    f"{_extract_backend_error_message(exc)}"
                ),
            )
            return
        except Exception as exc:
            send_dm(
                reactor_user_id,
                (
                    "I couldn't approve that points request just now. "
                    f"{_extract_backend_error_message(exc)}"
                ),
            )
            return

        requester = request_record.get("target_slack_id") or request_record.get("requester_slack_id")
        points = result.get("points_awarded", request_record.get("points", 0))
        reason = request_record.get("reason", "No reason provided")
        new_balance = result.get("new_balance")
        thread_ts = request_record.get("slack_thread_ts") or message_ts

        if requester:
            balance_line = (
                f"\nYour new balance is {new_balance} points."
                if new_balance is not None
                else ""
            )
            try:
                dm_response = send_dm(
                    requester,
                    (
                        f"✅ Your points request was approved. You received {points} points.\n"
                        f"Reason: {reason}{balance_line}"
                    ),
                )
                if not dm_response or not dm_response.get("ok"):
                    print("⚠️ Points approval recipient DM was not delivered")
            except Exception as exc:
                print(
                    "⚠️ Points approval recipient DM failed "
                    f"exc_type={exc.__class__.__name__}"
                )

        if result.get("slack_confirmation_queued"):
            forget_points_request_summary(channel_id, message_ts)
            return

        confirmation = post_message(
            channel=channel_id,
            text=(
                f"✅ Points request approved by <@{reactor_user_id}>.\n\n"
                f"<@{requester}> received {points} points.\n"
                f"Reason: {reason}"
            ),
            thread_ts=thread_ts,
        )
        if result.get("chat_level_up_pending") and confirmation and confirmation.get("ok"):
            for attempt in range(3):
                try:
                    await client.record_points_confirmation(
                        int(request_id), channel_id, confirmation["ts"],
                    )
                    break
                except Exception as exc:
                    if attempt == 2:
                        print(f"Roo points confirmation receipt failed: {type(exc).__name__}")
                    else:
                        await asyncio.sleep(0.2 * (2 ** attempt))
        forget_points_request_summary(channel_id, message_ts)

    except Exception as exc:
        print(f"❌ Error handling reaction approval: {exc}")


@app.post("/slack/commands")
async def slack_commands(
    request: Request,
    _verified: bool = Depends(verify_slack_signature),
):
    """Slack Slash Commands webhook."""
    form = await request.form()
    timesheet_settings = _request_settings(request)
    if form.get("command") in {"/roo", "/roo-dev"} and _is_slack_context_allowed(
        timesheet_settings, channel_id=form.get("channel_id"), user_id=form.get("user_id"), channel_type=None,
    ):
        try:
            queued = await asyncio.to_thread(
                enqueue_invoice, timesheet_settings,
                team=form.get("team_id"), actor=form.get("user_id"), channel=form.get("channel_id"),
                source_id=form.get("trigger_id"), text=form.get("text"), dm=True,
            )
            if not queued.get("handled"):
                queued = await asyncio.to_thread(
                    enqueue_timesheet, timesheet_settings,
                    team=form.get("team_id"), actor=form.get("user_id"), channel=form.get("channel_id"),
                    source_id=form.get("trigger_id"), text=form.get("text"), dm=True,
                )
        except Exception:
            raise HTTPException(status_code=503, detail="Private report request could not be saved; retry")
        if queued.get("handled"):
            return {"response_type": "ephemeral", "text": queued.get("text", "This private report request is already queued.")}
    if _is_duplicate_slack_request(request):
        print("↩️ Ignoring duplicate signed Slack command request")
        return {}
    command = form.get("command", "")
    text = form.get("text", "")
    user_id = form.get("user_id", "")
    settings = _request_settings(request)
    if not _is_slack_context_allowed(
        settings,
        channel_id=form.get("channel_id"),
        user_id=user_id,
        channel_type=None,
    ):
        return {
            "response_type": "ephemeral",
            "text": "This Roo deployment is not available in this context.",
        }
    if command in {"/roo", "/roo-dev"} and manual_time.enabled(settings):
        manual_mode = {"request points": "member", "award points": "admin"}.get(text.strip().lower())
        if manual_mode:
            return await manual_time.open_modal(settings, form, manual_mode)
    if command == "/coworking-today":
        return {
            "response_type": "ephemeral",
            "text": "Use @Roo coworking-today [YYYY-MM-DD] in a message instead.",
        }

    if settings.ROO_SURFACE == "admin":
        return {
            "response_type": "ephemeral",
            "text": (
                "Admin Roo slash commands are not enabled in this "
                "read-only pilot."
            ),
        }

    print(f"📨 Slash command: {command} {text} from {user_id}")

    if command == "/roo" and "connect type" in text:  # Handle other connects?
        pass

    # Handle "connect github"
    if "connect github" in text.lower():
        settings = get_settings()
        from .clients.mlai_backend import MLAIBackendClient

        try:
            client = MLAIBackendClient(
                base_url=settings.MLAI_BACKEND_URL,
                api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
            )

            # Get Auth URL
            auth_response = await client.get_github_auth_url(user_id)
            auth_url = auth_response.get("auth_url")

            if not auth_url:
                return {
                    "response_type": "ephemeral",
                    "text": "Sorry mate, I couldn't get the authorization URL. Please try again later."
                }

            return {
                "response_type": "ephemeral",
                "blocks": [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": "Click the button below to connect your GitHub account to Roo."
                        }
                    },
                    {
                        "type": "actions",
                        "elements": [
                            {
                                "type": "button",
                                "text": {
                                    "type": "plain_text",
                                    "text": "Connect GitHub",
                                    "emoji": True
                                },
                                "url": auth_url,
                                "action_id": "connect_github_cmd",
                                "style": "primary"
                            }
                        ]
                    }
                ]
            }

        except Exception as e:
            print(f"Failed to handle connect github command: {e}")
            return {
                "response_type": "ephemeral",
                "text": "Sorry mate, ran into a snag getting the connection link."
            }

    return {
        "response_type": "ephemeral",
        "text": f"Command '{command} {text}' received! (Not yet implemented)"
    }


_INTERNAL_AI_BODY_LIMIT = 16 * 1024
_ALLOWED_CONTEST_STATES = {"eligible", "locked", "awaiting_claim", "completed"}


def _require_sim_patient_bearer(request: Request, settings: Settings) -> None:
    """Authenticate the MLAI Backend -> Roo service hop in constant time."""
    expected = (settings.SIM_PATIENT_API_KEY or "").strip()
    authentication_required = settings.is_production or bool(expected)
    if not authentication_required:
        return

    header = request.headers.get("Authorization", "")
    scheme, separator, candidate = header.partition(" ")
    valid = bool(
        expected
        and separator
        and scheme.lower() == "bearer"
        and hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))
    )
    if not valid:
        # Missing and invalid credentials intentionally have one generic shape.
        raise HTTPException(status_code=401, detail="unauthorized")


async def _read_internal_json(request: Request) -> dict[str, Any]:
    """Read a small JSON object without allowing an unbounded request body."""
    content_type = request.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="application/json required")

    declared_length = request.headers.get("Content-Length")
    if declared_length:
        try:
            if int(declared_length) > _INTERNAL_AI_BODY_LIMIT:
                raise HTTPException(status_code=413, detail="request too large")
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid content length")

    body = await request.body()
    if len(body) > _INTERNAL_AI_BODY_LIMIT:
        raise HTTPException(status_code=413, detail="request too large")
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(status_code=400, detail="invalid json")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="json object required")
    return payload


def _validated_player_id(value: Any) -> str:
    """Require the UUID minted and authenticated by MLAI Backend."""
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=422, detail="player_id must be a UUID")


def _validated_question(value: Any, *, maximum: int) -> str:
    if not isinstance(value, str):
        raise HTTPException(status_code=422, detail="question required")
    question = value.strip()
    if not question or len(question) > maximum:
        raise HTTPException(status_code=422, detail=f"question required (1-{maximum} chars)")
    if any(ord(char) < 32 and char not in {"\n", "\r", "\t"} for char in question):
        raise HTTPException(status_code=422, detail="question contains control characters")
    return question


def _validated_history(value: Any) -> list[dict[str, str]]:
    """Bound the canonical gateway transcript and discard unknown fields."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise HTTPException(status_code=422, detail="history must be a list")
    result: list[dict[str, str]] = []
    for turn in value[-12:]:
        if not isinstance(turn, dict):
            raise HTTPException(status_code=422, detail="invalid history turn")
        role = str(turn.get("role") or "").strip().lower()
        text = turn.get("text")
        if role not in {"player", "patient"} or not isinstance(text, str):
            raise HTTPException(status_code=422, detail="invalid history turn")
        text = text.strip()
        if not text or len(text) > 1500:
            raise HTTPException(status_code=422, detail="invalid history turn")
        if any(ord(char) < 32 and char not in {"\n", "\r", "\t"} for char in text):
            raise HTTPException(status_code=422, detail="invalid history turn")
        result.append({"role": role, "text": text})
    return result


def _validated_contest_state(value: Any) -> Optional[dict[str, Optional[str]]]:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail="invalid contest_state")
    state = str(value.get("state") or "").strip().lower()
    if state not in _ALLOWED_CONTEST_STATES:
        raise HTTPException(status_code=422, detail="invalid contest_state")
    outcome = value.get("outcome")
    if outcome is not None and (not isinstance(outcome, str) or len(outcome) > 64):
        raise HTTPException(status_code=422, detail="invalid contest_state")
    return {"state": state, "outcome": outcome}


def _validated_case_id(value: Any, settings: Settings) -> int:
    """Resolve which contest case this request plays.

    Two wards run concurrently, so the authenticated gateway forwards the
    player's chosen case. Roo stays a second boundary: only cases in
    SIM_OPEN_CASE_IDS are selectable, and anything else is refused exactly
    like an unknown id, so hidden or retired cases can never leak dialogue
    or verdicts. An absent field keeps the pinned active case (older
    gateway payloads).
    """
    if value is None:
        return settings.SIM_ACTIVE_CASE_ID
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=422, detail="case_id must be an integer")
    if value not in settings.sim_open_case_ids:
        raise HTTPException(status_code=404, detail="unknown case_id")
    return value


def require_internal_public_roo(
    request: Request, settings: Settings, key: str | None
) -> None:
    """Authenticate internal requests to Public Roo."""
    if settings.ROO_SURFACE != "public" or not key:
        raise HTTPException(status_code=404, detail="Not found")
    authorization = request.headers.get("Authorization", "")
    expected = f"Bearer {key}"
    if not hmac.compare_digest(authorization, expected):
        raise HTTPException(
            status_code=401,
            detail="Invalid internal mention credentials",
        )


@app.post("/api/community-event")
async def community_event(request: Request, settings: Settings = Depends(get_settings)):
    """The backend identifies a source. It cannot inject a transcript or author."""
    from .community.native import NativeUnavailable
    require_internal_public_roo(request, settings, settings.ROO_NATIVE_EVENT_KEY)
    body = await request.body()
    if len(body) > 2048:
        raise HTTPException(status_code=413, detail="Invalid event")
    try:
        payload = json.loads(body)
        room_delivery.native_grant(settings, payload)
        if (set(payload) == {"installation_id", "channel_id", "source_event_id"}
                and isinstance(payload["source_event_id"], str)
                and re.fullmatch(r"[a-f0-9]{64}", payload["source_event_id"])):
            # Persist only identifiers before allowing the backend to advance.
            # Inference and the human reply grace period run asynchronously.
            await asyncio.to_thread(inbox.enqueue, settings, payload)
            start_slack_action(inbox.run(settings, payload, room_delivery.native_event))
            return {"status": "pending"}
        result = await room_delivery.native_event(settings, payload)
    except inbox.InboxUnavailable:
        raise HTTPException(status_code=503, detail="Unable to accept room event") from None
    except (ValueError, TypeError, NativeUnavailable, OSError):
        raise HTTPException(status_code=422, detail="Unverified room event") from None
    return {"status": result}


@app.post("/api/chat-command")
async def private_chat_command(
    request: Request, settings: Settings = Depends(get_settings)
):
    """Run a single member-authored command and return the reply to the composer."""
    require_internal_public_roo(request, settings, settings.ROO_PRIVATE_COMMAND_API_KEY)
    from .internal_mentions import handle_private_command

    return await handle_private_command(
        await request.json(),
        get_agent(),
        get_slack_receipt_store(str(settings.SLACK_RECEIPTS_DB_PATH)),
    )


@app.post("/api/mention")
async def api_mention(request: Request, settings: Settings = Depends(get_settings)):
    """Authenticated Public Roo entry point for trusted internal services."""
    require_internal_public_roo(request, settings, settings.INTERNAL_MENTION_API_KEY)
    from .internal_mentions import handle_internal_mention

    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid mention request")
    return await handle_internal_mention(payload, get_agent())


@app.post("/api/chat-actions")
async def api_chat_actions(request: Request, settings: Settings = Depends(get_settings)):
    """Allow the account-authenticated Chat backend to select current Roo buttons."""
    if settings.ROO_SURFACE != "public" or not settings.INTERNAL_MENTION_API_KEY:
        raise HTTPException(status_code=404, detail="Not found")
    if not hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {settings.INTERNAL_MENTION_API_KEY}"):
        raise HTTPException(status_code=401, detail="Invalid internal credentials")
    from .chat_actions import handle_chat_action
    from .slack_client import get_slack_client

    return await handle_chat_action(
        await request.json(), client=get_slack_client(),
        dispatch=lambda payload: _handle_slack_action_payload(request, payload),
    )


@app.post("/api/sim-patient")
async def api_sim_patient(
    request: Request,
    settings: Settings = Depends(require_public_surface),
):
    """Simulated-patient roleplay for the health-hack 3D ward.

    Runs a "Guess the Diagnosis" clinical case as an in-character narrator.
    Stateless: never touches game state, points, or any guess lockout.
    role="nurse" runs Dr Snow's results agent and role="clerk" runs Nurse
    Paws' observations, examination, and final-guess preparation agent.

    Auth is mandatory and fail-closed in production (optional in local dev).
    Errors: 401 bad/missing token, 404 unknown case_id, 422 missing
    question or bad role, 502 LLM failure.
    """
    _require_sim_patient_bearer(request, settings)
    payload = await _read_internal_json(request)
    question = _validated_question(payload.get("question"), maximum=500)
    player_id = _validated_player_id(payload.get("player_id"))

    raw_role = payload.get("role") or "patient"
    if not isinstance(raw_role, str):
        raise HTTPException(status_code=422, detail="invalid role")
    role = raw_role.strip().lower()
    if role not in ("patient", "nurse", "clerk"):
        raise HTTPException(
            status_code=422,
            detail="role must be 'patient', 'nurse', or 'clerk'",
        )

    history = _validated_history(payload.get("history"))
    contest_state = _validated_contest_state(payload.get("contest_state"))
    # Roo stays a second boundary: the gateway's case_id is honored only
    # within SIM_OPEN_CASE_IDS, so a payload cannot select a hidden/old
    # contest case.
    case_id = _validated_case_id(payload.get("case_id"), settings)

    from .sim_patient import handle_question

    try:
        return await handle_question(
            question=question,
            history=history,
            case_id=case_id,
            player_id=player_id,
            role=role,
            contest_state=contest_state,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        print(
            "⚠️ sim-patient LLM failure "
            f"error_type={exc.__class__.__name__}"
        )
        raise HTTPException(status_code=502, detail="patient unavailable")


@app.post("/api/diagnosis-check")
async def api_diagnosis_check(
    request: Request,
    settings: Settings = Depends(require_public_surface),
):
    """Ward-clerk diagnosis contest: adjudicate ONE guess and record it.

    Fully scripted — no LLM anywhere in this path. The playable cases are
    pinned server-side (the SIM_OPEN_CASE_IDS allowlist): the gateway forwards
    the player's chosen open case, defaulting to SIM_ACTIVE_CASE_ID, and
    hidden/retired cases are refused before anything is recorded. The verdict
    comes from the same deterministic matcher as the Slack game (check_guess)
    and is recorded to mlai-backend BEFORE being revealed: if recording fails
    we return 503 with no verdict, so the guess is neither leaked nor burned
    (the backend row is what burns the player's single guess).

    Auth mirrors /api/sim-patient (mandatory in production).
    Errors: 401 bad token, 404 non-open case_id, 422 validation, 503
    contest/record unavailable.
    """
    _require_sim_patient_bearer(request, settings)
    payload = await _read_internal_json(request)
    raw_guess = payload.get("guess")
    if not isinstance(raw_guess, str):
        raise HTTPException(status_code=422, detail="guess required (1-200 chars)")
    guess = raw_guess.strip()
    if not guess or len(guess) > 200:
        raise HTTPException(status_code=422, detail="guess required (1-200 chars)")
    client_id = _validated_player_id(payload.get("client_id"))
    case_id = _validated_case_id(payload.get("case_id"), settings)

    from .sim_patient import check_guess, load_case, record_web_guess

    try:
        case = load_case(case_id)
    except KeyError as exc:
        # Server misconfiguration (an open case missing from cases.yaml), not
        # a client error.
        print(f"⚠️ diagnosis-check: case unavailable: {exc}")
        raise HTTPException(status_code=503, detail="contest unavailable")

    is_correct = check_guess(guess, case)

    try:
        record = await record_web_guess(
            settings,
            case_id=case.get("id"),
            case_title=str(case.get("title") or f"Case {case.get('id')}"),
            client_id=client_id,
            guess_text=guess,
            is_correct=is_correct,
        )
    except Exception as exc:
        # No verdict may leak when the registry is down (free-oracle otherwise),
        # and the guess is NOT burned — nothing was recorded.
        print(f"⚠️ diagnosis-check: record failed: {exc}")
        raise HTTPException(status_code=503, detail="record_failed")

    already = bool(record.get("already_guessed"))
    stored_correct = bool(record.get("is_correct"))
    is_first_solver = bool(record.get("is_first_solver"))
    winner_taken = bool(record.get("winner_taken"))
    if already:
        result = "already_guessed"
    elif stored_correct and is_first_solver:
        result = "correct_first"
    elif stored_correct:
        result = "correct_beaten"
    else:
        result = "incorrect"

    return {
        "result": result,
        "outcome": record.get("outcome"),
        "prize_kind": record.get("prize_kind"),
        "winner_taken": winner_taken,
        "case_id": case.get("id"),
        # The STORED verdict is authoritative (covers the already_guessed resume
        # path); the primary diagnosis is no longer secret once earned.
        "diagnosis": case.get("diagnosis") if stored_correct else None,
    }


def _format_tier_display(tier: str) -> str:
    """Format tier string for display with emoji."""
    tier_lower = tier.lower().replace("_", " ")
    if "blue" in tier_lower or "tier_1" in tier_lower or "tier 1" in tier_lower:
        return "🔵 Blue Ocean"
    elif "green" in tier_lower or "tier_2" in tier_lower or "tier 2" in tier_lower:
        return "🟢 Green"
    elif "yellow" in tier_lower or "tier_3" in tier_lower or "tier 3" in tier_lower:
        return "🟡 Yellow"
    elif "red" in tier_lower or "tier_4" in tier_lower or "tier 4" in tier_lower:
        return "🔴 Red"
    return tier.replace("_", " ").title()


@app.post("/api/callbacks/content-factory")
async def content_factory_callback(
    request: Request,
    _settings: Settings = Depends(require_public_surface),
):
    """
    Handle callbacks from mlai-backend Content Factory.

    Supports:
    - topic_confirmation_request: When research is complete and topic needs confirmation
    - topic_selection: Legacy format - When a topic is proposed for user confirmation
    - article_complete: When an article has been generated
    """
    try:
        payload = await request.json()
        event_type = payload.get("type") or payload.get("event_type")
        effective_slack_user_id = _clean_slack_user_id(payload.get("slack_user_id"))
        requested_by_slack_user_id = (
            _clean_slack_user_id(payload.get("requested_by_slack_user_id"))
            or effective_slack_user_id
        )
        recipient_slack_user_id = requested_by_slack_user_id or effective_slack_user_id

        print(
            "🏭 Content Factory event: "
            f"{event_type} for effective={effective_slack_user_id} recipient={recipient_slack_user_id}"
        )

        if event_type in {"scan_complete", "scaffold_complete", "generation_failed"}:
            if not _matches_pending_callback(payload, event_type, requested_by_slack_user_id, effective_slack_user_id):
                return {"status": "ok"}

        # Handle new topic_confirmation_request format
        if event_type == "topic_confirmation_request":
            job_id = payload.get("job_id")
            domain = payload.get("domain")
            data = payload.get("data", {})

            keyword = data.get("selected_keyword")
            reason = data.get("selection_reason", "")
            metrics = data.get("metrics", {})
            volume = metrics.get("volume", 0)
            difficulty = metrics.get("difficulty", 0)
            tier = metrics.get("tier", "")
            score = metrics.get("score", 0)
            alternatives = data.get("alternatives", [])

            # Format tier for display
            tier_display = _format_tier_display(tier)

            # Build Block Kit message matching the specification
            blocks = [
                {
                    "type": "header",
                    "text": {
                        "type": "plain_text",
                        "text": "📊 Content Research Complete",
                        "emoji": True
                    }
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*Recommended Topic:* `{keyword}`\n\nI found this topic has high potential for *{domain}*."
                    }
                },
                {
                    "type": "section",
                    "fields": [
                        {
                            "type": "mrkdwn",
                            "text": f"*Volume:*\n{volume:,}/mo"
                        },
                        {
                            "type": "mrkdwn",
                            "text": f"*Difficulty:*\n{difficulty}/100"
                        },
                        {
                            "type": "mrkdwn",
                            "text": f"*Tier:*\n{tier_display}"
                        },
                        {
                            "type": "mrkdwn",
                            "text": f"*Opportunity Score:*\n{score}"
                        }
                    ]
                }
            ]

            # Add alternatives section if present
            if alternatives:
                alt_text = "*Alternatives:*\n" + "\n".join(f"• {alt}" for alt in alternatives)
                blocks.append({
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": alt_text
                    }
                })

            # Build action elements
            action_elements = [
                {
                    "type": "button",
                    "text": {
                        "type": "plain_text",
                        "text": "✅ Write This Article",
                        "emoji": True
                    },
                    "style": "primary",
                    "value": json.dumps(
                        _content_factory_identity_payload(
                            requested_by_slack_user_id=requested_by_slack_user_id,
                            effective_slack_user_id=effective_slack_user_id,
                            action="confirm_topic",
                            keyword=keyword,
                            job_id=job_id,
                            domain=domain,
                        )
                    ),
                    "action_id": "confirm_topic"
                }
            ]

            # Add static_select dropdown for alternatives if present
            if alternatives:
                alt_options = [
                    {
                        "text": {
                            "type": "plain_text",
                            "text": alt[:75]  # Slack limit for option text
                        },
                        "value": json.dumps(
                            _content_factory_identity_payload(
                                requested_by_slack_user_id=requested_by_slack_user_id,
                                effective_slack_user_id=effective_slack_user_id,
                                action="confirm_topic",
                                keyword=alt,
                                job_id=job_id,
                                domain=domain,
                            )
                        ),
                    }
                    for alt in alternatives[:10]  # Limit to 10 options
                ]
                action_elements.append({
                    "type": "static_select",
                    "placeholder": {
                        "type": "plain_text",
                        "text": "Pick Alternative",
                        "emoji": True
                    },
                    "options": alt_options,
                    "action_id": "select_alternative"
                })

            # Add cancel button
            action_elements.append({
                "type": "button",
                "text": {
                    "type": "plain_text",
                    "text": "❌ Cancel",
                    "emoji": True
                },
                "style": "danger",
                "value": json.dumps(
                    _content_factory_identity_payload(
                        requested_by_slack_user_id=requested_by_slack_user_id,
                        effective_slack_user_id=effective_slack_user_id,
                        action="cancel_topic",
                        job_id=job_id,
                        domain=domain,
                    )
                ),
                "action_id": "cancel_topic"
            })

            blocks.append({
                "type": "actions",
                "block_id": "topic_confirmation_actions",
                "elements": action_elements
            })

            # Send DM
            dm_channel = from_slack_client_open_dm(recipient_slack_user_id)
            if dm_channel:
                post_message(
                    channel=dm_channel,
                    text=f"Content research complete. Recommended topic: {keyword}",
                    blocks=blocks
                )
            return {"status": "ok"}

        # Handle legacy topic_selection format for backwards compatibility
        elif event_type == "topic_selection":
            selection = payload.get("selection", {})
            keyword = selection.get("selected_keyword")
            reason = selection.get("selection_reason")
            volume = selection.get("volume")
            difficulty = selection.get("difficulty")
            tier = selection.get("tier", "")
            score = selection.get("opportunity_index")
            alternatives = selection.get("top_alternatives", [])
            job_id = payload.get("job_id")
            domain = payload.get("domain")

            tier_display = _format_tier_display(tier)

            # Use the new Block Kit format for legacy events too
            blocks = [
                {
                    "type": "header",
                    "text": {
                        "type": "plain_text",
                        "text": "📊 Content Research Complete",
                        "emoji": True
                    }
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*Recommended Topic:* `{keyword}`\n\nI found this topic has high potential for *{domain}*."
                    }
                },
                {
                    "type": "section",
                    "fields": [
                        {
                            "type": "mrkdwn",
                            "text": f"*Volume:*\n{volume:,}/mo" if volume else "*Volume:*\n--"
                        },
                        {
                            "type": "mrkdwn",
                            "text": f"*Difficulty:*\n{difficulty}/100" if difficulty else "*Difficulty:*\n--"
                        },
                        {
                            "type": "mrkdwn",
                            "text": f"*Tier:*\n{tier_display}"
                        },
                        {
                            "type": "mrkdwn",
                            "text": f"*Opportunity Score:*\n{score}" if score else "*Opportunity Score:*\n--"
                        }
                    ]
                }
            ]

            if alternatives:
                alt_text = "*Alternatives:*\n" + "\n".join(f"• {alt}" for alt in alternatives)
                blocks.append({
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": alt_text
                    }
                })

            action_elements = [
                {
                    "type": "button",
                    "text": {
                        "type": "plain_text",
                        "text": "✅ Write This Article",
                        "emoji": True
                    },
                    "style": "primary",
                    "value": json.dumps(
                        _content_factory_identity_payload(
                            requested_by_slack_user_id=requested_by_slack_user_id,
                            effective_slack_user_id=effective_slack_user_id,
                            action="confirm_topic",
                            keyword=keyword,
                            job_id=job_id,
                            domain=domain,
                        )
                    ),
                    "action_id": "confirm_topic"
                }
            ]

            if alternatives:
                alt_options = [
                    {
                        "text": {
                            "type": "plain_text",
                            "text": alt[:75]
                        },
                        "value": json.dumps(
                            _content_factory_identity_payload(
                                requested_by_slack_user_id=requested_by_slack_user_id,
                                effective_slack_user_id=effective_slack_user_id,
                                action="confirm_topic",
                                keyword=alt,
                                job_id=job_id,
                                domain=domain,
                            )
                        ),
                    }
                    for alt in alternatives[:10]
                ]
                action_elements.append({
                    "type": "static_select",
                    "placeholder": {
                        "type": "plain_text",
                        "text": "Pick Alternative",
                        "emoji": True
                    },
                    "options": alt_options,
                    "action_id": "select_alternative"
                })

            action_elements.append({
                "type": "button",
                "text": {
                    "type": "plain_text",
                    "text": "❌ Cancel",
                    "emoji": True
                },
                "style": "danger",
                "value": json.dumps(
                    _content_factory_identity_payload(
                        requested_by_slack_user_id=requested_by_slack_user_id,
                        effective_slack_user_id=effective_slack_user_id,
                        action="cancel_topic",
                        job_id=job_id,
                        domain=domain,
                    )
                ),
                "action_id": "cancel_topic"
            })

            blocks.append({
                "type": "actions",
                "block_id": "topic_confirmation_actions",
                "elements": action_elements
            })

            dm_channel = from_slack_client_open_dm(recipient_slack_user_id)
            if dm_channel:
                post_message(
                    channel=dm_channel,
                    text=f"Topic selected: {keyword}",
                    blocks=blocks
                )
            return {"status": "ok"}

        elif event_type == "article_complete":
            article_url = payload.get("article_url")
            pr_url = payload.get("pr_url")
            domain = payload.get("domain")
            topic = payload.get("topic", "")

            blocks = [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": "**✅ Article Published!**"
                    }
                },
                {
                    "type": "section",
                    "fields": [
                        {
                            "type": "mrkdwn",
                            "text": f"*Topic:*\n{topic}" if topic else f"*Domain:*\n{domain}"
                        },
                        {
                            "type": "mrkdwn",
                            "text": f"*URL:*\n<{article_url}|View Article>"
                        }
                    ]
                },
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*PR:* <{pr_url}|View Pull Request>"
                    }
                }
            ]

            dm_channel = from_slack_client_open_dm(recipient_slack_user_id)
            if dm_channel:
                post_message(
                    channel=dm_channel,
                    text=f"Article published: {article_url}",
                    blocks=blocks
                )
            return {"status": "ok"}

        elif event_type == "scan_complete":
            job_id = payload.get("job_id")
            run_id = payload.get("run_id") or job_id
            domain = payload.get("domain")
            channel_id = payload.get("channel_id")
            thread_ts = payload.get("thread_ts")
            components_count = payload.get("components_count", 0)
            component_names = payload.get("component_names", [])
            pillar_count = payload.get("pillar_count")
            pillar_names = payload.get("pillar_names")
            requested_action = str(payload.get("requested_action") or "").strip()
            scaffold_status = str(payload.get("scaffold_status") or "").strip()
            scaffold_queued = bool(payload.get("scaffold_queued"))
            scaffold_job_id = str(payload.get("scaffold_job_id") or "").strip()
            article_system = payload.get("article_system") if isinstance(payload.get("article_system"), dict) else {}
            registry_target = _best_registry_driven_target(payload.get("publish_targets"), payload, article_system)
            registry_target_ready = _registry_target_publish_ready(registry_target)
            registry_summary = (
                _registry_target_summary(
                    domain=domain,
                    target=registry_target,
                    article_system=article_system,
                )
                if registry_target
                else ""
            )
            approval_required = (
                requested_action == "scaffold_publish_route"
                and scaffold_status == "approval_required"
            )

            print(f"📦 Scan complete for {domain}: {components_count} components, {pillar_count} pillars")
            _remember_content_thread_context(
                channel_id,
                thread_ts,
                domain,
                "scan",
                requested_by_slack_user_id=requested_by_slack_user_id,
                effective_slack_user_id=effective_slack_user_id,
            )

            scan_generation = _saved_content_factory_generation(channel_id, thread_ts)
            scan_revision = (
                {"identity_revision": scan_generation["identity_revision"]}
                if scan_generation and scan_generation.get("identity_revision") else {}
            )

            if components_count > 0:
                # Build component summary: "ArticleHeroHeader, ArticleCard, ArticleFAQ, +27 more"
                shown_names = component_names[:3]
                component_summary = ", ".join(shown_names)
                remaining = components_count - len(shown_names)
                if remaining > 0:
                    component_summary += f", +{remaining} more"

                summary = f"I've analysed your codebase and generated:\n• *{components_count} article components* ({component_summary})"

                if pillar_count and pillar_names:
                    pillar_list = ", ".join(pillar_names)
                    summary += f"\n• *{pillar_count} content pillars:* {pillar_list}"
                elif pillar_count:
                    summary += f"\n• *{pillar_count} content pillars*"

                if approval_required:
                    blocks = [
                        {
                            "type": "section",
                            "text": {
                                "type": "mrkdwn",
                                "text": f"✅ *Scan complete for {domain}*\n\n{summary}"
                            }
                        },
                        {
                            "type": "section",
                            "text": {
                                "type": "mrkdwn",
                                "text": "Ready to create your articles directory? This will open a PR with:\n- An articles listing page\n- All {0} reusable components\n- A demo article showcasing how they look".format(components_count)
                            }
                        },
                        {
                            "type": "actions",
                            "block_id": "scaffold_actions",
                            "elements": [
                                {
                                    "type": "button",
                                    "text": {
                                        "type": "plain_text",
                                        "text": "Create Articles Directory",
                                        "emoji": True
                                    },
                                    "style": "primary",
                                    "value": json.dumps(
                                        _content_factory_identity_payload(
                                            requested_by_slack_user_id=requested_by_slack_user_id,
                                            effective_slack_user_id=effective_slack_user_id,
                                            domain=domain,
                                            channel_id=channel_id,
                                            thread_ts=thread_ts,
                                            scan_run_id=run_id,
                                            **scan_revision,
                                            client_request_id=f"content-factory-{uuid4().hex}",
                                        )
                                    ),
                                    "action_id": "scaffold_confirm"
                                },
                                {
                                    "type": "button",
                                    "text": {
                                        "type": "plain_text",
                                        "text": "Not Now",
                                        "emoji": True
                                    },
                                    "value": json.dumps(
                                        _content_factory_identity_payload(
                                            requested_by_slack_user_id=requested_by_slack_user_id,
                                            effective_slack_user_id=effective_slack_user_id,
                                            domain=domain,
                                            channel_id=channel_id,
                                            thread_ts=thread_ts,
                                            scan_run_id=run_id,
                                            **scan_revision,
                                        )
                                    ),
                                    "action_id": "scaffold_skip"
                                }
                            ]
                        }
                    ]
                else:
                    detail_text = (
                        registry_summary
                        if registry_summary
                        else "Scan completed successfully. If you need an articles directory scaffold, run a fresh scan so Roo can request approval-first scaffolding."
                    )
                    blocks = [
                        {
                            "type": "section",
                            "text": {
                                "type": "mrkdwn",
                                "text": f"✅ *Scan complete for {domain}*\n\n{summary}"
                            }
                        },
                        {
                            "type": "section",
                            "text": {
                                "type": "mrkdwn",
                                "text": detail_text
                            }
                        }
                    ]
            else:
                no_component_text = (
                    f"✅ *Scan complete for {domain}*\n\n{registry_summary}"
                    if registry_summary
                    else f"✅ *Scan complete for {domain}*\n\nNo new components were detected."
                )
                blocks = [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": no_component_text
                        }
                    }
                ]

            # Post in thread if context available, otherwise DM
            if channel_id and thread_ts:
                try:
                    post_message(
                        channel=channel_id,
                        text=f"Scan complete for {domain}",
                        thread_ts=thread_ts,
                        blocks=blocks
                    )
                    print(f"✅ Posted scan results to thread {thread_ts}")
                except Exception as e:
                    print(f"⚠️ Failed to post in thread, falling back to DM: {e}")
                    dm_channel = from_slack_client_open_dm(recipient_slack_user_id)
                    if dm_channel:
                        post_message(
                            channel=dm_channel,
                            text=f"Scan complete for {domain}",
                            blocks=blocks
                        )
            else:
                # Fallback to DM
                print(f"⚠️ No thread context, sending DM to {recipient_slack_user_id}")
                dm_channel = from_slack_client_open_dm(recipient_slack_user_id)
                if dm_channel:
                    post_message(
                        channel=dm_channel,
                        text=f"Scan complete for {domain}",
                        blocks=blocks
                    )

            # Auto-continue: check for pending intent after scan completes
            pending = _get_pending_intent(
                requested_by_slack_user_id,
                domain,
                effective_slack_user_id=effective_slack_user_id,
                job_id=job_id,
                wait_for="scan_complete",
            )
            if pending:
                pending_action = pending.get("action")
                intent_channel = pending.get("channel_id") or channel_id
                intent_thread = pending.get("thread_ts") or thread_ts
                pending_requested_by_slack_user_id = str(
                    pending.get("requested_by_slack_user_id") or requested_by_slack_user_id or ""
                ).strip()
                pending_effective_slack_user_id = str(
                    pending.get("effective_slack_user_id") or effective_slack_user_id or ""
                ).strip()

                if approval_required and pending_action in ("scaffold", "write"):
                    print(f"⏸️ Waiting for scaffold approval before continuing {pending_action} for {domain}")
                elif pending_action in ("scaffold", "write"):
                    if scaffold_queued:
                        print(f"⏳ Scan already queued scaffold for {domain}; waiting for scaffold completion")
                        if pending_action == "write":
                            _remember_pending_intent(
                                pending_requested_by_slack_user_id,
                                domain,
                                effective_slack_user_id=pending_effective_slack_user_id,
                                intent_data=pending,
                                channel_id=intent_channel,
                                thread_ts=intent_thread,
                                wait_for="scaffold_complete",
                                job_id=scaffold_job_id or None,
                                clear_job_id=True,
                            )
                            if intent_channel:
                                post_message(
                                    channel=intent_channel,
                                    thread_ts=intent_thread,
                                    text=f"📁 Scan complete! I’m waiting for the articles directory PR for *{domain}* before continuing your article request."
                                )
                        else:
                            _get_pending_intent(
                                pending_requested_by_slack_user_id,
                                domain,
                                effective_slack_user_id=pending_effective_slack_user_id,
                                job_id=job_id,
                                wait_for="scan_complete",
                                consume=True,
                            )
                            if intent_channel:
                                post_message(
                                    channel=intent_channel,
                                    thread_ts=intent_thread,
                                    text=f"📁 Scan complete! The articles directory setup is already queued for *{domain}*."
                                )
                    elif scaffold_status == "not_needed" or registry_target_ready:
                        consumed = _get_pending_intent(
                            pending_requested_by_slack_user_id,
                            domain,
                            effective_slack_user_id=pending_effective_slack_user_id,
                            job_id=job_id,
                            wait_for="scan_complete",
                            consume=True,
                        )
                        if consumed is None:
                            return {"status": "ok"}
                        if pending_action == "write":
                            await _trigger_article_generation_from_pending(
                                consumed,
                                requested_by_slack_user_id=pending_requested_by_slack_user_id,
                                effective_slack_user_id=pending_effective_slack_user_id,
                                domain=domain,
                                fallback_channel_id=channel_id,
                                fallback_thread_ts=thread_ts,
                            )
                        elif intent_channel:
                            post_message(
                                channel=intent_channel,
                                thread_ts=intent_thread,
                                text=(
                                    f"Scan complete. Your repo already has the publish route Roo needs for *{domain}*."
                                    if not registry_target_ready
                                    else f"Scan complete. Roo found a publish-ready registry-driven SEO system for *{domain}*."
                                )
                            )
                    elif registry_target:
                        _get_pending_intent(
                            pending_requested_by_slack_user_id,
                            domain,
                            effective_slack_user_id=pending_effective_slack_user_id,
                            job_id=job_id,
                            wait_for="scan_complete",
                            consume=True,
                        )
                        print(f"Registry-driven target for {domain} is not publish-ready; not auto-triggering scaffold")
                        if intent_channel:
                            post_message(
                                channel=intent_channel,
                                thread_ts=intent_thread,
                                text=registry_summary,
                            )
                    else:
                        _get_pending_intent(
                            pending_requested_by_slack_user_id,
                            domain,
                            effective_slack_user_id=pending_effective_slack_user_id,
                            job_id=job_id,
                            wait_for="scan_complete",
                            consume=True,
                        )
                        print(
                            f"⚠️ Scan for {domain} did not provide approval-ready scaffold metadata "
                            f"(scaffold_status={scaffold_status or 'unknown'}); not auto-triggering scaffold"
                        )
                        if intent_channel:
                            post_message(
                                channel=intent_channel,
                                thread_ts=intent_thread,
                                text=(
                                    f"⚠️ I need a fresh scan result with scaffold approval metadata before I can continue for *{domain}*. "
                                    f"Please run the scan again."
                                ),
                            )

            return {"status": "ok"}

        elif event_type == "scaffold_complete":
            job_id = payload.get("job_id")
            domain = payload.get("domain")
            channel_id = payload.get("channel_id")
            thread_ts = payload.get("thread_ts")
            pr_url = payload.get("pr_url")
            files_created = payload.get("files_created", 0)
            pillar_count = payload.get("pillar_count", 0)
            component_count = payload.get("component_count", 0)
            already_exists = payload.get("already_exists", False)
            preview_url = payload.get("preview_url")
            build_verified = payload.get("build_verified", False)
            client_request_id = _content_factory_client_request_id(payload.get("client_request_id"))

            print(f"📁 Scaffold complete for {domain}: PR={pr_url}")
            _remember_content_thread_context(
                channel_id,
                thread_ts,
                domain,
                "scaffold",
                requested_by_slack_user_id=requested_by_slack_user_id,
                effective_slack_user_id=effective_slack_user_id,
            )
            scaffold_workflow_generation = _saved_content_factory_generation(
                channel_id, thread_ts,
            )

            if already_exists:
                detail_lines = []
                if pr_url:
                    detail_lines.append(f"• PR: <{pr_url}|View pull request>")
                if preview_url:
                    detail_lines.append(f"• Preview: <{preview_url}|View live preview> :eyes:")
                details = f"\n\n" + "\n".join(detail_lines) if detail_lines else ""
                blocks = [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"ℹ️ Articles directory already exists - no changes needed.{details}"
                        }
                    }
                ]
            elif pr_url:
                details = (
                    f"• {files_created} files created ({component_count} components, {pillar_count} content pillars)"
                    if files_created
                    else f"• Reused the existing scaffold branch/PR ({component_count} components, {pillar_count} content pillars)"
                )
                details += f"\n• PR: <{pr_url}|View pull request>"
                details += (
                    "\n• Build: Passed :white_check_mark:"
                    if build_verified
                    else "\n• Build: Not verified"
                )

                if preview_url:
                    preview_label = "View live preview"
                    if "stackblitz.com" in preview_url:
                        preview_label += " (may take a moment to load)"
                    details += f"\n• Preview: <{preview_url}|{preview_label}> :eyes:"

                extra_sections = []
                if preview_url:
                    extra_sections.append({
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": "Check out the demo article in the preview to see how your components look!\n_Note: Preview may take a moment to load._"
                        }
                    })

                blocks = [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"✅ *Articles directory created for {domain}*\n\n{details}"
                        }
                    },
                    *extra_sections,
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": "Ready to write your first article?"
                        }
                    },
                    {
                        "type": "actions",
                        "block_id": "write_article_actions",
                        "elements": [
                            {
                                "type": "button",
                                "text": {
                                    "type": "plain_text",
                                    "text": "Write First Article",
                                    "emoji": True
                                },
                                "style": "primary",
                                "value": json.dumps(
                                    _content_factory_identity_payload(
                                        requested_by_slack_user_id=requested_by_slack_user_id,
                                        effective_slack_user_id=effective_slack_user_id,
                                        domain=domain,
                                        channel_id=channel_id,
                                        thread_ts=thread_ts,
                                        client_request_id=client_request_id,
                                        **({
                                            "identity_revision": scaffold_workflow_generation["identity_revision"]
                                        } if scaffold_workflow_generation else {}),
                                    )
                                ),
                                "action_id": "write_first_article"
                            },
                            {
                                "type": "button",
                                "text": {
                                    "type": "plain_text",
                                    "text": "Not Now",
                                    "emoji": True
                                },
                                "value": json.dumps(
                                    _content_factory_identity_payload(
                                        requested_by_slack_user_id=requested_by_slack_user_id,
                                        effective_slack_user_id=effective_slack_user_id,
                                        domain=domain,
                                    )
                                ),
                                "action_id": "write_article_skip"
                            }
                        ]
                    }
                ]
            else:
                blocks = [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"📁 Articles directory scaffolded for *{domain}*, but the PR could not be created. Check your repo for a `feature/articles-scaffolding` branch."
                        }
                    }
                ]

            # Post in thread if context available, otherwise DM
            if channel_id and thread_ts:
                try:
                    post_message(
                        channel=channel_id,
                        text=f"Scaffold complete for {domain}",
                        thread_ts=thread_ts,
                        blocks=blocks
                    )
                    print(f"✅ Posted scaffold results to thread {thread_ts}")
                except Exception as e:
                    print(f"⚠️ Failed to post in thread, falling back to DM: {e}")
                    dm_channel = from_slack_client_open_dm(recipient_slack_user_id)
                    if dm_channel:
                        post_message(
                            channel=dm_channel,
                            text=f"Scaffold complete for {domain}",
                            blocks=blocks
                        )
            else:
                # Fallback to DM
                print(f"⚠️ No thread context, sending DM to {recipient_slack_user_id}")
                dm_channel = from_slack_client_open_dm(recipient_slack_user_id)
                if dm_channel:
                    post_message(
                        channel=dm_channel,
                        text=f"Scaffold complete for {domain}",
                        blocks=blocks
                    )

            # Auto-continue: check for pending write intent after scaffold completes
            pending = _get_pending_intent(
                requested_by_slack_user_id,
                domain,
                effective_slack_user_id=effective_slack_user_id,
                job_id=job_id,
                wait_for="scaffold_complete",
                consume=True,
            )
            if pending and pending.get("action") == "write":
                await _trigger_article_generation_from_pending(
                    pending,
                    requested_by_slack_user_id=str(
                        pending.get("requested_by_slack_user_id") or requested_by_slack_user_id or ""
                    ).strip(),
                    effective_slack_user_id=str(
                        pending.get("effective_slack_user_id") or effective_slack_user_id or ""
                    ).strip(),
                    domain=domain,
                    fallback_channel_id=channel_id,
                    fallback_thread_ts=thread_ts,
                )

            return {"status": "ok"}

        elif event_type == "generation_failed":
            job_id = payload.get("job_id")
            domain = payload.get("domain")
            channel_id = payload.get("channel_id")
            thread_ts = payload.get("thread_ts")
            error_message = payload.get("error_message") or payload.get("error", "Unknown error")
            error_code = payload.get("error_code")
            stage = payload.get("stage", "generation")  # scan, scaffold, generation

            print(f"❌ Generation failed for {domain} at {stage}: {error_message} (code: {error_code})")
            wait_for = {
                "scan": "scan_complete",
                "scaffold": "scaffold_complete",
            }.get(stage)
            if wait_for:
                cleared_pending = _get_pending_intent(
                    requested_by_slack_user_id,
                    domain,
                    effective_slack_user_id=effective_slack_user_id,
                    job_id=job_id,
                    wait_for=wait_for,
                    consume=True,
                )
                if cleared_pending:
                    print(
                        "🧹 Cleared pending intent after "
                        f"{stage} failure for {requested_by_slack_user_id}:{effective_slack_user_id}:{domain}"
                    )

            # Provide specific error messages based on error_code
            if error_code == "INVALID_CREDENTIALS":
                if _is_delegated_content_factory_request(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ):
                    user_message = _delegated_content_factory_auth_error_text(
                        effective_slack_user_id=effective_slack_user_id,
                        domain=domain,
                    )
                    auth_url = None
                else:
                    user_message = "❌ I need fresh GitHub access. Please reconnect your GitHub account to continue."
                    # Fetch auth URL so we can show a reconnect button
                    try:
                        from .clients.mlai_backend import MLAIBackendClient
                        settings = get_settings()
                        auth_client = MLAIBackendClient(
                            base_url=settings.MLAI_BACKEND_URL,
                            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
                        )
                        auth_response = await auth_client.get_github_auth_url(
                            effective_slack_user_id,
                            domain=domain,
                        )
                        auth_url = auth_response.get("auth_url")
                    except Exception as auth_err:
                        print(f"⚠️ Failed to fetch auth URL: {auth_err}")
                        auth_url = None

                blocks = [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": user_message
                        }
                    }
                ]
                if auth_url:
                    blocks.append({
                        "type": "actions",
                        "elements": [
                            {
                                "type": "button",
                                "text": {
                                    "type": "plain_text",
                                    "text": "Re-connect GitHub",
                                    "emoji": True
                                },
                                "url": auth_url,
                                "action_id": "connect_github",
                                "style": "danger"
                            },
                            {
                                "type": "button",
                                "text": {
                                    "type": "plain_text",
                                    "text": "I've Connected - Resume",
                                    "emoji": True
                                },
                                "action_id": "resume_scan",
                                "value": json.dumps(
                                    _content_factory_identity_payload(
                                        requested_by_slack_user_id=requested_by_slack_user_id,
                                        effective_slack_user_id=effective_slack_user_id,
                                        domain=domain,
                                    )
                                ),
                                "style": "primary"
                            }
                        ]
                    })
            elif error_code == "MISSING_CONFIG":
                user_message = "❌ I don't have scan data for this site. Let me run a scan first."
                blocks = [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": user_message
                        }
                    }
                ]
            else:
                user_message = f"❌ Something went wrong setting up the articles directory: {error_message}\n\nLet me know if you'd like to try again."
                blocks = [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": user_message
                        }
                    }
                ]

            # Post in thread if context available, otherwise DM
            if channel_id and thread_ts:
                try:
                    post_message(
                        channel=channel_id,
                        text=f"Error during {stage}",
                        thread_ts=thread_ts,
                        blocks=blocks
                    )
                    print(f"✅ Posted error to thread {thread_ts}")
                except Exception as e:
                    print(f"⚠️ Failed to post in thread, falling back to DM: {e}")
                    dm_channel = from_slack_client_open_dm(recipient_slack_user_id)
                    if dm_channel:
                        post_message(
                            channel=dm_channel,
                            text=f"Error during {stage}",
                            blocks=blocks
                        )
            else:
                # Fallback to DM
                print(f"⚠️ No thread context, sending DM to {recipient_slack_user_id}")
                dm_channel = from_slack_client_open_dm(recipient_slack_user_id)
                if dm_channel:
                    post_message(
                        channel=dm_channel,
                        text=f"Error during {stage}",
                        blocks=blocks
                    )

            return {"status": "ok"}

    except Exception as e:
        print(f"❌ Error handling content factory callback: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))

    return {"status": "ignored"}


# Import helper to avoid circular imports if needed, or just use existing
from .slack_client import open_dm as from_slack_client_open_dm


async def _record_admin_brain_feedback(
    *,
    settings: Settings,
    user_id: str,
    team_id: str,
    channel_id: str,
    thread_ts: str,
    feedback: dict[str, str],
    feedback_type: str,
    correction_text: Optional[str] = None,
) -> None:
    """Record signed Slack feedback with a fresh actor assertion."""

    query_id = str(feedback.get("query_id") or "").strip()
    claim_id = str(feedback.get("claim_id") or "").strip() or None
    requester_user_id = str(
        feedback.get("requester_user_id") or ""
    ).strip()
    if not query_id or requester_user_id != user_id:
        if channel_id:
            post_message(
                channel=channel_id,
                thread_ts=thread_ts or None,
                text=(
                    "Only the person who requested this Admin Roo answer "
                    "can submit its feedback."
                ),
            )
        return
    if feedback_type == "incorrect" and (
        not claim_id or not correction_text
    ):
        if channel_id:
            post_message(
                channel=channel_id,
                thread_ts=thread_ts or None,
                text=(
                    "I need the specific correction before I can send "
                    "this answer for review."
                ),
            )
        return

    context = BackendActorContext(
        slack_team_id=team_id,
        acting_slack_user_id=user_id,
        slack_channel_id=channel_id,
        slack_thread_ts=thread_ts,
        event_id=f"Ia{uuid4().hex}",
    )
    try:
        from .clients.mlai_backend import MLAIBackendClient

        with use_backend_actor_context(context):
            client = MLAIBackendClient(
                base_url=settings.MLAI_BACKEND_URL,
                service_principal_key=settings.ORG_BRAIN_API_KEY,
                surface=settings.ROO_SURFACE,
            )
            await client.submit_org_memory_feedback(
                query_id=query_id,
                feedback_type=feedback_type,
                claim_id=claim_id,
                correction_text=correction_text,
                timeout=float(
                    settings.ORG_BRAIN_BACKEND_TIMEOUT_SECONDS
                ),
            )
    except Exception as exc:
        print(
            "ADMIN_BRAIN_FEEDBACK_FAILED "
            f"error={exc.__class__.__name__} query_id={query_id}"
        )
        if channel_id:
            post_message(
                channel=channel_id,
                thread_ts=thread_ts or None,
                text=(
                    "I couldn't record that Admin Roo feedback just now. "
                    "The answer itself was not changed."
                ),
            )
        return

    acknowledgement = {
        "relevant": "Thanks — I recorded this answer as helpful.",
        "stale": "Thanks — I flagged this answer as potentially stale.",
        "missing": (
            "Thanks — I recorded that this answer is missing context."
        ),
        "incorrect": (
            "Thanks — I sent your correction to the organisational-memory "
            "review queue."
        ),
    }.get(feedback_type, "Thanks — I recorded your feedback.")
    if channel_id:
        post_message(
            channel=channel_id,
            thread_ts=thread_ts or None,
            text=acknowledgement,
        )


async def _record_unified_admin_brain_feedback(
    *,
    settings: Settings,
    user_id: str,
    team_id: str,
    channel_id: str,
    thread_ts: str,
    feedback: dict[str, str],
    feedback_type: str,
    correction_text: Optional[str] = None,
) -> None:
    """Re-authorize and relay Admin feedback without exposing its credential."""

    query_id = str(feedback.get("query_id") or "").strip()
    claim_id = str(feedback.get("claim_id") or "").strip() or None
    requester_user_id = str(feedback.get("requester_user_id") or "").strip()
    if not query_id or requester_user_id != user_id:
        message = "Only the person who requested this answer can submit its feedback."
    elif feedback_type == "incorrect" and (not claim_id or not correction_text):
        message = "I need the specific correction before I can send this answer for review."
    else:
        context = BackendActorContext(
            slack_team_id=team_id,
            acting_slack_user_id=user_id,
            slack_channel_id=channel_id,
            slack_thread_ts=thread_ts,
            event_id=f"Ia{uuid4().hex}",
        )
        try:
            from .clients.mlai_backend import MLAIBackendClient

            eligibility = await MLAIBackendClient(
                base_url=settings.MLAI_BACKEND_URL,
                service_principal_key=settings.ORG_BRAIN_ROUTER_API_KEY,
                surface="gateway",
                actor_context=context,
            ).get_admin_routing_eligibility()
            if not bool(eligibility.get("admin_brain_eligible")):
                message = "Your current Roo access does not allow internal-memory feedback."
            else:
                response = await AdminDispatchClient(
                    base_url=settings.ROO_ADMIN_INTERNAL_URL,
                    secret=settings.ROO_ADMIN_DISPATCH_SECRET,
                    timeout=float(settings.ORG_BRAIN_BACKEND_TIMEOUT_SECONDS) + 5,
                ).dispatch(
                    kind="feedback",
                    context=context,
                    payload={
                        "query_id": query_id,
                        "claim_id": claim_id or "",
                        "feedback_type": feedback_type,
                        "correction_text": correction_text or "",
                        "requester_user_id": requester_user_id,
                    },
                )
                destination = response.get("destination") or {}
                if (
                    destination.get("channel_id") != channel_id
                    or str(destination.get("thread_ts") or "") != str(thread_ts or "")
                    or destination.get("requester_user_id") != user_id
                ):
                    raise ValueError("Admin feedback response destination did not match")
                message = str(response.get("message") or "").strip()
                if not message:
                    raise ValueError("Admin feedback response was empty")
        except Exception as exc:
            print(
                "UNIFIED_ADMIN_BRAIN_FEEDBACK_FAILED "
                f"error={exc.__class__.__name__} query_id={query_id}"
            )
            message = (
                "I couldn't record that internal-memory feedback just now. "
                "The answer itself was not changed."
            )

    if channel_id:
        post_message(
            channel=channel_id,
            thread_ts=thread_ts or None,
            text=message,
        )


def _open_admin_brain_correction_modal(
    *,
    payload: dict,
    action: dict,
    user_id: str,
    team_id: str,
    channel_id: str,
    thread_ts: str,
) -> None:
    feedback = parse_feedback_value(action.get("value"))
    if feedback.get("requester_user_id") != user_id:
        if channel_id:
            post_message(
                channel=channel_id,
                thread_ts=thread_ts or None,
                text=(
                    "Only the person who requested this Admin Roo answer "
                    "can correct it."
                ),
            )
        return
    if not feedback.get("query_id") or not feedback.get("claim_id"):
        if channel_id:
            post_message(
                channel=channel_id,
                thread_ts=thread_ts or None,
                text=(
                    "This answer doesn't contain a reviewable claim. "
                    "Use Missing context instead."
                ),
            )
        return
    trigger_id = str(payload.get("trigger_id") or "").strip()
    if not trigger_id:
        return
    from .slack_client import get_slack_client

    get_slack_client().views_open(
        trigger_id=trigger_id,
        view=build_incorrect_feedback_modal(
            feedback,
            team_id=team_id,
            channel_id=channel_id,
            thread_ts=thread_ts,
        ),
    )


def _open_admin_action_rejection_modal(
    *,
    payload: dict,
    action: dict,
    team_id: str,
    channel_id: str,
    thread_ts: str,
) -> None:
    proposal = parse_admin_action_value(action.get("value"))
    trigger_id = str(payload.get("trigger_id") or "").strip()
    if not proposal or not trigger_id:
        if channel_id:
            post_message(
                channel=channel_id,
                thread_ts=thread_ts or None,
                text=(
                    "This controlled-action card could not be verified. "
                    "Ask Admin Roo to open the proposal again."
                ),
            )
        return
    from .slack_client import get_slack_client

    get_slack_client().views_open(
        trigger_id=trigger_id,
        view=build_admin_action_reject_modal(
            proposal,
            team_id=team_id,
            channel_id=channel_id,
            thread_ts=thread_ts,
        ),
    )


async def _review_admin_action(
    *,
    settings: Settings,
    decision: str,
    proposal_id: str,
    user_id: str,
    team_id: str,
    channel_id: str,
    thread_ts: str,
    rejection_reason: Optional[str] = None,
) -> None:
    """Re-authenticate a reviewer and defer every transition to the backend."""

    if (
        settings.ROO_SURFACE != "admin"
        or not settings.ORG_BRAIN_ACTIONS_ENABLED
        or decision not in {"approve", "reject"}
    ):
        return
    context = BackendActorContext(
        slack_team_id=team_id,
        acting_slack_user_id=user_id,
        slack_channel_id=channel_id,
        slack_thread_ts=thread_ts,
        event_id=f"Ia{uuid4().hex}",
    )
    result = None
    failure_message = ""
    try:
        from .clients.mlai_backend import MLAIBackendClient

        with use_backend_actor_context(context):
            client = MLAIBackendClient(
                base_url=settings.MLAI_BACKEND_URL,
                service_principal_key=settings.ORG_BRAIN_API_KEY,
                surface=settings.ROO_SURFACE,
            )
            timeout = float(settings.ORG_BRAIN_BACKEND_TIMEOUT_SECONDS)
            current = await client.get_org_memory_action(
                proposal_id,
                timeout=timeout,
            )
            status = str(current.get("status") or "")
            if decision == "reject":
                if status == "rejected":
                    result = current
                else:
                    result = await client.reject_org_memory_action(
                        proposal_id,
                        reason=str(rejection_reason or "").strip(),
                        idempotency_key=(
                            f"slack-reject-{proposal_id}-{user_id}"
                        ),
                        timeout=timeout,
                    )
            elif status in {"completed", "rejected", "failed", "reversed"}:
                result = current
            else:
                approved = current
                if status in {"awaiting_approval", "stale"}:
                    approved = await client.approve_org_memory_action(
                        proposal_id,
                        idempotency_key=(
                            f"slack-approve-{proposal_id}-{user_id}"
                        ),
                        timeout=timeout,
                    )
                if str(approved.get("status") or "") == "approved":
                    result = await client.execute_org_memory_action(
                        proposal_id,
                        idempotency_key=f"slack-execute-{proposal_id}",
                        timeout=timeout,
                    )
                else:
                    result = approved
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        try:
            detail = str(
                exc.response.json().get("detail") or ""
            ).strip()
        except (ValueError, AttributeError):
            detail = ""
        print(
            "ADMIN_ACTION_REVIEW_DENIED "
            f"status={status_code} decision={decision} "
            f"proposal_id={proposal_id}"
        )
        if status_code in {401, 403, 404}:
            failure_message = (
                "You are not authorised to review that controlled action, "
                "or it is no longer visible to you."
            )
        elif detail:
            failure_message = f"Nothing was changed. {detail}"
        else:
            failure_message = (
                "The action was not changed because the backend rejected "
                "the review."
            )
    except Exception as exc:
        print(
            "ADMIN_ACTION_REVIEW_FAILED "
            f"error={exc.__class__.__name__} decision={decision} "
            f"proposal_id={proposal_id}"
        )
        failure_message = (
            "The controlled-action gateway is unavailable. "
            "I did not retry or claim that anything changed."
        )

    if not channel_id:
        return
    if result is not None:
        rendered = build_admin_action_response(result)
        post_message(
            channel=channel_id,
            thread_ts=thread_ts or None,
            text=rendered["message"],
            blocks=rendered["blocks"],
        )
    else:
        post_message(
            channel=channel_id,
            thread_ts=thread_ts or None,
            text=failure_message,
        )


def _slack_delivery_succeeded(response: Any) -> bool:
    return bool(response and response.get("ok"))


def _slack_error_code(value: Any) -> str:
    response = (
        value
        if callable(getattr(value, "get", None))
        else getattr(value, "response", None)
    )
    try:
        return str(response.get("error") or "") if response else ""
    except (AttributeError, TypeError):
        return ""


PERMANENT_TARGET_NOTIFICATION_ERRORS = {
    "user_not_found",
    "users_not_found",
}


def _meeting_room_failure_is_retryable(
    exc: Exception,
    *,
    mutation_started: bool,
) -> bool:
    if not mutation_started:
        return False
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    return not isinstance(exc, MeetingRoomInputError)


async def _deliver_meeting_room_action_outcome(
    *,
    channel_id: str,
    message_ts: str,
    outcome: str,
    blocks: Optional[list[dict[str, Any]]] = None,
) -> bool:
    rendered_blocks = blocks or [
        {"type": "section", "text": {"type": "mrkdwn", "text": outcome}}
    ]
    try:
        from .slack_client import get_slack_client

        response = await asyncio.to_thread(
            get_slack_client().chat_update,
            channel=channel_id,
            ts=message_ts,
            text=outcome,
            blocks=rendered_blocks,
        )
        if _slack_delivery_succeeded(response):
            return True
    except Exception:
        pass
    try:
        response = await asyncio.to_thread(
            post_message,
            channel=channel_id,
            text=outcome,
            blocks=rendered_blocks,
        )
        return _slack_delivery_succeeded(response)
    except Exception:
        return False


async def _deliver_meeting_room_choice_feedback(
    *,
    channel_id: str,
    outcome: str,
) -> bool:
    """Send choice feedback without replacing the winning confirmation card."""
    if not str(channel_id or "").startswith("D"):
        return False
    try:
        response = await asyncio.to_thread(
            post_message,
            channel=channel_id,
            text=outcome,
        )
        delivered = _slack_delivery_succeeded(response)
        if not delivered:
            print("MEETING_ROOM_CHOICE_FEEDBACK_FAILED reason=delivery_rejected")
        return delivered
    except Exception as exc:
        print(
            "MEETING_ROOM_CHOICE_FEEDBACK_FAILED "
            f"reason={exc.__class__.__name__}"
        )
        return False


async def _deliver_public_meeting_room_choice_feedback(
    *,
    channel_id: str,
    actor_user_id: str,
    outcome: str,
) -> bool:
    """Keep rejected public button clicks visible only to the clicker."""

    if not channel_id or channel_id.startswith("D") or not actor_user_id:
        return False
    try:
        response = await asyncio.to_thread(
            post_ephemeral,
            channel=channel_id,
            user=actor_user_id,
            text=outcome,
        )
        return _slack_delivery_succeeded(response)
    except Exception as exc:
        print(
            "MEETING_ROOM_PUBLIC_CHOICE_FEEDBACK_FAILED "
            f"reason={exc.__class__.__name__}"
        )
        return False


async def _update_public_meeting_room_choice_prompt(
    *,
    channel_id: str,
    message_ts: str,
    outcome: str,
) -> bool:
    """Idempotently replace public choice buttons with privacy-safe status."""

    try:
        from .slack_client import get_slack_client

        response = await asyncio.to_thread(
            get_slack_client().chat_update,
            channel=channel_id,
            ts=message_ts,
            text=outcome,
            blocks=[
                {"type": "section", "text": {"type": "mrkdwn", "text": outcome}}
            ],
        )
        return _slack_delivery_succeeded(response)
    except Exception as exc:
        print(
            "MEETING_ROOM_PUBLIC_CHOICE_UPDATE_FAILED "
            f"reason={exc.__class__.__name__}"
        )
        return False


async def _handle_public_meeting_room_button_action(
    *,
    settings: Settings,
    action: dict[str, Any],
) -> MeetingRoomActionResult:
    """Resume one persisted public room choice and deliver details privately."""

    value = parse_public_room_choice_action_value(str(action["action_value"]))
    actor_user_id = str(action["actor_user_id"])
    channel_id = str(action["channel_id"])
    message_ts = str(action["message_ts"])
    if (
        not settings.MEETING_ROOM_BOOKING_ENABLED
        or channel_id.startswith("D")
        or value["owner_slack_user_id"] != actor_user_id
    ):
        outcome = (
            "Meeting-room booking is not enabled right now."
            if not settings.MEETING_ROOM_BOOKING_ENABLED
            else "This room choice is not valid. Ask Roo to start again."
        )
        if not await _update_public_meeting_room_choice_prompt(
            channel_id=channel_id,
            message_ts=message_ts,
            outcome=outcome,
        ):
            raise RuntimeError("meeting_room_public_choice_update_failed")
        return MeetingRoomActionResult(outcome=outcome)

    store = get_meeting_room_clarification_store(
        settings.SLACK_RECEIPTS_DB_PATH
    )
    pending = await asyncio.to_thread(
        store.find,
        team_id=value["slack_team_id"],
        channel_id=channel_id,
        thread_ts=value["thread_ts"],
        owner_user_id=actor_user_id,
    )
    if (
        pending is None
        or int(pending.get("id") or 0) != value["clarification_id"]
        or str(pending.get("request_message_ts") or "")
        != value["request_message_ts"]
        or str(pending.get("choice_mode") or "") != "buttons"
    ):
        outcome = "Those room choices are no longer current. Ask Roo to start again."
        if not await _update_public_meeting_room_choice_prompt(
            channel_id=channel_id,
            message_ts=message_ts,
            outcome=outcome,
        ):
            raise RuntimeError("meeting_room_public_choice_update_failed")
        return MeetingRoomActionResult(outcome=outcome)

    claim = await asyncio.to_thread(
        store.claim_choice,
        team_id=value["slack_team_id"],
        channel_id=channel_id,
        thread_ts=value["thread_ts"],
        actor_user_id=actor_user_id,
        room_slug=value["room_slug"],
        choice_message_ts=f"button:{action['id']}",
        expected_record_id=value["clarification_id"],
        expected_request_message_ts=value["request_message_ts"],
    )
    disposition = str(claim.get("disposition") or "missing")
    record = claim.get("record") or pending
    if disposition not in {"claimed", "duplicate"}:
        if disposition == "expired":
            outcome = "Those room choices expired. Ask Roo to start again."
        elif disposition in {"processing", "already_selected", "completed"}:
            outcome = "I'm already handling the first room choice. Check your Roo DM."
        else:
            outcome = "I couldn't use that room choice. Ask Roo to start again."
        if not await _update_public_meeting_room_choice_prompt(
            channel_id=channel_id,
            message_ts=message_ts,
            outcome=outcome,
        ):
            raise RuntimeError("meeting_room_public_choice_update_failed")
        return MeetingRoomActionResult(outcome=outcome)

    context = BackendActorContext(
        slack_team_id=value["slack_team_id"],
        acting_slack_user_id=actor_user_id,
        slack_channel_id=channel_id,
        slack_thread_ts=value["thread_ts"],
        event_id=f"meeting-room-public-choice:{action['id']}",
    )
    with use_backend_actor_context(context):
        result = await get_agent().skill_executor.complete_meeting_room_room_choice(
            user_id=actor_user_id,
            channel_id=channel_id,
            room_slug=value["room_slug"],
            starts_at=str(record.get("starts_at") or ""),
            ends_at=str(record.get("ends_at") or ""),
            booking_client_request_id=str(
                record.get("booking_client_request_id") or ""
            ),
            target_slack_user_id=(
                str(record.get("target_user_id") or "").strip() or None
            ),
        )

    result_data = result.get("data") or {}
    delivered_privately = (
        result_data.get("delivery") == "direct_message"
        and not result_data.get("delivery_failed")
    )
    record_was_complete = str(record.get("status") or "") == "completed"
    if not record_was_complete:
        finished = await asyncio.to_thread(
            store.finish,
            int(record["id"]),
            success=delivered_privately,
        )
        if not finished:
            raise RuntimeError("meeting_room_public_choice_finish_failed")
    outcome = (
        "I've sent you a private reply about the Meeting Room."
        if delivered_privately
        else "I couldn't open a private Slack DM. DM Roo `meeting room` and try again there."
    )
    if not await _update_public_meeting_room_choice_prompt(
        channel_id=channel_id,
        message_ts=message_ts,
        outcome=outcome,
    ):
        raise RuntimeError("meeting_room_public_choice_update_failed")
    return MeetingRoomActionResult(outcome=outcome)


async def _handle_meeting_room_action(
    *,
    settings: Settings,
    action_id: str,
    action_value: str,
    actor_user_id: str,
    channel_id: str,
    message_ts: str,
    retry_failures: bool = False,
    target_notification_already_delivered: bool = False,
    target_notification_state: str = "pending",
    begin_target_notification: Optional[Any] = None,
    set_target_notification_state: Optional[Any] = None,
    final_attempt: bool = False,
) -> MeetingRoomActionResult:
    """Complete one verified, backend-idempotent Meeting Room action."""
    mutation_started = False
    retry_error: Optional[Exception] = None
    needs_attention = False
    outcome_blocks: Optional[list[dict[str, Any]]] = None
    value: dict[str, Any] = {}
    if not settings.MEETING_ROOM_BOOKING_ENABLED:
        outcome = "Meeting-room booking is not enabled right now. Nothing was changed."
    elif not str(channel_id or "").startswith("D"):
        outcome = "Meeting Room actions must be completed in your private Roo DM. Nothing was changed."
    else:
        try:
            value = parse_meeting_room_action_value(
                action_value,
                expected_action=action_id,
            )
            if value["owner_slack_user_id"] != actor_user_id:
                outcome = "Only the member who requested this action can use it. Nothing was changed."
            # Persisted actions may be recovering a committed mutation whose
            # response was lost. The backend checks the idempotency key before
            # expiry, so durable processing must let it determine the result.
            elif (
                action_id == MEETING_ROOM_BOOK_ACTION_ID
                and not retry_failures
                and meeting_room_confirmation_expired(value)
            ):
                outcome = "That confirmation expired. Ask Roo to check the time again for a fresh button."
            elif (
                action_id == MEETING_ROOM_CHOOSE_ROOM_ACTION_ID
                and meeting_room_choice_expired(value)
            ):
                outcome = "Those room choices expired. Ask Roo to start the booking again."
            else:
                from .clients.mlai_backend import MLAIBackendClient

                client = MLAIBackendClient(
                    base_url=settings.MLAI_BACKEND_URL,
                    api_key=settings.ROO_API_KEY,
                    internal_api_key=settings.ROO_API_KEY,
                )
                if action_id == MEETING_ROOM_BOOK_ACTION_ID:
                    mutation_started = True
                    result = await client.book_meeting_room(
                        actor_user_id,
                        room_slug=value["room_slug"],
                        starts_at=value["starts_at"],
                        ends_at=value["ends_at"],
                        client_request_id=value["client_request_id"],
                        confirmation_expires_at=value["confirmation_expires_at"],
                        expected_points_cost=int(value["expected_points_cost"]),
                        slack_channel_id=channel_id or None,
                        target_slack_user_id=value.get("target_slack_user_id"),
                    )
                    outcome = format_meeting_room_booking_result(result)
                    if result.get("admin_booking"):
                        target_slack_user_id = str(
                            result.get("booked_for_slack_user_id")
                            or value.get("target_slack_user_id")
                            or ""
                        ).strip()
                        notification_state = (
                            "sent"
                            if target_notification_already_delivered
                            else str(target_notification_state or "pending")
                        )
                        notification_error = "none"
                        if not target_slack_user_id and notification_state != "sent":
                            notification_state = "failed"
                            notification_error = "missing_target"
                        elif notification_state == "sending":
                            if set_target_notification_state is not None:
                                await set_target_notification_state("uncertain")
                            notification_state = "uncertain"
                            notification_error = "previous_delivery_result_unknown"
                        elif target_slack_user_id and notification_state == "pending":
                            claimed = True
                            if begin_target_notification is not None:
                                claimed = bool(await begin_target_notification())
                            if not claimed:
                                raise RuntimeError(
                                    "meeting_room_target_notification_lease_lost"
                                )
                            try:
                                notification = await asyncio.to_thread(
                                    send_dm,
                                    target_slack_user_id,
                                    format_meeting_room_admin_target_notification(
                                        result,
                                        admin_slack_user_id=actor_user_id,
                                    ),
                                    raise_on_error=True,
                                )
                            except Exception as exc:
                                notification_error = (
                                    _slack_error_code(exc)
                                    or exc.__class__.__name__
                                )
                                if _slack_error_code(exc) in PERMANENT_TARGET_NOTIFICATION_ERRORS:
                                    notification_state = "failed"
                                elif _slack_error_code(exc):
                                    notification_state = "pending"
                                else:
                                    notification_state = "uncertain"
                            else:
                                if _slack_delivery_succeeded(notification):
                                    notification_state = "sent"
                                else:
                                    notification_error = (
                                        _slack_error_code(notification)
                                        or "delivery_rejected"
                                    )
                                    notification_state = (
                                        "failed"
                                        if _slack_error_code(notification)
                                        in PERMANENT_TARGET_NOTIFICATION_ERRORS
                                        else "pending"
                                    )

                            if notification_state == "pending" and final_attempt:
                                notification_state = "failed"
                                notification_error = "retry_limit_reached"
                            if set_target_notification_state is not None:
                                persisted = bool(
                                    await set_target_notification_state(
                                        notification_state
                                    )
                                )
                                if not persisted:
                                    notification_state = "uncertain"
                                    notification_error = "state_persistence_rejected"

                        if notification_state == "sent":
                            outcome += (
                                f"\n\n<@{target_slack_user_id}> was already notified privately."
                                if target_notification_already_delivered
                                else f"\n\nI notified <@{target_slack_user_id}> privately."
                            )
                        elif notification_state == "pending":
                            outcome += (
                                "\n\nThe booking is confirmed, but the member notification "
                                "is still pending. Roo will retry it automatically."
                            )
                            retry_error = RuntimeError(
                                "meeting_room_target_notification_failed"
                            )
                        elif notification_state == "uncertain":
                            outcome += (
                                "\n\nThe booking is confirmed, but Roo could not verify whether "
                                f"<@{target_slack_user_id}> received the private notification. "
                                "Roo will not send another automatically; please check with them directly."
                            )
                            needs_attention = True
                        else:
                            outcome += (
                                "\n\nThe booking is confirmed, but Roo could not notify "
                                f"<@{target_slack_user_id}> privately. Please let them know directly."
                            )
                            needs_attention = True
                        if notification_state != "sent":
                            print(
                                "MEETING_ROOM_TARGET_NOTIFICATION_FAILED "
                                f"booking_id={(result.get('booking') or {}).get('id')} "
                                f"state={notification_state} reason={notification_error}"
                            )
                    print(
                        "MEETING_ROOM_BOOKING_CONFIRMED "
                        f"booking_id={(result.get('booking') or {}).get('id')} "
                        f"request_id={value['client_request_id']} "
                        f"created={bool(result.get('created'))}"
                    )
                elif action_id == MEETING_ROOM_CHOOSE_ROOM_ACTION_ID:
                    starts_at = parse_meeting_room_backend_timestamp(
                        value["starts_at"]
                    )
                    ends_at = parse_meeting_room_backend_timestamp(value["ends_at"])
                    availability = await client.check_meeting_room_availability(
                        actor_user_id,
                        room_slug=value["room_slug"],
                        starts_at=starts_at.isoformat(),
                        ends_at=ends_at.isoformat(),
                        target_slack_user_id=value.get("target_slack_user_id"),
                    )
                    room_name = str(
                        (availability.get("room") or {}).get("name")
                        or "Meeting Room"
                    )
                    if not availability.get("available"):
                        outcome = (
                            f"The *{room_name}* is no longer available for that time. "
                            "No booking was created and no Roo Points were charged."
                        )
                    else:
                        preview = meeting_room_booking_preview(
                            availability,
                            owner_slack_user_id=actor_user_id,
                            starts_at=starts_at,
                            ends_at=ends_at,
                            expected_room_slug=value["room_slug"],
                            target_slack_user_id=value.get(
                                "target_slack_user_id"
                            ),
                            client_request_id=value[
                                "booking_client_request_id"
                            ],
                        )
                        outcome = preview["message"]
                        outcome_blocks = preview["blocks"]
                else:
                    mutation_started = True
                    result = await client.cancel_meeting_room_booking(
                        actor_user_id,
                        value["booking_id"],
                    )
                    outcome = format_meeting_room_cancellation_result(result)
                    print(
                        "MEETING_ROOM_BOOKING_CANCELLED "
                        f"booking_id={value['booking_id']} "
                        f"cancelled={bool(result.get('cancelled'))}"
                    )
        except MeetingRoomInputError as exc:
            outcome = exc.message
        except Exception as exc:
            if retry_failures and _meeting_room_failure_is_retryable(
                exc,
                mutation_started=mutation_started,
            ):
                if final_attempt:
                    outcome = (
                        "Roo could not finish confirming this Meeting Room change after "
                        "repeated attempts. Check your upcoming bookings before trying again."
                    )
                    needs_attention = True
                else:
                    outcome = (
                        "Roo is still confirming this Meeting Room change. "
                        "It will retry automatically; do not create another request."
                    )
                    retry_error = exc
            else:
                outcome = meeting_room_backend_error_message(
                    exc,
                    mutation_result_uncertain=mutation_started,
                    target_slack_user_id=(
                        value.get("target_slack_user_id")
                    ),
                    room_slug=value.get("room_slug"),
                )
            print(
                "MEETING_ROOM_ACTION_FAILED "
                f"action={action_id} reason={exc.__class__.__name__}"
            )

    delivered = await _deliver_meeting_room_action_outcome(
        channel_id=channel_id,
        message_ts=message_ts,
        outcome=outcome,
        blocks=outcome_blocks,
    )
    if not delivered:
        print(f"MEETING_ROOM_ACTION_DELIVERY_FAILED action={action_id}")
        if retry_failures and not final_attempt:
            retry_error = retry_error or RuntimeError(
                "meeting_room_action_delivery_failed"
            )
        elif retry_failures:
            needs_attention = True
    if retry_error is not None and retry_failures:
        raise retry_error
    return MeetingRoomActionResult(
        outcome=outcome,
        blocks=outcome_blocks,
        needs_attention=needs_attention,
    )


async def _process_meeting_room_action_record(
    action: dict[str, Any],
) -> MeetingRoomActionResult:
    settings = get_settings()
    if str(action.get("action_id") or "") == MEETING_ROOM_PUBLIC_CHOOSE_ROOM_ACTION_ID:
        return await _handle_public_meeting_room_button_action(
            settings=settings,
            action=action,
        )
    store = get_meeting_room_action_store(settings.SLACK_RECEIPTS_DB_PATH)

    async def begin_target_notification() -> bool:
        return await asyncio.to_thread(
            store.begin_target_notification,
            int(action["id"]),
            owner=str(action["locked_by"]),
        )

    async def set_target_notification_state(state: str) -> bool:
        return await asyncio.to_thread(
            store.set_target_notification_state,
            int(action["id"]),
            owner=str(action["locked_by"]),
            state=state,
        )

    return await _handle_meeting_room_action(
        settings=settings,
        action_id=str(action["action_id"]),
        action_value=str(action["action_value"]),
        actor_user_id=str(action["actor_user_id"]),
        channel_id=str(action["channel_id"]),
        message_ts=str(action["message_ts"]),
        retry_failures=True,
        target_notification_already_delivered=bool(
            action.get("target_notified_at")
        ),
        target_notification_state=str(
            action.get("target_notification_state") or "pending"
        ),
        begin_target_notification=begin_target_notification,
        set_target_notification_state=set_target_notification_state,
        final_attempt=action_retry_exhausted(action),
    )


async def _persist_and_start_public_meeting_room_choice(
    *,
    settings: Settings,
    action_id: str,
    action_value: str,
    actor_user_id: str,
    slack_team_id: str,
    channel_id: str,
    thread_ts: str,
    message_ts: str,
    duplicate_delivery: bool = False,
) -> None:
    """Validate public context and persist the button click before Slack ACK."""

    try:
        value = parse_public_room_choice_action_value(action_value)
    except ValueError as exc:
        if not duplicate_delivery:
            start_slack_action(
                _deliver_public_meeting_room_choice_feedback(
                    channel_id=channel_id,
                    actor_user_id=actor_user_id,
                    outcome=str(exc),
                )
            )
        return
    expected_action_id = meeting_room_public_choice_action_id(value["room_slug"])
    action_id_matches = action_id in {
        MEETING_ROOM_PUBLIC_CHOOSE_ROOM_ACTION_ID,
        expected_action_id,
    }
    context_matches = (
        settings.MEETING_ROOM_BOOKING_ENABLED
        and action_id_matches
        and channel_id
        and not channel_id.startswith("D")
        and message_ts
        and thread_ts == value["thread_ts"]
        and slack_team_id == value["slack_team_id"]
    )
    if not context_matches or actor_user_id != value["owner_slack_user_id"]:
        if not duplicate_delivery:
            outcome = (
                "Only the person who requested this booking can choose the room."
                if context_matches
                else "This room choice is not valid. Ask Roo to start again."
            )
            start_slack_action(
                _deliver_public_meeting_room_choice_feedback(
                    channel_id=channel_id,
                    actor_user_id=actor_user_id,
                    outcome=outcome,
                )
            )
        return

    clarification_store = get_meeting_room_clarification_store(
        settings.SLACK_RECEIPTS_DB_PATH
    )
    pending = await asyncio.to_thread(
        clarification_store.find,
        team_id=slack_team_id,
        channel_id=channel_id,
        thread_ts=thread_ts,
        owner_user_id=actor_user_id,
    )
    binding_matches = (
        pending is not None
        and int(pending.get("id") or 0) == value["clarification_id"]
        and str(pending.get("request_message_ts") or "")
        == value["request_message_ts"]
        and str(pending.get("choice_mode") or "") == "buttons"
    )
    if not binding_matches:
        if not duplicate_delivery:
            start_slack_action(
                _deliver_public_meeting_room_choice_feedback(
                    channel_id=channel_id,
                    actor_user_id=actor_user_id,
                    outcome=(
                        "Those room choices are no longer current. "
                        "Ask Roo to start again."
                    ),
                )
            )
        return

    action_store = get_meeting_room_action_store(
        settings.SLACK_RECEIPTS_DB_PATH
    )
    try:
        action = await asyncio.to_thread(
            action_store.record_action,
            action_id=MEETING_ROOM_PUBLIC_CHOOSE_ROOM_ACTION_ID,
            action_value=action_value,
            actor_user_id=actor_user_id,
            channel_id=channel_id,
            message_ts=message_ts,
        )
    except MeetingRoomInputError as exc:
        if not duplicate_delivery:
            start_slack_action(
                _deliver_public_meeting_room_choice_feedback(
                    channel_id=channel_id,
                    actor_user_id=actor_user_id,
                    outcome=exc.message,
                )
            )
        return
    if action.get("status") in {"completed", "failed"}:
        if not duplicate_delivery:
            stored = json.loads(str(action.get("action_value") or "{}"))
            start_slack_action(
                _deliver_public_meeting_room_choice_feedback(
                    channel_id=channel_id,
                    actor_user_id=actor_user_id,
                    outcome=meeting_room_choice_already_selected_message(stored),
                )
            )
        return
    start_slack_action(
        process_meeting_room_action(
            int(action["id"]),
            store=action_store,
            processor=_process_meeting_room_action_record,
        )
    )


async def _persist_and_start_meeting_room_action(
    *,
    settings: Settings,
    action_id: str,
    action_value: str,
    actor_user_id: str,
    channel_id: str,
    message_ts: str,
    duplicate_delivery: bool = False,
) -> None:
    if action_id in MEETING_ROOM_CHOOSE_ROOM_ACTION_IDS:
        try:
            private_choice = parse_meeting_room_action_value(
                action_value,
                expected_action=MEETING_ROOM_CHOOSE_ROOM_ACTION_ID,
            )
        except MeetingRoomInputError as exc:
            start_slack_action(
                _deliver_meeting_room_action_outcome(
                    channel_id=channel_id,
                    message_ts=message_ts,
                    outcome=exc.message,
                )
            )
            return
        expected_action_id = meeting_room_private_choice_action_id(
            str(private_choice["room_slug"])
        )
        if action_id not in {
            MEETING_ROOM_CHOOSE_ROOM_ACTION_ID,
            expected_action_id,
        }:
            start_slack_action(
                _deliver_meeting_room_action_outcome(
                    channel_id=channel_id,
                    message_ts=message_ts,
                    outcome=(
                        "This room choice is not valid. Ask Roo to start again."
                    ),
                )
            )
            return
        # Preserve the existing durable action key so old and new buttons share
        # first-choice-wins and duplicate-click semantics.
        action_id = MEETING_ROOM_CHOOSE_ROOM_ACTION_ID
    if not settings.MEETING_ROOM_BOOKING_ENABLED:
        # Leave previously queued uncertain mutations untouched while the
        # feature is disabled. They can resume after the flag is re-enabled,
        # while old buttons still receive a clear non-mutating response.
        start_slack_action(
            _handle_meeting_room_action(
                settings=settings,
                action_id=action_id,
                action_value=action_value,
                actor_user_id=actor_user_id,
                channel_id=channel_id,
                message_ts=message_ts,
            )
        )
        return
    store = get_meeting_room_action_store(settings.SLACK_RECEIPTS_DB_PATH)
    try:
        action = await asyncio.to_thread(
            store.record_action,
            action_id=action_id,
            action_value=action_value,
            actor_user_id=actor_user_id,
            channel_id=channel_id,
            message_ts=message_ts,
        )
    except MeetingRoomInputError as exc:
        if exc.code == "room_already_selected":
            if not duplicate_delivery:
                start_slack_action(
                    _deliver_meeting_room_choice_feedback(
                        channel_id=channel_id,
                        outcome=exc.message,
                    )
                )
            return
        start_slack_action(
            _deliver_meeting_room_action_outcome(
                channel_id=channel_id,
                message_ts=message_ts,
                outcome=exc.message,
            )
        )
        return
    if action.get("status") in {"completed", "failed"}:
        if (
            action["status"] == "completed"
            and action_id == MEETING_ROOM_CHOOSE_ROOM_ACTION_ID
        ):
            if not duplicate_delivery:
                selected = parse_meeting_room_action_value(
                    str(action["action_value"]),
                    expected_action=MEETING_ROOM_CHOOSE_ROOM_ACTION_ID,
                )
                start_slack_action(
                    _deliver_meeting_room_choice_feedback(
                        channel_id=channel_id,
                        outcome=meeting_room_choice_already_selected_message(
                            selected
                        ),
                    )
                )
            return
        if action["status"] == "completed":
            if action_id == MEETING_ROOM_BOOK_ACTION_ID:
                prefix = "This booking confirmation was already processed. No additional Roo Points were charged."
            else:
                prefix = "This cancellation was already processed. No additional refund was issued."
        else:
            prefix = "This action previously stopped and needs attention."
        stored_outcome = str(action.get("final_outcome") or "").strip()
        replay_outcome = (
            f"{prefix}\n\n{stored_outcome}"
            if stored_outcome
            else prefix
        )
        start_slack_action(
            _deliver_meeting_room_action_outcome(
                channel_id=channel_id,
                message_ts=message_ts,
                outcome=replay_outcome,
            )
        )
        return
    start_slack_action(
        process_meeting_room_action(
            int(action["id"]),
            store=store,
            processor=_process_meeting_room_action_record,
        )
    )


@app.post("/slack/actions")
async def slack_actions(
    request: Request,
    _verified: bool = Depends(verify_slack_signature),
):
    """Handle interactive actions (e.g. button clicks)."""
    form = await request.form()
    payload_json = form.get("payload")
    if not payload_json:
        return JSONResponse(status_code=400, content={"error": "Missing payload"})

    try:
        payload = json.loads(payload_json)
    except (json.JSONDecodeError, TypeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON"})
    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"error": "Invalid payload"})

    actions = payload.get("actions")
    first_action = actions[0] if isinstance(actions, list) and actions else {}
    first_action_id = first_action.get("action_id") if isinstance(first_action, dict) else None
    if first_action_id in {
        "publish_content_pr",
        "prerequisite_scan",
        "prerequisite_scaffold",
        "scaffold_confirm",
        "scaffold_skip",
    }:
        if _is_duplicate_slack_request(request):
            return JSONResponse(status_code=200, content={})
        start_slack_action(_run_background_content_factory_action(request, payload))
        return JSONResponse(status_code=200, content={})

    return await _handle_slack_action_payload(request, payload)


async def _run_background_content_factory_action(request: Request, payload: dict) -> None:
    """Process slow Content Factory clicks after HTTP acknowledgement."""
    try:
        response = await _handle_slack_action_payload(request, payload)
        if not isinstance(response, JSONResponse):
            return
        try:
            content = json.loads(response.body)
        except (json.JSONDecodeError, TypeError):
            return
        if content.get("response_type") != "ephemeral" or not content.get("text"):
            return
        channel_id = (payload.get("channel") or {}).get("id")
        user_id = (payload.get("user") or {}).get("id")
        if channel_id and user_id:
            thread_ts = (payload.get("message") or {}).get("thread_ts") or (payload.get("message") or {}).get("ts")
            await asyncio.to_thread(
                post_ephemeral,
                channel=channel_id,
                user=user_id,
                text=content["text"],
                **({"thread_ts": thread_ts} if thread_ts else {}),
            )
    except Exception as exc:
        # Background failures must not leak payloads, credentials, or exception text.
        print(f"⚠️ Background Content Factory action failed ({exc.__class__.__name__})")
        channel_id = (payload.get("channel") or {}).get("id")
        user_id = (payload.get("user") or {}).get("id")
        if channel_id and user_id:
            try:
                thread_ts = (payload.get("message") or {}).get("thread_ts") or (
                    payload.get("message") or {}
                ).get("ts")
                await asyncio.to_thread(
                    post_ephemeral,
                    channel=channel_id,
                    user=user_id,
                    text="I couldn't complete that action. Please try again.",
                    **({"thread_ts": thread_ts} if thread_ts else {}),
                )
            except Exception as notify_exc:
                print(
                    "⚠️ Background Content Factory failure notification failed "
                    f"({notify_exc.__class__.__name__})"
                )


# Preserve the existing private helper name for integrations that imported it.
_run_publish_content_pr_action = _run_background_content_factory_action


async def _handle_slack_action_payload(request: Request, payload: dict):
    view = payload.get("view") or {}
    if str(view.get("callback_id", "")).startswith(manual_time.CALLBACK_PREFIX):
        settings = _request_settings(request)
        if not manual_time.enabled(settings):
            return JSONResponse(content={})
        return JSONResponse(content=await manual_time.modal_action(settings, payload))
    interactive_actions = payload.get("actions", [])
    early_interactive_action = (
        interactive_actions[0]
        if (
            isinstance(interactive_actions, list)
            and interactive_actions
            and isinstance(interactive_actions[0], dict)
        )
        else {}
    )
    early_interactive_action_id = str(
        early_interactive_action.get("action_id") or ""
    )
    is_meeting_room_action = early_interactive_action_id in {
        MEETING_ROOM_BOOK_ACTION_ID,
        MEETING_ROOM_CANCEL_ACTION_ID,
        *MEETING_ROOM_CHOOSE_ROOM_ACTION_IDS,
        *MEETING_ROOM_PUBLIC_CHOOSE_ROOM_ACTION_IDS,
    }
    is_duplicate_request = _is_duplicate_slack_request(request)
    if (
        is_duplicate_request
        and not is_meeting_room_action
    ):
        print("↩️ Ignoring duplicate signed Slack action request")
        return JSONResponse(status_code=200, content={})

    settings = _request_settings(request)
    payload_type = str(payload.get("type") or "")
    user_id = payload.get("user", {}).get("id")
    correction_submission = (
        parse_incorrect_feedback_submission(payload)
        if payload_type == "view_submission"
        else {}
    )
    action_rejection_submission = (
        parse_admin_action_reject_submission(payload)
        if payload_type == "view_submission"
        else {}
    )
    submission = correction_submission or action_rejection_submission
    channel_id = (
        payload.get("channel", {}).get("id")
        or submission.get("channel_id")
    )
    channel_type = (
        "im" if str(channel_id or "").startswith("D") else None
    )
    if not _is_slack_context_allowed(
        settings,
        channel_id=channel_id,
        user_id=user_id,
        channel_type=channel_type,
    ):
        print("🔒 Ignoring Slack action outside the deployment context allowlist")
        return JSONResponse(status_code=200, content={})

    early_actions = payload.get("actions", [])
    if not isinstance(early_actions, list):
        early_actions = []
    early_action = early_actions[0] if early_actions else {}
    if not isinstance(early_action, dict):
        early_action = {}
    early_action_id = str(early_action.get("action_id") or "")
    early_message = payload.get("message", {})
    if not isinstance(early_message, dict):
        early_message = {}
    early_action_message_ts = str(
        (payload.get("container") or {}).get("message_ts")
        or early_message.get("ts")
        or ""
    )
    if (
        getattr(settings, "ROO_SURFACE", "public") == "public"
        and early_action_id in MEETING_ROOM_PUBLIC_CHOOSE_ROOM_ACTION_IDS
    ):
        try:
            await _persist_and_start_public_meeting_room_choice(
                settings=settings,
                action_id=early_action_id,
                action_value=str(early_action.get("value") or ""),
                actor_user_id=str(user_id or ""),
                slack_team_id=str((payload.get("team") or {}).get("id") or ""),
                channel_id=str(channel_id or ""),
                thread_ts=str(
                    early_message.get("thread_ts")
                    or (payload.get("container") or {}).get("thread_ts")
                    or ""
                ),
                message_ts=early_action_message_ts,
                duplicate_delivery=_is_duplicate_slack_request(request),
            )
        except Exception as exc:
            print(
                "MEETING_ROOM_PUBLIC_CHOICE_PERSIST_FAILED "
                f"reason={exc.__class__.__name__}"
            )
            return JSONResponse(
                status_code=503,
                content={"error": "room_choice_state_unavailable"},
            )
        return JSONResponse(status_code=200, content={})
    if (
        getattr(settings, "ROO_SURFACE", "public") == "public"
        and early_action_id
        in {
            MEETING_ROOM_BOOK_ACTION_ID,
            MEETING_ROOM_CANCEL_ACTION_ID,
            *MEETING_ROOM_CHOOSE_ROOM_ACTION_IDS,
        }
    ):
        await _persist_and_start_meeting_room_action(
            settings=settings,
            action_id=early_action_id,
            action_value=str(early_action.get("value") or ""),
            actor_user_id=str(user_id or ""),
            channel_id=str(channel_id or ""),
            message_ts=early_action_message_ts,
            duplicate_delivery=_is_duplicate_slack_request(request),
        )
        return JSONResponse(status_code=200, content={})

    if is_duplicate_request:
        print("↩️ Ignoring duplicate signed Slack action request")
        return JSONResponse(status_code=200, content={})

    if getattr(settings, "ROO_SURFACE", "public") == "admin":
        if payload_type == "view_submission":
            if not submission:
                print("🔒 Admin Roo ignored an unsupported view submission")
                return JSONResponse(status_code=200, content={})
            team_id = str(payload.get("team", {}).get("id") or "")
            if correction_submission:
                if (
                    submission.get("requester_user_id") != user_id
                    or submission.get("team_id") != team_id
                    or not submission.get("query_id")
                    or not submission.get("claim_id")
                    or not submission.get("correction_text")
                ):
                    return JSONResponse(
                        status_code=200,
                        content={
                            "response_action": "errors",
                            "errors": {
                                "admin_brain_correction": (
                                    "This correction could not be verified. "
                                    "Reopen it from the original answer."
                                )
                            },
                        },
                    )
                asyncio.create_task(
                    _record_admin_brain_feedback(
                        settings=settings,
                        user_id=str(user_id or ""),
                        team_id=team_id,
                        channel_id=str(channel_id or ""),
                        thread_ts=submission.get("thread_ts") or "",
                        feedback=submission,
                        feedback_type="incorrect",
                        correction_text=submission.get("correction_text"),
                    )
                )
                return JSONResponse(
                    status_code=200,
                    content={"response_action": "clear"},
                )

            if (
                not settings.ORG_BRAIN_ACTIONS_ENABLED
                or submission.get("team_id") != team_id
                or not submission.get("proposal_id")
                or not submission.get("reason")
            ):
                return JSONResponse(
                    status_code=200,
                    content={
                        "response_action": "errors",
                        "errors": {
                            "admin_action_rejection": (
                                "This rejection could not be verified. "
                                "Reopen it from the original action card."
                            )
                        },
                    },
                )
            asyncio.create_task(
                _review_admin_action(
                    settings=settings,
                    decision="reject",
                    proposal_id=submission["proposal_id"],
                    user_id=str(user_id or ""),
                    team_id=team_id,
                    channel_id=str(channel_id or ""),
                    thread_ts=submission.get("thread_ts") or "",
                    rejection_reason=submission["reason"],
                )
            )
            return JSONResponse(
                status_code=200,
                content={"response_action": "clear"},
            )

        actions = payload.get("actions", [])
        if not actions:
            return JSONResponse(status_code=200, content={})
        action = actions[0]
        action_id = str(action.get("action_id") or "")
        message = payload.get("message", {})
        thread_ts = str(
            message.get("thread_ts") or message.get("ts") or ""
        )
        team_id = str(payload.get("team", {}).get("id") or "")
        if action_id in {ADMIN_ACTION_APPROVE, ADMIN_ACTION_REJECT}:
            if not settings.ORG_BRAIN_ACTIONS_ENABLED:
                print(
                    "🔒 Admin Roo ignored a controlled action while "
                    "actions are disabled"
                )
                return JSONResponse(status_code=200, content={})
            proposal = parse_admin_action_value(action.get("value"))
            if not proposal:
                if channel_id:
                    post_message(
                        channel=channel_id,
                        thread_ts=thread_ts or None,
                        text=(
                            "This controlled-action card could not be "
                            "verified. Ask Admin Roo to open the proposal "
                            "again."
                        ),
                    )
                return JSONResponse(status_code=200, content={})
            if action_id == ADMIN_ACTION_REJECT:
                _open_admin_action_rejection_modal(
                    payload=payload,
                    action=action,
                    team_id=team_id,
                    channel_id=str(channel_id or ""),
                    thread_ts=thread_ts,
                )
                return JSONResponse(status_code=200, content={})
            asyncio.create_task(
                _review_admin_action(
                    settings=settings,
                    decision="approve",
                    proposal_id=proposal["proposal_id"],
                    user_id=str(user_id or ""),
                    team_id=team_id,
                    channel_id=str(channel_id or ""),
                    thread_ts=thread_ts,
                )
            )
            return JSONResponse(status_code=200, content={})
        if action_id == ADMIN_BRAIN_INCORRECT_ACTION:
            _open_admin_brain_correction_modal(
                payload=payload,
                action=action,
                user_id=str(user_id or ""),
                team_id=team_id,
                channel_id=str(channel_id or ""),
                thread_ts=thread_ts,
            )
            return JSONResponse(status_code=200, content={})
        feedback_type = ADMIN_BRAIN_FEEDBACK_ACTIONS.get(action_id)
        if feedback_type:
            asyncio.create_task(
                _record_admin_brain_feedback(
                    settings=settings,
                    user_id=str(user_id or ""),
                    team_id=team_id,
                    channel_id=str(channel_id or ""),
                    thread_ts=thread_ts,
                    feedback=parse_feedback_value(action.get("value")),
                    feedback_type=feedback_type,
                )
            )
            return JSONResponse(status_code=200, content={})
        print(
            f"🔒 Admin Roo ignored unsupported interactive action: {action_id}"
        )
        return JSONResponse(status_code=200, content={})

    unified_admin = bool(
        getattr(settings, "ROO_SURFACE", "public") == "public"
        and getattr(settings, "ROO_UNIFIED_ADMIN_ROUTING_ENABLED", False)
    )
    if unified_admin and payload_type == "view_submission" and correction_submission:
        team_id = str(payload.get("team", {}).get("id") or "")
        if (
            correction_submission.get("requester_user_id") != user_id
            or correction_submission.get("team_id") != team_id
            or not correction_submission.get("query_id")
            or not correction_submission.get("claim_id")
            or not correction_submission.get("correction_text")
        ):
            return JSONResponse(
                status_code=200,
                content={
                    "response_action": "errors",
                    "errors": {
                        "admin_brain_correction": (
                            "This correction could not be verified. "
                            "Reopen it from the original answer."
                        )
                    },
                },
            )
        asyncio.create_task(
            _record_unified_admin_brain_feedback(
                settings=settings,
                user_id=str(user_id or ""),
                team_id=team_id,
                channel_id=str(channel_id or ""),
                thread_ts=correction_submission.get("thread_ts") or "",
                feedback=correction_submission,
                feedback_type="incorrect",
                correction_text=correction_submission.get("correction_text"),
            )
        )
        return JSONResponse(status_code=200, content={"response_action": "clear"})

    actions = payload.get("actions", [])
    if not actions:
        return JSONResponse(status_code=200, content={})

    action_id = actions[0].get("action_id")
    from .points_claims import ACTION_ID_PATTERN, handle_action as handle_points_claim_action

    if payload_type == "block_actions" and ACTION_ID_PATTERN.fullmatch(str(action_id or "")):
        return JSONResponse(content=await handle_points_claim_action(settings, payload))
    if action_id == manual_time.APPROVE_WITH_BADGE and payload_type == "block_actions":
        reply = await manual_time.approve_with_badge(settings, payload, actions[0])
        return JSONResponse(content={**reply, "replace_original": False})

    # Interactive messages structure is slightly different for TS
    message = payload.get("message", {})
    thread_ts = message.get("thread_ts") or message.get("ts")

    if action_id == "confirm_article_price":
        return await _handle_article_price_confirmation(payload, user_id)

    if action_id == "roo_link_founder_account":
        print("FOUNDER_ACCOUNT_LINK_BUTTON_CLICKED")
    else:
        print(f"🖱️ Action: {action_id} from {user_id}")

    if action_id == POINTS_FLEX_ACTION_ID:
        return await _handle_points_flex_confirmation_action(
            settings=settings,
            action_value=str(actions[0].get("value") or ""),
            verified_user_id=user_id,
            verified_channel_id=channel_id,
        )

    if action_id in BADGE_PROPOSAL_ACTION_IDS:
        return await handle_badge_proposal_action(
            settings=settings,
            action_id=str(action_id),
            action_value=str(actions[0].get("value") or ""),
            verified_user_id=user_id,
        )

    if action_id == POINTS_FLEX_DELETE_ACTION_ID:
        return await _handle_points_flex_delete_action(
            settings=settings,
            action_value=str(actions[0].get("value") or ""),
            verified_user_id=user_id,
            verified_channel_id=channel_id,
        )

    if unified_admin and action_id == ADMIN_BRAIN_INCORRECT_ACTION:
        _open_admin_brain_correction_modal(
            payload=payload,
            action=actions[0],
            user_id=str(user_id or ""),
            team_id=str(payload.get("team", {}).get("id") or ""),
            channel_id=str(channel_id or ""),
            thread_ts=str(thread_ts or ""),
        )
        return JSONResponse(status_code=200, content={})
    unified_feedback_type = (
        ADMIN_BRAIN_FEEDBACK_ACTIONS.get(str(action_id or ""))
        if unified_admin
        else None
    )
    if unified_feedback_type:
        asyncio.create_task(
            _record_unified_admin_brain_feedback(
                settings=settings,
                user_id=str(user_id or ""),
                team_id=str(payload.get("team", {}).get("id") or ""),
                channel_id=str(channel_id or ""),
                thread_ts=str(thread_ts or ""),
                feedback=parse_feedback_value(actions[0].get("value")),
                feedback_type=unified_feedback_type,
            )
        )
        return JSONResponse(status_code=200, content={})

    if action_id in {
        "linear_project_sizing_apply",
        "linear_project_sizing_cancel",
    }:
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value) if value else {}
        except json.JSONDecodeError:
            value_data = {}
        run_id = str(value_data.get("run_id") or "").strip()
        requested_by = str(value_data.get("requested_by") or "").strip()
        if not run_id:
            if channel_id:
                post_message(
                    channel=channel_id,
                    thread_ts=thread_ts,
                    text="That Linear project-sizing preview is invalid. Re-run the sizing request.",
                )
            return JSONResponse(status_code=200, content={})
        if requested_by and str(user_id or "") != requested_by:
            if channel_id:
                post_message(
                    channel=channel_id,
                    thread_ts=thread_ts,
                    text="Only the person who requested this project-sizing preview can apply or cancel it.",
                )
            return JSONResponse(status_code=200, content={})

        skill = get_agent()._get_skill_by_name("linear-meeting-actions")
        ClientClass = (
            skill.get_client_class("LinearMeetingActionsClient") if skill else None
        )
        if ClientClass is None:
            if channel_id:
                post_message(
                    channel=channel_id,
                    thread_ts=thread_ts,
                    text="Roo could not load the Linear meeting actions client for this sizing run.",
                )
            return JSONResponse(status_code=200, content={})

        async def process_project_sizing_action():
            client = ClientClass()
            try:
                if action_id == "linear_project_sizing_cancel":
                    run = await client.cancel_project_sizing_run(
                        run_id,
                        requested_by_slack_user_id=str(user_id or ""),
                    )
                    message = (
                        f"Cancelled the effort-sizing preview for "
                        f"{((run.get('project') or {}).get('name')) or 'that Linear project'}. "
                        "No labels were changed."
                    )
                else:
                    run = {}
                    for _page in range(30):
                        run = await client.apply_project_sizing_run(
                            run_id,
                            requested_by_slack_user_id=str(user_id or ""),
                            limit=20,
                        )
                        if str(run.get("status") or "") in {
                            "completed",
                            "cancelled",
                            "expired",
                        }:
                            break
                        await asyncio.sleep(0.1)
                    counts = run.get("counts") if isinstance(run.get("counts"), dict) else {}
                    project_name = (
                        ((run.get("project") or {}).get("name"))
                        or "the Linear project"
                    )
                    status_label = str(run.get("status") or "")
                    message = (
                        (
                            f"Finished effort sizing for {project_name}: "
                            if status_label == "completed"
                            else f"Effort sizing for {project_name} is still in progress: "
                        )
                        + f"{int(counts.get('applied') or 0)} applied, "
                        f"{int(counts.get('already_sized') or 0)} already sized, "
                        f"{int(counts.get('skipped_terminal') or 0)} terminal, "
                        f"{int(counts.get('conflict') or 0)} changed after preview, and "
                        f"{int(counts.get('failed') or 0)} failed."
                    )
                    problem_items = [
                        item
                        for item in run.get("items") or []
                        if isinstance(item, dict)
                        and item.get("status") in {"conflict", "failed"}
                    ]
                    for item in problem_items[:5]:
                        message += (
                            f"\n- {item.get('identifier') or item.get('title')}: "
                            f"{item.get('error') or item.get('status')}"
                        )
            except Exception as exc:
                message = (
                    f"I couldn't finish that Linear project-sizing action: "
                    f"{exc.__class__.__name__}: {exc}"
                )
            if channel_id:
                post_message(
                    channel=channel_id,
                    thread_ts=thread_ts,
                    text=message,
                )

        if channel_id:
            post_message(
                channel=channel_id,
                thread_ts=thread_ts,
                text=(
                    "Applying the reviewed effort labels now..."
                    if action_id == "linear_project_sizing_apply"
                    else "Cancelling that effort-sizing preview..."
                ),
            )
        asyncio.create_task(process_project_sizing_action())
        return JSONResponse(status_code=200, content={})

    if action_id in {
        "linear_meeting_approve",
        "linear_meeting_reject",
        "linear_meeting_approve_all",
        "linear_meeting_reject_all",
    }:
        from .slack_client import get_slack_client

        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value) if value else {}
        except json.JSONDecodeError:
            value_data = {}

        batch_id = str(value_data.get("batch_id") or "").strip()
        item_ids = [
            str(item_id).strip()
            for item_id in value_data.get("item_ids") or []
            if str(item_id).strip()
        ]
        requested_by = str(value_data.get("requested_by") or "").strip()
        reply_channel = channel_id
        reply_thread_ts = thread_ts
        reply_message_ts = str(message.get("ts") or "").strip()
        action_team_id = str((payload.get("team") or {}).get("id") or "").strip()
        if not batch_id:
            return JSONResponse(status_code=200, content={})
        is_batch_action = action_id.endswith("_all")
        if not is_batch_action and not item_ids:
            if reply_channel:
                post_message(
                    channel=reply_channel,
                    thread_ts=reply_thread_ts,
                    text="That Linear review item is incomplete. Please rerun the original request.",
                )
            return JSONResponse(status_code=200, content={})
        if requested_by and user_id != requested_by:
            if reply_channel:
                post_message(
                    channel=reply_channel,
                    thread_ts=reply_thread_ts,
                    text="Only the person who requested this Linear meeting action can approve or reject it.",
                )
            return JSONResponse(status_code=200, content={})

        skill = get_agent()._get_skill_by_name("linear-meeting-actions")
        ClientClass = skill.get_client_class("LinearMeetingActionsClient") if skill else None
        if ClientClass is None:
            if reply_channel:
                post_message(
                    channel=reply_channel,
                    thread_ts=reply_thread_ts,
                    text="Roo could not load the Linear meeting actions client for this approval.",
                )
            return JSONResponse(status_code=200, content={})

        decision = "reject" if "reject" in action_id else "approve"
        selected_ids = None if is_batch_action else item_ids
        remaining_blocks: list[dict[str, Any]] = []
        original_blocks = message.get("blocks")
        clicked_block_id = str(actions[0].get("block_id") or "")
        if not is_batch_action and isinstance(original_blocks, list):
            for block in original_blocks:
                if not isinstance(block, dict):
                    continue
                if clicked_block_id and str(block.get("block_id") or "") == clicked_block_id:
                    if (
                        remaining_blocks
                        and remaining_blocks[-1].get("type") == "section"
                        and len(remaining_blocks) > 2
                    ):
                        remaining_blocks.pop()
                    continue
                remaining_blocks.append(block)
        progress_text = (
            "Applying the selected Linear meeting actions now..."
            if decision == "approve"
            else "Rejecting the selected Linear meeting actions..."
        )
        if reply_channel and reply_message_ts:
            try:
                get_slack_client().chat_update(
                    channel=reply_channel,
                    ts=reply_message_ts,
                    text=progress_text,
                    blocks=remaining_blocks,
                )
            except Exception as exc:
                print(f"⚠️ Failed to disable Linear meeting-action buttons: {exc}")

        async def process_linear_meeting_action_batch():
            final_blocks = remaining_blocks
            try:
                batch = await ClientClass().decide_action_batch(
                    batch_id=batch_id,
                    requested_by_slack_user_id=str(user_id or ""),
                    decision=decision,
                    item_ids=selected_ids,
                )
                result_text = _linear_meeting_batch_summary(batch)
                batch_status = str(batch.get("status") or "")
                if is_batch_action and batch_status not in {
                    "completed",
                    "rejected",
                    "expired",
                }:
                    retry_value = json.dumps(
                        {"batch_id": batch_id, "requested_by": requested_by or user_id}
                    )
                    final_blocks = [
                        {
                            "type": "section",
                            "text": {"type": "mrkdwn", "text": result_text[:3000]},
                        },
                        {
                            "type": "actions",
                            "block_id": f"linear_meeting_retry_{batch_id[:8]}",
                            "elements": [
                                {
                                    "type": "button",
                                    "text": {"type": "plain_text", "text": "Retry remaining"},
                                    "style": "primary",
                                    "action_id": "linear_meeting_approve_all",
                                    "value": retry_value,
                                },
                                {
                                    "type": "button",
                                    "text": {"type": "plain_text", "text": "Reject remaining"},
                                    "style": "danger",
                                    "action_id": "linear_meeting_reject_all",
                                    "value": retry_value,
                                },
                            ],
                        },
                    ]
                if (
                    action_team_id
                    and reply_channel
                    and reply_message_ts
                    and str(batch.get("status") or "")
                    in {"completed", "rejected", "expired"}
                ):
                    settings = get_settings()
                    store = get_contextual_conversation_store(
                        settings.SLACK_CONTEXTUAL_STATE_DB_PATH
                    )
                    await asyncio.to_thread(
                        store.record_roo_response,
                        team_id=action_team_id,
                        channel_id=reply_channel,
                        requester_user_id=str(user_id or ""),
                        thread_ts=reply_thread_ts,
                        bot_message_ts=reply_message_ts,
                        adjacency_seconds=settings.ROO_CONTEXTUAL_ADJACENCY_SECONDS,
                        thread_ttl_seconds=settings.ROO_CONTEXTUAL_THREAD_TTL_SECONDS,
                        state="completed",
                        workflow="linear-meeting-actions",
                        reference_id=batch_id,
                    )
            except Exception as exc:
                result_text = (
                    "I couldn't finish that Linear meeting-action batch: "
                    f"{exc.__class__.__name__}: {exc}"
                )
                final_blocks = (
                    [block for block in original_blocks if isinstance(block, dict)]
                    if isinstance(original_blocks, list)
                    else []
                )

            if reply_channel and reply_message_ts:
                try:
                    get_slack_client().chat_update(
                        channel=reply_channel,
                        ts=reply_message_ts,
                        text=result_text,
                        blocks=final_blocks,
                    )
                    return
                except Exception as exc:
                    print(f"⚠️ Failed to update Linear meeting-action result: {exc}")
            if reply_channel:
                post_message(
                    channel=reply_channel,
                    thread_ts=reply_thread_ts,
                    text=result_text,
                )

        asyncio.create_task(process_linear_meeting_action_batch())
        return JSONResponse(status_code=200, content={})

    if action_id == "resume_scan":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value) if value else {}
        except json.JSONDecodeError:
            value_data = {}

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this run can resume it.",
        )
        if action_error is not None:
            return action_error

        print(f"🔄 Resuming scan/writing for {user_id} via button click")

        agent = get_agent()
        asyncio.create_task(
            agent.handle_mention(
                text="scan repo",
                user_id=user_id,
                channel_id=action_context.reply_channel or channel_id,
                thread_ts=action_context.reply_thread_ts or thread_ts,
            )
        )

        return JSONResponse(status_code=200, content={})

    if action_id == "confirm_content_factory":
        print(f"✅ User {user_id} confirmed content factory requirements")

        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value) if value else {}
        except (json.JSONDecodeError, TypeError):
            value_data = {}
        if not isinstance(value_data, dict):
            value_data = {}

        original_text = value_data.get("text")
        param_overrides = value_data.get("params") or {}
        if not isinstance(param_overrides, dict):
            param_overrides = {}

        if not original_text:
            if channel_id:
                post_message(
                    channel_id,
                    "I couldn't recover your original content request. Please resend the article request so I can continue.",
                    thread_ts=thread_ts,
                )
            return JSONResponse(status_code=200, content={})

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this article can continue it.",
            require_source_message_context=True,
        )
        if action_error is not None:
            return action_error

        from .skills.contracts import ContentFactoryCallbackContext

        try:
            agent = get_agent()
            content_skill = agent._get_skill_by_name("content-factory")
            if content_skill is None:
                raise ValueError("Content Factory schema is unavailable")
            from .skills.action_validation import validate_action_params

            action_name = param_overrides.get("action")
            declared_params = _content_factory_declared_action_params()
            allowed_callback_fields = {
                "action", *declared_params, "client_request_id",
                "requested_by_slack_user_id", "effective_slack_user_id", "confirmed",
            }
            if set(param_overrides) - allowed_callback_fields:
                raise ValueError("Undeclared callback parameter")
            action_arguments = {
                key: value for key, value in param_overrides.items()
                if key == "action" or key in declared_params
            }
            confirmed_action, confirmed_params = validate_action_params(
                content_skill, action_arguments, strict=True,
            )
            if not confirmed_action or confirmed_action != action_name:
                raise ValueError("Invalid callback action")
        except Exception:
            return _content_factory_action_denied_response(CONTENT_FACTORY_STALE_ACTION_TEXT)

        # Preserve the action/arguments validated above. Identity and other
        # runtime-only values remain in callback_context.
        resumed_params = {"action": confirmed_action, **confirmed_params}
        client_request_id = str(param_overrides.get("client_request_id") or "").strip() or None

        callback_context = ContentFactoryCallbackContext(
            requester_id=user_id,
            channel_id=action_context.reply_channel,
            thread_ts=action_context.reply_thread_ts,
            confirmed=True,
            effective_slack_user_id=action_context.effective_slack_user_id,
            client_request_id=client_request_id,
            confirmation_card_id=value_data.get("prerequisite_card_id"),
            confirmed_action=confirmed_action,
            confirmed_params=confirmed_params,
        )

        asyncio.create_task(_handle_mention(
            {
                "user": user_id,
                "text": original_text,
                "channel": action_context.reply_channel,
                "thread_ts": action_context.reply_thread_ts,
                "param_overrides": resumed_params,
            },
            callback_context=callback_context,
        ))
        return JSONResponse(status_code=200, content={})

    if action_id == "publish_content_pr":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value) if value else {}
        except (json.JSONDecodeError, TypeError):
            value_data = {}
        if not isinstance(value_data, dict):
            value_data = {}

        job_id = str(value_data.get("job_id") or "").strip()
        domain = value_data.get("domain")
        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this article can publish it as a PR.",
            require_source_message_context=True,
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts
        reply_channel = action_context.reply_channel or channel_id
        reply_thread_ts = action_context.reply_thread_ts

        if not job_id:
            return _content_factory_action_denied_response(CONTENT_FACTORY_STALE_ACTION_TEXT)

        # The button job is a claim, never evidence of workflow ownership.
        # Do not use cached active_job_id: it may identify a child publish run.
        try:
            from .clients.mlai_backend import MLAIBackendClient

            settings = get_settings()
            client = MLAIBackendClient(
                base_url=settings.MLAI_BACKEND_URL,
                api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY,
            )
            resolution = await verify_content_factory_publish_job(
                client,
                identity=action_context.identity,
                job_id=job_id,
                channel_id=reply_channel,
                thread_ts=reply_thread_ts,
                domain=domain,
            )
        except ContentFactoryIdentityResolutionError as exc:
            return _content_factory_action_denied_response(str(exc))
        except Exception:
            return _content_factory_action_denied_response(
                "I couldn't verify this article's original workflow. Nothing was published. Try again later."
            )
        if resolution["resolution"] == "in_progress":
            return _content_factory_action_denied_response(
                "This article already has a publishing run in progress. Check the original article thread for updates."
            )
        domain = normalize_content_factory_domain(resolution["domain"])

        def publish_owner_is_current():
            current, error = _resolve_content_factory_action_context(
                payload=payload, value_data=value_data, acting_slack_user_id=user_id,
                denial_text=CONTENT_FACTORY_STALE_ACTION_TEXT, require_source_message_context=True,
            )
            return not error and current == action_context

        if not publish_owner_is_current():
            return _content_factory_action_denied_response(CONTENT_FACTORY_STALE_ACTION_TEXT)

        publish_fingerprint = hashlib.sha256(
            json.dumps(
                [
                    "content_factory_publish_pr",
                    requested_by_slack_user_id,
                    reply_channel,
                    reply_thread_ts,
                    job_id,
                ],
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        try:
            receipt_store = get_slack_receipt_store(
                str(settings.SLACK_RECEIPTS_DB_PATH)
            )
            claim_token = receipt_store.claim_lease(
                publish_fingerprint,
                lease_seconds=max(
                    600,
                    int(getattr(settings, "SLACK_RECEIPT_TTL_SECONDS", 600) or 600),
                ),
            )
        except Exception as exc:
            print(f"⚠️ Could not reserve Content Factory publish action ({exc.__class__.__name__})")
            return _content_factory_action_denied_response(
                "I couldn't safely reserve this publishing action. Nothing was published. Try again later."
            )
        if claim_token is None:
            return _content_factory_action_denied_response(
                "This publish action is already being processed. Check the original article thread for updates."
            )

        from .skills.contracts import ContentFactoryCallbackContext, PublishSubmissionState

        publish_submission = PublishSubmissionState()
        callback_context = ContentFactoryCallbackContext(
            requester_id=user_id,
            channel_id=reply_channel,
            thread_ts=reply_thread_ts,
            job_id=job_id,
            effective_slack_user_id=effective_slack_user_id,
            publish_submission=publish_submission,
        )

        await _handle_mention(
            {
                "user": user_id,
                "text": "publish this article as a PR",
                "channel": reply_channel,
                "thread_ts": reply_thread_ts,
                "param_overrides": {
                    "action": "publish_pr",
                    "domain": domain,
                },
            },
            callback_context=callback_context,
        )
        # Only a known pre-send failure or explicit rejection permits a retry.
        # Ambiguous submissions retain their duplicate protection.
        if publish_submission.release_claim:
            receipt_store.release(publish_fingerprint, claim_token=claim_token)
            if publish_submission.outcome == "rejected":
                try:
                    from .slack_client import get_slack_client
                    rejected_blocks = list(payload.get("message", {}).get("blocks", []))
                    rejected_blocks.append({
                        "type": "context",
                        "elements": [{
                            "type": "mrkdwn",
                            "text": (
                                "⚠️ Backend connection is unavailable. Retry this publish action once the connection returns."
                                if publish_submission.rejection_reason == "connection_unavailable"
                                else "⚠️ GitHub authorization is required. Reconnect, then retry this publish action."
                            ),
                        }],
                    })
                    get_slack_client().chat_update(
                        channel=msg_channel, ts=msg_ts,
                        text=payload.get("message", {}).get("text", ""),
                        blocks=rejected_blocks,
                    )
                except Exception as exc:
                    print(f"⚠️ Failed to update rejected publish action: {exc.__class__.__name__}")
        else:
            if publish_submission.outcome == "accepted":
                with get_agent()._thread_context_guard():
                    if publish_owner_is_current():
                        _remember_content_thread_context(
                            reply_channel,
                            reply_thread_ts,
                            domain,
                            "publish_pr",
                            active_job_id=job_id,
                            requested_by_slack_user_id=requested_by_slack_user_id,
                            effective_slack_user_id=effective_slack_user_id,
                        )

            try:
                from .slack_client import get_slack_client
                original_blocks = payload.get("message", {}).get("blocks", [])
                updated_blocks = []
                for block in original_blocks:
                    if block.get("block_id") == "content_ready_publish_actions":
                        continue
                    if block.get("type") == "actions":
                        elements = [element for element in block.get("elements", [])
                                    if element.get("action_id") != "publish_content_pr"]
                        if not elements:
                            continue
                        updated_blocks.append({**block, "elements": elements})
                        continue
                    updated_blocks.append(block)
                if publish_submission.outcome == "accepted":
                    status_text = (
                        "⏳ Publishing this article as a draft PR..."
                        if publish_submission.job_id
                        else "✅ Backend accepted the draft PR request; run tracking is unavailable."
                    )
                else:
                    status_text = (
                        "⚠️ Publication status is unknown. Duplicate protection is retained; "
                        "check this thread before retrying."
                    )
                updated_blocks.append({
                    "type": "context",
                    "elements": [{"type": "mrkdwn", "text": status_text}]
                })
                get_slack_client().chat_update(
                    channel=msg_channel, ts=msg_ts,
                    text=payload.get("message", {}).get("text", ""),
                    blocks=updated_blocks,
                )
            except Exception as e:
                print(f"⚠️ Failed to update publish-content-pr message: {e.__class__.__name__}")
        return JSONResponse(status_code=200, content={})

    # Handler for confirm_topic (new format)
    # Value format: "confirm:{keyword}:{job_id}"
    if action_id == "confirm_topic":
        value = actions[0].get("value", "")
        value_data: dict[str, Any] = {}
        keyword: Optional[str] = None
        job_id: Optional[str] = None
        domain: Optional[str] = None
        try:
            parsed_value = json.loads(value) if value else {}
        except json.JSONDecodeError:
            parsed_value = None
        if isinstance(parsed_value, dict):
            value_data = parsed_value
            keyword = str(value_data.get("keyword") or "").strip() or None
            job_id = str(value_data.get("job_id") or "").strip() or None
            domain = str(value_data.get("domain") or "").strip() or None
        elif value and value.startswith("confirm:"):
            parts = value.split(":", 2)
            if len(parts) >= 3:
                keyword = parts[1]
                job_id = parts[2]

        if not keyword or not job_id:
            return JSONResponse(status_code=400, content={"error": "Invalid value format"})

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this article can confirm the topic.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id

        print(f"✅ User {user_id} confirmed topic '{keyword}' for job {job_id}")

        from .clients.mlai_backend import MLAIBackendClient
        settings = get_settings()
        client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
        )

        try:
            confirm_kwargs = {
                "job_id": job_id,
                "slack_user_id": effective_slack_user_id or user_id,
                "confirmed_keyword": keyword,
                "request_source": CONTENT_FACTORY_REQUEST_SOURCE,
                **_content_factory_delegated_backend_kwargs(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ),
            }
            if domain:
                confirm_kwargs["domain"] = domain
            result = await client.confirm_article_topic(**confirm_kwargs)
            if _show_article_price_confirmation(
                result, channel_id=action_context.msg_channel, message_ts=action_context.msg_ts,
                thread_ts=(payload.get("message") or {}).get("thread_ts"),
                expected_generation=_content_factory_action_generation(action_context),
            ):
                return JSONResponse(status_code=200, content={})
            follow_up = _build_confirm_topic_follow_up(result)
            return _confirm_topic_json_response(
                keyword,
                follow_up,
                requested_by_slack_user_id=requested_by_slack_user_id,
                effective_slack_user_id=effective_slack_user_id,
                channel_id=action_context.reply_channel,
                thread_ts=action_context.reply_thread_ts,
                expected_generation=_content_factory_action_generation(action_context),
            )
        except Exception as e:
            if isinstance(e, ArticleQuoteUnavailableError):
                return _content_factory_action_denied_response(str(e))
            print(f"❌ Failed to confirm topic: {e}")
            import traceback
            traceback.print_exc()
            recovered_follow_up = await _resolve_confirm_follow_up_after_failure(
                client,
                slack_user_id=effective_slack_user_id or user_id,
                slack_channel_id=action_context.reply_channel,
                slack_thread_ts=action_context.reply_thread_ts,
                domain=domain,
                job_id=job_id,
                requested_by_slack_user_id=requested_by_slack_user_id,
            )
            if recovered_follow_up:
                return _confirm_topic_json_response(
                    keyword,
                    recovered_follow_up,
                    requested_by_slack_user_id=requested_by_slack_user_id,
                    effective_slack_user_id=effective_slack_user_id,
                    channel_id=action_context.reply_channel,
                    thread_ts=action_context.reply_thread_ts,
                    expected_generation=_content_factory_action_generation(action_context),
                )
            return _content_factory_action_denied_response(f"❌ Error confirming topic: {e}")

    # Handler for select_alternative (dropdown selection)
    # Value format: "confirm:{keyword}:{job_id}"
    if action_id == "select_alternative":
        selected_option = actions[0].get("selected_option", {})
        value = selected_option.get("value", "")
        value_data: dict[str, Any] = {}
        keyword: Optional[str] = None
        job_id: Optional[str] = None
        domain: Optional[str] = None
        try:
            parsed_value = json.loads(value) if value else {}
        except json.JSONDecodeError:
            parsed_value = None
        if isinstance(parsed_value, dict):
            value_data = parsed_value
            keyword = str(value_data.get("keyword") or "").strip() or None
            job_id = str(value_data.get("job_id") or "").strip() or None
            domain = str(value_data.get("domain") or "").strip() or None
        elif value and value.startswith("confirm:"):
            parts = value.split(":", 2)
            if len(parts) >= 3:
                keyword = parts[1]
                job_id = parts[2]

        if not keyword or not job_id:
            return JSONResponse(status_code=400, content={"error": "Invalid value format"})

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this article can confirm the topic.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id

        print(f"✅ User {user_id} selected alternative topic '{keyword}' for job {job_id}")

        from .clients.mlai_backend import MLAIBackendClient
        settings = get_settings()
        client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
        )

        try:
            confirm_kwargs = {
                "job_id": job_id,
                "slack_user_id": effective_slack_user_id or user_id,
                "confirmed_keyword": keyword,
                "request_source": CONTENT_FACTORY_REQUEST_SOURCE,
                **_content_factory_delegated_backend_kwargs(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ),
            }
            if domain:
                confirm_kwargs["domain"] = domain
            result = await client.confirm_article_topic(**confirm_kwargs)
            if _show_article_price_confirmation(
                result, channel_id=action_context.msg_channel, message_ts=action_context.msg_ts,
                thread_ts=(payload.get("message") or {}).get("thread_ts"),
                expected_generation=_content_factory_action_generation(action_context),
            ):
                return JSONResponse(status_code=200, content={})
            follow_up = _build_confirm_topic_follow_up(result)
            return _confirm_topic_json_response(
                keyword,
                follow_up,
                requested_by_slack_user_id=requested_by_slack_user_id,
                effective_slack_user_id=effective_slack_user_id,
                channel_id=action_context.reply_channel,
                thread_ts=action_context.reply_thread_ts,
                expected_generation=_content_factory_action_generation(action_context),
            )
        except Exception as e:
            if isinstance(e, ArticleQuoteUnavailableError):
                return _content_factory_action_denied_response(str(e))
            print(f"❌ Failed to confirm alternative topic: {e}")
            import traceback
            traceback.print_exc()
            recovered_follow_up = await _resolve_confirm_follow_up_after_failure(
                client,
                slack_user_id=effective_slack_user_id or user_id,
                slack_channel_id=action_context.reply_channel,
                slack_thread_ts=action_context.reply_thread_ts,
                domain=domain,
                job_id=job_id,
                requested_by_slack_user_id=requested_by_slack_user_id,
            )
            if recovered_follow_up:
                return _confirm_topic_json_response(
                    keyword,
                    recovered_follow_up,
                    requested_by_slack_user_id=requested_by_slack_user_id,
                    effective_slack_user_id=effective_slack_user_id,
                    channel_id=action_context.reply_channel,
                    thread_ts=action_context.reply_thread_ts,
                    expected_generation=_content_factory_action_generation(action_context),
                )
            return _content_factory_action_denied_response(f"❌ Error confirming topic: {e}")

    # Handler for cancel_topic (new format)
    # Value format: "cancel:{job_id}"
    if action_id == "cancel_topic":
        value = actions[0].get("value", "")
        value_data: dict[str, Any] = {}
        job_id: Optional[str] = None
        domain: Optional[str] = None
        try:
            parsed_value = json.loads(value) if value else {}
        except json.JSONDecodeError:
            parsed_value = None
        if isinstance(parsed_value, dict):
            value_data = parsed_value
            job_id = str(value_data.get("job_id") or "").strip() or None
            domain = str(value_data.get("domain") or "").strip() or None
        else:
            job_id = value.split(":", 1)[1] if ":" in value else None

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this article can cancel topic selection.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id

        print(f"❌ User {user_id} cancelled topic selection for job {job_id}")

        # Optionally notify backend to clean up the job
        if job_id:
            try:
                from .clients.mlai_backend import MLAIBackendClient
                settings = get_settings()
                client = MLAIBackendClient(
                    base_url=settings.MLAI_BACKEND_URL,
                    api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
                )
                await client.cancel_job(job_id, effective_slack_user_id or user_id)
            except Exception as e:
                print(f"⚠️ Failed to notify backend of cancellation: {e}")

        return JSONResponse(status_code=200, content={
            "response_type": "ephemeral",
            "replace_original": True,
            "text": "❌ Job cancelled.",
            "blocks": [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": "❌ Job cancelled."
                    }
                }
            ]
        })

    # Handler for scaffold_confirm
    # Value format: JSON string with domain, slack_user_id, channel_id, thread_ts
    if action_id == "scaffold_confirm":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON value format"})

        domain = value_data.get("domain")
        value_channel_id = value_data.get("channel_id")
        value_thread_ts = value_data.get("thread_ts")
        delivery_mode = value_data.get("delivery_mode")
        scan_run_id = str(value_data.get("scan_run_id") or "").strip()

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who initiated the scan can confirm this action.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts
        reply_channel = action_context.reply_channel
        reply_thread_ts = action_context.reply_thread_ts

        pending_scan = _get_pending_intent(
            requested_by_slack_user_id, domain, wait_for="scan_complete",
            effective_slack_user_id=effective_slack_user_id,
        )

        print(f"📁 User {user_id} confirmed scaffold for {domain}")

        if not scan_run_id:
            try:
                from .slack_client import get_slack_client
                slack_client = get_slack_client()
                original_blocks = payload.get("message", {}).get("blocks", [])
                updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
                updated_blocks.append({
                    "type": "context",
                    "elements": [{"type": "mrkdwn", "text": "⚠️ This scaffold button is from an older scan. Run a fresh scan and try again."}]
                })
                slack_client.chat_update(
                    channel=msg_channel,
                    ts=msg_ts,
                    text=payload.get("message", {}).get("text", ""),
                    blocks=updated_blocks
                )
            except Exception as e:
                print(f"⚠️ Failed to update stale scaffold message: {e}")
            post_message(
                channel=reply_channel,
                thread_ts=reply_thread_ts,
                text=f"⚠️ I need a fresh scan result before I can create the articles directory for *{domain}*. Please run the scan again."
            )
            return JSONResponse(status_code=200, content={})

        # 1. Remove buttons and show status via context block
        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            original_blocks = payload.get("message", {}).get("blocks", [])
            updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
            updated_blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": "✅ Creating articles directory..."}]
            })
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=payload.get("message", {}).get("text", ""),
                blocks=updated_blocks
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        # 2. Call mlai-backend scaffold API
        from .clients.mlai_backend import MLAIBackendClient
        settings = get_settings()
        backend_client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
        )

        try:
            result = await backend_client.decide_scaffold(
                scan_run_id=scan_run_id,
                decision="approve",
                domain=domain,
                slack_user_id=effective_slack_user_id or user_id,
                slack_channel_id=reply_channel,
                slack_thread_ts=reply_thread_ts,
                **_content_factory_delegated_backend_kwargs(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ),
            )

            status_code = result.get("status_code")
            data = result.get("data", {})

            if scan_run_id and status_code in {200, 202}:
                scaffold_job_id = data.get("scaffold_job_id")
                pending = _consume_scan_decision(action_context, domain, pending_scan)
                if pending and pending.get("action") == "write" and scaffold_job_id:
                    _remember_pending_intent(
                        requested_by_slack_user_id,
                        domain,
                        effective_slack_user_id=effective_slack_user_id,
                        intent_data=pending,
                        channel_id=reply_channel,
                        thread_ts=reply_thread_ts,
                        wait_for="scaffold_complete",
                        job_id=scaffold_job_id,
                        clear_job_id=True,
                    )
                print(f"✅ Scaffold initiated for {domain}")
            elif status_code == 200:
                # Already scaffolded
                pr_url = data.get("pr_url", "")
                preview_url = data.get("preview_url", "")
                details = []
                if pr_url:
                    details.append(f"PR: {pr_url}")
                if preview_url:
                    details.append(f"Preview: {preview_url}")
                detail_text = f" {' | '.join(details)}" if details else ""
                post_message(
                    channel=reply_channel,
                    thread_ts=reply_thread_ts,
                    text=f"📁 Articles directory already exists for *{domain}*.{detail_text}"
                )
            elif status_code == 400:
                error = data.get("error", "Unknown error")
                if data.get("needs_github_auth"):
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=(
                            _delegated_content_factory_auth_error_text(
                                effective_slack_user_id=effective_slack_user_id,
                                domain=domain,
                            )
                            if _is_delegated_content_factory_request(
                                requested_by_slack_user_id,
                                effective_slack_user_id,
                            )
                            else f"❌ GitHub authentication required for *{domain}*.\n\nPlease reconnect: {data.get('oauth_url', '')}"
                        ),
                    )
                else:
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=f"❌ Could not start scaffolding: {error}"
                    )
            elif status_code == 404:
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=f"❌ No configuration found for *{domain}*."
                    )
            elif status_code == 202:
                print(f"✅ Scaffold initiated for {domain}")
            elif status_code == 409:
                error = data.get("detail") or data.get("error") or "This scaffold request is no longer awaiting approval."
                post_message(
                    channel=reply_channel,
                    thread_ts=reply_thread_ts,
                    text=f"⚠️ Could not create articles directory for *{domain}*: {error}"
                )
            else:
                post_message(
                    channel=reply_channel,
                    thread_ts=reply_thread_ts,
                    text=f"❌ Unexpected response from backend (status {status_code})"
                )

        except Exception as e:
            print(f"❌ Failed to trigger scaffold: {e}")
            import traceback
            traceback.print_exc()
            post_message(
                channel=reply_channel,
                thread_ts=reply_thread_ts,
                text=f"❌ Error creating articles directory: {e}"
            )

        return JSONResponse(status_code=200, content={})

    # Handler for scaffold_skip
    # Value format: JSON string with domain
    if action_id == "scaffold_skip":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON value format"})

        domain = value_data.get("domain", "your site")
        value_channel_id = value_data.get("channel_id")
        value_thread_ts = value_data.get("thread_ts")
        scan_run_id = str(value_data.get("scan_run_id") or "").strip()

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who initiated the scan can confirm this action.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts
        reply_channel = action_context.reply_channel
        reply_thread_ts = action_context.reply_thread_ts

        pending_scan = _get_pending_intent(
            requested_by_slack_user_id, domain, wait_for="scan_complete",
            effective_slack_user_id=effective_slack_user_id,
        )

        print(f"⏭️ User {user_id} skipped scaffold for {domain}")

        # Replace buttons with context block
        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            original_blocks = payload.get("message", {}).get("blocks", [])
            updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
            updated_blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": f"Skipped. You can scaffold later with `@Roo scaffold {domain}`"}]
            })
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=payload.get("message", {}).get("text", ""),
                blocks=updated_blocks
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        if scan_run_id:
            from .clients.mlai_backend import MLAIBackendClient
            settings = get_settings()
            backend_client = MLAIBackendClient(
                base_url=settings.MLAI_BACKEND_URL,
                api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
            )
            try:
                result = await backend_client.decide_scaffold(
                    scan_run_id=scan_run_id,
                    decision="deny",
                    domain=domain,
                    slack_user_id=effective_slack_user_id or user_id,
                    slack_channel_id=reply_channel,
                    slack_thread_ts=reply_thread_ts,
                    **_content_factory_delegated_backend_kwargs(
                        requested_by_slack_user_id,
                        effective_slack_user_id,
                    ),
                )
                if result.get("status_code") not in {200, 202, 409}:
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=f"⚠️ Could not record scaffold skip for *{domain}*."
                    )
                _consume_scan_decision(action_context, domain, pending_scan)
            except Exception as e:
                print(f"⚠️ Failed to deny scaffold approval: {e}")

        return JSONResponse(status_code=200, content={})

    # Handler for write_first_article
    # Value format: JSON string with domain, slack_user_id, channel_id, thread_ts
    if action_id == "write_first_article":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON value format"})

        domain = value_data.get("domain")
        value_channel_id = value_data.get("channel_id")
        value_thread_ts = value_data.get("thread_ts")
        client_request_id = _content_factory_client_request_id(value_data.get("client_request_id"))
        delivery_mode = value_data.get("delivery_mode")
        delivery_mode_confirmed = bool(value_data.get("delivery_mode_confirmed")) if delivery_mode is not None else None

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who initiated the scan can confirm this action.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts
        reply_channel = action_context.reply_channel
        reply_thread_ts = action_context.reply_thread_ts
        expected_generation = _content_factory_action_generation(action_context)
        if not _content_factory_generation_is_current(
            reply_channel, reply_thread_ts, expected_generation,
        ):
            # Signed button claims can identify a legacy nondelegated requester,
            # but only saved workflow state authorizes a backend write.
            return _content_factory_action_denied_response(CONTENT_FACTORY_STALE_ACTION_TEXT)

        print(f"✍️ User {user_id} requested first article for {domain}")

        # 1. Remove buttons and show status via context block
        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            updated_blocks = build_live_status_blocks(
                domain,
                summary_text="Starting article generation. I'll keep this message updated.",
                include_decision_stage=False,
                current_stage="preparing",
            )
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=f"Starting Content Factory for {domain}",
                blocks=updated_blocks
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        # 2. Trigger article generation (no topic = auto-research)
        from .clients.mlai_backend import MLAIBackendClient
        from .slack_client import get_user_info
        settings = get_settings()
        backend_client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
        )

        try:
            slack_info = get_user_info(requested_by_slack_user_id or user_id)
            real_name = str(slack_info.get("real_name") or "").strip()
            name_parts = real_name.split(" ", 1) if real_name else []
            # User-info lookup is synchronous but may take time; recheck the
            # generation at the actual backend submission boundary as well.
            if not _content_factory_generation_is_current(
                reply_channel, reply_thread_ts, expected_generation,
            ):
                return _content_factory_action_denied_response(CONTENT_FACTORY_STALE_ACTION_TEXT)
            result = await backend_client.trigger_article_generation(
                slack_user_id=effective_slack_user_id or user_id,
                domain=domain,
                delivery_mode=delivery_mode,
                delivery_mode_confirmed=delivery_mode_confirmed,
                slack_channel_id=reply_channel,
                slack_thread_ts=reply_thread_ts,
                progress_message_ts=msg_ts,
                client_request_id=client_request_id,
                request_source="roo_slackbot",
                user_email=str(slack_info.get("email") or "").strip().lower() or None,
                user_first_name=name_parts[0] if name_parts else None,
                user_last_name=name_parts[1] if len(name_parts) > 1 else None,
                user_avatar_url=str(slack_info.get("image_192") or "").strip() or None,
                **_content_factory_delegated_backend_kwargs(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ),
            )
            if _show_article_price_confirmation(
                result, channel_id=msg_channel, message_ts=msg_ts,
                thread_ts=(payload.get("message") or {}).get("thread_ts"),
                expected_generation=_content_factory_action_generation(action_context),
            ):
                return JSONResponse(status_code=200, content={})
            print(f"✅ Article generation triggered for {domain}: {result}")
            if result.get("job_id") or result.get("run_id"):
                job_id = result.get("job_id") or result.get("run_id")
                generation_is_current = get_agent().remember_thread_context_if_generation(
                    reply_channel,
                    reply_thread_ts,
                    expected_generation=expected_generation,
                    domain=domain,
                    workflow="write",
                    active_job_id=job_id,
                )
                # Monitor a backend-accepted historical run even when a newer
                # workflow won the thread-state fence during the request.
                asyncio.create_task(_watch_content_factory_quiet_run(job_id))
                if not generation_is_current:
                    return _stale_content_factory_follow_up_response(
                        _build_confirm_topic_follow_up(result, default_domain=domain),
                    )
        except Exception as e:
            print(f"❌ Failed to trigger article generation: {e}")
            import traceback
            traceback.print_exc()
            post_message(
                channel=reply_channel,
                thread_ts=reply_thread_ts,
                text=f"❌ Error starting article generation: {e}"
            )

        return JSONResponse(status_code=200, content={})

    # Handler for write_article_skip
    # Value format: JSON string with domain
    if action_id in ("write_article_skip", "write_skip"):
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON value format"})

        domain = value_data.get("domain", "your site")

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this scan can skip the first article prompt.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts

        print(f"⏭️ User {user_id} skipped first article for {domain}")

        # Replace buttons with context block
        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            original_blocks = payload.get("message", {}).get("blocks", [])
            updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
            updated_blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": "Skipped. Say `@Roo write me an article about [topic]` anytime."}]
            })
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=payload.get("message", {}).get("text", ""),
                blocks=updated_blocks
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        return JSONResponse(status_code=200, content={})

    # Handler for article_research_best
    # Value format: JSON string with domain, slack_user_id, channel_id, thread_ts
    if action_id == "article_research_best":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON value format"})

        domain = value_data.get("domain")
        value_channel_id = value_data.get("channel_id")
        value_thread_ts = value_data.get("thread_ts")
        client_request_id = _content_factory_client_request_id(value_data.get("client_request_id"))
        delivery_mode = value_data.get("delivery_mode")
        delivery_mode_confirmed = bool(value_data.get("delivery_mode_confirmed")) if delivery_mode is not None else None

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who initiated this request can choose the article direction.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts
        reply_channel = action_context.reply_channel
        reply_thread_ts = action_context.reply_thread_ts

        print(f"🔍 User {user_id} chose article discovery for {domain}")
        _remember_content_thread_context(
            reply_channel,
            reply_thread_ts,
            domain,
            "research",
            requested_by_slack_user_id=requested_by_slack_user_id,
            effective_slack_user_id=effective_slack_user_id,
        )
        price_workflow_generation = _saved_content_factory_generation(
            reply_channel, reply_thread_ts,
        )

        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            updated_blocks = build_live_status_blocks(
                domain,
                summary_text="Starting discovery to find the best article opportunity. I'll keep this message updated.",
                include_decision_stage=True,
                current_stage="preparing",
            )
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=f"Starting Content Factory for {domain}",
                blocks=updated_blocks
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        from .clients.mlai_backend import MLAIBackendClient
        from .slack_client import get_user_info

        settings = get_settings()
        backend_client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY,
        )
        try:
            slack_info = get_user_info(requested_by_slack_user_id or user_id)
            real_name = str(slack_info.get("real_name") or "").strip()
            name_parts = real_name.split(" ", 1) if real_name else []
            result = await backend_client.trigger_article_generation(
                slack_user_id=effective_slack_user_id or user_id,
                domain=domain,
                delivery_mode=delivery_mode,
                delivery_mode_confirmed=delivery_mode_confirmed,
                slack_channel_id=reply_channel,
                slack_thread_ts=reply_thread_ts,
                progress_message_ts=msg_ts,
                client_request_id=client_request_id,
                request_source=CONTENT_FACTORY_REQUEST_SOURCE,
                user_email=str(slack_info.get("email") or "").strip().lower() or None,
                user_first_name=name_parts[0] if name_parts else None,
                user_last_name=name_parts[1] if len(name_parts) > 1 else None,
                user_avatar_url=str(slack_info.get("image_192") or "").strip() or None,
                **_content_factory_delegated_backend_kwargs(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ),
            )
            if _show_article_price_confirmation(
                result, channel_id=msg_channel, message_ts=msg_ts,
                thread_ts=(payload.get("message") or {}).get("thread_ts"),
                expected_generation=price_workflow_generation,
            ):
                return JSONResponse(status_code=200, content={})
            print(f"✅ Article discovery triggered for {domain}: {result}")
            if str(result.get("status") or "").strip().lower() == "awaiting_delivery_mode":
                follow_up = _build_confirm_topic_follow_up(result, default_domain=domain)
                if not get_agent().remember_thread_context_if_generation(
                    reply_channel,
                    reply_thread_ts,
                    expected_generation=price_workflow_generation,
                    domain=domain,
                    workflow="awaiting_delivery_mode",
                    active_job_id=follow_up.get("active_job_id"),
                ):
                    return _stale_content_factory_follow_up_response(follow_up)
                try:
                    from .slack_client import get_slack_client
                    get_slack_client().chat_update(
                        channel=msg_channel,
                        ts=msg_ts,
                        text=f"Choose delivery mode for {domain}",
                        blocks=_build_article_delivery_mode_blocks(
                            domain=domain,
                            job_id=follow_up["active_job_id"],
                            recommended_delivery_mode=result.get("recommended_delivery_mode"),
                            requested_by_slack_user_id=requested_by_slack_user_id,
                            effective_slack_user_id=effective_slack_user_id,
                            identity_revision=price_workflow_generation["identity_revision"],
                        ),
                    )
                except Exception as update_error:
                    print(f"⚠️ Failed to update delivery-mode prompt: {update_error}")
            elif result.get("job_id") or result.get("run_id"):
                job_id = result.get("job_id") or result.get("run_id")
                if not get_agent().remember_thread_context_if_generation(
                    reply_channel,
                    reply_thread_ts,
                    expected_generation=price_workflow_generation,
                    domain=domain,
                    workflow="research",
                    active_job_id=job_id,
                ):
                    return _stale_content_factory_follow_up_response(
                        _build_confirm_topic_follow_up(result, default_domain=domain),
                    )
                asyncio.create_task(_watch_content_factory_quiet_run(job_id))
        except Exception as e:
            print(f"❌ Failed to trigger article discovery: {e}")
            post_message(
                channel=reply_channel,
                thread_ts=reply_thread_ts,
                text=f"❌ Error starting article discovery: {e}"
            )
        return JSONResponse(status_code=200, content={})

    # Handler for article_provide_topic
    # Value format: JSON string with domain, slack_user_id, channel_id, thread_ts
    if action_id == "article_provide_topic":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON value format"})

        domain = value_data.get("domain")
        value_channel_id = value_data.get("channel_id")
        value_thread_ts = value_data.get("thread_ts")
        delivery_mode = value_data.get("delivery_mode")

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who initiated this request can choose the article direction.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts
        reply_channel = action_context.reply_channel
        reply_thread_ts = action_context.reply_thread_ts

        is_dm = bool(reply_channel and reply_channel.startswith("D"))
        cost_guidance = "I’ll show your article price for confirmation before generation starts."
        guidance_text = (
            "✅ Reply here with the topic you want me to write about. "
            "I'll still research the best keywords, title, and talking points so it has the best chance to rank. "
            f"{cost_guidance}"
            if is_dm else
            "✅ Reply in this thread with something like `@Roo write about AI for clinic workflows`. "
            "I'll still research the best keywords, title, and talking points so it has the best chance to rank. "
            f"{cost_guidance}"
        )
        if delivery_mode == "content_only":
            guidance_text += " I'll keep this in content-only mode unless you tell me otherwise."
        elif delivery_mode == "publish_code":
            guidance_text += " I'll keep this in publish-via-code mode unless you tell me otherwise."

        print(f"📝 User {user_id} will provide the article topic for {domain}")
        _remember_content_thread_context(
            reply_channel,
            reply_thread_ts,
            domain,
            "write",
            requested_by_slack_user_id=requested_by_slack_user_id,
            effective_slack_user_id=effective_slack_user_id,
        )

        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            original_blocks = payload.get("message", {}).get("blocks", [])
            updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
            updated_blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": guidance_text}]
            })
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=payload.get("message", {}).get("text", ""),
                blocks=updated_blocks
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        return JSONResponse(status_code=200, content={})

    if action_id == "select_article_delivery_mode":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON value format"})

        job_id = value_data.get("job_id")
        domain = value_data.get("domain")
        delivery_mode = value_data.get("delivery_mode")
        if not job_id or delivery_mode not in {"content_only", "publish_code"}:
            return JSONResponse(status_code=400, content={"error": "job_id and delivery_mode are required"})

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this article can choose the delivery mode.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id

        from .clients.mlai_backend import MLAIBackendClient

        settings = get_settings()
        client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY,
        )

        try:
            result = await client.set_article_delivery_mode(
                job_id,
                delivery_mode,
                request_source=CONTENT_FACTORY_REQUEST_SOURCE,
            )
            if result.get("job_id") or result.get("run_id"):
                next_job_id = result.get("job_id") or result.get("run_id")
                if not get_agent().remember_thread_context_if_generation(
                    action_context.reply_channel,
                    action_context.reply_thread_ts,
                    expected_generation=_content_factory_action_generation(action_context),
                    domain=domain,
                    workflow="awaiting_delivery_mode",
                    active_job_id=next_job_id,
                ):
                    return JSONResponse(status_code=200, content={
                        "response_type": "ephemeral",
                        "text": (
                            "The delivery choice was applied to the earlier article request, "
                            "but this thread now has a newer workflow. Its ownership and job "
                            "were left unchanged."
                        ),
                    })
                asyncio.create_task(_watch_content_factory_quiet_run(next_job_id))

            selected_label = "content-only" if delivery_mode == "content_only" else "publish-via-code"
            return JSONResponse(status_code=200, content={
                "response_type": "ephemeral",
                "replace_original": True,
                "text": f"⏳ {selected_label} selected. Roo is continuing the article run now.",
                "blocks": [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"⏳ *{selected_label}* selected for *{domain or 'this domain'}*.\nRoo is continuing the article run now.",
                        },
                    }
                ],
            })
        except httpx.HTTPStatusError as exc:
            error_data = {}
            try:
                error_data = exc.response.json()
            except Exception:
                error_data = {"error": str(exc)}

            if exc.response.status_code == 412 and error_data.get("error_code") == "PUBLISH_TARGET_ACTION_REQUIRED":
                if _is_delegated_content_factory_request(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ):
                    return JSONResponse(status_code=200, content={
                        "response_type": "ephemeral",
                        "replace_original": True,
                        "text": _delegated_content_factory_auth_error_text(
                            effective_slack_user_id=effective_slack_user_id,
                            domain=domain,
                        ),
                        "blocks": [
                            {
                                "type": "section",
                                "text": {
                                    "type": "mrkdwn",
                                    "text": _delegated_content_factory_auth_error_text(
                                        effective_slack_user_id=effective_slack_user_id,
                                        domain=domain,
                                    ),
                                },
                            }
                        ],
                    })

                auth_url = None
                if domain:
                    auth_response = await client.get_github_auth_url(
                        effective_slack_user_id or user_id,
                        domain=domain,
                    )
                    auth_url = auth_response.get("auth_url")

                blocks = [
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": (
                                f"Publish mode isn't ready for *{domain or 'this domain'}* yet.\n\n"
                                "I need a connected GitHub repo before I can open the PR flow. "
                                "You can connect GitHub now or switch back to content-only."
                            ),
                        },
                    },
                ]
                if auth_url:
                    blocks.append(
                        {
                            "type": "actions",
                            "elements": [
                                {
                                    "type": "button",
                                    "text": {"type": "plain_text", "text": f"Connect GitHub for {domain or 'this domain'}", "emoji": True},
                                    "url": auth_url,
                                    "action_id": "connect_github",
                                    "style": "primary",
                                }
                            ],
                        }
                    )
                return JSONResponse(status_code=200, content={
                    "response_type": "ephemeral",
                    "replace_original": True,
                    "text": error_data.get("error") or error_data.get("message") or "Publish mode needs GitHub first.",
                    "blocks": blocks,
                })

            return JSONResponse(status_code=200, content={
                "response_type": "ephemeral",
                "text": f"❌ Error selecting delivery mode: {error_data.get('error', str(exc))}",
            })

    # Handler for article_system_* decisions
    if action_id in {"article_system_use_detected", "article_system_rescan", "article_system_scaffold"}:
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON value format"})

        domain = value_data.get("domain")
        value_channel_id = value_data.get("channel_id")
        value_thread_ts = value_data.get("thread_ts")
        original_intent = value_data.get("original_intent", {})

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this article can choose the article-system action.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts
        reply_channel = action_context.reply_channel
        reply_thread_ts = action_context.reply_thread_ts

        decision = {
            "article_system_use_detected": "use_detected",
            "article_system_rescan": "rescan",
            "article_system_scaffold": "scaffold",
        }[action_id]
        pending_wait_for = {
            "rescan": "scan_complete",
            "scaffold": "scaffold_complete",
        }.get(decision)

        progress_text = {
            "use_detected": "✅ Using detected article structure...",
            "rescan": "✅ Re-scanning repository...",
            "scaffold": "✅ Creating articles directory...",
        }[decision]

        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            original_blocks = payload.get("message", {}).get("blocks", [])
            updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
            updated_blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": progress_text}],
            })
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=payload.get("message", {}).get("text", ""),
                blocks=updated_blocks,
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        from .clients.mlai_backend import MLAIBackendClient
        settings = get_settings()
        backend_client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY,
        )

        try:
            result = await backend_client.decide_article_system(
                domain=domain,
                slack_user_id=effective_slack_user_id or user_id,
                decision=decision,
                **_content_factory_delegated_backend_kwargs(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ),
            )
            status_code = result.get("status_code")
            data = result.get("data", {})

            if status_code in {200, 202}:
                if original_intent and pending_wait_for:
                    pending = _remember_pending_intent(
                        requested_by_slack_user_id,
                        domain,
                        effective_slack_user_id=effective_slack_user_id,
                        intent_data=original_intent,
                        channel_id=reply_channel,
                        thread_ts=reply_thread_ts,
                        wait_for=pending_wait_for,
                        job_id=_extract_job_id(data),
                        clear_job_id=True,
                    )
                    if pending:
                        print(
                            "   📌 Stored pending intent: "
                            f"{original_intent.get('action')} for "
                            f"{requested_by_slack_user_id}:{effective_slack_user_id}:{domain}"
                        )
                elif decision == "use_detected":
                    _get_pending_intent(
                        requested_by_slack_user_id,
                        domain,
                        consume=True,
                        effective_slack_user_id=effective_slack_user_id,
                    )

                if decision == "use_detected":
                    detected = (
                        (data.get("article_system") or {}).get("directory_path")
                        or (data.get("article_system") or {}).get("directory_name")
                        or "the detected article directory"
                    )
                    if data.get("resume_triggered"):
                        post_message(
                            channel=reply_channel,
                            thread_ts=reply_thread_ts,
                            text=(
                                f"✅ Using the detected article system at `{detected}`.\n"
                                f"I've resumed your pending article request."
                            ),
                        )
                    else:
                        post_message(
                            channel=reply_channel,
                            thread_ts=reply_thread_ts,
                            text=f"✅ Using the detected article system at `{detected}`.",
                        )
                elif decision == "rescan":
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=f"🔄 Re-scanning *{domain}* now. I'll reply here when it's complete.",
                    )
                else:
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=f"📁 Setting up the articles directory for *{domain}* now.",
                    )
            else:
                error_msg = data.get("error", f"Unexpected backend response ({status_code})")
                post_message(
                    channel=reply_channel,
                    thread_ts=reply_thread_ts,
                    text=f"❌ Could not process that article-system decision: {error_msg}",
                )
        except Exception as e:
            print(f"❌ Failed to process article-system decision: {e}")
            post_message(
                channel=reply_channel,
                thread_ts=reply_thread_ts,
                text=f"❌ Error processing article-system decision: {e}",
            )

        return JSONResponse(status_code=200, content={})

    # Handler for prerequisite_scan
    # User clicked "Scan Codebase" from a prerequisite message
    if action_id == "prerequisite_scan":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON value format"})

        domain = value_data.get("domain")
        value_channel_id = value_data.get("channel_id")
        value_thread_ts = value_data.get("thread_ts")
        original_intent = value_data.get("original_intent", {})

        print(f"🔍 User {user_id} triggered prerequisite scan for {domain}")

        # Slack can display the card before its posting call returns. Wait
        # briefly for the delivery result and ownership binding in this worker.
        if original_intent and isinstance(value_data.get("prerequisite_card_id"), str):
            delivery = getattr(
                get_agent(), "_pending_content_factory_card_deliveries", {},
            ).get(value_data["prerequisite_card_id"])
            if delivery is not None:
                try:
                    # Leave time for signature verification and Slack's
                    # acknowledgement; a timeout remains safely retryable.
                    await asyncio.wait_for(delivery.wait(), timeout=1)
                except asyncio.TimeoutError:
                    return _content_factory_action_denied_response(
                        "This card is still being delivered. Please try the button again shortly."
                    )

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this run can start the prerequisite scan.",
            # Scaffold/write prerequisite cards carry original_intent and
            # must be tied to the generation established by their delivery.
            # Legacy repeat-scan prompts have no workflow intent and retain
            # their existing identity-based compatibility behavior.
            require_identity_revision=bool(original_intent),
            claim_prerequisite=True,
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts
        reply_channel = action_context.reply_channel
        reply_thread_ts = action_context.reply_thread_ts

        # Remove buttons and show status
        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            original_blocks = payload.get("message", {}).get("blocks", [])
            updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
            updated_blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": "✅ Scanning codebase..."}]
            })
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=payload.get("message", {}).get("text", ""),
                blocks=updated_blocks
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        # Trigger scan via backend
        from .clients.mlai_backend import MLAIBackendClient
        settings = get_settings()
        backend_client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
        )

        try:
            result = await backend_client.trigger_repo_scan(
                slack_user_id=effective_slack_user_id or user_id,
                slack_channel_id=reply_channel,
                slack_thread_ts=reply_thread_ts,
                domain=domain,
                **_content_factory_delegated_backend_kwargs(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ),
            )
            if original_intent:
                # The backend await can overlap a newer workflow. An accepted
                # response may belong to a card that no longer owns the thread.
                _, stale_error = _resolve_content_factory_action_context(
                    payload=payload,
                    value_data=value_data,
                    acting_slack_user_id=user_id,
                    denial_text="⚠️ Only the user who requested this run can start the prerequisite scan.",
                    require_identity_revision=True,
                )
                if stale_error is not None:
                    return stale_error
            if result.get("error"):
                error_msg = result.get("message", "Unknown error")
                # Check if auth-related error — show reconnect button
                if result.get("needs_github_auth"):
                    if _is_delegated_content_factory_request(
                        requested_by_slack_user_id,
                        effective_slack_user_id,
                    ):
                        post_message(
                            channel=reply_channel,
                            thread_ts=reply_thread_ts,
                            text=_delegated_content_factory_auth_error_text(
                                effective_slack_user_id=effective_slack_user_id,
                                domain=domain,
                            ),
                        )
                        return JSONResponse(status_code=200, content={})
                    oauth_url = result.get("oauth_url")
                    if not oauth_url:
                        try:
                            auth_resp = await backend_client.get_github_auth_url(
                                effective_slack_user_id or user_id,
                                domain=domain,
                            )
                            oauth_url = auth_resp.get("auth_url")
                        except Exception:
                            oauth_url = None
                    if original_intent:
                        # Fetching an auth URL can also yield to a newer
                        # workflow after the initial post-scan check.
                        _, stale_error = _resolve_content_factory_action_context(
                            payload=payload,
                            value_data=value_data,
                            acting_slack_user_id=user_id,
                            denial_text="⚠️ Only the user who requested this run can start the prerequisite scan.",
                            require_identity_revision=True,
                        )
                        if stale_error is not None:
                            return stale_error
                    blocks = [
                        {
                            "type": "section",
                            "text": {
                                "type": "mrkdwn",
                                "text": f"❌ Scan failed: {error_msg}"
                            }
                        }
                    ]
                    if oauth_url:
                        blocks.append({
                            "type": "actions",
                            "elements": [
                                {
                                    "type": "button",
                                    "text": {
                                        "type": "plain_text",
                                        "text": "Re-connect GitHub",
                                        "emoji": True
                                    },
                                    "url": oauth_url,
                                    "action_id": "connect_github",
                                    "style": "danger"
                                },
                                {
                                    "type": "button",
                                    "text": {
                                        "type": "plain_text",
                                        "text": "I've Connected - Resume",
                                        "emoji": True
                                    },
                                    "action_id": "resume_scan",
                                    "value": json.dumps(
                                        _content_factory_identity_payload(
                                            requested_by_slack_user_id=requested_by_slack_user_id,
                                            effective_slack_user_id=effective_slack_user_id,
                                            domain=domain,
                                            channel_id=reply_channel,
                                            thread_ts=reply_thread_ts,
                                        )
                                    ),
                                    "style": "primary"
                                }
                            ]
                        })
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=f"❌ Scan failed: {error_msg}",
                        blocks=blocks
                    )
                else:
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=f"❌ Scan failed: {error_msg}"
                    )
            else:
                if original_intent:
                    # The thread owner may also change from a worker thread.
                    # Check and record under the same guard used for binding.
                    agent = get_agent()
                    with agent._thread_context_guard():
                        _, stale_error = _resolve_content_factory_action_context(
                            payload=payload,
                            value_data=value_data,
                            acting_slack_user_id=user_id,
                            denial_text="⚠️ Only the user who requested this run can start the prerequisite scan.",
                            require_identity_revision=True,
                        )
                        if stale_error is not None:
                            return stale_error
                        pending = _remember_pending_intent(
                            requested_by_slack_user_id,
                            domain,
                            effective_slack_user_id=effective_slack_user_id,
                            intent_data={**original_intent, "prerequisite_card_id": value_data["prerequisite_card_id"]},
                            channel_id=reply_channel,
                            thread_ts=reply_thread_ts,
                            wait_for="scan_complete",
                            job_id=_extract_job_id(result),
                            clear_job_id=True,
                        )
                    if pending:
                        print(
                            "   📌 Stored pending intent: "
                            f"{original_intent.get('action')} for "
                            f"{requested_by_slack_user_id}:{effective_slack_user_id}:{domain}"
                        )
                print(f"✅ Scan triggered for {domain}")
        except Exception as e:
            print(f"❌ Failed to trigger scan: {e}")
            post_message(
                channel=reply_channel,
                thread_ts=reply_thread_ts,
                text=f"❌ Error starting scan: {e}"
            )

        return JSONResponse(status_code=200, content={})

    # Handler for prerequisite_scaffold
    # User clicked "Set Up Articles Directory" from a prerequisite message
    if action_id == "prerequisite_scaffold":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON value format"})

        domain = value_data.get("domain")
        value_channel_id = value_data.get("channel_id")
        value_thread_ts = value_data.get("thread_ts")
        original_intent = value_data.get("original_intent", {})

        print(f"📁 User {user_id} triggered prerequisite scaffold for {domain}")

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this run can create the articles directory.",
            require_identity_revision=bool(original_intent),
            claim_prerequisite=True,
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts
        reply_channel = action_context.reply_channel
        reply_thread_ts = action_context.reply_thread_ts

        # Remove buttons and show status
        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            original_blocks = payload.get("message", {}).get("blocks", [])
            updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
            updated_blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": "✅ Creating articles directory..."}]
            })
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=payload.get("message", {}).get("text", ""),
                blocks=updated_blocks
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        # Trigger scaffold via backend
        from .clients.mlai_backend import MLAIBackendClient
        settings = get_settings()
        backend_client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
        )

        try:
            result = await backend_client.scaffold_articles(
                domain=domain,
                slack_user_id=effective_slack_user_id or user_id,
                slack_channel_id=reply_channel,
                slack_thread_ts=reply_thread_ts,
                **_content_factory_delegated_backend_kwargs(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ),
            )

            if original_intent:
                _, stale_error = _resolve_content_factory_action_context(
                    payload=payload, value_data=value_data, acting_slack_user_id=user_id,
                    denial_text=CONTENT_FACTORY_STALE_ACTION_TEXT, require_identity_revision=True,
                )
                if stale_error is not None:
                    return stale_error

            status_code = result.get("status_code")
            data = result.get("data", {})

            if status_code == 200:
                pr_url = data.get("pr_url", "")
                if original_intent and original_intent.get("action") == "write":
                    await _trigger_article_generation_from_pending(
                        {
                            **original_intent,
                            "channel_id": reply_channel,
                            "thread_ts": reply_thread_ts,
                        },
                        requested_by_slack_user_id=requested_by_slack_user_id or user_id,
                        effective_slack_user_id=effective_slack_user_id or user_id,
                        domain=domain,
                        fallback_channel_id=reply_channel,
                        fallback_thread_ts=reply_thread_ts,
                    )
                else:
                    preview_url = data.get("preview_url", "")
                    details = []
                    if pr_url:
                        details.append(f"PR: {pr_url}")
                    if preview_url:
                        details.append(f"Preview: {preview_url}")
                    detail_text = f" {' | '.join(details)}" if details else ""
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=f"📁 Articles directory already exists for *{domain}*.{detail_text}"
                    )
            elif status_code == 400:
                error = data.get("error", "Unknown error")
                if data.get("needs_github_auth"):
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=(
                            _delegated_content_factory_auth_error_text(
                                effective_slack_user_id=effective_slack_user_id,
                                domain=domain,
                            )
                            if _is_delegated_content_factory_request(
                                requested_by_slack_user_id,
                                effective_slack_user_id,
                            )
                            else f"❌ GitHub authentication required for *{domain}*.\n\nPlease reconnect: {data.get('oauth_url', '')}"
                        ),
                    )
                else:
                    post_message(
                        channel=reply_channel,
                        thread_ts=reply_thread_ts,
                        text=f"❌ Scaffolding failed: {error}"
                    )
            elif status_code == 202:
                if original_intent:
                    with get_agent()._thread_context_guard():
                        _, stale_error = _resolve_content_factory_action_context(
                            payload=payload, value_data=value_data, acting_slack_user_id=user_id,
                            denial_text=CONTENT_FACTORY_STALE_ACTION_TEXT, require_identity_revision=True,
                        )
                        if stale_error is not None:
                            return stale_error
                        pending = _remember_pending_intent(
                            requested_by_slack_user_id,
                            domain,
                            effective_slack_user_id=effective_slack_user_id,
                            intent_data={**original_intent, "prerequisite_card_id": value_data["prerequisite_card_id"]},
                            channel_id=reply_channel,
                            thread_ts=reply_thread_ts,
                            wait_for="scaffold_complete",
                            job_id=_extract_job_id(result),
                            clear_job_id=True,
                        )
                    if pending:
                        print(
                            "   📌 Stored pending intent: "
                            f"{original_intent.get('action')} for "
                            f"{requested_by_slack_user_id}:{effective_slack_user_id}:{domain}"
                        )
                print(f"✅ Scaffold initiated for {domain}")
            else:
                post_message(
                    channel=reply_channel,
                    thread_ts=reply_thread_ts,
                    text=f"❌ Unexpected response (status {status_code})"
                )

        except Exception as e:
            print(f"❌ Failed to trigger scaffold: {e}")
            post_message(
                channel=reply_channel,
                thread_ts=reply_thread_ts,
                text=f"❌ Error creating articles directory: {e}"
            )

        return JSONResponse(status_code=200, content={})

    # Handler for prerequisite_cancel
    if action_id == "prerequisite_cancel":
        value = actions[0].get("value", "")
        try:
            value_data = json.loads(value)
        except json.JSONDecodeError:
            value_data = {}

        domain = value_data.get("domain", "")
        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=value_data,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this run can cancel it.",
            claim_prerequisite=True,
        )
        if action_error is not None:
            return action_error

        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts

        # This prompt precedes submission. Dismissing it must never consume
        # another job that happens to share its requester and domain.
        # Replace buttons with context block
        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            original_blocks = payload.get("message", {}).get("blocks", [])
            updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
            updated_blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": "Cancelled."}]
            })
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=payload.get("message", {}).get("text", ""),
                blocks=updated_blocks
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        return JSONResponse(status_code=200, content={})

    # Handler for confirm_topic_btn_* (backend sends these during topic selection)
    # Value format: "confirm_topic:{job_id}:{option_index}"
    if action_id.startswith("confirm_topic_btn"):
        value = actions[0].get("value", "")
        if not value or not value.startswith("confirm_topic:"):
            return JSONResponse(status_code=400, content={"error": "Invalid value format"})

        parts = value.split(":")
        if len(parts) < 2:
            return JSONResponse(status_code=400, content={"error": "Invalid value format"})

        job_id = parts[1]

        try:
            option_index = int(parts[2]) if len(parts) > 2 else 0
        except ValueError:
            option_index = 0

        print(f"✅ User {user_id} confirmed topic for job {job_id}, option {option_index}")

        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=None,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this article can confirm the topic.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        effective_slack_user_id = action_context.effective_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts

        # Call confirm endpoint
        from .clients.mlai_backend import MLAIBackendClient
        settings = get_settings()
        client = MLAIBackendClient(
            base_url=settings.MLAI_BACKEND_URL,
            api_key=settings.ROO_API_KEY or settings.MLAI_API_KEY
        )

        try:
            result = await client.confirm_article_topic(
                job_id=job_id,
                slack_user_id=effective_slack_user_id or user_id,
                option_index=option_index,
                request_source=CONTENT_FACTORY_REQUEST_SOURCE,
                **_content_factory_delegated_backend_kwargs(
                    requested_by_slack_user_id,
                    effective_slack_user_id,
                ),
            )
            print(f"✅ Topic confirmed for job {job_id}")
            if _show_article_price_confirmation(
                result, channel_id=action_context.msg_channel, message_ts=action_context.msg_ts,
                thread_ts=(payload.get("message") or {}).get("thread_ts"),
                expected_generation=_content_factory_action_generation(action_context),
            ):
                return JSONResponse(status_code=200, content={})
            follow_up = _build_confirm_topic_follow_up(result)
            action_generation = _content_factory_action_generation(action_context)
            if not get_agent().remember_thread_context_if_generation(
                action_context.reply_channel,
                action_context.reply_thread_ts,
                expected_generation=action_generation,
                domain=follow_up.get("domain"),
                workflow="awaiting_delivery_mode" if follow_up.get("requires_delivery_mode") else "write",
                active_job_id=follow_up.get("active_job_id"),
            ):
                return _stale_content_factory_follow_up_response(follow_up)

            try:
                from .slack_client import get_slack_client

                slack_client = get_slack_client()
                if follow_up.get("requires_delivery_mode"):
                    updated_blocks = _build_article_delivery_mode_blocks(
                        domain=follow_up["domain"],
                        job_id=follow_up["active_job_id"],
                        recommended_delivery_mode=follow_up.get("recommended_delivery_mode"),
                        requested_by_slack_user_id=requested_by_slack_user_id,
                        effective_slack_user_id=effective_slack_user_id,
                        identity_revision=action_generation["identity_revision"],
                    )
                    updated_text = f"Choose delivery mode for {follow_up['domain']}"
                else:
                    original_blocks = payload.get("message", {}).get("blocks", [])
                    updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
                    updated_blocks.append({
                        "type": "context",
                        "elements": [{"type": "mrkdwn", "text": _build_confirm_follow_up_message(follow_up)}]
                    })
                    updated_text = payload.get("message", {}).get("text", "")
                    _maybe_schedule_content_factory_watchdog(
                        follow_up.get("active_job_id"),
                        str(follow_up.get("status") or ""),
                    )

                slack_client.chat_update(
                    channel=msg_channel,
                    ts=msg_ts,
                    text=updated_text,
                    blocks=updated_blocks
                )
            except Exception as e:
                print(f"⚠️ Failed to update message: {e}")
        except Exception as e:
            if isinstance(e, ArticleQuoteUnavailableError):
                return _content_factory_action_denied_response(str(e))
            print(f"❌ Failed to confirm topic: {e}")
            import traceback
            traceback.print_exc()
            reply_channel = action_context.reply_channel
            reply_thread_ts = action_context.reply_thread_ts
            recovered_follow_up = await _resolve_confirm_follow_up_after_failure(
                client,
                slack_user_id=effective_slack_user_id or user_id,
                slack_channel_id=reply_channel,
                slack_thread_ts=reply_thread_ts,
                domain=None,
                job_id=job_id,
                requested_by_slack_user_id=requested_by_slack_user_id,
            )
            if recovered_follow_up:
                action_generation = _content_factory_action_generation(action_context)
                if not get_agent().remember_thread_context_if_generation(
                    action_context.reply_channel,
                    action_context.reply_thread_ts,
                    expected_generation=action_generation,
                    domain=recovered_follow_up.get("domain"),
                    workflow=(
                        "awaiting_delivery_mode"
                        if recovered_follow_up.get("requires_delivery_mode") else "write"
                    ),
                    active_job_id=recovered_follow_up.get("active_job_id"),
                ):
                    return _stale_content_factory_follow_up_response(recovered_follow_up)
                try:
                    from .slack_client import get_slack_client

                    slack_client = get_slack_client()
                    if recovered_follow_up.get("requires_delivery_mode"):
                        updated_blocks = _build_article_delivery_mode_blocks(
                            domain=recovered_follow_up["domain"],
                            job_id=recovered_follow_up["active_job_id"],
                            recommended_delivery_mode=recovered_follow_up.get("recommended_delivery_mode"),
                            requested_by_slack_user_id=requested_by_slack_user_id,
                            effective_slack_user_id=effective_slack_user_id,
                            identity_revision=action_generation["identity_revision"],
                        )
                        updated_text = f"Choose delivery mode for {recovered_follow_up['domain']}"
                    else:
                        original_blocks = payload.get("message", {}).get("blocks", [])
                        updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
                        updated_blocks.append({
                            "type": "context",
                            "elements": [{"type": "mrkdwn", "text": _build_confirm_follow_up_message(recovered_follow_up)}],
                        })
                        updated_text = payload.get("message", {}).get("text", "")
                        _maybe_schedule_content_factory_watchdog(
                            recovered_follow_up.get("active_job_id"),
                            str(recovered_follow_up.get("status") or ""),
                        )

                    slack_client.chat_update(
                        channel=msg_channel,
                        ts=msg_ts,
                        text=updated_text,
                        blocks=updated_blocks,
                    )
                except Exception as recovery_exc:
                    print(f"⚠️ Failed to update recovered confirm message: {recovery_exc}")
                return JSONResponse(status_code=200, content={})
            if reply_channel:
                post_message(
                    channel=reply_channel,
                    thread_ts=reply_thread_ts,
                    text=f"❌ Error confirming topic: {e}"
                )

        return JSONResponse(status_code=200, content={})

    # Handler for cancel_topic_btn
    if action_id == "cancel_topic_btn":
        action_context, action_error = _resolve_content_factory_action_context(
            payload=payload,
            value_data=None,
            acting_slack_user_id=user_id,
            denial_text="⚠️ Only the user who requested this article can cancel topic selection.",
        )
        if action_error is not None:
            return action_error

        requested_by_slack_user_id = action_context.requested_by_slack_user_id
        msg_channel = action_context.msg_channel
        msg_ts = action_context.msg_ts

        print(f"❌ User {user_id} cancelled topic selection")

        # Remove buttons and show cancelled status
        try:
            from .slack_client import get_slack_client
            slack_client = get_slack_client()
            original_blocks = payload.get("message", {}).get("blocks", [])
            updated_blocks = [b for b in original_blocks if b.get("type") != "actions"]
            updated_blocks.append({
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": "❌ Cancelled."}]
            })
            slack_client.chat_update(
                channel=msg_channel,
                ts=msg_ts,
                text=payload.get("message", {}).get("text", ""),
                blocks=updated_blocks
            )
        except Exception as e:
            print(f"⚠️ Failed to update message: {e}")

        return JSONResponse(status_code=200, content={})


    return JSONResponse(status_code=200, content={})
