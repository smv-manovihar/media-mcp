"""An answer is taken apart into its words, and the photos and videos between them."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client.segments import Photos, Text, Video, for_page, split


class SegmentsTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        for name in ("a.jpg", "b.jpg", "c.jpg", "clip.mp4", "plan [v2]_x.txt"):
            (self.base / name).write_text("x")

    def tag(self, name, kind="render"):
        return f'<{kind} path="{(self.base / name).as_posix()}">'

    def split(self, content):
        return split(content, lambda action, path: f"{action}:{path.name}")

    def test_photos_next_to_each_other_are_one_group(self):
        a, b, c = self.tag("a.jpg"), self.tag("b.jpg"), self.tag("c.jpg")
        self.assertEqual(self.split(f"Look:\n{a} {b}\n\nand\n{c}</render>\n\n\n\nEnd"), [
            Text("Look:"), Photos([self.base / "a.jpg", self.base / "b.jpg"]), Text("and"),
            Photos([self.base / "c.jpg"]), Text("End"),
        ])

    def test_what_is_gone(self):
        content = f"{self.tag('a.jpg')}{self.tag('gone.jpg')}{self.tag('gone.mp4')}"
        self.assertEqual(self.split(content), [
            Photos([self.base / "a.jpg"], missing=1), Video(self.base / "gone.mp4", exists=False),
        ])

    def test_videos_in_every_way_models_write_them(self):
        path = (self.base / "clip.mp4").as_posix()
        for tag in (self.tag("clip.mp4"), f"<render>{path}</render>", f'<video src="{path}"></video>', f"<video path='{path}'/>"):
            self.assertEqual(self.split(f"See {tag}"), [Text("See"), Video(self.base / "clip.mp4", exists=True)], tag)

    def test_links_stay_in_the_text_but_code_is_left_alone(self):
        link = self.tag("a.jpg", "open")
        self.assertEqual(self.split(f"- {link}\n- `{link}`"), [Text("- open:a.jpg\n- open:a.jpg")])
        self.assertEqual(self.split(f"Write `x {link}` once"), [Text(f"Write `x {link}` once")])
        self.assertEqual(self.split(None), [])

    def test_the_page_gets_the_files_apart_from_the_text(self):
        content = f"In {self.tag('', 'reveal')}: {self.tag('plan [v2]_x.txt', 'open')} and {self.tag('gone.txt', 'open')}"
        (text,), files = for_page(content)
        self.assertEqual(text.text, f"In [{self.base.name.replace('_', ' ')}](#file-0): [plan  v2  x.txt](#file-1) and [gone.txt](#file-2)")
        self.assertEqual(
            [(f["path"].name, f["folder"], f["missing"], f["action"]) for f in files],
            [(self.base.name, True, False, "reveal"), ("plan [v2]_x.txt", False, False, "open"), ("gone.txt", False, True, "open")],
        )


if __name__ == "__main__":
    unittest.main()
