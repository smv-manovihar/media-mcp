import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from components import file_access
from components.add_paths import ANY_FILE


def page(have, files):
    import streamlit as st
    from components.add_paths import add_paths

    for path in add_paths("test", have, files):
        st.text(str(path))


class PastePathTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.files = [self.folder / "a.txt", self.folder / "b.txt"]
        for file in self.files:
            file.write_text("text")
        # Another device has only the paste box, so no window can open.
        patch = mock.patch.object(file_access.st, "context", mock.Mock(ip_address="192.168.1.20"))
        patch.start()
        self.addCleanup(patch.stop)

    def paste(self, text, have=(), files=ANY_FILE):
        app = AppTest.from_function(page, args=(list(map(str, have)), files), default_timeout=30).run()
        app.text_input[0].set_value(str(text))
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.toast), 0 if app.text else 1)  # Otherwise it says why.
        return [Path(added.value) for added in app.text]

    def test_what_is_added(self):
        first, second = self.files
        self.assertEqual(self.paste(self.folder), [self.folder])
        self.assertEqual(self.paste(f'"{first}" "{second}"', have=[first]), [second])
        self.assertEqual(self.paste(self.folder / "missing"), [])
        self.assertEqual(self.paste(first, files={".jpg"}), [])
        self.assertEqual(self.paste(first, have=[first]), [])


if __name__ == "__main__":
    unittest.main()
