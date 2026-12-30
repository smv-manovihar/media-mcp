"""The whole chat goes to the model while it fits. Then the older part is summed up."""
import asyncio
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from langchain_core.exceptions import ContextOverflowError
from langchain_core.language_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import agent as agents
from client import chat_search, memory
from client.direct_images import ChatContext
from utils import chat_store, database


def settings(limit=8000, provider="ollama", model="small"):
    return SimpleNamespace(
        llm_provider=provider, llm_model=model, llm_base_url="", llm_context_length=limit, llm_context_limit=limit
    )


def new_chat(test):
    """A chat in a database of its own."""
    folder = Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, folder, ignore_errors=True)
    db = database.SQLiteDB(str(folder / "chats.sqlite"))
    test.addCleanup(db.close_thread_conn)
    patch = mock.patch.object(database, "db", db)
    patch.start()
    test.addCleanup(patch.stop)
    database._initialize_schema()
    return chat_store.create_session("Test")


class MemoryTest(unittest.TestCase):
    def setUp(self):
        self.chat = new_chat(self)
        self.addCleanup(memory._learned.clear)
        self.asked = []

    def say(self, count, letters=900, start=0):
        for number in range(start, start + count):
            role = "assistant" if number % 2 else "user"
            chat_store.add_message(self.chat, role, f"Message {number} " + "x" * letters)

    def fit(self, config=None, reply="The user likes foxes."):
        def invoke(prompt):
            self.asked.append(prompt)
            if isinstance(reply, Exception):
                raise reply
            return AIMessage(reply)

        async def ainvoke(prompt):
            return invoke(prompt)

        with mock.patch.object(memory, "get_llm_model", return_value=SimpleNamespace(ainvoke=ainvoke)):
            messages = chat_store.get_session_messages(self.chat)
            return asyncio.run(memory.fit(self.chat, messages, 1000, config or settings()))

    def test_all_of_a_long_chat_is_sent_when_it_fits(self):
        self.say(101)
        found = self.fit(settings(1_000_000))
        self.assertEqual((len(found.messages), found.note, self.asked), (101, "", []))

    def test_the_older_part_is_summed_up_once(self):
        self.say(41)
        first = self.fit()
        self.assertIn("The user likes foxes.", first.note)
        self.assertEqual(first.messages[0]["role"], "user")
        self.assertTrue(first.messages[-1]["content"].startswith("Message 40 "))
        self.assertIn("Message 0 ", self.asked[0])
        calls = len(self.asked)

        self.say(2, letters=10, start=41)  # The next question starts with the same messages.
        second = self.fit()
        self.assertEqual(len(self.asked), calls)
        self.assertEqual(second.messages[: len(first.messages)], first.messages)
        self.assertEqual(second.note, first.note)

    def test_the_next_summary_builds_on_the_last_one(self):
        self.say(41)
        self.fit()
        self.asked.clear()
        self.say(30, start=41)
        found = self.fit(reply="Foxes, and now owls too.")
        self.assertIn("The user likes foxes.", self.asked[0])
        self.assertNotIn("Message 0 ", "".join(self.asked))
        self.assertIn("owls", found.note)

    def test_no_message_is_lost_between_the_summary_and_the_rest(self):
        self.say(41)
        found = self.fit()
        read = "".join(self.asked)
        kept = "".join(m["content"] for m in found.messages)
        for number in range(41):
            self.assertEqual(f"Message {number} " in read, f"Message {number} " not in kept, number)

    def test_what_is_sent_fits(self):
        self.say(61, letters=2000)
        for limit in (4096, 8000, 32000):
            with self.subTest(limit):
                chat_store.set_summary(self.chat, "", "")
                found = self.fit(settings(limit))
                sent = found.note + "".join(m["content"] for m in found.messages)
                self.assertLess(memory.count_tokens([HumanMessage(sent)]), limit)
                self.assertTrue(all(len(prompt) / 3 < limit for prompt in self.asked))

    def test_the_chat_goes_on_when_the_summary_fails(self):
        self.say(41)
        found = self.fit(reply=RuntimeError("Rate limit exceeded"))
        self.assertLess(len(found.messages), 41)
        self.assertIn("search_chat", found.note)
        self.assertEqual(chat_store.get_summary(self.chat), ("", None))  # So it's tried again.

    def test_it_learns_that_a_model_reads_less(self):
        config = settings(128_000, provider="custom", model="unknown")
        self.assertEqual(memory.context_limit(config), 128_000)
        error = RuntimeError("Request too large for model `x` on tokens per minute (TPM): Limit 8000, Requested 9500")
        self.assertTrue(memory.is_too_long(error))
        memory.learn_limit(config, error)
        self.assertEqual(memory.context_limit(config), 8000)
        memory.learn_limit(config, ContextOverflowError("no"))
        self.assertLess(memory.context_limit(config), 8000)
        self.assertFalse(memory.is_too_long(RuntimeError("Rate limit reached for requests per minute")))

    def test_the_user_sets_the_limit_and_the_model_can_only_lower_it(self):
        gemini = {"provider": "gemini", "model": "gemini-flash-lite-latest"}
        self.assertEqual(memory.context_limit(settings(128_000, **gemini)), 128_000)
        self.assertEqual(memory.context_limit(settings(5_000_000, **gemini)), memory.model_limit(settings(**gemini)))
        self.assertEqual(memory.context_limit(settings(300_000, "custom", "unknown")), 300_000)
        self.assertEqual(memory.context_limit(settings(16384)), 16384)


