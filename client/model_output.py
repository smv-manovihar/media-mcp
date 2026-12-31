"""Reads what models and tools give back. Each provider words the same things in its own way."""
import ast
import json
import re
from typing import Any, Dict, Iterator, Optional, Tuple

from config.key_store import redact

THINKING, TEXT = "thinking", "text"


# --- A piece of an answer, while it arrives ---


def read_chunk(chunk: Any) -> Iterator[Tuple[str, str]]:
    """The pieces in it, in order: THINKING or TEXT, and the words."""
    blocks = getattr(chunk, "content_blocks", None) or []
    if not blocks:
        yield from _read_plain(chunk)
    for block in blocks:
        kind = (block.get("type") or "").lower()
        if kind in ("reasoning", "thought"):
            words = block.get("text") or block.get("reasoning") or block.get("thought")
            if words:
                yield THINKING, words
        elif "tool" not in kind and "function" not in kind and block.get("text"):
            yield TEXT, block["text"]


def _read_plain(chunk: Any) -> Iterator[Tuple[str, str]]:
    """For models whose pieces have no content_blocks."""
    more = getattr(chunk, "additional_kwargs", {})
    thinking = _joined(getattr(chunk, "reasoning", None)) or str(
        more.get("reasoning_content", more.get("thought")) or ""
    )
    if thinking:
        yield THINKING, thinking
    text = _joined(getattr(chunk, "text", None)) or _joined(chunk.content)
    if text:
        yield TEXT, text


def _joined(content: Any) -> str:
    if isinstance(content, list):
        return "".join(item.get("text", "") if isinstance(item, dict) else str(item) for item in content)
    return str(content or "")


def wants_tools(message: Any) -> bool:
    """Whether the model asks for tools in this message or piece, so its text isn't the answer."""
    if isinstance(message, dict):
        return bool(message.get("tool_calls") or message.get("function_call"))
    more = getattr(message, "additional_kwargs", None) or {}
    return bool(
        any(getattr(message, name, None) for name in ("tool_calls", "tool_call_chunks", "invalid_tool_calls"))
        or any(more.get(name) for name in ("tool_calls", "function_call", "tool_call_chunks"))
        or any(
            "tool" in kind or "function" in kind
            for kind in ((b.get("type") or "").lower() for b in getattr(message, "content_blocks", None) or [])
        )
    )


# --- Tokens ---


def token_usage(message: Any) -> Optional[Dict[str, int]]:
    """How many tokens a request took: sent, received, reused from an earlier one, and together."""
    if message is None:
        return None
    if isinstance(message, dict):
        counted = message.get("usage_metadata")
        reported = message.get("response_metadata") or message.get("usage") or {}
    else:
        counted = getattr(message, "usage_metadata", None)
        reported = getattr(message, "response_metadata", None) or {}

    sent = received = total = reused = 0
    if isinstance(counted, dict):
        sent, received = counted.get("input_tokens") or 0, counted.get("output_tokens") or 0
        total = counted.get("total_tokens") or 0
        reused = _first(counted.get("input_token_details"), "cache_read", "cached_tokens")
    if not (sent or received):
        usage = _first(reported, "token_usage", "usage", "usage_metadata") or reported
        if isinstance(usage, dict):
            sent = _first(usage, "prompt_tokens", "prompt_token_count", "input_tokens")
            received = _first(usage, "completion_tokens", "candidates_token_count", "output_tokens")
            total = _first(usage, "total_tokens", "total_token_count")
            details = usage.get("prompt_tokens_details") or usage.get("input_token_details")
            reused = _first(details, "cached_tokens", "cache_read") or _first(
                usage, "cached_content_token_count", "cache_read_input_tokens"
            )
    total = total or sent + received
    if not (total or reused):
        return None
    return {
        "input_tokens": int(sent), "output_tokens": int(received),
        "cached_tokens": int(reused), "total_tokens": int(total),
    }


def _first(values: Any, *names: str) -> Any:
    values = values if isinstance(values, dict) else {}
    return next((values[name] for name in names if values.get(name)), 0)


# --- Results of tools ---


def read_result(output: Any) -> Tuple[Any, bool]:
    """What a tool returned, without the wrapping of LangChain and MCP, and whether it is an error."""
    if output is None:
        return "", False
    if hasattr(output, "content"):
        # MCP marks a failed call on the message itself, not in its text.
        result, is_error = read_result(output.content)
        return result, getattr(output, "status", None) == "error" or is_error
    if isinstance(output, str):
        return _read_text(output.strip())
    if isinstance(output, list):
        if not output:
            return "", False
        if any(isinstance(item, dict) and "text" in item and ("type" in item or "id" in item) for item in output):
            texts = [item["text"] if isinstance(item, dict) and "text" in item else item for item in output]
            return read_result("\n".join(t if isinstance(t, str) else json.dumps(t) for t in texts))
        return output, False
    if isinstance(output, dict):
        return output, bool(
            "error" in output or "is_error" in output
            or output.get("status") in ("error", "failed") or output.get("success") is False
        )
    return output, False


def _read_text(text: str) -> Tuple[Any, bool]:
    ends = (text[:1], text[-1:])
    # Python's way of writing a list or dictionary, and then JSON's.
    for looks_like, load in (
        ((text[:2], text[-2:]) in (("[{", "}]"), ("{'", "'}"), ("['", "']")), ast.literal_eval),
        (ends in (("{", "}"), ("[", "]")), json.loads),
    ):
        if looks_like:
            try:
                return read_result(load(text))
            except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
                pass
    return text, bool(re.match(r"(error|failed|exception|traceback)\b", text, re.IGNORECASE))


# --- Errors ---


_RATE_LIMIT = re.compile(
    r"429|rate limit|ratelimit|too many requests|resource_exhausted|quota"
    r"|generate_content_free_tier_requests|generaterequestsperday",
    re.IGNORECASE,
)


def explain_error(error: BaseException) -> str:
    """What went wrong with a request to the model, and what helps."""
    kind, text = type(error).__name__, redact(str(error))
    if _RATE_LIMIT.search(f"{kind}: {text}"):
        return "Rate limit exceeded. Please wait a minute or try a different model."
    if kind == "GraphRecursionError":
        return "I used a lot of tools without getting to an answer, so I stopped. Try again, or ask for a smaller step."
    if re.search(r"\b(503|529)\b|UNAVAILABLE|overloaded", text):
        return "The model is overloaded right now. This is usually over quickly, so try again in a moment."
    if re.search(r"\b401\b|API[ _]key not valid|API_KEY_INVALID|invalid[ _x-]*api[ _-]key", text, re.IGNORECASE):
        return "The provider didn't accept your API key. Check it under AI > Provider & Credentials in the sidebar."
    return f"Model request failed ({kind}): {text}"
