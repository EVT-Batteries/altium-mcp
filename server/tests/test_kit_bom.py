"""kit_bom (kit BOM of a multi-board system) and the get_kit_bom tool, on
synthetic files written at test time: .MbsDoc, .PrjMbd, harness projects with
real compound documents, and a CSV-backed .DbLib with column names of its own.
"""

import asyncio
import csv
import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import harness_fixture as fx  # noqa: E402
import kit_bom  # noqa: E402
import main  # noqa: E402, F401  (before the tool module: it registers it)
import multiboard_tools  # noqa: E402
from harness_parser import parse_wirdoc_records  # noqa: E402

MM = 10000 / 0.0254  # internal units per mm

LIBRARY = """Item No,Maker,Maker No,Text,Component Type
CONN-4P,Acme,AC-4P,Plug 4 way,Standard
CONN-4S,Acme,AC-4S,Socket 4 way,Standard
TERM-A,Acme,,Pin contact,Standard
TERM-B,Acme,AC-TB,Socket contact,Standard
WIRE-22-BK,Wireco,W22,"Wire, black",Standard
HDR-X,Acme,AC-HX,Header on the unit,Standard (No BOM)
HDR-Y,Acme,AC-HY,Second header on the unit,Standard (No BOM)
SENSOR-1,Sensco,S-1,Pressure sensor,Standard
CTRL-1,Ctrlco,C-1,Controller,Standard
"""
NAMES = {"part_number": "Item No", "manufacturer": "Maker", "manufacturer_part_number": "Maker No",
         "description": "Text"}


