import functools
import os
import sys
import threading
import time
from types import ModuleType

from dotenv import load_dotenv

from langchain.agents import create_agent
from client.mcp_hub import McpHub
from config.settings import load_config, PROVIDER_DEFAULTS

# Kept apart from this module, like in servers/access.py: when a project file changes,
# Streamlit loads all of them again, and the servers would be started a second time.
_shared = sys.modules.setdefault("mediamcp_shared", ModuleType("mediamcp_shared"))
_hub_lock = vars(_shared).setdefault("hub_lock", threading.Lock())


def get_llm_model(config):
    """
    Instantiate the appropriate LangChain chat model based on config settings.
    Supports OpenAI, OpenRouter, Anthropic, Groq, Google Gemini, Ollama, and Custom OpenAI-compatible endpoints.
    """
    provider = (config.llm_provider or "openai").lower()
    model_name = config.llm_model or ""
    base_url = (config.llm_base_url or "").strip()
    # None means "provider default" — omit the param so the provider decides.
    raw_temp = getattr(config, "llm_temperature", None)
    temperature = None if raw_temp is None else float(raw_temp)
    temp_kwargs = {} if temperature is None else {"temperature": temperature}

    # Resolve API Key: prioritize provider-specific key in config, then fallback to environment
    api_key = (config.get_api_key_for_provider(provider) or config.llm_api_key or "").strip()
    preset = PROVIDER_DEFAULTS.get(provider, PROVIDER_DEFAULTS["custom"])
    env_var = preset.get("env_key")
    if not api_key and env_var:
        api_key = (os.getenv(env_var) or "").strip()

    # Ollama and Custom do not require an API key
    if provider == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(
            model=model_name,
            base_url=(base_url or "http://localhost:11434").rstrip("/").removesuffix("/v1"),
            num_ctx=config.llm_context_length,
            client_kwargs={"headers": {"Authorization": f"Bearer {api_key}"}} if api_key else {},
            **temp_kwargs,
        )

    if provider == "custom":
        effective_base_url = base_url or "http://localhost:8000/v1"
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(
            model=model_name,
            api_key=api_key or "custom",
            base_url=effective_base_url,
            **temp_kwargs,
        )

    if not api_key:
        provider_name = preset.get("name", provider.title())
        raise ValueError(
            f"API key for {provider_name} is required. Please enter your API key in the AI Config panel in the sidebar."
        )

    if not model_name.strip():
        provider_name = preset.get("name", provider.title())
        raise ValueError(
            f"Please select a model for {provider_name} in the AI Config panel in the sidebar."
        )

    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI
        return ChatGoogleGenerativeAI(
            model=model_name,
            google_api_key=api_key,
            max_retries=0,
            **temp_kwargs,
        )

    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic
        # Only another address than the official one, which would win over ANTHROPIC_BASE_URL.
        own = {"base_url": base_url} if base_url and base_url.rstrip("/") != preset["base_url"] else {}
        return ChatAnthropic(
            model=model_name,
            api_key=api_key,
            **own,
            **temp_kwargs,
        )

    if provider == "groq":
        effective_base_url = base_url or "https://api.groq.com/openai/v1"
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(
            model=model_name,
            api_key=api_key,
            base_url=effective_base_url,
            **temp_kwargs,
        )

    if provider == "openrouter":
        effective_base_url = base_url or "https://openrouter.ai/api/v1"
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(
            model=model_name,
            api_key=api_key,
            base_url=effective_base_url,
            **temp_kwargs,
        )

    # Default: OpenAI
    effective_base_url = base_url or None
    from langchain_openai import ChatOpenAI
    is_reasoning_model = any(model_name.lower().startswith(p) for p in ("o1", "o3"))
    kwargs = dict(temp_kwargs)
    if is_reasoning_model:
        kwargs.pop("temperature", None)
    return ChatOpenAI(
        model=model_name,
        api_key=api_key,
        base_url=effective_base_url,
        **kwargs,
    )


def config_fingerprint(config) -> tuple:
    """Hashable fingerprint of the LLM settings — for init_agent, so that a change makes a new one."""
    import hashlib
    provider = (config.llm_provider or "").lower()
    try:
        api_key = config.get_api_key_for_provider(provider) or config.llm_api_key or ""
    except Exception:
        api_key = ""
    key_hash = hashlib.sha256(api_key.strip().encode()).hexdigest()[:12] if api_key else ""
    raw_temp = getattr(config, "llm_temperature", None)
    try:
        temp_fp = "default" if raw_temp is None else float(raw_temp)
    except (TypeError, ValueError):
        temp_fp = "default"
    return (
        provider,
        (config.llm_model or "").strip(),
        (config.llm_base_url or "").strip(),
        temp_fp,
        config.llm_context_length,
        key_hash,
    )


def get_hub() -> McpHub:
    """The one set of MCP connections, shared by every page and answer."""
    with _hub_lock:
        if "hub" not in vars(_shared):
            _shared.hub = McpHub()
        return _shared.hub


def _keep_last(seconds: float):
    """Keep what a function made for its last argument, for some time. `clear()` forgets it."""

    def decorate(make):
        lock, kept = threading.Lock(), {}

        @functools.wraps(make)
        def get(key=None):
            with lock:  # Two pages that ask at the same time get the same one.
                if key not in kept or time.monotonic() - kept[key][1] > seconds:
                    made = make(key)
                    kept.clear()
                    kept[key] = made, time.monotonic()
                return kept[key][0]

        def clear():
            with lock:  # One that is being made still has the old settings.
                kept.clear()

        get.clear = clear
        return get

    return decorate


@_keep_last(seconds=3600)
def init_agent(cache_key=None):
    """
    Build the agent from the configured model and the connected servers' tools. Raises an
    error if that fails, which isn't kept. As `cache_key`, pass config_fingerprint()
    together with the hub's version.
    """
    load_dotenv()
    config = load_config()
    print(f"[init_agent] provider={config.llm_provider} model={config.llm_model}")
    from client.asking import AskFirst, ask_user  # These use this module themselves.
    from client.chat_search import search_chat
    from client.direct_images import ChatContext, DirectImages, OpenedPhotos
    from client.memory import FitToolResults

    tools = get_hub().tools()
    taken = {tool.name for tool in tools}
    tools = [*tools, *(ours for ours in (search_chat, ask_user) if ours.name not in taken)]
    middleware = [AskFirst(), DirectImages(), FitToolResults(), OpenedPhotos()]
    if (config.llm_provider or "").lower() == "anthropic":
        # Claude only reuses what it has read before when asked.
        from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
        middleware.append(AnthropicPromptCachingMiddleware())
    return create_agent(
        model=get_llm_model(config),
        tools=tools,
        middleware=middleware,
        context_schema=ChatContext,
    )
