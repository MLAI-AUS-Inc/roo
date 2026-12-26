"""Tagged @Roo volunteer-time claims that ask only for what is missing.

A member writes "@Roo points for the Codex event". One fast model call reads the
message against the same activity list and time choices as the volunteer-time
forms. When the activity and the time are both clear, Roo files the request
straight away. Otherwise it asks only for the missing part, with buttons in
Slack (bridged to MLAI Chat as chips) and a reply-in-thread fallback. Requests
land in the backend's manual-time queue, so Points Admins review them exactly
like form submissions and the data stays categorised.

Only routing state lives here: who is answering which question in which
thread. Amounts are always worked out by the backend from minutes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Optional
from uuid import NAMESPACE_URL, uuid5

import httpx
from pydantic import BaseModel, Field
from slack_sdk.errors import SlackApiError

from . import manual_time

logger = logging.getLogger(__name__)

ACTIVITY_ACTION = "points_claim_activity_"
TIME_ACTION = "points_claim_time_"
ACTION_ID_PATTERN = re.compile(r"points_claim_(?:activity|time)_\d")
KEEP_SUBMITTED_SECONDS = 30 * 24 * 3600
CLAIM_TTL_SECONDS = 30 * 60
CATALOGUE_TTL_SECONDS = 10 * 60
MAX_ACTIVITY_CHOICES = 4
MAX_MINUTES = 16 * 60
EVENT_DEFAULTS = ("event.crew", "event.setup", "event.door", "event.pack")
CANCEL_PATTERN = re.compile(r"^(?:please\s+)?(?:cancel|withdraw|never\s*mind|scrap)(?:\s+(?:it|that|this))?\W*$", re.I)


def claims_enabled(settings) -> bool:
    return bool(getattr(settings, "ROO_POINTS_CLAIMS_ENABLED", False)) and manual_time.enabled(settings)


# ---------------------------------------------------------------- catalogue

_catalogue_cache: dict[str, Any] = {"value": None, "at": 0.0}


async def load_catalogue(settings) -> dict:
    cached = _catalogue_cache["value"]
    if cached and time.monotonic() - _catalogue_cache["at"] < CATALOGUE_TTL_SECONDS:
        return cached
    value = await manual_time.backend(settings)
    _catalogue_cache.update(value=value, at=time.monotonic())
    return value


def activity_labels(catalogue: dict) -> dict[str, str]:
    return {
        action["id"]: action["label"]
        for group in catalogue.get("groups", [])
        for action in group.get("actions", [])
    }


def duration_choices(catalogue: dict) -> list[tuple[str, str]]:
    return [(str(option["value"]), option["label"]) for option in catalogue.get("duration_options", [])]


def duration_text(minutes: int) -> str:
    hours, rest = divmod(int(minutes), 60)
    parts = []
    if hours:
        parts.append(f"{hours} hr" if hours == 1 else f"{hours} hrs")
    if rest or not parts:
        parts.append(f"{rest} min")
    return " ".join(parts)


def roo_text(minutes: int) -> str:
    whole, fraction = divmod(int(minutes), 10)
    return f"{whole}.{fraction}" if fraction else str(whole)


_DURATION = re.compile(
    r"(?P<n>\d+(?:\.\d+)?)\s*(?P<unit>hours?|hrs?|h|minutes?|mins?|m)\b", re.I,
)


def parse_duration(text: str) -> Optional[int]:
    """Read plain durations such as "3h", "1.5 hours" or "2h 30m"; leave the rest to the model."""
    total = 0.0
    found = False
    for match in _DURATION.finditer(str(text or "")):
        found = True
        amount = float(match.group("n"))
        total += amount * 60 if match.group("unit").lower().startswith("h") else amount
    minutes = int(round(total))
    return minutes if found and 0 < minutes <= MAX_MINUTES else None


# ---------------------------------------------------------------- model read

class ClaimReading(BaseModel):
    kind: Literal["volunteer_time", "refund_or_correction", "not_volunteering"]
    event: str = Field(default="", description="Event or programme name as the member wrote it, else empty.")
    action_ids: list[str] = Field(default_factory=list, description="Activity ids the message clearly states.")
    likely_action_ids: list[str] = Field(default_factory=list, description="Up to four likely ids when unsure.")
    minutes: Optional[int] = Field(default=None, description="Time spent, only if stated.")
    note: str = Field(default="", description="Short description when the work fits no listed activity.")
    activity_quote: str = Field(default="", description="The member's exact words that name the role, else empty.")
    time_quote: str = Field(default="", description="The member's exact words that state the time, else empty.")


SYSTEM_PROMPT = """You read a volunteer's message to Roo, the MLAI community bot, asking for Roo points.
Return what the message states. Never guess: an empty field makes Roo ask a short question.

