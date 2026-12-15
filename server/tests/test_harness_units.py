"""get_harness_data reports sheet coordinates in mils (harness_units), while
the parsers keep DXP units (1 = 10 mils). Synthetic records only."""

import asyncio
import copy
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import harness_tools
from harness_units import COORDINATE_KEYS, dxp_to_mils, harness_data_to_mils

# A wiring diagram with one object of every kind (record 0 is the stream header)
WIRDOC_RECORDS = [
    {"HEADER": "Protel for Windows - Schematic Capture Binary File Version 5.0"},
    {"RECORD": "106", "UniqueID": "UC1", "LibReference": "CONN-4P",
     "Location.X": "164", "Location.X_Frac": "50000", "Location.Y": "74"},
    {"RECORD": "34", "OwnerIndex": "0", "Name": "Designator", "Text": "P1"},
    {"RECORD": "113", "OwnerIndex": "0", "Designator": "1", "Location.X": "170",
     "Location.Y": "74", "PinLength": "3", "PinConglomerate": "0", "UniqueID": "UP1"},
    {"RECORD": "107", "UniqueID": "UW1", "LocationCount": "2",
     "X1": "173", "Y1": "74", "X2": "200", "Y2": "74"},
    {"RECORD": "34", "OwnerIndex": "3", "Name": "Designator", "Text": "W1",
     "Location.X": "180", "Location.Y": "76"},
    {"RECORD": "41", "OwnerIndex": "3", "Name": "Comment", "Text": "SIG_A",
     "Location.X": "190", "Location.Y": "76"},
    {"RECORD": "108", "UniqueID": "USP1", "Location.X": "200", "Location.Y": "74"},
    {"RECORD": "34", "OwnerIndex": "6", "Name": "Designator", "Text": "SP1"},
    {"RECORD": "119", "Location.X": "300", "Location.Y": "80", "Text": "NC1",
     "UniqueID": "UNC1"},
    {"RECORD": "130", "Location.X": "200", "Location.Y": "74", "Text": "WB1",
     "Orientation": "2", "UniqueID": "UWB1"},
    {"RECORD": "117", "Location.X": "175", "Location.Y": "70", "Corner.X": "185",
     "Corner.Y": "80", "Style": "1", "Rotation": "0", "UniqueID": "USH1"},
    {"RECORD": "118", "Location.X": "176", "Location.Y": "72", "Corner.X": "181",
     "Corner.Y": "77", "UniqueID": "UTW1"},
    {"RECORD": "123", "Location.X": "174", "Location.Y": "71", "Corner.X": "186",
     "Corner.Y": "79", "UniqueID": "UCB1"},
    {"RECORD": "4", "Text": "HELLO", "Location.X": "10", "Location.Y": "20",
     "Orientation": "1", "UniqueID": "UT1"},
    {"RECORD": "25", "Text": "NETL", "Location.X": "30", "Location.Y": "40",
     "UniqueID": "UNL1"},
    {"RECORD": "209", "Text": "note", "Location.X": "10", "Location.Y": "10",
     "Corner.X": "50", "Corner.Y": "30", "UniqueID": "UN1"},
    {"RECORD": "14", "Location.X": "0", "Location.Y": "0", "Corner.X": "100",
     "Corner.Y": "60", "LineWidth": "1", "UniqueID": "UF1"},
    {"RECORD": "30", "Location.X": "60", "Location.Y": "0", "Corner.X": "90",
     "Corner.Y": "20", "FileName": "p.png", "UniqueID": "UPIC1"},
    {"RECORD": "6", "LocationCount": "3", "X1": "1", "Y1": "2", "X2": "3", "Y2": "4",
     "X3": "5", "Y3": "6", "LineWidth": "2", "UniqueID": "UL1"},
]

