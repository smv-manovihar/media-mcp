"""Let the chat model name a chat, in the background, once it is about something."""
import re
import threading
import time
from typing import Callable, Dict, List, Optional, Set

from client.agent import get_llm_model
from config.settings import load_config
from utils import chat_store, database

MAX_NAME = 60
_MESSAGES = 6  # The latest ones, since the subject can change.
_LETTERS = 1000  # Of each message.
_GIVE_UP = 60  # Seconds. A model that takes longer is no longer waited for.

_PROMPT = """Name the conversation below for a list of chats.
Use 2 to 6 words that say what it is about, in the language the user writes in.
Reply with only the name: no quotes, no full stop.
If there is no subject yet, such as only a greeting, reply with only a dash (-).

<conversation>
{conversation}
</conversation>"""

_lock = threading.Lock()
_started: Dict[str, float] = {}  # Chat -> when naming it began
_errors: Dict[str, str] = {}  # Chat -> what to tell the user who asked for a name


# Gets the chat's id when the name has come, or won't come. Runs in the thread that names.
Done = Optional[Callable[[str], None]]


def name_new_chat(chat_id: str, done: Done = None) -> bool:
    """Start naming a chat that only has its first words as a name so far."""
    return not chat_store.is_named(chat_id) and _start(chat_id, False, done)


def suggest_name(chat_id: str, done: Done = None) -> bool:
    """Start replacing a chat's name because the user asked for it."""
    return _start(chat_id, True, done)


def being_named() -> Set[str]:
    """The chats whose name is still on its way."""
    with _lock:
        return {chat for chat, began in _started.items() if time.monotonic() - began < _GIVE_UP}


def take_error(chat_id: Optional[str]) -> Optional[str]:
    """Why the name that the user asked for didn't come, once."""
    with _lock:
        return _errors.pop(chat_id, None)


def _start(chat_id: str, asked: bool, done: Done) -> bool:
    with _lock:
        if time.monotonic() - _started.get(chat_id, float("-inf")) < _GIVE_UP:
            return False
        _started[chat_id] = time.monotonic()
        _errors.pop(chat_id, None)
    threading.Thread(target=_name, args=(chat_id, asked, done), daemon=True).start()
    return True


def _name(chat_id: str, asked: bool, done: Done) -> None:
    error = None
    try:
        before = chat_store.get_session(chat_id)
        conversation = _conversation(chat_store.get_session_messages(chat_id))
        if before and conversation:
            reply = get_llm_model(load_config()).invoke(_PROMPT.format(conversation=conversation))
            name = clean_name(str(reply.text))
            if name:
                chat_store.set_ai_name(chat_id, name, instead_of=before["title"] if asked else None)
                return
        error = "There is nothing to name this chat after yet."
    except Exception as problem:
        print(f"[names] Couldn't name a chat: {problem}")
        error = "The model couldn't name this chat. Try again later, or type a name."
    finally:
        with _lock:
            _started.pop(chat_id, None)
            if error and asked:
                _errors[chat_id] = error
        try:
            if done:
                done(chat_id)  # After the lines above, so that the chat isn't "being named" any more.
        except Exception as problem:
            print(f"[names] Couldn't tell that a chat was named: {problem}")
        finally:
            database.db.close_thread_conn()


def _conversation(messages: List[dict]) -> str:
    lines = []
    for message in [m for m in messages if not m.get("failed")][-_MESSAGES:]:
        text = (message.get("content") or "").strip()[:_LETTERS]
        files = message.get("file_path") or []
        files = [files] if isinstance(files, str) else files
        if files:
            names = ", ".join(re.split(r"[\\/]", f)[-1] for f in files)
            text = f"{text}\n(attached: {names})"
        lines.append(f"{message['role']}: {text}")
    return "\n\n".join(lines)


def clean_name(reply: str) -> str:
    """The name in a model's reply, or nothing if it didn't give one."""
    reply = re.sub(r"<think>.*?(</think>|\Z)", "", reply, flags=re.DOTALL)
    line = next((line.strip() for line in reply.splitlines() if line.strip()), "")
    line = re.sub(r"^(#+\s*|(title|name)\s*:\s*)", "", line.strip("*_ "), flags=re.IGNORECASE)
    line = " ".join(line.strip("*_\"'“”‘’` ").rstrip(".").split())
    if not re.search(r"\w", line):
        return ""
    return line if len(line) <= MAX_NAME else line[: MAX_NAME - 1].rstrip() + "…"
