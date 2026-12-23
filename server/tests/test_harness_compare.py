"""compare_harness_versions and the parameters it reads (synthetic files, no Altium).

Run from server/:  python -m pytest tests/test_harness_compare.py -q
"""

from __future__ import annotations

import asyncio
import copy
import json
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest
import pythoncom
from win32com import storagecon as sc

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import harness_compare  # noqa: E402
from harness_fixture import (  # noqa: E402
    CREATE,
    _Sheet,
    branch_sheet,
    main_sheet,
    make_fixture_project,
    write_prjhar,
    write_wirdoc,
)
from harness_layout import parse_ldrdoc  # noqa: E402
from harness_parser import parse_prjhar, parse_wirdoc  # noqa: E402
from layout_fixture import harness  # noqa: E402


def compare(new: Path, old: Path, **more) -> dict:
    return harness_compare.compare_files(str(new), str(old), **more)


def find(records: list[dict], uid: str) -> dict:
    return next(r for r in records if r.get("UniqueID") == uid)


def named(records: list[dict], name: str, text: str) -> dict:
    return next(r for r in records if r.get("Name") == name and r.get("Text") == text)


def new_ids(records: list[dict]) -> list[dict]:
    """Every UniqueID and every reference to one, as a copied sheet would have."""
    ids = {r["UniqueID"] for r in records if r.get("UniqueID")}
    return [{k: f"{v}_2" if v in ids and k != "Text" else v for k, v in r.items()} for r in records]


def with_parameter(records: list[dict], name: str, text: str) -> list[dict]:
    return [*records, {"RECORD": "41", "Name": name, "Text": text, "IsHidden": "T"}]


def rows(result: dict, section: str, kind: str) -> list[dict]:
    return result[section]["changes"][kind]


@pytest.fixture
def sheets(tmp_path: Path):
    """write(old records, new records) -> (new path, old path)."""

    def write(old: list[dict], new: list[dict], suffix: str = ".WirDoc"):
        return (
            write_wirdoc(tmp_path / f"New{suffix}", new),
            write_wirdoc(tmp_path / f"Old{suffix}", old),
        )

    return write


# --- parameters ------------------------------------------------------------------


def test_document_parameters_are_those_without_an_owner(tmp_path: Path) -> None:
    records = with_parameter(with_parameter(main_sheet(), "Revision", "B"), "Title", "*")
    wirdoc = write_wirdoc(tmp_path / "A.WirDoc", records)
    assert parse_wirdoc(wirdoc)["document_parameters"] == {"Revision": "B"}
    ldrdoc = write_wirdoc(tmp_path / "A.LdrDoc", with_parameter([], "DrawnBy", "someone"))
    assert parse_ldrdoc(ldrdoc)["document_parameters"] == {"DrawnBy": "someone"}


def test_project_parameters(tmp_path: Path) -> None:
    project = write_prjhar(tmp_path / "A.PrjHar", [], {"PROJECT_REVISION": "B"})
    data = parse_prjhar(project)
    assert data["project_parameters"] == {"PROJECT_REVISION": "B"} == data["parameters"]
    assert "repeated_project_parameters" not in data
    project.write_text(
        "[Parameter1]\nName=Rev\nValue=1\n\n[Parameter2]\nName=Rev\nValue=2\n",
        encoding="utf-8",
    )
    assert parse_prjhar(project)["repeated_project_parameters"] == ["Rev"]


# --- wiring diagrams -------------------------------------------------------------


def test_a_file_against_itself(tmp_path: Path) -> None:
    project = make_fixture_project(tmp_path)
    write_wirdoc(tmp_path / "Fixture_Harness.LdrDoc", [])
    result = compare(project.prjhar, project.prjhar)
    assert result["success"] is True
    assert result["changed"] is False
    assert result["moved_only"] == 0
    assert not {"wiring", "layout", "paired_by_designator"} & result.keys()


def test_a_wire_moved_to_another_pin(sheets) -> None:
    new = main_sheet()
    wire = find(new, "W2UID")
    wire["Y2"] = "310"  # from J1.2 to J1.4 ...
    other = find(new, "W5UID")
    other["Y3"] = "370"  # ... and the wire of J1.4 to J1.2
    other["Y2"] = "370"
    result = compare(*sheets(main_sheet(), new))
    connections = result["wiring"]["connections"]
    assert {"pin": "P1.2", "from": "J1.2", "to": "J1.4"} in connections["moved"]
    assert connections["counts"]["moved"] >= 2
    assert result["changed"] is True


def test_new_unique_ids_are_no_change(sheets) -> None:
    result = compare(*sheets(main_sheet(), new_ids(main_sheet())))
    assert result["changed"] is False, result
    paired = result["paired_by_designator"]
    assert paired["connectors"] == 2
    assert paired["wires"] == 5
    assert paired["splices"] == 1


def test_a_replaced_part_is_an_update_not_removed_and_added(sheets) -> None:
    new = new_ids(main_sheet())
    find(new, "W1UID_2")["DesignItemId"] = "WIRE-20-BK"
    result = compare(*sheets(main_sheet(), new))
    assert result["wiring"]["counts"] == {"wires": {"updated": 1}}
    (row,) = rows(result, "wiring", "wires")
    assert row["designator"] == "W1"
    assert row["differences"] == ["part: WIRE-22-BK -> WIRE-20-BK"]
    assert "connections" not in result["wiring"]


