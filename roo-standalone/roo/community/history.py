"""Short-lived context assembled from authorised original messages, never a grant."""

import asyncio
from dataclasses import replace
import re
from urllib.parse import urlsplit

from . import intake
from .snapshot import asks_about_self
from ..request_context import parse_slack_timestamp


def _retrieve(store, key, question, root, anchor, *, requester=None):
    question = re.sub(r"^\s*<@[A-Z0-9]+(?:\|[^>]+)?>[ ,:]*", "", question)
    hits = store.search(key, query=question, before_ts=anchor, thread_ts=root, limit=8, ranked=True)
    if requester and asks_about_self(question):
        hits = (
            store.recent(
                key,
                before_ts=anchor,
                thread_ts=root if root != anchor else None,
                author=requester,
                limit=2,
            )
            + hits
        )
    if root != anchor:
        hits += store.search(key, query=question, before_ts=anchor, limit=4, ranked=True)
    # The summary is extractive. Send its original attributed rows, not a
    # paraphrase that could quietly promote a proposal to a decision.
    for topic in store.summaries(key, query=question, before_ts=anchor, thread_ts=root, limit=2):
        hits += topic["evidence"]
    hits += store.recent(key, before_ts=anchor, thread_ts=root if root != anchor else None, limit=6)
    unique = {row["canonical_id"]: row for row in hits}
    return list(unique.values())


def _same(room, row, message):
    stamp = row["ts"]
    if not message or message.get("subtype") in ("message_deleted", "tombstone"):
        return False
    if message.get("channel", room.channel) != room.channel:
        return False
    if row.get("canonical_id", room.original(stamp)) != room.original(stamp):
        return False
    role = (
        "roo"
        if message.get("user") == room.bot
        else "other_bot"
        if message.get("bot_id")
        or message.get("app_id")
        or message.get("bot_profile")
        or message.get("subtype") == "bot_message"
        else "member"
    )
    text = message.get("text", "")
    if row.get("provenance") == "room_recall":
        text = text.encode()[:4096].decode(errors="ignore")
    return bool(
        message.get("ts") == stamp
        and role == row["role"]
        and (message.get("thread_ts") or stamp) == (row.get("thread_ts") or stamp)
        and message.get("user") == row["user"]
        and (message.get("edited") or {}).get("ts", stamp)
        == (row.get("revision") or (row.get("edited") or {}).get("ts", stamp))
        and text == row["text"]
    )


def original(room, row):
    """Refetch a recalled source by its verified channel, root and timestamp."""
    from ..slack_client import get_slack_client, get_message

    stamp, root = row["ts"], row.get("thread_ts") or row["ts"]
    if root == stamp:
        message = get_message(room.channel, stamp, raise_on_error=True)
    else:
        response = get_slack_client().conversations_replies(
            channel=room.channel, ts=root, oldest=stamp, latest=stamp, inclusive=True, limit=2
        )
        if not response.get("ok"):
            return False
        message = next((r for r in response.get("messages", ()) if r.get("ts") == stamp), None)
    return _same(room, row, message)


def confirm_rows(settings, room, rows):
    """Check exact evidence against the platform, batching adjacent messages."""
    from ..slack_client import get_slack_client

    if intake.verify(settings, room.workspace, room.channel) != room:
        return False
    store = intake.archive(settings)
    groups = {}
    for row in rows:
        root = row.get("thread_ts")
        # A month-old recalled root and today's channel tail should not
        # force a single first page to span thousands of other messages.
        groups.setdefault((root if root != row["ts"] else None, row.get("provenance")), []).append(row)
    for (root, _), group in groups.items():
        stamps = sorted((r["ts"] for r in group), key=parse_slack_timestamp)
        params = dict(channel=room.channel, oldest=stamps[0], latest=stamps[-1], inclusive=True, limit=50)
        client = get_slack_client()
        page = (
            client.conversations_replies(ts=root, **params)
            if root
            else client.conversations_history(**params)
        )
        if not page.get("ok"):
            return False
        found = {m["ts"]: m for m in page["messages"]}
        for row in group:
            if row["ts"] in found:
                if not _same(room, row, found[row["ts"]]):
                    return False
            elif not (
                (page.get("has_more") or (page.get("response_metadata") or {}).get("next_cursor"))
                and original(room, row)
            ):
                return False
    return all(
        store and store.contains(room.key, ts=r["ts"], revision=r["revision"])
        for r in rows
        if r.get("provenance") == "room_recall"
    )


