"""Unit tests for harness_layout (layout drawing spec builder and checks) and
the edit_harness_layout tool. Synthetic layouts only (parse_ldrdoc output
shape, coordinates in DXP units = 10 mils); nothing reaches Altium.

Run from server/:  python -m unittest tests.test_harness_layout -v
"""

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import harness_layout  # noqa: E402
from harness_fixture import write_wirdoc  # noqa: E402
from harness_layout import (
    _follow_end,
    _wire_length,
    build_layout_spec,
    check_layout,
    check_wire_lengths,
    coord_to_mm,
    mm_to_coord,
    parse_ldrdoc,
    unrouted_reasons,
)


def _cp(des, uid, x, y, objects=(), bundles=()):
    return {
        "designator": des,
        "location": {"x": x, "y": y},
        "orientation": 0,
        "style": "circle",
        "show_name": True,
        "unique_id": uid,
        "designator_location": {"x": x + 20, "y": y + 40},
        "objects": list(objects),
        "bundles": list(bundles),
    }


def _bundle(des, uid, points, end1, end2, cp1, cp2):
    return {
        "designator": des,
        "comment": "",
        "points": points,
        "length": {"mils": 1000.0, "mm": 25.4},
        "drawn_length": {"mils": 1000.0, "mm": 25.4},
        "length_set_manually": False,
        "show_break_symbol": False,
        "line_width": 1,
        "unique_id": uid,
        "end1_uid": end1,
        "end2_uid": end2,
        "end1_connection_point": cp1,
        "end2_connection_point": cp2,
        "wires": [],
    }


def _view(main=True, hidden=False, rendered=True):
    """A connector view (image parameter) as parse_ldrdoc reports it."""
    return {
        "name": "Top",
        "type": "ePhysicalView",
        "side": "eTopView",
        "rotation": "eRotate0",
        "zoom": "1",
        "main": main,
        "hidden": hidden,
        "image": {"x1": 0, "y1": 0, "x2": 100, "y2": 100} if rendered else None,
    }


def _len(mm):
    return {"mils": mm / 0.0254, "mm": mm}


def _wire(des, uid, length_type="calculated", fixed_mm=0, user_mm=0, offset_mm=0):
    return {
        "designator": des,
        "unique_id": uid,
        "length_type": length_type,
        "fixed_length": _len(fixed_mm),
        "user_length": _len(user_mm),
        "length_offset": _len(offset_mm),
    }


def make_layout():
    """J1 (CP_J1 at 1000,1000) -- B1 -- CP1 (1200,1200, holds SP1) ; P1 and
    its CP_P1 at 2000,1200 with no bundle; COV1 on B1; label L1; SP2 free."""
    return {
        "connectors": [
            {
                "designator": "J1",
                "location": {"x": 950, "y": 1000},
                "orientation": 0,
                "mirrored": False,
                "unique_id": "UJ1",
                "connection_point": "CP_J1",
                "views": [],
            },
            {
                "designator": "P1",
                "location": {"x": 2050, "y": 1200},
                "orientation": 0,
                "mirrored": False,
                "unique_id": "UP1",
                "connection_point": "CP_P1",
                "views": [_view()],
            },
        ],
        "connection_points": [
            _cp("CP_J1", "UCPJ1", 1000, 1000, ["J1"], ["B1"]),
            _cp("CP1", "UCP1", 1200, 1200, ["SP1"], ["B1"]),
            _cp("CP_P1", "UCPP1", 2000, 1200, ["P1"]),
        ],
        "bundles": [
            _bundle(
                "B1",
                "UB1",
                [1000, 1000, 1200, 1000, 1200, 1200],
                "UCPJ1",
                "UCP1",
                "CP_J1",
                "CP1",
            )
        ],
        "coverings": [
            {
                "designator": "COV1",
                "unique_id": "UCOV1",
                "items": ["B1"],
            }
        ],
        "layout_labels": [
            {
                "designator": "L1",
                "text": "OLD",
                "location": {"x": 1500, "y": 1500},
                "unique_id": "UL1",
            }
        ],
        "splices": [
            {"designator": "SP1", "unique_id": "USP1"},
            {"designator": "SP2", "unique_id": "USP2"},
        ],
        "wires": [
            _wire("W1", "UW1"),
            _wire("W2", "UW2", "mcad", fixed_mm=700),
        ],
        "unrouted_wires": [],
    }


def records_of(spec, kind):
    return [r for r in spec["records"] if r[0] == kind]


class TestUnits(unittest.TestCase):
    def test_mm_coord_round_trip(self):
        self.assertEqual(mm_to_coord(254), 100_000_000)  # 10000 mils
        self.assertEqual(coord_to_mm(100_000_000), 254.0)

    def test_follow_end_keeps_end_segment_straight(self):
        # horizontal first segment: neighbour takes the new y
        self.assertEqual(
            _follow_end([0, 0, 100, 0, 100, 100], True, -50, 20),
            [-50, 20, 100, 20, 100, 100],
        )
        # vertical last segment: neighbour takes the new x
        self.assertEqual(
            _follow_end([0, 0, 100, 0, 100, 100], False, 150, 120),
            [0, 0, 150, 0, 150, 120],
        )
        # two-point bundle: only the end moves
        self.assertEqual(_follow_end([0, 0, 100, 0], False, 100, 50), [0, 0, 100, 50])


class TestWireLengthCheck(unittest.TestCase):
    def test_expected_lengths(self):
        layout = {
            "wires": [
                {"designator": "W1", "length": {"mm": 520.2}, "length_type": "calculated", "route": ["B1"]},
                {"designator": "W2", "length": {"mm": 700.0}, "length_type": "mcad", "route": ["B1", "B2"]},
                {"designator": "W3", "length": None, "length_type": "calculated", "route": []},
            ]
        }
        r = check_wire_lengths(layout, {"W1": 520.0, "W2": 690.0, "W3": 100, "W9": 5}, 0.5)
        self.assertEqual(r["matched"], 1)
        self.assertEqual([m["wire"] for m in r["mismatches"]], ["W2"])
        self.assertEqual(r["mismatches"][0]["difference_mm"], 10.0)
        self.assertEqual(r["unrouted_wires"], ["W3"])
        self.assertEqual(r["missing_wires"], ["W9"])
        self.assertFalse(r["ok"])
        self.assertTrue(check_wire_lengths(layout, {"W1": 520.0}, 0.5)["ok"])


