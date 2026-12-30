"""What the built-in servers may touch, and how their tools are labelled."""
import sys
import threading
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Iterable, Iterator, List, Union

from mcp.types import ToolAnnotations

from config.settings import CONFIG_DIR, CONFIG_FILE_PATH
from utils.folder_guard import SettingsError, make_guard

READ_ONLY = ToolAnnotations(read_only_hint=True)
ADDITIVE = ToolAnnotations(read_only_hint=False, destructive_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)

_in_allowed_folder = make_guard(CONFIG_FILE_PATH)
_config_dir = CONFIG_DIR.resolve()

# Files and folders the user allowed for the message that is being answered.
# Counted, because two browser tabs can allow the same one at the same time.
# Kept apart from this module: when a project file changes, Streamlit loads all of
# them again for the page, while the running tools go on with the ones they have.
# Each would have its own list then, and the tools would refuse what was allowed.
_shared = sys.modules.setdefault("mediamcp_shared", ModuleType("mediamcp_shared"))
_temporary: Counter = vars(_shared).setdefault("temporary", Counter())
_temporary_lock = vars(_shared).setdefault("temporary_lock", threading.Lock())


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


def _is_temporary(real_path: Path) -> bool:
    with _temporary_lock:
        return any(real_path.is_relative_to(allowed) for allowed in _temporary)


def shown(path: Union[str, Path]) -> str:
    """
    A path the way tools return it. Forward slashes work on Windows too, and
    unlike backslashes they don't have to be doubled in the model's JSON.
    """
    return Path(path).as_posix()


def holds_settings(path: Union[str, Path]) -> bool:
    """Whether this is the app's config folder or something in it."""
    return Path(path).expanduser().resolve().is_relative_to(_config_dir)


def safe_path(path: Union[str, Path], removing: bool = False, reading: bool = False) -> Path:
    """
    Resolve a path and allow it only inside a user-approved folder.

    The app's own config folder is always off limits, even inside an approved
    folder: it holds API keys, and mcp_servers.json lists commands the app runs.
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
    if real_path.is_relative_to(_config_dir) or (
        removing and _config_dir.is_relative_to(real_path)
    ):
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
