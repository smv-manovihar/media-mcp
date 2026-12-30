import asyncio
import sys
import unittest
from pathlib import Path

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client.direct_images import ChatContext, DirectImages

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


if __name__ == "__main__":
    unittest.main()
