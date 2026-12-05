"""Admin-approved event photo rewards in the public #boost-my-socials channel."""

from __future__ import annotations

import asyncio
import hashlib
import re
from functools import lru_cache
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import link_love, slack_client
from .clients.mlai_backend import FULL_POINTS_ADMIN_ROLES
from .payment_reminders import ReceiptStore
from .points_request_approval import APPROVAL_REACTION_NAMES

PHOTO_POINTS = 6
REVIEW_PROMPT = (
    "Pending Points Admin approval for an MLAI event photo. "
    "A Points Admin can react :white_check_mark: to this message to approve "
    "6 points for the author and unlock 2 points per member who confirms engagement in this thread."
)
_MLAI = re.compile(r"\bMLAI\b", re.IGNORECASE)
_EVENT_CONTEXT = re.compile(
    r"\b(?:events?|meetups?|workshops?|conferences?|hackathons?|health hack|healthhack|"
    r"demo(?: day| night)?|showcase|panel|talk|launch|social|session)\b",
    re.IGNORECASE,
)
_PHOTO_OR_ATTENDANCE = re.compile(
    r"\b(?:photos?|pics?|shots|snapshots?|recap|highlights|from|attended|went to|was at)\b",
    re.IGNORECASE,
)
_FROM_MLAI = re.compile(r"\b(?:at|from) (?:the )?MLAI\b", re.IGNORECASE)
# Match the actual destination of Slack links, skipping any user-supplied display label.
_LINK = re.compile(r"<([^<>|\s]+)(?:\|[^<>]*)?>|(?<![\w/])https?://[^\s<>|]+", re.IGNORECASE)
_SLACK_USER = re.compile(r"[UW][A-Z0-9]+")
_SLACK_TS = re.compile(r"[0-9]{10,}\.[0-9]+")


