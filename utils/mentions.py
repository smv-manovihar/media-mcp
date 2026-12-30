"""Find the files and folders that a chat message mentions by their full path."""
import os
import re
from pathlib import Path
from typing import List, Optional

_QUOTED = re.compile(r"[\"“]([^\"”\n]+)[\"”]|'([^'\n]+)'|`([^`\n]+)`")
# C:\ or C:/ on Windows, / elsewhere, and ~ for the home folder. Network paths
# (\\server\share) are left out: just checking one signs in to that server.
_START = re.compile(r"(?<![\w/\\])(?:[A-Za-z]:[\\/]|~[\\/])" if os.name == "nt" else r"(?<![\w/~:])(?:~?/)")
_AFTER = " \t.,;:!?)]}>\"'”`"


def _existing(text: str) -> Optional[Path]:
    if not _START.match(text):
        return None
    try:
        path = Path(text).expanduser()
        return path.resolve() if path.exists() else None
    except (OSError, ValueError, RuntimeError):
        return None


def find_paths(text: str) -> List[Path]:
    """The existing files and folders in a message, in order and without repeats."""
    found = {}  # Position in the text -> path
    covered = []
    for match in _QUOTED.finditer(text):
        path = _existing(next(filter(None, match.groups())).strip())
        if path:
            found[match.start()] = path
            covered.append(match.span())

    for match in _START.finditer(text):
        if any(start <= match.start() < end for start, end in covered):
            continue
        # Names can contain spaces, so try the longest text first, then shorter.
        line = text[match.start() :].split("\n", 1)[0][:1000]
        ends = [len(line)] + [m.start() for m in re.finditer(r"\s", line)][::-1]
        for end in ends:
            candidate = line[:end]
            path = _existing(candidate.rstrip()) or _existing(candidate.rstrip(_AFTER))
            if path:
                found[match.start()] = path
                covered.append((match.start(), match.start() + end))
                break
    return list(dict.fromkeys(found[position] for position in sorted(found)))
