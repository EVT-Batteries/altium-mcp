"""_dragged_wires: wire ends on a moved connector's pins follow it (no Altium)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness_tools import _dragged_wires  # noqa: E402


def _pin(uid, x, y):
    return {"unique_id": uid, "hot_end": {"x": x, "y": y}}


def _doc():
    # P1 part A at (100, 100) DXP with pin PA1 at (90, 100); part B at (100, 50), pin PB1
    return {
        "connectors": [
            {"designator": "P1", "current_part_id": 1, "location": {"x": 100, "y": 100},
             "pins": [_pin("PA1", 90, 100)]},
            {"designator": "P1", "current_part_id": 2, "location": {"x": 100, "y": 50},
             "pins": [_pin("PB1", 90, 50)]},
        ],
        "wires": [
            {"designator": "W1", "points": [10, 100, 90, 100], "end_vertex2_conn_uid": "PA1",
             "designator_pos": {"x": 50, "y": 101}, "comment_pos": {"x": 60, "y": 101}},
            # attached by position only (no end uid)
            {"designator": "W2", "points": [90, 50, 10, 50]},
            {"designator": "W3", "points": [10, 20, 30, 20]},
        ],
    }


def test_part_b_moved_drags_only_its_wire():
    reroutes, bad = _dragged_wires(_doc(), [{"designator": "P1", "part": "B", "x": 1100, "y": 600}], set())
    assert bad == []
    assert reroutes == [{"designator": "W2", "points": [1000, 600, 100, 500]}]


def test_first_part_without_part_keeps_labels():
    reroutes, _ = _dragged_wires(_doc(), [{"designator": "P1", "x": 1000, "y": 1100}], set())
    assert reroutes == [{"designator": "W1", "points": [100, 1000, 900, 1100],
                         "designator_pos": [500, 1010], "comment_pos": [600, 1010]}]


def test_skipped_opted_out_and_ambiguous_wires():
    move = [{"designator": "P1", "x": 1000, "y": 1100}]
    assert _dragged_wires(_doc(), move, {"W1"}) == ([], [])
    assert _dragged_wires(_doc(), [{**move[0], "drag_wires": False}], set()) == ([], [])
    doc = _doc()
    doc["wires"].append({"designator": "W1", "points": [0, 0, 5, 5]})
    assert _dragged_wires(doc, move, set()) == ([], ["W1"])