class System:
    """A multi-board project in a folder; blocks and connections are added,
    then write() puts the files down."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.ids = iter(range(1, 100000))
        self.doc = {"modules": [], "virtualModules": [], "placeableComponents": [], "connections": []}
        self.children: list[str] = []

    def _component(self, part, pins=1):
        return {
            "id": next(self.ids), "designator": "", "comment": "=PartNumber",
            "pins": [{"id": next(self.ids), "number": str(n + 1), "name": "S"} for n in range(pins)],
            "parameters": [{"name": "DesignItemId", "value": part},
                           {"name": "SourceLibraryName", "value": "my.DbLib"}],
        }

    def device(self, designator, *parts, title="", parameters=None, key="virtualModules", entries_each=1):
        comps = [self._component(p, entries_each) for p in parts]
        entries, links = [], []
        for comp in comps:
            for pin in comp["pins"]:
                entry = {"id": next(self.ids), "calculatedDesignator": f"J{len(entries) + 1}"}
                if entries_each == 1:
                    entry["linkedComponent"] = comp["id"]
                entries.append(entry)
                links.append({"key": pin["id"], "value": entry["id"]})
        self.doc[key].append({
            "id": next(self.ids), "designator": designator, "title": title, "components": comps,
            "entries": entries, "entryPinMap": {"map": links},
            "parameters": [{"name": k, "value": v} for k, v in (parameters or {}).items()],
        })

    def module(self, designator, project, **source):
        self.doc["modules"].append({"id": next(self.ids), "designator": designator, "entries": [],
                                    "source": {"sourceProject": project, **source}})

    def connection(self, designator, kind="Harness", **more):
        self.doc["connections"].append({"$type": f"__logical{kind}Connection", "id": next(self.ids),
                                        "designator": designator, **more})

    def harness(self, name, parameters=None, sheets=None, layouts=()):
        folder = self.folder / name
        folder.mkdir()
        docs = []
        for n, records in enumerate([fx.main_sheet()] if sheets is None else sheets, 1):
            docs.append(fx.write_wirdoc(folder / f"S{n}.WirDoc", records).name)
        for n, records in enumerate(layouts, 1):
            docs.append(fx.write_wirdoc(folder / f"L{n}.LdrDoc", records).name)
        fx.write_prjhar(folder / f"{name}.PrjHar", docs, parameters or {})
        self.children.append(f"{name}\\{name}.PrjHar")
        return folder

    def pcb(self, name, parameters=None, suffix="PrjPcb"):
        fx.write_prjhar(self.folder / f"{name}.{suffix}", [], parameters or {})
        self.children.append(f"{name}.{suffix}")

    def library(self, text=LIBRARY):
        (self.folder / "parts.csv").write_text(text, encoding="utf-8")
        (self.folder / "my.DbLib").write_text(
            "[DatabaseLinks]\nConnectionString=Driver={Microsoft Access Text Driver (*.txt, *.csv)};"
            "Dbq=Z:\\missing\\\n[Table1]\nTableName=parts.csv\nEnabled=True\nKey=Item No\n",
            encoding="utf-8")

    def write(self):
        with zipfile.ZipFile(self.folder / "Sys.MbsDoc", "w") as z:
            z.writestr("logical.json", json.dumps(self.doc))
        self.prj = fx.write_prjhar(self.folder / "Sys.PrjMbd", ["Sys.MbsDoc", *self.children], {})
        return self.prj

    def bom(self, **options):
        return kit_bom.build_kit_bom(self.write(), **options)


@pytest.fixture
def system(tmp_path, monkeypatch):
    # No library of the machine: the search walks up from the temporary folder
    monkeypatch.delenv("ALTIUM_DBLIB_PATH", raising=False)
    find = kit_bom.review_multiboard.__globals__["find_dblib"]
    monkeypatch.setattr("multiboard.find_dblib",
                        lambda p: find(p) if (Path(p) / "my.DbLib").exists() else None)
    return System(tmp_path)


def line(bom, **wanted):
    (found,) = [x for x in bom["lines"] if all(x.get(k) == v for k, v in wanted.items())]
    return found


def kinds(bom):
    return {(i["type"], i["where"]) for i in bom["issues"]}


def part(harness, number, role=None):
    (found,) = [p for p in harness["parts"] if p["part_number"] == number and (not role or role in p["roles"])]
    return found


def layout(wires, extra=()):
    """Layout drawing records: wires {designator: mm} with a user length."""
    records = [{"RECORD": "115", "Name": w, "UniqueID": f"L{w}", "LengthType": "1",
                "UserLength": str(round(mm * MM))} for w, mm in wires.items()]
    return records + list(extra)


ALL_WIRES = {"W1": 100, "W2": 150, "W3": 50, "W4": 60, "W5": 70}


# --- readers ---------------------------------------------------------------


@pytest.mark.parametrize("keys, kind", [
    ({}, "standard"),
    ({"ComponentKind": "1"}, "mechanical"),
    ({"ComponentKind": "0", "ComponentKindVersion2": "5"}, "standard_no_bom"),
    ({"ComponentKind": "0", "ComponentKindVersion2": "0", "ComponentKindVersion3": "6"}, "jumper"),
])
def test_component_type_of_a_connector_as_altium_stores_it(keys, kind):
    records = [{}, {"RECORD": "106", "UniqueID": "U", "DesignItemId": "CONN-4P", **keys}]
    (conn,) = parse_wirdoc_records(records, "A.WirDoc")["connectors"]
    assert (conn["component_kind"], conn["design_item_id"]) == (kind, "CONN-4P")


# --- devices ---------------------------------------------------------------


def test_devices_are_counted_by_part_number_and_keep_their_designators(system):
    system.library()
    system.device("MOD_10", "SENSOR-1", title="Rear")
    system.device("MOD_2", "SENSOR-1", title="Front")
    bom = system.bom(field_names=NAMES)
    x = line(bom, kind="device")
    assert (x["part_number"], x["quantity"], x["designators"]) == ("SENSOR-1", 2, ["MOD_2", "MOD_10"])
    assert (x["manufacturer"], x["manufacturer_part_number"], x["description"]) == (
        "Sensco", "S-1", "Pressure sensor")
    assert x["titles"] == {"MOD_2": "Front", "MOD_10": "Rear"}
    # only the drawing's link says so: visible
    assert x["part_number_source"] == "linked_component"
    assert ("part_number_from_linked_component", "MOD_2, MOD_10") in kinds(bom)
    assert bom["library_columns"]["manufacturer"] == ["Maker"]


def test_connectors_on_a_device_are_no_lines_and_not_its_part_number(system):
    system.library()
    system.device("MOD_1", "HDR-X", "HDR-Y")
    system.device("MOD_2", "HDR-X", "HDR-Y")
    bom = system.bom(field_names=NAMES)
    assert [(x["part_number"], x["quantity"], x["designators"]) for x in bom["lines"]] == [
        (None, 1, ["MOD_1"]), (None, 1, ["MOD_2"])]
    assert bom["lines"][0]["same_linked_parts_as"] == ["MOD_2"]
    assert [p["part_number"] for p in bom["lines"][0]["linked_parts"]] == ["HDR-X", "HDR-Y"]
    assert bom["lines"][0]["linked_parts"][0]["no_bom_type"] == "Standard (No BOM)"
    assert {("device_without_part_number", "MOD_1"), ("device_without_part_number", "MOD_2")} <= kinds(bom)


@pytest.mark.parametrize("part_number, library, reason", [
    ("NOT-THERE", LIBRARY, "not in the library"),
    ("SENSOR-1", LIBRARY.replace("Component Type", "Kind of thing"), "no component type"),
])
def test_a_linked_part_of_unknown_type_is_not_the_device(system, part_number, library, reason):
    system.library(library)
    system.device("MOD_1", part_number)
    x = line(system.bom(field_names=NAMES), kind="device")
    assert x["part_number"] is None and reason in " ".join(x["notes"])


def test_the_one_linked_part_that_belongs_in_a_bom_is_the_device(system):
    system.library()
    system.device("MOD_1", "HDR-X", "CTRL-1")
    assert line(system.bom(field_names=NAMES), kind="device")["part_number"] == "CTRL-1"


def test_several_possible_parts_or_none_leave_the_device_unnamed(system):
    system.library()
    system.device("MOD_1", "SENSOR-1", "SENSOR-1")
    system.device("MOD_2")
    bom = system.bom(field_names=NAMES)
    assert [x["part_number"] for x in bom["lines"]] == [None, None]
    assert "links 2 components" in " ".join(bom["lines"][0]["notes"])
    assert "links no library component" in " ".join(bom["lines"][1]["notes"])


def test_a_component_with_several_entries_is_one_device(system):
    """A symbol with grouped pin names gives one component several entries."""
    system.library()
    system.device("SW_1", "SENSOR-1", key="placeableComponents", entries_each=3)
    x = line(system.bom(field_names=NAMES), kind="device")
    assert (x["part_number"], x["quantity"]) == ("SENSOR-1", 1)
    assert x["linked_parts"][0]["entries"] == ["SW_1.J1", "SW_1.J2", "SW_1.J3"]


def test_block_parameter_then_device_map_name_the_device(system):
    system.library()
    system.device("MOD_1", "HDR-X", parameters={"Item No": "CTRL-1"})
    system.device("MOD_2", "HDR-X")
    bom = system.bom(field_names=NAMES)
    assert line(bom, designators=["MOD_1"])["part_number_source"] == "block parameter Item No"
    bom = system.bom(field_names=NAMES, device_map={"MOD_2": "CTRL-1"})
    assert line(bom, part_number="CTRL-1")["quantity"] == 2
    bom = system.bom(field_names=NAMES, device_map={"MOD_1": "OTHER"})
    assert line(bom, designators=["MOD_1"])["part_number"] == "OTHER"
    assert ("part_not_in_library", "MOD_1") in kinds(bom)


def test_one_device_drawn_in_two_blocks_is_not_counted_twice(system):
    system.library()
    system.device("MOD_1", "HDR-X")
    system.device("MOD_2", "HDR-Y")
    both = {"MOD_1": "CTRL-1", "MOD_2": "CTRL-1"}
    bom = system.bom(field_names=NAMES, device_map=both)
    x = line(bom, part_number="CTRL-1")
    assert x["quantity"] is None and "MOD_1, MOD_2 link different components" in x["quantity_reason"]
    bom = system.bom(field_names=NAMES, device_map={"MOD_1": "CTRL-1", "MOD_2": {"same_as": "MOD_1"}})
    x = line(bom, part_number="CTRL-1")
    assert (x["quantity"], x["designators"]) == (1, ["MOD_1", "MOD_2"])
    separate = {"MOD_1": "CTRL-1", "MOD_2": {"part_number": "CTRL-1", "separate": True}}
    assert line(system.bom(field_names=NAMES, device_map=separate), part_number="CTRL-1")["quantity"] == 2


def test_two_blocks_with_one_designator_have_no_known_quantity(system):
    system.library()
    system.device("MOD_1", "SENSOR-1")
    system.device("MOD_1", "SENSOR-1")
    bom = system.bom(field_names=NAMES, device_map={"MOD_1": "SENSOR-1"})
    x = line(bom, kind="device")
    assert x["quantity"] is None and "2 blocks are designated MOD_1" in x["quantity_reason"]
    assert ("device_quantity_unknown", "MOD_1") in kinds(bom)


@pytest.mark.parametrize("bad", [
    {"MOD_9": "X"}, {"MOD_1": {"same_as": "MOD_9"}}, {"MOD_1": {"same_as": "MOD_1"}}, {"MOD_1": {"pn": "X"}},
    {"MOD_1": "X", "MOD_2": {"part_number": "Y", "same_as": "MOD_1"}},
])
def test_wrong_device_map_is_refused(system, bad):
    system.device("MOD_1", "A")
    system.device("MOD_2", "A")
    with pytest.raises(ValueError, match="device_map"):
        system.bom(device_map=bad)


# --- projects --------------------------------------------------------------


def test_boards_by_project_and_child_projects_nobody_uses(system):
    system.pcb("Board", {"PART_NUMBER": "PCB-1", "Project_Title": "Main board", "Revision": "C"})
    system.pcb("Spare")
    system.pcb("Inner", suffix="PrjMbd")
    system.children.append("Gone.PrjPcb")
    system.children.append("Logic.PrjFpg")
    system.module("M1", "Board.PrjPcb")
    system.module("M2", "Board.PrjPcb")
    system.module("M3", "Board.PrjPcb", boardFileName="Other.PcbDoc")
    system.module("M4", "Inner.PrjMbd")
    bom = system.bom()
    two = line(bom, designators=["M1", "M2"])
    assert (two["part_number"], two["title"], two["revision"], two["quantity"]) == (
        "PCB-1", "Main board", "C", 2)
    assert two["part_number_source"] == "project parameter PART_NUMBER"
    assert line(bom, designators=["M3"])["quantity"] == 1
    spare = line(bom, name="Spare")
    assert spare["quantity"] is None and "no module" in spare["quantity_reason"]
    assert line(bom, name="Inner", kind="multiboard")["quantity"] == 1
    assert {("project_not_used", "Spare"), ("missing_project_file", "Gone"),
            ("nested_multiboard", "Inner"), ("other_child_project", "Logic.PrjFpg"),
            ("project_without_part_number", "Spare")} <= kinds(bom)


def test_harness_quantity_is_the_number_of_its_connections(system):
    system.harness("HA", {"PartNumber": "HAR-1", "PROJECT_TITLE": "Sense", "PROJECT_REVISION": "B"})
    system.harness("HB", {"PartNumber": ""})
    for name in ("H_2", "H_10", "H_3"):
        system.connection(name)
    bom = system.bom(harness_map={"H_2": "HA", "H_10": "HA"})
    a = line(bom, name="HA")
    assert (a["part_number"], a["title"], a["revision"], a["quantity"], a["connections"]) == (
        "HAR-1", "Sense", "B", 2, ["H_2", "H_10"])
    b = line(bom, name="HB")
    assert b["quantity"] is None and "no harness connection" in b["quantity_reason"]
    assert "PartNumber is empty" in " ".join(b["notes"])
    loose = line(bom, connections=["H_3"])
    assert (loose["name"], loose["quantity"]) == (None, 1)
    assert {("harness_without_project", "H_3"), ("harness_quantity_unknown", "HB"),
            ("project_without_part_number", "HB"), ("project_parameter_missing", "HB")} <= kinds(bom)
    assert "parts" not in a


def test_an_ambiguous_connection_makes_its_candidates_unknown(system):
    """Both harnesses have the connector the device needs."""
    system.library()
    system.harness("HA")
    system.harness("HB")
    system.device("MOD_1", "CONN-4P")
    entry = system.doc["virtualModules"][0]["entries"][0]["id"]
    system.connection("H_1", entries=[{"id": 90001, "definedDesignator": "E1"}],
                      entriesConnections=[{"entry1": entry, "entry2": 90001}])
    system.connection("H_2")
    bom = system.bom(field_names=NAMES, harness_map={"H_2": "HA"}, include_parts=True)
    a = line(bom, name="HA")
    assert a["quantity"] is None and a["quantity_reason"] == "H_1 may be this project or another"
    assert line(bom, connections=["H_1"])["candidates"] == ["HA", "HB"]
    plug = part(a, "CONN-4P")
    assert (plug["quantity_per_harness"], plug["quantity_total"]) == (1, None)
    assert "H_1 may be" in plug["quantity_reason"]


def connect(system, name, *blocks, **more):
    """A harness connection that mates the first entry of each block."""
    entries, links = [], []
    for n, b in enumerate(blocks, 1):
        block = next(d for d in system.doc["virtualModules"] if d["designator"] == b)
        entries.append({"id": next(system.ids), "definedDesignator": f"E{n}"})
        links.append({"entry1": block["entries"][0]["id"], "entry2": entries[-1]["id"]})
    system.connection(name, entries=entries, entriesConnections=links, **more)


def pair(system, name, first="CONN-4P", second="CONN-4S", **more):
    """Two devices and the harness connection between them."""
    system.device(f"{name}_A", first)
    system.device(f"{name}_B", second)
    connect(system, name, f"{name}_A", f"{name}_B", **more)


def test_a_match_by_part_numbers_that_fits_in_part_is_not_counted(system):
    system.library()
    system.harness("HA")
    pair(system, "H_1")
    bom = system.bom(field_names=NAMES)
    assert line(bom, name="HA")["quantity"] == 1  # a full match counts
    pair(system, "H_2", second="SENSOR-1")
    bom = system.bom(field_names=NAMES, include_parts=True)
    a = line(bom, name="HA")
    assert a["quantity"] is None and a["connections"] == ["H_1", "H_2"]
    assert "H_2" in a["quantity_reason"] and "SENSOR-1" in a["quantity_reason"]
    assert "H_1" not in a["quantity_reason"]
    assert part(a, "CONN-4P")["quantity_total"] is None
    assert ("no_harness_connector", "H_2.E2") in kinds(bom)
    # the caller settles it; the misfit stays an issue
    bom = system.bom(field_names=NAMES, harness_map={"H_2": "HA"})
    assert line(bom, name="HA")["quantity"] == 2
    assert ("no_harness_connector", "H_2.E2") in kinds(bom)


def test_an_entry_that_carries_another_connector_makes_the_match_doubtful(system):
    system.library()
    system.harness("HA")
    pair(system, "H_1")
    comp = system._component("OTHER", 1) | {"designator": "P1"}
    con = system.doc["connections"][0]
    con["components"] = [comp]
    con["entryPinMap"] = {"map": [{"key": comp["pins"][0]["id"], "value": con["entries"][0]["id"]}]}
    bom = system.bom(field_names=NAMES)
    assert line(bom, name="HA")["quantity"] is None
    assert ("entry_part_mismatch", "H_1.E1") in kinds(bom)


def test_identical_connectors_are_an_issue_but_no_doubt_about_the_project(system):
    system.library()
    s = fx._Sheet()
    for n in (1, 2):
        s.connector(f"P{n}", "CONN-4P", "REF", 100, 200 * n, f"U{n}", "", {"PartNumber": "CONN-4P"})
    system.harness("HA", sheets=[s.records])
    pair(system, "H_1", second="CONN-4P")
    bom = system.bom(field_names=NAMES)
    assert line(bom, name="HA")["quantity"] == 1
    (found, _) = [i for i in bom["issues"] if i["type"] == "ambiguous_harness_connector"]
    assert "entry_map" not in found["detail"]  # an argument this tool does not have


def test_one_harness_may_be_drawn_as_two_connections(system):
    system.library()
    system.harness("HA")
    system.device("A", "CONN-4P")
    system.device("B", "CONN-4S")
    connect(system, "H_1", "A")
    connect(system, "H_2", "B")
    a = line(system.bom(field_names=NAMES), name="HA")
    assert a["quantity"] is None and "H_1 and H_2 fit together on one harness" in a["quantity_reason"]
    # the caller settles it: each connection is a harness, or there is one
    bom = system.bom(field_names=NAMES, harness_map={"H_1": "HA", "H_2": "HA"})
    assert line(bom, name="HA")["quantity"] == 2
    bom = system.bom(field_names=NAMES, project_quantities={"HA": 1})
    assert line(bom, name="HA")["quantity"] == 1
    assert ("quantity_contradicts_schematic", "HA") not in kinds(bom)


def equal_plugs(system, name, count):
    """A harness with that many equal connectors."""
    s = fx._Sheet()
    for n in range(1, count + 1):
        s.connector(f"P{n}", "CONN-4P", "REF", 100, 200 * n, f"U{n}", "", {"PartNumber": "CONN-4P"})
    system.harness(name, sheets=[s.records])


@pytest.mark.parametrize("plugs, first, second, quantity", [
    (2, 1, 1, None),  # one harness may take both
    (3, 2, 1, None),
    (3, 2, 2, 2),     # four ends do not fit on three connectors
    (2, 2, 2, 2),     # each connection needs the whole harness
    (1, 1, 1, 2),
])
def test_connections_that_fit_on_one_harness_are_not_certainly_two(system, plugs, first, second, quantity):
    system.library()
    equal_plugs(system, "HA", plugs)
    for name, ends in (("H_1", first), ("H_2", second)):
        blocks = [f"{name}_{n}" for n in range(ends)]
        for b in blocks:
            system.device(b, "CONN-4P")
        connect(system, name, *blocks)
    a = line(system.bom(field_names=NAMES), name="HA")
    assert a["quantity"] == quantity
    assert ("fit together on one harness" in a.get("quantity_reason", "")) is (quantity is None)
    # fewer than the schematic can mean is a contradiction
    bom = system.bom(field_names=NAMES, project_quantities={"HA": 1})
    assert (("quantity_contradicts_schematic", "HA") in kinds(bom)) is (quantity == 2)


@pytest.mark.parametrize("given, loose", [(1, 1), (2, None)])
def test_a_given_number_above_the_connected_ones_may_hold_a_loose_connection(system, given, loose):
    system.library()
    system.harness("HA")
    pair(system, "H_1")
    system.connection("H_2")  # fits nothing
    system.connection("H_3", source={"sourceProject": "Far\\Far.PrjHar"})
    bom = system.bom(field_names=NAMES, project_quantities={"HA": given})
    assert line(bom, name="HA")["quantity"] == given
    x = line(bom, connections=["H_2"])
    assert x["quantity"] == loose and ("given for HA" in x.get("quantity_reason", "")) is (loose is None)
    # the schematic says that this one is another project
    assert line(bom, connections=["H_3"])["quantity"] == 1


def test_a_link_is_compared_without_case(system):
    system.library()
    system.harness("HA")
    pair(system, "H_1", source={"sourceProject": "HA\\ha.PRJHAR"})
    bom = system.bom(field_names=NAMES)
    a = line(bom, name="HA")
    assert (a["quantity"], a["matched_by"]) == (1, {"H_1": "linked_project"})
    assert not {"harness_without_project", "harness_link_mismatch"} & {i["type"] for i in bom["issues"]}


@pytest.mark.parametrize("include_parts", [False, True])
def test_a_missing_wiring_diagram_makes_no_match_certain(system, include_parts):
    """HA and HB are alike; HA's sheet is gone, so HB is the only one that fits."""
    system.library()
    folder = system.harness("HA")
    system.harness("HB")
    pair(system, "H_1")
    (folder / "S1.WirDoc").unlink()
    bom = system.bom(field_names=NAMES, include_parts=include_parts)
    a, b = line(bom, name="HA"), line(bom, name="HB")
    assert a["quantity"] is None and b["quantity"] is None
    assert "HA" in b["quantity_reason"] and "S1.WirDoc" in b["quantity_reason"]
    assert [i["where"] for i in bom["issues"] if i["type"] == "missing_document"] == ["HA"]
    bom = system.bom(field_names=NAMES, harness_map={"H_1": "HB"})
    assert line(bom, name="HB")["quantity"] == 1
    # nor is an unmatched connection certainly not HA
    system.connection("H_2")
    bom = system.bom(field_names=NAMES, harness_map={"H_1": "HA"})
    assert line(bom, name="HA")["quantity"] is None
    assert line(bom, connections=["H_2"])["candidates"] == ["HA"]


