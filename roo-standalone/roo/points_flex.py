"""Explicit, replay-safe consent and ownership for Roo Points flex posts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional
from uuid import UUID, uuid4


POINTS_FLEX_ACTION_ID = "points_flex_confirm"
POINTS_FLEX_DELETE_ACTION_ID = "points_flex_delete_confirm"
POINTS_FLEX_CONFIRMATION_TTL_SECONDS = 10 * 60
POINTS_FLEX_PROCESSING_LEASE_SECONDS = 30

_SIGNING_CONTEXT = b"roo-points-flex-v1"
_DELETE_SIGNING_CONTEXT = b"roo-points-flex-delete-v1"
_SLACK_USER_ID = re.compile(r"^[UW][A-Z0-9]+$")
_SLACK_CHANNEL_ID = re.compile(r"^[CG][A-Z0-9]+$")
_SLACK_ACTION_CHANNEL_ID = re.compile(r"^[CDG][A-Z0-9]+$")
_SLACK_MESSAGE_TS = re.compile(r"^\d{1,16}\.\d{1,16}$")


class PointsFlexTokenError(ValueError):
    """Raised when a flex confirmation token cannot be trusted."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class PointsFlexConfirmation:
    request_id: str
    slack_user_id: str
    channel_id: str
    issued_at: int
    expires_at: int
    thread_ts: Optional[str] = None


@dataclass(frozen=True)
class PointsFlexDeletion:
    request_id: str
    slack_user_id: str
    channel_id: str
    issued_at: int
    expires_at: int
    interaction_channel_id: str


def _urlsafe_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _urlsafe_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    try:
        return base64.b64decode(
            value + padding,
            altchars=b"-_",
            validate=True,
        )
    except (ValueError, TypeError) as exc:
        raise PointsFlexTokenError("invalid_token") from exc


def _signing_key(signing_secret: str, *, context: bytes = _SIGNING_CONTEXT) -> bytes:
    secret = str(signing_secret or "").encode("utf-8")
    if not secret:
        raise PointsFlexTokenError("signing_unavailable")
    return hmac.new(secret, context, hashlib.sha256).digest()


def issue_points_flex_confirmation(
    *,
    signing_secret: str,
    slack_user_id: str,
    channel_id: str,
    thread_ts: Optional[str] = None,
    now: Optional[float] = None,
    ttl_seconds: int = POINTS_FLEX_CONFIRMATION_TTL_SECONDS,
) -> tuple[str, PointsFlexConfirmation]:
    """Create a signed button value bound to one member and one channel."""

    cleaned_user_id = str(slack_user_id or "").strip()
    cleaned_channel_id = str(channel_id or "").strip()
    if not _SLACK_USER_ID.fullmatch(cleaned_user_id):
        raise PointsFlexTokenError("invalid_user")
    if not _SLACK_CHANNEL_ID.fullmatch(cleaned_channel_id):
        raise PointsFlexTokenError("invalid_channel")
    cleaned_thread_ts = str(thread_ts or "").strip() or None
    if cleaned_thread_ts is not None and not _SLACK_MESSAGE_TS.fullmatch(cleaned_thread_ts):
        raise PointsFlexTokenError("invalid_thread")
    if not 1 <= int(ttl_seconds) <= POINTS_FLEX_CONFIRMATION_TTL_SECONDS:
        raise PointsFlexTokenError("invalid_expiry")

    issued_at = int(time.time() if now is None else now)
    confirmation = PointsFlexConfirmation(
        request_id=str(uuid4()),
        slack_user_id=cleaned_user_id,
        channel_id=cleaned_channel_id,
        issued_at=issued_at,
        expires_at=issued_at + int(ttl_seconds),
        thread_ts=cleaned_thread_ts,
    )
    payload = {
        "c": confirmation.channel_id,
        "exp": confirmation.expires_at,
        "iat": confirmation.issued_at,
        "rid": confirmation.request_id,
        "u": confirmation.slack_user_id,
        "v": 2,
    }
    if confirmation.thread_ts:
        payload["t"] = confirmation.thread_ts
    encoded_payload = _urlsafe_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(
        _signing_key(signing_secret),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_urlsafe_encode(signature)}", confirmation


