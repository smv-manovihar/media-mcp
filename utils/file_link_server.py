"""Zero-refresh backend for inline file links.

Clicking a `?open=` Streamlit query link reruns the whole app (the refresh
complaint). Instead, file links point at this tiny localhost server, which
opens/reveals the file and answers `204 No Content` — the browser then stays
exactly where it is: no reload, no new tab, no scroll loss.

It also streams videos (/video) in the parts the browser asks for. Streamlit
would load each one completely into memory, again on every click in the app.

Security: binds 127.0.0.1 only, requires a random per-process token, and
re-validates existence + the allowed-paths sandbox on every request.
"""
import hmac
import mimetypes
import os
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterable, Optional, Union
from urllib.parse import parse_qs, unquote, urlencode, urlparse
from pathlib import Path

_lock = threading.Lock()
_server = None  # cached (port, token)
_attached = set()  # Files the user attached from outside the allowed folders.


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        try:
            u = urlparse(self.path)
            if u.path == "/video":
                self._send_video(parse_qs(u.query))
                return
            if u.path != "/open":
                self.send_error(404)
                return
            q = parse_qs(u.query)
            action = (q.get("action", ["open"])[0] or "open").lower()
            raw = q.get("path", [""])[0]
            token = q.get("t", [""])[0]
            if not token or not hmac.compare_digest(token, self.server.token):
                self.send_error(403)
                return
            try:
                p = Path(unquote(raw).strip()).expanduser()
                if not p.is_absolute():
                    p = Path.cwd() / p
                p = p.resolve()
            except Exception:
                p = None
            if p is not None and can_open(p):
                from utils import file_opener
                if action == "reveal":
                    file_opener.reveal_path(str(p))
                else:
                    file_opener.open_path(str(p))
            # 204 either way: browser stays put, nothing refreshes.
            self.send_response(204)
            self.end_headers()
        except Exception:
            try:
                self.send_response(204)
                self.end_headers()
            except Exception:
                pass


    def _send_video(self, query: dict):
        token = query.get("t", [""])[0]
        if not hmac.compare_digest(token.encode(), self.server.token.encode()):
            self.send_error(403)
            return
        path = Path(query.get("path", [""])[0]).resolve()
        kind = mimetypes.guess_type(path.name)[0] or ""
        if not (path.is_file() and kind.startswith("video/") and can_open(path)):
            self.send_error(404)
            return

        size = path.stat().st_size
        first, last, status = 0, size - 1, 200
        # "bytes=100-199", "bytes=100-" or "bytes=-100" for the last 100.
        wanted = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if wanted and any(wanted.groups()):
            start, end = wanted.groups()
            if start:
                first = int(start)
                last = min(int(end), last) if end else last
            else:
                first = max(0, size - int(end))
            if first > last:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206

        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(last - first + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.end_headers()
        try:
            with path.open("rb") as file:
                file.seek(first)
                left = last - first + 1
                while left > 0 and (chunk := file.read(min(left, 256 * 1024))):
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except OSError:
            self.close_connection = True  # The browser stopped listening, e.g. after a skip.


def allow_attached(paths: Iterable[Union[str, Path]]) -> None:
    """Let the page open and play files that the user attached, wherever they are."""
    _attached.update(Path(p).resolve() for p in paths)


def can_open(path: Path) -> bool:
    """Whether a link to this file or folder would work."""
    from servers.access import holds_settings

    path = path.resolve()
    return path.exists() and not holds_settings(path) and (path in _attached or _is_allowed(path))


def open_url(path: Path, action: str = "open") -> str:
    """The address of a link that opens the file, or shows it in its folder ("reveal")."""
    port, token = ensure_server()
    return f"http://127.0.0.1:{port}/open?" + urlencode({"action": action, "path": str(path), "t": token})


def video_url(path: Path) -> Optional[str]:
    """An address the browser on this computer can stream the video from."""
    path = path.resolve()
    if not (mimetypes.guess_type(path.name)[0] or "").startswith("video/") or not can_open(path):
        return None
    port, token = ensure_server()
    return f"http://127.0.0.1:{port}/video?" + urlencode({"path": str(path), "t": token})


def _is_allowed(p: Path) -> bool:
    try:
        from config.settings import load_config
        norm = os.path.normcase(str(p))
        sep = os.path.normcase(os.sep)
        for base in load_config().allowed_paths:
            b = os.path.normcase(str(base))
            prefix = b if b.endswith(sep) else b + sep
            if norm == b or norm.startswith(prefix):
                return True
    except Exception:
        pass
    return False


def ensure_server():
    """Start the link server once per process; return (port, token)."""
    global _server
    if _server is not None:
        return _server
    with _lock:
        if _server is not None:
            return _server
        token = secrets.token_urlsafe(24)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        srv.daemon_threads = True
        srv.token = token
        port = srv.server_address[1]
        threading.Thread(
            target=srv.serve_forever,
            kwargs={"poll_interval": 0.2},
            daemon=True,
        ).start()
        _server = (port, token)
        return _server
