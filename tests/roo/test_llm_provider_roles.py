"""F10: each inference role gets a validated, independent provider/model pairing."""

import asyncio

import pytest

from roo import config, llm
from roo.config import Settings, validate_llm_roles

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
        llm._build_contextual_client.cache_clear()
        return settings

    yield apply
    llm._build_contextual_client.cache_clear()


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
        ({"OPENAI_API_KEY": "sk", "LLM_MODEL": "gpt-5.2-pro"}, "LLM_MODEL"),
        ({"OPENAI_API_KEY": "sk", "ROO_CONTEXTUAL_MODEL": "gpt-5.2-pro"}, "ROO_CONTEXTUAL_MODEL"),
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


@pytest.mark.parametrize("model, provider", [
    ("text-embedding-3-small", "openai"),
    ("gemini-embedding-001", "gemini"),
    ("gpt-image-1", "openai"),
    ("gpt-4o-realtime-preview", "openai"),
    ("o3-pro", "openai"),
    ("gpt-5.2-pro", "openai"),
    ("gemini-decision-1", "gemini"),
    ("ft:gpt-4o", "openai"),
])
def test_router_rejects_non_chat_models(model, provider):
    settings = _settings(ROUTER_MODEL=model, ROUTER_PROVIDER=provider,
                         OPENAI_API_KEY="fake", GOOGLE_API_KEY="fake")
    with pytest.raises(ValueError, match="ROUTER_MODEL"):
        validate_llm_roles(settings)


@pytest.mark.parametrize("setting", ["ROUTER_MODEL", "ROO_CONTEXTUAL_MODEL", "LLM_MODEL"])
def test_nano_banana_is_rejected_for_llm_roles(setting):
    overrides = {
        "OPENAI_API_KEY": "fake",
        "GOOGLE_API_KEY": "fake",
        "ROUTER_PROVIDER": "gemini",
        "ROUTER_MODEL": "gemini-3.5-flash-lite",
        "LLM_PROVIDER": "gemini",
    }
    overrides[setting] = "gemini-nano-banana-3"

    with pytest.raises(
        ValueError, match=rf"{setting}='gemini-nano-banana-3' is incompatible with the gemini endpoint",
    ):
        validate_llm_roles(_settings(**overrides))


@pytest.mark.parametrize("model", ["gpt-3.5-turbo", "gpt-3.5-turbo-0125", "ft:gpt-3.5-turbo-0125:org:roo"])
def test_router_rejects_retired_gpt35_family(model):
    with pytest.raises(ValueError, match="ROUTER_MODEL"):
        validate_llm_roles(_settings(OPENAI_API_KEY="fake", ROUTER_MODEL=model))


@pytest.mark.parametrize("setting", ["OPENAI_VISION_MODEL", "SIM_PATIENT_MODEL"])
@pytest.mark.parametrize("value", ["", "  "])
def test_required_specialist_models_cannot_be_blank(setting, value):
    with pytest.raises(ValueError, match=rf"{setting} must not be blank"):
        validate_llm_roles(_settings(OPENAI_API_KEY="fake", **{setting: value}))


def test_vision_requires_a_model_with_image_input():
    with pytest.raises(ValueError, match="OPENAI_VISION_MODEL"):
        validate_llm_roles(_settings(OPENAI_API_KEY="fake", OPENAI_VISION_MODEL="o3-mini"))


@pytest.mark.parametrize("model", ["gpt-6.1-terra", "gpt-4.1", "ft:gpt-4o-2024-08-06:org:roo"])
def test_vision_accepts_supported_image_models(model):
    assert validate_llm_roles(_settings(OPENAI_API_KEY="fake", OPENAI_VISION_MODEL=model)) == []


def test_anthropic_responder_uses_active_default(use_settings):
    settings = use_settings(OPENAI_API_KEY="fake", ANTHROPIC_API_KEY="fake", LLM_PROVIDER="anthropic")
    assert validate_llm_roles(settings) == []
    assert llm.get_default_client().model == "claude-sonnet-4-6"


def test_retired_anthropic_override_is_rejected(use_settings):
    settings = use_settings(OPENAI_API_KEY="fake", ANTHROPIC_API_KEY="fake",
                            LLM_PROVIDER="anthropic", LLM_MODEL="claude-3-5-sonnet-20241022")
    with pytest.raises(ValueError, match="LLM_MODEL"):
        validate_llm_roles(settings)


