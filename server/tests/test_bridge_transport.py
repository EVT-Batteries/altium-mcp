"""Bridge transports: launch vs the resident pump (no Altium, no real windows).

The pump's window calls go through a fake with Win32's methods; "Altium" is
simulated by callbacks that read request.json and answer as the bridge's Run
does (delete the request, write progress.txt, answer with the request_id).

Run from server/:  python -m unittest tests.test_bridge_transport -v
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import bridge_transport as bt
import script_bundle

SERVER = Path(__file__).resolve().parent.parent
PRJSCR = SERVER / "AltiumScript" / "Altium_API.PrjScr"


def serve(exchange: Path, result=None, executed: list | None = None) -> None:
    """What Run does with request.json: consume it, report progress, answer."""
    req = exchange / "request.json"
    if not req.exists():
        return
    data = json.loads(req.read_text())
    req.unlink()
    (exchange / "progress.txt").write_text("now")
    if executed is not None:
        executed.append((data["command"], data["request_id"]))
    answer = result if result is not None else {"command": data["command"]}
    if data["command"].startswith("pump_"):
        answer = {"pump": "altium-mcp"}
    (exchange / "response.json").write_text(
        json.dumps(
            {"success": True, "request_id": data["request_id"], "result": answer}
        )
    )


class FakeWin32:
    """Win32's methods over a dict of windows; post_wake runs on_wake."""

    def __init__(self, exchange: Path, pids=(42,)):
        self.exchange = exchange
        self.pids = set(pids)
        self.windows: dict[str, bt.PumpWindow] = {}  # caption -> window
        self.alive: set[int] = set()
        self.on_wake = None  # callable() or None (a dead pump)
        self.posts = 0
        self.busy = ""
        self.hidden: list[int] = []
        self.post_ok = True

    def add(self, token: str, form: int = 100) -> bt.PumpWindow:
        w = bt.PumpWindow(form, form + 1, 42, 7)
        self.windows[f"{bt.FORM_CAPTION} {token}"] = w
        self.alive.add(form)
        return w

    def altium_pids(self):
        return set(self.pids)

    def is_pump_window(self, w, caption, pids):
        return w.form in self.alive and self.windows.get(caption) == w and w.pid in pids

    def find_pump_window(self, caption, pids):
        w = self.windows.get(caption)
        return w if w is not None and self.is_pump_window(w, caption, pids) else None

    def post_wake(self, w):
        self.posts += 1
        if not self.post_ok:
            return False
        if self.on_wake is not None:
            self.on_wake()
        return True

    def hide(self, w):
        self.hidden.append(w.form)

    def busy_reason(self, w):
        return self.busy


def write_ready(exchange: Path, token="abc123", bundle_hash="h1"):
    (exchange / bt.READY_NAME).write_text(
        json.dumps(
            {
                "pump": "altium-mcp",
                "token": token,
                "bundle_hash": bundle_hash,
                "form_caption": f"{bt.FORM_CAPTION} {token}",
                "started": "now",
            }
        )
    )


