"""Unit tests for multiboard (multi-board schematic reader and review) and the
get_multiboard_data tool. Synthetic documents only (logical.json shape of
Altium 26.7); harness projects and the database library are patched in.

Run from server/:  python -m unittest tests.test_multiboard -v
"""

import copy
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import multiboard as mb
from csv_dblib import DbLib, DbTable

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from harness_fixture import ConnectedSheet, write_prjhar, write_wirdoc


def _pin(pid, number, name):
    return {
        "pinId": number,
        "name": name,
        "number": number,
        "parameters": [{"name": "ExternalNetName", "value": name, "id": pid + 1000}],
        "id": pid,
    }


def _comp(cid, part, pins):
    return {
        "designator": "",
        "comment": "=PartNumber",
        "pins": pins,
        "parameters": [
            {"name": "DesignItemId", "value": part, "id": cid + 1000},
            {"name": "SourceLibraryName", "value": "lib.DbLib", "id": cid + 1001},
        ],
        "id": cid,
    }


def _logical():
    """MOD_1.J1 -H_1- inline (INL_M / INL_F) -H_2- MOD_2.J1; H_1 has a loose end."""
    return {
        "uniqueId": "x",
        "modules": [],
        "virtualModules": [
            {
                "designator": "MOD_1",
                "title": "Device A",
                "components": [
                    _comp(10, "DEV_A", [_pin(11, "1", "SIG_A"), _pin(12, "2", "NC")]),
                    _comp(20, "DEV_A", [_pin(21, "1", "SIG_A"), _pin(22, "2", "NC")]),
                ],
                "entries": [
                    {
                        "logicalConnection": 100,
                        "linkedComponent": 10,
                        "calculatedDesignator": "J1",
                        "id": 30,
                    },
                    {"linkedComponent": 20, "calculatedDesignator": "J2", "id": 31},
                ],
                "entryPinMap": {
                    "map": [
                        {"key": 11, "value": 30},
                        {"key": 12, "value": 30},
                        {"key": 21, "value": 31},
                        {"key": 22, "value": 31},
                    ]
                },
                "id": 1,
            },
            {
                "designator": "MOD_2",
                "title": "Device B",
                "components": [
                    _comp(40, "DEV_B", [_pin(41, "1", "SIG_B"), _pin(42, "2", "OTHER")])
                ],
                "entries": [
                    {
                        "logicalConnection": 101,
                        "linkedComponent": 40,
                        "calculatedDesignator": "J1",
                        "id": 50,
                    }
                ],
                "entryPinMap": {
                    "map": [{"key": 41, "value": 50}, {"key": 42, "value": 50}]
                },
                "id": 2,
            },
        ],
        "connections": [
            {
                "$type": "__logicalHarnessConnection",
                "designator": "H_1",
                "source": {},
                "components": [
                    _comp(110, "INL_M", [_pin(111, "1", "1"), _pin(112, "2", "2")])
                ],
                "entries": [
                    {"definedDesignator": "Entry_1", "entryType": 1, "id": 120},
                    {
                        "isInterConnection": True,
                        "definedDesignator": "Entry_2",
                        "id": 121,
                    },
                    {"definedDesignator": "Entry_3", "id": 122},
                ],
                "entryPinMap": {
                    "map": [{"key": 111, "value": 121}, {"key": 112, "value": 121}]
                },
                "entriesConnections": [{"entry1": 30, "entry2": 120, "id": 130}],
                "interConnectedEntriesConnections": [
                    {
                        "entry1": 121,
                        "entry2": 221,
                        "physicalConnections": [
                            {"pinPair": {"pin1": 211, "pin2": 111}, "id": 131},
                            {"pinPair": {"pin1": 212, "pin2": 112}, "id": 132},
                        ],
                        "id": 133,
                    }
                ],
                "connectionEntriesConnections": [],
                "id": 100,
            },
            {
                "$type": "__logicalHarnessConnection",
                "designator": "H_2",
                "source": {"sourceProject": "HAR_B.PrjHar"},
                "components": [
                    _comp(210, "INL_F", [_pin(211, "1", "1"), _pin(212, "2", "2")])
                ],
                "entries": [
                    {"definedDesignator": "Entry_1", "entryType": 1, "id": 220},
                    {
                        "isInterConnection": True,
                        "definedDesignator": "Entry_2",
                        "entryType": 1,
                        "id": 221,
                    },
                ],
                "entryPinMap": {
                    "map": [{"key": 211, "value": 221}, {"key": 212, "value": 221}]
                },
                "entriesConnections": [{"entry1": 50, "entry2": 220, "id": 230}],
                "interConnectedEntriesConnections": [],
                "connectionEntriesConnections": [],
                "id": 101,
            },
        ],
    }


def _add_simple(logical, kind, designator, base):
    """Two PCB modules (no linked component) joined by a direct, wire or wire
    group connection, which stores one entriesConnection and no entries."""
    ends = []
    for k, block in enumerate((f"{designator}_A", f"{designator}_B")):
        entry, pin = base + 10 * k + 1, base + 10 * k + 2
        ends.append((entry, pin))
        logical["modules"].append(
            {
                "designator": block,
                "title": block,
                "components": [_comp(base + 10 * k, "", [_pin(pin, "1", "SIG")])],
                "entries": [
                    {
                        "logicalConnection": base + 30,
                        "calculatedDesignator": "J1",
                        "id": entry,
                    }
                ],
                "entryPinMap": {"map": [{"key": pin, "value": entry}]},
                "id": base + 10 * k + 3,
            }
        )
    logical["connections"].append(
        {
            "$type": kind,
            "designator": designator,
            "entriesConnection": {
                "entry1": ends[0][0],
                "entry2": ends[1][0],
                "physicalConnections": [
                    {"pinPair": {"pin1": ends[0][1], "pin2": ends[1][1]}, "id": base + 31}
                ],
                "id": base + 32,
            },
            "id": base + 30,
        }
    )


