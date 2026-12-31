"""Change passages in a text file and leave everything else exactly as it is, down to the line endings."""
import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple

MAX_BYTES = 5 * 1024 * 1024
CONTEXT = 2  # Lines around a change that are shown with it.
MAX_ROWS = 80
MOST_COMPARED = 4000  # Lines.
MAX_LINE = 300  # Letters of a line that is shown.


class EditError(ValueError):
    """Why the file can't be changed like that. Nothing was written."""


@dataclass
class Edited:
    before: str
    after: str
    content: bytes  # What the file will hold.
    replaced: int


def edit(path: Path, edits: List[Dict[str, Any]]) -> Edited:
    """
    Each of `edits` replaces the passage `old` with `new`, in order. It has to be there exactly
    once, or `all` has to be set, so that a change never lands in the wrong place.
    """
    before, encoding = read_text(path)
    if not edits:
        raise EditError("There is nothing to change.")
    after, total = before, 0
    for number, one in enumerate(edits, 1):
        old, new = (_same_endings(str(one.get(key) or ""), before) for key in ("old", "new"))
        which = f"Change {number}: " if len(edits) > 1 else ""
        if not old:
            raise EditError(f"{which}'old' is empty. Give the passage to replace, or use write_file with append.")
        if old == new:
            raise EditError(f"{which}'old' and 'new' are the same.")
        if encoding == "latin-1" and not new.isascii():
            raise EditError(f"{which}{path.name} is in an old encoding, so only plain letters without accents can be added.")
        found = after.count(old)
        if not found:
            raise EditError(f"{which}{_not_found(old, after)}")
        if found > 1 and not one.get("all"):
            raise EditError(
                f"{which}This passage is there {found} times. Give more of the text around it, or set 'all' to change each."
            )
        after = after.replace(old, new)
        total += found
    if after == before:
        raise EditError("Together these changes leave the file as it is.")
    return Edited(before, after, after.encode(encoding), total)


def read_text(path: Path) -> Tuple[str, str]:
    """The text with its own line endings, and its encoding."""
    if path.stat().st_size > MAX_BYTES:
        raise EditError(f"{path.name} is too large to change a part of it.")
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16-le" if data.startswith(b"\xff\xfe") else "utf-16-be"
    elif b"\0" in data:
        raise EditError(f"{path.name} isn't a text file, so a part of it can't be changed. Word and PDF files aren't either.")
    else:
        encoding = "utf-8"
    try:
        return data.decode(encoding), encoding
    except UnicodeDecodeError:
        # An older encoding, and it doesn't say which. This keeps every byte that isn't changed.
        return data.decode("latin-1"), "latin-1"


def _same_endings(text: str, like: str) -> str:
    """Models write \\n, whatever the file has."""
    text = text.replace("\r\n", "\n")
    return text.replace("\n", "\r\n") if "\r\n" in like and not re.search(r"(?<!\r)\n", like) else text


def _not_found(old: str, text: str) -> str:
    lines = text.splitlines()
    first = next((line.strip() for line in old.splitlines() if line.strip()), "")
    close = difflib.get_close_matches(first, [line.strip() for line in lines[:20_000]], n=1, cutoff=0.5)
    message = "This passage isn't in the file. It has to match exactly, with every space."
    if close:
        place = next(n for n, line in enumerate(lines) if line.strip() == close[0])
        near = "\n".join(line[:MAX_LINE] for line in lines[max(0, place - 1) : place + len(old.splitlines()) + 1][:12])
        message += f" The closest is at line {place + 1}:\n{near}"
    return message


def changed_lines(before: str, after: str) -> Dict[str, Any]:
    """
    What changes, for showing it: rows of {kind, line, text}, where kind is "same", "old", "new",
    or "gap" for lines that are left out. `left_out` counts the changed rows that didn't fit.
    """
    old, new = before.splitlines(), after.splitlines()
    # Comparing takes long in large files, so only what is between the first and last difference.
    start = _alike(old, new)
    end = _alike(old[start:][::-1], new[start:][::-1])
    first = max(0, start - CONTEXT)
    last = max(0, end - CONTEXT)
    old, new = old[first : len(old) - last], new[first : len(new) - last]
    if len(old) + len(new) > MOST_COMPARED:
        groups = [[("replace", 0, len(old), 0, len(new))]]
    else:
        groups = difflib.SequenceMatcher(None, old, new, autojunk=False).get_grouped_opcodes(CONTEXT)
    rows: List[Dict[str, Any]] = []
    for number, group in enumerate(groups):
        if number:
            rows.append({"kind": "gap", "line": None, "text": ""})
        for what, start, end, new_start, new_end in group:
            if what == "equal":
                rows += [_row("same", first + new_start + n, line) for n, line in enumerate(old[start:end])]
                continue
            rows += [_row("old", first + start + n, line) for n, line in enumerate(old[start:end])]
            rows += [_row("new", first + new_start + n, line) for n, line in enumerate(new[new_start:new_end])]
    return {"rows": rows[:MAX_ROWS], "left_out": sum(row["kind"] in ("old", "new") for row in rows[MAX_ROWS:])}


def _alike(one: List[str], other: List[str]) -> int:
    """How many lines are the same at the start."""
    return next((n for n, (a, b) in enumerate(zip(one, other)) if a != b), min(len(one), len(other)))


def _row(kind: str, index: int, line: str) -> Dict[str, Any]:
    return {"kind": kind, "line": index + 1, "text": line[:MAX_LINE] + ("…" if len(line) > MAX_LINE else "")}
