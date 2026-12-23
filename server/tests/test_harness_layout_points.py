"""Parameters, physical model and shields of a layout drawing's connection points: read,
written with edit_harness_layout and read back. Synthetic records and a simulated bridge;
nothing reaches Altium.

Run from server/:  python -m unittest tests.test_harness_layout_points -v
"""

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import harness_tools
from harness_drawing import layout_content_mils  # noqa: E402
from harness_fixture import write_wirdoc
from harness_layout import build_layout_spec, check_layout, parse_ldrdoc

VIEW = (
    "ViewName=Clip|ViewType=ePhysicalView|ViewSide=eTopView|Rotation=eRotate0|Zoom=2|"
    "MainModel=True|AssociatedPartUniqueId={part}"
)
HELD = {"UCP1": ["UJ1"], "UCP2": ["USH1"]}


def records(params=(), view_part="UCLIP", shields=(("USH1", "SH1", 1), ("USH2", "SH2", 0))):
    """J1 (one pin) on CP1, CP1 -- B1 -- CP2; W1 runs from J1.1 to the pin of shield SH1
    (with connection); SH2 is a plain shield. CP1 has a clip as associated part, its
    picture, and `params` (name, text, hidden, x, y: the place is optional)."""
    out = [
        {"RECORD": "106", "UniqueID": "UJ1"},
        {"RECORD": "34", "OwnerIndex": "0", "Name": "Designator", "Text": "J1"},
        {"RECORD": "113", "OwnerIndex": "0", "UniqueID": "P1", "Designator": "1"},
        {"RECORD": "110", "UniqueID": "UCP1", "ConnectedBundlesUniqueIdsCount": "1",
         "ConnectedBundleUniqueId1": "UB1"},
        {"RECORD": "34", "OwnerIndex": "3", "Name": "Designator", "Text": "CP1",
         "Location.X": "10", "Location.Y": "20"},
        {"RECORD": "41", "OwnerIndex": "3", "IsImageParameter": "T", "IsHidden": "T",
         "Name": "LayoutDrawingSymbolModel1", "Text": VIEW.format(part=view_part)},
        {"RECORD": "30", "OwnerIndex": "5", "FileName": "clip.png", "Corner.X": "10",
         "Corner.Y": "10"},
        {"RECORD": "125", "OwnerIndex": "3"},
        {"RECORD": "106", "OwnerIndex": "7", "UniqueID": "UCLIP", "DesignItemId": "CLIP-1"},
        {"RECORD": "41", "OwnerIndex": "8", "Name": "Material", "Text": "PA66"},
        {"RECORD": "110", "UniqueID": "UCP2", "Location.X": "100",
         "ConnectedBundlesUniqueIdsCount": "1", "ConnectedBundleUniqueId1": "UB1"},
        {"RECORD": "34", "OwnerIndex": "10", "Name": "Designator", "Text": "CP2",
         "Location.X": "110", "Location.Y": "20"},
        {"RECORD": "111", "UniqueID": "UB1", "LengthLong": "1000000", "LocationCount": "2",
         "X2": "100", "EndVertex1ConnectedObjectUniqueID": "UCP1",
         "EndVertex2ConnectedObjectUniqueID": "UCP2"},
        {"RECORD": "34", "OwnerIndex": "12", "Name": "Designator", "Text": "B1",
         "Location.X": "50", "Location.Y": "5"},
        {"RECORD": "115", "UniqueID": "UW1", "Name": "W1",
         "EndVertex1ConnectedObjectUniqueID": "P1", "EndVertex2ConnectedObjectUniqueID": "USH1"},
    ]
    for uid, name, style in shields:
        out.append({"RECORD": "121", "UniqueID": uid, "Designator": name,
                    **({"Style": str(style), "ConnectedPinWiresUniqueIdsCount": "1",
                        "ConnectedPinWireUniqueId1": "UW1"} if style else {})})
    for name, text, hidden, *place in params:
        out.append({"RECORD": "41", "OwnerIndex": "3", "Name": name, "Text": text,
                    **{f"Location.{a}": str(v) for a, v in zip("XY", place)},
                    **({"IsHidden": "T"} if hidden else {})})
    # a record's own separator is stored as byte 8E inside a field
    return [{k: v.replace("|", "\u017d") for k, v in rec.items()} for rec in out]


