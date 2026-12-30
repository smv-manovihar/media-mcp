"""The system's own window for choosing folders and files, on the computer the app runs on."""
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Collection, List

# In a program of its own, since such a window must be on a program's main thread.
_WINDOW = """
import sys, tkinter
from tkinter import filedialog
if sys.platform == "win32":
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(1)  # Otherwise it is blurry on many screens.
root = tkinter.Tk()
root.withdraw()
root.attributes("-topmost", True)  # In front of the browser.
root.focus_force()
folder, endings = sys.argv[1], sys.argv[2:]
if endings:
    kinds = [("Files", ["*" + ending for ending in endings])] if any(endings) else []
    chosen = filedialog.askopenfilenames(parent=root, initialdir=folder, title="Choose files", filetypes=kinds)
else:
    chosen = [filedialog.askdirectory(parent=root, initialdir=folder, title="Choose a folder", mustexist=True)]
sys.stdout.buffer.write("\\n".join(map(str, chosen or [])).encode("utf-8"))
"""
_open = threading.Lock()


class NoDialog(Exception):
    """This computer can't show the window; the message says why."""


def choose_paths(files: Collection[str] = (), while_open: Callable[[], None] = lambda: None) -> List[Path]:
    """
    Wait for the user to choose a folder, or one or more files with these endings if
    `files` has any. Nothing if they cancel, or if a window is open already. `while_open` is called again and again,
    and closes the window by raising.
    """
    if not _open.acquire(blocking=False):
        return []
    try:
        try:
            window = subprocess.Popen(
                [sys.executable, "-I", "-c", _WINDOW, str(Path.home()), *sorted(files)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as error:
            raise NoDialog(str(error)) from error
        try:
            while True:
                try:
                    # Also reads what it writes, which could otherwise fill up and block it.
                    chosen, problem = window.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    while_open()
        finally:
            if window.poll() is None:
                window.kill()
                window.communicate()
        if window.returncode:
            raise NoDialog(problem.decode(errors="replace").strip()[-300:])
        return [Path(path).resolve() for path in chosen.decode("utf-8").splitlines() if path]
    finally:
        _open.release()
