"""What was allowed for one answer can't be read by another, also through the real servers."""
import asyncio
import json
import shutil
import sys
import tempfile
import time
import unittest
import uuid
from contextlib import aclosing
from pathlib import Path
from unittest import mock

from langchain.agents import create_agent
from langchain_core.messages import AIMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client.asking import AskFirst, Asking
from client.direct_images import ChatContext
from client.mcp_hub import McpHub
from client.runner import Run
from config.mcp_servers import ServerConfig
from config.settings import Config
from servers import access, changes, host
from tests.test_runner import Model
from utils import file_index
from utils.folder_guard import make_guard


class AnswerAccessTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.note = self.base / "note.txt"
        self.note.write_text("private text")
        self.settings = config = self.base / "config.json"
        config.write_text(json.dumps({"allowed_paths": []}))
        for patch in (
            mock.patch.object(access, "_in_allowed_folder", make_guard(config)),
            mock.patch.object(host, "_bind", lambda _, bind=host._bind: bind(0)),  # Not the port of a running app.
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_each_answer_has_its_own(self):
        with access.answering("one"):
            access.allow_answer("one", [self.note])
            self.assertTrue(access.can_read(self.note))
            with access.answering("two"):
                self.assertFalse(access.can_read(self.note))
            self.assertTrue(access.can_read(self.note))
            with self.assertRaisesRegex(PermissionError, "not changing it"):
                access.safe_path(self.note)
        self.assertFalse(access.can_read(self.note))
        with access.answering("one"):  # It ended with the answer.
            self.assertFalse(access.can_read(self.note))

    def test_what_may_always_be_read_can_never_be_changed(self):
        with mock.patch.object(access, "load_config", lambda: Config(always_read=[self.note])):
            self.assertTrue(access.can_read(self.note))
            self.assertFalse(access.can_read(self.base / "other.txt"))
            with self.assertRaisesRegex(PermissionError, "not changing it"):
                access.safe_path(self.note)

    def test_the_servers_know_which_answer_a_call_is_for(self):
        hub = McpHub()
        self.addCleanup(hub.close)
        hub.sync([ServerConfig(id="files", enabled=True)])
        self.assertEqual(hub.status("files").error, "")
        read = next(tool for tool in hub.tools() if tool.name == "read_file")
        calls = []

        async def ask(answer, allowed):
            with access.answering(answer):
                if allowed:
                    access.allow_answer(answer, [self.note])
                with access.calling(f"call of {answer}"):
                    return str(await read.ainvoke({"path": str(self.note)}))

        async def both():
            return await asyncio.gather(ask("one", True), ask("two", False))

        real = access.safe_paths
        with mock.patch("servers.files.safe_paths", lambda *a, **k: calls.append(access.current_call()) or real(*a, **k)):
            one, two = asyncio.run(both())
        self.assertIn("private text", one)
        self.assertIn("Access denied", two)
        self.assertEqual(sorted(calls), ["call of one", "call of two"])

    def test_a_server_that_is_switched_off_is_not_used_any_more(self):
        hub = McpHub()
        self.addCleanup(hub.close)
        hub.sync([ServerConfig(id="files", enabled=True)])
        read = next(tool for tool in hub.tools() if tool.name == "read_file")
        hub.sync([ServerConfig(id="files", enabled=False)])
        self.assertIn("switched off", str(asyncio.run(read.ainvoke({"path": str(self.note)}))))

    # --- What the assistant does to files, with the real tools ---

    def answer(self, *calls, reply=lambda ask: {"choice": "chat"}, stop_when=None):
        """An answer that makes these calls all at once. Gives the events and the saved message."""
        self.settings.write_text(json.dumps({"allowed_paths": [str(self.base / "files")]}))
        hub = McpHub()
        self.addCleanup(hub.close)
        hub.sync([ServerConfig(id="files", enabled=True)])
        wanted = [{"name": name, "args": args, "id": f"call_{n}"} for n, (name, args) in enumerate(calls)]
        model = Model(messages=iter([AIMessage("", tool_calls=wanted), AIMessage("Done")]))
        name = uuid.uuid4().hex  # One that was stopped stays stopped.
        asking = Asking(name)
        config = Config(llm_provider="ollama", llm_model="pretend", llm_image_input="never")
        events = []

        async def go(run):
            async def follow():
                async with aclosing(run.events()) as stream:
                    async for event in stream:
                        events.append(event)
                        if event["type"] == "ask.started":
                            asking.give(event["ask"]["id"], reply(event["ask"]))

            task = asyncio.create_task(follow())
            while stop_when and not stop_when():
                await asyncio.sleep(0.01)
            if stop_when:
                task.cancel()
            await asyncio.wait([task], timeout=30)

        with (
            mock.patch("client.agent.get_hub", lambda: hub), mock.patch("client.runner.get_hub", lambda: hub),
            mock.patch("client.runner.load_config", lambda: config), mock.patch("client.runner.context_limit", lambda _: 90_000),
            mock.patch.object(file_index, "relocate"), mock.patch.object(changes, "known_hash", lambda _: None),
            access.answering(name),
        ):
            agent = create_agent(model, hub.tools(), middleware=[AskFirst()], context_schema=ChatContext)
            run = Run(agent, None, [{"role": "user", "content": "Do it"}], asking=asking)
            asyncio.run(go(run))
        return events, run.message

    def make(self, *names):
        for name in names:
            path = self.base / "files" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        return [str(self.base / "files" / name) for name in names]

    def files(self):
        return sorted(p.relative_to(self.base / "files").as_posix() for p in (self.base / "files").rglob("*") if p.is_file())

    def test_two_moves_at_once_never_lose_a_file(self):
        a, b, _ = self.make("a/1.jpg", "b/1.jpg", "out/x.txt")
        asked = []

        def reply(ask):
            asked.append(ask["permanent"])
            return {"choice": "no"} if ask["permanent"] else {"choice": "chat"}

        out = str(self.base / "files" / "out")
        self.answer(("move", {"src": a, "dest": out}), ("move", {"src": b, "dest": out}), reply=reply)
        self.assertEqual(asked, [False, True])  # The second one is looked at after the first is done.
        self.assertEqual(self.files(), ["b/1.jpg", "out/1.jpg", "out/x.txt"])

    def test_a_yes_does_not_count_for_what_came_later(self):
        (self.base / "files" / "old").mkdir(parents=True)
        titles = []

        def reply(ask):
            titles.append(ask["title"])
            if len(titles) == 1:
                self.make("old/new.jpg")
                return {"choice": "once"}
            return {"choice": "no"}

        self.answer(("delete", {"path": str(self.base / "files" / "old"), "recursive": True}), reply=reply)
        self.assertEqual((len(titles), self.files()), (2, ["old/new.jpg"]))

    def test_stopping_ends_the_work_and_keeps_a_record_of_it(self):
        sources = self.make(*(f"in/{n}.txt" for n in range(12)))
        self.make("out/x.txt")
        real, moved = shutil.move, []

        def slow(src, dest):
            time.sleep(0.15)
            moved.append(src)
            return real(src, dest)

        with mock.patch("servers.files.shutil.move", slow):
            _, message = self.answer(
                ("move", {"src": sources, "dest": str(self.base / "files" / "out")}), stop_when=lambda: len(moved) >= 2,
            )
            done = len(moved)
            time.sleep(0.6)
        self.assertEqual(len(moved), done)
        self.assertTrue(2 <= done <= 4, done)
        self.assertEqual(len(message["tool_calls"][0]["changes"]), done)
        self.assertEqual(message["tool_calls"][0]["status"], "stopped")


if __name__ == "__main__":
    unittest.main()
