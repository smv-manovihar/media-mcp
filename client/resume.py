"""Continue an answer that failed, without repeating the tool calls that were done."""
import json
from typing import Any, Dict, List, Optional

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
    message_chunk_to_message,
    messages_from_dict,
    messages_to_dict,
)

_NOT_RUN = "This wasn't run. Do it now if it's still needed."
_UNKNOWN = "This was cut off, so it may or may not have worked. Check before you do it again."


class Steps:
    """
    Follows the events of an answer, to know what the assistant has asked for and got
    so far. `before` is how many messages come before that in a request to the model.
    """

    def __init__(self, before: int, earlier: List[BaseMessage]):
        self._before = before
        self._done = list(earlier)
        self._asked: Optional[AIMessage] = None  # Wants tools whose results aren't in `_done`.
        self._results: Dict[str, ToolMessage] = {}
        self._tools_started = False

    def follow(self, event: Dict[str, Any]) -> None:
        name, data = event.get("event"), event.get("data") or {}
        if name == "on_chat_model_start":
            requests = (data.get("input") or {}).get("messages") or [[]]
            # Photos that were opened are added to every request again, so they aren't steps.
            steps = [m for m in requests[0][self._before :] if not isinstance(m, HumanMessage)]
            self._done = steps or self._done
            self._asked, self._results, self._tools_started = None, {}, False
        elif name == "on_chat_model_end":
            answer = data.get("output")
            self._asked = answer if getattr(answer, "tool_calls", None) else None
        elif name == "on_tool_start":
            self._tools_started = True
        elif name == "on_tool_end" and isinstance(data.get("output"), ToolMessage):
            self._results[data["output"].tool_call_id] = data["output"]

    def finished(self) -> List[BaseMessage]:
        """What to give the model again. Every tool call in it has a result."""
        if self._asked is None:
            return self._done
        missing = _UNKNOWN if self._tools_started else _NOT_RUN
        results = [
            self._results.get(call["id"])
            or ToolMessage(missing, name=call["name"], tool_call_id=call["id"], status="error")
            for call in self._asked.tool_calls
        ]
        return [*self._done, message_chunk_to_message(self._asked), *results]


def save_steps(steps: List[BaseMessage]) -> Optional[str]:
    """The steps as text, or None if there aren't any."""
    # The artifact is a second copy of the result, which the model never sees.
    steps = [s.model_copy(update={"artifact": None}) if isinstance(s, ToolMessage) else s for s in steps]
    if not steps:
        return None
    try:
        return json.dumps(messages_to_dict(steps))
    except (TypeError, ValueError):
        return json.dumps(messages_to_dict(_plain(steps)), default=str)


def load_steps(saved: Optional[str], same_model: bool) -> List[BaseMessage]:
    """
    `same_model` is whether the model that continues is the one that took the steps.
    Another provider wouldn't accept the extras in them, such as Gemini's signatures.
    """
    try:
        steps = messages_from_dict(json.loads(saved)) if saved else []
    except (KeyError, TypeError, ValueError) as error:
        print(f"[resume] Can't read the saved steps: {error}")
        return []
    return steps if same_model else _plain(steps)


def _plain(steps: List[BaseMessage]) -> List[BaseMessage]:
    return [AIMessage(str(s.text), tool_calls=s.tool_calls) if isinstance(s, AIMessage) else s for s in steps]
