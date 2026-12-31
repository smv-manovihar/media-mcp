"""What the tools are called on the page, and how a call to one went."""
import re
from typing import Any, Dict, Tuple
from urllib.parse import urlsplit

TITLES = {
    "allowed_paths": "Check allowed folders",
    "current_directory": "Check the open folder",
    "list_directory": "List folder",
    "create_directory": "Create folder",
    "read_file": "Read file",
    "write_file": "Write file",
    "edit_file": "Change file",
    "delete": "Delete",
    "copy_file": "Copy",
    "move": "Move",
    "batch_move": "Move several",
    "get_file_info": "Get file details",
    "search_files": "Search files",
    "deduplicate_uploads": "Remove duplicates",
    "search_images_by_description": "Search photos",
    "search_images_by_image": "Find similar photos",
    "search_images_by_metadata": "Search photo details",
    "export_images_metadata_csv": "Export photo details",
    "get_media_info": "Get media details",
    "inspect_image": "Look at photo",
    "web_fetch": "Read web page",
    "web_search": "Search the web",
    "search_chat": "Look back in this chat",
    "ask_user": "Ask you",
}
# What our tools were called before. Old chats still have these names: the ones that only look, and the others.
FORMER_LOOKS = {
    "search_by_image": "Find similar photos",
    "search_photos": "Search photos",
    "search_images": "Search photos",
    "search_image_by_text": "Search photos",
    "search_image_by_metadata": "Search photo details",
    "search_web": "Search the web",
    "scrape_site": "Read web page",
    "scrape_site_content": "Read web page",
    "scrape_links": "Read web page",
    "extract_relevant_content": "Read web page",
    "current_datetime": "Check the time",
}
FORMER_CHANGES = {
    "move_file": "Move",
    "move_directory": "Move folder",
    "batch_move_files": "Move several",
    "delete_file": "Delete",
    "delete_directory": "Delete folder",
    "delete_directory_recursive": "Delete folder",
}


def tool_title(name: str) -> str:
    for titles in (TITLES, FORMER_LOOKS, FORMER_CHANGES):
        if name in titles:
            return titles[name]
    words = re.sub(r"\W+", " ", (name or "Tool").replace("_", " ")).strip()
    return words[:1].upper() + words[1:]


def step_title(name: str, args: Any) -> str:
    """The title of one call, with what it was about: a file, a folder, an address or words."""
    title = tool_title(name)
    if not isinstance(args, dict):
        return title
    if name == "search_files":
        endings = args.get("extension") or []
        endings = [endings] if isinstance(endings, str) else endings if isinstance(endings, list) else []
        endings = [f".{str(ending).strip().lstrip('*').lstrip('.')}" for ending in endings if str(ending).strip()]
        if endings:
            title = f"Search {', '.join(endings[:3])}{'…' if len(endings) > 3 else ''} files"
        folder = _name(args.get("path"))
        return f"{title}{_searched(args.get('name'))}{f' in {folder}' if folder else ''}"
    if name in ("search_images_by_description", "web_search", "search_chat"):
        return title + _searched(args.get("query"))
    if name == "search_images_by_metadata":
        what = [args.get(key) for key in ("make", "model", "city", "country")]
        return title + _searched(", ".join(str(value) for value in what if value))
    if name == "web_fetch":
        try:
            host = re.sub(r"^www\.", "", urlsplit(str(args.get("url") or "")).hostname or "")
        except ValueError:  # The model can write anything there.
            host = ""
        return f"Read {_short(host)}" if host else title
    if name == "batch_move":
        moves = args.get("moves")
        return f"Move {len(moves)} files" if isinstance(moves, list) and len(moves) > 1 else title
    if name in ("move", "copy_file"):
        what, to = _named(args.get("src")), _name(args.get("dest"))
        return f"{title} {what}{f' to {to}' if to else ''}" if what else title
    if name == "write_file" and args.get("append"):
        return f"Add to {_name(args.get('path')) or 'file'}"
    what = _named(args.get(_ABOUT[name][1])) if name in _ABOUT else ""
    return f"{_ABOUT[name][0]} {what}" if what else title


# Tool -> (words before the file or folder, where that is in what it was given).
_ABOUT = {
    "list_directory": ("Look in", "path"),
    "create_directory": ("Create folder", "path"),
    "read_file": ("Read", "path"),
    "write_file": ("Write", "path"),
    "edit_file": ("Change", "path"),
    "delete": ("Delete", "path"),
    "get_file_info": ("Get details of", "path"),
    "get_media_info": ("Get details of", "path"),
    "inspect_image": ("Look at", "path"),
    "search_images_by_image": ("Find photos like", "path"),
    "export_images_metadata_csv": ("Export photo details to", "output_path"),
    "deduplicate_uploads": ("Remove duplicates in", "directory"),
}


def _name(path: Any) -> str:
    """The last part of a path. Empty for the folder it is in already."""
    if not isinstance(path, str):
        return ""
    name = re.split(r"[\\/]", path.strip().rstrip("\\/"))[-1]
    return "" if name in ("", ".") else _short(name)


def _named(paths: Any) -> str:
    """The name of one, or how many there are."""
    if isinstance(paths, list):
        return _name(paths[0]) if len(paths) == 1 else f"{len(paths)} items" if paths else ""
    return _name(paths)


def _searched(words: Any) -> str:
    words = " ".join(str(words or "").split())
    return f" for “{_short(words)}”" if words else ""


def _short(text: str, most: int = 50) -> str:
    return text if len(text) <= most else f"{text[:most - 1].rstrip()}…"


def finished_state(call: Dict[str, Any]) -> str:
    """The state to save once the answer is over: nothing is running any more."""
    status = call.get("status", "success")
    if status == "running":
        return "stopped"
    failed, total = failures(call.get("output"))
    return "error" if call.get("is_error") or (failed and failed == total) else status


def failures(output: Any) -> Tuple[int, int]:
    """Tools that take several files report an error for each one, among the results."""
    results = output.get("results") if isinstance(output, dict) else None
    if not isinstance(results, list):
        return 0, 0
    return sum(isinstance(r, dict) and "error" in r for r in results), len(results)
