"""pytest: keep the server's post-mortem file (main.LAST_FAULT_FILE) out of the
user's data folder while tests make commands fail, and run as if the user's
desktop were shown (not locked). A test that would reach a running Altium fails
before anything is sent (_no_live_altium)."""

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # server/, for a file run alone

EXCHANGE_DIR = Path("C:/Users/Public/altium_mcp")  # main.EXCHANGE_DIR, before any patch


class ReachedAltium(AssertionError):
    """A test was about to start a script in Altium or write its exchange folder."""


def _no_live_altium(event, args):
    """Audit hook: whatever a test forgot to mock, X2.EXE is not started and no
    file of the exchange folder is written (a pump command starts with one)."""
    if event == "subprocess.Popen":
        command = args[1] if isinstance(args[1], str) else " ".join(map(str, args[1] or []))
        if "x2.exe" in f"{args[0] or ''} {command}".lower():
            raise ReachedAltium(f"a test would run Altium: {command[:200]}")
    elif event == "open" and isinstance(args[0], (str, os.PathLike)):
        path, mode, flags = args
        writes = any(c in (mode or "") for c in "wax+") or (flags or 0) & (os.O_WRONLY | os.O_RDWR)
        if writes and str(EXCHANGE_DIR).lower() in os.path.abspath(path).lower():
            raise ReachedAltium(f"a test would write {path}: patch the exchange files "
                                "(altium-mcp-development skill, section 7)")


if not os.environ.get("ALTIUM_INTEGRATION"):
    sys.addaudithook(_no_live_altium)


@pytest.fixture(autouse=True, scope="session")
def _last_fault_in_temp():
    import main

    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(main, "LAST_FAULT_FILE", Path(tmp) / "last_fault.json"),
    ):
        yield


@pytest.fixture(autouse=True, scope="session")
def _altium_idle():
    """The server asks Windows whether a running Altium hangs or shows a dialog.
    Tests run as if it did neither; one about these states patches them itself."""
    import sandbox

    if os.environ.get("ALTIUM_INTEGRATION"):
        yield
        return
    with (
        patch.object(sandbox, "altium_hung", return_value=False),
        patch.object(sandbox, "altium_dialogs", side_effect=lambda *a, **k: []),
    ):
        yield


@pytest.fixture(autouse=True, scope="session")
def _desktop_shown():
    """get_screenshot refuses on a locked workstation: tests run as if the
    user's desktop were shown, whatever the machine shows."""
    import window_capture

    with (
        patch.object(window_capture, "lock_screen_shown", return_value=False),
        patch.object(window_capture, "input_desktop_name", return_value="Default"),
    ):
        yield
