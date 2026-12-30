import base64
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import image_input
from components.chat import _format_message_for_agent, _parse_tool_output
from config.settings import Config


class DetectionTest(unittest.TestCase):
    def setUp(self):
        image_input._known.clear()

    def detect(self, provider, model, reply=None):
        config = Config(llm_provider=provider, llm_model=model, llm_keys={provider: "test"})
        response = mock.Mock(**{"json.return_value": reply})
        with mock.patch.object(image_input.requests, "get", return_value=response) as get, \
             mock.patch.object(image_input.requests, "post", return_value=response) as post:
            result = image_input.detect_image_support(config)
        self.url = (get.call_args or post.call_args or [[None]])[0][0]
        return result

    def test_openai_and_gemini(self):
        self.assertTrue(self.detect("openai", "gpt-4o"))
        self.assertTrue(self.detect("gemini", "gemini-2.5-flash"))
        self.assertFalse(self.detect("groq", "openai/gpt-oss-20b"))

    def test_anthropic(self):
        reply = {"capabilities": {"image_input": {"supported": True}}}
        self.assertTrue(self.detect("anthropic", "some-claude", reply))
        self.assertEqual(self.url, "https://api.anthropic.com/v1/models/some-claude")

    def test_openrouter(self):
        reply = {"data": [
            {"id": "sees", "architecture": {"input_modalities": ["text", "image"]}},
            {"id": "blind", "architecture": {"input_modalities": ["text"]}},
        ]}
        self.assertIs(self.detect("openrouter", "sees", reply), True)
        self.assertIs(self.detect("openrouter", "blind", reply), False)
        self.assertIsNone(self.detect("openrouter", "unlisted", reply))

    def test_ollama(self):
        self.assertIs(self.detect("ollama", "llava", {"capabilities": ["vision"]}), True)
        self.assertEqual(self.url, "http://localhost:11434/api/show")
        self.assertIs(self.detect("ollama", "llama3", {"capabilities": ["tools"]}), False)

    def test_unknown_models_get_no_images_unless_told_to(self):
        self.assertIsNone(self.detect("custom", "my-model"))
        config = Config(llm_provider="custom", llm_model="my-model")
        self.assertFalse(image_input.accepts_images(config))
        config.llm_image_input = "always"
        self.assertTrue(image_input.accepts_images(config))

    def test_the_setting_is_saved(self):
        config = Config(llm_image_input="never")
        self.assertEqual(Config.from_dict(config.to_dict()).llm_image_input, "never")
        self.assertEqual(Config.from_dict({}).llm_image_input, "auto")


class MessageTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def picture(self, name, mode="RGB", size=(3000, 1000)):
        path = self.base / name
        Image.new(mode, size, "red").save(path)
        return str(path)

    def test_images_are_added_to_the_message(self):
        photo, document = self.picture("a.png", "RGBA"), self.base / "b.txt"
        document.write_text("hi")
        message = {"role": "user", "content": "What is this?", "file_path": [photo, str(document)]}
        text, block = _format_message_for_agent(message, image_input.newest_images([message]))
        self.assertIn("What is this?", text["text"])
        self.assertIn(Path(photo).as_posix(), text["text"])
        with Image.open(io.BytesIO(base64.b64decode(block["base64"]))) as sent:
            self.assertEqual((sent.format, sent.size), ("JPEG", (1568, 523)))

    def test_the_users_messages_say_when_they_were_sent(self):
        message = {"role": "user", "content": "Hi", "timestamp": "December 30, 2026 10:45:54"}
        self.assertEqual(_format_message_for_agent(message), "[Sent December 30, 2026 10:45:54]\nHi")
        message["file_path"] = "report.pdf"
        text = _format_message_for_agent(message)
        self.assertTrue(text.startswith("[Sent December 30, 2026 10:45:54]\nHi\n"))
        self.assertIn("report.pdf", text)
        self.assertEqual(_format_message_for_agent({**message, "role": "assistant"}), "Hi")

    def test_paths_use_forward_slashes(self):
        message = {"role": "user", "content": "Hi", "file_path": [r"C:\new\a.txt", r"C:\b c.pdf"]}
        text = _format_message_for_agent(message)
        self.assertIn("- C:/new/a.txt\n  - C:/b c.pdf\n", text)
        self.assertNotIn("\\", text)

    def test_without_image_support_the_message_is_plain_text(self):
        message = {"role": "user", "content": "Hi", "file_path": self.picture("a.jpg")}
        self.assertIsInstance(_format_message_for_agent(message), str)

    def test_a_broken_image_does_not_stop_the_message(self):
        broken = self.base / "broken.jpg"
        broken.write_text("not an image")
        message = {"role": "user", "content": "Hi", "file_path": str(broken)}
        self.assertIsInstance(_format_message_for_agent(message, {str(broken)}), str)

    def test_only_the_newest_images_are_sent(self):
        photos = [self.picture(f"{i}.jpg", size=(4, 4)) for i in range(7)]
        messages = [{"role": "user", "file_path": p} for p in photos]
        self.assertEqual(image_input.newest_images(messages), set(photos[2:]))

    def test_a_failed_tool_call_is_shown_as_an_error(self):
        result = mock.Mock(content=[{"type": "text", "text": "It broke"}], status="error")
        self.assertEqual(_parse_tool_output(result), ("It broke", True))


if __name__ == "__main__":
    unittest.main()
