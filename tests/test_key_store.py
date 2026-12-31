import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import key_store, settings

FIRST, SECOND = "sk-test-first-0000000001", "sk-test-second-000000002"


@unittest.skipUnless(os.name == "nt", "Keys are only encrypted on Windows")
class KeyStoreTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        self.file = base / "config.json"
        patch = mock.patch.object(settings, "CONFIG_FILE_PATH", self.file)
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, llm):
        self.file.write_text(json.dumps({"user": {"allowed_paths": [], "kept": 1}, "llm": llm}))

    def saved(self):
        return json.loads(self.file.read_text())["llm"]

    def test_plain_keys_are_encrypted_on_the_first_load(self):
        self.write({"provider": "openai", "api_key": FIRST, "keys": {"openai": FIRST, "groq": SECOND}})
        config = settings.load_config()
        text = self.file.read_text()
        self.assertNotIn(FIRST, text)
        self.assertNotIn(SECOND, text)
        self.assertEqual(json.loads(text)["user"]["kept"], 1)  # Nothing else is changed.
        for config in (config, settings.load_config()):
            self.assertEqual((config.llm_api_key, config.llm_keys), (FIRST, {"openai": FIRST, "groq": SECOND}))
        self.assertNotIn(FIRST, repr(config))

    def test_saved_keys_are_encrypted(self):
        self.write({})
        config = settings.load_config()
        config.set_api_key_for_provider("openai", FIRST)
        settings.save_config(config)
        self.assertNotIn(FIRST, self.file.read_text())
        self.assertEqual(config.llm_keys["openai"], FIRST)
        self.assertEqual(settings.load_config().llm_api_key, FIRST)

    def test_a_failed_write_keeps_the_old_file(self):
        self.write({"keys": {"openai": FIRST}})
        before = self.file.read_text()
        with mock.patch("config.saving.os.replace", side_effect=OSError("crash")):
            self.assertEqual(settings.load_config().llm_keys["openai"], FIRST)
        self.assertEqual(self.file.read_text(), before)
        self.assertEqual(os.listdir(self.file.parent), ["config.json"])

    def test_a_key_that_cannot_be_read_is_kept_until_replaced_or_removed(self):
        locked = key_store.PREFIX + "AAAA"
        self.write({"provider": "openai", "api_key": locked, "keys": {"openai": locked}})
        config = settings.load_config()
        self.assertEqual((config.llm_api_key, config.llm_keys, list(config.locked_keys)), ("", {}, ["openai"]))
        config.set_api_key_for_provider("openai", "")  # As when the provider is switched.
        settings.save_config(config)
        self.assertEqual(self.saved()["keys"]["openai"], locked)
        config.set_api_key_for_provider("openai", SECOND)
        settings.save_config(config)
        self.assertEqual(settings.load_config().llm_keys, {"openai": SECOND})
        self.write({"keys": {"openai": locked}})
        config = settings.load_config()
        config.remove_api_key("openai")
        settings.save_config(config)
        self.assertNotIn(locked, self.file.read_text())

    def test_keys_are_taken_out_of_messages(self):
        key_store.remember(FIRST)
        self.assertEqual(key_store.redact(f"bad key {FIRST}!"), "bad key [API key]!")


if __name__ == "__main__":
    unittest.main()
