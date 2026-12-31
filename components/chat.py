import streamlit as st
import asyncio
import datetime
import html
import re
import time
from contextlib import aclosing, nullcontext
import io
from pathlib import Path
from typing import Any, List, Dict, Optional
from uuid import uuid4
from PIL import Image, ImageOps
from client.agent import get_hub
from client.asking import Allowed, PageAsking, continue_after
from client.chat_names import name_new_chat
from client.capabilities import describe_for_user, list_capabilities
from client.runner import Event, Run
from client.segments import Photos, Text, split
from components.change_card import ask_change
from components.file_access import (
    allowed_in_chat,
    ask_permission,
    is_this_computer,
    needing_permission,
)
from components.file_rows import CARD_WIDTH, render_file_row, total_size
from components.tool_calls import render_thought_process
from config.settings import load_config
from helpers.helpers import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from servers import access
from servers.access import allow_reading, can_read
from utils import chat_store
from utils.attachments import find_original, is_copy, save_copy
from utils.file_link_server import allow_attached, can_open, open_url, video_url
from utils.mentions import find_paths
from utils.session_url import read_session_param, sync_session_url

PREVIEW_SIDE = 1460  # Pixels. Streamlit would shrink anything wider again on every draw.
# A video that can't be streamed is loaded completely, again on every click.
MAX_LOADED_VIDEO = 50 * 1024 * 1024
SEARCH_ALL_SECONDS = 8  # For all the files attached to one message together.


def _run_coro_in_fresh_loop(coro):
    """
    Run an async coroutine in a loop of its own. A shared one would already be
    running when a new message arrives while an answer is still being written.
    """
    fresh = asyncio.new_event_loop()
    prev = None
    try:
        try:
            prev = asyncio.get_event_loop()
        except Exception:
            prev = None
        asyncio.set_event_loop(fresh)
        return fresh.run_until_complete(coro)
    finally:
        try:
            fresh.close()
        except Exception:
            pass
        try:
            if prev is not None:
                asyncio.set_event_loop(prev)
        except Exception:
            pass


def _render_message_info_button(message: Dict[str, Any]):
    """
    Renders LLM usage info as a single always-visible caption line.

    No button, no tooltip, no expander — everything is inline so there is
    nothing hidden behind hover/click.
    """
    provider = (message.get("provider") or "").strip()
    model = (message.get("model") or "").strip()
    usage = message.get("token_usage")

    # Skip if there is nothing useful to show
    if not provider and not model and not usage:
        return

    def _to_int(v: Any) -> int:
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return 0

    in_tokens = 0
    out_tokens = 0
    cached_tokens = 0
    total_tokens = 0
    has_usage = False

    if isinstance(usage, dict):
        in_tokens = _to_int(usage.get("input_tokens"))
        out_tokens = _to_int(usage.get("output_tokens"))
        cached_tokens = _to_int(usage.get("cached_tokens"))
        total_tokens = _to_int(usage.get("total_tokens")) or (in_tokens + out_tokens)
        has_usage = in_tokens > 0 or out_tokens > 0 or total_tokens > 0

    def _fmt(n: int) -> str:
        return f"{n:,}"

    short_model = model.split("/")[-1].strip() if model else ""
    provider_label = provider.strip() if provider else ""
    if short_model and provider_label:
        model_part = f"{provider_label} · {short_model}"
    else:
        model_part = short_model or provider_label

    if has_usage and total_tokens > 0:
        parts = [f"{_fmt(in_tokens)} in", f"{_fmt(out_tokens)} out"]
        if cached_tokens:
            parts.append(f"{_fmt(cached_tokens)} cached")
        parts.append(f"{_fmt(total_tokens)} total")
        context, limit = _to_int(usage.get("context_tokens")), _to_int(usage.get("context_limit"))
        if context and limit:
            parts.append(f"context {f'{context / limit:.0%}' if context * 100 >= limit else 'under 1%'} full")
        line = f"{model_part} · {' · '.join(parts)}" if model_part else f"{' · '.join(parts)}"
    elif model_part:
        line = f"{model_part} · _no usage reported_"
    else:
        return

    st.caption(line)


