"""
Where to get an API key, easiest and free first, and what to start with.

Prices and limits change, so the notes stay general. The key pages, free plans
and models were checked on the providers' own sites in December 2026.
"""
import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

import requests

from config.settings import (
    PROVIDER_DEFAULTS,
    fetch_provider_models,
    load_config,
    resolve_api_key,
    save_config,
)

OLLAMA_MODEL = "qwen3.5:4b"  # Uses tools, sees photos, and fits an ordinary PC.


@dataclass(frozen=True)
class ProviderGuide:
    id: str
    group: str
    cost: str
    about: str
    steps: Tuple[str, ...]
    link: Tuple[str, str]  # Label, address
    # Models to start with, best first. The last is a pattern in case the others are gone.
    models: Tuple[str, ...]
    pattern: str

    @property
    def name(self) -> str:
        return PROVIDER_DEFAULTS[self.id]["name"]


_CREATE_KEY = "Create an API key and copy it"
_PASTE = "Paste it below"

GUIDES = {
    guide.id: guide
    for guide in (
        ProviderGuide(
            id="gemini",
            group="Recommended",
            cost="Free",
            about="The quickest start: all you need is a Google account. It sees photos. "
            "On the free plan, Google may use what you send, photos included, to improve its products.",
            steps=("Sign in with Google", _CREATE_KEY, _PASTE),
            link=("Get a free key", "https://aistudio.google.com/apikey"),
            models=("gemini-flash-lite-latest", "gemini-flash-latest"),
            pattern=r"^gemini-[\d.]+-flash(-lite)?$",
        ),
        ProviderGuide(
            id="ollama",
            group="Recommended",
            cost="Free, private",
            about="Runs on your own computer, so your chats and photos stay there and there is no key. "
            "It needs a 3.3 GB download, and answers are slow without a good graphics card.",
            steps=(
                "Install Ollama, or update it if you have it already, and start it",
                f"Download a model by running this in a terminal:\n```\nollama pull {OLLAMA_MODEL}\n```",
                "Press Connect",
            ),
            link=("Download Ollama", "https://ollama.com/download"),
            models=(OLLAMA_MODEL, "qwen3.5:latest"),
            pattern=r"qwen3\.5|qwen3-vl|gemma4|ministral-3|qwen3",
        ),
        ProviderGuide(
            id="openrouter",
            group="Also free",
            cost="Free models",
            about="One key for hundreds of models. It starts with a free one, which has a daily limit; "
            "most others need credit. Each model's host has its own privacy rules.",
            steps=("Sign up", _CREATE_KEY, _PASTE),
            link=("Get a free key", "https://openrouter.ai/settings/keys"),
            models=("openrouter/free",),
            pattern=r":free$",
        ),
        ProviderGuide(
            id="groq",
            group="Also free",
            cost="Free plan",
            about="Very fast, but the limits are tight, so expect to wait between questions. "
            "The model it starts with can't see photos.",
            steps=("Sign up", _CREATE_KEY, _PASTE),
            link=("Get a free key", "https://console.groq.com/keys"),
            models=("openai/gpt-oss-120b", "openai/gpt-oss-20b"),
            pattern=r"gpt-oss|qwen|llama-\d",
        ),
        ProviderGuide(
            id="openai",
            group="Paid",
            cost="From $5",
            about="Pay as you go: you add credit first, from $5. A ChatGPT plan usually doesn't cover this.",
            steps=("Sign up", "Add credit under Billing", _CREATE_KEY, _PASTE),
            link=("Get a key", "https://platform.openai.com/api-keys"),
            models=("gpt-6-luna",),
            pattern=r"gpt-[\d.]+-(luna|mini)$",
        ),
        ProviderGuide(
            id="anthropic",
            group="Paid",
            cost="From $5",
            about="Claude models. Pay as you go: you add credit first, from $5. "
            "A Claude Pro plan doesn't cover this.",
            steps=("Sign up", "Add credit under Billing", _CREATE_KEY, _PASTE),
            link=("Get a key", "https://platform.claude.com/settings/keys"),
            models=("claude-haiku-5-5",),
            pattern=r"claude-haiku",
        ),
    )
}


def missing_setup(config) -> Optional[str]:
    """What the chosen provider still needs before it can answer: "key", "model" or nothing."""
    preset = PROVIDER_DEFAULTS.get(config.llm_provider, PROVIDER_DEFAULTS["custom"])
    if preset["requires_api_key"] and not resolve_api_key(config, config.llm_provider):
        return "key"
    return None if (config.llm_model or "").strip() else "model"