def read(held=None, extent=None, **kwargs):
    """parse_ldrdoc output of records(); held: {point: [object ids]}."""
    streams = {
        cp: [{"uid": u, "pin_count": int(u == "UJ1"), "pins": ["P1"] if u == "UJ1" else []}
             for u in uids]
        for cp, uids in (HELD if held is None else held).items()
    }
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch("harness_layout.read_connection_point_streams", return_value=streams),
        patch("harness_layout.read_image_stats",
              return_value={"clip.png": {"empty": False, "extent": extent}}),
    ):
        return parse_ldrdoc(write_wirdoc(Path(tmp) / "x.LdrDoc", records(**kwargs)))


def point(layout, name="CP1"):
    return next(cp for cp in layout["connection_points"] if cp["designator"] == name)


def spec_of(layout, *points, **more):
    return build_layout_spec(layout, connection_points=list(points), **more)


def kinds(spec, *names):
    return [r for r in spec["records"] if r[0] in names]


class TestRead(unittest.TestCase):
    def test_a_hidden_parameter_is_no_text_a_shown_one_is_both(self):
        cp = point(read(params=[("Shrink Length", "25 mm", True), ("Zone", "A", False, 40, 60),
                                ("Empty", "", True)]))
        self.assertEqual(
            cp["parameters"], {"Shrink Length": "25 mm", "Zone": "A", "Empty": ""}
        )
        self.assertEqual(sorted(cp["texts"]), ["Designator", "Zone"])
        self.assertEqual((cp["texts"]["Zone"]["x"], cp["texts"]["Zone"]["y"]), (40, 60))
        self.assertEqual(point(read(), "CP2")["parameters"], {})

    def test_a_shown_parameter_counts_in_the_drawings_extent(self):
        def rects(hidden):
            layout = read(params=[("Zone", "A", hidden, -500, 900)])
            return dict(layout_content_mils(layout))

        self.assertEqual(rects(False)["text CP1 Zone"][:2], (-5000, 9000))
        self.assertNotIn("text CP1 Zone", rects(True))

    def test_the_part_of_a_point_keeps_its_own_parameters(self):
        cp = point(read())
        self.assertEqual(cp["associated_parts"][0]["parameters"], {"Material": "PA66"})
        self.assertEqual(cp["parameters"], {})

    def test_the_kind_of_a_point_part_reads_the_newer_keys(self):
        for props, kind in (
            ({}, "standard"),
            ({"ComponentKind": "5"}, "standard_no_bom"),
            ({"ComponentKind": "0", "ComponentKindVersion2": "5"}, "standard_no_bom"),
            ({"ComponentKind": "0", "ComponentKindVersion3": "6"}, "jumper"),
        ):
            recs = records()
            recs[8].update(props)
            with self.subTest(props), patch(f"{__name__}.records", return_value=recs):
                (part,) = point(read())["associated_parts"]
                self.assertEqual(part["component_kind"], kind)

    def test_a_shown_parameter_at_the_sheet_origin_is_still_reported(self):
        shown = read(params=[("Zone", "A", False)])["texts_at_origin"]
        hidden = read(params=[("Zone", "A", True)])["texts_at_origin"]
        self.assertEqual(set(shown) - set(hidden), {"CP1.Zone"})

    def test_physical_model_is_a_view_not_a_text(self):
        cp = point(read(extent=(0.5, 0.25)))
        self.assertNotIn("LayoutDrawingSymbolModel1", {**cp["texts"], **cp["parameters"]})
        (view,) = cp["views"]
        self.assertEqual((view["name"], view["zoom"], view["main"]), ("Clip", "2", True))
        self.assertTrue(view["hidden"])
        self.assertEqual(view["associated_part"], "CLIP-1")
        self.assertEqual(view["image"]["file_name"], "clip.png")
        # how Altium turns a point's picture is not modelled
        self.assertNotIn("content_half", view["image"])
        self.assertEqual(point(read(), "CP2")["views"], [])

    def test_view_of_a_part_that_is_gone(self):
        self.assertIsNone(point(read(view_part="GONE"))["views"][0]["associated_part"])

    def test_shields_of_a_point(self):
        layout = read(held={"UCP1": ["UJ1"], "UCP2": ["USH1", "USH2"]})
        self.assertEqual(point(layout, "CP2")["shields"], ["SH1"])
        self.assertEqual(point(layout)["shields"], [])
        sh1, sh2 = layout["shields"]
        self.assertEqual((sh1["style"], sh1["drain_wires"], sh1["connection_point"]),
                         (1, ["W1"], "CP2"))
        self.assertEqual((sh2["style"], sh2["drain_wires"]), (0, []))

    def test_shields_sharing_a_designator_are_named_by_id(self):
        layout = read(shields=(("USH1", "SH1", 1), ("USH3", "SH1", 1)))
        self.assertEqual(point(layout, "CP2")["shields"], ["USH1"])

    def test_a_drain_wire_is_routed_once_a_point_holds_its_shield(self):
        self.assertEqual(read()["wires"][0]["route"], ["B1"])
        free = read(held={"UCP1": ["UJ1"]})
        self.assertIsNone(free["wires"][0]["route"])

    def test_a_drain_wire_follows_the_route_its_shields_wires_share(self):
        """No point holds SH1, but its wire W2 runs J1.1 - B1 - SP1."""
        recs = records()
        shield = next(r for r in recs if r.get("UniqueID") == "USH1")
        recs += [
            {"RECORD": "116", "UniqueID": "USP1", "Designator": "SP1"},
            {"RECORD": "115", "UniqueID": "UW2", "Name": "W2",
             "EndVertex1ConnectedObjectUniqueID": "P1",
             "EndVertex2ConnectedObjectUniqueID": "USP1"},
        ]
        held = {"UCP1": ["UJ1"], "UCP2": ["USP1"]}
        for wires, route in ((), None), (("UW2",), ["B1"]):
            shield["ConnectedWiresUniqueIdsCount"] = str(len(wires))
            shield.update({f"ConnectedWireUniqueId{n}": u for n, u in enumerate(wires, 1)})
            with self.subTest(wires), patch(f"{__name__}.records", return_value=recs):
                layout = read(held=held)
                routes = {w["designator"]: w["route"] for w in layout["wires"]}
                self.assertEqual(routes, {"W1": route, "W2": ["B1"]})
                self.assertEqual(point(layout, "CP2")["shields"], [])


