"""The Streamlit app changes nothing without a yes: it pauses the answer, asks, and goes on."""
import asyncio
import sys
import unittest
from contextlib import aclosing
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import always, asking, runner
from client.asking import AskFirst, Allowed, PageAsking, ask_user, continue_after
from client.direct_images import ChatContext
from client.runner import Run
from components import chat as chat_page
from config.settings import Config
from servers import access, files
from tests.test_permissions import Folders
from tests.test_runner import Model
from utils import chat_store, database


@tool("delete")
def delete(path: str, recursive: bool = False) -> str:
    """Delete."""
    return str(files.delete(path, recursive))


@tool("move")
def move(src: str, dest: str) -> str:
    """Move."""
    return str(files.move(src, dest))


@tool("write_file")
def write_file(path: str, content: str, overwrite: bool = False) -> str:
    """Write."""
    return str(files.write_file(path, content, overwrite=overwrite))


@tool("list_directory")
def list_directory(path: str) -> str:
    """List."""
    return str(files.list_directory(path))


TOOLS = [delete, move, write_file, list_directory, ask_user]


def call(number, name, **args):
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"call {number}"}])


def calls(*several):
    return AIMessage("", tool_calls=[call_.tool_calls[0] for call_ in several])


class Watched(Model):
    seen: List[Any] = []
    offered: List[str] = []

    def bind_tools(self, tools, **kwargs):
        self.offered.extend(getattr(t, "name", "") for t in tools)
        return super().bind_tools(tools, **kwargs)

    def _stream(self, messages, *args, **kwargs):
        self.seen.append(messages)
        return super()._stream(messages, *args, **kwargs)


class PageFolders(Folders):
    def setUp(self):
        super().setUp()
        self.config = Config()
        hub = mock.Mock(
            tools=lambda: [], status=lambda _: None, only_looks=lambda name: name == "list_directory",
            is_builtin=lambda _: True,
        )
        for patch in (
            mock.patch.object(always, "load_config", lambda: self.config),
            mock.patch("client.agent.get_hub", lambda: hub),
            mock.patch.object(runner, "get_hub", lambda: hub),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.chat = chat_store.create_session("Test")
        chat_store.add_message(self.chat, "user", "Do it")
        self.a, self.b = self.make("a.txt", "b.txt")

    def agent(self, *answers):
        self.model = Watched(messages=iter(answers))
        return create_agent(self.model, TOOLS, middleware=[AskFirst()], context_schema=ChatContext)


class PageAskingTest(PageFolders):
    def answer(self, agent, resume=None, waited=None, agreed=False):
        if waited:
            resume = continue_after(resume, waited, agreed)
        page = PageAsking("answer", "message", self.allowed, True, waited, agreed)
        messages = [m for m in chat_store.get_session_messages(self.chat) if not m["failed"]][:1]
        run = Run(agent, self.chat, messages, resume, asking=page)

        async def go():
            with access.answering("answer"):
                async with aclosing(run.events()) as events:
                    async for _ in events:
                        pass

        asyncio.run(asyncio.wait_for(go(), 30))
        return run

    def setUp(self):
        super().setUp()
        self.allowed = Allowed()

    def go_on(self, agent, run, agreed=True):
        return self.answer(agent, run.message, run.waits, agreed)

    def told(self):
        return [m.text for m in self.model.seen[-1] if isinstance(m, ToolMessage)]

    def test_a_delete_waits_and_then_removes_only_that(self):
        agent = self.agent(call(1, "delete", path=self.a), call(2, "delete", path=self.a), AIMessage("Done"))
        run = self.answer(agent)
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])
        self.assertIn("a.txt", run.waits.change["title"])
        self.assertTrue(run.message["failed"])
        self.assertNotIn("ask_user", self.model.offered)
        run = self.go_on(agent, run)
        self.assertEqual(sorted(self.files()), ["b.txt"])
        self.assertEqual((run.waits, run.message["failed"]), (None, False))
        self.assertEqual(len(chat_store.get_session_messages(self.chat)), 2)

    def test_no_tells_the_model_and_the_same_call_is_not_asked_again(self):
        agent = self.agent(call(1, "delete", path=self.a), call(2, "delete", path=self.a), AIMessage("Fine"))
        run = self.go_on(agent, self.answer(agent), agreed=False)
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])
        self.assertIsNone(run.waits)
        self.assertEqual([("said no" in words) for words in self.told()], [True, True])

    def test_other_arguments_ask_again(self):
        agent = self.agent(call(1, "delete", path=self.a), call(2, "delete", path=self.b))
        run = self.go_on(agent, self.answer(agent))
        self.assertIn("b.txt", run.waits.change["title"])
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])

    def test_a_target_that_changed_meanwhile_asks_again(self):
        folder = self.make("Goa/")[0]
        agent = self.agent(call(1, "move", src=self.a, dest=folder), call(2, "move", src=self.a, dest=folder))
        run = self.answer(agent)
        first = run.waits.change
        Path(folder).rmdir()
        Path(folder).write_text("now a file that the move would replace")
        run = self.go_on(agent, run)
        self.assertNotEqual(run.waits.change, first)
        self.assertEqual(Path(folder).read_text(), "now a file that the move would replace")
        self.assertTrue(Path(self.a).exists())

    def test_each_of_two_changes_needs_its_own_yes(self):
        both = calls(call(1, "delete", path=self.a), call(2, "delete", path=self.b))
        again = calls(call(3, "delete", path=self.a), call(4, "delete", path=self.b))
        agent = self.agent(both, again, call(5, "delete", path=self.b), AIMessage("Done"))
        run = self.answer(agent)
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])
        run = self.go_on(agent, run)
        self.assertEqual(sorted(self.files()), ["b.txt"])
        run = self.go_on(agent, run)
        self.assertEqual(sorted(self.files()), [])
        self.assertIsNone(run.waits)

    def test_overwriting_waits(self):
        write = dict(path=self.a, content="new", overwrite=True)
        agent = self.agent(call(1, "write_file", **write), call(2, "write_file", **write), AIMessage("Done"))
        run = self.answer(agent)
        self.assertEqual(Path(self.a).read_text(), "a.txt")
        self.assertTrue(run.waits.change["diff"]["rows"])
        self.go_on(agent, run)
        self.assertEqual(Path(self.a).read_text(), "new")

    def test_a_lost_card_leaves_it_undone_and_a_retry_asks_again(self):
        agent = self.agent(call(1, "delete", path=self.a), call(2, "delete", path=self.a))
        run = self.answer(agent)
        saved = chat_store.get_session_messages(self.chat)[-1]
        self.assertTrue(saved["failed"])
        run = self.answer(agent, {**saved, "steps": continue_after(saved, run.waits, None)["steps"]})
        self.assertIsNotNone(run.waits)
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])

    def test_reading_does_not_ask(self):
        run = self.answer(self.agent(call(1, "list_directory", path=str(self.base)), AIMessage("Two")))
        self.assertIsNone(run.waits)
        self.assertIn("a.txt", self.told()[0])

    def test_the_saved_mode_of_a_chat_counts(self):
        for mode, words in (("look", "only look"), ("deny", "allowed before")):
            with self.subTest(mode):
                self.allowed = Allowed(mode=mode)
                run = self.answer(self.agent(call(1, "delete", path=self.a), AIMessage("No")))
                self.assertIsNone(run.waits)
                self.assertIn(words, self.told()[0])
                self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])

    def test_without_anyone_to_ask_nothing_is_changed(self):
        agent = self.agent(call(1, "delete", path=self.a), call(2, "list_directory", path=str(self.base)), AIMessage("No"))
        messages = chat_store.get_session_messages(self.chat)[:1]

        async def go():
            async with aclosing(Run(agent, None, messages).events()) as events:
                async for _ in events:
                    pass

        asyncio.run(go())
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])
        self.assertIn("nobody who can say yes", self.told()[0])
        self.assertIn("a.txt", self.told()[1])


