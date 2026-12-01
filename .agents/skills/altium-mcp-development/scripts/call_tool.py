"""Call an altium-mcp tool function from this checkout, bypassing a stale MCP server.

Usage (with the server's venv python):
    python call_tool.py <tool_name> '<json kwargs>'
    python call_tool.py <tool_name> @kwargs.json
    python call_tool.py <tool_name>                 # no arguments

Prints the tool's return value; images (get_screenshot) are saved as PNG files in
the system temp folder and their paths printed. Uses the same code path as the MCP tool
(validation, spec encoding, bridge lock), so it is safe alongside a running
server: the bridge lock makes the two take turns.
"""

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

SERVER = Path(__file__).resolve().parents[4] / "server"
sys.path.insert(0, str(SERVER))

import main  # noqa: E402


def _tool_function(name: str):
    """The async function of a tool: one of main.py's, or one a tool module
    that main.py imports (harness_tools.py, ...) defines."""
    modules = [main] + [
        m for m in list(sys.modules.values())
        if getattr(m, "__file__", None) and Path(m.__file__).resolve().parent == SERVER
    ]
    for module in modules:
        tool = getattr(module, name, None)
        if tool is not None and asyncio.iscoroutinefunction(tool):
            return tool
    return None


def _kwargs(arg: str | None) -> dict:
    if not arg:
        return {}
    if arg.startswith("@"):
        return json.loads(Path(arg[1:]).read_text(encoding="utf-8"))
    return json.loads(arg)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    tool = _tool_function(sys.argv[1])
    if tool is None:
        sys.exit(f"no async tool function {sys.argv[1]!r} in {SERVER}")
    result = asyncio.run(tool(None, **_kwargs(sys.argv[2] if len(sys.argv) > 2 else None)))
    for item in result if isinstance(result, list) else [result]:
        data = getattr(item, "data", None)
        if isinstance(data, bytes):
            out = Path(tempfile.gettempdir()) / f"altium_mcp_{sys.argv[1]}_{time.time_ns()}.png"
            out.write_bytes(data)
            print(f"image saved: {out}")
        else:
            print(item)
