"""
What a tool call will do, in words that the user can decide on. It looks at the disk and plays
the call through without changing anything, so that the question says what would really happen.
It follows servers/files.py: change both together.
"""
import os
import stat
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from client.tool_names import TITLES, tool_title
from helpers.helpers import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from servers.access import holds_settings, safe_path, safe_paths
from utils.deduplication import find_copies
from utils.folder_guard import SettingsError
from utils.text_edit import MAX_BYTES, EditError, changed_lines, edit, read_text

MAX_FILES = 50  # So many are listed with a question.
COUNT_LIMIT = 20_000  # Folders can hold a million files. Counting stops here,
COUNT_SECONDS = 1.0  # or after this long.
HASH_SECONDS = 10.0  # For looking for duplicates.
NO_UNDO = "This can't be undone. Deleted files don't go to the recycle bin."

# The arguments of our reading tools that are paths.
_READS = {
    "read_file": "path", "list_directory": "path", "search_files": "path", "get_file_info": "path",
    "copy_file": "src", "get_media_info": "path", "inspect_image": "path", "search_images_by_image": "path",
}
_IMAGE_TOOLS = {"get_media_info", "inspect_image", "search_images_by_image", "export_images_metadata_csv"}


class _Fails(Exception):
    """The call can't work, so there is nothing to ask. The tool says what is wrong."""


def describe(tool: str, args: dict, only_looks: bool, builtin: bool = True) -> Optional[dict]:
    """What to ask before this call, or None if there is nothing to ask. `builtin` if it is a tool of ours."""
    if not builtin:
        return None if only_looks else _other(tool, args)
    if only_looks or tool == "create_directory":
        return None
    handler = _HANDLERS.get(tool)
    if handler is None:
        return None if tool in TITLES or tool == "search_chat" else _other(tool, args)
    try:
        given = _validated(tool, args)
        ask = None if given is None else handler(given)
        return ask and {**ask, "tool": tool}
    except (_Fails, OSError, EditError):
        return None
    except Exception as error:  # Better to ask without knowing than to delete without asking.
        print(f"[permissions] Couldn't check {tool}: {error!r}")
        return _ask(f"Let the assistant use {tool_title(tool)}?", "Allow", permanent=True,
                    warnings=["MediaMCP couldn't check what this would change.", NO_UNDO])


def outside_paths(tool: str, args: dict) -> List[Path]:
    """The existing files and folders that this call only reads and isn't allowed to yet."""
    try:
        given = _validated(tool, args) if tool in _READS else None
        value = given.get(_READS[tool]) if given else None
        found = [_outside(text) for text in (value if isinstance(value, list) else [value])]
        return list(dict.fromkeys(path for path in found if path))
    except SettingsError:  # Then everything is blocked, and a yes wouldn't help.
        return []
    except Exception as error:
        print(f"[permissions] Couldn't check what {tool} reads: {error!r}")
        return []


def _outside(text: Any) -> Optional[Path]:
    # Network paths are left alone: just looking signs in to that server, see utils/mentions.py.
    if not isinstance(text, str) or not text or os.path.expanduser(text)[:2].replace("/", "\\") == "\\\\":
        return None
    try:
        path = Path(text).expanduser().resolve()
        if not path.exists() or holds_settings(path):
            return None
        safe_path(path, reading=True)
        return None  # It can be read already.
    except SettingsError:
        raise
    except PermissionError:
        return path
    except (OSError, ValueError, RuntimeError):
        return None


def _validated(tool: str, args: Any) -> Optional[dict]:
    """The arguments as the tool itself would get them, or None if it would refuse them."""
    if tool in _IMAGE_TOOLS:
        from servers.images import mcp
    else:
        from servers.files import mcp
    try:
        return mcp._tool_manager.get_tool(tool).fn_metadata.validate_arguments(args)
    except Exception:
        return None


def _resolve(path: str, **how: bool) -> Path:
    try:
        return safe_path(path, **how)
    except (OSError, ValueError, RuntimeError, TypeError):
        raise _Fails from None


def _resolve_all(paths: Any, **how: bool) -> List[Path]:
    try:
        return safe_paths(paths, **how)
    except (OSError, ValueError, RuntimeError, TypeError):
        raise _Fails from None


# --- The disk as it would be after some of the work ---


@dataclass
class _Node:
    folder: bool
    real: Optional[Path]  # Where its content is on the disk now; None for a folder that would be made.
    path: Path
    placed: bool = False  # Put there by this call.


def _key(path: Path) -> str:
    return os.path.normcase(str(path))


