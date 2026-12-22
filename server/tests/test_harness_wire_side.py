"""Wire side of layout connectors (harness_wire_side) and flat_layout turning connectors
with it: synthetic layouts only (no Altium, no files)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from csv_dblib import DbLib, DbTable  # noqa: E402
from harness_flat_layout import FlatLayoutError, plan_flat_layout  # noqa: E402
from harness_wire_side import (  # noqa: E402
    check_wire_sides,
    orientation_facing,
    parse_wire_side,
    picture_angle,
    wire_side_faces,
    wire_sides_for,
)


def _conn(des, cp, x, y, ori=0, mirrored=False, pn="CONN-4P", view=True, angle=0.0, hidden=False):
    c = {"designator": des, "connection_point": cp, "location": {"x": x, "y": y},
         "orientation": ori, "mirrored": mirrored, "part_number": pn, "unique_id": "C" + des,
         "texts": {}}
    c["views"] = [{"type": "ePhysicalView", "main": True, "hidden": hidden,
                   "rotation_angle": angle, "image": None}] if view else []
    return c


def _layout(ori=0, mirrored=False, **kw):
    """P1 with its point CP_P1 to its right; bundle B1 runs right to J1's point."""
    return {
        "connectors": [_conn("P1", "CP_P1", 100, 100, ori, mirrored, **kw),
                       _conn("J1", "CP_J1", 309, 100, 0, False, pn="CONN-2P")],
        "connection_points": [
            {"designator": "CP_P1", "location": {"x": 105, "y": 100}, "unique_id": "U1"},
            {"designator": "CP_J1", "location": {"x": 300, "y": 100}, "unique_id": "U2"},
        ],
        "bundles": [{"designator": "B1", "unique_id": "B1", "points": [105, 100, 300, 100],
                     "end1_connection_point": "CP_P1", "end2_connection_point": "CP_J1",
                     "length": {"mm": 100}, "wires": ["W1"]}],
    }


def _lib(rows):
    table = DbTable(name="connectors.csv", key="PartNumber", rows=rows)
    return DbLib(path=None, name="my.DbLib", tables={table.name: table})


def test_parse_wire_side():
    assert parse_wire_side("+x") == "+X"
    assert parse_wire_side(" Y- ") == "-Y"
    assert parse_wire_side("left") is None
    assert parse_wire_side("") is None


def test_picture_turns_counter_clockwise_and_clockwise_when_mirrored():
    c = _conn("P1", "CP", 0, 0, 90)
    assert picture_angle(c) == 90
    assert wire_side_faces("+X", c) == (0, 1)
    m = _conn("P1", "CP", 0, 0, 270, mirrored=True)
    assert picture_angle(m) == 90                      # -270 = +90
    assert wire_side_faces("+X", m) == (0, 1)
    r = _conn("P1", "CP", 0, 0, 90, angle=90.0)        # the view's own rotation adds
    assert picture_angle(r) == 180


def test_check_passes_and_flags_with_the_fixing_orientation():
    lay = _layout(0)
    sides = {"P1": {"wire_side": "+X", "source": "test"}, "J1": {"wire_side": "-X", "source": "test"}}
    rep = check_wire_sides(lay, sides)
    assert rep["problems"] == [] and all(r["ok"] for r in rep["connectors"])
    lay = _layout(90)                                   # a quarter turn off
    rep = check_wire_sides(lay, sides)
    p1 = next(r for r in rep["connectors"] if r["designator"] == "P1")
    assert (p1["ok"], p1["faces"], p1["bundle_direction"], p1["fix_orientation"]) == (False, "+Y", "+X", 0)
    assert rep["problems"] and rep["problems"][0].startswith("P1:")


def test_mirrored_connector_fix_accounts_for_clockwise_turn():
    lay = _layout(270, mirrored=True)
    rep = check_wire_sides(lay, {"P1": {"wire_side": "+Y", "source": "test"}})
    p1 = rep["connectors"][0]
    # +Y turned clockwise by 270 points -X; the bundle leaves to +X: 90 (clockwise) faces it
    assert (p1["faces"], p1["ok"], p1["fix_orientation"]) == ("-X", False, 90)
    assert wire_side_faces("+Y", lay["connectors"][0], 90) == (1, 0)
    assert orientation_facing("+Y", lay["connectors"][0], (1, 0)) == 90


