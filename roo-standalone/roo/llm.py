"""
Model-Agnostic LLM Client

Supports multiple LLM providers with a unified async interface.
"""
import json
import inspect
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Callable, Type, TypeVar
from enum import Enum
from functools import lru_cache
import base64

from .config import contextual_llm_provider, get_settings

logger = logging.getLogger(__name__)


class LLMProvider(str, Enum):
    """Supported LLM providers."""
    GEMINI = "gemini"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"


@dataclass
class LLMResponse:
    """Standardized response from LLM."""
    content: str
    model: str
    usage: Optional[Dict[str, int]] = None


@dataclass
class ToolCall:
    """A single tool/function call chosen by the model."""
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    model: str = ""


@dataclass
class AgentResponse:
    """Final text plus the tool trace from a Responses API agent turn."""

    content: str
    model: str
    usage: Optional[Dict[str, int]] = None
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)


class ToolCallParseError(ValueError):
    """The model produced no tool call or unparsable arguments."""

    def __init__(
        self,
        message: str,
        *,
        diagnostics: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.diagnostics = dict(diagnostics or {})


StructuredResponseT = TypeVar("StructuredResponseT")


def _response_value(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _structured_response_diagnostics(response: Any) -> Dict[str, Any]:
    """Return safe response metadata without logging generated content."""

    diagnostics: Dict[str, Any] = {}

    def include(name: str, value: Any) -> None:
        if value is not None and value != "" and value != []:
            diagnostics[name] = value

    include("status", _response_value(response, "status"))
    include("model", _response_value(response, "model"))

    incomplete_details = _response_value(response, "incomplete_details")
    include(
        "incomplete_reason",
        _response_value(incomplete_details, "reason"),
    )
    error = _response_value(response, "error")
    include("error_code", _response_value(error, "code"))

    output_item_types: list[str] = []
    content_item_types: list[str] = []
    for output_item in _response_value(response, "output", []) or []:
        item_type = _response_value(output_item, "type")
        if item_type:
            output_item_types.append(str(item_type))
        for content_item in _response_value(output_item, "content", []) or []:
            content_type = _response_value(content_item, "type")
            if content_type:
                content_item_types.append(str(content_type))
    include("output_item_types", sorted(set(output_item_types)))
    include("content_item_types", sorted(set(content_item_types)))

    usage = _response_value(response, "usage")
    include("input_tokens", _response_value(usage, "input_tokens"))
    include("output_tokens", _response_value(usage, "output_tokens"))
    include("total_tokens", _response_value(usage, "total_tokens"))
    output_details = _response_value(usage, "output_tokens_details")
    include(
        "reasoning_tokens",
        _response_value(output_details, "reasoning_tokens"),
    )
    return diagnostics


class BaseLLMClient(ABC):
    """Abstract base class for LLM clients."""

    @abstractmethod
    async def chat(self, messages: List[Dict[str, str]], **kwargs) -> LLMResponse:
        """Send a chat completion request."""
        pass

    @abstractmethod
    async def embed(self, text: str) -> List[float]:
        """Generate embeddings for text."""
        pass

    async def chat_tools(
        self,
        messages: List[Dict[str, str]],
        tools: List[Dict[str, Any]],
        **kwargs,
    ) -> ToolCall:
        """Send a chat request that must answer with a tool call."""
        raise NotImplementedError(
            f"{type(self).__name__} does not support tool calling yet; "
            "use an OpenAI-compatible provider (openai/gemini) for the router."
        )

    async def agent_with_tools(
        self,
        messages: List[Dict[str, str]],
        tools: List[Dict[str, Any]],
        execute_tool: Callable[[str, Dict[str, Any]], Any],
        **kwargs,
    ) -> AgentResponse:
        """Run model → tool → model until the model emits final text."""
        raise NotImplementedError(
            f"{type(self).__name__} does not support Responses API agents; "
            "use the OpenAI provider for the ward NPCs."
        )


def _is_openai_reasoning_model(model: str) -> bool:
    return model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))


