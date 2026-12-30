import sys
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def page(provider, missing):
    from components.setup_guide import render_setup_guide
    from config.settings import Config

    render_setup_guide(Config(llm_provider=provider, llm_api_key="", llm_model=""), missing)


class SetupGuideTest(unittest.TestCase):
    def show(self, *args):
        app = AppTest.from_function(page, args=args, default_timeout=20).run()
        self.assertFalse(app.exception)
        return app, [e.label for e in app.expander if e.proto.expanded]

    def test_the_easiest_is_open_first(self):
        app, opened = self.show("openai", "key")
        self.assertEqual(opened, ["Google Gemini · Free"])
        self.assertEqual(len(app.expander), 6)
        self.assertEqual(len(app.text_input), 5)  # Ollama needs no key.

    def test_a_chosen_provider_without_a_model_is_open(self):
        app, opened = self.show("ollama", "model")
        self.assertEqual(opened, ["Ollama (Local) · Free, private"])
        self.assertIn("ollama pull", " ".join(m.value for m in app.markdown))
        self.show("custom", "model")


if __name__ == "__main__":
    unittest.main()
