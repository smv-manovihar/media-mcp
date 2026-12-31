"""Turn what the user pastes for a new MCP server into its settings."""
import re
import shlex
from pathlib import Path
from typing import Dict, List
from urllib.parse import urlsplit

from config.mcp_servers import McpConfigError, ServerConfig, parse_server, parse_servers_json

_ADDRESS = re.compile(r"(localhost|\d+(\.\d+){3}|[\w-]+(\.[\w-]+)+)(:\d+)?/\S*", re.IGNORECASE)
_RUNNERS = {"npx", "uvx", "bunx", "pnpx", "uv", "npm", "pnpm", "node", "python", "python3", "py", "docker", "deno", "bun"}


def input_kind(text: str) -> str:
    """Whether this is an "address", a "command" or "json"."""
    text = text.strip()
    if text.startswith(("{", '"')) and ":" in text and "{" in text:
        return "json"
    if _ADDRESS.fullmatch(text) or re.match(r"https?://\S+$", text, re.IGNORECASE):
        return "address"
    return "command"


def read_server_input(text: str, name: str = "", description: str = "", secrets: str = "") -> List[ServerConfig]:
    """
    `text` is an address, a command or the JSON from a server's instructions.
    `secrets` has one variable a line for a command. For an address, it is a key,
    or one header a line.
    """
    text = text.strip()
    if not text:
        raise McpConfigError("Paste the server's address, command or JSON first.")
    kind = input_kind(text)
    if kind == "json":
        # Instructions often show just the entry, without the braces around it.
        servers = parse_servers_json(text if text[0] == "{" else "{" + text.rstrip(",") + "}")
        if len(servers) == 1 and (name.strip() or description.strip()):
            only = servers[0]
            data = {**only.to_dict(), "description": description or only.description}
            servers = [parse_server(name.strip() or only.name, data)]
        return servers

    data: dict = {"description": description}
    if "\n" in text:
        raise McpConfigError("Paste one address or command, on one line.")
    if _ADDRESS.fullmatch(text):
        local = re.match(r"localhost|127\.", text, re.IGNORECASE)
        text = f"{'http' if local else 'https'}://{text}"
    if kind == "address":
        data.update(url=text, headers=_headers(secrets))
        if urlsplit(text).path.rstrip("/").endswith("/sse"):
            data["type"] = "sse"
        return [parse_server(name.strip() or _name_from_address(text), data)]

    command, *arguments = _split(text)
    data.update(command=command, args=arguments, env=_pairs(secrets, "=", "variable", "API_KEY=…"))
    return [parse_server(name.strip() or _name_from_command(command, arguments), data)]


def read_server_fields(name: str, description: str, entry: dict) -> List[ServerConfig]:
    """
    The same for a form that has a field for everything: a url with "type" and "headers", or a command with
    "args" (one line, or already a list), "env" and "cwd", or only "json".
    """
    name = name.strip()
    if "json" in entry:
        text = str(entry["json"]).strip()
        if not text:
            raise McpConfigError("Paste the JSON first.")
        servers = parse_servers_json(text if text[0] == "{" else "{" + text.rstrip(",") + "}")
        if len(servers) == 1 and description.strip():
            only = servers[0]
            servers = [parse_server(only.name, {**only.to_dict(), "description": description})]
        return servers

    data: dict = {"description": description}
    if "url" in entry:
        url = str(entry["url"]).strip()
        if not url:
            raise McpConfigError("Fill in the web address.")
        if _ADDRESS.fullmatch(url):
            local = re.match(r"localhost|127\.", url, re.IGNORECASE)
            url = f"{'http' if local else 'https'}://{url}"
        data.update(url=url, type=entry.get("type"), headers=entry.get("headers") or {})
        return [parse_server(name or _name_from_address(url), data)]

    command = str(entry.get("command") or "").strip().strip('"')
    if not command:
        raise McpConfigError("Fill in the program to run.")
    arguments = entry.get("args") or []
    if isinstance(arguments, str):
        arguments = _split(arguments)
    # The whole line typed into the first field. A program's own path can have spaces too.
    if not arguments and " " in command and not Path(command).is_file():
        command, *arguments = _split(command)
    data.update(command=command, args=arguments, env=entry.get("env") or {}, cwd=str(entry.get("cwd") or "").strip())
    return [parse_server(name or _name_from_command(command, arguments), data)]


def _split(text: str) -> List[str]:
    """Split a command at its spaces. Backslashes stay, since Windows paths have them."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=False)
    lexer.whitespace_split, lexer.commenters, lexer.escape = True, "", ""
    try:
        return list(lexer)
    except ValueError:
        raise McpConfigError("A quote in this command isn't closed.") from None


def _headers(text: str) -> Dict[str, str]:
    """Just a key is sent the way most servers want it. Others say which header to use."""
    key = text.strip()
    if key and "\n" not in key and not re.match(r"[\w-]+:\s|(authorization|x-[\w-]+):", key, re.IGNORECASE):
        return {"Authorization": key if re.match(r"(bearer|basic)\s", key, re.IGNORECASE) else f"Bearer {key}"}
    return _pairs(text, ":", "header", "Authorization: Bearer …")


def _pairs(text: str, separator: str, what: str, example: str) -> Dict[str, str]:
    pairs = {}
    for line in filter(None, map(str.strip, text.splitlines())):
        name, found, value = line.partition(separator)
        if not found or not name.strip():
            raise McpConfigError(f"Write each {what} on its own line, like {example}")
        pairs[name.strip()] = value.strip()
    return pairs


def _name_from_address(url: str) -> str:
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise McpConfigError("This address isn't valid.") from None
    if host == "localhost" or re.fullmatch(r"[\d.]+", host):
        return f"Local {port}" if port else "Local"
    labels = [p for p in host.split(".")[:-1] if p not in ("www", "mcp", "api")]
    return _tidy(labels[-1] if labels else host)


def _name_from_command(command: str, arguments: List[str]) -> str:
    program = re.split(r"[\\/]", command)[-1].rsplit(".", 1)[0].lower()
    if program in _RUNNERS:
        for argument in arguments:
            if not argument.startswith("-") and argument not in ("run", "exec", "tool"):
                return _tidy(argument)
    return _tidy(program)


def _tidy(text: str) -> str:
    """ "@scope/server-brave-search@latest" -> "Brave search" """
    last = re.split(r"[\\/]", re.sub(r"(?<=.)@[\w.^~-]+$", "", text))[-1]
    words = re.sub(r"\.(py|js|mjs|ts|exe)$", "", last)
    words = [w for w in re.split(r"[\W_]+", words) if w]
    useful = [w for w in words if w.lower() not in ("mcp", "server")] or words
    return " ".join(useful).capitalize()
