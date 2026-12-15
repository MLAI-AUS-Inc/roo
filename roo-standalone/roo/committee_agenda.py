"""Signed Slack ingress for committee agenda additions, independent of model routing."""

from __future__ import annotations

import asyncio
import re
from uuid import NAMESPACE_URL, uuid5

from . import agenda_format, agenda_notion, slack_client
from .agenda_request import AgendaRequest, addressed_bot, parse_request
from .community import diagnostics
from .community.citations import valid_permalink
from .config import Settings
from .request_context import parse_slack_timestamp


def _files(event: dict) -> list[dict]:
    return [file for file in event.get("files") or [] if isinstance(file, dict)
            and re.fullmatch(r"F[A-Z0-9]+", str(file.get("id") or ""))]


def candidate(settings: Settings, payload: dict) -> bool:
    """Only original human app mentions in the configured workspace and channel."""
    event = payload.get("event") or {}
    team = payload.get("team_id")
    return bool(
        getattr(settings, "COMMITTEE_AGENDA_ENABLED", False)
        and settings.ROO_SURFACE == "public"
        and payload.get("type") == "event_callback" and payload.get("event_id")
        and team and team == settings.COMMITTEE_AGENDA_SLACK_TEAM_ID
        and event.get("team", team) == event.get("user_team", team) == team
        and event.get("type") == "app_mention"
        and event.get("channel") == settings.COMMITTEE_AGENDA_SLACK_CHANNEL_ID
        and event.get("channel_type") in (None, "channel", "group")
        and not payload.get("is_ext_shared_channel")
        and (not event.get("subtype") or (event["subtype"] == "file_share" and _files(event)))
        and not any(event.get(key) for key in (
            "bot_id", "app_id", "edited", "is_ext_shared_channel",
            "implicit_addressing", "_verified_bridge_context",
        ))
        and event.get("user") and parse_slack_timestamp(event.get("ts")) is not None
        and parse_slack_timestamp(event.get("thread_ts") or event["ts"]) is not None
        and addressed_bot(event.get("text") or "")
    )


def _channel_ok(team: str, channel: str, bot: str) -> bool:
    client = slack_client.get_slack_client()
    result = client.conversations_info(channel=channel)
    info = result.get("channel") or {}
    if not (result.get("ok") and info.get("id") == channel
            and info.get("context_team_id", team) == team
            and info.get("is_private") is True and info.get("is_archived") is False
            and info.get("is_shared") is False and not info.get("is_ext_shared")
            and not info.get("is_mpim") and not info.get("is_im")):
        return False
    if "is_member" in info:
        return info["is_member"] is True
    # Some private conversation objects omit is_member. Require positive proof.
    roster = client.conversations_members(channel=channel, limit=200)
    return bool(roster.get("ok") and bot in (roster.get("members") or []))


def _file_links(files: list[dict], source: str) -> tuple[tuple[str, str], ...]:
    """Use only workspace permalinks for these uploads. The request also links to all files."""
    workspace = source.split("/archives/")[0]
    links = []
    for file in files:
        file_id = file["id"]
        if not file.get("permalink"):
            try:
                resolved = slack_client.get_file_info(file_id)
            except Exception:
                continue
            if not isinstance(resolved, dict) or resolved.get("id") != file_id:
                continue
            file = resolved
        url = re.split(r"[?#]", file.get("permalink") or "", 1)[0]
        if not re.fullmatch(re.escape(workspace) + r"/files/(?:[UW][A-Z0-9]+/)?"
                            + re.escape(file_id) + r"(?:/[^/\\\s<>]+)?", url):
            continue
        fallback = "Image" if (file.get("mimetype") or "").startswith("image/") else "File"
        links.append((file.get("title") or file.get("name") or fallback, url))
    return tuple(links)


def _prepare(settings: Settings, event: dict) -> tuple[AgendaRequest, str, agenda_format.Entry] | str | None:
    diagnostics.record("agenda_command")
    identity = slack_client.get_slack_app_identity()
    team, channel, stamp = settings.COMMITTEE_AGENDA_SLACK_TEAM_ID, event["channel"], event["ts"]
    if (identity["team_id"] != team or identity["user_id"] != addressed_bot(event["text"])
            or identity["user_id"] == event["user"] or not _channel_ok(team, channel, identity["user_id"])):
        diagnostics.record("agenda_denied")
        return None
    if event["user"] not in settings.committee_agenda_users:
        diagnostics.record("agenda_denied")
        return "I can only add agenda items for approved committee members. I haven't saved anything."
    files = _files(event)
    request = parse_request(event["text"], stamp, settings.TIMEZONE, has_files=bool(files))
    if isinstance(request, str):
        diagnostics.record("agenda_clarify")
        return request
    source = (slack_client.get_message_permalink(channel, stamp) or "").split("?", 1)[0]
    if not valid_permalink(source, channel, stamp):
        diagnostics.record("agenda_denied")
        return "I couldn't verify the Slack request link. I haven't saved an agenda item."
    # Recover the thread from the signed event. Discard other URL parameters.
    if event.get("thread_ts") and event["thread_ts"] != stamp:
        source += f"?thread_ts={event['thread_ts']}&cid={channel}"
    try:
        entry = agenda_format.prepare(
            request.item, slack_client.get_display_name(event["user"]),
            files=_file_links(files, source),
            file_ids=tuple(file["id"] for file in files),
            previews=[p for p in event.get("attachments") or [] if isinstance(p, dict)],
        )
    except ValueError:
        return "Please send the topic with valid web links. I haven't saved anything."
    return request, source, entry


async def handle(settings: Settings, payload: dict) -> None:
    """Called only from the signature-checked, replay-protected Events API."""
    if not candidate(settings, payload):
        return
    event = payload["event"]
    prepared = await asyncio.to_thread(_prepare, settings, event)
    if isinstance(prepared, tuple):
        request, source, entry = prepared
        entry = await agenda_format.summarise(entry)
        diagnostics.record("agenda_notion")
        reply = await asyncio.to_thread(agenda_notion.add_item, settings, request, source, entry)
    else:
        reply = prepared
    if not reply:
        return
    key = f"committee-agenda:{payload['team_id']}:{event['channel']}:{event['ts']}"
    try:
        result = await asyncio.to_thread(
            slack_client.post_message, channel=event["channel"], text=reply,
            thread_ts=event.get("thread_ts") or event["ts"], redact_logs=True,
            client_msg_id=str(uuid5(NAMESPACE_URL, key)),
        )
    except Exception as exc:
        if (getattr(exc, "response", None) or {}).get("error") == "duplicate_message":
            return
        raise
    if not result or not (result.get("ok") or result.get("error") == "duplicate_message"):
        raise RuntimeError("Committee agenda notification was not confirmed")
