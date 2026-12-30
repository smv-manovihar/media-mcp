import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from servers.web import web_fetch
from utils import web_pages

FILLER = "<p>" + "Some ordinary text. " * 200 + "</p>"
PAGE = f"""<html><head><title>Guide</title><script>track()</script></head><body>
<nav><a href="/">Menu entry</a></nav>
<main><header><h1>Caf\u00e9 guide</h1><ul><li>Languages</li></ul></header>{FILLER}<h2>Prices<a href="#p" title="Link">\u00b6</a></h2><div role="navigation">Jump</div><p>See <a href="/list">the list</a>.</p>
<table><tr><th>Item</th><th>Cost</th></tr><tr><td>Tea</td><td>2</td></tr></table>
<pre><code># not a heading</code></pre></main><footer>Legal</footer></body></html>"""


class Site(BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *args):
        pass

    def do_GET(self):
        Site.hits += 1
        status, headers, body = {
            "/page": (200, {"Content-Type": "text/html; charset=utf-8"}, PAGE.encode()),
            "/move": (302, {"Location": "/page"}, b""),
            "/loop": (302, {"Location": "/loop"}, b""),
            "/challenge": (403, {"cf-mitigated": "challenge"}, b"Just a moment..."),
            "/missing": (404, {}, b""),
            "/script": (200, {"Content-Type": "text/html"}, b"<div id=root></div><script>x</script>"),
            "/data": (200, {"Content-Type": "application/json"}, b'{"a": 1}'),
            "/photo": (200, {"Content-Type": "image/png"}, b"\x89PNG"),
            "/big": (200, {"Content-Type": "text/plain"}, b"x" * 5000),
        }[self.path]
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class WebFetchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.site.server_port}"
        cls.addClassCleanup(cls.site.server_close)
        cls.addClassCleanup(cls.site.shutdown)

    def setUp(self):
        self.cache = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.cache, ignore_errors=True)
        for patch in (
            mock.patch.object(web_pages, "WEB_CACHE_DIR", self.cache),
            mock.patch.object(web_pages, "_check_address"),  # The test site is local.
        ):
            patch.start()
            self.addCleanup(patch.stop)
        Site.hits = 0

    def fetch(self, path="/page", **options):
        return web_fetch(self.url + path, **options)

    def test_markdown_is_clean_and_complete(self):
        text = Path(self.fetch()["file"]).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Caf\u00e9 guide"))
        self.assertIn(f"[the list]({self.url}/list)", text)
        self.assertIn("| Tea | 2 |", text)
        for clutter in ("Menu entry", "Languages", "Jump", "\u00b6", "Legal", "track()", "<p>"):
            self.assertNotIn(clutter, text)

    def test_only_a_part_is_returned_with_directions_to_the_rest(self):
        first = self.fetch(max_chars=500)
        self.assertEqual((len(first["content"]), first["next_start"]), (500, 500))
        self.assertEqual([s["heading"] for s in first["sections"]], ["# Caf\u00e9 guide", "## Prices"])
        section = self.fetch(start=first["sections"][1]["start"])
        self.assertTrue(section["content"].startswith("## Prices"))
        self.assertIsNone(section["next_start"])
        self.assertLessEqual(len(self.fetch("/big", max_chars=999999)["content"]), 4000)

    def test_other_formats(self):
        self.assertIn("<h2>Prices</h2>", Path(self.fetch(format="html")["file"]).read_text(encoding="utf-8"))
        text = Path(self.fetch(format="text")["file"]).read_text(encoding="utf-8")
        self.assertIn("Prices", text)
        self.assertNotIn("#  ", text)
        self.assertEqual(self.fetch("/data")["content"], '{"a": 1}')

    def test_the_cache_is_used_until_it_expires(self):
        file = Path(self.fetch()["file"])
        self.fetch(start=500)
        self.assertEqual(Site.hits, 1)
        self.fetch(refresh=True)
        self.assertEqual(Site.hits, 2)
        old = time.time() - web_pages.CACHE_SECONDS - 10
        os.utime(file, (old, old))
        self.fetch()
        self.assertEqual(Site.hits, 3)

    def test_expired_files_are_deleted(self):
        old_file, new_file = self.cache / "old.md", self.cache / "new.md"
        for file in (old_file, new_file):
            file.write_text("x")
        old = time.time() - web_pages.CACHE_SECONDS - 10
        os.utime(old_file, (old, old))
        web_pages.remove_expired()
        self.assertEqual((old_file.exists(), new_file.exists()), (False, True))

    def test_problems_are_explained_and_not_cached(self):
        for path, reason in (
            ("/challenge", "automated access"), ("/missing", "404"), ("/script", "JavaScript"),
            ("/photo", "image/png"), ("/loop", "redirects"),
        ):
            with self.subTest(path):
                self.assertIn(reason, self.fetch(path)["error"])
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_redirects_are_followed(self):
        self.assertIn("guide", self.fetch("/move")["content"])


class AddressTest(unittest.TestCase):
    def test_local_and_odd_addresses_are_blocked(self):
        for url in (
            "http://localhost:8101/mcp", "http://127.0.0.1/", "http://192.168.1.1/", "http://[::1]/",
            "http://169.254.169.254/", "http://0.0.0.0/", "file:///C:/x", "ftp://example.com/", "nonsense",
            "http://[", "http://x:99999/",
        ):
            with self.subTest(url):
                self.assertIn("error", web_fetch(url))

    def test_a_redirect_to_a_local_address_is_blocked(self):
        reply = mock.MagicMock(is_redirect=True, headers={"Location": "http://127.0.0.1/"})
        reply.__enter__.return_value = reply
        with mock.patch.object(web_pages.requests, "get", return_value=reply) as get:
            self.assertIn("local network", web_fetch("http://93.184.215.14/", refresh=True)["error"])
        self.assertEqual(get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