def test_renamed_objects_keep_their_connections(sheets) -> None:
    new = main_sheet()
    named(new, "Designator", "J1")["Text"] = "J7"
    named(new, "Designator", "W1")["Text"] = "W10"
    result = compare(*sheets(main_sheet(), new))
    assert "connections" not in result["wiring"]
    (row,) = rows(result, "wiring", "connectors")
    assert row["differences"] == ["designator: J1 -> J7"]


def test_crimp_colour_and_graphics(sheets) -> None:
    new = main_sheet()
    for record in new:
        if record.get("UniqueID") == "P1CAV1":
            record["DesignItemId"] = "TERM-C"
    find(new, "W2UID")["SecondaryColor"] = "255"
    find(new, "J1UID")["Location.X"] = "700"  # only moved
    result = compare(*sheets(main_sheet(), new))
    (connector,) = rows(result, "wiring", "connectors")
    assert connector["designator"] == "P1"
    assert any("TERM-A -> TERM-C" in t for t in connector["differences"])
    (wire,) = rows(result, "wiring", "wires")
    assert wire["differences"] == ["secondary colour: 0 -> 255"]
    assert result["moved_only"] == 1


def test_added_and_removed_text_and_document_parameter(sheets) -> None:
    old = with_parameter(main_sheet(), "Revision", "A")
    new = with_parameter(main_sheet(), "Revision", "B")
    new.append({"RECORD": "4", "Text": "Added", "UniqueID": "T9"})
    result = compare(*sheets(old, new))
    assert result["document_parameters"] == [
        {"document": "New.WirDoc", "differences": ["parameter Revision: A -> B"]}
    ]
    assert rows(result, "wiring", "texts") == [{"designator": "Added", "change": "added"}]


def test_long_lists_are_cut_unless_asked_for(sheets) -> None:
    new = main_sheet()
    new += [{"RECORD": "4", "Text": f"T{n}", "UniqueID": f"X{n}"} for n in range(30)]
    paths = sheets(main_sheet(), new)
    short = compare(*paths)
    assert short["wiring"]["counts"]["texts"] == {"added": 30}
    assert len(rows(short, "wiring", "texts")) == harness_compare.MAX_LISTED + 1
    assert rows(short, "wiring", "texts")[-1] == "... and 20 more"
    assert len(rows(compare(*paths, everything=True), "wiring", "texts")) == 30
    assert json.dumps(short) == json.dumps(compare(*paths))  # deterministic


def test_project_sheets_and_parameters(tmp_path: Path) -> None:
    old = make_fixture_project(tmp_path)
    write_wirdoc(tmp_path / "Fixture_Harness.LdrDoc", [])
    other = tmp_path / "newer"
    shutil.copytree(tmp_path, other)
    write_prjhar(
        other / old.prjhar.name,
        [old.main.name],
        {"PROJECT_TITLE": "Fixture Harness", "PROJECT_REVISION": "C"},
    )
    result = compare(other / old.prjhar.name, old.prjhar)
    assert result["project_parameters"] == ["parameter PROJECT_REVISION: B -> C"]
    assert result["documents"]["removed"] == [
        old.branch.name, "Fixture_Harness.LdrDoc", "Fixture_Harness.BomDoc"
    ]
    assert result["wiring"]["counts"]["connectors"] == {"removed": 2}


def test_a_missing_document_is_an_error(tmp_path: Path) -> None:
    project = make_fixture_project(tmp_path)  # its .LdrDoc is not written
    with pytest.raises(harness_compare.CompareError, match="missing document"):
        compare(project.prjhar, project.prjhar)


# --- layout drawings -------------------------------------------------------------


def layout_records() -> list[dict]:
    records = [{k: str(v) for k, v in r.items()} for r in harness(layout=True).records]
    records += [
        {"RECORD": "110", "UniqueID": "CP1", "Location.X": "0",
         "ConnectedBundlesUniqueIdsCount": "1", "ConnectedBundleUniqueId1": "B1"},
        {"RECORD": "111", "UniqueID": "B1", "LocationCount": "2", "X1": "0", "Y1": "0",
         "X2": "100", "Y2": "0", "LengthLong": "10000000",
         "EndVertex1ConnectedObjectUniqueID": "CP1"},
    ]
    first = len(records) - 2
    for owner, name in ((first, "CP1"), (first + 1, "B1")):
        records.append({"RECORD": "41", "OwnerIndex": str(owner), "Name": "Designator",
                        "Text": name})
    return records


def test_layout_bundle_length_and_moves(sheets) -> None:
    same = compare(*sheets(layout_records(), layout_records(), ".LdrDoc"))
    assert same["changed"] is False, same
    moved = copy.deepcopy(layout_records())
    find(moved, "B1")["X2"] = "150"
    result = compare(*sheets(layout_records(), moved, ".LdrDoc"))
    assert result["changed"] is False
    assert result["moved_only"] == 1
    longer = copy.deepcopy(layout_records())
    find(longer, "B1")["LengthLong"] = "20000000"
    result = compare(*sheets(layout_records(), longer, ".LdrDoc"))
    (row,) = rows(result, "layout", "bundles")
    assert row["differences"] == ["length mm: 25.4 -> 50.8"]


