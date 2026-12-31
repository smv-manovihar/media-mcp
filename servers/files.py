"""Files server: browse, read and organise files inside the allowed folders."""
import os
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import Field
from typing_extensions import NotRequired, TypedDict

import utils.fileops_utils as file_utils
from config.settings import load_config
from helpers import helpers
from servers import changes
from servers.access import ADDITIVE, DESTRUCTIVE, READ_ONLY, Server, opened_folder, safe_path, safe_paths, shown, stop_if_asked, until_stopped
from servers.inputs import Extension, FullPath, Page, PathOrPaths
from utils import database, file_index
from utils.deduplication import clean_duplicate_uploads
from utils.text_edit import edit
from utils.universal_parser import UniversalParser


class Move(TypedDict):
    src: str
    dest: str


class Edit(TypedDict):
    old: str
    new: str
    all: NotRequired[bool]


mcp = Server("files", title="Files", log_level="WARNING")


# So that a long list of allowed paths doesn't fill up the model's context.
ALLOWED_PER_PAGE = 50
MAX_LISTED_FILES = 20  # With more single files, only their folders are listed.


def _reindex(path: Path) -> None:
    """Refresh the index entry of a file that was just written or copied."""
    if helpers.get_file_type(str(path)) == "image":
        # Imported here because it loads torch, which takes a long time.
        from utils import image_search_utils

        image_search_utils.scan_images([str(path)], prune=None)
    else:
        file_utils.scan_files([str(path)], prune=None)


def _not_into_itself(src: Path, dest: Path) -> None:
    """
    shutil notices this only if both paths have the same capitals. If not, Windows would copy the
    folder into itself, and then all of it would be deleted.
    """
    if os.path.normcase(dest).startswith(os.path.normcase(src).rstrip(os.sep) + os.sep):
        raise ValueError("A folder can't be moved into itself.")


def _note_move(src: Path, moved_to, known: Optional[str], folder: bool) -> None:
    # Moving something to where it already is "works" too, but changes nothing.
    if moved_to and str(moved_to) != str(src):
        changes.note("move", moved_to, was=src, hash=known, folder=folder)


@mcp.tool(annotations=READ_ONLY)
def allowed_paths(
    contains: Annotated[
        Optional[str], Field(description="Only paths with this in them, or that a given full path is in")
    ] = None,
    page: Page = 1,
):
    """
    List the folders and single files you may use, one page at a time, and the folders whose photos are
    indexed for search. If there are many single files, it only says how many are in which folder; use
    'contains' to list those.
    """
    config = load_config()
    wanted = (contains or "").strip(" \"'").replace("\\", "/").rstrip("/").lower()

    def matching(paths):
        names = [(path, shown(path)) for path in paths]
        return [
            (path, name) for path, name in names
            if wanted in name.lower() or wanted.startswith(name.lower().rstrip("/") + "/")
        ]

    folders, single = [], []
    for path, name in matching(config.allowed_paths):
        (single if path.is_file() else folders).append(name)
    entries = [*folders, *single]
    summarized = not wanted and len(single) > MAX_LISTED_FILES
    if summarized:
        counts = Counter(name.rpartition("/")[0] for name in single)
        entries = [*folders, *({"folder": f, "only_single_files": n} for f, n in sorted(counts.items()))]

    page, total_pages = max(1, int(page)), max(1, (len(entries) + ALLOWED_PER_PAGE - 1) // ALLOWED_PER_PAGE)
    result = {
        "allowed_paths": entries[(page - 1) * ALLOWED_PER_PAGE : page * ALLOWED_PER_PAGE],
        "page": page,
        "total_pages": total_pages,
        "has_more": page < total_pages,
    }
    if summarized:
        result["note"] = "Single files are only counted. Set 'contains' to a folder or part of a name to list them."
    if page == 1:
        indexed = [name for _, name in matching(config.media_index_allowed_paths)]
        result["media_indexed_paths"] = indexed[:ALLOWED_PER_PAGE]
        if len(indexed) > ALLOWED_PER_PAGE:
            result["media_indexed_total"] = len(indexed)
    return result


@mcp.tool(annotations=READ_ONLY)
def current_directory():
    """Get the folder that the user opened for this chat, if any."""
    folder = opened_folder()
    if folder:
        return {"path": shown(folder)}
    return {"path": None, "note": "The user hasn't opened a folder for this chat. See allowed_paths for those you can use."}


@mcp.tool(annotations=READ_ONLY)
def list_directory(
    path: str,
    full_path: FullPath = False,
    page: Page = 1,
    page_size: Annotated[int, Field(description="Items per page, 1-50")] = 30,
    extension: Extension = None,
    file_type: Optional[Literal["file", "directory"]] = None,
):
    """List what is in a folder, one page at a time. 'has_more' says if there is another page."""
    try:
        base = safe_path(path, reading=True)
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
                    "name": shown(p if full_path else p.name),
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
def create_directory(path: PathOrPaths, full_path: FullPath = False):
    """Create up to 50 folders, including missing parent folders. Lists any that failed."""
    try:
        dir_paths = safe_paths(path)
        if len(dir_paths) > 50:
            return {"error": f"Batch limit exceeded ({len(dir_paths)} items). Max 50 items per call."}

        failed = []
        for dir_path in dir_paths:
            try:
                existed = dir_path.exists()
                dir_path.mkdir(parents=True, exist_ok=True)
                if not existed:
                    changes.note("create", dir_path, folder=True)
            except Exception as e:
                failed.append(
                    {
                        "path": shown(dir_path if full_path else dir_path.name),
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
    path: PathOrPaths,
    full_path: FullPath = False,
    skip_chars: Annotated[int, Field(description="Start after this many characters")] = 0,
    max_chars: Annotated[int, Field(description="Characters per file, 100-4000")] = 2000,
    page: Annotated[int, Field(description="Page of a PDF, starting at 1")] = 1,
) -> Dict[str, Any]:
    """
    Read up to 5 files: PDF, Word, Excel, PowerPoint, CSV, notebooks, code, text and archives.
    Long files come in parts: 'is_truncated' says if there is more, which skip_chars or page gets.
    """
    try:
        max_chars = max(100, min(int(max_chars), 4000))
        skip_chars = max(0, int(skip_chars))
        page = max(1, int(page))
        file_paths = safe_paths(path, reading=True)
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
                    parsed["path"] = shown(file_path)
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
    append: Annotated[bool, Field(description="Add to the end of an existing file")] = False,
    overwrite: Annotated[bool, Field(description="Replace an existing file")] = False,
    full_path: FullPath = False,
):
    """Write a text file. If it already exists, set either append or overwrite."""
    try:
        file_path = safe_path(path)
        if (not overwrite and not append) and file_path.exists():
            return {
                "error": f"File already exists at {shown(file_path if full_path else file_path.name)}. Use overwrite=True or append=True."
            }

        file_path.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        existed = file_path.exists()

        # --- DB UPDATE: Delete old record before writing new content ---
        if existed:
            with database.db.cursor() as cur:
                cur.execute("DELETE FROM files WHERE path=?", (str(file_path),))

        with file_path.open(mode, encoding="utf-8") as f:
            f.write(content)

        # --- DB UPDATE: Re-scan the single file to add it back with the new hash ---
        try:
            _reindex(file_path)
        finally:  # The file is written, also if indexing it fails.
            changes.note("write" if existed else "create", file_path, hash=changes.known_hash(file_path))
        return {"success": True}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=DESTRUCTIVE)
