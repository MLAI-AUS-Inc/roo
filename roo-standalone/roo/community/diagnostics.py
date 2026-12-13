"""Low-cardinality conversation health. Never export raw application logs."""

from collections import Counter


_STAGES = {
    "observed", "mention", "verified", "prepare_denied", "refresh_denied",
    "model_failed", "sent", "quiet", "unknown", "skipped", "scope_denied",
    "ratelimited", "missing_scope", "not_in_channel", "channel_not_found",
    "thread_not_found", "timeout", "unavailable",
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
    return dict(totals)


if __name__ == "__main__":
    import json
    import sys

    print("Room health totals", json.dumps(counts(sys.stdin), sort_keys=True))
