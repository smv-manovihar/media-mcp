"""
Send attached images straight to chat models that can see them.

Models that can't see images keep using the inspect_image tool instead.
"""
import base64
import io
import time
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

import requests
from PIL import Image, ImageOps

from client.agent import get_llm_model
from config.settings import PROVIDER_DEFAULTS, resolve_api_key
from helpers.helpers import IMAGE_EXTENSIONS

MAX_IMAGES = 5  # Per request, newest first. Every image costs tokens each time.
MAX_OPENED = 12  # Photos that the assistant opened itself, in one answer.
IMAGE_TOKENS = 1500  # Roughly, for one image.
MAX_SIDE = 1568  # Pixels. Models shrink larger images themselves.
RETRY_AFTER = 60  # Seconds before asking again when the answer was unknown.
_known = {}  # Model settings -> (answer, when it was found)


def accepts_images(config) -> bool:
    """Whether the chosen chat model should get images directly."""
    if config.llm_image_input != "auto":
        return config.llm_image_input == "always"
    return bool(detect_image_support(config))


def most_opened(config, attached: int, limit: int) -> int:
    """
    How many photos the assistant may look at itself, next to the attached ones. None
    unless Visual AI is on with the same provider: photos that the user didn't attach
    only go where the user has agreed to send them.
    """
    if not config.vision_enabled or (config.vision_provider or config.llm_provider) != config.llm_provider:
        return 0
    if not accepts_images(config):
        return 0
    accepted = 5 if config.llm_provider == "groq" else MAX_IMAGES + MAX_OPENED  # Per request.
    return max(0, min(MAX_OPENED, accepted - attached, limit // 4 // IMAGE_TOKENS))


def detect_image_support(config) -> Optional[bool]:
    """Ask the provider whether the model sees images. None means unknown."""
    key = (config.llm_provider, config.llm_model, config.llm_base_url)
    answer, asked = _known.get(key, (None, float("-inf")))
    if answer is None and time.monotonic() - asked > RETRY_AFTER:
        try:
            answer = _detect(config)
        except Exception as error:
            print(f"[images] Can't tell if {config.llm_model} accepts images: {error}")
        _known[key] = (answer, time.monotonic())
    return answer


def _detect(config) -> Optional[bool]:
    provider, model = config.llm_provider, config.llm_model
    base_url = (config.llm_base_url or PROVIDER_DEFAULTS[provider]["base_url"]).rstrip("/")

    if provider == "anthropic":
        reply = requests.get(
            f"{base_url.removesuffix('/v1')}/v1/models/{model}",
            headers={"x-api-key": resolve_api_key(config, provider), "anthropic-version": "2023-06-01"},
            timeout=8,
        )
        reply.raise_for_status()
        capabilities = reply.json().get("capabilities") or {}
        return (capabilities.get("image_input") or {}).get("supported")

    if provider == "openrouter":
        reply = requests.get(f"{base_url}/models", timeout=8)
        reply.raise_for_status()
        for entry in reply.json()["data"]:
            if entry["id"] == model:
                return "image" in entry["architecture"]["input_modalities"]
        return None

    if provider == "ollama":
        reply = requests.post(
            f"{base_url.removesuffix('/v1')}/api/show", json={"model": model}, timeout=8
        )
        reply.raise_for_status()
        capabilities = reply.json().get("capabilities")
        return None if capabilities is None else "vision" in capabilities

    if provider == "groq":
        from langchain_groq import ChatGroq

        profile = ChatGroq(model=model, api_key="unused").profile
    else:
        profile = get_llm_model(config).profile
    return (profile or {}).get("image_inputs")


def attached_images(message: dict) -> List[str]:
    """The images on disk that were attached to a chat message."""
    paths = message.get("file_path") or []
    if isinstance(paths, str):
        paths = [paths]
    return [p for p in paths if Path(p).suffix.lower() in IMAGE_EXTENSIONS and Path(p).is_file()]


def newest_images(messages: List[dict]) -> set:
    """The images to send along with a conversation, limited to the newest ones."""
    newest = []
    for message in reversed(messages):
        for path in attached_images(message) if message.get("role") == "user" else []:
            if path not in newest:
                newest.append(path)
    return set(newest[:MAX_IMAGES])


def image_block(path: str) -> Optional[dict]:
    """An image as a LangChain content block, or None if it can't be read."""
    try:
        data = _encode(path, Path(path).stat().st_mtime)
    except Exception as error:
        print(f"[images] Can't read {path}: {error}")
        return None
    return {"type": "image", "base64": data, "mime_type": "image/jpeg"}


@lru_cache(maxsize=32)
def _encode(path: str, modified: float) -> str:
    """Turn upright, shrink and convert to JPEG, which every provider accepts."""
    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image)
        image.thumbnail((MAX_SIDE, MAX_SIDE))
        if image.has_transparency_data:
            image = image.convert("RGBA")
            background = Image.new("RGBA", image.size, "white")
            image = Image.alpha_composite(background, image)
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=88)
    return base64.b64encode(buffer.getvalue()).decode("ascii")
