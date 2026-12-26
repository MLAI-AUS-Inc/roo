"""Text-only orchestration, separate from the existing skill and action handler."""

import asyncio
import json
import re
import time
from uuid import NAMESPACE_URL, uuid5

from . import diagnostics, history, intake, snapshot
from .controls import Controls, command, managers
from .native import NativeAdapter, NativeGrant, NativeService, NativeUnavailable
from .participation import Conversation, Reply, propose
from .tone import permits_banter
from ..request_context import parse_slack_timestamp


async def _control(settings, controls, action, scene, now):
    if action == "forget":
        store = intake.archive(settings)
        if not store:
            return "Long-term room history is off here."
        await asyncio.to_thread(store.forget, scene.room, author=scene.author)
        return (
            "I’ve cleared your messages from my saved history for this room and stopped saving "
            "new ones. The conversation itself is unchanged."
        )
    return await asyncio.to_thread(
        controls.apply,
        action,
        scene.root,
        scene.ts != scene.root,
        scene.author in managers(settings),
        now,
    )


async def participate(
    settings, scene, *, bot, tools, refresh, deliver, clock=time.time, sleep=asyncio.sleep, prepare=None
):
    """Recheck eligibility after the model and grace period, and reserve before I/O."""
    if settings.ROO_SURFACE != "public" or not scene.author or scene.author == bot:
        return "skipped"
    now = clock()
    action = command(scene.text, bot)
    if not scene.tagged and not action:
        if not (
            settings.ROO_ROOM_REFERENCES_ENABLED
            if scene.invited
            else settings.ROO_ROOM_CONTRIBUTIONS_ENABLED
        ):
            return "quiet"
    age = now - float(scene.ts)
    if age < -5 or age > (900 if scene.tagged else 180):
        diagnostics.record("stale")
        return "skipped"
    controls = Controls(settings, scene.room)
    if not await asyncio.to_thread(controls.claim, scene, now, control=bool(action)):
        return "quiet"
    if action == "source":
        source = await asyncio.to_thread(controls.last_source, scene.root, now)
        row = next((r for r in scene.rows if r["ts"] == source), None)
        # Do not quote a changed, truncated or sensitive message as a receipt.
        from .participation import can_quote

        if (
            row
            and can_quote(row["text"])
            and not (row.get("edited") or row.get("revision", source) != source)
        ):
            reply = Reply("control", f"I used this earlier message — “{row['text']}”", source)
        else:
            reply = Reply("control", "I can’t verify a source for that reply now.")
    elif action == "dispute":
        disputed = await asyncio.to_thread(controls.dispute, scene.root, now)
        reply = Reply(
            "control",
            "Thanks for flagging it. I’ll wait for tags here for four hours."
            if disputed
            else "Which reply is out of date? Please flag it in that thread.",
        )
    elif action:
        reply = Reply("control", await _control(settings, controls, action, scene, now))
    else:
        if prepare and not await prepare():
            return "quiet"
        reply = await propose(scene, settings, tools, managers=managers(settings))
    if not reply.text:
        return "quiet"
    diagnostics.record("proposed_" + reply.kind)
    if reply.volunteered:
        wait = (5 if reply.kind == "joke" else 45) - (clock() - float(scene.ts))
        if wait > 0:
            await sleep(wait)
    if not await refresh(reply):
        return "quiet"
    if not await asyncio.to_thread(controls.reserve, scene, reply, clock()):
        diagnostics.record("reservation_denied")
        return "quiet"
    try:
        status, post_id = await deliver(reply)
    except Exception:
        return "unknown"
    if status == "sent" and post_id:
        diagnostics.record("sent_" + reply.kind)
        if reply.kind == "answer" and not scene.tagged and scene.invited:
            diagnostics.record("sent_followup" if scene.reply_to_roo else "sent_reference")
        await asyncio.to_thread(controls.remember_post, post_id, scene.root, clock(), reply.source)
    return status


