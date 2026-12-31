"""What the app says before a tool changes something, held against what the tool then does."""
import json
import os
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import permissions
from client.permissions import describe, outside_paths
from config.settings import CONFIG_DIR
from servers import access, files, images
from utils import database
from utils.folder_guard import make_guard


def key(path):
    return os.path.normcase(str(path))


class Folders(unittest.TestCase):
    """A temporary folder that is allowed, with an empty index."""

    def setUp(self):
        temp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, temp, ignore_errors=True)
        self.base, self.other = temp / "allowed", temp / "other"
        self.base.mkdir()
        self.other.mkdir()
        config = temp / "config.json"
        config.write_text(json.dumps({"allowed_paths": [str(self.base)]}))
        db = database.SQLiteDB(str(temp / "files.sqlite"))
        self.addCleanup(db.close_thread_conn)
        for patch in (
            mock.patch.object(access, "_in_allowed_folder", make_guard(config)),
            mock.patch.object(database, "db", db),
            mock.patch.object(files, "_reindex", lambda path: None),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        database._initialize_schema()

    def make(self, *names):
        """Files with their name as content; a name ending in / is a folder."""
        paths = []
        for name in names:
            path = self.base / name
            if name.endswith("/"):
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name)
            paths.append(str(path))
        return paths

    def files(self):
        return {key(p.relative_to(self.base)): p.read_bytes() for p in self.base.rglob("*") if p.is_file()}

    def everything(self):
        return sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in self.base.rglob("*"))

    def path(self, name):
        return str(self.base / name)

    def ask(self, tool, **args):
        before = self.everything()
        ask = describe(tool, args, False)
        self.assertEqual(self.everything(), before, "describe changed the disk")
        json.dumps(ask)
        return ask