def _db():
    rows = {
        "DEV_A": {"Mating Part": "HDR_A_MATE", "Manufacturer Part Number 1": "DEVA-1"},
        "DEV_B": {"Mating Part": "", "Manufacturer Part Number 1": "DEVB-1"},
        "HDR_A_MATE": {"Mating Part": ""},
        # DEV_B is matched from the harness side's Mating Part
        "HDR_B_MATE": {"Mating Part": "DEVB-1"},
    }
    return DbLib(
        path=None,
        name="lib.DbLib",
        tables={"c": DbTable(name="c", key="PartNumber", rows=rows)},
    )


HARNESS = {
    "HAR_A": [
        {
            "designator": "P1",
            "part_number": "HDR_A_MATE",
            "sheet": "a",
            "pins": {"1": "NET_A", "2": "NET_X"},
        },
        {
            "designator": "J1",
            "part_number": "INL_M",
            "sheet": "a",
            "pins": {"1": "NET_A", "2": "NET_X"},
        },
    ],
    "HAR_B": [
        {
            "designator": "P1",
            "part_number": "HDR_B_MATE",
            "sheet": "b",
            "pins": {"1": "NET_B", "2": None},
        },
        {
            "designator": "J1",
            "part_number": "INL_F",
            "sheet": "b",
            "pins": {"1": "NET_B", "2": None},
        },
    ],
}


