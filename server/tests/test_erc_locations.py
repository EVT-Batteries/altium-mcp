"""Unit tests for erc_locations: where a violation of Altium's ERC is (no Altium
needed: the bridge is faked, the sheets are written by the fixtures).

Run from server/:  python -m pytest tests/test_erc_locations.py -q
"""

import asyncio
import json
import re
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import erc_locations
import main
from harness_fixture import ConnectedSheet, make_fixture_project, write_prjhar, write_wirdoc

OTHER_UTILS = Path(main.__file__).parent / "AltiumScript" / "other_utils.pas"


def related(name: str, kind: str = "Net", sheet: str = "Fixture_Main.WirDoc", handle: str = "",
            more: str = "") -> dict:
    """An object of a violation as the bridge reports it."""
    return {"kind": kind, "sheet": sheet, "handle": handle,
            "probe": f"ObjectKind={kind}|PrimaryId={name}{more}"}


def where(project: Path, *objects: dict, unsaved: list[str] | None = None) -> list[dict]:
    violation = {"level": "error", "type": "T", "detail": "D", "objects": list(objects)}
    erc_locations.locate([violation], project, unsaved)
    assert "objects" not in violation
    return violation["where"]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return make_fixture_project(tmp_path).prjhar


def test_a_wire_is_found_by_its_designator(project: Path) -> None:
    assert where(project, related("W1", more="|IsLogicalSignal=False")) == [
        {"sheet": "Fixture_Main.WirDoc", "kind": "wire", "object": "W1",
         "area_mils": [1200, 4000, 5800, 4000]}
    ]


def test_the_id_wins_over_the_name(project: Path) -> None:
    (found,) = where(project, related("1", "Pin", handle="SHEETID\\J1PIN1"))
    assert (found["object"], found["kind"]) == ("J1.1", "pin")
    assert found["area_mils"] == [5800, 4000, 6000, 4000]
    (found,) = where(project, related("no such name", "Splice", handle="\\SP1UID"))
    assert found["object"] == "SP1"


def test_an_id_that_is_not_in_the_file_is_not_replaced_by_a_name(project: Path) -> None:
    # a new wire, not saved yet, with the name another wire has in the file
    (found,) = where(project, related("W1", handle="SHEETID\\NEWUID"))
    assert found == {"sheet": "Fixture_Main.WirDoc", "kind": "Net", "object": "W1",
                     "note": "no position: not on the saved sheet"}
    (found,) = where(project, related("W1", handle="SHEETID\\"))     # no id: by name
    assert found["area_mils"] == [1200, 4000, 5800, 4000]


def test_a_pin_number_alone_is_ambiguous(project: Path) -> None:
    (found,) = where(project, related("1", "Pin"))
    assert "area_mils" not in found
    assert "2 objects" in found["note"]
    assert [c["object"] for c in found["candidates"]] == ["J1.1", "P1.1"]


def test_a_name_of_another_kind_is_not_taken(project: Path) -> None:
    (found,) = where(project, related("P1", "Net"))
    assert "area_mils" not in found
    assert "not on the saved sheet" in found["note"]


def test_an_object_without_a_name(project: Path) -> None:
    (found,) = where(project, related("", "Twist"))
    assert "area_mils" not in found and "no name" in found["note"]


def test_unknown_sheets_are_said(project: Path) -> None:
    (found,) = where(project, related("W1", sheet="Elsewhere.WirDoc"))
    assert found["sheet"] == "Elsewhere.WirDoc"
    assert "not found" in found["note"] and "area_mils" not in found
    project.with_name("Fixture_Main.WirDoc").write_bytes(b"not a sheet")
    (found,) = where(project, related("W1"))
    assert "could not be read" in found["note"] and "area_mils" not in found


def test_a_position_from_the_file_of_an_unsaved_sheet_is_marked(project: Path) -> None:
    sheet = str(project.with_name("Fixture_Main.WirDoc"))
    (found,) = where(project, related("W1"), unsaved=[sheet])
    assert found["area_mils"] and "unsaved" in found["note"]


def test_an_intended_connection_gives_its_two_ends(tmp_path: Path) -> None:
    sheet = ConnectedSheet()
    sheet.signal("SIG_A", "P3.1", "J3.1")
    write_wirdoc(tmp_path / "A.WirDoc", sheet.finish())
    project = write_prjhar(tmp_path / "A.PrjHar", ["A.WirDoc"], {})
    (found,) = where(project, related("SIG_A", sheet="A.WirDoc", more="|IsLogicalSignal=True"))
    assert found["kind"] == "logical_signal" and "area_mils" not in found
    assert [e["object"] for e in found["ends"]] == ["P3.1", "J3.1"]
    assert all(len(e["area_mils"]) == 4 for e in found["ends"])


