"""Verified room intake. Call only after envelope validation and deployment routing."""

import asyncio
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
from time import monotonic

from ..request_context import parse_slack_timestamp
from . import diagnostics
from .recall import RoomRecall


@dataclass(frozen=True)
class Room:
    workspace: str
    channel: str
    name: str
    bot: str

    @property
    def key(self):
        return f"{self.workspace}:{self.channel}"

    def original(self, ts):
        return f"slack:{self.key}:{ts}"


@lru_cache(maxsize=8)
def _index(path, days):
    return RoomRecall(Path(path) / "history", retention_seconds=days * 86400)


def archive(settings):
    if getattr(settings, "ROO_ROOM_HISTORY_ENABLED", False) and settings.ROO_SURFACE == "public":
        return _index(settings.ROO_ROOM_STATE_DIR, settings.ROO_ROOM_RETENTION_DAYS)
    return None


def permitted(settings, team, channel):
    return bool(
        getattr(settings, "ROO_SURFACE", "") == "public"
        and team
        and team == getattr(settings, "ROO_ROOM_TEAM_ID", None)
        and isinstance(channel, str)
        and re.fullmatch(r"C[A-Z0-9]+", channel)
        and (
            settings.ROO_ROOM_ALL_PUBLIC or channel in re.split(r"[,\s]+", settings.ROO_ROOM_CHANNEL_IDS)
        )
    )


# Cache only membership for burst ingestion. Never use this to authorise a reply.
_seen = {}


def verify(settings, team, channel, *, fresh=True):
    from ..slack_client import get_bot_user_id, get_slack_client

    if not permitted(settings, team, channel):
        return None
    bot = get_bot_user_id()
    if not bot:
        return None
    key = (team, channel, bot)
    until, prior = _seen.get(key, (0, None))
    if not fresh and until > monotonic():
        return prior
    response = get_slack_client().conversations_info(channel=channel)
    data = response.get("channel", {})
    if not response.get("ok") or data.get("id") != channel:
        return None
    if (
        data.get("is_member") is not True
        or data.get("is_private") is not False
        or data.get("is_channel") is not True
        or data.get("is_archived") is not False
        or data.get("is_shared") is not False
        or data.get("is_ext_shared")
        or data.get("context_team_id", team) != team
    ):
        _seen.pop(key, None)
        if store := archive(settings):
            store.revoke(f"{team}:{channel}")
        return None
    room = Room(team, channel, data.get("name") or "", bot)
    if len(_seen) >= 2048:
        _seen.clear()
    _seen[key] = (monotonic() + 15, room)
    return room


def remember(store, room, rows):
    """Share the same edit/delete-aware index across authenticated source adapters."""
    if store is None:
        return
    records = []
    for row in rows:
        if row.get("deleted"):
            store.delete(
                room, ts=row["ts"], canonical_id=row.get("canonical_id"), revision=row.get("revision")
            )
        elif row.get("user") and isinstance(row.get("text"), str):
            records.append(
                dict(
                    ts=row["ts"],
                    author=row["user"],
                    thread_ts=row.get("thread_ts"),
                    text=row["text"],
                    role=row["role"],
                    canonical_id=row.get("canonical_id"),
                    revision=row.get("revision") or (row.get("edited") or {}).get("ts"),
                    source_url=row.get("source_url"),
                )
            )
    if records:
        store.upsert_many(room, records)


def _observe(settings, team, event):
    from ..slack_client import get_bot_user_id

    channel, kind = event["channel"], event["type"]
    store = archive(settings)
    if kind in ("member_left_channel", "channel_archive"):
        if kind == "channel_archive" or event.get("user") == get_bot_user_id():
            _seen.clear()
            if store:
                store.revoke(f"{team}:{channel}")
        return None
    subtype = event.get("subtype")
    if subtype == "message_deleted":
        if store and parse_slack_timestamp(event.get("deleted_ts")):
            store.delete(f"{team}:{channel}", ts=event["deleted_ts"])
        return None
    if subtype not in (None, "", "message_changed", "file_share", "bot_message"):
        return None
    room = verify(settings, team, channel, fresh=False)
    if room is None:
        diagnostics.record("scope_denied")
        return None
    msg = event.get("message") if subtype == "message_changed" else event
    if not isinstance(msg, dict) or not parse_slack_timestamp(msg.get("ts")):
        return None
    stamp = msg["ts"]
    author = msg.get("user")
    if not author or (
        author != room.bot
        and (msg.get("bot_id") or msg.get("app_id") or msg.get("subtype") == "bot_message")
    ):
        return None
    revision = (msg.get("edited") or {}).get("ts")
    if subtype == "message_changed" and not parse_slack_timestamp(revision):
        # Slack can update a root's reply counters without editing the text.
        previous = event.get("previous_message") or {}
        if (
            previous.get("ts") == stamp
            and previous.get("user") == author
            and previous.get("text") == msg.get("text")
            and msg.get("text")
        ):
            return None
        # An edit without a reliable version must not leave stale text accessible.
        if store:
            store.delete(room.key, ts=stamp)
        return None
    remember(
        store,
        room.key,
        [
            {
                "ts": stamp,
                "user": author,
                "thread_ts": msg.get("thread_ts"),
                "role": "roo" if author == room.bot else "member",
                "canonical_id": room.original(stamp),
                "text": msg.get("text", ""),
                "revision": revision,
            }
        ],
    )
    if author == room.bot or msg.get("edited"):
        return None
    if subtype:
        # Slack can omit the subtype on the same upload in conversations.history.
        # Only the dedicated image handler receives live file_share events.
        if subtype == "file_share" and kind == "message":
            from .memes import candidate

            if candidate(settings, room, event):
                return room
        return None
    diagnostics.record("mention" if kind == "app_mention" else "observed")
    return room


async def observe(settings, payload):
    """Return trusted scope for a new human turn. Invalidation never triggers inference."""
    event = payload.get("event") or {}
    team = payload.get("team_id")
    if (
        not permitted(settings, team, event.get("channel"))
        or event.get("team", team) != team
        or not payload.get("event_id")
        or event.get("type") not in ("app_mention", "message", "channel_archive", "member_left_channel")
        or event.get("channel_type") not in (None, "channel")
        or payload.get("is_ext_shared_channel")
        or event.get("is_ext_shared_channel")
    ):
        return None
    try:
        async with asyncio.timeout(0.8):
            return await asyncio.to_thread(_observe, settings, team, event)
    except Exception as exc:
        diagnostics.failure(exc)
        print(f"ROOM_INTAKE_UNAVAILABLE error_type={type(exc).__name__}")
        return None
