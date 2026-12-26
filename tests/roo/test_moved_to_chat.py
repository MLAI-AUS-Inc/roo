"""Articles and websites are in MLAI Chat: what Roo still answers in Slack. Offline."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from roo import main, moved_to_chat
from roo.chat_actions import action_digest, handle_chat_action
from roo.config import Settings
from roo.skills.executor import SkillExecutor
from roo.skills.loader import load_skills

SKILLS = Path(__file__).resolve().parents[2] / "roo-standalone/skills"
SETTINGS = Settings(_env_file=None, SLACK_BOT_TOKEN="test", SLACK_SIGNING_SECRET="test",
                    OPENAI_API_KEY="test", FOUNDER_TOOLS_LINK_ORIGINS="https://mlai.au")
OTHER_BLOCKS = [{"type": "header", "text": {"type": "plain_text", "text": "Topics"}},
                {"type": "section", "text": {"type": "mrkdwn", "text": "*1. AI agents*"}}]


def card(action_id="confirm_topic_btn_0"):
    button = {"type": "button", "action_id": action_id, "value": "confirm_topic:job-one:0",
              "text": {"type": "plain_text", "text": "Choose"}}
    return {"user": "UROO", "ts": "1790000000.000001", "text": "Topics",
            "blocks": [*OTHER_BLOCKS, {"type": "actions", "elements": [button]}]}


def press(message, action=None):
    return {"type": "block_actions", "user": {"id": "UFOUNDER"}, "channel": {"id": "CARTICLES"},
            "message": message, "container": {"type": "message", "message_ts": message["ts"]},
            "actions": [action or message["blocks"][-1]["elements"][0]]}


@pytest.fixture
def slack(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(moved_to_chat, "get_slack_client", lambda: client)
    return client


@pytest.fixture
def request_():
    return SimpleNamespace(state=SimpleNamespace(roo_settings=SETTINGS, slack_duplicate=False))


@pytest.mark.parametrize("action, page", [
    ("articles", "https://chat.mlai.au/my-startup/articles"),
    ("website", "https://chat.mlai.au/my-startup/website"),
])
def test_a_wish_is_answered_with_the_way_to_its_page(action, page):
    skill = load_skills(SKILLS, allowed_names={"content-factory"})[0]
    assert action in {entry["name"] for entry in skill.actions}
    result = asyncio.run(SkillExecutor().execute(
        skill, "write an article for example.test", "UFOUNDER", param_overrides={"action": action}))
    assert result.success and result.message.endswith(page)
    assert result.blocks is None


@pytest.mark.parametrize("action_id", ["confirm_topic_btn_0", "confirm_topic_btn_12", "cancel_topic_btn",
    "confirm_article_price", "select_article_delivery_mode", "publish_content_pr", "scaffold_confirm", "connect_github"])
def test_an_older_button_closes_its_card(slack, request_, action_id):
    message = card(action_id)
    response = asyncio.run(main._handle_slack_action_payload(request_, press(message)))
    assert response.status_code == 200
    sent = slack.chat_update.call_args.kwargs
    assert (sent["channel"], sent["ts"], sent["text"]) == ("CARTICLES", message["ts"], "Topics")
    assert sent["blocks"][:-1] == OTHER_BLOCKS
    assert "https://chat.mlai.au/my-startup" in sent["blocks"][-1]["elements"][0]["text"]
    slack.chat_postMessage.assert_not_called()


def test_a_card_that_cannot_be_changed_does_not_fail_the_press(slack, request_):
    slack.chat_update.side_effect = RuntimeError("message_not_found")
    assert asyncio.run(main._handle_slack_action_payload(request_, press(card()))).status_code == 200


def test_a_button_nobody_knows_leaves_its_card_alone(slack, request_):
    asyncio.run(main._handle_slack_action_payload(request_, press(card("somebody_elses_button"))))
    slack.chat_update.assert_not_called()


def test_an_older_button_pressed_in_mlai_chat_shows_the_closed_card(slack, request_):
    message = card()
    after = {}
    slack.auth_test.return_value = {"team_id": "TMLAI", "user_id": "UROO"}
    slack.chat_update.side_effect = lambda **sent: after.update(message, blocks=sent["blocks"])
    slack.conversations_history.side_effect = lambda **_: {"messages": [after or message]}
    button = message["blocks"][-1]["elements"][0]
    result = asyncio.run(handle_chat_action(
        {"workspace_id": "TMLAI", "channel_id": "CARTICLES", "message_ts": message["ts"], "thread_ts": message["ts"],
         "user_id": "UFOUNDER", "action_id": button["action_id"], "action_hash": action_digest(message, button),
         "perform": True},
        client=slack, dispatch=lambda payload: main._handle_slack_action_payload(request_, payload)))
    assert [block["type"] for block in result["message"]["blocks"]] == ["header", "section", "context"]


def test_the_slash_command_for_github_leads_to_the_website_page(request_):
    async def form():
        return {"command": "/roo", "text": "Connect GitHub", "user_id": "UFOUNDER", "channel_id": "CARTICLES"}
    request_.form = form
    answer = asyncio.run(main.slack_commands(request_, _verified=True))
    assert answer == {"response_type": "ephemeral", "text": moved_to_chat.WEBSITE}
