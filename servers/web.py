"""Web server: search the web and extract readable content from pages."""
from __future__ import annotations
import asyncio
import time
import nltk
import requests
import re
import math
from datetime import datetime
from bs4 import BeautifulSoup
from ddgs import DDGS
from fastmcp import Client
from urllib.parse import quote, urlparse
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any, Dict, List, Literal, Tuple
from mcp.server import MCPServer
from pydantic import Field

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
MAX_PAGE_CHARS = 50_000  # How much of a page is searched for the answer.
MAX_EXTRACT_CHARS = 1200
MAX_ANSWER_CHARS = 800
MAX_SENTENCES = 6
MAX_EXCERPT_PER_SOURCE = 300


# In the order they are tried.
EXA_URL = "https://mcp.exa.ai/mcp"
SEARCH_ENGINES = ("exa", "yahoo", "duckduckgo", "brave", "mojeek", "startpage")
ENGINE_PAUSE = 120  # Seconds.


# --- State Management ---
_domain_last_request: Dict[str, float] = {}
_engine_paused_until: Dict[str, float] = {}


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
def _search_exa(query: str, max_results: int) -> List[Dict[str, str]]:
    """
    Exa's public MCP server: made for programs and usable without a key, up to a
    limit. Its results include the relevant parts of each page.
    """

    async def ask():
        async with Client(EXA_URL, timeout=20, init_timeout=10) as client:
            return await client.call_tool(
                "web_search_exa", {"query": query, "numResults": max_results}
            )

    try:
        text = "\n".join(b.text for b in asyncio.run(ask()).content if b.type == "text")
    except Exception as e:
        print(f"-> exa: {type(e).__name__}: {e}")
        return []

    results = []
    for entry in re.split(r"\n+---\n+(?=Title: )", text):
        fields = dict(re.findall(r"^(Title|URL|Published): (.+)$", entry.partition("\nHighlights:")[0], re.M))
        passages = entry.partition("\nHighlights:")[2].strip()
        if fields.get("URL", "").startswith(("http://", "https://")):
            results.append({
                "title": fields.get("Title", ""),
                "href": fields["URL"],
                "snippet": " ".join(passages.split()),
                "text": passages,
                "published": fields.get("Published", "")[:10],
            })
    return results


def _search_engine(engine: str, query: str, max_results: int) -> List[Dict[str, str]]:
    """Results from one engine. Empty when it finds nothing or refuses to answer."""
    if engine == "exa":
        return _search_exa(query, max_results)
    try:
        found = DDGS(timeout=DEFAULT_TIMEOUT).text(query, max_results=max_results, backend=engine)
    except Exception as e:  # ddgs also raises this way when there are no results.
        print(f"-> {engine}: {e}")
        return []
    return [
        {"title": r.get("title", ""), "href": r["href"], "snippet": r.get("body", "")}
        for r in found
        if r.get("href", "").startswith(("http://", "https://"))  # Some give broken links.
    ]


def _search_wikipedia(query: str, max_results: int) -> List[Dict[str, str]]:
    """Wikipedia's own search, which is open to programs."""
    try:
        reply = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={"action": "query", "list": "search", "srsearch": query,
                    "srlimit": max_results, "format": "json"},
            headers={"User-Agent": web_pages.USER_AGENT},
            timeout=DEFAULT_TIMEOUT,
        )
        reply.raise_for_status()
        found = reply.json().get("query", {}).get("search", [])
    except (requests.RequestException, ValueError) as e:
        print(f"-> wikipedia: {type(e).__name__}")
        return []
    return [
        {
            "title": f"{r['title']} - Wikipedia",
            "href": "https://en.wikipedia.org/wiki/" + quote(r["title"].replace(" ", "_")),
            "snippet": BeautifulSoup(r.get("snippet", ""), "html.parser").get_text(),
        }
        for r in found
    ]


def search_web(query: str, max_results: int = 10) -> Tuple[List[Dict[str, str]], str]:
    """
    Search with the first engine that answers. Returns the results and its name.
    The engines often refuse programs, so one that gives nothing is left alone
    for a while: asking again straight away only makes them refuse for longer.
    """
    for engine in SEARCH_ENGINES:
        if time.monotonic() < _engine_paused_until.get(engine, 0):
            continue
        results = _search_engine(engine, query, max_results)
        if results:
            return results, engine
        _engine_paused_until[engine] = time.monotonic() + ENGINE_PAUSE
    return _search_wikipedia(query, max_results), "wikipedia"


