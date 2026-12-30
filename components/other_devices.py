"""Whether phones and other computers on the network can open the app."""
import socket

import streamlit as st

from components.file_access import is_this_computer
from config.settings import load_config, save_config


def block_other_devices() -> None:
    """Show other devices nothing unless the user allows them. Comes before anything else."""
    if is_this_computer() or load_config().open_to_network:
        return
    st.title("📁 MediaMCP")
    st.info(
        "MediaMCP is only open on the computer it runs on.\n\n"
        "To use it here, turn on **📁 Folders → 📱 Other Devices** on that computer, then reload this page. "
        f"If this is that computer, open http://localhost:{st.get_option('server.port')} instead."
    )
    st.stop()


def _save() -> None:
    if is_this_computer():
        config = load_config()
        config.open_to_network = st.session_state.open_to_network
        save_config(config)


def _own_address() -> str:
    """This computer's address on the network, or "" without one."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
        try:
            connection.connect(("192.0.2.1", 1))  # Only picks the network; nothing is sent.
            return connection.getsockname()[0]
        except OSError:
            return ""


def render_other_devices() -> None:
    allowed = load_config().open_to_network
    with st.expander("📱 Other Devices", expanded=allowed):
        here = is_this_computer()
        st.toggle(
            "Let devices on my network use MediaMCP",
            value=allowed,
            key="open_to_network",
            on_change=_save,
            disabled=not here,
            help=None if here else "Only the computer that MediaMCP runs on can change this.",
        )
        if not allowed:
            st.caption("Only this computer can open it.")
            return
        address = _own_address()
        if address:
            st.caption("On a device on the same network, open:")
            st.code(f"http://{address}:{st.get_option('server.port')}", language=None)
        else:
            st.caption("This computer isn't on a network right now.")
        st.warning(
            "There is no password. Anyone on your network can read your chats, change the settings, "
            "and change or delete files in your allowed folders. Turn it off on public Wi-Fi."
        )
