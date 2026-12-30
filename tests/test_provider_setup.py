import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from streamlit.testing.v1 import AppTest

from client.agent import config_fingerprint, get_llm_model
from components.chat import _format_llm_error
from config import provider_setup, settings
from config.provider_setup import GUIDES, SetupError, connect, missing_setup, suggest_model


class Reply:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def json(self):
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class ProviderSetupTest(unittest.TestCase):
    def setUp(self):
        self.config = settings.Config(llm_provider="openai", llm_api_key="sk-old", llm_model="gpt-old")
        self.saved = []
        self.models, self.error = [], None
        for target, name, value in (
            (provider_setup, "load_config", lambda: self.config),
            (provider_setup, "save_config", self.saved.append),
            (provider_setup, "fetch_provider_models", lambda *args: (self.models, self.error)),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        env = {p["env_key"]: "" for p in settings.PROVIDER_DEFAULTS.values() if p["env_key"]}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def refused(self, *args):
        with self.assertRaises(SetupError) as caught:
            connect(*args)
        self.assertEqual((self.saved, self.config.llm_provider), ([], "openai"))  # Nothing changed.
        return str(caught.exception)

    def test_every_provider_with_a_key_has_a_guide(self):
        needing = {p for p, preset in settings.PROVIDER_DEFAULTS.items() if preset["requires_api_key"]}
        self.assertLessEqual(needing, set(GUIDES))
        self.assertEqual(list(GUIDES)[:2], ["gemini", "ollama"])

    def test_what_is_missing(self):
        self.assertIsNone(missing_setup(self.config))
        self.assertEqual(missing_setup(settings.Config(llm_provider="gemini", llm_api_key="", llm_model="m")), "key")
        self.assertEqual(missing_setup(settings.Config(llm_provider="ollama", llm_model="")), "model")
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "from-env"}):
            self.assertIsNone(missing_setup(settings.Config(llm_provider="gemini", llm_model="m")))

    def test_the_first_model_is_a_well_known_one(self):
        self.assertEqual(suggest_model("gemini", ["antigravity-preview", "gemini-flash-lite-latest"]), "gemini-flash-lite-latest")
        self.assertEqual(suggest_model("gemini", ["a", "gemini-9-flash", "gemini-10-flash", "gemini-10-flash-image"]), "gemini-10-flash")
        self.assertEqual(suggest_model("openai", ["gpt-4o", "gpt-7-luna", "gpt-7.1-luna"]), "gpt-7.1-luna")
        self.assertEqual(suggest_model("custom", ["one", "two"]), "one")
        self.assertEqual(suggest_model("groq", []), "")

    def test_connecting_switches_and_keeps_the_other_key(self):
        self.models = ["aqa", "gemini-flash-lite-latest"]
        self.assertEqual(connect("gemini", " new-key "), "gemini-flash-lite-latest")
        self.assertEqual(self.saved, [self.config])
        self.assertEqual((self.config.llm_provider, self.config.llm_api_key), ("gemini", "new-key"))
        self.assertEqual(self.config.llm_model, "gemini-flash-lite-latest")
        self.assertEqual(self.config.get_api_key_for_provider("openai"), "sk-old")
        self.assertEqual(self.config.get_model_for_provider("openai"), "gpt-old")

    def test_an_environment_key_is_not_written_down(self):
        self.models = ["gemini-flash-lite-latest"]
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "from-env"}):
            connect("gemini")
        self.assertEqual(self.config.get_api_key_for_provider("gemini"), "")
        self.assertEqual(self.config.llm_api_key, "")

    def test_a_chosen_model_is_kept(self):
        self.models = ["gpt-6-luna", "gpt-old"]
        self.assertEqual(connect("openai"), "gpt-old")

    def test_problems_say_what_to_do(self):
        self.assertIn("Paste your key", self.refused("gemini", " "))
        self.error = "HTTP 400: API key not valid"
        self.assertIn("didn't accept this key", self.refused("gemini", "bad"))
        self.error = "Error for url ?key=secret-key"
        self.assertNotIn("secret-key", self.refused("gemini", "secret-key"))

    def test_openrouter_checks_the_key_itself(self):
        self.models = ["openrouter/free"]
        with mock.patch.object(provider_setup.requests, "get", return_value=Reply({}, 401)):
            self.assertIn("didn't accept", self.refused("openrouter", "bad"))
        with mock.patch.object(provider_setup.requests, "get", return_value=Reply({})):
            self.assertEqual(connect("openrouter", "good"), "openrouter/free")

    def ollama(self, **models):
        tags = Reply({"models": [{"name": n.replace("_", ":")} for n in models]})
        shows = {n.replace("_", ":"): Reply({} if c is None else {"capabilities": c}) for n, c in models.items()}
        return (
            mock.patch.object(provider_setup.requests, "get", return_value=tags),
            mock.patch.object(provider_setup.requests, "post", side_effect=lambda url, json, timeout: shows[json["model"]]),
        )

    def test_ollama(self):
        with mock.patch.object(provider_setup.requests, "get", side_effect=requests.ConnectionError):
            self.assertIn("isn't running", self.refused("ollama"))
        for models, expected in (
            ({}, "no models yet. Run `ollama pull"),
            ({"codellama_7b": ["completion"]}, "can use tools. Run `ollama pull"),
            ({"llama3.2_1b": None}, "too old"),
        ):
            get, post = self.ollama(**models)
            with self.subTest(expected), get, post:
                self.assertIn(expected, self.refused("ollama"))
        get, post = self.ollama(**{"codellama_7b": ["completion"], "llama3.2_1b": ["tools"]})
        with get, post:
            self.assertEqual(connect("ollama"), "llama3.2:1b")
        model = get_llm_model(self.config)
        self.assertEqual((model.base_url, model.num_ctx), ("http://localhost:11434", settings.DEFAULT_CONTEXT_LENGTH))

    def test_the_context_length_can_be_set(self):
        config = settings.Config(llm_provider="ollama", llm_model="a")
        before = config_fingerprint(config)
        config.llm_context_length = 32768
        self.assertEqual(get_llm_model(config).num_ctx, 32768)
        self.assertNotEqual(config_fingerprint(config), before)  # Otherwise the old model stays in use.
        self.assertEqual(settings.Config.from_dict(config.to_dict()).llm_context_length, 32768)
        default, least = settings.DEFAULT_CONTEXT_LENGTH, settings.MIN_CONTEXT_LENGTH
        for saved, expected in ((None, default), ("many", default), (5, least)):
            self.assertEqual(settings.Config.from_dict({"llm": {"context_length": saved}}).llm_context_length, expected)

    def test_the_context_length_is_in_the_sidebar_for_ollama(self):
        def page():
            from components.sidebar import _render_ai_settings
            _render_ai_settings()

        config = settings.Config(llm_provider="ollama", llm_model="a")
        with mock.patch("components.sidebar.load_config", lambda: config), \
                mock.patch("components.sidebar.save_config") as save, \
                mock.patch("components.sidebar._get_provider_models", return_value=(["a"], None)), \
                mock.patch("components.sidebar.detect_image_support", return_value=False):
            app = AppTest.from_function(page, default_timeout=30).run()
            self.assertFalse(app.exception)
            app.number_input(key="sidebar_context_length").set_value(4096).run()
            self.assertEqual((config.llm_context_length, save.called), (4096, True))
            self.assertTrue(any("8,192" in w.value for w in app.warning))
            config.llm_provider = "gemini"
            app = AppTest.from_function(page, default_timeout=30).run()
            self.assertNotIn("Context length (tokens)", [n.label for n in app.number_input])

    def test_a_refused_key_is_explained_in_the_chat(self):
        for error in ("Error code: 401 - {'error': 'x'}", "400 API key not valid. Please pass a valid API key.", "invalid x-api-key"):
            self.assertIn("didn't accept your API key", _format_llm_error(RuntimeError(error)))
        self.assertIn("RuntimeError", _format_llm_error(RuntimeError("model 4010 broke")))


if __name__ == "__main__":
    unittest.main()
