import sys
import unittest
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client.mcp_hub import ServerStatus
from components import mcp_settings


def page(hub):
    from components.mcp_settings import _add_dialog

    _add_dialog(hub)


class AddServerTest(unittest.TestCase):
    def setUp(self):
        self.hub = mock.Mock()
        self.hub.check.return_value = ServerStatus(connected=True)
        patch = mock.patch.object(mcp_settings, "add_servers")
        self.add = patch.start()
        self.addCleanup(patch.stop)
        self.app = AppTest.from_function(page, args=(self.hub,), default_timeout=30).run()

    def connect(self):
        self.app.button[0].click().run()
        self.assertFalse(self.app.exception)

    def test_an_address_with_a_key(self):
        self.app.text_input(key="mcp_add_address").set_value("https://mcp.exa.ai/mcp")
        self.app.text_input(key="mcp_add_key").set_value("abc")
        self.connect()
        server = self.add.call_args.args[0][0]
        self.assertEqual((server.label, server.headers), ("Exa", {"Authorization": "Bearer abc"}))

    def test_a_command_is_not_run_from_the_address_field(self):
        self.app.text_input(key="mcp_add_address").set_value("npx -y something")
        self.connect()
        self.assertIn("**Command**", self.app.error[0].value)
        self.hub.check.assert_not_called()
        self.add.assert_not_called()


if __name__ == "__main__":
    unittest.main()
