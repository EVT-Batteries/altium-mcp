"""Tests for finding Altium's X2.EXE without asking the user."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import altium_install  # noqa: E402


def _make_exe(folder):
    os.makedirs(folder, exist_ok=True)
    exe = os.path.join(folder, "X2.EXE")
    open(exe, "wb").close()
    return exe


class RegistryInstallsTest(unittest.TestCase):
    def test_newest_version_first_whatever_the_folder_name(self):
        builds = [
            {"ProgramsInstallPath": r"C:\Program Files\Altium\AD24", "Version": "24.10.1.45"},
            {"ProgramsInstallPath": r"D:\Program Files\Altium\AD25", "Version": "26.11.1.5"},
            {"ProgramsInstallPath": r"C:\Program Files\Altium\AD26", "Version": "26.2.0.7"},
        ]
        self.assertEqual(altium_install.registry_installs(builds), [
            r"D:\Program Files\Altium\AD25\X2.EXE",
            r"C:\Program Files\Altium\AD26\X2.EXE",
            r"C:\Program Files\Altium\AD24\X2.EXE",
        ])

    def test_uninstalled_and_pathless_builds_are_skipped(self):
        builds = [
            {"ProgramsInstallPath": r"C:\Old", "Version": "25.0.0.1", "Installed": "False"},
            {"Version": "27.0.0.1"},
            {"ProgramsInstallPath": r"C:\Kept", "Version": "24.0.0.1", "Installed": "True"},
        ]
        self.assertEqual(altium_install.registry_installs(builds), [r"C:\Kept\X2.EXE"])

    def test_reading_the_real_registry_does_not_fail(self):
        self.assertIsInstance(altium_install.registry_installs(), list)


class ScannedInstallsTest(unittest.TestCase):
    def test_highest_ad_number_first(self):
        with tempfile.TemporaryDirectory() as base:
            for name in ("AD9", "AD24", "AD25"):
                os.makedirs(os.path.join(base, name))
            found = altium_install.scanned_installs(base)
        self.assertEqual([os.path.basename(os.path.dirname(p)) for p in found],
                         ["AD25", "AD24", "AD9"])

    def test_missing_base_folder_gives_nothing(self):
        self.assertEqual(altium_install.scanned_installs(r"Z:\no\such\folder"), [])


class FindAltiumExeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _patch(self, registry=(), running=(), scanned=()):
        def source(paths):
            if isinstance(paths, Exception):
                def fail():
                    raise paths
                return fail
            return lambda: list(paths)
        return mock.patch.multiple(altium_install,
                                   registry_installs=source(registry),
                                   running_installs=source(running),
                                   scanned_installs=source(scanned))

    def test_registry_wins_over_running_and_scanned(self):
        reg = _make_exe(os.path.join(self.tmp.name, "reg"))
        run = _make_exe(os.path.join(self.tmp.name, "run"))
        with self._patch(registry=[reg], running=[run], scanned=[run]):
            self.assertEqual(altium_install.find_altium_exe(), reg)

    def test_paths_that_do_not_exist_are_passed_over(self):
        run = _make_exe(os.path.join(self.tmp.name, "run"))
        gone = os.path.join(self.tmp.name, "gone", "X2.EXE")
        with self._patch(registry=[gone], running=[run]):
            self.assertEqual(altium_install.find_altium_exe(), run)

    def test_a_failing_source_falls_through_to_the_next(self):
        scan = _make_exe(os.path.join(self.tmp.name, "scan"))
        with self._patch(running=OSError("snapshot failed"), scanned=[scan]):
            self.assertEqual(altium_install.find_altium_exe(), scan)

    def test_nothing_found_gives_empty_string(self):
        with self._patch():
            self.assertEqual(altium_install.find_altium_exe(), "")


class ExeFromEnvTest(unittest.TestCase):
    """ALTIUM_MCP_EXE: the executable or its install folder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = os.path.join(self.tmp.name, "ADNew")
        self.exe = _make_exe(self.folder)

    def test_unset_gives_nothing(self):
        self.assertEqual(altium_install.exe_from_env({}), ("", ""))
        self.assertEqual(altium_install.exe_from_env({"ALTIUM_MCP_EXE": "  "}), ("", ""))

    def test_executable_or_install_folder(self):
        for value in (self.exe, self.folder, f'"{self.folder}"'):
            path, problem = altium_install.exe_from_env({"ALTIUM_MCP_EXE": value})
            self.assertEqual((os.path.normcase(path), problem), (os.path.normcase(self.exe), ""))

    def test_missing_path_is_a_problem(self):
        path, problem = altium_install.exe_from_env(
            {"ALTIUM_MCP_EXE": os.path.join(self.tmp.name, "nothing")}
        )
        self.assertEqual(path, "")
        self.assertIn("names no X2.EXE", problem)


