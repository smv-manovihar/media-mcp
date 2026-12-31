"""A lock for threads and processes. The system frees it when a process that holds it dies."""
import threading
import uuid
from pathlib import Path
from typing import Callable, Optional

from filelock import FileLock

WAIT = 120  # Seconds.
_ME = uuid.uuid4().hex


class SharedLock:
    def __init__(self, path: Path, wait: float = WAIT, taken_over: Optional[Callable[[], None]] = None):
        """`taken_over` is called, inside the lock, if another process has held it since we last did."""
        self._threads = threading.RLock()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._processes = FileLock(str(path), timeout=wait, thread_local=False)
        self._holder = Path(f"{path}.holder")
        self._taken_over = taken_over
        self._held_before = False

    def __enter__(self):
        self._threads.acquire()
        try:
            self._processes.acquire()
            try:
                self._note_holder()
            except BaseException:
                self._processes.release()
                raise
        except BaseException:
            self._threads.release()
            raise
        return self

    def __exit__(self, *error):
        self._processes.release()
        self._threads.release()

    def _note_holder(self):
        try:
            last = self._holder.read_text()
        except FileNotFoundError:
            last = ""
        if last != _ME:
            if self._held_before and self._taken_over:
                self._taken_over()
            self._holder.write_text(_ME)  # After it, so that a failure is tried again.
        self._held_before = True
