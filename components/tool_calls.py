"""How the tools that the assistant used are shown: what each one does and how it went."""
import re
from typing import Any, Dict, List, Tuple

import streamlit as st

# Tool -> what it is called on the page, and its icon.
_TOOLS = {
    "allowed_paths": ("Check allowed folders", "rule_folder"),
    "current_directory": ("Check current folder", "folder_managed"),
    "list_directory": ("List folder", "folder_open"),
    "create_directory": ("Create folder", "create_new_folder"),
    "read_file": ("Read file", "description"),
    "write_file": ("Write file", "edit_note"),
    "delete": ("Delete", "delete"),
    "copy_file": ("Copy", "content_copy"),
    "move": ("Move", "drive_file_move"),
    "batch_move": ("Move several", "drive_file_move"),
    "get_file_info": ("Get file details", "info"),
    "search_files": ("Search files", "search"),
    "deduplicate_uploads": ("Remove duplicates", "cleaning_services"),
    "search_images_by_description": ("Search photos", "image_search"),
    "search_images_by_image": ("Find similar photos", "photo_library"),
    "search_images_by_metadata": ("Search photo details", "manage_search"),
    "export_images_metadata_csv": ("Export photo details", "table_view"),
    "get_media_info": ("Get media details", "perm_media"),
    "inspect_image": ("Look at photo", "visibility"),
    "extract_relevant_content": ("Read web page", "language"),
    "web_fetch": ("Read web page", "language"),
    "web_search": ("Search the web", "travel_explore"),
}

# State -> its icon, and the color and word next to the tool's name.
_STATES = {
    "running": ("spinner", "gray", "Running…"),
    "success": (":material/check_circle:", "gray", ""),
    "error": (":material/error:", "red", "Failed"),
    "stopped": (":material/stop_circle:", "orange", "Stopped"),
}


def tool_title(name: str) -> str:
    if name in _TOOLS:
        return _TOOLS[name][0]
    words = re.sub(r"\W+", " ", (name or "Tool").replace("_", " ")).strip()
    return words[:1].upper() + words[1:]


def finished_state(call: Dict[str, Any]) -> str:
    """The state to save once the answer is over: nothing is running any more."""
    status = call.get("status", "success")
    if status == "running":
        return "stopped"
    failed, total = _failures(call.get("output"))
    return "error" if call.get("is_error") or (failed and failed == total) else status


def _failures(output: Any) -> Tuple[int, int]:
    """Tools that take several files report an error for each one, among the results."""
    results = output.get("results") if isinstance(output, dict) else None
    if not isinstance(results, list):
        return 0, 0
    return sum(isinstance(r, dict) and "error" in r for r in results), len(results)


def render_thought_process(monologue: str, calls: List[Dict[str, Any]], live: bool = False) -> None:
    """
    What the assistant said and did before its answer. While it is `live`, this is
    open and unfinished tools have a spinner. Later they are shown as stopped.
    """
    with st.expander(f"Thought process{_summary(calls, live)}", expanded=live):
        if monologue:
            st.markdown(monologue)
        for call in calls:
            _render_call(call, live)


def _summary(calls: List[Dict[str, Any]], live: bool) -> str:
    if not calls:
        return ""
    parts = [f"{len(calls)} tool{'s' if len(calls) != 1 else ''}"]
    if not live:
        states = [finished_state(call) for call in calls]
        parts += [f"{states.count(s)} {word}" for s, word in (("error", "failed"), ("stopped", "stopped")) if s in states]
    return f" :gray[· {' · '.join(parts)}]"


def _heading(call: Dict[str, Any], live: bool) -> Tuple[str, str]:
    """The label and icon of a tool call. The icon is its state, which the words repeat."""
    name = call.get("name") or "Tool"
    state = "running" if live and call.get("status") == "running" else finished_state(call)
    icon, color, word = _STATES.get(state, _STATES["success"])
    failed, total = _failures(call.get("output"))
    if state == "success" and failed:
        color, word = "orange", f"{failed} of {total} failed"
    took = "" if state == "running" else _duration(call.get("seconds"))
    parts = [f":material/{_TOOLS.get(name, ('', 'extension'))[1]}:", tool_title(name)]
    if word:
        parts.append(f":{color}[{word}]")
    if took:
        parts.append(f":gray[{took}]")
    return " ".join(parts), icon


def _duration(seconds: Any) -> str:
    if not isinstance(seconds, (int, float)):
        return ""
    if seconds < 0.1:
        return "under 0.1 s"
    if seconds < 59.95:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} min {rest} s"


def _render_call(call: Dict[str, Any], live: bool) -> None:
    label, icon = _heading(call, live)
    args, output = call.get("args"), call.get("output")
    with st.expander(label, icon=icon, type="step"):
        st.caption(f"`{call.get('name') or 'Tool'}`")
        if isinstance(args, dict):
            args = {name: value for name, value in args.items() if value is not None}
        if args and isinstance(args, dict):
            st.json(args)
        elif args:
            st.code(str(args), language=None, wrap_lines=True)

        if call.get("is_error") or finished_state(call) == "error":
            _render_error(output)
        elif output not in (None, ""):
            with st.expander("Result", type="compact"):
                if isinstance(output, (dict, list)):
                    st.json(output)
                else:
                    st.markdown(output)
        elif not (live and call.get("status") == "running"):
            st.caption("No result")


def _render_error(output: Any) -> None:
    more = None
    failed, _ = _failures(output)
    if failed:
        text = "\n\n".join(str(r["error"]) for r in output["results"] if isinstance(r, dict) and "error" in r)
    elif isinstance(output, dict):
        more = {k: v for k, v in output.items() if k not in ("error", "is_error", "success")}
        text = str(output.get("error") or output.get("message") or "It didn't say why.")
    else:
        text = str(output or "It didn't say why.")
    st.error(text, icon=":material/error:")
    if more:
        st.json(more, expanded=False)
