"""
Takes an answer apart into its words and the photos and videos between them. Models put
these in with tags of ours, see client/prompts.py: <render>, <open> and <reveal>.
"""
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

VIDEO_ENDINGS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".wmv"}

_LINK = re.compile(
    r"<(open|reveal)\s+(?:path|src)=[\"']([^\"']+)[\"'][^>]*>(?:[^<]*</(?:open|reveal)\s*>)?"
    r"|<(open|reveal)\s*>([^<]+)</(?:open|reveal)\s*>",
    re.IGNORECASE,
)
_MEDIA = re.compile(
    r"<(render|img|video)\s+(?:path|src)=[\"']([^\"']+)[\"']\s*/?>(?:\s*</(?:render|img|video)\s*>)?"
    r"|<render\s*>([^<]+)</render\s*>",
    re.IGNORECASE,
)
_PREVIEW = re.compile(
    r"<(render|img|video)\s+(?:path|src)=[\"']([^\"']+)[\"'][^>]*>(?:\s*</\1\s*>)?"
    r"|<render\s*>([^<]+)</render\s*>",
    re.IGNORECASE,
)
# A tag that the model put in backticks, which would show it as code.
_QUOTED_TAG = re.compile(r"(`{1,3})\s*(<(?:open|reveal|render|img|video)\b[^`]*>)\s*\1", re.IGNORECASE)
_CODE = re.compile(r"(```.*?```|`[^`\n]+`)", re.DOTALL)
_HEADING = re.compile(r"##\s+(?:Image|Media|Video)\s+References\s*\n*", re.IGNORECASE)
_LOOSE_TAG = re.compile(r"</(?:render|open|reveal)\s*>", re.IGNORECASE)


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class Photos:
    """Photos with nothing between them. `missing` is how many others aren't there any more."""

    paths: List[Path] = field(default_factory=list)
    missing: int = 0


@dataclass(frozen=True)
class Video:
    path: Path
    exists: bool


Segment = Union[Text, Photos, Video]
# Gets "open" or "reveal" and the full path. Returns what to put in the text for it.
LinkWriter = Callable[[str, Path], str]


def split(content: Optional[str], link: LinkWriter) -> List[Segment]:
    """The answer in order. Links stay in the text, written by `link`."""
    content = with_links(without_repeats(content or ""), link)
    segments: List[Segment] = []
    photos: List[Path] = []  # The ones that nothing has come after yet.

    def end_photos() -> None:
        if photos:
            there = [path for path in photos if path.exists()]
            segments.append(Photos(there, len(photos) - len(there)))
            photos.clear()

    end = 0
    for match in _MEDIA.finditer(content):
        between = content[end:match.start()]
        if between.strip():
            end_photos()
            segments.extend(_text(between))
        path = full_path(match[2] or match[3])
        tag = (match[1] or "render").lower()
        if tag == "video" or (tag == "render" and path.suffix.lower() in VIDEO_ENDINGS):
            end_photos()
            segments.append(Video(path, path.exists()))
        else:
            photos.append(path)
        end = match.end()
    end_photos()
    segments.extend(_text(content[end:]))
    return segments


def _text(raw: str) -> List[Text]:
    raw = _LOOSE_TAG.sub("", _HEADING.sub("", raw))
    raw = re.sub(r"\n{3,}", "\n\n", raw)
    raw = re.sub(r"[ \t]+\n", "\n", raw).strip()
    return [Text(raw)] if raw else []


def with_links(content: str, link: LinkWriter) -> str:
    """Write the links to files and folders, except in code."""

    def write(match: re.Match) -> str:
        return link((match[1] or match[3]).lower(), full_path(match[2] or match[4]))

    parts = _CODE.split(_QUOTED_TAG.sub(r"\2", content))
    parts[::2] = [_LINK.sub(write, part) for part in parts[::2]]  # The others are code.
    return "".join(parts)


def without_repeats(content: str) -> str:
    """Turn a second preview of the same photo or video in one answer into a link that opens it."""
    seen = set()

    def once(match: re.Match) -> str:
        path = _bare(match[2] or match[3])
        key = os.path.normcase(full_path(path))
        if key in seen:
            return f'<open path="{path}">'
        seen.add(key)
        return match[0]

    return _PREVIEW.sub(once, content)


def _bare(path: str) -> str:
    return path.strip().strip("\"'")


def full_path(path: str) -> Path:
    """The path in a tag, also if nothing is there."""
    path = Path(_bare(path))
    try:
        return path.expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return path


def for_page(content: Optional[str]) -> Tuple[List[Segment], List[Dict[str, Any]]]:
    """
    The answer for the web page, and the files its links lead to: `[name](#file-2)` is the
    third one. So a path never goes through Markdown, and a link can only lead to one of these.
    """
    files: List[Dict[str, Any]] = []

    def link(action: str, path: Path) -> str:
        files.append({"path": path, "folder": path.is_dir(), "missing": not path.exists(), "action": action})
        label = re.sub(r"[\[\]\\`*_<>]", " ", path.name or str(path)).strip()
        return f"[{label}](#file-{len(files) - 1})"

    return split(content, link), files
