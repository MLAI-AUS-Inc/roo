import asyncio
from types import SimpleNamespace

from roo.agent import RooAgent
from roo.config import Settings
from roo.router import RouteDecision


def test_fallback_model_receives_current_channel_identity(monkeypatch):
    settings = Settings(
        _env_file=None,
        ROO_ENVIRONMENT="development",
        SLACK_BOT_TOKEN="test",
        SLACK_SIGNING_SECRET="test",
        OPENAI_API_KEY="test",
        GOOGLE_API_KEY=None,
        ANTHROPIC_API_KEY=None,
        FOUNDER_TOOLS_LINK_ORIGINS="https://mlai.au",
    )

    monkeypatch.setattr("roo.agent.get_settings", lambda: settings)
    monkeypatch.setattr(
        "roo.slack_client.get_bot_user_id",
        lambda: "UROOBOT",
    )
    monkeypatch.setattr(
        "roo.agent.get_thread_messages",
        lambda *args: [],
    )

    agent = object.__new__(RooAgent)
    agent._surface = "public"
    agent._thread_skill_context = {}
    agent.skills = []
    agent.skill_executor = SimpleNamespace()

    async def no_agenda_route(*args, **kwargs):
        return RouteDecision(
            skill=None,
            reason="No agenda capability",
        )

    captured = {}

    async def fake_chat(messages, **kwargs):
        captured["messages"] = messages
        return SimpleNamespace(content="Synthetic reply.")

    monkeypatch.setattr(agent, "_route_v2", no_agenda_route)
    monkeypatch.setattr("roo.agent.chat", fake_chat)

    asyncio.run(
        agent.handle_mention(
            text="Add this to next Thursday's committee meeting agenda.",
            user_id="UF01TEST",
            channel_id="CF01TEST",
            thread_ts="1700000000.123456",
            current_message_ts="1700000000.123456",
            slack_team_id="TF01TEST",
            event_id="EvF01TEST",
        )
    )

    system_prompt = next(
        message["content"]
        for message in captured["messages"]
        if message["role"] == "system"
    )

    descriptive_context = "\n".join(message["content"] for message in captured["messages"]
                                     if message["role"] == "user")
    assert "CF01TEST" in descriptive_context
    assert "1700000000.123456" in descriptive_context
    assert "CF01TEST" not in system_prompt
