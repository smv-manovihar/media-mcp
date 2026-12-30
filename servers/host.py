"""Serve a built-in MCP server over streamable HTTP from inside the app."""
import asyncio
import socket

import uvicorn

from servers.registry import BuiltinServer

HOST = "127.0.0.1"


def _bind(preferred_port: int) -> socket.socket:
    """Listen on the preferred port, or on any free one if it is taken."""
    for port in (preferred_port, 0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((HOST, port))
            return sock
        except OSError:
            sock.close()
            if port == 0:
                raise


class HostedServer:
    """One running built-in server. Start and stop it on the same event loop."""

    def __init__(self, builtin: BuiltinServer):
        self._builtin = builtin
        self._server = None
        self._task = None
        self._socket = None
        self.url = ""

    async def start(self) -> str:
        # Importing can be slow, so keep it off the event loop.
        mcp = await asyncio.to_thread(self._builtin.load)
        self._socket = _bind(self._builtin.port)
        self.url = f"http://{HOST}:{self._socket.getsockname()[1]}/mcp"
        self._server = uvicorn.Server(
            uvicorn.Config(
                mcp.streamable_http_app(host=HOST),
                log_level="warning",
                timeout_graceful_shutdown=2,
            )
        )
        self._task = asyncio.create_task(self._server.serve(sockets=[self._socket]))
        while not self._server.started:
            if self._task.done():
                self._task.result()
                raise RuntimeError("The server stopped while starting")
            await asyncio.sleep(0.02)
        return self.url

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)
        if self._socket is not None:
            self._socket.close()
