"""Keep the search index in step when files are moved or deleted."""
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Tuple

from utils import database

# Windows ignores upper and lower case in paths.
_COLLATE = " COLLATE NOCASE" if os.name == "nt" else ""


def inside(folder: Path) -> Tuple[str, list]:
    """
    An SQL condition, with its values, for entries anywhere inside a folder.
    Compares the start of the path instead of using LIKE, which would also
    match "photos-old" for "photos" and treat "_" as a wildcard.
    """
    prefix = str(folder).rstrip(os.sep) + os.sep
    return f"substr(path, 1, {len(prefix)}) = ?{_COLLATE}", [prefix]


def _at_or_inside(path: Path) -> Tuple[str, list]:
    condition, values = inside(path)
    return f"(path = ?{_COLLATE} OR {condition})", [str(path), *values]


def remove_entries(cur, paths: Iterable[str]) -> None:
    """
    Remove these exact paths from the index.
    Identical files share a hash, so entries are removed by path, and an image's
    vector is kept for as long as any copy of the image is left.
    """
    image_hashes = set()
    for path in paths:
        cur.execute("SELECT hash FROM files WHERE path = ? AND file_type = 'image'", (path,))
        image_hashes.update(row[0] for row in cur.fetchall())
        cur.execute("DELETE FROM files WHERE path = ?", (path,))
    remove_unused_vectors(cur, image_hashes)


def remove_unused_vectors(cur, hashes: Iterable[str]) -> None:
    """Remove the vectors of images that are no longer in the index."""
    unused = [
        h for h in hashes
        if not cur.execute("SELECT 1 FROM files WHERE hash = ? LIMIT 1", (h,)).fetchone()
    ]
    if unused:
        try:
            with database.chroma_lock:
                database.chroma_coll.delete(ids=unused)
        except Exception as error:
            # Harmless: image search skips vectors that have no index entry.
            print(f"[index] Couldn't remove {len(unused)} image vectors: {error}")


def forget(path: Path) -> None:
    """Remove a deleted file, or everything in a deleted folder."""
    condition, values = _at_or_inside(path)
    with database.db.cursor() as cur:
        cur.execute(f"SELECT path FROM files WHERE {condition}", values)
        remove_entries(cur, [row[0] for row in cur.fetchall()])


def relocate(old: Path, new: Path) -> None:
    """Point a moved file, or everything in a moved folder, to its new place."""
    if os.path.normcase(old) != os.path.normcase(new):
        forget(new)  # Whatever was there has been replaced.
    condition, values = _at_or_inside(old)
    with database.db.cursor() as cur:
        cur.execute(
            f"UPDATE files SET path = ? || substr(path, {len(str(old)) + 1}), updated_at = ? WHERE {condition}",
            [str(new), datetime.now(timezone.utc).isoformat(), *values],
        )
