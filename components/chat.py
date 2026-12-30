import streamlit as st
import asyncio
import datetime
import html
import os
import json
import ast
import re
import inspect
import time
from contextlib import nullcontext
import io
import traceback
from pathlib import Path
from typing import Any, Tuple, List, Dict, Optional
from PIL import Image, ImageOps
from langchain_core.messages import SystemMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
import client.prompts as prompts
from client.agent import get_hub
from client.chat_names import name_new_chat
from client.capabilities import describe_for_model, describe_for_user, list_capabilities
from client.direct_images import ChatContext
from client.chat_search import search_chat
from client.image_input import (
    IMAGE_TOKENS,
    accepts_images,
    attached_images,
    image_block,
    most_opened,
    newest_images,
)
from client.memory import context_limit, count_tokens, fit, is_too_long, learn_limit
from client.resume import Steps, load_steps, save_steps
from components.file_access import (
    allowed_in_chat,
    ask_permission,
    is_this_computer,
    needing_permission,
)
from components.file_rows import CARD_WIDTH, render_file_row, total_size
from components.tool_calls import finished_state, render_thought_process, tool_title
from config.settings import load_config
from helpers.helpers import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from servers.access import allow_reading, can_read, shown
from utils import chat_store
from utils.attachments import find_original, is_copy, save_copy
from utils.file_link_server import allow_attached, can_open, open_url, video_url
from utils.mentions import find_paths
from utils.session_url import read_session_param, sync_session_url

PREVIEW_SIDE = 1460  # Pixels. Streamlit would shrink anything wider again on every draw.
# A video that can't be streamed is loaded completely, again on every click.
MAX_LOADED_VIDEO = 50 * 1024 * 1024
MAX_STEPS = 60  # A question to the model and running the tools it wants are a step each.
SEARCH_ALL_SECONDS = 8  # For all the files attached to one message together.


def _debug_log(msg: str):
    """Agent debug log disabled — no-op (kept for call-site compatibility)."""
    return
    # try:
    #     with open("agent_debug.log", "a", encoding="utf-8") as f:
    #         f.write(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}] {msg}\n")
    # except Exception:
    #     pass


def _is_rate_limit_error(exc: BaseException) -> bool:
    """Detect provider quota / rate-limit errors (Gemini 429, Groq 429, OpenAI RateLimit, etc)."""
    name = type(exc).__name__.lower()
    text = f"{name}: {exc}"
    markers = (
        "429",
        "rate limit",
        "ratelimit",
        "too many requests",
        "resource_exhausted",
        "quota",
        "generate_content_free_tier_requests",
        "generateRequestsPerDay".lower(),
    )
    text_low = text.lower()
    return any(m in text_low or m in name for m in markers)


def _format_llm_error(exc: BaseException) -> str:
    """Simple user-friendly message for LLM failures."""
    if _is_rate_limit_error(exc):
        return "Rate limit exceeded. Please wait a minute or try a different model."
    if type(exc).__name__ == "GraphRecursionError":
        return "I used a lot of tools without getting to an answer, so I stopped. Try again, or ask for a smaller step."
    text = str(exc)
    if re.search(r"\b(503|529)\b|UNAVAILABLE|overloaded", text):
        return "The model is overloaded right now. This is usually over quickly, so try again in a moment."
    if re.search(r"\b401\b|API[ _]key not valid|API_KEY_INVALID|invalid[ _x-]*api[ _-]key", text, re.IGNORECASE):
        return "The provider didn't accept your API key. Check it in the sidebar under 🧠 AI → Provider & Credentials."
    return f"Model request failed ({type(exc).__name__}): {text}"