class TempExchange(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Path(self.tmp.name)
        self.win = FakeWin32(self.ex)
        self.pump = bt.PumpTransport(self.ex, win32=self.win)
        self.fast = [
            patch.object(bt, "PICKUP_TIMEOUT", 0.2),
            patch.object(bt, "WITHDRAW_GRACE", 0.2),
            patch.object(bt, "BUSY_WAIT", 0.2),
        ]
        for p in self.fast:
            p.start()

    async def asyncTearDown(self):
        for p in self.fast:
            p.stop()
        self.tmp.cleanup()

    def request(self, command="get_all_nets"):
        (self.ex / "request.json").write_text(
            json.dumps({"command": command, "request_id": "r1"}, indent=2)
        )


class TestSelection(unittest.TestCase):
    def test_default_config_and_env(self):
        self.assertEqual(bt.resolve_mode(None, {}), (bt.DEFAULT_MODE, "default"))
        self.assertEqual(bt.resolve_mode("Auto", {}), ("auto", "config.json"))
        self.assertEqual(
            bt.resolve_mode("launch", {bt.ENV_VAR: "pump"}), ("pump", bt.ENV_VAR)
        )

    def test_unknown_values_are_ignored(self):
        self.assertEqual(
            bt.resolve_mode("auto", {bt.ENV_VAR: "fast"}), ("auto", "config.json")
        )
        self.assertEqual(bt.resolve_mode("resident", {}), (bt.DEFAULT_MODE, "default"))

    def test_misnamed_env_setting_is_named(self):
        env = {"bridge_transport": "auto", "PATH": "x", "MY_TRANSPORT": "tcp"}
        self.assertEqual(bt.misnamed_settings(env), ["bridge_transport"])
        with self.assertLogs(bt.logger, "WARNING") as logs:
            self.assertEqual(bt.resolve_mode(None, env), (bt.DEFAULT_MODE, "default"))
        self.assertIn("bridge_transport", logs.output[0])
        self.assertEqual(bt.misnamed_settings({bt.ENV_VAR: "auto"}), [])

    def test_default_is_launch_until_verified(self):
        self.assertEqual(bt.DEFAULT_MODE, bt.LAUNCH)

    def test_blocking_reason(self):
        self.assertEqual(bt.blocking_reason([], None), "")
        msg = bt.blocking_reason(["TMessageForm 'Confirm'"], "TMessageForm 'Confirm'")
        self.assertIn("TMessageForm 'Confirm'", msg)
        self.assertEqual(msg.count("Confirm"), 1)
        self.assertIn(
            "Nothing was sent", bt.blocking_reason([], "TUnsavedForm 'Unsaved Changes'")
        )

    def test_wpf_boxes_are_named(self):
        wpf = bt.describe_window("HwndWrapper[X2.EXE;;0123-abcd]", "Error")
        self.assertIn("WPF box 'Error'", wpf)
        self.assertNotIn("0123-abcd", wpf)
        self.assertIn("close it in Altium", bt.blocking_reason([], wpf))
        self.assertIn("recovery closes it", wpf)
        other = bt.describe_window("HwndWrapper[X2.EXE;;0123-abcd]", "Unsaved Changes")
        self.assertIn("does not answer it", other)
        self.assertEqual(bt.describe_window("TMessageForm", "Confirm"), "TMessageForm 'Confirm'")

    def test_ready_file_parsing(self):
        ok = bt.parse_ready(
            json.dumps({"pump": "altium-mcp", "token": "t1", "bundle_hash": "h"})
        )
        self.assertEqual(ok["token"], "t1")
        self.assertIsNone(bt.parse_ready(json.dumps({"pump": "other", "token": "t1"})))
        self.assertIsNone(
            bt.parse_ready(json.dumps({"pump": "altium-mcp", "token": ""}))
        )
        self.assertIsNone(bt.parse_ready("{not json"))
        self.assertIsNone(bt.parse_ready("[]"))

    def test_config_text(self):
        self.assertEqual(
            bt.config_text("shown", "h1", "t1"),
            b"placement=shown\r\nbundle_hash=h1\r\ntoken=t1\r\n",
        )


class TestBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_project_holds_bundle_and_pump_units_in_order(self):
        b = bt.build_pump(PRJSCR, self.out)
        self.assertEqual(b.folder, self.out / b.bundle_hash)
        text = b.project.read_text(encoding="latin-1")
        paths = [
            line.split("=", 1)[1]
            for line in text.splitlines()
            if line.startswith("DocumentPath=")
        ]
        self.assertEqual(paths, [bt.BUNDLE_UNIT, *bt.PUMP_UNITS])
        for name in paths:
            data = (b.folder / name).read_bytes()
            self.assertNotIn(b"\n", data.replace(b"\r\n", b""), name)  # CRLF only
        argv = b.start_argv("X2.EXE")
        self.assertEqual(argv[0], "X2.EXE")
        self.assertIn(f"ProjectName={b.project}|ProcName={bt.START_PROC}", argv[1])
        self.assertIs(bt.build_pump(PRJSCR, self.out), b)  # cached until a unit changes

    def test_launched_bundle_never_contains_the_pump(self):
        units = script_bundle.project_units(PRJSCR)
        self.assertFalse(
            [u for u in units if u.parent != PRJSCR.parent or "pump" in u.name.lower()]
        )
        self.assertNotIn("AmcpPump", script_bundle.bundle_text(units))

    def test_pump_names_do_not_clash_with_the_bridge(self):
        import re

        bridge = script_bundle.bundle_text(script_bundle.project_units(PRJSCR))
        self.assertFalse(re.search(r"\bAmcp\w*", bridge))
        for name in ("amcp_pump_core.pas", "AmcpPumpForm.pas"):
            text = (bt.PUMP_SOURCE_DIR / name).read_text(encoding="latin-1")
            routines = re.findall(
                r"^(?:function|procedure)\s+(\w+)", text, re.MULTILINE
            )
            self.assertTrue(routines)
            self.assertTrue(all(r.startswith("Amcp") for r in routines), routines)
            self.assertNotIn(
                b"\n", (bt.PUMP_SOURCE_DIR / name).read_bytes().replace(b"\r\n", b"")
            )

    def test_a_changed_pump_unit_changes_the_hash(self):
        src = self.out / "src"
        src.mkdir()
        for name in bt.PUMP_UNITS:
            (src / name).write_bytes((bt.PUMP_SOURCE_DIR / name).read_bytes())
        first = bt.build_pump(PRJSCR, self.out / "a", src)
        with open(src / "amcp_pump_core.pas", "ab") as f:
            f.write(b"// changed\r\n")
        os.utime(src / "amcp_pump_core.pas", (1, 1))
        second = bt.build_pump(PRJSCR, self.out / "a", src)
        self.assertNotEqual(first.bundle_hash, second.bundle_hash)
        self.assertTrue(first.project.exists() and second.project.exists())

    def test_old_pump_builds_are_pruned(self):
        root = self.out / "root"
        names = [f"{i:012x}" for i in range(6)]
        for age, name in enumerate(names):
            (root / name).mkdir(parents=True)
            (root / name / "x.pas").write_bytes(b"")
            os.utime(root / name, (1000 - age, 1000 - age))  # names[0] newest
        (root / "probe").mkdir()
        (root / "A_993439c5a2a0").mkdir()
        current = root / names[5]  # the oldest, but in use now
        deleted = bt.prune_pump_builds(root, current, keep=2)
        self.assertEqual(sorted(deleted), names[2:5])
        left = sorted(p.name for p in root.iterdir())
        self.assertEqual(left, sorted(["probe", "A_993439c5a2a0", *names[:2], names[5]]))


class TestLocate(TempExchange):
    async def test_no_ready_file(self):
        window, why = self.pump.locate("h1")
        self.assertIsNone(window)
        self.assertIn("not running", why)

    async def test_stale_hash_is_not_used(self):
        write_ready(self.ex, bundle_hash="old")
        self.win.add("abc123")
        window, why = self.pump.locate("new")
        self.assertIsNone(window)
        self.assertIn("stale", why)
        self.assertIsNotNone(self.pump.locate(None)[0])  # still found, to stop it

    async def test_ready_file_without_window_means_dead(self):
        write_ready(self.ex)
        window, why = self.pump.locate("h1")
        self.assertIsNone(window)
        self.assertIn("died", why)

    async def test_token_must_match_the_window_caption(self):
        write_ready(self.ex, token="new")
        self.win.add("old")
        self.assertIsNone(self.pump.locate("h1")[0])
        self.win.add("new", form=200)
        self.assertEqual(self.pump.locate("h1")[0].form, 200)

    async def test_stale_cached_handle_is_searched_again(self):
        write_ready(self.ex)
        w = self.win.add("abc123", form=100)
        self.assertEqual(self.pump.locate("h1")[0], w)
        self.win.alive.discard(100)  # window gone (Altium restarted ...)
        w2 = self.win.add("abc123", form=300)
        self.assertEqual(self.pump.locate("h1")[0], w2)
        self.win.alive.discard(300)
        self.assertIsNone(self.pump.locate("h1")[0])

    async def test_altium_not_running(self):
        write_ready(self.ex)
        self.win.pids = set()
        self.assertIn("not running", self.pump.locate("h1")[1])

    async def test_forget_deletes_the_ready_file(self):
        write_ready(self.ex)
        self.win.add("abc123")
        self.pump.forget("test")
        self.assertFalse((self.ex / bt.READY_NAME).exists())
        self.assertEqual(self.pump.dead_reason, "test")
        self.assertIsNone(self.pump.locate("h1")[0])


class TestWake(TempExchange):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        write_ready(self.ex)
        self.w = self.win.add("abc123")

    async def test_picked_up(self):
        executed = []
        self.win.on_wake = lambda: serve(self.ex, executed=executed)
        self.request()
        wake = await self.pump.wake(self.w)
        self.assertTrue(wake.picked)
        self.assertEqual(len(executed), 1)

    async def test_not_picked_up_is_withdrawn(self):
        self.request()
        wake = await self.pump.wake(self.w)
        self.assertEqual(wake.outcome, bt.WITHDRAWN)
        self.assertFalse(
            (self.ex / "request.json").exists()
        )  # nothing left to run later

    async def test_late_pickup_during_the_grace_counts_as_picked(self):
        # The pump read the request just before the server withdrew it: Run
        # wrote progress.txt after its own delete, so the request is taken
        self.request()
        self.win.on_wake = lambda: (self.ex / "progress.txt").write_text("now")
        with patch.object(self.pump, "_picked_up", return_value=False):
            wake = await self.pump.wake(self.w)
        self.assertTrue(wake.picked)
        self.assertIn("late", wake.detail)

    async def test_request_held_open_by_altium_counts_as_picked(self):
        self.request()
        with (
            patch.object(self.pump, "_picked_up", return_value=False),
            patch.object(Path, "unlink", side_effect=PermissionError),
        ):
            wake = await self.pump.wake(self.w)
        self.assertTrue(wake.picked)

    async def test_busy_altium_is_not_posted_to(self):
        self.win.busy = "a menu is open in Altium"
        self.request()
        wake = await self.pump.wake(self.w)
        self.assertEqual(
            (wake.outcome, wake.detail), (bt.BUSY, "a menu is open in Altium")
        )
        self.assertEqual(self.win.posts, 0)
        self.assertFalse((self.ex / "request.json").exists())

    async def test_failed_post(self):
        self.win.post_ok = False
        self.request()
        wake = await self.pump.wake(self.w)
        self.assertEqual(wake.outcome, bt.NOT_POSTED)

    async def test_call_answers_pump_commands(self):
        self.win.on_wake = lambda: serve(self.ex)
        answer = await self.pump.call("pump_ping")
        self.assertTrue(answer["success"])
        self.assertEqual(answer["result"], {"pump": "altium-mcp"})


class TestStart(TempExchange):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.build = bt.PumpBuild(
            self.ex / "b", self.ex / "b" / "AmcpPump_h1.PrjScr", "h1"
        )
        self.order = []
        self.win.hide = lambda w: self.order.append("hide")

    def pump_comes_up(self, argv):
        """The started pump: reads its token from pump_config.txt, shows its
        window, writes the ready file; answers wakes."""
        self.order.append(("launch", argv))
        cfg = dict(
            line.split("=", 1)
            for line in (self.ex / bt.CONFIG_NAME).read_text().splitlines()
            if "=" in line
        )
        self.assertEqual(cfg["placement"], "shown")  # a hidden start has no window
        self.win.add(cfg["token"])
        write_ready(self.ex, token=cfg["token"], bundle_hash=cfg["bundle_hash"])

        def on_wake():
            self.order.append("wake")
            serve(self.ex)

        self.win.on_wake = on_wake

    async def test_start_shown_then_hide_then_ping(self):
        window, why = await self.pump.start(
            self.build, "X2.EXE", self.pump_comes_up, list
        )
        self.assertEqual(why, "")
        self.assertIsNotNone(window)
        self.assertEqual(
            [o if isinstance(o, str) else o[0] for o in self.order],
            ["launch", "hide", "wake"],
        )
        self.assertIn("RunScript(ProjectName=", self.order[0][1][1])
        self.assertEqual(self.pump.locate("h1")[0], window)
        self.assertEqual(self.pump.auto_start_refusal(), "")

    async def test_old_ready_file_does_not_count(self):
        write_ready(self.ex, token="old")
        self.win.add("old")
        with patch.object(bt, "START_TIMEOUT", 0.3):
            window, why = await self.pump.start(
                self.build, "X2.EXE", lambda argv: None, list, timeout=0.3
            )
        self.assertIsNone(window)
        self.assertIn("did not report ready", why)
        self.assertFalse((self.ex / bt.READY_NAME).exists())
        self.assertIn("last pump start failed", self.pump.auto_start_refusal())

    async def test_dialog_during_start_ends_the_wait(self):
        window, why = await self.pump.start(
            self.build,
            "X2.EXE",
            lambda argv: None,
            lambda: ["#32770 'X2': Undeclared identifier: AmcpPumpForm"],
            timeout=5,
        )
        self.assertIsNone(window)
        self.assertIn("Undeclared identifier", why)

    async def test_started_pump_that_does_not_answer(self):
        def comes_up_deaf(argv):
            self.pump_comes_up(argv)
            self.win.on_wake = None

        window, why = await self.pump.start(self.build, "X2.EXE", comes_up_deaf, list)
        self.assertIsNone(window)
        self.assertIn("did not answer a ping", why)

    async def test_auto_start_limits(self):
        clock = [1000.0]
        self.pump.clock = lambda: clock[0]
        self.pump.last_start_failure = 990.0
        self.assertIn("next try", self.pump.auto_start_refusal())
        clock[0] = 990.0 + bt.START_RETRY_AFTER + 1
        self.assertEqual(self.pump.auto_start_refusal(), "")
        self.pump.auto_starts = bt.AUTO_START_LIMIT
        self.assertIn("bridge_pump", self.pump.auto_start_refusal())
        self.pump.auto_starts = 0
        self.pump.stopped = True
        self.assertIn("stopped", self.pump.auto_start_refusal())

    async def test_stop_holds_for_other_server_processes(self):
        # bridge_pump stop in one server process: another one sharing the
        # exchange folder must not start the pump again (found live).
        self.pump.stopped = True
        other = bt.PumpTransport(self.ex, win32=self.win)
        self.assertTrue(other.stopped)
        self.assertIn("stopped", other.auto_start_refusal())
        await other.start(self.build, "X2.EXE", self.pump_comes_up, list)
        self.assertFalse(self.pump.stopped)
        self.assertFalse((self.ex / bt.STOPPED_NAME).exists())


class BridgeCase(unittest.IsolatedAsyncioTestCase):
    """main.altium_bridge over a temporary exchange folder, with a fake pump
    and a fake launch (both serve the request as Run does)."""

    async def asyncSetUp(self):
        import main

        self.main = main
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Path(self.tmp.name)
        self.bridge = main.altium_bridge
        self.win = FakeWin32(self.ex)
        self.pump = bt.PumpTransport(self.ex, win32=self.win)
        self.executed = []
        self.launches = 0

        async def launch():
            self.launches += 1
            serve(self.ex, executed=self.executed)
            return True

        self.build = bt.PumpBuild(self.ex, self.ex / "AmcpPump_h1.PrjScr", "h1")
        self.patchers = [
            patch("main.REQUEST_FILE", self.ex / "request.json"),
            patch("main.RESPONSE_FILE", self.ex / "response.json"),
            patch("main.PROGRESS_FILE", self.ex / "progress.txt"),
            patch("main.STUCK_MARKER", self.ex / "stuck.txt"),
            patch("main.LAST_FAULT_FILE", self.ex / "last_fault.json"),
            patch("main.altium_limit_problem", return_value=None),
            patch("main.sandbox.altium_hung", return_value=False),
            patch.object(self.bridge, "pump", self.pump),
            patch.object(self.bridge, "_blocking_dialog", AsyncMock(return_value="")),
            patch.object(self.bridge, "_altium_running", return_value=True),
            patch.object(self.bridge, "run_altium_script", side_effect=launch),
            patch.object(self.bridge, "pump_build", return_value=self.build),
            patch.object(bt, "PICKUP_TIMEOUT", 0.2),
            patch.object(bt, "WITHDRAW_GRACE", 0.2),
        ]
        for p in self.patchers:
            p.start()

    async def asyncTearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def mode(self, mode):
        return patch.object(self.bridge, "transport_mode", mode)

    def live_pump(self):
        write_ready(self.ex)
        self.win.add("abc123")
        self.win.on_wake = lambda: serve(self.ex, executed=self.executed)

    async def run_cmd(self, **kw):
        return await self.bridge._execute_command_locked("get_all_nets", {"x": 1}, **kw)


class TestBridge(BridgeCase):
    """AltiumBridge._execute_command_locked with each transport."""

    async def test_launch_mode_never_touches_the_pump(self):
        self.live_pump()
        with self.mode(bt.LAUNCH):
            response = await self.run_cmd()
        self.assertTrue(response["success"])
        self.assertEqual((self.launches, self.win.posts), (1, 0))
        self.assertEqual(self.bridge.last_transport, bt.LAUNCH)

    async def test_auto_uses_a_live_pump(self):
        self.live_pump()
        with self.mode(bt.AUTO):
            response = await self.run_cmd()
        self.assertTrue(response["success"])
        self.assertEqual((self.launches, self.win.posts, len(self.executed)), (0, 1, 1))
        self.assertEqual(self.bridge.last_transport, bt.PUMP)

    async def test_dead_pump_falls_back_to_one_launch_without_running_twice(self):
        self.live_pump()
        self.win.on_wake = None  # posted, never picked up
        with self.mode(bt.AUTO):
            response = await self.run_cmd()
        self.assertTrue(response["success"])
        self.assertEqual((self.win.posts, self.launches, len(self.executed)), (1, 1, 1))
        # the reply is the relaunched request's
        self.assertEqual(response["request_id"], self.executed[0][1])
        self.assertFalse(
            (self.ex / bt.READY_NAME).exists()
        )  # forgotten for every server
        self.assertEqual(self.bridge.last_transport, bt.LAUNCH)
        self.assertEqual(self.pump.counters["fallbacks"], 1)

    async def test_late_pickup_is_not_launched_again(self):
        self.live_pump()

        def late():
            # Run has read and deleted request.json; the server's poll missed it
            serve(self.ex, executed=self.executed)

        self.win.on_wake = late
        with (
            self.mode(bt.AUTO),
            patch.object(self.pump, "_picked_up", return_value=False),
        ):
            response = await self.run_cmd()
        self.assertTrue(response["success"])
        self.assertEqual((self.launches, len(self.executed)), (0, 1))

    async def test_pump_mode_does_not_launch(self):
        self.live_pump()
        self.win.on_wake = None
        with self.mode(bt.PUMP):
            response = await self.run_cmd()
        self.assertFalse(response["success"])
        self.assertIn("not executed", response["error"])
        self.assertEqual((self.launches, len(self.executed)), (0, 0))
        self.assertFalse((self.ex / "request.json").exists())

    async def test_busy_altium_in_auto_launches_and_keeps_the_pump(self):
        self.live_pump()
        self.win.busy = "a menu is open in Altium"
        with self.mode(bt.AUTO), patch.object(bt, "BUSY_WAIT", 0.1):
            response = await self.run_cmd()
        self.assertTrue(response["success"])
        self.assertEqual((self.win.posts, self.launches), (0, 1))
        self.assertTrue((self.ex / bt.READY_NAME).exists())

    async def test_dialog_refuses_both_transports_before_anything_is_sent(self):
        self.live_pump()
        self.bridge._blocking_dialog.return_value = (
            "Altium shows a dialog (TMessageForm 'Confirm')."
        )
        for mode in bt.MODES:
            with self.mode(mode):
                response = await self.run_cmd()
            self.assertFalse(response["success"], mode)
            self.assertIn("Confirm", response["error"])
        self.assertEqual((self.launches, self.win.posts), (0, 0))
        self.assertFalse((self.ex / "request.json").exists())

    async def test_auto_starts_a_missing_or_stale_pump(self):
        write_ready(self.ex, bundle_hash="old")
        self.win.add("abc123")
        started = bt.PumpWindow(500, 501, 42, 7)

        async def start(build):
            self.win.windows[f"{bt.FORM_CAPTION} new"] = started
            self.win.alive.add(500)
            write_ready(self.ex, token="new", bundle_hash="h1")
            self.win.on_wake = lambda: serve(self.ex, executed=self.executed)
            return started, ""

        with (
            self.mode(bt.AUTO),
            patch.object(self.bridge, "start_pump", side_effect=start) as sp,
        ):
            response = await self.run_cmd()
        self.assertTrue(response["success"])
        sp.assert_awaited_once()
        self.assertEqual((self.launches, len(self.executed)), (0, 1))
        self.assertEqual(self.pump.auto_starts, 1)

    async def test_auto_launches_when_the_start_fails(self):
        with (
            self.mode(bt.AUTO),
            patch.object(
                self.bridge,
                "start_pump",
                AsyncMock(return_value=(None, "no ready file")),
            ),
        ):
            response = await self.run_cmd()
        self.assertTrue(response["success"])
        self.assertEqual((self.launches, len(self.executed)), (1, 1))

    async def test_cold_start_launches(self):
        with (
            self.mode(bt.AUTO),
            patch.object(self.bridge, "_altium_running", return_value=False),
            patch.object(self.bridge, "start_pump", AsyncMock()) as sp,
        ):
            response = await self.run_cmd()
        self.assertTrue(response["success"])
        sp.assert_not_awaited()
        self.assertEqual(self.launches, 1)

    async def test_timeout_after_pickup_stops_the_script_and_forgets_the_pump(self):
        self.live_pump()

        def picked_but_silent():
            (self.ex / "request.json").unlink()

        self.win.on_wake = picked_but_silent
        with (
            self.mode(bt.AUTO),
            patch("main._dismiss_altium_dialogs", return_value=[]),
            patch("main._guard_foreground"),
            patch("main._launch_altium") as launched,
        ):
            response = await self.run_cmd(timeout=0.3)
        self.assertFalse(response["success"])
        self.assertIn("EditScript:Stop", launched.call_args.args[0])
        self.assertFalse((self.ex / bt.READY_NAME).exists())
        self.assertIn("EditScript:Stop", self.pump.dead_reason)

    async def test_timeout_while_altium_hung_does_not_stop_the_script(self):
        """A Stop sent to a command still running on Altium's UI thread would
        land mid-command later; it is left running and marked instead."""
        self.live_pump()

        def picked_but_silent():
            (self.ex / "request.json").unlink()

        self.win.on_wake = picked_but_silent
        with (
            self.mode(bt.AUTO),
            patch("main.sandbox.altium_hung", return_value=True),
            patch("main._dismiss_altium_dialogs", return_value=[]),
            patch("main._guard_foreground"),
            patch("main._launch_altium") as launched,
        ):
            response = await self.run_cmd(timeout=0.3)
        self.assertFalse(response["success"])
        self.assertTrue(response["still_running"])
        self.assertIn("not stopped", response["error"])
        launched.assert_not_called()
        self.assertTrue((self.ex / "stuck.txt").exists())
        self.assertTrue((self.ex / bt.READY_NAME).exists())


class TestBridgePumpTool(BridgeCase):
    """The bridge_pump tool and get_server_status (exclusive() patched in)."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        more = [
            patch("main.BRIDGE_LOCK_FILE", self.ex / "bridge.lock"),
            patch.object(self.bridge, "ensure_paths", AsyncMock(return_value=None)),
            patch("main.sandbox.altium_hung", return_value=False),
        ]
        for p in more:
            p.start()
        self.patchers += more

    async def tool(self, action):
        return json.loads(await self.main.bridge_pump(None, action=action))

    async def test_status_reports_mode_and_pump(self):
        self.live_pump()
        with self.mode(bt.AUTO):
            status = await self.tool("status")
        self.assertEqual(status["mode"], bt.AUTO)
        self.assertTrue(status["pump"]["running"])
        self.assertEqual(status["pump"]["current_bundle_hash"], "h1")
        self.assertEqual(self.win.posts, 0)  # no Altium call

    async def test_stop_then_auto_does_not_restart(self):
        self.live_pump()
        with (
            self.mode(bt.AUTO),
            patch.object(self.bridge, "start_pump", AsyncMock()) as sp,
        ):
            result = await self.tool("stop")
            self.assertTrue(result["stopped"])
            response = await self.run_cmd()
        self.assertTrue(response["success"])
        sp.assert_not_awaited()
        self.assertEqual(self.launches, 1)  # launched, not restarted

    async def test_start_refused_while_a_dialog_is_open(self):
        self.bridge._blocking_dialog.return_value = (
            "Altium shows a dialog (#32770 'Unsaved Changes')."
        )
        with patch.object(self.bridge, "start_pump", AsyncMock()) as sp:
            result = await self.tool("start")
        self.assertFalse(result["success"])
        self.assertIn("Unsaved Changes", result["error"])
        sp.assert_not_awaited()

    async def test_unknown_action(self):
        self.assertFalse((await self.tool("restart"))["success"])


class TestLaunchHandles(unittest.TestCase):
    def test_launches_inherit_no_handles(self):
        import main
        import sandbox

        # an Altium runs (the Stop is sent only then, D33), whether or not
        # one runs on this machine
        with patch("subprocess.Popen") as popen, \
                patch("sandbox.altium_running", return_value=True):
            main._launch_altium('"X2.EXE" -REditScript:Stop', shell=True)
            sb = sandbox.Sandbox(
                altium_exe="X2.EXE",
                template=Path("t.pas"),
                runs_dir=Path("."),
                on_stop=MagicMock(),
            )
            sb.stop_debugger()
        self.assertEqual(popen.call_count, 2)
        for call in popen.call_args_list:
            for name in ("stdin", "stdout", "stderr"):
                self.assertIs(call.kwargs[name], subprocess.DEVNULL)
            self.assertTrue(call.kwargs["close_fds"])
        sb.on_stop.assert_called_once()

    def test_dialog_block_names_the_dialog(self):
        import main
        import sandbox

        d = sandbox.Dialog(1, "TMessageForm", "Confirm")
        with (
            patch("main.sandbox.altium_dialogs", return_value=[d]),
            patch("main._altium_modal_window", return_value="TMessageForm 'Confirm'"),
        ):
            self.assertIn("TMessageForm 'Confirm'", main._altium_dialog_block())
        with (
            patch("main.sandbox.altium_dialogs", return_value=[]),
            patch("main._altium_modal_window", return_value=None),
        ):
            self.assertEqual(main._altium_dialog_block(), "")

    def test_config_keeps_a_written_transport(self):
        import main

        cfg = main.AltiumConfig.__new__(main.AltiumConfig)
        cfg.altium_exe_path, cfg.script_path = "X2.EXE", str(main.DEFAULT_SCRIPT_PATH)
        cfg.bridge_transport = None
        self.assertNotIn(bt.CONFIG_KEY, cfg._as_dict())
        cfg.bridge_transport = "auto"
        self.assertEqual(cfg._as_dict()[bt.CONFIG_KEY], "auto")


if __name__ == "__main__":
    unittest.main()