@st.cache_data(max_entries=300, show_spinner=False)
def _image_preview(path: str, modified: float) -> bytes:
    """
    The image upright and at most PREVIEW_SIDE pixels, ready to send. Kept,
    because the whole chat is drawn again on every click in the app.
    """
    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image)
        transparent = image.has_transparency_data
        image = image.convert("RGBA" if transparent else "RGB")
        image.thumbnail((PREVIEW_SIDE, PREVIEW_SIDE))
        buffer = io.BytesIO()
        if transparent:
            image.save(buffer, "PNG")
        else:
            image.save(buffer, "JPEG", quality=90)
    return buffer.getvalue()


def _display_image_with_exif_fix(image_path: str, width: Any = "stretch", caption: bool = True):
    """
    Load and display image with correct orientation preserved.
    Gracefully catches errors if the image cannot be loaded.
    `width` caps the rendered size (int pixels or "stretch"/"content").
    """
    try:
        p = Path(image_path)
        if not p.exists():
            st.caption(f"📷 *Image unavailable: `{p.name}` (not found on disk)*")
            return

        st.image(_image_preview(str(p), p.stat().st_mtime), width=width, caption=p.name if caption else None)
    except Exception as e:
        st.caption(f"⚠️ *Unable to preview `{Path(image_path).name}`: {str(e)}*")


def _render_image_grid(image_paths: List[str], num_cols: int = 3, thumb_width: Any = "stretch"):
    """Render images in a responsive grid layout."""
    for i in range(0, len(image_paths), num_cols):
        cols = st.columns(num_cols)
        for j in range(num_cols):
            if i + j < len(image_paths):
                with cols[j]:
                    _display_image_with_exif_fix(image_paths[i + j], width=thumb_width)


def _render_video_player(video_path: str, caption: bool = True):
    """Play a video in the page."""
    try:
        p = Path(video_path)
        if not p.exists():
            st.caption(f"🎬 *Video unavailable: `{p.name}` (not found on disk)*")
            return
        source = video_url(p) if is_this_computer() else None
        if source is None:
            if p.stat().st_size > MAX_LOADED_VIDEO:
                st.caption(f"🎬 `{p}`")
                return
            source = str(p)
        st.video(source)
        if caption:
            st.caption(f"🎬 {p.name}")
    except Exception as e:
        st.caption(f"⚠️ *Unable to play `{Path(video_path).name}`: {str(e)}*")


def _file_link(action: str, path: Path) -> str:
    """
    A link to a file or folder for the text of an answer. Streamlit's buttons can't be in
    a line of text, so it leads to the local link server, which opens the file and answers
    204: the page stays as it is.
    """
    name = html.escape(path.name or str(path))
    if not can_open(path):
        return f"**{name}**"  # A link would do nothing.
    if path.is_dir():
        label = f"📂 Open folder {name}"
    elif action == "reveal":
        label = f"📂 Show {name} in folder"
    else:
        label = f"📄 Open {name}"
    title = html.escape(str(path), quote=True)
    href = html.escape(open_url(path, action), quote=True)
    return f'<a target="_self" class="mediamcp-file-link" title="{title}" href="{href}">{label}</a>'


def choose_chat():
    """
    Open the chat in the page's address (`?s=`), or else the one that was open,
    or else a new one. Comes before anything is drawn. A new chat has no
    messages yet, but is kept all the same, so that reloading stays in it.
    """
    state = st.session_state
    was_open = state.get("active_session_id")
    chat_id = next(
        (c for c in (read_session_param(), was_open) if c and chat_store.get_session(c)), None
    ) or chat_store.create_session()
    if chat_id != was_open or "messages" not in state:
        state.active_session_id = chat_id
        state.messages = chat_store.get_session_messages(chat_id)
    chat_store.prune_empty_sessions(exclude_id=chat_id)
    sync_session_url(chat_id)


_LINK_MARK = re.compile("\x00(\\d+)\x00")
_CODE_PART = re.compile(r"(```.*?```|`[^`\n]+`)", re.DOTALL)


def _without_html(text: str) -> str:
    """
    The model's text with no HTML left in it, for where HTML is allowed for the links.
    Code shows "&lt;" as it is, so there a character that can't be seen breaks the tag.
    Both are harmless if this and Markdown disagree about what is code.
    """
    parts = _CODE_PART.split(text)
    parts[::2] = [part.replace("<", "&lt;") for part in parts[::2]]
    parts[1::2] = [part.replace("<", "<\u200b") for part in parts[1::2]]
    return "".join(parts)


