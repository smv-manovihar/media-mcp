"""
Lets an answer wait for the user: for a choice between a few things, for a yes before
something is changed, or for permission to read a file outside the allowed folders.

What is asked and the answers to it are dictionaries that go to the page as they are:

  questions   questions: [{question, header, multiple, options: [{label, description, photo}]}]
              answer: {answers: [{chosen: [label], other}]} or {skipped: true}
  change      what client/permissions.py says about it, and choices
  access      paths: [{path, folder}], sent_to, choices
              answer: {choice: "once", "chat", "always" or "no", instead}

Any of them can also end with {stopped: true}.
"""
import asyncio
import re
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Dict, List, Optional, Set
from urllib.parse import urlparse

from langchain.agents.middleware import AgentMiddleware
from langchain.tools import ToolRuntime, tool
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import ToolMessage
from pydantic import BaseModel, BeforeValidator, Field

from client import always, permissions, working_folder
from client.direct_images import ChatContext
from client.resume import load_steps, save_steps
from config.settings import PROVIDER_DEFAULTS, load_config
from helpers.helpers import IMAGE_EXTENSIONS
from servers import access
from utils import chat_store

ASK_TOOL = "ask_user"
STOP_TIME = 15  # Seconds for a tool to finish the file it is at, once the user stops the answer.
# How a chat changes things, from the strictest: refuse what isn't allowed yet, ask first, go ahead with what loses
# nothing, never ask. Whether it asks to read files outside the folders is a choice of its own, see asks_to_read.
# "look" allows no change at all. It can't be chosen any more, but chats that have it keep it.
MODES = ("deny", "ask", "go", "auto", "look")
MAX_WORDS = 4000  # Letters that the user can write in an answer.

_NO = (
    "The user said no, so this wasn't done. Don't try it in another way. "
    "Go on without it, or say what you can't do without it."
)
_INSTEAD = "The user said no, so this wasn't done. They want this instead: "
_DROPPED = "This wasn't done, because the user wants something else than what you were doing at the same time."
_ONLY_LOOKS = (
    "This wasn't done, because the user has set this chat to only look. Nothing can be changed. "
    "Say what you would do, and that they can choose another mode next to the message field."
)
_NOT_ALLOWED = (
    "This wasn't done, because this chat only does what the user has allowed before, and this isn't allowed. "
    "Don't try it in another way. Say what you would do, and that they can choose another mode next to the message field."
)
_NO_ONE_TO_ASK = "This wasn't done, because there is nobody who can say yes to it here."
_HELD = "This wasn't run, because another change waits for the user's yes. Call it again when you go on."
_UNASKED = "This wasn't run: it needs the user's yes. Call it again, and they are asked."
_AGREED = "The user has now said yes. Call this again now, with exactly the same arguments."
_SKIPPED = "The user skipped this. Go on with what is most likely right and say what you assumed, or stop here."


def asks_to_read(mode: str, chosen: Optional[bool]) -> bool:
    """Whether files outside the folders are asked for, or refused. Until it is chosen, as it was before one could."""
    return mode not in ("deny", "auto") if chosen is None else bool(chosen)


@dataclass
class Allowed:
    """What the user has allowed in one chat. Saved with it, except what is only for one message."""

    chat_id: str = ""
    mode: str = ""  # One of MODES. Without one, the setting for all chats counts.
    outside: Optional[bool] = None  # See asks_to_read.
    folder: str = ""  # That the user opened for this chat, see client/working_folder.py. It allows nothing.
    kinds: Set[str] = field(default_factory=set)  # Of changes, like "move".
    paths: Set[Path] = field(default_factory=set)  # To read, outside the allowed folders.
    once: Dict[str, Set[Path]] = field(default_factory=dict)  # The same for one message, also if it is retried.

    @classmethod
    def in_chat(cls, chat_id: str) -> "Allowed":
        saved = chat_store.get_allowed(chat_id)
        return cls(
            chat_id, saved.get("mode") or "", saved.get("outside"), saved.get("folder") or "",
            set(saved["kinds"]), {Path(path) for path in saved["paths"]},
        )

    @property
    def asks_to_read(self) -> bool:
        return asks_to_read(self.mode or always.mode(), self.outside)

    def save(self) -> None:
        if self.chat_id:
            paths = sorted(str(path) for path in self.paths)
            chat_store.set_allowed(
                self.chat_id,
                {"mode": self.mode, "outside": self.outside, "folder": self.folder, "kinds": sorted(self.kinds), "paths": paths},
            )