class WordsTest(Folders):
    def test_moving_photos_into_a_folder(self):
        sources = self.make(*(f"{n}.jpg" for n in range(12)), "Goa/")[:12]
        ask = self.ask("move", src=sources, dest=self.path("Goa"))
        self.assertEqual((ask["tool"], ask["title"], ask["action"]), ("move", "Move 12 photos to Goa?", "Move"))
        self.assertEqual((ask["count"], ask["place"], ask["permanent"]), (12, self.path("Goa"), False))
        self.assertEqual((ask["group"], ask["choices"]), ("move", ["once", "chat", "always", "no"]))
        self.assertEqual(ask["files"][0]["to"], self.path("Goa/0.jpg"))

    def test_replacing_when_moving_is_asked_every_time(self):
        sources = self.make("a.jpg", "b.jpg", "Goa/a.jpg", "Goa/b.jpg")[:2]
        ask = self.ask("move", src=sources, dest=self.path("Goa"))
        self.assertEqual(ask["warnings"], ["2 files with the same name there will be replaced."])
        self.assertEqual((ask["permanent"], ask["choices"], ask["group"]), (True, ["once", "no"], ""))

    def test_renaming(self):
        a, b = self.make("a.jpg", "b.jpg")
        ask = self.ask("move", src=a, dest=self.path("c.jpg"))
        self.assertEqual((ask["title"], ask["action"], ask["permanent"]), ("Rename a.jpg to c.jpg?", "Rename", False))
        ask = self.ask("move", src=a, dest=b)
        self.assertEqual(ask["warnings"], ["b.jpg is already there and will be replaced."])
        self.assertTrue(ask["permanent"])
        self.make("Old/x.txt")
        self.assertEqual(self.ask("move", src=self.path("Old"), dest=self.path("New"))["title"],
                         "Rename the folder Old to New?")

    def test_a_new_name_without_ending_is_pointed_out(self):
        a = self.make("a.jpg")[0]
        ask = self.ask("move", src=a, dest=self.path("Goa"))  # There is no folder Goa.
        self.assertEqual(ask["title"], "Rename a.jpg to Goa?")
        self.assertIn("ending .jpg", ask["warnings"][0])

    def test_a_folder_is_never_moved_into_itself(self):
        # shutil doesn't notice it on Windows with other capitals, and would delete everything.
        a = self.make("a.jpg")[0]
        moving = {"src": [a, self.path("new")], "dest": self.path("New")}
        self.assertEqual((self.ask("move", **moving)["count"], self.ask("move", **moving)["permanent"]), (1, False))
        files.move(**moving)
        self.assertEqual([p.name for p in Path(self.path("New")).iterdir()], ["a.jpg"])
        self.assertIn("into itself", str(files.batch_move([{"src": self.path("new"), "dest": self.path("NEW/deep/er")}])))
        self.assertEqual([p.name for p in Path(self.path("New")).iterdir()], ["a.jpg"])

    def test_two_files_of_one_name_into_one_folder(self):
        sources = self.make("x/a.jpg", "y/a.jpg", "Goa/")[:2]
        ask = self.ask("move", src=sources, dest=self.path("Goa"))
        self.assertTrue(ask["permanent"])
        self.assertIn("1 file will be lost", ask["warnings"][0])
        self.assertIsNone(self.ask("copy_file", src=sources, dest=self.path("Goa")))

    def test_nothing_to_ask_when_nothing_would_change(self):
        a = self.make("a.jpg", "Old/x.txt")[0]
        for tool, args in (
            ("move", {"src": a, "dest": a}),
            ("move", {"src": a, "dest": str(self.base)}),
            ("move", {"src": a, "dest": self.path("A.JPG")}),
            ("move", {"src": self.path("Old"), "dest": str(self.base)}),
            ("move", {"src": self.path("Old"), "dest": self.path("Old/in")}),
            ("move", {"src": self.path("gone.jpg"), "dest": self.path("b.jpg")}),
            ("move", {"src": a, "dest": str(self.other)}),
            ("move", {"src": a}),
            ("move", {"src": 5, "dest": a}),
            ("move", {"src": [], "dest": a}),
            ("move", {"src": "\0", "dest": a}),
            ("batch_move", {"moves": "nonsense"}),
            ("batch_move", {"moves": [{"src": a}]}),
            ("delete", {"path": self.path("gone")}),
            ("delete", {"path": str(self.other)}),
            ("delete", {"path": self.path("Old")}),  # Not empty, and not recursive.
            ("delete", {}),
            ("write_file", {"path": self.path("new.txt"), "content": "x"}),
            ("write_file", {"path": self.path("new.txt"), "content": "x", "overwrite": True}),
            ("write_file", {"path": a, "content": "x"}),
            ("write_file", {"path": a}),
            ("copy_file", {"src": a, "dest": self.path("b.jpg")}),
            ("copy_file", {"src": a, "dest": a}),
            ("copy_file", {"src": str(self.other / "x"), "dest": a}),
            ("deduplicate_uploads", {"directory": str(self.base)}),
            ("deduplicate_uploads", {"directory": a}),
            ("export_images_metadata_csv", {"output_path": self.path("new.csv")}),
            ("export_images_metadata_csv", {"output_path": a}),
            ("create_directory", {"path": self.path("new")}),
        ):
            with self.subTest(tool=tool, args=args):
                self.assertIsNone(self.ask(tool, **args))
        self.assertIsNone(describe("move", None, False))
        self.assertIsNone(describe("delete", {"path": a}, True))
        self.assertIsNone(describe("search_chat", {}, False))

    def test_writing(self):
        note = self.make("notes.txt")[0]
        ask = self.ask("write_file", path=note, content="x", overwrite="true")
        self.assertEqual((ask["title"], ask["action"], ask["permanent"]), ("Replace notes.txt?", "Replace", True))
        ask = self.ask("write_file", path=note, content="x", append=True, overwrite=True)
        self.assertEqual((ask["title"], ask["group"], ask["permanent"]), ("Add to notes.txt?", "write", False))

    def test_changing_a_part_of_a_file(self):
        note = self.base / "notes.txt"
        note.write_bytes(b"one\r\ntwo\r\nthree\r\n")
        edits = [{"old": "two\n", "new": "2\nmore\n"}]
        ask = self.ask("edit_file", path=str(note), edits=edits)
        self.assertEqual((ask["title"], ask["action"], ask["count"]), ("Change notes.txt?", "Change", 1))
        self.assertEqual((ask["group"], ask["permanent"], ask["choices"]), ("edit", False, ["once", "chat", "always", "no"]))
        self.assertEqual((ask["place"], ask["files"][0]["path"]), (str(self.base), str(note)))
        self.assertEqual(files.edit_file(str(note), edits), {"success": True, "replaced": 1})
        self.assertEqual(note.read_bytes(), b"one\r\n2\r\nmore\r\nthree\r\n")
        shown = [row["text"] for row in ask["diff"]["rows"] if row["kind"] != "old"]
        self.assertEqual(shown, note.read_text().splitlines())
        self.assertEqual([row["text"] for row in ask["diff"]["rows"] if row["kind"] == "old"], ["two"])

    def test_changing_every_place_and_making_the_file_shorter(self):
        note = self.make("notes.txt")[0]
        Path(note).write_text("long word, long word")
        edits = [{"old": "long ", "new": "", "all": True}]
        self.assertIsNotNone(self.ask("edit_file", path=note, edits=edits))
        self.assertEqual(files.edit_file(note, edits)["replaced"], 2)
        self.assertEqual(Path(note).read_text(), "word, word")

    def test_a_change_that_cannot_work_is_not_asked(self):
        note = self.make("notes.txt")[0]
        secret = self.other / "secret.txt"
        secret.write_text("secret")
        for path, edits in (
            (note, [{"old": "missing", "new": "x"}]),
            (note, []),
            (note, [{"old": "notes"}]),
            (self.path("gone.txt"), [{"old": "a", "new": "b"}]),
            (str(self.base), [{"old": "a", "new": "b"}]),
            (str(secret), [{"old": "secret", "new": "x"}]),
        ):
            with self.subTest(path=path, edits=edits):
                self.assertIsNone(self.ask("edit_file", path=path, edits=edits))
        self.assertIn("Access denied", files.edit_file(str(secret), [{"old": "secret", "new": "x"}])["error"])
        with access.allow_reading([secret]):
            self.assertIsNone(self.ask("edit_file", path=str(secret), edits=[{"old": "secret", "new": "x"}]))
            self.assertIn("not changing it", files.edit_file(str(secret), [{"old": "secret", "new": "x"}])["error"])
        self.assertEqual((secret.read_text(), Path(note).read_text()), ("secret", "notes.txt"))

    def test_writing_shows_the_lines_that_change(self):
        note = self.make("notes.txt")[0]
        for extra in ({"overwrite": True}, {"append": True}):
            with self.subTest(extra):
                ask = self.ask("write_file", path=note, content="a\nb\n", **extra)
                files.write_file(note, "a\nb\n", **extra)
                shown = [row["text"] for row in ask["diff"]["rows"] if row["kind"] != "old"]
                self.assertEqual(shown, Path(note).read_text().splitlines()[-len(shown):])
        Path(note).write_bytes(b"\0binary")
        self.assertIsNone(self.ask("write_file", path=note, content="x", overwrite=True)["diff"])
        self.assertIsNone(self.ask("delete", path=note)["diff"])

    def test_deleting(self):
        one, two = self.make("IMG_2041.jpg", "b.mp4", "Old/a.jpg", "Old/sub/b.txt", "Empty/")[:2]
        ask = self.ask("delete", path=one)
        self.assertEqual((ask["title"], ask["action"]), ("Delete IMG_2041.jpg?", "Delete"))
        self.assertEqual(ask["warnings"], ["This can't be undone. Deleted files don't go to the recycle bin."])
        self.assertTrue(ask["permanent"])
        self.assertEqual(self.ask("delete", path=[one, two])["title"], "Delete 2 photos and videos?")
        ask = self.ask("delete", path=self.path("Old"), recursive=True)
        self.assertEqual(ask["title"], "Delete the folder Old and the 2 files in it?")
        self.assertIn("Besides photos and videos, it also holds 1 file of other kinds.", ask["warnings"])
        self.assertIn("This includes 1 folder inside it.", ask["warnings"])
        self.assertEqual(self.ask("delete", path=self.path("Empty"))["title"], "Delete the empty folder Empty?")
        ask = self.ask("delete", path=[one, self.path("Old")], recursive=True)
        self.assertEqual(ask["title"], "Delete IMG_2041.jpg and the folder Old with the 2 files in it?")
        # One item after the other: empty by the time the folder is deleted.
        ask = self.ask("delete", path=[self.path("Old/sub/b.txt"), self.path("Old/sub")])
        self.assertEqual(ask["count"], 2)

    def test_counting_stops_at_a_limit(self):
        self.make(*(f"Big/{n}.jpg" for n in range(30)))
        with mock.patch.object(permissions, "COUNT_LIMIT", 10):
            ask = self.ask("delete", path=self.path("Big"), recursive=True)
        self.assertEqual(ask["title"], "Delete the folder Big and more than 10 files in it?")

    def test_duplicates(self):
        for age, (name, content) in enumerate([("a.jpg", "same"), ("b.jpg", "same"), ("c.jpg", "same"), ("d.txt", "else")], 1):
            path = self.base / name
            path.write_text(content)
            os.utime(path, (age * 1000, age * 1000))
        ask = self.ask("deduplicate_uploads", directory=str(self.base))
        self.assertEqual(ask["title"], "Delete 2 duplicate photos in allowed?")
        result = files.deduplicate_uploads(str(self.base))
        self.assertEqual(result, {"unique_files": 2, "duplicates_removed": 2, "bytes_reclaimed": 8})
        self.assertEqual(sorted(self.files()), ["a.jpg", "d.txt"])
        self.assertEqual(sorted(Path(f["path"]).name for f in ask["files"]), ["b.jpg", "c.jpg"])

    def test_duplicates_that_take_too_long_to_find_are_still_asked(self):
        self.make("a.txt")
        (self.base / "b.txt").write_text("a.txt")
        with mock.patch.object(permissions, "HASH_SECONDS", -1):
            ask = self.ask("deduplicate_uploads", directory=str(self.base))
        self.assertTrue(ask["permanent"])
        self.assertEqual(ask["title"], "Delete the duplicate files in allowed?")

    def test_exporting_over_a_file(self):
        out = self.make("photos.csv")[0]
        ask = self.ask("export_images_metadata_csv", output_path=out)
        self.assertEqual((ask["title"], ask["permanent"]), ("Replace photos.csv?", True))
        self.assertNotIn("error", images.export_images_metadata_csv(out))

    def test_copying_onto_files(self):
        a = self.make("a.txt", "b.txt")
        ask = self.ask("copy_file", src=a[0], dest=a[1])
        self.assertEqual((ask["title"], ask["action"], ask["permanent"]), ("Replace b.txt?", "Replace", True))
        sources = self.make("1.jpg", "2.jpg", "Goa/1.jpg")[:2]
        ask = self.ask("copy_file", src=sources, dest=self.path("Goa"))
        self.assertEqual(ask["title"], "Copy 2 photos to Goa and replace 1 file?")

    def test_other_servers(self):
        ask = self.ask("calendar_create_event", title="Party")
        self.assertEqual(ask["title"], "Let the assistant use Calendar create event?")
        self.assertEqual((ask["group"], ask["permanent"]), ("calendar_create_event", False))
        self.assertEqual(ask["input"], {"title": "Party"})

    def test_an_unexpected_problem_still_asks(self):
        a = self.make("a.jpg")[0]
        with mock.patch.object(permissions, "_Disk", side_effect=RuntimeError("boom")):
            ask = self.ask("delete", path=a)
        self.assertTrue(ask["permanent"])
        self.assertEqual(ask["choices"], ["once", "no"])


