"""Files server: browse, read and organise files inside the allowed folders."""
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from mcp.server import MCPServer

import utils.fileops_utils as file_utils
from config.settings import load_config
from helpers import helpers
from servers.access import ADDITIVE, DESTRUCTIVE, READ_ONLY, safe_path, safe_paths
from utils import database, file_index
from utils.deduplication import clean_duplicate_uploads
from utils.universal_parser import UniversalParser

mcp = MCPServer("files", title="Files", log_level="WARNING")


def _reindex(path: Path) -> None:
    """Refresh the index entry of a file that was just written or copied."""
    if helpers.get_file_type(str(path)) == "image":
        # Imported here because it loads torch, which takes a long time.
        from utils import image_search_utils

        image_search_utils.scan_images([str(path)])
    else:
        file_utils.scan_files([str(path)])


@mcp.tool(annotations=READ_ONLY)
def allowed_paths():
    """
    Returns the list of allowed directories (and subdirs) for operations, plus media-indexed paths.
    Returns: Dict with 'allowed_paths' and 'media_indexed_paths' as lists of strings.
    """
    config = load_config()
    return {
        "allowed_paths": [str(p) for p in config.allowed_paths],
        "media_indexed_paths": [str(p) for p in config.media_index_allowed_paths],
    }


@mcp.tool(annotations=READ_ONLY)
def current_directory():
    """
    Returns the primary working directory (first allowed path) as a dict with 'path' key.
    Returns error dict if not in allowed paths.
    """
    try:
        cwd = safe_path(str(Path.cwd()))
        return {"path": str(cwd)}
    except Exception:
        return {"error": "Current directory is not within the allowed paths."}


@mcp.tool(annotations=READ_ONLY)
def list_directory(
    path: str,
    full_path: bool = False,
    page: int = 1,
    page_size: int = 30,
    extension: Optional[str] = None,
    file_type: Optional[str] = None,
):
    """
    Lists directory contents with pagination and optional filters to protect LLM context.
    Args:
    - path (str, required): Directory path.
    - full_path (bool, optional): Return absolute paths (default: False, relative names).
    - page (int, optional): Page number starting at 1 (default: 1).
    - page_size (int, optional): Max items per page, 1-50 (default: 30).
    - extension (str, optional): Filter by file extension (e.g. '.jpg', 'png', '.txt').
    - file_type (str, optional): Filter by 'file' or 'directory'.
    Returns: Dict with 'items' list, 'page', 'page_size', 'total_items', 'total_pages', 'has_more'.
    """
    try:
        base = safe_path(path)
        if not base.is_dir():
            return {"error": f"'{path}' is not a valid directory"}

        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 50))

        all_entries = []
        for p in sorted(base.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            is_d = p.is_dir()
            t = "directory" if is_d else "file"
            if file_type and file_type.lower() != t:
                continue
            if extension and not is_d:
                ext = extension if extension.startswith(".") else f".{extension}"
                if p.suffix.lower() != ext.lower():
                    continue
            all_entries.append(
                {
                    "name": str(p if full_path else p.name),
                    "type": t,
                }
            )

        total_items = len(all_entries)
        total_pages = max(1, (total_items + page_size - 1) // page_size)
        start_idx = (page - 1) * page_size
        items = all_entries[start_idx : start_idx + page_size]

        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total_items": total_items,
            "total_pages": total_pages,
            "has_more": page < total_pages,
        }
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=ADDITIVE)
def create_directory(path: Union[str, List[str]], full_path: bool = False):
    """
    Creates directory(ies), including parents. Supports batch via list (max 50).
    Args:
    - path (str|List[str], required): Path(s) to create.
    - full_path (bool, optional): Return absolute paths in failed (default: False).
    Returns: {"success": True} on full success, else {"success_count": int, "failed": list of dicts {'path': str, 'error': str}} or {'error': str}.
    """
    try:
        dir_paths = safe_paths(path)
        if len(dir_paths) > 50:
            return {"error": f"Batch limit exceeded ({len(dir_paths)} items). Max 50 items per call."}

        failed = []
        for dir_path in dir_paths:
            try:
                dir_path.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                failed.append(
                    {
                        "path": str(dir_path if full_path else dir_path.name),
                        "error": str(e),
                    }
                )
        if not failed:
            return {"success": True}
        else:
            success_count = len(dir_paths) - len(failed)
            return {"success_count": success_count, "failed": failed}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=READ_ONLY)
