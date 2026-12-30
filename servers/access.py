"""What the built-in servers may touch, and how their tools are labelled."""
from pathlib import Path
from typing import List, Union

from mcp.types import ToolAnnotations

from config.settings import CONFIG_DIR, CONFIG_FILE_PATH
from utils.folder_guard import make_guard

READ_ONLY = ToolAnnotations(read_only_hint=True)
ADDITIVE = ToolAnnotations(read_only_hint=False, destructive_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)

_in_allowed_folder = make_guard(CONFIG_FILE_PATH)
_config_dir = CONFIG_DIR.resolve()


def safe_path(path: Union[str, Path], removing: bool = False) -> Path:
    """
    Resolve a path and allow it only inside a user-approved folder.

    The app's own config folder is always off limits, even inside an approved
    folder: it holds API keys, and mcp_servers.json lists commands the app runs.
    Pass removing=True when the path will be moved or deleted, so that a parent
    of the config folder is refused as well.
    """
    real_path = _in_allowed_folder(path)
    if real_path.is_relative_to(_config_dir) or (
        removing and _config_dir.is_relative_to(real_path)
    ):
        raise PermissionError(f"Access denied: {real_path} holds MediaMCP's settings")
    return real_path


def safe_paths(paths: Union[str, List[str]], removing: bool = False) -> List[Path]:
    """Apply safe_path to one path or a list of them."""
    if isinstance(paths, str):
        paths = [paths]
    return [safe_path(p, removing=removing) for p in paths]