def _render_content(content: str) -> None:
    """An answer: its text, with photos in a grid and videos where they are mentioned."""
    links: List[str] = []

    def mark(action: str, path: Path) -> str:
        links.append(_file_link(action, path))
        return f"\x00{len(links) - 1}\x00"

    for segment in split((content or "").replace("\x00", ""), mark):
        if isinstance(segment, Text):
            # Links to files need HTML; other text keeps safe escaping.
            if _LINK_MARK.search(segment.text):
                text = _LINK_MARK.sub(lambda m: links[int(m[1])], _without_html(segment.text))
                st.markdown(text, unsafe_allow_html=True)
            else:
                st.markdown(segment.text)
        elif isinstance(segment, Photos):
            if segment.missing:
                st.caption(f"ℹ️ *{segment.missing} referenced image(s) not found on disk.*")
            shown_paths = [str(path) for path in segment.paths if can_open(path)]
            if len(shown_paths) < len(segment.paths):
                st.caption(f"ℹ️ *{len(segment.paths) - len(shown_paths)} image(s) outside the allowed folders.*")
            if shown_paths:
                _render_image_grid(shown_paths, num_cols=3)
        elif segment.exists and not can_open(segment.path):
            st.caption("ℹ️ *A video outside the allowed folders.*")
        elif segment.exists:
            with st.columns(2)[0]:
                _render_video_player(str(segment.path))
        else:
            st.caption(f"ℹ️ *Referenced video not found: `{segment.path.as_posix()}`*")


def display_greeting():
    """Display welcome message on first load."""
    with st.chat_message("assistant"):
        st.markdown(
            "👋 Hi! I'm **MediaMCP**, your local media and file assistant.\n\n"
            f"{describe_for_user(list_capabilities(get_hub()))}\n\n"
            "What would you like to do?"
        )


def _place(filled: Any) -> Any:
    """A spot on the page that also counts when there is nothing to show in it."""
    return st.container() if filled else st.empty()


def display_chat_history() -> Any:
    """
    Render all messages from the active session chat history. Returns the spot for
    the Retry button in the last message, or None if that has a proper answer.
    """
    msgs = st.session_state.messages
    retry_spot = None
    chat_id = st.session_state.get("active_session_id")
    summary, summary_until = chat_store.get_summary(chat_id) if chat_id else ("", None)
    for idx, message in enumerate(msgs):
        summed_up = bool(summary) and message.get("id") == summary_until
        unanswered = idx == len(msgs) - 1 and (message.get("failed") or message["role"] == "user")
        with st.chat_message(message["role"]):
            if message["role"] == "assistant":
                # The same four places as in _LiveAnswer. With fewer, what
                # was in the others stays visible while the next answer is written.
                # 1. Assistant reasoning / thinking
                reasoning = (message.get("reasoning") or "").strip()
                with _place(reasoning):
                    if reasoning:
                        with st.expander("Reasoning"):
                            st.markdown("\n".join(f"> {line}" for line in reasoning.split("\n")))

                # 2. Thought process — pre/inter-tool monologue + tool calls
                monologue = (message.get("monologue") or "").strip()
                tcs = message.get("tool_calls") or []
                with _place(monologue or tcs):
                    if monologue or tcs:
                        render_thought_process(monologue, tcs)

                # 3. Where the status was
                st.empty()

                # 4. Text and media inline in order, then model, provider and tokens
                with st.container():
                    _render_content(message["content"])
                    if unanswered:
                        retry_spot = st.empty()
                    _render_message_info_button(message)
                    if summed_up:
                        _show_summary(summary, idx + 1)
            else:
                st.markdown(message["content"])

                # Display user-uploaded files
                if message.get("file_path"):
                    _display_user_files(message["file_path"], f"hist{idx}")
                if unanswered:
                    retry_spot = st.empty()
                if summed_up:
                    _show_summary(summary, idx + 1)
    return retry_spot


