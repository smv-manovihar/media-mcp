"""Ask before the assistant reads files that a message mentions by their path."""
import ipaddress
from pathlib import Path
from typing import Dict, List, Optional

import streamlit as st

from servers.access import can_read, holds_settings


def is_this_computer() -> bool:
    """Whether the browser runs on the computer whose files are being opened."""
    address = st.context.ip_address
    if address is None:  # Streamlit's answer for localhost.
        return True
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    return (getattr(parsed, "ipv4_mapped", None) or parsed).is_loopback


def allowed_in_chat(chat_id: Optional[str]) -> set:
    """What the user allowed for a whole chat. Forgotten when the page is closed."""
    chats: Dict[str, set] = st.session_state.setdefault("chat_file_access", {})
    return chats.setdefault(chat_id, set()) if chat_id else set()


def needing_permission(paths: List[Path], chat_id: Optional[str]) -> List[Path]:
    """The mentioned files and folders that the tools can't read yet."""
    allowed = allowed_in_chat(chat_id)
    return [
        p for p in paths
        if not can_read(p)
        and not holds_settings(p)  # Never readable, so there is nothing to ask.
        and not any(p.is_relative_to(a) for a in allowed)
    ]


def ask_permission(message: Optional[str], paths: List[Path]) -> Optional[str]:
    """
    Show the permission card, below the message unless that is in the chat already.
    Returns "once", "chat" or "no" once answered.
    """
    if message is not None:
        with st.chat_message("user"):
            st.markdown(message)
    with st.container(border=True, key="file_permission"):
        st.markdown("**Let the assistant read this?** It's outside your allowed folders.")
        for path in paths:
            what = "📁 Folder and everything in it" if path.is_dir() else "📄 File"
            st.markdown(f"{what}: `{path}`")
        st.caption("Read only: nothing can be changed or deleted. What it reads is sent to your AI provider.")
        with st.container(horizontal=True):
            if st.button("Allow once", type="primary", key="allow_once"):
                return "once"
            if st.button("Allow for this chat", key="allow_chat"):
                return "chat"
            if st.button("Don't allow", key="allow_no"):
                return "no"
    return None