class _Disk:
    """The real disk, with the changes that the call would have made so far."""

    def __init__(self):
        self._changed: Dict[str, Optional[_Node]] = {}  # None: nothing there any more.
        self._added: Dict[str, set] = defaultdict(set)  # Changed entries, by folder.

    def node(self, path: Path) -> Optional[_Node]:
        key = _key(path)
        if key in self._changed:
            return self._changed[key]
        for parent in path.parents:
            above = self._changed.get(_key(parent), False)
            if above is False:
                continue
            if above is None or not above.folder or above.real is None:
                return None
            return self._on_disk(above.real / path.relative_to(parent), path)
        return self._on_disk(path, path)

    @staticmethod
    def _on_disk(real: Path, path: Path) -> Optional[_Node]:
        try:
            return _Node(stat.S_ISDIR(os.stat(real).st_mode), real, path)
        except (OSError, ValueError):
            return None

    def _under(self, path: Path) -> List[str]:
        prefix = _key(path).rstrip(os.sep) + os.sep
        return [key for key in self._changed if key.startswith(prefix)]

    def put(self, path: Path, node: Optional[_Node]) -> None:
        for key in self._under(path):
            del self._changed[key]
        self._changed[_key(path)] = node
        self._added[_key(path.parent)].add(_key(path))

    def move(self, src: Path, dest: Path) -> None:
        node = self.node(src)
        below = [(key, self._changed[key]) for key in self._under(src)]
        self.put(src, None)
        self.put(dest, _Node(node.folder, node.real, dest, placed=True))
        for key, child in below:
            new = dest / key[len(_key(src).rstrip(os.sep)) + 1:]
            if child:
                new = dest / child.path.relative_to(src)
                child = _Node(child.folder, child.real, new, child.placed)
            self.put(new, child)

    def make_folders(self, path: Path) -> bool:
        """Like mkdir(parents=True, exist_ok=True). False if it would fail."""
        if not os.path.exists(path.anchor or "."):
            return False
        for folder in [*reversed(path.parents), path]:
            node = self.node(folder)
            if node is None:
                self.put(folder, _Node(True, None, folder))
            elif not node.folder:
                return False
        return True

    def children(self, path: Path) -> Iterator[Tuple[Path, bool]]:
        """What is in a folder, each with whether it is a folder to go into."""
        node = self.node(path)
        if node.real:
            with os.scandir(node.real) as entries:
                for entry in entries:
                    child = path / entry.name
                    if _key(child) not in self._changed:
                        yield child, entry.is_dir(follow_symlinks=False) and not _is_junction(entry)
        for key in list(self._added.get(_key(path), ())):
            added = self._changed.get(key)
            if added:
                yield added.path, added.folder


def _is_junction(entry: os.DirEntry) -> bool:
    """A link to a folder that Windows doesn't call a link. Deleting removes only the link."""
    tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
    return tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)


@dataclass
class _Done:
    """One thing that would be moved or copied."""

    src: Path
    dest: Path
    folder: bool
    replaced: Optional[_Node]


def _move(disk: _Disk, src: Path, dest: Path) -> Optional[_Done]:
    """What moving this would do. None if it would fail or change nothing."""
    node, target = disk.node(src), disk.node(dest)
    if target and target.folder:
        if _key(src) == _key(dest):
            return None
        dest = dest / src.name
        if disk.node(dest):
            return None
    replaced = None
    if _key(src) == _key(dest):
        if str(src) == str(dest):  # Only other capitals is still a change.
            return None
    else:
        replaced = disk.node(dest)
        if node.folder:
            if replaced or dest.is_relative_to(src) or not disk.make_folders(dest.parent):
                return None
        else:
            parent = disk.node(dest.parent)
            if not parent or not parent.folder:
                return None
    disk.move(src, dest)
    return _Done(src, dest, node.folder, replaced)


def _copy(disk: _Disk, src: Path, dest: Path) -> Optional[_Done]:
    """What copy_file does with one source. None if it would fail."""
    node = disk.node(src)
    if not node or node.folder:
        return None
    target = disk.node(dest)
    if target and target.folder:
        dest = dest / src.name
    if not disk.make_folders(dest.parent):
        return None
    target = disk.node(dest)
    if target and target.folder:  # copy2 then puts it inside.
        dest = dest / src.name
        target = disk.node(dest)
    if target and (target.folder or _key(src) == _key(dest) or _same_file(node.real, target.real)):
        return None
    disk.put(dest, _Node(False, node.real, dest, placed=True))
    return _Done(src, dest, False, target)


