"""The guard of conftest.py: no test reaches a running Altium by accident."""

import os
import subprocess
import sys
from unittest.mock import Mock

import pytest

if __package__:
    from .conftest import EXCHANGE_DIR, ReachedAltium
else:
    from conftest import EXCHANGE_DIR, ReachedAltium

pytestmark = pytest.mark.skipif(bool(os.environ.get("ALTIUM_INTEGRATION")), reason="live run")


@pytest.mark.parametrize("command", [
    '"C:\\none\\X2.EXE" -RScriptingSystem:RunScriptFile(x)',
    ["C:\\none\\x2.exe", "-REditScript:Stop"],
])
def test_altium_is_not_started(command):
    with pytest.raises(ReachedAltium):
        subprocess.Popen(command, shell=isinstance(command, str))


@pytest.mark.parametrize("mode", ["w", "a", "r+b"])
def test_exchange_folder_is_not_written(mode):
    with pytest.raises(ReachedAltium):
        open(EXCHANGE_DIR / "guard_probe.json", mode)
    assert not (EXCHANGE_DIR / "guard_probe.json").exists()


def test_the_state_of_a_running_altium_does_not_count():
    # an Altium that hangs or shows a dialog must not fail an unrelated test
    import sandbox

    assert isinstance(sandbox.altium_hung, Mock) and sandbox.altium_hung() is False
    assert isinstance(sandbox.altium_dialogs, Mock) and sandbox.altium_dialogs() == []


def test_other_programs_and_files_are_free(tmp_path):
    (tmp_path / "request.json").write_text("{}", encoding="utf-8")
    assert subprocess.run([sys.executable, "-c", "pass"]).returncode == 0
