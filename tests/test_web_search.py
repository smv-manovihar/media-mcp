import importlib
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from servers import web


def result(name, snippet="A summary that is long enough to be used."):
    return {"title": name, "href": f"https://example.com/{name}", "body": snippet}


class WebSearchTest(unittest.TestCase):
    def setUp(self):
        self.engines = {}  # Engine -> its results. The others refuse.
        self.pages = {}  # Address -> page text. The others can't be opened.
        self.exa = []
        self.wikipedia = []
        self.asked = []

        def text(query, max_results, backend):
            self.asked.append(backend)
            if backend not in self.engines:
                raise RuntimeError("No results found.")
            return self.engines[backend]

        def download(url):
            if url not in self.pages:
                raise web.web_pages.PageError("This site doesn't allow automated access (HTTP 403).")
            return f"<body>{self.pages[url]}</body>".encode(), "text/html", "utf-8", url

        for patch in (
            mock.patch.object(web, "DDGS", lambda timeout: mock.Mock(text=text)),
            mock.patch.object(web.web_pages, "download", download),
            mock.patch.object(web, "_search_exa", lambda *a: self.exa),
            mock.patch.object(web, "_search_wikipedia", lambda *a: self.wikipedia),
            mock.patch.object(web, "MIN_DELAY_BETWEEN_REQUESTS", 0),
            mock.patch.dict(web._engine_paused_until, clear=True),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_exa_comes_first_and_needs_no_page_visits(self):
        self.exa = [{"title": "News", "href": "https://example.com/n", "snippet": "s", "published": "2025-11-07",
                     "text": "The season premieres on January 8, 2026."}]
        with mock.patch.object(web.web_pages, "download", side_effect=AssertionError("visited a page")):
            found = web.web_search("season premiere date")
        self.assertIn("January 8, 2026", found["answer"])
        self.assertEqual(found["sources"][0]["published"], "2025-11-07")
        self.assertEqual(self.asked, [])

    def test_the_first_engine_that_answers_is_used(self):
        self.engines["duckduckgo"] = [result("a")]
        self.pages["https://example.com/a"] = "Season three starts on 8 January 2026, the studio said."
        found = web.web_search("When does season three start?")
        self.assertEqual(self.asked, ["yahoo", "duckduckgo"])
        self.assertIn("8 January 2026", found["answer"])
        self.assertEqual(found["sources"][0]["href"], "https://example.com/a")

    def test_an_engine_that_refused_gets_a_break(self):
        self.engines["duckduckgo"] = [result("a")]
        web.web_search("one")
        web.web_search("two")
        self.assertEqual(self.asked, ["yahoo", "duckduckgo", "duckduckgo"])
        with mock.patch.object(web.time, "monotonic", return_value=web.time.monotonic() + web.ENGINE_PAUSE + 1):
            web.web_search("three")
        self.assertEqual(self.asked[3:], ["yahoo", "duckduckgo"])

    def test_the_summary_is_used_when_no_page_opens(self):
        self.engines["yahoo"] = [result("a", "The new phone costs 79,900 rupees in India."), result("b")]
        found = web.web_search("phone price in India")
        self.assertIn("79,900", found["answer"])
        self.assertEqual(len(found["sources"]), 2)

    def test_broken_links_are_skipped(self):
        self.engines["yahoo"] = [{"title": "x", "href": "/go/v1/abc", "body": "x"}]
        self.engines["duckduckgo"] = [result("a")]
        self.assertEqual(web.web_search("x")["sources"][0]["title"], "a")

    def test_a_page_without_full_stops_still_gives_an_answer(self):
        self.engines["yahoo"] = [result("a")]
        self.pages["https://example.com/a"] = "price list phone " * 300
        answer = web.web_search("phone price")["answer"]
        self.assertTrue(100 < len(answer) <= 810, len(answer))

    def test_the_answer_can_be_far_down_the_page(self):
        self.engines["yahoo"] = [result("a")]
        self.pages["https://example.com/a"] = "Nothing useful in this line at all. " * 500 + "The kakapo weighs up to four kilograms."
        self.assertIn("four kilograms", web.web_search("kakapo weighs")["answer"])

    def test_wikipedia_is_the_last_resort(self):
        self.wikipedia = [{"title": "W", "href": "https://en.wikipedia.org/wiki/W", "snippet": "W is a letter of the alphabet."}]
        found = web.web_search("w")
        self.assertIn("letter", found["answer"])
        self.assertIn("Wikipedia only", found["note"])

    def test_being_refused_everywhere_is_said_plainly(self):
        self.assertIn("refusing", web.web_search("x")["error"])


class SentenceDataTest(unittest.TestCase):
    def test_the_data_that_sentence_splitting_needs_is_downloaded(self):
        def find(name):
            if name == "tokenizers/punkt_tab":
                raise LookupError(name)

        with mock.patch("nltk.data.find", find), mock.patch("nltk.download") as download, \
                mock.patch.dict(sys.modules), mock.patch("servers.web", web):
            del sys.modules["servers.web"]
            importlib.import_module("servers.web")
        download.assert_called_once_with("punkt_tab")


class ExaTest(unittest.TestCase):
    ANSWER = (
        "Title: First\nURL: https://example.com/1\nPublished: 2026-10-23T00:00:00.000Z\nAuthor: A\n"
        "Highlights:\nOne passage.\n\n---\n\nStill the first page.\nURL: not a field\n\n---\n\n"
        "Title: Second\nURL: https://example.com/2\nPublished: N/A\nHighlights:\nTwo."
    )

    def search(self, **call):
        client = mock.MagicMock()
        client.__aenter__.return_value.call_tool = mock.AsyncMock(**call)
        with mock.patch.object(web, "Client", return_value=client):
            return web._search_exa("x", 3)

    def test_results_are_read(self):
        first, second = self.search(return_value=mock.Mock(content=[mock.Mock(type="text", text=self.ANSWER)]))
        self.assertEqual((first["title"], first["href"], first["published"]), ("First", "https://example.com/1", "2026-10-23"))
        self.assertIn("Still the first page.", first["text"])
        self.assertEqual((second["href"], second["text"]), ("https://example.com/2", "Two."))

    def test_problems_give_no_results(self):
        self.assertEqual(self.search(side_effect=RuntimeError("limit reached")), [])
        self.assertEqual(self.search(return_value=mock.Mock(content=[mock.Mock(type="text", text="Slow down")])), [])


if __name__ == "__main__":
    unittest.main()