def verify_points_flex_confirmation(
    token: str,
    *,
    signing_secret: str,
    now: Optional[float] = None,
) -> PointsFlexConfirmation:
    """Verify and decode a flex confirmation token without trusting its fields."""

    try:
        encoded_payload, encoded_signature = str(token or "").split(".", 1)
    except ValueError as exc:
        raise PointsFlexTokenError("invalid_token") from exc
    if not encoded_payload or not encoded_signature:
        raise PointsFlexTokenError("invalid_token")

    actual_signature = _urlsafe_decode(encoded_signature)
    expected_signature = hmac.new(
        _signing_key(signing_secret),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(actual_signature, expected_signature):
        raise PointsFlexTokenError("invalid_token")

    try:
        payload = json.loads(_urlsafe_decode(encoded_payload).decode("utf-8"))
        request_id = str(UUID(str(payload["rid"])))
        slack_user_id = str(payload["u"])
        channel_id = str(payload["c"])
        issued_at = int(payload["iat"])
        expires_at = int(payload["exp"])
        version = int(payload["v"])
        thread_ts = str(payload.get("t") or "").strip() or None
    except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PointsFlexTokenError("invalid_token") from exc

    if version not in {1, 2}:
        raise PointsFlexTokenError("invalid_token")
    if not _SLACK_USER_ID.fullmatch(slack_user_id):
        raise PointsFlexTokenError("invalid_token")
    if not _SLACK_CHANNEL_ID.fullmatch(channel_id):
        raise PointsFlexTokenError("invalid_token")
    if thread_ts is not None and not _SLACK_MESSAGE_TS.fullmatch(thread_ts):
        raise PointsFlexTokenError("invalid_token")
    if version == 1 and thread_ts is not None:
        raise PointsFlexTokenError("invalid_token")
    if not 1 <= expires_at - issued_at <= POINTS_FLEX_CONFIRMATION_TTL_SECONDS:
        raise PointsFlexTokenError("invalid_token")

    current_time = int(time.time() if now is None else now)
    if issued_at > current_time + 30:
        raise PointsFlexTokenError("invalid_token")
    if current_time >= expires_at:
        raise PointsFlexTokenError("expired_token")

    return PointsFlexConfirmation(
        request_id=request_id,
        slack_user_id=slack_user_id,
        channel_id=channel_id,
        issued_at=issued_at,
        expires_at=expires_at,
        thread_ts=thread_ts,
    )


def issue_points_flex_deletion(
    *,
    signing_secret: str,
    request_id: str,
    slack_user_id: str,
    channel_id: str,
    interaction_channel_id: Optional[str] = None,
    now: Optional[float] = None,
    ttl_seconds: int = POINTS_FLEX_CONFIRMATION_TTL_SECONDS,
) -> str:
    """Create a signed delete action for one stored flex owned by one member."""

    try:
        cleaned_request_id = str(UUID(str(request_id)))
    except (TypeError, ValueError) as exc:
        raise PointsFlexTokenError("invalid_request") from exc
    cleaned_user_id = str(slack_user_id or "").strip()
    cleaned_channel_id = str(channel_id or "").strip()
    if not _SLACK_USER_ID.fullmatch(cleaned_user_id):
        raise PointsFlexTokenError("invalid_user")
    if not _SLACK_CHANNEL_ID.fullmatch(cleaned_channel_id):
        raise PointsFlexTokenError("invalid_channel")
    cleaned_interaction_channel_id = str(
        interaction_channel_id or cleaned_channel_id
    ).strip()
    if not _SLACK_ACTION_CHANNEL_ID.fullmatch(cleaned_interaction_channel_id):
        raise PointsFlexTokenError("invalid_channel")
    if not 1 <= int(ttl_seconds) <= POINTS_FLEX_CONFIRMATION_TTL_SECONDS:
        raise PointsFlexTokenError("invalid_expiry")

    issued_at = int(time.time() if now is None else now)
    payload = {
        "a": cleaned_interaction_channel_id,
        "c": cleaned_channel_id,
        "exp": issued_at + int(ttl_seconds),
        "iat": issued_at,
        "rid": cleaned_request_id,
        "u": cleaned_user_id,
        "v": 2,
    }
    encoded_payload = _urlsafe_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(
        _signing_key(signing_secret, context=_DELETE_SIGNING_CONTEXT),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_urlsafe_encode(signature)}"


def verify_points_flex_deletion(
    token: str,
    *,
    signing_secret: str,
    now: Optional[float] = None,
) -> PointsFlexDeletion:
    """Verify a delete action without accepting a channel or message timestamp."""

    try:
        encoded_payload, encoded_signature = str(token or "").split(".", 1)
    except ValueError as exc:
        raise PointsFlexTokenError("invalid_token") from exc
    if not encoded_payload or not encoded_signature:
        raise PointsFlexTokenError("invalid_token")

    actual_signature = _urlsafe_decode(encoded_signature)
    expected_signature = hmac.new(
        _signing_key(signing_secret, context=_DELETE_SIGNING_CONTEXT),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(actual_signature, expected_signature):
        raise PointsFlexTokenError("invalid_token")

    try:
        payload = json.loads(_urlsafe_decode(encoded_payload).decode("utf-8"))
        version = int(payload["v"])
        expected_fields = (
            {"c", "exp", "iat", "rid", "u", "v"}
            if version == 1
            else {"a", "c", "exp", "iat", "rid", "u", "v"}
        )
        if set(payload) != expected_fields:
            raise ValueError("unexpected token fields")
        channel_id = str(payload["c"])
        deletion = PointsFlexDeletion(
            request_id=str(UUID(str(payload["rid"]))),
            slack_user_id=str(payload["u"]),
            channel_id=channel_id,
            issued_at=int(payload["iat"]),
            expires_at=int(payload["exp"]),
            interaction_channel_id=(
                channel_id if version == 1 else str(payload["a"])
            ),
        )
    except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PointsFlexTokenError("invalid_token") from exc

    if version not in {1, 2}:
        raise PointsFlexTokenError("invalid_token")
    if not _SLACK_USER_ID.fullmatch(deletion.slack_user_id):
        raise PointsFlexTokenError("invalid_token")
    if not _SLACK_CHANNEL_ID.fullmatch(deletion.channel_id):
        raise PointsFlexTokenError("invalid_token")
    if not _SLACK_ACTION_CHANNEL_ID.fullmatch(deletion.interaction_channel_id):
        raise PointsFlexTokenError("invalid_token")
    if not 1 <= deletion.expires_at - deletion.issued_at <= POINTS_FLEX_CONFIRMATION_TTL_SECONDS:
        raise PointsFlexTokenError("invalid_token")

    current_time = int(time.time() if now is None else now)
    if deletion.issued_at > current_time + 30:
        raise PointsFlexTokenError("invalid_token")
    if current_time >= deletion.expires_at:
        raise PointsFlexTokenError("expired_token")
    return deletion


def parse_lifetime_earned(payload: dict[str, Any]) -> int:
    """Return a trusted non-negative integer from the backend balance payload."""

    value = payload.get("lifetime_earned")
    if isinstance(value, bool):
        raise ValueError("invalid lifetime_earned")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid lifetime_earned") from exc
    if parsed < 0 or str(value).strip() not in {str(parsed), f"+{parsed}"}:
        raise ValueError("invalid lifetime_earned")
    return parsed


def build_points_flex_preview_blocks(*, lifetime_earned: int, token: str) -> list[dict[str, Any]]:
    """Build the private confirmation card shown before any public post."""

    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "Share your contribution total in this thread?\n\n"
                    f"You have earned *{lifetime_earned} Roo Points* through MLAI contributions."
                ),
            },
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": (
                        "Only your lifetime-earned total will be shared. "
                        "Your balance, purchases, spending, and history stay private. "
                        "This confirmation expires in 10 minutes."
                    ),
                }
            ],
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "action_id": POINTS_FLEX_ACTION_ID,
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "Share in thread"},
                    "value": token,
                }
            ],
        },
    ]


