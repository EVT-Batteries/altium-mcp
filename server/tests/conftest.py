"""pytest: keep the server's post-mortem file (main.LAST_FAULT_FILE) out of the
user's data folder while tests make commands fail."""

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