kind:
- volunteer_time: they did work for MLAI or its events and want points for it.
- refund_or_correction: an overcharge, a mistaken deduction, a booking refund or a fix to an earlier award.
- not_volunteering: attending, joining a programme, link love, boosts, jokes or anything that is not work done.

event: the event or programme named (for example "Codex Dev Day", "Founder Games"), as written, else "".

action_ids: ids from the activity list that the message clearly describes. "Volunteering" or "helping
out" at an event says nothing about the role, so leave action_ids empty for it. Use "event.crew" only
when they say they did a bit of everything. Use "other" with a short note only when the work is clear
but nothing listed fits.

likely_action_ids: when action_ids is empty, up to four ids most likely for this message, best first.

minutes: total time spent, only when stated as a duration or a time range ("3 hours", "2-5pm",
"1.5 hrs"). A points number is not a time: ignore it. Leave empty when no time is stated.

activity_quote and time_quote: copy the member's own words that name the role and state the time,
exactly as written. Leave them empty when the message does not say. Roo drops any activity or time
whose quote is missing from the message.

When an earlier exchange is given, return the whole claim as it stands after the latest reply.

Activities (id: label):
{activities}"""


async def read_claim(settings, text: str, catalogue: dict, *, pending: Optional[dict] = None) -> Optional[ClaimReading]:
    """One bounded structured call. Returns None on any failure so Roo can still ask."""
    from .llm import get_llm_client

    labels = activity_labels(catalogue)
    activities = "\n".join(f"{key}: {label}" for key, label in labels.items())
    messages = [{"role": "system", "content": SYSTEM_PROMPT.format(activities=activities)}]
    if pending:
        messages.append({"role": "user", "content": "Claim so far: " + json.dumps(_summary(pending, labels))})
        messages.append({"role": "user", "content": "Latest reply: " + text[:1000]})
    else:
        messages.append({"role": "user", "content": text[:1000]})
    timeout = float(getattr(settings, "ROO_POINTS_CLAIM_TIMEOUT_SECONDS", 4.0) or 4.0)
    model = (getattr(settings, "ROO_POINTS_CLAIM_MODEL", "") or "").strip()
    if not model:
        if getattr(settings, "ROUTER_PROVIDER", "openai").strip().lower() == "openai":
            model = getattr(settings, "ROUTER_MODEL", None)
        else:
            model = "gpt-6.2-sol"
    started = time.monotonic()
    try:
        client = get_llm_client("openai")
        async with asyncio.timeout(timeout):
            reading = await client.responses_parse(
                messages, ClaimReading, model=model, reasoning_effort="low",
                timeout=timeout, max_retries=0, max_output_tokens=400, store=False,
            )
        if not isinstance(reading, ClaimReading):
            reading = ClaimReading.model_validate(reading)
    except Exception as exc:  # The question flow still works without the model.
        logger.warning("POINTS_CLAIM_READ_FAILED error_type=%s", exc.__class__.__name__)
        return None
    logger.info(
        "POINTS_CLAIM_READ kind=%s activities=%d minutes=%s ms=%d",
        reading.kind, len(reading.action_ids), bool(reading.minutes), (time.monotonic() - started) * 1000,
    )
    return reading


def _summary(state: dict, labels: dict) -> dict:
    return {
        "event": state.get("event", ""),
        "activities": [labels.get(a, a) for a in state.get("action_ids", [])],
        "action_ids": state.get("action_ids", []),
        "minutes": state.get("minutes"),
        "note": state.get("note", ""),
    }


GENERIC_HELP = re.compile(
    r"^(?:(?:i\s+)?(?:was\s+)?(?:help(?:ed|ing)?|volunteer(?:ed|ing)?|work(?:ed|ing)?)"
    r"(?:\s+(?:out|at|with|on|for))*(?:\s+(?:an?|the))?(?:\s+(?:event|meetup|hackathon))?)$"
)


TIME_WORDS = re.compile(
    r"\d\s*(?:h|hr|hrs|m|min|mins|am|pm)\b"
    r"|\b(?:hours?|hrs?|minutes?|mins?|half\s+(?:an\s+)?hour|all\s+day|half\s+(?:a\s+)?day|morning|afternoon|evening|night)\b"
)


def _quoted(quote: str, text: Optional[str]) -> bool:
    """True when the model's quote is really in the member's words (always true without text)."""
    if text is None:
        return True
    quote = " ".join(str(quote or "").lower().split()).strip(" .,!?\"'")
    return bool(quote) and quote in " ".join(text.lower().split())


def merge(state: dict, reading: Optional[ClaimReading], catalogue: dict, *, text: Optional[str] = None) -> dict:
    """Keep only values that fit the catalogue and that the member actually said."""
    state = dict(state)
    if reading is None:
        return state
    labels = activity_labels(catalogue)
    actions = sorted({a for a in reading.action_ids if a in labels})
    activity_quote = " ".join(reading.activity_quote.lower().split())
    if actions and (not _quoted(activity_quote, text) or (text is not None and GENERIC_HELP.match(activity_quote))):
        actions = []
    note = " ".join(reading.note.split())[:500]
    if actions == ["other"] and not note and not state.get("note"):
        actions = []
    if actions:
        state["action_ids"] = actions
    if note:
        state["note"] = note
    event = " ".join(reading.event.split())[:120]
    if event:
        state["event"] = event
    if (reading.minutes and 0 < reading.minutes <= MAX_MINUTES and _quoted(reading.time_quote, text)
            and (text is None or TIME_WORDS.search(reading.time_quote.lower()))):
        state["minutes"] = int(reading.minutes)
    likely = [a for a in dict.fromkeys(reading.likely_action_ids) if a in labels and a != "other"]
    if likely:
        state["likely"] = likely[:MAX_ACTIVITY_CHOICES]
    return state


def missing(state: dict) -> list[str]:
    need = []
    actions = state.get("action_ids") or []
    if not actions or ("other" in actions and not state.get("note")):
        need.append("activity")
    if not state.get("minutes"):
        need.append("time")
    return need


def activity_choices(state: dict, catalogue: dict) -> list[str]:
    labels = activity_labels(catalogue)
    picks = [a for a in state.get("likely") or [] if a in labels]
    defaults = EVENT_DEFAULTS if state.get("event") or not catalogue.get("quick_actions") else catalogue["quick_actions"]
    for action in defaults:
        if len(picks) >= MAX_ACTIVITY_CHOICES:
            break
        if action in labels and action not in picks and action != "other":
            picks.append(action)
    return picks[:MAX_ACTIVITY_CHOICES]


# ---------------------------------------------------------------- state

class PointsClaimStore:
    """One open claim per member per Slack thread, plus reply de-duplication."""

    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path)
        self._lock = threading.RLock()
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.database_path), timeout=5.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _init(self) -> None:
        if self._ready:
            return
        with self._lock, self._connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS points_claims (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    team_id TEXT NOT NULL, channel_id TEXT NOT NULL, thread_ts TEXT NOT NULL,
                    owner_user_id TEXT NOT NULL, status TEXT NOT NULL, state TEXT NOT NULL,
                    prompt_ts TEXT, request_id INTEGER, version INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL, expires_at REAL NOT NULL,
                    UNIQUE (team_id, channel_id, thread_ts, owner_user_id))"""
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS points_claim_replies (message_ts TEXT PRIMARY KEY, created_at REAL NOT NULL)"
            )
            self._ready = True

    @staticmethod
    def _row(row) -> Optional[dict]:
        if row is None:
            return None
        record = dict(row)
        record["state"] = json.loads(record["state"])
        return record

    def start(self, *, team_id, channel_id, thread_ts, owner_user_id, state) -> dict:
        self._init()
        now = time.time()
        with self._lock, self._connect() as db:
            # Filed claims stay findable so a Points Admin can approve the message later.
            db.execute(
                "DELETE FROM points_claims WHERE (status != 'submitted' AND expires_at < ?) OR expires_at < ?",
                (now - 24 * 3600, now - KEEP_SUBMITTED_SECONDS),
            )
            db.execute("DELETE FROM points_claim_replies WHERE created_at < ?", (now - 24 * 3600,))
            db.execute(
                """INSERT INTO points_claims
                   (team_id, channel_id, thread_ts, owner_user_id, status, state, updated_at, expires_at)
                   VALUES (?, ?, ?, ?, 'asking', ?, ?, ?)
                   ON CONFLICT (team_id, channel_id, thread_ts, owner_user_id) DO UPDATE SET
                   status='asking', state=excluded.state, prompt_ts=NULL, request_id=NULL,
                   version=points_claims.version + 1, updated_at=excluded.updated_at,
                   expires_at=excluded.expires_at""",
                (team_id, channel_id, thread_ts, owner_user_id, json.dumps(state), now, now + CLAIM_TTL_SECONDS),
            )
            return self._row(db.execute(
                "SELECT * FROM points_claims WHERE team_id=? AND channel_id=? AND thread_ts=? AND owner_user_id=?",
                (team_id, channel_id, thread_ts, owner_user_id),
            ).fetchone())

    def get(self, claim_id: int) -> Optional[dict]:
        self._init()
        with self._connect() as db:
            return self._row(db.execute("SELECT * FROM points_claims WHERE id=?", (claim_id,)).fetchone())

    def find(self, *, team_id, channel_id, thread_ts, owner_user_id) -> Optional[dict]:
        self._init()
        with self._connect() as db:
            return self._row(db.execute(
                """SELECT * FROM points_claims WHERE team_id=? AND channel_id=? AND thread_ts=?
                   AND owner_user_id=? AND expires_at >= ? AND status IN ('asking', 'submitted')""",
                (team_id, channel_id, thread_ts, owner_user_id, time.time()),
            ).fetchone())

    def find_submitted_message(self, *, channel_id: str, message_ts: str) -> Optional[dict]:
        """The filed (or approved) claim whose 'Done!' message this is, however old."""
        self._init()
        with self._connect() as db:
            return self._row(db.execute(
                """SELECT * FROM points_claims WHERE channel_id=? AND prompt_ts=?
                   AND status IN ('submitted', 'approved') AND request_id IS NOT NULL""",
                (channel_id, message_ts),
            ).fetchone())

    def save(self, claim: dict, **changes) -> Optional[dict]:
        """Compare-and-set on version so two clicks cannot both move the same claim."""
        self._init()
        fields = {"state": claim["state"], **changes}
        fields["state"] = json.dumps(fields["state"])
        assignments = ", ".join(f"{name}=?" for name in fields)
        with self._lock, self._connect() as db:
            cursor = db.execute(
                f"UPDATE points_claims SET {assignments}, version=version + 1, updated_at=? "
                "WHERE id=? AND version=?",
                (*fields.values(), time.time(), claim["id"], claim["version"]),
            )
            if cursor.rowcount != 1:
                return None
            return self._row(db.execute("SELECT * FROM points_claims WHERE id=?", (claim["id"],)).fetchone())

    def first_reply(self, message_ts: str) -> bool:
        self._init()
        with self._lock, self._connect() as db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO points_claim_replies (message_ts, created_at) VALUES (?, ?)",
                (message_ts, time.time()),
            )
            return cursor.rowcount == 1


