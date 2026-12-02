"""get_screenshot's document_path / zoom (view_type form) next to upstream's
target= form: routing only, no Altium and no window is touched.

Run from altium-mcp/:  uv run --with pytest python -m pytest server/tests/test_screenshot_document.py
"""

import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import main


class TestScreenshotDocumentPath(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patchers = [
            patch("main._desktop_denied", return_value=False),
            patch("main._view_type_screenshot", AsyncMock(return_value=json.dumps({"success": False}))),
            patch("main._target_screenshot", AsyncMock(return_value=json.dumps({"success": False}))),
        ]
        for p in self.patchers:
            p.start()

    async def asyncTearDown(self):
        for p in reversed(self.patchers):
            p.stop()

    def test_view_type_follows_the_extension(self):
        self.assertEqual(main._view_type_for_document("a/H1.HarDwf"), "dwf")
        self.assertEqual(main._view_type_for_document("a/S.MbsDoc"), "mbs")
        self.assertEqual(main._view_type_for_document("a/B.PcbDoc"), "pcb")
        self.assertEqual(main._view_type_for_document("a/W1.WirDoc"), "sch")
        self.assertEqual(main._view_type_for_document("a/L1.LdrDoc"), "sch")

    async def test_document_path_goes_to_the_view_type_capture(self):
        await main.get_screenshot(None, view_type="sch", document_path="W1.WirDoc", zoom="document")
        main._view_type_screenshot.assert_awaited_once_with("sch", None, "W1.WirDoc", "document")
        main._target_screenshot.assert_not_awaited()

    async def test_document_path_without_view_type(self):
        await main.get_screenshot(None, document_path="D1.HarDwf", zoom=2)
        main._view_type_screenshot.assert_awaited_once_with("dwf", None, "D1.HarDwf", 2)

    async def test_zoom_alone_means_a_sheet(self):
        await main.get_screenshot(None, zoom=[0, 0, 1000, 1000])
        self.assertEqual(main._view_type_screenshot.await_args.args[0], "sch")

    async def test_document_path_with_target_is_refused(self):
        out = json.loads(await main.get_screenshot(None, target="current", document_path="W1.WirDoc"))
        self.assertFalse(out["success"])
        self.assertIn("view_type", out["error"])
        main._view_type_screenshot.assert_not_awaited()
        main._target_screenshot.assert_not_awaited()

    async def test_upstream_forms_unchanged(self):
        await main.get_screenshot(None)
        main._target_screenshot.assert_awaited_once()
        self.assertEqual(main._target_screenshot.await_args.args[0].kind, "current")
        await main.get_screenshot(None, view_type="pcb")
        main._view_type_screenshot.assert_awaited_once_with("pcb", None, None, None)


class TestRaiseWithoutActivating(unittest.TestCase):
    def test_topmost_then_back_never_activates(self):
        """HWND_TOP leaves a background window behind the foreground one."""
        with patch.object(main.win32gui, "SetWindowPos") as swp:
            main._raise_without_activating(42)
        inserts = [c.args[1] for c in swp.call_args_list]
        self.assertEqual(inserts, [main.win32con.HWND_TOPMOST, main.win32con.HWND_NOTOPMOST])
        for c in swp.call_args_list:
            self.assertTrue(c.args[6] & main.win32con.SWP_NOACTIVATE)


if __name__ == "__main__":
    unittest.main()
