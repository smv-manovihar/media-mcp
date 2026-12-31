"""Changing a passage of a file, and showing which lines change."""
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from utils.text_edit import EditError, changed_lines, edit
from utils.universal_parser import UniversalParser


class TextEditTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.file = self.folder / "notes.txt"

    def change(self, content, *edits):
        self.file.write_bytes(content)
        result = edit(self.file, [dict(zip(("old", "new", "all"), one)) for one in edits])
        self.assertEqual(self.file.read_bytes(), content)  # It only says what the file would hold.
        return result.content

    def test_only_the_passage_changes(self):
        for content, edits, expected in (
            (b"one\ntwo\nthree\n", [("two", "2")], b"one\n2\nthree\n"),
            (b"one\r\ntwo\r\nthree", [("one\ntwo", "1\n2")], b"1\r\n2\r\nthree"),  # Models write \n.
            (b"a\r\nb\nc", [("b\nc", "x\ny")], b"a\r\nx\ny"),  # Mixed endings are left as they are.
            (b"\xef\xbb\xbfhi there", [("hi", "hey")], b"\xef\xbb\xbfhey there"),
            ("caf\u00e9 \U0001f600".encode(), [("caf\u00e9", "th\u00e9")], "th\u00e9 \U0001f600".encode()),
            ("\ufeffhi".encode("utf-16-le"), [("hi", "h\u00e9")], "\ufeffh\u00e9".encode("utf-16-le")),
            (b"it\x92s old, ok", [("old", "new")], b"it\x92s new, ok"),  # An older encoding.
            (b"a a a", [("a", "b", True)], b"b b b"),
            (b"one two", [("one", "two"), ("two two", "three")], b"three"),  # One after the other.
            (b"one two", [(" two", "")], b"one"),
            (b"a.b", [("a.b", r"\1 \g<0>")], rb"\1 \g<0>"),
        ):
            with self.subTest(content):
                self.assertEqual(self.change(content, *edits), expected)

    def test_when_it_is_not_clear_nothing_changes(self):
        for content, edits, reason in (
            (b"a a", [("a", "b")], "2 times"),
            (b"  total = 1\nend", [("total = 2", "x")], "line 1"),
            (b"abc", [("xyz123", "x")], "isn't in the file"),
            (b"abc", [("", "x")], "empty"), (b"abc", [(None, "x")], "empty"),
            (b"abc", [("abc", "abc")], "the same"), (b"abc", [], "nothing to change"),
            (b"ab", [("a", "x"), ("x", "a")], "leave the file"),
            (b"ab cd", [("ab", "x"), ("zzz", "y")], "Change 2"),
            (b"PK\x03\x04\0\0", [("P", "x")], "isn't a text file"),
            (b"it\x92s", [("it", "\u00e9")], "old encoding"),
        ):
            with self.subTest(reason), self.assertRaisesRegex(EditError, reason):
                self.change(content, *edits)

    def test_the_lines_that_change(self):
        before = "\n".join(f"line {n}" for n in range(1, 41))
        after = before.replace("line 5\n", "LINE 5\nmore\n").replace("line 30\n", "")
        rows = [(r["kind"], r["line"], r["text"]) for r in changed_lines(before, after)["rows"]]
        self.assertEqual(rows, [
            ("same", 3, "line 3"), ("same", 4, "line 4"), ("old", 5, "line 5"), ("new", 5, "LINE 5"), ("new", 6, "more"),
            ("same", 7, "line 6"), ("same", 8, "line 7"), ("gap", None, ""),
            ("same", 29, "line 28"), ("same", 30, "line 29"), ("old", 30, "line 30"), ("same", 31, "line 31"), ("same", 32, "line 32"),
        ])
        self.assertEqual(changed_lines("a", "a"), {"rows": [], "left_out": 0})
        self.assertEqual([r["kind"] for r in changed_lines("", "a\nb")["rows"]], ["new", "new"])
        self.assertEqual(len(changed_lines("x" * 999, "y")["rows"][0]["text"]), 301)
        self.assertEqual(changed_lines("", "a\n" * 100)["left_out"], 20)

    def test_large_files_stay_quick(self):
        before = "same line\n" * 100_000
        start = time.monotonic()
        changed_lines(before, before.replace("same", "other"))
        changed_lines(before, before + "end")
        self.file.write_text(before)
        with self.assertRaises(EditError):
            edit(self.file, [{"old": "some line that is not there", "new": "x"}])
        self.assertLess(time.monotonic() - start, 10)

    def test_reading_on_after_letters_of_several_bytes(self):
        self.file.write_text("\u00e9\U0001f600" * 300 + "end", encoding="utf-8")
        first = UniversalParser.parse_file(self.file, max_chars=100)
        second = UniversalParser.parse_file(self.file, max_chars=1000, skip_chars=first["next_offset"])
        self.assertEqual(first["content"] + second["content"], self.file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