def test_a_layout_drawing(tmp_path: Path) -> None:
    write_wirdoc(tmp_path / "L.LdrDoc", [
        {"RECORD": "105"},
        {"RECORD": "111", "LocationCount": "2", "X1": "100", "Y1": "50", "X2": "300", "Y2": "50",
         "UniqueID": "BN1UID"},
        {"RECORD": "34", "OwnerIndex": "0", "Name": "Designator", "Text": "BN1"},
        {"RECORD": "110", "Location.X": "100", "Location.Y": "50", "UniqueID": "CP1UID"},
        {"RECORD": "34", "OwnerIndex": "2", "Name": "Designator", "Text": "CP1"},
    ])
    project = write_prjhar(tmp_path / "L.PrjHar", ["L.LdrDoc"], {})
    by_id, point = where(project, related("?", sheet="L.LdrDoc", handle="\\BN1UID"),
                         related("?", "Connection Point", sheet="L.LdrDoc", handle="\\CP1UID"))
    assert by_id["area_mils"] == [1000, 500, 3000, 500]
    assert point["area_mils"] == [1000, 500, 1000, 500]


def test_a_board_project_gets_sheet_and_name_only(tmp_path: Path) -> None:
    (found,) = where(tmp_path / "B.PrjPcb", related("SIG_A", sheet="Top.SchDoc"))
    assert found == {"sheet": "Top.SchDoc", "kind": "Net", "object": "SIG_A"}


def test_objects_left_out_are_counted(project: Path) -> None:
    violation = {"objects": [related("W1")], "object_count": 14}
    erc_locations.locate([violation], project, None)
    assert violation["object_count"] == 14 and len(violation["where"]) == 1
    violation = {"objects": [related("W1")], "object_count": 1}
    erc_locations.locate([violation], project, None)
    assert "object_count" not in violation


def test_violations_without_objects_are_left_as_they_are(project: Path) -> None:
    violations = [{"level": "error", "type": "T", "detail": "D"},
                  {"type": "T", "objects": [], "object_count": 0}]
    erc_locations.locate(violations, project, None)
    assert violations == [{"level": "error", "type": "T", "detail": "D"}, {"type": "T"}]


def run_erc(reply: dict, project: Path) -> dict:
    async def bridge(command, params, **_):
        assert command == "get_erc_violations"
        return {"success": True, "result": reply}
    with mock.patch.object(main.altium_bridge, "execute_command", bridge), \
            mock.patch.object(main.win_processes, "pids_by_name", return_value=[1]):
        return json.loads(asyncio.run(main.get_erc_violations(None, project_path=str(project))))


def test_the_tool_says_where(project: Path, tmp_path: Path) -> None:
    reply = {"project_path": str(project), "total": 1, "unsaved_in_altium": [], "violations": [
        {"level": "error", "type": "Unterminated wire", "detail": "D", "object_count": 1,
         "objects": [related("W1", more="|IsLogicalSignal=False")]}]}
    (violation,) = run_erc(reply, project)["altium_erc"]["violations"]
    assert violation["where"][0]["area_mils"] == [1200, 4000, 5800, 4000]
    assert "PrimaryId" not in json.dumps(violation) and "-9999" not in json.dumps(violation)

    board = tmp_path / "B.PrjPcb"
    board.write_text("[Design]\n", encoding="utf-8")
    reply = {"project_path": str(board), "total": 1, "violations": [
        {"level": "error", "type": "T", "detail": "D", "object_count": 1,
         "objects": [related("SIG_A", sheet="Top.SchDoc")]}]}
    (violation,) = run_erc(reply, board)["violations"]
    assert violation["where"] == [{"sheet": "Top.SchDoc", "kind": "Net", "object": "SIG_A"}]


def test_the_script_reports_the_objects_of_each_violation() -> None:
    source = OTHER_UTILS.read_text(encoding="utf-8")
    objects = source.split("function P10ViolationObjects(", 1)[1].split("\nend;", 1)[0]
    for field, member in (("kind", "DM_ObjectKindString"), ("sheet", "DM_OwnerDocumentName"),
                          ("handle", "DM_SchHandle"), ("probe", "DM_FullCrossProbeString")):
        assert re.search(rf"AddJSONProperty\(\w+, '{field}', Related\.{member}\)", objects), field
    assert "Violation.DM_RelatedObjects(" in objects
    assert "DM_Location" not in source          # Altium has -9999 there for a harness
    body = source.split("function GetERCViolations(", 1)[1].split("\nend;", 1)[0]
    assert "ItemProps.Add(P10ViolationObjects(Violation))" in body
    assert "AddJSONInteger(ItemProps, 'object_count', Violation.DM_RelatedObjectCount)" in body
