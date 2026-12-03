"""Post-mortem record of failed bridge commands and the empty-response guard
(no Altium needed).

Run from altium-mcp/:  uv run --with pytest python -m pytest server/tests/test_bridge_faults.py
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


class TestRecordFault(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import main

        self.main = main
        self.tmp = tempfile.TemporaryDirectory()
        self.fault = Path(self.tmp.name) / "sub" / "last_fault.json"
        self.patch = patch.object(main, "LAST_FAULT_FILE", self.fault)
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    async def test_failed_command_is_recorded(self):
        failed = {"success": False, "error": "boom", "still_running": True, "big": "x" * 10}
        with patch.object(
            self.main.altium_bridge, "_run_command_locked", AsyncMock(return_value=failed)
        ):
            out = await self.main.altium_bridge._execute_command_locked("cmd_x", {})
        self.assertEqual(out, failed)
        data = json.loads(self.fault.read_text(encoding="utf-8"))
        self.assertEqual(data["command"], "cmd_x")
        self.assertEqual(data["error"], "boom")
        self.assertTrue(data["still_running"])
        self.assertNotIn("big", data)

    async def test_success_is_not_recorded(self):
        with patch.object(
            self.main.altium_bridge,
            "_run_command_locked",
            AsyncMock(return_value={"success": True, "result": {}}),
        ):
            await self.main.altium_bridge._execute_command_locked("cmd_y", {})
        self.assertFalse(self.fault.exists())

    def test_record_never_raises(self):
        with patch.object(self.main, "LAST_FAULT_FILE", Path(self.tmp.name)):  # a folder
            self.main.record_fault("cmd", {"success": False, "error": "e"})


class TestServerStatus(unittest.IsolatedAsyncioTestCase):
    async def test_status_names_the_server_process(self):
        import main

        with patch.object(main.altium_bridge.config, "discover_altium"), patch(
            "main._transport_status", return_value={"mode": "launch"}
        ):
            status = json.loads(await main.get_server_status(None))
        self.assertEqual(status["server_pid"], os.getpid())
        self.assertEqual(status["server_started"], main.SERVER_STARTED)
        self.assertEqual(status["bridge_transport"], {"mode": "launch"})


class TestEmptyResponse(unittest.IsolatedAsyncioTestCase):
    async def test_empty_response_is_not_opened(self):
        import main

        with tempfile.TemporaryDirectory() as tmp:
            resp = Path(tmp) / "response.json"
            resp.write_bytes(b"")
            opened = []

            def reader(path):
                opened.append(path)
                return "{}"

            with patch.object(main, "RESPONSE_FILE", resp), patch(
                "main.read_altium_text", side_effect=reader
            ), patch("main.asyncio.sleep", AsyncMock()):
                text = await main.AltiumBridge._read_response_text()
            self.assertEqual(opened, [])
            self.assertEqual(text, "")
            resp.write_text('{"success": true}', encoding="utf-8")
            with patch.object(main, "RESPONSE_FILE", resp):
                text = await main.AltiumBridge._read_response_text()
            self.assertEqual(json.loads(text), {"success": True})


if __name__ == "__main__":
    unittest.main()