def _same_file(one: Optional[Path], other: Optional[Path]) -> bool:
    try:
        return os.path.samefile(one, other)
    except (OSError, TypeError):
        return False


# --- Words ---


def kind_of(path: Path, folder: bool = False) -> str:
    """ "folder", "photo", "video" or "file". """
    if folder:
        return "folder"
    ending = Path(path).suffix.lower()
    return "photo" if ending in IMAGE_EXTENSIONS else "video" if ending in VIDEO_EXTENSIONS else "file"


def counted(kinds: List[str]) -> str:
    """Like "1 photo", "12 photos and videos" or "2 folders and 3 files"."""
    number = Counter(kinds)
    folders, rest = number.pop("folder", 0), sum(number.values())
    parts = [_plural(folders, "folder")] if folders else []
    if rest:
        if len(number) == 1:
            parts.append(_plural(rest, next(iter(number))))
        else:
            parts.append(f"{rest:,} {'photos and videos' if set(number) == {'photo', 'video'} else 'files'}")
    return " and ".join(parts)


def _plural(number: int, word: str) -> str:
    return f"{number:,} {word}{'' if number == 1 else 's'}"


def _name(path: Path) -> str:
    return path.name or str(path)


def _the(path: Path, folder: bool) -> str:
    return f"the folder {_name(path)}" if folder else _name(path)


def _file(path: Path, to: Optional[Path] = None, replaces: bool = False, folder: bool = False) -> dict:
    return {"path": str(path), "to": None if to is None else str(to), "replaces": replaces, "folder": folder}


def _ask(title: str, action: str, files: List[dict] = [], count: Optional[int] = None, place: Optional[Path] = None,
         warnings: List[str] = [], permanent: bool = False, group: str = "", diff: Optional[dict] = None) -> dict:
    return {
        "tool": "", "title": title, "action": action,
        "files": sorted(files, key=lambda f: not f["replaces"])[:MAX_FILES],  # What gets lost is seen first.
        "count": len(files) if count is None else count,
        "place": None if place is None else str(place),
        "warnings": list(warnings), "permanent": permanent,
        # What can't be undone is asked every time.
        "choices": ["once", "no"] if permanent else ["once", "chat", "always", "no"],
        "group": "" if permanent else group,
        "diff": diff,  # The changed lines of a text file.
    }


def _other(tool: str, args: Any) -> dict:
    """A tool of a server that the user added. All we know is that it may change something."""
    ask = _ask(f"Let the assistant use {tool_title(tool)}?", "Allow", group=tool,
               warnings=["MediaMCP can't tell what it will change."])
    return {**ask, "tool": tool, "input": args if isinstance(args, dict) else {}}


# --- Each tool ---


def _write_file(given: dict) -> Optional[dict]:
    path = _resolve(given["path"])
    if not path.is_file():  # A new file loses nothing, and a folder can't be written.
        return None
    if given["append"]:
        return _ask(f"Add to {path.name}?", "Add", [_file(path)], place=path.parent, group="write",
                    diff=_written(path, given["content"], append=True))
    if not given["overwrite"]:
        return None
    return _ask(f"Replace {path.name}?", "Replace", [_file(path, replaces=True)], place=path.parent,
                warnings=["What is in it now will be lost."], permanent=True, diff=_written(path, given["content"]))


def _written(path: Path, content: str, append: bool = False) -> Optional[dict]:
    """The lines that write_file changes. None if that can't be shown."""
    if len(content) > MAX_BYTES:
        return None
    try:
        before, encoding = read_text(path)
    except (OSError, EditError):  # Not a text, or too large.
        return None
    if append and encoding != "utf-8":  # What is added wouldn't fit to the rest.
        return None
    content = content.replace("\n", os.linesep)  # As writing in text mode does.
    return changed_lines(before, before + content if append else content)


def _edit_file(given: dict) -> dict:
    path = _resolve(given["path"])
    edited = edit(path, given["edits"])
    # The old text stays in the chat, so this can be allowed for the chat.
    return _ask(f"Change {path.name}?", "Change", [_file(path)], place=path.parent, group="edit",
                diff=changed_lines(edited.before, edited.after))


