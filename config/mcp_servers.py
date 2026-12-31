"""
Which MCP servers the assistant uses, stored in config/mcp_servers.json.

    {
      "builtin": {"web": {"enabled": false}},
      "mcpServers": {
        "github": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ..."}},
        "notes": {"command": "npx", "args": ["-y", "some-mcp-server"], "env": {"KEY": "..."}}
      }
    }

"mcpServers" uses the layout other MCP clients use, so entries can be copied
between them. MediaMCP adds three optional keys: "enabled",
"disabled_tools" and "description".
"""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List
from urllib.parse import urlsplit

from config import saving
from config.settings import CONFIG_DIR
from servers.registry import BUILTIN_SERVERS

MCP_CONFIG_PATH = CONFIG_DIR / "mcp_servers.json"
MAX_DESCRIPTION = 150  # Characters. It is sent to the model with every message.


class McpConfigError(ValueError):
    """The server settings can't be used; the message says why."""


@dataclass
class ServerConfig:
    id: str
    enabled: bool = True
    disabled_tools: List[str] = field(default_factory=list)
    # A server the user added has either a url or a command. A built-in has neither.
    url: str = ""
    headers: Dict[str, str] = field(default_factory=dict)
    sse: bool = False  # The deprecated HTTP+SSE transport, for older servers.
    command: str = ""
    args: List[str] = field(default_factory=list)
    env: Dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    # The name as the user wrote it. The id is made from it for use in tool names.
    name: str = ""
    description: str = ""  # What the user says it is for. Shown to the assistant too.

    @property
    def label(self) -> str:
        return self.name or self.id

    @property
    def is_builtin(self) -> bool:
        return self.id in BUILTIN_SERVERS

    def connection(self) -> tuple:
        """The settings that need a reconnect when they change."""
        return (self.url, tuple(sorted(self.headers.items())), self.sse, self.command,
                tuple(self.args), tuple(sorted(self.env.items())), self.cwd)

    def to_dict(self) -> dict:
        data: dict = {}
        if self.url:
            data["url"] = self.url
            if self.sse:
                data["type"] = "sse"
            if self.headers:
                data["headers"] = self.headers
        elif self.command:
            data["command"] = self.command
            data["args"] = self.args
            if self.env:
                data["env"] = self.env
            if self.cwd:
                data["cwd"] = self.cwd
        if self.description:
            data["description"] = self.description
        data["enabled"] = self.enabled
        if self.disabled_tools:
            data["disabled_tools"] = self.disabled_tools
        return data


def make_server_id(name: str) -> str:
    """Turn a name into an id that is also valid at the start of a tool name."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:30]


def _strings(value, what: str) -> Dict[str, str]:
    if not isinstance(value, dict) or not all(
        isinstance(v, (str, int, float)) for v in value.values()
    ):
        raise McpConfigError(f"{what} must be a list of names and values")
    return {str(k): str(v) for k, v in value.items()}


def _string_list(value, what: str) -> List[str]:
    if not isinstance(value, list) or not all(isinstance(v, (str, int, float)) for v in value):
        raise McpConfigError(f"{what} must be a list of text values")
    return [str(v) for v in value]


def parse_server(name: str, data: dict) -> ServerConfig:
    """Check one "mcpServers" entry and turn it into a ServerConfig."""
    name = " ".join(name.split())[:50]
    server_id = make_server_id(name)
    if not server_id:
        raise McpConfigError("Give the server a name with letters or numbers")
    if server_id in BUILTIN_SERVERS:
        raise McpConfigError(f"'{server_id}' is the name of a built-in server")
    if not isinstance(data, dict):
        raise McpConfigError(f"'{name}' must be an object with a url or a command")

    url = str(data.get("url") or "").strip()
    command = str(data.get("command") or "").strip()
    if bool(url) == bool(command):
        raise McpConfigError(f"'{name}' needs either a url or a command")
    if url:
        try:
            parts = urlsplit(url)
            valid = parts.scheme in ("http", "https") and bool(parts.hostname)
        except ValueError:
            valid = False
        if not valid:
            raise McpConfigError(f"'{name}' needs a url that starts with http:// or https://")

    return ServerConfig(
        id=server_id,
        enabled=data.get("enabled", True) is True and data.get("disabled") is not True,
        disabled_tools=_string_list(data.get("disabled_tools") or [], "disabled_tools"),
        url=url,
        headers=_strings(data.get("headers") or {}, "Headers"),
        sse=(data.get("type") or data.get("transport")) == "sse",
        command=command,
        args=_string_list(data.get("args") or [], "Arguments"),
        env=_strings(data.get("env") or {}, "Environment variables"),
        cwd=str(data.get("cwd") or ""),
        name=name,
        description=" ".join(str(data.get("description") or "").split())[:MAX_DESCRIPTION],
    )


def parse_servers_json(text: str) -> List[ServerConfig]:
    """Read pasted JSON, with or without the surrounding "mcpServers" key."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise McpConfigError(f"This isn't valid JSON: {error}") from None
    if isinstance(data, dict):
        data = data.get("mcpServers") or data.get("servers") or data  # VS Code says "servers".
    if not isinstance(data, dict) or not data:
        raise McpConfigError('Expected {"mcpServers": {"name": {...}}}')
    if "url" in data or "command" in data:
        raise McpConfigError('Put the server under a name: {"my_server": {...}}')
    servers = [parse_server(name, entry) for name, entry in data.items()]
    if len({s.id for s in servers}) != len(servers):
        raise McpConfigError("Two of these servers have the same name")
    return servers