def suggest_model(provider: str, models: List[str]) -> str:
    """A well-known model to start with, out of the ones the provider really has."""
    guide = GUIDES.get(provider)
    for name in guide.models if guide else ():
        if name in models:
            return name
    matching = [m for m in models if guide and re.search(guide.pattern, m)]
    if matching:  # The newest: compare the numbers in names as numbers.
        return max(matching, key=lambda m: [int(n) for n in re.findall(r"\d+", m)])
    return models[0] if models else ""


class SetupError(Exception):
    """Why a provider can't be used yet, and what to do about it."""


def connect(provider: str, key: str = "") -> str:
    """
    Check the key, or the saved one if it is empty, then switch to the provider.
    Returns the model it starts with.
    """
    config = load_config()
    preset = PROVIDER_DEFAULTS[provider]
    url = config.get_address_for_provider(provider) or preset["base_url"]
    # A key from an environment variable is used too, but not written to the settings.
    to_save = key.strip() or config.get_api_key_for_provider(provider)
    key = key.strip() or resolve_api_key(config, provider)
    if preset["requires_api_key"] and not key:
        raise SetupError("Paste your key first.")

    models = check(provider, key, url)
    model = config.get_model_for_provider(provider)
    if model not in models:
        model = suggest_model(provider, models)

    # Keep the last provider's own key and model for switching back.
    old = config.llm_provider
    config.set_api_key_for_provider(old, config.get_api_key_for_provider(old))
    config.set_model_for_provider(old, config.get_model_for_provider(old))
    config.switch_provider(provider)
    config.set_api_key_for_provider(provider, to_save)
    config.set_model_for_provider(provider, model)
    save_config(config)
    return model


def check(provider: str, key: str, url: str, name: str = "") -> List[str]:
    """
    The models that `key` gets at `url`, or a SetupError that says what to do. Nothing is saved.
    The provider's own words are never passed on: they can hold the key.
    """
    if provider == "ollama":
        return _ollama_models(url)
    return _models(provider, key, url, name or PROVIDER_DEFAULTS[provider]["name"])


def _models(provider: str, key: str, url: str, name: str) -> List[str]:
    refused = SetupError(f"{name} didn't accept this key. Copy the whole key again, or create a new one.")
    if provider == "openrouter":  # Its list of models is public, so that says nothing about the key.
        try:
            reply = requests.get(f"{url}/key", headers={"Authorization": f"Bearer {key}"}, timeout=8)
        except requests.RequestException:
            raise SetupError(f"Couldn't reach {name}. Check your internet connection.") from None
        if reply.status_code in (401, 403):
            raise refused
    models, error = fetch_provider_models(provider, key, url)
    if error:
        status = re.match(r"HTTP (\d+)", error)
        if status and status[1] in ("400", "401", "403"):
            raise refused
        if status and status[1] == "429":
            raise SetupError(f"{name} is too busy to answer. Try again in a minute.")
        if status:
            raise SetupError(f"Couldn't connect to {name} (HTTP {status[1]}). Check its address, or try again later.")
        if error.startswith(("Connection error", "Could not connect", "Timeout")):
            raise SetupError(f"Couldn't reach {name}. Check that it is running and that you are online.")
        if not error.startswith("No models found"):
            raise SetupError(f"{name} sent something that isn't a list of models. Check its address.")
    if not models:
        raise SetupError(f"{name} has no chat models for this key.")
    return models


def _ollama_models(url: str) -> List[str]:
    """The downloaded models that can use tools, which the assistant can't do without."""
    root = url.rstrip("/").removesuffix("/v1")
    try:
        reply = requests.get(f"{root}/api/tags", timeout=5)
        reply.raise_for_status()
        names = [m["name"] for m in reply.json().get("models", [])]
        details = {
            n: requests.post(f"{root}/api/show", json={"model": n}, timeout=5).json() for n in names
        }
    except (requests.RequestException, ValueError):
        raise SetupError("Ollama isn't running. Start it, then press Connect again.") from None
    if any("capabilities" not in d and "error" not in d for d in details.values()):
        raise SetupError("Your Ollama is too old for this. Update it, then press Connect again.")
    usable = [n for n in names if "tools" in (details[n].get("capabilities") or [])]
    if not usable:
        found = "None of your Ollama models can use tools" if names else "Ollama has no models yet"
        raise SetupError(f"{found}. Run `ollama pull {OLLAMA_MODEL}`, then press Connect again.")
    return usable
