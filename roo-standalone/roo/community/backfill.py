"""Manual, read-only Slack import. No scheduler, inference, delivery or self-enrolment."""

from hashlib import sha256
import json
import re

from . import intake
from .recall_index import stamp
from .storage import locked, save


def _scope(settings, key):
    if not isinstance(key, str) or not re.fullmatch(r"T[A-Z0-9]+:C[A-Z0-9]+", key):
        raise ValueError("one explicit workspace and public channel required")
    team, channel = key.split(":")
    if not intake.permitted(settings, team, channel) or not (store := intake.archive(settings)):
        raise PermissionError("room history disabled or outside approved scope")
    return store, store.directory / ("import-" + sha256(key.encode()).hexdigest() + ".json")


def _verify(settings, key):
    from ..slack_client import get_slack_client

    team, channel = key.split(":")
    room = intake.verify(settings, team, channel, fresh=True)
    if not room or room.key != key:
        raise PermissionError("current room membership required")
    client = get_slack_client()
    identity = client.auth_test()
    if (
        identity.get("ok") is not True
        or identity.get("team_id") != team
        or identity.get("user_id") != room.bot
        or not identity.get("bot_id")
    ):
        raise PermissionError("workspace or bot mismatch")
    return room, client


def _now(store):
    seconds, micros = divmod(int(store.clock() * 1_000_000), 1_000_000)
    return f"{seconds}.{micros:06d}"


def _window(store, key, since):
    # Check the archive's retained and post-rejoin floor under its own lock.
    # No archive lock spans a Slack read. Live changes must always take priority.
    with store._room(key) as state:
        if state.blocked or stamp(since) < state.floor or stamp(since) >= stamp(_now(store)):
            raise PermissionError("revoked room or window outside the current retention grant")


def _page(result, field, limit, previous):
    items = result.get(field)
    meta = result.get("response_metadata", {})
    more = result.get("has_more")
    if (
        result.get("ok") is not True
        or not isinstance(items, list)
        or len(items) > limit
        or not isinstance(meta, dict)
        or (more is not None and type(more) is not bool)
    ):
        raise ValueError("invalid Slack page")
    cursor = meta.get("next_cursor", "" if more is False else None)
    if (
        not isinstance(cursor, str)
        or len(cursor) > 2048
        or cursor.strip() != cursor
        or (cursor and cursor == previous)
        or (more is True and not cursor)
    ):
        raise ValueError("missing or invalid pagination cursor")
    return items, cursor


def _members(client, room):
    members, seen, cursor = set(), set(), ""
    for _ in range(32):
        page, cursor = _page(
            client.conversations_members(channel=room.channel, limit=200, cursor=cursor),
            "members",
            200,
            cursor,
        )
        members.update(page)
        if not cursor:
            if room.bot not in members:
                raise PermissionError("Roo absent from member list")
            return members
        if cursor in seen:
            break
        seen.add(cursor)
    raise ValueError("incomplete member list")


def _records(rows, room, members, root, since, latest):
    records, threads, deleted = [], [], []
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.get("channel", room.channel) != room.channel
            or row.get("team", room.workspace) != room.workspace
            or row.get("is_ext_shared_channel")
            or row.get("channel_type", "channel") != "channel"
        ):
            raise ValueError("unexpected source room")
        subtype = row.get("subtype")
        ts = row.get("deleted_ts") if subtype == "message_deleted" else row.get("ts")
        if not stamp(since) <= stamp(ts) <= stamp(latest):
            continue
        thread = row.get("thread_ts") or ts
        if root and thread != root:
            raise ValueError("unexpected thread")
        if subtype in ("tombstone", "message_deleted"):
            deleted.append(ts)
            continue
        user = row.get("user")
        if (
            thread != (root or ts)
            or row.get("type", "message") != "message"
            or subtype not in (None, "", "file_share", "bot_message", "thread_broadcast")
            or not isinstance(user, str)
            or user not in members
            or user == "USLACKBOT"
            or not re.fullmatch(r"[UW][A-Z0-9]+", user)
            or row.get("hidden")
            or (
                user != room.bot
                and (
                    row.get("bot_id")
                    or row.get("app_id")
                    or row.get("is_bot")
                    or row.get("bot_profile")
                    or subtype == "bot_message"
                )
            )
        ):
            continue
        revision = row["edited"]["ts"] if "edited" in row else ts
        if not stamp(ts) <= stamp(revision) <= stamp(latest):
            raise ValueError("message changed outside the frozen window, restart the import")
        records.append(
            dict(
                ts=ts,
                thread_ts=thread,
                canonical_id=room.original(ts),
                author=user,
                role="roo" if user == room.bot else "member",
                revision=revision,
                text=row["text"],
            )
        )
        if not root and row.get("reply_count", 0) > 0:
            threads.append(ts)
    return records, threads, deleted


