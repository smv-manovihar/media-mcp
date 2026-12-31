"""What the model is sent for an answer: the instructions, and the messages of the chat."""
import datetime
from typing import Any, Dict, List

from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.messages.utils import convert_to_messages

import client.prompts as prompts
from client import working_folder
from client.capabilities import describe_for_model, list_capabilities
from client.image_input import attached_images, image_block
from client.mcp_hub import McpHub
from client.memory import Memory
from servers.access import can_read, shown
from utils.attachments import is_copy


def instructions(config, hub: McpHub, asks: bool = False, folder: str = "", confirms: bool = False) -> SystemMessage:
    """`asks` is whether the assistant can ask with choices and link to places in the app.
    `confirms` is whether the app asks the user before changes.
    `folder` is the one that the user opened for this chat."""
    # Without the time, which every message has. Providers reuse what they have read
    # before up to the first difference, so this would make them read it all again.
    today = datetime.datetime.now().astimezone().strftime(
        "Today's date: %A, %B %d, %Y. The user's time zone is %Z; mention it only when it matters."
    )
    custom = (
        getattr(config, "llm_custom_instructions", None) or getattr(config, "llm_system_prompt", "")
    ).strip()
    base = prompts.build_system_prompt(custom, describe_for_model(list_capabilities(hub)), asks, confirms)
    return SystemMessage("\n\n".join(filter(None, [base, today, working_folder.describe(folder)])))


def to_messages(memory: Memory, images: set) -> List[BaseMessage]:
    """The chat as the model gets it. `images` are the attached ones that it can look at."""
    messages = []
    chosen = ""
    for message in memory.messages:
        if message.get("failed"):
            continue  # An error message, not something the model said.
        content = format_message(message, images)
        if message.get("role", "user") != "user":
            chosen = _choices(message)
        elif chosen:
            content, chosen = _with_note(chosen, content), ""
        if content and memory.note and not messages:
            content = _with_note(memory.note, content)
        if content:
            messages.append((message.get("role", "user"), content))
    return convert_to_messages(messages)


def _choices(answer: Dict[str, Any]) -> str:
    """
    What the user chose while this was answered. It goes with their next message, since models copy
    what their own look like. Permissions aren't in it: a yes for one thing must not read like one for the next.
    """
    lines = []
    for ask in answer.get("asks") or []:
        given = ask.get("answer") or {}
        if ask.get("kind") != "questions" or "answers" not in given:
            continue
        for question, reply in zip(ask.get("questions") or [], given["answers"]):
            picked = [*(reply.get("chosen") or []), *([reply["other"]] if reply.get("other") else [])]
            if picked:
                lines.append(f"- {question.get('question')} -> {', '.join(picked)}")
    return "[While you worked on your last answer, you asked the user, and they chose:\n" + "\n".join(lines) + "]\n" if lines else ""


def _with_note(note: str, content: Any) -> Any:
    """The first message, after what the model should know about the ones before it."""
    if isinstance(content, str):
        return note + content
    return [{"type": "text", "text": note}, *content]


def format_message(msg: Dict[str, Any], images: set = frozenset()) -> Any:
    """
    Format message for agent consumption: when it was sent, what is attached, and
    the text. Only the user's messages, since models copy what theirs look like.
    Attachments listed in `images` are included for the model to look at.
    """
    if msg.get("role", "user") != "user":
        return msg.get("content") or ""

    text = msg.get("content") or ""
    if msg.get("timestamp"):
        text = f"[Sent {msg['timestamp']}]\n{text}"

    uploaded = msg.get("file_path")
    if uploaded and uploaded != "None" and uploaded != ["None"]:
        files = uploaded if isinstance(uploaded, list) else [uploaded]
        uploaded_txt = "".join(f"\n  - {shown(f)}" for f in files)
        blocks = [image_block(p) for p in attached_images(msg) if p in images]
        blocks = [b for b in blocks if b]
        if not all(is_copy(f) for f in files):
            uploaded_txt += "\n  (the user's own files, not copies)"
        if all(can_read(f) for f in files):
            uploaded_txt += (
                "\n  You may read them at exactly these paths, even outside the allowed folders. "
                "Don't look for them anywhere else."
            )
        seen = ""
        if blocks:
            seen = "- The attached images are included below, so look at them directly.\n"
            left_out = [shown(p) for p in attached_images(msg) if p not in images]
            if left_out:
                seen = (
                    f"- {len(blocks)} of the attached images are included below. These are not, so look "
                    f"at them with inspect_image if you need them: {', '.join(left_out)}\n"
                )
        text = (
            f"{text}\n"
            f"---\n"
            f"- Attached files:{uploaded_txt}\n"
            f"{seen}"
        )
        return [{"type": "text", "text": text}, *blocks] if blocks else text
    return text
