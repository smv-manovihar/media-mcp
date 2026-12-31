"""How an answer asks the user something, and that nothing is changed without a yes."""
import asyncio
import shutil
import sys
import tempfile
import unittest
from contextlib import aclosing
from pathlib import Path
from unittest import mock

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import always, asking, permissions, runner
from client.asking import AskFirst, Asking, ask_user, read_answer
from client.direct_images import ChatContext
from client.runner import Run
from config.settings import Config
from servers import access
from tests.test_runner import Model
from utils import chat_store, database


def change(**more):
    return {
        "tool": "note", "title": "Move a.txt to Goa?", "action": "Move", "files": [], "count": 1, "place": None,
        "warnings": [], "permanent": False, "choices": ["once", "chat", "always", "no"], "group": "move", **more,
    }


def call(number, name="note", **args):
    return {"name": name, "args": args or {"text": f"text {number}"}, "id": f"call {number}"}


QUESTIONS = {"questions": [
    {"question": "Which one?", "options": ["Sunset", {"label": "Beach", "description": "By day"}]},
    {"question": "And what else?", "multiple": True, "options": [{"label": "Dates"}, {"label": "Places"}, {"label": "Sizes"}]},
]}


class AskingTest(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp()).resolve()
        self.folder = folder
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        db = database.SQLiteDB(str(folder / "chats.sqlite"))
        self.addCleanup(db.close_thread_conn)
        self.changes, self.outside = lambda *_: None, lambda *_: []
        self.hub = hub = mock.Mock(tools=lambda: [], only_looks=lambda _: False, is_builtin=lambda _: True, status=lambda _: None)
        self.config = Config()
        for patch in (
            mock.patch.object(always, "load_config", lambda: self.config),
            mock.patch.object(always, "update_config", lambda change: change(self.config)),
            mock.patch.object(database, "db", db),
            mock.patch.object(permissions, "describe", lambda *a: self.changes(*a)),
            mock.patch.object(permissions, "outside_paths", lambda *a: self.outside(*a)),
            mock.patch("client.agent.get_hub", lambda: hub),
            mock.patch.object(runner, "get_hub", lambda: hub),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        database._initialize_schema()
        self.chat = chat_store.create_session("Test")
        chat_store.add_message(self.chat, "user", "Do it")
        self.done, self.seen = [], []
        self.allowed = asking.Allowed()

    def run_it(self, *answers, reply=lambda ask: None, outside=None, here=True, tools=()):
        """Answer, giving each question what `reply` says. Returns the events."""
        async def note(text: str) -> str:
            """Write something down."""
            self.done.append(text)
            return "noted"

        class Watched(Model):
            def _stream(model, messages, *args, **kwargs):
                self.seen.append(messages)
                return super()._stream(messages, *args, **kwargs)

        agent = create_agent(
            Watched(messages=iter(answers)), [note, ask_user, *tools], middleware=[AskFirst()], context_schema=ChatContext
        )
        self.asking = Asking("answer", "message", self.allowed, here)
        question = chat_store.get_session_messages(self.chat)[:1]
        run = Run(agent, self.chat, question, asking=self.asking, outside=outside)

        async def go():
            events = []
            with access.answering("answer"):
                async with aclosing(run.events()) as stream:
                    async for event in stream:
                        events.append(event)
                        if event["type"] == "ask.started":
                            given = reply(event["ask"])
                            if given is None:
                                return events  # Stopped while it waits.
                            self.asking.give(event["ask"]["id"], given)
                return events

        return asyncio.run(asyncio.wait_for(go(), 20))

    def results(self):
        """What the model was told by the tools."""
        return [m.text for m in self.seen[-1] if isinstance(m, ToolMessage)]

    # --- Questions ---

    def test_the_assistant_gets_the_choice(self):
        events = self.run_it(
            AIMessage("Let me ask.", tool_calls=[call(1, "ask_user", **QUESTIONS)]), AIMessage("Good choice"),
            reply=lambda ask: {"answers": [{"chosen": [1]}, {"chosen": [2, 0], "other": " and the camera "}]},
        )
        ask = next(e["ask"] for e in events if e["type"] == "ask.started")
        self.assertEqual(ask["questions"][0]["options"][0], {"label": "Sunset", "description": "", "photo": None})
        told = self.results()[0]
        for words in ('"Beach"', '"Dates"', '"Sizes"', "and the camera"):
            self.assertIn(words, told)
        saved = chat_store.get_session_messages(self.chat)[-1]
        self.assertEqual(saved["content"], "Good choice")
        self.assertEqual(saved["asks"][0]["answer"]["answers"][0], {"chosen": ["Beach"], "other": ""})
        self.assertEqual([entry["type"] for entry in saved["timeline"]], ["text", "step", "ask"])
        self.assertIsNone(saved["tool_calls"][0]["seconds"])  # That was the user's time.

    def test_skipping_goes_on(self):
        self.run_it(AIMessage("", tool_calls=[call(1, "ask_user", **QUESTIONS)]), AIMessage("Fine"),
                    reply=lambda ask: {"skipped": True})
        self.assertIn("skipped", self.results()[0])

    def test_a_question_without_choices_goes_back_to_the_model(self):
        bad = {"questions": [{"question": "Which?", "options": ["One"]}]}
        events = self.run_it(AIMessage("", tool_calls=[call(1, "ask_user", **bad)]), AIMessage("Sorry"))
        self.assertNotIn("ask.started", [e["type"] for e in events])
        self.assertEqual(events[-1]["state"], "done")

    def test_photos_only_from_where_it_may_look(self):
        photo = self.folder / "a.jpg"
        photo.write_bytes(b"x")
        self.assertIsNone(asking._photo(str(photo)))
        with access.answering("a"):
            access.allow_answer("a", [self.folder])
            self.assertEqual(asking._photo(str(photo)), str(photo))
            (self.folder / "note.txt").write_text("x")
            for other in (None, "", str(self.folder / "note.txt"), str(self.folder / "missing.jpg"), "\0"):
                self.assertIsNone(asking._photo(other))

    def test_what_a_page_sends_is_checked(self):
        one = {"question": "?", "multiple": False, "options": [{"label": "A"}, {"label": "B"}]}
        ask = {"kind": "questions", "questions": [one, {**one, "multiple": True}]}
        good = {"answers": [{"chosen": [0]}, {"chosen": [1, 1, 0]}]}
        self.assertEqual(read_answer(ask, good)["answers"][1]["chosen"], ["A", "B"])
        for bad in (
            {}, {"answers": []}, {"answers": [{"chosen": [0]}]}, {"answers": "x"}, {"answers": [{}, {}]},
            {"answers": [{"chosen": [2]}, {}]}, {"answers": [{"chosen": [-1]}, {}]}, {"answers": [{"chosen": [True]}, {}]},
            {"answers": [{"chosen": ["A"]}, {}]}, {"answers": [{"chosen": [0, 1]}, {}]},
            {"answers": [{"chosen": [0], "other": "C"}, {}]}, {"answers": [{"chosen": {}, "other": 3}, None]},
        ):
            with self.subTest(bad), self.assertRaises(ValueError):
                read_answer(ask, bad)
        permanent = {"kind": "change", "choices": ["once", "no"]}
        for bad in ({}, {"choice": "chat"}, {"choice": ["once"]}, {"choice": None}):
            with self.subTest(bad), self.assertRaises(ValueError):
                read_answer(permanent, bad)

    # --- Changes ---

    def test_nothing_is_changed_without_a_yes(self):
        self.changes = lambda *_: change()
        events = self.run_it(AIMessage("", tool_calls=[call(1)]), AIMessage("Ok"),
                             reply=lambda ask: self.assertEqual(self.done, []) or {"choice": "once"})
        self.assertEqual(self.done, ["text 1"])
        self.assertLess([e["type"] for e in events].index("ask.ended"), [e["type"] for e in events].index("step.started"))

    def test_a_no_is_told_and_shown(self):
        self.changes = lambda *_: change()
        events = self.run_it(AIMessage("", tool_calls=[call(1)]), AIMessage("Ok"),
                             reply=lambda ask: {"choice": "no", "instead": "Copy it"})
        self.assertEqual(self.done, [])
        self.assertIn("Copy it", self.results()[0])
        self.assertEqual([e["state"] for e in events if e["type"] == "step.ended"], ["declined"])
        saved = chat_store.get_session_messages(self.chat)[-1]
        self.assertEqual(saved["tool_calls"][0]["status"], "declined")
        self.assertEqual(saved["asks"][0]["answer"], {"choice": "no", "instead": "Copy it"})

    def test_stopping_while_it_waits_changes_nothing(self):
        self.changes = lambda *_: change()
        self.run_it(AIMessage("", tool_calls=[call(1)]), reply=lambda ask: None)
        self.assertEqual(self.done, [])
        saved = chat_store.get_session_messages(self.chat)[-1]
        self.assertEqual(saved["asks"][0]["answer"], {"stopped": True})
        with self.assertRaises(LookupError):
            self.asking.give(saved["asks"][0]["id"], {"choice": "once"})

    def test_one_question_at_a_time_and_a_yes_for_the_chat_covers_the_rest(self):
        self.changes = lambda *_: change()
        asked = []
        self.run_it(AIMessage("", tool_calls=[call(1), call(2), call(3)]), AIMessage("Ok"),
                    reply=lambda ask: asked.append(ask) or {"choice": "chat"})
        self.assertEqual((len(asked), sorted(self.done)), (1, ["text 1", "text 2", "text 3"]))
        self.run_it(AIMessage("", tool_calls=[call(4)]), AIMessage("Ok"))  # Also in the next answer.
        self.assertIn("text 4", self.done)
        self.changes = lambda *_: change(permanent=True, choices=["once", "no"])
        self.run_it(AIMessage("", tool_calls=[call(5)]), AIMessage("Ok"), reply=lambda ask: {"choice": "no"})
        self.assertNotIn("text 5", self.done)

    def test_what_is_allowed_is_saved_with_the_chat_or_for_good(self):
        self.changes = lambda *_: change()
        self.allowed = asking.Allowed.in_chat(self.chat)
        self.run_it(AIMessage("", tool_calls=[call(1)]), AIMessage("Ok"), reply=lambda ask: {"choice": "chat"})
        self.assertEqual(asking.Allowed.in_chat(self.chat).kinds, {"move"})  # As after closing the app.
        self.assertEqual(asking.Allowed.in_chat(chat_store.create_session("Other")).kinds, set())

        self.allowed = asking.Allowed()  # Another chat.
        self.run_it(AIMessage("", tool_calls=[call(2)]), AIMessage("Ok"), reply=lambda ask: {"choice": "always"})
        self.assertEqual((self.config.always_allow, self.done), (["move"], ["text 1", "text 2"]))
        self.run_it(AIMessage("", tool_calls=[call(3)]), AIMessage("Ok"), reply=lambda ask: self.fail("Asked again"))
        self.changes = lambda *_: change(permanent=True, choices=["once", "no"])
        self.run_it(AIMessage("", tool_calls=[call(4)]), AIMessage("Ok"), reply=lambda ask: {"choice": "no"})
        self.assertNotIn("text 4", self.done)
        always.take_back("move")
        self.assertEqual(always.listed(), [])

    def test_modes(self):
        self.changes = lambda *_: change()
        asked = []
        reply = lambda ask: asked.append(ask) or {"choice": "no"}
        permanent = change(permanent=True, choices=["once", "no"])
        for mode, ask_first, what, asks, done in (
            ("", True, change(), 1, False), ("", False, change(), 0, True), ("go", True, change(), 0, True),
            ("ask", False, change(), 1, False), ("look", False, change(), 0, False), ("go", True, permanent, 1, False),
            ("auto", True, permanent, 0, True), ("deny", False, change(), 0, False), ("deny", False, permanent, 0, False),
        ):
            with self.subTest(mode=mode, ask_first=ask_first):
                self.config.ask_first, self.allowed, self.done = ask_first, asking.Allowed(mode=mode), []
                self.changes = lambda *_: what
                asked.clear()
                self.run_it(AIMessage("", tool_calls=[call(1)]), AIMessage("Ok"), reply=reply)
                self.assertEqual((len(asked), bool(self.done)), (asks, done))
        self.assertEqual(asking.Allowed.in_chat(self.chat).mode, "")

    def test_deny_by_default_does_only_what_was_allowed(self):
        nobody = lambda ask: self.fail("Asked")
        for kinds, always_allow, what, done in (
            ({"move"}, [], change(), True), (set(), ["move"], change(), True), ({"write"}, ["edit"], change(), False),
            ({"move"}, ["move"], change(permanent=True, choices=["once", "no"]), False),  # What can't be undone never is.
        ):
            with self.subTest(kinds=kinds, always_allow=always_allow):
                self.allowed, self.config.always_allow, self.done = asking.Allowed(mode="deny", kinds=kinds), always_allow, []
                self.changes = lambda *_: what
                self.run_it(AIMessage("", tool_calls=[call(1)]), AIMessage("Ok"), reply=nobody)
                self.assertEqual(bool(self.done), done)

    def test_going_ahead_is_only_for_files(self):
        self.changes, self.hub.is_builtin = lambda *_: change(group="calendar_create"), lambda _: False
        self.allowed = asking.Allowed(mode="go")
        asked = []
        self.run_it(AIMessage("", tool_calls=[call(1)]), AIMessage("Ok"), reply=lambda ask: asked.append(ask) or {"choice": "no"})
        self.assertEqual((len(asked), self.done), (1, []))

    def test_full_auto_is_for_every_tool_but_not_for_other_devices(self):
        self.changes, self.hub.is_builtin = lambda *_: change(group="calendar_create"), lambda _: False
        self.allowed = asking.Allowed(mode="auto")
        self.run_it(AIMessage("", tool_calls=[call(1)]), AIMessage("Ok"), reply=lambda ask: self.fail("Asked"))
        self.assertEqual(self.done, ["text 1"])
        away = asking.Asking("a", "", asking.Allowed(mode="auto"), here=False)
        self.assertFalse(away.never_asks)

    def test_something_else_drops_what_came_with_it(self):
        self.changes = lambda *_: change()
        asked = []
        self.run_it(AIMessage("", tool_calls=[call(1), call(2)]), AIMessage("Ok"),
                    reply=lambda ask: asked.append(ask) or {"choice": "no", "instead": "Wait"})
        self.assertEqual((len(asked), self.done, len(self.results())), (1, [], 2))

    def test_the_same_thing_is_not_asked_again_after_a_no(self):
        self.changes = lambda *_: change()
        asked = []
        self.run_it(AIMessage("", tool_calls=[call(1)]), AIMessage("", tool_calls=[call(1)]), AIMessage("Ok"),
                    reply=lambda ask: asked.append(ask) or {"choice": "no"})
        self.assertEqual((len(asked), self.done), (1, []))

    def test_a_yes_is_only_for_what_was_shown(self):
        now = [change()]
        self.changes = lambda *_: now[0]
        asked = []

        def reply(ask):
            asked.append(ask["permanent"])
            now[0] = change(permanent=True, choices=["once", "no"])  # A file with that name has turned up.
            return {"choice": "once" if len(asked) == 1 else "no"}

        self.run_it(AIMessage("", tool_calls=[call(1)]), AIMessage("Ok"), reply=reply)
        self.assertEqual((asked, self.done), ([False, True], []))

    # --- Files outside the allowed folders ---

    def test_reading_outside(self):
        note = self.folder / "note.txt"
        note.write_text("x")
        self.outside = lambda *_: [] if access.can_read(note) else [note]
        asked = []
        reply = lambda ask: asked.append(ask["kind"]) or {"choice": "once"}
        self.run_it(AIMessage("", tool_calls=[call(1)]), AIMessage("", tool_calls=[call(2)]), AIMessage("Ok"), reply=reply)
        self.assertEqual((asked, self.done), (["access"], ["text 1", "text 2"]))
        self.assertFalse(access.can_read(note))
        self.assertEqual((self.allowed.paths, self.allowed.once), (set(), {"message": {note}}))
        # Nobody at this computer: it isn't asked, and the tool says itself that it can't.
        self.run_it(AIMessage("", tool_calls=[call(3)]), AIMessage("Ok"), here=False, reply=reply)
        self.assertEqual(asked, ["access"])

    def test_files_that_the_question_names(self):
        photo = self.folder / "a.jpg"
        photo.write_bytes(b"x")
        for choice, files in (("no", None), ("chat", [str(photo)])):
            self.run_it(AIMessage("Ok"), outside=[photo], reply=lambda ask: {"choice": choice})
            self.assertEqual(chat_store.get_session_messages(self.chat)[0]["file_path"], files)
        self.assertEqual(self.allowed.paths, {photo})

    def test_whether_it_asks_to_read_is_a_choice_of_its_own(self):
        photo = self.folder / "a.jpg"
        photo.write_bytes(b"x")
        self.outside = lambda *_: [] if access.can_read(photo) else [photo]
        for mode, chosen, asks in (
            ("ask", None, True), ("go", None, True), ("look", None, True), ("deny", None, False), ("auto", None, False),
            *((mode, chosen, chosen) for mode in asking.MODES for chosen in (True, False)),
        ):
            for named in (True, False):  # In the message, or wanted by the assistant.
                with self.subTest(mode=mode, chosen=chosen, named=named):
                    self.allowed, asked = asking.Allowed(mode=mode, outside=chosen), []
                    calls = [] if named else [AIMessage("", tool_calls=[call(1)])]
                    self.run_it(*calls, AIMessage("Ok"), outside=[photo] if named else None,
                                reply=lambda ask: asked.append(ask["kind"]) or {"choice": "once"})
                    self.assertEqual(asked, ["access"] if asks else [])
                    self.assertEqual(self.allowed.once, {"message": {photo}} if asks else {})

    def test_a_yes_is_for_the_same_file_that_the_tool_gets(self):
        def remove(path: str) -> str:
            """Remove a file."""
            self.done.append(path)
            return "removed"

        asked = []
        self.changes = lambda name, args, *_: asked.append(args["path"]) or change()
        self.allowed = asking.Allowed(folder=str(self.folder))
        wants = AIMessage("", tool_calls=[{"name": "remove", "args": {"path": "sub/../a.txt"}, "id": "1"}])
        for builtin, path in ((True, (self.folder / "a.txt").as_posix()), (False, "sub/../a.txt")):  # Others have their own folders.
            asked.clear(), self.done.clear()
            self.hub.is_builtin = lambda _: builtin
            with mock.patch("client.working_folder.usable", lambda _: self.folder):
                self.run_it(wants, AIMessage("Ok"), reply=lambda _: {"choice": "once"}, tools=[remove])
            self.assertEqual((set(asked), self.done), ({path}, [path]))

    # --- Without someone to ask ---

    def test_without_anyone_to_ask_nothing_changes(self):
        offered = []

        class Tools(Model):
            def bind_tools(model, tools, **_):
                offered.append([t.name for t in tools])
                return model

        async def note(text: str) -> str:
            """Write something down."""
            self.done.append(text)
            return "noted"

        self.changes = lambda *_: self.fail("Nobody can answer that")
        model = Tools(messages=iter([AIMessage("", tool_calls=[call(1), call(2, "ask_user", **QUESTIONS)]), AIMessage("Ok")]))
        agent = create_agent(model, [note, ask_user], middleware=[AskFirst()], context_schema=ChatContext)
        result = asyncio.run(agent.ainvoke({"messages": [HumanMessage("Hi")]}, context=ChatContext()))
        self.assertIn("Ask in your answer", str(result["messages"]))
        self.assertIn("nobody who can say yes", str(result["messages"]))
        self.assertEqual((self.done, offered[-1]), ([], ["note"]))

    def test_who_gets_what_it_reads(self):
        config = Config(llm_provider="ollama")
        self.assertEqual(asking.sent_to(config), "")
        config.vision_enabled, config.vision_provider = True, "gemini"
        self.assertIn("G", asking.sent_to(config))
        config.vision_provider = "custom"  # Another computer of one's own is elsewhere too.
        config.set_address_for_provider("custom", "http://192.168.1.9:1234/v1")
        self.assertEqual(asking.sent_to(config), "192.168.1.9")
        config.vision_enabled, config.llm_base_url = False, "http://192.168.1.5:11434"
        self.assertEqual(asking.sent_to(config), "192.168.1.5")
        config.llm_provider, config.llm_base_url = "openai", "http://localhost:1234/v1"
        self.assertEqual(asking.sent_to(config), "")


if __name__ == "__main__":
    unittest.main()
