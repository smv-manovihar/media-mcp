"""What the built-in servers may touch, and how their tools are labelled."""
import sys
import threading
from collections import Counter, deque
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple, Union

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from config.settings import CONFIG_DIR, CONFIG_FILE_PATH, PROJECT_ROOT, load_config
from utils.folder_guard import SettingsError, make_guard

READ_ONLY = ToolAnnotations(read_only_hint=True)
ADDITIVE = ToolAnnotations(read_only_hint=False, destructive_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)

_in_allowed_folder = make_guard(CONFIG_FILE_PATH)
_config_dir = CONFIG_DIR.resolve()
_project_dir = PROJECT_ROOT.resolve()

# Files and folders the user allowed for the message that is being answered.
# Counted, because two browser tabs can allow the same one at the same time.
# Kept apart from this module: when a project file changes, Streamlit loads all of
# them again for the page, while the running tools go on with the ones they have.
# Each would have its own list then, and the tools would refuse what was allowed.
_shared = sys.modules.setdefault("mediamcp_shared", ModuleType("mediamcp_shared"))
_temporary: Counter = vars(_shared).setdefault("temporary", Counter())
_temporary_lock = vars(_shared).setdefault("temporary_lock", threading.Lock())
# The same for one answer only. Several chats can be answered at once, and what was allowed in
# one mustn't be readable in the others.
_for_answer: Dict[str, Set[Path]] = vars(_shared).setdefault("for_answer", {})
# The answer that is being worked on, and the tool call. Goes along with each call to a
# built-in server, see client/mcp_hub.py, because the tools run in another place.
_working: ContextVar[Tuple[str, str]] = vars(_shared).setdefault("working", ContextVar("working", default=("", "")))
# Answers that the user has stopped. A tool that is busy with many files looks here between them.
_stopped: deque = vars(_shared).setdefault("stopped", deque(maxlen=200))
# The folder that the user opened for the chat of an answer.
_opened: Dict[str, Path] = vars(_shared).setdefault("opened", {})
_ANSWER, _CALL = "mediamcp/answer", "mediamcp/call"


@contextmanager
def allow_reading(paths: Iterable[Union[str, Path]]) -> Iterator[None]:
    """Let the tools read these files, and anything in these folders, for a while."""
    allowed = [Path(p).expanduser().resolve() for p in paths]
    with _temporary_lock:
        _temporary.update(allowed)
    try:
        yield
    finally:
        with _temporary_lock:
            _temporary.subtract(allowed)
            for path in allowed:
                if _temporary[path] <= 0:
                    del _temporary[path]


@contextmanager
def answering(answer: str) -> Iterator[None]:
    """What runs in here works on this answer. What was allowed for it ends with it."""
    token = _working.set((answer, ""))
    try:
        yield
    finally:
        _working.reset(token)
        with _temporary_lock:
            _for_answer.pop(answer, None)
            _opened.pop(answer, None)


def allow_answer(answer: str, paths: Iterable[Union[str, Path]]) -> None:
    """Let the tools read these files and folders while they work on this answer."""
    allowed = {Path(p).expanduser().resolve() for p in paths}
    with _temporary_lock:
        _for_answer.setdefault(answer, set()).update(allowed)


def open_folder(answer: str, folder: Path) -> None:
    """What current_directory says while they work on this answer."""
    with _temporary_lock:
        _opened[answer] = folder


def opened_folder() -> Optional[Path]:
    with _temporary_lock:
        return _opened.get(_working.get()[0])


@contextmanager
def calling(call: str) -> Iterator[None]:
    """What runs in here belongs to this tool call."""
    token = _working.set((_working.get()[0], call))
    try:
        yield
    finally:
        _working.reset(token)


def current_call() -> str:
    """The id of the tool call that is running, or "" if it isn't for one of our answers."""
    return _working.get()[1]


def current_answer() -> str:
    return _working.get()[0]


def stop_answer(answer: str) -> None:
    if answer:
        _stopped.append(answer)