@lru_cache(maxsize=4)
def get_store(database_path: str) -> PointsClaimStore:
    return PointsClaimStore(database_path)


def _store(settings) -> PointsClaimStore:
    return get_store(str(settings.SLACK_RECEIPTS_DB_PATH))


# ---------------------------------------------------------------- messages

def _button(action_id: str, label: str, claim_id: int, value: str) -> dict:
    return {
        "type": "button", "action_id": action_id,
        "text": {"type": "plain_text", "text": label[:75]},
        "value": json.dumps({"c": claim_id, "v": value}, separators=(",", ":")),
    }


def render_question(claim: dict, catalogue: dict) -> tuple[str, list[dict]]:
    state, claim_id = claim["state"], claim["id"]
    labels = activity_labels(catalogue)
    need = missing(state)
    at = f" at {state['event']}" if state.get("event") else ""
    awaiting = state.get("awaiting")
    activity = ", ".join(labels.get(a, a) for a in state.get("action_ids", []) if a != "other") or state.get("note", "")
    if awaiting == "note":
        question = f"What did you do{at}? Reply here with @Roo and a few words."
    elif awaiting == "time":
        question = "How long was it? Reply here with @Roo and the time, like `@Roo 2h 30m`."
    elif need == ["activity", "time"]:
        question = (f"Thanks! {state['event']}, got it. What did you do there, and for how long?"
                    if state.get("event") else "Thanks! What did you do, and for how long?")
    elif need == ["activity"]:
        question = f"Thanks! What did you do{at}?"
    else:
        question = f"Thanks! {activity}{at}. How long were you on it?"
    blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": question}}]
    lines = [question]
    if "activity" in need and awaiting != "note":
        choices = activity_choices(state, catalogue)
        buttons = [_button(f"{ACTIVITY_ACTION}{i}", labels[a], claim_id, a) for i, a in enumerate(choices)]
        buttons.append(_button(f"{ACTIVITY_ACTION}{len(choices)}", "Something else", claim_id, "other"))
        blocks.append({"type": "actions", "block_id": "points_claim_activity", "elements": buttons})
        lines.append("What: " + " / ".join(labels[a] for a in choices) + " / Something else")
    elif activity:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"✓ {activity}"}]})
    if "time" in need and awaiting != "time":
        buttons = [
            _button(f"{TIME_ACTION}{i}", label, claim_id, value)
            for i, (value, label) in enumerate(duration_choices(catalogue)[:10])
        ]
        blocks.append({"type": "actions", "block_id": "points_claim_time", "elements": buttons})
        lines.append("How long: " + " / ".join(label for _, label in duration_choices(catalogue)))
    elif state.get("minutes"):
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"✓ {duration_text(state['minutes'])}"}]})
    if not awaiting:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": (
            "Tap your answers, or reply here with @Roo, like `@Roo door, 3 hours`. "
            "Volunteer time earns 1 Roo per 10 minutes."
        )}]})
    return "\n".join(lines), blocks


