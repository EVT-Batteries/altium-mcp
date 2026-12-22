"""Which pins of a connector each connection point of a layout drawing holds: read,
assign, and keep when a rendered view renews the pin ids. Synthetic records and a
simulated bridge; nothing reaches Altium.

Run from server/:  python -m unittest tests.test_harness_layout_pins -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import harness_layout  # noqa: E402
import harness_layout_pins  # noqa: E402
import harness_tools  # noqa: E402
from harness_layout import build_layout_spec, check_layout, parse_ldrdoc  # noqa: E402

# pin: (UniqueID, designator, part, name[, display mode])
PLAIN = [("P1", "1", 1, "A"), ("P2", "2", 1, "B"), ("P3", "3", 1, "C")]
SPLIT = {"UCP1": {"UJ1": ["P1", "P2"]}, "UCP2": {"UJ1": ["P3"]}}
VIEW = (
    "ViewName=Top|ViewType=ePhysicalView|ViewSide=eTopView|Rotation=eRotate0|Zoom=1|MainModel=True"
)


def make(pins=PLAIN, held=None, wired=(), view=False, picture="A.png", extra=(), bundle=()):
    """parse_ldrdoc output of a drawing with connector J1 (these pins), connection
    points CP1 - CP3 holding `held` ({point: {connector: pin ids}}), a wire from each
    pin id of `wired` to a no-connect on CP3, and a bundle UB1 between the points `bundle`."""
    held = SPLIT if held is None else held
    records = [{"RECORD": "106", "UniqueID": "UJ1", "Location.X": "100", "Location.Y": "100"}]
    records.append({"RECORD": "34", "OwnerIndex": "0", "Name": "Designator", "Text": "J1"})
    for uid, des, part, name, *mode in pins:
        records.append({"RECORD": "113", "OwnerIndex": "0", "UniqueID": uid, "Designator": des,
                        "OwnerPartId": str(part), "Name": name,
                        "OwnerPartDisplayMode": str(mode[0]) if mode else "0"})
    if view:
        records.append({"RECORD": "41", "OwnerIndex": "0", "IsImageParameter": "T",
                        "Name": "LayoutDrawingSymbolModel1", "Text": VIEW})
        records.append({"RECORD": "30", "OwnerIndex": str(len(records) - 1), "FileName": picture,
                        "Corner.X": "10", "Corner.Y": "10"})
    for n in (1, 2, 3):
        records.append({"RECORD": "110", "UniqueID": f"UCP{n}", "Location.X": str(100 * n),
                        "Location.Y": "200",
                        **({"ConnectedBundlesUniqueIdsCount": "1", "ConnectedBundleUniqueId1": "UB1"}
                           if f"UCP{n}" in bundle else {})})
        records.append({"RECORD": "34", "OwnerIndex": str(len(records) - 1),
                        "Name": "Designator", "Text": f"CP{n}"})
    records.append({"RECORD": "120", "UniqueID": "UNC", "Designator": "NC1"})
    for i, uid in enumerate(wired, 1):
        records.append({"RECORD": "115", "Name": f"W{i}", "UniqueID": f"UW{i}",
                        "EndVertex1ConnectedObjectUniqueID": uid,
                        "EndVertex2ConnectedObjectUniqueID": "UNC"})
    if bundle:
        records.append({"RECORD": "111", "UniqueID": "UB1", "LengthLong": "1000000",
                        "EndVertex1ConnectedObjectUniqueID": bundle[0],
                        "EndVertex2ConnectedObjectUniqueID": bundle[1]})
    records += extra
    streams = {
        cp: [{"uid": u, "pin_count": len(p), "pins": list(p)} for u, p in conns.items()]
        for cp, conns in held.items()
    }
    streams.setdefault("UCP3", []).append({"uid": "UNC", "pin_count": 0, "pins": []})
    with (
        patch("harness_layout.extract_ole_records", return_value=[{}, *records]),
        patch("harness_layout.read_connection_point_streams", return_value=streams),
        patch("harness_layout.read_image_stats",
              return_value={picture: {"empty": False, "extent": None}}),
    ):
        return parse_ldrdoc("x.LdrDoc")


def points(layout):
    return {cp["designator"]: cp["pins"] for cp in layout["connection_points"]}


def renewed(pins=PLAIN):
    """The same pins after an update from the library."""
    return [("N" + p[0], *p[1:]) for p in pins]


class TestReadPins(unittest.TestCase):
    def test_pins_of_each_point(self):
        layout = make()
        self.assertEqual(points(layout), {"CP1": {"J1": ["1", "2"]}, "CP2": {"J1": ["3"]}, "CP3": {}})
        self.assertEqual(layout["connectors"][0]["connection_points"], ["CP1", "CP2"])

    def test_connector_on_one_point_has_no_list_of_points(self):
        layout = make(held={"UCP1": {"UJ1": ["P1", "P2", "P3"]}})
        self.assertNotIn("connection_points", layout["connectors"][0])
        self.assertEqual(points(layout)["CP1"], {"J1": ["1", "2", "3"]})

    def test_equal_designators_carry_their_part_then_their_name(self):
        pins = [("P1", "1", 1, "A"), ("P2", "1", 2, "A"), ("P3", "2", 2, "X"), ("P4", "2", 2, "Y"),
                ("P5", "3", 2, "Z")]
        layout = make(pins, {"UCP1": {"UJ1": ["P1", "P3", "P5"]}, "UCP2": {"UJ1": ["P2", "P4"]}})
        self.assertEqual(points(layout)["CP1"], {"J1": ["3", "1:1", "2:2:X"]})
        self.assertEqual(points(layout)["CP2"], {"J1": ["2:1", "2:2:Y"]})

    def test_alternate_display_mode_is_the_same_pin(self):
        pins = [("P1", "1", 1, "A", 0), ("P9", "1", 1, "A", 1)]
        layout = make(pins, {"UCP1": {"UJ1": ["P1", "P9"]}})
        self.assertEqual(points(layout)["CP1"], {"J1": ["1"]})

    def test_dead_ids_and_pins_on_two_points_are_reported(self):
        layout = make(held={"UCP1": {"UJ1": ["P1", "GONE"]}, "UCP2": {"UJ1": ["P1", "P2"]}})
        cp1 = layout["connection_points"][0]
        self.assertEqual(cp1["pins"], {"J1": ["1"]})
        self.assertEqual(cp1["dead_pin_ids"], {"J1": 1})
        self.assertEqual(layout["connectors"][0]["pins_on_several_points"], ["1"])
        self.assertEqual(layout["connectors"][0]["unassigned_pins"], ["3"])


class TestAssignPins(unittest.TestCase):
    def pin_records(self, spec):
        return [r for r in spec["records"] if r[0].startswith("CP") and r[0] != "CPOINT"]

    def test_pins_are_taken_from_the_other_point(self):
        spec = build_layout_spec(
            make(), connection_points=[{"designator": "CP2", "pins": {"J1": ["2", "3"]}}]
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(self.pin_records(spec), [
            ["CPPINCLEAR", "UJ1"],
            ["CPPIN", "UCP1", "UJ1", 1, 0, "1", ""],
            ["CPPIN", "UCP2", "UJ1", 1, 0, "2", ""],
            ["CPPIN", "UCP2", "UJ1", 1, 0, "3", ""],
        ])
        self.assertEqual(spec["expect"]["pins"], {"UJ1": {"UCP1": ["1"], "UCP2": ["2", "3"]}})
        self.assertEqual(spec["warnings"], [])

    def test_splitting_a_whole_connector_adds_the_new_point(self):
        spec = build_layout_spec(
            make(held={"UCP1": {"UJ1": ["P1", "P2", "P3"]}}),
            connection_points=[{"designator": "CP9", "x": 1, "y": 2, "pins": {"J1": [3]}}],
        )
        self.assertEqual(self.pin_records(spec)[0], ["CPASSIGN", "DES:CP9", "UJ1"])
        self.assertIn(["CPPIN", "DES:CP9", "UJ1", 1, 0, "3", ""], spec["records"])
        # sent with every run: the ids may be lost before the drawing is saved
        self.assertIn(["PINMEM", "DES:CP9", "UJ1", 1, 0, "3", ""], spec["pin_memory"])

    def test_all_pins_merge_a_split_connector(self):
        spec = build_layout_spec(
            make(), connection_points=[{"designator": "CP1", "pins": {"J1": "all"}}]
        )
        self.assertEqual(self.pin_records(spec)[0], ["CPUNASSIGN", "UCP2", "UJ1"])
        self.assertEqual(spec["expect"]["pins"], {"UJ1": {"UCP1": ["1", "2", "3"]}})
        self.assertEqual(spec["pin_memory"], [])

    def test_pins_left_on_no_point_are_a_warning(self):
        spec = build_layout_spec(
            make(), connection_points=[{"designator": "CP1", "pins": {"J1": ["1"]}}]
        )
        self.assertEqual(spec["errors"], [])
        self.assertIn("J1: pins 2 are on no connection point", spec["warnings"][0])

    def test_releasing_one_point_of_a_split_connector(self):
        # CP1 is not the last point that holds J1
        spec = build_layout_spec(
            make(), connection_points=[{"designator": "CP1", "release": ["J1"]}]
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(self.pin_records(spec), [["CPUNASSIGN", "UCP1", "UJ1"]])
        self.assertIn("pins 1, 2 are on no connection point", spec["warnings"][0])
        # and the repair must not give them to the point that is left
        self.assertEqual(spec["pin_memory"], [["PINMEM", "UCP2", "UJ1", 1, 0, "3", ""]])

    def test_whole_split_connector_on_one_point_is_refused(self):
        for cp in ("CP1", "CP2", "CP3"):
            spec = build_layout_spec(
                make(), connection_points=[{"designator": cp, "objects": ["J1"]}]
            )
            self.assertEqual(len(spec["errors"]), 1, cp)
            self.assertIn("split over CP1, CP2", spec["errors"][0])
        # with its pins named it is an assignment
        spec = build_layout_spec(
            make(),
            connection_points=[{"designator": "CP3", "objects": ["J1"], "pins": {"J1": ["1"]}}],
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(self.pin_records(spec)[0], ["CPASSIGN", "UCP3", "UJ1"])

    def test_whole_connector_after_releasing_one_of_its_points(self):
        """whichever point is released and whichever takes the connector, in this order"""
        for freed, taker in (("CP1", "CP2"), ("CP2", "CP1"), ("CP2", "CP3"), ("CP1", "CP3")):
            spec = build_layout_spec(make(), connection_points=[
                {"designator": freed, "release": ["J1"]},
                {"designator": taker, "objects": ["J1"]},
            ])
            self.assertEqual((spec["errors"], spec["warnings"]), ([], []), (freed, taker))
            self.assertEqual(spec["expect"]["pins"], {"UJ1": {f"U{taker}": ["1", "2", "3"]}})
            records = self.pin_records(spec)
            gone = {r[1] for r in records if r[0] == "CPUNASSIGN"}
            self.assertEqual(gone, {"UCP1", "UCP2"} - {f"U{taker}"})
            given = [(r[1], r[5]) for r in records if r[0] == "CPPIN"]
            self.assertEqual(given, [(f"U{taker}", p) for p in ("1", "2", "3")])

    def test_objects_after_pins_of_the_same_connector_is_refused(self):
        whole = {"UCP1": {"UJ1": ["P1", "P2", "P3"]}}
        first = {"pins": {"J1": "all"}}
        for held, entries in (
            (None, [{"designator": "CP1", **first}, {"designator": "CP2", "objects": ["J1"]}]),
            (whole, [{"designator": "CP2", **first}, {"designator": "CP1", "objects": ["J1"]}]),
            (None, [{"designator": "CP1", **first}, {"designator": "CP1", "release": ["J1"]},
                    {"designator": "CP2", "objects": ["J1"]}]),
        ):
            spec = build_layout_spec(make(held=held) if held else make(), connection_points=entries)
            self.assertTrue(any("both whole (objects) and by pins" in e for e in spec["errors"]),
                            (entries, spec["errors"]))

    def test_unsplit_connector_still_moves_whole(self):
        spec = build_layout_spec(
            make(held={"UCP1": {"UJ1": ["P1", "P2", "P3"]}}),
            connection_points=[{"designator": "CP2", "objects": ["J1"]}],
        )
        self.assertEqual(
            self.pin_records(spec), [["CPUNASSIGN", "UCP1", "UJ1"], ["CPASSIGN", "UCP2", "UJ1"]]
        )
        self.assertEqual(spec["pin_memory"], [])

    def test_wrong_pins_are_refused(self):
        two_parts = make([("P1", "1", 1, "A"), ("P2", "1", 2, "B")], {"UCP1": {"UJ1": ["P1", "P2"]}})
        cases = [
            (make(), [{"designator": "CP1", "pins": {"J1": ["9"]}}], "J1 has no pin '9'"),
            (make(), [{"designator": "CP1", "pins": {"X9": ["1"]}}], "no connector 'X9'"),
            (make(), [{"designator": "CP1", "pins": {"J1": []}}], "release takes J1"),
            (make(), [{"designator": "CP1", "pins": ["1"]}], "pins must be"),
            (two_parts, [{"designator": "CP1", "pins": {"J1": ["1"]}}], "give one of 1:1, 2:1"),
            (make(), [{"designator": "CP1", "pins": {"J1": ["1"]}},
                      {"designator": "CP2", "pins": {"J1": ["1", "3"]}}], "given to both CP1 and CP2"),
        ]
        for layout, items, text in cases:
            errors = build_layout_spec(layout, connection_points=items)["errors"]
            self.assertTrue(errors and text in errors[0], (text, errors))

    def test_bundle_to_a_split_connector_needs_its_point(self):
        spec = build_layout_spec(make(), bundles=[{"designator": "B1", "from": "J1", "to": "CP3"}])
        self.assertIn("CP1, CP2", spec["errors"][0])

    def test_moving_a_split_connector_moves_all_its_points(self):
        spec = build_layout_spec(make(), connectors=[{"designator": "J1", "x": 1100, "y": 1000}])
        moved = {r[1]: r[3:5] for r in spec["records"] if r[0] == "CPOINT"}
        self.assertEqual(moved, {"UCP1": [1100, 2000], "UCP2": [2100, 2000]})

    def unnamed(self, held):
        """The drawing with all points called "CP?" (never annotated)."""
        layout = make(held=held)
        for cp in layout["connection_points"]:
            cp["designator"] = "CP?"
        layout["connectors"][0]["connection_point"] = "CP?"
        return layout

    MOVE = [{"designator": "J1", "x": 1100, "y": 1000, "connection_point": {"x": 5000, "y": 6000}}]

    def test_given_position_of_an_unnamed_point_is_used(self):
        layout = self.unnamed({"UCP1": {"UJ1": ["P1", "P2", "P3"]}})
        spec = build_layout_spec(layout, connectors=self.MOVE)
        moved = {r[1]: r[3:5] for r in spec["records"] if r[0] == "CPOINT"}
        self.assertEqual(moved, {"UCP1": [5000, 6000]})
        self.assertEqual(spec["warnings"], [])

    def test_given_position_that_fits_no_single_point_is_reported(self):
        for held in (SPLIT, {}):
            spec = build_layout_spec(self.unnamed(held), connectors=self.MOVE)
            self.assertEqual(len(spec["warnings"]), 1)
            self.assertIn("connection_point x, y not used", spec["warnings"][0])


class TestCheckPins(unittest.TestCase):
    def test_collapsed_and_wrong_pins_are_problems(self):
        expect = build_layout_spec(make())["expect"]
        self.assertEqual(check_layout(make(renewed(), {
            "UCP1": {"UJ1": ["NP1", "NP2"]}, "UCP2": {"UJ1": ["NP3"]}}), expect)[0], [])
        collapsed = make(renewed(), {"UCP1": {"UJ1": ["NP1", "NP2", "NP3"]}, "UCP2": {"UJ1": []}})
        problems, _ = check_layout(collapsed, expect)
        self.assertEqual(len(problems), 2)
        self.assertIn("CP1: holds pins 1, 2, 3 of J1", problems[0])
        self.assertIn("CP2: holds pins none of J1", problems[1])

    def test_loose_wired_pin_of_a_partly_held_connector_names_the_way_out(self):
        for held, hint in (
            ({"UCP1": {"UJ1": ["P1", "P2"]}}, True),
            (SPLIT | {"UCP2": {"UJ1": []}}, True),
            ({}, False),  # held nowhere: a connection point has to hold it first
        ):
            problems, _ = check_layout(make(held=held, wired=("P3",)), {})
            self.assertEqual(len(problems), 1)
            self.assertIn("wired pins 3 are held by no connection point", problems[0])
            self.assertEqual('"pins": {"J1": [...]}' in problems[0], hint, problems)

    def test_new_pin_on_two_points_is_a_problem(self):
        two = make(held={"UCP1": {"UJ1": ["P1", "P2", "P3"]}, "UCP2": {"UJ1": ["P3"]}})
        whole = make(held={"UCP1": {"UJ1": ["P1", "P2", "P3"]}})
        problems, _ = check_layout(two, build_layout_spec(whole)["expect"], before=whole)
        self.assertEqual(len(problems), 1)
        self.assertIn("pins 3 are on several connection points", problems[0])
        # as the drawing had it: not this call's doing
        self.assertEqual(check_layout(two, build_layout_spec(two)["expect"], before=two)[0], [])


class TestPinMemory(unittest.TestCase):
    def test_connector_on_one_point_needs_no_memory(self):
        spec = build_layout_spec(make(held={"UCP1": {"UJ1": ["P1", "P2", "P3"]}}))
        self.assertEqual((spec["pin_memory"], spec["expect"]["pins"]), ([], {}))
        # nor one whose ids died: the repair gives its one point all pins
        spec = build_layout_spec(make(held={"UCP1": {"UJ1": ["X1", "X2"]}}))
        self.assertEqual((spec["pin_memory"], spec["expect"]["pins"]), ([], {}))

    def test_name_is_compared_only_where_it_decides(self):
        pins = [("P1", "1", 1, "A"), ("P2", "1", 1, "B"), ("P3", "2", 1, "C")]
        spec = build_layout_spec(make(pins, {"UCP1": {"UJ1": ["P1", "P3"]}, "UCP2": {"UJ1": ["P2"]}}))
        self.assertEqual(spec["pin_memory"], [
            ["PINMEM", "UCP1", "UJ1", 1, 0, "1", "=A"],
            ["PINMEM", "UCP1", "UJ1", 1, 0, "2", ""],
            ["PINMEM", "UCP2", "UJ1", 1, 0, "1", "=B"],
        ])

    def test_import_gives_back_only_what_it_lost(self):
        before = make()
        after = make(held={"UCP1": {"UJ1": ["P1"]}, "UCP2": {"UJ1": ["GONE"]}})
        self.assertEqual(harness_layout_pins.pins_lost_by_import(before, after), ([
            {"unique_id": "UCP1", "pins": {"UJ1": ["1", "2"]}},
            {"unique_id": "UCP2", "pins": {"UJ1": ["3"]}},
        ], []))
        self.assertEqual(harness_layout_pins.pins_lost_by_import(before, make()), ([], []))

    DOUBLE = {"UCP1": {"UJ1": ["P1", "P2"]}, "UCP2": {"UJ1": ["P1", "P3"]}}

    def test_a_pin_of_two_points_is_given_back_to_the_first(self):
        """an assignment gives a pin to one point; naming it for both is refused"""
        before = make(held=self.DOUBLE)
        for held, entries in (
            ({"UCP1": {"UJ1": []}, "UCP2": {"UJ1": []}},
             [{"unique_id": "UCP1", "pins": {"UJ1": ["1", "2"]}},
              {"unique_id": "UCP2", "pins": {"UJ1": ["3"]}}]),
            # only the second point lost a pin: the first keeps the shared one
            ({"UCP1": {"UJ1": ["P1", "P2"]}, "UCP2": {"UJ1": ["P1"]}},
             [{"unique_id": "UCP2", "pins": {"UJ1": ["3"]}}]),
        ):
            after = make(held=held)
            lost, notes = harness_layout_pins.pins_lost_by_import(before, after)
            self.assertEqual(lost, entries)
            self.assertEqual(len(notes), 1)
            self.assertIn("J1: pins 1 were on several connection points", notes[0])
            spec = build_layout_spec(after, connection_points=lost)
            self.assertEqual(spec["errors"], [])
            self.assertEqual(
                spec["expect"]["pins"], {"UJ1": {"UCP1": ["1", "2"], "UCP2": ["3"]}}
            )


class TestCableDrawnTwice(unittest.TestCase):
    """A cable drawn as several objects with one designator is one cable to Altium
    (HarnessBundlesSubLinesContentCollector groups them, case ignored)."""

    def layout(self, second="CB1"):
        kind = next(k for k, v in harness_layout.SYNCED_OBJECTS.items() if v == "cables")
        cable = {"RECORD": kind, "ConnectedWiresUniqueIdsCount": "1"}
        return make(
            held={"UCP1": {"UJ1": ["P1", "P2", "P3"]}},
            wired=("P1", "P2"),
            extra=[
                {**cable, "UniqueID": "UC1", "Designator": "CB1", "ConnectedWireUniqueId1": "UW1"},
                {**cable, "UniqueID": "UC2", "Designator": second, "ConnectedWireUniqueId1": "UW2"},
            ],
            bundle=("UCP1", "UCP3"),
        )

    def patched(self, second="CB1"):
        layout = self.layout(second)
        return layout, layout["bundles"][0]

    ALTIUM = ({"unique_id": "UB1", "lines": [
        {"name": "CB1 (W1, W2)", "wires": ["W1", "W2"]},
        {"name": "W1", "wires": ["W1"]}, {"name": "W2", "wires": ["W2"]}]},)

    def test_every_object_has_the_route_and_the_bundle_lists_it_once(self):
        for second in ("CB1", "cb1"):
            layout, _ = self.patched(second)
            self.assertEqual([c["route"] for c in layout["cables"]], [["UB1"], ["UB1"]])

    def test_bundle_content_is_the_union_of_the_objects(self):
        for second in ("CB1", "cb1"):
            layout, bundle = self.patched(second)
            bundle["wires"] = []  # a routed cable stands for its wires
            self.assertEqual(len(bundle["cables"]), 1)
            self.assertEqual(harness_layout.compare_bundle_content(layout, list(self.ALTIUM)), [])

    def test_a_missing_wire_is_still_found(self):
        layout, bundle = self.patched()
        bundle["wires"] = []
        theirs = [{"unique_id": "UB1", "lines": [{"name": "CB1 (W1)", "wires": ["W1"]}]}]
        self.assertEqual(
            harness_layout.compare_bundle_content(layout, theirs),
            ["bundle UB1: Altium does not route W2"],
        )


class TestToolKeepsTheSplit(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.doc = folder / "Test.LdrDoc"
        self.doc.write_bytes(b"")
        self.spec_file = folder / "spec.txt"
        self.layouts = []
        self.runs = []
        self.replies = {}

        async def bridge(command, params, *_):
            lines = self.spec_file.read_text(encoding="utf-8-sig").splitlines()[1:]
            kinds = {line.split("|")[0] for line in lines}
            self.runs.append(lines)
            kind = next((k for k in ("RELOADPROJECT", "RENDER", "SHOWVIEW", "VIEW") if k in kinds), "")
            reply = {"success": True, "saved": True, "not_found": [], **self.replies.get(kind, {})}
            return {"success": True, "result": reply}

        for p in (
            patch("harness_tools.parse_ldrdoc", side_effect=self.next_layout),
            patch("main.altium_bridge._execute_command_locked", AsyncMock(side_effect=bridge)),
            patch("harness_tools.HARNESS_LAYOUT_SPEC_FILE", self.spec_file),
            patch("main.BRIDGE_LOCK_FILE", folder / "bridge.lock"),
            patch("harness_tools._altium_bundle_check", AsyncMock(return_value={"checked": False})),
        ):
            p.start()
            self.addCleanup(p.stop)

    def next_layout(self, _path):
        return self.layouts.pop(0) if len(self.layouts) > 1 else self.layouts[0]

    async def edit(self, **kwargs):
        return json.loads(await harness_tools.edit_harness_layout(None, str(self.doc), **kwargs))

    MEMORY = ("PINMEM|UCP1|UJ1|1|0|1|", "PINMEM|UCP1|UJ1|1|0|2|", "PINMEM|UCP2|UJ1|1|0|3|")
    KEPT = {"UCP1": {"UJ1": ["NP1", "NP2"]}, "UCP2": {"UJ1": ["NP3"]}}

    async def test_rerender_sends_the_split_with_the_repair(self):
        rendered = make(renewed(), view=True, picture="B.png")
        self.layouts = [make(view=True), rendered, make(renewed(), self.KEPT, view=True, picture="B.png")]
        out = await self.edit(rerender_views=["J1"])
        self.assertTrue(out["success"], out)
        self.assertEqual(self.runs[1:3], [["RENDER|UJ1"], ["SHOWVIEW|UJ1"]])
        self.assertEqual(self.runs[3], list(self.MEMORY))

    async def test_a_collapsed_split_is_not_reported_as_done(self):
        rendered = make(renewed(), view=True, picture="B.png")
        all_on_one = {"UCP1": {"UJ1": ["NP1", "NP2", "NP3"]}, "UCP2": {"UJ1": []}}
        self.layouts = [make(view=True), rendered,
                        make(renewed(), all_on_one, view=True, picture="B.png")]
        out = await self.edit(rerender_views=["J1"])
        self.assertFalse(out["success"])
        self.assertIn("CP2: holds pins none of J1", " ".join(out["problems"]))
        self.assertEqual(out["pins_to_give_back"], [
            {"unique_id": "UCP1", "pins": {"UJ1": ["1", "2"]}},
            {"unique_id": "UCP2", "pins": {"UJ1": ["3"]}},
        ])

    async def test_split_that_cannot_be_restored_is_refused_before_a_write(self):
        twins = [("P1", "1", 1, "A"), ("P2", "1", 1, "A")]
        unknown = {"UCP1": {"UJ1": ["P1"]}, "UCP2": {"UJ1": ["GONE"]}}
        cases = [
            (make(twins, {"UCP1": {"UJ1": ["P1"]}, "UCP2": {"UJ1": ["P2"]}}, view=True),
             "cannot be told apart"),
            (make(held=unknown, view=True), "CP2 names pins that no longer exist"),
        ]
        for layout, text in cases:
            self.layouts = [layout]
            out = await self.edit(rerender_views=["J1"])
            self.assertIn(text, " ".join(out["errors"]))
        # without a view yet, view "physical" renders one
        self.layouts = [make(held=unknown)]
        out = await self.edit(connectors=[{"designator": "J1", "view": "physical"}])
        self.assertIn("no longer exist", " ".join(out["errors"]))
        self.assertEqual(self.runs, [])

    async def test_failed_project_reload_still_gives_the_pins_back(self):
        """the first run releases the pins of a connector that gets a new view and
        saves; a stop after it would lose the split for good"""
        self.replies = {
            "VIEW": {"render_pending": ["UJ1"]},
            "RELOADPROJECT": {"success": False, "saved": False, "error": "project not reloaded"},
        }
        self.layouts = [make(), make()]
        out = await self.edit(connectors=[{"designator": "J1", "view": "physical"}])
        self.assertFalse(out["success"])
        self.assertEqual(self.runs[-1], list(self.MEMORY))

    async def test_view_that_could_not_be_queued_still_gives_the_pins_back(self):
        self.replies = {"VIEW": {"success": False, "render_pending": [],
                                 "not_found": ["physical_view_not_rendered:save or close first: a"]}}
        self.layouts = [make(), make()]
        out = await self.edit(connectors=[{"designator": "J1", "view": "physical"}])
        self.assertFalse(out["success"])
        self.assertEqual(len(self.runs), 2)
        self.assertEqual(self.runs[-1], list(self.MEMORY))

    async def test_a_split_lost_from_the_file_is_handed_to_the_caller(self):
        """the pins were released and saved, then Altium stopped answering"""
        released = make(held={"UCP1": {"UJ1": []}, "UCP2": {"UJ1": []}})
        self.replies = {"VIEW": {"render_pending": ["UJ1"]}}
        self.layouts = [make(), released]
        real = harness_tools.altium_bridge._execute_command_locked.side_effect

        async def stops(command, params, *rest):
            if self.runs:
                self.runs.append("no answer")
                return {"success": False, "error": "not executed"}
            return await real(command, params, *rest)

        harness_tools.altium_bridge._execute_command_locked.side_effect = stops
        out = await self.edit(connectors=[{"designator": "J1", "view": "physical"}])
        self.assertFalse(out["success"])
        self.assertEqual(self.runs[1:], ["no answer"])  # not tried again
        self.assertEqual(out["pins_to_give_back"], [
            {"unique_id": "UCP1", "pins": {"UJ1": ["1", "2"]}},
            {"unique_id": "UCP2", "pins": {"UJ1": ["3"]}},
        ])
        # and the next call accepts them
        spec = build_layout_spec(released, connection_points=out["pins_to_give_back"])
        self.assertEqual(spec["errors"], [])
        self.assertEqual(spec["expect"]["pins"], {"UJ1": {"UCP1": ["1", "2"], "UCP2": ["3"]}})

    async def test_a_refused_command_has_nothing_to_give_back(self):
        harness_tools.altium_bridge._execute_command_locked.side_effect = None
        harness_tools.altium_bridge._execute_command_locked.return_value = {
            "success": False, "error": "Altium shows a dialog"}
        self.layouts = [make()]
        out = await self.edit(connection_points=[
            {"designator": "CP9", "x": 10, "y": 20, "pins": {"J1": ["2"]}}])
        self.assertEqual(out, {"success": False, "error": "Altium shows a dialog"})

    async def test_an_unsaved_render_leaves_the_split_in_the_file(self):
        self.replies = {"RENDER": {"success": False, "saved": False, "view_only": True,
                                   "error": "document was not saved"}}
        self.layouts = [make(view=True)]
        out = await self.edit(rerender_views=["J1"])
        self.assertFalse(out["saved"])
        self.assertTrue(out["view_only"])
        self.assertNotIn("pins_to_give_back", out)

    async def test_reader_tool_drops_the_private_keys(self):
        self.layouts = [make()]
        text = await harness_tools.get_harness_data(None, str(self.doc))
        data = json.loads(text)
        self.assertNotIn('"_', text)
        self.assertEqual(data["connection_points"][0]["pins"], {"J1": ["1", "2"]})


if __name__ == "__main__":
    unittest.main()