class OpenAIClient(BaseLLMClient):
    """Client for OpenAI API (also used for Gemini via compatibility layer)."""
    
    def __init__(self, api_key: str, model: str, base_url: Optional[str] = None, **request_options):
        from openai import AsyncOpenAI
        
        self.model = model
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url, **request_options)

    def _request_client(self, kwargs: Dict[str, Any]):
        """Apply explicit request bounds without changing unrelated callers."""
        timeout = kwargs.get("timeout")
        if timeout is None or not hasattr(self.client, "with_options"):
            return self.client
        retries = max(0, min(int(kwargs.get("max_retries", 0)), 2))
        return self.client.with_options(timeout=float(timeout), max_retries=retries)
    
    async def chat(self, messages: List[Dict[str, str]], **kwargs) -> LLMResponse:
        """Send chat completion request."""
        model = kwargs.get("model", self.model)
        # Newer OpenAI models (gpt-5+, o-series) have different param requirements
        is_reasoning_model = _is_openai_reasoning_model(model)
        max_tokens_key = "max_completion_tokens" if is_reasoning_model else "max_tokens"
        create_kwargs = {
            "model": model,
            "messages": messages,
            max_tokens_key: kwargs.get("max_tokens", 2048),
            "n": 1,
        }
        # Reasoning models only support temperature=1 (the default), so omit it
        if not is_reasoning_model:
            create_kwargs["temperature"] = kwargs.get("temperature", 0.7)
        if "extra_body" in kwargs:
            create_kwargs["extra_body"] = kwargs["extra_body"]
        if "reasoning_effort" in kwargs and (is_reasoning_model or model.startswith("gemini-")):
            create_kwargs["reasoning_effort"] = kwargs["reasoning_effort"]
        elif model == "gpt-6-luna":
            # Short chat replies share the output budget with reasoning tokens.
            create_kwargs["reasoning_effort"] = "none"
        if kwargs.get("safety_identifier"):
            create_kwargs["safety_identifier"] = kwargs["safety_identifier"]

        response = await self._request_client(kwargs).chat.completions.create(**create_kwargs)
        
        return LLMResponse(
            content=response.choices[0].message.content or "",
            model=response.model,
            usage={
                "prompt_tokens": response.usage.prompt_tokens if response.usage else 0,
                "completion_tokens": response.usage.completion_tokens if response.usage else 0
            }
        )
    
    async def chat_tools(
        self,
        messages: List[Dict[str, str]],
        tools: List[Dict[str, Any]],
        **kwargs,
    ) -> ToolCall:
        """Chat completion that must answer with a tool call.

        Works for OpenAI and for Gemini through the OpenAI-compatibility layer.
        Raises ToolCallParseError when the model returns no/unparsable tool call
        (callers retry once, then fall back).
        """
        model = kwargs.get("model", self.model)
        if model.startswith(("gpt-5", "gpt-6")):
            # Responses defaults tools to strict. Roo's routing schemas include
            # optional arguments and validate the selected tool locally.
            response_kwargs = {
                "model": model, "input": messages, "store": False,
                "tools": [{"type": "function", "strict": False, **tool["function"]} for tool in tools],
                "tool_choice": kwargs.get("tool_choice", "required"),
                "parallel_tool_calls": False,
                "max_output_tokens": kwargs.get("max_tokens", 4096),
                "reasoning": {"effort": kwargs.get("reasoning_effort", "low")},
            }
            if kwargs.get("safety_identifier"):
                response_kwargs["safety_identifier"] = kwargs["safety_identifier"]
            response = await self._request_client(kwargs).responses.create(**response_kwargs)
            call = next((item for item in response.output if item.type == "function_call"), None)
            if call is None:
                raise ToolCallParseError("model_tool_call_missing")
        else:
            is_reasoning_model = _is_openai_reasoning_model(model)
            max_tokens_key = "max_completion_tokens" if is_reasoning_model else "max_tokens"
            # Reasoning models spend completion tokens on internal reasoning before
            # emitting the tool call — give them headroom or they return nothing.
            default_max_tokens = 4096 if is_reasoning_model else 1024
            create_kwargs = {
                "model": model,
                "messages": messages,
                "tools": tools,
                "tool_choice": kwargs.get("tool_choice", "required"),
                max_tokens_key: kwargs.get("max_tokens", default_max_tokens),
                "n": 1,
            }
            if not is_reasoning_model:
                create_kwargs["temperature"] = kwargs.get("temperature", 0.2)
            if "reasoning_effort" in kwargs and (is_reasoning_model or model.startswith("gemini-")):
                create_kwargs["reasoning_effort"] = kwargs["reasoning_effort"]

            if kwargs.get("safety_identifier"):
                create_kwargs["safety_identifier"] = kwargs["safety_identifier"]

            response = await self._request_client(kwargs).chat.completions.create(**create_kwargs)

            message = response.choices[0].message
            tool_calls = getattr(message, "tool_calls", None) or []
            if not tool_calls:
                raise ToolCallParseError("model_tool_call_missing")
            call = tool_calls[0].function
        raw_arguments = call.arguments or "{}"
        try:
            arguments = json.loads(raw_arguments)
        except json.JSONDecodeError as exc:
            raise ToolCallParseError("model_tool_arguments_invalid_json") from exc
        if not isinstance(arguments, dict):
            raise ToolCallParseError("model_tool_arguments_not_object")
        return ToolCall(name=call.name, arguments=arguments, model=response.model)

    async def agent_with_tools(
        self,
        messages: List[Dict[str, str]],
        tools: List[Dict[str, Any]],
        execute_tool: Callable[[str, Dict[str, Any]], Any],
        **kwargs,
    ) -> AgentResponse:
        """Run a bounded Responses API function-calling loop.

        Response output items (including GPT-5 reasoning items) are fed back
        unchanged alongside each function result, as required by the API.
        """
        model = kwargs.get("model", self.model)
        instructions = "\n\n".join(
            message["content"] for message in messages if message.get("role") == "system"
        )
        input_items: List[Any] = [
            {"role": message["role"], "content": message["content"]}
            for message in messages
            if message.get("role") != "system"
        ]
        prompt_tokens = 0
        completion_tokens = 0
        tool_trace: List[Dict[str, Any]] = []
        max_tool_rounds = max(0, min(int(kwargs.get("max_tool_rounds", 2)), 4))

        for round_index in range(max_tool_rounds + 1):
            create_kwargs: Dict[str, Any] = {
                "model": model,
                "instructions": instructions,
                "input": input_items,
                "tools": tools,
                "tool_choice": kwargs.get("tool_choice", "auto"),
                "parallel_tool_calls": False,
                "max_output_tokens": kwargs.get("max_tokens", 700),
            }
            reasoning_effort = kwargs.get("reasoning_effort")
            if reasoning_effort and _is_openai_reasoning_model(model):
                create_kwargs["reasoning"] = {"effort": reasoning_effort}
            if kwargs.get("safety_identifier"):
                create_kwargs["safety_identifier"] = kwargs["safety_identifier"]

            response = await self._request_client(kwargs).responses.create(**create_kwargs)
            usage = getattr(response, "usage", None)
            prompt_tokens += int(getattr(usage, "input_tokens", 0) or 0)
            completion_tokens += int(getattr(usage, "output_tokens", 0) or 0)
            model = getattr(response, "model", model)
            function_calls = [
                item for item in (getattr(response, "output", None) or [])
                if getattr(item, "type", None) == "function_call"
            ]
            if not function_calls:
                return AgentResponse(
                    content=getattr(response, "output_text", "") or "",
                    model=model,
                    usage={
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                    },
                    tool_calls=tool_trace,
                )
            if round_index >= max_tool_rounds:
                raise RuntimeError("ward NPC exceeded the maximum tool-call rounds")

            # Preserve all output items, especially reasoning items from GPT-5.
            input_items.extend(response.output)
            for call in function_calls:
                try:
                    arguments = json.loads(call.arguments or "{}")
                except json.JSONDecodeError as exc:
                    raise ToolCallParseError(
                        "ward_tool_arguments_invalid_json"
                    ) from exc
                if not isinstance(arguments, dict):
                    raise ToolCallParseError("ward_tool_arguments_not_object")
                tool_trace.append({"name": call.name, "arguments": arguments})
                result = execute_tool(call.name, arguments)
                if inspect.isawaitable(result):
                    result = await result
                input_items.append({
                    "type": "function_call_output",
                    "call_id": call.call_id,
                    "output": json.dumps(result, ensure_ascii=False, default=str),
                })

        raise RuntimeError("ward NPC did not produce a final response")

    async def responses_parse(
        self,
        messages: List[Dict[str, str]],
        response_format: Type[StructuredResponseT],
        **kwargs,
    ) -> StructuredResponseT:
        """Parse a Responses API result into a Pydantic model."""
        model = kwargs.get("model", self.model)
        instructions = "\n\n".join(
            message["content"]
            for message in messages
            if message.get("role") == "system"
        )
        input_items = [
            {"role": message["role"], "content": message["content"]}
            for message in messages
            if message.get("role") != "system"
        ]
        create_kwargs: Dict[str, Any] = {
            "model": model,
            "instructions": instructions,
            "input": input_items,
            "text_format": response_format,
            "store": bool(kwargs.get("store", False)),
        }
        reasoning_effort = kwargs.get("reasoning_effort")
        if reasoning_effort and _is_openai_reasoning_model(model):
            create_kwargs["reasoning"] = {"effort": reasoning_effort}
        if kwargs.get("max_output_tokens"):
            create_kwargs["max_output_tokens"] = int(kwargs["max_output_tokens"])
        if kwargs.get("safety_identifier"):
            create_kwargs["safety_identifier"] = kwargs["safety_identifier"]
        response = await self._request_client(kwargs).responses.parse(**create_kwargs)
        parsed = getattr(response, "output_parsed", None)
        if parsed is None:
            diagnostics = _structured_response_diagnostics(response)
            logger.warning(
                "OPENAI_STRUCTURED_RESPONSE_MISSING %s",
                json.dumps(
                    diagnostics,
                    ensure_ascii=True,
                    separators=(",", ":"),
                    sort_keys=True,
                ),
            )
            raise ToolCallParseError(
                "structured_response_missing",
                diagnostics=diagnostics,
            )
        return parsed

    async def embed(self, text: str) -> List[float]:
        """Generate embeddings using OpenAI."""
        response = await self.client.embeddings.create(
            model="text-embedding-ada-002",
            input=text
        )
        return response.data[0].embedding