def render_done(state: dict, catalogue: dict, row: dict, *, corrected: bool = False) -> str:
    labels = activity_labels(catalogue)
    what = ", ".join(labels.get(a, a) for a in state["action_ids"] if a != "other")
    if "other" in state["action_ids"]:
        what = ", ".join(filter(None, [what, state.get("note", "")]))
    at = f" at {state['event']}" if state.get("event") else ""
    lead = "Updated" if corrected else "Done"
    return (
        f"{lead}! I've asked for *{row.get('roo') or roo_text(state['minutes'])} Roo* for "
        f"{what}{at}, {duration_text(state['minutes'])}. A Points Admin can approve it with a ✅. "
        "Got something wrong? Reply here with @Roo and tell me what to change."
    )


def _post_or_update(channel: str, thread_ts: str, prompt_ts: Optional[str], text: str, blocks: Optional[list]) -> str:
    from .slack_client import get_slack_client

    slack = get_slack_client()
    if prompt_ts:
        try:
            slack.chat_update(channel=channel, ts=prompt_ts, text=text, blocks=blocks or [])
            return prompt_ts
        except SlackApiError as exc:
            if exc.response.get("error") not in {"message_not_found", "cant_update_message"}:
                raise
    response = slack.chat_postMessage(channel=channel, thread_ts=thread_ts, text=text, blocks=blocks or None)
    return response["ts"]


