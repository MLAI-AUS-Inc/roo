"""Best-effort opener requests in Roo's configured public coworking channel."""

import asyncio
from datetime import date, datetime
import fcntl
import logging
import os
from pathlib import Path
import re
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from .config import get_settings
from .slack_client import get_slack_app_identity, post_message

logger = logging.getLogger(__name__)


async def notify_coworking_cover_needed(booking_date: str) -> bool:
    """Never change the member's refusal if the public notice cannot be sent."""
    try:
        return await asyncio.to_thread(_notify, booking_date)
    except Exception as exc:
        logger.warning("coworking_coverage_notice_failed reason=%s", type(exc).__name__)
        return False


def _notify(booking_date: str) -> bool:
    settings = get_settings()
    if (
        settings.ROO_SURFACE != "public"
        or not settings.COWORKING_COVERAGE_NOTICE_ENABLED
    ):
        return False
    team = settings.COWORKING_REPORT_SLACK_TEAM_ID.strip()
    channel = settings.COWORKING_REPORT_SLACK_CHANNEL_ID.strip()
    if not re.fullmatch(r"T[A-Z0-9]+", team) or not re.fullmatch(r"C[A-Z0-9]+", channel):
        return False
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", booking_date):
        return False
    day = date.fromisoformat(booking_date)
    if day < datetime.now(ZoneInfo("Australia/Melbourne")).date():
        return False

    # Store no requester identity. A lock serializes different users/workers
    # sharing the same persistent data volume, including after a restart.
    directory = Path(settings.COWORKING_INTENTS_DB_PATH).parent / "coworking-coverage-notices"
    directory.mkdir(parents=True, exist_ok=True)
    receipt = directory / f"{team}-{channel}-{booking_date}.sent"
    with receipt.open("a+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        if stream.read() == "sent":
            return False
        if get_slack_app_identity()["team_id"] != team:
            return False
        key = f"roo:coworking-coverage:{team}:{channel}:{booking_date}"
        try:
            result = post_message(
                channel=channel,
                thread_ts=None,
                text=(
                    f"Committee opener needed for *{booking_date}*. "
                    "A member couldn’t book because no committee member is booked yet. "
                    "If you can open, please book that date so others can book too."
                ),
                client_msg_id=str(uuid5(NAMESPACE_URL, key)),
            )
        except Exception as exc:
            result = getattr(exc, "response", None)
            if result is None or result.get("error") != "duplicate_message":
                raise
        if not result or not (result.get("ok") or result.get("error") == "duplicate_message"):
            return False
        stream.seek(0)
        stream.write("sent")
        stream.truncate()
        stream.flush()
        os.fsync(stream.fileno())
        return True
