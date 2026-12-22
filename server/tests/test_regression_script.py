"""regression.py (skill altium-mcp-development): the parts that need no Altium."""

import importlib.util
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SCRIPT = (Path(__file__).resolve().parents[2]
          / ".agents/skills/altium-mcp-development/scripts/regression.py")
_spec = importlib.util.spec_from_file_location("regression_script", SCRIPT)
assert _spec and _spec.loader
rs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rs)


def test_setup_renames_and_keeps_originals(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Base.PrjHar").write_bytes(b"DocumentPath=Base.WirDoc\r\n")
    (source / "Base.WirDoc").write_bytes(b"\x00Base")
    state = tmp_path / "state.json"
    paths = rs.setup(source, "Base", tmp_path / "copy", "MCP_Test_RegA", state)
    assert set(paths) == {"PrjHar", "WirDoc"}  # a missing document is left out
    assert Path(paths["PrjHar"]).read_bytes() == b"DocumentPath=MCP_Test_RegA.WirDoc\r\n"
    assert Path(paths["WirDoc"]).read_bytes() == b"\x00Base"  # binary: copied as it is
    assert (tmp_path / "copy/orig/MCP_Test_RegA.WirDoc").exists()
    assert (source / "Base.PrjHar").read_bytes() == b"DocumentPath=Base.WirDoc\r\n"
    assert json.loads(state.read_text(encoding="utf-8"))["next"] == 0


def test_steps_without_their_document_are_skipped():
    todo = {s: args() for s, _, args in rs.steps({"WirDoc": "a.WirDoc"}, {}, "", "")}
    assert todo["hd_wirdoc"] == {"file_path": "a.WirDoc"}
    for step in ("hd_layout", "dwg_sources", "sync_library", "multiboard_read", "pcblib_dump",
                 "wiring_reroute_noop"):
        assert not todo[step], step


def test_every_step_names_an_existing_tool():
    import harness_drawing_tools
    import harness_tools
    import main
    import multiboard_tools

    modules = (main, harness_tools, harness_drawing_tools, multiboard_tools)
    for step, tool, _ in rs.steps({}, {}, "", ""):
        assert any(hasattr(m, tool) for m in modules), f"{step}: {tool}"


def test_summarize_and_stop():
    assert rs.summarize('{"success": true, "error": null}')[0] == "ok"
    assert rs.summarize('{"error": "no"}')[0] == "fail"
    assert rs.summarize("ERROR: no")[0] == "fail"
    assert rs.must_stop('{"executor_wedged": true}')
    assert rs.must_stop("Altium did not start the command (not executed).")
    assert not rs.must_stop('{"executor_wedged": false}')


def test_compare_ignores_names_and_times(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for folder, letter, count in ((a, "A", 1), (b, "B", 1)):
        folder.mkdir()
        (folder / "00_x.txt").write_text(json.dumps(
            {"path": f"MCP_Test_Reg{letter}_Harness.WirDoc", "elapsed_s": ord(letter), "wires": count}),
            encoding="utf-8")
    assert rs.compare(a, b) == 0
    (b / "00_x.txt").write_text(json.dumps(
        {"path": "MCP_Test_RegB_Harness.WirDoc", "elapsed_s": 1, "wires": 2}), encoding="utf-8")
    assert rs.compare(a, b) == 1


def test_no_wire_without_points():
    assert rs.first_wire('{"wires": [{"designator": "W1", "points": []}]}') is None
    assert rs.first_wire('{"wires": [{"designator": "W1", "points": [0, 0, 100, 0]}]}') == [
        "W1", [0, 0, 100, 0]]
    assert re.search("RegX", rs.normalise("MCP_Test_RegA_Harness"))