def _done_blocks(text: str) -> list[dict]:
    return [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]


# ---------------------------------------------------------------- flow

def submission_key(claim: dict) -> str:
    material = json.dumps(
        {k: claim["state"].get(k) for k in ("action_ids", "minutes", "note", "event")}, sort_keys=True,
    )
    return str(uuid5(NAMESPACE_URL, f"roo-points-claim:{claim['id']}:{material}"))


async def advance(settings, claim: dict, catalogue: dict) -> dict:
    """Ask the next question, or file the request when the claim is complete."""
    store = _store(settings)
    channel, thread_ts = claim["channel_id"], claim["thread_ts"]
    state = claim["state"]
    if missing(state) or state.get("awaiting"):
        text, blocks = render_question(claim, catalogue)
        prompt_ts = await asyncio.to_thread(_post_or_update, channel, thread_ts, claim.get("prompt_ts"), text, blocks)
        return store.save(claim, prompt_ts=prompt_ts) or claim

    corrected = claim["status"] == "submitted" and claim.get("request_id")
    try:
        if corrected:
            await manual_time.backend(
                settings, "withdraw", actor=claim["owner_user_id"], request_id=int(claim["request_id"]),
            )
        row = await manual_time.backend(
            settings, "request", actor=claim["owner_user_id"], submission_key=submission_key(claim),
            catalog_version=catalogue["version"], action_ids=state["action_ids"],
            volunteer_minutes=int(state["minutes"]), note=state.get("note", ""),
            event=state.get("event", ""), source="mention",
        )
    except httpx.HTTPError as exc:
        reason = "I couldn't send that to the Points Admins just now. Reply here with @Roo to try again."
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500:
            try:
                error = str(exc.response.json().get("error") or "try again shortly").rstrip(".")
                reason = f"I couldn't send that: {error}."
            except ValueError:
                pass
        logger.warning("POINTS_CLAIM_SUBMIT_FAILED error_type=%s", exc.__class__.__name__)
        prompt_ts = await asyncio.to_thread(
            _post_or_update, channel, thread_ts, claim.get("prompt_ts"), reason, _done_blocks(reason),
        )
        return store.save(claim, prompt_ts=prompt_ts) or claim
    text = render_done(state, catalogue, row, corrected=bool(corrected))
    prompt_ts = await asyncio.to_thread(_post_or_update, channel, thread_ts, claim.get("prompt_ts"), text, _done_blocks(text))
    logger.info("POINTS_CLAIM_SUBMITTED request_id=%s corrected=%s", row.get("id"), bool(corrected))
    return store.save(
        claim, status="submitted", request_id=row.get("id"), prompt_ts=prompt_ts,
        expires_at=time.time() + CLAIM_TTL_SECONDS,
    ) or claim