@pytest.mark.parametrize("include_parts", [False, True])
def test_a_damaged_wiring_diagram_is_named_and_never_passed_over(system, include_parts):
    system.library()
    folder = system.harness("HA")
    system.harness("HB")
    (folder / "S1.WirDoc").write_bytes(b"damaged" * 200)
    system.connection("H_1")
    bom = system.bom(include_parts=include_parts)
    assert "S1.WirDoc of HA could not be read" in line(bom, name="HA")["quantity_reason"]
    assert line(bom, connections=["H_1"])["candidates"] == ["HA"]
    assert [i["where"] for i in bom["issues"] if i["type"] == "unreadable_document"] == ["HA"]
    # part numbers to compare with it: the review itself refuses, naming the file
    pair(system, "H_2")
    with pytest.raises(ValueError, match="S1.WirDoc"):
        system.bom(field_names=NAMES, include_parts=include_parts)


def test_the_link_in_the_schematic_beats_the_part_numbers(system):
    system.library()
    system.harness("HA")
    system.harness("HB", sheets=[fx.branch_sheet()])
    pair(system, "H_1", source={"sourceProject": "HB\\HB.PrjHar"})
    bom = system.bom(field_names=NAMES)
    b = line(bom, name="HB")
    assert (b["quantity"], b["matched_by"]) == (1, {"H_1": "linked_project"})
    assert line(bom, name="HA")["quantity"] is None
    assert {("harness_link_mismatch", "H_1"), ("no_harness_connector", "H_1.E1")} <= kinds(bom)
    bom = system.bom(field_names=NAMES, harness_map={"H_1": "HA"})
    assert line(bom, name="HA")["quantity"] == 1
    assert ("harness_link_mismatch", "H_1") in kinds(bom)


