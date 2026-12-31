"""The card that asks before the assistant changes something, see client/permissions.py."""
from typing import Any, Dict, Optional

import streamlit as st

SHOWN = 8


def ask_change(change: Dict[str, Any]) -> Optional[bool]:
    """Show what would happen. True or False once the user has chosen."""
    with st.container(border=True, key="change_permission"):
        st.markdown(f"**{_plain(change['title'])}**")
        files = change.get("files") or []
        for file in files[:SHOWN]:
            to = f" → `{file['to']}`" if file.get("to") else ""
            replaces = " (replaces what is there)" if file.get("replaces") else ""
            st.markdown(f"`{file['path']}`{to}{replaces}")
        more = change.get("count", len(files)) - min(len(files), SHOWN)
        if files and more > 0:
            st.caption(f"and {more:,} more")
        if change.get("place"):
            st.markdown(f"In `{change['place']}`")
        for warning in change.get("warnings") or []:
            st.caption(_plain(warning))
        diff = change.get("diff")
        if diff:
            st.code(_lines(diff), language="diff")
        if change.get("input"):  # What a tool of an added server would be given.
            st.json(change["input"])
        with st.container(horizontal=True):
            if st.button("Do it", type="primary", key="change_yes"):
                return True
            if st.button("No", key="change_no"):
                return False
    return None


def _lines(diff: Dict[str, Any]) -> str:
    marks = {"old": "-", "new": "+", "same": " "}
    lines = [f"{marks[row['kind']]} {row['text']}" if row["kind"] in marks else "  …" for row in diff["rows"]]
    if diff.get("left_out"):
        lines.append(f"  … and {diff['left_out']:,} more changed lines")
    return "\n".join(lines)


def _plain(text: str) -> str:
    """File names go into these, and mustn't act as Markdown."""
    return "".join(f"\\{c}" if c in "\\`*_[]<>#" else c for c in str(text))
