"""Library tools hand Altium the library path in the form it names documents
(backslashes): a library opened through a forward-slash path is held under that form,
and a lookup with backslashes then misses it (no Altium needed).

Run from altium-mcp/:  uv run --with pytest python -m pytest server/tests/test_library_paths.py
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


class TestLibraryPaths(unittest.IsolatedAsyncioTestCase):
    async def test_forward_slash_paths_reach_altium_with_backslashes(self):
        import main

        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp) / "My.SchLib"
            lib.write_bytes(b"")
            given = str(lib).replace("\\", "/")
            sent = AsyncMock(return_value={"success": True, "result": {}})
            with patch.object(main.altium_bridge, "execute_command", sent):
                await main.get_symbol_primitives(None, library_path=given)
                await main.get_footprint_primitives(None, library_path=given)
                await main.search_library_symbol(None, "R1", library_path=given)
            paths = [c.args[1]["library_path"] for c in sent.await_args_list]
            self.assertEqual(len(paths), 3)
            for p in paths:
                self.assertNotIn("/", p)
                self.assertEqual(Path(p).name, "My.SchLib")


if __name__ == "__main__":
    unittest.main()