def _show_summary(summary: str, count: int) -> None:
    """
    What the model gets in place of the messages up to here, see client/memory.py. It's
    part of the last of them, because only messages go in the chat (see app.py).
    """
    with st.expander(f"Summarised for the AI: the {count} messages up to here", icon=":material/compress:"):
        st.caption(
            "This chat reached the context limit, so the AI gets this summary in place of these messages. "
            "It can still search them for details. The limit is in the AI settings."
        )
        st.markdown(summary)


def _display_user_files(file_path: Any, key: str):
    """A card for each attached file. Several are in a section that can be closed."""
    paths = [Path(p) for p in (file_path if isinstance(file_path, list) else [file_path]) if p != "None"]
    if not paths:
        return
    allow_attached(paths)
    if len(paths) == 1:
        _render_user_files(paths, key)
    else:
        size = total_size(paths)
        label = f"{len(paths)} files" + (f" :gray[· {size}]" if size else "")
        with st.container(key=f"files_{key}", width=CARD_WIDTH):
            with st.expander(label):
                _render_user_files(paths, key)


def _render_user_files(paths: List[Path], key: str):
    here = is_this_computer()
    for number, path in enumerate(paths):
        # A copy is maybe from that other computer, so it can have it back.
        render_file_row(
            path, f"{key}_{number}", here, download=is_copy(path), in_list=len(paths) > 1, preview=_preview_of(path)
        )


def _preview_of(path: Path) -> Any:
    """What draws this file on the page, if it is something to look at."""
    ending = path.suffix.lower()
    if ending in IMAGE_EXTENSIONS:
        return lambda photo: _display_image_with_exif_fix(str(photo), caption=False)
    if ending in VIDEO_EXTENSIONS:
        return lambda video: _render_video_player(str(video), caption=False)
    return None


def handle_user_input(agent: Any, welcome: Any, chat: Any, retry_spot: Any = None):
    """
    Take the next message, with native stop button and attached files.
    One that mentions files outside the allowed folders waits for permission.
    `welcome` is the spot with the welcome text, which goes once there is a message.
    `chat` is where the messages are, and `retry_spot` the place for the Retry
    button in the last one, see display_chat_history.
    """
    user_input = st.bottom.chat_input(  # Placed here, it leaves scrolling to chat_scroll.py.
        "Ask me anything...",
        accept_file="multiple",
        submit_mode="stop",
    )

    chat_id = st.session_state.get("active_session_id")
    pending = st.session_state.get("waiting_change")
    if pending and (user_input or pending["chat_id"] != chat_id):
        del st.session_state["waiting_change"]  # Nothing happens without their yes.
        pending = None
    if pending and st.session_state.messages and st.session_state.messages[-1].get("failed"):
        _show_change(agent, chat, pending)
        return
    if not user_input:
        waiting = st.session_state.get("waiting_message")
        if waiting and waiting["chat_id"] != chat_id:
            del st.session_state["waiting_message"]  # The user went to another chat.
        elif waiting:
            welcome.empty()
            retry = waiting.get("retry")
            card = st.empty()
            with card.container():
                answer = ask_permission(None if retry else waiting["prompt"], waiting["ask"])
            if answer:
                card.empty()
                del st.session_state["waiting_message"]
                with chat:
                    if retry:
                        _answer(agent, waiting["ask"], answer, waiting.get("resume"))
                    else:
                        _send_message(agent, waiting["prompt"], waiting["uploads"], waiting["mentioned"],
                                      waiting["ask"], answer)
        elif st.session_state.pop("retry_chat", None) == (chat_id or ""):
            with chat:
                _retry(agent, chat_id)
        elif retry_spot:
            _show_retry(retry_spot, chat_id)
        return
    st.session_state.pop("waiting_message", None)
    st.session_state.pop("chosen_change", None)

    files = getattr(user_input, "files", []) or []
    prompt = (getattr(user_input, "text", "") or "").strip()

    if not prompt:
        if files:
            st.info("📎 Nothing was sent. Attach it again and write what to do with it.")
        return

    welcome.empty()
    finding = f"Finding the file{'s' if len(files) > 1 else ''} on this computer…"
    with st.spinner(finding) if files else nullcontext():
        until = time.monotonic() + SEARCH_ALL_SECONDS
        saved_paths = [str(_locate(file, until)) for file in files]
        saved_paths = list(dict.fromkeys(saved_paths))
    mentioned = find_paths(prompt)
    attached = _attached_files(st.session_state.messages)
    ask = [p for p in needing_permission(mentioned, chat_id) if p not in attached]
    if ask and not is_this_computer():
        st.warning("To allow files outside the allowed folders, open MediaMCP at localhost on the computer it runs on.")
    elif ask:
        st.session_state.waiting_message = {
            "chat_id": chat_id, "prompt": prompt, "uploads": saved_paths,
            "mentioned": mentioned, "ask": ask,
        }
        st.rerun()
    with chat:
        _send_message(agent, prompt, saved_paths, mentioned, ask, "no")