UNLINKED_ERROR = "Link an active MLAI account to Slack first."


async def _linked(settings, user_id: str) -> bool:
    """False only when the backend says this Slack member has no active MLAI account."""
    try:
        await manual_time.backend(settings, "check-admin", actor=user_id)
    except httpx.HTTPStatusError as exc:
        try:
            error = exc.response.json().get("error")
        except ValueError:
            error = None
        return error != UNLINKED_ERROR
    except httpx.HTTPError:
        return True
    return True


async def start_claim(settings, *, text: str, user_id: str, channel_id: str, thread_ts: str) -> Optional[dict]:
    """Entry from the request_points action. None hands the message back to the older request flow."""
    if not claims_enabled(settings) or not channel_id or channel_id.startswith("D") or not thread_ts:
        return None
    try:
        catalogue = await load_catalogue(settings)
    except httpx.HTTPError:
        logger.warning("POINTS_CLAIM_CATALOGUE_UNAVAILABLE")
        return None
    started = time.monotonic()
    reading, linked = await asyncio.gather(read_claim(settings, _plain(text), catalogue), _linked(settings, user_id))
    if not linked:
        # Volunteer time needs a linked MLAI account; the older request flow does not.
        logger.info("POINTS_CLAIM_HANDED_BACK kind=unlinked_member")
        return None
    if reading is not None and reading.kind != "volunteer_time":
        logger.info("POINTS_CLAIM_HANDED_BACK kind=%s", reading.kind)
        return None
    store = _store(settings)
    claim = store.start(
        team_id=settings.ROO_MANUAL_TIME_SLACK_WORKSPACE_ID, channel_id=channel_id, thread_ts=thread_ts,
        owner_user_id=user_id, state=merge({}, reading, catalogue, text=_plain(text)),
    )
    claim = await advance(settings, claim, catalogue)
    logger.info(
        "POINTS_CLAIM_FIRST_REPLY status=%s asked=%s ms=%d",
        claim["status"], ",".join(missing(claim["state"])) or "-", (time.monotonic() - started) * 1000,
    )
    return {"message": "", "suppress_post": True, "data": {"action": "points_claim", "status": claim["status"]}}