def read_file(
    path: Union[str, List[str]],
    full_path: bool = False,
    skip_chars: int = 0,
    max_chars: int = 2000,
    page: int = 1,
) -> Dict[str, Any]:
    """
    Reads file(s) contents cleanly using the Universal Parser.
    Supports PDF, DOCX, XLSX, PPTX, CSV, IPYNB, Code, Text, Archives, and Media metadata.
    Strictly bounded by max_chars to protect LLM context.
    Args:
    - path (str|List[str], required): File path(s). Max 5 files per call.
    - full_path (bool, optional): Return absolute paths (default: False).
    - skip_chars (int, optional): Skip first n chars (default: 0).
    - max_chars (int, optional): Max chars per file, capped at 4000 (default: 2000).
    - page (int, optional): Page number for paginated documents like PDF (default: 1).
    Returns: Dict with 'results' list of dicts {'path': str, 'format': str, 'content': str, 'is_truncated': bool, 'total_bytes': int}.
    """
    try:
        max_chars = max(100, min(int(max_chars), 4000))
        skip_chars = max(0, int(skip_chars))
        page = max(1, int(page))
        file_paths = safe_paths(path)
        if len(file_paths) > 5:
            return {"error": f"Too many files requested ({len(file_paths)}). Max 5 files per call to prevent context overflow."}

        results = []
        for file_path in file_paths:
            if not file_path.is_file():
                results.append({"error": f"'{file_path.name}' is not a valid file"})
                continue
            try:
                parsed = UniversalParser.parse_file(
                    file_path, max_chars=max_chars, skip_chars=skip_chars, page=page
                )
                if not full_path:
                    parsed["path"] = file_path.name
                else:
                    parsed["path"] = str(file_path)
                results.append(parsed)
            except Exception as e:
                results.append({"path": file_path.name, "error": str(e)})
        return {"results": results}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=DESTRUCTIVE)
def write_file(
    path: str,
    content: str,
    append: bool = False,
    overwrite: bool = False,
    full_path: bool = False,
):
    """
    Writes text to file. Requires append or overwrite if file exists.
    Args:
    - path (str, required): File path.
    - content (str, required): Text to write.
    - append (bool, optional): Append if True (default: False).
    - overwrite (bool, optional): Overwrite if True (default: False).
    - full_path (bool, optional): Return absolute path in error (default: False).
    Returns: {"success": True} or {'error': str}.
    """
    try:
        file_path = safe_path(path)
        if (not overwrite and not append) and file_path.exists():
            return {
                "error": f"File already exists at {str(file_path if full_path else file_path.name)}. Use overwrite=True or append=True."
            }

        file_path.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"

        # --- DB UPDATE: Delete old record before writing new content ---
        if file_path.exists():
            with database.db.cursor() as cur:
                cur.execute("DELETE FROM files WHERE path=?", (str(file_path),))

        with file_path.open(mode, encoding="utf-8") as f:
            f.write(content)

        # --- DB UPDATE: Re-scan the single file to add it back with the new hash ---
        _reindex(file_path)
        return {"success": True}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=DESTRUCTIVE)
def delete(
    path: Union[str, List[str]], recursive: bool = False, full_path: bool = False
):
    """
    Deletes file(s)/dir(s). For dirs: recursive=True deletes contents (irreversible).
    Args:
    - path (str|List[str], required): Path(s) to delete.
    - recursive (bool, optional): Delete non-empty dirs (default: False, only empty dirs).
    - full_path (bool, optional): Return absolute paths in failed (default: False).
    Returns: {"success": True} on full success, else {"success_count": int, "failed": list of dicts {'path': str, 'error': str}} or {'error': str}.
    """
    try:
        paths_to_delete = safe_paths(path, removing=True)
        failed = []
        for p in paths_to_delete:
            try:
                if not p.exists():
                    failed.append(
                        {
                            "path": str(p if full_path else p.name),
                            "error": "Path not found",
                        }
                    )
                    continue

                # Filesystem operation
                if p.is_file():
                    p.unlink()
                elif p.is_dir():
                    if recursive:
                        shutil.rmtree(p)
                    else:
                        p.rmdir()
                else:  # Broken symlinks etc.
                    p.unlink()

                file_index.forget(p)

            except OSError as e:
                error_msg = str(e)
                if "Directory not empty" in error_msg and not recursive:
                    error_msg = (
                        f"Directory is not empty. Use recursive=True to delete it."
                    )
                failed.append(
                    {"path": str(p if full_path else p.name), "error": error_msg}
                )
            except Exception as e:
                failed.append(
                    {"path": str(p if full_path else p.name), "error": str(e)}
                )
        if not failed:
            return {"success": True}
        else:
            success_count = len(paths_to_delete) - len(failed)
            return {"success_count": success_count, "failed": failed}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=DESTRUCTIVE)
