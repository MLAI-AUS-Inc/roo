"""Low-cardinality conversation health. Never export raw application logs."""

from collections import Counter
import json
import re


_STAGES = {
    "observed", "mention", "verified", "prepare_denied", "refresh_denied",
    "model_failed", "sent", "quiet", "unknown", "skipped", "scope_denied",
    "ratelimited", "missing_scope", "not_in_channel", "channel_not_found",
    "thread_not_found", "timeout", "unavailable",
    "agenda_command", "agenda_clarify", "agenda_denied", "agenda_notion",
    "filtered_input", "plain_context", "no_options", "burst_coalesced",
    "muted", "duplicate", "quiet_hours", "cooldown", "attempt_limit",
    "thread_limit", "daily_limit", "joke_limit", "stale", "reservation_denied",
    "model_called", "model_silent", "invalid_decision", "unsafe_answer",
    "quote_denied", "joke_offered", "joke_passed", "joke_rejected", "newer_reply", "channel_moved",
    "sent_followup", "sent_reference",
    "proposed_answer", "proposed_joke", "proposed_help", "proposed_correction",
    "sent_answer", "sent_joke", "sent_help", "sent_correction", "sent_control",
    "chat_post_verified", "chat_meme_candidate", "sent_chat_meme", "chat_meme_reward_confirmed",
    "meme_candidate", "meme_skipped", "meme_invalid", "meme_unavailable",
    "meme_withdrawn", "meme_unknown", "sent_meme", "meme_model_called",
    "meme_reward_limited", "meme_reward_confirmed", "meme_reward_unconfirmed",
    "meme_reward_notice_failed",
    *(f"meme_score_{score}" for score in range(1, 11)),
    *(f"meme_points_{points}" for points in (1, 2, 3, 4, 10)),
}


def record(stage):
    if stage in _STAGES:
        print("ROOM_HEALTH " + stage)


def failure(exc):
    """Expose only a fixed Slack error class, never a response body or exception."""
    if isinstance(exc, TimeoutError):
        record("timeout")
        return
    response = getattr(exc, "response", None)
    code = response.get("error") if hasattr(response, "get") else None
    record(code if code in (
        "ratelimited", "missing_scope", "not_in_channel", "channel_not_found", "thread_not_found",
    ) else "unavailable")


def counts(lines):
    totals = Counter()
    for line in lines:
        stage = line.rstrip("\r\n").removeprefix("ROOM_HEALTH ")
        if line.startswith("ROOM_HEALTH ") and stage in _STAGES:
            totals[stage] += 1
        elif line.startswith("ROOM_RECALL_WITHDRAWN"):
            totals["withdrawn"] += 1
        elif line.startswith("ROOM_RECALL_UNAVAILABLE"):
            totals["recall_unavailable"] += 1
        elif line.startswith(("ROOM_ADMISSION_DENIED", "ROOM_ADMISSION_UNAVAILABLE")):
            totals["admission_failed"] += 1
        elif line.startswith("ROOM_VALIDATION_UNAVAILABLE"):
            totals["validation_failed"] += 1
        elif line.startswith("COMMITTEE_AGENDA_UNAVAILABLE "):
            totals["agenda_unavailable"] += 1
        elif line.startswith("ROUTING_DECISION ") and '"committee_agenda"' in line:
            try:
                route = json.loads(line.removeprefix("ROUTING_DECISION "))
            except (ValueError, RecursionError):
                continue
            if (not isinstance(route, dict) or route.get("requested_resource") != "committee_agenda"
                    or route.get("layer") != "v2-unsupported" or route.get("destination_type") != "channel"):
                continue
            totals["agenda_draft"] += 1
            # The chat router logs redacted URLs or Slack display labels.
            # Export only counts, never text or identifiers.
            text = route.get("text")
            if route.get("in_thread") is True and isinstance(text, str) and re.match(
                r"^\s*(?:<?\[url\]|[\w.-]+\.[a-z]{2,}/)", text, re.I
            ):
                totals["agenda_link_first_thread_draft"] += 1
    return dict(totals)


if __name__ == "__main__":
    import sys

    print("Room health totals", json.dumps(counts(sys.stdin), sort_keys=True))
