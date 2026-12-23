"""Sheet coordinates of get_harness_data in mils.

The harness parsers (harness_parser.parse_wirdoc, harness_layout.parse_ldrdoc)
keep coordinates in Altium's DXP units (1 = 10 mils), as the files store them:
the checks, the router and the layout code work in those. get_harness_data
converts its answer last, with the key lists below, so it reports the mils the
write tools (add_harness_wiring, edit_harness_layout) and get_screenshot's zoom
take. Only the keys named here are converted: lengths (already mils and mm),
objects_in_region (already mils), orientations, angles, zooms, font sizes,
line widths, colours and counts stay as they are.
"""

from __future__ import annotations

from typing import Any

# A coordinate (number) or a flat coordinate list ([x1, y1, x2, y2, ...] or [x, y])
NUM = "num"
LIST = "list"


class Each:
    """A {name: object} mapping whose every value follows spec (a layout
    object's texts by name)."""

    def __init__(self, spec: dict[str, Any]) -> None:
        self.spec = spec


XY = {"x": NUM, "y": NUM}
RECT = {"x1": NUM, "y1": NUM, "x2": NUM, "y2": NUM}
# texts of a layout object, by text name: position (hidden, justification kept)
NAMED_TEXTS = Each(XY)

# Coordinate keys per top-level key of the get_harness_data answer. A nested
# dict spec applies to a dict value, or to every item of a list value.
COORDINATE_KEYS: dict[str, Any] = {
    # wiring diagram: location, bounding box, pins (base, hot end, pin length);
    # layout drawing: location, texts, view picture corners and content_half
    "connectors": {
        "location": XY,
        "bbox": LIST,
        "pins": {"location": XY, "hot_end": XY, "length": NUM},
        "texts": NAMED_TEXTS,
        "views": {"image": {**RECT, "content_half": LIST}},
    },
    # wiring diagram wires (layout drawing wires have no geometry)
    "wires": {"points": LIST, "designator_pos": XY, "comment_pos": XY},
    "splices": {"location": XY},
    "twists": RECT,
    "cables": RECT,
    "shields": {**RECT, "pin": XY},
    "wire_breaks": XY,
    "no_connects": XY,
    "net_labels": XY,
    # sheet graphics (both document types)
    "texts": XY,
    "notes": RECT,
    "frames": RECT,
    "pictures": RECT,
    "lines": {"points": LIST},
    # layout drawing
    "connection_points": {
        "location": XY,
        "designator_location": XY,
        "texts": NAMED_TEXTS,
        "views": {"image": RECT},
    },
    "bundles": {"points": LIST, "texts": NAMED_TEXTS, "segment_view": XY},
    "coverings": {"texts": NAMED_TEXTS},
    "layout_labels": {"location": XY, "texts": NAMED_TEXTS},
    "sheet": {"width": NUM, "height": NUM, "margin": NUM},
}


def dxp_to_mils(value: Any) -> Any:
    """A DXP coordinate (1 = 10 mils) in mils: an int when whole, else
    rounded to 4 decimals (a stored _Frac is 1/100000 DXP = 1/10000 mil, so
    nothing is lost). Anything not a number (None, a string) is returned as is."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    mils = round(value * 10, 4)
    return int(mils) if mils == int(mils) else mils


def _convert(value: Any, spec: Any) -> Any:
    if value is None:
        return None
    if spec == NUM:
        return dxp_to_mils(value)
    if spec == LIST:
        if isinstance(value, (list, tuple)):
            return [dxp_to_mils(v) for v in value]
        return value
    if isinstance(spec, Each):
        if isinstance(value, dict):
            return {k: _convert(v, spec.spec) for k, v in value.items()}
        return value
    if isinstance(value, list):
        return [_convert(item, spec) for item in value]
    if isinstance(value, dict):
        out = dict(value)
        for key, sub in spec.items():
            if key in out:
                out[key] = _convert(out[key], sub)
        return out
    return value


def harness_data_to_mils(data: dict[str, Any]) -> dict[str, Any]:
    """get_harness_data's answer (parse_wirdoc / parse_ldrdoc output, possibly
    filtered) with every sheet coordinate in mils. Returns a new dict; keys
    without coordinates are passed through unchanged."""
    out = dict(data)
    for key, spec in COORDINATE_KEYS.items():
        if key in out:
            out[key] = _convert(out[key], spec)
    return out