def test_layout_with_new_ids(sheets) -> None:
    result = compare(*sheets(layout_records(), new_ids(layout_records()), ".LdrDoc"))
    assert result["changed"] is False, {k: result.get(k) for k in ("layout", "warnings")}


def test_connections() -> None:
    found = harness_compare.compare_connections(
        [{("A", "1"), ("B", "1")}, {("A", "2"), ("B", "2")}],
        [{("A", "1"), ("B", "1")}, {("A", "3"), ("C", "3")}],
        {},
    )
    assert found == {"made": [["A.3", "C.3"]], "broken": [["A.2", "B.2"]]}


# --- git revisions ---------------------------------------------------------------


def git(folder: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, stdin=subprocess.DEVNULL,
    )


@pytest.fixture
def repository(tmp_path: Path):
    folder = tmp_path / "repo"
    (folder / "harness").mkdir(parents=True)
    project = make_fixture_project(folder / "harness")
    write_wirdoc(project.folder / "Fixture_Harness.LdrDoc", [])
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "first")
    return project


def test_against_a_revision(repository) -> None:
    for path in (repository.main, repository.prjhar):
        same = harness_compare.compare_files(str(path), revision="HEAD")
        assert same["changed"] is False, same
        assert len(same["old"]["commit"]) == 40
    changed = main_sheet()
    find(changed, "W1UID")["DesignItemId"] = "WIRE-20-BK"
    write_wirdoc(repository.main, changed)
    write_wirdoc(repository.branch, branch_sheet())
    for path in (repository.main, repository.prjhar):
        result = harness_compare.compare_files(str(path), revision="HEAD")
        assert result["wiring"]["counts"] == {"wires": {"updated": 1}}, result


@pytest.mark.parametrize(
    "revision, message",
    [("nothing", "not a commit"), ("--output=x", "not a git revision")],
)
def test_bad_revisions(repository, revision: str, message: str) -> None:
    with pytest.raises(harness_compare.CompareError, match=message):
        harness_compare.compare_files(str(repository.main), revision=revision)


def test_a_file_the_revision_has_not(repository) -> None:
    added = write_wirdoc(repository.folder / "Added.WirDoc", main_sheet())
    with pytest.raises(harness_compare.CompareError, match="git show"):
        harness_compare.compare_files(str(added), revision="HEAD")


# --- the tool --------------------------------------------------------------------


def test_tool_refuses_what_it_cannot_compare(tmp_path: Path) -> None:
    good = write_wirdoc(tmp_path / "A.WirDoc", main_sheet())
    layout = write_wirdoc(tmp_path / "A.LdrDoc", [])
    bad = tmp_path / "Bad.WirDoc"
    bad.write_bytes(b"not a compound file")

    def call(**args) -> dict:
        return json.loads(asyncio.run(harness_compare.compare_harness_versions(None, **args)))

    for args, message in (
        ({"new_path": str(good)}, "either old_path or revision"),
        ({"new_path": str(good), "old_path": str(good), "revision": "HEAD"}, "either"),
        ({"new_path": str(good), "old_path": str(layout)}, "different kinds"),
        ({"new_path": str(good), "old_path": str(bad)}, "cannot read"),
        ({"new_path": str(good), "old_path": str(tmp_path / "No.WirDoc")}, "no such file"),
    ):
        answer = call(**args)
        assert answer["success"] is False and message in answer["error"], answer
    assert call(new_path=str(good), old_path=str(good))["success"] is True


# --- changed: false only when everything compared is equal -----------------------


def broken_wire(second: dict | None = None) -> tuple[list[dict], list[dict]]:
    """Wire W1 from P1.1 to J1.1, broken over two sheets; second: what differs on
    the second segment."""
    sheets = []
    for name, x, facing, uid, style in (("P1", 100, 0, "P", 1), ("J1", 600, 2, "J", 0)):
        sheet = _Sheet()
        connector = sheet.connector(name, "CONN", "LIB", x, 400, f"{uid}UID")
        sheet.pin(connector, "1", x, 400, facing, f"{uid}PIN1")
        points = [120, 400, 300, 400] if uid == "P" else [300, 400, 580, 400]
        sheet.wire("W1", "SIG", points, f"W{uid}", "WIRE-22-BK", {"Gauge": "22 AWG"})
        ends = [f"{uid}PIN1", f"BR{uid}"] if uid == "P" else [f"BR{uid}", f"{uid}PIN1"]
        find(sheet.records, f"W{uid}").update(
            EndVertex1ConnectedObjectUniqueID=ends[0],
            EndVertex2ConnectedObjectUniqueID=ends[1],
        )
        find(sheet.records, f"{uid}PIN1").update(
            ConnectedWiresUniqueIdsCount="1", ConnectedWireUniqueId1=f"W{uid}"
        )
        sheet.add(RECORD=130, Location__X=300, Location__Y=400, Text="W1", Style=style,
                  UniqueID=f"BR{uid}", ConnectedObjectUniqueId=f"W{uid}")
        sheets.append([{k: str(v) for k, v in r.items()} for r in sheet.records])
    for key, value in (second or {}).items():
        if key == "Gauge":
            named(sheets[1], "Gauge", "22 AWG")["Text"] = value
        elif key == "comment":
            named(sheets[1], "Comment", "SIG")["Text"] = value
        else:
            find(sheets[1], "WJ")[key] = value
    return sheets[0], sheets[1]


