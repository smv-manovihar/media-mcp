"""Web server: search the web and extract readable content from pages."""
from __future__ import annotations
import time
import traceback
import nltk
import re
import math
from datetime import datetime
from bs4 import BeautifulSoup
from ddgs import DDGS
from urllib.parse import urlparse
from typing import Dict, Any, Generator, List, Literal, Tuple
from mcp.server import MCPServer

from servers.access import READ_ONLY
from utils import web_pages


mcp = MCPServer("web", title="Web Search", log_level="WARNING")


# --- NLTK Setup ---
try:
    nltk.data.find("tokenizers/punkt")
except Exception:
    print("First-time setup: Downloading NLTK 'punkt' model...")
    nltk.download("punkt")


try:
    nltk.data.find("corpora/stopwords")
except Exception:
    nltk.download("stopwords")


from nltk.corpus import stopwords


# --- Configuration ---
DEFAULT_TIMEOUT = 10
MIN_DELAY_BETWEEN_REQUESTS = 1.0

# Context-friendly limits to protect LLM context window
MAX_EXTRACT_CHARS = 1200
MAX_ANSWER_CHARS = 800
MAX_SENTENCES = 6
MAX_EXCERPT_PER_SOURCE = 150


# --- State Management ---
_domain_last_request: Dict[str, float] = {}


# --- Helper Functions ---
def _get_domain(url: str) -> str | None:
    """Extracts the network location (domain) from a URL."""
    try:
        return urlparse(url).netloc.lower()
    except Exception:
        return None


def _enforce_request_delay(url: str) -> None:
    """Waits if necessary to respect MIN_DELAY_BETWEEN_REQUESTS for a domain."""
    domain = _get_domain(url)
    if not domain:
        return

    now = time.time()
    last_request_time = _domain_last_request.get(domain, 0)
    elapsed = now - last_request_time

    if elapsed < MIN_DELAY_BETWEEN_REQUESTS:
        time.sleep(MIN_DELAY_BETWEEN_REQUESTS - elapsed)

    _domain_last_request[domain] = time.time()


def _tokenize_words(text: str) -> List[str]:
    """Tokenize text, removing stopwords."""
    tokens = re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?", text.lower())
    return [t for t in tokens if t and t not in STOPWORDS]


STOPWORDS = set(stopwords.words("english"))


