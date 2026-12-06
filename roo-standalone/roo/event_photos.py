"""Admin-approved event photo rewards in the public #boost-my-socials channel."""

from __future__ import annotations

import asyncio
import hashlib
import re
from functools import lru_cache
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from . import boost_intent, link_love, slack_client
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
_LINKEDIN_SHORT_POST = re.compile(
    r"https?://lnkd\.in/p/([a-zA-Z0-9_-]{1,80})/?(?:[?#][^\s]*)?", re.IGNORECASE | re.ASCII
)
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
        match = (
            re.fullmatch(r"/feed/update/urn:li:activity:([0-9]+)", path)
            or re.fullmatch(r"/posts/[^/]*activity-([0-9]+)(?:-[\w-]+)?", path)
            or re.fullmatch(r"/posts/[^/]+-([0-9]{18,19})-[\w]+", path)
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


async def _resolve_linkedin_post(code: str) -> str | None:
    # Ask only LinkedIn's fixed short-link host. Inspect the redirect without visiting it.
    async with httpx.AsyncClient(timeout=4, follow_redirects=False) as client:
        response = await client.head(f"https://lnkd.in/p/{code}")
    if response.status_code == 429 or response.is_server_error:
        response.raise_for_status()
    if response.status_code not in {301, 302, 303, 307, 308}:
        return None
    post = social_post_id(response.headers.get("location", ""))
    return post if post and post.startswith("linkedin:") else None


async def _photo_id(text: str) -> str | None:
    posts: set[str] = set()
    short_codes: set[str] = set()
    for match in _LINK.finditer(text):
        url = (match[1] or match[0]).rstrip(".,!?)")
        if short := _LINKEDIN_SHORT_POST.fullmatch(url):
            short_codes.add(short[1])
        elif post := social_post_id(url):
            posts.add(post)
    if len(short_codes) > 1 or len(posts) > 1:
        return None
    if short_codes:
        linked_post = await _resolve_linkedin_post(short_codes.pop())
        if not linked_post:
            return None
        posts.add(linked_post)
    return posts.pop() if len(posts) == 1 else None


def is_recap_caption(text: str) -> bool:
    caption = _LINK.sub("", text)
    return bool(
        _MLAI.search(caption) and (
            _FROM_MLAI.search(caption)
            or (_EVENT_CONTEXT.search(caption) and _PHOTO_OR_ATTENDANCE.search(caption))
        )
    )


def is_member_message(message: dict) -> bool:
    return bool(
        _SLACK_USER.fullmatch(str(message.get("user") or ""))
        and not message.get("bot_id")
        and not message.get("app_id")
        and message.get("subtype") in (None, "", "file_share")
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
        self.routes = ReceiptStore(directory / "routes")
        self.threads = ReceiptStore(directory / "threads")
        self.posts = ReceiptStore(directory / "posts")
        self.reviews = ReceiptStore(directory / "reviews")
        self.awards = link_love.LinkLoveAwardStore(directory / "awards.db")

    def save_route(self, key: str, route: dict) -> dict:
        # Concurrent Slack deliveries must agree before either can touch the points service.
        with self.routes.locked(key, blocking=True):
            if existing := self.routes.read(key):
                return existing
            self.routes.write(key, route)
            return route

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
    rewards = rewards_for(settings)
    key = root_ts.replace(".", "_")
    route = await asyncio.to_thread(rewards.routes.read, key)
    if route:
        return route["kind"] != "promotion"
    return await asyncio.to_thread(rewards.threads.read, key) is not None


def _caption(text: str) -> str:
    return _LINK.sub("", text).strip()


def _caption_digest(text: str) -> str:
    return hashlib.sha256(_caption(text).encode()).hexdigest()


async def classify_root(text: str, root_ts: str) -> str:
    caption = _caption(text)
    if not caption or not any(
        (match[1] or match[0]).lower().startswith(("http://", "https://"))
        for match in _LINK.finditer(text)
    ):
        return "unclear"
    kind = await boost_intent.classify(caption, root_ts)
    # A probable event claim can be held, but never send it to automatic billing.
    if kind == "promotion" and is_recap_caption(text):
        return "unclear"
    return kind


def _reviewed_caption(route: dict | None, text: str) -> bool:
    if route is None:
        # Pre-classifier reviews used a caption rule and still revalidate their linked post.
        return is_recap_caption(text)
    return route["kind"] == "mlai_recap" and route["caption"] == _caption_digest(text)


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
    key = root_ts.replace(".", "_")
    route = await asyncio.to_thread(rewards.routes.read, key)
    thread = await asyncio.to_thread(rewards.threads.read, key)
    if ts == root_ts:
        if thread:
            # Also repairs the review binding after a partial Slack delivery.
            if _reviewed_caption(route, text) and (post := await _photo_id(text)):
                await asyncio.to_thread(rewards.request_review, channel, event, post)
            return True
        if not route:
            kind = await classify_root(text, root_ts)
            route = await asyncio.to_thread(rewards.save_route, key, {
                "kind": kind, "caption": _caption_digest(text),
            })
        if route["caption"] != _caption_digest(text):
            return True
        if route["kind"] == "promotion":
            return False
        if route["kind"] == "mlai_recap" and (post := await _photo_id(text)):
            await asyncio.to_thread(rewards.request_review, channel, event, post)
        return True

    if not thread:
        return bool(route and route["kind"] != "promotion")
    root = await asyncio.to_thread(slack_client.get_message, channel, root_ts, raise_on_error=True)
    if not root or root.get("ts") != root_ts or not is_member_message(root):
        return True
    root_text = str(root.get("text") or "")
    if not _reviewed_caption(route, root_text) or root["user"] == event["user"]:
        return True
    # Use the signed reply time so delayed delivery preserves the original window.
    if link_love.is_link_love_root_expired(root_ts, now=float(ts)):
        return True
    if not (post := await _photo_id(root_text)):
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
    text = str(root.get("text") or "")
    route = await asyncio.to_thread(rewards.routes.read, root_ts.replace(".", "_"))
    if _reviewed_caption(route, text) and (post := await _photo_id(text)):
        await asyncio.to_thread(rewards.approve, channel, root, post, review_ts, reviewer)
    return True
