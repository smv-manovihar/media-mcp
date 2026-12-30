import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import direct_images, image_input
from client.direct_images import ChatContext, DirectImages, OpenedPhotos
from client.resume import Steps
from servers.access import allow_reading

PHOTO = str(Path("uploads/cat.jpg").resolve())
OTHER = str(Path("uploads/dog.jpg").resolve())


def wants(name, path):
    return AIMessage("", tool_calls=[{"name": name, "args": {"path": path}, "id": "1"}])


class Model(GenericFakeChatModel):
    """Plays back answers and notes which tools each request offered."""

    offered: list = []

    def bind_tools(self, tools, **kwargs):
        self.offered.append({t.name for t in tools})
        return self


class DirectImagesTest(unittest.TestCase):
    def ask(self, *answers, text="Who's this?", images=(PHOTO,)):
        self.inspected = []

        @tool
        async def inspect_image(path: str) -> str:
            """Describe a photo."""
            self.inspected.append(path)
            return "a photo"

        @tool
        async def search_photos(path: str) -> str:
            """Find photos."""
            return OTHER

        model = Model(messages=iter([*answers, AIMessage("done")]), offered=[])
        agent = create_agent(model, [inspect_image, search_photos],
                             middleware=[DirectImages()], context_schema=ChatContext)
        result = asyncio.run(agent.ainvoke({"messages": [("user", text)]},
                                           context=ChatContext.create(text, images)))
        self.offered = ["inspect_image" in names for names in model.offered]
        return result["messages"]

    def test_it_is_not_offered_when_the_model_has_the_photo(self):
        self.ask()
        self.assertEqual(self.offered, [False])

    def test_it_is_offered_when_no_photo_was_sent(self):
        self.ask(images=())
        self.assertEqual(self.offered, [True])

    def test_it_is_offered_when_the_user_names_another_photo(self):
        self.ask(text="Compare it with dog.jpg")
        self.assertEqual(self.offered, [True])
        self.ask(text="What is in cat.jpg?")
        self.assertEqual(self.offered, [False])

    def test_photos_found_by_another_tool_can_be_inspected(self):
        self.ask(wants("search_photos", "x"), wants("inspect_image", OTHER))
        self.assertEqual(self.offered, [False, True, True])
        self.assertEqual(self.inspected, [OTHER])

    def test_the_photo_is_recognised_with_forward_slashes(self):
        self.ask(wants("inspect_image", Path(PHOTO).as_posix()))
        self.assertEqual(self.inspected, [])

    def test_calling_it_on_a_photo_the_model_has_is_stopped(self):
        messages = self.ask(wants("inspect_image", PHOTO))
        self.assertEqual(self.inspected, [])
        self.assertIn("already in the conversation", messages[-2].text)


class OpenedPhotosTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.photos = []
        for name in ("red", "green", "blue"):
            path = Path(folder.name).resolve() / f"{name}.png"
            Image.new("RGB", (40, 30), name).save(path)
            self.photos.append(path.as_posix())

    def ask(self, *answers, photos=5, allowed=True):
        self.described, self.sent = [], []
        described, sent = self.described, self.sent

        @tool
        async def inspect_image(path: str, question: str = "") -> str:
            """Describe a photo."""
            described.append(path)
            return "a description"

        class Seeing(Model):
            def _generate(self, messages, *args, **kwargs):
                sent.append(messages)
                return super()._generate(messages, *args, **kwargs)

        model = Seeing(messages=iter([*answers, AIMessage("done")]), offered=[])
        agent = create_agent(model, [inspect_image], middleware=[OpenedPhotos()], context_schema=ChatContext)
        with allow_reading(self.photos if allowed else []):
            return asyncio.run(agent.ainvoke({"messages": [("user", "Look")]}, context=ChatContext(photos=photos)))["messages"]

    def images(self, request):
        return [b for m in request if isinstance(m, HumanMessage) and isinstance(m.content, list)
                for b in m.content if b["type"] == "image"]

    def test_a_model_that_sees_gets_the_photo_itself(self):
        messages = self.ask(wants("inspect_image", self.photos[0]))
        self.assertEqual(self.described, [])
        self.assertEqual([m.type for m in self.sent[1]], ["human", "ai", "tool", "human"])
        self.assertEqual(len(self.images(self.sent[1])), 1)
        self.assertEqual([m.type for m in messages], ["human", "ai", "tool", "ai"])  # It isn't saved.
        self.assertNotIn("base64", str(messages))

    def test_others_get_the_description(self):
        self.ask(wants("inspect_image", self.photos[0]), photos=0)
        self.assertEqual(self.described, [self.photos[0]])
        self.assertEqual(self.images(self.sent[1]), [])

    def test_the_real_tool_answers_for_photos_that_are_not_allowed_or_missing(self):
        self.ask(wants("inspect_image", self.photos[0]), allowed=False)
        self.assertEqual(self.described, [self.photos[0]])
        self.ask(wants("inspect_image", self.photos[0] + "x"))
        self.assertEqual(self.described, [self.photos[0] + "x"])
        self.assertEqual(self.images(self.sent[1]), [])

    def test_only_the_newest_ones_are_shown(self):
        calls = [{"name": "inspect_image", "args": {"path": p}, "id": str(i)} for i, p in enumerate(self.photos)]
        self.ask(AIMessage("", tool_calls=calls), photos=2)
        self.assertEqual([m.type for m in self.sent[1]], ["human", "ai", "tool", "tool", "tool", "human"])
        texts = [b["text"] for b in self.sent[1][-1].content if b["type"] == "text"]
        self.assertEqual(len(self.images(self.sent[1])), 2)
        self.assertIn("red.png (no longer shown", texts[1])

    def test_a_retry_does_not_save_the_photo(self):
        messages = self.ask(wants("inspect_image", self.photos[0]))
        shown = direct_images._with_photos(messages[:3], 5)
        steps = Steps(1, [])
        steps.follow({"event": "on_chat_model_start", "data": {"input": {"messages": [shown]}}})
        self.assertEqual([type(m) for m in steps.finished()], [AIMessage, ToolMessage])

    def test_when_photos_may_be_sent(self):
        def most(limit=1_000_000, attached=0, sees=True, **changes):
            config = SimpleNamespace(**{"vision_enabled": True, "vision_provider": "gemini", "llm_provider": "gemini", **changes})
            with mock.patch.object(image_input, "accepts_images", return_value=sees):
                return image_input.most_opened(config, attached, limit)

        self.assertEqual(most(), image_input.MAX_OPENED)
        self.assertEqual(most(vision_enabled=False), 0)
        self.assertEqual(most(vision_provider="ollama"), 0)  # Chosen to keep photos on this computer.
        self.assertEqual(most(sees=False), 0)
        self.assertEqual(most(limit=16384), 2)
        self.assertEqual(most(vision_provider="", llm_provider="groq", attached=5), 0)


if __name__ == "__main__":
    unittest.main()
