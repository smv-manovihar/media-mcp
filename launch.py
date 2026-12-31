import os
import signal
import socket
import sys
from pathlib import Path

from helpers.supervisor import Service, supervise


def free_port(first: int = 8501) -> int:
    """The first port that nothing listens on, so that the health check asks our own server."""
    for port in range(first, first + 20):
        with socket.socket() as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return port
    sys.exit(f"Ports {first} to {first + 19} are all in use. Close what uses them, then try again.")


def _interrupt(*_):
    raise KeyboardInterrupt


def main() -> int:
    # The app starts its own MCP servers, so this is the only process to launch.
    # To run a server on its own, use: python -m servers <name>
    port = free_port(int(os.environ.get("STREAMLIT_SERVER_PORT") or 8501))
    command = [sys.executable, "-m", "streamlit", "run", "app.py", f"--server.port={port}"]
    app = Service(
        "MediaMCP",
        command,
        f"http://127.0.0.1:{port}/_stcore/health",
        cwd=str(Path(__file__).resolve().parent),
        again=[*command, "--server.headless=true"],  # The open page reconnects; no second tab.
    )
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _interrupt)
    return supervise([app])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