def _export(given: dict) -> Optional[dict]:
    path = _resolve(given["output_path"])
    limit = given["limit"]
    if path.suffix.lower() != ".csv" or path.is_dir() or (limit is not None and limit <= 0):
        return None
    # It is written to a ".tmp" file next to it first, which replaces one that is there.
    replaced = [p for p in (path, path.with_name(path.name + ".tmp")) if p.is_file()]
    if not replaced:
        return None
    return _ask(f"Replace {replaced[0].name}?", "Replace", [_file(p, replaces=True) for p in replaced],
                place=path.parent, warnings=["What is in it now will be lost."], permanent=True)


def _duplicates(given: dict) -> Optional[dict]:
    folder = _resolve(given["directory"])
    if not folder.is_dir():
        return None
    try:
        copies = [path for path, _ in find_copies(folder, deadline=time.monotonic() + HASH_SECONDS)[1]]
    except TimeoutError:
        return _ask(f"Delete the duplicate files in {_name(folder)}?", "Delete", place=folder, permanent=True,
                    warnings=["There is too much to check which files those are.", NO_UNDO])
    if not copies:
        return None
    if len(copies) == 1:
        title = f"Delete the duplicate {copies[0].name}?"
    else:
        what = counted([kind_of(p) for p in copies]).split(" ", 1)
        title = f"Delete {what[0]} duplicate {what[1]} in {_name(folder)}?"
    return _ask(title, "Delete", [_file(p) for p in copies], place=folder, permanent=True,
                warnings=["Of identical files the oldest one is kept.", NO_UNDO])


@dataclass
class _Count:
    """What is in the folders that would be deleted, as far as there was time to look."""

    files: int = 0
    media: int = 0
    folders: int = 0
    more: bool = False
    left: int = 0  # How many entries may still be looked at.
    until: float = 0.0

    def add(self, disk: _Disk, folder: Path) -> None:
        waiting = [folder]
        while waiting:
            try:
                for child, is_folder in disk.children(waiting.pop()):
                    if self.left <= 0 or time.monotonic() > self.until:
                        self.more = True
                        return
                    self.left -= 1
                    if is_folder:
                        self.folders += 1
                        waiting.append(child)
                    else:
                        self.files += 1
                        self.media += kind_of(child) != "file"
            except OSError:  # Can't look into it, so there may be more.
                self.more = True


def _delete(given: dict) -> Optional[dict]:
    disk, count = _Disk(), _Count(left=COUNT_LIMIT, until=time.monotonic() + COUNT_SECONDS)
    files, folders, empty = [], [], 0
    for path in _resolve_all(given["path"], removing=True):
        node = disk.node(path)
        if not node:
            continue
        if node.folder:
            try:
                has_something = next(disk.children(path), None) is not None
            except OSError:
                has_something = True
            if has_something and not given["recursive"]:
                continue  # The tool refuses to delete it.
            if has_something:
                count.add(disk, path)
            empty += not has_something
            folders.append(path)
        else:
            files.append(path)
        disk.put(path, None)
    if not files and not folders:
        return None
    warnings = [NO_UNDO]
    others = count.files - count.media
    if count.media and others:
        holds = "it also holds" if len(folders) == 1 else "they also hold"
        number = f"more than {others:,} files" if count.more else _plural(others, "file")
        warnings.append(f"Besides photos and videos, {holds} {number} of other kinds.")
    if count.folders:
        inside = "it" if len(folders) == 1 else "them"
        number = f"more than {count.folders:,} folders" if count.more else _plural(count.folders, "folder")
        warnings.append(f"This includes {number} inside {inside}.")
    listed = [_file(p, folder=True) for p in folders] + [_file(p) for p in files]
    return _ask(_delete_title(files, folders, empty, count), "Delete", listed, permanent=True, warnings=warnings)


def _delete_title(files: List[Path], folders: List[Path], empty: int, count: _Count) -> str:
    if not folders:
        return f"Delete {_name(files[0]) if len(files) == 1 else counted([kind_of(p) for p in files])}?"
    if count.more:
        inside = f"more than {count.files:,} files"
    elif count.files:
        inside = "the file" if count.files == 1 else f"the {count.files:,} files"
    else:
        inside = "the folders" if count.folders else ""
    them = "it" if len(folders) == 1 else "them"
    if len(folders) == 1:
        folder = f"the {'empty ' if empty else ''}folder {_name(folders[0])}"
    else:
        folder = _plural(len(folders), "empty folder" if empty == len(folders) else "folder")
    if not files:
        return f"Delete {folder} and {inside} in {them}?" if inside else f"Delete {folder}?"
    what = _name(files[0]) if len(files) == 1 else counted([kind_of(p) for p in files])
    return f"Delete {what} and {folder}" + (f" with {inside} in {them}?" if inside else "?")