def backfill_page(settings, *, approved_room, since_ts, restart=False):
    """Run one channel or thread page. Repeat with identical scope until done."""
    key = approved_room
    store, path = _scope(settings, key)
    if type(restart) is not bool:
        raise ValueError("restart requires an explicit boolean")
    with locked(path):
        _window(store, key, since_ts)
        room, client = _verify(settings, key)
        scope = [key, room.bot, since_ts]
        if restart or not path.exists():
            state = dict(scope=scope, latest=_now(store), history="", replies="", roots=[], seen=[])
            save(path, state)
        else:
            state = json.loads(path.read_text())
        if (
            state["scope"] != scope
            or not stamp(since_ts) <= stamp(state["latest"]) <= stamp(_now(store))
            or len(state["roots"]) > 100
            or len(state["seen"]) >= 4096
        ):
            raise ValueError("checkpoint does not match grant or exhausted its page budget")
        roots = state["roots"]
        root = roots[0] if roots else None
        cursor = state["replies"] if root else state["history"]
        if cursor is None:
            return {"done": True, "written": 0}
        mark = sha256(((root or "") + "\0" + cursor).encode()).hexdigest()
        if mark in state["seen"]:
            raise ValueError("repeated pagination cursor")
        kwargs = dict(
            channel=room.channel,
            limit=100,
            inclusive=True,
            oldest=since_ts,
            latest=state["latest"],
            cursor=cursor,
        )
        if root:
            if not stamp(since_ts) <= stamp(root) <= stamp(state["latest"]):
                raise ValueError("invalid checkpoint root")
            if not store.contains(key, ts=root):
                # A deleted, invalidated or forgotten root is no longer eligible.
                roots.pop(0)
                state["replies"] = ""
                save(path, state)
                return {"done": not roots and state["history"] is None, "written": 0}
            result = client.conversations_replies(ts=root, **kwargs)
        else:
            result = client.conversations_history(**kwargs)
        rows, following = _page(result, "messages", 100, cursor)
        members = _members(client, room)
        records, threads, deleted = _records(rows, room, members, root, since_ts, state["latest"])
        if (
            intake.verify(settings, room.workspace, room.channel, fresh=True) != room
            or intake.archive(settings) is not store
        ):
            raise PermissionError("grant changed while reading")
        _window(store, key, since_ts)
        for ts in deleted:
            store.delete(key, ts=ts, canonical_id=room.original(ts))
        written = store.upsert_many(key, records)
        _window(store, key, since_ts)
        if root:
            state["replies"] = following
            if not following:
                roots.pop(0)
        else:
            state["history"] = following or None
            roots.extend(dict.fromkeys(ts for ts in threads if store.contains(key, ts=ts)))
        state["seen"].append(mark)
        save(path, state)
        return {"done": not roots and state["history"] is None, "written": written}


def restore_after_rejoin(settings, *, approved_room):
    """Explicit operator action after a new grant. Cannot restore historical access."""
    store, path = _scope(settings, approved_room)
    with locked(path):
        # A concurrent revocation during verification advances the archive
        # floor beyond this timestamp and wins over this restoration.
        since = _now(store)
        _verify(settings, approved_room)
        if not store.restore(approved_room, since_ts=since):
            raise PermissionError("no revoked archive eligible for restoration")
        path.unlink(missing_ok=True)
        return since
