"""
The folder that the user opened for a chat. The assistant starts there: short paths are meant from it, as in a
terminal. It allows nothing by itself, so it has to be in one of the folders that may be used anyway.
"""
import os
from pathlib import Path
from typing import Any, Dict, Optional

from config.settings import load_config
from servers.access import holds_settings, shown

# The arguments of our own tools that are paths. Some take a list, and batch_move has them inside its moves.
_PATHS = ("path", "src", "dest", "output_path", "directory", "folder")


class NotUsable(ValueError):
    """Why a folder can't be opened. `outside`: only because it isn't in the allowed ones."""

    def __init__(self, text: str, outside: bool = False):
        super().__init__(text)
        self.outside = outside


def check(text: str) -> Path:
    """The folder, or NotUsable."""
    text = text.strip().strip('"')
    # Just looking at a network path signs in to that server, so only one that is allowed is looked at.
    path = Path(os.path.abspath(os.path.expanduser(text))) if text else None
    if path is None or not Path(os.path.expanduser(text)).is_absolute():
        raise NotUsable("Give the full path of a folder.")
    allowed = [Path(os.path.abspath(os.path.expanduser(str(base)))) for base in load_config().allowed_paths]
    if not any(path.is_relative_to(base) for base in allowed):
        raise NotUsable(f"{path.name or path} is outside your folders.", outside=True)
    try:
        real = path.resolve()
        if not real.is_dir():
            raise NotUsable(f"{path.name or path} isn't there any more, or isn't a folder.")
        # A link in there can lead out of it.
        if holds_settings(real) or not any(real.is_relative_to(base.resolve()) for base in allowed):
            raise NotUsable(f"{path.name or path} can't be used.")
    except OSError:
        raise NotUsable(f"{path.name or path} can't be opened right now.") from None
    return path


def usable(text: str) -> Optional[Path]:
    try:
        return check(text) if text else None
    except NotUsable:
        return None


def full_paths(args: Dict[str, Any], folder: Path) -> Dict[str, Any]:
    """The arguments of one of our tools with short paths made full. Done before anything is asked or checked."""
    changed = {name: _full(value, folder) if name in _PATHS else value for name, value in args.items()}
    if isinstance(args.get("moves"), list):
        changed["moves"] = [full_paths(move, folder) if isinstance(move, dict) else move for move in args["moves"]]
    return changed


def _full(value: Any, folder: Path) -> Any:
    if isinstance(value, list):
        return [_full(item, folder) for item in value]
    if not isinstance(value, str) or not value.strip() or value.startswith("~"):
        return value
    path = Path(value)
    # On Windows, "C:a" and "\a" aren't full either, but they don't mean this folder.
    return value if path.drive or path.root else shown(os.path.normpath(folder / path))


def describe(folder: str) -> str:
    """For the instructions, or "" without one."""
    if not folder:
        return ""
    if not usable(folder):
        return f"The user opened the folder {shown(folder)} for this chat, but it can't be used right now. Tell them if it matters."
    return (
        f"The user opened the folder {shown(folder)} for this chat. Start there: \"here\", \"this folder\" and files named without "
        "a place are in it, and short paths count from it. Give it to photo searches as \"folder\". The other allowed folders can be used too, when the user means them "
        "or nothing fits here. The user can switch folders during the chat, so earlier messages may be about another one. This is the one that counts now."
    )