def project(folder: Path, *sheets: list[dict], parameters: dict | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    names = [f"Sheet{n}.WirDoc" for n in range(len(sheets))]
    for name, records in zip(names, sheets):
        write_wirdoc(folder / name, records)
    return write_prjhar(folder / "P.PrjHar", names, parameters or {})


def compare_projects(tmp_path: Path, old: tuple, new: tuple) -> dict:
    return compare(project(tmp_path / "new", *new), project(tmp_path / "old", *old))


@pytest.mark.parametrize(
    "second",
    [
        {"DesignItemId": "WIRE-30-BK"},
        {"SecondaryColor": "255"},
        {"Color": "255"},
        {"Gauge": "30 AWG"},
        {"comment": "ZZZ"},
    ],
)
def test_every_segment_of_a_broken_wire_is_compared(tmp_path: Path, second: dict) -> None:
    result = compare_projects(tmp_path, broken_wire(), broken_wire(second))
    assert result["changed"] is True, result
    (row,) = rows(result, "wiring", "wire_segments")
    assert row["designator"] == "W1" and any("J1.1" in t for t in row["differences"])


def test_broken_wire_unchanged(tmp_path: Path) -> None:
    result = compare_projects(tmp_path, broken_wire(), broken_wire())
    assert result["changed"] is False, result
    assert "warnings" not in result


def test_document_parameters_are_no_repeated_ids(tmp_path: Path) -> None:
    def with_id(records: list) -> list:
        return [*records, {"RECORD": "41", "Name": "Title", "Text": "x", "UniqueID": "DOC"}]

    sheets = (with_id(main_sheet()), with_id(branch_sheet()))
    result = compare_projects(tmp_path, sheets, sheets)
    assert result["changed"] is False and "warnings" not in result, result


def test_ids_used_on_two_sheets(tmp_path: Path) -> None:
    changed = main_sheet()
    find(changed, "W1UID")["DesignItemId"] = "WIRE-20-BK"
    result = compare_projects(tmp_path, (main_sheet(), main_sheet()), (changed, main_sheet()))
    assert result["changed"] is True, result
    assert rows(result, "wiring", "wires")[0]["differences"] == [
        "part: WIRE-22-BK -> WIRE-20-BK"
    ]
    assert "more than one wiring diagram" in result["warnings"][0]


def spare_connector() -> list[dict]:
    """main_sheet with an unwired P9, pin 1 of it on no-connect NC2."""
    records = main_sheet()
    sheet = _Sheet()
    connector = sheet.connector("P9", "SPARE", "LIB", 100, 700, "P9UID")
    sheet.pin(connector, "1", 100, 700, 0, "P9A")
    sheet.pin(connector, "2", 100, 670, 0, "P9B")
    offset = len(records)
    for record in sheet.records:
        record = {k: str(v) for k, v in record.items()}
        if "OwnerIndex" in record:
            record["OwnerIndex"] = str(int(record["OwnerIndex"]) + offset)
        records.append(record)
    records.append({"RECORD": "119", "Location.X": "120", "Location.Y": "700",
                    "Text": "NC2", "UniqueID": "NC2UID"})
    return records


@pytest.mark.parametrize("y", ["670", "220"])
def test_a_moved_no_connect(sheets, y: str) -> None:
    new = spare_connector()
    find(new, "NC2UID")["Location.Y"] = y
    result = compare(*sheets(spare_connector(), new))
    assert result["changed"] is True, result
    (row,) = rows(result, "wiring", "connectors")
    assert any("no-connect" in t for t in row["differences"])


@pytest.mark.parametrize("numbers", [("7", "2"), ("2", "1")])
def test_unwired_pins_renumbered(sheets, numbers: tuple) -> None:
    old = [r for r in spare_connector() if r.get("UniqueID") != "NC2UID"]
    new = copy.deepcopy(old)
    find(new, "P9A")["Designator"], find(new, "P9B")["Designator"] = numbers
    result = compare(*sheets(old, new))
    assert result["changed"] is True, result


def test_pictures_and_comments(sheets) -> None:
    new = main_sheet()
    new.append({"RECORD": "30", "UniqueID": "PIC", "FileName": "a.png"})
    new.append({"RECORD": "14", "UniqueID": "FRAME"})
    owner = str(new.index(find(new, "TW1UID")))
    new.append({"RECORD": "41", "OwnerIndex": owner, "Name": "Comment", "Text": "25 mm"})
    result = compare(*sheets(main_sheet(), new))
    assert set(result["wiring"]["counts"]) == {"pictures", "frames", "twists"}
    assert rows(result, "wiring", "twists")[0]["differences"] == ["comment: (none) -> 25 mm"]


def test_what_is_not_compared_is_never_unchanged(sheets) -> None:
    new = main_sheet()
    find(new, "SP1UID")["UnknownSetting"] = "7"
    result = compare(*sheets(main_sheet(), new))
    assert result["changed"] is None, result
    assert "UnknownSetting" in result["not_compared"][0]


def test_other_documents_of_a_project(tmp_path: Path) -> None:
    for name, content in (("old", b"a"), ("new", b"b")):
        folder = tmp_path / name
        folder.mkdir()
        write_wirdoc(folder / "A.WirDoc", main_sheet())
        (folder / "D.HarDwf").write_bytes(content)
        write_prjhar(folder / "P.PrjHar", ["A.WirDoc", "D.HarDwf"], {})
    result = compare(tmp_path / "new" / "P.PrjHar", tmp_path / "old" / "P.PrjHar")
    assert result["changed"] is None and "D.HarDwf" in result["not_compared"][0], result


def test_projects_with_nothing_to_compare(tmp_path: Path) -> None:
    a = write_prjhar(tmp_path / "a.PrjHar", [], {})
    result = compare(a, a)
    assert result["changed"] is None and result["not_compared"], result


def test_two_projects_that_list_the_same_file(tmp_path: Path) -> None:
    sheet = write_wirdoc(tmp_path / "A.WirDoc", main_sheet())
    a = write_prjhar(tmp_path / "a.PrjHar", [str(sheet)], {})
    b = write_prjhar(tmp_path / "b.PrjHar", [str(sheet)], {})
    result = compare(b, a)
    assert result["changed"] is None and "same file" in result["not_compared"][0]


def test_absolute_document_path_against_a_revision(tmp_path: Path) -> None:
    sheet = write_wirdoc(tmp_path / "A.WirDoc", main_sheet())
    path = write_prjhar(tmp_path / "P.PrjHar", [str(sheet)], {})
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "first")
    changed = main_sheet()
    find(changed, "W1UID")["DesignItemId"] = "WIRE-20-BK"
    write_wirdoc(sheet, changed)
    result = harness_compare.compare_files(str(path), revision="HEAD")
    assert result["wiring"]["counts"] == {"wires": {"updated": 1}}, result


