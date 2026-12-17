"""Public Roo's native Chat adapter. Only a trusted backend can attest a room.

The server owns the relay signing key, grants, mirror mapping and durable outbox.
Neither a Slack account nor an ordinary native agent token confers this access.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import json
import re
import time
from urllib.parse import urlsplit
from uuid import UUID


class NativeUnavailable(Exception):
    """No authoritative snapshot or acknowledgement. Never fall back to another room."""


def _require(condition):
    if not condition:
        raise NativeUnavailable("native verification failed")


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _ts(value):
    seconds, micros = divmod(value, 1_000_000)
    return f"{seconds}.{micros:06d}"


@dataclass(frozen=True, kw_only=True)
class NativeGrant:
    """Pinned server configuration for exactly one public room. No member credentials."""

    installation_id: str
    community_id: str
    channel_id: str
    bot_pubkey: str
    generation: int
    allow_replies: bool = False

    def __post_init__(self):
        _require(
            all(_uuid(i) for i in (self.installation_id, self.community_id, self.channel_id))
            and _hex(self.bot_pubkey)
            and type(self.generation) is int
            and self.generation > 0
            and type(self.allow_replies) is bool
        )

    @property
    def room(self):
        return f"community:{self.community_id}:channel:{self.channel_id}"

    def scope(self):
        return {
            "app_id": "public-roo",
            "resource": self.room,
            "installation_id": self.installation_id,
            "bot_pubkey": self.bot_pubkey,
            "grant_generation": self.generation,
        }


@dataclass(frozen=True)
class NativeMessage:
    source_id: str
    canonical_id: str
    user: str
    role: str
    thread: str
    parent: str | None
    received_us: int
    revision: int
    revision_us: int
    text: str = field(repr=False)
    deleted: bool = False

    @property
    def ts(self):
        return _ts(self.received_us)


@dataclass(frozen=True)
class NativeContext:
    grant: NativeGrant
    invocation_id: str
    snapshot: str
    messages: tuple[NativeMessage, ...]
    tagged: bool
    truncated: bool
    reply_permitted: bool
    recalled: tuple[str, ...] = ()
    tombstones: tuple[NativeMessage, ...] = ()

    @property
    def trigger(self):
        return self.messages[-1]

    @property
    def id(self):
        return self.trigger.canonical_id

    @property
    def room(self):
        return self.grant.room

    @property
    def thread(self):
        return self.trigger.thread

    @property
    def reply_to_roo(self):
        return any(
            m.source_id == self.trigger.parent and m.thread == self.thread and m.role == "roo"
            for m in self.messages[:-1]
        )

    def as_messages(self, *, include_deleted=False):
        """Slack-shaped data for the shared reader. Identity comes from receipts only."""
        rows = self.messages + (self.tombstones if include_deleted else ())
        times = {m.source_id: m.ts for m in rows}
        return [
            {
                "ts": m.ts,
                "text": None if m.deleted else m.text,
                "user": "" if m.deleted else m.user,
                "role": "" if m.deleted else m.role,
                "thread_ts": times.get(m.thread),
                "canonical_id": m.canonical_id,
                "source_id": m.source_id,
                "thread_id": m.thread,
                "provenance": "chat_thread" if m.thread == self.thread else "chat_channel",
                "deleted": m.deleted,
                "revision": _ts(m.revision_us),
                "version": m.revision,
            }
            for m in sorted(rows, key=lambda x: x.received_us)
        ]


@dataclass(frozen=True)
class NativeReceipt:
    status: str
    event_id: str


def _message(row, grant, now):
    _require(
        row["resource"] == grant.room
        and row["trust"] == "untrusted_user_content"
        and row["visibility"] == "public"
        and row["verified"] is True
        and row["ai_allowed"] is True
        and row["origin"] in ("native", "external_agent", "bridge")
    )
    source, thread, author = row["id"], row["thread_id"], row["author_id"]
    parent, role = row.get("parent_id"), row["role"]
    _require(_hex(source) and _hex(thread) and _hex(author) and role in ("member", "other_bot", "roo"))
    _require(parent is None or (_hex(parent) and parent != source and source != thread))
    _require((role == "roo") == (author == grant.bot_pubkey))
    _require(
        (row["origin"] == "native" and role == "member")
        or (row["origin"] == "external_agent" and role != "member")
        or row["origin"] == "bridge"
    )
    # The backend resolves author_id before returning a mirror. It must never
    # substitute a shared bridge key for the original author.
    if row["origin"] == "bridge":
        bridge = row["mirror"]
        _require(
            bridge["verified"] is True
            and bridge["author_id"] == author
            and re.fullmatch(r"T[A-Z0-9]{1,30}", bridge["workspace_id"])
            and re.fullmatch(r"C[A-Z0-9]{1,30}", bridge["channel_id"])
            and re.fullmatch(r"[1-9]\d{0,11}\.\d{6}", bridge["ts"])
        )
        canonical = f"slack:{bridge['workspace_id']}:{bridge['channel_id']}:{bridge['ts']}"
    else:
        canonical = f"chat:{grant.community_id}:{grant.channel_id}:{source}"
    stamp, version = row["received_us"], row["revision"]
    changed = row["revision_us"]
    deleted, text = row["deleted"], row["text"]
    _require(
        type(stamp) is int
        and type(changed) is int
        and 0 < stamp <= changed <= int(now * 1_000_000)
        and type(version) is int
        and version > 0
        and type(deleted) is bool
        and ((version == 1 and stamp == changed and not deleted) or (version > 1 and changed > stamp))
        and isinstance(text, str)
        and len(text.encode()) <= 16384
        and "\x00" not in text
        and (text == "" if deleted else bool(text.strip()))
    )
    return NativeMessage(
        source, canonical, author, role, thread, parent, stamp, version, changed, text, deleted
    )


def _snapshot(data, grant, source, recalled, now):
    _require(
        all(data[k] == v for k, v in grant.scope().items())
        and type(data["grant_generation"]) is int
        and _uuid(data["invocation_id"])
        and data["source_event_id"] == source
        and _hex(data["snapshot"])
        and data["context_policy"] == "roo_public_channel"
        and data["channel_type"] == "stream"
        and data["visibility"] == "public"
        and data["delivery_owner"] == "chat"
        and data["active"] is True
        and data["service_member"] is True
        and data["caller_member"] is True
        and data["status"] == "pending"
        and type(data["checked_at"]) is int
        and now - 15 <= data["checked_at"] <= now
        and type(data["expires_at"]) is int
        and now < data["expires_at"] <= now + 900
        and all(type(data[k]) is bool for k in ("tagged", "truncated", "reply_permitted"))
        and data["next_cursor"] is None
    )
    rows = data["messages"]
    _require(
        isinstance(rows, list)
        and 1 <= len(rows) <= 100
        and len(json.dumps(rows, ensure_ascii=False).encode()) <= 65536
    )
    latest = {}
    for row in rows:
        item = _message(row, grant, now)
        previous = latest.get(item.canonical_id)
        if previous:
            _require(
                (item.user, item.thread, item.parent, item.received_us, item.role)
                == (previous.user, previous.thread, previous.parent, previous.received_us, previous.role)
            )
            if previous.revision == item.revision:
                _require(
                    previous.text == item.text
                    and previous.deleted == item.deleted
                    and previous.revision_us == item.revision_us
                )
                item = min((item, previous), key=lambda m: m.source_id)
                latest[item.canonical_id] = item
                continue
            newer, older = sorted((item, previous), key=lambda m: m.revision, reverse=True)
            _require(not older.deleted and newer.revision_us > older.revision_us)
            item = newer
        latest[item.canonical_id] = item
    ordered = sorted(latest.values(), key=lambda m: m.received_us)
    _require(
        len({m.source_id for m in ordered}) == len(ordered)
        and len({m.received_us for m in ordered}) == len(ordered)
    )
    trigger = ordered[-1]
    _require(
        trigger.source_id == source
        and trigger.role == "member"
        and trigger.revision == 1
        and not trigger.deleted
        and trigger.canonical_id.startswith("chat:")
        and trigger.user == data["caller_public_key"]
        and trigger.thread == data["thread_id"]
        and trigger.received_us >= (now - 900) * 1_000_000
    )
    messages = tuple(m for m in ordered if not m.deleted)
    index = {m.source_id: m for m in messages}
    _require(
        trigger.thread in index
        and index[trigger.thread].thread == trigger.thread
        and all(m.revision_us <= trigger.received_us for m in messages)
        and set(recalled) <= {m.canonical_id for m in messages}
    )
    if trigger.parent:
        _require(trigger.parent in index and index[trigger.parent].thread == trigger.thread)
    return NativeContext(
        grant,
        data["invocation_id"],
        data["snapshot"],
        messages,
        data["tagged"],
        data["truncated"],
        grant.allow_replies and data["reply_permitted"],
        recalled,
        tuple(m for m in ordered if m.deleted),
    )


class NativeAdapter:
    """No live defaults. The caller injects authenticated backend I/O and a pinned grant."""

    def __init__(self, grant: NativeGrant, transport, *, clock=time.time):
        _require(isinstance(grant, NativeGrant))
        self.grant, self._transport, self._clock = grant, transport, clock

    async def _call(self, tool, **arguments):
        try:
            async with asyncio.timeout(6):
                return await self._transport(tool, {**self.grant.scope(), **arguments})
        except Exception:
            raise NativeUnavailable("native service unavailable") from None

    async def read(self, source_event_id, *, source_ids=()):
        _require(
            _hex(source_event_id)
            and isinstance(source_ids, (tuple, list))
            and len(source_ids) <= 32
            and all(isinstance(s, str) and 0 < len(s) <= 180 for s in source_ids)
        )
        prefix = f"chat:{self.grant.community_id}:{self.grant.channel_id}:"
        _require(
            len(set(source_ids)) == len(source_ids)
            and all(s.startswith(prefix) and _hex(s[len(prefix) :]) for s in source_ids)
        )
        recalled = tuple(source_ids)
        data = await self._call(
            "read_invocation_thread",
            source_event_id=source_event_id,
            source_ids=list(recalled),
            limit=100,
        )
        try:
            return _snapshot(data, self.grant, source_event_id, recalled, self._clock())
        except (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError):
            raise NativeUnavailable("invalid native snapshot") from None

    async def recheck(self, ctx, *, source_ids=()):
        if not isinstance(ctx, NativeContext) or ctx.grant != self.grant or not ctx.messages:
            return False
        try:
            if not set(source_ids) <= {m.canonical_id for m in ctx.messages}:
                return False
            return await self.read(ctx.trigger.source_id, source_ids=ctx.recalled) == ctx
        except (NativeUnavailable, TypeError):
            return False

    async def deliver(self, ctx, text, *, source_ids=()):
        """Only after the shared send policy. Ambiguous outcomes must be reconciled."""
        _require(
            isinstance(text, str)
            and 0 < len(text) <= 12000
            and text.strip()
            and "\x00" not in text
            and len(text.encode()) <= 16384
            and isinstance(ctx, NativeContext)
            and ctx.reply_permitted
            and await self.recheck(ctx, source_ids=source_ids)
        )
        key = "roo:" + hashlib.sha256(ctx.id.encode()).hexdigest()
        result = await self._call(
            "reply_to_invocation",
            invocation_id=ctx.invocation_id,
            source_event_id=ctx.trigger.source_id,
            thread_id=ctx.thread,
            snapshot=ctx.snapshot,
            text=text,
            idempotency_key=key,
            source_ids=list(ctx.recalled),
        )
        try:
            _require(
                result["invocation_id"] == ctx.invocation_id
                and _hex(result["event_id"])
                and result["status"] in ("pending", "unknown", "sent")
            )
            if result["status"] == "sent":
                receipt = result["receipt"]
                _require(
                    receipt["event_id"] == result["event_id"]
                    and receipt["accepted"] is True
                    and receipt["resource"] == ctx.room
                    and receipt["thread_id"] == ctx.thread
                )
            return NativeReceipt(result["status"], result["event_id"])
        except (KeyError, TypeError):
            raise NativeUnavailable("native receipt unavailable") from None


class NativeService:
    """Roo-only service client. No relay key, owner token, redirects or retries."""

    def __init__(self, *, base_url: str, credential: str, transport=None):
        origin = urlsplit(base_url)
        _require(
            origin.scheme == "https"
            and origin.hostname
            and origin.path in ("", "/")
            and not (origin.username or origin.password or origin.query or origin.fragment)
            and isinstance(credential, str)
            and credential.strip()
            and credential.isascii()
            and credential.isprintable()
        )
        self._url = base_url.rstrip("/") + "/api/v1/integrations/bridge/roo/native/"
        self._credential, self._transport = credential, transport

    async def __call__(self, tool, arguments):
        import httpx

        _require(tool in ("read_invocation_thread", "reply_to_invocation"))
        async with httpx.AsyncClient(
            transport=self._transport, trust_env=False, timeout=5, follow_redirects=False
        ) as client:
            async with client.stream(
                "POST",
                self._url,
                headers={"X-API-Key": self._credential, "Accept-Encoding": "identity"},
                json={"tool": tool, "arguments": arguments},
            ) as response:
                _require(response.status_code == 200)
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    _require(len(body) + len(chunk) <= 262144)
                    body.extend(chunk)
                return json.loads(body)
