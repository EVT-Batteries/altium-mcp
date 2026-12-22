"""Live regression of the harness tools on renamed scratch copies, one Altium call at a time.

Usage (with the server's venv python):
    python regression.py setup <project folder> <base name> <scratch folder> <new base>
                         <state.json> [--pcblib <file.PcbLib>]
    python regression.py run <state.json> <out folder> [--dblib <file.DbLib>]
                         [--mbs <file.MbsDoc>] [--budget S] [--only step,step]
    python regression.py compare <out folder A> <out folder B>

setup    copies <base name>.PrjHar/.WirDoc/.LdrDoc/.BomDoc/.HarDwf/.OutJob under the new name
         (use MCP_Test_...) with untouched copies in orig/, and writes the state file.
run      calls the tool functions of this checkout on the copies. It continues at the step the
         state file names, and stops after --budget seconds, when Altium's process id changes,
         or at the first wedge, dialog or "not executed" answer. Results: <out>/<NN>_<step>.txt
         and <out>/results.jsonl. --mbs is only read.
compare  the answers of two runs (two checkouts, or two transports), names, ids and times
         normalised. Give the two runs scratch names of the same length that differ in one
         letter (..._RegA_..., ..._RegB_...).

Altium keeps the scratch project open afterwards: the user closes it in the Projects panel.
"""

import argparse
import asyncio
import difflib
import hashlib
import json
import re
import shutil
import sys
import time
from pathlib import Path

SERVER = Path(__file__).resolve().parents[4] / "server"
EXTENSIONS = ("PrjHar", "WirDoc", "LdrDoc", "BomDoc", "HarDwf", "OutJob")
STOP_TEXT = ('"executor_wedged": true', "did not start the command", "altium shows a dialog",
             '"altium_exited": true')
VOLATILE = re.compile(
    r'("(request_id|server_pid|server_started|token|started|elapsed\w*|seconds|duration\w*|time\w*|'
    r'mtime\w*|modified_time|saved_at|run_id|bundle_hash|current_bundle_hash|pid|pids|last_used|'
    r'size|bytes|saved_path|path_png|image_path|pdf_mtime|counters|bridge_ms|ms|run_file)"\s*:\s*)'
    r'("[^"]*"|[-0-9.eE]+|\{[^{}]*\}|\[[^\[\]]*\])')


def setup(source: Path, base: str, dest: Path, new: str, state_file: Path,
          pcblib: Path | None = None) -> dict[str, str]:
    """Copy a harness project under a new name; returns the paths by extension."""
    dest.mkdir(parents=True, exist_ok=False)
    orig = dest / "orig"
    orig.mkdir()
    paths: dict[str, str] = {}
    for ext in EXTENSIONS:
        src, copy = source / f"{base}.{ext}", dest / f"{new}.{ext}"
        if not src.exists():
            continue
        if ext in ("PrjHar", "OutJob"):  # text files that name the others
            copy.write_bytes(src.read_bytes().replace(base.encode(), new.encode()))
        else:
            shutil.copy2(src, copy)
        shutil.copy2(copy, orig / copy.name)
        paths[ext] = str(copy)
    if pcblib:
        copy = dest / f"{new}_library.PcbLib"
        shutil.copy2(pcblib, copy)
        paths["PcbLib"] = str(copy)
    state_file.write_text(json.dumps({"paths": paths, "next": 0}, indent=1), encoding="utf-8")
    return paths


