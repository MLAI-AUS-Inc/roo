"""Public deployment checks. No model, Slack, worker or schema initialization."""

from contextlib import closing
from pathlib import Path
import re
import sqlite3


def room_settings(grant):
    """Use an exact workspace plus one channel, or an explicit joined-public grant."""
    if grant == "off":
        team = channel = ""
    elif isinstance(grant, str) and re.fullmatch(r"T[A-Z0-9]+:(?:C[A-Z0-9]+|joined)", grant):
        team, channel = grant.split(":")
    else:
        raise ValueError("Expected off, TEAM:CHANNEL or TEAM:joined")
    return {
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


def verify(settings, grant):
    if settings.ROO_SURFACE != "public":
        raise RuntimeError("Expected Public Roo")
    for key, value in room_settings(grant).items():
        if getattr(settings, key) != value:
            raise RuntimeError(f"Unexpected room setting {key}")
    if grant != "off":
        if (
            settings.ROO_NATIVE_GRANTS
            or settings.ROO_NATIVE_EVENT_KEY
            or settings.PROACTIVE_TASKS_ENABLED
        ):
            raise RuntimeError("Separate service grants must not accompany this Slack rollout")
        if settings.ROO_COMMUNITY_OPENAI_MODEL or settings.ROO_ROOM_MODEL:
            raise RuntimeError("Use the existing public provider for this rollout")
        root = Path(settings.ROO_ROOM_STATE_DIR).resolve()
        if not root.is_relative_to(Path("/app/data")) or root == Path("/app/data"):
            raise RuntimeError("Room state requires the persistent public data volume")
        existing_stores(settings)


if __name__ == "__main__":
    import sys

    mode, grant = sys.argv[1:]
    if mode == "env":
        for key, value in room_settings(grant).items():
            print(key + "=" + (str(value).lower() if isinstance(value, bool) else value))
    elif mode == "verify":
        from ..config import get_settings

        verify(get_settings(), grant)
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
