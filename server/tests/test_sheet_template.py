"""Unit tests for sheet templates: harness_parser.sheet_template_file and
add_harness_wiring(sheet_template=...) (bridge mocked, never reaches Altium).

Run from the altium-mcp root:  uv run --with pytest python -m pytest server/tests -q
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from harness_fixture import write_wirdoc  # noqa: E402


def _sheet(template: str | None) -> list[dict[str, str]]:
    """A sheet record (RECORD=31) with or without a template, as Altium saves it."""
    rec = {"RECORD": "31", "SheetStyle": "8", "BorderOn": "T"}
    if template is not None:
        rec["TemplateFileName"] = template
    return [rec]


class TestSheetTemplateFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_the_template(self):
        from harness_parser import sheet_template_file

        doc = write_wirdoc(self.folder / "MCP_Test_tpl.WirDoc", _sheet("templates\\Sheet D.WirDot"))
        self.assertEqual(sheet_template_file(doc), "templates\\Sheet D.WirDot")

    def test_no_template(self):
        from harness_parser import sheet_template_file

        doc = write_wirdoc(self.folder / "MCP_Test_none.WirDoc", _sheet(None))
        self.assertIsNone(sheet_template_file(doc))
        doc = write_wirdoc(self.folder / "MCP_Test_empty.WirDoc", _sheet(""))
        self.assertIsNone(sheet_template_file(doc))


class TestAddHarnessWiringTemplate(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.bridge_patcher = patch(
            "main.altium_bridge._execute_command_locked",
            new_callable=AsyncMock,
            return_value={"success": True, "result": {"success": True, "saved": True}},
        )
        self.mock_bridge = self.bridge_patcher.start()
        self.lock_patcher = patch("main.BRIDGE_LOCK_FILE", self.folder / "bridge.lock")
        self.lock_patcher.start()
        self.spec_patcher = patch(
            "harness_tools.HARNESS_SPEC_FILE", self.folder / "harness_wiring_spec.txt"
        )
        self.spec_patcher.start()
        self.template = self.folder / "Sheet D.WirDot"
        self.template.write_bytes(b"")

    async def asyncTearDown(self):
        self.spec_patcher.stop()
        self.lock_patcher.stop()
        self.bridge_patcher.stop()
        self.tmp.cleanup()

    async def test_refuses_a_non_template_file(self):
        import harness_tools

        doc = write_wirdoc(self.folder / "MCP_Test_a.WirDoc", _sheet(None))
        out = json.loads(
            await harness_tools.add_harness_wiring(
                None, document_path=str(doc), sheet_template=str(self.folder / "x.SchDoc")
            )
        )
        self.assertFalse(out["success"])
        self.assertIn(".WirDot or .SchDot", out["error"])
        self.mock_bridge.assert_not_called()

    async def test_refuses_a_missing_template(self):
        import harness_tools

        doc = write_wirdoc(self.folder / "MCP_Test_b.WirDoc", _sheet(None))
        out = json.loads(
            await harness_tools.add_harness_wiring(
                None, document_path=str(doc), sheet_template=str(self.folder / "No.WirDot")
            )
        )
        self.assertFalse(out["success"])
        self.assertIn("no such template", out["error"])
        self.mock_bridge.assert_not_called()

    async def test_sends_the_record_and_checks_the_saved_file(self):
        import harness_tools

        # The saved file already names the requested template: applied
        doc = write_wirdoc(self.folder / "MCP_Test_c.WirDoc", _sheet(str(self.template.resolve())))
        out = json.loads(
            await harness_tools.add_harness_wiring(
                None, document_path=str(doc), sheet_style="D", sheet_template=str(self.template)
            )
        )
        spec = (self.folder / "harness_wiring_spec.txt").read_text(encoding="utf-8")
        lines = spec.splitlines()
        self.assertTrue(lines[1].startswith("SHEET_STYLE|"))
        self.assertTrue(lines[2].startswith("SHEET_TEMPLATE|"))
        self.assertTrue(out["sheet_template"]["applied"])
        self.assertTrue(out["success"])

    async def test_template_not_saved_is_a_failure(self):
        import harness_tools

        doc = write_wirdoc(self.folder / "MCP_Test_d.WirDoc", _sheet("templates\\Sheet C.WirDot"))
        out = json.loads(
            await harness_tools.add_harness_wiring(
                None, document_path=str(doc), sheet_template=str(self.template)
            )
        )
        self.assertFalse(out["sheet_template"]["applied"])
        self.assertFalse(out["success"])

    async def test_size_only_change_warns_about_the_template(self):
        import harness_tools

        doc = write_wirdoc(self.folder / "MCP_Test_e.WirDoc", _sheet("templates\\Sheet C.WirDot"))
        out = json.loads(
            await harness_tools.add_harness_wiring(None, document_path=str(doc), sheet_style="D")
        )
        self.assertTrue(any("sheet_template" in w for w in out.get("warnings", [])))


if __name__ == "__main__":
    unittest.main()