def test_associated_parts_in_another_order(sheets) -> None:
    old = main_sheet()
    container = next(i for i, r in enumerate(old) if r.get("RECORD") == "125")
    old.append({"RECORD": "106", "OwnerIndex": str(container), "DesignItemId": "CLIP",
                "UniqueID": "CLIP", "SourceLibraryName": "fixture.DbLib"})
    new = copy.deepcopy(old)
    i, j = new.index(find(new, "P1BOOT")), new.index(find(new, "CLIP"))
    new[i], new[j] = new[j], new[i]
    result = compare(*sheets(old, new))
    assert result["changed"] is False, result


# --- layout drawings, more -------------------------------------------------------


def child(records: list[dict], owner: str, name: str, text: str) -> None:
    records.append({"RECORD": "41", "OwnerIndex": str(records.index(find(records, owner))),
                    "Name": name, "Text": text})


def layout_more() -> list[dict]:
    """layout_records plus two unnamed connection points, a covering and a label."""
    records = layout_records()
    for uid, x in (("CPX", "100"), ("CPY", "300")):
        records.append({"RECORD": "110", "UniqueID": uid, "Location.X": x})
    find(records, "B1")["EndVertex2ConnectedObjectUniqueID"] = "CPX"
    records.append({"RECORD": "128", "UniqueID": "COV", "DesignItemId": "SLEEVE",
                    "CoveredItemsCount": "1", "CoveredItemId0": "B1"})
    child(records, "COV", "Designator", "COV1")
    records.append({"RECORD": "109", "UniqueID": "LAB", "Text": "hello"})
    child(records, "LAB", "Designator", "LBL1")
    child(records, "B1", "Diameter", "5")
    return records


def layout_change(sheets, change) -> dict:
    new = copy.deepcopy(layout_more())
    change(new)
    return compare(*sheets(layout_more(), new, ".LdrDoc"))


def test_bundle_attached_elsewhere(sheets) -> None:
    result = layout_change(
        sheets, lambda r: find(r, "B1").update(EndVertex2ConnectedObjectUniqueID="CPY")
    )
    assert result["changed"] is True, result
    (row,) = rows(result, "layout", "bundles")
    text = " ".join(row["differences"])
    assert "unnamed connection point" in text and "CPX" not in text and "CPY" not in text


def test_bundle_parameter_covering_and_label(sheets) -> None:
    def change(records: list) -> None:
        named(records, "Diameter", "5")["Text"] = "8"
        find(records, "COV")["DesignItemId"] = "TUBE"
        find(records, "LAB")["Text"] = "bye"

    result = layout_change(sheets, change)
    assert rows(result, "layout", "bundles")[0]["differences"] == [
        "parameters Diameter: 5 -> 8"
    ]
    assert rows(result, "layout", "coverings")[0]["differences"] == ["part: SLEEVE -> TUBE"]
    assert rows(result, "layout", "layout_labels")[0]["differences"] == [
        "text: hello -> bye"
    ]