def _plain(text: str) -> str:
    return " ".join(re.sub(r"<@[A-Z0-9]+(?:\|[^>]*)?>", " ", str(text or "")).split())


async def handle_thread_reply(settings, event: dict, *, team_id: str) -> bool:
    """Take the owner's reply in a thread with an open claim. False leaves the message to normal routing."""
    channel = str(event.get("channel") or "")
    thread_ts = str(event.get("thread_ts") or "")
    owner = str(event.get("user") or "")
    message_ts = str(event.get("ts") or "")
    if (
        not claims_enabled(settings) or not channel or channel.startswith("D") or not thread_ts
        or not owner or not message_ts or thread_ts == message_ts
        or (team_id or settings.ROO_MANUAL_TIME_SLACK_WORKSPACE_ID) != settings.ROO_MANUAL_TIME_SLACK_WORKSPACE_ID
    ):
        return False
    store = _store(settings)
    claim = await asyncio.to_thread(
        store.find, team_id=settings.ROO_MANUAL_TIME_SLACK_WORKSPACE_ID, channel_id=channel,
        thread_ts=thread_ts, owner_user_id=owner,
    )
    if claim is None:
        return False
    text = _plain(event.get("text"))
    if not text:
        return False
    if not await asyncio.to_thread(store.first_reply, message_ts):
        return True  # Slack sends a tagged reply as both a mention and a message.
    catalogue = await load_catalogue(settings)
    if CANCEL_PATTERN.match(text):
        await _cancel(settings, claim)
        return True
    state = dict(claim["state"])
    awaiting = state.pop("awaiting", None)
    if awaiting == "note":
        state.update(action_ids=["other"], note=text[:500])
    elif awaiting == "time" and parse_duration(text):
        state["minutes"] = parse_duration(text)
    else:
        updated = merge(state, await read_claim(settings, text, catalogue, pending=state), catalogue, text=text)
        if awaiting == "time" and not updated.get("minutes"):
            updated["awaiting"] = "time"
        if claim["status"] == "submitted" and _same(updated, claim["state"]):
            return False  # A thank-you or a question: let Roo answer normally.
        state = updated
    claim = store.save(claim, state=state)
    if claim is None:
        return True
    await advance(settings, claim, catalogue)
    return True


def _same(a: dict, b: dict) -> bool:
    keys = ("action_ids", "minutes", "note", "event")
    return all(a.get(k) == b.get(k) for k in keys)


async def _cancel(settings, claim: dict) -> None:
    text = "No worries, I've cancelled that points request."
    if claim["status"] == "submitted" and claim.get("request_id"):
        try:
            await manual_time.backend(
                settings, "withdraw", actor=claim["owner_user_id"], request_id=int(claim["request_id"]),
            )
        except httpx.HTTPStatusError as exc:
            text = ("That request has already been reviewed, so I can't cancel it."
                    if exc.response.status_code == 409 else "I couldn't cancel that just now. Try again shortly.")
        except httpx.HTTPError:
            text = "I couldn't cancel that just now. Try again shortly."
    await asyncio.to_thread(
        _post_or_update, claim["channel_id"], claim["thread_ts"], claim.get("prompt_ts"), text, _done_blocks(text),
    )
    if not text.startswith("No worries"):
        return
    _store(settings).save(claim, status="cancelled")


def _ephemeral(text: str) -> dict:
    return {"response_type": "ephemeral", "replace_original": False, "text": text}


