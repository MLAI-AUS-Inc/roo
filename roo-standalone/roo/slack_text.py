"""Plain text from Slack's link markup."""

from __future__ import annotations

import re


SLACK_FORMATTED_ENTITY_PATTERN = re.compile(r"<([^>|]+)\|([^>]+)>")
SLACK_PLAIN_URL_PATTERN = re.compile(r"<((?:https?://|mailto:)[^>]+)>")


def normalize_slack_text(text: str) -> str:
    """Convert Slack link markup into plain text for routing."""
    if not text:
        return ""

    def replace_formatted_entity(match: re.Match[str]) -> str:
        target, label = match.groups()
        if target.startswith(("http://", "https://", "mailto:")):
            return label or target
        return label or target

    normalized = SLACK_FORMATTED_ENTITY_PATTERN.sub(replace_formatted_entity, text)
    normalized = SLACK_PLAIN_URL_PATTERN.sub(lambda match: match.group(1), normalized)
    return " ".join(normalized.split()).strip()