def format_points_flex_public_message(*, slack_user_id: str, lifetime_earned: int) -> str:
    return (
        f"<@{slack_user_id}> has earned *{lifetime_earned} Roo Points* "
        "through MLAI contributions."
    )


def build_points_flex_delete_blocks(
    *,
    records: list[dict[str, Any]],
    tokens: dict[str, str],
    include_channel: bool = False,
) -> list[dict[str, Any]]:
    """Build a private, exact-record delete confirmation or selector."""

    if not records:
        return []
    heading = (
        "Delete your Roo Points flex?"
        if len(records) == 1
        else "Choose the Roo Points flex to delete:"
    )
    blocks: list[dict[str, Any]] = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": heading},
        }
    ]
    for record in records:
        request_id = str(record["request_id"])
        shared_at = int(float(record.get("shared_at") or 0))
        when = (
            f"<!date^{shared_at}^{{date_short_pretty}} at {{time}}|your flex post>"
            if shared_at
            else "your flex post"
        )
        location_note = (
            f" in <#{record['channel_id']}>"
            + (" (thread)" if record.get("thread_ts") else "")
            if include_channel
            else (" in a thread" if record.get("thread_ts") else "")
        )
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"Flex shared {when}{location_note}",
                },
                "accessory": {
                    "type": "button",
                    "action_id": POINTS_FLEX_DELETE_ACTION_ID,
                    "style": "danger",
                    "text": {"type": "plain_text", "text": "Delete message"},
                    "value": tokens[request_id],
                    "confirm": {
                        "title": {"type": "plain_text", "text": "Delete flex?"},
                        "text": {
                            "type": "mrkdwn",
                            "text": "This removes the selected Roo Points flex from Slack.",
                        },
                        "confirm": {"type": "plain_text", "text": "Delete"},
                        "deny": {"type": "plain_text", "text": "Keep it"},
                        "style": "danger",
                    },
                },
            }
        )
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": (
                        "Only your flex messages are shown. "
                        if include_channel
                        else "Only your flex messages in this channel are shown. "
                    )
                    + "Delete buttons expire in 10 minutes.",
                }
            ],
        }
    )
    return blocks