def test_a_link_to_a_project_that_is_no_child_is_not_replaced_by_a_guess(system):
    system.library()
    system.harness("HA")
    pair(system, "H_1", source={"sourceProject": "Far\\Far.PrjHar"})
    bom = system.bom(field_names=NAMES)
    assert line(bom, name="HA")["quantity"] is None
    assert "Far" in " ".join(line(bom, connections=["H_1"])["notes"])


def test_unknown_names_in_harness_map_are_refused(system):
    system.harness("HA")
    system.connection("H_1")
    system.connection("C_1", "Cable")
    for name in ("H_9", "C_1"):
        with pytest.raises(ValueError, match=f"harness_map: {name}"):
            system.bom(harness_map={name: "HA"})


def test_the_caller_completes_the_kit_with_project_quantities(system):
    system.harness("HA", layouts=[layout(ALL_WIRES)])
    system.pcb("Board")
    bom = system.bom(include_parts=True)
    reason = line(bom, name="HA")["quantity_reason"]
    assert "draw a harness connection" in reason and "project_quantities" in reason
    bom = system.bom(include_parts=True, project_quantities={"HA": 3, "Board": 2})
    a = line(bom, name="HA")
    assert (a["quantity"], a["quantity_source"], part(a, "TERM-B")["quantity_total"]) == (3, "caller", 12)
    assert "given by the caller" in " ".join(a["notes"]) and "quantity_reason" not in a
    assert line(bom, name="Board")["quantity"] == 2
    assert bom["summary"]["quantity_unknown"] == 0
    assert "quantity_contradicts_schematic" not in {i["type"] for i in bom["issues"]}
    row = next(csv.DictReader(kit_bom.csv_text(bom)[0].splitlines()))
    assert row["Quantity"] == "3" and "given by the caller" in row["Notes"]