def load_servers(path: Path = MCP_CONFIG_PATH) -> List[ServerConfig]:
    """Every server: the built-in ones first, then the ones the user added."""
    try:
        data = json.loads(saving.read(path, "utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as error:
        raise McpConfigError(f"Can't read {path}: {error}") from error

    builtin = data.get("builtin", {}) if isinstance(data, dict) else None
    added = data.get("mcpServers", {}) if isinstance(data, dict) else None
    if not isinstance(builtin, dict) or not isinstance(added, dict):
        raise McpConfigError(f"{path} doesn't have the expected layout")

    servers = []
    for server_id in BUILTIN_SERVERS:
        entry = builtin.get(server_id, {})
        if not isinstance(entry, dict):
            raise McpConfigError(f"'{server_id}' in {path} must be an object")
        servers.append(
            ServerConfig(
                id=server_id,
                enabled=entry.get("enabled", True) is True,
                disabled_tools=_string_list(entry.get("disabled_tools") or [], "disabled_tools"),
            )
        )
    servers += [parse_server(name, entry) for name, entry in added.items()]
    if len({s.id for s in servers}) != len(servers):
        raise McpConfigError(f"Two servers in {path} have the same name")
    return servers


def save_servers(servers: List[ServerConfig], path: Path = MCP_CONFIG_PATH) -> None:
    data = {
        "builtin": {s.id: s.to_dict() for s in servers if s.is_builtin},
        "mcpServers": {s.label: s.to_dict() for s in servers if not s.is_builtin},
    }
    saving.write(path, json.dumps(data, indent=2), "utf-8")


def add_servers(new: List[ServerConfig], path: Path = MCP_CONFIG_PATH, check_only: bool = False) -> None:
    """Save new servers. With check_only, just raise the error that this would give."""
    servers = load_servers(path)
    taken = {s.id for s in servers}
    for server in new:
        if server.id in taken:
            raise McpConfigError(f"There is already a server called '{server.label}', or one with almost the same name")
    if not check_only:
        save_servers(servers + new, path)


def remove_server(server_id: str, path: Path = MCP_CONFIG_PATH) -> None:
    save_servers([s for s in load_servers(path) if s.is_builtin or s.id != server_id], path)


def edit_server(server_id: str, name: str, description: str, path: Path = MCP_CONFIG_PATH) -> None:
    """Change the name and description of a server the user added."""
    servers = load_servers(path)
    for i, server in enumerate(servers):
        if server.id == server_id and not server.is_builtin:
            edited = parse_server(name, {**server.to_dict(), "description": description})
            if any(s.id == edited.id for s in servers if s is not server):
                raise McpConfigError(f"There is already a server called '{edited.label}', or one with almost the same name")
            servers[i] = edited
            save_servers(servers, path)
            return


def replace_server(server_id: str, new: ServerConfig, path: Path = MCP_CONFIG_PATH) -> None:
    """Put a changed server in the place of one the user added. Its name, and so its id, may be new."""
    servers = load_servers(path)
    if any(s.id == new.id and s.id != server_id for s in servers):
        raise McpConfigError(f"There is already a server called '{new.label}', or one with almost the same name")
    save_servers([new if s.id == server_id and not s.is_builtin else s for s in servers], path)


def update_server(server_id: str, path: Path = MCP_CONFIG_PATH, **changes) -> None:
    """Change settings of one server, e.g. update_server("web", enabled=False)."""
    servers = load_servers(path)
    for server in servers:
        if server.id == server_id:
            for name, value in changes.items():
                setattr(server, name, value)
    save_servers(servers, path)
