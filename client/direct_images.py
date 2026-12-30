"""Stop the agent from inspecting photos that the chat model can already see."""
import os
import re
from dataclasses import dataclass
from typing import Iterable

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage, ToolMessage

from helpers.helpers import IMAGE_EXTENSIONS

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

    @classmethod
    def create(cls, text: str, images: Iterable[str]) -> "ChatContext":
        rest = (text or "").lower()
        for path in images:
            rest = rest.replace(os.path.basename(path).lower(), "")
        return cls(frozenset(map(_key, images)), bool(_IMAGE_NAME.search(rest)))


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
