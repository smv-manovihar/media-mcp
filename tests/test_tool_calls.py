import sys
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client.asking import ask_user
from client.chat_search import search_chat
from client.tool_names import TITLES, finished_state
from components.tool_calls import _ICONS, _heading
from servers.registry import BUILTIN_SERVERS
from streamlit.material_icon_names import ALL_MATERIAL_ICONS


def page(calls, live):
    from components.tool_calls import render_thought_process

    render_thought_process("Let me look.", calls, live)


CALLS = [
    {"name": "search_files", "args": {"query": "cat"}, "output": {"found": 2}, "status": "success", "seconds": 1.24},
    {"name": "web_fetch", "args": {}, "output": "No answer", "is_error": True, "status": "error", "seconds": 61},
    {"name": "Remote_mcp_hello", "args": {"name": "x"}, "output": None, "status": "running"},
]


class ToolCallTest(unittest.TestCase):
    def test_every_built_in_tool_has_a_name_and_a_real_icon(self):
        names = {t.name for s in BUILTIN_SERVERS.values() for t in s.load()._tool_manager.list_tools()}
        self.assertEqual(names | {search_chat.name, ask_user.name}, set(TITLES))
        self.assertEqual(set(TITLES), set(_ICONS))
        self.assertLessEqual(set(_ICONS.values()), set(ALL_MATERIAL_ICONS))

    def test_errors_among_the_results(self):
        bad, good = {"error": "a.txt is not a valid file"}, {"path": "b.txt"}
        self.assertEqual(finished_state({"output": {"results": [bad, bad]}, "status": "success"}), "error")
        partly = {"name": "read_file", "output": {"results": [bad, good]}, "status": "success"}
        self.assertEqual(_heading(partly, live=False)[0], ":material/description: Read file :orange[1 of 2 failed]")
        self.assertEqual(finished_state({"output": {"results": []}, "status": "success"}), "success")
        call = {"name": "read_file", "args": {}, "output": {"results": [bad, bad]}, "status": "success"}
        app = AppTest.from_function(page, args=([call], False), default_timeout=20).run()
        self.assertIn("a.txt is not a valid file", app.error[0].value)


if __name__ == "__main__":
    unittest.main()
