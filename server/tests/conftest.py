"""pytest: keep the server's post-mortem file (main.LAST_FAULT_FILE) out of the
user's data folder while tests make commands fail, and run as if the user's
desktop were shown (not locked)."""

import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True, scope="session")
def _last_fault_in_temp():
    import main

    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(main, "LAST_FAULT_FILE", Path(tmp) / "last_fault.json"),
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