class OutsideTest(Folders):
    def test_only_existing_unreadable_paths(self):
        note = self.other / "note.txt"
        note.write_text("x")
        inside = self.make("in.txt")[0]
        self.assertEqual(outside_paths("read_file", {"path": [str(note), str(note), inside]}), [note])
        self.assertEqual(outside_paths("read_file", {"path": json.dumps([str(note)])}), [note])
        self.assertEqual(outside_paths("copy_file", {"src": str(note), "dest": inside}), [note])
        self.assertEqual(outside_paths("list_directory", {"path": str(self.other)}), [self.other])
        for tool, args in (
            ("read_file", {"path": str(self.other / "gone")}), ("read_file", {"path": str(CONFIG_DIR)}),
            ("read_file", {"path": 3}), ("read_file", {}), ("delete", {"path": str(note)}),
            ("move", {"src": str(note), "dest": inside}), ("unknown", {"path": str(note)}),
        ):
            with self.subTest(tool=tool, args=args):
                self.assertEqual(outside_paths(tool, args), [])
        with access.allow_reading([note]):
            self.assertEqual(outside_paths("read_file", {"path": str(note)}), [])

    def test_network_paths_are_not_even_looked_at(self):
        with mock.patch.object(Path, "resolve", side_effect=AssertionError("looked")):
            for path in (r"\\server\share\a.txt", "//server/share/a.txt"):
                self.assertEqual(outside_paths("read_file", {"path": path}), [])


