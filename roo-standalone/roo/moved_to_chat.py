"""Articles and founders' websites live in MLAI Chat. Roo shows the way there."""

from __future__ import annotations

from typing import Any

from .slack_client import get_slack_client

ARTICLES = (
    "Articles are in MLAI Chat now. Pick a topic there, read and change the draft on a preview of "
    "your own website, and publish it with one press: https://chat.mlai.au/my-startup/articles"
)
WEBSITE = (
    "Your website is looked after in MLAI Chat now. Connect GitHub there and choose your website, "
    "and we add the articles page for you: https://chat.mlai.au/my-startup/website"
)
OLDER_CARD = "Articles and websites are in MLAI Chat now: https://chat.mlai.au/my-startup"

# Buttons on cards from before the move. The cards stay in Slack, so somebody can still press them.
_OLDER_BUTTONS = frozenset({
    "article_provide_topic",
    "article_research_best",
    "article_system_rescan",
    "article_system_scaffold",
    "article_system_use_detected",
    "cancel_topic",
    "cancel_topic_btn",
    "confirm_article_price",
    "confirm_content_factory",
    "confirm_topic",
    "connect_github",
    "connect_github_cmd",
    "prerequisite_cancel",
    "prerequisite_scaffold",
    "prerequisite_scan",
    "publish_content_pr",
    "resume_scan",
    "scaffold_confirm",
    "scaffold_skip",
    "select_alternative",
    "select_article_delivery_mode",
    "write_article_skip",
    "write_first_article",
    "write_skip",
})


def is_older_button(action_id: Any) -> bool:
    """Whether a pressed button belongs to a card from before the move."""
    return str(action_id or "") in _OLDER_BUTTONS or str(action_id or "").startswith("confirm_topic_btn")


def close_older_card(payload: dict[str, Any]) -> None:
    """Take the buttons off the pressed card and say where its work is done now."""
    message = payload.get("message") or {}
    blocks = [block for block in message.get("blocks") or [] if block.get("type") != "actions"]
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": OLDER_CARD}]})
    get_slack_client().chat_update(
        channel=(payload.get("channel") or {}).get("id"),
        ts=message.get("ts"),
        text=message.get("text") or OLDER_CARD,
        blocks=blocks,
    )
