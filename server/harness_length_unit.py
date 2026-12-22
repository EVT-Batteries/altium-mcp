"""What changing a layout drawing's length unit does to its bundles and wires.

The unit is more than how lengths are shown. Whenever Altium reconnects the
drawing it compares each bundle's length with the drawn one to 0.001 of the
document's unit; a closer length counts as not set by hand and becomes the drawn
one. And a wire's Thickness without a unit is read in the document's unit, for the
wire cross-sections of the bundles' segment views.
"""

from __future__ import annotations

import math
import re
from typing import Any

COORD_PER_MIL = 10000
COORD_PER_DXP = 100000
# Internal units in 0.001 of each document unit
TOLERANCE = {
    "mm": 10 / 0.0254, "cm": 100 / 0.0254, "m": 10000 / 0.0254, "in": 10000.0, "ft": 120000.0,
}
_PLAIN_NUMBER = re.compile(r"\s*[0-9]*\.?[0-9]+\s*")


def _drawn(points: list[int]) -> int | None:
    """Length of a line through points (internal units), as Altium adds it up."""
    if len(points) < 4:
        return None
    return sum(
        math.floor(math.hypot(points[i + 2] - points[i], points[i + 3] - points[i + 1]) + 0.5)
        for i in range(0, len(points) - 3, 2)
    )


def _raw(length: dict[str, float]) -> int:
    return round(length["mils"] * COORD_PER_MIL)


def bundles_after(layout: dict[str, Any], records: list[list[Any]]) -> dict[str, dict[str, Any]]:
    """The bundles once the call's records are applied, by UniqueID (a new one by
    designator): name, manual, length and drawn (internal units; length None when
    the call lets it follow a changed drawing), segment_view."""
    after = {
        b["unique_id"]: {
            "name": b.get("designator") or b["unique_id"],
            "manual": bool(b.get("length_set_manually")),
            "length": _raw(b["length"]),
            "drawn": _drawn([round(v * COORD_PER_DXP) for v in b.get("points") or []]),
            "segment_view": bool(b.get("segment_view")),
        }
        for b in layout["bundles"]
    }
    for rec in records:
        if rec[0] == "DELETE":
            after.pop(rec[1], None)
        elif rec[0] == "SEGVIEW":
            b = after.get(str(rec[1]).removeprefix("DES:"))
            if b is not None:
                b["segment_view"] = rec[2] == "1"
        elif rec[0] == "BUNDLE":
            new = {"name": rec[2], "manual": False, "length": None, "drawn": None,
                   "segment_view": False}
            b = after.setdefault(rec[1] or rec[2], new)
            if len(rec) > 7:
                b["drawn"] = _drawn([int(v) * COORD_PER_MIL for v in rec[7:]])
            if rec[4] not in ("", "AUTO"):
                b["manual"], b["length"] = True, int(rec[4])
            elif rec[4] == "AUTO":
                b["manual"], b["length"] = False, None
            elif len(rec) > 7 and not b["manual"]:
                b["length"] = None
    return after


def unit_risks(
    layout: dict[str, Any], after: dict[str, dict[str, Any]], unit: str
) -> tuple[list[str], list[str]]:
    """(errors, warnings) of setting the document's unit."""
    errors, warnings = [], []
    old = layout.get("length_unit")
    lost, already, unknown = [], [], []
    for b in after.values():
        if not b["manual"]:
            continue
        if b["drawn"] is None:
            unknown.append(b["name"])
            continue
        off = abs(b["length"] - b["drawn"])
        if off < TOLERANCE[unit]:
            (already if off < TOLERANCE.get(old, 0) else lost).append(b["name"])
    size = f"0.001 {unit}"
    if lost:
        errors.append(
            f"length_unit {unit!r}: the lengths set by hand of {', '.join(lost)} are within {size} "
            "of the drawn ones; Altium would replace them by the drawn lengths"
        )
    if already:
        warnings.append(
            f"the lengths set by hand of {', '.join(already)} are within {size} of the drawn "
            "ones, in the drawing's present unit too: Altium replaces them by the drawn lengths"
        )
    if unknown:
        warnings.append(
            f"no drawn length could be worked out for {', '.join(unknown)}: Altium replaces a "
            f"length set by hand within {size} of it"
        )
    thick = [
        w["designator"] or w["unique_id"] for w in layout.get("wires", [])
        if _PLAIN_NUMBER.fullmatch(w.get("thickness", "")) and float(w["thickness"]) > 0
    ]
    if thick and unit != old:
        what = f"Thickness without a unit is read in the drawing's: {', '.join(thick)}"
        if any(b["segment_view"] for b in after.values()):
            errors.append(
                f"length_unit {unit!r} would change the wires in the segment views; {what} "
                "(give those a unit in the wiring diagram first)"
            )
        else:
            warnings.append(f"{what}; a segment view shown later draws them in {unit}")
    return errors, warnings


def changed_lengths(layout: dict[str, Any], expected: dict[str, dict[str, Any]]) -> list[str]:
    """Bundles of the saved drawing whose length or manual flag is not the one
    expected (bundles_after)."""
    saved = {k: b for b in layout["bundles"] for k in (b["designator"], b["unique_id"])}
    problems = []
    for key, want in expected.items():
        b = saved.get(key)
        if b is None:
            continue  # reported with its ends
        if bool(b["length_set_manually"]) != want["manual"]:
            problems.append(
                f"bundle {want['name']}: its length is {'not ' if want['manual'] else ''}"
                "set by hand in the saved drawing"
            )
        got = _raw(b["length"])
        if want["length"] is not None and abs(got - want["length"]) >= TOLERANCE["mm"]:
            problems.append(
                f"bundle {want['name']}: length is {got * 0.0254 / COORD_PER_MIL:.3f} mm in the "
                f"saved drawing, not {want['length'] * 0.0254 / COORD_PER_MIL:.3f} mm"
            )
    return problems
