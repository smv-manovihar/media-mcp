"""The places in the app that an answer can link to."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from client import prompts


class PlacesTest(unittest.TestCase):
    def test_only_the_new_page_is_told(self):
        self.assertIn(prompts.PLACES, prompts.build_system_prompt(asks=True))
        self.assertNotIn("#library", prompts.build_system_prompt())


if __name__ == "__main__":
    unittest.main()