def social_post_id(url: str) -> str | None:
    """Identify a post independently of tracking tags, display names and URL aliases."""
    try:
        parts = urlsplit(unescape(url).rstrip(".,!?)"))
        if (
            parts.scheme not in {"https", "http"}
            or parts.username is not None
            or parts.password is not None
            or parts.port is not None
        ):
            return None
        host = (parts.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return None
    path = parts.path.rstrip("/")
    if host == "linkedin.com":
        match = re.fullmatch(r"/feed/update/urn:li:activity:([0-9]+)", path) or re.fullmatch(
            r"/posts/[^/]*activity-([0-9]+)(?:-[\w-]+)?", path
        )
        return f"linkedin:{match[1]}" if match else None
    if host == "instagram.com":
        match = re.fullmatch(r"/(?:[\w.]+/)?p/([\w-]+)", path)
        return f"instagram:{match[1]}" if match else None
    if host in {"x.com", "twitter.com", "mobile.twitter.com"}:
        match = re.fullmatch(r"/(?:\w+|i/web)/status/([0-9]+)(?:/photo/[0-9]+)?", path)
        return f"x:{match[1]}" if match else None
    if host in {"threads.net", "threads.com"}:
        match = re.fullmatch(r"/@[\w.]+/post/([\w-]+)", path)
        return f"threads:{match[1]}" if match else None
    if host in {"facebook.com", "m.facebook.com"}:
        match = re.fullmatch(r"/[\w.\-]+/posts/([A-Za-z0-9]+)", path)
        if match:
            return f"facebook:{match[1]}"
        field = {
            "/photo": "fbid",
            "/photo.php": "fbid",
            "/permalink.php": "story_fbid",
            "/story.php": "story_fbid",
        }.get(path)
        ids = parse_qs(parts.query).get(field, []) if field else []
        return (
            f"facebook:{ids[0]}"
            if len(ids) == 1 and re.fullmatch(r"[A-Za-z0-9]+", ids[0])
            else None
        )
    if host == "bsky.app":
        match = re.fullmatch(r"/profile/([\w.:-]+)/post/([a-z0-9]+)", path)
        return f"bsky:{match[1].lower()}:{match[2]}" if match else None
    if host == "tiktok.com":
        match = re.fullmatch(r"/@[\w.]+/photo/([0-9]+)", path)
        return f"tiktok:{match[1]}" if match else None
    return None


def _photo_id(text: str) -> str | None:
    posts = {
        post for match in _LINK.finditer(text) if (post := social_post_id(match[1] or match[0]))
    }
    return posts.pop() if len(posts) == 1 else None


def _claimed_post(text: str) -> str | None:
    caption = _LINK.sub("", text)
    if _MLAI.search(caption) and (
        _FROM_MLAI.search(caption)
        or (_EVENT_CONTEXT.search(caption) and _PHOTO_OR_ATTENDANCE.search(caption))
    ):
        return _photo_id(text)
    return None


def is_member_message(message: dict) -> bool:
    return bool(
        _SLACK_USER.fullmatch(str(message.get("user") or ""))
        and not message.get("bot_id")
        and not message.get("app_id")
        and message.get("subtype") in (None, "", "file_share")
    )


def is_app_photo_post(message: dict) -> bool:
    """Keep app-attributed photo claims out of the paid startup boost path."""
    return bool(
        message.get("app_id")
        and message.get("subtype") in (None, "", "file_share")
        and not link_love.is_thread_reply_event(message)
        and _claimed_post(str(message.get("text") or ""))
    )


def in_channel(settings, team: str, channel: str) -> bool:
    return bool(
        team
        and channel
        and getattr(settings, "ROO_SURFACE", "") == "public"
        and team == getattr(settings, "EVENT_PHOTO_SLACK_TEAM_ID", "")
        and channel == getattr(settings, "EVENT_PHOTO_SLACK_CHANNEL_ID", "")
    )


def is_approval_reaction(event: dict, settings, team: str) -> bool:
    item = event.get("item") or {}
    return (
        event.get("type") == "reaction_added"
        and isinstance(item, dict)
        and item.get("type") == "message"
        and in_channel(settings, team, item.get("channel"))
        and event.get("reaction") in APPROVAL_REACTION_NAMES
        and bool(_SLACK_USER.fullmatch(str(event.get("user") or "")))
        and bool(_SLACK_TS.fullmatch(str(item.get("ts") or "")))
    )


class EventPhotoRewards:
    """Persist review bindings and release eligible credits after a verified tick."""

    def __init__(self, directory: Path):
        self.threads = ReceiptStore(directory / "threads")
        self.posts = ReceiptStore(directory / "posts")
        self.reviews = ReceiptStore(directory / "reviews")
        self.awards = link_love.LinkLoveAwardStore(directory / "awards.db")

    def request_review(self, channel: str, root: dict, post: str) -> None:
        root_ts = root["ts"]
        key = root_ts.replace(".", "_")
        digest = hashlib.sha256(post.encode()).hexdigest()
        with self.threads.locked(key, blocking=True):
            thread = self.threads.read(key)
            if thread:
                if review_ts := thread.get("review_ts"):
                    self._bind_review(review_ts, root_ts)
                return
            if self.posts.read(digest):
                self.threads.write(key, {"post": digest, "author": root["user"], "pending": {}})
                return
            response = slack_client.post_message(
                channel=channel, text=REVIEW_PROMPT, thread_ts=root_ts
            )
            review_ts = response.get("ts") or ""
            if (
                not response.get("ok")
                or response.get("channel") != channel
                or (review_ts == root_ts or not _SLACK_TS.fullmatch(review_ts))
            ):
                raise RuntimeError("Slack did not confirm the event photo review message")
            self.threads.write(
                key,
                {
                    "post": digest,
                    "author": root["user"],
                    "review_ts": review_ts,
                    "pending": {},
                },
            )
            self._bind_review(review_ts, root_ts)

    def _bind_review(self, review_ts: str, root_ts: str) -> None:
        key = review_ts.replace(".", "_")
        with self.reviews.locked(key, blocking=True):
            if not self.reviews.read(key):
                self.reviews.write(key, {"root_ts": root_ts})

    def _queue_awards(self, channel: str, root_ts: str, thread: dict) -> None:
        for recipient, source_ts in thread["pending"].items():
            self.awards.create_award(
                channel_id=channel,
                root_message_ts=root_ts,
                slack_user_id=recipient,
                root_author_slack_id=thread["author"],
                source_reply_message_ts=source_ts,
            )
        thread["pending"].clear()
        self.threads.write(root_ts.replace(".", "_"), thread)

    def approve(self, channel: str, root: dict, post: str, review_ts: str, reviewer: str) -> None:
        root_ts = root["ts"]
        key = root_ts.replace(".", "_")
        digest = hashlib.sha256(post.encode()).hexdigest()
        with self.threads.locked(key, blocking=True):
            thread = self.threads.read(key)
            if not thread or (thread.get("review_ts"), thread["author"], thread["post"]) != (
                review_ts,
                root["user"],
                digest,
            ):
                return
            if not thread.get("approved_by"):
                with self.posts.locked(digest, blocking=True):
                    existing = self.posts.read(digest)
                    if existing and existing["root_ts"] != root_ts:
                        return
                    if not existing:
                        self.posts.write(digest, {"root_ts": root_ts})
                    thread["approved_by"] = reviewer
                    thread["pending"][thread["author"]] = root_ts
                    self.threads.write(key, thread)
            # Replaying after a partial enqueue is safe under the outbox's unique constraint.
            self._queue_awards(channel, root_ts, thread)

    def record_support(self, channel: str, root: dict, post: str, user: str, reply_ts: str) -> None:
        root_ts = root["ts"]
        digest = hashlib.sha256(post.encode()).hexdigest()
        key = root_ts.replace(".", "_")
        with self.threads.locked(key, blocking=True):
            thread = self.threads.read(key)
            if (
                not thread
                or not thread.get("review_ts")
                or thread["author"] == user
                or (thread["author"], thread["post"]) != (root["user"], digest)
            ):
                return
            thread["pending"][user] = reply_ts
            self.threads.write(key, thread)
            if thread.get("approved_by"):
                self._queue_awards(channel, root_ts, thread)

    async def deliver(self, award: dict, *, store, **kwargs):
        thread = self.threads.read(award["root_message_ts"].replace(".", "_"))
        if (
            not thread
            or not thread.get("approved_by")
            or thread["author"] != award["root_author_slack_id"]
        ):
            error = "Missing approved event photo receipt for queued award"
            return {"status": "blocked", "award": store.mark_blocked(award["id"], error=error)}
        recipient = award["slack_user_id"]
        poster = recipient == thread["author"]
        role = "poster" if poster else f"engagement:{recipient}"
        return await link_love.deliver_boost_award(
            award,
            store=store,
            points=PHOTO_POINTS if poster else link_love.LINK_LOVE_POINTS,
            reason="MLAI event photo" if poster else "MLAI event photo engagement",
            idempotency_key=f"event-photo:{thread['post']}:{role}",
            created_by_slack_id=thread["approved_by"],
            **kwargs,
        )


@lru_cache(maxsize=4)
def _rewards(directory: str, team: str, channel: str) -> EventPhotoRewards:
    return EventPhotoRewards(Path(directory) / team / channel)


def rewards_for(settings) -> EventPhotoRewards:
    return _rewards(
        settings.EVENT_PHOTO_DATA_DIR,
        settings.EVENT_PHOTO_SLACK_TEAM_ID,
        settings.EVENT_PHOTO_SLACK_CHANNEL_ID,
    )


def notification_text(awards: list[dict]) -> str:
    lines = []
    for award in awards:
        poster = award["slack_user_id"] == award["root_author_slack_id"]
        action = "sharing an MLAI event photo" if poster else "engaging with the social post"
        lines.append(
            f"<@{award['slack_user_id']}> earned {award['points_awarded']} points for {action}."
        )
    if any(award["slack_user_id"] == award["root_author_slack_id"] for award in awards):
        lines.append("Reply here after liking, commenting or sharing to earn 2 points.")
    return "\n".join(lines)


async def reward_loop(settings):
    rewards = rewards_for(settings)
    await link_love.link_love_retry_loop(
        store=rewards.awards, process_award=rewards.deliver, notification_text=notification_text
    )


async def owns_thread(settings, team: str, channel: str, root_ts: str) -> bool:
    if not in_channel(settings, team, channel) or not _SLACK_TS.fullmatch(root_ts):
        return False
    receipt = await asyncio.to_thread(rewards_for(settings).threads.read, root_ts.replace(".", "_"))
    return receipt is not None


async def handle_message(event: dict, settings, team: str) -> bool:
    """Return whether the event belongs to the photo flow in a shared boost channel."""
    channel = event.get("channel")
    if not in_channel(settings, team, channel) or not is_member_message(event):
        return False
    ts = str(event.get("ts") or "")
    root_ts = str(event.get("thread_ts") or ts)
    if not _SLACK_TS.fullmatch(ts) or not _SLACK_TS.fullmatch(root_ts):
        return False
    rewards = rewards_for(settings)
    text = str(event.get("text") or "")
    if ts == root_ts:
        if not (post := _claimed_post(text)):
            return await owns_thread(settings, team, channel, root_ts)
        await asyncio.to_thread(rewards.request_review, channel, event, post)
        return True

    owned = await owns_thread(settings, team, channel, root_ts)
    root = await asyncio.to_thread(slack_client.get_message, channel, root_ts, raise_on_error=True)
    if not root or root.get("ts") != root_ts or not is_member_message(root):
        return owned
    root_text = str(root.get("text") or "")
    post = _claimed_post(root_text)
    if not post:
        return owned
    if not owned or root["user"] == event["user"]:
        return True
    # Use the signed reply time so delayed delivery preserves the original window.
    if link_love.is_link_love_root_expired(root_ts, now=float(ts)):
        return True
    shorthand = text.strip().casefold().rstrip(".!")
    if not shorthand:
        return True
    if shorthand not in {"liked", "commented", "shared", "reposted", "done"}:
        classification = await link_love.classify_link_love_reply(
            root_text=root_text, reply_text=text
        )
        if not classification.engaged:
            return True
    await asyncio.to_thread(rewards.record_support, channel, root, post, event["user"], ts)
    return True


async def handle_approval(event: dict, settings, team: str, *, client) -> bool:
    if not is_approval_reaction(event, settings, team):
        return False
    channel, review_ts = event["item"]["channel"], event["item"]["ts"]
    rewards = rewards_for(settings)
    review = await asyncio.to_thread(rewards.reviews.read, review_ts.replace(".", "_"))
    if not review:
        return False
    reviewer = event["user"]
    # Fetch the current role rather than using the client's cached admin decision.
    admin = await client.get_admin_details(reviewer, raise_on_error=True)
    if (
        not isinstance(admin, dict)
        or admin.get("slack_user_id") != reviewer
        or admin.get("is_active") is not True
        or admin.get("role") not in FULL_POINTS_ADMIN_ROLES
    ):
        return True
    root_ts = review["root_ts"]
    root = await asyncio.to_thread(slack_client.get_message, channel, root_ts, raise_on_error=True)
    if not root or root.get("ts") != root_ts or not is_member_message(root):
        return True
    if post := _claimed_post(str(root.get("text") or "")):
        await asyncio.to_thread(rewards.approve, channel, root, post, review_ts, reviewer)
    return True
