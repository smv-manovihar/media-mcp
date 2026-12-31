import asyncio
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from mcp.types import Tool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import mcp_hub
from client.mcp_hub import McpHub
from config.mcp_servers import ServerConfig
from servers import access
from servers.registry import BUILTIN_SERVERS

DEMO = str(Path(__file__).parent / "fixtures" / "demo_server.py")


def demo(server_id="demo", **settings):
    return ServerConfig(id=server_id, command=sys.executable, args=[DEMO], **settings)


def call(hub, name, **arguments):
    """Call a tool the way the chat does: from a fresh event loop every time."""
    tool = next(t for t in hub.tools() if t.name == name)
    request = {"name": name, "args": arguments, "id": "1", "type": "tool_call"}
    return asyncio.run(tool.ainvoke(request))


class HubTest(unittest.TestCase):
    def setUp(self):
        logs = tempfile.TemporaryDirectory()
        self.addCleanup(logs.cleanup)
        patch = mock.patch.object(mcp_hub, "LOG_DIR", Path(logs.name))
        patch.start()
        self.addCleanup(patch.stop)
        self.hub = McpHub()
        self.addCleanup(self.hub.close)

    def names(self):
        return {t.name for t in self.hub.tools()}

    def test_a_stdio_server_keeps_running_between_calls(self):
        self.hub.sync([demo(env={"DEMO_SECRET": "abc"})])
        self.assertEqual(self.hub.status("demo").error, "")
        first = call(self.hub, "demo_process_id")
        self.assertEqual(first.text, call(self.hub, "demo_process_id").text)
        self.assertEqual(call(self.hub, "demo_secret").text, "abc")

    def test_the_schema_version_is_not_passed_on(self):
        parameters = {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object",
                      "properties": {"query": {"type": "string"}}, "required": ["query"]}
        tool = Tool(name="find", description="Find it.", input_schema=dict(parameters))

        async def adapt():
            return await mcp_hub._Connection(demo())._adapt(tool)

        schema = asyncio.run(adapt()).tool.args_schema
        self.assertEqual(schema, {key: value for key, value in parameters.items() if key != "$schema"})

    def test_a_failing_tool_reports_an_error(self):
        self.hub.sync([demo()])
        result = call(self.hub, "demo_fail")
        self.assertEqual(result.status, "error")
        self.assertIn("always fails", result.text)

    def test_a_crashed_server_comes_back(self):
        self.hub.sync([demo()])
        before = call(self.hub, "demo_process_id").text
        self.assertEqual(call(self.hub, "demo_crash").status, "error")
        after = call(self.hub, "demo_process_id")
        self.assertEqual(after.status, "success")
        self.assertNotEqual(before, after.text)

    def test_one_bad_server_does_not_affect_the_others(self):
        bad_command = ServerConfig(id="missing", command="no-such-program-here")
        bad_script = ServerConfig(id="broken", command=sys.executable, args=["-c", "raise SystemExit('bad setup')"])
        bad_url = ServerConfig(id="offline", url="http://127.0.0.1:9/mcp")
        self.hub.sync([bad_command, bad_script, bad_url, demo()])
        for server_id in ("missing", "broken", "offline"):
            self.assertFalse(self.hub.status(server_id).connected)
            self.assertTrue(self.hub.status(server_id).error)
        self.assertIn("bad setup", self.hub.status("broken").error)
        self.assertEqual(call(self.hub, "demo_process_id").status, "success")

    def assertStopped(self, answer, expected_error):
        """Connect to a server that can't be used, then check it isn't left running."""
        with tempfile.TemporaryDirectory() as folder:
            # The server adds to this file for as long as it is running.
            sign_of_life = Path(folder) / "alive"
            code = (
                "import json, sys, threading, time\n"
                "def answer():\n"
                "    for line in sys.stdin:\n"
                f"        {answer}\n"
                "threading.Thread(target=answer, daemon=True).start()\n"
                "for _ in range(150):\n"
                "    open(sys.argv[1], 'a').write('.')\n"
                "    time.sleep(0.2)\n"
            )
            server = ServerConfig(id="bad", command=sys.executable, args=["-c", code, str(sign_of_life)])
            with mock.patch.object(mcp_hub, "CONNECT_TIMEOUT", 5):
                self.hub.sync([server])
            self.assertIn(expected_error, self.hub.status("bad").error)
            before = sign_of_life.stat().st_size
            self.assertGreater(before, 0)
            time.sleep(1.5)
            self.assertEqual(sign_of_life.stat().st_size, before, "The server is still running")

    def test_a_server_that_never_answers_is_stopped(self):
        self.assertStopped("pass", "No answer")

    def test_a_server_that_answers_with_an_error_is_stopped(self):
        self.assertStopped(
            "print(json.dumps({'jsonrpc': '2.0', 'id': json.loads(line).get('id'), "
            "'error': {'code': -32000, 'message': 'licence expired'}}), flush=True)",
            "licence expired",
        )

    def test_only_changed_servers_are_touched(self):
        self.hub.sync([demo("one"), demo("two")])
        pid, version = call(self.hub, "one_process_id").text, self.hub.version
        self.assertFalse(self.hub.sync([demo("one"), demo("two")]))
        self.assertEqual(self.hub.version, version)
        self.assertTrue(self.hub.sync([demo("one"), demo("two", enabled=False)]))
        self.assertGreater(self.hub.version, version)
        self.assertIsNone(self.hub.status("two"))
        self.assertEqual(call(self.hub, "one_process_id").text, pid)

    def test_single_tools_can_be_switched_off(self):
        self.hub.sync([demo(disabled_tools=["crash"])])
        self.assertEqual(self.hub.status("demo").error, "")
        self.assertNotIn("demo_crash", self.names())
        self.assertIn("demo_fail", self.names())
        self.hub.sync([demo()])
        self.assertIn("demo_crash", self.names())

    def test_trying_out_a_server_leaves_nothing_behind(self):
        status = self.hub.check(demo())
        self.assertTrue(status.connected)
        self.assertGreater(len(status.tools), 0)
        self.assertEqual((self.hub.tools(), self.hub.status("demo"), self.hub.version), ([], None, 0))
        failed = self.hub.check(ServerConfig(id="bad", command="no-such-program-here"))
        self.assertFalse(failed.connected)
        self.assertTrue(failed.error)

    def test_reconnect(self):
        self.hub.sync([demo()])
        pid = call(self.hub, "demo_process_id").text
        self.hub.reconnect("demo")
        self.hub.sync([demo()])
        self.assertNotEqual(call(self.hub, "demo_process_id").text, pid)


