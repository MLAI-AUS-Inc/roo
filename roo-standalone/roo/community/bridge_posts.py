"""Verified public Chat observations. These are never explicit skill mentions."""

import asyncio
from dataclasses import dataclass, field
from hashlib import sha256
import json
import re

from ..bridge_mentions import _profile_id, _TERMINAL_ERRORS, attributed
from ..clients.mlai_backend import MLAIBackendClient, MLAIBackendUnavailableError
from ..request_context import parse_slack_timestamp
from .meme_images import FORMATS, MAX_BYTES, frames


def candidate(settings, team, event):
    return (
        getattr(settings, "ROO_SURFACE", "") == "public"
        and event.get("type") in ("message", "app_mention") and attributed(event)
        and event.get("subtype") in (None, "", "bot_message", "file_share")
        and event.get("channel_type") in (None, "channel")
        and not event.get("is_ext_shared_channel") and not event.get("edited")
        and team == event.get("team", team) == event.get("user_team", team)
        and bool(re.fullmatch(r"T[A-Z0-9]+", team or ""))
        and bool(re.fullmatch(r"C[A-Z0-9]+", event.get("channel") or ""))
        and bool(re.fullmatch(r"[UW][A-Z0-9]+", event.get("user") or ""))
        and bool(parse_slack_timestamp(event.get("ts")))
        and len(event["ts"].split(".")[0]) >= 10
        and bool(parse_slack_timestamp(event.get("thread_ts") or event.get("ts")))
    )


def _presentation_digest(row):
    """Detect replaced image blocks or uploads without retaining signed URLs."""
    images = [block.get("image_url") for block in row.get("blocks") or ()
              if isinstance(block, dict) and block.get("type") == "image"]
    files = [file.get("id") for file in row.get("files") or () if isinstance(file, dict)]
    return sha256(json.dumps([row.get("text", ""), images, files]).encode()).hexdigest()


@dataclass(frozen=True)
class Image:
    digest: str
    mime: str
    size: int


@dataclass(frozen=True)
class Post:
    workspace: str
    channel: str
    ts: str
    root: str
    sender: str
    presentation: str
    source: str
    profile: str
    alias: str
    text: str = field(repr=False)
    tagged: bool
    has_media: bool
    images: tuple[Image, ...]

    @property
    def author(self):
        return self.alias or f"profile:{self.profile}"

    def event(self, room):
        # Construct only the observation fields. Never copy action metadata,
        # unfurls, file URLs or a claimed identity out of Slack's presentation.
        return {
            "type": "message", "channel": self.channel, "channel_type": "channel",
            "user": self.author, "ts": self.ts, "text": self.text, "team": self.workspace,
            **({"thread_ts": self.root} if self.root != self.ts else {}),
            "_slack_team_id": self.workspace, "_slack_event_id": f"mlai-chat:{self.source}",
            "_verified_room": room, "_chat_post": self,
        }

    def matches(self, row):
        return (
            row.get("ts") == self.ts and row.get("user") == self.sender
            and row.get("channel", self.channel) == self.channel
            and (row.get("thread_ts") or self.ts) == self.root
            and _presentation_digest(row) == self.presentation and not row.get("edited")
            and not row.get("is_ext_shared_channel")
            and row.get("subtype") in (None, "", "bot_message", "file_share")
        )

    def context(self):
        return dict(workspace_id=self.workspace, channel_id=self.channel, message_id=self.ts,
                    thread_ts=self.root, bridge_user_id=self.sender, purpose="community_post")

    async def current(self, settings):
        return self == await _lookup(_client(settings), self.context(), self.presentation)

    async def read_images(self, settings):
        client = _client(settings)
        rendered = []
        for image in self.images:
            response = await client.resolve_chat_bridge_actor({**self.context(), "image_sha256": image.digest})
            data = response.content
            if (response.status_code != 200 or response.headers.get("content-type") != image.mime
                    or len(data) != image.size or sha256(data).hexdigest() != image.digest):
                raise ValueError("Invalid Chat image")
            rendered.extend(await asyncio.to_thread(frames, data, image.mime))
        return rendered


def _client(settings):
    return MLAIBackendClient(base_url=settings.MLAI_BACKEND_URL, api_key=settings.ROO_API_KEY)


async def resolve(backend, team, event):
    scope = dict(workspace_id=team, channel_id=event["channel"], message_id=event["ts"],
                 thread_ts=event.get("thread_ts") or event["ts"], bridge_user_id=event["user"],
                 purpose="community_post")
    return await _lookup(backend, scope, _presentation_digest(event))


async def _lookup(backend, scope, presentation):
    for attempt in range(4):
        response = await backend.resolve_chat_bridge_actor(scope)
        if response.status_code != 409 or attempt == 3:
            break
        await asyncio.sleep(0.2 * (2 ** attempt))
    try:
        body = response.json()
        if (response.status_code in (400, 403, 404) and isinstance(body, dict)
                and body.get("error") in _TERMINAL_ERRORS):
            return None
        if (response.status_code != 200 or not isinstance(body, dict)
                or any(body.get(k) != v for k, v in scope.items())):
            raise ValueError
        profile = _profile_id(body["actor_profile_id"])
        sender = scope["bridge_user_id"]
        alias = body["actor_slack_user_id"]
        mode = body["posting_mode"]
        if (mode not in ("member", "bot") or not isinstance(alias, str)
                or (alias and not re.fullmatch(r"[UW][A-Z0-9]+", alias))
                or (alias == sender) != (mode == "member")
                or not re.fullmatch(r"[0-9a-f]{64}", body["source_event_id"])
                or not isinstance(body["text"], str)
                or type(body["mentions_roo"]) is not bool or type(body["has_media"]) is not bool
                or not isinstance(body["images"], list) or len(body["images"]) > 3):
            raise ValueError
        images = tuple(Image(i["sha256"], i["mime"], i["size"]) for i in body["images"])
        if (any(not re.fullmatch(r"[0-9a-f]{64}", i.digest) or i.mime not in FORMATS
                or type(i.size) is not int or i.size <= 0 for i in images)
                or sum(i.size for i in images) > MAX_BYTES
                or images and (not body["has_media"] or body["mentions_roo"])):
            raise ValueError
        return Post(scope["workspace_id"], scope["channel_id"], scope["message_id"], scope["thread_ts"],
                    sender, presentation, body["source_event_id"], profile, alias, body["text"],
                    body["mentions_roo"], body["has_media"], images)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise MLAIBackendUnavailableError("Invalid public Chat post response") from exc