class _Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.mbs = tmp / "Sys.MbsDoc"
        self.write_mbs(_logical())
        for name in HARNESS:
            (tmp / name).mkdir()
            (tmp / name / f"{name}.PrjHar").write_text("[Design]\n", encoding="utf-8")
        (tmp / "Sys.PrjMbd").write_text(
            "[Document1]\nDocumentPath=Sys.MbsDoc\n\n"
            "[Document2]\nDocumentPath=HAR_A\\HAR_A.PrjHar\n\n"
            "[Document3]\nDocumentPath=HAR_B\\HAR_B.PrjHar\n",
            encoding="utf-8",
        )
        self.harness = HARNESS
        self.patches = [
            patch(
                "multiboard._harness_connectors",
                side_effect=lambda p: self.harness[Path(p).stem],
            ),
            patch("multiboard.load_dblib", return_value=_db()),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def write_mbs(self, logical):
        with zipfile.ZipFile(self.mbs, "w") as z:
            z.writestr("logical.json", json.dumps(logical))
            z.writestr("Pages\\page_1.json", json.dumps({"items": []}))

    def review(self, **kw):
        return mb.review_multiboard(self.mbs, dblib_path="lib.DbLib", **kw)

    def issue_types(self, result):
        return {(i["type"], i["where"]) for i in result["issues"]}

class HarnessConnectionTest(_Fixture):
    """Harness pins are joined by the wiring, not only by a net name."""

    def devices(self):
        return [
            [d.split(" ")[0] for d in n["devices"]] for n in self.review()["system_nets"]
        ]

    def write_unnamed_harness(self, name, *parts, split=False):
        """Connectors P3 and J3 with two separate wires that have no net name."""
        s = ConnectedSheet()
        if split:
            s.split("P3")
        for uid, part in zip(("P3UID", "J3UID", "P3BUID"), (*parts, parts[0])):
            for idx, r in enumerate(s.records):
                if r.get("UniqueID") == uid:
                    s.add(RECORD=41, OwnerIndex=idx, Name="PartNumber", Text=part)
                    break
        s.join("W1", "*", 120, 400, 580, 400)
        s.join("W2", "*", 120, 350, 580, 350)
        folder = Path(self.tmp.name) / name
        write_wirdoc(folder / "S.WirDoc", s.finish())
        write_prjhar(folder / f"{name}.PrjHar", ["S.WirDoc"], {})

    def test_unnamed_wires_do_not_join_device_pins(self):
        self.patches.pop(0).stop()  # read the harness files themselves
        self.write_unnamed_harness("HAR_A", "HDR_A_MATE", "INL_M")
        self.write_unnamed_harness("HAR_B", "HDR_B_MATE", "INL_F")
        nets = self.review()["system_nets"]
        self.assertEqual(
            sorted((n["harness_nets"], [d.split(" ")[0] for d in n["devices"]]) for n in nets),
            [
                (["H_1:W1", "H_2:W1"], ["MOD_1.J1.1", "MOD_2.J1.1"]),
                (["H_1:W2", "H_2:W2"], ["MOD_1.J1.2", "MOD_2.J1.2"]),
            ],
        )

    def test_one_connection_under_two_names_is_followed(self):
        self.harness = copy.deepcopy(HARNESS)
        p1, j1 = self.harness["HAR_A"]
        p1["connections"] = {"1": ["W1"]}
        j1["connections"] = {"1": ["W1"]}
        j1["pins"]["1"] = "NET_A_AFTER_THE_BREAK"
        self.assertIn(["MOD_1.J1.1", "MOD_2.J1.1"], self.devices())

    def test_parts_of_one_connector_are_traced_together(self):
        self.patches.pop(0).stop()
        self.write_unnamed_harness("HAR_A", "HDR_A_MATE", "INL_M", split=True)
        self.write_unnamed_harness("HAR_B", "HDR_B_MATE", "INL_F", split=True)
        result = self.review()
        self.assertEqual(
            sorted([d.split(" ")[0] for d in n["devices"]] for n in result["system_nets"]),
            [["MOD_1.J1.1", "MOD_2.J1.1"], ["MOD_1.J1.2", "MOD_2.J1.2"]],
        )
        types = {i["type"] for i in result["issues"]}
        self.assertFalse(types & {
            "ambiguous_harness_connector", "pin_missing_on_harness", "duplicate_harness_connector"
        }, types)
        self.assertEqual([p["unwired_pins"] for p in result["pin_review"]], [[], []])

    def test_two_connectors_of_one_designator_are_reported_not_merged(self):
        self.harness = copy.deepcopy(HARNESS)
        self.harness["HAR_A"].append({
            "designator": "P1", "part_number": "OTHER", "sheet": "a", "unique_id": "P1COPY",
            "pins": {"1": "NET_X", "2": None},
        })
        result = self.review()
        self.assertIn(("duplicate_harness_connector", "H_1.P1"), self.issue_types(result))
        # neither P1 is taken for the one at the device, and the wires to them show
        self.assertNotIn("MOD_1.J1.1", [d for ds in self.devices() for d in ds])
        net = next(n for n in result["system_nets"] if "H_1:NET_A" in n["harness_nets"])
        self.assertEqual(net["unmapped_harness_pins"], ["H_1:P1 (HDR_A_MATE).1"])

    def repeat_p1(self, first=False, **extra):
        """A second, different P1 in HAR_A, and other connectors."""
        self.harness = copy.deepcopy(HARNESS)
        other = {"designator": "P1", "part_number": "OTHER", "sheet": "b", "unique_id": "P1COPY",
                 "pins": {"1": "NET_Y", "2": None}}
        self.harness["HAR_A"].insert(0 if first else 2, other)
        for des, part in extra.items():
            self.harness["HAR_A"].append({"designator": des, "part_number": part, "sheet": "b",
                                          "unique_id": des, "pins": {"1": "NET_Z", "2": None}})

    def entry_1(self, **kwargs):
        """The row of H_1.Entry_1 and the types of its issues."""
        result = self.review(**kwargs)
        rows = next(r for r in result["harness_review"] if r["connection"] == "H_1")["entries"]
        return (
            next(r for r in rows if r["entry"] == "H_1.Entry_1"),
            {i["type"] for i in result["issues"] if i["where"] == "H_1.Entry_1"},
        )

    def test_repeated_designator_is_no_match_of_an_entry(self):
        for kwargs in ({}, {"entry_map": {"H_1": {"Entry_1": "P1"}}}):
            for first in (False, True):
                self.repeat_p1(first)
                row, issues = self.entry_1(**kwargs)
                self.assertNotIn("connector", row)
                self.assertNotIn("connector_part", row)
                self.assertEqual(issues, {"ambiguous_harness_connector"})

    def test_connector_beside_a_repeated_one_is_not_guessed(self):
        """P5 fits as well as one of the two P1: only the user can tell which."""
        self.repeat_p1(P5="HDR_A_MATE")
        for kwargs in ({}, {"entry_map": {"H_1": {"Entry_1": "P1"}}}):
            row, issues = self.entry_1(**kwargs)
            self.assertNotIn("connector", row)
            self.assertEqual(issues, {"ambiguous_harness_connector"})
        row, _ = self.entry_1(entry_map={"H_1": {"Entry_1": "P5"}})
        self.assertEqual((row["connector"], row["connector_part"]), ("P5", "HDR_A_MATE"))

    def test_copied_connectors_with_one_unique_id_stay_apart(self):
        self.repeat_p1()
        for k in self.harness["HAR_A"]:
            if k["designator"] == "P1":
                k["unique_id"] = "SAME"
        nets = self.review()["system_nets"]
        self.assertFalse(
            [n for n in nets if {"H_1:NET_A", "H_1:NET_Y"} <= set(n["harness_nets"])], nets
        )


class MultiboardTest(_Fixture):
    def test_parse_labels_mates_and_inline_pairs(self):
        model = mb.parse_mbsdoc(self.mbs)
        self.assertEqual(model["page_count"], 1)
        h1 = model["connections"][0]
        self.assertEqual(h1["kind"], "harness")
        self.assertIsNone(h1["source"])
        e1, e2, e3 = h1["entries"]
        self.assertEqual(
            (e1["label"], e1["gender"], e1["mates"]),
            ("H_1.Entry_1", "female", ["MOD_1.J1"]),
        )
        self.assertTrue(e2["inline"])
        self.assertEqual(e2["inline_part_numbers"], ["INL_M"])
        self.assertEqual(e2["mates"], ["H_2.Entry_2"])
        self.assertEqual(e3["mates"], [])
        self.assertEqual(
            model["connections"][1]["source"], {"sourceProject": "HAR_B.PrjHar"}
        )
        j1 = model["blocks"][0]["entries"][0]
        self.assertEqual((j1["part_number"], j1["mated_to"]), ("DEV_A", "H_1.Entry_1"))
        self.assertEqual([p["net"] for p in j1["pins"]], ["SIG_A", "NC"])
        pairs = model["inline_links"][0]["pin_pairs"]
        self.assertEqual(
            [(p["a"], p["b"]) for p in pairs],
            [("H_2:INL_F.1", "H_1:INL_M.1"), ("H_2:INL_F.2", "H_1:INL_M.2")],
        )

    def test_structural_issues(self):
        result = self.review(include_pins=False)
        types = self.issue_types(result)
        self.assertIn(("dangling_entry", "H_1.Entry_3"), types)
        self.assertIn(("unconnected_entry", "MOD_1.J2"), types)
        self.assertIn(("harness_not_linked", "H_1"), types)
        self.assertNotIn(("harness_not_linked", "H_2"), types)
        self.assertNotIn("pin_review", result)
        self.assertEqual(result["blocks"][0]["entries"][0]["pin_count"], 2)

    def test_direct_and_wire_connections_have_both_ends(self):
        logical = _logical()
        kinds = {
            "DIR_1": ("__logicalDirectConnection", "direct", 500),
            "W_1": ("__logicalWireConnection", "wire", 600),
            "WG_1": ("__logicalWireGroupConnection", "wire_group", 700),
        }
        for designator, (kind, _, base) in kinds.items():
            _add_simple(logical, kind, designator, base)
        self.write_mbs(logical)
        result = self.review()
        connections = {c["designator"]: c for c in result["connections"]}
        blocks = {e["label"]: e for b in result["blocks"] for e in b["entries"]}
        for designator, (_, kind, _) in kinds.items():
            a, b = f"{designator}_A.J1", f"{designator}_B.J1"
            c = connections[designator]
            self.assertEqual((c["kind"], c["ends"], c["traced"]), (kind, [a, b], True))
            self.assertEqual((blocks[a]["mated_to"], blocks[b]["mated_to"]), (b, a))
        # A straight connection is no issue
        wheres = " ".join(i["where"] for i in result["issues"])
        for designator in kinds:
            self.assertNotIn(designator, wheres)
        self.assertNotIn("traced", connections["H_1"])

    def test_system_entry_ends_are_not_reported_open(self):
        logical = _logical()
        logical["connections"][0]["entries"][2]["isSystem"] = True
        logical["virtualModules"][0]["entries"][1]["isSystem"] = True
        self.write_mbs(logical)
        result = self.review()
        types = self.issue_types(result)
        self.assertNotIn(("dangling_entry", "H_1.Entry_3"), types)
        self.assertNotIn(("unconnected_entry", "MOD_1.J2"), types)
        self.assertTrue(result["connections"][0]["entries"][2]["system"])
        self.assertTrue(result["blocks"][0]["entries"][1]["system"])
        self.assertFalse(result["blocks"][0]["entries"][0]["system"])

    def test_net_leaving_through_system_entry_is_not_single_device(self):
        logical = _logical()
        # H_2's end toward MOD_2 becomes a system end with its connector assigned
        h2 = logical["connections"][1]
        h2["entries"][0]["isSystem"] = True
        h2["entriesConnections"] = []
        logical["virtualModules"][1]["entries"] = []
        comp = _comp(240, "HDR_B_MATE", [_pin(241, "1", "1")])
        comp["designator"] = "P1"
        h2["components"].append(comp)
        h2["entryPinMap"]["map"].append({"key": 241, "value": 220})
        self.write_mbs(logical)
        result = self.review(harness_map={"H_2": "HAR_B"})
        net = next(n for n in result["system_nets"] if "H_2:NET_B" in n["harness_nets"])
        self.assertEqual(net["devices"], ["MOD_1.J1.1 (SIG_A)"])
        self.assertNotIn(
            ("single_device_net", "MOD_1.J1.1 (SIG_A)"), self.issue_types(result)
        )
        # The same net without the flag is reported
        h2["entries"][0].pop("isSystem")
        self.write_mbs(logical)
        result = self.review(harness_map={"H_2": "HAR_B"})
        self.assertIn(
            ("single_device_net", "MOD_1.J1.1 (SIG_A)"), self.issue_types(result)
        )

    def test_harness_not_linked_gives_no_impossible_advice(self):
        issue = next(
            i for i in self.review()["issues"] if i["type"] == "harness_not_linked"
        )
        self.assertNotIn("Import Changes", issue["detail"])

    def test_nested_multiboard_project_is_listed(self):
        prj = self.mbs.with_suffix(".PrjMbd")
        (prj.parent / "Sub").mkdir()
        # The child lists its parent again: listing does not follow it
        (prj.parent / "Sub" / "Sub.PrjMbd").write_text(
            "[Document1]\nDocumentPath=..\\Sys.PrjMbd\n", encoding="utf-8"
        )
        prj.write_text(
            prj.read_text(encoding="utf-8")
            + "\n[Document4]\nDocumentPath=Sub\\Sub.PrjMbd\n",
            encoding="utf-8",
        )
        result = self.review()
        self.assertEqual(
            [(c["name"], c["kind"]) for c in result["child_projects"]],
            [("HAR_A", "harness"), ("HAR_B", "harness"), ("Sub", "multiboard")],
        )

    def test_matches_projects_and_traces_through_inline_pair(self):
        result = self.review()
        review = {r["connection"]: r for r in result["harness_review"]}
        self.assertEqual(review["H_1"]["matched_project"], "HAR_A")
        self.assertEqual(review["H_2"]["matched_project"], "HAR_B")
        connectors = {
            e["entry"]: e.get("connector")
            for r in review.values()
            for e in r["entries"]
        }
        self.assertEqual(connectors["H_1.Entry_1"], "P1")
        self.assertEqual(connectors["H_1.Entry_2"], "J1")
        self.assertEqual(connectors["H_2.Entry_1"], "P1")
        net = next(
            n for n in result["system_nets"] if "MOD_2.J1.1 (SIG_B)" in n["devices"]
        )
        self.assertEqual(net["devices"], ["MOD_1.J1.1 (SIG_A)", "MOD_2.J1.1 (SIG_B)"])
        self.assertEqual(net["harness_nets"], ["H_1:NET_A", "H_2:NET_B"])
        types = self.issue_types(result)
        # NET_X lands on the device pin named NC
        self.assertIn(("wired_to_unused_pin", "MOD_1.J1.2"), types)
        pins = next(p for p in result["pin_review"] if p["entry"] == "MOD_2.J1")
        self.assertEqual(pins["unwired_pins"], ["2"])

    def test_ambiguous_connector_and_entry_map(self):
        self.harness = {
            **HARNESS,
            "HAR_A": HARNESS["HAR_A"] + [{**HARNESS["HAR_A"][0], "designator": "P2"}],
        }
        types = self.issue_types(self.review())
        self.assertIn(("ambiguous_harness_connector", "H_1.Entry_1"), types)
        result = self.review(entry_map={"H_1": {"Entry_1": "P2"}})
        self.assertNotIn(
            ("ambiguous_harness_connector", "H_1.Entry_1"), self.issue_types(result)
        )
        h1 = next(r for r in result["harness_review"] if r["connection"] == "H_1")
        self.assertEqual(h1["entries"][0]["connector"], "P2")

    def test_assigned_component_settles_connector(self):
        self.harness = {
            **HARNESS,
            "HAR_A": HARNESS["HAR_A"] + [{**HARNESS["HAR_A"][0], "designator": "P2"}],
        }
        types = self.issue_types(self.review())
        self.assertIn(("harness_entry_without_part", "H_2.Entry_1"), types)
        logical = _logical()
        h1 = logical["connections"][0]
        comp = _comp(140, "HDR_A_MATE", [_pin(141, "1", "1"), _pin(142, "2", "2")])
        comp["designator"] = "P2"
        h1["components"].append(comp)
        h1["entryPinMap"]["map"] += [
            {"key": 141, "value": 120},
            {"key": 142, "value": 120},
        ]
        self.write_mbs(logical)
        result = self.review()
        types = self.issue_types(result)
        self.assertNotIn(("ambiguous_harness_connector", "H_1.Entry_1"), types)
        self.assertNotIn(("harness_entry_without_part", "H_1.Entry_1"), types)
        row = next(r for r in result["harness_review"] if r["connection"] == "H_1")
        self.assertEqual(
            (row["entries"][0]["connector"], row["entries"][0]["connector_part"]),
            ("P2", "HDR_A_MATE"),
        )
        # A component of another part than the matched connector is an error
        comp["parameters"][0]["value"] = "OTHER"
        self.write_mbs(logical)
        result = self.review(entry_map={"H_1": {"Entry_1": "P1"}})
        self.assertIn(("entry_part_mismatch", "H_1.Entry_1"), self.issue_types(result))

    def test_wrong_part_reports_no_harness_connector(self):
        logical = _logical()
        logical["virtualModules"][1]["components"][0]["parameters"][0]["value"] = (
            "DEV_A"
        )
        self.write_mbs(logical)
        result = self.review(harness_map={"H_2": "HAR_B"})
        self.assertIn(("no_harness_connector", "H_2.Entry_1"), self.issue_types(result))

    def test_unknown_harness_map_project(self):
        result = self.review(harness_map={"H_1": "NOPE"})
        self.assertIn(("harness_map_unknown", "H_1"), self.issue_types(result))

    def test_prjmbd_input_finds_mbsdoc(self):
        result = mb.review_multiboard(
            self.mbs.with_suffix(".PrjMbd"), dblib_path="x", include_pins=False
        )
        self.assertEqual(Path(result["file_path"]), self.mbs.resolve())
        self.assertEqual(
            [c["name"] for c in result["child_projects"]], ["HAR_A", "HAR_B"]
        )


def _pcb(designator, base, entries, comment="DEV_A"):
    """A PCB module: entries is {name: [nets]}; one connector component per entry,
    named by its comment, with no linked component (as Altium stores PCB modules)."""
    comps, ents, links = [], [], []
    for k, (name, nets) in enumerate(entries.items()):
        entry, comp = base + 100 * k + 1, base + 100 * k + 2
        pins = []
        for n, net in enumerate(nets):
            pid = base + 100 * k + 10 + n
            pin = _pin(pid, str(n + 1), net)
            pins.append(pin)
            links.append({"key": pid, "value": entry})
        comps.append(
            {
                "designator": f"J{k + 1}",
                "comment": comment,
                "pins": pins,
                "parameters": [{"name": "SourceId", "value": "x", "id": comp + 5000}],
                "id": comp,
            }
        )
        ents.append({"calculatedDesignator": name, "logicalConnection": 9, "id": entry})
    return {
        "designator": designator,
        "components": comps,
        "entries": ents,
        "entryPinMap": {"map": links},
        "id": base,
    }


def _pin_id(base, entry_index, number):
    return base + 100 * entry_index + 9 + number


def _entry_id(base, entry_index):
    return base + 100 * entry_index + 1


def _link(entry1, entry2, pairs):
    return {
        "entry1": entry1,
        "entry2": entry2,
        "physicalConnections": [
            {"pinPair": {"pin1": a, "pin2": b}, "id": 90000 + i}
            for i, (a, b) in enumerate(pairs)
        ],
        "id": entry1 * 7 + entry2,
    }


def _direct(designator, link, cid, kind="__logicalDirectConnection"):
    return {"$type": kind, "designator": designator, "entriesConnection": link, "id": cid}


def _chain():
    """A.J1 -direct- B.J1, B.J2 -wire- C.J1. B's board joins J1.1 and J2.1 (net N1);
    every board also has a pin on a net called SAME that goes nowhere outside."""
    return {
        "modules": [
            _pcb("A", 1000, {"J1": ["TX", "SAME"]}),
            _pcb("B", 2000, {"J1": ["N1", "SAME"], "J2": ["N1", "OTHER"]}),
            _pcb("C", 3000, {"J1": ["RX", "SAME"]}),
        ],
        "connections": [
            _direct(
                "D1",
                _link(
                    _entry_id(1000, 0),
                    _entry_id(2000, 0),
                    [(_pin_id(1000, 0, 1), _pin_id(2000, 0, 1))],
                ),
                500,
            ),
            _direct(
                "W1",
                _link(
                    _entry_id(2000, 1),
                    _entry_id(3000, 0),
                    [
                        (_pin_id(2000, 1, 1), _pin_id(3000, 0, 1)),
                        (_pin_id(2000, 1, 2), -1000),
                        (_pin_id(3000, 0, 2), None),
                    ],
                ),
                501,
                "__logicalWireConnection",
            ),
        ],
    }


def _cable(internal=True):
    """A.J1 -cable CB- B.J1; inside the cable pin 1 goes to pin 2."""
    ends = [
        _comp(400, "PLUG", [_pin(401, "1", "1"), _pin(402, "2", "2")]),
        _comp(410, "PLUG", [_pin(411, "1", "1"), _pin(412, "2", "2")]),
    ]
    a, b = _entry_id(1000, 0), _entry_id(2000, 0)
    pa, pb = _pin_id(1000, 0, 1), _pin_id(2000, 0, 2)
    inner = {
        "entry1": 420,
        "entry2": 421,
        "physicalConnections": [{"pinPair": {"pin1": 401, "pin2": 412}, "id": 431}]
        if internal
        else [],
        "id": 430,
    }
    return {
        "modules": [
            _pcb("A", 1000, {"J1": ["SIG", "X"]}),
            _pcb("B", 2000, {"J1": ["Y", "OUT"]}),
        ],
        "connections": [
            {
                "$type": "__logicalCableConnection",
                "designator": "CB",
                "components": ends,
                "entries": [
                    {"definedDesignator": "E1", "id": 420},
                    {"definedDesignator": "E2", "id": 421},
                ],
                "entryPinMap": {
                    "map": [
                        {"key": k, "value": v}
                        for k, v in ((401, 420), (402, 420), (411, 421), (412, 421))
                    ]
                },
                "entriesConnections": [
                    _link(a, 420, [(pa, 401)]),
                    _link(b, 421, [(pb, 412)]),
                ],
                "connectionEntriesConnections": [inner],
                "id": 9,
            }
        ],
    }


class PinTraceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mbs = Path(self.tmp.name) / "Sys.MbsDoc"
        patcher = patch("multiboard.find_dblib", return_value=None)
        patcher.start()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patcher.stop)

    def review(self, logical, **kw):
        with zipfile.ZipFile(self.mbs, "w") as z:
            z.writestr("logical.json", json.dumps(logical))
        return mb.review_multiboard(self.mbs, **kw)

    def test_nets_run_through_direct_and_wire_connections_and_boards(self):
        result = self.review(_chain())
        self.assertEqual(
            [n["devices"] for n in result["system_nets"]],
            [["A.J1.1 (TX)", "B.J1.1 (N1)", "B.J2.1 (N1)", "C.J1.1 (RX)"]],
        )
        # SAME on three boards stays three nets; differing names are no issue
        self.assertEqual(result["issues"], [])
        self.assertEqual([c["traced"] for c in result["connections"]], [True, True])

    def test_connection_without_pin_pairs_is_not_traced(self):
        logical = _chain()
        logical["connections"][0]["entriesConnection"]["physicalConnections"] = []
        result = self.review(logical)
        self.assertFalse(result["connections"][0]["traced"])
        self.assertEqual(
            [n["devices"] for n in result["system_nets"]],
            [["B.J1.1 (N1)", "B.J2.1 (N1)", "C.J1.1 (RX)"]],
        )

    def test_cable_is_traced_through_its_internal_pin_pairs(self):
        result = self.review(_cable())
        self.assertTrue(result["connections"][0]["traced"])
        self.assertEqual(
            [n["devices"] for n in result["system_nets"]],
            [["A.J1.1 (SIG)", "B.J1.2 (OUT)"]],
        )
        result = self.review(_cable(internal=False))
        self.assertFalse(result["connections"][0]["traced"])
        self.assertEqual(result["system_nets"], [])

    def test_pcb_module_part_comes_from_the_component_comment(self):
        logical = _chain()
        logical["modules"][0]["components"][0]["comment"] = "=PartNumber"
        entries = {
            e["label"]: e
            for b in self.review(logical, include_pins=False)["blocks"]
            for e in b["entries"]
        }
        self.assertEqual(
            (entries["B.J1"]["part_number"], entries["B.J1"]["part_source"]),
            ("DEV_A", "comment"),
        )
        # An unresolved special string is no part number
        self.assertIsNone(entries["A.J1"]["part_number"])

    def test_comment_part_is_not_reported_missing_from_the_library(self):
        logical = _chain()
        logical["modules"][0]["components"][0]["comment"] = "Header"
        with zipfile.ZipFile(self.mbs, "w") as z:
            z.writestr("logical.json", json.dumps(logical))
        with patch("multiboard.load_dblib", return_value=_db()):
            result = mb.review_multiboard(self.mbs, dblib_path="x.DbLib")
        self.assertNotIn(
            "component_not_in_library", [i["type"] for i in result["issues"]]
        )

    def test_merged_entry_lists_both_parts_and_keeps_pins_apart(self):
        logical = _chain()
        a = logical["modules"][0]
        a["components"].append(
            {
                "designator": "J9",
                "comment": "OTHER",
                "pins": [_pin(1900, "1", "AUX")],
                "id": 1901,
            }
        )
        a["entryPinMap"]["map"].append({"key": 1900, "value": _entry_id(1000, 0)})
        logical["connections"][0]["entriesConnection"]["physicalConnections"].append(
            {"pinPair": {"pin1": 1900, "pin2": _pin_id(2000, 0, 2)}, "id": 95}
        )
        result = self.review(logical)
        entry = result["blocks"][0]["entries"][0]
        self.assertTrue(entry["merged"])
        self.assertEqual(
            [(c["designator"], c["comment"]) for c in entry["components"]],
            [("J1", "DEV_A"), ("J9", "OTHER")],
        )
        self.assertIsNone(entry["part_number"])
        devices = [d for n in result["system_nets"] for d in n["devices"]]
        self.assertIn("A.J1.J9-1 (AUX)", devices)
        self.assertIn("A.J1.J1-1 (TX)", devices)
        self.assertNotIn("merged", result["blocks"][1]["entries"][0])

    def test_custom_connection_is_a_block(self):
        logical = _chain()
        logical["placeableComponents"] = [logical["modules"].pop(2)]
        result = self.review(logical)
        self.assertEqual(result["blocks"][2]["kind"], "custom_connection")
        self.assertIn("C.J1.1 (RX)", result["system_nets"][0]["devices"])

    def test_stored_conflicts(self):
        logical = _chain()
        pid = _pin_id(1000, 0, 1)
        base = {"$type": "__logicalConflictPinNetName", "object": pid}
        logical["conflicts"] = [
            {
                **base,
                "oldValue": "OLD",
                "relatedObjects": [_pin_id(2000, 0, 1)],
                "id": 7,
            },
            {**base, "oldValue": "OLDER", "isResolved": True, "id": 8},
        ]
        result = self.review(logical)
        self.assertEqual(
            result["conflicts"],
            [
                {
                    "where": "A.J1.1",
                    "resolved": False,
                    "old_net": "OLD",
                    "net": "TX",
                    "related": ["B.J1.1"],
                },
                {"where": "A.J1.1", "resolved": True, "old_net": "OLDER", "net": "TX"},
            ],
        )
        self.assertEqual(
            [(i["type"], i["severity"], i["where"]) for i in result["issues"]],
            [("net_conflict", "warning", "A.J1.1")],
        )

    def test_parameters_gender_and_termination(self):
        logical = _logical()
        logical["parameters"] = [{"name": "Title", "value": "Sys", "id": 1}]
        logical["virtualModules"][0]["parameters"] = [
            {"name": "Rack", "value": "2", "id": 2}
        ]
        logical["virtualModules"][0]["entries"][0]["entryType"] = 1
        ends = logical["connections"][0]["entries"]
        ends[0]["terminationType"] = 0
        ends[0]["parameters"] = [
            {"name": mb.TERMINATION_PARAMETER, "value": "CrimpFerrule", "id": 3}
        ]
        model = self.review(logical, include_pins=False)
        self.assertEqual(model["parameters"], {"Title": "Sys"})
        block = model["blocks"][0]
        self.assertEqual(block["parameters"], {"Rack": "2"})
        self.assertEqual([e["gender"] for e in block["entries"]], ["female", "male"])
        h1 = model["connections"][0]["entries"]
        self.assertEqual(h1[0]["termination"], "CrimpFerrule")
        self.assertNotIn("parameters", h1[0])
        self.assertEqual(h1[1]["termination"], "Connector")


