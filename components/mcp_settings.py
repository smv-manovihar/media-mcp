"""Sidebar page for switching MCP servers on and off and adding new ones."""
import re
from urllib.parse import urlsplit

import streamlit as st

from client.mcp_hub import McpHub, ServerStatus
from components.tool_calls import tool_title
from config.mcp_servers import (
    MAX_DESCRIPTION,
    McpConfigError,
    ServerConfig,
    add_servers,
    edit_server,
    load_servers,
    remove_server,
    update_server,
)
from config.server_input import input_kind, read_server_input
from servers.registry import BUILTIN_SERVERS


def render_mcp_settings(hub: McpHub) -> None:
    st.caption("Servers give the assistant its tools. Changes apply straight away.")
    try:
        servers = load_servers()
    except McpConfigError as error:
        st.error(f"The server settings can't be used, so every server is off.\n\n{error}")
        return
    if "mcp_error" in st.session_state:
        st.error(st.session_state.pop("mcp_error"))

    st.markdown("**Added by you**")
    added = [s for s in servers if not s.is_builtin]
    if not added:
        st.caption("Nothing yet. Connect other services, such as your calendar or notes.")
    if st.button("Add a server", key="mcp_add", icon=":material/add:", width="stretch"):
        for key in ("mcp_pending", "mcp_problem", "mcp_add_kind"):
            st.session_state.pop(key, None)
        _add_dialog(hub)
    for server in added:
        _render_server(hub, server)

    st.markdown("**Built-in**")
    for server in servers:
        if server.is_builtin:
            _render_server(hub, server)


def _plain(text: str) -> str:
    """Text that Streamlit shows as it is, instead of reading it as Markdown."""
    return re.sub(r"([\\`*_{}\[\]()<>#+!$:~|-])", r"\\\1", text)


def _save(action, *args, **kwargs) -> None:
    """Run a settings change from a widget callback and report any problem."""
    try:
        action(*args, **kwargs)
    except (McpConfigError, OSError) as error:
        st.session_state.mcp_error = str(error)


def _render_server(hub: McpHub, server: ServerConfig) -> None:
    builtin = BUILTIN_SERVERS.get(server.id)
    toggle_key = f"mcp_on_{server.id}"

    with st.container(border=True, key=f"mcp_server_{server.id}"):
        with st.container(horizontal=True, vertical_alignment="center", key=f"mcp_head_{server.id}"):
            st.toggle(
                builtin.title if builtin else _plain(server.label),
                value=server.enabled,
                key=toggle_key,
                width="stretch",
                on_change=lambda: _save(
                    update_server, server.id, enabled=st.session_state[toggle_key]
                ),
            )
            if not builtin:
                if st.button("", key=f"mcp_edit_{server.id}", icon=":material/edit:", type="tertiary", help="Edit"):
                    _edit_dialog(server)
                if st.button("", key=f"mcp_remove_{server.id}", icon=":material/delete:", type="tertiary", help="Remove"):
                    _remove_dialog(server)

        description = builtin.description if builtin else _plain(server.description)
        if description:
            st.caption(description)
        if server.url:
            # Leave out the query, which can hold a key.
            parts = urlsplit(server.url)
            st.caption(f":material/link: `{parts.netloc.rpartition('@')[2]}{parts.path.rstrip('/')}`")
        elif server.command:
            program = re.split(r"[\\/]", server.command)[-1]
            st.caption(f":material/terminal: Runs `{program}` on this computer")

        if server.enabled:
            _render_status(hub, server, hub.status(server.id))


def _render_status(hub: McpHub, server: ServerConfig, status: ServerStatus) -> None:
    if status is None:
        st.caption(":material/hourglass_top: Connecting…")
    elif status.connected:
        _render_tools(server, status)
    else:
        with st.expander(":red[:material/error: Couldn't connect]", expanded=True):
            st.code(status.error, language=None, wrap_lines=True)
            if st.button("Try again", key=f"mcp_retry_{server.id}", icon=":material/refresh:", width="stretch"):
                hub.reconnect(server.id)
                st.rerun()


def _render_tools(server: ServerConfig, status: ServerStatus) -> None:
    names = [t.name for t in status.tools]
    on = [name for name in names if name not in server.disabled_tools]
    groups = {
        "Only look": [t.name for t in status.tools if t.read_only],
        "Can change things": [t.name for t in status.tools if not t.read_only],
    }
    keys = {group: f"mcp_tools_{server.id}_{i}" for i, group in enumerate(groups)}

    def save_choice():
        chosen = {name for group in groups if groups[group] for name in st.session_state[keys[group]]}
        _save(update_server, server.id, disabled_tools=[name for name in names if name not in chosen])

    label = f":green[:material/check_circle:] {len(on)} of {len(names)} tool{'s' if len(names) != 1 else ''} on"
    # The key keeps it open when the count in the label changes.
    with st.expander(label, key=f"mcp_tool_list_{server.id}"):
        st.caption("Click a tool to switch it on or off.")
        for group, tools in groups.items():
            if tools:
                st.pills(
                    group,
                    options=tools,
                    default=[name for name in tools if name in on],
                    selection_mode="multi",
                    format_func=tool_title,
                    key=keys[group],
                    on_change=save_choice,
                )
        if status.url:
            st.caption(f"Running at `{status.url}`")


