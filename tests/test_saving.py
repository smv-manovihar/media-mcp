import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from config import saving, settings


class SavingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "config.json"
        self.path.write_text(json.dumps({"user": {"allowed_paths": [folder.name]}}))

    def test_settings_are_read_and_changed_at_the_same_time(self):
        """Windows refuses to replace a file that is open, also when another program has it open."""
        problems, over = [], threading.Event()

        def read(how):
            while not over.is_set():
                try:
                    how()
                except Exception as error:
                    problems.append(error)

        with mock.patch.object(settings, "CONFIG_FILE_PATH", self.path):
            readers = [
                threading.Thread(target=read, args=(settings.load_config,)),
                threading.Thread(target=read, args=(lambda: json.loads(saving.read(self.path)),)),  # Without our lock.
            ]
            for reader in readers:
                reader.start()
            try:
                for number in range(200):
                    settings.update_config(lambda config: config.always_allow.append(f"kind-{number}"))
            finally:
                over.set()
                for reader in readers:
                    reader.join()
            self.assertEqual(len(settings.load_config().always_allow), 200)
        self.assertEqual(problems, [])
        self.assertEqual([file.name for file in self.path.parent.iterdir()], ["config.json"])

    def test_what_cant_be_replaced_stays_and_leaves_nothing_behind(self):
        with mock.patch("config.saving.os.replace", side_effect=PermissionError), mock.patch("config.saving._AT_MOST", 0):
            with self.assertRaises(PermissionError):
                saving.write(self.path, "new")
        self.assertIn("allowed_paths", self.path.read_text())
        self.assertEqual(len(list(self.path.parent.iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