def steps(paths: dict[str, str], state: dict, dblib: str, mbs: str) -> list[tuple]:
    """(step id, tool, function giving its arguments, or None to skip the step)."""
    prj, wir, ldr = paths.get("PrjHar"), paths.get("WirDoc"), paths.get("LdrDoc")
    dwg, lib = paths.get("HarDwf"), paths.get("PcbLib")
    label = {"x": 600, "y": 600, "orientation": 0, "text": "MCP_REG_TEST"}

    def reroute():
        wire = state.get("wire")
        return wire and {"document_path": wir,
                         "reroutes": [{"designator": wire[0], "points": wire[1]}]}

    def dump():
        name = state.get("footprint")
        return name and {"library_path": lib, "footprint_name": name}

    return [
        ("status", "get_server_status", lambda: {}),
        ("open_docs", "list_open_documents", lambda: {}),
        # a copied drawing names the original layout and sheet: point it at the copies first
        ("dwg_sources", "edit_harness_drawing", lambda: dwg and ldr and {
            "document_path": dwg, "operations": state["drawing_sources"]}),
        ("open_project", "open_project", lambda: prj and {"project_path": prj}),
        ("hd_project", "get_harness_data", lambda: prj and {"file_path": prj, "summary_only": True}),
        ("hd_wirdoc", "get_harness_data", lambda: wir and {"file_path": wir}),
        ("hd_layout", "get_harness_data", lambda: ldr and {"file_path": ldr}),
        ("check_wiring_altium", "check_harness_wiring",
         lambda: wir and {"file_path": wir, "altium_check": True}),
        ("check_bundles", "check_harness_bundles", lambda: ldr and {"document_path": ldr}),
        ("erc_harness", "get_erc_violations", lambda: prj and {"project_path": prj}),
        ("erc_harness_suppressed", "get_erc_violations",
         lambda: prj and {"project_path": prj, "include_suppressed": True}),
        ("project_components", "get_project_components", lambda: prj and {"project_path": prj}),
        ("sheet_style", "get_sheet_style", lambda: wir and {"document_path": wir}),
        ("dwg_issues", "get_harness_drawing_data",
         lambda: dwg and {"document_path": dwg, "issues_only": True}),
        ("dwg_live", "get_harness_drawing_data", lambda: dwg and {"document_path": dwg, "live": True}),
        ("multiboard_read", "get_multiboard_data",
         lambda: mbs and {"file_path": mbs, "include_pins": False}),
        ("wiring_add_label", "add_harness_wiring",
         lambda: wir and {"document_path": wir, "labels": [label]}),
        ("wiring_reroute_noop", "add_harness_wiring", reroute),
        ("check_wiring_after", "check_harness_wiring", lambda: wir and {"file_path": wir}),
        ("sync_library", "sync_harness_library",
         lambda: wir and dblib and {"document_path": wir, "dblib_path": dblib}),
        ("import_layout", "import_harness_changes", lambda: ldr and {"document_path": ldr}),
        ("layout_repair_only", "edit_harness_layout", lambda: ldr and {"document_path": ldr}),
        ("check_bundles_after", "check_harness_bundles", lambda: ldr and {"document_path": ldr}),
        ("screenshot_sch", "get_screenshot",
         lambda: wir and {"view_type": "sch", "document_path": wir}),
        ("sandbox_trivial", "run_altium_script", lambda: {"script": "ResultText := 'regression ok';"}),
        ("sandbox_host_access_refused", "run_altium_script",  # answer expected: refused
         lambda: {"script": "DeleteFile('C:\\no\\such\\file.txt');"}),
        ("import_drawing", "import_harness_changes", lambda: dwg and {"document_path": dwg}),
        ("dwg_issues_after", "get_harness_drawing_data",
         lambda: dwg and {"document_path": dwg, "issues_only": True}),
        ("render_drawing", "render_harness_drawing",
         lambda: dwg and {"document_path": dwg, "pages": [1], "dpi": 40}),
        ("pcblib_inventory", "get_footprint_primitives", lambda: lib and {"library_path": lib}),
        ("pcblib_dump", "get_footprint_primitives", dump),
    ]


def first_wire(text: str):
    """[designator, points] of the first wire with points in a get_harness_data answer."""
    for wire in _json(text).get("wires") or []:
        points = wire.get("points")
        if wire.get("designator") and points and len(points) >= 4:
            return [wire["designator"], points]
    return None


def first_footprint(text: str) -> str | None:
    data = _json(text)
    for key in ("footprints", "components", "items"):
        for item in data.get(key) or []:
            if isinstance(item, dict) and item.get("name"):
                return item["name"]
    return None


