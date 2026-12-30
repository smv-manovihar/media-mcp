import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.mcp_servers import (
    McpConfigError,
    add_servers,
    edit_server,
    load_servers,
    parse_servers_json,
    remove_server,
    update_server,
)
from config.settings import CONFIG_DIR, PROJECT_ROOT
from servers import access
from servers.registry import BUILTIN_SERVERS
from utils.folder_guard import make_guard


class ServerSettingsTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        self.path = base / "mcp_servers.json"

    def by_id(self):
        return {s.id: s for s in load_servers(self.path)}

    def test_builtin_servers_are_on_by_default(self):
        self.assertEqual(list(self.by_id()), list(BUILTIN_SERVERS))
        self.assertTrue(all(s.enabled for s in self.by_id().values()))

    def test_switching_a_server_off_is_remembered(self):
        update_server("web", self.path, enabled=False)
        self.assertFalse(self.by_id()["web"].enabled)
        self.assertTrue(self.by_id()["files"].enabled)

    def test_added_servers_survive_a_round_trip(self):
        added = parse_servers_json(json.dumps({"mcpServers": {
            "My Notes": {"command": "npx", "args": ["-y", "notes"], "env": {"KEY": "1"}},
            "remote": {"url": "https://example.com/mcp", "headers": {"Authorization": "x"}},
            "old": {"url": "https://example.com/sse", "type": "sse"},
        }}))
        add_servers(added, self.path)
        saved = self.by_id()
        self.assertEqual([saved[s.id] for s in added], added)
        self.assertEqual(added[0].id, "my_notes")
        self.assertTrue(saved["old"].sse)

    def test_the_name_is_kept_as_it_was_written(self):
        add_servers(parse_servers_json('{"  My Notes (v2) ": {"command": "npx"}}'), self.path)
        saved = self.by_id()["my_notes_v2"]
        self.assertEqual(saved.label, "My Notes (v2)")
        update_server("my_notes_v2", self.path, enabled=False)
        self.assertEqual(list(json.loads(self.path.read_text())["mcpServers"]), ["My Notes (v2)"])
        with self.assertRaises(McpConfigError):
            add_servers(parse_servers_json('{"my notes v2": {"command": "npx"}}'), self.path)
        remove_server("my_notes_v2", self.path)
        self.assertNotIn("my_notes_v2", self.by_id())

    def test_a_description_is_kept_short_and_on_one_line(self):
        text = json.dumps({"a": {"command": "x", "description": " my\nwork   calendar " + "z" * 500}})
        add_servers(parse_servers_json(text), self.path)
        saved = self.by_id()["a"].description
        self.assertTrue(saved.startswith("my work calendar z"))
        self.assertEqual(len(saved), 150)

    def test_editing_keeps_everything_else(self):
        add_servers(parse_servers_json(
            '{"remote_mcp": {"url": "https://example.com/mcp", "headers": {"A": "b"}}, "other": {"command": "x"}}'
        ), self.path)
        update_server("remote_mcp", self.path, enabled=False, disabled_tools=["t"])
        edit_server("remote_mcp", "Remote MCP", "For testing", self.path)
        saved = self.by_id()["remote_mcp"]
        self.assertEqual((saved.label, saved.description), ("Remote MCP", "For testing"))
        self.assertEqual((saved.headers, saved.enabled, saved.disabled_tools), ({"A": "b"}, False, ["t"]))
        for name in ("Other", "files", "  ", "!!"):
            with self.subTest(name), self.assertRaises(McpConfigError):
                edit_server("remote_mcp", name, "", self.path)
        edit_server("remote_mcp", "Calendar", "", self.path)
        self.assertEqual(list(self.by_id())[-2:], ["calendar", "other"])

    def test_removing_a_server(self):
        add_servers(parse_servers_json('{"a": {"url": "http://localhost:1/mcp"}}'), self.path)
        remove_server("a", self.path)
        self.assertNotIn("a", self.by_id())

    def test_a_builtin_server_cannot_be_removed(self):
        remove_server("files", self.path)
        self.assertIn("files", self.by_id())

    def test_duplicate_names_are_refused(self):
        new = parse_servers_json('{"a": {"url": "http://localhost:1/mcp"}}')
        add_servers(new, self.path)
        with self.assertRaises(McpConfigError):
            add_servers(new, self.path)

    def test_bad_entries_are_refused(self):
        for text in (
            "not json", "[]", "{}", '{"a": {}}', '{"a": "b"}', '{"url": "http://x/mcp"}',
            '{"a": {"url": "file:///etc/passwd"}}', '{"a": {"url": "http://["}}',
            '{"a": {"url": "http://x/mcp", "command": "y"}}',
            '{"files": {"command": "x"}}', '{"!!": {"command": "x"}}',
            '{"a": {"command": "x", "args": "not a list"}}',
            '{"a b": {"command": "x"}, "a_b": {"command": "x"}}',
        ):
            with self.subTest(text), self.assertRaises(McpConfigError):
                parse_servers_json(text)

    def test_a_broken_file_is_reported_and_never_overwritten(self):
        self.path.write_text('{"builtin": ')
        with self.assertRaises(McpConfigError):
            update_server("web", self.path, enabled=False)
        self.assertEqual(self.path.read_text(), '{"builtin": ')


class ConfigFolderTest(unittest.TestCase):
    """Even with the whole project allowed, the tools can't reach the settings."""

    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        config = base / "config.json"
        config.write_text(json.dumps({"allowed_paths": [str(PROJECT_ROOT)]}))
        patch = mock.patch.object(access, "_in_allowed_folder", make_guard(config))
        patch.start()
        self.addCleanup(patch.stop)

    def test_settings_are_blocked(self):
        for path in (CONFIG_DIR, CONFIG_DIR / "config.json", CONFIG_DIR / "mcp_servers.json"):
            with self.subTest(path), self.assertRaises(PermissionError):
                access.safe_path(path)

    def test_a_parent_folder_can_be_read_but_not_removed(self):
        self.assertEqual(access.safe_path(PROJECT_ROOT), PROJECT_ROOT.resolve())
        with self.assertRaises(PermissionError):
            access.safe_path(PROJECT_ROOT, removing=True)

    def test_other_project_files_still_work(self):
        access.safe_path(PROJECT_ROOT / "README.md", removing=True)


if __name__ == "__main__":
    unittest.main()