class TestParameterSpec(unittest.TestCase):
    def setUp(self):
        self.layout = read(params=[("Zone", "A", True)])

    def test_records_for_an_existing_point(self):
        spec = spec_of(self.layout, {
            "designator": "CP1", "parameters": {"Shrink Length": "25 mm", "Count": 2},
            "blank_parameters": ["Note"], "delete_parameters": ["zone"]})
        self.assertEqual(spec["errors"], [])
        self.assertEqual(kinds(spec, "OBJPARAM", "OBJDELPARAM"), [
            ["OBJPARAM", "UCP1", "Shrink Length", "25 mm"],
            ["OBJPARAM", "UCP1", "Count", "2"],
            ["OBJPARAM", "UCP1", "Note", ""],
            ["OBJDELPARAM", "UCP1", "zone"],
        ])

    def test_new_point_is_created_before_its_parameters(self):
        spec = spec_of(self.layout, {"designator": "CP9", "x": 100, "y": 100,
                                     "parameters": {"Zone": "B"}})
        self.assertEqual([r[0] for r in spec["records"]], ["CPOINT", "OBJPARAM"])
        self.assertEqual(spec["records"][1], ["OBJPARAM", "DES:CP9", "Zone", "B"])

    def test_names_altium_drops_or_keeps_elsewhere_are_refused(self):
        for name, hint in (("designator", "new_designator"), ("Comment", "drops"),
                           ("Description", "drops"), ("PinUniqueId", "drops")):
            for key, value in (("parameters", {name: "x"}), ("blank_parameters", [name]),
                               ("delete_parameters", [name])):
                with self.subTest(name=name, key=key):
                    spec = spec_of(self.layout, {"designator": "CP1", key: value})
                    self.assertEqual(len(spec["errors"]), 1, spec["errors"])
                    self.assertIn(hint, spec["errors"][0])
                    self.assertEqual(kinds(spec, "OBJPARAM", "OBJDELPARAM"), [])

    def test_bad_requests(self):
        for item in ({"parameters": ["Zone"]}, {"blank_parameters": "Zone"},
                     {"delete_parameters": "Zone"},
                     {"parameters": {"Zone": "B"}, "delete_parameters": ["zone"]},
                     {"parameters": {"Zone": "B", "ZONE": "C"}}):
            with self.subTest(item=item):
                spec = spec_of(self.layout, {"designator": "CP1", **item})
                self.assertEqual(len(spec["errors"]), 1, spec["errors"])

    def test_empty_values_and_missing_names_are_warnings(self):
        spec = spec_of(self.layout, {"designator": "CP1", "parameters": {"Zone": ""},
                                     "delete_parameters": ["Nope"]})
        self.assertEqual(spec["errors"], [])
        self.assertIn("blank_parameters", spec["warnings"][0])
        self.assertIn("no parameter 'Nope'", spec["warnings"][1])

    def test_a_parameter_text_can_be_placed(self):
        spec = spec_of(self.layout, {
            "designator": "CP1", "parameters": {"New": "1"},
            "texts": {"zone": {"x": 100, "y": 200, "hidden": False}, "New": {"hidden": False}}})
        self.assertEqual(spec["errors"], [])
        self.assertEqual([r[1:3] for r in kinds(spec, "TEXT")],
                         [["UCP1", "Zone"], ["UCP1", "New"]])
        bad = spec_of(self.layout, {"designator": "CP1", "texts": {"Other": [1, 2]}})
        self.assertIn("no text 'Other'", bad["errors"][0])

    def test_read_back(self):
        spec = spec_of(self.layout, {
            "designator": "CP1", "parameters": {"Shrink": "25"},
            "blank_parameters": ["Note"], "delete_parameters": ["Zone"]})

        def problems(*params):
            return check_layout(read(params=params), spec["expect"])[0]

        good = [("Shrink", "25", True), ("Note", "", True)]
        self.assertEqual(problems(*good), [])
        self.assertIn("'26' in the saved drawing, not '25'",
                      problems(("Shrink", "26", True), good[1])[0])
        self.assertIn("no parameter 'Note'", problems(good[0])[0])
        self.assertIn("'Zone' is still", problems(*good, ("Zone", "A", True))[0])

    def test_two_entries_for_one_point_are_both_read_back(self):
        def problems(entries, *params):
            spec = spec_of(self.layout, *({"designator": "CP1", **e} for e in entries))
            self.assertEqual(spec["errors"], [])
            return check_layout(read(params=params), spec["expect"])[0]

        two = [{"parameters": {"A": "1"}}, {"parameters": {"B": "2"}}]
        self.assertEqual(problems(two, ("A", "1", True), ("B", "2", True)), [])
        self.assertIn("no parameter 'A'", problems(two, ("B", "2", True))[0])
        # the later entry counts, whatever the case of the name
        back = [{"delete_parameters": ["Zone"]}, {"parameters": {"ZONE": "B"}}]
        self.assertEqual(problems(back, ("ZONE", "B", True)), [])
        self.assertEqual(len(problems(back)), 1)
        away = [{"parameters": {"zone": "B"}}, {"delete_parameters": ["Zone"]}]
        self.assertEqual(problems(away), [])
        self.assertEqual(len(problems(away, ("Zone", "B", True))), 1)
        again = [{"parameters": {"zone": "B"}}, {"parameters": {"Zone": "C"}}]
        self.assertEqual(problems(again, ("Zone", "C", True)), [])

    def test_read_back_of_a_new_point(self):
        spec = spec_of(self.layout, {"designator": "CP9", "x": 1, "y": 1,
                                     "parameters": {"Zone": "B"}})
        self.assertEqual(check_layout(self.layout, spec["expect"])[0],
                         ["connection point CP9: not in the saved drawing"])