def edit_file(
    path: str,
    edits: Annotated[List[Edit], Field(description="Done in order. 'all' changes every place where 'old' is")],
    full_path: FullPath = False,
):
    """
    Change passages of a text file and leave the rest as it is. Prefer this over write_file for existing
    files. 'old' must be the exact text and be there once, so read the file first.
    """
    try:
        file_path = safe_path(path)
        changed = edit(file_path, edits)
        # In place, so that the file stays the same one, with its permissions and creation date.
        with file_path.open("r+b") as f:
            f.write(changed.content)
            f.truncate()
        try:
            _reindex(file_path)
        finally:  # The file is written, also if indexing it fails.
            changes.note("write", file_path, hash=changes.known_hash(file_path))
        return {"success": True, "replaced": changed.replaced}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool(annotations=DESTRUCTIVE)
def delete(
    path: PathOrPaths,
    recursive: Annotated[bool, Field(description="Also delete folders that aren't empty, with everything in them")] = False,
    full_path: FullPath = False,
):
    """Delete files or folders for good; they don't go to the recycle bin. Lists any that failed."""
    try:
        paths_to_delete = safe_paths(path, removing=True)
        failed = []
        for p in until_stopped(paths_to_delete):
            try:
                if not p.exists():
                    failed.append(
                        {
                            "path": shown(p if full_path else p.name),
                            "error": "Path not found",
                        }
                    )
                    continue

                was_folder = p.is_dir()
                known = None if was_folder else changes.known_hash(p)  # Before it is forgotten.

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

                changes.note("delete", p, hash=known, folder=was_folder)
                file_index.forget(p)

            except OSError as e:
                error_msg = str(e)
                if "Directory not empty" in error_msg and not recursive:
                    error_msg = (
                        f"Directory is not empty. Use recursive=True to delete it."
                    )
                failed.append(
                    {"path": shown(p if full_path else p.name), "error": error_msg}
                )
            except Exception as e:
                failed.append(
                    {"path": shown(p if full_path else p.name), "error": str(e)}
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
    src: PathOrPaths,
    dest: Annotated[str, Field(description="New path, or the folder to copy into. Must be a folder for several files")],
    full_path: FullPath = False,
):
    """Copy files, but not folders. Replaces files that have the same name. Lists any that failed."""
    try:
        src_paths = safe_paths(src, reading=True)
        dest_path = safe_path(dest)
        if len(src_paths) > 1:
            dest_path.mkdir(parents=True, exist_ok=True)

        failed = []
        for src_path in until_stopped(src_paths):
            if not src_path.is_file():
                failed.append(
                    {
                        "src": shown(src_path if full_path else src_path.name),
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
                written = shutil.copy2(src_path, final_dest)
                changes.note("copy", written, was=src_path, hash=changes.known_hash(src_path))

                # 2. Re-scan the new file to update the database
                _reindex(final_dest)
            except Exception as e:
                failed.append(
                    {
                        "src": shown(src_path if full_path else src_path.name),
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
def move(
    src: PathOrPaths,
    dest: Annotated[str, Field(description="New path, or the folder to move into. Must be a folder for several items")],
    full_path: FullPath = False,
):
    """Move or rename files and folders to one place. Lists any that failed."""
    try:
        failed = []
        src_paths, dest_path = safe_paths(src, removing=True), safe_path(dest)

        if len(src_paths) > 1:
            if dest_path.exists() and not dest_path.is_dir():
                return {
                    "error": f"Destination '{dest_path}' must be a directory for multiple sources."
                }
            dest_path.mkdir(parents=True, exist_ok=True)

        for src_path in until_stopped(src_paths):
            if not src_path.exists():
                failed.append(
                    {
                        "src": shown(src_path if full_path else src_path.name),
                        "error": "Source does not exist.",
                    }
                )
                continue
            try:
                final_dest = (
                    dest_path / src_path.name if dest_path.is_dir() else dest_path
                )

                _not_into_itself(src_path, final_dest)
                was_folder, known = src_path.is_dir(), changes.known_hash(src_path)
                moved_to = shutil.move(src_path, final_dest)
                _note_move(src_path, moved_to, known, was_folder)
                file_index.relocate(src_path, Path(moved_to))

            except Exception as e:
                failed.append(
                    {
                        "src": shown(src_path if full_path else src_path.name),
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
def batch_move(moves: List[Move], full_path: FullPath = False):
    """Move or rename several files and folders, each to its own place. Lists any that failed."""
    try:
        failed = []
        for item in until_stopped(moves):
            item_src, item_dest = item.get("src"), item.get("dest")
            if not item_src or not item_dest:
                failed.append({"error": "Missing 'src' or 'dest' in a batch item."})
                continue
            try:
                src_path, dest_path = safe_path(item_src, removing=True), safe_path(item_dest)
                if not src_path.exists():
                    failed.append(
                        {
                            "src": shown(src_path if full_path else src_path.name),
                            "error": "Source does not exist.",
                        }
                    )
                    continue

                _not_into_itself(src_path, dest_path)
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                # An existing folder as destination means "move into it".
                was_folder, known = src_path.is_dir(), changes.known_hash(src_path)
                moved_to = shutil.move(src_path, dest_path)
                _note_move(src_path, moved_to, known, was_folder)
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
def get_file_info(path: PathOrPaths, full_path: FullPath = False):
    """Get the size, type, and created and modified times of up to 25 files or folders."""
    try:
        file_paths = safe_paths(path, reading=True)
        if len(file_paths) > 25:
            return {"error": f"Too many paths requested ({len(file_paths)}). Max 25 per call."}

        results = []
        for file_path in file_paths:
            if not file_path.exists():
                results.append({"error": f"{shown(file_path)} does not exist"})
                continue
            try:
                stat = file_path.stat()
                results.append(
                    {
                        "path": shown(file_path if full_path else file_path.name),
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
    path: Annotated[str, Field(description="Folder to search in")],
    name: Annotated[Optional[str], Field(description="Part of the name or path")] = None,
    extension: Extension = None,
    recursive: Annotated[bool, Field(description="Include subfolders")] = True,
    full_path: FullPath = False,
    page: Page = 1,
    page_size: Annotated[int, Field(description="Results per page, 1-50")] = 20,
):
    """Find indexed files by name or type. Files that haven't been scanned yet aren't found; use list_directory for those."""
    try:
        base = safe_path(path, reading=True)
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

        with database.db.cursor() as cur:
            cur.execute(f"SELECT path FROM files WHERE {where_clause} ORDER BY path", params)
            found = [row[0] for row in cur.fetchall()]
        # Files deleted since the last scan are still in the index.
        found = [path for path in found if os.path.exists(path)]
        total_matches = len(found)
        results = [
            shown(path if full_path else Path(path).relative_to(base))
            for path in found[(page - 1) * page_size : page * page_size]
        ]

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
def deduplicate_uploads(directory: str) -> Dict[str, Any]:
    """Delete identical copies directly in a folder, keeping the oldest of each. Says how much space was freed."""
    try:
        resolved = safe_path(directory)

        def removed(path: Path, digest: str) -> None:
            changes.note("delete", path, hash=digest)
            stop_if_asked()

        return clean_duplicate_uploads(str(resolved), on_removed=removed)
    except Exception as e:
        return {"error": str(e)}
