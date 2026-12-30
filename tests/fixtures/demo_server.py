"""A tiny MCP server for the hub tests. Runs over stdio."""
import os

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

mcp = MCPServer("demo")


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def process_id() -> int:
    """Return the id of this process."""
    return os.getpid()


@mcp.tool()
def secret() -> str:
    """Return a setting passed in through the environment."""
    return os.environ.get("DEMO_SECRET", "not set")


@mcp.tool()
def fail() -> str:
    """Always fail."""
    raise ToolError("this tool always fails")


@mcp.tool()
def crash() -> str:
    """Kill the server."""
    os._exit(1)


if __name__ == "__main__":
    mcp.run(transport="stdio")
