"""
Use attached files where they already are, instead of copying them.

A browser hands over a file's name and contents but not its folder, so the
original is looked up on this computer. Only a file that has no original here,
such as a pasted screenshot, is saved, until its chat is deleted.
"""
import ctypes
import hashlib
import os
import time
from collections import deque
from pathlib import Path
from typing import Iterable, List, Optional, Union

from config.settings import ATTACHMENTS_DIR, DEFAULT_UPLOADS_DIR, WEB_CACHE_DIR, load_config
from servers.access import holds_settings
from utils import chat_store

SEARCH_SECONDS = 3.0
PASTED_NAME = "image.png"  # What browsers call every pasted image.
UNUSED_AFTER = 3600  # Seconds. A copy can wait this long for its message to be sent.

_CHUNK = 1024 * 1024
_SKIPPED = {
    "$recycle.bin", "system volume information", "windows", "program files", "program files (x86)",
    "programdata", "appdata", "node_modules", "venv", "__pycache__", "site-packages",
}
_ONLINE_ONLY = 0x1000 | 0x40000 | 0x400000  # Opening one would download it, e.g. from OneDrive.


def find_original(
    name: str, content: Union[bytes, memoryview], until: float = float("inf")
) -> Optional[Path]:
    """The file on this computer with this name and exactly these contents."""
    name = Path(name).name
    if name.lower() != PASTED_NAME:
        found = _search(name, content, _places(), until)
        if found:
            return found
    # Copies that older versions made come last, to prefer the real file.
    return _search(name, content, [DEFAULT_UPLOADS_DIR], skip_copies=False)


def _search(
    name: str,
    content: Union[bytes, memoryview],
    places: Iterable[Path],
    until: float = float("inf"),
    skip_copies: bool = True,
) -> Optional[Path]:
    deadline = min(until, time.monotonic() + SEARCH_SECONDS)
    seen = {_key(d) for d in (DEFAULT_UPLOADS_DIR, ATTACHMENTS_DIR, WEB_CACHE_DIR)} if skip_copies else set()
    for place in places:
        folders = deque([str(place)])
        while folders:
            if time.monotonic() > deadline:
                return None
            folder = folders.popleft()
            if _key(folder) in seen:
                continue
            seen.add(_key(folder))
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if not entry.name.startswith(".") and entry.name.lower() not in _SKIPPED:
                            folders.append(entry.path)
                    elif entry.name.lower() == name.lower() and _is_same(entry, content):
                        return Path(entry.path).resolve()
                except OSError:
                    continue
    return None


def _key(path: Union[str, Path]) -> str:
    return os.path.normcase(os.path.abspath(path))


def _is_same(entry: os.DirEntry, content: Union[bytes, memoryview]) -> bool:
    details = entry.stat()
    if details.st_size != len(content) or getattr(details, "st_file_attributes", 0) & _ONLINE_ONLY:
        return False
    if holds_settings(entry.path):
        return False  # The tools can never read it there.
    with open(entry.path, "rb") as file:
        position = 0
        while chunk := file.read(_CHUNK):
            if chunk != content[position : position + len(chunk)]:
                return False
            position += len(chunk)
    return position == len(content)


def _places() -> List[Path]:
    """Where to look, starting with the likeliest: a folder is searched only once."""
    config = load_config()
    return [
        *config.user_allowed_paths,
        *_personal_folders(),
        *_other_drives(),
        Path.home(),
    ]


def _personal_folders() -> List[Path]:
    home = Path.home()
    folders = [home / n for n in ("Downloads", "Desktop", "Pictures", "Documents", "Videos", "Music")]
    if os.name == "nt":  # They can be moved, for example into OneDrive.
        import winreg

        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as names:
                for value in ("Desktop", "My Pictures", "Personal", "My Video", "My Music"):
                    try:
                        folders.append(Path(os.path.expandvars(winreg.QueryValueEx(names, value)[0])))
                    except OSError:
                        continue
        except OSError:
            pass
    return folders


def _other_drives() -> List[Path]:
    """Built-in drives besides the Windows one, which is mostly programs."""
    if os.name != "nt":
        return []
    fixed = 3
    system = os.environ.get("SystemDrive", "C:").upper()
    drives = [f"{letter}:" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
    return [
        Path(f"{drive}\\") for drive in drives
        if drive != system and ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\") == fixed
    ]


def save_copy(name: str, content: Union[bytes, memoryview]) -> Path:
    """Keep a file that has no original here, once however often it is attached."""
    remove_unused_copies(UNUSED_AFTER)
    path = ATTACHMENTS_DIR / hashlib.sha256(content).hexdigest()[:16] / Path(name).name
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.touch()
    else:
        path.write_bytes(content)
    return path.resolve()


def is_copy(path: Union[str, Path]) -> bool:
    """Whether the app made this file, as opposed to it being the user's own."""
    real_path = Path(path).resolve()
    return any(real_path.is_relative_to(d.resolve()) for d in (ATTACHMENTS_DIR, DEFAULT_UPLOADS_DIR))


def remove_unused_copies(older_than: float = 0) -> None:
    """Delete the saved copies that no chat has any more."""
    if not ATTACHMENTS_DIR.is_dir():
        return
    used = {_key(p) for p in chat_store.attached_paths()}
    for file in ATTACHMENTS_DIR.glob("*/*"):
        try:
            if _key(file.resolve()) not in used and time.time() - file.stat().st_mtime >= older_than:
                file.unlink()
                file.parent.rmdir()  # Fails while it holds the same file by another name.
        except OSError:
            continue  # Or it is still open somewhere; the next time will do.