def native_grant(settings, payload):
    if (
        not isinstance(payload, dict)
        or not settings.ROO_NATIVE_GRANTS
        or settings.ROO_SURFACE != "public"
    ):
        raise NativeUnavailable()
    try:
        grants = json.loads(settings.ROO_NATIVE_GRANTS)
        (selected,) = [
            NativeGrant(**row)
            for row in grants
            if (row["installation_id"], row["channel_id"])
            == (payload["installation_id"], payload["channel_id"])
        ]
        return selected
    except (TypeError, ValueError, KeyError, IndexError):
        raise NativeUnavailable() from None


async def native_event(
    settings, payload, *, transport=None, tools=None, clock=time.time, sleep=asyncio.sleep
):
    from ..llm import chat_tools

    grant = native_grant(settings, payload)
    op = payload.get("op")
    fields = {"installation_id", "channel_id", "source_event_id"}
    if op == "revoke" and set(payload) == {"installation_id", "channel_id", "op"}:
        if store := intake.archive(settings):
            await asyncio.to_thread(store.revoke, grant.room)
        return "skipped"
    source = payload.get("source_event_id")
    if not isinstance(source, str) or not re.fullmatch("[0-9a-f]{64}", source):
        raise NativeUnavailable()
    if op in ("edit", "delete") and set(payload) == fields | {"op", "received_us", "revision_us"}:
        stamp, revision = payload["received_us"], payload["revision_us"]
        if not (
            type(stamp) is int and type(revision) is int and 0 < stamp < revision <= (clock() + 5) * 1e6
        ):
            raise NativeUnavailable()
        if store := intake.archive(settings):
            remove = store.invalidate if op == "edit" else store.delete
            await asyncio.to_thread(
                remove,
                grant.room,
                ts=f"{stamp // 10**6}.{stamp % 10**6:06d}",
                revision=f"{revision // 10**6}.{revision % 10**6:06d}",
                canonical_id=f"chat:{grant.community_id}:{grant.channel_id}:{source}",
            )
        return "skipped"
    if set(payload) != fields:
        raise NativeUnavailable()
    if transport is None:
        transport = NativeService(base_url=settings.MLAI_BACKEND_URL, credential=settings.ROO_API_KEY)
    adapter = NativeAdapter(grant, transport, clock=clock)
    ctx = await history.native_context(settings, adapter, source)
    if not ctx.reply_permitted:
        return "skipped"
    rows = ctx.as_messages()
    trigger, prior = rows[-1], rows[:-1]
    scene = Conversation(
        ctx.room,
        "MLAI Chat",
        trigger["user"],
        ctx.id,
        trigger["ts"],
        trigger["thread_ts"],
        trigger["text"],
        tuple(prior),
        ctx.tagged,
        ctx.reply_to_roo,
        ctx.truncated,
    )
    source_ids = tuple(r["canonical_id"] for r in prior)

    async def refresh(reply):
        return await adapter.recheck(ctx, source_ids=source_ids)

    async def deliver(reply):
        receipt = await adapter.deliver(ctx, reply.text, source_ids=source_ids)
        return receipt.status, receipt.event_id

    return await participate(
        settings,
        scene,
        bot=grant.bot_pubkey,
        tools=tools or chat_tools,
        refresh=refresh,
        deliver=deliver,
        clock=clock,
        sleep=sleep,
    )