def stop_if_asked() -> None:
    """For between two files: raises an error if the user has stopped the answer."""
    if _working.get()[0] in _stopped:
        raise InterruptedError("The user stopped this. What was done before stays as it is.")


def until_stopped(items: Iterable[Any]) -> Iterator[Any]:
    for item in items:
        stop_if_asked()
        yield item


def note_for_server() -> Dict[str, str]:
    """What to send along with a call to a built-in server."""
    answer, call = _working.get()
    return {_ANSWER: answer, _CALL: call} if answer else {}


class Server(MCPServer):
    """A built-in server, whose tools know which answer they work on."""

    async def call_tool(self, name: str, arguments: Dict[str, Any], context: Any = None):
        note = (context.request_context.meta if context else None) or {}
        token = _working.set((str(note.get(_ANSWER) or ""), str(note.get(_CALL) or "")))
        try:
            return await super().call_tool(name, arguments, context)
        finally:
            _working.reset(token)


def _is_temporary(real_path: Path) -> bool:
    with _temporary_lock:
        allowed_now = [*_temporary, *_for_answer.get(_working.get()[0], ()), *load_config().always_read]
    return any(real_path.is_relative_to(allowed) for allowed in allowed_now)


def shown(path: Union[str, Path]) -> str:
    """
    A path the way tools return it. Forward slashes work on Windows too, and
    unlike backslashes they don't have to be doubled in the model's JSON.
    """
    return Path(path).as_posix()


def holds_settings(path: Union[str, Path]) -> bool:
    """Whether this is the app's config folder, something in it, or one of its .env files."""
    real_path = Path(path).expanduser().resolve()
    return real_path.is_relative_to(_config_dir) or _is_env_file(real_path)


def _is_env_file(real_path: Path) -> bool:
    """A .env file of this app: in its folder, or above it, where load_dotenv also looks."""
    # Windows opens the same file for "name::$DATA" and for trailing dots and spaces.
    name = real_path.name.lower().split(":")[0].rstrip(". ")
    if not (name.endswith(".env") or name.startswith(".env.")) or name.endswith((".example", ".sample")):
        return False
    return real_path.is_relative_to(_project_dir) or _project_dir.is_relative_to(real_path.parent)


def safe_path(path: Union[str, Path], removing: bool = False, reading: bool = False) -> Path:
    """
    Resolve a path and allow it only inside a user-approved folder.

    The app's own config folder and .env files are always off limits, even inside
    an approved folder: it holds API keys, and mcp_servers.json lists commands the app runs.
    Pass removing=True when the path will be moved or deleted, so that a parent
    of the config folder is refused as well.
    Pass reading=True only when nothing is changed. That also accepts what the
    user has allowed for just this message.
    """
    try:
        real_path = _in_allowed_folder(path)
    except SettingsError:
        raise
    except PermissionError:
        real_path = Path(path).expanduser().resolve()
        temporary = _is_temporary(real_path)
        if temporary and not reading:
            raise PermissionError(
                f"Access denied: the user only allowed reading {shown(real_path)}, not changing it"
            ) from None
        if not temporary:
            raise PermissionError(
                f"Access denied: {shown(real_path)} is outside the allowed folders. "
                "Tell the user to add it or its folder in the sidebar under Settings > Allowed Paths, then ask again."
            ) from None
    if holds_settings(real_path) or (removing and _config_dir.is_relative_to(real_path)):
        raise PermissionError(f"Access denied: {shown(real_path)} holds MediaMCP's settings")
    return real_path


def safe_paths(
    paths: Union[str, List[str]], removing: bool = False, reading: bool = False
) -> List[Path]:
    """Apply safe_path to one path or a list of them."""
    if isinstance(paths, str):
        paths = [paths]
    return [safe_path(p, removing=removing, reading=reading) for p in paths]


def can_read(path: Union[str, Path]) -> bool:
    """Whether the tools may read this path right now."""
    try:
        safe_path(path, reading=True)
        return True
    except (OSError, ValueError):
        return False
