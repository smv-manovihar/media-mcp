"""An answer that turns out too long for the model goes on by itself, with less."""
import sys
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client.memory import IMAGE_TOKENS


def ask(sent):
    import streamlit as st
    from client import memory
    from components import chat
    from langchain_core.exceptions import ContextOverflowError
    from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage

    call = {"name": "read_file", "args": {"path": "a"}, "id": "1"}
    usage = {"input_tokens": 900, "output_tokens": 100, "total_tokens": 1000}

    class Agent:
        async def astream_events(self, request, **_):
            sent.append(list(request["messages"]))
            yield {"event": "on_chat_model_start", "data": {"input": {"messages": [request["messages"]]}}}
            if len(sent) == 1:
                yield {"event": "on_chat_model_end", "data": {"output": AIMessage("", tool_calls=[call])}}
                yield {"event": "on_tool_start", "run_id": "r", "name": "read_file", "data": {"input": {}}}
                result = ToolMessage("Contents", tool_call_id="1", name="read_file")
                yield {"event": "on_tool_end", "run_id": "r", "name": "read_file", "data": {"output": result}}
                raise ContextOverflowError("too long")
            yield {"event": "on_chat_model_stream", "data": {"chunk": AIMessageChunk("Done")}}
            yield {"event": "on_chat_model_end", "data": {"output": AIMessage("Done", usage_metadata=usage)}}

    st.session_state.active_session_id = None
    st.session_state.messages = [{"role": "user", "content": "Read it", "timestamp": "now"}]
    chat._process_agent_response(Agent())
    memory._learned.clear()


def ask_about_photos(fixed):
    from unittest import mock

    import streamlit as st
    from client import runner
    from client.memory import Memory
    from components import chat
    from langchain_core.messages import AIMessageChunk

    class Agent:
        async def astream_events(self, request, **_):
            yield {"event": "on_chat_model_stream", "data": {"chunk": AIMessageChunk("Nice")}}
            yield {"event": "on_chat_model_end", "data": {}}

    async def fit(chat_id, messages, size, config, summing_up):
        fixed.append(size)
        return Memory(messages)

    question = {"role": "user", "content": "Look", "timestamp": "now", "file_path": ["a.png", "b.png"]}
    for sees in (False, True):
        st.session_state.active_session_id = None
        st.session_state.messages = [question]
        with (
            mock.patch.object(runner, "fit", fit),
            mock.patch.object(runner, "accepts_images", return_value=sees),
            mock.patch.object(runner, "newest_images", return_value={"a.png", "b.png"}),
            mock.patch.object(runner, "can_read", return_value=False),
        ):
            chat._process_agent_response(Agent())


class TooLongTest(unittest.TestCase):
    def test_images_count_only_for_models_that_see_them(self):
        fixed = []
        app = AppTest.from_function(ask_about_photos, args=(fixed,), default_timeout=60).run()
        self.assertFalse(app.exception)
        self.assertEqual(fixed[1] - fixed[0], 2 * IMAGE_TOKENS)

    def test_it_goes_on_after_the_finished_step(self):
        sent = []
        app = AppTest.from_function(ask, args=(sent,), default_timeout=60).run()
        self.assertFalse(app.exception)
        self.assertEqual([m.type for m in sent[1]], ["system", "human", "ai", "tool"])
        answer = app.session_state["messages"][-1]
        self.assertEqual((answer["content"], answer["failed"]), ("Done", False))
        self.assertEqual(answer["token_usage"]["context_tokens"], 1000)
        self.assertTrue(any("full" in caption.value for caption in app.caption))


if __name__ == "__main__":
    unittest.main()
