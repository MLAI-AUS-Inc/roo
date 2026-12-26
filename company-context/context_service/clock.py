"""Shared UTC timestamps for publication and ingestion."""
from datetime import datetime, timezone


def now():
    return datetime.now(timezone.utc).isoformat()