# A layout drawing: connector with a view picture, connection point, bundle with
# a segment view, layout label, covering, sheet header, note and polyline
LDRDOC_RECORDS = [
    {},
    {"RECORD": "106", "UniqueID": "UC1", "Location.X": "100", "Location.Y": "200",
     "Location.Y_Frac": "25000"},
    {"RECORD": "34", "OwnerIndex": "0", "Name": "Designator", "Text": "P1",
     "Location.X": "110", "Location.Y": "230"},
    {"RECORD": "41", "OwnerIndex": "0", "Name": "LayoutDrawingSymbolModel1",
     "IsImageParameter": "T", "Text": "ViewName=Top|ViewType=ePhysicalView|MainModel=True"},
    {"RECORD": "30", "OwnerIndex": "2", "Location.X": "80", "Location.Y": "180",
     "Corner.X": "120", "Corner.Y": "220", "FileName": "pic.bmp"},
    {"RECORD": "110", "UniqueID": "UCP1", "Location.X": "300", "Location.Y": "200"},
    {"RECORD": "34", "OwnerIndex": "4", "Name": "Designator", "Text": "CP1",
     "Location.X": "320", "Location.Y": "240"},
    {"RECORD": "111", "UniqueID": "UB1", "LocationCount": "2", "X1": "300", "Y1": "200",
     "X2": "500", "Y2": "200", "LengthLong": "100000000", "DrawnLength": "20000000",
     "LineWidth": "2"},
    {"RECORD": "34", "OwnerIndex": "6", "Name": "Designator", "Text": "B1",
     "Location.X": "400", "Location.Y": "210"},
    {"RECORD": "145", "OwnerIndex": "6", "Location.X": "400", "Location.Y": "150",
     "Zoom": "1.5"},
    {"RECORD": "109", "UniqueID": "UL1", "Text": "LBL", "Location.X": "450",
     "Location.Y": "260", "Orientation": "1"},
    {"RECORD": "128", "UniqueID": "UCOV1", "CoveredItemsCount": "1",
     "CoveredItemId0": "UB1", "PhysicalStartDistance": "10000000", "Thickness": "3"},
    {"RECORD": "34", "OwnerIndex": "10", "Name": "Designator", "Text": "COV1",
     "Location.X": "420", "Location.Y": "190"},
    {"RECORD": "105", "SheetStyle": "0"},
    {"RECORD": "209", "Text": "n", "Location.X": "10", "Location.Y": "10",
     "Corner.X": "50", "Corner.Y": "30", "UniqueID": "N1"},
    {"RECORD": "6", "LocationCount": "2", "X1": "1", "Y1": "2", "X2": "3", "Y2": "4",
     "UniqueID": "L1"},
]


def _wirdoc(tmp_path: Path, **kwargs) -> dict:
    doc = tmp_path / "A.WirDoc"
    doc.write_bytes(b"")
    with patch("harness_parser.extract_ole_records", return_value=copy.deepcopy(WIRDOC_RECORDS)):
        return json.loads(asyncio.run(harness_tools.get_harness_data(None, str(doc), **kwargs)))


def _ldrdoc(tmp_path: Path, **kwargs) -> dict:
    doc = tmp_path / "A.LdrDoc"
    doc.write_bytes(b"")
    with (
        patch("harness_layout.extract_ole_records", return_value=copy.deepcopy(LDRDOC_RECORDS)),
        patch("harness_layout.read_connection_point_streams", return_value={}),
        patch("harness_layout.read_image_stats",
              return_value={"pic.bmp": {"extent": (0.25, 0.5), "fill": 0.5, "empty": False}}),
    ):
        return json.loads(asyncio.run(harness_tools.get_harness_data(None, str(doc), **kwargs)))


def test_dxp_to_mils_keeps_whole_values_int_and_fractions_exact():
    assert dxp_to_mils(164) == 1640 and isinstance(dxp_to_mils(164), int)
    assert dxp_to_mils(164.5) == 1645 and isinstance(dxp_to_mils(164.5), int)
    assert dxp_to_mils(1640 + 12345 / 100000) == 16401.2345
    assert dxp_to_mils(1 / 100000) == 0.0001  # the smallest _Frac step
    assert dxp_to_mils(-2.5) == -25
    for other in (None, True, False, "", "1.5"):
        assert dxp_to_mils(other) == other


