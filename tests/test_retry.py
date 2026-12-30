import asyncio
import sys
import unittest
from pathlib import Path

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from components.chat import MAX_STEPS

QUESTION = {"role": "user", "content": "What is in the slides?"}
FAILED = {"role": "assistant", "content": "The model is overloaded", "failed": True, "model": "some-model"}


def page(messages):
    import streamlit as st
    from components import chat

    st.session_state.setdefault("messages", messages)
    st.session_state.setdefault("active_session_id", None)
    chat._answer = lambda *_: st.session_state.update(answered=True)
    welcome, place = st.empty(), st.container()
    with place:
        spot = chat.display_chat_history()
    chat.handle_user_input(object(), welcome, place, spot)


class RetryButtonTest(unittest.TestCase):
    def show(self, *messages):
        app = AppTest.from_function(page, args=(list(messages),), default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def test_it_is_in_the_failed_message(self):
        app = self.show(QUESTION, FAILED)
        self.assertEqual([len(m.button) for m in app.chat_message], [0, 1])
        # Straight after the error, before the line with the model.
        kinds = [e.type for e in app.chat_message[1] if e.type in ("markdown", "button", "caption")]
        self.assertEqual(kinds[-3:], ["markdown", "button", "caption"])

    def test_it_is_in_a_question_without_an_answer(self):
        self.assertEqual([len(m.button) for m in self.show(QUESTION).chat_message], [1])

    def test_it_is_only_for_the_last_message(self):
        app = self.show(QUESTION, FAILED, QUESTION, {"role": "assistant", "content": "Three slides"})
        self.assertEqual(len(app.button), 0)

    def test_scrolling_is_left_to_the_page(self):
        """Otherwise Streamlit scrolls as well, and pulls the user back down."""
        self.assertFalse(self.show(QUESTION).chat_input[0].proto.is_auto_positioned_at_bottom)

    def test_it_takes_the_error_away_and_answers_again(self):
        app = self.show(QUESTION, FAILED)
        app.button(key="retry_answer").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state.messages, [QUESTION])
        self.assertTrue(app.session_state.answered)


class ManyToolsTest(unittest.TestCase):
    def test_a_long_task_can_be_finished(self):
        """25 steps, the limit without MAX_STEPS, are over after 12 rounds."""

        class Model(GenericFakeChatModel):
            def bind_tools(self, tools, **_):
                return self

        def look(n: int) -> str:
            """Look."""
            return "nothing yet"

        rounds = 25
        calls = [AIMessage("", tool_calls=[{"name": "look", "args": {"n": n}, "id": str(n)}]) for n in range(rounds)]
        agent = create_agent(Model(messages=iter([*calls, AIMessage("Done")]), disable_streaming=True), [look])

        async def used():
            events = agent.astream_events(
                {"messages": [("user", "Go")]}, version="v2", config={"recursion_limit": MAX_STEPS}
            )
            return [e["name"] async for e in events if e["event"] == "on_tool_end"]

        self.assertEqual(len(asyncio.run(used())), rounds)


if __name__ == "__main__":
    unittest.main()
