import hashlib
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from utils import file_index


def hash_file(file_path: Path, chunk_size: int = 1024 * 1024, deadline: Optional[float] = None) -> str:
    """Compute SHA-256 hash of a file on disk in chunks. TimeoutError after `deadline` (time.monotonic)."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            if deadline and time.monotonic() > deadline:
                raise TimeoutError
            h.update(chunk)
    return h.hexdigest()


def find_copies(folder: Path, deadline: Optional[float] = None) -> Tuple[int, List[Tuple[Path, str]]]:
    """
    The files directly in a folder that are identical to an older one, each with its hash,
    and how many different files there are. Changes nothing.
    """
    files = [item for item in sorted(folder.iterdir(), key=lambda x: x.stat().st_mtime if x.is_file() else 0)
             if item.is_file()]
    # A file whose size no other file has can't have a copy, so it isn't read.
    sizes = Counter(item.stat().st_size for item in files)
    seen, copies, unique = set(), [], 0
    for item in files:
        try:
            if sizes[item.stat().st_size] == 1:
                with open(item, "rb"):
                    unique += 1
                continue
            digest = hash_file(item, deadline=deadline)
        except TimeoutError:
            raise
        except OSError:
            continue
        if digest in seen:
            copies.append((item, digest))
        else:
            seen.add(digest)
            unique += 1
    return unique, copies


def clean_duplicate_uploads(
    target_dir: str = "uploads", on_removed: Optional[Callable[[Path, str], None]] = None
) -> Dict[str, Any]:
    """
    Scans the uploads directory, groups files by SHA-256 hash, and removes redundant duplicates.
    Keeps the oldest or primary file for each unique hash.
    Returns a summary of cleaned files and reclaimed bytes.
    """
    dest_dir = Path(target_dir).resolve()
    if not dest_dir.exists():
        return {"scanned": 0, "duplicates_removed": 0, "bytes_reclaimed": 0}

    unique, copies = find_copies(dest_dir)
    removed_count = 0
    bytes_reclaimed = 0
    for duplicate, digest in copies:
        try:
            size = duplicate.stat().st_size
            duplicate.unlink()
        except OSError:
            continue
        removed_count += 1
        bytes_reclaimed += size
        file_index.forget(duplicate)
        if on_removed:
            on_removed(duplicate, digest)

    return {
        "unique_files": unique,
        "duplicates_removed": removed_count,
        "bytes_reclaimed": bytes_reclaimed,
    }