def test_wiring_diagram_coordinates_in_mils(tmp_path):
    data = _wirdoc(tmp_path)
    assert data["units"]["locations"].startswith("mils")
    (conn,) = data["connectors"]
    assert conn["location"] == {"x": 1645, "y": 740}
    assert conn["bbox"] == [1645, 740, 1730, 740]
    (pin,) = conn["pins"]
    assert pin["location"] == {"x": 1700, "y": 740}
    assert pin["hot_end"] == {"x": 1730, "y": 740}
    assert pin["length"] == 30 and pin["orientation"] == 0
    (wire,) = data["wires"]
    assert wire["points"] == [1730, 740, 2000, 740]
    assert wire["designator_pos"] == {"x": 1800, "y": 760}
    assert wire["comment_pos"] == {"x": 1900, "y": 760}
    assert data["splices"][0]["location"] == {"x": 2000, "y": 740}
    assert (data["no_connects"][0]["x"], data["no_connects"][0]["y"]) == (3000, 800)
    brk = data["wire_breaks"][0]
    assert (brk["x"], brk["y"], brk["orientation"], brk["wire"]) == (2000, 740, 2, "W1")
    shield = data["shields"][0]
    assert [shield[k] for k in ("x1", "y1", "x2", "y2")] == [1750, 700, 1850, 800]
    assert shield["pin"] == {"x": 1800, "y": 700} and shield["rotation"] == 0
    assert [data["twists"][0][k] for k in ("x1", "y1", "x2", "y2")] == [1760, 720, 1810, 770]
    assert [data["cables"][0][k] for k in ("x1", "y1", "x2", "y2")] == [1740, 710, 1860, 790]
    text = data["texts"][0]
    assert (text["x"], text["y"], text["orientation"]) == (100, 200, 1)
    assert (data["net_labels"][0]["x"], data["net_labels"][0]["y"]) == (300, 400)
    assert [data["notes"][0][k] for k in ("x1", "y1", "x2", "y2")] == [100, 100, 500, 300]
    frame = data["frames"][0]
    assert [frame[k] for k in ("x1", "y1", "x2", "y2")] == [0, 0, 1000, 600]
    assert frame["line_width"] == 1  # a size code, not a coordinate
    assert [data["pictures"][0][k] for k in ("x1", "y1", "x2", "y2")] == [600, 0, 900, 200]
    line = data["lines"][0]
    assert line["points"] == [10, 20, 30, 40, 50, 60] and line["line_width"] == 2


def test_region_and_objects_in_region_share_the_answers_mils(tmp_path):
    """region is given in mils and objects_in_region's boxes are mils: the
    connector's box there equals its converted bbox."""
    data = _wirdoc(tmp_path, region=[1600, 700, 1800, 800])
    region = data["objects_in_region"]
    assert region["region"] == [1600, 700, 1800, 800]
    boxes = {o["name"]: o["bbox"] for o in region["inside"] + region["partly_inside"]}
    assert boxes["P1"] == data["connectors"][0]["bbox"]
    assert "P1" in {o["name"] for o in region["inside"]}


def test_summary_only_and_fields_are_converted_too(tmp_path):
    data = _wirdoc(tmp_path, summary_only=True)
    assert data["connectors"][0]["location"] == {"x": 1645, "y": 740}
    data = _wirdoc(tmp_path, fields=["splices"])
    assert data["splices"][0]["location"] == {"x": 2000, "y": 740}
    assert "connectors" not in data and "units" in data


