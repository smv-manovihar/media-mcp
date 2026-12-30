"""A card for a file that the user attached: look at it or open it, or show it in its folder."""
import re
from pathlib import Path
from typing import Callable, Optional

import streamlit as st

from helpers.helpers import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from utils.file_opener import open_path, reveal_path

CARD_WIDTH = 440  # Pixels. On a narrower page, a card is as wide as the page.

# Kind -> what it is called on the page, its icon, and the endings. Colors are in app.py.
_KINDS = {
    "image": ("Image", "image", " ".join(ending.lstrip(".") for ending in IMAGE_EXTENSIONS)),
    "video": ("Video", "movie", " ".join(ending.lstrip(".") for ending in VIDEO_EXTENSIONS)),
    "slides": ("Presentation", "co_present", "ppt pptx odp key"),
    "table": ("Spreadsheet", "table", "xls xlsx ods csv tsv"),
    "pdf": ("PDF", "picture_as_pdf", "pdf"),
    "code": ("Code", "code", "py js ts tsx jsx java c cpp h cs go rs rb php swift kt sh ps1 bat sql html css ipynb json yaml yml toml xml"),
    "audio": ("Audio", "audio_file", "mp3 wav flac m4a ogg aac"),
    "archive": ("Archive", "folder_zip", "zip rar 7z tar gz"),
    "text": ("Document", "description", "txt md doc docx odt rtf"),
}
_BY_ENDING = {ending: kind for kind, (_, _, endings) in _KINDS.items() for ending in endings.split()}


def file_kind(path: Path) -> str:
    return _BY_ENDING.get(path.suffix.lstrip(".").lower(), "other")


def describe_size(size: float) -> str:
    if size == 1:
        return "1 byte"
    for unit in ("bytes", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit != "MB" or size >= 10 else f"{size:.1f} MB"
        size /= 1024
    return f"{size:.1f} GB"


def total_size(paths: list) -> str:
    """How big the files that still exist are together."""
    size = sum(p.stat().st_size for p in paths if p.is_file())
    return describe_size(size) if size else ""


@st.fragment  # So that a click doesn't interrupt an answer that is being written.
def render_file_row(
    path: Path, key: str, here: bool = True, download: bool = False, in_list: bool = False,
    preview: Optional[Callable[[Path], None]] = None,
) -> None:
    """
    `here` is whether the browser is on this computer, where files can be opened.
    Otherwise the file can be offered as a `download`. In a list, rows share a frame.
    With `preview`, which draws the file, a click shows it in a dialog instead.
    """
    kind = file_kind(path)
    exists = path.exists()
    title, icon, _ = _KINDS.get(kind, ("File", "draft", ""))
    details = f"{title} · {describe_size(path.stat().st_size)}" if exists else "Moved or deleted"
    look = {
        "label": f"**{_plain(path.name)}** :gray[{details}]",
        "key": f"open_{key}", "icon": f":material/{icon}:", "type": "tertiary", "width": "stretch",
    }
    with st.container(
        key=f"file_{'row' if in_list else 'card'}_{kind}_{key}", horizontal=True, vertical_alignment="center",
        gap=None, width="stretch" if in_list else CARD_WIDTH,
    ):
        if exists and preview:
            if st.button(**look, help="Preview"):
                st.dialog(_plain(path.name), width="medium")(_show)(path, key, here, preview)
        elif exists and here:
            if st.button(**look, help=f"Open {_plain(str(path))}"):
                _tell(open_path(str(path)))
        elif exists and download:
            st.download_button(**look, data=path.read_bytes, file_name=path.name, help="Download")  # Read on click.
        else:
            st.button(**look, disabled=True)
        if exists and here:
            if st.button("", key=f"show_{key}", icon=":material/folder_open:", type="tertiary", help="Show in folder"):
                _tell(reveal_path(str(path)))


def _show(path: Path, key: str, here: bool, preview: Callable[[Path], None]) -> None:
    with st.container(key=f"preview_{key}"):
        preview(path)
        if here and st.button("Open in app", key=f"app_{key}", icon=":material/open_in_new:"):
            _tell(open_path(str(path)))


def _plain(text: str) -> str:
    """Keep names like `a*b*.txt` from being read as Markdown."""
    return re.sub(r"([\\`*_\[\]:$~<>#])", r"\\\1", text)


def _tell(result) -> None:
    worked, message = result
    if not worked:
        st.toast(f"Couldn't open it: {message}", icon=":material/error:")
