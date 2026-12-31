"""
Keeps the app connected to its MCP servers.

Each server has its own connection, so one that fails or is switched off never
affects the others. Connections live on a background event loop because the chat
uses a new loop for every message, while a connection belongs to a single loop.
"""
import asyncio
import re
import threading
import warnings
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from fastmcp import Client
from fastmcp.client.transports import (
    SSETransport,
    StdioTransport,
    StreamableHttpTransport,
)
from langchain_core._api import LangChainBetaWarning
from langchain_core.tools import BaseTool, ToolException

from config.mcp_servers import ServerConfig
from config.settings import PROJECT_ROOT
from servers.access import note_for_server
from servers.host import HostedServer
from servers.registry import BUILTIN_SERVERS

with warnings.catch_warnings():
    warnings.simplefilter("ignore", LangChainBetaWarning)
    from langchain.mcp import as_langchain_tool

LOG_DIR = PROJECT_ROOT / "logs"
CONNECT_TIMEOUT = 60  # Seconds. npx and uvx may download the server first.
CALL_TIMEOUT = 300


@dataclass
class ToolInfo:
    name: str  # The server's own name for the tool, used in disabled_tools.
    description: str
    read_only: bool
    tool: BaseTool


@dataclass
class ServerStatus:
    connected: bool = False
    error: str = ""
    url: str = ""
    tools: List[ToolInfo] = field(default_factory=list)


class _BuiltinClient(Client):
    """Tells our own servers which answer a call is for. Others needn't know."""

    async def call_tool(self, name, arguments=None, **options):
        return await super().call_tool(name, arguments, meta=note_for_server() or None, **options)


class SwitchedOff(ToolException):
    def __init__(self):
        super().__init__("This server has been switched off, so its tools can't be used now.")


def _told(handle):
    """The assistant hears that a server was switched off, instead of the answer failing."""
    return lambda error: str(error) if isinstance(error, SwitchedOff) else handle(error)


class _Connection:
    """One server and its client. Everything here runs on the hub's loop."""

    def __init__(self, config: ServerConfig):
        self.config = config
        self.status = ServerStatus()
        self._hosted: Optional[HostedServer] = None
        self._transport = None
        self._client: Optional[Client] = None
        self._closed = False

    async def open(self) -> None:
        try:
            self._transport = await self._make_transport()
            make_client = _BuiltinClient if self.config.is_builtin else Client
            self._client = make_client(
                self._transport,
                timeout=None if self.config.is_builtin else CALL_TIMEOUT,
                init_timeout=CONNECT_TIMEOUT,
            )
            async with asyncio.timeout(CONNECT_TIMEOUT):
                async with self._client:
                    self.status.tools = [
                        await self._adapt(tool) for tool in await self._client.list_tools()
                    ]
            self.status.connected = True
        except Exception as error:
            await self.close()
            self.status = ServerStatus(error=self._explain(error))

    async def close(self) -> None:
        self._closed = True
        # Stop the client first, so the hosted server has no open requests left.
        try:
            if self._client is not None:
                await self._client.close()
        except Exception as error:
            if self.status.connected:  # Otherwise it's the connect error again.
                print(f"[mcp] {self.config.id}: error while disconnecting: {error}")
        finally:
            # The client skips this when connecting failed, which would leave a
            # local server's process running.
            if self._transport is not None:
                await self._transport.close()
                self._transport = None
            self._client = None
            if self._hosted is not None:
                await self._hosted.stop()
                self._hosted = None
            self.status = ServerStatus()

    async def _make_transport(self):
        config = self.config
        if config.is_builtin:
            self._hosted = HostedServer(BUILTIN_SERVERS[config.id])
            self.status.url = await self._hosted.start()
            return StreamableHttpTransport(self.status.url)
        if config.url:
            kind = SSETransport if config.sse else StreamableHttpTransport
            return kind(config.url, headers=config.headers)

        LOG_DIR.mkdir(exist_ok=True)
        self._log_path.write_text("", encoding="utf-8")
        return StdioTransport(
            command=config.command,
            args=config.args,
            env=config.env,
            cwd=config.cwd or None,
            log_file=self._log_path,
        )

    async def _adapt(self, mcp_tool) -> ToolInfo:
        tool = await as_langchain_tool(mcp_tool, self._client)
        if isinstance(tool.args_schema, dict):
            # Only says which version of JSON Schema it is. Gemini's adapter warns about it with every request.
            tool.args_schema = {key: value for key, value in tool.args_schema.items() if key != "$schema"}
        if not self.config.is_builtin:
            # Prefixed so that two servers can offer a tool with the same name.
            name = f"{self.config.id}_{mcp_tool.name}"
            tool.name = re.sub(r"[^a-zA-Z0-9_-]", "_", name)[:64]
        tool.coroutine = _run_on(asyncio.get_running_loop(), self._while_open(tool.coroutine))
        tool.handle_tool_error = _told(tool.handle_tool_error)
        hints = mcp_tool.annotations
        return ToolInfo(
            name=mcp_tool.name,
            description=mcp_tool.description or "",
            read_only=bool(hints and hints.read_only_hint),
            tool=tool,
        )

    def _while_open(self, coroutine_function):
        """An answer keeps its tools until it ends, but a server that was switched off isn't used any more."""

        async def call(**arguments):
            if self._closed:
                raise SwitchedOff
            try:
                return await coroutine_function(**arguments)
            except Exception:
                if self._closed:
                    raise SwitchedOff from None
                raise

        return call

    @property
    def _log_path(self):
        return LOG_DIR / f"mcp-{self.config.id}.log"

    def _explain(self, error: Exception) -> str:
        while isinstance(error, BaseExceptionGroup):
            error = error.exceptions[0]
        if isinstance(error, TimeoutError):
            message = f"No answer within {CONNECT_TIMEOUT} seconds"
        else:
            message = str(error) or type(error).__name__
        if self.config.command and self._log_path.exists():
            log = self._log_path.read_text(encoding="utf-8", errors="replace").strip()
            if log:
                message += "\n\n" + "\n".join(log.splitlines()[-5:])
        return message


