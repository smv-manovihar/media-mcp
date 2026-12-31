"""The agent is kept between messages, and made again when something changed."""
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client.agent import _keep_last, get_hub


class KeepLastTest(unittest.TestCase):
    def setUp(self):
        self.made = []

    def keeping(self, seconds=60, error=None):
        @_keep_last(seconds)
        def make(key=None):
            self.made.append(key)
            time.sleep(0.02)
            if error:
                raise error
            return f"{key} {len(self.made)}"

        return make

    def test_it_is_made_again_for_another_key_or_when_forgotten(self):
        get = self.keeping()
        self.assertEqual([get("a"), get("a"), get("b"), get("a")], ["a 1", "a 1", "b 2", "a 3"])
        get.clear()
        self.assertEqual(get("a"), "a 4")
        self.assertEqual(self.keeping(seconds=-1)("a"), "a 5")

    def test_errors_are_not_kept(self):
        get = self.keeping(error=ValueError("no key"))
        for _ in range(2):
            self.assertRaises(ValueError, get, "a")
        self.assertEqual(len(self.made), 2)

    def test_two_pages_at_once_get_the_same_one(self):
        get, got = self.keeping(), []
        threads = [threading.Thread(target=lambda: got.append(get("a"))) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual((set(got), len(self.made)), ({"a 1"}, 1))

    def test_the_connections_stay_when_the_code_is_loaded_again(self):
        hub = get_hub()
        before = {name: sys.modules.pop(name) for name in list(sys.modules) if name.startswith("client.")}
        self.addCleanup(sys.modules.update, before)
        from client.agent import get_hub as again

        self.assertIsNot(again, get_hub)
        self.assertIs(again(), hub)


if __name__ == "__main__":
    unittest.main()