def _slack_rows(settings, room, event):
    from ..slack_client import get_recent_channel_messages, get_thread_messages

    stamp = event["ts"]
    thread = event.get("thread_ts")
    store = intake.archive(settings)
    if store:
        rows = store.recent(room.key, before_ts=stamp, thread_ts=thread, limit=10)
        if any(r["role"] == "roo" for r in rows[-2:]) or re.search(r"\broo\b|\?", event["text"], re.I):
            hits = history._retrieve(
                store, room.key, event["text"], thread or stamp, stamp, requester=event.get("user")
            )
            prior = {r["ts"]: r for r in rows}
            for hit in hits[:6]:
                prior.setdefault(hit["ts"], hit)
            rows = sorted(prior.values(), key=lambda r: parse_slack_timestamp(r["ts"]))
        if rows and (not thread or any(r["thread_ts"] == thread for r in rows)):
            return tuple(rows)
    raw = (
        get_thread_messages(room.channel, thread, max_pages=3, before_ts=stamp)
        if thread
        else get_recent_channel_messages(room.channel, before_ts=stamp, limit=12, lookback_hours=1)
    )
    return snapshot.prior_rows(
        raw,
        before=stamp,
        root=thread,
        bot=room.bot,
        provenance="slack_thread" if thread else "slack_channel",
    )


def _used_rows(scene):
    """Revalidate the inputs to pace, tone and the model's evidence selection."""
    stamps = {t.timestamp for t in scene.context()}
    stamps.update(r["ts"] for r in (*scene.rows[-6:], *scene.tone_rows()))
    return tuple(r for r in scene.rows if r["ts"] in stamps)


def _separate_post(row, scene):
    """Only tolerate clearly separate, ordinary top-level chatter."""
    if not isinstance(row, dict):
        return False
    text = row.get("text")
    stamp = parse_slack_timestamp(row.get("ts"))
    if (
        not stamp or stamp <= parse_slack_timestamp(scene.ts)
        or not row.get("user") or row["user"] == scene.author
        or any(row.get(k) for k in ("bot_id", "app_id", "bot_profile", "subtype", "edited"))
        or (row.get("thread_ts") or row["ts"]) != row["ts"]
        or not isinstance(text, str) or len(text) > 500
        or re.search(r"[?<>]|https?://|\broo\b", text, re.I)
        or not permits_banter(text, recent=(), room=scene.name)
    ):
        return False
    topics = set(re.findall(r"\w{5,}", scene.text.casefold()))
    return topics.isdisjoint(re.findall(r"\w{5,}", text.casefold()))


def _slack_recheck(settings, room, scene, reply, post=None):
    from ..slack_client import get_slack_client

    if not history.confirm_rows(settings, room, _used_rows(scene)):
        return False
    response = get_slack_client().conversations_replies(
        channel=room.channel, ts=scene.root, oldest=scene.ts, inclusive=True, limit=4
    )
    if (
        not response.get("ok")
        or response.get("has_more")
        or (response.get("response_metadata") or {}).get("next_cursor")
    ):
        return False
    rows = response.get("messages") or []
    current = next((m for m in rows if m.get("ts") == scene.ts), None)
    if post:
        if not current or not post.matches(current):
            return False
    elif (
        not current
        or current.get("edited")
        or current.get("text") != scene.text
        or current.get("user") != scene.author
        or current.get("subtype")
        or (current.get("thread_ts") or scene.ts) != scene.root
    ):
        return False
    if any(parse_slack_timestamp(m.get("ts")) > parse_slack_timestamp(scene.ts) for m in rows):
        diagnostics.record("newer_reply")
        return False
    if reply.volunteered and scene.root == scene.ts:
        channel = get_slack_client().conversations_history(
            channel=room.channel, oldest=scene.ts, inclusive=False, limit=3
        )
        newer = channel.get("messages")
        if (
            not channel.get("ok") or channel.get("has_more")
            or (channel.get("response_metadata") or {}).get("next_cursor")
            or not isinstance(newer, list) or len(newer) > 2
            or (newer and (reply.kind != "joke" or not all(_separate_post(m, scene) for m in newer)))
        ):
            diagnostics.record("channel_moved")
            return False
    return True