class BoardJoinTest(_Fixture):
    """A PCB module's own nets join pins for the net list, and hide nothing."""

    def test_nested_multiboard_module_is_not_joined_by_name(self):
        nested = _pcb("S", 2000, {"J1": ["GND"], "J2": ["GND"]})
        nested["source"] = {"sourceProject": "Sub.PrjMbd"}
        logical = {
            "modules": [
                _pcb("A", 1000, {"J1": ["X"]}),
                nested,
                _pcb("B", 3000, {"J1": ["Y"]}),
            ],
            "connections": [
                _direct(
                    name,
                    _link(
                        _entry_id(base, 0),
                        _entry_id(2000, k),
                        [(_pin_id(base, 0, 1), _pin_id(2000, k, 1))],
                    ),
                    500 + k,
                )
                for k, (name, base) in enumerate((("D1", 1000), ("D2", 3000)))
            ],
        }
        self.write_mbs(logical)
        self.assertEqual(
            sorted(n["devices"] for n in self.review()["system_nets"]),
            [["A.J1.1 (X)", "S.J1.1 (GND)"], ["B.J1.1 (Y)", "S.J2.1 (GND)"]],
        )

    def test_board_net_alone_is_no_system_net(self):
        self.write_mbs(
            {"modules": [_pcb("A", 1000, {"J1": ["GND"], "J2": ["GND"]})]}
        )
        self.assertEqual(self.review()["system_nets"], [])

    def open_wire(self):
        """A harness from A.J1 whose wire ends nowhere; A.J1 and A.J2 share PWR,
        and A.J2 plugs straight into board B."""
        self.harness = {**HARNESS, "HAR_A": HARNESS["HAR_A"][:1]}
        a = _pcb("A", 1000, {"J1": ["PWR"], "J2": ["PWR"]})
        return {
            "modules": [a, _pcb("B", 2000, {"J1": ["IN"]}, comment="OTHER")],
            "connections": [
                _direct(
                    "D1",
                    _link(
                        _entry_id(1000, 1),
                        _entry_id(2000, 0),
                        [(_pin_id(1000, 1, 1), _pin_id(2000, 0, 1))],
                    ),
                    500,
                ),
                {
                    "$type": "__logicalHarnessConnection",
                    "designator": "H_1",
                    "entries": [{"definedDesignator": "E1", "id": 600}],
                    "entriesConnections": [_link(_entry_id(1000, 0), 600, [])],
                    "id": 9,
                },
            ],
        }

    def test_board_join_does_not_hide_an_open_harness_wire(self):
        self.write_mbs(self.open_wire())
        result = self.review()
        self.assertIn(("single_device_net", "A.J1.1 (PWR)"), self.issue_types(result))
        # The net list still shows the whole net
        self.assertEqual(
            [n["devices"] for n in result["system_nets"]],
            [["A.J1.1 (PWR)", "A.J2.1 (PWR)", "B.J1.1 (IN)"]],
        )

    def test_repeated_pin_number_does_not_hide_an_open_harness_wire(self):
        logical = self.open_wire()
        a = logical["modules"][0]
        a["components"][0]["pins"].append(_pin(1900, "1", "AUX"))
        a["entryPinMap"]["map"].append({"key": 1900, "value": _entry_id(1000, 0)})
        self.write_mbs(logical)
        # Two pads with one number are one place on the connector, not two devices
        self.assertIn(
            "single_device_net", [t for t, _ in self.issue_types(self.review())]
        )

    def test_repeated_pin_number_in_one_component_keeps_both_nets(self):
        logical = self.open_wire()
        a = logical["modules"][0]
        a["components"][0]["pins"].append(_pin(1900, "1", "AUX"))
        a["entryPinMap"]["map"].append({"key": 1900, "value": _entry_id(1000, 0)})
        self.write_mbs(logical)
        result = self.review()
        nets = [n["devices"] for n in result["system_nets"]]
        # One harness pin number: the harness wire lands on both device pins
        self.assertEqual(
            nets,
            [
                [
                    "A.J1.1 (PWR)",
                    "A.J1.1#2 (AUX)",
                    "A.J2.1 (PWR)",
                    "B.J1.1 (IN)",
                ]
            ],
        )
        # Without the harness the two pins are two nets, as the board has them
        a["components"][0]["pins"].append(_pin(1910, "1", "OTHER"))
        a["entryPinMap"]["map"].append({"key": 1910, "value": _entry_id(1000, 0)})
        b = _pcb("C", 3000, {"J1": ["X", "Y"]})
        logical = {
            "modules": [a, b],
            "connections": [
                _direct(
                    "D2",
                    _link(
                        _entry_id(1000, 0),
                        _entry_id(3000, 0),
                        [(1900, _pin_id(3000, 0, 1)), (1910, _pin_id(3000, 0, 2))],
                    ),
                    501,
                )
            ],
        }
        self.write_mbs(logical)
        self.assertEqual(
            sorted(n["devices"] for n in self.review()["system_nets"]),
            [
                ["A.J1.1#2 (AUX)", "C.J1.1 (X)"],
                ["A.J1.1#3 (OTHER)", "C.J1.2 (Y)"],
            ],
        )

    def test_merged_entry_is_not_harness_traced_and_the_far_end_is_not_open(self):
        logical = _logical()
        block = logical["virtualModules"][0]
        block["components"].append(_comp(900, "DEV_C", [_pin(901, "1", "AUX")]))
        block["entryPinMap"]["map"].append({"key": 901, "value": 30})
        self.write_mbs(logical)
        result = self.review()
        types = self.issue_types(result)
        self.assertIn(("merged_entry_not_traced", "MOD_1.J1"), types)
        self.assertNotIn("single_device_net", [t for t, _ in types])
        net = next(n for n in result["system_nets"] if "H_2:NET_B" in n["harness_nets"])
        self.assertIn("H_1:P1.1", net["unmapped_harness_pins"])

    def test_net_into_an_untraced_cable_is_not_single_device(self):
        logical = _logical()
        cable = logical["connections"][1]
        cable["$type"] = "__logicalCableConnection"
        cable["entriesConnections"] = []
        logical["virtualModules"].pop()
        self.write_mbs(logical)
        result = self.review()
        self.assertNotIn(
            "single_device_net", [t for t, _ in self.issue_types(result)]
        )
        net = next(n for n in result["system_nets"] if "H_1:NET_A" in n["harness_nets"])
        self.assertEqual(net["not_followed"], ["H_2"])

    def test_crimp_end_without_a_connector_is_only_info(self):
        logical = _logical()
        logical["virtualModules"][1]["components"][0]["parameters"][0]["value"] = (
            "DEV_A"
        )
        end = logical["connections"][1]["entries"][0]
        for termination, severity in (("Connector", "error"), ("CrimpFerrule", "info")):
            end["parameters"] = [
                {"name": mb.TERMINATION_PARAMETER, "value": termination, "id": 3}
            ]
            self.write_mbs(logical)
            result = self.review(harness_map={"H_2": "HAR_B"})
            self.assertEqual(
                [
                    i["severity"]
                    for i in result["issues"]
                    if i["type"] == "no_harness_connector"
                ],
                [severity],
            )