def permalink(room, stamp):
    from ..slack_client import get_message_permalink

    try:
        url = get_message_permalink(room.channel, stamp)
        if not url:
            return None
        target = urlsplit(url)
        if (
            target.scheme == "https"
            and (target.hostname or "").endswith(".slack.com")
            and not target.username
            and not target.password
            and target.port in (443, None)
            and target.path == f"/archives/{room.channel}/p{stamp.replace('.', '')}"
        ):
            return f"https://{target.hostname}{target.path}"
    except Exception:
        pass
    return None


def _slack(settings, room, snapshot, question, requester=None):
    store = intake.archive(settings)
    if not store:
        return snapshot
    key = room.key
    intake.remember(
        store,
        key,
        [
            {**r, "canonical_id": room.original(r["ts"])}
            for r in snapshot.prior
            if r["role"] in ("member", "roo") and not (r.get("app_id") and r["role"] == "member")
        ],
    )
    hits = _retrieve(store, key, question, snapshot.root, snapshot.anchor, requester=requester)
    prior = {r["ts"]: r for r in snapshot.prior}
    candidates = [r for r in hits if r["ts"] not in prior and r["canonical_id"] == room.original(r["ts"])]
    extras = {}
    for r in candidates[:6]:
        if original(room, r) and store.contains(key, ts=r["ts"], revision=r["revision"]):
            extras[r["ts"]] = r
        else:
            # A withdrawn amendment cannot silently turn an earlier draft into a decision.
            return snapshot
    return replace(snapshot, recalled=tuple(extras.values()))


def _links(room, snapshot):
    extras = {r["ts"]: r for r in snapshot.recalled}
    # Link lookup has a separate budget. Slow permalinks cannot erase evidence.
    for hit in snapshot.recalled[:2]:
        stamp = hit["ts"]
        url = permalink(room, stamp)
        if not url:
            continue
        extras[stamp] = dict(hit, source_url=url)
    return replace(snapshot, recalled=tuple(extras.values()))


async def admitted(settings, room):
    """An observation cache hit cannot authorise history or a model call."""
    try:
        async with asyncio.timeout(2):
            current = await asyncio.to_thread(
                intake.verify, settings, room.workspace, room.channel, fresh=True
            )
        if current == room:
            return True
        print("ROOM_ADMISSION_DENIED")
    except Exception as exc:
        print(f"ROOM_ADMISSION_UNAVAILABLE error_type={type(exc).__name__}")
    return False


async def extend(settings, room, snapshot, question, *, requester=None):
    if (
        not isinstance(room, intake.Room)
        or (room.workspace, room.channel) != (snapshot.workspace, snapshot.channel)
        or not parse_slack_timestamp(snapshot.anchor)
    ):
        return None
    if not getattr(settings, "ROO_ROOM_HISTORY_ENABLED", False):
        return snapshot
    # Membership may have changed during a paginated read. Keep admission
    # separate from optional search so a failed check never returns prior rows.
    if not await admitted(settings, room):
        return None
    try:
        async with asyncio.timeout(2):
            snapshot = await asyncio.to_thread(_slack, settings, room, snapshot, question, requester)
        if snapshot.recalled:
            async with asyncio.timeout(0.6):
                return await asyncio.to_thread(_links, room, snapshot)
        return snapshot
    except Exception as exc:
        print(f"ROOM_RECALL_UNAVAILABLE error_type={type(exc).__name__}")
        return snapshot


async def native_context(settings, adapter, source):
    """Only a second provider read, with current consent, can admit a saved hit."""
    ctx = await adapter.read(source)
    store = intake.archive(settings)
    if not store:
        return ctx
    rows = ctx.as_messages(include_deleted=True)
    await asyncio.to_thread(intake.remember, store, ctx.room, rows)
    thread_ts = next(row["ts"] for row in rows if row["source_id"] == ctx.thread)
    hits = await asyncio.to_thread(
        _retrieve,
        store,
        ctx.room,
        ctx.trigger.text,
        thread_ts,
        ctx.trigger.ts,
        requester=ctx.trigger.user,
    )
    present = {row["canonical_id"] for row in rows}
    missing = tuple(hit["canonical_id"] for hit in hits if hit["canonical_id"] not in present)
    if not missing:
        return ctx
    from .native import NativeUnavailable

    try:
        return await adapter.read(source, source_ids=missing[:12])
    except NativeUnavailable:
        # Never put a stale hit in the prompt. A fresh baseline must still pass.
        return await adapter.read(source)