@pytest.mark.parametrize("given, fits", [(0, False), (1, True), (2, False)])
def test_a_given_quantity_against_the_schematic_is_an_issue(system, given, fits):
    system.harness("HA")
    system.connection("H_1")
    system.pcb("Board")
    system.module("M1", "Board.PrjPcb")
    bom = system.bom(harness_map={"H_1": "HA"}, project_quantities={"HA": given, "Board": given})
    assert [line(bom, name=n)["quantity"] for n in ("HA", "Board")] == [given, given]
    found = {i["where"] for i in bom["issues"] if i["type"] == "quantity_contradicts_schematic"}
    assert found == (set() if fits else {"HA", "Board"})


def test_a_given_quantity_within_what_the_schematic_allows_is_no_contradiction(system):
    system.library()
    system.harness("HA")
    pair(system, "H_1")
    pair(system, "H_2", second="SENSOR-1")
    for given, fits in ((1, True), (2, True), (3, False), (0, False)):
        bom = system.bom(field_names=NAMES, project_quantities={"HA": given})
        assert (("quantity_contradicts_schematic", "HA") not in kinds(bom)) is fits, given


def test_an_open_connection_is_not_counted_beside_a_given_quantity(system):
    system.library()
    system.harness("HA")
    system.harness("HB")
    pair(system, "H_1")
    bom = system.bom(field_names=NAMES, project_quantities={"HA": 1, "HB": 0})
    x = line(bom, connections=["H_1"])
    assert x["quantity"] is None and "given for HA, HB" in x["quantity_reason"]


