import subprocess
import sys
from pathlib import Path

# The app starts its own MCP servers, so this is the only process to launch.
# To run a server on its own, use: python -m servers <name>
try:
    sys.exit(
        subprocess.call(
            [sys.executable, "-m", "streamlit", "run", "app.py"],
            cwd=Path(__file__).resolve().parent,
        )
    )
except KeyboardInterrupt:
    pass