def copy_file(
    src: Union[str, List[str]], dest: Union[str, Path], full_path: bool = False
):
    """
    Copies file(s) to dest. For multiple src, dest must be dir.
    Args:
    - src (str|List[str], required): Source file path(s).
    - dest (str|Path, required): Destination path or dir.
    - full_path (bool, optional): Return absolute paths in failed (default: False).
    Returns: {"success": True} on full success, else {"success_count": int, "failed": list of dicts {'src': str, 'error': str}} or {'error': str}.
    """
    try:
        src_paths = safe_paths(src)
        dest_path = safe_path(dest)
        if len(src_paths) > 1:
            dest_path.mkdir(parents=True, exist_ok=True)

        failed = []
        for src_path in src_paths:
            if not src_path.is_file():
                failed.append(
                    {
                        "src": str(src_path if full_path else src_path.name),
                        "error": "Not a file",
                    }
                )
                continue
            try:
                final_dest = (
                    dest_path / src_path.name if dest_path.is_dir() else dest_path
                )
                final_dest.parent.mkdir(parents=True, exist_ok=True)

                # 1. Perform the filesystem copy
                shutil.copy2(src_path, final_dest)

                # 2. Re-scan the new file to update the database
                _reindex(final_dest)
            except Exception as e:
                failed.append(
                    {
                        "src": str(src_path if full_path else src_path.name),
                        "error": str(e),
                    }
                )
        if not failed:
            return {"success": True}
        else:
            success_count = len(src_paths) - len(failed)
            return {"success_count": success_count, "failed": failed}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=DESTRUCTIVE)
def move(src: Union[str, List[str]], dest: Union[str, Path], full_path: bool = False):
    """
    Moves/renames file(s)/dir(s). For multiple src, dest must be dir.
    Args:
    - src (str|List[str], required): Source path(s).
    - dest (str|Path, required): Destination path or dir.
    - full_path (bool, optional): Return absolute paths in failed (default: False).
    Returns: {"success": True} on full success, else {"success_count": int, "failed": list of dicts {'src': str, 'error': str}} or {'error': str}.
    """
    try:
        failed = []
        src_paths, dest_path = safe_paths(src, removing=True), safe_path(dest)

        if len(src_paths) > 1:
            if dest_path.exists() and not dest_path.is_dir():
                return {
                    "error": f"Destination '{dest_path}' must be a directory for multiple sources."
                }
            dest_path.mkdir(parents=True, exist_ok=True)

        for src_path in src_paths:
            if not src_path.exists():
                failed.append(
                    {
                        "src": str(src_path if full_path else src_path.name),
                        "error": "Source does not exist.",
                    }
                )
                continue
            try:
                final_dest = (
                    dest_path / src_path.name if dest_path.is_dir() else dest_path
                )

                moved_to = shutil.move(src_path, final_dest)
                file_index.relocate(src_path, Path(moved_to))

            except Exception as e:
                failed.append(
                    {
                        "src": str(src_path if full_path else src_path.name),
                        "error": str(e),
                    }
                )
        if not failed:
            return {"success": True}
        else:
            success_count = len(src_paths) - len(failed)
            return {"success_count": success_count, "failed": failed}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=DESTRUCTIVE)
def batch_move(moves: List[Dict[str, str]], full_path: bool = False):
    """
    Batch moves files/dirs to individual dests.
    Args:
    - moves (List[Dict[str, str]], required): List of {'src': str, 'dest': str}.
    - full_path (bool, optional): Return absolute paths in failed (default: False).
    Returns: {"success": True} on full success, else {"success_count": int, "failed": list of dicts {'src': str, 'error': str}} or {'error': str}.
    """
    try:
        failed = []
        for item in moves:
            item_src, item_dest = item.get("src"), item.get("dest")
            if not item_src or not item_dest:
                failed.append({"error": "Missing 'src' or 'dest' in a batch item."})
                continue
            try:
                src_path, dest_path = safe_path(item_src, removing=True), safe_path(item_dest)
                if not src_path.exists():
                    failed.append(
                        {
                            "src": str(src_path if full_path else src_path.name),
                            "error": "Source does not exist.",
                        }
                    )
                    continue

                dest_path.parent.mkdir(parents=True, exist_ok=True)
                # An existing folder as destination means "move into it".
                moved_to = shutil.move(src_path, dest_path)
                file_index.relocate(src_path, Path(moved_to))

            except Exception as e:
                failed.append({"src": item_src, "error": str(e)})
        if not failed:
            return {"success": True}
        else:
            success_count = len(moves) - len(failed)
            return {"success_count": success_count, "failed": failed}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=READ_ONLY)
