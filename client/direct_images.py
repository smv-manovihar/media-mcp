"""Let chat models that can see look at photos themselves, instead of reading a description."""
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from client.image_input import image_block
from helpers.helpers import IMAGE_EXTENSIONS
from servers.access import safe_path, shown

INSPECT_TOOL = "inspect_image"
_IMAGE_NAME = re.compile(
    r"\w(?:" + "|".join(re.escape(ext) for ext in sorted(IMAGE_EXTENSIONS)) + r")\b", re.IGNORECASE
)


def _key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


@dataclass(frozen=True)
class ChatContext:
    """What the agent needs to know about one request."""

    shown_images: frozenset = frozenset()  # Photos included in the conversation.
    names_other_image: bool = False  # The user mentions a photo that isn't included.
    chat_id: str = ""  # Empty when the chat isn't saved.
    limit: int = 0  # How many tokens the model can read at once, if known.
    photos: int = 0  # How many photos inspect_image may show it. None if it can't see.
    asking: Any = None  # Asks the user, see client/asking.py. None if nobody can answer.

    @classmethod
    def create(cls, text: str, images: Iterable[str], **more) -> "ChatContext":
        rest = (text or "").lower()
        for path in images:
            rest = rest.replace(os.path.basename(path).lower(), "")
        return cls(frozenset(map(_key, images)), bool(_IMAGE_NAME.search(rest)), **more)


class DirectImages(AgentMiddleware):
    """
    Offers inspect_image only when there can be a photo the model hasn't seen:
    the user names one, or another tool has just returned something. Telling the
    model isn't enough, since small models call the tool regardless.
    """

    async def awrap_model_call(self, request, handler):
        context = request.runtime.context
        if context and context.shown_images and not context.names_other_image:
            for message in reversed(request.messages):
                if isinstance(message, ToolMessage):
                    break
                if isinstance(message, HumanMessage):
                    tools = [t for t in request.tools if getattr(t, "name", "") != INSPECT_TOOL]
                    request = request.override(tools=tools)
                    break
        return await handler(request)

    async def awrap_tool_call(self, request, handler):
        call, context = request.tool_call, request.runtime.context
        path = call["args"].get("path")
        if (
            call["name"] == INSPECT_TOOL
            and context
            and isinstance(path, str)
            and _key(path) in context.shown_images
        ):
            return ToolMessage(
                "This photo is already in the conversation, so look at it there. "
                "Use get_media_info for its camera, date or location.",
                name=INSPECT_TOOL,
                tool_call_id=call["id"],
            )
        return await handler(request)


@tool(INSPECT_TOOL)
def _open_photo(path: str, question: str = "") -> Dict[str, Any]:
    """Takes the place of inspect_image for models that can see."""
    return {
        "opened": shown(safe_path(path, reading=True)),
        "note": "The photo follows as an image, so look at it there. "
        "Use get_media_info for its camera, date or location.",
    }


class OpenedPhotos(AgentMiddleware):
    """
    Shows the model the photos that it opens with inspect_image. They come after the
    tool results, like photos from the user, because not every provider accepts images
    in a tool result. The saved steps only have their paths.
    """

    async def awrap_tool_call(self, request, handler):
        call, context = request.tool_call, request.runtime.context
        if call["name"] == INSPECT_TOOL and context and context.photos and _can_open(call["args"].get("path")):
            request = request.override(tool=_open_photo)
        return await handler(request)

    async def awrap_model_call(self, request, handler):
        context = request.runtime.context
        if context and context.photos:
            request = request.override(messages=_with_photos(request.messages, context.photos))
        return await handler(request)


def _can_open(path: Any) -> bool:
    """If not, the real tool says what is wrong."""
    try:
        file = safe_path(path, reading=True)
        return file.is_file() and image_block(str(file)) is not None
    except Exception:
        return False


def _opened(message: BaseMessage) -> str:
    """The photo that this tool result says was opened, if any."""
    if not isinstance(message, ToolMessage) or message.name != INSPECT_TOOL:
        return ""
    try:
        return json.loads(message.text).get("opened") or ""
    except (AttributeError, ValueError):
        return ""


def photos_to_show(messages: List[BaseMessage], most: int) -> Dict[str, int]:
    """The newest opened photos, each with the place of the result that opened it last."""
    opened = {path: place for place, message in enumerate(messages) if (path := _opened(message))}
    newest = sorted(opened.items(), key=lambda item: item[1])[-most:] if most > 0 else []
    return dict(newest)


def _with_photos(messages: List[BaseMessage], most: int) -> List[BaseMessage]:
    show = photos_to_show(messages, most)
    result, photos = [], []
    for place, message in enumerate(messages):
        result.append(message)
        path = _opened(message)
        if path:
            block = image_block(path) if show.get(path) == place else None
            label = path if block else f"{path} (no longer shown, open it again if you need it)"
            photos += [{"type": "text", "text": label}, *([block] if block else [])]
        after = messages[place + 1] if place + 1 < len(messages) else None
        if photos and not isinstance(after, ToolMessage):
            intro = {"type": "text", "text": "[Photos you opened with inspect_image. The user didn't send these.]"}
            result.append(HumanMessage([intro, *photos]))
            photos = []
    return result