def page():
    import streamlit as st

    from components import chat

    chat.choose_chat()
    with st.container():
        retry_spot = chat.display_chat_history() if st.session_state.messages else None
    chat.handle_user_input(st.session_state.agent, st.empty(), st.container(), retry_spot)


class StreamlitTest(PageFolders):
    """The real page functions, with a pretend model."""

    def setUp(self):
        super().setUp()
        for patch in (
            mock.patch.object(chat_page, "name_new_chat", lambda _: False),
            mock.patch.object(chat_page, "read_session_param", lambda: self.chat),
            mock.patch.object(chat_page, "sync_session_url", lambda _: None),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        with database.db.cursor() as cur:
            cur.execute("DELETE FROM chat_messages")

    def open(self, *answers):
        app = AppTest.from_function(page, default_timeout=60)
        app.session_state["agent"] = self.agent(*answers)
        app.run()
        app.chat_input[0].set_value("Delete a.txt").run()
        self.assertFalse(app.exception)
        return app

    def keys(self, app):
        return [button.key for button in app.button]

    def test_do_it(self):
        app = self.open(call(1, "delete", path=self.a), call(2, "delete", path=self.a), AIMessage("Done"))
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])
        self.assertIn("change_yes", self.keys(app))
        app.run()  # Such as after a click somewhere else.
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])
        app.button(key="change_yes").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(sorted(self.files()), ["b.txt"])
        self.assertNotIn("change_yes", self.keys(app))

    def test_no(self):
        app = self.open(call(1, "delete", path=self.a), AIMessage("Fine"))
        app.button(key="change_no").click().run()
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])
        self.assertNotIn("change_yes", self.keys(app))
        self.assertEqual(chat_store.get_session_messages(self.chat)[-1]["content"], "Fine")

    def test_a_reload_loses_the_card_and_changes_nothing(self):
        self.open(call(1, "delete", path=self.a))
        app = AppTest.from_function(page, default_timeout=60)
        app.session_state["agent"] = self.agent(call(2, "delete", path=self.a))
        app.run()
        self.assertNotIn("change_yes", self.keys(app))
        app.button(key="retry_answer").click().run()
        self.assertIn("change_yes", self.keys(app))  # Asked again.
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])


if __name__ == "__main__":
    unittest.main()
