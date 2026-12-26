"""Public deployment checks. No model, Slack, worker or schema initialization."""

from contextlib import closing
from pathlib import Path
import re
import sqlite3
import time


def room_settings(grant, meme_mode="off"):
    """Use an exact workspace plus one channel, or an explicit joined-public grant."""
    if grant == "off":
        team = channel = ""
    elif isinstance(grant, str) and re.fullmatch(r"T[A-Z0-9]+:(?:C[A-Z0-9]+|joined)", grant):
        team, channel = grant.split(":")
    else:
        raise ValueError("Expected off, TEAM:CHANNEL or TEAM:joined")
    if meme_mode not in ("off", "ratings", "rewards"):
        raise ValueError("Invalid meme rating mode")
    return {
        "ROO_MEME_MODE": meme_mode if team else "off",
        "ROO_ROOM_TEAM_ID": team,
        "ROO_ROOM_CHANNEL_IDS": "" if channel == "joined" else channel,
        "ROO_ROOM_ALL_PUBLIC": channel == "joined",
        "ROO_ROOM_HISTORY_ENABLED": bool(team),
        "ROO_ROOM_REFERENCES_ENABLED": bool(team),
        "ROO_ROOM_CONTRIBUTIONS_ENABLED": bool(team),
        "ROO_COMMUNITY_PERSONALITY_ENABLED": bool(team),
    }


# These existing stores can add missing columns on first access. Don't let a
# conversation rollout double as a legacy store upgrade.
_LEGACY_COLUMNS = {
    "SLACK_RECEIPTS_DB_PATH": {
        "meeting_room_action_outbox": {
            "target_notified_at",
            "target_notification_state",
            "target_notification_attempted_at",
            "final_outcome",
        },
        "meeting_room_clarifications": {"choice_mode"},
        # The older layout uses immutable per-request thread bindings.
        "points_flex_shares": {
            "request_id", "slack_user_id", "channel_id", "expires_at", "status",
            "locked_by", "locked_until", "message_ts", "last_error_code",
            "created_at", "updated_at", "shared_at",
        },
    },
    "SLACK_CONTEXTUAL_STATE_DB_PATH": {
        "contextual_conversation_sessions": {"workflow", "reference_id"},
    },
    "BOOST_LINK_LOVE_DB_PATH": {
        "boost_post_admissions": {
            "pending_notified_at",
            "decision_message_ts",
            "restore_requested_at",
            "restored_message_ts",
            "mirror_pending_count",
        },
    },
}


def existing_stores(settings):
    for name, tables in _LEGACY_COLUMNS.items():
        path = Path(getattr(settings, name)).resolve(strict=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            for table, needed in tables.items():
                columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                if columns and not needed.issubset(columns):
                    raise RuntimeError(f"Separate schema review required for {table}")


def task_settings(grant, review):
    if review == "off":
        team = channels = bot = ""
    else:
        if not isinstance(review, str) or not re.fullmatch(
            r"T[A-Z0-9]{1,29}:C[A-Z0-9]{1,29}(?:,C[A-Z0-9]{1,29})*:U[A-Z0-9]{1,29}", review
        ):
            raise ValueError("Expected off or TEAM:CHANNEL[,CHANNEL...]:BOT")
        team, channels, bot = review.split(":")
        selected = channels.split(",")
        if len(selected) > 100 or len(set(selected)) != len(selected):
            raise ValueError("Select up to 100 distinct private review channels")
        if grant != f"{team}:joined" and not (len(selected) == 1 and grant == f"{team}:{channels}"):
            raise ValueError("Private reviews require a matching verified public room")
    return {
        "PROACTIVE_TASKS_ENABLED": bool(team),
        "PROACTIVE_EVENT_TEAM_ID": team,
        "PROACTIVE_EVENT_CHANNEL_IDS": channels,
        "PROACTIVE_TASK_BOT_USER_ID": bot,
        "PROACTIVE_EVENT_BACKEND_ORIGIN": "https://api.mlai.au" if team else "",
    }


def _channel_ready(client, settings, channel):
    for attempt in range(2):
        response = client.get(
            "https://api.mlai.au/api/v1/agent-runtime/internal/tasks/admit-slack/",
            params={"team": settings.PROACTIVE_EVENT_TEAM_ID, "channel": channel},
            headers={"Authorization": "Bearer " + settings.PROACTIVE_TASK_API_KEY},
        )
        # Before/after checks share the admission throttle. Retry a read only once.
        if response.status_code != 429 or attempt:
            break
        delay = int(response.headers.get("Retry-After", "0"))
        if not 1 <= delay <= 60:
            return False
        time.sleep(delay)
    return response.status_code == 200 and response.json() == {"ready": True, "mode": "private-review"}


def verify_worker(settings):
    """Probe each exact resource, reusing one connection without claiming work."""
    import httpx

    try:
        channels = settings.PROACTIVE_EVENT_CHANNEL_IDS.split(",")
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=5) as client:
            if all(_channel_ready(client, settings, channel) for channel in channels):
                return
    except (httpx.HTTPError, ValueError):
        pass
    raise RuntimeError("Hermes worker or backend is not ready")


def verify(settings, grant, review="off", meme_mode="off"):
    if settings.ROO_SURFACE != "public":
        raise RuntimeError("Expected Public Roo")
    for key, value in room_settings(grant, meme_mode).items():
        if getattr(settings, key) != value:
            raise RuntimeError(f"Unexpected room setting {key}")
    for key, value in task_settings(grant, review).items():
        if getattr(settings, key, "") != value:
            raise RuntimeError(f"Unexpected task setting {key}")
    if review == "off" and getattr(settings, "PROACTIVE_TASK_API_KEY", None):
        raise RuntimeError("Disabled admission must have no credential")
    if grant != "off":
        if (
            settings.ROO_NATIVE_GRANTS
            or settings.ROO_NATIVE_EVENT_KEY
        ):
            raise RuntimeError("Separate service grants must not accompany this Slack rollout")
        if settings.ROO_COMMUNITY_OPENAI_MODEL or settings.ROO_ROOM_MODEL:
            raise RuntimeError("Use the existing public provider for this rollout")
        root = Path(settings.ROO_ROOM_STATE_DIR).resolve()
        if not root.is_relative_to(Path("/app/data")) or root == Path("/app/data"):
            raise RuntimeError("Room state requires the persistent public data volume")
        existing_stores(settings)
        if review != "off":
            if not re.fullmatch(r"[a-f0-9]{64}", settings.PROACTIVE_TASK_API_KEY or ""):
                raise RuntimeError("Expected a dedicated Hermes admission key")
            verify_worker(settings)


if __name__ == "__main__":
    import sys

    mode, grant, review, *optional = sys.argv[1:]
    meme_mode, = optional or ["off"]
    if mode == "env":
        for key, value in {**room_settings(grant, meme_mode), **task_settings(grant, review)}.items():
            print(key + "=" + (str(value).lower() if isinstance(value, bool) else value))
    elif mode == "verify":
        from ..config import get_settings

        settings = get_settings()
        verify(settings, grant, review, meme_mode)
        print("Verified meme mode", settings.ROO_MEME_MODE)
        count = review.count(",") + 1 if review != "off" else 0
        scope = {0: "off", 1: "single channel"}.get(count, f"{count} channels")
        print("Verified private review admission", scope)
        print(
            "Verified Public Roo room scope",
            "off"
            if grant == "off"
            else "joined public"
            if grant.endswith(":joined")
            else "single channel",
        )
    else:
        raise ValueError("Unknown rollout operation")
