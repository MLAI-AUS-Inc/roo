"""Bind Slack citations to the same-channel evidence reviewed by the caller."""

import re

from ..conversation_replies import enforce_destination_policy
from ..request_context import parse_slack_timestamp


def valid_permalink(url, channel, stamp):
    # The provider adapter has already removed query strings and fragments.
    return bool(
        isinstance(url, str)
        and len(url) <= 1024
        and re.fullmatch(r"C[A-Z0-9]+", channel or "")
        and parse_slack_timestamp(stamp) is not None
        and re.fullmatch(
            r"https://[A-Za-z0-9-]+\.slack\.com/archives/"
            + re.escape(channel + "/p" + stamp.replace(".", "")),
            url,
        )
    )


def cited_answer(reply, text, context, known_channels):
    """Remove exact sources before policy checks and render trusted labels afterwards."""
    body = reply
    links = []
    for turn in context.evidence:
        url = turn.source_url
        if turn.provenance != "room_recall" or not valid_permalink(
            url, context.channel_id, turn.timestamp
        ):
            continue
        exact = re.escape(url)
        # No partial URLs, invented targets, or model-authored Slack labels.
        token = (
            rf"(?<!\S)(?:\[[^\[\]\n]{{1,100}}\]\({exact}\)|"
            rf"<{exact}(?:\|[^<>\n]{{1,100}})?>|{exact})(?=[.,!?]?(?:\s|$))"
        )
        body, found = re.subn(token, "", body)
        if found and url not in links:
            links.append(url)
    if not links or not body.strip():
        return enforce_destination_policy(reply, text, context, known_channels)
    body = body.strip()
    checked = enforce_destination_policy(body, text, context, known_channels)
    if checked != body:
        return checked
    sources = " ".join(f"<{url}|Source>" for url in links[:2])
    return f"{body} {sources}"
