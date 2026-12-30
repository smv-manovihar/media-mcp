"""Sidebar page for switching MCP servers on and off and adding new ones."""
from urllib.parse import urlsplit

import streamlit as st

from client.mcp_hub import McpHub
from config.mcp_servers import (
    McpConfigError,
    ServerConfig,
    add_servers,
    load_servers,
    parse_server,
    parse_servers_json,
    remove_server,
    update_server,
)
from servers.registry import BUILTIN_SERVERS


def render_mcp_settings(hub: McpHub) -> None:
    st.caption("Servers give the assistant its tools. Changes apply straight away.")
    try:
        servers = load_servers()
    except McpConfigError as error:
        st.error(f"The server settings can't be used, so every server is off.\n\n{error}")
        return

    st.markdown("**Built-in**")
    for server in servers:
        if server.is_builtin:
            _render_server(hub, server)

    st.markdown("**Added by you**")
    added = [s for s in servers if not s.is_builtin]
    for server in added:
        _render_server(hub, server)
    if not added:
        st.caption("None yet.")
    _render_add_form()


def _save(action, *args, **kwargs) -> None:
    """Run a settings change from a widget callback and report any problem."""
    try:
        action(*args, **kwargs)
    except (McpConfigError, OSError) as error:
        st.session_state.mcp_error = str(error)


def _render_server(hub: McpHub, server: ServerConfig) -> None:
    builtin = BUILTIN_SERVERS.get(server.id)
    status = hub.status(server.id) if server.enabled else None
    toggle_key, tools_key = f"mcp_on_{server.id}", f"mcp_tools_{server.id}"

    with st.container(border=True, key=f"mcp_server_{server.id}"):
        st.toggle(
            builtin.title if builtin else f"🔌 {server.id}",
            value=server.enabled,
            key=toggle_key,
            on_change=lambda: _save(
                update_server, server.id, enabled=st.session_state[toggle_key]
            ),
        )
        if builtin:
            st.caption(builtin.description)
        elif server.url:
            # Leave out the query, which can hold a key.
            parts = urlsplit(server.url)
            st.caption(f"`{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}`")
        else:
            st.caption(f"Runs `{server.command}` on this computer")

        if status and status.connected:
            off = [t.name for t in status.tools if t.name in server.disabled_tools]
            label = f"✅ {len(status.tools) - len(off)} of {len(status.tools)} tools on"
            # The key keeps it open when the count in the label changes.
            with st.expander(label, key=f"mcp_tool_list_{server.id}"):
                changes = {t.name for t in status.tools if not t.read_only}
                st.pills(
                    "Tools",
                    options=[t.name for t in status.tools],
                    default=[t.name for t in status.tools if t.name not in off],
                    selection_mode="multi",
                    format_func=lambda name: f"✏️ {name}" if name in changes else name,
                    key=tools_key,
                    label_visibility="collapsed",
                    on_change=lambda: _save(
                        update_server,
                        server.id,
                        disabled_tools=[
                            t.name for t in status.tools
                            if t.name not in st.session_state[tools_key]
                        ],
                    ),
                )
                st.caption("Click a tool to switch it on or off. ✏️ can change things.")
                if status.url:
                    st.caption(f"Running at `{status.url}`")
        elif status:
            st.error("Couldn't connect")
            st.code(status.error, language=None, wrap_lines=True)
            if st.button("Try again", key=f"mcp_retry_{server.id}", width="stretch"):
                hub.reconnect(server.id)
                st.rerun()
        elif server.enabled:
            st.caption("⏳ Connecting…")

        if not builtin:
            st.button(
                "Remove",
                key=f"mcp_remove_{server.id}",
                width="stretch",
                on_click=_save,
                args=(remove_server, server.id),
            )


def _lines(text: str, separator: str, what: str) -> dict:
    """Read "name<separator>value" lines into a dict."""
    pairs = {}
    for line in filter(None, map(str.strip, text.splitlines())):
        name, found, value = line.partition(separator)
        if not found or not name.strip():
            raise McpConfigError(f"Write each {what} as name{separator}value")
        pairs[name.strip()] = value.strip()
    return pairs


def _render_add_form() -> None:
    if "mcp_error" in st.session_state:
        st.error(st.session_state.pop("mcp_error"))

    with st.expander("➕ Add a server"):
        kind = st.segmented_control(
            "Type", ["URL", "Command", "JSON"], default="URL",
            key="mcp_add_kind", label_visibility="collapsed", required=True,
        )
        with st.form("mcp_add_form", border=False):
            if kind == "JSON":
                text = st.text_area(
                    "Settings", height=180,
                    placeholder='{"mcpServers": {"name": {"url": "https://…"}}}',
                    help="The mcpServers block from a server's setup instructions.",
                )
            else:
                name = st.text_input("Name", autocomplete="off")
            if kind == "URL":
                url = st.text_input(
                    "Address", placeholder="https://example.com/mcp", autocomplete="off"
                )
                headers = st.text_area(
                    "Headers (optional)", placeholder="Authorization: Bearer …", height=80,
                    help="One per line.",
                )
            elif kind == "Command":
                command = st.text_input("Command", placeholder="npx", autocomplete="off")
                arguments = st.text_area(
                    "Arguments (optional)", placeholder="-y\nsome-mcp-server", height=80,
                    help="One per line.",
                )
                env = st.text_area(
                    "Environment variables (optional)", placeholder="API_KEY=…", height=80,
                    help="One per line.",
                )
            if kind != "URL":
                st.caption("⚠️ Commands run on your computer. Only add servers you trust.")

            if not st.form_submit_button("Add", width="stretch", type="primary"):
                return
            try:
                if kind == "JSON":
                    new = parse_servers_json(text)
                elif kind == "URL":
                    data = {"url": url, "headers": _lines(headers, ":", "header")}
                    new = [parse_server(name, data)]
                else:
                    arguments = [a.strip() for a in arguments.splitlines() if a.strip()]
                    data = {"command": command, "args": arguments,
                            "env": _lines(env, "=", "variable")}
                    new = [parse_server(name, data)]
                add_servers(new)
            except (McpConfigError, OSError) as error:
                st.error(str(error))
                return
        st.rerun()
