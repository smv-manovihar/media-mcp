import hashlib
from pathlib import Path
from typing import Dict, Any, List


def hash_file(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hash of a file on disk in chunks."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


def clean_duplicate_uploads(target_dir: str = "uploads") -> Dict[str, Any]:
    """
    Scans the uploads directory, groups files by SHA-256 hash, and removes redundant duplicates.
    Keeps the oldest or primary file for each unique hash.
    Returns a summary of cleaned files and reclaimed bytes.
    """
    dest_dir = Path(target_dir).resolve()
    if not dest_dir.exists():
        return {"scanned": 0, "duplicates_removed": 0, "bytes_reclaimed": 0}

    hash_map: Dict[str, List[Path]] = {}
    for item in sorted(dest_dir.iterdir(), key=lambda x: x.stat().st_mtime if x.is_file() else 0):
        if item.is_file():
            try:
                h = hash_file(item)
                hash_map.setdefault(h, []).append(item)
            except Exception:
                continue

    removed_count = 0
    bytes_reclaimed = 0

    for h, file_list in hash_map.items():
        if len(file_list) > 1:
            # Keep first (oldest), remove remaining duplicates
            canonical = file_list[0]
            for dup in file_list[1:]:
                try:
                    bytes_reclaimed += dup.stat().st_size
                    dup.unlink()
                    removed_count += 1
                except Exception:
                    pass

    return {
        "unique_files": len(hash_map),
        "duplicates_removed": removed_count,
        "bytes_reclaimed": bytes_reclaimed,
    }