# --- Agent Tools ---
@mcp.tool(annotations=READ_ONLY)
def current_datetime():
    """Get the current date and time."""
    return {"date": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def search_web(query: str, max_results: int = 10) -> Dict[str, Any]:
    """Performs a web search using DuckDuckGo."""
    print(f"-> Searching for: '{query}'")
    try:
        results_generator: Generator[Dict[str, str], None, None] = DDGS(
            timeout=DEFAULT_TIMEOUT
        ).text(query=query, max_results=max_results)
        results = [
            {
                "title": r.get("title", ""),
                "href": r.get("href", ""),
                "snippet": r.get("body", ""),
            }
            for r in results_generator
        ]
        return {"results": results}
    except Exception as e:
        return {
            "error": f"search_web failed: {str(e)}",
            "trace": traceback.format_exc(),
        }


@mcp.tool(annotations=READ_ONLY)
def extract_relevant_content(
    url: str, query: str, max_chars: int = MAX_EXTRACT_CHARS
) -> Dict[str, Any]:
    """
    Scrapes a webpage and extracts the most relevant sentences based on a query.
    Optimized to reduce memory footprint.
    """
    print(f"-> Extracting content from '{url}'")
    try:
        _enforce_request_delay(url)
        body, _, charset, _ = web_pages.download(url)
        soup = BeautifulSoup(body, "html.parser", from_encoding=charset or None)

        # Remove non-content tags
        tags_to_remove = [
            "script",
            "style",
            "header",
            "footer",
            "nav",
            "aside",
            "form",
            "a",
        ]
        for element in soup(tags_to_remove):
            element.decompose()

        full_text = " ".join(soup.stripped_strings)
        if not full_text:
            return {"url": url, "content": "No text content found."}

        # Early truncation to save memory
        if len(full_text) > max_chars * 3:
            full_text = full_text[: max_chars * 3]

        sentences = nltk.sent_tokenize(full_text)
        query_words = set(word.lower() for word in query.split())

        # Score only promising sentences
        scored_sentences = []
        for i, sentence in enumerate(sentences):
            if len(sentence) < 20:  # Skip very short sentences
                continue
            sentence_words = set(word.lower() for word in nltk.word_tokenize(sentence))
            score = len(query_words.intersection(sentence_words))
            if score > 0:
                scored_sentences.append((score, i, sentence))
                if len(scored_sentences) >= 40:  # Increased candidates from 20

                    break

        if not scored_sentences:
            return {"url": url, "content": full_text[:max_chars]}

        scored_sentences.sort(key=lambda x: x[0], reverse=True)

        # Include top scored + context
        final_sentences = {}
        for score, index, sentence in scored_sentences[:16]:  # Increased from 8
            final_sentences[index] = sentence
            if index > 0 and (index - 1) not in final_sentences:
                final_sentences[index - 1] = sentences[index - 1]
            if index < len(sentences) - 1 and (index + 1) not in final_sentences:
                final_sentences[index + 1] = sentences[index + 1]

        # Build final text within limit
        sorted_indices = sorted(final_sentences.keys())
        final_text = ""
        for index in sorted_indices:
            next_sentence = final_sentences[index]
            if len(final_text) + len(next_sentence) + 1 > max_chars:
                break
            final_text += next_sentence + " "

        return {"url": url, "content": final_text.strip()}

    except web_pages.PageError as e:
        return {"error": str(e)}
    except Exception as e:
        return {"error": f"Extraction failed: {str(e)}"}


@mcp.tool(annotations=READ_ONLY)
def web_fetch(
    url: str,
    format: Literal["markdown", "text", "html"] = "markdown",
    start: int = 0,
    max_chars: int = 2000,
    refresh: bool = False,
) -> Dict[str, Any]:
    """
    Fetch a web page without menus, scripts and other clutter. Use this to read a page
    in full; use extract_relevant_content for a quick answer from it.
    The whole page is saved to a file and only one part is returned at a time.
    To read more, call this again with the same url and format and 'start' set to
    'next_start' or to the start of a section. The saved file also works with read_file.
    Args:
    - url (str, required): Address of the page.
    - format (str, optional): 'markdown' (default), 'text' or 'html' (cleaned HTML).
    - start (int, optional): Character to start reading from (default: 0).
    - max_chars (int, optional): Characters to return, 200-4000 (default: 2000).
    - refresh (bool, optional): Download again instead of using the saved copy.
    Returns: Dict with 'content', 'next_start' (null at the end), 'total_chars', 'file',
      'expires' (when the file is deleted), and on the first part of a markdown page
      'sections' (headings and where they start).
    """
    try:
        file, text = web_pages.get_page(url, format, refresh)
        start = max(0, start)
        end = start + max(200, min(max_chars, 4000))
        expires = file.stat().st_mtime + web_pages.CACHE_SECONDS
        result = {
            "url": url,
            "content": text[start:end],
            "start": start,
            "next_start": end if end < len(text) else None,
            "total_chars": len(text),
            "file": str(file),
            "expires": datetime.fromtimestamp(expires).strftime("%Y-%m-%d %H:%M"),
        }
        if format == "markdown" and start == 0 and end < len(text):
            result["sections"] = web_pages.find_sections(text)
        return result
    except web_pages.PageError as e:
        return {"error": str(e)}
    except Exception as e:
        return {"error": f"web_fetch failed: {str(e)}"}


@mcp.tool(annotations=READ_ONLY)
def web_search(
    query: str,
    max_results: int = 3,
    max_chars: int = MAX_ANSWER_CHARS,
) -> Dict[str, Any]:
    """
    Search the web, scrape top results, and synthesize an extractive answer.
    Optimized with strict bounds to minimize LLM context length.

    Returns:
      {
        "query": query,
        "answer": "<synthesized summary>",
        "sources": [{"title": ..., "href": ..., "excerpt": ...}, ...]
      }
    """
    max_results = max(1, min(int(max_results), 5))
    max_chars = max(200, min(int(max_chars), 1200))
    print(f"-> web_search: '{query}' (max_results={max_results}, max_chars={max_chars})")
    try:
        search_results = search_web(query=query, max_results=max_results)
        if "error" in search_results:
            return {"error": search_results["error"]}

        results = search_results.get("results", [])
        if not results:
            return {"query": query, "answer": "", "sources": []}

        # Collect sentences from scraped content
        corpus_sentences: List[Tuple[str, str, int, int]] = []
        # Format: (url, sentence_text, sentence_index, result_rank)

        for rank, res in enumerate(results):
            url = res.get("href") or ""
            if not url:
                continue

            extracted = extract_relevant_content(
                url=url, query=query, max_chars=MAX_EXTRACT_CHARS
            )
            if "error" in extracted:
                continue

            excerpt = extracted.get("content", "")
            sentences = nltk.sent_tokenize(excerpt)

            # Limit sentences per source
            for idx, sent in enumerate(sentences[:20]):  # Increased from 10 per source
                if len(sent) > 20:  # Skip short sentences
                    corpus_sentences.append((url, sent, idx, rank))

        if not corpus_sentences:
            return {"query": query, "answer": "", "sources": []}

        # Build IDF for scoring
        N = len(corpus_sentences)
        df: Dict[str, int] = {}
        sentence_tokens: List[List[str]] = []

        for _url, sent, _idx, _rank in corpus_sentences:
            tokens = [
                t
                for t in re.findall(r"[A-Za-z0-9]+", sent.lower())
                if t not in STOPWORDS
            ]
            sentence_tokens.append(tokens)
            unique_tokens = set(tokens)
            for t in unique_tokens:
                df[t] = df.get(t, 0) + 1

        def idf(token: str) -> float:
            return math.log((N + 1) / (1 + df.get(token, 0))) + 1.0

        # Score sentences
        query_tokens = [
            t for t in re.findall(r"[A-Za-z0-9]+", query.lower()) if t not in STOPWORDS
        ]
        query_token_set = set(query_tokens)

        scored: List[Tuple[float, int, str, str, int]] = []
        for i, (url, sent, idx, rank) in enumerate(corpus_sentences):
            tokens = sentence_tokens[i]
            tf: Dict[str, int] = {}
            for t in tokens:
                tf[t] = tf.get(t, 0) + 1

            overlap_score = sum(tf.get(qt, 0) * idf(qt) for qt in query_token_set)

            # Bonuses
            pos_bonus = 1.0 / (1 + idx)
            rank_bonus = 1.0 / (1 + rank)
            score = overlap_score * 2.0 + pos_bonus * 0.5 + rank_bonus * 0.5

            scored.append((score, i, url, sent, rank))

        # Select top sentences
        scored.sort(key=lambda x: x[0], reverse=True)
        top_sentences = scored[:MAX_SENTENCES]

        # Group by URL for coherence
        grouped_by_url: Dict[str, List[Tuple[float, int, str, int]]] = {}
        for score, orig_idx, url, sent, rank in top_sentences:
            grouped_by_url.setdefault(url, []).append((score, orig_idx, sent, rank))

        # Order groups by avg score and rank
        groups: List[Tuple[float, int, str, List[str]]] = []
        for url, items in grouped_by_url.items():
            avg_score = sum(it[0] for it in items) / len(items)
            group_rank = min(it[3] for it in items)
            items_sorted = sorted(items, key=lambda x: x[1])
            sentences_ordered = [it[2] for it in items_sorted]
            groups.append((avg_score, group_rank, url, sentences_ordered))

        groups.sort(key=lambda x: (-x[0], x[1]))

        # Build final answer within character limit
        final_text = ""
        used_urls: List[str] = []

        for avg_score, group_rank, url, sents in groups:
            for s in sents:
                if len(final_text) + len(s) + 2 > max_chars:
                    break
                final_text += s.strip() + " "

            if url not in used_urls:
                used_urls.append(url)

            if len(final_text) >= max_chars:
                break

        final_text = final_text.strip()

        # Build compact sources with increased excerpt length
        sources_out = []
        for url in used_urls:
            match = next((r for r in results if r.get("href") == url), None)
            title = match.get("title", url[:50]) if match else url[:50]

            # Use snippet from search results plus a bit more if available
            snippet = match.get("snippet", "")[:MAX_EXCERPT_PER_SOURCE] if match else ""

            sources_out.append(
                {
                    "title": title,
                    "href": url,
                    "excerpt": snippet
                    + ("..." if len(snippet) >= MAX_EXCERPT_PER_SOURCE else ""),
                }
            )

        return {"query": query, "answer": final_text, "sources": sources_out}

    except Exception as e:
        return {"error": f"web_search failed: {str(e)}"}


# Pages that expired while the app was closed.
web_pages.remove_expired()