def test_existing_gemini_contextual_override_keeps_its_endpoint(use_settings):
    use_settings(OPENAI_API_KEY="fake", GOOGLE_API_KEY="fake",
                 ROO_CONTEXTUAL_MODEL="gemini-3.5-flash-lite")
    settings = config.get_settings()
    assert validate_llm_roles(settings) == []
    assert "generativelanguage" in _base_url(llm.get_contextual_client())
    assert "generativelanguage" not in _base_url(llm.get_router_client())


def test_non_reasoning_router_omits_reasoning_effort(monkeypatch, use_settings):
    import json
    import httpx

    use_settings(OPENAI_API_KEY="fake", ROUTER_MODEL="gpt-4.1")
    seen = []

    async def send(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={
            "model": "gpt-4.1",
            "choices": [{"message": {"content": "ok", "tool_calls": [
                {"id": "call", "type": "function", "function": {"name": "book", "arguments": "{}"}}
            ]}}],
        })

    async def run():
        router = llm.get_router_client()
        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as transport:
            monkeypatch.setattr(router, "client", router.client.with_options(http_client=transport))
            assert (await router.chat(
                [{"role": "user", "content": "Report"}], reasoning_effort="low",
            )).content == "ok"
            return await llm.chat_tools(
                [{"role": "user", "content": "Book"}],
                [{"type": "function", "function": {"name": "book"}}],
                reasoning_effort="medium",
            )

    assert asyncio.run(run()).name == "book"
    assert len(seen) == 2
    assert all("reasoning_effort" not in request for request in seen)


def test_contextual_model_override_applies_within_router_provider(use_settings):
    use_settings(OPENAI_API_KEY="fake", ROO_CONTEXTUAL_MODEL="gpt-4.1")
    assert llm.get_contextual_client().model == "gpt-4.1"
    assert llm.get_router_client().model == "gpt-6.2-sol"


def test_role_retry_limits_and_timeouts_apply_to_requests(monkeypatch, use_settings):
    import httpx

    use_settings(
        OPENAI_API_KEY="fake", ROUTER_TIMEOUT_SECONDS=3, ROUTER_MAX_RETRIES=0,
        LLM_TIMEOUT_SECONDS=9, LLM_MAX_RETRIES=1,
    )
    requests = []

    async def send(request):
        path = request.url.path
        requests.append((path, request.extensions["timeout"]["read"]))
        if sum(previous == path for previous, _ in requests) == 1:
            return httpx.Response(503, headers={"retry-after": "0.01"}, json={"error": {"message": "retry"}})
        return httpx.Response(200, json={"model": "fake", "choices": [{"message": {"content": "ok"}}]})

    async def run():
        import openai

        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as transport:
            for client in (llm.get_router_client(), llm.get_default_client()):
                monkeypatch.setattr(client, "client", client.client.with_options(http_client=transport))
            messages = [{"role": "user", "content": "test"}]
            tools = [{"type": "function", "function": {"name": "book"}}]
            with pytest.raises(openai.InternalServerError):
                await llm.chat_tools(messages, tools)
            assert (await llm.chat(messages)).content == "ok"

    asyncio.run(run())
    assert requests == [
        ("/v1/responses", 3),
        ("/v1/chat/completions", 9),
        ("/v1/chat/completions", 9),
    ]


def test_contextual_eval_model_override_uses_its_endpoint(monkeypatch, use_settings):
    use_settings(OPENAI_API_KEY="fake", GOOGLE_API_KEY="fake")
    model = "gemini-3.5-flash-lite"
    gemini_client = llm.get_contextual_client(model)
    seen = []

    async def tools_call(messages, tools, **kwargs):
        seen.append(gemini_client.model)
        return llm.ToolCall(name="respond", arguments={})

    monkeypatch.setattr(gemini_client, "chat_tools", tools_call)
    assert "generativelanguage" in _base_url(gemini_client)
    result = asyncio.run(llm.contextual_chat_tools([], [], model=model))
    assert result.name == "respond"
    assert seen == [model]
    assert llm.get_contextual_client() is llm.get_router_client()