def _show_change(agent: Any, chat: Any, pending: Dict[str, Any]) -> None:
    """Ask about the change that the last answer waits for, and go on with what the user chose."""
    card = st.empty()
    with card.container():
        agreed = ask_change(pending["waits"].change)
    if agreed is None:
        return
    card.empty()
    del st.session_state["waiting_change"]
    st.session_state.chosen_change = (pending["chat_id"], pending["waits"], agreed)
    _prepare_retry(pending["chat_id"])
    st.session_state.pop("retry_chat", None)
    with chat:
        _retry(agent, pending["chat_id"])


def _locate(uploaded_file: Any, until: float = float("inf")) -> Path:
    """
    Where the attached file is, saving a copy only if it isn't on this computer.
    The search ends at `until`, so that many files don't take forever.
    """
    content = uploaded_file.getbuffer()
    original = find_original(uploaded_file.name, content, until) if is_this_computer() else None
    return original or save_copy(uploaded_file.name, content)


def _attached_files(messages: List[Dict[str, Any]]) -> set:
    """
    What the user picked with the + button, which the assistant may read for the
    whole chat. Files mentioned by their path have their own permission.
    """
    attached = set()
    for message in messages:
        files = message.get("file_path") if message.get("role") == "user" else None
        if files:
            files = [files] if isinstance(files, str) else files
            attached.update({Path(f) for f in files} - set(find_paths(message.get("content") or "")))
    return attached


def _send_message(
    agent: Any, prompt: str, uploads: List[str], mentioned: List[Path], ask: List[Path], answer: str
):
    """
    Save the user's message and answer it. `ask` are the mentioned files that
    needed permission, and `answer` is "once", "chat" or "no".
    """
    allowed = set(allowed_in_chat(st.session_state.get("active_session_id")))
    if answer != "no":
        allowed.update(ask)
    allowed.update(_attached_files(st.session_state.messages))
    with allow_reading(allowed):
        files = [str(p) for p in mentioned if p.is_file() and can_read(p)]
        saved_paths = list(dict.fromkeys([*uploads, *files]))
    _save_and_show_message(prompt, saved_paths)
    _answer(agent, ask, answer)


def _answer(agent: Any, ask: List[Path], answer: str, resume: Optional[Dict[str, Any]] = None):
    """
    Answer the last message, with the access that the user gave for it. `resume` is
    the failed answer to continue, if any.
    """
    chat_id = st.session_state.get("active_session_id")
    allowed = set(allowed_in_chat(chat_id))
    if answer != "no":
        allowed.update(ask)
    if answer == "chat":
        allowed_in_chat(chat_id).update(ask)
    allowed.update(_attached_files(st.session_state.messages))
    # "Once" is for one message, which includes trying again if the answer fails.
    st.session_state.message_access = (chat_id, allowed)

    if not agent:
        st.warning("⚠️ Agent is not initialized. Please check the console for errors.")
        return
    with allow_reading(allowed):
        _process_agent_response(agent, resume)
    summed_up = st.session_state.pop("summed_up", False)
    if st.session_state.messages[-1].get("failed"):
        st.rerun()  # Shows the Retry button.
    if name_new_chat(st.session_state.active_session_id):
        st.rerun()  # The chat list then waits for the name.
    if summed_up:
        st.rerun()  # Shows the summary, and where it was made.


