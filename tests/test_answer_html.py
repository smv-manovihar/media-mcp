"""What the Streamlit page lets the model put into an answer."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from components import chat


class AnswerHtmlTest(unittest.TestCase):
    def render(self, content, allowed=True):
        with mock.patch.object(chat, "st") as st, mock.patch.object(chat, "can_open", lambda path: allowed), \
                mock.patch.object(chat, "open_url", lambda path, action: "http://127.0.0.1/open"), \
                mock.patch.object(chat, "_render_image_grid") as grid:
            chat._render_content(content)
        return st, grid

    def test_only_the_file_links_are_html(self):
        st, _ = self.render('<img src=x onerror=a()> `<b>` \\`<i> <open path="C:/a.txt">')
        (text,), options = st.markdown.call_args
        self.assertTrue(options["unsafe_allow_html"])
        self.assertIn('<a target="_self" class="mediamcp-file-link"', text)
        for tag in ("<img", "<b>", "<i>"):
            self.assertNotIn(tag, text)
        self.assertIn("&lt;img", text)

    def test_a_photo_outside_the_allowed_folders_is_not_shown(self):
        photo = Path(__file__).resolve().parents[1] / "api" / "static" / "icon-192.png"
        _, grid = self.render(f'<render path="{photo.as_posix()}">', allowed=False)
        grid.assert_not_called()


if __name__ == "__main__":
    unittest.main()
