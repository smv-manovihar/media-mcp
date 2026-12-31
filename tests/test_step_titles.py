import unittest

from client.tool_names import TITLES, step_title


class StepTitleTest(unittest.TestCase):
    def test_a_title_says_what_it_was_about(self):
        for name, args, title in (
            ("write_file", {"path": "C:\\a\\testing.txt", "content": "x"}, "Write testing.txt"),
            ("write_file", {"path": "log.txt", "append": True}, "Add to log.txt"),
            ("read_file", {"path": ["a", "b"]}, "Read 2 items"),
            ("search_files", {"path": "F:/Videos/", "extension": "mp4"}, "Search .mp4 files in Videos"),
            ("move", {"src": ["a.jpg"], "dest": "D:/Goa"}, "Move a.jpg to Goa"),
            ("web_fetch", {"url": "https://www.example.com/a"}, "Read example.com"),
        ):
            with self.subTest(name=name):
                self.assertEqual(step_title(name, args), title)

    def test_whatever_the_model_writes_is_no_problem(self):
        keys = ("path", "name", "url", "query", "src", "dest", "moves", "extension", "directory", "make", "output_path")
        for name in [*TITLES, "their_tool"]:
            for value in (None, "", 5, [], {}, [None], [{}], "http://[bad", "..\\", "x" * 500):
                with self.subTest(name=name, value=value):
                    self.assertTrue(step_title(name, dict.fromkeys(keys, value)))
            self.assertEqual(step_title(name, None), step_title(name, {}) if name != "x" else "")


if __name__ == "__main__":
    unittest.main()