def _run_coro_in_fresh_loop(coro):
    """
    Run an async coroutine without reusing the shared init_agent loop.

    The shared loop causes `RuntimeError: This event loop is already running`
    when a new message arrives while a previous stream is still active
    (see agent_debug.log 20:36:21 -> 20:36:56). A fresh loop per request
    is loop-agnostic for LangChain/LangGraph and avoids the race.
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


def _extract_token_usage(obj: Any) -> Optional[Dict[str, int]]:
    """
    Safely extract input, output, cached, and total tokens from LangChain
    AIMessage, AIMessageChunk, ChatResult, or response dictionaries.
    """
    if obj is None:
        return None

    usage_meta = getattr(obj, "usage_metadata", None)
    resp_meta = getattr(obj, "response_metadata", None) or {}

    # Handle ChatResult wrappers if present
    if not usage_meta and hasattr(obj, "generations"):
        try:
            gen = obj.generations[0][0]
            usage_meta = getattr(gen.message, "usage_metadata", None)
            if not resp_meta:
                resp_meta = getattr(gen.message, "response_metadata", None) or {}
        except Exception:
            pass

    if not usage_meta and hasattr(obj, "llm_output") and obj.llm_output:
        token_usage = obj.llm_output.get("token_usage") or {}
        if token_usage:
            resp_meta = {"token_usage": token_usage}

    if isinstance(obj, dict):
        usage_meta = obj.get("usage_metadata") or usage_meta
        resp_meta = obj.get("response_metadata") or obj.get("usage") or resp_meta

    input_tokens = 0
    output_tokens = 0
    total_tokens = 0
    cached_tokens = 0

    if isinstance(usage_meta, dict):
        input_tokens = usage_meta.get("input_tokens") or 0
        output_tokens = usage_meta.get("output_tokens") or 0
        total_tokens = usage_meta.get("total_tokens") or 0
        input_details = usage_meta.get("input_token_details") or {}
        if isinstance(input_details, dict):
            cached_tokens = (
                input_details.get("cache_read")
                or input_details.get("cached_tokens")
                or 0
            )

    # Fallback to response_metadata across different providers
    if not (input_tokens or output_tokens):
        usage_dict = (
            resp_meta.get("token_usage")
            or resp_meta.get("usage")
            or resp_meta.get("usage_metadata")
            or resp_meta
        )
        if isinstance(usage_dict, dict):
            input_tokens = (
                usage_dict.get("prompt_tokens")
                or usage_dict.get("prompt_token_count")
                or usage_dict.get("input_tokens")
                or 0
            )
            output_tokens = (
                usage_dict.get("completion_tokens")
                or usage_dict.get("candidates_token_count")
                or usage_dict.get("output_tokens")
                or 0
            )
            total_tokens = (
                usage_dict.get("total_tokens")
                or usage_dict.get("total_token_count")
                or (input_tokens + output_tokens)
            )
            prompt_details = (
                usage_dict.get("prompt_tokens_details")
                or usage_dict.get("input_token_details")
                or {}
            )
            if isinstance(prompt_details, dict):
                cached_tokens = (
                    prompt_details.get("cached_tokens")
                    or prompt_details.get("cache_read")
                    or 0
                )
            if not cached_tokens:
                cached_tokens = (
                    usage_dict.get("cached_content_token_count")
                    or usage_dict.get("cache_read_input_tokens")
                    or 0
                )

    if not total_tokens and (input_tokens or output_tokens):
        total_tokens = input_tokens + output_tokens

    if input_tokens or output_tokens or cached_tokens or total_tokens:
        return {
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "cached_tokens": int(cached_tokens),
            "total_tokens": int(total_tokens),
        }
    return None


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


def _parse_tool_output(output: Any) -> Tuple[Any, bool]:
    """
    Safely extracts clean, human-readable data from raw LangChain / MCP tool output.
    Returns: (clean_data, is_error)
    """
    if output is None:
        return "", False

    if hasattr(output, "content"):
        # MCP marks a failed call on the message itself, not in its text.
        failed = getattr(output, "status", None) == "error"
        parsed, is_error = _parse_tool_output(output.content)
        return parsed, failed or is_error

    if isinstance(output, str):
        trimmed = output.strip()
        if not trimmed:
            return "", False

        if (
            (trimmed.startswith("[{") and trimmed.endswith("}]"))
            or (trimmed.startswith("{'") and trimmed.endswith("'}"))
            or (trimmed.startswith("['") and trimmed.endswith("']"))
        ):
            try:
                parsed_literal = ast.literal_eval(trimmed)
                return _parse_tool_output(parsed_literal)
            except Exception:
                pass

        if (trimmed.startswith("{") and trimmed.endswith("}")) or (
            trimmed.startswith("[") and trimmed.endswith("]")
        ):
            try:
                parsed_json = json.loads(trimmed)
                return _parse_tool_output(parsed_json)
            except Exception:
                pass

        is_err = bool(re.match(r"^(error|failed|exception|traceback)\b", trimmed, re.IGNORECASE))
        return trimmed, is_err

    if isinstance(output, list):
        if not output:
            return "", False

        texts = []
        is_block_list = False
        for item in output:
            if isinstance(item, dict) and "text" in item and ("type" in item or "id" in item):
                is_block_list = True
                texts.append(item["text"])
            elif isinstance(item, str):
                texts.append(item)
            elif isinstance(item, dict):
                texts.append(item)

        if is_block_list:
            combined = "\n".join(t if isinstance(t, str) else json.dumps(t) for t in texts)
            return _parse_tool_output(combined)

        return output, False

    if isinstance(output, dict):
        is_error = False
        if "error" in output or "is_error" in output:
            is_error = True
        elif output.get("status") in ("error", "failed"):
            is_error = True
        elif output.get("success") is False:
            is_error = True
        return output, is_error

    return output, False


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


_LINK_ATTR_RE = re.compile(
    r"<(open|reveal)\s+(?:path|src)=[\"']([^\"']+)[\"'][^>]*>(?:[^<]*</(?:open|reveal)\s*>)?",
    re.IGNORECASE,
)
_LINK_INNER_RE = re.compile(
    r"<(open|reveal)\s*>([^<]+)</(?:open|reveal)\s*>",
    re.IGNORECASE,
)
# A tag that the model put in backticks, which would show it as code.
_QUOTED_TAG_RE = re.compile(
    r"(`{1,3})\s*(<(?:open|reveal|render|img|video)\b[^`]*>)\s*\1", re.IGNORECASE
)
_CODE_RE = re.compile(r"(```.*?```|`[^`\n]+`)", re.DOTALL)


def _linkify_content(content: str) -> str:
    """Replace <open>/<reveal> tags with truly inline links.

    Streamlit buttons are block widgets and can never sit inside a text
    line (e.g. a dot point), so links are raw `<a target="_self">` anchors
    pointing at the local link server, which opens the file and answers
    204 — the page never refreshes.
    """
    def _md_link(action: str, raw: str) -> str:
        target = _resolve_link_target(raw)
        name = html.escape(Path(target).name or target)
        if not can_open(Path(target)):
            return f"**{name}**"  # A link would do nothing.
        if Path(target).is_dir():
            label = f"📂 Open folder {name}"
        elif action == "reveal":
            label = f"📂 Show {name} in folder"
        else:
            label = f"📄 Open {name}"
        title = html.escape(target, quote=True)
        href = html.escape(open_url(Path(target), action), quote=True)
        return f'<a target="_self" class="mediamcp-file-link" title="{title}" href="{href}">{label}</a>'

    def _sub(m: re.Match) -> str:
        return _md_link(m.group(1).lower(), m.group(2).strip().strip('"\''))

    parts = _CODE_RE.split(_QUOTED_TAG_RE.sub(r"\2", content or ""))
    for i in range(0, len(parts), 2):  # The others are code.
        parts[i] = _LINK_INNER_RE.sub(_sub, _LINK_ATTR_RE.sub(_sub, parts[i]))
    return "".join(parts)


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


def _resolve_link_target(raw: str) -> str:
    """Resolve a link-tag path to an absolute string (kept even if missing)."""
    try:
        p = Path(str(raw).strip().strip('"\'')).expanduser()
        if not p.is_absolute():
            p = Path.cwd() / p
        return str(p.resolve())
    except Exception:
        return str(raw).strip()


_PREVIEW_TAG_RE = re.compile(
    r"<(render|img|video)\s+(?:path|src)=[\"']([^\"']+)[\"'][^>]*>(?:\s*</\1\s*>)?"
    r"|<render\s*>([^<]+)</render\s*>",
    re.IGNORECASE,
)


def _without_repeats(content: str) -> str:
    """Turn a second preview of the same photo or video in one answer into a link that opens it."""
    seen = set()

    def link(match: re.Match) -> str:
        path = (match.group(2) or match.group(3)).strip().strip("\"'")
        key = os.path.normcase(_resolve_link_target(path))
        if key in seen:
            return f'<open path="{path}">'
        seen.add(key)
        return match.group(0)

    return _PREVIEW_TAG_RE.sub(link, content)


def _render_content_inline(content: str, key_prefix: str = "") -> str:
    """
    Renders message content with <render>, <img>, and <video> tags displayed inline
    at the position they appear in the text.
    Text segments are rendered as st.markdown(), media rendered at tag position.
    Consecutive images are grouped into a grid (up to 3 per row, fixed size).
    Returns cleaned text (tags removed) for persistence.
    Must be called inside an appropriate st container context.
    """
    render_attr_re = re.compile(
        r'<render\s+(?:path|src)=["\']([^"\']+)["\']\s*(?:/>|>(?:\s*</render>)?|>)',
        re.IGNORECASE,
    )
    render_inner_re = re.compile(r'<render>([^<]+)</render>', re.IGNORECASE)
    img_re = re.compile(r'<img\s+(?:path|src)=["\']([^"\']+)["\']\s*(?:/>|></img>|>)', re.IGNORECASE)
    video_re = re.compile(r'<video\s+(?:path|src)=["\']([^"\']+)["\']\s*(?:/>|></img>|>|</video>)', re.IGNORECASE)

    video_exts = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".wmv"}

    def _determine_media_type(p_str: str) -> str:
        clean = p_str.strip().strip('"\'')
        return "video" if Path(clean).suffix.lower() in video_exts else "image"

    # Link tags become inline anchors first, so they flow inside
    # dot points; media tags are then rendered at their positions below.
    content = _linkify_content(_without_repeats(content or ""))

    # Collect all media tag positions sorted by occurrence
    media_matches: List[Tuple[str, int, int, str]] = []
    for m in render_attr_re.finditer(content):
        p_val = m.group(1).strip().strip('"\'')
        media_matches.append((_determine_media_type(p_val), m.start(), m.end(), p_val))
    for m in render_inner_re.finditer(content):
        p_val = m.group(1).strip().strip('"\'')
        media_matches.append((_determine_media_type(p_val), m.start(), m.end(), p_val))
    for m in img_re.finditer(content):
        p_val = m.group(1).strip().strip('"\'')
        media_matches.append(("image", m.start(), m.end(), p_val))
    for m in video_re.finditer(content):
        p_val = m.group(1).strip().strip('"\'')
        media_matches.append(("video", m.start(), m.end(), p_val))
    media_matches.sort(key=lambda x: x[1])

    cleaned_parts: List[str] = []

    def _clean_text(raw: str) -> str:
        raw = re.sub(r"##\s+(?:Image|Media|Video)\s+References\s*\n*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"</render>", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"<(?:open|reveal)\s*>([^<]*)</(?:open|reveal)\s*>", r"\1", raw, flags=re.IGNORECASE)
        raw = re.sub(r"<(?:open|reveal)\s+(?:path|src)=[\"'][^\"']+[\"'][^>]*>(?:[^<]*</(?:open|reveal)\s*>)?", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"</(?:open|reveal)\s*>", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        raw = re.sub(r"[ \t]+\n", "\n", raw)
        return raw.strip()

    def _render_text_segment(raw: str):
        cleaned = _clean_text(raw)
        if cleaned:
            cleaned_parts.append(cleaned)
            # Raw anchors need unescaped HTML; plain text keeps safe escaping.
            st.markdown(cleaned, unsafe_allow_html="mediamcp-file-link" in cleaned)

    def _resolve_path(path_str: str):
        p_clean = path_str.replace("\\", os.sep).replace("/", os.sep)
        p = Path(p_clean)
        if not p.is_absolute():
            p = Path.cwd() / p
        try:
            full_p = p.resolve()
            return full_p if full_p.exists() else None
        except Exception:
            return None

    def _render_image_group(paths: List[str]):
        resolved = [str(r) for r in (_resolve_path(p) for p in paths) if r is not None]
        missing = len(paths) - len(resolved)
        if missing:
            st.caption(f"ℹ️ *{missing} referenced image(s) not found on disk.*")
        if not resolved:
            return
        _render_image_grid(resolved, num_cols=3)

    def _render_video_item(path_str: str):
        full_p = _resolve_path(path_str)
        if full_p:
            cols = st.columns(2)
            with cols[0]:
                _render_video_player(str(full_p))
        else:
            st.caption(f"ℹ️ *Referenced video not found: `{path_str}`*")

    if not media_matches:
        _render_text_segment(content)
    else:
        last_end = 0
        i = 0
        while i < len(media_matches):
            media_type, start, end, path_str = media_matches[i]

            # Text before this media tag
            if start > last_end:
                _render_text_segment(content[last_end:start])

            if media_type == "image":
                # Batch consecutive image tags (only whitespace between them)
                img_group = [path_str]
                j = i + 1
                while j < len(media_matches):
                    nxt_type, nxt_start, nxt_end, nxt_path = media_matches[j]
                    between = content[end:nxt_start]
                    if nxt_type == "image" and not between.strip():
                        img_group.append(nxt_path)
                        end = nxt_end
                        j += 1
                    else:
                        break
                _render_image_group(img_group)
                last_end = end
                i = j
            else:
                _render_video_item(path_str)
                last_end = end
                i += 1

        if last_end < len(content):
            _render_text_segment(content[last_end:])

    return "\n\n".join(cleaned_parts)


def parse_and_render_images(content: str, is_historical: bool = False) -> str:
    """Legacy wrapper for backward compatibility."""
    return _render_content_inline(content, key_prefix="legacy")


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
                # The same four places as in _process_agent_response. With fewer, what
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
                    _render_content_inline(message["content"], f"hist{idx}")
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


def _process_agent_response(agent: Any, resume: Optional[Dict[str, Any]] = None):
    """
    Process and stream agent response using LangChain event streaming.
    `resume` is a failed answer, which is replaced by one that goes on after its steps.
    Provides live stage-aware status indicator, chronological inter-tool monologue routing,
    and native stop handling with SQLite persistence.
    """
    _debug_log("=== _process_agent_response CALLED ===")

    with st.chat_message("assistant"):
        reasoning_placeholder = st.empty()
        tool_calls_placeholder = st.empty()  # Thought process (live open, closed after final)
        status_holder = st.empty()  # spinner status — after Thought process

        def _set_status(label: str):
            """Show status as normal text with spinner on the left (no box)."""
            with status_holder.container():
                st.markdown(  # Styled in app.py.
                    '<div class="mediamcp-status"><span class="mediamcp-spinner"></span>'
                    f"<span>{label}</span></div>",
                    unsafe_allow_html=True,
                )

        _set_status("MediaMCP is thinking...")
        # Final answer below status (matches history order).
        message_placeholder = st.empty()

        # Dynamic prompt template
        # Without the time, which every message has. Providers reuse what they have read
        # before up to the first difference, so this would make them read it all again.
        date_str = datetime.datetime.now().astimezone().strftime(
            "Today's date: %A, %B %d, %Y. The user's time zone is %Z; mention it only when it matters."
        )
        config = load_config()
        custom_instructions = (
            getattr(config, "llm_custom_instructions", None)
            or getattr(config, "llm_system_prompt", "")
        ).strip()
        base_prompt = prompts.build_system_prompt(
            custom_instructions, describe_for_model(list_capabilities(get_hub()))
        )
        system_prompt = f"{base_prompt}\n\n{date_str}"
        prompt_template = ChatPromptTemplate.from_messages(
            [
                SystemMessage(system_prompt),  # Not a template, so braces are safe.
                MessagesPlaceholder(variable_name="messages"),
            ]
        )

        state = {
            "reasoning": "",
            # Pre-tool / inter-tool narration (e.g. "Let me look that up...").
            # This is thought-process chatter, NOT the final answer.
            "monologue": "",
            # Buffer for the current model turn; routed on on_chat_model_end.
            "turn_text": "",
            "turn_has_tools": False,
            "tool_calls_data": {},
            "final_answer": "",
            "raw_final_answer": "",
            "has_content": False,
            "stopped": False,
            "failed": False,
            # Accumulated token usage across all model turns in this response
            "token_usage": {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "total_tokens": 0},
        }

        if resume:
            state["reasoning"] = resume.get("reasoning") or ""
            state["monologue"] = resume.get("monologue") or ""
            state["tool_calls_data"] = {call["id"]: dict(call) for call in resume.get("tool_calls") or []}
            state["token_usage"].update(resume.get("token_usage") or {})

        def _append_to_monologue(text: str):
            """Move intermediate narration into the thought-process buffer."""
            cleaned = (text or "").strip()
            if not cleaned:
                return
            if state["monologue"]:
                state["monologue"] += "\n\n" + cleaned
            else:
                state["monologue"] = cleaned

        def _render_live_thought_process():
            """What was said and done so far, while the answer is still coming."""
            mono = state["monologue"].strip()
            tcs = list(state["tool_calls_data"].values())
            if mono or tcs:
                with tool_calls_placeholder.container():
                    render_thought_process(mono, tcs, live=True)

        def _flush_turn_as_monologue():
            """Current turn ended with tool calls -> its text was narration."""
            turn_text = (state.get("turn_text") or "").strip()
            if turn_text:
                _append_to_monologue(turn_text)
                _debug_log(f"  turn routed to MONOLOGUE: {repr(turn_text)[:200]}")
            state["turn_text"] = ""
            state["turn_has_tools"] = False
            # Remove the interim narration from the main answer view.
            if not state["final_answer"]:
                message_placeholder.empty()
            else:
                message_placeholder.markdown(state["final_answer"] + "▌")
            _render_live_thought_process()

        def _flush_turn_as_final():
            """Current turn had no tool calls -> its text is (part of) the answer."""
            turn_text = state.get("turn_text") or ""
            if turn_text:
                state["raw_final_answer"] += turn_text
                state["final_answer"] += turn_text
                message_placeholder.markdown(state["final_answer"] + "▌")
            state["turn_text"] = ""
            state["turn_has_tools"] = False

        def _chunk_has_tool_calls(chunk) -> bool:
            """Detect tool-call signals on a streamed model chunk (all providers)."""
            try:
                if getattr(chunk, "tool_calls", None):
                    return True
                if getattr(chunk, "tool_call_chunks", None):
                    return True
                if getattr(chunk, "invalid_tool_calls", None):
                    return True
                ak = getattr(chunk, "additional_kwargs", {}) or {}
                if ak.get("tool_calls") or ak.get("function_call") or ak.get("tool_call_chunks"):
                    return True
            except Exception:
                pass
            return False

        def _note_summing_up():
            _set_status("Summing up the older messages...")
            st.session_state.summed_up = True  # Draws the chat again afterwards, to show where.

        async def stream_agent_response(state_dict, going_on=False):
            tools = [*get_hub().tools(), search_chat]
            pictures = len(newest_images(st.session_state.messages))
            if pictures and not accepts_images(config):
                pictures = 0
            memory = await fit(
                st.session_state.get("active_session_id"),
                st.session_state.messages,
                count_tokens([SystemMessage(system_prompt)], tools=tools) + pictures * IMAGE_TOKENS,
                config,
                summing_up=_note_summing_up,
            )
            recent_msgs = memory.messages
            limit = context_limit(config)
            _debug_log(f"recent_msgs count: {len(recent_msgs)}")

            # A photo allowed for one earlier message isn't read again.
            images = {p for p in newest_images(recent_msgs) if can_read(p)}
            if images and not accepts_images(config):
                images = set()
            images = {p for p in images if image_block(p)}  # Leave out unreadable ones.
            context = ChatContext.create(
                recent_msgs[-1].get("content"),
                images,
                chat_id=st.session_state.get("active_session_id") or "",
                limit=limit,
                photos=most_opened(config, len(images), limit),
            )

            message_tuples = []
            for msg in recent_msgs:
                if msg.get("failed"):
                    continue  # An error message, not something the model said.
                role = msg.get("role", "user")
                if role == "user":
                    content = _format_message_for_agent(msg, images)
                else:
                    content = msg.get("content") or ""
                if content and memory.note and not message_tuples:
                    content = _with_note(memory.note, content)
                if content:
                    message_tuples.append((role, content))

            formatted_messages = prompt_template.format_messages(messages=message_tuples)
            _debug_log(f"formatted_messages count: {len(formatted_messages)}")
            earlier = []
            if going_on:
                earlier = state_dict["steps"].finished()
            elif resume:
                model = (config.llm_provider or "", config.llm_model or "")
                earlier = load_steps(resume.get("steps"), (resume.get("provider"), resume.get("model")) == model)
            steps = state_dict["steps"] = Steps(len(formatted_messages), earlier)
            for idx, fm in enumerate(formatted_messages):
                _debug_log(f"  formatted[{idx}]: {type(fm).__name__} content={repr(fm.content)[:100]}")

            # LangChain event streaming with strict arrival-order sequencing
            _debug_log("Calling agent.astream_events(version='v2')...")
            events_gen = agent.astream_events(
                {"messages": [*formatted_messages, *earlier]},
                version="v2",
                context=context,
                config={"recursion_limit": MAX_STEPS},  # Otherwise astream_events sets it to 25.
            )
            _debug_log(f"events_gen type: {type(events_gen)}")
            if inspect.iscoroutine(events_gen):
                stream = await events_gen
            else:
                stream = events_gen
            _debug_log(f"stream type: {type(stream)}")

            event_count = 0

            async for event in stream:
                event_count += 1
                event_name = event.get("event")
                steps.follow(event)
                _debug_log(f"Event #{event_count}: name={event_name}, event_keys={list(event.keys())}")

                if event_name == "on_chat_model_start":
                    _set_status("MediaMCP is thinking...")
                    state_dict["turn_text"] = ""
                    state_dict["turn_has_tools"] = False

                elif event_name == "on_chat_model_stream":
                    chunk = event.get("data", {}).get("chunk")
                    if not chunk:
                        _debug_log(f"  on_chat_model_stream: empty chunk in event #{event_count}")
                        continue

                    # 1. Process content_blocks (standard LangChain arrival-order format)
                    content_blocks = getattr(chunk, "content_blocks", None) or []
                    _debug_log(
                        f"  chunk: blocks={content_blocks}, "
                        f"content={repr(getattr(chunk, 'content', None))[:80]}, "
                        f"text={repr(getattr(chunk, 'text', None))[:80]}, "
                        f"tc={getattr(chunk, 'tool_calls', None)}"
                    )

                    # Any tool-call signal on this chunk means the current turn
                    # will end with tool calls -> its text is narration, not final.
                    if _chunk_has_tool_calls(chunk):
                        state_dict["turn_has_tools"] = True

                    if content_blocks:
                        for block in content_blocks:
                            b_type = (block.get("type") or "").lower()
                            if b_type in ("reasoning", "thought"):
                                r_piece = block.get("text") or block.get("reasoning") or block.get("thought") or ""
                                if r_piece:
                                    state_dict["reasoning"] += r_piece
                                    _set_status("Thinking...")
                                    with reasoning_placeholder.container():
                                        with st.expander("Reasoning"):
                                            st.markdown(state_dict["reasoning"])
                            elif "tool" in b_type or "function" in b_type:
                                # tool_call_chunk / function_call_chunk -> narration turn
                                state_dict["turn_has_tools"] = True
                            elif b_type == "text":
                                t_piece = block.get("text", "")
                                if t_piece:
                                    _set_status("MediaMCP is responding...")
                                    # Buffer per-turn; routed on model_end / tool_start.
                                    state_dict["turn_text"] += t_piece
                                    live = state_dict["final_answer"] + state_dict["turn_text"]
                                    message_placeholder.markdown(live + "▌")
                            elif block.get("text"):
                                # Unknown block carrying text -> treat as narration candidate
                                t_piece = block.get("text", "")
                                state_dict["turn_text"] += t_piece
                                live = state_dict["final_answer"] + state_dict["turn_text"]
                                message_placeholder.markdown(live + "▌")
                    else:
                        # Fallback for models or chunks without content_blocks
                        reasoning_piece = ""
                        if hasattr(chunk, "reasoning") and chunk.reasoning:
                            reasoning_piece = "".join(str(r) for r in chunk.reasoning) if isinstance(chunk.reasoning, list) else str(chunk.reasoning)
                        elif "reasoning_content" in getattr(chunk, "additional_kwargs", {}):
                            reasoning_piece = str(chunk.additional_kwargs["reasoning_content"] or "")
                        elif "thought" in getattr(chunk, "additional_kwargs", {}):
                            reasoning_piece = str(chunk.additional_kwargs["thought"] or "")

                        if reasoning_piece:
                            state_dict["reasoning"] += reasoning_piece
                            _set_status("Thinking...")
                            with reasoning_placeholder.container():
                                with st.expander("Reasoning"):
                                    st.markdown(state_dict["reasoning"])

                        text_piece = ""
                        if hasattr(chunk, "text") and chunk.text:
                            text_piece = "".join(str(t) for t in chunk.text) if isinstance(chunk.text, list) else str(chunk.text)
                        elif isinstance(chunk.content, str):
                            text_piece = chunk.content
                        elif isinstance(chunk.content, list):
                            text_piece = "".join(
                                item.get("text", "") if isinstance(item, dict) else str(item)
                                for item in chunk.content
                            )

                        if text_piece:
                            _set_status("MediaMCP is responding...")
                            state_dict["turn_text"] += text_piece
                            live = state_dict["final_answer"] + state_dict["turn_text"]
                            message_placeholder.markdown(live + "▌")

                elif event_name == "on_chat_model_end":
                    # A turn ending WITH tool calls carried narration, not the answer.
                    output = (event.get("data") or {}).get("output")
                    try:
                        if output is not None:
                            out_tc = getattr(output, "tool_calls", None) or []
                            out_invalid = getattr(output, "invalid_tool_calls", None) or []
                            if out_tc or out_invalid:
                                state_dict["turn_has_tools"] = True
                            elif isinstance(output, dict) and (
                                output.get("tool_calls") or output.get("function_call")
                            ):
                                state_dict["turn_has_tools"] = True
                    except Exception:
                        pass

                    # Accumulate token usage from this model turn
                    try:
                        usage = _extract_token_usage(output)
                        if usage:
                            tu = state_dict["token_usage"]
                            tu["input_tokens"] += usage.get("input_tokens", 0)
                            tu["output_tokens"] += usage.get("output_tokens", 0)
                            tu["cached_tokens"] += usage.get("cached_tokens", 0)
                            tu["total_tokens"] += usage.get("total_tokens", 0)
                            # How full the model was, which adding up the requests doesn't say.
                            tu["context_tokens"] = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
                            tu["context_limit"] = limit
                            _debug_log(f"  token_usage accumulated: {tu}")
                    except Exception:
                        pass

                    _debug_log(
                        f"  on_chat_model_end: turn_has_tools={state_dict['turn_has_tools']}, "
                        f"turn_text={repr(state_dict.get('turn_text',''))[:200]}"
                    )
                    if state_dict["turn_has_tools"]:
                        _flush_turn_as_monologue()
                    else:
                        _flush_turn_as_final()

                elif event_name == "on_tool_start":
                    # Safety net: if a turn's text hasn't been routed yet (e.g.
                    # missing on_chat_model_end), a starting tool proves it was
                    # narration, not the final answer.
                    if (state_dict.get("turn_text") or "").strip():
                        _flush_turn_as_monologue()
                    elif state_dict.get("turn_has_tools"):
                        state_dict["turn_text"] = ""
                        state_dict["turn_has_tools"] = False
                    tc_id = event.get("run_id") or f"tc_{len(state_dict['tool_calls_data'])}"
                    tc_name = event.get("name", "Tool")
                    tc_args = event.get("data", {}).get("input", {})
                    _debug_log(f"  on_tool_start: name={tc_name}, args={tc_args}, run_id={tc_id}")
                    _set_status(f"{tool_title(tc_name)}...")

                    tc_data = {
                        "id": tc_id,
                        "name": tc_name,
                        "args": tc_args,
                        "output": None,
                        "is_error": False,
                        "status": "running",
                        "started": time.monotonic(),
                    }
                    state_dict["tool_calls_data"][tc_id] = tc_data
                    _render_live_thought_process()

                elif event_name in ("on_tool_end", "on_tool_error"):
                    tc_id = event.get("run_id")
                    raw_output = event.get("data", {}).get("output")
                    _debug_log(f"  on_tool_end: run_id={tc_id}, raw_output={repr(raw_output)[:200]}")
                    clean_output, is_err = _parse_tool_output(raw_output)
                    if event_name == "on_tool_error":
                        clean_output, is_err = str(event.get("data", {}).get("error") or ""), True

                    tc_data = state_dict["tool_calls_data"].get(tc_id)
                    if not tc_data:
                        for item in state_dict["tool_calls_data"].values():
                            if item["status"] == "running":
                                tc_data = item
                                break

                    if tc_data:
                        tc_data["output"] = clean_output
                        tc_data["is_error"] = is_err
                        tc_data["status"] = "error" if is_err else "success"
                        tc_data["seconds"] = round(time.monotonic() - tc_data["started"], 2)

                    _set_status("Analyzing results...")
                    _render_live_thought_process()

            # Stream ended mid-turn (e.g. stop / error): route any leftover text.
            leftover = (state_dict.get("turn_text") or "").strip()
            if leftover:
                if state_dict.get("turn_has_tools") or state_dict["tool_calls_data"]:
                    _flush_turn_as_monologue()
                else:
                    _flush_turn_as_final()

            _debug_log(
                f"stream_agent_response FINISHED loop. Total events: {event_count}, "
                f"raw_final_answer len={len(state_dict['raw_final_answer'])}, "
                f"monologue len={len(state_dict['monologue'])}, "
                f"reasoning len={len(state_dict['reasoning'])}, "
                f"tool_calls count={len(state_dict['tool_calls_data'])}"
            )

        async def answer(state_dict):
            try:
                await stream_agent_response(state_dict)
            except Exception as error:
                if not is_too_long(error):
                    raise
                # It can read less than expected. Go on with less, after the steps that are done.
                learn_limit(config, error)
                state_dict["turn_text"] = ""
                state_dict["turn_has_tools"] = False
                await stream_agent_response(state_dict, going_on="steps" in state_dict)

        _stream_exception = None
        if resume:
            _render_live_thought_process()
        try:
            # Use a fresh loop per request — never reuse the shared init_agent loop.
            # Reusing it crashes with "This event loop is already running" when a
            # second message arrives while the previous stream is still active.
            _run_coro_in_fresh_loop(answer(state))
        except BaseException as e:
            err_name = type(e).__name__
            is_control_signal = any(k in err_name for k in ("Stop", "Rerun", "KeyboardInterrupt", "ScriptControl"))
            _debug_log(f"STREAM EXCEPTION: {err_name}: {e} (is_control_signal={is_control_signal})\n{traceback.format_exc()}")
            if is_control_signal:
                # User stopped the response — mark it and let finally save, then re-raise
                state["stopped"] = True
                state["final_answer"] += "\n\n*(Response stopped by user)*"
                state["raw_final_answer"] += "\n\n*(Response stopped by user)*"
                _stream_exception = e
            elif err_name == "RuntimeError" and "already running" in str(e).lower():
                friendly = "A previous response is still streaming. Please wait or press Stop, then try again."
                state["failed"] = True
                state["raw_final_answer"] += f"\n\n{friendly}"
                state["final_answer"] += f"\n\n{friendly}"
            else:
                # LLM / streaming error — saved as normal chat message only (no st.warning to avoid duplicate)
                friendly = _format_llm_error(e)
                state["failed"] = True
                state["raw_final_answer"] += f"\n\n{friendly}"
                state["final_answer"] += f"\n\n{friendly}"
        finally:
            status_holder.empty()

            # Collapse reasoning expander when finished
            if state["reasoning"]:
                formatted_reasoning = "\n".join(
                    [f"> {line}" for line in state["reasoning"].strip().split("\n")]
                )
                reasoning_placeholder.empty()
                with reasoning_placeholder.container():
                    with st.expander("Reasoning"):
                        st.markdown(formatted_reasoning)

            # Prepare serializable tool calls
            serializable_tool_calls = [
                {
                    "id": tc.get("id"),
                    "name": tc.get("name"),
                    "args": tc.get("args"),
                    "output": tc.get("output"),
                    "is_error": tc.get("is_error", False),
                    "status": finished_state(tc),
                    "seconds": tc.get("seconds"),
                }
                for tc in state["tool_calls_data"].values()
            ]

            final_answer = state["raw_final_answer"].strip()
            monologue = state["monologue"].strip()
            _debug_log(
                f"FINALLY: raw_final_answer={repr(state['raw_final_answer'])}, "
                f"monologue={repr(state['monologue'])}, "
                f"reasoning={repr(state['reasoning'])}, "
                f"serializable_tool_calls={len(serializable_tool_calls)}"
            )

            if not final_answer:
                if state["reasoning"].strip():
                    # Reasoning content was the actual response (edge case: model responded
                    # entirely inside a reasoning block without emitting a separate text turn)
                    final_answer = state["reasoning"].strip()
                    state["reasoning"] = ""  # Don't double-render it
                elif serializable_tool_calls:
                    final_answer = "I have executed the requested tools and completed your request."
                else:
                    final_answer = "I processed your request, but no response text was returned."

            _debug_log(f"FINALLY: calculated final_answer={repr(final_answer)}")


            # Thought process: pre/inter-tool narration + tool calls (never final text)
            # Closed after final response — open only live while streaming.
            if monologue or serializable_tool_calls:
                tool_calls_placeholder.empty()
                with tool_calls_placeholder.container():
                    render_thought_process(monologue, serializable_tool_calls)

            # Collect final provider/model and token usage for metadata
            cfg_now = load_config()
            asst_provider = getattr(cfg_now, "llm_provider", "") or ""
            asst_model = getattr(cfg_now, "llm_model", "") or ""
            tu = state.get("token_usage") or {}
            asst_token_usage = tu if any(tu.values()) else None

            # Persist to in-memory session state
            assistant_msg = {
                "role": "assistant",
                "content": final_answer,
                "reasoning": state["reasoning"],
                "monologue": monologue,
                "tool_calls": serializable_tool_calls,
                "timestamp": datetime.datetime.now().strftime("%B %d, %Y %H:%M:%S"),
                "provider": asst_provider,
                "model": asst_model,
                "token_usage": asst_token_usage,
                "failed": state["failed"],
                "steps": save_steps(state["steps"].finished()) if state["failed"] and "steps" in state else None,
            }
            st.session_state.messages.append(assistant_msg)

            # Render info hover button (model, provider, token counts)
            with message_placeholder.container():
                _render_content_inline(final_answer, "live")
                _render_message_info_button(assistant_msg)

            # Persist to SQLite
            active_session_id = st.session_state.get("active_session_id")
            if active_session_id:
                assistant_msg["id"] = chat_store.add_message(
                    session_id=active_session_id,
                    role="assistant",
                    content=final_answer,
                    reasoning=state["reasoning"],
                    tool_calls=serializable_tool_calls,
                    monologue=monologue,
                    provider=asst_provider,
                    model=asst_model,
                    token_usage=asst_token_usage,
                )
                if state["failed"]:
                    chat_store.mark_failed(assistant_msg["id"], assistant_msg["steps"])
                if resume and resume.get("id"):
                    chat_store.delete_message(resume["id"])

            if _stream_exception:
                raise _stream_exception


def _with_note(note: str, content: Any) -> Any:
    """The first message, after what the model should know about the ones before it."""
    if isinstance(content, str):
        return note + content
    return [{"type": "text", "text": note}, *content]


def _format_message_for_agent(msg: Dict[str, Any], images: set = frozenset()) -> Any:
    """
    Format message for agent consumption: when it was sent, what is attached, and
    the text. Only the user's messages, since models copy what theirs look like.
    Attachments listed in `images` are included for the model to look at.
    """
    if msg.get("role") != "user":
        return msg.get("content", "")

    text = msg.get("content") or ""
    if msg.get("timestamp"):
        text = f"[Sent {msg['timestamp']}]\n{text}"

    uploaded = msg.get("file_path")
    if uploaded and uploaded != "None" and uploaded != ["None"]:
        files = uploaded if isinstance(uploaded, list) else [uploaded]
        uploaded_txt = "".join(f"\n  - {shown(f)}" for f in files)
        blocks = [image_block(p) for p in attached_images(msg) if p in images]
        blocks = [b for b in blocks if b]
        if not all(is_copy(f) for f in files):
            uploaded_txt += "\n  (the user's own files, not copies)"
        if all(can_read(f) for f in files):
            uploaded_txt += (
                "\n  You may read them at exactly these paths, even outside the allowed folders. "
                "Don't look for them anywhere else."
            )
        seen = ""
        if blocks:
            seen = "- The attached images are included below, so look at them directly.\n"
            left_out = [shown(p) for p in attached_images(msg) if p not in images]
            if left_out:
                seen = (
                    f"- {len(blocks)} of the attached images are included below. These are not, so look "
                    f"at them with inspect_image if you need them: {', '.join(left_out)}\n"
                )
        text = (
            f"{text}\n"
            f"---\n"
            f"- Attached files:{uploaded_txt}\n"
            f"{seen}"
        )
        return [{"type": "text", "text": text}, *blocks] if blocks else text
    return text
