"""Ask the configured vision model about an image."""
import os
from pathlib import Path
from typing import Any, Tuple

from config.key_store import redact
from config.settings import PROVIDER_DEFAULTS


def _extract_llm_text(resp: Any) -> str:
    """Extract plain text from a LangChain chat response (content may be str or blocks)."""
    content = getattr(resp, "content", resp)
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if "text" in item:
                    parts.append(str(item.get("text") or ""))
            else:
                t = getattr(item, "text", None)
                if isinstance(t, str) and t:
                    parts.append(t)
        joined = "".join(parts).strip()
        return joined if joined else str(content).strip()
    return str(content).strip()


def describe_image(file_path: Path, cfg, question: str = "") -> Tuple[str, str]:
    """
    Sends the image to the configured vision-capable LLM.
    Returns (description, status): description is the model text ("" when unavailable),
    status is "ok" or an explicit machine-readable reason ("disabled: ...",
    "not_configured: ...", "no_key: ...", "read_error: ...", "query_failed: ...").
    Uses the dedicated vision provider / API key when set, otherwise falls
    back to the main chat provider.
    """
    import base64

    provider = (
        getattr(cfg, "vision_provider", "") or getattr(cfg, "llm_provider", "") or "openai"
    ).lower()
    model = (getattr(cfg, "vision_model", "") or "").strip()
    if not getattr(cfg, "vision_enabled", False):
        return "", "disabled: vision model is turned off in AI settings (Visual AI)"
    if not model:
        return "", "not_configured: vision model name is empty in AI settings (Visual AI)"

    preset = PROVIDER_DEFAULTS.get(provider, PROVIDER_DEFAULTS.get("custom", {}))

    # Resolve API Key: prioritize provider-specific key in config, then fallback to environment
    api_key = (
        (cfg.get_api_key_for_provider(provider) if hasattr(cfg, "get_api_key_for_provider") else "")
        or ""
    ).strip()
    main_provider = (getattr(cfg, "llm_provider", "") or "").lower()
    if not api_key and provider == main_provider:
        api_key = (getattr(cfg, "llm_api_key", "") or "").strip()
    env_var = preset.get("env_key")
    if not api_key and env_var:
        api_key = (os.getenv(env_var) or "").strip()
    if not api_key and preset.get("requires_api_key", False) and provider != "ollama":
        return "", (
            f"no_key: no API key saved for vision provider '{provider}'. "
            f"Add it under Provider & Credentials, or pick a different vision provider."
        )

    # The provider's own address: its key was entered for that one.
    own = cfg.get_address_for_provider(provider) if hasattr(cfg, "get_address_for_provider") else ""
    base_url = (own or preset.get("base_url", "") or "").strip()

    # Read and base64-encode the image
    try:
        image_bytes = file_path.read_bytes()
        b64_image = base64.b64encode(image_bytes).decode("utf-8")
        suffix = file_path.suffix.lower().lstrip(".")
        mime_map = {
            "jpg": "image/jpeg", "jpeg": "image/jpeg",
            "png": "image/png", "gif": "image/gif",
            "webp": "image/webp", "bmp": "image/bmp",
        }
        mime_type = mime_map.get(suffix, "image/jpeg")
    except Exception as e:
        print(f"[Vision Model Error] Failed to read/encode image '{file_path.name}': {e}")
        return "", f"read_error: could not read image file '{file_path.name}': {e}"

    extra = (question or "").strip()
    if extra:
        prompt = (
            "Answer the following question about this image. Be concise but specific. "
            f"Question: {extra}\n\n"
            "Also give a one-sentence overall description of the scene."
        )
    else:
        prompt = (
            "Describe this image in detail. Include: what is shown, the scene or setting, "
            "notable objects, people, colors, mood, and any readable text. Be concise but thorough."
        )

    try:
        from langchain_core.messages import HumanMessage

        # Standard LangChain multimodal HumanMessage with image_url data URI
        msg = HumanMessage(
            content=[
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime_type};base64,{b64_image}"},
                },
            ]
        )

        if provider == "gemini":
            from langchain_google_genai import ChatGoogleGenerativeAI
            llm = ChatGoogleGenerativeAI(
                model=model,
                google_api_key=api_key,
                temperature=0.1,
            )
            resp = llm.invoke([msg])
            text = _extract_llm_text(resp)
            if text:
                return text, "ok"
            return "", f"empty_response: vision model '{model}' returned no text"

        elif provider == "anthropic":
            from langchain_anthropic import ChatAnthropic
            llm = ChatAnthropic(
                model=model,
                api_key=api_key,
                temperature=0.1,
                **({"base_url": own} if own and own != preset["base_url"] else {}),
            )
            resp = llm.invoke([msg])
            text = _extract_llm_text(resp)
            if text:
                return text, "ok"
            return "", f"empty_response: vision model '{model}' returned no text"

        else:
            # OpenAI / OpenRouter / Groq / Ollama / Custom (OpenAI-compatible)
            from langchain_openai import ChatOpenAI
            kwargs = {"api_key": api_key or "no-key", "temperature": 0.1}
            if base_url:
                kwargs["base_url"] = base_url
            elif provider == "openrouter":
                kwargs["base_url"] = "https://openrouter.ai/api/v1"
            elif provider == "groq":
                kwargs["base_url"] = "https://api.groq.com/openai/v1"
            elif provider == "ollama":
                kwargs["base_url"] = "http://localhost:11434/v1"
                kwargs["api_key"] = "ollama"

            llm = ChatOpenAI(
                model=model,
                **kwargs,
            )
            resp = llm.invoke([msg])
            text = _extract_llm_text(resp)
            if text:
                return text, "ok"
            return "", f"empty_response: vision model '{model}' returned no text"

    except Exception as e:
        e = redact(str(e))
        print(f"[Vision Model Error] Failed to query {provider} vision model '{model}': {e}")
        return "", (
            f"query_failed: vision provider '{provider}' model '{model}' error: {e}. "
            f"Check the model name exists on that provider and the API key is valid."
        )
