import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from components import file_access, other_devices
from config import settings

PHONE = "192.168.1.20"


def page():
    import streamlit as st
    from components.other_devices import block_other_devices, render_other_devices

    block_other_devices()
    st.text("chats")
    render_other_devices()


class OtherDevicesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(settings, "CONFIG_FILE_PATH", Path(folder.name) / "config.json")
        patch.start()
        self.addCleanup(patch.stop)

    def show(self, address, app=None):
        with mock.patch.object(file_access.st, "context", mock.Mock(ip_address=address)):
            app = (app or AppTest.from_function(page, default_timeout=30)).run()
        self.assertFalse(app.exception)
        return app

    def test_only_this_computer_until_the_user_allows_others(self):
        self.assertEqual(len(self.show(PHONE).text), 0)
        app = self.show(None)
        self.assertEqual((app.text[0].value, app.toggle[0].value), ("chats", False))

        app.toggle[0].set_value(True)
        app = self.show(None, app)
        self.assertTrue(settings.load_config().open_to_network)
        self.assertIn(":8501", app.code[0].value)
        phone = self.show(PHONE)
        self.assertEqual(phone.text[0].value, "chats")
        self.assertTrue(phone.toggle[0].disabled)

        app.toggle[0].set_value(False)
        self.show(None, app)
        self.assertEqual(len(self.show(PHONE, phone).text), 0)

    def test_only_a_real_yes_opens_it(self):
        for value in (None, "false", "yes", 1):
            with self.subTest(value):
                self.assertFalse(settings.Config.from_dict({"user": {"open_to_network": value}}).open_to_network)

    def test_another_device_cannot_change_it(self):
        with (
            mock.patch.object(file_access.st, "context", mock.Mock(ip_address=PHONE)),
            mock.patch.object(other_devices, "save_config") as save,
        ):
            other_devices._save()
        save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