def _description_input(value: str = "") -> str:
    return st.text_input(
        "What it's for (optional)", value=value, max_chars=MAX_DESCRIPTION, autocomplete="off",
        placeholder="e.g. my work calendar",
        help="Tells the assistant when to use this server.",
    )


@st.dialog("Edit server")
def _edit_dialog(server: ServerConfig) -> None:
    with st.form("mcp_edit_form", border=False):
        name = st.text_input("Name", value=server.label, autocomplete="off")
        description = _description_input(server.description)
        if not st.form_submit_button("Save", type="primary"):
            return
    try:
        edit_server(server.id, name, description)
    except (McpConfigError, OSError) as error:
        st.error(str(error))
        return
    st.rerun()


@st.dialog("Remove server?")
def _remove_dialog(server: ServerConfig) -> None:
    st.markdown(f"**{_plain(server.label)}** and any keys saved for it will be deleted from MediaMCP.")
    with st.container(horizontal=True):
        if st.button("Remove", type="primary", key="mcp_remove_yes"):
            _save(remove_server, server.id)
            st.rerun()
        if st.button("Cancel", key="mcp_remove_no"):
            st.rerun()


# What the server's instructions can give -> what it is called in the dialog.
_KINDS = {"address": "Web address", "command": "Command", "json": "JSON"}


@st.dialog("Add a server", width="medium")
def _add_dialog(hub: McpHub) -> None:
    state = st.session_state
    kind = st.segmented_control(
        "What do the server's instructions give you?", list(_KINDS), default="address", required=True,
        format_func=_KINDS.get, key="mcp_add_kind", width="stretch",
    )
    name = secrets = ""
    with st.form("mcp_add_form", border=False, enter_to_submit=False):
        if kind == "json":
            text = st.text_area("JSON", height=160, placeholder='{\n  "mcpServers": {\n    …\n  }\n}', key="mcp_add_json")
        elif kind == "command":
            text = st.text_input("Command", placeholder="npx -y some-mcp-server", autocomplete="off", key="mcp_add_command")
            secrets = st.text_area(
                "Keys (optional)", height=80, placeholder="API_KEY=…", key="mcp_add_variables",
                help="The environment variables from the instructions, one per line.",
            )
        else:
            text = st.text_input("Web address", placeholder="https://example.com/mcp", autocomplete="off", key="mcp_add_address")
            secrets = st.text_input(
                "Key (optional)", type="password", autocomplete="off", key="mcp_add_key",
                placeholder="Only if the server needs one",
                help="If the instructions name a header, write that too, like X-API-Key: your-key.",
            )
        if kind != "json":  # Which has the name in it.
            name = st.text_input("Name (optional)", autocomplete="off", placeholder="Chosen for you if empty", key="mcp_add_name")
        description = _description_input()
        if kind != "address":
            runs = "runs" if kind == "command" else "can run"
            st.caption(f":material/warning: This {runs} a program on your computer. Only add servers you trust.")
        submitted = st.form_submit_button("Connect", type="primary", width="stretch")

    if submitted:
        state.pop("mcp_pending", None)
        if text.strip() and input_kind(text) != kind:
            other = _KINDS[input_kind(text)]
            what = "JSON" if kind == "json" else f"a {_KINDS[kind].lower()}"
            st.error(f"This doesn't look like {what}. If it's from the instructions, choose **{other}** above.")
            return
        try:
            new = read_server_input(text, name, description, secrets)
            add_servers(new, check_only=True)
        except (McpConfigError, OSError) as error:
            st.error(str(error))
            return
        with st.spinner("Connecting… The first time can take a minute."):
            found = [hub.check(server) for server in new]
        problems = [f"{s.label}: {f.error}" for s, f in zip(new, found) if not f.connected]
        if not problems:
            count = sum(len(f.tools) for f in found)
            _add(new, f"Connected {', '.join(_plain(s.label) for s in new)}: {count} tool{'s' if count != 1 else ''}")
            return
        state.mcp_pending, state.mcp_problem = new, "\n\n".join(problems)

    if "mcp_pending" in state:
        st.error("Couldn't connect, so nothing was added. Check what you pasted and try again.")
        st.code(state.mcp_problem, language=None, wrap_lines=True)
        if st.button("Add it anyway", key="mcp_add_anyway"):
            _add(state.pop("mcp_pending"), "Added. You can try to connect again on its card.")


def _add(servers, message: str) -> None:
    try:
        add_servers(servers)
    except (McpConfigError, OSError) as error:
        st.error(str(error))
        return
    st.toast(message, icon=":material/check_circle:")
    st.rerun()
