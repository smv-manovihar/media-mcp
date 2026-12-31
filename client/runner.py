"""
Answers the last message of a chat, and tells what happens while it does. Drawing it is
up to the page: this knows nothing about one.

Every event is a dictionary that can be sent as JSON:

  run.started      thinking, narration, steps      what a failed answer had, if it goes on from one
  memory.started                                   older messages are being summed up
  memory.ended     ok, until, count, summary       the last message it covers, and how many it covers
  turn.started     turn                            the model was asked
  thinking.delta   text
  text.delta       turn, text
  turn.ended       turn, kind, text                "answer", "narration" (it used tools after it), or
                                                   "dropped": it starts again, so forget the text
  step.started     id, name, title, input, kind    "look" if it only reads, "change" if it may change things
  step.ended       id, state, output, seconds, changes   "success", "error", or "declined" if the user didn't want it
  ask.started      ask                             it waits for the user, see client/asking.py
  ask.ended        id, answer
  run.ended        state, message                  "done" or "failed", and the answer as it was saved
"""
import asyncio
import datetime
import time
import uuid
from contextlib import aclosing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

from client.agent import get_hub
from client.asking import ASK_TOOL, Asking, NeedsYes, access_details, ask_user
from client.chat_search import search_chat
from client.direct_images import ChatContext
from client.image_input import IMAGE_TOKENS, accepts_images, image_block, most_opened, newest_images
from client.memory import Memory, context_limit, count_tokens, fit, is_too_long, learn_limit
from client.model_output import THINKING, explain_error, read_chunk, read_result, token_usage, wants_tools
from client.request import instructions, to_messages
from client.resume import Steps, load_steps, save_steps
from client.tool_names import finished_state, step_title
from config.settings import load_config
from servers import changes
from servers.access import can_read
from utils import chat_store

MAX_STEPS = 60  # A question to the model and running the tools it wants are a step each.
STOPPED = "*(Response stopped by user)*"
WAITING = "*Waiting for your yes. That change hasn't been made.*"

Event = Dict[str, Any]


@dataclass
class Answer:
    """What there is of an answer so far."""

    thinking: str = ""
    narration: str = ""  # What it said before using tools, like "Let me look that up".
    text: str = ""
    turn_text: str = ""  # Said since the model was last asked. What it is, is only known at the end.
    calls: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    asks: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # What came when: thinking, what it said in between, steps and what it asked.
    timeline: List[Dict[str, Any]] = field(default_factory=list)
    usage: Dict[str, int] = field(
        default_factory=lambda: dict.fromkeys(("input_tokens", "output_tokens", "cached_tokens", "total_tokens"), 0)
    )

    @classmethod
    def going_on(cls, failed: Optional[Dict[str, Any]]) -> "Answer":
        """With what a failed answer had, but not its text, which is the error."""
        answer = cls()
        if failed:
            answer.thinking = failed.get("reasoning") or ""
            answer.narration = failed.get("monologue") or ""
            answer.calls = {call["id"]: dict(call) for call in failed.get("tool_calls") or []}
            answer.usage.update(failed.get("token_usage") or {})
            answer.asks = {ask["id"]: ask for ask in failed.get("asks") or []}
            answer.timeline = list(failed.get("timeline") or [])
        return answer

    def saved_calls(self) -> List[Dict[str, Any]]:
        return [
            {
                **{key: call.get(key) for key in ("id", "name", "args", "output", "seconds")},
                "is_error": call.get("is_error", False),
                "status": finished_state(call),
                **({"kind": call["kind"]} if call.get("kind") else {}),
                **({"changes": call["changes"]} if call.get("changes") else {}),
            }
            for call in self.calls.values()
        ]

    def thought(self, words: str) -> None:
        self.thinking += words
        if not self.timeline or self.timeline[-1]["type"] != "thinking":
            self.timeline.append({"type": "thinking", "text": ""})
        self.timeline[-1] = {"type": "thinking", "text": self.timeline[-1]["text"] + words}