def test_layout_drawing_coordinates_in_mils_lengths_untouched(tmp_path):
    data = _ldrdoc(tmp_path)
    (conn,) = data["connectors"]
    assert conn["location"] == {"x": 1000, "y": 2002.5}
    assert conn["texts"]["Designator"]["x"] == 1100 and conn["texts"]["Designator"]["y"] == 2300
    assert conn["texts"]["Designator"]["justification"] == "bottom_left"
    image = conn["views"][0]["image"]
    assert [image[k] for k in ("x1", "y1", "x2", "y2")] == [800, 1800, 1200, 2200]
    assert image["content_half"] == [100, 200]
    assert conn["views"][0]["rotation_angle"] == 0
    (cp,) = data["connection_points"]
    assert cp["location"] == {"x": 3000, "y": 2000}
    assert cp["designator_location"] == {"x": 3200, "y": 2400}
    assert cp["texts"]["Designator"]["x"] == 3200
    (bundle,) = data["bundles"]
    assert bundle["points"] == [3000, 2000, 5000, 2000]
    assert bundle["texts"]["Designator"]["y"] == 2100
    assert bundle["segment_view"] == {"x": 4000, "y": 1500, "zoom": 1.5}
    # lengths were mils and mm already
    assert bundle["length"] == {"mils": 10000.0, "mm": 254.0}
    assert bundle["drawn_length"] == {"mils": 2000.0, "mm": 50.8}
    assert bundle["line_width"] == 2
    (label,) = data["layout_labels"]
    assert label["location"] == {"x": 4500, "y": 2600} and label["orientation"] == 90
    (cov,) = data["coverings"]
    assert cov["texts"]["Designator"]["x"] == 4200
    assert cov["start_offset"] == {"mils": 1000.0, "mm": 25.4} and cov["thickness"] == 3
    assert data["sheet"] == {"style": 0, "width": 11500, "height": 7600, "margin": 200}
    assert [data["notes"][0][k] for k in ("x1", "y1", "x2", "y2")] == [100, 100, 500, 300]
    assert data["lines"][0]["points"] == [10, 20, 30, 40]


def test_converter_leaves_input_and_non_coordinate_keys_alone():
    data = {
        "connectors": [{"location": {"x": 1, "y": 2}, "orientation": 90, "views": [
            {"zoom": "1.2", "image": None}]}],
        "bundles": [{"points": [1, 2], "length": {"mils": 5.0, "mm": 0.127},
                     "segment_view": None, "texts": {"Length": {"x": 3, "y": 4, "hidden": True}}}],
        "objects_in_region": {"region": [0, 0, 10, 10], "inside": [{"bbox": [1, 1, 2, 2]}]},
        "length_check": {"matched": 1},
        "summary": {"connector_count": 1},
        "wires": [{"designator": "W1", "routed_length": {"mils": 7.0, "mm": 0.178}}],
    }
    before = copy.deepcopy(data)
    out = harness_data_to_mils(data)
    assert data == before  # a new dict, the parser output is not changed
    assert out["connectors"][0] == {"location": {"x": 10, "y": 20}, "orientation": 90,
                                    "views": [{"zoom": "1.2", "image": None}]}
    assert out["bundles"][0]["points"] == [10, 20]
    assert out["bundles"][0]["length"] == {"mils": 5.0, "mm": 0.127}
    assert out["bundles"][0]["segment_view"] is None
    assert out["bundles"][0]["texts"]["Length"] == {"x": 30, "y": 40, "hidden": True}
    for key in ("objects_in_region", "length_check", "summary", "wires"):
        assert out[key] == before[key]


def test_every_listed_kind_is_a_parser_output_key():
    """The converter's top-level keys are the coordinate-bearing keys of
    parse_wirdoc / parse_ldrdoc (a renamed key would silently stay in DXP)."""
    wir = _wirdoc_keys()
    ldr = _ldrdoc_keys()
    assert set(COORDINATE_KEYS) <= wir | ldr


def _wirdoc_keys() -> set:
    from harness_parser import parse_wirdoc_records

    return set(parse_wirdoc_records(copy.deepcopy(WIRDOC_RECORDS), "A.WirDoc"))


def _ldrdoc_keys() -> set:
    from harness_layout import parse_ldrdoc

    with (
        patch("harness_layout.extract_ole_records", return_value=copy.deepcopy(LDRDOC_RECORDS)),
        patch("harness_layout.read_connection_point_streams", return_value={}),
        patch("harness_layout.read_image_stats", return_value={}),
    ):
        return set(parse_ldrdoc("A.LdrDoc"))
