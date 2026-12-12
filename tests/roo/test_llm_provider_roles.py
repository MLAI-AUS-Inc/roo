"""F10: each inference role gets a validated, independent provider/model pairing."""

import asyncio

import pytest

from roo import config, llm
from roo.config import Settings, validate_llm_roles

GEMINI_URL = llm.DEFAULT_CONFIGS[llm.LLMProvider.GEMINI]["base_url"]


def _settings(**overrides):
    base = {
        "OPENAI_API_KEY": None, "GOOGLE_API_KEY": None, "ANTHROPIC_API_KEY": None,
        "SLACK_BOT_TOKEN": "xoxb-fake", "SLACK_SIGNING_SECRET": "fake-secret",
    }
    return Settings(_env_file=None, **{**base, **overrides})


@pytest.fixture
def use_settings(monkeypatch):
    def apply(**overrides):
        settings = _settings(**overrides)
        monkeypatch.setattr(config, "_settings", settings)
        monkeypatch.setattr(llm, "_default_client", None)
        monkeypatch.setattr(llm, "_router_client", None)
        return settings

    return apply


def _base_url(client):
    return str(client.client.base_url)


def test_google_key_does_not_move_router_off_openai(use_settings):
    use_settings(OPENAI_API_KEY="sk-fake", GOOGLE_API_KEY="g-fake")
    assert "generativelanguage" not in _base_url(llm.get_router_client())
    assert "generativelanguage" in _base_url(llm.get_default_client())
    assert llm.get_router_client() is not llm.get_default_client()


def test_chat_tools_uses_router_client_not_default(monkeypatch, use_settings):
    use_settings(OPENAI_API_KEY="sk-fake")
    calls = []

    class Fake:
        def __init__(self, name):
            self.name = name

        async def chat_tools(self, messages, tools, **kwargs):
            calls.append(self.name)
            return llm.ToolCall(name="t", arguments={})

    monkeypatch.setattr(llm, "_router_client", Fake("router"))
    monkeypatch.setattr(llm, "_default_client", Fake("default"))
    asyncio.run(llm.chat_tools([], []))
    assert calls == ["router"]


def test_llm_provider_overrides_key_precedence_and_llm_model_is_default_only(use_settings):
    use_settings(OPENAI_API_KEY="sk-fake", GOOGLE_API_KEY="g-fake", LLM_PROVIDER="OpenAI", LLM_MODEL="gpt-custom")
    default = llm.get_default_client()
    assert "generativelanguage" not in _base_url(default)
    assert default.model == "gpt-custom"
    assert llm.get_llm_client("openai").model == llm.DEFAULT_CONFIGS[llm.LLMProvider.OPENAI]["model"]


def test_router_and_default_clients_apply_their_own_request_bounds(use_settings):
    use_settings(OPENAI_API_KEY="sk-fake", GOOGLE_API_KEY="g-fake")
    router, default = llm.get_router_client(), llm.get_default_client()
    bounded = router._request_client({"timeout": 7, "max_retries": 1})
    assert bounded.timeout == 7 and bounded.max_retries == 1
    assert default._request_client({}) is default.client


@pytest.mark.parametrize(
    "overrides",
    [
        {"OPENAI_API_KEY": "sk"},
        {"OPENAI_API_KEY": "sk", "GOOGLE_API_KEY": "g"},
        {"GOOGLE_API_KEY": "g", "OPENAI_API_KEY": "sk", "LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "a",
         "LLM_MODEL": "claude-x"},
        {"OPENAI_API_KEY": "sk", "ROUTER_MODEL": "ft:gpt-4o:org:roo"},
    ],
)
def test_valid_configurations_pass(overrides):
    assert validate_llm_roles(_settings(**overrides)) == []


def test_google_only_with_gemini_router_passes_with_specialist_warning():
    warnings = validate_llm_roles(
        _settings(GOOGLE_API_KEY="g", ROUTER_PROVIDER="gemini", ROUTER_MODEL="gemini-2.5-flash")
    )
    assert len(warnings) == 1 and "OPENAI_API_KEY" in warnings[0]


@pytest.mark.parametrize(
    "overrides,needle",
    [
        ({"ANTHROPIC_API_KEY": "a"}, "needs OPENAI_API_KEY"),
        ({"GOOGLE_API_KEY": "g"}, "needs OPENAI_API_KEY"),
        ({"OPENAI_API_KEY": "sk", "ANTHROPIC_API_KEY": "a", "ROUTER_PROVIDER": "anthropic"}, "tool calling"),
        ({"OPENAI_API_KEY": "sk", "GOOGLE_API_KEY": "g", "ROUTER_PROVIDER": "gemini"}, "ROUTER_MODEL='gpt-6.2-sol'"),
        ({"OPENAI_API_KEY": "sk", "ROO_CONTEXTUAL_MODEL": "gemini-2.5-flash"}, "ROO_CONTEXTUAL_MODEL"),
        ({"OPENAI_API_KEY": "sk", "ANTHROPIC_API_KEY": "a", "LLM_PROVIDER": "anthropic", "LLM_MODEL": "gpt-6-luna"},
         "LLM_MODEL"),
        ({"OPENAI_API_KEY": "sk", "OPENAI_VISION_MODEL": "gemini-2.5-pro"}, "OPENAI_VISION_MODEL"),
        ({"OPENAI_API_KEY": "sk", "LLM_PROVIDER": "bogus"}, "LLM_PROVIDER='bogus'"),
        ({"OPENAI_API_KEY": "sk", "LLM_PROVIDER": "gemini"}, "needs GOOGLE_API_KEY"),
    ],
)
def test_incompatible_configurations_fail_clearly(overrides, needle):
    with pytest.raises(ValueError, match="Incompatible LLM configuration") as exc:
        validate_llm_roles(_settings(**overrides))
    assert needle in str(exc.value)

@pytest.mark.parametrize("provider", ["openai", "gemini", "anthropic"])
def test_role_policies_reach_sdk_clients(use_settings, provider):
    use_settings(
        OPENAI_API_KEY="sk-fake", GOOGLE_API_KEY="g-fake",
        ANTHROPIC_API_KEY="a-fake", LLM_PROVIDER=provider,
        ROUTER_TIMEOUT_SECONDS=13, ROUTER_MAX_RETRIES=0,
        LLM_TIMEOUT_SECONDS=29, LLM_MAX_RETRIES=1,
    )
    router = llm.get_router_client()
    responder = llm.get_default_client()
    assert router.model == "gpt-6.2-sol"
    assert (router.client.timeout, router.client.max_retries) == (13, 0)
    assert (responder.client.timeout, responder.client.max_retries) == (29, 1)
    bounded = router._request_client({"timeout": 4, "max_retries": 0})
    assert (bounded.timeout, bounded.max_retries) == (4, 0)


def test_gemini_router_uses_configured_model_for_contextual_calls(use_settings):
    use_settings(
        GOOGLE_API_KEY="g-fake", ROUTER_PROVIDER=" Gemini ",
        ROUTER_MODEL="gemini-2.5-pro",
    )
    assert llm.get_router_client().model == "gemini-2.5-pro"