def _json(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def summarize(result) -> tuple[str, str]:
    """("ok" / "fail", text) of a tool's answer."""
    if isinstance(result, list):
        images = [r for r in result if isinstance(getattr(r, "data", None), bytes)]
        texts = [str(r) for r in result if r not in images]
        return ("ok" if images else "fail"), f"{len(images)} image(s); " + " ".join(texts)[:4000]
    text = result if isinstance(result, str) else json.dumps(result, default=str)
    data = _json(text)
    if data:
        failed = data.get("success") is False or ("error" in data and data.get("success") is not True)
    else:
        failed = "error" in text.lower()[:200]
    return ("fail" if failed else "ok"), text


def must_stop(text: str) -> bool:
    low = text.lower()
    return any(mark in low for mark in STOP_TEXT)


def normalise(text: str) -> str:
    """An answer without what differs between two runs of the same code."""
    text = re.sub(r"(?i)reg[ab](?![a-z])", "RegX", text)
    text = VOLATILE.sub(lambda m: m.group(1) + '"~"', text)
    text = re.sub(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?", "~time", text)
    text = re.sub(r"altium_mcp_\w+_\d+", "altium_mcp_~", text)
    try:
        return json.dumps(json.loads(text), indent=1, sort_keys=True)
    except ValueError:
        return text


def compare(a_dir: Path, b_dir: Path) -> int:
    """Print the answers that differ; returns how many do."""
    names = sorted({f.name for d in (a_dir, b_dir) for f in d.glob("[0-9][0-9]_*.txt")})
    different = 0
    for name in names:
        if not (a_dir / name).exists() or not (b_dir / name).exists():
            print(f"{name}: only in {'A' if (a_dir / name).exists() else 'B'}")
            continue
        a, b = (normalise((d / name).read_text(encoding="utf-8")) for d in (a_dir, b_dir))
        if a == b:
            print(f"{name}: same")
            continue
        different += 1
        diff = list(difflib.unified_diff(a.splitlines(), b.splitlines(), "A", "B", n=0, lineterm=""))
        print(f"{name}: DIFFERS ({len(diff)} diff lines)")
        for line in diff[2:40]:
            print("    " + line[:220])
    return different


def drawing_sources(paths: dict[str, str]) -> list[dict]:
    """Operations that point a copied drawing at the copied layout and wiring diagram."""
    import harness_drawing

    ops = [{"op": "set_layout_source", "document": paths["LdrDoc"]}]
    if paths.get("WirDoc"):
        for item in harness_drawing.HarnessDrawing(Path(paths["HarDwf"])).items():
            if item.type == "WiringDiagramViewData":
                ops.append({"op": "set_view_source", "item_id": item.id, "document": paths["WirDoc"]})
    return ops


async def run(state_file: Path, out: Path, dblib: str, mbs: str, budget: float, only: set[str]) -> None:
    sys.path.insert(0, str(SERVER))
    import harness_drawing_tools
    import harness_tools
    import main
    import multiboard_tools
    import win_processes

    modules = (main, harness_tools, harness_drawing_tools, multiboard_tools)
    state = json.loads(state_file.read_text(encoding="utf-8"))
    paths = state["paths"]
    if "drawing_sources" not in state and paths.get("HarDwf") and paths.get("LdrDoc"):
        state["drawing_sources"] = drawing_sources(paths)
    out.mkdir(parents=True, exist_ok=True)
    todo = steps(paths, state, dblib, mbs)
    pids = win_processes.pids_by_name("X2.EXE")
    if pids != state.setdefault("pid", pids):
        print(f"STOP: Altium's process changed {state['pid']} -> {pids}")
        return
    began = time.monotonic()
    while state["next"] < len(todo):
        index = state["next"]
        step, tool, arguments = todo[index]
        if time.monotonic() - began > budget:
            print(f"budget used; next step {index} {step}")
            break
        seconds = 0.0
        kwargs = arguments() if not only or step in only else None
        if kwargs is None or kwargs == "" or kwargs is False:
            status, text = "skip", "no document or value for this step"
        else:
            function = next(getattr(m, tool) for m in modules if hasattr(m, tool))
            started = time.monotonic()
            try:
                status, text = summarize(await function(None, **kwargs))
            except Exception as error:  # noqa: BLE001 - recorded as the step's result
                status, text = "exception", f"{type(error).__name__}: {error}"
            seconds = time.monotonic() - started
        if step == "hd_wirdoc" and status == "ok":
            state["wire"] = first_wire(text)
        if step == "pcblib_inventory" and status == "ok":
            state["footprint"] = first_footprint(text)
        (out / f"{index:02d}_{step}.txt").write_text(text, encoding="utf-8")
        hashes = {k: hashlib.sha1(Path(v).read_bytes()).hexdigest()[:12]
                  for k, v in paths.items() if Path(v).exists()}
        record = {"i": index, "step": step, "tool": tool, "status": status, "s": round(seconds, 1),
                  "hashes": hashes, "head": text[:300]}
        with (out / "results.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(record) + "\n")
        print(f"{index:02d} {step:28s} {status:9s} {seconds:6.1f}s  {text[:140]!r}", flush=True)
        state["next"] = index + 1
        state_file.write_text(json.dumps(state, indent=1), encoding="utf-8")
        if must_stop(text):
            print("STOP: wedge, dialog, or command not executed")
            break
        now = win_processes.pids_by_name("X2.EXE")
        if now != state["pid"]:
            print(f"STOP: Altium's process changed {state['pid']} -> {now}")
            break
    state_file.write_text(json.dumps(state, indent=1), encoding="utf-8")


def main_cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("setup")
    p.add_argument("source", type=Path)
    p.add_argument("base")
    p.add_argument("dest", type=Path)
    p.add_argument("new")
    p.add_argument("state", type=Path)
    p.add_argument("--pcblib", type=Path)
    p = commands.add_parser("run")
    p.add_argument("state", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--dblib", default="")
    p.add_argument("--mbs", default="")
    p.add_argument("--budget", type=float, default=480)
    p.add_argument("--only", default="")
    p = commands.add_parser("compare")
    p.add_argument("a", type=Path)
    p.add_argument("b", type=Path)
    args = parser.parse_args()
    if args.command == "setup":
        print(json.dumps(setup(args.source, args.base, args.dest, args.new, args.state, args.pcblib),
                         indent=1))
    elif args.command == "run":
        only = {s for s in args.only.split(",") if s}
        asyncio.run(run(args.state, args.out, args.dblib, args.mbs, args.budget, only))
    else:
        sys.exit(1 if compare(args.a, args.b) else 0)


if __name__ == "__main__":
    main_cli()
