"""The Streamlit settings page never gets a saved key."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from components import sidebar
from config import settings

KEY = "sk-test-saved-0000000abcd"
FIELD = "sidebar_api_key_input_openai"


def page():
    from components import sidebar

    sidebar._render_ai_settings()


class SidebarKeyTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        self.file = base / "config.json"
        self.file.write_text(json.dumps({"llm": {"provider": "openai", "keys": {"openai": KEY}}}))
        for patch in (
            mock.patch.object(settings, "CONFIG_FILE_PATH", self.file),
            mock.patch.object(sidebar, "_get_provider_models", mock.Mock(return_value=(["gpt-test"], None))),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.page = AppTest.from_function(page, default_timeout=60).run()

    def test_the_key_is_not_sent_and_stays(self):
        self.assertFalse(self.page.exception)
        field = self.page.text_input(key=FIELD)
        self.assertEqual(field.value, "")
        self.assertIn("abcd", field.placeholder)
        self.assertNotIn(KEY, field.placeholder)
        self.assertEqual(settings.load_config().llm_keys["openai"], KEY)

    def test_a_key_can_be_replaced_and_removed(self):
        self.page.text_input(key=FIELD).set_value("sk-test-other-000000000001").run()
        self.assertEqual(self.page.text_input(key=FIELD).value, "")
        self.assertEqual(settings.load_config().llm_keys["openai"], "sk-test-other-000000000001")
        self.page.button(key="sidebar_remove_key_openai").click().run()
        self.assertNotIn("openai", settings.load_config().llm_keys)


if __name__ == "__main__":
    unittest.main()
