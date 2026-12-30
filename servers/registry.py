"""
The MCP servers that ship with MediaMCP.

To add one, create servers/<name>.py with an `mcp = MCPServer(...)` object and
list it here. The app, the settings page and the command line pick it up.
"""
import importlib
import threading
from dataclasses import dataclass

from mcp.server import MCPServer

# Importing numpy from two threads at once can leave it half loaded in both.
_import_lock = threading.Lock()


@dataclass(frozen=True)
class BuiltinServer:
    id: str
    title: str
    description: str
    module: str
    port: int  # Preferred port; the app uses a free one if it is taken.

    def load(self) -> MCPServer:
        """Import the server on demand, so a disabled one costs nothing."""
        with _import_lock:
            return importlib.import_module(self.module).mcp


BUILTIN_SERVERS = {
    server.id: server
    for server in (
        BuiltinServer(
            id="files",
            title="📂 Files",
            description="Browse, read, search and organise files in your allowed folders.",
            module="servers.files",
            port=8101,
        ),
        BuiltinServer(
            id="images",
            title="🖼️ Images",
            description="Search your photos by description, similarity or metadata, and inspect them.",
            module="servers.images",
            port=8102,
        ),
        BuiltinServer(
            id="web",
            title="🌐 Web Search",
            description="Search the web and read pages.",
            module="servers.web",
            port=8103,
        ),
    )
}
