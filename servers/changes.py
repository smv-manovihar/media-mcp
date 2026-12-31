"""
The tools note here which files they changed. The app picks that up after the call and saves
it with the message. The model doesn't see it.
"""
import sys
import threading
from collections import OrderedDict
from dataclasses import asdict, dataclass
from pathlib import Path
from types import ModuleType
from typing import Dict, List, Optional, Union

from servers import access
from utils import database

# So that calls that nobody picks up don't pile up.
MAX_CALLS = 200
MAX_PER_CALL = 10_000

# Kept apart from this module, because Streamlit loads it again, see servers/access.py.
_shared = sys.modules.setdefault("mediamcp_shared", ModuleType("mediamcp_shared"))
_calls: "OrderedDict[tuple, List[Change]]" = vars(_shared).setdefault("changes", OrderedDict())
_lock = vars(_shared).setdefault("changes_lock", threading.Lock())


@dataclass
class Change:
    kind: str  # "move", "copy", "create", "write" or "delete"
    path: str  # Where it is now, or was before it was deleted.
    was: Optional[str] = None
    hash: Optional[str] = None
    folder: bool = False


def note(kind: str, path: Union[str, Path], was: Union[str, Path, None] = None,
         hash: Optional[str] = None, folder: bool = False) -> None:
    """Remember a change of the running tool call. Does nothing if no call is known."""
    call = access.current_call()
    if not call:
        return
    change = Change(kind, str(path), None if was is None else str(was), hash, folder)
    with _lock:
        done = _calls.setdefault((access.current_answer(), call), [])
        if len(done) < MAX_PER_CALL:
            done.append(change)
        while len(_calls) > MAX_CALLS:
            _calls.popitem(last=False)


def take(call_id: str) -> List[Dict]:
    """What a call of the current answer did. It is forgotten afterwards."""
    with _lock:  # With the answer, because some models count their calls from 1.
        done = _calls.pop((access.current_answer(), call_id), [])
    return [asdict(change) for change in done]


def known_hash(path: Union[str, Path]) -> Optional[str]:
    """The hash the index has for a file, so that it can be found again. Never reads the file."""
    if not access.current_call():
        return None
    try:
        with database.db.cursor() as cur:
            row = cur.execute("SELECT hash FROM files WHERE path = ?", (str(path),)).fetchone()
        return row[0] if row else None
    except Exception:  # Not worth failing a tool that has done its work.
        return None
