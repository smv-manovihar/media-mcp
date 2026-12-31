"""The agent loop on its own: what it tells while it answers, and what it saves."""
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import aclosing
from pathlib import Path
from unittest import mock

from langchain.agents import create_agent
from langchain_core.exceptions import ContextOverflowError
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import memory, runner
from client.runner import STOPPED, Run
from utils import chat_store, database

ROOT = Path(__file__).resolve().parents[1]
CALL = {"name": "note", "args": {"text": "hi"}, "id": "1"}


class Model(GenericFakeChatModel):
    """Gives its answers in turn, a few letters at a time, or fails."""

    def bind_tools(self, tools, **_):
        return self

    def _stream(self, messages, *args, **kwargs):
        answer = next(self.messages)
        if isinstance(answer, Exception):
            raise answer
        for start in range(0, len(answer.content), 5):
            yield ChatGenerationChunk(message=AIMessageChunk(answer.content[start:start + 5]))
        calls = [{**c, "args": json.dumps(c["args"]), "index": i} for i, c in enumerate(answer.tool_calls)]
        if calls:
            yield ChatGenerationChunk(message=AIMessageChunk("", tool_call_chunks=calls))


class RunnerTest(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        db = database.SQLiteDB(str(folder / "chats.sqlite"))
        self.addCleanup(db.close_thread_conn)
        patch = mock.patch.object(database, "db", db)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(memory._learned.clear)
        database._initialize_schema()
        self.chat = chat_store.create_session("Test")
        self.ask("Write hi")
        self.waits = None  # Set to an event that is never set, the tool doesn't end.

    def ask(self, text):
        chat_store.add_message(self.chat, "user", text)

    def messages(self):
        return chat_store.get_session_messages(self.chat)

    def run_of(self, *answers, resume=None):
        async def note(text: str) -> str:
            """Write something down."""
            if self.waits:
                await self.waits.wait()
            return f"wrote {text}"

        messages = [m for m in self.messages() if not m["failed"]]
        return Run(create_agent(Model(messages=iter(answers)), [note]), self.chat, messages, resume)

    def events(self, run):
        async def all_of_them():
            return [event async for event in run.events()]

        return asyncio.run(all_of_them())

    def test_it_tells_what_happens_in_order(self):
        run = self.run_of(AIMessage("I'll do it", tool_calls=[CALL]), AIMessage("It is written"))
        events = self.events(run)
        json.dumps(events)  # The page gets them as JSON.

        kinds = [e["type"] for e in events]
        self.assertEqual([k for i, k in enumerate(kinds) if k != "text.delta" or kinds[i - 1] != k], [
            "run.started", "turn.started", "text.delta", "turn.ended", "step.started", "step.ended",
            "turn.started", "text.delta", "turn.ended", "run.ended",
        ])
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "text.delta" and e["turn"] == 0), "I'll do it")
        self.assertEqual(
            [(e["turn"], e["kind"], e["text"]) for e in events if e["type"] == "turn.ended"],
            [(0, "narration", "I'll do it"), (1, "answer", "It is written")],
        )
        started, ended = (next(e for e in events if e["type"] == f"step.{when}") for when in ("started", "ended"))
        self.assertEqual((started["title"], started["input"], started["kind"]), ("Note", {"text": "hi"}, "change"))
        self.assertEqual((ended["id"], ended["state"], ended["output"]), (started["id"], "success", "wrote hi"))

        saved = self.messages()[-1]
        self.assertEqual((saved["content"], saved["monologue"], saved["failed"]), ("It is written", "I'll do it", False))
        self.assertEqual((events[-1]["state"], events[-1]["message"]["id"]), ("done", saved["id"]))

    def test_which_tools_only_look(self):
        for only_looks, kind in ((True, "look"), (False, "change")):
            hub = mock.Mock(tools=lambda: [], status=lambda _: None, only_looks=lambda _: only_looks)
            with mock.patch.object(runner, "get_hub", return_value=hub):
                events = self.events(self.run_of(AIMessage("", tool_calls=[CALL]), AIMessage("Done")))
            self.assertEqual(next(e["kind"] for e in events if e["type"] == "step.started"), kind)

    def stopped(self, how):
        """Stop once the tool runs, and give back what was saved."""
        run = self.run_of(AIMessage("I'll do it", tool_calls=[CALL]))

        async def go():
            self.waits = asyncio.Event()
            running = asyncio.Event()

            async def follow():
                async with aclosing(run.events()) as events:
                    async for event in events:
                        if event["type"] == "step.started":
                            running.set()
                            if how == "close":
                                return

            task = asyncio.create_task(follow())
            await asyncio.wait_for(running.wait(), 10)
            if how == "cancel":
                await asyncio.sleep(0.05)
                task.cancel()
            await asyncio.wait_for(asyncio.wait([task]), 10)

        asyncio.run(go())
        self.assertEqual(run.message["id"], self.messages()[-1]["id"])
        return self.messages()[-1]

    def test_stopping_saves_what_there_is(self):
        for how in ("close", "cancel"):
            with self.subTest(how):
                saved = self.stopped(how)
                self.assertEqual((saved["content"], saved["monologue"], saved["failed"]), (STOPPED, "I'll do it", False))
                self.assertEqual([c["status"] for c in saved["tool_calls"]], ["stopped"])

    def test_stopping_keeps_the_text_that_was_there(self):
        run = self.run_of(AIMessage("Hello there, how are you?"))

        async def go():
            async with aclosing(run.events()) as events:
                async for event in events:
                    if event.get("text") == " ther":
                        return

        asyncio.run(go())
        self.assertEqual(self.messages()[-1]["content"], f"Hello ther\n\n{STOPPED}")

    def test_going_on_from_a_failed_answer(self):
        self.events(self.run_of(AIMessage("First", tool_calls=[CALL]), RuntimeError("503 overloaded")))
        failed = self.messages()[-1]
        self.assertTrue(failed["failed"] and failed["steps"])

        # Also when it fails before it gets anywhere, no steps are lost.
        with mock.patch.object(runner, "load_config", side_effect=OSError("disk")):
            events = self.events(self.run_of(resume=failed))
        self.assertEqual(events[-1]["state"], "failed")
        again = self.messages()[-1]
        self.assertEqual((len(self.messages()), again["steps"]), (2, failed["steps"]))

        events = self.events(self.run_of(AIMessage("Now it's done"), resume=again))
        self.assertEqual([s["name"] for s in events[0]["steps"]], ["note"])
        last = self.messages()[-1]
        self.assertEqual((len(self.messages()), last["content"], len(last["tool_calls"])), (2, "Now it's done", 1))

    def test_text_from_before_a_new_try_is_dropped(self):
        class Agent:
            tries = 0

            async def astream_events(self, *_, **__):
                self.tries += 1
                yield {"event": "on_chat_model_stream", "data": {"chunk": AIMessageChunk("Once")}}
                if self.tries == 1:
                    raise ContextOverflowError("too long")
                yield {"event": "on_chat_model_end", "data": {}}

        events = self.events(Run(Agent(), self.chat, self.messages()))
        self.assertEqual([e["kind"] for e in events if e["type"] == "turn.ended"], ["dropped", "answer"])
        self.assertEqual(self.messages()[-1]["content"], "Once")

    def test_summing_up_is_told(self):
        for n in range(8):
            chat_store.add_message(self.chat, "assistant" if n % 2 else "user", f"{n} " + "word " * 900)
        self.ask("Go on")
        config = mock.Mock(
            llm_provider="ollama", llm_model="small", llm_base_url="", llm_context_length=6000,
            llm_custom_instructions="",
        )
        for works in (False, True):
            with (
                mock.patch.object(runner, "load_config", return_value=config),
                mock.patch.object(memory, "_sum_up", mock.AsyncMock(
                    return_value="They talked.", side_effect=None if works else OSError("no model")
                )),
            ):
                run = self.run_of(AIMessage("Fine"))
                run._messages = run._messages[:10]  # Without the answer of the first time.
                events = self.events(run)
            self.assertEqual([e["type"] for e in events[:4]], ["run.started", "memory.started", "memory.ended", "turn.started"])
            told = events[2]
            self.assertEqual(told["ok"], works)
            if works:
                self.assertEqual(told["summary"], "They talked.")
                self.assertEqual(run._messages[told["count"] - 1]["id"], told["until"])
            else:
                self.assertEqual((told["until"], told["count"]), (None, 0))

    def test_it_works_without_streamlit(self):
        check = "import sys; sys.modules['streamlit'] = None; import client.runner, client.segments, client.chat_names"
        done = subprocess.run([sys.executable, "-c", check], cwd=ROOT, capture_output=True, text=True, timeout=90)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
