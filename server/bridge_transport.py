"""How the bridge gets a request started in Altium: a launch, or the pump.

Every bridge command is a request.json in the exchange folder that the bridge
script (`Altium_API.pas` `Run`) reads, deletes and answers in response.json.
This module only decides how Altium is told to run `Run`:

* launch (`LaunchTransport` in `AltiumBridge`, the default): one
  `X2.EXE -RScriptingSystem:RunScriptFile(<bundle>|Run)` per request. Altium
  takes the foreground for every launch (foreground_guard.py gives it back)
  and a busy Altium picks the request up after one to five seconds.
* pump (`PumpTransport` here): a script that stays resident in Altium behind a
  small hidden form, started once per Altium session. Each request is a
  posted `WM_COMMAND` (BN_CLICKED) for an off-screen button on that form, whose
  click handler calls the same `Run`. No process is started, nothing takes
  the foreground, and a request is picked up in milliseconds.

The pump's design follows salitronic/eda-agent (Apache-2.0): a resident
script behind a form with an off-screen wake button, woken by WM_COMMAND, its
handler defined in the form's own unit. The code here and in
`AltiumScript/pump/` is our own.

Selection (`resolve_mode`): config.json `bridge_transport` or the environment
variable ALTIUM_MCP_TRANSPORT = "launch" | "pump" | "auto"; DEFAULT_MODE (launch)
when neither is set. Everything else about a request (exchange lock, request ids,
progress file, response watchdog, stuck-script recovery) is the bridge's and
the same for both transports.

The Altium side is a generated script project (bundle + pump units), never a
unit of Altium_API.PrjScr: the launched bundle must not contain a form unit.
Tests: tests/test_bridge_transport.py (no Altium, no windows).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import script_bundle
from altium_files import read_altium_text

logger = logging.getLogger("AltiumMCPServer")

LAUNCH, PUMP, AUTO = "launch", "pump", "auto"
MODES = (LAUNCH, PUMP, AUTO)
# The transport used when neither config.json nor the environment names one.
# Becomes AUTO once the pump has been verified live.
DEFAULT_MODE = LAUNCH
ENV_VAR = "ALTIUM_MCP_TRANSPORT"
CONFIG_KEY = "bridge_transport"

PUMP_SOURCE_DIR = Path(__file__).parent / "AltiumScript" / "pump"
PUMP_UNITS = ("amcp_pump_core.pas", "AmcpPumpForm.pas", "AmcpPumpForm.dfm")
BUNDLE_UNIT = "Altium_API_bundle.pas"
START_PROC = "AmcpPumpForm.pas>AmcpPumpStart"
FORM_CAPTION = "altium_mcp_pump"
BUTTON_CAPTION = "altium_mcp_wake"
READY_NAME = "pump_ready.json"
CONFIG_NAME = "pump_config.txt"
STOPPED_NAME = "pump_stopped.txt"
# The form is shown at the start (a form never shown has no window to post
# to) and hidden by the server right after its ready file appears.
START_PLACEMENT = "shown"

PICKUP_TIMEOUT = 3.0  # a live pump picks a request up in ~20 ms
WITHDRAW_GRACE = 1.0  # after withdrawing: time for a late pickup to show
START_TIMEOUT = 30.0  # a start took 4.8 s on a loaded Altium
BUSY_WAIT = 5.0  # how long a menu / drag in Altium may hold a request back
PING_TIMEOUT = 10.0
AUTO_START_LIMIT = 5  # starts per server process in auto mode
START_RETRY_AFTER = 120.0  # seconds after a failed start before auto tries again

# Outcomes of PumpTransport.wake
PICKED, WITHDRAWN, BUSY, NOT_POSTED = "picked", "withdrawn", "busy", "not_posted"


def resolve_mode(
    config_value: object, env: Mapping[str, str] | None = None
) -> tuple[str, str]:
    """(mode, where it came from): the environment wins over config.json; an
    unknown value is logged and ignored."""
    env = os.environ if env is None else env
    for source, value in ((ENV_VAR, env.get(ENV_VAR)), ("config.json", config_value)):
        if value in (None, ""):
            continue
        mode = str(value).strip().lower()
        if mode in MODES:
            return mode, source
        logger.warning(
            f"Ignoring {source} bridge transport {value!r}: use one of {', '.join(MODES)}"
        )
    for name in misnamed_settings(env):
        logger.warning(
            f"Ignoring environment variable {name}: the bridge transport is read "
            f"from {ENV_VAR} (or {CONFIG_KEY!r} in config.json)"
        )
    return DEFAULT_MODE, "default"


def misnamed_settings(env: Mapping[str, str] | None = None) -> list[str]:
    """Environment variables that look like a transport setting but are not
    ENV_VAR (e.g. the config.json key "bridge_transport" put into an MCP
    client's env block), so a silent fall back to the default can be named."""
    env = os.environ if env is None else env
    return sorted(
        name
        for name, value in env.items()
        if name.upper() != ENV_VAR
        and "transport" in name.lower()
        and str(value).strip().lower() in MODES
    )


def describe_window(cls: str, title: str) -> str:
    """A top-level Altium window as "class 'title'". WPF windows (class
    HwndWrapper[X2.EXE;;<guid>]: Draftsman's and ActiveBOM's message boxes
    such as 'Error' "Missing ActiveBom document" or 'Unsaved Changes') are
    named as such: their text cannot be read from outside. The server's
    recovery closes the 'Error' ones (sandbox.Dialog.is_error_box), never
    the others."""
    if cls.startswith("HwndWrapper"):
        if title == "Error":
            return ("WPF box 'Error' (HwndWrapper: its text cannot be read; the "
                    "server's recovery closes it, or close it in Altium)")
        return (f"WPF box '{title}' (HwndWrapper: its text cannot be read and the "
                f"server does not answer it; close it in Altium)")
    return f"{cls} '{title}'"


def blocking_reason(dialogs: Iterable[str], modal_window: str | None) -> str:
    """Why nothing may be sent to Altium now ('' when it may).

    A launch sent while Altium shows a modal dialog does not reach it: X2.EXE
    starts a second instance that stops at "There is another instance of
    running, but it is busy" (measured), and a posted wake would run the
    request inside the dialog's message loop. dialogs: descriptions of
    Altium's visible dialog windows; modal_window: the window that disabled
    Altium's main window, if one did.
    """
    # A known dialog also disables the main window: it names the cause
    seen = list(dialogs) or ([modal_window] if modal_window else [])
    if not seen:
        return ""
    return (
        f"Altium shows a dialog ({'; '.join(seen)}). Nothing was sent to Altium: "
        f"answer or close the dialog there, then retry."
    )


# --------------------------------------------------------------------------- pump files


@dataclass(frozen=True)
class PumpBuild:
    """The generated pump script project, named after its content."""

    folder: Path
    project: Path
    bundle_hash: str

    def start_argv(self, altium_exe: str) -> list[str]:
        return [
            altium_exe,
            f"-RScriptingSystem:RunScript(ProjectName={self.project}|ProcName={START_PROC})",
        ]


def _crlf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def project_text(documents: Iterable[str]) -> str:
    """A minimal .PrjScr: [Design] and one [DocumentN] per file, in order."""
    lines = ["[Design]", "Version=1.0", ""]
    for n, name in enumerate(documents, 1):
        lines += [
            f"[Document{n}]",
            f"DocumentPath={name}",
            "AnnotationEnabled=1",
            "DItemRevisionGUID=",
            "GenerateClassCluster=0",
            "DocumentUniqueId=",
            "",
        ]
    return "\r\n".join(lines) + "\r\n"


def _write_once(path: Path, data: bytes) -> None:
    if path.exists() and path.read_bytes() == data:
        return
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


_built: dict[str, tuple[tuple, PumpBuild]] = {}


def build_pump(
    script_project: Path | str, out_root: Path, source_dir: Path = PUMP_SOURCE_DIR
) -> PumpBuild:
    """The pump project for the bridge units of script_project, in
    out_root/<hash>/. Built again only when a unit changes.

    The hash covers the bridge bundle and the pump units, so a Pascal change
    gives a new folder and project name: Altium may keep running an older
    compile of a script project it still holds, never one it never saw.
    Raises ValueError (bundle rules) or OSError.
    """
    script_project = Path(script_project)
    units = script_bundle.project_units(script_project)
    pump_files = [source_dir / name for name in PUMP_UNITS]
    stamp = tuple(
        (str(p), p.stat().st_mtime, p.stat().st_size)
        for p in [*units, *pump_files, script_project, Path(script_bundle.__file__)]
    )
    key = f"{script_project}|{out_root}|{source_dir}"
    cached = _built.get(key)
    if cached and cached[0] == stamp and cached[1].project.exists():
        return cached[1]
    bridge = script_bundle.bundle_text(units).encode("latin-1")
    # Raises when a pump routine clashes with a bridge routine
    script_bundle.bundle_text([*units, pump_files[0], pump_files[1]])
    parts = [bridge] + [_crlf(p.read_bytes()) for p in pump_files]
    digest = hashlib.sha256(b"\0".join(parts)).hexdigest()[:12]
    folder = Path(out_root) / digest
    folder.mkdir(parents=True, exist_ok=True)
    names = [BUNDLE_UNIT, *PUMP_UNITS]
    for name, data in zip(names, parts):
        _write_once(folder / name, data)
    project = folder / f"AmcpPump_{digest}.PrjScr"
    _write_once(project, project_text(names).encode("latin-1"))
    build = PumpBuild(folder, project, digest)
    _built[key] = (stamp, build)
    prune_pump_builds(Path(out_root), folder)
    return build


# Pump builds kept besides the current one: another server process may still
# run an older build (two clients, a restart pending).
PUMP_BUILDS_KEPT = 3


def prune_pump_builds(out_root: Path, current: Path, keep: int = PUMP_BUILDS_KEPT) -> list[str]:
    """Delete old pump build folders (out_root/<12 hex digits>/), all but the
    `keep` used last besides current, which is marked as just used. Other
    folders (a user's own) are never touched. A folder Altium still holds open
    stays (best effort). Returns the names deleted."""
    import shutil

    try:
        os.utime(current)
    except OSError:
        pass
    try:
        builds = [
            p for p in out_root.iterdir()
            if p.is_dir() and p != current and len(p.name) == 12
            and all(c in "0123456789abcdef" for c in p.name)
        ]
        builds.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []
    deleted = []
    for old in builds[keep:]:
        shutil.rmtree(old, ignore_errors=True)
        if not old.exists():
            deleted.append(old.name)
    if deleted:
        logger.info(f"Pruned old pump builds: {', '.join(deleted)}")
    return deleted


def parse_ready(text: str) -> dict | None:
    """pump_ready.json as written by the pump, or None if it is not one."""
    try:
        data = json.loads(text, strict=False)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("pump") != "altium-mcp":
        return None
    token = data.get("token")
    if not isinstance(token, str) or not token.strip():
        return None
    return data


def config_text(placement: str, bundle_hash: str, token: str) -> bytes:
    """pump_config.txt, read by AmcpPumpReadConfig at the start."""
    return (
        f"placement={placement}\r\nbundle_hash={bundle_hash}\r\ntoken={token}\r\n"
    ).encode("ascii")


# --------------------------------------------------------------------------- windows


@dataclass(frozen=True)
class PumpWindow:
    form: int
    button: int
    pid: int
    tid: int


class Win32:
    """The window calls the pump needs. Tests pass a fake with the same methods."""

    WM_COMMAND = 0x0111
    SW_HIDE = 0
    GUI_INMOVESIZE = 0x2
    GUI_INMENUMODE = 0x4
    GUI_SYSTEMMENUMODE = 0x8
    GUI_POPUPMENUMODE = 0x10

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes, self._wt = ctypes, wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        u, H = self.user32, wintypes.HWND
        self._enumproc = ctypes.WINFUNCTYPE(wintypes.BOOL, H, wintypes.LPARAM)
        for name, res, args in (
            ("EnumWindows", wintypes.BOOL, [self._enumproc, wintypes.LPARAM]),
            (
                "GetWindowThreadProcessId",
                wintypes.DWORD,
                [H, ctypes.POINTER(wintypes.DWORD)],
            ),
            ("GetWindowTextW", ctypes.c_int, [H, wintypes.LPWSTR, ctypes.c_int]),
            ("IsWindow", wintypes.BOOL, [H]),
            ("GetParent", H, [H]),
            ("FindWindowExW", H, [H, H, wintypes.LPCWSTR, wintypes.LPCWSTR]),
            (
                "PostMessageW",
                wintypes.BOOL,
                [H, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM],
            ),
            ("ShowWindow", wintypes.BOOL, [H, ctypes.c_int]),
        ):
            fn = getattr(u, name)
            fn.restype, fn.argtypes = res, args

        class GUITHREADINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("hwndActive", H),
                ("hwndFocus", H),
                ("hwndCapture", H),
                ("hwndMenuOwner", H),
                ("hwndMoveSize", H),
                ("hwndCaret", H),
                ("rcCaret", wintypes.RECT),
            ]

        self._gui_info_type = GUITHREADINFO
        u.GetGUIThreadInfo.restype = wintypes.BOOL
        u.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]

    def altium_pids(self) -> set[int]:
        import win_processes

        return set(win_processes.pids_by_name("X2.EXE"))

    def _text(self, hwnd: int) -> str:
        buf = self._ctypes.create_unicode_buffer(512)
        n = self.user32.GetWindowTextW(hwnd, buf, 512)
        return buf.value[:n] if n > 0 else ""

    def _pid_tid(self, hwnd: int) -> tuple[int, int]:
        pid = self._wt.DWORD(0)
        tid = self.user32.GetWindowThreadProcessId(hwnd, self._ctypes.byref(pid))
        return int(pid.value), int(tid)

    def is_pump_window(self, w: PumpWindow, caption: str, pids: set[int]) -> bool:
        """A cached handle still names the live pump: windows are recycled after
        a crash, so check parent, captions and process, not only IsWindow."""
        u = self.user32
        if not (w.form and w.button and u.IsWindow(w.form) and u.IsWindow(w.button)):
            return False
        if (
            int(u.GetParent(w.button) or 0) != w.form
            or self._pid_tid(w.form)[0] not in pids
        ):
            return False
        return self._text(w.form) == caption and self._text(w.button) == BUTTON_CAPTION

    def find_pump_window(self, caption: str, pids: set[int]) -> PumpWindow | None:
        found: list[int] = []

        def cb(hwnd, _lparam):
            h = int(hwnd or 0)
            if self._pid_tid(h)[0] in pids and self._text(h) == caption:
                found.append(h)
            return True

        self.user32.EnumWindows(self._enumproc(cb), 0)
        for form in found:
            button = int(
                self.user32.FindWindowExW(form, None, None, BUTTON_CAPTION) or 0
            )
            pid, tid = self._pid_tid(form)
            w = PumpWindow(form, button, pid, tid)
            if button and self.is_pump_window(w, caption, pids):
                return w
        return None

    def post_wake(self, w: PumpWindow) -> bool:
        # WM_COMMAND with BN_CLICKED (0) in the high word and the button as
        # lParam: VCL routes it to the button's Click. Posted, so no
        # foreground rights change hands. Not BM_CLICK, which simulates a
        # mouse press and may activate the window.
        return bool(self.user32.PostMessageW(w.form, self.WM_COMMAND, 0, w.button))

    def hide(self, w: PumpWindow) -> None:
        self.user32.ShowWindow(w.form, self.SW_HIDE)

    def busy_reason(self, w: PumpWindow) -> str:
        """A menu, a move/size loop or a mouse capture (a drag, an interactive
        command) in Altium's UI thread: a posted wake would run in its loop."""
        ctypes = self._ctypes
        info = self._gui_info_type()
        info.cbSize = ctypes.sizeof(info)
        if not self.user32.GetGUIThreadInfo(w.tid, ctypes.byref(info)):
            return ""
        if info.flags & (
            self.GUI_INMENUMODE | self.GUI_SYSTEMMENUMODE | self.GUI_POPUPMENUMODE
        ):
            return "a menu is open in Altium"
        if info.flags & self.GUI_INMOVESIZE:
            return "an Altium window is being moved or sized"
        if info.hwndCapture:
            return "Altium has the mouse captured (a drag or an interactive command)"
        return ""