class PointsFlexShareStore:
    """SQLite state machine preventing duplicate flex posts across workers."""

    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path)
        self._has_thread_column = False
        self._initialised = False
        self._initialise_lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            str(self.database_path),
            timeout=30,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def _initialise(self) -> None:
        if self._initialised:
            return
        with self._initialise_lock:
            if self._initialised:
                return
            with self._connect() as connection:
                # Existing installations must never be upgraded on first use.
                columns = {r["name"] for r in connection.execute("PRAGMA table_info(points_flex_shares)")}
                if columns:
                    self._has_thread_column = "thread_ts" in columns
                    self._initialised = True
                    return
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS points_flex_shares (
                        request_id TEXT PRIMARY KEY,
                        slack_user_id TEXT NOT NULL,
                        channel_id TEXT NOT NULL,
                        expires_at REAL NOT NULL,
                        status TEXT NOT NULL,
                        locked_by TEXT,
                        locked_until REAL,
                        message_ts TEXT,
                        thread_ts TEXT,
                        last_error_code TEXT,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        shared_at REAL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS points_flex_shares_expiry_idx
                    ON points_flex_shares (expires_at)
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS points_flex_shares_owner_idx
                    ON points_flex_shares (
                        slack_user_id, channel_id, status, shared_at DESC
                    )
                    """
                )
            self._has_thread_column = True
            self._initialised = True

    def _binding(self, request_id: str) -> Path:
        name = hashlib.sha256(request_id.encode("utf-8")).hexdigest()
        directory = self.database_path.with_name(self.database_path.name + ".flex-threads")
        return directory / (name + ".json")

    def _bind_thread(self, confirmation: PointsFlexConfirmation) -> None:
        # Called only for a new legacy row while its BEGIN IMMEDIATE lock is
        # held. Publish before commit. A crash can leave an orphan, never an
        # authorised post. Replays may only reuse the identical destination.
        from .community.storage import save

        path = self._binding(confirmation.request_id)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        if path.exists():
            if json.loads(path.read_text()) != confirmation.thread_ts:
                raise RuntimeError("points flex thread binding conflict")
            return
        save(path, confirmation.thread_ts)

    def _row(self, row: sqlite3.Row | None) -> Optional[dict[str, Any]]:
        if row is None:
            return None
        record = dict(row)
        if "thread_ts" not in record:
            try:
                stamp = json.loads(self._binding(record["request_id"]).read_text())
            except FileNotFoundError:
                stamp = None  # Original shares predate thread routing.
            else:
                if not isinstance(stamp, str) or not _SLACK_MESSAGE_TS.fullmatch(stamp):
                    raise RuntimeError("invalid points flex thread binding")
            record["thread_ts"] = stamp
        return record

    def claim(
        self,
        confirmation: PointsFlexConfirmation,
        *,
        owner: Optional[str] = None,
        now: Optional[float] = None,
        lease_seconds: int = POINTS_FLEX_PROCESSING_LEASE_SECONDS,
    ) -> dict[str, Any]:
        """Atomically claim a confirmation or report its existing state."""

        self._initialise()
        current_time = time.time() if now is None else float(now)
        owner = str(owner or f"roo-flex-{uuid4()}")
        locked_until = current_time + int(lease_seconds)

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            prune = """
                DELETE FROM points_flex_shares
                WHERE updated_at < ?
                  AND (
                    (status IN ('pending', 'processing') AND expires_at <= ?)
                    OR (status = 'deleted' AND updated_at < ?)
                  )
                """
            expiry = (current_time - 86400, current_time, current_time - 90 * 86400)
            if self._has_thread_column:
                connection.execute(prune, expiry)
            else:
                # Only expired or long-deleted requests may lose their binding.
                # Finish pruning before a new request can claim the same ID.
                expired = connection.execute(prune + " RETURNING request_id", expiry).fetchall()
                for old in expired:
                    self._binding(old["request_id"]).unlink(missing_ok=True)
            values = (
                confirmation.request_id, confirmation.slack_user_id, confirmation.channel_id,
                confirmation.expires_at, current_time, current_time,
            )
            if self._has_thread_column:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO points_flex_shares (
                        request_id, slack_user_id, channel_id, expires_at, status,
                        created_at, updated_at, thread_ts
                    ) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)
                    """,
                    (*values, confirmation.thread_ts),
                )
            else:
                inserted = connection.execute(
                    """
                    INSERT OR IGNORE INTO points_flex_shares (
                        request_id, slack_user_id, channel_id, expires_at, status,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    values,
                )
                if inserted.rowcount == 1 and confirmation.thread_ts:
                    self._bind_thread(confirmation)
            row = connection.execute(
                "SELECT * FROM points_flex_shares WHERE request_id = ?",
                (confirmation.request_id,),
            ).fetchone()
            if row is None:
                connection.rollback()
                raise RuntimeError("points flex share state was not created")

            stored = self._row(row)
            if (
                stored["slack_user_id"] != confirmation.slack_user_id
                or stored["channel_id"] != confirmation.channel_id
                or (stored.get("thread_ts") or None) != confirmation.thread_ts
                or int(stored["expires_at"]) != confirmation.expires_at
            ):
                connection.commit()
                return {"state": "conflict", "record": stored}
            if stored["status"] == "shared":
                connection.commit()
                return {"state": "shared", "record": stored}
            if current_time >= confirmation.expires_at:
                connection.commit()
                return {"state": "expired", "record": stored}
            # A process crash could happen after Slack accepted the public post
            # but before mark_shared persisted. Never reclaim that ambiguous
            # state: the member can start a fresh confirmation instead.
            if stored["status"] == "processing":
                connection.commit()
                return {"state": "processing", "record": stored}

            cursor = connection.execute(
                """
                UPDATE points_flex_shares
                SET status = 'processing', locked_by = ?, locked_until = ?,
                    last_error_code = NULL, updated_at = ?
                WHERE request_id = ?
                  AND status = 'pending'
                """,
                (
                    owner,
                    locked_until,
                    current_time,
                    confirmation.request_id,
                ),
            )
            if cursor.rowcount != 1:
                connection.commit()
                return {"state": "processing", "record": stored}
            claimed = connection.execute(
                "SELECT * FROM points_flex_shares WHERE request_id = ?",
                (confirmation.request_id,),
            ).fetchone()
            connection.commit()
            return {"state": "claimed", "record": self._row(claimed)}

    def mark_shared(
        self,
        request_id: str,
        *,
        owner: str,
        message_ts: Optional[str],
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        self._initialise()
        current_time = time.time() if now is None else float(now)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE points_flex_shares
                SET status = 'shared', locked_by = NULL, locked_until = NULL,
                    message_ts = ?, last_error_code = NULL, shared_at = ?, updated_at = ?
                WHERE request_id = ? AND status = 'processing' AND locked_by = ?
                """,
                (message_ts, current_time, current_time, request_id, owner),
            )
            row = connection.execute(
                "SELECT * FROM points_flex_shares WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            connection.commit()
            if cursor.rowcount != 1 and (row is None or row["status"] != "shared"):
                raise RuntimeError("points flex share claim was lost")
            return self._row(row)

    def release(
        self,
        request_id: str,
        *,
        owner: str,
        error_code: str,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """Release a failed claim so the same unexpired button can be retried."""

        self._initialise()
        current_time = time.time() if now is None else float(now)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                UPDATE points_flex_shares
                SET status = 'pending', locked_by = NULL, locked_until = NULL,
                    last_error_code = ?, updated_at = ?
                WHERE request_id = ? AND status = 'processing' AND locked_by = ?
                """,
                (str(error_code)[:64], current_time, request_id, owner),
            )
            row = connection.execute(
                "SELECT * FROM points_flex_shares WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            connection.commit()
            if row is None:
                raise RuntimeError("points flex share state is missing")
            return self._row(row)

    def get(self, request_id: str) -> Optional[dict[str, Any]]:
        self._initialise()
        with self._connect() as connection:
            return self._row(
                connection.execute(
                    "SELECT * FROM points_flex_shares WHERE request_id = ?",
                    (str(request_id),),
                ).fetchone()
            )

    def list_shared(
        self,
        *,
        slack_user_id: str,
        channel_id: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """List only the requesting member's deletable flexes in one channel."""

        self._initialise()
        bounded_limit = min(max(int(limit), 1), 10)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM points_flex_shares
                WHERE slack_user_id = ? AND channel_id = ?
                  AND status = 'shared' AND message_ts IS NOT NULL
                  AND message_ts != ''
                ORDER BY shared_at DESC, created_at DESC
                LIMIT ?
                """,
                (str(slack_user_id), str(channel_id), bounded_limit),
            ).fetchall()
        return [self._row(row) for row in rows]

    def list_shared_for_user(
        self,
        *,
        slack_user_id: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """List one member's deletable flexes across shared channels."""

        self._initialise()
        bounded_limit = min(max(int(limit), 1), 10)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM points_flex_shares
                WHERE slack_user_id = ?
                  AND status = 'shared' AND message_ts IS NOT NULL
                  AND message_ts != ''
                ORDER BY shared_at DESC, created_at DESC
                LIMIT ?
                """,
                (str(slack_user_id), bounded_limit),
            ).fetchall()
        return [self._row(row) for row in rows]

    def claim_delete(
        self,
        deletion: PointsFlexDeletion,
        *,
        owner: Optional[str] = None,
        now: Optional[float] = None,
        lease_seconds: int = POINTS_FLEX_PROCESSING_LEASE_SECONDS,
    ) -> dict[str, Any]:
        """Claim deletion of exactly one owned stored flex."""

        self._initialise()
        current_time = time.time() if now is None else float(now)
        owner = str(owner or f"roo-flex-delete-{uuid4()}")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM points_flex_shares WHERE request_id = ?",
                (deletion.request_id,),
            ).fetchone()
            if row is None:
                connection.commit()
                return {"state": "not_found", "record": None}
            stored = self._row(row)
            if (
                stored["slack_user_id"] != deletion.slack_user_id
                or stored["channel_id"] != deletion.channel_id
            ):
                connection.commit()
                return {"state": "not_found", "record": None}
            if stored["status"] == "deleted":
                connection.commit()
                return {"state": "deleted", "record": stored}
            if stored["status"] == "deleting" and float(stored.get("locked_until") or 0) > current_time:
                connection.commit()
                return {"state": "deleting", "record": stored}
            if stored["status"] not in {"shared", "deleting"} or not stored.get("message_ts"):
                connection.commit()
                return {"state": "unavailable", "record": stored}

            cursor = connection.execute(
                """
                UPDATE points_flex_shares
                SET status = 'deleting', locked_by = ?, locked_until = ?,
                    last_error_code = NULL, updated_at = ?
                WHERE request_id = ?
                  AND (status = 'shared' OR (status = 'deleting' AND locked_until <= ?))
                """,
                (
                    owner,
                    current_time + int(lease_seconds),
                    current_time,
                    deletion.request_id,
                    current_time,
                ),
            )
            claimed = connection.execute(
                "SELECT * FROM points_flex_shares WHERE request_id = ?",
                (deletion.request_id,),
            ).fetchone()
            connection.commit()
            if cursor.rowcount != 1:
                return {"state": "deleting", "record": self._row(claimed)}
            return {"state": "claimed", "record": self._row(claimed)}

    def mark_deleted(
        self,
        request_id: str,
        *,
        owner: str,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        self._initialise()
        current_time = time.time() if now is None else float(now)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE points_flex_shares
                SET status = 'deleted', locked_by = NULL, locked_until = NULL,
                    last_error_code = NULL, updated_at = ?
                WHERE request_id = ? AND status = 'deleting' AND locked_by = ?
                """,
                (current_time, str(request_id), str(owner)),
            )
            row = connection.execute(
                "SELECT * FROM points_flex_shares WHERE request_id = ?",
                (str(request_id),),
            ).fetchone()
            connection.commit()
            if cursor.rowcount != 1 and (row is None or row["status"] != "deleted"):
                raise RuntimeError("points flex delete claim was lost")
            return self._row(row)

    def release_delete(
        self,
        request_id: str,
        *,
        owner: str,
        error_code: str,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """Release a failed delete so its still-valid button can be retried."""

        self._initialise()
        current_time = time.time() if now is None else float(now)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                UPDATE points_flex_shares
                SET status = 'shared', locked_by = NULL, locked_until = NULL,
                    last_error_code = ?, updated_at = ?
                WHERE request_id = ? AND status = 'deleting' AND locked_by = ?
                """,
                (str(error_code)[:64], current_time, str(request_id), str(owner)),
            )
            row = connection.execute(
                "SELECT * FROM points_flex_shares WHERE request_id = ?",
                (str(request_id),),
            ).fetchone()
            connection.commit()
            if row is None:
                raise RuntimeError("points flex share state is missing")
            return self._row(row)


@lru_cache(maxsize=8)
def get_points_flex_store(database_path: str) -> PointsFlexShareStore:
    return PointsFlexShareStore(database_path)