@dataclass
class _Waiting:
    ask: Dict[str, Any]
    answer: asyncio.Future
    given: bool = False


class NeedsYes(Exception):
    """
    A change that can't go on until the user has said yes, where the answer can't wait for that.
    It ends the answer, which is continued once they have chosen.
    """

    def __init__(self, name: str, args: Dict[str, Any], change: Dict[str, Any]):
        super().__init__("A change waits for the user's yes.")
        self.name, self.call_args, self.change = name, args, change  # Exception has its own "args".
        self.call_id = ""


class Asking:
    """
    What one answer asks the user, one thing at a time. The answer waits on its own event
    loop, while `give` can be called from any thread.

    `here` says that the user sits at this computer. Only then more files can be opened up.
    """

    can_ask_questions = True  # Whether the assistant is offered ask_user.

    def __init__(self, answer: str, message: str = "", allowed: Optional[Allowed] = None, here: bool = True):
        self._answer = answer
        self._message = message
        self._allowed = allowed or Allowed()
        self.here = here
        self._lock = threading.Lock()
        self._waiting: Dict[str, _Waiting] = {}
        self._one_at_a_time = asyncio.Lock()
        self._said_no: List[Any] = []  # The same thing isn't asked twice in one answer.
        self._new_wishes = 0
        self.folder = working_folder.usable(self._allowed.folder)  # For all of this answer, whatever is chosen meanwhile.

    # --- Asking and waiting ---

    def open(self, kind: str, **details: Any) -> Dict[str, Any]:
        ask = {"id": uuid.uuid4().hex, "kind": kind, **details}
        with self._lock:
            self._waiting[ask["id"]] = _Waiting(ask, asyncio.get_running_loop().create_future())
        return ask

    async def wait(self, ask: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return await self._waiting[ask["id"]].answer
        finally:
            self._close(ask)

    def _close(self, ask: Dict[str, Any]) -> None:
        with self._lock:
            self._waiting.pop(ask["id"], None)

    def give(self, ask_id: str, given: Dict[str, Any]) -> None:
        """Hand in what the user answered. LookupError if nothing waits for it, ValueError if it doesn't fit."""
        with self._lock:
            waiting = self._waiting.get(ask_id)
            if waiting is None or waiting.given:
                raise LookupError(ask_id)
            answer = read_answer(waiting.ask, given)
            waiting.given = True
        future = waiting.answer
        try:
            future.get_loop().call_soon_threadsafe(lambda: future.done() or future.set_result(answer))
        except RuntimeError:  # The answer has just ended.
            raise LookupError(ask_id) from None

    def kind(self, ask_id: str) -> str:
        """What sort of question this is, or "" if nothing waits for it."""
        with self._lock:
            return self._waiting[ask_id].ask["kind"] if ask_id in self._waiting else ""

    async def ask(self, kind: str, **details: Any) -> Dict[str, Any]:
        """Ask from within the agent. The runner hears of it among the agent's own events."""
        ask = self.open(kind, **details)
        try:
            await adispatch_custom_event("ask.started", {"ask": ask})
            answer = await self.wait(ask)
        finally:
            self._close(ask)
        await adispatch_custom_event("ask.ended", {"id": ask["id"], "answer": answer})
        return answer

    async def questions(self, questions: List[Dict[str, Any]]) -> Dict[str, Any]:
        async with self._one_at_a_time:
            return await self.ask("questions", questions=questions)

    # --- Permission ---

    @property
    def opened(self) -> str:
        """The folder that the user opened for this chat, also if it can't be used now."""
        return self._allowed.folder

    @property
    def never_asks(self) -> bool:
        """Before changes. Only for the person at this computer: another device gets "go" in the same chat."""
        return self.here and self._allowed.mode == "auto"

    @property
    def asks_to_read(self) -> bool:
        return self.here and self._allowed.asks_to_read

    @asynccontextmanager
    async def permission(
        self, name: str, args: Dict[str, Any], only_looks: bool, builtin: bool
    ) -> AsyncIterator[Optional[str]]:
        """
        Ask for what this tool call needs. Gives None if it may run, or what to tell the model.

        Models can want several things at once. Those that change something run one after the
        other in here, because what the next one would do can depend on what this one did.
        """
        wishes = self._new_wishes
        async with self._one_at_a_time:
            if self._new_wishes != wishes:
                refusal = _DROPPED
            else:
                refusal = (await self._may_read(name, args) if builtin else None) or await self._may_change(
                    name, args, only_looks, builtin
                )
            if not only_looks:
                yield refusal
                return
        yield refusal

    async def _may_read(self, name: str, args: Dict[str, Any]) -> Optional[str]:
        # If it isn't asked for, the tool itself says that the file is off limits.
        paths = await asyncio.to_thread(permissions.outside_paths, name, args) if self.asks_to_read else []
        if not paths:
            return None
        if paths in self._said_no:
            return _NO
        return self.read_access(paths, await self.ask("access", **access_details(paths)))

    def read_access(self, paths: List[Path], answer: Dict[str, Any]) -> Optional[str]:
        """Do what the user answered about reading these."""
        if answer.get("choice") not in ("once", "chat", "always"):
            return self._no(paths, answer)
        access.allow_answer(self._answer, paths)
        self._allowed.once.setdefault(self._message, set()).update(paths)
        if answer["choice"] == "chat":
            self._allowed.paths.update(paths)
            self._allowed.save()
        elif answer["choice"] == "always":
            always.allow_reading(paths)
        return None

    async def _may_change(self, name: str, args: Dict[str, Any], only_looks: bool, builtin: bool) -> Optional[str]:
        mode = self._allowed.mode or always.mode()
        if mode == "look" and not only_looks:
            return _ONLY_LOOKS
        if self.never_asks:
            return None
        agreed_to = None
        while True:
            change = await asyncio.to_thread(permissions.describe, name, args, only_looks, builtin)
            # It can be a while before the user answers. If it would do something else by then, such
            # as replacing a file that wasn't there before, that needs a yes of its own.
            if not change or _what_it_says(change) == agreed_to:
                return None
            kind = change["group"] if "chat" in change["choices"] else ""
            # Going ahead is about files. A tool of another server could send or buy something.
            if kind and (kind in self._allowed.kinds or always.allows(kind) or (builtin and mode in ("go", "auto"))):
                return None
            if mode == "deny":
                return _NOT_ALLOWED
            if (name, args) in self._said_no:
                return _NO
            answer = await self.ask("change", **change)
            if answer["choice"] == "no":
                return self._no((name, args), answer)
            if answer["choice"] == "chat":
                self._allowed.kinds.add(kind)
                self._allowed.save()
            elif answer["choice"] == "always":
                always.allow(kind)
            agreed_to = _what_it_says(change)

    def _no(self, what: Any, answer: Dict[str, Any]) -> str:
        self._said_no.append(what)
        if answer.get("instead"):
            self._new_wishes += 1
            return _INSTEAD + answer["instead"]
        return _NO


class PageAsking(Asking):
    """
    For a page that can't wait while an answer runs, which is the Streamlit app. The rules for
    changes are the same, but instead of waiting it raises NeedsYes. The user's choice goes to
    the Asking of the answer that goes on, see `continue_after`. Such a page asks nothing else:
    there are no questions, and files outside the folders are refused by the tools.
    """

    can_ask_questions = False

    def __init__(
        self, answer: str, message: str = "", allowed: Optional[Allowed] = None, here: bool = True,
        waited: Optional[NeedsYes] = None, agreed: bool = False,
    ):
        super().__init__(answer, message, allowed, here)
        self._call: tuple = ()
        self._halted = False
        self._yes = None  # For one call, with these arguments, if it still does what the user saw.
        if waited and agreed:
            self._yes = (waited.name, waited.call_args, _what_it_says(waited.change))
        elif waited:
            self._said_no.append((waited.name, waited.call_args))

    @property
    def asks_to_read(self) -> bool:
        return False

    async def _may_change(self, name: str, args: Dict[str, Any], only_looks: bool, builtin: bool) -> Optional[str]:
        if self._halted and not only_looks:
            return _HELD
        self._call = (name, args)  # One at a time, see permission().
        return await super()._may_change(name, args, only_looks, builtin)

    async def ask(self, kind: str, **details: Any) -> Dict[str, Any]:
        yes = (*self._call, _what_it_says(details))
        if self._yes == yes:
            self._yes = None
            return {"choice": "once"}
        self._halted = True
        raise NeedsYes(*self._call, details)


def continue_after(failed: Dict[str, Any], waited: NeedsYes, agreed: Optional[bool]) -> Dict[str, Any]:
    """
    The paused answer, with what the model is told about the call that waited when it goes on.
    Without `agreed`, the user hasn't chosen yet.
    """
    steps = load_steps(failed.get("steps"), True)
    result = _AGREED if agreed else _UNASKED if agreed is None else _NO
    steps = [
        step.model_copy(update={"content": result})
        if isinstance(step, ToolMessage) and step.tool_call_id == waited.call_id else step
        for step in steps
    ]
    return {**failed, "steps": save_steps(steps)}


def _what_it_says(change: Dict[str, Any]) -> str:
    """To compare two of them. How far it got with counting a huge folder says nothing."""
    return re.sub(r"more than [\d,]+", "more than", repr(sorted(change.items())))


def access_details(paths: List[Path]) -> Dict[str, Any]:
    return {
        "paths": [{"path": str(path), "folder": path.is_dir()} for path in paths],
        "sent_to": sent_to(load_config()),
        "choices": ["once", "chat", "always", "no"],
    }


def sent_to(config: Any) -> str:
    """Who gets what the assistant reads, or "" if it stays on this computer."""
    chat = _receiver(config.llm_provider, config.llm_base_url)
    if not chat and config.vision_enabled:  # Photos can go to another model than the words.
        provider = config.vision_provider or config.llm_provider
        return _receiver(provider, config.get_address_for_provider(provider))
    return chat


def _receiver(provider: str, address: str) -> str:
    preset = PROVIDER_DEFAULTS.get(provider, {})
    host = urlparse(address or preset.get("base_url") or "").hostname or ""
    if host in ("localhost", "127.0.0.1", "::1"):
        return ""
    return host if provider in ("ollama", "custom") else preset.get("name") or provider


# --- What the user answered ---


def read_answer(ask: Dict[str, Any], given: Dict[str, Any]) -> Dict[str, Any]:
    """The answer in the form that is saved. Checked, because it comes from outside."""
    if ask["kind"] != "questions":
        if given.get("choice") not in ask["choices"]:
            raise ValueError("Choose one of the answers.")
        instead = _words(given.get("instead")) if given["choice"] == "no" else ""
        return {"choice": given["choice"], "instead": instead}

    if given.get("skipped") is True:
        return {"skipped": True}
    answers = given.get("answers")
    if not isinstance(answers, list) or len(answers) != len(ask["questions"]):
        raise ValueError("Answer each question.")
    answers = [_read_one(question, one) for question, one in zip(ask["questions"], answers)]
    if not any(one["chosen"] or one["other"] for one in answers):
        raise ValueError("Choose something first, or skip the question.")
    return {"answers": answers}


def _read_one(question: Dict[str, Any], given: Any) -> Dict[str, Any]:
    given = given if isinstance(given, dict) else {}
    chosen, other = given.get("chosen") or [], _words(given.get("other"))
    options = question["options"]
    if not isinstance(chosen, list) or not all(type(n) is int and 0 <= n < len(options) for n in chosen):
        raise ValueError("That isn't one of the choices.")
    chosen = sorted(set(chosen))
    if not question["multiple"] and len(chosen) + bool(other) > 1:
        raise ValueError("Choose only one.")
    return {"chosen": [options[n]["label"] for n in chosen], "other": other}


def _words(text: Any) -> str:
    return text.strip()[:MAX_WORDS] if isinstance(text, str) else ""


# --- The tool for questions ---


def _from_words(option: Any) -> Any:
    """Small models often give only the words of an option."""
    return {"label": str(option)} if isinstance(option, (str, int, float)) else option


class Option(BaseModel):
    label: str = Field(min_length=1, description="1 to 6 words")
    description: str = Field("", description="What choosing it means, if the label doesn't say it")
    photo: Optional[str] = Field(None, description="Full path of a photo to show for it, to choose between photos")


class Question(BaseModel):
    question: str = Field(min_length=1, description="The full question, ending in a question mark")
    options: List[Annotated[Option, BeforeValidator(_from_words)]] = Field(
        min_length=2, max_length=8, description="The likeliest first. The user can always write something else"
    )
    multiple: bool = Field(False, description="Whether several can be chosen")
    header: str = Field("", description="The subject in 1 to 3 words, if there are several questions")


@tool(ASK_TOOL)
async def ask_user(
    runtime: ToolRuntime[ChatContext],
    questions: Annotated[List[Question], Field(min_length=1, max_length=4)],
) -> Dict[str, Any]:
    """
    Let the user choose between answers with one click, and wait for it. Use it when you need to know
    which of a few things they mean or want, such as which photos, folder or format. Ask everything you
    need at once. Don't use it for permission to change files: the app asks for that by itself.
    """
    asking = getattr(runtime.context, "asking", None)
    if not asking:  # It isn't offered then, but models sometimes make up a call.
        return {"error": "The user can't choose here. Ask in your answer instead."}
    asked = [question.model_dump() for question in questions]
    for option in (option for question in asked for option in question["options"]):
        option["photo"] = _photo(option["photo"])
    answer = await asking.questions(asked)
    if answer.get("skipped"):
        return {"skipped": True, "note": _SKIPPED}
    return {
        "answers": [
            {"question": question["question"], "chosen": one["chosen"], **({"in_their_words": one["other"]} if one["other"] else {})}
            for question, one in zip(asked, answer["answers"])
        ]
    }


def _photo(path: Optional[str]) -> Optional[str]:
    """Only a photo that the assistant may see. The path comes from the model."""
    try:
        file = access.safe_path(path or "", reading=True)
        return str(file) if path and file.suffix.lower() in IMAGE_EXTENSIONS and file.is_file() else None
    except (OSError, ValueError):
        return None


# --- Between the agent and its tools ---


class AskFirst(AgentMiddleware):
    """Asks the user before a tool changes something or reads outside the allowed folders."""

    async def awrap_model_call(self, request, handler):
        asking = _asking(request)
        if not asking or not asking.can_ask_questions:
            tools = [t for t in request.tools if getattr(t, "name", "") != ASK_TOOL]
            request = request.override(tools=tools)
        return await handler(request)

    async def awrap_tool_call(self, request, handler):
        from client.agent import get_hub  # Which uses this module.
        from client.chat_search import search_chat

        call, asking = request.tool_call, _asking(request)
        name, args = call["name"], call["args"]
        if request.tool in (None, ask_user, search_chat):
            return await handler(request)
        hub = get_hub()
        only_looks, builtin = hub.only_looks(name), hub.is_builtin(request.tool)
        if not asking:
            if only_looks:
                return await handler(request)
            return ToolMessage(_NO_ONE_TO_ASK, name=name, tool_call_id=call["id"], status="error")
        if builtin and asking.folder:
            # Before it is asked for and checked, so that a yes is for the same file that the tool then gets.
            args = working_folder.full_paths(args, asking.folder)
            request = request.override(tool_call={**call, "args": args})
        try:
            async with asking.permission(name, args, only_looks, builtin) as refusal:
                if refusal is None:
                    with access.calling(call["id"]):
                        return await (handler(request) if only_looks or not builtin else self._change(request, handler))
        except NeedsYes as waits:
            waits.call_id = call["id"]
            raise
        await adispatch_custom_event("step.declined", {"name": name, "args": args, "output": refusal})
        return ToolMessage(refusal, name=name, tool_call_id=call["id"], status="error")

    @staticmethod
    async def _change(request: Any, handler: Any) -> Any:
        running = asyncio.ensure_future(handler(request))
        try:
            return await asyncio.shield(running)
        except asyncio.CancelledError:
            # The tool runs somewhere else and would just go on. It ends after the file it is at,
            # and what it did until then is saved with the answer.
            access.stop_answer(access.current_answer())
            await asyncio.wait({running}, timeout=STOP_TIME)
            running.cancel()
            raise


def _asking(request: Any) -> Optional[Asking]:
    return getattr(request.runtime.context, "asking", None)
