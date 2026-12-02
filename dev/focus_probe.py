"""Measure whether, and when, launching an Altium script takes the foreground.

Each trial starts X2.EXE -RScriptingSystem:RunScriptFile(...) with a tiny
script that only writes a 'done' file, while a thread polls
GetForegroundWindow every 5 ms. Reports per trial: the user's idle time at
launch, the launch call's cost, the time until 'done', every foreground change
and whether Altium came to the front. The user's window is given the focus
back between trials. Holds the altium-mcp exchange lock (bridge.lock)
throughout, so no MCP command can run in between.

Run it with the server's venv Python while nobody types (keys typed while
Altium is in front land in Altium):

    focus_probe.py <X2.EXE path> <exchange dir> <work dir> <variant> [<variant> ...]

Variants: server (cmd /c, as the bridge launches today), direct (no cmd),
noactivate / minnoactive (STARTUPINFO SW_SHOWNOACTIVATE / SW_SHOWMINNOACTIVE),
wmi (started by WMI Win32_Process.Create, so it holds no foreground rights),
script_server / script_wmi (the script also calls Client.ShowDocument),
pump (no launch: a pump_ping request posted to the resident bridge, which must
be running already, e.g. bridge_pump(action="start"); done = its answer).
Add new variants in launch().

Results of 2026-12-01 (Altium 26.7): see docs/PLAN_BRIDGE_PUMP.md.
"""

import json
import msvcrt
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

import win32api
import win32con
import win32gui
import win32process

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
EXE, EXCHANGE, WORK = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
VARIANTS = sys.argv[4:]
WORK.mkdir(parents=True, exist_ok=True)

PLAIN = """procedure Run;
var
    L : TStringList;
begin
    L := TStringList.Create;
    L.Text := 'done';
    L.SaveToFile('{done}');
    L.Free;
end;
"""
# Same, but the script also shows the current document, as the bridge's
# document handling does (Client.ShowDocument)
SHOWDOC = """procedure Run;
var
    L : TStringList;
    V : IServerDocumentView;
begin
    V := Client.CurrentView;
    if V <> nil then
        Client.ShowDocument(V.OwnerDocument);
    L := TStringList.Create;
    L.Text := 'done';
    L.SaveToFile('{done}');
    L.Free;
end;
"""


def exe_of(hwnd: int) -> str:
    if not hwnd:
        return "<none>"
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        h = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        try:
            return Path(win32process.GetModuleFileNameEx(h, 0)).name
        finally:
            win32api.CloseHandle(h)
    except Exception:
        return "?"


def describe(hwnd: int) -> str:
    try:
        title = win32gui.GetWindowText(hwnd)[:50]
    except Exception:
        title = ""
    return f"{exe_of(hwnd)} | {title}"


def give_back(hwnd: int) -> bool:
    """Return the foreground to hwnd (AttachThreadInput workaround)."""
    if not hwnd or win32gui.GetForegroundWindow() == hwnd:
        return True
    this_t = win32api.GetCurrentThreadId()
    front = win32gui.GetForegroundWindow()
    front_t = win32process.GetWindowThreadProcessId(front)[0] if front else 0
    try:
        if front_t and front_t != this_t:
            win32process.AttachThreadInput(this_t, front_t, True)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        win32gui.BringWindowToTop(hwnd)
    finally:
        if front_t and front_t != this_t:
            win32process.AttachThreadInput(this_t, front_t, False)
    time.sleep(0.3)
    return win32gui.GetForegroundWindow() == hwnd


def pump_wake() -> str:
    """Post a pump_ping to the running pump; its request_id. The probe holds
    bridge.lock, so nothing else uses request.json meanwhile."""
    import bridge_transport

    pump = bridge_transport.PumpTransport(EXCHANGE)
    window, why = pump.locate(None)
    if window is None:
        raise RuntimeError(f"pump not running: {why}")
    for name in ("response.json", "progress.txt"):
        (EXCHANGE / name).unlink(missing_ok=True)
    request_id = secrets.token_hex(6)
    (EXCHANGE / "request.json").write_text(
        json.dumps({"command": "pump_ping", "request_id": request_id}, indent=2), encoding="utf-8")
    if not pump.win32.post_wake(window):
        raise RuntimeError("PostMessage to the pump window failed")
    return request_id