class AnthropicClient(BaseLLMClient):
    """Client for Anthropic Claude API."""
    
    def __init__(self, api_key: str, model: str = "claude-sonnet-4-6", **request_options):
        from anthropic import AsyncAnthropic
        
        self.model = model
        self.client = AsyncAnthropic(api_key=api_key, **request_options)
    
    async def chat(self, messages: List[Dict[str, str]], **kwargs) -> LLMResponse:
        """Send chat completion request to Claude."""
        # Extract system message if present
        system = None
        chat_messages = []
        
        for msg in messages:
            if msg["role"] == "system":
                system = msg["content"]
            else:
                chat_messages.append(msg)
        
        response = await self.client.messages.create(
            model=kwargs.get("model", self.model),
            max_tokens=kwargs.get("max_tokens", 2048),
            system=system or "You are a helpful assistant.",
            messages=chat_messages
        )
        
        return LLMResponse(
            content=response.content[0].text if response.content else "",
            model=response.model,
            usage={
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens
            }
        )
    
    async def embed(self, text: str) -> List[float]:
        """Claude doesn't support embeddings, fall back to OpenAI."""
        settings = get_settings()
        if settings.OPENAI_API_KEY:
            client = OpenAIClient(settings.OPENAI_API_KEY, "text-embedding-ada-002")
            return await client.embed(text)
        raise ValueError("OpenAI API key required for embeddings with Anthropic")