class ToolResultsTest(unittest.TestCase):
    def test_old_results_go_first_and_huge_ones_are_cut(self):
        messages = [HumanMessage("Read them all")]
        for number in range(6):
            call = {"name": "read_file", "args": {}, "id": str(number)}
            messages += [AIMessage("", tool_calls=[call]), ToolMessage(f"{number}" * 9000, tool_call_id=str(number))]
        shortened = memory._shorten_results(list(messages), 5000)
        self.assertLessEqual(memory.count_tokens(shortened), 5000)
        results = [m.text for m in shortened if isinstance(m, ToolMessage)]
        self.assertEqual(results[0], memory._REMOVED)
        self.assertTrue(results[-1].startswith("5555"))
        self.assertEqual(memory._shorten_results(list(messages), 50_000), messages)


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.chat = new_chat(self)
        found = [{"name": "search_files", "args": {"name": "plan"}, "output": {"path": "D:/Trips/lisbon.pdf"}}]
        chat_store.add_message(self.chat, "user", "Where is my trip plan?")
        chat_store.add_message(self.chat, "assistant", "I found it.", tool_calls=found)
        chat_store.add_message(self.chat, "user", "y" * 9000 + " the code is 4471")
        chat_store.add_message(self.chat, "assistant", "Noted.")
        chat_store.add_message(self.chat, "user", "Which code and which lisbon file was it?")

    def search(self, chat=None, **args):
        runtime = SimpleNamespace(context=ChatContext(chat_id=self.chat if chat is None else chat))
        return chat_search.search_chat.func(runtime=runtime, **args)

    def test_it_finds_messages_and_tool_results_but_not_the_question(self):
        self.assertEqual([r["message"] for r in self.search(query="lisbon")["results"]], [2])
        self.assertIn("D:/Trips/lisbon.pdf", self.search(query="lisbon")["results"][0]["text"])
        self.assertIn("4471", self.search(query="the code")["results"][0]["text"])
        self.assertEqual(self.search(query="zebra")["results"], [])

    def test_it_reads_a_long_message_in_parts(self):
        first, last = self.search(message=3), self.search(message=3, part=2)
        self.assertEqual((first["parts"], last["part"]), (2, 2))
        self.assertIn("4471", last["text"])
        self.assertIn("error", self.search(message=99))

    def test_an_unsaved_chat(self):
        self.assertIn("error", self.search(chat="", query="code"))


class AgentTest(unittest.TestCase):
    def test_the_assistant_can_look_back(self):
        """Through the real agent, which has to hand the tool the chat it is about."""
        chat = new_chat(self)
        chat_store.add_message(chat, "user", "The door code is 4471")
        chat_store.add_message(chat, "assistant", "Noted.")
        chat_store.add_message(chat, "user", "What was the door code?")
        call = {"name": "search_chat", "args": {"query": "door code"}, "id": "1"}

        class Model(GenericFakeChatModel):
            def bind_tools(self, tools, **_):
                offered.extend(t.name for t in tools)
                return self

        offered = []
        model = Model(messages=iter([AIMessage("", tool_calls=[call]), AIMessage("4471")]))
        config = settings(limit=8000)
        with (
            mock.patch.object(agents, "load_config", return_value=config),
            mock.patch.object(agents, "get_llm_model", return_value=model),
            mock.patch.object(agents, "get_hub", return_value=mock.Mock(tools=lambda: [])),
        ):
            agent = agents.init_agent.__wrapped__()
        context = ChatContext.create("", [], chat_id=chat, limit=8000)
        reply = asyncio.run(agent.ainvoke({"messages": [("user", "What was the door code?")]}, context=context))
        self.assertIn("search_chat", offered)
        result = next(m for m in reply["messages"] if isinstance(m, ToolMessage))
        self.assertIn("4471", result.text)
        self.assertEqual(result.status, "success")


if __name__ == "__main__":
    unittest.main()
