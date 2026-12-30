"""Providers reuse the part of a request that is the same as in an earlier one."""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

from langchain_anthropic import ChatAnthropic
from langchain_core.tools import tool
from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import agent
from components.chat import RECENT_MESSAGES, _recent_messages


def two_questions(sent):
    import datetime
    from unittest import mock

    import streamlit as st
    from components import chat
    from langchain_core.messages import AIMessageChunk

    class Agent:
        async def astream_events(self, request, **_):
            sent.append([(m.type, m.content) for m in request["messages"]])
            yield {"event": "on_chat_model_stream", "data": {"chunk": AIMessageChunk("Answer")}}
            yield {"event": "on_chat_model_end", "data": {}}

    st.session_state.active_session_id = None  # So nothing is saved.
    st.session_state.messages = []
    for minute in (15, 47):
        now = datetime.datetime(2026, 12, 30, 12, minute)
        clock = mock.Mock(datetime=mock.Mock(now=lambda: now))
        with mock.patch.object(chat, "datetime", clock):
            st.session_state.messages.append(
                {"role": "user", "content": "Question", "timestamp": now.strftime("%B %d, %Y %H:%M:%S")}
            )
            chat._process_agent_response(Agent())


class SameStartTest(unittest.TestCase):
    def test_the_next_question_only_adds_to_the_request(self):
        sent = []
        app = AppTest.from_function(two_questions, args=(sent,), default_timeout=60).run()
        self.assertFalse(app.exception)
        first, second = sent
        self.assertEqual([kind for kind, _ in second], ["system", "human", "ai", "human"])
        self.assertEqual(second[: len(first)], first)
        self.assertIn("Wednesday, December 30, 2026", first[0][1])
        self.assertIn("12:47", second[-1][1])

    def test_a_long_chat_keeps_its_start_for_a_few_questions(self):
        questions = range(1, 100, 2)  # The last message is always the new question.
        starts = []
        for count in questions:
            recent = _recent_messages(list(range(count)))
            self.assertEqual(recent[-1], count - 1)
            self.assertEqual(recent[0] % 2, 0)  # A question, not an answer.
            self.assertGreaterEqual(len(recent), min(count, RECENT_MESSAGES))
            self.assertLess(len(recent), RECENT_MESSAGES + 6)
            starts.append(recent[0])
        moved = sum(a != b for a, b in zip(starts, starts[1:]))
        self.assertLessEqual(moved, len(starts) / 3)


class ClaudeTest(unittest.TestCase):
    def test_it_is_asked_to_reuse_the_request(self):
        @tool
        def look(path: str) -> str:
            """Look."""
            return ""

        payloads = []

        class Sent(Exception):
            pass

        async def send(_, payload):
            payloads.append(payload)
            raise Sent

        config = mock.Mock(llm_provider="anthropic", llm_model="claude-test")
        model = ChatAnthropic(model="claude-test", api_key="none", max_tokens=100)
        with (
            mock.patch.object(agent, "load_config", return_value=config),
            mock.patch.object(agent, "get_llm_model", return_value=model),
            mock.patch.object(agent, "get_hub", return_value=mock.Mock(tools=lambda: [look])),
            mock.patch.object(ChatAnthropic, "_acreate", send),
            self.assertRaises(Sent),
        ):
            asyncio.run(agent.init_agent.__wrapped__().ainvoke({"messages": [("system", "Help"), ("user", "Hi")]}))
        self.assertEqual(payloads[0]["cache_control"]["type"], "ephemeral")
        self.assertEqual(payloads[0]["tools"][-1]["cache_control"]["type"], "ephemeral")


if __name__ == "__main__":
    unittest.main()
