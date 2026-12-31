"""Only the indexed files in one folder, and in those inside it."""
import os
from pathlib import Path
from typing import Callable, List, Optional, Tuple, Union

MOST = 20_000  # Matches that are looked through for some in a folder.


def in_folder(folder: Union[str, Path, None], column: str = "f.path") -> Tuple[str, List[str]]:
    """A condition for SQL and what goes into it. Without a folder everything fits. LIKE ignores case, as Windows does."""
    if not folder:
        return "1=1", []
    start = os.path.join(str(folder), "")
    for mark in "|%_":
        start = start.replace(mark, f"|{mark}")
    return f"{column} LIKE ? ESCAPE '|'", [f"{start}%"]


def nearest(find: Callable[[int], Tuple[list, int]], wanted: int, folder: Optional[object]) -> list:
    """
    The best matches of a search that can't look in one folder by itself. `find` gets how many matches to look
    through, and gives those of them that are in the folder, with how many it looked at. Asks for more until enough are.
    """
    number = wanted
    while True:
        found, looked_at = find(number)
        if not folder or len(found) >= wanted or looked_at < number or number >= MOST:
            return found[:wanted]
        number = min(MOST, max(number * 6, 100))