async def handle_action(settings, payload: dict) -> dict:
    """A tapped button, from Slack or forwarded by MLAI Chat with the member's own Slack identity."""
    if not claims_enabled(settings):
        return _ephemeral("Points claims are switched off right now.")
    action = (payload.get("actions") or [{}])[0]
    action_id = str(action.get("action_id") or "")
    try:
        value = json.loads(str(action.get("value") or ""))
        claim_id, choice = int(value["c"]), str(value["v"])
    except (ValueError, KeyError, TypeError):
        return _ephemeral("That choice isn't valid any more. Ask Roo again.")
    store = _store(settings)
    claim = await asyncio.to_thread(store.get, claim_id)
    actor = str((payload.get("user") or {}).get("id") or "")
    team = str((payload.get("team") or {}).get("id") or "")
    if claim is None or team != claim["team_id"]:
        return _ephemeral("That claim has expired. Tag @Roo again to start a new one.")
    if actor != claim["owner_user_id"]:
        return _ephemeral("Only the person claiming these points can answer this one.")
    if claim["status"] != "asking" or claim["expires_at"] < time.time():
        return _ephemeral("That claim has already been sent or has expired.")
    catalogue = await load_catalogue(settings)
    state = dict(claim["state"])
    kind = "note" if action_id.startswith(ACTIVITY_ACTION) else "time"
    if state.get("awaiting") == kind:
        state.pop("awaiting")
    if action_id.startswith(ACTIVITY_ACTION):
        if choice == "other":
            state["awaiting"] = "note"
        elif choice in activity_labels(catalogue):
            state["action_ids"] = [choice]
        else:
            return _ephemeral("That choice isn't valid any more. Ask Roo again.")
    elif action_id.startswith(TIME_ACTION):
        if choice == "other":
            state["awaiting"] = "time"
        elif choice.isdigit() and 0 < int(choice) <= MAX_MINUTES:
            state["minutes"] = int(choice)
        else:
            return _ephemeral("That choice isn't valid any more. Ask Roo again.")
    else:
        return _ephemeral("That choice isn't valid any more. Ask Roo again.")
    saved = store.save(claim, state=state)
    if saved is None:
        return _ephemeral("Roo is already handling another answer. Give it a second.")
    await advance(settings, saved, catalogue)
    return {}


# ---------------------------------------------------------------- approval

async def approve_reaction(settings, event: dict) -> bool:
    """A ✅ on Roo's 'Done!' message. True when the message is a filed claim, whatever the outcome."""
    item = event.get("item") or {}
    channel, message_ts, admin = item.get("channel"), item.get("ts"), event.get("user")
    if not claims_enabled(settings) or not channel or not message_ts or not admin:
        return False
    store = _store(settings)
    claim = await asyncio.to_thread(store.find_submitted_message, channel_id=channel, message_ts=message_ts)
    if claim is None:
        return False
    if claim["status"] == "approved":
        return True
    try:
        row = await manual_time.backend(
            settings, "approve", actor=admin, request_id=int(claim["request_id"]), claim_message=True,
        )
    except httpx.HTTPStatusError as exc:
        # 403: not a Points Admin. 404/409: withdrawn or already reviewed. A stray tick stays quiet.
        logger.info("POINTS_CLAIM_APPROVE_REFUSED status=%s", exc.response.status_code)
        return True
    except httpx.HTTPError as exc:
        logger.warning("POINTS_CLAIM_APPROVE_FAILED error_type=%s", exc.__class__.__name__)
        return True
    if row.get("status") != "approved":
        return True
    if store.save(claim, status="approved") is None:
        return True  # Another tick got there first.
    roo = row.get("roo")
    amount = f"*{roo} Roo* " if roo else ""
    text = f"Approved by <@{admin}> ✅ {amount}is in your balance, <@{claim['owner_user_id']}>. Thanks for helping out!"
    from .slack_client import get_slack_client

    await asyncio.to_thread(
        get_slack_client().chat_postMessage, channel=channel, thread_ts=claim["thread_ts"], text=text,
    )
    logger.info("POINTS_CLAIM_APPROVED request_id=%s", claim["request_id"])
    return True