@pytest.mark.parametrize("bad", [{"HX": 1}, {"HA": -1}, {"HA": 1.5}, {"HA": True}, {"HA": "2"}])
def test_wrong_project_quantities_are_refused(system, bad):
    system.harness("HA")
    with pytest.raises(ValueError, match="project_quantities"):
        system.bom(project_quantities=bad)


def test_missing_harness_project_is_a_line(system):
    system.children.append("Gone\\Gone.PrjHar")
    system.connection("H_1")
    bom = system.bom(harness_map={"H_1": "Gone"}, include_parts=True)
    assert line(bom, name="Gone")["quantity"] == 1
    assert ("missing_project_file", "Gone") in kinds(bom)


def test_cables_and_wires_between_blocks(system):
    system.connection("C_1", "Cable")
    system.connection("W_1", "Wire")
    bom = system.bom()
    assert [(x["kind"], x["connections"], x["quantity"]) for x in bom["lines"]] == [("cable", ["C_1"], 1)]
    assert {("cable_without_part_number", "C_1"), ("connection_not_counted", "W_1")} <= kinds(bom)


def test_equal_cables_are_counted_by_part_number(system):
    for name, number in (("C_10", "CBL-1"), ("C_2", "CBL-1"), ("C_3", ""), ("C_4", "")):
        system.connection(name, "Cable", parameters=[{"name": "PartNumber", "value": number}])
    assert [(x["part_number"], x["connections"], x["quantity"]) for x in system.bom()["lines"]] == [
        ("CBL-1", ["C_2", "C_10"], 2), (None, ["C_3"], 1), (None, ["C_4"], 1)]


# --- parts of a harness ----------------------------------------------------


def parts_of(system, count=1, field_names=None, **harness):
    system.harness("HA", **harness)
    for n in range(count):
        system.connection(f"H_{n + 1}")
    bom = system.bom(field_names=field_names, include_parts=True,
                     harness_map={f"H_{n + 1}": "HA" for n in range(count)})
    return bom, line(bom, name="HA")


def test_harness_parts_per_harness_and_in_total(system):
    system.library()
    bom, x = parts_of(system, 2, NAMES, layouts=[layout(ALL_WIRES)])
    crimp = part(x, "TERM-B")
    assert (crimp["quantity_per_harness"], crimp["quantity_total"], crimp["roles"]) == (4, 8, ["crimp"])
    assert crimp["designators"] == ["J1.1", "J1.2", "J1.3", "J1.4"]
    assert crimp["manufacturer_part_number"] == "AC-TB"
    wire = part(x, "WIRE-22-BK")
    assert (wire["quantity_per_harness"], wire["quantity_total"]) == (2, 4)
    assert (wire["length_mm_per_harness"], wire["length_mm_total"]) == (250.0, 500.0)
    assert part(x, "BOOT-4P")["in_library"] is False
    assert ("part_not_in_library", "HA") in kinds(bom)
    assert any(i["type"] == "no_manufacturer_part_number" and i["detail"].startswith("TERM-A:")
               for i in bom["issues"])


def test_a_missing_length_is_named_and_no_sum_is_given(system):
    lengths = {k: v for k, v in ALL_WIRES.items() if k != "W2"} | {"W4": 0}
    bom, x = parts_of(system, layouts=[layout(lengths)])
    wire = part(x, "WIRE-22-BK")
    assert (wire["quantity_per_harness"], wire["length_mm_per_harness"], wire["length_mm_total"]) == (2, None, None)
    assert wire["length_missing"] == {"W2": "not in the layout drawing"}
    assert wire["length_mm_known"] == 100.0
    assert "is 0" in part(x, "WIRE-18-RD")["length_missing"]["W4"]
    assert ("length_missing", "HA") in kinds(bom)


def test_no_layout_drawing(system):
    bom, x = parts_of(system)
    assert set(part(x, "WIRE-22-BK")["length_missing"].values()) == {"no layout drawing"}
    assert ("no_layout_drawing", "HA") in kinds(bom)


def test_missing_wiring_diagram_makes_part_quantities_unknown(system):
    folder = system.harness("HA", sheets=[fx.main_sheet(), fx.branch_sheet()])
    (folder / "S2.WirDoc").unlink()
    system.connection("H_1")
    bom = system.bom(harness_map={"H_1": "HA"}, include_parts=True)
    plug = part(line(bom, name="HA"), "CONN-4P")
    assert (plug["quantity_per_harness"], plug["quantity_total"], plug["quantity_found"]) == (None, None, 1)
    assert ("missing_document", "HA") in kinds(bom)