NAMES = ["a.jpg", "b.jpg", "A.JPG", "x", "x/a.jpg", "x/b.jpg", "x/x", "y", "y/a.jpg", "y/x/c.txt", "new", "new/d/a.jpg", ""]


class RandomTest(Folders):
    """Many made-up calls on small folders: what was said must be what then happens."""

    def reset(self, pick):
        shutil.rmtree(self.base, ignore_errors=True)  # A call may have deleted it.
        self.base.mkdir()
        names = ["a.jpg", "b.jpg", "x/a.jpg", "x/b.jpg", "x/x/", "y/a.jpg", "y/x/c.txt", "new/"]
        chosen = pick.sample(names,
                             pick.randint(2, 6))
        self.make(*chosen)

    def some_path(self, pick):
        name = pick.choice(NAMES)
        return self.path(name) if name else str(self.base)

    def run_case(self, pick):
        tool = pick.choice(["move", "batch_move", "copy_file", "delete", "write_file"])
        sources = [self.some_path(pick) for _ in range(pick.randint(1, 3))]
        if tool == "batch_move":
            args = {"moves": [{"src": src, "dest": self.some_path(pick)} for src in sources]}
        elif tool == "delete":
            args = {"path": sources, "recursive": pick.random() < 0.5}
        elif tool == "write_file":
            overwrite, append = pick.random() < 0.5, pick.random() < 0.3
            args = {"path": sources[0], "content": "new", "overwrite": overwrite, "append": append}
        else:
            args = {"src": sources if len(sources) > 1 else sources[0], "dest": self.some_path(pick)}

        before = self.files()
        folders = {key(p) for p in self.base.rglob("*") if p.is_dir()}
        # The question lists replaced files first. To redo it on paper, the order of the call is needed.
        with mock.patch.object(permissions, "_file", wraps=permissions._file) as listing:
            ask = self.ask(tool, **args)
        in_order = [permissions._file(*call.args, **call.kwargs) for call in listing.call_args_list]
        getattr(files, tool)(**args)
        after = self.files()
        lost = set(before.values()) - set(after.values())

        if tool == "write_file":
            if ask is None:
                self.assertEqual({k: after[k] for k in before}, before)
            else:
                self.assertEqual(ask["permanent"], not args["append"])  # Appending keeps what is there.
                self.assertNotEqual(after, before)
            return
        if ask is None:
            self.assertEqual({k: after.get(k) for k in before}, before)
            if tool != "copy_file":
                self.assertEqual(after, before)
                self.assertTrue(folders <= {key(p) for p in self.base.rglob("*") if p.is_dir()})
            return

        self.assertEqual(ask["permanent"], tool == "delete" or bool(lost), (before, after))
        # Doing what the question lists, on paper, gives what is on the disk now.
        said = dict(before)
        self.assertCountEqual(ask["files"], in_order)
        for item in in_order:
            src = key(Path(item["path"]).relative_to(self.base))
            moved = {k: v for k, v in said.items() if src == "." or k == src or k.startswith(src + os.sep)}
            if tool == "delete":
                for k in moved:
                    del said[k]
                continue
            to = key(Path(item["to"]).relative_to(self.base))
            self.assertEqual(item["replaces"] and tool == "move", to in said and to != src and tool == "move")
            if tool != "copy_file":
                for k in moved:
                    del said[k]
            said.update({to + k[len(src):]: v for k, v in moved.items()})
        self.assertEqual(said, after)
        self.assertEqual(ask["count"], len(ask["files"]))

    def test_many_calls(self):
        for seed in range(250):
            pick = random.Random(seed)
            self.reset(pick)
            with self.subTest(seed=seed):
                self.run_case(pick)


if __name__ == "__main__":
    unittest.main()
