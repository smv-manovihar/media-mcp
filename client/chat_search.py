"""Lets the assistant look up what was said earlier in the chat it is answering."""
import json
import re
from typing import Annotated, Any, Dict, List, Optional

from langchain.tools import ToolRuntime, tool
from pydantic import Field

from client.direct_images import ChatContext
from utils import chat_store, database

MAX_FOUND = 6
EXCERPT = 500  # Letters around the first match.
PART = 8000  # Letters of a message at a time.


@tool
def search_chat(
    runtime: ToolRuntime[ChatContext],
    query: Annotated[str, Field(description="A few words to look for")] = "",
    message: Annotated[Optional[int], Field(description="Number of a message to read in full instead")] = None,
    part: Annotated[int, Field(description="Which part of a long message to read")] = 1,
) -> Dict[str, Any]:
    """
    Look up something from earlier in this chat that you can't see any more: messages, and
    what tools returned. Search with a query, then read a message in full by its number.
    """
    chat_id = runtime.context.chat_id if runtime.context else ""
    if not chat_id:
        return {"error": "This chat isn't saved, so it can't be searched."}
    try:
        messages = chat_store.get_session_messages(chat_id)
    finally:
        database.db.close_thread_conn()  # Tools run in threads that end with the answer.
    if messages and messages[-1]["role"] == "user":
        messages.pop()  # The question that is being answered.
    return _read(messages, message, part) if message is not None else _search(messages, query)


def _search(messages: List[dict], query: str) -> Dict[str, Any]:
    words = set(re.findall(r"\w+", query.lower()))
    if not words:
        return {"error": "Give a few words to look for, or the number of a message."}
    found = []
    for number, message in enumerate(messages, 1):
        text = "" if message.get("failed") else _full_text(message)
        lower = text.lower()
        matches = [word for word in words if word in lower]
        if matches:
            found.append((len(matches), number, message, text, min(map(lower.find, matches))))
    found.sort(key=lambda f: (-f[0], -f[1]))
    return {
        "results": [
            {
                "message": number,
                "from": message["role"],
                "sent": message.get("timestamp"),
                "text": _excerpt(text, first),
            }
            for _, number, message, text, first in found[:MAX_FOUND]
        ],
        "total_found": len(found),
        "messages_in_chat": len(messages),
    }


def _read(messages: List[dict], number: int, part: int) -> Dict[str, Any]:
    if not 1 <= number <= len(messages):
        return {"error": f"There is no message {number}. This chat has {len(messages)} before this one."}
    message = messages[number - 1]
    text = _full_text(message)
    parts = max(1, -(-len(text) // PART))
    part = max(1, min(part, parts))
    return {
        "message": number,
        "from": message["role"],
        "sent": message.get("timestamp"),
        "text": text[(part - 1) * PART : part * PART],
        "part": part,
        "parts": parts,
    }


def _full_text(message: dict) -> str:
    """The text, the attached files, and which tools were used and what they returned."""
    files = message.get("file_path") or []
    lines = [message.get("content") or ""]
    lines += [f"[Attached: {path}]" for path in ([files] if isinstance(files, str) else files)]
    for call in message.get("tool_calls") or []:
        args, output = (_plain(call.get(key)) for key in ("args", "output"))
        lines.append(f"[Tool {call.get('name')} {args} returned: {output}]")
    return "\n".join(lines)


def _plain(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def _excerpt(text: str, first: int) -> str:
    start = max(0, first - EXCERPT // 3)
    end = start + EXCERPT
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")