def test_layout_parts_and_component_types(system):
    extra = [
        {"RECORD": "128", "UniqueID": "C1", "DesignItemId": "SLEEVE", "PhysicalLength": str(round(80 * MM))},
        {"RECORD": "128", "UniqueID": "C2", "DesignItemId": "SLEEVE", "PhysicalLength": str(round(20 * MM))},
        {"RECORD": "128", "UniqueID": "C3", "DesignItemId": "DRAWN", "ComponentKind": "5"},
        {"RECORD": "109", "UniqueID": "L1", "Text": "note"},
        {"RECORD": "109", "UniqueID": "L2", "DesignItemId": "LABEL-1"},
    ]
    bom, x = parts_of(system, 2, layouts=[layout(ALL_WIRES, extra)])
    sleeve = part(x, "SLEEVE")
    assert (sleeve["quantity_per_harness"], sleeve["length_mm_per_harness"], sleeve["length_mm_total"]) == (2, 100.0, 200.0)
    assert part(x, "LABEL-1")["quantity_total"] == 2
    assert {(o["role"], o["part_number"], o["reason"]) for o in x["parts_left_out"]} == {
        ("covering", "DRAWN", "component type standard_no_bom"),
        ("label", None, "layout label without a library part")}


def test_parts_without_a_number_are_kept(system):
    bom, x = parts_of(system, sheets=[fx.branch_sheet()])
    unnamed = part(x, None)
    assert (unnamed["designators"], unnamed["quantity_per_harness"]) == (["X?"], 1)
    assert ("part_without_part_number", "HA") in kinds(bom)


def multipart(ids, count="3"):
    """One connector object per part id, each listing the same boot."""
    s = fx._Sheet()
    for n in ids:
        idx = s.connector("P1", "CONN-2X", "REF", 100, 100 * n, f"U{n}", "", {"PartNumber": "CONN-2X"})
        s.records[idx] |= {"CurrentPartId": str(n), "PartCount": count}
        s.associated(idx, "BOOT", "SAMEBOOT")
    return s.records


def test_multi_part_connector_is_one_connector(system):
    _, x = parts_of(system, sheets=[multipart([1, 2])])
    assert part(x, "CONN-2X")["quantity_per_harness"] == 1
    assert part(x, "BOOT")["quantity_per_harness"] == 1


def test_two_connectors_with_one_designator_are_not_guessed(system):
    bom, x = parts_of(system, sheets=[multipart([1], "2"), multipart([1], "2")])
    conn = part(x, "CONN-2X")
    assert conn["quantity_per_harness"] is None and "2 connectors are designated P1" in conn["quantity_reason"]
    assert ("part_quantity_unknown", "HA") in kinds(bom)


def test_a_wire_on_two_sheets_is_one_wire(system):
    _, x = parts_of(system, sheets=[fx.branch_sheet(), only_wire()])
    assert part(x, "WIRE-22-BK")["quantity_per_harness"] == 1


def only_wire():
    s = fx._Sheet()
    s.wire("W6", "SIG_C", [100, 100, 300, 100], "W6B", "WIRE-22-BK", fx.WIRE_22_BK)
    return s.records


def test_a_cable_replaces_its_wires_and_is_as_long_as_the_longest(system):
    sheet = fx.main_sheet()
    n = len(sheet)
    for rtype, uid, part_number in (("123", "CBL", "CABLE-2X"), ("117", "SHD", "")):
        sheet.append({"RECORD": rtype, "UniqueID": uid, "DesignItemId": part_number,
                      "Location.X": "300", "Location.Y": "360", "Corner.X": "350", "Corner.Y": "410",
                      "ConnectedWiresUniqueIdsCount": "2", "ConnectedWireUniqueId1": "W1UID",
                      "ConnectedWireUniqueId2": "W2UID"})
    sheet.append({"RECORD": "34", "OwnerIndex": str(n), "Name": "Designator", "Text": "C1"})
    sheet.append({"RECORD": "34", "OwnerIndex": str(n + 1), "Name": "Designator", "Text": "SH1"})
    _, x = parts_of(system, 2, sheets=[sheet], layouts=[layout(ALL_WIRES)])
    cable = part(x, "CABLE-2X")
    assert (cable["quantity_per_harness"], cable["length_mm_per_harness"], cable["length_mm_total"]) == (1, 150.0, 300.0)
    assert not [p for p in x["parts"] if p["part_number"] == "WIRE-22-BK"]
    assert {(o["designator"], o["reason"]) for o in x["parts_left_out"]} == {
        ("W1", "conductor of cable C1"), ("W2", "conductor of cable C1"), ("SH1", "shield of cable C1")}


# --- library, order, names --------------------------------------------------


def test_no_library_still_gives_the_bom(system):
    """Without a library nobody knows whether a linked part is a connector."""
    system.device("MOD_1", "SENSOR-1")
    system.device("MOD_2", "SENSOR-1")
    bom = system.bom()
    x = line(bom, designators=["MOD_1"])
    assert (x["part_number"], x["quantity"], x["in_library"]) == (None, 1, None)
    assert "without a library" in " ".join(x["notes"])
    assert [p["part_number"] for p in x["linked_parts"]] == ["SENSOR-1"]
    assert ("library_not_found", "Sys.MbsDoc") in kinds(bom)


def test_unknown_field_name_is_refused(system):
    with pytest.raises(ValueError, match="field_names"):
        system.bom(field_names={"maker": "X"})


def test_order_does_not_depend_on_the_order_in_the_file(system):
    system.library()
    for n in (11, 2, 1):
        system.device(f"MOD_{n}", "HDR-X" if n > 1 else "SENSOR-1")
    first = system.bom(field_names=NAMES)
    system.doc["virtualModules"].reverse()
    assert system.bom(field_names=NAMES) == first
    assert [x["designators"] for x in first["lines"]] == [["MOD_1"], ["MOD_2"], ["MOD_11"]]


# --- CSV and tool -----------------------------------------------------------


def call(prj, **options):
    return json.loads(asyncio.run(multiboard_tools.get_kit_bom(None, file_path=str(prj), **options)))