def get_file_info(path: Union[str, List[str]], full_path: bool = False):
    """
    Gets metadata for file(s)/dir(s): size, modified/created times, type. Max 25 paths per call.
    Args:
    - path (str|List[str], required): Path(s) to query.
    - full_path (bool, optional): Return absolute paths (default: False).
    Returns: Dict with 'results' list of dicts {'path': str, 'is_file': bool, 'is_dir': bool, 'size_bytes': int, 'modified': str, 'created': str} or {'error': str}.
    """
    try:
        file_paths = safe_paths(path)
        if len(file_paths) > 25:
            return {"error": f"Too many paths requested ({len(file_paths)}). Max 25 per call."}

        results = []
        for file_path in file_paths:
            if not file_path.exists():
                results.append({"error": f"{file_path} does not exist"})
                continue
            try:
                stat = file_path.stat()
                results.append(
                    {
                        "path": str(file_path if full_path else file_path.name),
                        "is_file": file_path.is_file(),
                        "is_dir": file_path.is_dir(),
                        "size_bytes": stat.st_size,
                        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                        "created": datetime.fromtimestamp(stat.st_ctime).isoformat(),
                    }
                )
            except Exception as e:
                results.append({"error": str(e)})
        return {"results": results}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=READ_ONLY)
def search_files(
    path: str,
    name: Optional[str] = None,
    extension: Optional[str] = None,
    recursive: bool = True,
    full_path: bool = False,
    page: int = 1,
    page_size: int = 20,
):
    """
    Searches indexed files with filters and pagination to protect LLM context.
    Args:
    - path (str, required): Base directory path.
    - name (str, optional): Substring in filename.
    - extension (str, optional): File extension (e.g. '.jpg', 'png', '.txt').
    - recursive (bool, optional): Search subdirectories (default: True).
    - full_path (bool, optional): Return absolute paths (default: False).
    - page (int, optional): Page number (default: 1).
    - page_size (int, optional): Max results per page, 1-50 (default: 20).
    Returns: Dict with 'results', 'page', 'page_size', 'total_matches', 'total_pages', 'has_more'.
    """
    try:
        base = safe_path(path)
        if not base.is_dir():
            return {"error": f"'{path}' is not a valid directory"}

        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 50))

        in_folder, params = file_index.inside(base)
        conditions = [in_folder]

        if name:
            conditions.append("LOWER(path) LIKE ?")
            params.append(f"%{name.lower()}%")

        if extension:
            if not extension.startswith("."):
                extension = "." + extension
            conditions.append("LOWER(path) LIKE ?")
            params.append(f"%{extension.lower()}")

        if not recursive:
            conditions.append("instr(substr(path, ?), ?) = 0")
            params += [len(params[0]) + 1, os.sep]

        where_clause = " AND ".join(conditions)

        # Count total matches
        count_query = f"SELECT COUNT(*) FROM files WHERE {where_clause}"
        with database.db.cursor() as cur:
            cur.execute(count_query, params)
            total_matches = cur.fetchone()[0]

            query = f"""
                SELECT path FROM files
                WHERE {where_clause}
                LIMIT {page_size} OFFSET {(page - 1) * page_size}
            """
            cur.execute(query, params)
            rows = cur.fetchall()

        results = []
        for row in rows:
            p = Path(row[0])
            results.append(str(p if full_path else p.relative_to(base)))

        total_pages = max(1, (total_matches + page_size - 1) // page_size)

        return {
            "results": results,
            "page": page,
            "page_size": page_size,
            "total_matches": total_matches,
            "total_pages": total_pages,
            "has_more": page < total_pages,
        }

    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=DESTRUCTIVE)
def deduplicate_uploads(directory: str = "uploads") -> Dict[str, Any]:
    """
    Scans the uploads directory, groups files by SHA-256 hash, and removes redundant duplicates.
    Keeps the primary file for each unique hash and reclaims storage space.
    Returns: Dict with unique_files count, duplicates_removed count, and bytes_reclaimed.
    """
    try:
        resolved = safe_path(directory)
        return clean_duplicate_uploads(str(resolved))
    except Exception as e:
        return {"error": str(e)}