def test_connection_points(sheets) -> None:
    result = layout_change(sheets, lambda r: find(r, "CP1").update(Style="1"))
    assert rows(result, "layout", "connection_points")[0]["differences"] == [
        "style: circle -> square"
    ]


def test_layout_new_ids_with_unnamed_points(sheets) -> None:
    result = compare(*sheets(layout_more(), new_ids(layout_more()), ".LdrDoc"))
    assert result["changed"] is False, result
    unnamed = layout_more()
    named(unnamed, "Designator", "B1")["Text"] = ""
    result = compare(*sheets(unnamed, new_ids(unnamed), ".LdrDoc"))
    assert result["changed"] is False, result


def test_wire_cut_length(sheets) -> None:
    old = layout_records()
    wire = find(old, "LW1")
    wire.update(LengthType="1", UserLength="10000000")
    new = copy.deepcopy(old)
    find(new, "LW1")["UserLength"] = "20000000"
    result = compare(*sheets(old, new, ".LdrDoc"))
    (row,) = rows(result, "layout", "wires")
    assert row["differences"] == ["length mm: 25.4 -> 50.8"]


def test_layout_connections_through_a_splice(sheets) -> None:
    new = layout_records()
    pin = find(new, "LJ2a")
    pin["Designator"] = "5"
    result = compare(*sheets(layout_records(), new, ".LdrDoc"))
    moved = result["layout"]["connections"]["moved"]
    assert moved == [{"pin": "J1.1", "from": "J2.1", "to": "J2.5"}], moved


def test_layout_splice_joins_its_wires() -> None:
    snapshot = harness_compare.harness_sync.layout_snapshot([{}, *layout_records()])
    spare = copy.deepcopy(snapshot["connectors"]["J2"])
    spare.designator = "J3"
    pin = spare.pins.pop("J2a")
    spare.pins["J3a"] = pin
    snapshot["connectors"]["J3"] = spare
    snapshot["wires"]["W3"].fields["ends"] = ("SP1", "J3a")
    groups = harness_compare._layout_groups(snapshot)
    assert {("J1", "2"), ("J3", "1")} in groups


def test_several_layout_drawings(tmp_path: Path) -> None:
    for name, part in (("old", "SLEEVE"), ("new", "TUBE")):
        folder = tmp_path / name
        folder.mkdir()
        write_wirdoc(folder / "A.LdrDoc", layout_more())
        second = layout_more()
        find(second, "COV")["DesignItemId"] = part
        write_wirdoc(folder / "B.LdrDoc", second)
        write_prjhar(folder / "P.PrjHar", ["A.LdrDoc", "B.LdrDoc"], {})
    result = compare(tmp_path / "new" / "P.PrjHar", tmp_path / "old" / "P.PrjHar")
    (row,) = rows(result, "layout", "coverings")
    assert row["document"] == "B.LdrDoc"


# --- wiring diagrams, more -------------------------------------------------------


def test_connector_and_pin_texts(sheets) -> None:
    new = main_sheet()
    find(new, "J1UID").update(LibReference="OTHER", ComponentDescription="Other text")
    find(new, "J1PIN1")["Name"] = "CANH"
    result = compare(*sheets(main_sheet(), new))
    (row,) = rows(result, "wiring", "connectors")
    text = " ".join(row["differences"])
    for word in ("symbol: ", "description: ", "pin 1 name: 1 -> CANH"):
        assert word in text, text


def test_comment_splice_parameter_and_note(sheets) -> None:
    old = main_sheet()
    child(old, "J1UID", "Comment", "first")
    child(old, "SP1UID", "Method", "crimp")
    old.append({"RECORD": "209", "UniqueID": "NOTE", "Text": "a note"})
    new = copy.deepcopy(old)
    named(new, "Comment", "first")["Text"] = "second"
    named(new, "Method", "crimp")["Text"] = "solder"
    find(new, "NOTE")["Text"] = "another"
    result = compare(*sheets(old, new))
    assert rows(result, "wiring", "connectors")[0]["differences"] == [
        "comment: first -> second"
    ]
    assert rows(result, "wiring", "splices")[0]["differences"] == [
        "parameter Method: crimp -> solder"
    ]
    assert rows(result, "wiring", "notes")[0]["differences"] == [
        "text: a note -> another"
    ]


def test_a_wire_drawn_the_other_way_round(sheets) -> None:
    old = main_sheet()
    find(old, "W1UID").update(EndVertex1ConnectedObjectUniqueID="P1PIN1",
                              EndVertex2ConnectedObjectUniqueID="J1PIN1")
    new = copy.deepcopy(old)
    wire = find(new, "W1UID")
    wire.update(EndVertex1ConnectedObjectUniqueID="J1PIN1",
                EndVertex2ConnectedObjectUniqueID="P1PIN1", X1="580", X2="120")
    result = compare(*sheets(old, new))
    assert result["changed"] is False, result