def _show_retry(spot: Any, chat_id: Optional[str]):
    """Retry continues where the answer failed. If that was after some steps, it can also start over."""
    steps = st.session_state.messages[-1].get("steps")
    with spot.container(horizontal=True):
        st.button(
            "🔄 Retry", key="retry_answer", on_click=_prepare_retry, args=(chat_id,),
            help="Goes on from where it stopped. What is done isn't repeated." if steps else None,
        )
        if steps:
            st.button(
                "Start over", key="retry_from_start", type="tertiary", on_click=_prepare_retry, args=(chat_id, True),
                help="Answers again from the beginning, and may repeat what it did.",
            )


def _prepare_retry(chat_id: Optional[str], start_over: bool = False):
    """Take the failed answer away before the page is drawn again."""
    messages = st.session_state.messages
    st.session_state.pop("retry_from", None)
    if messages and messages[-1].get("failed"):
        failed = messages.pop()
        if failed.get("steps") and not start_over:
            # Stays saved until the new answer is, so that closing the page loses no steps.
            st.session_state.retry_from = failed
        elif failed.get("id"):
            chat_store.delete_message(failed["id"])
    st.session_state.retry_chat = chat_id or ""


def _retry(agent: Any, chat_id: Optional[str]):
    """Answer the last message again, asking for file access only if it was lost."""
    messages = st.session_state.messages
    resume = st.session_state.pop("retry_from", None)
    if not messages or messages[-1]["role"] != "user":
        return
    message = messages[-1]
    given_to, given = st.session_state.get("message_access", (None, set()))
    if given_to != chat_id:
        given = set()
    given = given | _attached_files(messages)

    files = message.get("file_path") or []
    files = [files] if isinstance(files, str) else files
    paths = [Path(f) for f in files] + find_paths(message.get("content") or "")
    ask = [
        p for p in needing_permission(list(dict.fromkeys(paths)), chat_id)
        if not any(p.is_relative_to(g) for g in given)
    ]
    if ask and is_this_computer():
        st.session_state.waiting_message = {"chat_id": chat_id, "ask": ask, "retry": True, "resume": resume}
        st.rerun()
    _answer(agent, list(given), "once", resume)


def _save_and_show_message(prompt: str, saved_paths: List[str]):
    """Add the user's message to the chat, the history and the page."""
    file_path_value = (
        saved_paths[0]
        if len(saved_paths) == 1
        else saved_paths if saved_paths else None
    )

    now_ts = datetime.datetime.now().strftime("%B %d, %Y %H:%M:%S")

    # Capture active LLM provider and model for message metadata
    config = load_config()
    cur_provider = getattr(config, "llm_provider", "") or ""
    cur_model = getattr(config, "llm_model", "") or ""

    # Add to in-memory session state
    user_msg = {
        "role": "user",
        "content": prompt,
        "timestamp": now_ts,
        "file_path": file_path_value,
    }
    st.session_state.messages.append(user_msg)

    # Persist user message to SQLite (lazily create session on first message)
    active_session_id = st.session_state.get("active_session_id")
    if not active_session_id or not chat_store.get_session(active_session_id):
        if prompt:
            clean_text = prompt.strip().replace("\n", " ")
            words = clean_text.split()
            initial_title = " ".join(words[:6])
            if len(initial_title) > 40:
                initial_title = initial_title[:37] + "..."
        elif saved_paths:
            initial_title = Path(saved_paths[0]).name
        else:
            initial_title = "New Chat"

        active_session_id = chat_store.create_session(title=initial_title)
        st.session_state.active_session_id = active_session_id
        sync_session_url(active_session_id)

    user_msg["id"] = chat_store.add_message(
        session_id=active_session_id,
        role="user",
        content=prompt,
        file_path=file_path_value,
        timestamp=now_ts,
        provider=cur_provider,
        model=cur_model,
        token_usage=None,
    )

    # Display user message in UI
    with st.chat_message("user"):
        st.markdown(prompt)
        if saved_paths:
            _display_user_files(saved_paths, "new")