class TestShieldSpec(unittest.TestCase):
    def setUp(self):
        self.layout = read()

    def test_a_shield_moves_from_its_point(self):
        spec = spec_of(self.layout, {"designator": "CP1", "shields": ["SH1"]})
        self.assertEqual(spec["errors"], [])
        self.assertEqual(kinds(spec, "CPASSIGN", "CPUNASSIGN"),
                         [["CPUNASSIGN", "UCP2", "USH1"], ["CPASSIGN", "UCP1", "USH1"]])
        moved = read(held={"UCP1": ["UJ1", "USH1"]})
        self.assertEqual(check_layout(moved, spec["expect"])[0], [])
        self.assertIn("shield SH1: held by CP2 in the saved drawing, not CP1",
                      check_layout(self.layout, spec["expect"])[0])

    def test_new_point_and_shield_by_id(self):
        layout = read(held={"UCP1": ["UJ1"]})
        spec = spec_of(layout, {"designator": "CP9", "x": 1, "y": 1, "shields": ["USH1"]})
        self.assertEqual(kinds(spec, "CPASSIGN", "CPUNASSIGN"), [["CPASSIGN", "DES:CP9", "USH1"]])

    def test_a_shield_already_there_changes_nothing(self):
        for key in ("shields", "objects"):
            spec = spec_of(self.layout, {"designator": "CP2", key: ["SH1"]})
            self.assertEqual(spec["errors"], [])
            self.assertEqual(kinds(spec, "CPASSIGN", "CPUNASSIGN"), [])

    def test_release_names_the_shield_by_its_id(self):
        spec = spec_of(self.layout, {"designator": "CP2", "release": ["SH1"]})
        self.assertEqual(spec["errors"], [])
        self.assertEqual(kinds(spec, "CPASSIGN", "CPUNASSIGN"), [["CPUNASSIGN", "UCP2", "USH1"]])
        self.assertIn("not no connection point", check_layout(self.layout, spec["expect"])[0][0])
        self.assertEqual(check_layout(read(held={"UCP1": ["UJ1"]}), spec["expect"])[0], [])

    def test_release_of_a_shield_an_earlier_entry_took_away(self):
        take = {"designator": "CP1", "shields": ["SH1"]}
        for name in ("SH1", "USH1"):
            free = {"designator": "CP2", "release": [name]}
            for points in ([take, free], [free, take]):
                with self.subTest(points=points):
                    spec = spec_of(self.layout, *points)
                    self.assertEqual(spec["errors"], [])
                    self.assertEqual(kinds(spec, "CPASSIGN", "CPUNASSIGN"), [
                        ["CPUNASSIGN", "UCP2", "USH1"], ["CPASSIGN", "UCP1", "USH1"]])

    def test_refusals(self):
        twins = read(shields=(("USH1", "SH1", 1), ("USH3", "SH1", 1)))
        for layout, points, why in (
            (self.layout, [{"designator": "CP1", "shields": ["SH2"]}], "without connection"),
            (self.layout, [{"designator": "CP1", "shields": ["SH7"]}], "no shield 'SH7'"),
            (self.layout, [{"designator": "CP1", "shields": "SH1"}], "must be a list"),
            (self.layout, [{"designator": "CP1", "objects": ["SH1"]}], '"shields"'),
            (self.layout, [{"designator": "CP1", "release": ["SH1"]}], "does not hold 'SH1'"),
            (self.layout, [{"designator": "CP1", "shields": ["SH1"]},
                           {"designator": "CP2", "shields": ["SH1"]}], "both"),
            (twins, [{"designator": "CP1", "shields": ["SH1"]}], "unique_id"),
        ):
            with self.subTest(points=points):
                errors = spec_of(layout, *points)["errors"]
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(why, errors[0])

    def test_a_point_holding_a_shield_is_not_deleted(self):
        spec = build_layout_spec(self.layout, delete=["CP2"])
        self.assertIn("holds ['SH1']", spec["errors"][0])