class HarnessDesignatorTest(_Fixture):
    """Harness project to harness connection by the project parameter."""

    def designate(self, **projects):
        for name, value in projects.items():
            prj = Path(self.tmp.name) / name / f"{name}.PrjHar"
            prj.write_text(
                "[Design]\n\n[Parameter1]\nName=Other\nValue=1\n\n"
                f"[Parameter2]\nName=HarnessDesignator\nValue={value}\n",
                encoding="utf-8",
            )

    def row(self, result, connection):
        return next(
            r for r in result["harness_review"] if r["connection"] == connection
        )

    def test_designator_wins_where_part_numbers_cannot_decide(self):
        self.harness = {**HARNESS, "HAR_B": HARNESS["HAR_A"]}
        self.assertIsNone(self.row(self.review(), "H_1")["matched_project"])
        self.designate(HAR_B="H_1")
        result = self.review()
        row = self.row(result, "H_1")
        self.assertEqual(
            (row["matched_project"], row["matched_by"]), ("HAR_B", "harness_designator")
        )
        self.assertNotIn("harness_designator", str(self.issue_types(result)))
        self.assertEqual(
            [c.get("harness_designator") for c in result["child_projects"]],
            [None, "H_1"],
        )

    def test_harness_map_still_wins(self):
        self.designate(HAR_B="H_1")
        row = self.row(self.review(harness_map={"H_1": "HAR_A"}), "H_1")
        self.assertEqual(
            (row["matched_project"], row["matched_by"]), ("HAR_A", "harness_map")
        )

    def test_two_projects_with_one_designator_fall_back_to_parts(self):
        self.designate(HAR_A="H_1", HAR_B="H_1")
        result = self.review()
        self.assertIn(("harness_designator_clash", "H_1"), self.issue_types(result))
        row = self.row(result, "H_1")
        self.assertEqual(
            (row["matched_project"], row["matched_by"]), ("HAR_A", "part_numbers")
        )

    def test_designator_against_the_part_numbers_is_reported(self):
        self.designate(HAR_B="H_1")
        result = self.review()
        self.assertEqual(self.row(result, "H_1")["matched_project"], "HAR_B")
        self.assertIn(("harness_designator_mismatch", "H_1"), self.issue_types(result))


class MultiboardToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_erc_refusal_for_multiboard_says_why(self):
        import main

        with patch.object(main.altium_bridge, "execute_command") as bridge:
            data = json.loads(
                await main.get_erc_violations(
                    None, project_path="C:/nope/Sys.PrjMbd"
                )
            )
        bridge.assert_not_called()
        self.assertFalse(data["success"])
        for words in ("apart from a compile", "Custom Parts", "get_multiboard_data"):
            self.assertIn(words, data["error"])

    async def test_tool_rejects_other_files(self):
        import multiboard_tools

        raw = await multiboard_tools.get_multiboard_data(None, file_path="C:/nope/x.WirDoc")
        self.assertFalse(json.loads(raw)["success"])

    async def test_tool_reads_document(self):
        import multiboard_tools

        with tempfile.TemporaryDirectory() as tmp:
            mbs = Path(tmp) / "Lone.MbsDoc"
            with zipfile.ZipFile(mbs, "w") as z:
                z.writestr("logical.json", json.dumps(_logical()))
            with patch("multiboard.find_dblib", return_value=None):
                data = json.loads(
                    await multiboard_tools.get_multiboard_data(None, file_path=str(mbs))
                )
        self.assertTrue(data["success"])
        self.assertEqual(data["summary"]["blocks"], 2)
        self.assertEqual(data["harness_review"][0]["matched_project"], None)
        self.assertIn("source_path", data)


if __name__ == "__main__":
    unittest.main()
