import json
from pathlib import Path

from config.settings import DEFAULT_ALLOWED_PATHS


class SettingsError(PermissionError):
    """The settings can't be used, so nothing is allowed."""

    def __init__(self, reason, config_file):
        super().__init__(
            f"Every file is blocked, because the settings file is {reason}: {config_file}"
        )
        self.reason = reason


def load_allowed_folders(config_file):
    try:
        data = json.loads(Path(config_file).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SettingsError("missing", config_file) from None
    except (OSError, ValueError) as error:
        raise SettingsError("broken", config_file) from error

    if not isinstance(data, dict):
        raise SettingsError("wrong format", config_file)

    section = data.get("user", data)
    if not isinstance(section, dict):
        raise SettingsError("wrong format", config_file)

    folders = section.get("allowed_paths")
    if not isinstance(folders, list) or not all(
        isinstance(folder, str) for folder in folders
    ):
        raise SettingsError("wrong format", config_file)

    allowed = [Path(folder).expanduser().resolve() for folder in folders]
    for default in DEFAULT_ALLOWED_PATHS:
        default_path = Path(default).expanduser().resolve()
        if default_path not in allowed:
            allowed.append(default_path)
    return allowed


def make_guard(config_file):
    def safe_path(path):
        """Resolve the path and allow it only inside a user-approved folder."""
        real_path = Path(path).expanduser().resolve()
        for folder in load_allowed_folders(config_file):
            if real_path.is_relative_to(folder):
                return real_path
        raise PermissionError(f"Access denied: {real_path}")

    return safe_path
