import json
import sys
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from components.tool_calls import _TOOLS, _duration, _heading, finished_state, tool_title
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
        self.assertEqual(names, set(_TOOLS))
        self.assertLessEqual({icon for _, icon in _TOOLS.values()}, set(ALL_MATERIAL_ICONS))

    def test_each_state_looks_different(self):
        done, failed, running = (_heading(call, live=True) for call in CALLS)
        self.assertEqual(done, (":material/search: Search files :gray[1.2 s]", ":material/check_circle:"))
        self.assertEqual(failed, (":material/language: Read web page :red[Failed] :gray[1 min 1 s]", ":material/error:"))
        self.assertEqual(running, (":material/extension: Remote mcp hello :gray[Running…]", "spinner"))
        later = _heading(CALLS[2], live=False)  # The user stopped the answer.
        self.assertEqual(later, (":material/extension: Remote mcp hello :orange[Stopped]", ":material/stop_circle:"))
        self.assertEqual([finished_state(c) for c in CALLS], ["success", "error", "stopped"])

    def test_errors_among_the_results(self):
        bad, good = {"error": "a.txt is not a valid file"}, {"path": "b.txt"}
        self.assertEqual(finished_state({"output": {"results": [bad, bad]}, "status": "success"}), "error")
        partly = {"name": "read_file", "output": {"results": [bad, good]}, "status": "success"}
        self.assertEqual(_heading(partly, live=False)[0], ":material/description: Read file :orange[1 of 2 failed]")
        self.assertEqual(finished_state({"output": {"results": []}, "status": "success"}), "success")
        call = {"name": "read_file", "args": {}, "output": {"results": [bad, bad]}, "status": "success"}
        app = AppTest.from_function(page, args=([call], False), default_timeout=20).run()
        self.assertIn("a.txt is not a valid file", app.error[0].value)

    def test_older_messages_without_a_time_or_state(self):
        self.assertEqual(_heading({"name": "delete"}, live=False), (":material/delete: Delete", ":material/check_circle:"))
        self.assertEqual(tool_title("*odd*[name]"), "Odd name")
        self.assertEqual([_duration(s) for s in (None, 0.01, 59.97)], ["", "under 0.1 s", "1 min 0 s"])

    def test_the_page(self):
        for live, summary in ((True, "3 tools]"), (False, "3 tools · 1 failed · 1 stopped]")):
            app = AppTest.from_function(page, args=(CALLS, live), default_timeout=20).run()
            self.assertFalse(app.exception)
            self.assertTrue(app.expander[0].label.endswith(summary), app.expander[0].label)
            self.assertEqual([e.value for e in app.error], ["No answer"])

    def test_inputs_are_shown_as_json(self):
        sent = {"path": ["C:\\a", "D:/b"], "page": 2, "name": None}
        app = AppTest.from_function(page, args=([{"name": "read_file", "args": sent}], False), default_timeout=20).run()
        self.assertEqual(json.loads(app.json[0].value), {"path": ["C:\\a", "D:/b"], "page": 2})


if __name__ == "__main__":
    unittest.main()