def _move_tool(given: dict) -> Optional[dict]:
    sources = _resolve_all(given["src"], removing=True)
    dest = _resolve(given["dest"])
    disk = _Disk()
    if len(sources) > 1:
        node = disk.node(dest)
        if (node and not node.folder) or not disk.make_folders(dest):
            return None
    done = []
    for src in sources:
        if not disk.node(src):
            continue
        node = disk.node(dest)
        done.append(_move(disk, src, dest / src.name if node and node.folder else dest))
    return _moving([d for d in done if d])


def _batch_move(given: dict) -> Optional[dict]:
    disk, done = _Disk(), []
    for item in given["moves"]:
        if not item.get("src") or not item.get("dest"):
            continue
        try:
            src, dest = _resolve(item["src"], removing=True), _resolve(item["dest"])
        except _Fails:
            continue  # The others are still moved.
        inside = dest != src and dest.is_relative_to(src)  # The tool refuses that.
        if disk.node(src) and not inside and disk.make_folders(dest.parent):
            done.append(_move(disk, src, dest))
    return _moving([d for d in done if d])


def _moving(done: List[_Done]) -> Optional[dict]:
    if not done:
        return None
    renames = all(d.src.parent == d.dest.parent for d in done)
    places = {d.dest.parent for d in done}
    place = places.pop() if len(places) == 1 else None
    what = counted([kind_of(d.src, d.folder) for d in done])
    first = done[0]
    if len(done) == 1 and renames:
        title = f"Rename {_the(first.src, first.folder)} to {first.dest.name}?"
    elif len(done) == 1:
        new_name = "" if first.src.name == first.dest.name else f" as {first.dest.name}"
        title = f"Move {_the(first.src, first.folder)} to {_name(first.dest.parent)}{new_name}?"
    elif renames:
        title = f"Rename {what}?"
    else:
        title = f"Move {what} to {_name(place)}?" if place else f"Move {what}?"

    warnings = []
    there = [d for d in done if d.replaced and not d.replaced.placed]
    twice = sum(1 for d in done if d.replaced and d.replaced.placed)
    if len(there) == 1:
        warnings.append(f"{there[0].dest.name} is already there and will be replaced.")
    elif there:
        same = all(d.src.name.lower() == d.dest.name.lower() for d in there)
        warnings.append(f"{len(there):,} files with the same name{'' if same else 's'} there will be replaced.")
    if twice:
        warnings.append(f"{_plural(twice, 'file')} will be lost, because another one gets the same name after it.")
    lost_ending = [d for d in done if not d.folder and d.src.suffix and not d.dest.suffix]
    if lost_ending:
        d = lost_ending[0]
        warnings.append(f"{d.dest.name} won't have the ending {d.src.suffix} any more, so it may not open.")
    listed = [_file(d.src, d.dest, d.replaced is not None, d.folder) for d in done]
    return _ask(title, "Rename" if renames else "Move", listed, place=place, warnings=warnings,
                permanent=bool(there or twice), group="move")


def _copy_tool(given: dict) -> Optional[dict]:
    sources = _resolve_all(given["src"], reading=True)
    dest = _resolve(given["dest"])
    disk = _Disk()
    if len(sources) > 1 and not disk.make_folders(dest):
        return None
    done = [d for d in (_copy(disk, src, dest) for src in sources) if d]
    lost = [d for d in done if d.replaced and not d.replaced.placed]  # Copies of this call lose nothing.
    if not lost:
        return None
    places = {d.dest.parent for d in done}
    place = places.pop() if len(places) == 1 else None
    if len(done) == 1:
        first = done[0]
        title = f"Replace {first.dest.name}?"
        source = first.src.name if first.src.name != first.dest.name else f"the one in {_name(first.src.parent)}"
        warnings = [f"It will be replaced with a copy of {source}."]
    else:
        to = f" to {_name(place)}" if place else ""
        title = f"Copy {counted([kind_of(d.src) for d in done])}{to} and replace {_plural(len(lost), 'file')}?"
        warnings = [f"{_plural(len(lost), 'file')} with the same name there will be replaced."]
    listed = [_file(d.src, d.dest, d in lost) for d in done]
    return _ask(title, "Replace", listed, place=place, warnings=warnings, permanent=True)


_HANDLERS = {
    "write_file": _write_file, "edit_file": _edit_file, "delete": _delete, "copy_file": _copy_tool, "move": _move_tool,
    "batch_move": _batch_move, "deduplicate_uploads": _duplicates, "export_images_metadata_csv": _export,
}
