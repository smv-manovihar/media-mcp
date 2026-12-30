import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.mcp_servers import McpConfigError
from config.server_input import read_server_input


class ServerInputTest(unittest.TestCase):
    def one(self, *args):
        servers = read_server_input(*args)
        self.assertEqual(len(servers), 1)
        return servers[0]

    def test_addresses(self):
        for text, url, name, sse in (
            ("https://mcp.exa.ai/mcp?key=1", "https://mcp.exa.ai/mcp?key=1", "Exa", False),
            (" https://mcp.remote-mcp.com ", "https://mcp.remote-mcp.com", "Remote", False),
            ("mcp.example.com/mcp", "https://mcp.example.com/mcp", "Example", False),
            ("localhost:3000/mcp", "http://localhost:3000/mcp", "Local 3000", False),
            ("http://127.0.0.1:9/sse/", "http://127.0.0.1:9/sse/", "Local 9", True),
        ):
            with self.subTest(text):
                server = self.one(text)
                self.assertEqual((server.url, server.label, server.sse, server.command), (url, name, sse, ""))

    def test_commands(self):
        for text, command, args, name in (
            ("npx -y @modelcontextprotocol/server-brave-search@latest", "npx",
             ["-y", "@modelcontextprotocol/server-brave-search@latest"], "Brave search"),
            ("uvx mcp-server-time --zone Asia/Kolkata", "uvx", ["mcp-server-time", "--zone", "Asia/Kolkata"], "Time"),
            (r'"C:\My Tools\notes.exe" --db D:\new\a.db', r"C:\My Tools\notes.exe", ["--db", r"D:\new\a.db"], "Notes"),
            (r"python D:\servers\my_notes.py", "python", [r"D:\servers\my_notes.py"], "My notes"),
            ("python server.py", "python", ["server.py"], "Server"),
        ):
            with self.subTest(text):
                server = self.one(text)
                self.assertEqual((server.command, server.args, server.label, server.url), (command, args, name, ""))

    def test_json(self):
        entry = '"notes": {"command": "npx", "env": {"KEY": "1"}}'
        for text in ('{"mcpServers": {%s}}' % entry, '{"servers": {%s}}' % entry, "{%s}" % entry, entry + ","):
            with self.subTest(text):
                server = self.one(text)
                self.assertEqual((server.label, server.env), ("notes", {"KEY": "1"}))
        renamed = self.one("{%s}" % entry, "My Notes", "for work")
        self.assertEqual((renamed.label, renamed.description, renamed.env), ("My Notes", "for work", {"KEY": "1"}))

    def test_typed_details(self):
        server = self.one("https://a.com/mcp", " Mine ", "calendar", "Authorization: Bearer a:b\n\nX-Team: 1")
        self.assertEqual((server.label, server.description), ("Mine", "calendar"))
        self.assertEqual(server.headers, {"Authorization": "Bearer a:b", "X-Team": "1"})
        self.assertEqual(self.one("npx thing", "", "", "API_KEY=a=b").env, {"API_KEY": "a=b"})

    def test_just_a_key_is_enough_for_an_address(self):
        for typed, headers in (
            ("abc", {"Authorization": "Bearer abc"}), ("123:abc", {"Authorization": "Bearer 123:abc"}),
            ("Bearer abc", {"Authorization": "Bearer abc"}), ("Authorization:Bearer abc", {"Authorization": "Bearer abc"}),
            ("X-API-Key: abc", {"X-API-Key": "abc"}), ("x-key:abc", {"x-key": "abc"}), (" ", {}),
        ):
            with self.subTest(typed):
                self.assertEqual(self.one("https://a.com/mcp", "", "", typed).headers, headers)

    def test_mistakes_are_explained(self):
        for args, message in (
            (("",), "Paste the server's"),
            (("npx a\nnpx b",), "on one line"),
            (('npx "a',), "isn't closed"),
            (('{"a": ',), "Paste|valid JSON"),
            (("https://a.com/mcp", "", "", "one\ntwo"), "Authorization: Bearer"),
            (("npx a", "", "", "KEY"), "API_KEY="),
            (("npx a", "web"), "built-in"),
        ):
            with self.subTest(args), self.assertRaisesRegex(McpConfigError, message):
                read_server_input(*args)


if __name__ == "__main__":
    unittest.main()