# --------------------------------------------------------------------------- the pump


@dataclass
class Wake:
    outcome: str  # PICKED | WITHDRAWN | BUSY | NOT_POSTED
    detail: str = ""

    @property
    def picked(self) -> bool:
        return self.outcome == PICKED


class PumpTransport:
    """The resident pump: find it, wake it, start and stop it.

    Holds no lock itself: every method that writes request.json or posts runs
    while the caller (AltiumBridge) holds the exchange lock. State shared with
    other server processes lives in the exchange folder (pump_ready.json);
    the rest is this process's view (why the pump is not used, start counts).
    """

    def __init__(
        self,
        exchange_dir: Path,
        win32: object | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.exchange = Path(exchange_dir)
        self._win32 = win32
        self.clock = clock
        self.window: PumpWindow | None = None
        self.token = ""
        self.dead_reason = ""
        self.auto_starts = 0
        self.last_start_failure: float | None = None
        self.counters = {"sent": 0, "fallbacks": 0, "starts": 0, "failed_starts": 0}

    @property
    def win32(self):
        if self._win32 is None:
            self._win32 = Win32()
        return self._win32

    # files
    @property
    def request_file(self) -> Path:
        return self.exchange / "request.json"

    @property
    def response_file(self) -> Path:
        return self.exchange / "response.json"

    @property
    def progress_file(self) -> Path:
        return self.exchange / "progress.txt"

    @property
    def ready_file(self) -> Path:
        return self.exchange / READY_NAME

    @property
    def config_file(self) -> Path:
        return self.exchange / CONFIG_NAME

    @property
    def stopped_file(self) -> Path:
        return self.exchange / STOPPED_NAME

    @property
    def stopped(self) -> bool:
        """bridge_pump(action='stop') holds for every server process sharing
        the exchange folder (a marker file), until bridge_pump(action='start')."""
        return self.stopped_file.exists()

    @stopped.setter
    def stopped(self, value: bool) -> None:
        if value:
            self.stopped_file.write_text("stopped with bridge_pump(action='stop')\n", encoding="utf-8")
        else:
            try:
                self.stopped_file.unlink()
            except FileNotFoundError:
                pass

    @property
    def build_root(self) -> Path:
        return self.exchange / "bridge" / "pump"

    def read_ready(self) -> dict | None:
        try:
            return parse_ready(read_altium_text(self.ready_file))
        except OSError:
            return None

    # finding the pump
    def locate(self, bundle_hash: str | None = None) -> tuple[PumpWindow | None, str]:
        """The live pump's window, or None and why it cannot be used.

        bundle_hash: the hash of the current pump build; a pump started from
        other Pascal is stale (None). None skips that check (to stop it).
        """
        ready = self.read_ready()
        if ready is None:
            return None, "the pump is not running (no pump_ready.json)"
        if bundle_hash and ready.get("bundle_hash") != bundle_hash:
            return None, (
                f"the running pump is stale: built from other bridge code "
                f"({ready.get('bundle_hash')}, current {bundle_hash})"
            )
        pids = self.win32.altium_pids()
        if not pids:
            return None, "Altium is not running"
        token = ready["token"]
        caption = f"{FORM_CAPTION} {token}"
        if (
            self.window is not None
            and self.token == token
            and self.win32.is_pump_window(self.window, caption, pids)
        ):
            return self.window, ""
        window = self.win32.find_pump_window(caption, pids)
        if window is None:
            self.window = None
            return None, (
                f"pump_ready.json names a pump window ({caption!r}) that Altium does not "
                f"have: the pump died (Altium restarted, or its script was stopped)"
            )
        self.window, self.token = window, token
        return window, ""

    def forget(self, reason: str) -> None:
        """Take the pump out of use: delete its ready file (every server then
        sees it gone) and the cached window. Called when it failed to pick a
        request up and after every EditScript:Stop, which may have stopped its
        script while its form lives on: a wake posted to such a form could
        reach torn-down script code. A new start gets a new token and window
        caption, so the old window is never posted to again."""
        if self.window is not None or self.ready_file.exists():
            logger.warning(f"Bridge pump taken out of use: {reason}")
        self.window = None
        self.dead_reason = reason
        try:
            self.ready_file.unlink()
        except OSError:
            pass

    def auto_start_refusal(self) -> str:
        """Why the pump may not be started without being asked ('' if it may)."""
        if self.stopped:
            return "the pump was stopped with bridge_pump(action='stop')"
        if self.auto_starts >= AUTO_START_LIMIT:
            return (
                f"the pump was started {self.auto_starts} times by this server already; "
                f"start it with bridge_pump(action='start')"
            )
        if self.last_start_failure is not None:
            wait = START_RETRY_AFTER - (self.clock() - self.last_start_failure)
            if wait > 0:
                return f"the last pump start failed; next try in {wait:.0f} s"
        return ""

    # one request
    async def wake(self, window: PumpWindow) -> Wake:
        """Post the wake for the request already in request.json and wait for
        the pump to pick it up (it deletes request.json, as Run does).

        Anything but PICKED leaves no request behind: request.json is
        withdrawn, so the caller may send the request another way without it
        ever running twice (see withdraw).
        """
        deadline = self.clock() + BUSY_WAIT
        busy = self.win32.busy_reason(window)
        while busy and self.clock() < deadline:
            await asyncio.sleep(0.1)
            busy = self.win32.busy_reason(window)
        if busy:
            return await self._withdrawn_or_picked(BUSY, busy)
        if not self.win32.post_wake(window):
            return await self._withdrawn_or_picked(
                NOT_POSTED, "PostMessage to the pump window failed"
            )
        self.counters["sent"] += 1
        deadline = self.clock() + PICKUP_TIMEOUT
        while self.clock() < deadline:
            if self._picked_up():
                return Wake(PICKED)
            await asyncio.sleep(0.01)
        return await self._withdrawn_or_picked(
            WITHDRAWN,
            f"the pump did not pick the request up within {PICKUP_TIMEOUT:g} s",
        )

    def _picked_up(self) -> bool:
        return not self.request_file.exists() or self.response_file.exists()

    async def _withdrawn_or_picked(self, outcome: str, detail: str) -> Wake:
        """Withdraw request.json unless the pump has taken it.

        One reader consumes the request: Run deletes request.json right after
        reading it and before executing; the server deletes it to withdraw.
        If the server's delete finds it gone (or held open by Altium reading
        it), the pump has it: PICKED. If the delete succeeds, the pump may
        still have read it a moment before: Run writes progress.txt straight
        after its own delete, so the server waits WITHDRAW_GRACE for
        progress.txt or a response before calling it withdrawn. A pump that
        read the request but finds no file in Run exits without executing.
        """
        try:
            self.request_file.unlink()
        except FileNotFoundError:
            return Wake(PICKED)
        except OSError:
            return Wake(PICKED)  # Altium has it open: it is reading it now
        deadline = self.clock() + WITHDRAW_GRACE
        while True:
            if self.progress_file.exists() or self.response_file.exists():
                return Wake(PICKED, "picked up late, after it was withdrawn")
            if self.clock() >= deadline:
                return Wake(outcome, detail)
            await asyncio.sleep(0.05)

    async def call(
        self,
        command: str,
        timeout: float = PING_TIMEOUT,
        window: PumpWindow | None = None,
    ) -> dict:
        """A pump_* request (pump_ping, pump_stop) and its answer, with the
        exchange lock held by the caller. Never raises for Altium trouble."""
        if window is None:
            window, why = self.locate(None)
            if window is None:
                return {"success": False, "error": why}
        for leftover in (self.response_file, self.progress_file):
            try:
                leftover.unlink()
            except OSError:
                pass
        request_id = secrets.token_hex(6)
        # One key per line, as the bridge writes requests (Run reads lines)
        self.request_file.write_text(
            json.dumps({"command": command, "request_id": request_id}, indent=2),
            encoding="utf-8",
        )
        wake = await self.wake(window)
        if not wake.picked:
            return {"success": False, "error": wake.detail, "outcome": wake.outcome}
        deadline = self.clock() + timeout
        while self.clock() < deadline:
            try:
                # Never open it while empty: Altium is writing it (see
                # AltiumBridge._read_response_text)
                if self.response_file.stat().st_size > 0:
                    data = json.loads(read_altium_text(self.response_file), strict=False)
                    if isinstance(data, dict) and data.get("request_id") == request_id:
                        return data
            except (OSError, ValueError):
                pass
            await asyncio.sleep(0.02)
        return {
            "success": False,
            "error": f"no answer to {command} within {timeout:g} s",
        }

    # start
    async def start(
        self,
        build: PumpBuild,
        altium_exe: str,
        launch: Callable[[list[str]], object],
        dialogs: Callable[[], list[str]],
        placement: str = START_PLACEMENT,
        timeout: float = START_TIMEOUT,
    ) -> tuple[PumpWindow | None, str]:
        """Start the pump (one launch) and make sure it answers.

        Sequence: delete the old ready file, write pump_config.txt with a new
        token, launch the pump project; wait for pump_ready.json with that
        token (an Altium dialog seen twice in a row ends the wait); find the
        window by its caption; hide it; ping it. Returns (window, '') or
        (None, why); a failure is remembered (auto mode waits before the next
        try) and leaves the pump forgotten.
        """
        self.counters["starts"] += 1
        self.stopped = False
        self.window = None
        try:
            self.ready_file.unlink()
        except FileNotFoundError:
            pass
        token = secrets.token_hex(4)
        self.config_file.write_bytes(config_text(placement, build.bundle_hash, token))
        t0 = self.clock()
        launch(build.start_argv(altium_exe))
        next_look, seen = t0 + 1.0, ""
        ready = None
        while self.clock() - t0 < timeout:
            ready = self.read_ready()
            if ready is not None and ready.get("token") == token:
                break
            ready = None
            now = self.clock()
            if now >= next_look:
                next_look = now + 0.5
                shown = "; ".join(dialogs())
                if shown and shown == seen:
                    return self._failed(
                        f"Altium shows a dialog during the pump start: {shown}"
                    )
                seen = shown
            await asyncio.sleep(0.1)
        if ready is None:
            return self._failed(f"the pump did not report ready within {timeout:g} s")
        window, why = self.locate(build.bundle_hash)
        if window is None:
            return self._failed(why)
        self.win32.hide(window)
        answer = await self.call("pump_ping", window=window)
        if not answer.get("success"):
            return self._failed(
                f"the started pump did not answer a ping: {answer.get('error')}"
            )
        self.dead_reason = ""
        self.last_start_failure = None
        logger.info(f"Bridge pump started in {self.clock() - t0:.1f} s (token {token})")
        return window, ""

    def _failed(self, why: str) -> tuple[None, str]:
        self.counters["failed_starts"] += 1
        self.last_start_failure = self.clock()
        self.forget(f"start failed: {why}")
        return None, why

    async def stop(self) -> dict:
        """Ask the running pump to stop (it hides its form and deletes its
        ready file). Auto mode does not start it again until start()."""
        self.stopped = True
        answer = await self.call("pump_stop", timeout=5.0)
        self.forget("stopped with bridge_pump(action='stop')")
        return answer

    def status(self, bundle_hash: str | None) -> dict:
        """What this server knows about the pump, without touching Altium
        (reads the ready file and looks for the window)."""
        ready = self.read_ready()
        window, why = self.locate(bundle_hash) if ready else (None, "not running")
        return {
            "running": window is not None,
            "why_not": why or None,
            "token": ready.get("token") if ready else None,
            "bundle_hash": ready.get("bundle_hash") if ready else None,
            "current_bundle_hash": bundle_hash,
            "started": ready.get("started") if ready else None,
            "not_used_because": self.dead_reason or None,
            "stopped_on_request": self.stopped,
            "auto_starts": self.auto_starts,
            "counters": dict(self.counters),
        }