# Default configurations
DEFAULT_CONFIGS = {
    LLMProvider.GEMINI: {
        "model": "gemini-3.5-flash-lite",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
    },
    LLMProvider.OPENAI: {
        "model": "gpt-6-luna",
        "base_url": None,
    },
    LLMProvider.ANTHROPIC: {
        "model": "claude-sonnet-4-6",
        "base_url": None,
    },
}


def get_llm_client(
    provider: Optional[str] = None,
    *,
    model: Optional[str] = None,
    **request_options,
) -> BaseLLMClient:
    """
    Factory function to get an LLM client.
    
    Args:
        provider: Provider name ("gemini", "openai", "anthropic")
                  Auto-detects based on available API keys if not specified
    
    Returns:
        LLM client instance
    """
    settings = get_settings()
    
    # Auto-detect provider if not specified; LLM_MODEL applies to this default only.
    if provider is None:
        provider = settings.default_llm_provider
        model = model or settings.LLM_MODEL
        request_options.setdefault("timeout", settings.LLM_TIMEOUT_SECONDS)
        request_options.setdefault("max_retries", settings.LLM_MAX_RETRIES)

    provider_enum = LLMProvider(provider.strip().lower())
    config = DEFAULT_CONFIGS[provider_enum]
    model = (model or "").strip() or config["model"]
    
    if provider_enum == LLMProvider.GEMINI:
        if not settings.GOOGLE_API_KEY:
            raise ValueError("GOOGLE_API_KEY not configured")
        return OpenAIClient(
            api_key=settings.GOOGLE_API_KEY,
            model=model,
            base_url=config["base_url"],
            **request_options,
        )
    
    if provider_enum == LLMProvider.OPENAI:
        if not settings.OPENAI_API_KEY:
            raise ValueError("OPENAI_API_KEY not configured")
        return OpenAIClient(
            api_key=settings.OPENAI_API_KEY,
            model=model,
            **request_options,
        )
    
    if provider_enum == LLMProvider.ANTHROPIC:
        if not settings.ANTHROPIC_API_KEY:
            raise ValueError("ANTHROPIC_API_KEY not configured")
        return AnthropicClient(
            api_key=settings.ANTHROPIC_API_KEY,
            model=model,
            **request_options,
        )
    
    raise ValueError(f"Unknown provider: {provider}")


