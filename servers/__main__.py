"""
Run one built-in server on its own, for development or for another MCP client.

    python -m servers files            # streamable HTTP on its default port
    python -m servers files --stdio    # stdio, e.g. for Claude Desktop
"""
import argparse
import contextlib
import sys

from servers.host import HOST
from servers.registry import BUILTIN_SERVERS


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m servers", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("server", choices=sorted(BUILTIN_SERVERS))
    parser.add_argument("--stdio", action="store_true", help="use stdio instead of HTTP")
    parser.add_argument("--port", type=int, help="HTTP port")
    args = parser.parse_args()

    builtin = BUILTIN_SERVERS[args.server]
    # stdout carries the protocol in stdio mode, so imports must not print to it.
    with contextlib.redirect_stdout(sys.stderr):
        mcp = builtin.load()

    if args.stdio:
        mcp.run(transport="stdio")
    else:
        port = args.port or builtin.port
        print(f"{builtin.id} server: http://{HOST}:{port}/mcp")
        mcp.run(transport="streamable-http", host=HOST, port=port)


if __name__ == "__main__":
    main()