def answered(request_id: str) -> bool:
    try:
        return json.loads((EXCHANGE / "response.json").read_text(errors="replace"),
                          strict=False).get("request_id") == request_id
    except (OSError, ValueError):
        return False


def launch(variant: str, script: Path) -> None:
    arg = f"-RScriptingSystem:RunScriptFile(FileName={script}|ProcName=Run)"
    if variant.endswith("server"):
        cmd = (f'"{EXE}" -RScriptingSystem:RunScriptFile('
               f'FileName={script}^|ProcName=Run)')
        subprocess.Popen(cmd, shell=True)
    elif variant == "direct":
        subprocess.Popen([str(EXE), arg])
    elif variant in ("noactivate", "minnoactive"):
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 4 if variant == "noactivate" else 7  # SW_SHOWNOACTIVATE / SW_SHOWMINNOACTIVE
        subprocess.Popen([str(EXE), arg], startupinfo=si)
    elif variant.endswith("wmi"):
        import win32com.client

        wmi = win32com.client.GetObject("winmgmts:\\\\.\\root\\cimv2")
        proc = wmi.Get("Win32_Process")
        params = proc.Methods_("Create").InParameters.SpawnInstance_()
        params.CommandLine = f'"{EXE}" {arg}'
        out = proc.ExecMethod_("Create", params)
        if out.ReturnValue != 0:
            raise RuntimeError(f"WMI Create failed: {out.ReturnValue}")
    else:
        raise ValueError(variant)


lock = open(EXCHANGE / "bridge.lock", "a+b")
deadline = time.time() + 30
while True:
    try:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        break
    except OSError:
        if time.time() > deadline:
            sys.exit("exchange lock busy: an altium-mcp call is running")
        time.sleep(0.2)

user_window = win32gui.GetForegroundWindow()
results = []
try:
    for n, variant in enumerate(VARIANTS, 1):
        if not give_back(user_window):
            results.append({"variant": variant, "skipped": "could not restore the user's window"})
            continue
        done = WORK / f"done_{n}_{variant}.txt"
        script = WORK / f"probe_{n}_{variant}.pas"
        body = SHOWDOC if variant.startswith("script") else PLAIN
        script.write_text(body.replace("{done}", str(done)), encoding="utf-8")
        changes: list[tuple[float, str]] = []
        stop = threading.Event()
        t0 = time.perf_counter()

        def poll() -> None:
            last = None
            while not stop.is_set():
                fg = win32gui.GetForegroundWindow()
                if fg != last:
                    changes.append((round(time.perf_counter() - t0, 3), describe(fg)))
                    last = fg
                time.sleep(0.005)

        th = threading.Thread(target=poll, daemon=True)
        th.start()
        idle_at_launch = round((win32api.GetTickCount() - win32api.GetLastInputInfo()) / 1000, 1)
        tl = time.perf_counter()
        if variant == "pump":
            request_id = pump_wake()
            finished = lambda rid=request_id: answered(rid)
        else:
            launch(variant, script)
            finished = done.exists
        launch_s = round(time.perf_counter() - tl, 3)
        t_done = None
        while time.perf_counter() - t0 < 30:
            if finished():
                t_done = round(time.perf_counter() - t0, 3)
                break
            time.sleep(0.01)
        time.sleep(1.5)  # catch late activations
        stop.set()
        th.join()
        results.append({
            "variant": variant,
            "user_idle_s": idle_at_launch,
            "launch_call_s": launch_s,
            "done_after_s": t_done,
            "foreground_changes": changes,
            "altium_took_foreground": any(c[1].upper().startswith("X2.EXE") for c in changes[1:]),
        })
        time.sleep(0.5)
    give_back(user_window)
finally:
    lock.seek(0)
    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    lock.close()

print(json.dumps({"user_window": describe(user_window), "trials": results}, indent=1))