# Singleton client
_default_client: Optional[BaseLLMClient] = None


def get_default_client() -> BaseLLMClient:
    """Get or create the default LLM client."""
    global _default_client
    if _default_client is None:
        _default_client = get_llm_client()
    return _default_client


_router_client: Optional[BaseLLMClient] = None


def get_router_client() -> BaseLLMClient:
    """Tool-calling client for ROUTER_PROVIDER, independent of the default client."""
    global _router_client
    if _router_client is None:
        settings = get_settings()
        _router_client = get_llm_client(
            settings.ROUTER_PROVIDER,
            model=settings.ROUTER_MODEL,
            timeout=settings.ROUTER_TIMEOUT_SECONDS,
            max_retries=settings.ROUTER_MAX_RETRIES,
        )
    return _router_client


@lru_cache(maxsize=4)
def _build_contextual_client(
    provider: str, model: str, timeout: float, max_retries: int,
) -> BaseLLMClient:
    return get_llm_client(provider, model=model, timeout=timeout, max_retries=max_retries)


def get_contextual_client(model: Optional[str] = None) -> BaseLLMClient:
    settings = get_settings()
    model = (model or settings.ROO_CONTEXTUAL_MODEL or "").strip()
    provider = contextual_llm_provider(settings, model)
    if not model or (
        provider == settings.ROUTER_PROVIDER.strip().lower()
        and model == settings.ROUTER_MODEL.strip()
    ):
        return get_router_client()
    return _build_contextual_client(
        provider, model, settings.ROUTER_TIMEOUT_SECONDS, settings.ROUTER_MAX_RETRIES,
    )


async def contextual_chat_tools(
    messages: List[Dict[str, str]], tools: List[Dict[str, Any]], **kwargs
) -> ToolCall:
    client = get_contextual_client(kwargs.pop("model", None))
    return await client.chat_tools(messages, tools, **kwargs)


async def chat(messages: List[Dict[str, str]], **kwargs) -> LLMResponse:
    """Convenience function for quick chat completions."""
    client = get_default_client()
    return await client.chat(messages, **kwargs)


async def chat_tools(
    messages: List[Dict[str, str]],
    tools: List[Dict[str, Any]],
    **kwargs,
) -> ToolCall:
    """Convenience function for tool-calling completions (router v2)."""
    client = get_router_client()
    return await client.chat_tools(messages, tools, **kwargs)


async def embed(text: str) -> List[float]:
    """Convenience function for generating embeddings."""
    client = get_default_client()
    return await client.embed(text)


async def extract_text_from_image(
    *,
    image_bytes: bytes,
    mime_type: str,
    prompt: str,
    model: Optional[str] = None,
) -> str:
    """Extract structured text from an image using an OpenAI vision-capable model."""
    from openai import AsyncOpenAI

    settings = get_settings()
    if not settings.OPENAI_API_KEY:
        raise ValueError("OPENAI_API_KEY not configured")

    image_base64 = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{mime_type};base64,{image_base64}"
    client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
    selected_model = (model or settings.OPENAI_VISION_MODEL).strip()
    token_key = "max_completion_tokens" if _is_openai_reasoning_model(selected_model) else "max_tokens"
    response = await client.chat.completions.create(
        model=selected_model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        **{token_key: 2048},
    )
    return response.choices[0].message.content or ""
