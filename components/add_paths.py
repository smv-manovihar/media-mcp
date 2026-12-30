"""Add folders or files to a list: with the system's own window, or by typing the path."""
import os
import re
from pathlib import Path
from typing import Collection, Iterable, List

import streamlit as st

from components.file_access import is_this_computer
from utils.path_dialog import NoDialog, choose_paths


ANY_FILE = ("",)  # Every name ends with this.


def add_paths(key: str, have: Iterable[str], files: Collection[str] = ()) -> List[Path]:
    """
    What the user has just chosen and isn't in the list yet: folders, and files whose
    names end with one of `files`.
    """
    chosen = []
    # The window opens on the computer the app runs on, so it is no use to others.
    if is_this_computer() and not st.session_state.get("no_path_dialog"):
        chosen = _choose(key, files)
    chosen = _paste(key, files) or chosen
    listed = {_key(path) for path in have}
    new = [path for path in chosen if _key(path) not in listed]
    if chosen and not new:
        st.toast("That's in the list already.")
    return new


def _key(path) -> str:
    return os.path.normcase(Path(path).expanduser().resolve())


def _choose(key: str, files: Collection[str]) -> List[Path]:
    left, right = st.columns(2, gap="small") if files else (st.container(), None)
    folder = left.button("Add folder", key=f"choose_{key}", width="stretch", help="A folder and everything in it")
    what = "files" if files == ANY_FILE else "photos"
    single = files and right.button(f"Add {what}", key=f"choose_{key}_files", width="stretch", help=f"Only certain {what}")
    if not (folder or single):
        return []
    waiting = st.empty()
    what = what if single else "a folder"
    try:
        # Drawing something also ends this, with the window, if the user clicks elsewhere.
        chosen = choose_paths(files if single else (), lambda: waiting.caption(f"Choose {what} in the window that opened."))
    except NoDialog as error:
        print(f"[paths] No window to choose {what}: {error}")
        st.session_state.no_path_dialog = True
        st.rerun()
    waiting.empty()
    return chosen


def _paste(key: str, files: Collection[str]) -> List[Path]:
    what = "folder" + ("" if not files else " or file" if files == ANY_FILE else " or photo")
    # A form of its own, so that Enter only adds.
    with st.form(key=f"paste_{key}", clear_on_submit=True, border=False):
        with st.container(horizontal=True, gap="small"):
            pasted = st.text_input(
                "Path", placeholder="Or paste a path…", key=f"pasted_{key}",
                label_visibility="collapsed", autocomplete="off",
            )
            if not st.form_submit_button("", icon=":material/add:", help="Add this path"):
                return []
    # "Copy as path" in Windows puts quotes around each of the files.
    paths = [Path(os.path.expanduser(p)) for p in re.findall(r'"([^"]+)"', pasted) or [pasted.strip()] if p]
    if not paths:
        st.toast(f"Paste the path of a {what} first.")
    missing = [p for p in paths if not (p.is_dir() or (p.is_file() and p.name.lower().endswith(tuple(files))))]
    for path in missing:
        st.toast(f"There is no {what} at {path}")
    return [p.resolve() for p in paths if p not in missing]
