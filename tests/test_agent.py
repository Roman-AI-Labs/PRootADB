"""AGENTS.md / OpenCode integration tests: init, status, remove, preservation."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from tests.helpers import REPO_ROOT, run_main

from prootadb.agent import (
    BEGIN_MARKER,
    END_MARKER,
    TEMPLATE_PATH,
    agents_init,
    agents_remove,
    agents_status,
    load_template,
    render_block,
    resolve_agents_path,
)
from prootadb.errors import ProotADBError


class AgentTemplateTests(unittest.TestCase):
    def test_template_has_required_sections(self):
        template = load_template()
        for needle in (
            "OpenCode",
            "Available commands",
            "Device selection rules",
            "Build and deployment workflow",
            "Debugging workflow",
            "Error handling",
            "JSON output contract",
            "Security restrictions",
            "Never bypass pairing",
            "MULTIPLE_DEVICES",
            "CONFIRMATION_REQUIRED",
            "--yes",
            "runtime verified",
            "prootadb doctor --json",
            "prootadb deploy --yes --json",
            "prootadb logs --package",
            "prootadb agent init",
            "sdk.inspect_available",
            "verified_runtime",
            "Never use `--follow` together with `--json`",
        ):
            self.assertIn(needle, template, msg=needle)
        self.assertNotIn("tools.inspect_available", template)

    def test_template_file_exists_in_package(self):
        self.assertTrue(TEMPLATE_PATH.is_file())
        self.assertEqual(TEMPLATE_PATH.parent.name, "templates")

    def test_render_block_markers(self):
        block = render_block("hello")
        self.assertTrue(block.startswith(BEGIN_MARKER + "\n"))
        self.assertTrue(block.rstrip().endswith(END_MARKER))
        self.assertIn("hello", block)

    def test_repo_agents_md_documents_opencode_usage(self):
        root_agents = REPO_ROOT / "AGENTS.md"
        self.assertTrue(root_agents.is_file(), "Repository AGENTS.md is missing")
        text = root_agents.read_text(encoding="utf-8")
        for needle in (
            "PRootADB",
            "Roman-AI-Labs",
            "OpenCode",
            "Available commands",
            "Installation",
            "Device selection rules",
            "Build and deployment workflow",
            "Debugging workflow",
            "Error handling",
            "JSON output contract",
            "Security restrictions",
        ):
            self.assertIn(needle, text, msg=needle)


class AgentIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.agents = self.project / "AGENTS.md"

    def tearDown(self):
        self.tmp.cleanup()

    def test_init_creates_new_file(self):
        result = agents_init(str(self.project))
        self.assertEqual(result["path"], str(self.agents))
        self.assertTrue(result["created"])
        self.assertTrue(result["changed"])
        self.assertFalse(result["preserved_existing"])
        text = self.agents.read_text()
        self.assertTrue(text.startswith(BEGIN_MARKER))
        self.assertIn("OpenCode", text)
        self.assertEqual(text.count(BEGIN_MARKER), 1)
        status = agents_status(str(self.project))
        self.assertTrue(status["exists"])
        self.assertTrue(status["integrated"])
        self.assertTrue(status["up_to_date"])
        self.assertFalse(status["has_other_content"])
        self.assertFalse(status["malformed"])

    def test_init_preserves_existing_instructions(self):
        original = "# My Android App\n\nCustom OpenCode instructions.\n\n- Rule one\n- Rule two\n"
        self.agents.write_text(original)
        result = agents_init(str(self.project))
        self.assertFalse(result["created"])
        self.assertTrue(result["changed"])
        self.assertTrue(result["preserved_existing"])
        text = self.agents.read_text()
        self.assertTrue(text.startswith(original))
        self.assertEqual(text.count(BEGIN_MARKER), 1)
        self.assertEqual(text.count(END_MARKER), 1)
        status = agents_status(str(self.project))
        self.assertTrue(status["integrated"])
        self.assertTrue(status["up_to_date"])
        self.assertTrue(status["has_other_content"])

    def test_init_is_idempotent(self):
        self.agents.write_text("# Existing\n")
        first = agents_init(str(self.project))
        self.assertTrue(first["changed"])
        before = self.agents.read_text()
        second = agents_init(str(self.project))
        self.assertFalse(second["changed"])
        self.assertFalse(second["updated"])
        self.assertEqual(self.agents.read_text(), before)
        self.assertEqual(before.count(BEGIN_MARKER), 1)

    def test_init_refreshes_stale_block_and_preserves_surroundings(self):
        stale = f"{BEGIN_MARKER}\nOLD CONTENT\n{END_MARKER}\n"
        self.agents.write_text("# Top\n\n" + stale + "\n# Bottom\n\nKeep me.\n")
        result = agents_init(str(self.project))
        self.assertTrue(result["changed"])
        self.assertTrue(result["updated"])
        text = self.agents.read_text()
        self.assertIn("# Top", text)
        self.assertIn("# Bottom", text)
        self.assertIn("Keep me.", text)
        self.assertNotIn("OLD CONTENT", text)
        self.assertEqual(text.count(BEGIN_MARKER), 1)
        self.assertEqual(text.count(END_MARKER), 1)
        self.assertTrue(agents_status(str(self.project))["up_to_date"])

    def test_remove_preserves_existing_content(self):
        original = "# My Project\n\nKeep these instructions.\n"
        self.agents.write_text(original)
        agents_init(str(self.project))
        result = agents_remove(str(self.project))
        self.assertTrue(result["removed"])
        self.assertTrue(result["changed"])
        self.assertFalse(result["file_deleted"])
        self.assertTrue(result["has_other_content"])
        text = self.agents.read_text()
        self.assertEqual(text, original)
        status = agents_status(str(self.project))
        self.assertFalse(status["integrated"])
        self.assertTrue(status["exists"])

    def test_remove_deletes_file_when_only_block(self):
        agents_init(str(self.project))
        result = agents_remove(str(self.project))
        self.assertTrue(result["removed"])
        self.assertTrue(result["file_deleted"])
        self.assertFalse(self.agents.exists())

    def test_remove_without_section_leaves_file_untouched(self):
        original = "# Untouched\n"
        self.agents.write_text(original)
        result = agents_remove(str(self.project))
        self.assertFalse(result["removed"])
        self.assertFalse(result["changed"])
        self.assertEqual(self.agents.read_text(), original)

    def test_remove_missing_file(self):
        result = agents_remove(str(self.project))
        self.assertFalse(result["removed"])
        self.assertFalse(result["file_deleted"])
        status = agents_status(str(self.project))
        self.assertFalse(status["exists"])
        self.assertFalse(status["integrated"])

    def test_malformed_markers_are_reported_and_never_rewritten(self):
        broken = f"# Top\n{BEGIN_MARKER}\nsome text without end marker\n"
        self.agents.write_text(broken)
        status = agents_status(str(self.project))
        self.assertTrue(status["exists"])
        self.assertTrue(status["malformed"])
        self.assertFalse(status["integrated"])
        for func in (agents_init, agents_remove):
            with self.assertRaises(ProotADBError) as ctx:
                func(str(self.project))
            self.assertEqual(ctx.exception.code, "AGENTS_MALFORMED")
        self.assertEqual(self.agents.read_text(), broken)

    def test_end_marker_before_begin_marker_is_malformed(self):
        self.agents.write_text(f"{END_MARKER}\ntext\n{BEGIN_MARKER}\n")
        self.assertTrue(agents_status(str(self.project))["malformed"])
        with self.assertRaises(ProotADBError):
            agents_init(str(self.project))

    def test_symlink_is_refused(self):
        real = self.root / "real_agents.md"
        real.write_text("# Real file\n")
        os.symlink(real, self.agents)
        for func in (agents_init, agents_remove):
            with self.assertRaises(ProotADBError) as ctx:
                func(str(self.project))
            self.assertEqual(ctx.exception.code, "UNSAFE_PATH")
        self.assertEqual(real.read_text(), "# Real file\n")
        self.assertTrue(self.agents.is_symlink())

    def test_path_resolution_variants(self):
        self.assertEqual(resolve_agents_path(str(self.project)), self.agents)
        custom = self.project / "CUSTOM.md"
        self.assertEqual(resolve_agents_path(str(custom)), custom)
        self.assertEqual(resolve_agents_path(str(self.project / "AGENTS.md")), self.project / "AGENTS.md")
        self.assertEqual(resolve_agents_path(str(self.project / "newdir")), self.project / "newdir" / "AGENTS.md")
        with self.assertRaises(ProotADBError) as ctx:
            agents_init(str(self.project / "missing-dir"))
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
        result = agents_init(str(custom))
        self.assertTrue(custom.is_file())
        self.assertEqual(result["path"], str(custom))

    def test_file_permissions_are_preserved_on_update(self):
        self.agents.write_text("# Existing\n")
        os.chmod(self.agents, 0o640)
        agents_init(str(self.project))
        self.assertEqual(os.stat(self.agents).st_mode & 0o777, 0o640)


class AgentCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name) / "proj"
        self.project.mkdir()
        self.cfg = Path(self.tmp.name) / "config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_cli_init_status_remove_json(self):
        rc, out, err = run_main(["agent", "init", "--path", str(self.project), "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        payload = json.loads(out)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["operation"], "agent.init")
        self.assertTrue(payload["created"])

        rc, out, err = run_main(["agent", "status", "--path", str(self.project), "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        status = json.loads(out)
        self.assertEqual(status["operation"], "agent.status")
        self.assertTrue(status["integrated"])
        self.assertTrue(status["up_to_date"])

        rc, out, err = run_main(["agent", "remove", "--path", str(self.project), "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        removed = json.loads(out)
        self.assertEqual(removed["operation"], "agent.remove")
        self.assertTrue(removed["removed"])
        self.assertTrue(removed["file_deleted"])

    def test_cli_preserves_existing_agents_md(self):
        agents = self.project / "AGENTS.md"
        agents.write_text("# Existing OpenCode instructions\n\nDo not delete.\n")
        rc, out, _ = run_main(["agent", "init", "--path", str(self.project), "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0)
        rc, out, _ = run_main(["agent", "remove", "--path", str(self.project), "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0)
        self.assertEqual(agents.read_text(), "# Existing OpenCode instructions\n\nDo not delete.\n")

    def test_cli_human_output(self):
        rc, out, _ = run_main(["agent", "init", "--path", str(self.project), "--no-color"], config_path=self.cfg)
        self.assertEqual(rc, 0)
        self.assertIn("Created", out)
        self.assertIn("PRootADB", out)
        rc, out, _ = run_main(["agent", "status", "--path", str(self.project), "--no-color"], config_path=self.cfg)
        self.assertIn("up to date", out)
        rc, out, _ = run_main(["agent", "remove", "--path", str(self.project), "--no-color"], config_path=self.cfg)
        self.assertIn("Removed the PRootADB section", out)


if __name__ == "__main__":
    unittest.main()