def test_unnamed_ends_are_readable(sheets) -> None:
    old = main_sheet()
    named(old, "Designator", "SP1")["Text"] = ""
    find(old, "W3UID").update(EndVertex1ConnectedObjectUniqueID="P1PIN3",
                              EndVertex2ConnectedObjectUniqueID="SP1UID")
    new = copy.deepcopy(old)
    find(new, "W3UID")["EndVertex2ConnectedObjectUniqueID"] = "J1PIN3"
    result = compare(*sheets(old, new))
    text = json.dumps(result["wiring"]["changes"]["wires"])
    assert "splice at (4000, 3400)" in text and "SP1UID" not in text, text


def test_another_designator_is_not_paired_with_another_thing(sheets) -> None:
    new = new_ids(main_sheet())
    find(new, "J1UID_2")["DesignItemId"] = "OTHER-PART"
    pins = [r for r in new if r.get("RECORD") == "113" and r["UniqueID"].startswith("J1")]
    for n, pin in enumerate(pins):
        pin["Designator"] = f"Z{n}"
    result = compare(*sheets(main_sheet(), new))
    assert result["wiring"]["counts"]["connectors"] == {"added": 1, "removed": 1}


def test_lfs_pointer_and_temporary_folder(repository, monkeypatch, tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(harness_compare.tempfile, "tempdir", str(scratch))
    assert harness_compare.compare_files(str(repository.main), revision="HEAD")["success"]
    assert not list(scratch.iterdir())
    repository.main.write_bytes(b"version https://git-lfs.github.com/spec/v1\n")
    git(repository.folder, "commit", "-qam", "pointer")
    write_wirdoc(repository.main, main_sheet())
    with pytest.raises(harness_compare.CompareError, match="LFS"):
        harness_compare.compare_files(str(repository.main), revision="HEAD")


def test_half_a_broken_wire_with_new_ids(sheets) -> None:
    half = broken_wire()[0]
    result = compare(*sheets(half, new_ids(half)))
    assert result["changed"] is False, result
    other = copy.deepcopy(half)
    find(other, "BRP")["Text"] = "W9"
    result = compare(*sheets(half, other))
    text = json.dumps(result["wiring"]["changes"]["wires"])
    assert "wire break W1 -> " in text and "wire break W9" in text, text


def test_a_tap_joins_the_wire_it_sits_on() -> None:
    snapshot = harness_compare.harness_sync.layout_snapshot([{}, *layout_records()])
    snapshot["splices"]["SP1"].links["wire it sits on"] = ("wires", frozenset({"W1"}))
    groups = harness_compare._layout_groups(snapshot)
    assert {("J1", "1"), ("J1", "2"), ("J2", "1")} in groups


def test_a_wire_broken_before_and_in_one_piece_after(tmp_path: Path) -> None:
    first, second = broken_wire({"Gauge": "30 AWG"})
    whole = copy.deepcopy(first)
    other = copy.deepcopy(second)
    wire = find(whole, "WP")
    wire["EndVertex2ConnectedObjectUniqueID"] = "JPIN1"
    wire["X2"] = "580"
    other = [r if r.get("RECORD") not in ("107", "130") else {"RECORD": "0"} for r in other]
    old = project(tmp_path / "old", first, second)
    new = project(tmp_path / "new", whole, other)
    for a, b in ((old, new), (new, old)):
        result = compare(b, a)
        (row,) = rows(result, "wiring", "wire_segments")
        assert any("30 AWG" in t for t in row["differences"]), result


def test_a_moved_unnamed_connection_point(sheets) -> None:
    result = layout_change(sheets, lambda r: find(r, "CPX").update({"Location.X": "150"}))
    assert result["changed"] is False, result
    assert result["moved_only"] >= 1


def test_a_moved_parameter_text_of_a_connection_point(sheets) -> None:
    def layout(x: str, hidden: str = "F") -> list[dict]:
        records = layout_records()
        child(records, "CP1", "Zone", "A")
        records[-1].update({"Location.X": x, "IsHidden": hidden})
        return records

    result = compare(*sheets(layout("40"), layout("90"), ".LdrDoc"))
    assert (result["changed"], result["moved_only"]) == (False, 1), result
    hidden = compare(*sheets(layout("40", "T"), layout("90", "T"), ".LdrDoc"))
    assert hidden["moved_only"] == 0, hidden


def test_several_alike_graphics_with_new_ids(sheets) -> None:
    old = main_sheet()
    for n in (1, 2):
        old.append({"RECORD": "14", "UniqueID": f"FRAME{n}", "Location.X": str(n * 10),
                    "Corner.X": str(n * 10 + 5)})
    result = compare(*sheets(old, new_ids(old)))
    assert result["changed"] is False, result


def test_another_document_does_not_hide_an_unlisted_change(tmp_path: Path) -> None:
    for name, content, value in (("old", b"a", "1"), ("new", b"b", "2")):
        folder = tmp_path / name
        folder.mkdir()
        records = main_sheet()
        find(records, "SP1UID")["UnknownSetting"] = value
        write_wirdoc(folder / "A.WirDoc", records)
        (folder / "D.OutJob").write_bytes(content)
        write_prjhar(folder / "P.PrjHar", ["A.WirDoc", "D.OutJob"], {})
    result = compare(tmp_path / "new" / "P.PrjHar", tmp_path / "old" / "P.PrjHar")
    text = " ".join(result["not_compared"])
    assert "D.OutJob" in text and "UnknownSetting" in text, text


@pytest.mark.parametrize(
    "listed, reason",
    [("../outside.DbLib", "outside"), ("Ignored.OutJob", "not in that revision")],
)
def test_other_documents_a_revision_does_not_have(
    tmp_path: Path, listed: str, reason: str
) -> None:
    folder = tmp_path / "repo"
    folder.mkdir()
    write_wirdoc(folder / "A.WirDoc", main_sheet())
    (folder / listed).write_bytes(b"x")
    (folder / ".gitignore").write_text("Ignored.OutJob\n", encoding="utf-8")
    path = write_prjhar(folder / "P.PrjHar", ["A.WirDoc", listed], {})
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "first")
    result = harness_compare.compare_files(str(path), revision="HEAD")
    assert result["changed"] is None and "documents" not in result, result
    (line,) = result["not_compared"]
    assert reason in line and "differs" not in line, line