def test_unknown_symbol_view_and_invalid_values():
    lay = _layout(0, hidden=True)                       # P1 shown as its symbol: skipped
    rep = check_wire_sides(lay, {"J1": {"invalid": "left", "source": "connectors.csv 'Layout Wire Side'"}})
    assert rep["connectors"] == [] and rep["unknown"] == []
    assert "is not +X" in rep["problems"][0]
    rep = check_wire_sides(_layout(0), {})
    assert sorted(rep["unknown"]) == ["J1", "P1"]


def test_wire_sides_from_library_and_overrides():
    lay = _layout(0)
    lib = _lib({"CONN-4P": {"PartNumber": "CONN-4P", "layout wire side": "+x"},
                "CONN-2P": {"PartNumber": "CONN-2P", "Layout Wire Side": "-X"}})
    sides = wire_sides_for(lay, lib)
    assert sides["P1"]["wire_side"] == "+X" and sides["J1"]["wire_side"] == "-X"
    sides = wire_sides_for(lay, lib, overrides={"CONN-2P": "+Y", "P1": "-Y"})
    assert sides["P1"] == {"wire_side": "-Y", "source": "wire_sides (designator)"}
    assert sides["J1"]["source"] == "wire_sides (part number)"
    assert wire_sides_for(lay, None) == {}


def test_bundle_direction_without_bundle_uses_the_connection_point():
    lay = _layout(0)
    lay["bundles"] = []
    rep = check_wire_sides(lay, {"P1": {"wire_side": "+X", "source": "t"}})
    assert rep["connectors"][0]["bundle_direction"] == "+X"


def _tree():
    lay = _layout(90)                                    # P1 a quarter turn off
    lay["connectors"][1]["orientation"] = 270
    lay["connectors"][1]["mirrored"] = True
    return lay


def test_flat_layout_turns_connectors_to_face_their_bundle():
    lay = _tree()
    plan = plan_flat_layout(lay, {"root": "P1", "wire_sides": {"P1": "+X", "J1": "+X"}})
    out = {c["designator"]: c for c in plan["connectors"]}
    assert out["P1"]["orientation"] == 0                 # +X faces the trunk on the right
    assert out["P1"]["x"] < out["P1"]["connection_point"]["x"]
    # J1 (mirrored) at the far end: its wire side must face left, its body right
    turned = dict(lay["connectors"][1], orientation=out["J1"]["orientation"])
    assert wire_side_faces("+X", turned) == (-1, 0)
    assert out["J1"]["x"] > out["J1"]["connection_point"]["x"]
    assert plan["report"]["oriented_by_wire_side"] == ["J1", "P1"]
    assert "wire_side_unknown" not in plan["report"]


def test_flat_layout_reports_connectors_without_wire_side():
    plan = plan_flat_layout(_tree(), {"root": "P1", "wire_sides": {"P1": "+X"}})
    assert plan["report"]["wire_side_unknown"] == ["J1"]
    with pytest.raises(FlatLayoutError):
        plan_flat_layout(_tree(), {"root": "P1", "wire_sides": {"P1": "up"}})


def test_flat_layout_mirrored_connector_turns_the_way_its_picture_does():
    """without a wire side, a mirrored connector's orientation changes by -90 per
    quarter turn its body offset turns, so picture and body turn together"""
    lay = _tree()
    lay["connectors"][1]["location"] = {"x": 300, "y": 109}   # J1's body above its point
    plan = plan_flat_layout(lay, {"root": "P1"})
    j1 = next(c for c in plan["connectors"] if c["designator"] == "J1")
    # the body went from above (+Y) to the right (+X): one clockwise quarter turn of the
    # body, so the mirrored connector's orientation grows by 90 (270 -> 0)
    assert (j1["x"] - j1["connection_point"]["x"], j1["y"] - j1["connection_point"]["y"]) == (90, 0)
    assert j1["orientation"] == 0