def snapshot(folder):
    return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_csv_has_every_line_and_part_and_no_formula(system):
    system.library()
    system.harness("HA", {"PartNumber": "=HYPERLINK(1)", "Title": 'Sense, "left"'}, layouts=[layout(ALL_WIRES)])
    system.connection("H_1")
    system.device("MOD_1", "HDR-X", title="@unit")
    prj, target = system.write(), system.folder / "out.csv"
    result = call(prj, csv_path=str(target), include_parts=True, field_names=NAMES | {"part_number": "PartNumber"},
                  harness_map={"H_1": "HA"})
    assert result["success"], result
    assert target.read_bytes().startswith(b"\xef\xbb\xbf")
    with open(target, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    # the answer names the parts' number only: they are in the file
    assert all("parts" not in x for x in result["lines"])
    assert len(rows) == result["csv"]["rows"] == sum(1 + x.get("parts_count", 0) for x in result["lines"])
    assert result["parts_only_in_csv"] == len(rows) - len(result["lines"]) > 5
    assert (rows[0]["Part Number"], rows[0]["Name"], rows[0]["Quantity"]) == ("'=HYPERLINK(1)", 'Sense, "left"', "1")
    assert rows[-1]["Name"] == "'@unit" and result["csv"]["escaped_cells"] == 2
    wire = next(r for r in rows if r["Part Number"] == "WIRE-22-BK")
    assert (wire["Level"], wire["Quantity"], wire["Length Total (mm)"]) == ("2", "2", "250.0")


@pytest.mark.parametrize("text", ["=1", "+1", "-1", "@a", " =1", "\t=1", "\r=1", "-+1"])
def test_every_formula_start_is_escaped(text):
    bom = {"lines": [{"kind": "device", "name": text, "part_number": None, "quantity": None}]}
    content, escaped = kit_bom.csv_text(bom)
    assert escaped == 1 and "'" + text in content


@pytest.mark.parametrize("text", ["-", "+", " - "])
def test_a_lone_sign_is_left_alone(text):
    bom = {"lines": [{"kind": "device", "name": text, "part_number": None, "quantity": None}]}
    content, escaped = kit_bom.csv_text(bom)
    assert escaped == 0 and f",{text}," in content


def test_unknown_quantity_is_an_empty_cell_with_its_reason(system):
    system.harness("HA")
    system.write()
    content, _ = kit_bom.csv_text(kit_bom.build_kit_bom(system.prj))
    row = next(csv.DictReader(content.splitlines()))
    assert row["Quantity"] == "" and "no harness connection" in row["Notes"]


def test_without_a_path_nothing_is_written(system):
    system.harness("HA")
    prj = system.write()
    before = snapshot(system.folder)
    result = call(prj, include_parts=True)
    assert result["success"] and "csv" not in result
    assert snapshot(system.folder) == before


def test_paths_that_are_refused_leave_every_file_alone(system):
    system.library()
    system.children.append("list.csv")  # a document of the project that is not there
    prj = system.write()
    before = snapshot(system.folder)
    for path in ("parts.csv", "list.csv", "Sys.PrjMbd", "no\\folder.csv"):
        result = call(prj, csv_path=str(system.folder / path), overwrite=True)
        assert not result["success"] and result["error"], path
    assert not call(prj, csv_path="relative.csv")["success"]
    assert snapshot(system.folder) == before


def test_overwrite_replaces_only_an_earlier_kit_bom(system):
    system.device("MOD_1", "A")
    prj, target = system.write(), system.folder / "out.csv"
    assert call(prj, csv_path=str(target))["success"]
    first = target.read_bytes()
    assert "exists" in call(prj, csv_path=str(target))["error"]
    system.device("MOD_2", "B")
    system.write()
    assert target.read_bytes() == first
    assert call(prj, csv_path=str(target), overwrite=True)["success"]
    assert target.read_bytes() != first


def test_a_failed_write_is_no_success_but_gives_the_bom(system, monkeypatch):
    system.device("MOD_1", "A")
    prj = system.write()
    monkeypatch.setattr("kit_bom.write_csv", lambda *a: (_ for _ in ()).throw(PermissionError("locked")))
    result = call(prj, csv_path=str(system.folder / "out.csv"))
    assert result["success"] is False and "locked" in result["error"] and result["lines"]


def test_tool_refuses_other_files_and_a_missing_library(system):
    prj = system.write()
    assert not call(system.folder / "x.WirDoc")["success"]
    assert "No library" in call(prj, dblib_path=str(system.folder / "no.DbLib"))["error"]


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_failed_csv_leaves_the_folder_as_it_was(system, monkeypatch, overwrite):
    system.device("MOD_1", "A")
    bom, target = system.bom(), system.folder / "out.csv"
    if overwrite:
        kit_bom.write_csv(bom, str(target))
    before = snapshot(system.folder)
    bad = json.loads(json.dumps(bom))
    bad["lines"][0]["name"] = "\udcff"  # not UTF-8
    with pytest.raises(UnicodeEncodeError):
        kit_bom.write_csv(bad, str(target), overwrite)
    assert snapshot(system.folder) == before

    def locked(*_):
        raise PermissionError("locked")

    monkeypatch.setattr("kit_bom.os.replace", locked)
    monkeypatch.setattr("kit_bom.os.rename", locked)
    with pytest.raises(PermissionError):
        kit_bom.write_csv(bom, str(target), overwrite)
    assert snapshot(system.folder) == before


def test_the_answer_has_no_indentation_and_keeps_the_parts_without_a_csv(system):
    system.harness("HA")
    raw = asyncio.run(multiboard_tools.get_kit_bom(None, file_path=str(system.write()), include_parts=True))
    assert "\n" not in raw
    result = json.loads(raw)
    assert line(result, name="HA")["parts"] and "parts_only_in_csv" not in result