def _ignore_reset_connections(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """Windows reports closed connections as errors when a server stops."""
    if not isinstance(context.get("exception"), ConnectionResetError):
        loop.default_exception_handler(context)


def _run_on(loop: asyncio.AbstractEventLoop, coroutine_function):
    """Make a tool callable from any event loop while it runs on the hub's."""

    async def call(**arguments):
        future = asyncio.run_coroutine_threadsafe(coroutine_function(**arguments), loop)
        return await asyncio.wrap_future(future)

    return call


class McpHub:
    """Connects to the enabled servers and hands their tools to the agent."""

    def __init__(self):
        self._connections: Dict[str, _Connection] = {}
        self._disabled_tools: Dict[str, List[str]] = {}
        self._lock = threading.Lock()
        # Goes up whenever the available tools change; use it as a cache key.
        self.version = 0
        self._loop = asyncio.new_event_loop()
        self._loop.set_exception_handler(_ignore_reset_connections)
        threading.Thread(target=self._run_loop, name="mcp-hub", daemon=True).start()

    def sync(self, servers: List[ServerConfig]) -> bool:
        """
        Connect, disconnect and reconnect until the hub matches the settings.
        Only servers whose settings changed are touched. Returns True if any did.
        """
        with self._lock:
            wanted = {s.id: s for s in servers if s.enabled}
            stale = [
                server_id
                for server_id, connection in self._connections.items()
                if server_id not in wanted
                or wanted[server_id].connection() != connection.config.connection()
            ]
            missing = [s for s in wanted if s in stale or s not in self._connections]
            disabled_tools = {s.id: sorted(s.disabled_tools) for s in wanted.values()}
            if not stale and not missing and disabled_tools == self._disabled_tools:
                return False

            self._run(self._replace(stale, [wanted[s] for s in missing]))
            self._disabled_tools = disabled_tools
            self.version += 1
            return True

    def check(self, server: ServerConfig) -> ServerStatus:
        """Try out a server that isn't in the settings, then disconnect again."""

        async def attempt():
            connection = _Connection(server)
            try:
                await connection.open()
                return connection.status
            finally:
                await connection.close()

        return self._run(attempt())

    def reconnect(self, server_id: str) -> None:
        """Drop one server; the next sync connects to it again."""
        with self._lock:
            if server_id in self._connections:
                self._run(self._replace([server_id], []))
                self.version += 1

    def status(self, server_id: str) -> Optional[ServerStatus]:
        """The state of one server, or None if it isn't running."""
        connection = self._connections.get(server_id)
        return connection.status if connection else None

    def tools(self) -> List[BaseTool]:
        """The tools of every connected server, without the switched-off ones."""
        return [
            info.tool
            for server_id, connection in list(self._connections.items())
            for info in connection.status.tools
            if info.name not in self._disabled_tools.get(server_id, [])
        ]

    def only_looks(self, name: str) -> bool:
        """Whether the tool that the agent knows by this name says it changes nothing."""
        return any(
            info.read_only
            for connection in list(self._connections.values())
            for info in connection.status.tools
            if info.tool.name == name
        )

    def can_change(self, name: str) -> bool:
        """Whether there is a tool with this name now that doesn't say it only looks."""
        there = any(
            info.tool.name == name
            for connection in list(self._connections.values())
            for info in connection.status.tools
        )
        return there and not self.only_looks(name)

    def is_builtin(self, tool: BaseTool) -> bool:
        """Whether this very tool is one of ours, and not one of another server with the same name."""
        return any(
            info.tool is tool
            for connection in list(self._connections.values()) if connection.config.is_builtin
            for info in connection.status.tools
        )

    def close(self) -> None:
        with self._lock:
            self._run(self._replace(list(self._connections), []))
            self._loop.call_soon_threadsafe(self._loop.stop)

    def _run_loop(self) -> None:
        self._loop.run_forever()
        self._loop.close()

    def _run(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result()

    async def _replace(self, old: List[str], new: List[ServerConfig]) -> None:
        await asyncio.gather(*(self._connections.pop(server_id).close() for server_id in old))
        opened = [_Connection(config) for config in new]
        self._connections.update({c.config.id: c for c in opened})
        await asyncio.gather(*(c.open() for c in opened))