class TestBuildLayoutSpec(unittest.TestCase):
    def setUp(self):
        self.layout = make_layout()

    def test_new_connection_point_and_bundle_from_connector(self):
        spec = build_layout_spec(
            self.layout,
            connection_points=[
                {
                    "designator": "CP2",
                    "x": 16000,
                    "y": 12000,
                    "style": "square",
                    "objects": ["SP2"],
                }
            ],
            bundles=[
                {"designator": "B2", "from": "CP1", "to": "CP2", "length_mm": 300},
                {"from": "CP2", "to": "P1", "via": [[16000, 12000]]},
            ],
        )
        self.assertEqual(spec["errors"], [])
        cp = records_of(spec, "CPOINT")[0]
        # new: no uid, designator placed at the default offset
        self.assertEqual(
            cp, ["CPOINT", "", "CP2", 16000, 12000, 1, "", "", 16200, 12400]
        )
        self.assertEqual(
            records_of(spec, "CPASSIGN"), [["CPASSIGN", "DES:CP2", "USP2"]]
        )
        self.assertEqual(records_of(spec, "CPUNASSIGN"), [])
        b2, b3 = records_of(spec, "BUNDLE")
        self.assertEqual(b2[:5], ["BUNDLE", "", "B2", "", mm_to_coord(300)])
        self.assertEqual(b2[7:], [12000, 12000, 16000, 12000])
        # unnamed new bundle gets the next free B<n>; a connector means its CP
        self.assertEqual(b3[2], "B3")
        self.assertEqual(b3[7:], [16000, 12000, 16000, 12000, 20000, 12000])
        # ends by UniqueID; a connection point created in the call by DES:<name>
        self.assertEqual(
            spec["expect"]["bundles"],
            {"B2": ["UCP1", "DES:CP2"], "B3": ["DES:CP2", "UCPP1"]},
        )
        # Altium leaves every text of a new bundle at the sheet origin: name above
        # and length below the middle of a horizontal one, Comment / Description
        # on its first point, hidden
        texts = [r for r in records_of(spec, "TEXT") if r[1] == "DES:B2"]
        self.assertEqual(
            texts,
            [["TEXT", "DES:B2", "Designator", 14000, 12030, "", 1],
             ["TEXT", "DES:B2", "Length", 14000, 11970, "", 7],
             ["TEXT", "DES:B2", "Comment", 12000, 12000, "1", 0],
             ["TEXT", "DES:B2", "Description", 12000, 12000, "1", 0]],
        )
        # B3 (CP2 -> P1): its longest segment is horizontal too
        texts = {r[2]: r[3:5] for r in records_of(spec, "TEXT") if r[1] == "DES:B3"}
        self.assertEqual(texts["Designator"], [18000, 12030])
        self.assertEqual(texts["Length"], [18000, 11970])

    def test_new_bundle_texts_on_its_longest_segment_unless_given(self):
        # CP_J1 (10000, 10000) -> up 5000 -> right 2000 -> down 3000 -> CP1 (12000, 12000):
        # the longest segment is the first vertical, texts right of its middle
        spec = build_layout_spec(
            self.layout,
            bundles=[{"designator": "B2", "from": "J1", "to": "CP1",
                      "via": [[10000, 15000], [12000, 15000]]}],
        )
        self.assertEqual(spec["errors"], [])
        texts = {r[2]: r[3:] for r in records_of(spec, "TEXT") if r[1] == "DES:B2"}
        self.assertEqual(texts["Designator"], [10030, 12510, "", 0])
        self.assertEqual(texts["Length"], [10030, 12490, "", 6])
        # up 2000, right 2000: a tie goes to the horizontal; a text the caller
        # gives replaces its default
        spec = build_layout_spec(
            self.layout,
            bundles=[{"designator": "B2", "from": "J1", "to": "CP1",
                      "via": [[10000, 12000]], "texts": {"length": [1, 2]}}],
        )
        self.assertEqual(spec["errors"], [])
        texts = {r[2]: r[3:] for r in records_of(spec, "TEXT") if r[1] == "DES:B2"}
        self.assertEqual(texts["Designator"], [11000, 12030, "", 1])
        self.assertEqual(texts["length"], [1, 2, "", 0])
        self.assertNotIn("Length", texts)

    def test_moving_a_connection_point_moves_its_bundle_ends(self):
        spec = build_layout_spec(
            self.layout, connection_points=[{"designator": "CP1", "x": 13000}]
        )
        self.assertEqual(spec["errors"], [])
        cp = records_of(spec, "CPOINT")[0]
        # designator keeps its offset from the point (+200, +400 mils)
        self.assertEqual(
            cp, ["CPOINT", "UCP1", "", 13000, 12000, "", "", "", 13200, 12400]
        )
        (b1,) = records_of(spec, "BUNDLE")
        self.assertEqual(b1[1], "UB1")
        self.assertEqual(b1[7:], [10000, 10000, 13000, 10000, 13000, 12000])
        self.assertEqual(spec["expect"]["bundles"], {"UB1": ["UCPJ1", "UCP1"]})

    def test_property_edit_still_follows_moved_ends(self):
        # A bundle named only for a property change must still follow its
        # moved connection point (it lost its connection otherwise)
        spec = build_layout_spec(
            self.layout,
            connection_points=[{"designator": "CP1", "x": 13000}],
            bundles=[{"designator": "B1", "length_mm": None}],
        )
        rec = records_of(spec, "BUNDLE")
        self.assertEqual(rec[0][:5], ["BUNDLE", "UB1", "", "", "AUTO"])
        self.assertEqual(rec[0][7:], [])
        self.assertEqual(rec[1][7:], [10000, 10000, 13000, 10000, 13000, 12000])

    def test_connector_move_takes_its_connection_point_along(self):
        spec = build_layout_spec(
            self.layout,
            connectors=[
                {"designator": "P1", "x": 21500, "y": 12000, "orientation": 90}
            ],
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(
            records_of(spec, "CONNECTOR"), [["CONNECTOR", "UP1", 21500, 12000, 1, ""]]
        )
        # CP_P1 was 500 mils left of P1; turned 90 degrees it is 500 below
        cp = records_of(spec, "CPOINT")[0]
        self.assertEqual(cp[:5], ["CPOINT", "UCPP1", "", 21500, 11500])

    def test_explicit_connection_point_position_wins(self):
        spec = build_layout_spec(
            self.layout,
            connectors=[{"designator": "P1", "x": 21500, "y": 12000}],
            connection_points=[{"designator": "CP_P1", "x": 21000, "y": 12500}],
        )
        cps = records_of(spec, "CPOINT")
        self.assertEqual(len(cps), 1)
        self.assertEqual(cps[0][3:5], [21000, 12500])

    def test_reassigning_a_splice_unassigns_it_first(self):
        spec = build_layout_spec(
            self.layout,
            connection_points=[{"designator": "CP_P1", "objects": ["SP1"]}],
        )
        self.assertEqual(
            records_of(spec, "CPUNASSIGN") + records_of(spec, "CPASSIGN"),
            [["CPUNASSIGN", "UCP1", "USP1"], ["CPASSIGN", "UCPP1", "USP1"]],
        )

    def test_stale_assigned_object_does_not_block_delete_or_release(self):
        # Import Changes deletes a removed splice record but leaves its old
        # UniqueID in ConnectionPointAssignedObjects; parse_ldrdoc then reports
        # that raw UID in cp["objects"] even though no live object has it.
        layout = make_layout()
        layout["splices"] = []
        layout["bundles"] = []
        layout["connection_points"][1]["objects"] = ["USTALE"]
        layout["connection_points"][1]["bundles"] = []

        spec = build_layout_spec(layout, delete=["CP1"])
        self.assertEqual(spec["errors"], [])
        self.assertEqual(records_of(spec, "DELETE"), [["DELETE", "UCP1"]])

        spec = build_layout_spec(
            layout,
            connection_points=[{"designator": "CP1", "release": ["USTALE"]}],
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(
            records_of(spec, "CPUNASSIGN"), [["CPUNASSIGN", "UCP1", "USTALE"]]
        )

    def test_wire_end_no_connect_can_be_held(self):
        # A free wire end (no-connect) is held like a splice, so its wire routes
        self.layout["no_connects"] = [
            {"designator": "TERM1", "unique_id": "UNC1", "connection_point": None}
        ]
        spec = build_layout_spec(
            self.layout,
            connection_points=[{"designator": "CP1", "objects": ["TERM1"]}],
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(records_of(spec, "CPASSIGN"), [["CPASSIGN", "UCP1", "UNC1"]])
        spec = build_layout_spec(
            self.layout,
            connection_points=[{"designator": "CP1", "objects": ["TERM9"]}],
        )
        self.assertEqual(
            spec["errors"],
            ["connection point 'CP1': no connector, splice or no-connect 'TERM9'"],
        )

    def test_covering_on_new_bundle_and_label(self):
        spec = build_layout_spec(
            self.layout,
            bundles=[{"designator": "B2", "from": "CP1", "to": "CP_P1"}],
            coverings=[
                {
                    "designator": "COV2",
                    "bundles": ["B1", "B2"],
                    "part_number": "TUBE",
                    "start_offset_mm": -10,
                }
            ],
            layout_labels=[{"designator": "L1", "y": 16000, "text": "NEW"}],
        )
        self.assertEqual(spec["errors"], [])
        (cov,) = records_of(spec, "COVERING")
        self.assertEqual(
            cov,
            [
                "COVERING",
                "",
                "COV2",
                "TUBE",
                "",
                "",
                mm_to_coord(-10),
                "",
                "UB1",
                "DES:B2",
            ],
        )
        # An existing covering given new bundles keeps the offset the call
        # does not give (Altium resets both when its items change)
        self.layout["coverings"][0]["start_offset"] = {"mils": -393.7, "mm": -10.0}
        spec = build_layout_spec(
            self.layout,
            bundles=[{"designator": "B2", "from": "CP1", "to": "CP_P1"}],
            coverings=[{"designator": "COV1", "bundles": ["B1", "B2"], "end_offset_mm": 5}],
        )
        (cov,) = records_of(spec, "COVERING")
        self.assertEqual(cov[1], "UCOV1")
        self.assertEqual(cov[6:], [mm_to_coord(-10), mm_to_coord(5), "UB1", "DES:B2"])
        self.assertEqual(spec["after_reload_records"][0][:2], ["COVERING", "UCOV1"])
        # A parameter-only edit sends no offsets and nothing after the reload
        spec = build_layout_spec(self.layout, coverings=[{"designator": "COV1", "thickness": 2}])
        (cov,) = records_of(spec, "COVERING")
        self.assertEqual(cov[6:8], ["", ""])
        self.assertEqual(spec["after_reload_records"], [])
        spec = build_layout_spec(
            self.layout,
            bundles=[{"designator": "B2", "from": "CP1", "to": "CP_P1"}],
            coverings=[
                {"designator": "COV2", "bundles": ["B1", "B2"], "part_number": "TUBE",
                 "start_offset_mm": -10}
            ],
            layout_labels=[{"designator": "L1", "y": 16000, "text": "NEW"}],
        )
        (lbl,) = records_of(spec, "LABEL")
        # the omitted x is filled in from the current location
        self.assertEqual(lbl[:6], ["LABEL", "UL1", "", "NEW", 15000, 16000])
        # the saved offsets are checked afterwards (a new covering once lost them)
        self.assertEqual(spec["expect"]["covering_offsets"], {"COV2": {"start": -10.0}})
        # B2 reaches its connection points only after the reload: the covering
        # is sent again then, by designator, with its items and offsets
        self.assertEqual(
            spec["after_reload_records"],
            [["COVERING", "DES:COV2", "", "", "", "", mm_to_coord(-10), "", "UB1", "DES:B2"]],
        )

    def test_check_covering_offsets(self):
        layout = make_layout()
        cov = {
            "designator": "COV2",
            "unique_id": "UCOV2",
            "start_offset": {"mils": 0.0, "mm": 0.0},
            "end_offset": {"mils": 0.0, "mm": 0.0},
        }
        layout["coverings"] = [cov]
        expect = {"covering_offsets": {"COV2": {"start": -10.0, "end": 0.0}}}
        problems, _ = check_layout(layout, expect)
        self.assertEqual(
            problems,
            [
                "covering COV2: start offset is 0.0 mm in the saved drawing, not -10.0 mm"
            ],
        )
        cov["start_offset"] = {"mils": -393.7008, "mm": -10.0}
        self.assertEqual(check_layout(layout, expect)[0], [])
        problems, _ = check_layout(
            layout, {"covering_offsets": {"UCOV9": {"end": 1.0}}}
        )
        self.assertEqual(problems, ["covering UCOV9: not in the saved drawing"])

    def test_delete_and_record_order(self):
        spec = build_layout_spec(
            self.layout,
            delete=["COV1", "L1"],
            bundles=[{"designator": "B2", "from": "CP1", "to": "CP_P1"}],
        )
        self.assertEqual(spec["errors"], [])
        # TEXT last: the new bundle's name, length, hidden Comment / Description
        self.assertEqual(
            [r[0] for r in spec["records"]],
            ["DELETE", "DELETE", "BUNDLE", "TEXT", "TEXT", "TEXT", "TEXT"],
        )

    def test_errors(self):
        spec = build_layout_spec(
            self.layout,
            connectors=[{"designator": "P9", "x": 0, "y": 0}],
            connection_points=[
                {"designator": "CP9"},
                {"designator": "CP1", "style": "x"},
            ],
            bundles=[
                {"designator": "B9", "from": "CP1", "to": "NOPE"},
                {"designator": "B8", "points": [12000, 12000, 15000, 15000]},
                {"designator": "B7", "from": "CP1", "to": "CP_P1", "length_mm": 6000},
            ],
            coverings=[{"designator": "COV9"}],
            delete=["CP_J1", "XYZ"],
        )
        text = " ".join(spec["errors"])
        for part in (
            "'P9' not found",
            "CP9",
            "style must be",
            "from/to",
            "exactly on connection points",
            "length_mm",
            "needs bundles",
            "holds",
            "'XYZ'",
        ):
            self.assertIn(part, text)

    def test_unnamed_objects_sharing_a_designator(self):
        # Two unannotated bundles 'B?' between two unannotated points 'CP?'
        layout = make_layout()
        layout["connection_points"] += [
            _cp("CP?", "UQ1", 3000, 1000, bundles=["B?"]),
            _cp("CP?", "UQ2", 3000, 2000, bundles=["B?"]),
        ]
        layout["bundles"] += [
            _bundle("B?", "UX1", [3000, 1000, 3000, 2000], "UQ1", "UQ2", "CP?", "CP?"),
            _bundle("B?", "UX2", [3000, 2000, 1200, 1200], "UQ2", "UCP1", "CP?", "CP1"),
        ]
        # by designator: refused, nothing guessed
        spec = build_layout_spec(
            layout,
            bundles=[{"designator": "B?", "new_designator": "B7"}],
            connection_points=[{"designator": "CP?", "x": 1}],
        )
        self.assertEqual(len(spec["errors"]), 2)
        text = " ".join(spec["errors"])
        self.assertIn("'B?' names several objects", text)
        self.assertIn("'CP?' names several objects", text)
        self.assertEqual(records_of(spec, "BUNDLE") + records_of(spec, "CPOINT"), [])
        # by unique_id: each one, at its own position; expectations by UniqueID
        spec = build_layout_spec(
            layout,
            connection_points=[{"unique_id": "UQ2", "designator": "CP?", "x": 31000}],
            bundles=[{"unique_id": "UX1", "new_designator": "B7"}],
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(
            records_of(spec, "CPOINT")[0][:5], ["CPOINT", "UQ2", "", 31000, 20000]
        )
        moved = {r[1]: r[7:] for r in records_of(spec, "BUNDLE") if r[7:]}
        # both bundles on the moved point follow it (it used to move CP?'s last)
        self.assertEqual(
            moved,
            {
                "UX1": [30000, 10000, 31000, 20000],
                "UX2": [31000, 20000, 12000, 12000],
            },
        )
        self.assertEqual(
            spec["expect"]["bundles"], {"UX1": ["UQ1", "UQ2"], "UX2": ["UQ2", "UCP1"]}
        )
        # the re-read check tells the two 'B?' apart (it compared the wrong one)
        problems, found = check_layout(layout, spec["expect"])
        self.assertEqual(problems, [])
        self.assertEqual(
            sorted(f["designator"] for f in found), ["B? (UX1)", "B? (UX2)"]
        )
        layout["bundles"][-1]["end2_uid"] = "UCPJ1"
        layout["bundles"][-1]["end2_connection_point"] = "CP_J1"
        problems, _ = check_layout(layout, spec["expect"])
        self.assertEqual(
            problems,
            ["bundle B? (UX2): connects ['CP?', 'CP_J1'], expected ['CP?', 'CP1']"],
        )

    def test_orientation_must_be_quarter_turns(self):
        spec = build_layout_spec(
            self.layout, connectors=[{"designator": "P1", "orientation": 45}]
        )
        self.assertIn("multiple of 90", spec["errors"][0])


class TestMergeAndGraphics(unittest.TestCase):
    def merge_layout(self):
        """CP_J1 -- B1 -- CPM (empty bend) -- B2 (manual 50 mm, covered by
        COV1) -- CP_P1."""
        layout = make_layout()
        layout["connection_points"].append(_cp("CPM", "UCPM", 1500, 1000, [], ["B1", "B2"]))
        layout["bundles"] = [
            _bundle("B1", "UB1", [1000, 1000, 1500, 1000], "UCPJ1", "UCPM", "CP_J1", "CPM"),
            {
                **_bundle("B2", "UB2", [2000, 1200, 2000, 1000, 1500, 1000],
                          "UCPP1", "UCPM", "CP_P1", "CPM"),
                "length": _len(50),
                "length_set_manually": True,
            },
        ]
        layout["coverings"] = [{"designator": "COV1", "unique_id": "UCOV1", "items": ["B2"]}]
        return layout

    def test_merge_bundles_through_an_empty_point(self):
        for merge in ({"connection_point": "CPM"}, {"bundles": ["B1", "B2"]}):
            spec = build_layout_spec(self.merge_layout(), merge_bundles=[merge])
            self.assertEqual(spec["errors"], [])
            self.assertEqual(
                [r[1] for r in records_of(spec, "DELETE")], ["UB2", "UCPM"]
            )
            bundle = records_of(spec, "BUNDLE")[0]
            # B2 reversed so it starts at CPM; the straight-through point drops
            self.assertEqual(bundle[1], "UB1")
            self.assertEqual(bundle[7:], [10000, 10000, 20000, 10000, 20000, 12000])
            self.assertEqual(bundle[4], mm_to_coord(75.4))  # 25.4 + 50 (manual)
            covering = records_of(spec, "COVERING")[0]
            self.assertEqual((covering[1], covering[8:]), ("UCOV1", ["UB1"]))
            self.assertEqual(spec["expect"]["bundles"]["UB1"], ["UCPJ1", "UCPP1"])

    def test_merge_refusals(self):
        layout = self.merge_layout()
        cases = [
            ({"connection_point": "CP_J1"}, "joins 1 bundles"),
            ({"connection_point": "NOPE"}, "no connection point"),
            ({"bundles": ["B1"]}, "two bundles"),
        ]
        for merge, msg in cases:
            spec = build_layout_spec(layout, merge_bundles=[merge])
            self.assertTrue(any(msg in e for e in spec["errors"]), (merge, spec["errors"]))
        layout["connection_points"][-1]["objects"] = ["SP2"]
        spec = build_layout_spec(layout, merge_bundles=[{"connection_point": "CPM"}])
        self.assertTrue(any("holds" in e for e in spec["errors"]))

    def test_notes_pictures_and_region_copy(self):
        layout = make_layout()
        layout["notes"] = [{"unique_id": "N1", "text": "old"}]
        layout["pictures"] = [{"unique_id": "PIC1"}]
        spec = build_layout_spec(
            layout,
            delete=["PIC1"],
            notes=[{"x1": 0, "y1": 0, "x2": 100, "y2": 50, "text": "new", "style_from": "N1"}],
            note_updates=[{"unique_id": "N1", "text": "renamed"}],
            move_objects=[{"unique_id": "N1", "offset": [10, 0]}],
            copy_region=[{"region": [0, 0, 500, 500], "offset": [1000, 0],
                          "types": ["note", "picture"], "replace_text": {"P1": "P2"}}],
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(records_of(spec, "DELETE"), [["DELETE", "PIC1"]])
        kinds = [r[0] for r in spec["records"]]
        self.assertEqual(
            kinds[kinds.index("COPYTEXT"):],
            ["COPYTEXT", "COPYREGION", "NOTE", "NOTEUPD", "MOVEOBJ"],
        )
        self.assertEqual(records_of(spec, "COPYREGION")[0][7], "2,11")
        spec = build_layout_spec(
            layout,
            note_updates=[{"unique_id": "GONE", "text": "x"}],
            notes=[{"x1": 0, "y1": 0, "x2": 1, "y2": 1, "text": "x", "style_from": "GONE"}],
            delete=["GONE"],
        )
        self.assertEqual(len(spec["errors"]), 3, spec["errors"])


class TestImportReport(unittest.TestCase):
    def test_connectors_added_and_removed(self):
        import harness_tools

        before = make_layout()
        after = make_layout()
        after["connectors"] = [after["connectors"][0], {
            "designator": "X9", "location": {"x": 300, "y": 400}, "unique_id": "UX9",
            "origin_uid": "WX9", "connection_point": "CP_X9",
        }]
        after["connection_points"].append(_cp("CP_X9", "UCPX9", 320, 420, ["X9"]))
        report = harness_tools._layout_import_report(before, after)
        self.assertEqual(report["connectors_removed"], ["P1"])
        added = report["connectors_added"][0]
        self.assertEqual(added["designator"], "X9")
        self.assertEqual(added["location_mils"], [3000, 4000])
        self.assertEqual(added["connection_point"]["location_mils"], [3200, 4200])
        self.assertEqual(added["connection_point"]["holds"], ["X9"])
        self.assertEqual(report["splices_added"], [])


class TestViewsAndWireLengths(unittest.TestCase):
    def setUp(self):
        self.layout = make_layout()

    def test_view_records_only_when_the_view_changes(self):
        spec = build_layout_spec(
            self.layout,
            connectors=[
                {"designator": "J1", "view": "Physical"},
                {"designator": "P1", "view": "physical"},
            ],
        )
        self.assertEqual(spec["errors"], [])
        # J1 has no view: Altium renders one; P1 already shows its own
        self.assertEqual(records_of(spec, "VIEW"), [["VIEW", "UJ1", "physical", "1"]])
        # a view alone moves nothing
        self.assertEqual(records_of(spec, "CONNECTOR"), [])
        self.assertEqual(spec["expect"]["views"], {"J1": "physical", "P1": "physical"})

    def test_symbol_hides_and_physical_shows_a_rendered_view(self):
        spec = build_layout_spec(
            self.layout, connectors=[{"designator": "P1", "view": "symbol"}]
        )
        self.assertEqual(records_of(spec, "VIEW"), [["VIEW", "UP1", "symbol", "0"]])
        self.layout["connectors"][1]["views"] = [_view(hidden=True)]
        spec = build_layout_spec(
            self.layout, connectors=[{"designator": "P1", "view": "physical"}]
        )
        # hidden but rendered: shown again without rendering
        self.assertEqual(records_of(spec, "VIEW"), [["VIEW", "UP1", "physical", "0"]])
        self.layout["connectors"][1]["views"] = [_view(main=False, rendered=False)]
        spec = build_layout_spec(
            self.layout, connectors=[{"designator": "P1", "view": "physical"}]
        )
        self.assertEqual(records_of(spec, "VIEW"), [["VIEW", "UP1", "physical", "1"]])

    def test_symbol_hides_a_shown_view_without_picture(self):
        """a shown main view without its picture (Altium raises a .NET error on it)
        is not a physical view, yet "symbol" must still hide it"""
        self.layout["connectors"][1]["views"] = [_view(rendered=False)]
        spec = build_layout_spec(
            self.layout, connectors=[{"designator": "P1", "view": "symbol"}]
        )
        self.assertEqual(records_of(spec, "VIEW"), [["VIEW", "UP1", "symbol", "0"]])
        self.layout["connectors"][1]["views"] = [_view(hidden=True, rendered=False)]
        spec = build_layout_spec(
            self.layout, connectors=[{"designator": "P1", "view": "symbol"}]
        )
        self.assertEqual(records_of(spec, "VIEW"), [])

    def test_view_with_a_move_and_a_bad_view(self):
        spec = build_layout_spec(
            self.layout,
            connectors=[{"designator": "J1", "x": 9000, "y": 10000, "view": "symbol"}],
        )
        self.assertEqual(records_of(spec, "VIEW"), [])
        self.assertEqual(
            records_of(spec, "CONNECTOR")[0][:4], ["CONNECTOR", "UJ1", 9000, 10000]
        )
        spec = build_layout_spec(
            self.layout, connectors=[{"designator": "J1", "view": "3d"}]
        )
        self.assertIn("view must be one of", spec["errors"][0])

    def test_wire_length_records(self):
        spec = build_layout_spec(
            self.layout,
            wires=[
                {"designator": "W1", "length_mm": 520},
                {"designator": "W2", "length_mm": None},
            ],
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(
            records_of(spec, "WIRELEN"),
            [["WIRELEN", "UW1", mm_to_coord(520)], ["WIRELEN", "UW2", 0]],
        )
        self.assertEqual(spec["expect"]["wire_lengths"], {"W1": 520.0, "W2": None})
        self.assertEqual(spec["records"][-1][0], "WIRELEN")

    def test_wire_length_errors(self):
        spec = build_layout_spec(
            self.layout,
            wires=[
                {"designator": "W9", "length_mm": 1},
                {"designator": "W1"},
                {"designator": "W2", "length_mm": 0},
                {"designator": "W2", "length_mm": 1e9},
            ],
        )
        text = " ".join(spec["errors"])
        self.assertIn("'W9' not found", text)
        self.assertIn("give length_mm", text)
        self.assertEqual(text.count("must be between"), 2)
        self.assertEqual(records_of(spec, "WIRELEN"), [])

    def test_check_views_and_wire_lengths(self):
        expect = {
            "bundles": {},
            "views": {"J1": "symbol", "P1": "physical"},
            "wire_lengths": {"W1": None, "W2": 700.0},
        }
        problems, _ = check_layout(self.layout, expect)
        self.assertEqual(problems, [])
        self.layout["connectors"][1]["views"] = [_view(hidden=True)]
        self.layout["wires"][1]["fixed_length"] = _len(650)
        expect["wire_lengths"]["W3"] = None
        problems, _ = check_layout(self.layout, expect)
        self.assertEqual(
            problems,
            [
                "connector P1: view is not physical in the saved drawing",
                "wire W2: length not set to 700.0 mm",
                "wire W3: not in the saved drawing",
            ],
        )

    def test_wire_length_per_type(self):
        routed = mm_to_coord(500)
        self.assertAlmostEqual(
            _wire_length(_wire("W", "U", offset_mm=20), routed)["mm"], 520.0
        )
        self.assertIsNone(_wire_length(_wire("W", "U"), None))
        self.assertEqual(
            _wire_length(_wire("W", "U", "user", user_mm=300), routed)["mm"], 300
        )
        self.assertEqual(
            _wire_length(_wire("W", "U", "mcad", fixed_mm=700), None)["mm"], 700
        )

    def test_wired_pins_held_by_no_connection_point(self):
        self.layout["connectors"][0]["unassigned_pins"] = ["1", "2"]
        self.layout["wires"][0].update({"end1": "J1.1", "end2": "SP1"})
        problems, _ = check_layout(self.layout, {"bundles": {}})
        # pin 2 has no wire: not a problem
        self.assertEqual(len(problems), 1)
        self.assertIn("connector J1: wired pins 1 are held", problems[0])


class TestTexts(unittest.TestCase):
    def setUp(self):
        self.layout = make_layout()
        pos = {"x": 1100, "y": 1000, "hidden": False}
        self.layout["bundles"][0]["texts"] = {
            "Designator": pos,
            "Comment": pos,
            "Length": pos,
        }
        self.layout["connection_points"][1]["texts"] = {"Designator": pos}

    def test_text_records_come_last_with_altium_names(self):
        spec = build_layout_spec(
            self.layout,
            connectors=[
                {
                    "designator": "J1",
                    "x": 9000,
                    "y": 10000,
                    "texts": {"designator": [8000, 11000]},
                }
            ],
            connection_points=[
                {"designator": "CP1", "texts": {"DESIGNATOR": [12000, 12500]}}
            ],
            bundles=[
                {
                    "designator": "B1",
                    "new_designator": "B9",
                    "texts": {
                        "length": [11000, 9800],
                        "comment": {"hidden": True},
                        "designator": {"x": 11000, "y": 10050, "hidden": False},
                    },
                },
                {
                    "from": "CP_J1",
                    "to": "CP_P1",
                    "texts": {"designator": [15000, 10050]},
                },
            ],
        )
        self.assertEqual(spec["errors"], [])
        texts = records_of(spec, "TEXT")
        # placed texts are justified bottom-left (0): x, y is that corner
        self.assertEqual(
            texts,
            [
                ["TEXT", "UJ1", "designator", 8000, 11000, "", 0],
                ["TEXT", "UCP1", "Designator", 12000, 12500, "", 0],
                ["TEXT", "UB1", "Length", 11000, 9800, "", 0],
                ["TEXT", "UB1", "Comment", "", "", "1", ""],
                ["TEXT", "UB1", "Designator", 11000, 10050, "0", 0],
                # a bundle created in the same call is found by its designator;
                # its length gets the default place, its name the given one
                ["TEXT", "DES:B2", "Length", 14780, 10990, "", 6],
                ["TEXT", "DES:B2", "Comment", 9500, 10000, "1", 0],
                ["TEXT", "DES:B2", "Description", 9500, 10000, "1", 0],
                ["TEXT", "DES:B2", "designator", 15000, 10050, "", 0],
            ],
        )
        # after the connector move (which carries its texts along)
        self.assertEqual(spec["records"][-len(texts) :], texts)

    def test_text_errors(self):
        spec = build_layout_spec(
            self.layout,
            bundles=[
                {"designator": "B1", "texts": {"Weight": [1, 2]}},
                {"designator": "B1", "texts": {"Length": [1]}},
                {"designator": "B1", "texts": {"Length": {"x": 1}}},
                {"designator": "B1", "texts": ["Length", 1, 2]},
            ],
        )
        self.assertEqual(len(spec["errors"]), 4)
        self.assertIn("no text 'Weight'", spec["errors"][0])
        self.assertIn("needs [x, y]", spec["errors"][1])
        self.assertIn("needs [x, y]", spec["errors"][2])
        self.assertIn("texts must be", spec["errors"][3])

    def test_justification(self):
        spec = build_layout_spec(
            self.layout,
            bundles=[
                {
                    "designator": "B1",
                    "texts": {
                        "Length": {"x": 1, "y": 2, "justification": "Bottom_Right"},
                        "Comment": {"justification": "center"},
                    },
                }
            ],
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(
            records_of(spec, "TEXT"),
            [
                ["TEXT", "UB1", "Length", 1, 2, "", 2],
                ["TEXT", "UB1", "Comment", "", "", "", 4],
            ],
        )
        spec = build_layout_spec(
            self.layout,
            bundles=[
                {"designator": "B1", "texts": {"Length": {"justification": "up"}}}
            ],
        )
        self.assertEqual(len(spec["errors"]), 1)
        self.assertIn("justification must be one of", spec["errors"][0])


class TestParseTexts(unittest.TestCase):
    """parse_ldrdoc reports text justification, and a connection point's
    show_name as Altium draws it (its Designator text), not its ShowName."""

    def parse(self, records):
        with (
            patch("harness_layout.extract_ole_records", return_value=[{}, *records]),
            patch("harness_layout.read_connection_point_streams", return_value={}),
        ):
            return parse_ldrdoc("x.LdrDoc")

    def test_justification_and_show_name(self):
        layout = self.parse(
            [
                {"RECORD": "110", "UniqueID": "UCP1", "ShowName": "F"},
                {
                    "RECORD": "34",
                    "OwnerIndex": "0",
                    "Name": "Designator",
                    "Text": "CP1",
                    "Location.X": "10",
                    "Location.Y": "20",
                },
                {"RECORD": "110", "UniqueID": "UCP2", "ShowName": "T"},
                {
                    "RECORD": "34",
                    "OwnerIndex": "2",
                    "Name": "Designator",
                    "Text": "CP2",
                    "IsHidden": "T",
                    "Justification": "2",
                },
            ]
        )
        cp1, cp2 = layout["connection_points"]
        self.assertTrue(cp1["show_name"])
        self.assertFalse(cp2["show_name"])
        self.assertEqual(cp1["texts"]["Designator"]["justification"], "bottom_left")
        self.assertEqual(cp2["texts"]["Designator"]["justification"], "bottom_right")


def _cp_records(cps, bundle_ends):
    """Connection point records listing their bundles (ConnectedBundleUniqueId<n>), in
    the order the bundles are given: Altium walks a point's own bundle list."""
    out = []
    for cp in cps:
        mine = [uid for uid, ends in bundle_ends.items() if cp in ends]
        rec = {"RECORD": "110", "UniqueID": cp, "ConnectedBundlesUniqueIdsCount": str(len(mine))}
        rec.update({f"ConnectedBundleUniqueId{i}": u for i, u in enumerate(mine, 1)})
        out.append(rec)
    return out


class TestTwistRouting(unittest.TestCase):
    """Altium routes the wires of a twist together: twisted wires whose routes
    share no bundle are not routed at all (verified live, 2026-11-04)."""

    def parse(self, bundle_ends, twisted=True):
        twist = {"ConnectedTwistsUniqueIdsCount": "1", "ConnectedTwistUniqueId1": "UTW"}
        records = [
            {"RECORD": "106", "UniqueID": "UJ1"},
            {"RECORD": "113", "OwnerIndex": "0", "UniqueID": "UP1", "Designator": "1"},
            {"RECORD": "113", "OwnerIndex": "0", "UniqueID": "UP2", "Designator": "2"},
            {"RECORD": "120", "UniqueID": "UNC1", "Designator": "NC1"},
            {"RECORD": "120", "UniqueID": "UNC2", "Designator": "NC2"},
            *_cp_records(("UCPJ", "UCP4", "UCP5", "UCP6"), bundle_ends),
            *(
                [{"RECORD": "122", "UniqueID": "UTW", "Designator": "TW1",
                  "ConnectedWiresUniqueIdsCount": "2", "ConnectedWireUniqueId1": "UW1",
                  "ConnectedWireUniqueId2": "UW2"}]
                if twisted else []
            ),
            {
                "RECORD": "115",
                "Name": "W1",
                "UniqueID": "UW1",
                "EndVertex1ConnectedObjectUniqueID": "UP1",
                "EndVertex2ConnectedObjectUniqueID": "UNC1",
                **(twist if twisted else {}),
            },
            {
                "RECORD": "115",
                "Name": "W2",
                "UniqueID": "UW2",
                "EndVertex1ConnectedObjectUniqueID": "UP2",
                "EndVertex2ConnectedObjectUniqueID": "UNC2",
                **(twist if twisted else {}),
            },
            *[
                {
                    "RECORD": "111",
                    "UniqueID": uid,
                    "LengthLong": "1000000",
                    "EndVertex1ConnectedObjectUniqueID": a,
                    "EndVertex2ConnectedObjectUniqueID": b,
                }
                for uid, (a, b) in bundle_ends.items()
            ],
        ]
        streams = {
            "UCPJ": [{"uid": "UJ1", "pin_count": 2, "pins": ["UP1", "UP2"]}],
            "UCP4": [{"uid": "UNC1", "pin_count": 0, "pins": []}],
            "UCP5": [{"uid": "UNC2", "pin_count": 0, "pins": []}],
        }
        with (
            patch("harness_layout.extract_ole_records", return_value=[{}, *records]),
            patch("harness_layout.read_connection_point_streams", return_value=streams),
        ):
            layout = parse_ldrdoc("x.LdrDoc")
        return layout, {w["designator"]: w for w in layout["wires"]}

    PARTING_AT_START: ClassVar = {"UB4": ("UCPJ", "UCP4"), "UB5": ("UCPJ", "UCP5")}

    def test_twisted_wires_without_a_common_bundle_are_unrouted(self):
        layout, wires = self.parse(self.PARTING_AT_START)
        self.assertEqual(layout["unrouted_wires"], ["W1", "W2"])
        self.assertIsNone(wires["W1"]["route"])
        self.assertIn("twisted with W2", wires["W1"]["unrouted_reason"])
        self.assertEqual(sorted(unrouted_reasons(layout)), ["W1", "W2"])
        self.assertTrue(all(b["wires"] == [] for b in layout["bundles"]))

    def test_same_wires_untwisted_are_routed(self):
        layout, wires = self.parse(self.PARTING_AT_START, twisted=False)
        self.assertEqual(layout["unrouted_wires"], [])
        self.assertEqual(wires["W1"]["route"], ["UB4"])
        self.assertEqual(unrouted_reasons(layout), {})

    def test_twisted_wires_may_part_after_a_shared_bundle(self):
        layout, wires = self.parse(
            {"UB6": ("UCPJ", "UCP6"), "UB7": ("UCP6", "UCP4"), "UB8": ("UCP6", "UCP5")}
        )
        self.assertEqual(layout["unrouted_wires"], [])
        self.assertEqual(wires["W1"]["route"], ["UB6", "UB7"])
        self.assertEqual(wires["W2"]["route"], ["UB6", "UB8"])


class TestAssignedBundleRouting(unittest.TestCase):
    """A wire's bundles assigned by hand (Altium 26.9+ Assign Objects to
    Bundle, stored as BundleToGoThroughUniqueId<n> on the wire record) bind
    its route: the shortest path that runs through all of them."""

    # J1's connection point UCPJ reaches UCP4 directly (UB4) or by a detour
    # over UCP6 (UB6 + UB7); UB9 joins two connection points off every path
    LOOP: ClassVar = {
        "UB4": ("UCPJ", "UCP4"),
        "UB6": ("UCPJ", "UCP6"),
        "UB7": ("UCP6", "UCP4"),
        "UB9": ("UCPX", "UCPY"),
    }

    def parse(self, via=(), extra=(), header=None, lengths=None):
        wire_via = {"BundlesToGoThroughUniqueIdsCount": str(len(via))}
        wire_via.update({f"BundleToGoThroughUniqueId{i}": u for i, u in enumerate(via, 1)})
        records = [
            {"RECORD": "106", "UniqueID": "UJ1"},
            {"RECORD": "113", "OwnerIndex": "0", "UniqueID": "UP1", "Designator": "1"},
            {"RECORD": "120", "UniqueID": "UNC1", "Designator": "NC1"},
            *_cp_records(("UCPJ", "UCP4", "UCP6", "UCPX", "UCPY"), self.LOOP),
            {
                "RECORD": "115",
                "Name": "W1",
                "UniqueID": "UW1",
                "EndVertex1ConnectedObjectUniqueID": "UP1",
                "EndVertex2ConnectedObjectUniqueID": "UNC1",
                **wire_via,
            },
            *[
                {
                    "RECORD": "111",
                    "UniqueID": uid,
                    "LengthLong": (lengths or {}).get(uid, "1000000"),
                    "EndVertex1ConnectedObjectUniqueID": a,
                    "EndVertex2ConnectedObjectUniqueID": b,
                }
                for uid, (a, b) in self.LOOP.items()
            ],
            *extra,
        ]
        streams = {
            "UCPJ": [{"uid": "UJ1", "pin_count": 1, "pins": ["UP1"]}],
            "UCP4": [{"uid": "UNC1", "pin_count": 0, "pins": []}],
        }
        with (
            patch("harness_layout.extract_ole_records", return_value=[header or {}, *records]),
            patch("harness_layout.read_connection_point_streams", return_value=streams),
        ):
            layout = parse_ldrdoc("x.LdrDoc")
        return layout, {w["designator"]: w for w in layout["wires"]}

    def test_without_assignment_the_shortest_path_is_taken(self):
        _, wires = self.parse()
        self.assertEqual(wires["W1"]["route"], ["UB4"])
        self.assertEqual(wires["W1"]["via_bundles"], [])

    def test_assigned_bundle_forces_the_detour(self):
        layout, wires = self.parse(via=["UB7"])
        self.assertEqual(wires["W1"]["route"], ["UB6", "UB7"])
        self.assertEqual(wires["W1"]["via_bundles"], ["UB7"])
        self.assertEqual(layout["unrouted_wires"], [])
        self.assertEqual(
            {b["unique_id"]: b["wires"] for b in layout["bundles"]}["UB4"], []
        )

    def test_assignment_on_the_shortest_path_changes_nothing(self):
        _, wires = self.parse(via=["UB4"])
        self.assertEqual(wires["W1"]["route"], ["UB4"])

    def test_assigned_bundle_off_every_path_leaves_the_wire_unrouted(self):
        layout, wires = self.parse(via=["UB9"])
        self.assertIsNone(wires["W1"]["route"])
        self.assertEqual(layout["unrouted_wires"], ["W1"])
        self.assertIn("assigned bundles (UB9)", unrouted_reasons(layout)["W1"])

    def test_an_assigned_id_that_is_no_bundle_leaves_the_wire_unrouted(self):
        # as in Altium: no route holds it
        _, wires = self.parse(via=["UNOTABUNDLE"])
        self.assertIsNone(wires["W1"]["route"])

    def test_old_files_drop_assigned_ids_that_are_no_bundles(self):
        # Altium drops them when it loads a file before minor version 9
        _, wires = self.parse(via=["UNOTABUNDLE"], header={"MinorVersion": "8"})
        self.assertEqual(wires["W1"]["route"], ["UB4"])

    def test_route_length_is_exact_in_internal_units(self):
        # 1000011 / 10000 * 10000 is 1000010.99999 in floats: truncating it lost a
        # unit per bundle against Altium's own route length
        layout, wires = self.parse(via=["UB7"], lengths={"UB6": "1000011", "UB7": "1000011"})
        route = {b["unique_id"]: b for b in layout["bundles"]}
        self.assertEqual(wires["W1"]["route"], ["UB6", "UB7"])
        self.assertEqual(route["UB6"]["length"]["mils"], 100.0011)
        self.assertEqual(round(wires["W1"]["routed_length"]["mils"] * 10000), 2000022)

    def test_wire_without_assignment_follows_its_cable(self):
        cable = {
            "RECORD": "124", "UniqueID": "UCB1", "Designator": "CB1",
            "ConnectedWiresUniqueIdsCount": "1", "ConnectedWireUniqueId1": "UW1",
            "BundlesToGoThroughUniqueIdsCount": "1", "BundleToGoThroughUniqueId1": "UB7",
        }
        layout, wires = self.parse(extra=[cable])
        self.assertEqual(wires["W1"]["route"], ["UB6", "UB7"])
        self.assertEqual(layout["cables"][0]["via_bundles"], ["UB7"])


class TestJumperAndCableLengths(unittest.TestCase):
    """A jumper (route starting and ending at one connection point) has user
    length in Altium; a cable is as long as its longest wire."""

    # J1.1 and J1.2 sit in UCPJ, J2.1 / J2.2 in UCP2; UB1 joins them (100 mils)
    def parse(self, wires, extra=(), bundles=("UB1",)):
        records = [
            {"RECORD": "106", "UniqueID": "UJ1"},
            {"RECORD": "113", "OwnerIndex": "0", "UniqueID": "UJ1P1", "Designator": "1"},
            {"RECORD": "113", "OwnerIndex": "0", "UniqueID": "UJ1P2", "Designator": "2"},
            {"RECORD": "106", "UniqueID": "UJ2"},
            {"RECORD": "113", "OwnerIndex": "3", "UniqueID": "UJ2P1", "Designator": "1"},
            {"RECORD": "113", "OwnerIndex": "3", "UniqueID": "UJ2P2", "Designator": "2"},
            *_cp_records(("UCPJ", "UCP2"), {b: ("UCPJ", "UCP2") for b in bundles}),
            *[
                {"RECORD": "111", "UniqueID": b, "LengthLong": "1000000",
                 "EndVertex1ConnectedObjectUniqueID": "UCPJ",
                 "EndVertex2ConnectedObjectUniqueID": "UCP2"}
                for b in bundles
            ],
            *[
                {"RECORD": "115", "Name": name, "UniqueID": f"U{name}",
                 "EndVertex1ConnectedObjectUniqueID": end1,
                 "EndVertex2ConnectedObjectUniqueID": end2, **more}
                for name, end1, end2, more in wires
            ],
            *extra,
        ]
        streams = {
            "UCPJ": [{"uid": "UJ1", "pin_count": 2, "pins": ["UJ1P1", "UJ1P2"]}],
            "UCP2": [{"uid": "UJ2", "pin_count": 2, "pins": ["UJ2P1", "UJ2P2"]}],
        }
        with (
            patch("harness_layout.extract_ole_records", return_value=[{}, *records]),
            patch("harness_layout.read_connection_point_streams", return_value=streams),
        ):
            layout = parse_ldrdoc("x.LdrDoc")
        return layout, {w["designator"]: w for w in layout["wires"]}

    def jumper(self, bundles=("UB1",), **more):
        layout, wires = self.parse([("W1", "UJ1P1", "UJ1P2", more)], bundles=bundles)
        return layout, wires["W1"]

    @staticmethod
    def cable(*wires, uid="UCB1"):
        return {
            "RECORD": "124", "UniqueID": uid, "Designator": "CB1",
            "ConnectedWiresUniqueIdsCount": str(len(wires)),
            **{f"ConnectedWireUniqueId{i}": w for i, w in enumerate(wires, 1)},
        }

    def test_calculated_jumper_takes_its_route_length_without_the_offset(self):
        # Altium copies the routed length into the user length
        layout, w = self.jumper(LengthOffset="500000")
        self.assertTrue(w["jumper"])
        self.assertEqual((w["length_type"], w["length_type_in_file"]), ("user", "calculated"))
        self.assertEqual(w["length"]["mils"], 100.0)
        self.assertEqual(layout["unrouted_wires"], [])

    def test_jumper_with_a_fixed_length_keeps_it(self):
        _, w = self.jumper(LengthType="2", LengthLong="700000")
        self.assertEqual((w["length_type"], w["length_type_in_file"]), ("user", "mcad"))
        self.assertEqual(w["length"]["mils"], 70.0)

    def test_jumper_with_a_user_length_keeps_it(self):
        _, w = self.jumper(LengthType="1", UserLength="300000")
        self.assertEqual((w["length_type"], w["length"]["mils"]), ("user", 30.0))

    def test_jumper_of_a_point_without_bundle_is_named(self):
        # Altium has no route for it either
        layout, w = self.jumper(bundles=(), LengthType="1", UserLength="300000")
        self.assertTrue(w["jumper"])
        self.assertEqual(w["length"]["mils"], 30.0)
        self.assertEqual(layout["unrouted_wires"], ["W1"])
        self.assertIn("jumper", w["unrouted_reason"])

    def test_wire_between_two_points_is_no_jumper(self):
        _, wires = self.parse([("W1", "UJ1P1", "UJ2P1", {"LengthOffset": "500000"})])
        self.assertNotIn("jumper", wires["W1"])
        self.assertEqual(wires["W1"]["length_type"], "calculated")
        self.assertEqual(wires["W1"]["length"]["mils"], 150.0)

    def test_cable_is_as_long_as_its_longest_wire(self):
        ends = [("W1", "UJ1P1", "UJ2P1", {"LengthOffset": "500000"}),
                ("W2", "UJ1P2", "UJ2P2", {"LengthType": "2", "LengthLong": "1400000"})]
        layout, _ = self.parse(ends, extra=[self.cable("UW1", "UW2")])
        (cable,) = layout["cables"]
        self.assertEqual(cable["wires"], ["W1", "W2"])
        self.assertEqual(cable["length"]["mils"], 150.0)
        self.assertEqual(cable["length_type"], "user")  # its wires' types differ
        self.assertEqual(layout["bundles"][0]["cables"], ["CB1"])

    def test_objects_of_one_cable_share_its_length(self):
        ends = [("W1", "UJ1P1", "UJ2P1", {"LengthOffset": "500000"}),
                ("W2", "UJ1P2", "UJ2P2", {})]
        layout, _ = self.parse(
            ends, extra=[self.cable("UW1"), self.cable("UW2", uid="UCB2")]
        )
        self.assertEqual([c["length"]["mils"] for c in layout["cables"]], [150.0, 150.0])
        self.assertEqual({c["length_type"] for c in layout["cables"]}, {"calculated"})

    def test_cable_with_an_unrouted_wire_has_no_length(self):
        ends = [("W1", "UJ1P1", "UJ2P1", {}), ("W2", "UJ1P2", "UGONE", {})]
        layout, _ = self.parse(ends, extra=[self.cable("UW1", "UW2")])
        self.assertIsNone(layout["cables"][0]["length"])

    def test_length_set_on_a_jumper_is_checked_by_its_value(self):
        # Altium may have turned the fixed length into a user length at the save
        layout, _ = self.jumper(LengthType="1", UserLength="700000", LengthLong="700000")
        self.assertEqual(check_layout(layout, {"wire_lengths": {"W1": 1.778}})[0], [])
        problems, _ = check_layout(layout, {"wire_lengths": {"W1": 2.0}})
        self.assertEqual(problems, ["wire W1: length not set to 2.0 mm"])

    def test_calculated_length_of_a_jumper(self):
        layout, _ = self.jumper()
        self.assertEqual(check_layout(layout, {"wire_lengths": {"W1": None}})[0], [])
        layout, _ = self.jumper(LengthType="2", LengthLong="700000")
        problems, _ = check_layout(layout, {"wire_lengths": {"W1": None}})
        self.assertEqual(problems, ["wire W1: length is still mcad"])
        spec = build_layout_spec(layout, wires=[{"designator": "W1", "length_mm": None}])
        self.assertIn("jumper", " ".join(spec["warnings"]))

    def test_calculated_length_not_written_on_a_user_length_jumper(self):
        # the route is 100 mils = 2.54 mm long
        for user, problems in (
            ("300000", ["wire W1: length is still 0.762 mm, its bundle route is 2.54 mm"]),
            ("1000000", []),
        ):
            layout, _ = self.jumper(LengthType="1", UserLength=user)
            self.assertEqual(check_layout(layout, {"wire_lengths": {"W1": None}})[0], problems)
        # no route: nothing to compare with
        layout, _ = self.jumper(bundles=(), LengthType="1", UserLength="300000")
        self.assertEqual(check_layout(layout, {"wire_lengths": {"W1": None}})[0], [])


class TestEmbeddedModels(unittest.TestCase):
    """3D models a layout drawing stores (option HarnessDesign.Embed3DModel): any
    save drops them while the option is off."""

    MODEL = "11111111-2222-3333-4444-555555555555"
    OTHER = "11111111-2222-3333-4444-666666666666"

    def parse(self, *model_ids):
        def view(owner, model):
            return {
                "RECORD": "41", "OwnerIndex": str(owner), "IsImageParameter": "T",
                "Name": "LayoutDrawingSymbolModel1",
                "Text": f"ViewName=V|MainModel=True|ModelFileId={model}|McadModelHash=H",
            }
        records = [
            {"RECORD": "106", "UniqueID": "UJ1"},
            {"RECORD": "34", "OwnerIndex": "0", "Name": "Designator", "Text": "J1"},
            {"RECORD": "110", "UniqueID": "UCP1"},
            {"RECORD": "34", "OwnerIndex": "2", "Name": "Designator", "Text": "CP1"},
            # a part of the connection point: its picture's owner is owned itself
            {"RECORD": "125", "OwnerIndex": "2"},
            {"RECORD": "106", "OwnerIndex": "4", "UniqueID": "UPART"},
            *[view(owner, model) for owner, model in zip((0, 5, 0), model_ids, strict=False)],
        ]
        with (
            patch("harness_layout.extract_ole_records", return_value=[{}, *records]),
            patch("harness_layout.read_connection_point_streams", return_value={}),
        ):
            return parse_ldrdoc("x.LdrDoc")

    def test_models_are_counted_once_and_their_owners_named(self):
        layout = self.parse(self.MODEL, self.OTHER, self.MODEL)
        self.assertEqual(layout["embedded_3d_models"], {"count": 2, "of": ["CP1", "J1"]})

    def test_a_picture_without_model_counts_nothing(self):
        layout = self.parse("00000000-0000-0000-0000-000000000000", "")
        self.assertEqual(layout["embedded_3d_models"], {"count": 0, "of": []})
        self.assertIsNone(harness_layout.embedded_models_warning(layout))

    def test_warning_before_a_save(self):
        warning = harness_layout.embedded_models_warning(self.parse(self.MODEL))
        self.assertIn("1 embedded 3D model", warning)
        self.assertIn("HarnessDesign.Embed3DModel", warning)

    def test_warning_after_a_save_only_when_models_went(self):
        full, one = self.parse(self.MODEL, self.OTHER), self.parse(self.MODEL)
        self.assertIsNone(harness_layout.embedded_models_warning(full, full))
        self.assertIn("dropped 1 of 2", harness_layout.embedded_models_warning(full, one))
        self.assertIn("dropped 2 of 2", harness_layout.embedded_models_warning(full, self.parse()))


class TestCoveringTypeAndViewRotationSpec(unittest.TestCase):
    """covering_type / closure_type and view_rotation (Altium 26.12 script API)."""

    def test_covering_type_record_and_check(self):
        spec = build_layout_spec(
            make_layout(),
            coverings=[{"designator": "COV1", "covering_type": "Spiral wrap",
                        "closure_type": "slit"}],
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(records_of(spec, "COVTYPE"), [["COVTYPE", "UCOV1", 3, 1]])
        self.assertEqual(
            spec["expect"]["covering_types"],
            {"UCOV1": {"covering_type": "spiral_wrap", "closure_type": "slit"}},
        )
        saved = make_layout()
        saved["coverings"][0].update(covering_type="spiral_wrap", closure_type="standard")
        problems, _ = check_layout(saved, spec["expect"])
        self.assertEqual(
            problems,
            ["covering COV1: closure_type is standard in the saved drawing, not slit"],
        )

    def test_closure_only_keeps_the_type(self):
        spec = build_layout_spec(
            make_layout(), coverings=[{"designator": "COV1", "closure_type": "standard"}]
        )
        self.assertEqual(records_of(spec, "COVTYPE"), [["COVTYPE", "UCOV1", "", 0]])

    def test_unknown_or_brush_covering_type_is_refused(self):
        for kind in ("brush", "velcro"):
            spec = build_layout_spec(
                make_layout(), coverings=[{"designator": "COV1", "covering_type": kind}]
            )
            self.assertIn("covering_type must be one of", spec["errors"][0])

    def test_view_rotation_record_and_check(self):
        spec = build_layout_spec(
            make_layout(), connectors=[{"designator": "P1", "view_rotation": -30}]
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(records_of(spec, "VIEWANGLE"), [["VIEWANGLE", "UP1", 330.0]])
        saved = make_layout()
        saved["connectors"][1]["views"][0]["rotation_angle"] = 0.0
        problems, _ = check_layout(saved, spec["expect"])
        self.assertIn("connector P1: view rotation is [0.0]", problems[0])
        saved["connectors"][1]["views"][0]["rotation_angle"] = 330.0
        self.assertEqual(check_layout(saved, spec["expect"])[0], [])

    def test_view_rotation_needs_a_physical_view(self):
        spec = build_layout_spec(
            make_layout(), connectors=[{"designator": "J1", "view_rotation": 45}]
        )
        self.assertIn("view_rotation needs a physical view", spec["errors"][0])


class TestSnappedLabels(unittest.TestCase):
    """Altium 26.10+ keeps a label snapped to a bundle on that bundle."""

    def snapped(self):
        lay = make_layout()
        lay["layout_labels"][0]["snapped_to"] = "B1"
        return lay

    def test_moving_a_snapped_label_warns(self):
        spec = build_layout_spec(self.snapped(), layout_labels=[{"designator": "L1", "x": 100}])
        self.assertEqual(spec["errors"], [])
        self.assertIn("snapped to bundle B1", spec["warnings"][0])

    def test_changing_its_bundle_warns(self):
        spec = build_layout_spec(self.snapped(), bundles=[{"designator": "B1", "length_mm": 300}])
        self.assertTrue(any("moves the label" in w for w in spec["warnings"]), spec["warnings"])

    def test_text_only_edit_does_not_warn(self):
        spec = build_layout_spec(self.snapped(), layout_labels=[{"designator": "L1", "text": "NEW"}])
        self.assertEqual(spec["warnings"], [])


class TestBundleCheck(unittest.IsolatedAsyncioTestCase):
    """Bundle content from the saved file against Altium's own (layout_bundle_content)."""

    LAYOUT: ClassVar = {
        "bundles": [
            {"unique_id": "UB1", "designator": "B1", "wires": ["W1"], "cables": ["CB1"]},
            {"unique_id": "UB2", "designator": "B2", "wires": ["W2"], "cables": []},
        ],
        "cables": [{"designator": "CB1", "wires": ["W3", "W4"]}],
    }

    def test_agreeing_content(self):
        altium = [
            {"unique_id": "UB1", "lines": [{"name": "W1", "wires": ["W1"]},
                                            {"name": "CB1 (W3, W4)", "wires": ["W3", "W4"]}]},
            {"unique_id": "UB2", "lines": [{"name": "W2", "wires": ["W2"]}]},
        ]
        self.assertEqual(harness_layout.compare_bundle_content(self.LAYOUT, altium), [])

    def test_differences_are_named(self):
        altium = [
            {"unique_id": "UB1", "lines": [{"name": "W1", "wires": ["W1"]}]},
            {"unique_id": "UB2", "lines": [{"name": "W2", "wires": ["W2"]},
                                            {"name": "W9", "wires": ["W9"]}]},
        ]
        self.assertEqual(
            harness_layout.compare_bundle_content(self.LAYOUT, altium),
            ["bundle B1: Altium does not route W3, W4", "bundle B2: Altium also routes W9"],
        )

    WIRES: ClassVar = {"wires": [
        # calculated: route 100 mils + 2 mils offset
        {"designator": "W1", "length_type": "calculated",
         "routed_length": {"mils": 100.0}, "length": {"mils": 102.0}},
        # user length, routed over 50 mils
        {"designator": "W2", "length_type": "user",
         "routed_length": {"mils": 50.0}, "length": {"mils": 80.0}},
        {"designator": "W3", "length_type": "calculated",
         "routed_length": None, "length": None},
    ]}

    def test_wire_lengths_agree_in_internal_units(self):
        altium = [
            {"wire": "W1", "total": 1020000, "routed": 1000000},
            {"wire": "W1", "total": 1020000, "routed": 1000000},  # second bundle
            {"wire": "W2", "total": 800000, "routed": 500000},
        ]
        self.assertEqual(harness_layout.compare_wire_lengths(self.WIRES, altium), (2, []))

    def test_wire_length_differences_are_named(self):
        altium = [
            {"wire": "W1", "total": 1020000, "routed": 1000001},
            {"wire": "W2", "total": 900000, "routed": 500000},
            {"wire": "W3", "total": 254000, "routed": 254000},
            {"wire": "W9", "total": 1, "routed": 1},
        ]
        count, problems = harness_layout.compare_wire_lengths(self.WIRES, altium)
        self.assertEqual(count, 4)
        self.assertEqual(problems, [
            "wire W1: route length 2.54 mm, Altium 2.54 mm",
            "wire W2: length (user) 2.032 mm, Altium 2.286 mm",
            "wire W3: Altium routes it (0.645 mm), the saved file reads as unrouted",
            "wire W9: has a length in Altium, not in the saved file",
        ])

    async def test_check_counts_and_reports_wire_lengths(self):
        import harness_tools

        layout = {**self.LAYOUT, **self.WIRES}
        reply = {"success": True, "bundles": [
            {"unique_id": "UB1", "lines": [{"name": "W1", "wires": ["W1", "W3", "W4"]}]},
            {"unique_id": "UB2", "lines": [{"name": "W2", "wires": ["W2"]}]},
        ], "wire_lengths": [{"wire": "W2", "total": 800000, "routed": 400000}]}
        with patch("main._bridge_json", AsyncMock(return_value=(reply, ""))):
            out = await harness_tools._altium_bundle_check("x.LdrDoc", layout)
        self.assertEqual(out["wire_lengths"], 1)
        self.assertFalse(out["matches"])
        self.assertEqual(out["mismatches"], ["wire W2: route length 1.27 mm, Altium 1.016 mm"])

    async def test_check_reports_mismatches_and_never_raises(self):
        import harness_tools

        reply = {"success": True, "modified": True, "bundles": [
            {"unique_id": "UB1", "lines": [{"name": "W1", "wires": ["W1", "W3", "W4"]}]},
            {"unique_id": "UB2", "lines": []},
        ]}
        with patch("main._bridge_json", AsyncMock(return_value=(reply, ""))):
            out = await harness_tools._altium_bundle_check("x.LdrDoc", self.LAYOUT)
        self.assertEqual(out["mismatches"], ["bundle B2: Altium does not route W2"])
        self.assertIn("unsaved changes", out["note"])
        with patch("main._bridge_json", AsyncMock(side_effect=TimeoutError("busy"))):
            out = await harness_tools._altium_bundle_check("x.LdrDoc", self.LAYOUT)
        self.assertEqual(out, {"checked": False, "error": "busy"})


class TestReleaseTwentySixTwelveFields(unittest.TestCase):
    """Fields Altium 26.9-26.12 writes into a layout drawing."""

    def test_covering_type_and_closure(self):
        self.assertEqual(
            harness_layout.covering_type(
                {"HarnessLayoutCoveringType": "4", "HarnessLayoutCoveringClosureType": "2"}
            ),
            ("tape", "shrinkable"),
        )
        # type 1, closure 0 (not stored): tubing, standard
        self.assertEqual(
            harness_layout.covering_type({"HarnessLayoutCoveringType": "1"}),
            ("tubing", "standard"),
        )

    def test_covering_without_type_is_derived_from_the_brush(self):
        self.assertEqual(harness_layout.covering_type({}), ("tubing", "standard"))
        self.assertEqual(
            harness_layout.covering_type({"HarnessLayoutBraidBrush": "2"}),
            ("braiding", "standard"),
        )

    def test_view_angle_prefers_rotation_angle(self):
        angle = harness_layout._view_angle
        self.assertEqual(angle({"Rotation": "eRotate90", "RotationAngle": "37.5"}), 37.5)
        self.assertEqual(angle({"Rotation": "eRotate270"}), 270.0)
        self.assertEqual(angle({"RotationAngle": "NaN", "Rotation": "eRotate180"}), 180.0)
        self.assertEqual(angle({"RotationAngle": "-90"}), 270.0)
        self.assertEqual(angle({}), 0.0)


class TestCheckLayout(unittest.TestCase):
    def test_expected_and_lost_connections(self):
        before = make_layout()
        after = copy.deepcopy(before)
        after["bundles"][0]["end2_connection_point"] = None
        # B1 not expected (not touched): losing an end is still a problem
        problems, found = check_layout(after, {"bundles": {}}, before=before)
        self.assertEqual(found, [])
        self.assertIn("B1: lost its connection", problems[0])
        # expected: reported once, as an unconnected end
        problems, found = check_layout(
            after, {"bundles": {"B1": ["CP_J1", "CP1"]}}, before=before
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("not connected", problems[0])
        self.assertEqual(found[0]["designator"], "B1")

    def test_wrong_ends_and_missing_bundle(self):
        layout = make_layout()
        problems, _ = check_layout(
            layout, {"bundles": {"B1": ["CP_J1", "CP_P1"], "B5": ["CP1", "CP_P1"]}}
        )
        self.assertIn("expected", problems[0])
        self.assertIn("B5: not in the saved drawing", problems[1])


class TestEditHarnessLayoutTool(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.doc = tmp / "Test.LdrDoc"
        self.doc.write_bytes(b"")
        self.before = make_layout()
        self.after = copy.deepcopy(self.before)
        self.after["bundles"].append(
            _bundle(
                "B2", "UB2", [1200, 1200, 2000, 1200], "UCP1", "UCPP1", "CP1", "CP_P1"
            )
        )
        self.parse = patch("harness_tools.parse_ldrdoc", side_effect=[self.before, self.after])
        self.parse.start()
        self.bridge = patch(
            "main.altium_bridge._execute_command_locked",
            new_callable=AsyncMock,
            return_value={
                "success": True,
                "result": {"success": True, "saved": True, "not_found": []},
            },
        )
        self.mock_bridge = self.bridge.start()
        self.spec_file = tmp / "harness_layout_spec.txt"
        self.spec_patch = patch("harness_tools.HARNESS_LAYOUT_SPEC_FILE", self.spec_file)
        self.spec_patch.start()
        self.lock_patch = patch("main.BRIDGE_LOCK_FILE", tmp / "bridge.lock")
        self.lock_patch.start()
        # the check against Altium's bundle content has tests of its own
        self.check_patch = patch(
            "harness_tools._altium_bundle_check", AsyncMock(return_value={"checked": False})
        )
        self.check_patch.start()
        self.addCleanup(self.check_patch.stop)

    async def asyncTearDown(self):
        self.lock_patch.stop()
        self.spec_patch.stop()
        self.bridge.stop()
        self.parse.stop()
        self.tmp.cleanup()

    async def test_embedded_models_are_a_warning_before_and_after_the_save(self):
        import harness_tools

        self.before["embedded_3d_models"] = {"count": 2, "of": ["J1"]}
        call = {"document_path": str(self.doc),
                "bundles": [{"designator": "B2", "from": "CP1", "to": "P1"}]}
        # a reply of its own for each call: the tool adds to it
        self.mock_bridge.side_effect = lambda *_: copy.deepcopy(self.mock_bridge.return_value)
        for left, dropped in ((0, True), (2, False)):
            self.after["embedded_3d_models"] = {"count": left, "of": []}
            with patch("harness_tools.parse_ldrdoc", return_value=self.before):
                planned = json.loads(
                    await harness_tools.edit_harness_layout(None, dry_run=True, **call)
                )
            self.assertIn("2 embedded 3D models", " ".join(planned["warnings"]))
            with patch("harness_tools.parse_ldrdoc", side_effect=[self.before, self.after]):
                data = json.loads(await harness_tools.edit_harness_layout(None, **call))
            self.assertTrue(data["success"], data)  # a warning: normal work goes on
            self.assertEqual("dropped 2 of 2" in " ".join(data.get("warnings", [])), dropped)

    async def test_a_drawing_with_closed_beta_objects_is_not_saved(self):
        import harness_tools

        write_wirdoc(self.doc, [{"RECORD": 150, "UniqueID": "DYN"}])
        call = {"document_path": str(self.doc),
                "bundles": [{"designator": "B2", "from": "CP1", "to": "P1"}]}
        data = json.loads(await harness_tools.edit_harness_layout(None, **call))
        self.assertFalse(data["success"])
        self.assertIn("1 dynamic_symbol", data["error"])
        self.assertIn("allow_closed_beta_loss", data["error"])
        self.mock_bridge.assert_not_awaited()
        data = json.loads(
            await harness_tools.edit_harness_layout(None, allow_closed_beta_loss=True, **call)
        )
        self.assertTrue(data["success"], data)
        self.mock_bridge.assert_awaited_once()

    async def test_covering_type_refused_on_an_older_altium(self):
        import harness_tools

        with patch("altium_install.exe_version", return_value=(26, 7, 1, 25)):
            raw = await harness_tools.edit_harness_layout(
                None,
                document_path=str(self.doc),
                coverings=[{"designator": "COV1", "covering_type": "tape"}],
            )
        data = json.loads(raw)
        self.assertFalse(data["success"])
        self.assertIn("needs Altium 26.12 or newer; this Altium is 26.7.1.25", data["errors"][0])
        self.mock_bridge.assert_not_awaited()

    async def test_writes_spec_and_verifies(self):
        import harness_tools

        raw = await harness_tools.edit_harness_layout(
            None,
            document_path=str(self.doc),
            bundles=[{"designator": "B2", "from": "CP1", "to": "P1"}],
        )
        data = json.loads(raw)
        self.assertTrue(data["success"], data)
        self.assertEqual(data["bundles"][0]["from"], "CP1")
        self.assertEqual(data["newly_unrouted_wires"], [])
        self.mock_bridge.assert_awaited_once_with("edit_harness_layout", {})
        lines = self.spec_file.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines[0], f"DOCUMENT|{self.doc.resolve()}")
        self.assertEqual(lines[1], "BUNDLE||B2|||||12000|12000|20000|12000")

    async def test_unconnected_bundle_fails(self):
        import harness_tools

        self.after["bundles"][1]["end2_connection_point"] = None
        raw = await harness_tools.edit_harness_layout(
            None,
            document_path=str(self.doc),
            bundles=[{"designator": "B2", "from": "CP1", "to": "P1"}],
        )
        data = json.loads(raw)
        self.assertFalse(data["success"])
        self.assertIn("not connected", data["problems"][0])

    async def test_wire_side_away_from_bundle_fails_only_for_a_connector_the_call_turned(self):
        """P1's bundle B2 leaves CP_P1 towards -X; turned to 90 its -X wire side faces -Y"""
        import harness_tools

        self.after["connectors"][1]["orientation"] = 90
        with patch("harness_tools.find_dblib", return_value=None):
            raw = await harness_tools.edit_harness_layout(
                None,
                document_path=str(self.doc),
                connectors=[{"designator": "P1", "orientation": 90}],
                wire_sides={"P1": "-X"},
            )
        data = json.loads(raw)
        self.assertFalse(data["success"])
        self.assertTrue(any(p.startswith("wire side: P1:") for p in data["problems"]), data)
        row = data["wire_side_check"]["connectors"][0]
        self.assertEqual((row["faces"], row["bundle_direction"], row["fix_orientation"]), ("-Y", "-X", 0))
        self.assertEqual(data["wire_side_check"]["unknown"], [])   # J1 shows no view

    async def test_wire_side_of_an_untouched_connector_is_a_warning(self):
        import harness_tools

        self.after["connectors"][1]["orientation"] = 90
        with patch("harness_tools.find_dblib", return_value=None):
            raw = await harness_tools.edit_harness_layout(
                None,
                document_path=str(self.doc),
                bundles=[{"designator": "B2", "from": "CP1", "to": "P1"}],
                wire_sides={"P1": "-X"},
            )
        data = json.loads(raw)
        self.assertTrue(data["success"], data)
        self.assertTrue(any(w.startswith("wire side: P1:") for w in data["warnings"]))

    async def test_view_rendered_empty_fails(self):
        """a picture that came out without its part is reported; one that was already
        empty before the call is listed but does not fail it"""
        import harness_tools

        self.before["empty_physical_views"] = ["J9"]
        self.after["empty_physical_views"] = ["J9", "P1"]
        raw = await harness_tools.edit_harness_layout(
            None,
            document_path=str(self.doc),
            bundles=[{"designator": "B2", "from": "CP1", "to": "P1"}],
        )
        data = json.loads(raw)
        self.assertFalse(data["success"])
        self.assertEqual(data["empty_physical_views"], ["J9", "P1"])
        self.assertEqual(data["newly_empty_physical_views"], ["P1"])
        self.assertIn("physical view rendered without its part: P1", data["problems"])
        self.assertIn("delete the Physical View", data["empty_physical_views_hint"])

    async def test_new_view_renders_in_runs_of_its_own(self):
        import harness_tools

        self.after = copy.deepcopy(self.before)
        self.after["connectors"][0]["views"] = [_view()]
        rendered = copy.deepcopy(self.before)
        rendered["connectors"][0]["views"] = [_view(hidden=True)]
        self.parse.stop()
        self.parse = patch(
            "harness_tools.parse_ldrdoc", side_effect=[self.before, rendered, self.after]
        )
        self.parse.start()
        specs = []

        async def bridge(command, params):
            specs.append(self.spec_file.read_text(encoding="utf-8-sig").splitlines())
            results = [
                {
                    "success": True,
                    "saved": True,
                    "not_found": [],
                    "render_pending": ["UJ1"],
                },
                {"success": True, "project_reloaded": True},
                {
                    "success": True,
                    "saved": True,
                    "not_found": [],
                    "views_rendered": 1,
                    "connection_point_pins_synced": 0,
                    "render_pending": [],
                },
                {"success": True, "saved": True, "not_found": [], "views_changed": 1},
                {
                    "success": True,
                    "saved": True,
                    "not_found": [],
                    "connection_point_pins_synced": 3,
                },
            ]
            return {"success": True, "result": results[len(specs) - 1]}

        self.mock_bridge.side_effect = bridge
        raw = await harness_tools.edit_harness_layout(
            None,
            document_path=str(self.doc),
            connectors=[{"designator": "J1", "view": "physical"}],
        )
        data = json.loads(raw)
        self.assertTrue(data["success"], data)
        self.assertEqual(data["views_rendered"], 1)
        self.assertTrue(data["reloaded"])
        self.assertEqual(data["render_pending"], [])
        doc = f"DOCUMENT|{self.doc.resolve()}"
        self.assertEqual(specs[0], [doc, "VIEW|UJ1|physical|1"])
        self.assertEqual(specs[1], [doc, "RELOADPROJECT"])
        self.assertEqual(specs[2], [doc, "RENDER|UJ1"])
        # shown only once the saved picture holds the part
        self.assertEqual(specs[3], [doc, "SHOWVIEW|UJ1"])
        # the last run only gives the rendered connector its pins back
        self.assertEqual(specs[4], [doc])
        self.assertEqual(data["connection_point_pins_synced"], 3)

    async def test_view_rendered_without_part_stays_hidden(self):
        """a render that stored no picture of the part is never shown (a shown main
        view without its picture crashes Altium), and the pins are still repaired"""
        import harness_tools

        blank = copy.deepcopy(self.before)
        blank["connectors"][0]["views"] = [_view(hidden=True, rendered=False)]
        self.parse.stop()
        self.parse = patch(
            "harness_tools.parse_ldrdoc", side_effect=[self.before, blank, blank]
        )
        self.parse.start()
        specs = []

        async def bridge(command, params):
            specs.append(self.spec_file.read_text(encoding="utf-8-sig").splitlines())
            results = [
                {"success": True, "saved": True, "not_found": [], "render_pending": ["UJ1"]},
                {"success": True, "project_reloaded": True},
                {"success": True, "saved": True, "not_found": [], "views_rendered": 1},
                {"success": True, "saved": True, "not_found": [],
                 "connection_point_pins_synced": 3},
            ]
            return {"success": True, "result": results[len(specs) - 1]}

        self.mock_bridge.side_effect = bridge
        raw = await harness_tools.edit_harness_layout(
            None,
            document_path=str(self.doc),
            connectors=[{"designator": "J1", "view": "physical"}],
        )
        data = json.loads(raw)
        doc = f"DOCUMENT|{self.doc.resolve()}"
        self.assertFalse(data["success"])
        self.assertEqual(data["views_without_part"], ["J1"])
        self.assertIn("rendered without its part", data["error"])
        self.assertEqual(data["views_rendered"], 0)
        self.assertEqual(data["render_pending"], ["UJ1"])
        self.assertEqual(specs[2], [doc, "RENDER|UJ1"])
        self.assertEqual(specs[3], [doc])
        self.assertFalse(any("SHOWVIEW" in line for s in specs for line in s))
        self.assertEqual(data["connection_point_pins_synced"], 3)

    async def test_call_without_changes_repairs_pins(self):
        import harness_tools

        self.before["connectors"][0]["unassigned_pins"] = ["1"]
        raw = await harness_tools.edit_harness_layout(None, document_path=str(self.doc))
        self.assertTrue(json.loads(raw)["success"])
        lines = self.spec_file.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines, [f"DOCUMENT|{self.doc.resolve()}"])

    async def test_unheld_connector_pins_need_no_run(self):
        """pins of a connector no connection point holds cannot be repaired: no run"""
        import harness_tools

        self.before["connectors"][0]["unassigned_pins"] = ["3", "4"]
        self.before["connectors"][0]["connection_point"] = None
        raw = await harness_tools.edit_harness_layout(None, document_path=str(self.doc))
        self.assertEqual(json.loads(raw)["error"], "nothing to change")
        self.mock_bridge.assert_not_awaited()

    async def test_nothing_to_change(self):
        import harness_tools

        raw = await harness_tools.edit_harness_layout(None, document_path=str(self.doc))
        self.assertEqual(json.loads(raw)["error"], "nothing to change")
        self.mock_bridge.assert_not_awaited()

    async def test_dry_run_and_errors_never_reach_altium(self):
        import harness_tools

        raw = await harness_tools.edit_harness_layout(
            None,
            document_path=str(self.doc),
            bundles=[{"designator": "B2", "from": "CP1", "to": "P1"}],
            dry_run=True,
        )
        self.assertTrue(json.loads(raw)["dry_run"])
        self.parse.stop()
        self.parse = patch("harness_tools.parse_ldrdoc", return_value=self.before)
        self.parse.start()
        raw = await harness_tools.edit_harness_layout(
            None, document_path=str(self.doc), bundles=[{"from": "CP1", "to": "X"}]
        )
        self.assertFalse(json.loads(raw)["success"])
        raw = await harness_tools.edit_harness_layout(None, document_path=str(self.doc) + "x")
        self.assertIn("not an existing .LdrDoc", json.loads(raw)["error"])
        self.mock_bridge.assert_not_awaited()

    async def test_covering_parameters_and_cp_associated_parts(self):
        spec = build_layout_spec(
            make_layout(),
            coverings=[
                {
                    "designator": "COV1",
                    "part_number": "SLEEVE-12",
                    "source_library": "my.DbLib",
                    "comment": "SLEEVE-12",
                    "parameters": {
                        "Description": "Braided Sleeve 12 mm",
                        "Manufacturer 1": "Acme",
                    },
                    "delete_parameters": ["OldCol"],
                    "blank_parameters": ["Finish"],
                }
            ],
            connection_points=[
                {
                    "designator": "CP1",
                    "associated_parts": [
                        {
                            "part_number": "TERM-BOOT",
                            "source_library": "my.DbLib",
                            "source_table": "terminals-db.csv",
                            "description": "Boot Terminal",
                            "parameters": {"Manufacturer 1": "Acme"},
                        }
                    ],
                }
            ],
        )
        self.assertEqual(spec["errors"], [])
        self.assertEqual(
            records_of(spec, "CPASSOC"),
            [
                [
                    "CPASSOC",
                    "UCP1",
                    "TERM-BOOT",
                    "my.DbLib",
                    "terminals-db.csv",
                    "Boot Terminal",
                    "Manufacturer 1",
                    "Acme",
                ]
            ],
        )
        self.assertEqual(
            records_of(spec, "OBJPARAM"),
            [
                ["OBJPARAM", "UCOV1", "Comment", "SLEEVE-12"],
                ["OBJPARAM", "UCOV1", "Description", "Braided Sleeve 12 mm"],
                ["OBJPARAM", "UCOV1", "Manufacturer 1", "Acme"],
                ["OBJPARAM", "UCOV1", "Finish", ""],
            ],
        )
        self.assertEqual(
            records_of(spec, "OBJDELPARAM"),
            [["OBJDELPARAM", "UCOV1", "OldCol"]],
        )

    async def test_sync_harness_library_on_ldrdoc(self):
        import harness_tools

        dblib = Path(self.tmp.name) / "my.DbLib"
        csv_mech = Path(self.tmp.name) / "mechanicals-db.csv"
        csv_term = Path(self.tmp.name) / "terminals-db.csv"
        csv_mech.write_text(
            "PartNumber,Description,Manufacturer 1,Manufacturer Part Number 1\n"
            "SLEEVE-12,Braided Sleeve 12 mm,Acme,ACM-12\n",
            encoding="utf-8",
        )
        csv_term.write_text(
            "PartNumber,Description,Manufacturer 1,Manufacturer Part Number 1\n"
            "TERM-BOOT,Boot Terminal,Acme,ACM-BT\n",
            encoding="utf-8",
        )
        dblib.write_text(
            "[DatabaseLinks]\n"
            'ConnectionString=Provider=MSDASQL.1;Extended Properties="'
            f'Driver={{Microsoft Access Text Driver (*.txt, *.csv)}};Dbq={self.tmp.name}\\;Extensions=csv;"\n'
            "[Table1]\nTableName=mechanicals-db.csv\nEnabled=True\n"
            "[Table2]\nTableName=terminals-db.csv\nEnabled=True\n",
            encoding="utf-8",
        )
        self.before["coverings"][0]["part_number"] = "SLEEVE-12"
        self.before["coverings"][0]["parameters"] = {"StaleCol": "old"}
        self.before["connection_points"][1]["associated_parts"] = [
            {"part_number": "TERM-BOOT", "parameters": {}}
        ]
        self.after["coverings"][0]["parameters"] = {"Description": "Braided Sleeve 12 mm"}
        self.parse.stop()
        self.parse = patch(
            "harness_tools.parse_ldrdoc",
            side_effect=[self.before, self.before, self.after],
        )
        self.parse.start()
        specs = self._record_specs()
        raw = await harness_tools.sync_harness_library(
            None,
            document_path=str(self.doc),
            dblib_path=str(dblib),
            delete_stale_parameters=["StaleCol"],
        )
        data = json.loads(raw)
        self.assertTrue(data["success"], data)
        self.assertEqual(data["coverings_synced_count"], 1)
        self.assertEqual(data["associated_parts_synced_count"], 1)
        self.assertEqual(data["stale_parameters_deleted"], {"StaleCol": ["COV1"]})
        self.assertIn(harness_tools.DESCRIPTION_VOLATILE_WARNING, data["warnings"])
        self.assertEqual(len(specs), 2)
        lines = specs[0]
        self.assertIn(
            "CPASSOC|UCP1|TERM-BOOT|my.DbLib|terminals-db.csv|Boot Terminal|"
            "PartNumber|TERM-BOOT|Manufacturer 1|Acme|Manufacturer Part Number 1|ACM-BT",
            lines,
        )
        self.assertIn("OBJPARAM|UCOV1|Comment|SLEEVE-12", lines)
        self.assertIn("OBJPARAM|UCOV1|Manufacturer 1|Acme", lines)
        self.assertIn("OBJDELPARAM|UCOV1|StaleCol", lines)
        # the Description goes last, in a run of its own
        self.assertEqual(
            specs[1],
            [
                f"DOCUMENT|{self.doc.resolve()}",
                "OBJPARAM|UCOV1|Description|Braided Sleeve 12 mm",
            ],
        )

    def _covering_library(self):
        """A library holding the part of the first covering, with a description."""
        from csv_dblib import DbLib, DbTable

        row = {"PartNumber": "K-1", "Description": "Sleeve"}
        table = DbTable(name="parts", key="PartNumber", rows={"K-1": row}, columns=list(row))
        self.before["coverings"][0].update(part_number="K-1", parameters={})
        self.after["coverings"][0].update(
            part_number="K-1", parameters={"Description": "Sleeve"})
        return DbLib(path=None, name="my.DbLib", tables={"parts": table})

    async def test_dropped_3d_models_are_a_warning_when_a_later_run_fails(self):
        """The first run saved the drawing, the run writing the descriptions failed."""
        import harness_tools

        library = self._covering_library()
        self.before["embedded_3d_models"] = {"count": 2, "of": ["J1"]}
        self.after["embedded_3d_models"] = {"count": 0, "of": []}
        call = {"coverings": [
            {"designator": "COV1", "parameters": {"Size": "12", "Description": "Sleeve"}}]}

        async def edit():
            return json.loads(await harness_tools.edit_harness_layout(None, str(self.doc), **call))

        async def sync():
            return await harness_tools._sync_layout_from_library(None, str(self.doc), library)

        def saved_file(_path):
            return self.after if self.mock_bridge.await_count else self.before

        not_saved = {"success": True, "result": {"success": False, "saved": False}}
        for tool in (edit, sync):
            for failure in (not_saved, TimeoutError("no answer")):
                with self.subTest(tool=tool.__name__, failure=failure):
                    self.mock_bridge.reset_mock()
                    self.mock_bridge.side_effect = [
                        copy.deepcopy(self.mock_bridge.return_value), copy.deepcopy(failure)]
                    with patch("harness_tools.parse_ldrdoc", side_effect=saved_file):
                        data = await tool()
                    self.assertEqual(self.mock_bridge.await_count, 2)
                    self.assertFalse(data["success"])
                    self.assertIn("dropped 2 of 2", " ".join(data.get("warnings", [])))

    async def test_an_allowed_layout_sync_writes_the_descriptions(self):
        import harness_tools

        write_wirdoc(self.doc, [{"RECORD": 150, "UniqueID": "DYN"}])
        dblib = self.doc.with_name("my.DbLib")
        dblib.write_text("", encoding="utf-8")
        library = self._covering_library()
        specs = self._record_specs()

        def saved_file(_path):
            return self.after if specs else self.before

        with (
            patch("harness_tools.load_dblib", return_value=library),
            patch("harness_tools.parse_ldrdoc", side_effect=saved_file),
        ):
            data = json.loads(await harness_tools.sync_harness_library(
                None, str(self.doc), dblib_path=str(dblib), allow_closed_beta_loss=True))
        self.assertTrue(data["success"], data)
        self.assertEqual(specs[-1][1:], ["OBJPARAM|UCOV1|Description|Sleeve"])

    async def test_layout_sync_warns_of_dropped_3d_models(self):
        import harness_tools

        library = self._covering_library()
        self.before["embedded_3d_models"] = {"count": 2, "of": ["J1"]}

        def saved_file(_path):
            return self.after if self.mock_bridge.await_count else self.before

        for left, warned in ((0, True), (2, False)):
            self.mock_bridge.reset_mock()
            self.after["embedded_3d_models"] = {"count": left, "of": []}
            with patch("harness_tools.parse_ldrdoc", side_effect=saved_file):
                data = await harness_tools._sync_layout_from_library(None, str(self.doc), library)
            self.assertTrue(data["success"], data)
            self.assertEqual("dropped 2 of 2" in " ".join(data["warnings"]), warned)

    async def test_layout_sync_keeps_the_library_s_own_part_number(self):
        """A table keyed by another column can have a PartNumber column of its own;
        without one, the parameter is the key"""
        import harness_tools
        from csv_dblib import DbLib, DbTable

        own = {"Id": "K-1", "PartNumber": "MPN-1", "Description": "Sleeve"}
        for row, expected in ((own, "MPN-1"), ({"Id": "K-1", "Size": "12"}, "K-1")):
            table = DbTable(name="parts", key="Id", rows={"K-1": row}, columns=list(row))
            library = DbLib(path=None, name="my.DbLib", tables={"parts": table})
            layout = make_layout()
            layout["coverings"][0].update(part_number="K-1", parameters={})
            edit = AsyncMock(return_value=json.dumps({"success": True}))
            with (
                patch("harness_tools.parse_ldrdoc", return_value=layout),
                patch("harness_tools.edit_harness_layout", edit),
            ):
                await harness_tools._sync_layout_from_library(None, str(self.doc), library)
            covering = edit.await_args.kwargs["coverings"][0]
            self.assertEqual(covering["parameters"]["PartNumber"], expected)
            self.assertEqual(covering["part_number"], "K-1")  # the link stays the key

    def _record_specs(self) -> list[list[str]]:
        specs: list[list[str]] = []

        async def bridge(command, params):
            specs.append(self.spec_file.read_text(encoding="utf-8-sig").splitlines())
            return {
                "success": True,
                "result": {"success": True, "saved": True, "not_found": [], "parameters_set": 1},
            }

        self.mock_bridge.side_effect = bridge
        return specs

    async def test_description_after_render_runs(self):
        """a Description is written after the reload / render runs, which drop it"""
        import harness_tools

        self.after = copy.deepcopy(self.before)
        self.after["connectors"][0]["views"] = [_view()]
        self.after["coverings"][0]["parameters"] = {"Description": "Sleeve"}
        self.parse.stop()
        self.parse = patch(
            "harness_tools.parse_ldrdoc", side_effect=[self.before, self.after, self.after]
        )
        self.parse.start()
        specs = []

        async def bridge(command, params):
            specs.append(self.spec_file.read_text(encoding="utf-8-sig").splitlines())
            first = {"success": True, "saved": True, "not_found": [], "render_pending": ["UJ1"]}
            rest = {"success": True, "saved": True, "not_found": [], "views_rendered": 1}
            return {"success": True, "result": first if len(specs) == 1 else rest}

        self.mock_bridge.side_effect = bridge
        raw = await harness_tools.edit_harness_layout(
            None,
            document_path=str(self.doc),
            connectors=[{"designator": "J1", "view": "physical"}],
            coverings=[{"designator": "COV1", "parameters": {"Description": "Sleeve"}}],
        )
        data = json.loads(raw)
        self.assertTrue(data["success"], data)
        doc = f"DOCUMENT|{self.doc.resolve()}"
        self.assertEqual([s[1:] for s in specs[1:3]], [["RELOADPROJECT"], ["RENDER|UJ1"]])
        self.assertEqual(specs[-1], [doc, "OBJPARAM|UCOV1|Description|Sleeve"])
        self.assertNotIn("OBJPARAM|UCOV1|Description|Sleeve", specs[0])

    async def test_rerender_views_runs_render_then_pin_repair(self):
        import harness_tools

        self.before["connectors"][0]["views"] = [_view()]
        self.before["connectors"][0]["views"][0]["image"] = {"file_name": "OLD"}
        self.before["empty_physical_views"] = ["J1"]
        self.after = copy.deepcopy(self.before)
        self.after["connectors"][0]["views"][0]["image"] = {"file_name": "NEW"}
        self.after["empty_physical_views"] = []
        self.parse.stop()
        self.parse = patch(
            "harness_tools.parse_ldrdoc", side_effect=[self.before, self.after, self.after]
        )
        self.parse.start()
        specs = self._record_specs()
        raw = await harness_tools.edit_harness_layout(
            None, document_path=str(self.doc), rerender_views="empty"
        )
        data = json.loads(raw)
        self.assertTrue(data["success"], data)
        self.assertEqual(data["views_rerendered"], ["J1"])
        doc = f"DOCUMENT|{self.doc.resolve()}"
        self.assertEqual(
            specs, [[doc], [doc, "RENDER|UJ1"], [doc, "SHOWVIEW|UJ1"], [doc]]
        )

    async def test_rerender_still_empty_fails(self):
        import harness_tools

        self.before["connectors"][0]["views"] = [_view()]
        # the render keeps the views hidden; the picture still shows no part
        rendered = copy.deepcopy(self.before)
        rendered["connectors"][0]["views"][0]["hidden"] = True
        rendered["connectors"][0]["views"][0]["image"]["empty"] = True
        self.after = copy.deepcopy(rendered)
        self.parse.stop()
        self.parse = patch(
            "harness_tools.parse_ldrdoc", side_effect=[self.before, rendered, self.after]
        )
        self.parse.start()
        specs = self._record_specs()
        raw = await harness_tools.edit_harness_layout(
            None, document_path=str(self.doc), rerender_views=["J1"]
        )
        data = json.loads(raw)
        doc = f"DOCUMENT|{self.doc.resolve()}"
        self.assertFalse(data["success"])
        self.assertIn("physical view not re-rendered with its part: J1", data["problems"])
        self.assertEqual(data["views_without_part"], ["J1"])
        # never shown, and the pins are repaired all the same
        self.assertEqual(specs, [[doc], [doc, "RENDER|UJ1"], [doc]])

    async def test_rerender_refuses_unknown_and_symbol_view(self):
        import harness_tools

        self.parse.stop()
        self.parse = patch("harness_tools.parse_ldrdoc", return_value=self.before)
        self.parse.start()
        raw = await harness_tools.edit_harness_layout(
            None, document_path=str(self.doc), rerender_views=["J1", "X9"]
        )
        errors = json.loads(raw)["errors"]
        self.assertIn("rerender_views: J1 shows no physical view (set view: physical)", errors)
        self.assertIn("rerender_views: no connector 'X9'", errors)
        raw = await harness_tools.edit_harness_layout(
            None, document_path=str(self.doc), rerender_views="empty"
        )
        self.assertEqual(json.loads(raw)["views_rerendered"], [])
        self.mock_bridge.assert_not_awaited()

    async def test_description_runs_after_the_other_records(self):
        import harness_tools

        self.after = copy.deepcopy(self.before)
        self.after["coverings"][0]["parameters"] = {"Description": "Sleeve"}
        self.parse.stop()
        self.parse = patch("harness_tools.parse_ldrdoc", side_effect=[self.before, self.after])
        self.parse.start()
        specs = self._record_specs()
        raw = await harness_tools.edit_harness_layout(
            None,
            document_path=str(self.doc),
            coverings=[{"designator": "COV1", "parameters": {"Description": "Sleeve"}}],
        )
        self.assertTrue(json.loads(raw)["success"], raw)
        doc = f"DOCUMENT|{self.doc.resolve()}"
        self.assertEqual(
            specs,
            [[doc, "COVERING|UCOV1||||||"], [doc, "OBJPARAM|UCOV1|Description|Sleeve"]],
        )

    def test_split_description_records(self):
        import harness_tools

        recs = [
            ["COVERING", "U1"],
            ["OBJPARAM", "U1", "Description", "x"],
            ["OBJPARAM", "U1", "DESCRIPTION 2", "y"],
            ["OBJDELPARAM", "U1", "Description"],
        ]
        other, desc = harness_tools._split_description_records(recs)
        self.assertEqual(desc, [["OBJPARAM", "U1", "Description", "x"]])
        self.assertEqual(len(other), 3)

    async def test_description_missing_from_saved_file_fails(self):
        import harness_tools

        self.after = copy.deepcopy(self.before)
        self.parse.stop()
        self.parse = patch("harness_tools.parse_ldrdoc", side_effect=[self.before, self.after])
        self.parse.start()
        self._record_specs()
        raw = await harness_tools.edit_harness_layout(
            None,
            document_path=str(self.doc),
            coverings=[
                {"designator": "COV1", "comment": "X", "parameters": {"Description": "Sleeve"}}
            ],
        )
        data = json.loads(raw)
        self.assertFalse(data["success"])
        self.assertIn("Description not in the saved file: COV1", data["problems"])


def _storage(*images):
    """A 'Storage' stream holding (name, PIL image) pairs as Altium embeds them."""
    import io
    import struct
    import zlib

    out = b"\x1e\x00\x00\x00|HEADER=Icon storage|Weight=1\x00"
    for name, im in images:
        buf = io.BytesIO()
        im.save(buf, format="BMP")
        blob = zlib.compress(buf.getvalue())
        out += bytes([0xD0, len(name)]) + name + struct.pack("<i", len(blob)) + blob
    return out


class TestEmptyViewPictures(unittest.TestCase):
    def _pictures(self):
        from PIL import Image, ImageDraw

        solid = Image.new("RGB", (200, 200), (255, 255, 255))
        ImageDraw.Draw(solid).rectangle([60, 40, 140, 160], fill=(170, 170, 170))
        outline = Image.new("RGB", (200, 200), (255, 255, 255))
        ImageDraw.Draw(outline).rectangle([60, 40, 140, 160], outline=(255, 90, 90))
        blank = Image.new("RGB", (200, 200), (255, 255, 255))
        return solid, outline, blank

    def test_outline_only_and_blank_pictures_are_empty(self):
        from harness_layout import image_extents, image_stats

        solid, outline, blank = self._pictures()
        stats = image_stats(
            _storage((b"SOLID", solid), (b"OUTLINE", outline), (b"BLANK", blank))
        )
        self.assertFalse(stats["SOLID"]["empty"])
        self.assertEqual(stats["SOLID"]["fill"], 1.0)
        self.assertTrue(stats["OUTLINE"]["empty"])
        self.assertLess(stats["OUTLINE"]["fill"], 0.1)
        self.assertEqual(stats["BLANK"], {"extent": None, "fill": 0.0, "empty": True})
        # the outline still has an extent (its box); a blank picture has none
        extents = image_extents(_storage((b"OUTLINE", outline), (b"BLANK", blank)))
        self.assertEqual(set(extents), {"OUTLINE"})

    def test_light_part_is_not_empty(self):
        """a near-white part on the white background (11 grey levels apart) is a part"""
        from harness_layout import image_stats
        from PIL import Image, ImageDraw

        light = Image.new("RGB", (200, 200), (255, 255, 255))
        ImageDraw.Draw(light).rectangle([60, 40, 140, 160], fill=(244, 244, 244))
        ImageDraw.Draw(light).rectangle([90, 90, 100, 96], fill=(200, 200, 200))
        stats = image_stats(_storage((b"LIGHT", light)))
        self.assertFalse(stats["LIGHT"]["empty"])
        self.assertGreater(stats["LIGHT"]["fill"], 0.9)
        # its extent still comes from the strong pixels only
        self.assertIsNotNone(stats["LIGHT"]["extent"])

    def test_empty_physical_views_lists_shown_views_only(self):
        from harness_layout import empty_physical_views

        def conn(des, empty, hidden=False, kind="ePhysicalView"):
            image = {"x1": 0, "y1": 0, "x2": 10, "y2": 10, "empty": empty}
            view = {"type": kind, "hidden": hidden, "image": image}
            return {"designator": des, "views": [view]}

        conns = [
            conn("P10", True),
            conn("P2", True),
            conn("P3", False),
            conn("P4", True, hidden=True),  # shown as its symbol
            {
                # shown without any picture: Altium raises a .NET error on it
                "designator": "P5",
                "views": [{"type": "ePhysicalView", "hidden": False, "image": None}],
            },
            {
                "designator": "P6",  # not rendered yet, kept hidden
                "views": [{"type": "ePhysicalView", "hidden": True, "image": None}],
            },
        ]
        self.assertEqual(empty_physical_views(conns), ["P2", "P5", "P10"])

    def test_report_names_only_new_empty_views(self):
        import harness_tools

        none = harness_tools._empty_views_report({}, {"empty_physical_views": []})
        self.assertEqual(none, {})
        r = harness_tools._empty_views_report(
            {"empty_physical_views": ["P1"]}, {"empty_physical_views": ["P1", "J2"]}
        )
        self.assertEqual(r["newly_empty_physical_views"], ["J2"])


if __name__ == "__main__":
    unittest.main()


class TestSegmentViews(unittest.TestCase):
    """bundles[].segment_view (Altium 26.12+): SEGVIEW records and their check."""

    def test_records(self):
        spec = build_layout_spec(make_layout(), bundles=[
            {"designator": "B1", "segment_view": {"x": 12000, "y": 9000, "zoom": 1.5}}])
        self.assertEqual(spec["errors"], [])
        self.assertEqual(records_of(spec, "SEGVIEW"), [["SEGVIEW", "UB1", "1", 12000, 9000, "1.5"]])
        spec = build_layout_spec(make_layout(), bundles=[{"designator": "B1", "segment_view": False}])
        self.assertEqual(records_of(spec, "SEGVIEW"), [["SEGVIEW", "UB1", "0", "", "", ""]])

    def test_bad_values_refused(self):
        for bad in ({"x": 1}, {"zoom": 0}, {"show": False, "zoom": 2}, "yes"):
            spec = build_layout_spec(make_layout(), bundles=[{"designator": "B1", "segment_view": bad}])
            self.assertTrue(spec["errors"], bad)

    def test_check_reads_the_saved_view(self):
        spec = build_layout_spec(make_layout(), bundles=[
            {"designator": "B1", "segment_view": {"x": 12000, "y": 9000, "zoom": 1.5}}])
        saved = make_layout()
        problems, _ = check_layout(saved, spec["expect"])
        self.assertTrue(any("no segment view" in p for p in problems), problems)
        saved["bundles"][0]["segment_view"] = {"x": 1200, "y": 900, "zoom": 1.5}
        problems, _ = check_layout(saved, spec["expect"])
        self.assertFalse([p for p in problems if "segment view" in p], problems)