class BuiltinHubTest(unittest.TestCase):
    def setUp(self):
        self.hub = McpHub()
        self.addCleanup(self.hub.close)

    def test_builtin_servers_switch_on_and_off_and_on(self):
        everything = [ServerConfig(id=i) for i in BUILTIN_SERVERS]
        self.hub.sync(everything)
        for server_id in BUILTIN_SERVERS:
            self.assertEqual(self.hub.status(server_id).error, "")
            self.assertTrue(self.hub.status(server_id).url.startswith("http://127.0.0.1:"))
        names = [t.name for t in self.hub.tools()]
        self.assertEqual(len(names), 22)
        self.assertEqual(len(set(names)), 22)

        self.assertIn("blocked", call(self.hub, "web_fetch", url="http://127.0.0.1/").text)
        blocked = call(self.hub, "list_directory", path=str(Path.home().anchor))
        self.assertIn("Access denied", blocked.text)
        with access.allow_reading([Path(__file__).parent]):
            listed = call(self.hub, "list_directory", path=str(Path(__file__).parent))
        self.assertIn("items", listed.text)

        self.hub.sync(everything[:2])
        self.assertNotIn("web_search", [t.name for t in self.hub.tools()])
        self.hub.sync(everything)
        self.assertIn("blocked", call(self.hub, "web_fetch", url="http://127.0.0.1/").text)

    def test_a_cold_start_connects_every_server(self):
        # In a new process, because imports that already ran here can't clash.
        code = (
            "from client.mcp_hub import McpHub\n"
            "from config.mcp_servers import ServerConfig\n"
            "from servers.registry import BUILTIN_SERVERS\n"
            "hub = McpHub()\n"
            "hub.sync([ServerConfig(id=i) for i in BUILTIN_SERVERS])\n"
            "print('errors:', [hub.status(i).error for i in BUILTIN_SERVERS if hub.status(i).error])\n"
            "hub.close()\n"
        )
        for _ in range(3):
            result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                                    cwd=Path(__file__).resolve().parents[1])
            self.assertIn("errors: []", result.stdout, result.stderr)

    def test_a_taken_port_is_not_a_problem(self):
        port = BUILTIN_SERVERS["web"].port
        with socket.socket() as other:
            try:
                other.bind(("127.0.0.1", port))
            except OSError:
                pass  # Already taken, which is what this test needs.
            self.hub.sync([ServerConfig(id="web")])
            self.assertEqual(self.hub.status("web").error, "")
            self.assertNotIn(f":{port}/", self.hub.status("web").url)


if __name__ == "__main__":
    unittest.main()