async def slack_event(settings, room, event, *, tools=None, clock=time.time, sleep=asyncio.sleep):
    from ..llm import chat_tools
    from ..slack_client import post_message

    if (
        not isinstance(room, intake.Room)
        or room.channel != event.get("channel")
        or room.workspace != event.get("_slack_team_id")
        or not event.get("_slack_event_id")
        or not intake.permitted(settings, room.workspace, room.channel)
        or not parse_slack_timestamp(event.get("ts"))
        or event.get("subtype")
        or event.get("bot_id")
        or event.get("app_id")
        or event.get("edited")
        or event.get("type") not in ("message", "app_mention")
    ):
        return "skipped"
    text = event.get("text", "")
    action = command(text, room.bot)
    if event["type"] == "app_mention" and not action:
        return "skipped"  # explicit chat and skills retain their existing handler
    if event["type"] == "message" and re.search(rf"<@{re.escape(room.bot)}(?:\|[^>]+)?>", text):
        return "skipped"
    if (
        not action
        and not settings.ROO_ROOM_CONTRIBUTIONS_ENABLED
        and (
            not settings.ROO_ROOM_REFERENCES_ENABLED
            or (not event.get("thread_ts") and not re.search(r"\broo\b", text, re.I))
        )
    ):
        return "quiet"
    if not action and not re.search(r"\broo\b", text, re.I) and not event.get("thread_ts"):
        # Coalesce bursts before inference, but never delay direct requests.
        await sleep(1.5)
        if store := intake.archive(settings):
            latest = await asyncio.to_thread(store.recent, room.key, before_ts=f"{clock():.6f}", limit=1)
            if latest and latest[-1]["ts"] != event["ts"]:
                diagnostics.record("burst_coalesced")
                return "quiet"
    root = event.get("thread_ts") or event["ts"]
    if action == "source":
        source = await asyncio.to_thread(Controls(settings, room.key).last_source, root, clock())
        store = intake.archive(settings)
        row = await asyncio.to_thread(store.lookup, room.key, ts=source) if store and source else None
        rows = (
            (row,) if row and parse_slack_timestamp(source) < parse_slack_timestamp(event["ts"]) else ()
        )
    else:
        rows = () if action else await asyncio.to_thread(_slack_rows, settings, room, event)
    last_in_thread = next((r for r in reversed(rows) if (r.get("thread_ts") or r["ts"]) == root), None)
    scene = Conversation(
        room.key,
        room.name,
        event["user"],
        room.original(event["ts"]),
        event["ts"],
        root,
        text,
        rows,
        tagged=event["type"] == "app_mention",
        reply_to_roo=bool(last_in_thread and last_in_thread["role"] == "roo"),
        truncated=True,
    )

    async def checked(fn, *args):
        try:
            async with asyncio.timeout(4):
                return await asyncio.to_thread(fn, settings, room, *args)
        except Exception as exc:
            diagnostics.failure(exc)
            print(f"ROOM_VALIDATION_UNAVAILABLE error_type={type(exc).__name__}")
            return False

    async def prepare():
        ok = await checked(history.confirm_rows, _used_rows(scene))
        diagnostics.record("verified" if ok else "prepare_denied")
        return ok

    async def refresh(reply):
        post = event.get("_chat_post")
        ok = await checked(_slack_recheck, scene, reply, post)
        if ok and post:
            ok = await post.current(settings)
        if not ok:
            diagnostics.record("refresh_denied")
        return ok

    async def deliver(reply):
        body = reply.text
        if reply.source:
            try:
                async with asyncio.timeout(0.5):
                    link = await asyncio.to_thread(history.permalink, room, reply.source)
                if link:
                    body += f" <{link}|Source>"
            except TimeoutError:
                pass
        result = await asyncio.to_thread(
            post_message,
            channel=room.channel,
            thread_ts=scene.root,
            text=body,
            redact_logs=True,
            client_msg_id=str(uuid5(NAMESPACE_URL, scene.event_id)),
        )
        if not result or not result.get("ok") or not result.get("ts"):
            return "unknown", None
        return "sent", result["ts"]

    status = await participate(
        settings,
        scene,
        bot=room.bot,
        tools=tools or chat_tools,
        refresh=refresh,
        prepare=prepare,
        deliver=deliver,
        clock=clock,
        sleep=sleep,
    )
    diagnostics.record(status)
    return status
