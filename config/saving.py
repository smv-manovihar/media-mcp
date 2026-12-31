"""
Reading and writing the settings files. The old app and the new one can both be open, and Windows
doesn't replace a file while somebody has it open, so a moment later it is tried again.
"""
import os
import time
from pathlib import Path
from typing import Callable, Optional, TypeVar

T = TypeVar("T")
_AGAIN, _AT_MOST = 0.005, 3  # Seconds. Often, since the moments when nobody has it open can be short.


def _when_free(action: Callable[[], T]) -> T:
    until = time.monotonic() + _AT_MOST
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() >= until:
                raise
        time.sleep(_AGAIN)


def read(path: Path, encoding: Optional[str] = None) -> str:
    return _when_free(lambda: path.read_text(encoding=encoding))


def write(path: Path, text: str, encoding: Optional[str] = None) -> None:
    """In one step, so that nobody ever reads half of it, and a crash can't leave it half written."""
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    with temporary.open("w", encoding=encoding) as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())  # Or a power cut could leave the new name with nothing in it.
    try:
        _when_free(lambda: os.replace(temporary, path))
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
