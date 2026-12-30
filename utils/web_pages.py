"""Download web pages, clean them up and keep them in a cache that expires."""
import hashlib
import ipaddress
import os
import re
import socket
import time
from pathlib import Path
from typing import List, Tuple
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from markdownify import markdownify

from config.settings import WEB_CACHE_DIR

CACHE_SECONDS = 24 * 60 * 60
MAX_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 5
TIMEOUT = 15
USER_AGENT = "Mozilla/5.0 (compatible; MediaMCP/1.0)"
EXTENSIONS = {"markdown": ".md", "text": ".txt", "html": ".html"}
# Page furniture and code that isn't part of what the page says.
CLUTTER = ("script, style, noscript, template, svg, iframe, nav, header, footer, aside, "
           "form, button, [hidden], [role=navigation], [role=search], [role=banner]")


class PageError(Exception):
    """The page can't be used; the message tells the agent why."""


def _check_address(url: str) -> None:
    """Allow only public addresses, so a page can't point the agent at local services."""
    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise PageError("That isn't a valid address.") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PageError("The address must start with http:// or https://.")
    try:
        found = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise PageError(f"There is no website at {parts.hostname}.") from None
    if not all(ipaddress.ip_address(entry[4][0].split("%")[0]).is_global for entry in found):
        raise PageError("Addresses on this computer or the local network are blocked.")


def download(url: str) -> Tuple[bytes, str, str, str]:
    """Fetch a public address. Returns the body, content type, charset and final address."""
    for _ in range(MAX_REDIRECTS + 1):
        _check_address(url)
        try:
            with requests.get(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/*;q=0.9,*/*;q=0.5"},
                timeout=TIMEOUT,
                allow_redirects=False,
                stream=True,
            ) as reply:
                if reply.is_redirect:
                    url = urljoin(url, reply.headers["Location"])
                    continue
                _check_reply(reply)
                body = b""
                for chunk in reply.iter_content(64 * 1024):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise PageError("The page is larger than 10 MB.")
        except requests.RequestException as error:
            raise PageError(f"The page didn't load: {type(error).__name__}.") from error
        kind, _, options = reply.headers.get("Content-Type", "text/html").partition(";")
        charset = re.search(r"charset=[\"']?([\w-]+)", options, re.IGNORECASE)
        return body, kind.strip().lower(), charset.group(1) if charset else "", url
    raise PageError("The page redirects too many times.")


def _check_reply(reply: requests.Response) -> None:
    if reply.headers.get("cf-mitigated") == "challenge" or reply.status_code in (401, 403, 429):
        raise PageError(
            f"This site doesn't allow automated access (HTTP {reply.status_code}). "
            "Don't retry; use another source or ask the user to open it."
        )
    if reply.status_code >= 400:
        raise PageError(f"The site answered with an error (HTTP {reply.status_code}).")


def clean_page(html, url: str, charset: str = "") -> BeautifulSoup:
    """Keep only the main content, with links that work outside the page."""
    options = {"from_encoding": charset} if charset and isinstance(html, bytes) else {}
    soup = BeautifulSoup(html, "html.parser", **options)
    page = soup.body or soup
    main = page.select_one("main, [role=main]") or page.find("article")
    # Some sites only wrap a teaser in <article>, so check it has most of the text.
    if main and len(main.get_text()) > 500:
        page = main
    title = soup.title.get_text(strip=True) if soup.title else ""
    for tag in page.select(CLUTTER):
        # A header can hold the headline, which is worth keeping.
        headline = tag.find("h1") if tag.name == "header" else None
        if headline:
            tag.insert_before(headline.extract())
        tag.decompose()
    for link in page.find_all("a"):
        if link.get_text(strip=True) in ("\u00b6", "#"):  # A heading's link to itself.
            link.decompose()
        else:
            del link["title"]
    for tag, attribute in (("a", "href"), ("img", "src")):
        for element in page.find_all(tag):
            target = element.get(attribute) or ""
            if target.startswith(("data:", "javascript:")) or (tag == "img" and not target):
                element.unwrap() if tag == "a" else element.decompose()
            elif target:
                try:
                    element[attribute] = urljoin(url, target)
                except ValueError:
                    pass
    if title and not page.find("h1"):
        heading = soup.new_tag("h1")
        heading.string = title
        page.insert(0, heading)
    return page


def convert(body: bytes, kind: str, charset: str, url: str, page_format: str) -> str:
    """Turn a downloaded page into the format the agent asked for."""
    if kind not in ("text/html", "application/xhtml+xml"):
        if not (kind.startswith("text/") or kind.endswith(("json", "xml", "yaml"))):
            raise PageError(f"This is a file ({kind}), not a web page.")
        try:
            return body.decode(charset or "utf-8", errors="replace")
        except LookupError:
            return body.decode("utf-8", errors="replace")

    page = clean_page(body, url, charset)
    if page_format == "html":
        text = str(page)
    elif page_format == "text":
        text = page.get_text("\n", strip=True)
    else:
        text = markdownify(str(page), heading_style="ATX", bullets="-")
        text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(page.get_text(strip=True)) < 50:
        raise PageError("The page has almost no text; it probably needs JavaScript to load.")
    return text


def remove_expired() -> None:
    """Delete cached pages that are too old to use."""
    if not WEB_CACHE_DIR.is_dir():
        return
    for file in WEB_CACHE_DIR.iterdir():
        try:
            if file.is_file() and time.time() - file.stat().st_mtime > CACHE_SECONDS:
                file.unlink()
        except OSError:
            pass  # In use or already gone; the next cleanup gets it.


def get_page(url: str, page_format: str = "markdown", refresh: bool = False) -> Tuple[Path, str]:
    """The cached copy of a page and its text, downloading it when needed."""
    remove_expired()
    url = url.strip().partition("#")[0]
    name = re.sub(r"[^a-z0-9]+", "-", url.split("://")[-1].split("?")[0].lower()).strip("-")[:60]
    digest = hashlib.sha256(url.encode()).hexdigest()[:12]
    file = WEB_CACHE_DIR / f"{name}-{digest}{EXTENSIONS[page_format]}"
    if not refresh:
        try:
            return file, file.read_text(encoding="utf-8")
        except FileNotFoundError:
            pass

    body, kind, charset, final_url = download(url)
    text = convert(body, kind, charset, final_url, page_format)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    WEB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    temp = file.with_name(f"{file.name}.{os.getpid()}-{time.monotonic_ns()}.tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(temp, file)
    return file, text


def find_sections(text: str, limit: int = 40) -> List[dict]:
    """The Markdown headings and where each one starts."""
    sections, position, in_code = [], 0, False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        elif not in_code and re.match(r"#{1,4} \S", line):
            heading = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line).strip()
            sections.append({"heading": heading[:100], "start": position})
        position += len(line)
    return sections[:limit]