class DiscoverWithEnvTest(unittest.TestCase):
    """AltiumConfig.discover_altium with ALTIUM_MCP_EXE set: it wins, and it
    is never written into config.json."""

    def setUp(self):
        import json

        import main

        self.main, self.json = main, json
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.saved = _make_exe(os.path.join(self.tmp.name, "ADOld"))
        self.chosen = _make_exe(os.path.join(self.tmp.name, "ADNew"))
        self.config_file = os.path.join(self.tmp.name, "config.json")
        with open(self.config_file, "w", encoding="utf-8") as f:
            json.dump({"altium_exe_path": self.saved}, f)
        for target, value in (
            (main, {"CONFIG_FILE": __import__("pathlib").Path(self.config_file)}),
            (altium_install, {"running_installs": lambda: []}),
        ):
            patcher = mock.patch.multiple(target, **value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def config_on_disk(self):
        with open(self.config_file, encoding="utf-8") as f:
            return self.json.load(f)["altium_exe_path"]

    def test_env_wins_and_is_not_saved(self):
        config = self.main.AltiumConfig()
        with mock.patch.dict(os.environ, {"ALTIUM_MCP_EXE": self.chosen}):
            self.assertTrue(config.discover_altium())
            self.assertEqual(os.path.normcase(config.altium_exe_path), os.path.normcase(self.chosen))
            self.assertEqual(config.exe_source, "env")
            config.save_config()
        self.assertEqual(self.config_on_disk(), self.saved)

    def test_env_wins_over_a_running_altium(self):
        config = self.main.AltiumConfig()
        with mock.patch.dict(os.environ, {"ALTIUM_MCP_EXE": self.chosen}), \
                mock.patch.object(altium_install, "running_installs", lambda: [self.saved]):
            config.discover_altium()
        self.assertEqual(os.path.normcase(config.altium_exe_path), os.path.normcase(self.chosen))

    def test_bad_env_falls_back_and_says_why(self):
        config = self.main.AltiumConfig()
        with mock.patch.dict(os.environ, {"ALTIUM_MCP_EXE": os.path.join(self.tmp.name, "x")}):
            self.assertTrue(config.discover_altium())
        self.assertEqual(config.altium_exe_path, self.saved)
        self.assertEqual(config.exe_source, "config.json")
        self.assertIn("names no X2.EXE", config.env_exe_problem)

    def test_unset_env_returns_to_config(self):
        config = self.main.AltiumConfig()
        with mock.patch.dict(os.environ, {"ALTIUM_MCP_EXE": self.chosen}):
            config.discover_altium()
        with mock.patch.dict(os.environ, {"ALTIUM_MCP_EXE": ""}):
            config.discover_altium()
        self.assertEqual((config.altium_exe_path, config.exe_source), (self.saved, "config.json"))


class RunningInsteadOfTest(unittest.TestCase):
    """A saved path naming an install other than the running Altium."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old = _make_exe(os.path.join(self.tmp.name, "ADOld"))
        self.new = _make_exe(os.path.join(self.tmp.name, "ADNew"))

    def _running(self, paths):
        if isinstance(paths, Exception):
            def fail():
                raise paths
            return mock.patch.object(altium_install, "running_installs", fail)
        return mock.patch.object(altium_install, "running_installs", lambda: list(paths))

    def test_running_install_replaces_another_saved_one(self):
        with self._running([self.new]):
            self.assertEqual(altium_install.running_instead_of(self.old), self.new)

    def test_saved_install_that_runs_is_kept(self):
        with self._running([self.new, self.old]):
            self.assertEqual(altium_install.running_instead_of(self.old.upper()), "")

    def test_nothing_running_keeps_saved(self):
        with self._running([]):
            self.assertEqual(altium_install.running_instead_of(self.old), "")

    def test_no_saved_path_takes_the_running_one(self):
        with self._running([self.new]):
            self.assertEqual(altium_install.running_instead_of(""), self.new)

    def test_unreadable_process_list_keeps_saved(self):
        with self._running(OSError("snapshot failed")):
            self.assertEqual(altium_install.running_instead_of(self.old), "")

    def test_running_path_that_does_not_exist_is_ignored(self):
        gone = os.path.join(self.tmp.name, "gone", "X2.EXE")
        with self._running([gone]):
            self.assertEqual(altium_install.running_instead_of(self.old), "")


if __name__ == "__main__":
    unittest.main()