class _LiveAnswer:
    """Draws an answer while it is written, from what client/runner.py tells about it."""

    def __init__(self, run: Run):
        self._answer = run.answer
        self._thinking = st.empty()
        self._thought_process = st.empty()  # Open while it works, closed after.
        self._status = st.empty()
        self._set_status("MediaMCP is thinking...")
        self._text = st.empty()

    def show(self, event: Event) -> None:
        kind = event["type"]
        if kind == "run.started" and event["steps"]:
            self._draw_thought_process()
        elif kind == "memory.started":
            self._set_status("Summing up the older messages...")
            st.session_state.summed_up = True  # Draws the chat again afterwards, to show where.
        elif kind == "turn.started":
            self._set_status("MediaMCP is thinking...")
        elif kind == "thinking.delta":
            self._set_status("Thinking...")
            self._draw_thinking(self._answer.thinking)
        elif kind == "text.delta":
            self._set_status("MediaMCP is responding...")
            self._draw_text()
        elif kind == "turn.ended" and event["kind"] == "narration":
            # Its text belongs to the thought process, so it goes from the answer.
            self._draw_text()
            self._draw_thought_process()
        elif kind == "turn.ended" and event["kind"] == "answer" and event["text"]:
            self._draw_text()
        elif kind == "step.started":
            self._set_status(f"{event['title']}...")
            self._draw_thought_process()
        elif kind == "step.ended":
            self._set_status("Analyzing results...")
            self._draw_thought_process()

    def finish(self, message: Dict[str, Any]) -> None:
        self._status.empty()
        self._thinking.empty()  # Also if the thinking turned out to be the answer.
        if message["reasoning"]:
            self._draw_thinking("\n".join(f"> {line}" for line in message["reasoning"].strip().split("\n")))
        if message["monologue"] or message["tool_calls"]:
            self._thought_process.empty()
            with self._thought_process.container():
                render_thought_process(message["monologue"], message["tool_calls"])
        with self._text.container():
            _render_content(message["content"])
            _render_message_info_button(message)

    def _set_status(self, label: str) -> None:
        """Normal text with a spinner on the left, styled in app.py."""
        with self._status.container():
            st.markdown(
                '<div class="mediamcp-status"><span class="mediamcp-spinner"></span>'
                f"<span>{label}</span></div>",
                unsafe_allow_html=True,
            )

    def _draw_thinking(self, text: str) -> None:
        with self._thinking.container():
            with st.expander("Reasoning"):
                st.markdown(text)

    def _draw_text(self) -> None:
        text = self._answer.text + self._answer.turn_text
        if text:
            self._text.markdown(text + "▌")
        else:
            self._text.empty()

    def _draw_thought_process(self) -> None:
        calls = list(self._answer.calls.values())
        if self._answer.narration or calls:
            with self._thought_process.container():
                render_thought_process(self._answer.narration, calls, live=True)


def _process_agent_response(agent: Any, resume: Optional[Dict[str, Any]] = None):
    """
    Answer the last message, and draw it as it is written. `resume` is a failed answer,
    which is replaced by one that goes on after its steps.
    """
    messages = st.session_state.messages
    chat_id = st.session_state.get("active_session_id")
    chosen_in, waited, agreed = st.session_state.pop("chosen_change", (None, None, False))
    if chosen_in != chat_id or not resume:
        waited = None  # A choice counts only for the answer that asked.
    if waited:
        resume = continue_after(resume, waited, agreed)
    answer_id = uuid4().hex
    asking = PageAsking(
        answer_id, (messages[-1].get("id") or "") if messages else "",
        Allowed.in_chat(chat_id) if chat_id else None, is_this_computer(), waited, agreed,
    )
    run = Run(agent, chat_id, messages, resume, asking=asking)
    with st.chat_message("assistant"):
        live = _LiveAnswer(run)

        async def follow():
            # Streamlit stops a page with an exception in what draws. Closing the run then saves
            # what there is. Another exception is a problem with drawing: the answer has failed.
            async with aclosing(run.events()) as events:
                async for event in events:
                    try:
                        live.show(event)
                    except Exception as error:
                        await events.athrow(error)

        try:
            with access.answering(answer_id):
                if asking.folder:
                    access.open_folder(answer_id, asking.folder)
                _run_coro_in_fresh_loop(follow())
        finally:
            if run.waits and run.message:
                # Told to the model if the card is lost, such as by a reload, and it is retried.
                run.message["steps"] = continue_after(run.message, run.waits, None)["steps"]
                if run.message.get("id"):
                    chat_store.mark_failed(run.message["id"], run.message["steps"])
                st.session_state.waiting_change = {"chat_id": chat_id, "waits": run.waits}
            if run.message:
                messages.append(run.message)
                live.finish(run.message)