class Run:
    """
    One answer. Go through `events()` once, with `aclosing`. To stop, close it or cancel the
    task it runs in: what there is by then is saved, as after any other end, and is in
    `message`. Only if it's stopped before the first event, there is nothing to save.

    `messages` is the chat up to the question. `resume` is a failed answer, which is
    replaced by one that goes on after its steps. Without a `chat_id`, nothing is saved.

    With `asking`, the assistant can ask the user things and the app asks before it changes
    something. `outside` are files that the question names and the assistant can't read yet:
    it asks for them first. Instead of an agent, it can be a function that makes one, so that
    a problem with that becomes a failed answer too.
    """

    def __init__(
        self,
        agent: Any,
        chat_id: Optional[str],
        messages: List[Dict[str, Any]],
        resume: Optional[Dict[str, Any]] = None,
        asking: Optional[Asking] = None,
        outside: Optional[List[Path]] = None,
    ):
        self.answer = Answer.going_on(resume)
        self.message: Optional[Dict[str, Any]] = None
        self._agent = agent
        self._chat_id = chat_id
        self._messages = messages
        self._resume = resume
        self._asking = asking
        self._outside = outside or []
        self.waits: Optional[NeedsYes] = None  # The change that ended the answer, to ask the user about.
        self._config: Any = None
        self._steps: Optional[Steps] = None
        self._turn = 0
        self._uses_tools = False  # In this turn, so its text isn't the answer.

    async def events(self) -> AsyncIterator[Event]:
        state = "stopped"  # Unless it gets to one of the other ends.
        try:
            yield {
                "type": "run.started", "thinking": self.answer.thinking,
                "narration": self.answer.narration, "steps": self.answer.saved_calls(),
            }
            self._config = load_config()
            if self._asking and self._outside:
                async with aclosing(self._ask_to_read(self._outside)) as events:
                    async for event in events:
                        yield event
            if not hasattr(self._agent, "astream_events"):  # A function that makes one.
                self._agent = await asyncio.to_thread(self._agent)
            try:
                async with aclosing(self._ask()) as events:
                    async for event in events:
                        yield event
            except Exception as error:
                if not is_too_long(error):
                    raise
                # It can read less than expected. Go on with less, after the steps that are done.
                learn_limit(self._config, error)
                yield self._end_turn("dropped")
                async with aclosing(self._ask()) as events:
                    async for event in events:
                        yield event
            state = "done"
        except NeedsYes as waits:
            state, self.waits = "failed", waits  # So that it goes on like a failed one.
            self.answer.text += f"\n\n{WAITING}"
        except Exception as error:
            state = "failed"
            self.answer.text += f"\n\n{explain_error(error)}"
        finally:
            self._save(state)
        yield {"type": "run.ended", "state": state, "message": self.message}

    async def _ask_to_read(self, paths: List[Path]) -> AsyncIterator[Event]:
        """Before the model sees the question, because attached photos go with it."""
        if not self._asking.asks_to_read:
            return  # Then the tools say that they are off limits.
        ask = self._asking.open("access", **access_details(paths))
        yield self._asked(ask)
        answer = await self._asking.wait(ask)
        yield self._answered(ask["id"], answer)
        self._asking.read_access(paths, answer)
        question = self._messages[-1]
        files = question.get("file_path") or []
        files = [files] if isinstance(files, str) else files
        named = [str(path) for path in paths if path.is_file() and can_read(path)]
        if set(named) - set(files):
            question["file_path"] = list(dict.fromkeys([*files, *named]))
            if question.get("id"):
                chat_store.set_files(question["id"], question["file_path"])

    # --- One request to the agent ---

    async def _ask(self) -> AsyncIterator[Event]:
        config, hub = self._config, get_hub()
        asks = self._asking is not None and self._asking.can_ask_questions
        system = instructions(
            config, hub, asks=asks, folder=self._asking.opened if self._asking else "", confirms=self._asking is not None,
        )
        tools = [*hub.tools(), search_chat, *([ask_user] if asks else [])]
        pictures = len(newest_images(self._messages))
        if pictures and not accepts_images(config):
            pictures = 0
        size = count_tokens([system], tools=tools) + pictures * IMAGE_TOKENS

        summing_up = asyncio.Event()
        fitting = asyncio.create_task(fit(self._chat_id, self._messages, size, config, summing_up=summing_up.set))
        waiting = asyncio.create_task(summing_up.wait())
        try:
            await asyncio.wait({fitting, waiting}, return_when=asyncio.FIRST_COMPLETED)
            if summing_up.is_set():
                yield {"type": "memory.started"}
            memory = await fitting
        finally:
            fitting.cancel()
            waiting.cancel()
            await asyncio.gather(fitting, waiting, return_exceptions=True)
        if memory.summed_up is not None:
            yield self._memory_ended(memory)

        # A photo allowed for one earlier message isn't read again. Leaves out unreadable ones.
        images = {p for p in newest_images(memory.messages) if can_read(p)}
        images = {p for p in images if image_block(p)} if images and accepts_images(config) else set()
        limit = context_limit(config)
        context = ChatContext.create(
            memory.messages[-1].get("content"),
            images,
            chat_id=self._chat_id or "",
            limit=limit,
            photos=most_opened(config, len(images), limit),
            asking=self._asking,
        )
        messages = [system, *to_messages(memory, images)]
        self._steps = Steps(len(messages), self._steps_before())
        stream = self._agent.astream_events(
            {"messages": [*messages, *self._steps.finished()]},
            version="v2",
            context=context,
            config={"recursion_limit": MAX_STEPS},  # Otherwise astream_events sets it to 25.
        )
        async with aclosing(stream):
            async for event in stream:
                self._steps.follow(event)
                for ours in self._read(event, limit):
                    yield ours

        if self.answer.turn_text.strip():  # It ended in the middle of a turn.
            yield self._end_turn("narration" if self._uses_tools or self.answer.calls else "answer")

    def _steps_before(self) -> list:
        """The steps to go on after: of this answer if it was asked before, or of the one that failed."""
        if self._steps:
            return self._steps.finished()
        if not self._resume:
            return []
        took_them = (self._resume.get("provider"), self._resume.get("model"))
        return load_steps(self._resume.get("steps"), took_them == self._model())

    def _model(self) -> tuple:
        return (getattr(self._config, "llm_provider", "") or "", getattr(self._config, "llm_model", "") or "")

    def _memory_ended(self, memory: Memory) -> Event:
        summary, until = chat_store.get_summary(self._chat_id) if self._chat_id else ("", None)
        ids = [message.get("id") for message in self._messages]
        count = ids.index(until) + 1 if until in ids else 0
        return {"type": "memory.ended", "ok": memory.summed_up, "until": until, "count": count, "summary": summary}

    # --- What LangChain says, in our words ---

    def _read(self, event: Dict[str, Any], limit: int) -> List[Event]:
        kind, data = event.get("event"), event.get("data") or {}
        if kind == "on_chat_model_start":
            dropped = [self._end_turn("dropped")] if self.answer.turn_text else []
            self._uses_tools = False
            return [*dropped, {"type": "turn.started", "turn": self._turn}]
        if kind == "on_chat_model_stream" and data.get("chunk"):
            return self._read_piece(data["chunk"])
        if kind == "on_chat_model_end":
            self._uses_tools = self._uses_tools or wants_tools(data.get("output"))
            self._count_tokens(data.get("output"), limit)
            return [self._end_turn("narration" if self._uses_tools else "answer")]
        if kind == "on_tool_start":
            # Without an end of the turn, the tool shows that its text wasn't the answer.
            ended = [self._end_turn("narration")] if self.answer.turn_text.strip() else []
            self._uses_tools = False
            return [*ended, self._start_step(event)]
        if kind in ("on_tool_end", "on_tool_error"):
            return self._end_step(event)
        if kind == "on_custom_event" and event.get("name") == "ask.started":
            ended = [self._end_turn("narration")] if self.answer.turn_text.strip() else []
            return [*ended, self._asked(data["ask"])]
        if kind == "on_custom_event" and event.get("name") == "ask.ended":
            return [self._answered(data["id"], data["answer"])]
        if kind == "on_custom_event" and event.get("name") == "step.declined":
            return self._declined(data)
        return []

    def _read_piece(self, chunk: Any) -> List[Event]:
        self._uses_tools = self._uses_tools or wants_tools(chunk)
        events = []
        for kind, words in read_chunk(chunk):
            if kind == THINKING:
                self.answer.thought(words)
                events.append({"type": "thinking.delta", "text": words})
            else:
                self.answer.turn_text += words
                events.append({"type": "text.delta", "turn": self._turn, "text": words})
        return events

    def _end_turn(self, kind: str) -> Event:
        text, self.answer.turn_text = self.answer.turn_text, ""
        if kind == "narration" and text.strip():
            self.answer.narration = f"{self.answer.narration}\n\n{text.strip()}".lstrip("\n")
            self.answer.timeline.append({"type": "text", "text": text.strip()})
        elif kind == "answer":
            self.answer.text += text
        self._uses_tools = False
        self._turn += 1
        return {"type": "turn.ended", "turn": self._turn - 1, "kind": kind, "text": text}

    def _count_tokens(self, output: Any, limit: int) -> None:
        used, sums = token_usage(output), self.answer.usage
        if used:
            for name, tokens in used.items():
                sums[name] += tokens
            # How full the model was, which adding up the requests doesn't say.
            sums["context_tokens"] = used["input_tokens"] + used["output_tokens"]
            sums["context_limit"] = limit

    def _start_step(self, event: Dict[str, Any]) -> Event:
        name = event.get("name", "Tool")
        call = {
            "id": event.get("run_id") or f"tc_{len(self.answer.calls)}",
            "name": name,
            "args": (event.get("data") or {}).get("input", {}),
            "output": None,
            "is_error": False,
            "status": "running",
            "started": time.monotonic(),
            # What the model calls it, which is what the tools know.
            "call_id": (event.get("metadata") or {}).get("lc_tool_call_id"),
        }
        return self._add_step(call)

    def _add_step(self, call: Dict[str, Any]) -> Event:
        name = call["name"]
        self.answer.calls[call["id"]] = call
        self.answer.timeline.append({"type": "step", "id": call["id"]})
        only_looks = name in (search_chat.name, ASK_TOOL) or get_hub().only_looks(name)
        call["kind"] = "look" if only_looks else "change"
        return {
            "type": "step.started", "id": call["id"], "name": name, "title": step_title(name, call.get("args")),
            "input": call["args"], "kind": call["kind"],
        }

    def _end_step(self, event: Dict[str, Any]) -> List[Event]:
        data = event.get("data") or {}
        if event["event"] == "on_tool_error":
            output, is_error = str(data.get("error") or ""), True
        else:
            output, is_error = read_result(data.get("output"))
        call = self.answer.calls.get(event.get("run_id")) or next(
            (c for c in self.answer.calls.values() if c["status"] == "running"), None
        )
        if not call:
            return []
        call.update(output=output, is_error=is_error, status="error" if is_error else "success")
        if "started" in call and call["name"] != ASK_TOOL:  # That was the user's time.
            call["seconds"] = round(time.monotonic() - call["started"], 2)
        call["changes"] = changes.take(call.get("call_id") or "")
        return [self._step_ended(call)]

    def _step_ended(self, call: Dict[str, Any]) -> Event:
        return {
            "type": "step.ended", "id": call["id"], "state": finished_state(call),
            "output": call["output"], "seconds": call.get("seconds"), "changes": call.get("changes") or [],
        }

    def _declined(self, data: Dict[str, Any]) -> List[Event]:
        """The user didn't want this step. It is shown all the same, so that nobody wonders."""
        call = {
            "id": uuid.uuid4().hex, "name": data["name"], "args": data["args"],
            "output": data["output"], "is_error": False, "status": "declined",
        }
        return [self._add_step(call), self._step_ended(call)]

    def _asked(self, ask: Dict[str, Any]) -> Event:
        self.answer.asks[ask["id"]] = {**ask, "answer": None}
        self.answer.timeline.append({"type": "ask", "id": ask["id"]})
        return {"type": "ask.started", "ask": ask}

    def _answered(self, ask_id: str, answer: Dict[str, Any]) -> Event:
        self.answer.asks[ask_id]["answer"] = answer
        return {"type": "ask.ended", "id": ask_id, "answer": answer}

    # --- The end ---

    def _save(self, state: str) -> None:
        answer = self.answer
        if state == "stopped":
            if answer.turn_text.strip():  # What was already there to read stays.
                self._end_turn("narration" if self._uses_tools else "answer")
            answer.text += f"\n\n{STOPPED}"
            for call in answer.calls.values():  # One that was cut off can have done a part.
                if call.get("status") == "running":
                    call["changes"] = changes.take(call.get("call_id") or "")
        for ask in answer.asks.values():
            ask["answer"] = ask["answer"] or {"stopped": True}
        content, calls = answer.text.strip(), answer.saved_calls()
        if not content and answer.thinking.strip():
            # Some models give the whole answer as thinking.
            content, answer.thinking = answer.thinking.strip(), ""
            answer.timeline = [entry for entry in answer.timeline if entry["type"] != "thinking"]
        if not content:
            content = (
                "I have executed the requested tools and completed your request." if calls
                else "I processed your request, but no response text was returned."
            )
        provider, model = self._model()
        saved = {
            "content": content,
            "reasoning": answer.thinking,
            "monologue": answer.narration,
            "tool_calls": calls,
            "provider": provider,
            "model": model,
            "token_usage": answer.usage if any(answer.usage.values()) else None,
            "timeline": answer.timeline,
            "asks": list(answer.asks.values()),
        }
        failed, steps = state == "failed", None
        if failed:
            # Without any of its own, it failed before it got to go on after the earlier ones.
            steps = save_steps(self._steps.finished()) if self._steps else (self._resume or {}).get("steps")
        self.message = {
            "role": "assistant", **saved, "failed": failed, "steps": steps,
            "timestamp": datetime.datetime.now().strftime("%B %d, %Y %H:%M:%S"),
        }
        if self._chat_id:
            self.message["id"] = chat_store.add_message(session_id=self._chat_id, role="assistant", **saved)
            if failed:
                chat_store.mark_failed(self.message["id"], steps)
            if self._resume and self._resume.get("id"):
                chat_store.delete_message(self._resume["id"])