@mcp.tool(annotations=READ_ONLY)
def extract_relevant_content(
    url: str,
    query: Annotated[str, Field(description="What to look for on the page")],
    max_chars: Annotated[int, Field(description="Most characters to return")] = MAX_EXTRACT_CHARS,
) -> Dict[str, Any]:
    """Get only the sentences of a web page that match a query. Use web_fetch to read the page itself."""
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
            return {"error": "The page has no readable text; it may need JavaScript to load."}

        full_text = full_text[:MAX_PAGE_CHARS]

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
                if not final_text:  # Text without full stops is one long sentence.
                    final_text = next_sentence[:max_chars]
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
    format: Annotated[
        Literal["markdown", "text", "html"], Field(description="'html' is cleaned up as well")
    ] = "markdown",
    start: Annotated[int, Field(description="Character to start reading from")] = 0,
    max_chars: Annotated[int, Field(description="Characters to return, 200-4000")] = 2000,
    refresh: Annotated[bool, Field(description="Download again instead of using the saved copy")] = False,
) -> Dict[str, Any]:
    """
    Read a web page without menus, scripts and other clutter. Use extract_relevant_content
    for a quick answer from it.
    The whole page is saved to 'file' until 'expires', and only one part is returned.
    To read more, call this again with the same url and format, and 'start' set to
    'next_start' (null at the end) or to the start of one of the 'sections'.
    read_file can open the saved file too.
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
            "file": file.as_posix(),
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
    max_results: Annotated[int, Field(description="1-5")] = 3,
    max_chars: Annotated[int, Field(description="Length of the answer, 200-1200")] = MAX_ANSWER_CHARS,
) -> Dict[str, Any]:
    """Search the web. Returns an 'answer' made of quotes from the results, and the 'sources' to cite or to read with web_fetch."""
    max_results = max(1, min(int(max_results), 5))
    max_chars = max(200, min(int(max_chars), 1200))
    print(f"-> web_search: '{query}' (max_results={max_results}, max_chars={max_chars})")
    try:
        results, engine = search_web(query=query, max_results=max_results)
        if not results:
            return {
                "error": "The search engines are refusing automatic searches right now, and Wikipedia "
                "has nothing on this. Tell the user the search didn't work. If you know a page that "
                "has the answer, read it with web_fetch."
            }

        # Read the pages at the same time, so a slow one doesn't hold up the rest.
        with ThreadPoolExecutor(max_workers=len(results)) as pool:
            pages = list(pool.map(
                lambda r: {"content": r["text"]} if r.get("text") else extract_relevant_content(
                    url=r["href"], query=query, max_chars=MAX_EXTRACT_CHARS
                ),
                results,
            ))

        # Collect sentences from the pages, or from the search result when a page can't be read.
        corpus_sentences: List[Tuple[str, str, int, int]] = []
        # Format: (url, sentence_text, sentence_index, result_rank)

        for rank, (res, page) in enumerate(zip(results, pages)):
            text = page.get("content") or res["snippet"]
            sentences = nltk.sent_tokenize(text)

            # Limit sentences per source
            for idx, sent in enumerate(sentences[:20]):  # Increased from 10 per source
                if len(sent) > 20:  # Skip short sentences
                    corpus_sentences.append((res["href"], sent, idx, rank))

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
                room = max_chars - len(final_text) - 2
                if len(s) > room:
                    if room > 100:  # Text without full stops is one long sentence.
                        final_text += s[:room].strip() + "..."
                    break
                final_text += s.strip() + " "

            if url not in used_urls:
                used_urls.append(url)

            if len(final_text) >= max_chars:
                break

        final_text = final_text.strip()

        # List every result, best first, so the agent can open any of them.
        sources_out = [
            {
                "title": res["title"] or res["href"][:50],
                "href": res["href"],
                "excerpt": res["snippet"][:MAX_EXCERPT_PER_SOURCE]
                + ("..." if len(res["snippet"]) > MAX_EXCERPT_PER_SOURCE else ""),
                **({"published": res["published"]} if res.get("published", "")[:1].isdigit() else {}),
            }
            for res in sorted(results, key=lambda r: r["href"] not in used_urls)
        ]

        output = {"query": query, "answer": final_text, "sources": sources_out}
        if engine == "wikipedia":
            output["note"] = (
                "Other search engines refused, so these results are from Wikipedia only. If they "
                "don't answer the question, say that the search didn't work instead of guessing."
            )
        return output

    except Exception as e:
        return {"error": f"web_search failed: {str(e)}"}


# Pages that expired while the app was closed.
web_pages.remove_expired()
