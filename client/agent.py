import streamlit as st
import os
from dotenv import load_dotenv

from langchain.agents import create_agent
from client.mcp_hub import McpHub
from config.settings import load_config, PROVIDER_DEFAULTS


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
        return ChatAnthropic(
            model=model_name,
            api_key=api_key,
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
    """Hashable fingerprint of the LLM settings — used as Streamlit cache key."""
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


@st.cache_resource(show_spinner=False, on_release=McpHub.close)
def get_hub() -> McpHub:
    """The one set of MCP connections, shared by every browser tab."""
    return McpHub()


@st.cache_resource(ttl=3600, show_spinner="Getting the assistant ready…")
def init_agent(cache_key=None):
    """
    Build the agent from the configured model and the connected servers' tools.
    Returns None, after showing why, when that fails.
    NOTE: `cache_key` must NOT start with underscore — Streamlit skips hashing
    underscore-prefixed args, which previously caused stale provider reuse
    (e.g. stuck on Gemini after switching to Groq). Pass config_fingerprint()
    together with the hub's version.
    """
    load_dotenv()
    try:
        config = load_config()
        print(f"[init_agent] provider={config.llm_provider} model={config.llm_model}")
        from client.chat_search import search_chat  # These use this module themselves.
        from client.direct_images import ChatContext, DirectImages, OpenedPhotos
        from client.memory import FitToolResults

        tools = get_hub().tools()
        if search_chat.name not in [tool.name for tool in tools]:
            tools = [*tools, search_chat]
        middleware = [DirectImages(), FitToolResults(), OpenedPhotos()]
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
    except Exception as e:
        st.error(f"Failed to initialize agent: {e}")
    return None
