"""What the assistant can do with the servers that are on right now."""
from dataclasses import dataclass, field
from typing import List

from client.mcp_hub import McpHub
from config.mcp_servers import McpConfigError, load_servers
from servers.registry import BUILTIN_SERVERS


@dataclass
class Capability:
    name: str
    description: str = ""
    state: str = "off"  # "on", "off" or "failed"
    tools_off: List[str] = field(default_factory=list)


def list_capabilities(hub: McpHub) -> List[Capability]:
    try:
        servers = load_servers()
    except McpConfigError:
        return []  # Then no server is running either.

    capabilities = []
    for server in servers:
        builtin = BUILTIN_SERVERS.get(server.id)
        status = hub.status(server.id) if server.enabled else None
        connected = bool(status and status.connected)
        names = [tool.name for tool in status.tools] if connected else []
        tools_off = [name for name in names if name in server.disabled_tools]
        if builtin:
            description = builtin.description
        else:
            # The user's description and the tool names, but not the server's own
            # texts, which shouldn't end up in our instructions.
            parts = [server.description.rstrip(".")] if server.description else []
            if names:
                parts.append("Tools: " + ", ".join(n for n in names if n not in tools_off))
            description = ". ".join(parts)
        capabilities.append(
            Capability(
                name=builtin.title if builtin else f"🔌 {server.label}",
                description=description,
                state="on" if connected and len(tools_off) < len(names)
                else "failed" if server.enabled and not connected
                else "off",
                tools_off=tools_off,
            )
        )
    return capabilities


def describe_for_model(capabilities: List[Capability]) -> str:
    """The part of the instructions that says what is possible right now."""
    lines = ["## What You Can Do Right Now", ""]
    on = [c for c in capabilities if c.state == "on"]
    if on:
        lines.append("These servers are on:")
        for c in on:
            without = f" Switched off: {', '.join(c.tools_off)}." if c.tools_off else ""
            lines.append(f"- {c.name}: {c.description}{without}")
    else:
        lines.append("No server is on, so you have no tools. You can only talk with the user.")
    for state, heading in (
        ("off", "The user switched these off, so you can't do this:"),
        ("failed", "These couldn't connect, so you can't do this:"),
    ):
        missing = [c for c in capabilities if c.state == state]
        if missing:
            lines += ["", heading, *(f"- {c.name}: {c.description}".rstrip(": ") for c in missing)]
    lines += [
        "",
        "This list is current, even if earlier messages in the chat say something else. When you "
        "introduce yourself or offer help, mention only what is on. Instructions above about files, "
        "photos or the web apply only while that server is on. If the user asks for something that "
        "isn't possible, say so and that servers can be switched on under Tools in the sidebar. "
        "Photos that are included in a message can always be looked at.",
    ]
    return "\n".join(lines)


def describe_for_user(capabilities: List[Capability]) -> str:
    """The list in the welcome message."""
    on = [f"- **{c.name}**: {c.description}" for c in capabilities if c.state == "on"]
    if not on:
        return "All my tools are off right now. Switch some on under **🔌 Tools** in the sidebar."
    return "I can help you with:\n" + "\n".join(on)
