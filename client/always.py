"""What the user has allowed for good: kinds of changes that don't need a yes, and what may be read."""
import os
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from client.tool_names import tool_title
from config.settings import load_config, update_config

_KINDS = {"move": "Move files", "write": "Add to files", "edit": "Change text in files"}
_READ = "read:"  # In front of a path, to tell it from a kind of change.


def allows(kind: str) -> bool:
    return bool(kind) and kind in load_config().always_allow


def mode() -> str:
    """For chats without a mode of their own, which only older ones are. See client/asking.py."""
    return "ask" if load_config().ask_first else "go"


def new_mode(here: bool = True) -> str:
    """What a new chat starts with: the mode that was chosen last. Another device can't work without asking that way."""
    last = load_config().last_mode or mode()
    return last if here or last not in ("go", "auto") else "ask"


def new_outside() -> bool:
    """Whether a new chat asks to read files outside the folders. Another device is never asked, whatever this says."""
    from client.asking import asks_to_read  # Which uses this module.

    return asks_to_read(new_mode(), load_config().last_outside)


def remember(mode: Optional[str] = None, outside: Optional[bool] = None) -> None:
    """What new chats start with. Choosing one of the two leaves the other as it is."""
    outside = new_outside() if outside is None else outside

    def change(config: Any) -> None:
        config.last_mode = mode or config.last_mode
        config.last_outside = outside

    config = load_config()
    if (config.last_mode, config.last_outside) != (mode or config.last_mode, outside):
        update_config(change)


def allow(kind: str) -> None:
    def add(config: Any) -> None:
        if kind not in config.always_allow:
            config.always_allow.append(kind)

    update_config(add)


def allow_reading(paths: Iterable[Path]) -> None:
    def add(config: Any) -> None:
        config.always_read += [path for path in paths if path not in config.always_read]

    update_config(add)


def listed() -> List[Dict[str, str]]:
    config = load_config()
    return describe(config.always_allow, config.always_read)


def describe(kinds: Iterable[str], paths: Iterable[Path]) -> List[Dict[str, str]]:
    """What to show, so that each can be taken back by its id."""
    return [
        *({"id": kind, "text": _KINDS.get(kind) or f"Use {tool_title(kind)}", "path": ""} for kind in kinds),
        *({"id": f"{_READ}{path}", "text": "Read", "path": str(path)} for path in paths),
    ]


def without(given: str, kinds: Iterable[str], paths: Iterable[Path]) -> Tuple[List[str], List[Path]]:
    wanted = os.path.normcase(given)
    return [k for k in kinds if k != given], [p for p in paths if os.path.normcase(f"{_READ}{p}") != wanted]


def take_back(given: str) -> None:
    def remove(config: Any) -> None:
        config.always_allow, config.always_read = without(given, config.always_allow, config.always_read)

    update_config(remove)


def forget_server(server_id: str, kept: Iterable[str] = ()) -> Callable[[str], bool]:
    """
    Ask again about the tools of a server that is gone or has become another one, also if a new one gets
    its name. The assistant knows them as "<server>_<tool>"; `kept` are such names that other servers have.
    Gives back what tells whether something was one of them.
    """
    prefix, others = f"{server_id}_", set(kept)

    def gone(kind: str) -> bool:
        return kind.startswith(prefix) and kind not in others

    def remove(config: Any) -> None:
        config.always_allow = [kind for kind in config.always_allow if not gone(kind)]

    update_config(remove)
    return gone