def test_changed_says_the_list_may_be_incomplete(sheets) -> None:
    new = main_sheet()
    find(new, "W1UID")["DesignItemId"] = "WIRE-20-BK"
    result = compare(*sheets(main_sheet(), new))
    assert result["note"] == harness_compare.INCOMPLETE_NOTE
    assert "note" not in compare(*sheets(main_sheet(), main_sheet()))


def test_paired_objects_that_stay_are_not_moved(sheets) -> None:
    new = new_ids(main_sheet())
    result = compare(*sheets(main_sheet(), new))
    assert result["moved_only"] == 0, result
    find(new, "J1UID_2")["Location.X"] = "700"
    assert compare(*sheets(main_sheet(), new))["moved_only"] == 1


# --- the pins a connection point holds -------------------------------------------


def held(path: Path, records: list[dict], points: dict) -> Path:
    """A layout drawing whose connection points hold pins: {point uid: {connector
    uid: [pin uids]}}, in the stream Altium stores them in."""

    def text(value: str) -> bytes:
        return bytes([len(value)]) + value.encode("latin-1")

    blob = struct.pack("<ii", 1, len(points))
    for point, objects in points.items():
        blob += text(point) + struct.pack("<i", len(objects))
        for uid, pins in objects.items():
            blob += text(uid) + struct.pack("<i", len(pins)) + b"".join(map(text, pins))
    write_wirdoc(path, records)
    root = pythoncom.StgOpenStorage(str(path), None, sc.STGM_READWRITE | sc.STGM_SHARE_EXCLUSIVE)
    stream = root.CreateStream("HarnessConnectionPointConnector", CREATE, 0, 0)
    stream.Write(zlib.compress(blob))
    stream = None
    root.Commit(0)
    root = None
    return path


def two_points() -> list[dict]:
    records = layout_records()
    records.append({"RECORD": "110", "UniqueID": "CP2", "Location.X": "200"})
    child(records, "CP2", "Designator", "CP2")
    return records


BOTH = {"CP1": {"LJ1": ["LJ1a", "LJ1b"]}, "CP2": {"LJ1": []}}


def compare_held(tmp_path: Path, old: dict, new: dict, records: list | None = None) -> dict:
    return compare(
        held(tmp_path / "New.LdrDoc", records or two_points(), new),
        held(tmp_path / "Old.LdrDoc", two_points(), old),
    )


def test_pins_moved_to_another_connection_point(tmp_path: Path) -> None:
    moved = {"CP1": {"LJ1": ["LJ1a"]}, "CP2": {"LJ1": ["LJ1b"]}}
    result = compare_held(tmp_path, BOTH, moved)
    assert result["changed"] is True, result
    found = {r["designator"]: r["differences"] for r in rows(result, "layout", "connection_points")}
    assert found == {"CP1": ["J1 pins: 1, 2 -> 1"], "CP2": ["J1 pins: (none) -> 2"]}


def test_pin_order_and_dead_pins_are_no_change(tmp_path: Path) -> None:
    other = {"CP1": {"LJ1": ["GONE", "LJ1b", "LJ1a"]}, "CP2": {"LJ1": ["GONE2"]}}
    result = compare_held(tmp_path, BOTH, other)
    assert result["changed"] is False, result


def test_held_pins_of_a_copy_and_a_renamed_connector(tmp_path: Path) -> None:
    copied = {"CP1_2": {"LJ1_2": ["LJ1a_2", "LJ1b_2"]}, "CP2_2": {"LJ1_2": []}}
    result = compare_held(tmp_path, BOTH, copied, new_ids(two_points()))
    assert result["changed"] is False, result
    renamed = two_points()
    named(renamed, "Designator", "J1")["Text"] = "J7"
    result = compare_held(tmp_path, BOTH, BOTH, renamed)
    assert "pins" not in json.dumps(result["layout"]["changes"].get("connection_points", []))
