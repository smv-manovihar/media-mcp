"""What the tools note about the files they changed."""
import importlib
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from servers import access, changes, files, images
from tests.test_permissions import Folders
from utils import database


class ChangeTests(Folders):
    def setUp(self):
        super().setUp()
        self.calls = 0

    def index(self, *paths):
        with database.db.cursor() as cur:
            for path in paths:
                cur.execute(
                    "INSERT INTO files (hash, path, file_type, added_at, updated_at) VALUES (?, ?, 'x', '', '')",
                    (f"hash of {Path(path).read_text()}", str(path)),
                )

    def run_tool(self, tool, *args, **kwargs):
        """Like a call of the agent: what it returned, and what was noted."""
        self.calls += 1
        with access.answering("answer"), access.calling(f"call{self.calls}"):
            return tool(*args, **kwargs), changes.take(f"call{self.calls}")


class NotesTest(ChangeTests):
    def test_move_notes_old_and_new_place_and_the_hash(self):
        a = self.make("a.jpg", "Goa/")[0]
        self.index(a)
        result, noted = self.run_tool(files.move, a, self.path("Goa"))
        self.assertEqual(result, {"success": True})
        self.assertEqual(noted, [{"kind": "move", "path": self.path("Goa/a.jpg"), "was": a,
                                  "hash": "hash of a.jpg", "folder": False}])
        self.assertEqual(changes.take("call1"), [])  # Only once.

    def test_only_what_worked_is_noted(self):
        a = self.make("a.jpg")[0]
        result, noted = self.run_tool(files.delete, [a, self.path("gone")])
        self.assertEqual(result["success_count"], 1)
        self.assertEqual([(c["kind"], c["path"]) for c in noted], [("delete", a)])
        a = self.make("a.jpg")[0]
        self.assertEqual(self.run_tool(files.move, a, str(self.base))[1], [])  # It is there already.

    def test_each_kind_of_tool(self):
        a = self.make("a.txt")[0]
        for expected, tool, args in (
            (("create", "new.txt"), files.write_file, (self.path("new.txt"), "x")),
            (("write", "a.txt"), files.write_file, (a, "x", True)),
            (("write", "a.txt"), files.edit_file, (a, [{"old": "a.txt", "new": "text"}])),
            (("copy", "b.txt"), files.copy_file, (a, self.path("b.txt"))),
            (("create", "Goa"), files.create_directory, (self.path("Goa"),)),
            (("move", "Goa/b.txt"), files.batch_move, ([{"src": self.path("b.txt"), "dest": self.path("Goa")}],)),
            (("delete", "Goa"), files.delete, (self.path("Goa"), True)),
            (("create", "p.csv"), images.export_images_metadata_csv, (self.path("p.csv"),)),
            (("write", "p.csv"), images.export_images_metadata_csv, (self.path("p.csv"),)),
        ):
            with self.subTest(expected):
                noted = self.run_tool(tool, *args)[1]
                self.assertEqual([(c["kind"], c["path"]) for c in noted], [(expected[0], self.path(expected[1]))])
        self.assertEqual(self.run_tool(files.create_directory, str(self.base))[1], [])

    def test_removing_duplicates(self):
        self.make("a.txt")
        (self.base / "b.txt").write_text("a.txt")
        result, noted = self.run_tool(files.deduplicate_uploads, str(self.base))
        self.assertEqual(result["duplicates_removed"], 1)
        self.assertEqual([(c["kind"], len(c["hash"])) for c in noted], [("delete", 64)])

    def test_two_answers_can_have_calls_with_the_same_id(self):
        for answer in ("one", "two"):
            with access.answering(answer), access.calling("call_1"):
                changes.note("create", answer)
        for answer in ("one", "two"):
            with access.answering(answer):
                self.assertEqual([c["path"] for c in changes.take("call_1")], [answer])

    def test_nothing_is_kept_without_a_call_or_forever(self):
        files.write_file(self.path("a.txt"), "x")
        self.assertEqual(changes.take(""), [])
        with mock.patch.object(changes, "MAX_CALLS", 3):
            for number in range(5):
                with access.calling(f"old{number}"):
                    changes.note("create", "x")
        self.assertEqual([len(changes.take(f"old{n}")) for n in range(5)], [0, 0, 1, 1, 1])

    def test_it_works_after_streamlit_reloads_the_code(self):
        with mock.patch.dict(sys.modules):
            del sys.modules["servers.changes"]
            reloaded = importlib.import_module("servers.changes")
        with access.calling("reloaded"):
            changes.note("create", "x")
        self.assertEqual(len(reloaded.take("reloaded")), 1)



if __name__ == "__main__":
    unittest.main()