class TestPointsThatGoOrStay(unittest.TestCase):
    def test_merge_names_the_parameters_that_go_with_the_point(self):
        layout = read(held={}, params=[("Zone", "A", True)])
        second = {**copy.deepcopy(layout["bundles"][0]), "designator": "B2", "unique_id": "UB2",
                  "end1_uid": "UCP2", "end2_uid": "UCP1", "points": [100, 0, 0, 0]}
        layout["bundles"].append(second)
        spec = build_layout_spec(layout, merge_bundles=[{"connection_point": "CP1"}])
        self.assertEqual(spec["errors"], [])
        text = " ".join(spec["warnings"])
        self.assertIn("connection point CP1", text)
        self.assertIn("Zone", text)
        self.assertIn("CLIP-1", text)

    def test_moving_edits_the_point_in_place(self):
        layout = read(params=[("Zone", "A", True)])
        spec = spec_of(layout, {"designator": "CP1", "x": 500, "y": 500})
        self.assertEqual({r[0] for r in spec["records"]}, {"CPOINT", "BUNDLE"})
        self.assertEqual(kinds(spec, "CPOINT")[0][1], "UCP1")


class TestTool(unittest.IsolatedAsyncioTestCase):
    async def edit(self, before, after, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            doc = write_wirdoc(Path(tmp) / "T.LdrDoc", records())
            self.spec_file = Path(tmp) / "spec.txt"
            bridge = AsyncMock(return_value={
                "success": True, "result": {"success": True, "saved": True, "not_found": []}})
            with (
                patch("harness_tools.parse_ldrdoc", side_effect=[before, after]),
                patch("main.altium_bridge._execute_command_locked", bridge),
                patch("main.BRIDGE_LOCK_FILE", Path(tmp) / "bridge.lock"),
                patch("harness_tools.HARNESS_LAYOUT_SPEC_FILE", self.spec_file),
                patch("harness_tools._altium_bundle_check",
                      AsyncMock(return_value={"checked": False})),
            ):
                out = json.loads(await harness_tools.edit_harness_layout(
                    None, document_path=str(doc), **kwargs))
            self.lines = (self.spec_file.read_text(encoding="utf-8-sig").splitlines()
                          if self.spec_file.exists() else [])
        return out

    async def test_a_saved_parameter_is_success_a_lost_one_is_not(self):
        points = [{"designator": "CP1", "parameters": {"Shrink|Length": "25"}}]
        good = await self.edit(read(), read(params=[("Shrink|Length", "25", True)]),
                               connection_points=points)
        self.assertTrue(good["success"], good)
        self.assertIn("OBJPARAM|UCP1|Shrink%7CLength|25", self.lines)
        lost = await self.edit(read(), read(), connection_points=points)
        self.assertFalse(lost["success"])
        self.assertIn("no parameter 'Shrink|Length'", lost["problems"][0])

    async def test_a_shield_is_read_back(self):
        free = read(held={"UCP1": ["UJ1"]})
        points = [{"designator": "CP2", "shields": ["SH1"]}]
        good = await self.edit(free, read(), connection_points=points)
        self.assertTrue(good["success"], good)
        self.assertIn("CPASSIGN|UCP2|USH1", self.lines)
        lost = await self.edit(free, free, connection_points=points)
        self.assertFalse(lost["success"])

    async def test_get_harness_data_gives_a_points_view_and_texts_in_mils(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = write_wirdoc(Path(tmp) / "T.LdrDoc",
                               records(params=[("Zone", "A", False, 40, 60)]))
            with patch("harness_layout.read_image_stats", return_value={}):
                data = json.loads(await harness_tools.get_harness_data(None, str(doc)))
        cp = point(data)
        image = cp["views"][0]["image"]
        self.assertEqual([image[k] for k in ("x1", "y1", "x2", "y2")], [0, 0, 100, 100])
        self.assertEqual((cp["texts"]["Zone"]["x"], cp["texts"]["Zone"]["y"]), (400, 600))

    async def test_get_harness_data_hides_the_edit_tools_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = write_wirdoc(Path(tmp) / "T.LdrDoc", records(params=[("Zone", "A", True)]))
            with patch("harness_layout.read_image_stats", return_value={}):
                data = json.loads(await harness_tools.get_harness_data(None, str(doc)))
        cp = point(data)
        self.assertEqual(cp["parameters"], {"Zone": "A"})
        self.assertEqual([k for k in cp if k.startswith("_")], [])


if __name__ == "__main__":
    unittest.main()
