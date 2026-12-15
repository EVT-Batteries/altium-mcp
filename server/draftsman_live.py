"""Compare a Draftsman drawing as Altium holds it with its saved file.

get_harness_drawing_data reads the saved .HarDwf (harness_drawing.review_drawing);
with live=True it also asks Altium for the same items (bridge command
drawing_items, DraftsmanServer) and reports what differs: unsaved moves or
edits in Altium, or a reader that misreads the file. Pure Python: the bridge
answer comes in as a dict.
"""

from __future__ import annotations

import re
from typing import Any

# edit_harness_drawing operations Altium's Draftsman API can apply itself
# (drawing_edit): an item's location, a text item's text, a note element's
# text, a connection table's component, a layout / wiring view's border and
# auto size, a page's template refresh. Others have no setter, or a setter
# that refreshes nothing (a component view's designator keeps its old
# projection), and stay file edits.
API_OPS = frozenset({"move_item", "set_text", "set_note_text", "set_table_component",
                     "set_view_options", "refresh_template"})
# ... of which these only Altium can do (the file route refuses them)
API_ONLY_OPS = frozenset({"refresh_template"})

# Draftsman's MeasurementSystem enum (MeasurementSystemV2 in the file, 26.12)
# and one unit in mm (MeasurementUtils): the API reads and writes locations
# and sizes in the drawing's unit, the tools in mm.
UNITS = ("mm", "mil", "in", "cm", "m", "ft")
MM_PER_UNIT = {"mm": 1.0, "mil": 0.0254, "in": 25.4, "cm": 10.0, "m": 1000.0, "ft": 304.8}
# the older MeasurementSystem element (read when V2 is missing or unknown)
_LEGACY_UNITS = {"Metric": "mm", "Imperial": "mil", "Inches": "in"}


def drawing_unit(xml: str) -> str:
    """The drawing's measurement unit, as Draftsman reads it on load:
    MeasurementSystemV2 when it names a unit, else the older
    MeasurementSystem, else mm (Draftsman's default)."""
    m = re.search(r"<MeasurementSystemV2>(\d+)</MeasurementSystemV2>", xml)
    if m and int(m.group(1)) < len(UNITS):
        return UNITS[int(m.group(1))]
    m = re.search(r"<MeasurementSystem>(\w+)</MeasurementSystem>", xml)
    return _LEGACY_UNITS.get(m.group(1), "mm") if m else "mm"


def _to_unit(mm: Any, unit: str) -> str:
    # 9 decimals: 1e-9 m or ft is still far below Draftsman's precision
    return f"{float(mm) / MM_PER_UNIT[unit]:.9f}"


def edit_records(results: list[dict[str, Any]], unit: str = "mm") -> list[list[Any]]:
    """drawing_edit records for the results of apply_operations (API_OPS
    only), positions converted into the drawing's unit: ["MOVE", id, x, y],
    ["TEXT", id, text], ["NOTE", id, index (0-based), text],
    ["COMPONENT", id, designator], ["BORDER" | "AUTOSIZE", id, 0 | 1],
    ["TEMPLATE", page, path]."""
    records: list[list[Any]] = []
    for r in results:
        op = r.get("op")
        if op == "move_item":
            records.append(["MOVE", r["item_id"], _to_unit(r["x_mm"], unit), _to_unit(r["y_mm"], unit)])
        elif op == "set_text":
            records.append(["TEXT", r["item_id"], str(r.get("text", ""))])
        elif op == "set_note_text":
            records.append(["NOTE", r["item_id"], int(r["index"]) - 1, str(r.get("text", ""))])
        elif op == "set_table_component":
            records.append(["COMPONENT", r["item_id"], str(r.get("component", ""))])
        elif op == "set_view_options":
            for key, kind in (("show_border", "BORDER"), ("auto_size", "AUTOSIZE")):
                if key in r:
                    records.append([kind, r["item_id"], 1 if r[key] else 0])
        elif op == "refresh_template":
            records.extend(["TEMPLATE", pg["page"], pg["template"]] for pg in r["pages"])
        else:
            raise ValueError(f"{op} is no Altium API operation")
    return records

# TBoardViewSide, in the order of harness_drawing.VIEW_SIDES
VIEW_SIDES = ("Top", "Bottom", "Left", "Right", "Front", "Back")
# TDrawingDocumentItemType ordinals the check looks at more closely
COMPONENT_VIEW, CONNECTION_TABLE, TEXT, NOTE = 41, 40, 21, 16
WIRING_VIEW, LAYOUT_VIEW = 37, 38
POSITION_TOLERANCE_MM = 0.01


def own_item_ids(review: dict[str, Any]) -> list[str]:
    """Ids of the drawing's own items (template items left out), as the
    file reader lists them."""
    return [str(it["id"]) for page in review.get("pages", []) for it in page.get("items", [])
            if it.get("id") not in (None, "")]


def file_item_count(review: dict[str, Any]) -> int:
    """Every item of every page, the template's included (Altium lists them all)."""
    return sum(len(page.get("items", [])) + int(page.get("template_items") or 0)
               for page in review.get("pages", []))


def _close(a: Any, b: Any) -> bool:
    try:
        return abs(float(a) - float(b)) <= POSITION_TOLERANCE_MM
    except (TypeError, ValueError):
        return False


def _lines(text: Any) -> str:
    # the bridge's JSON gives a CRLF line break as "\n"; the file keeps CRLF
    return str(text).replace("\r\n", "\n").replace("\r", "\n")


def _in_mm(item: dict[str, Any], unit: str) -> dict[str, Any]:
    scale = MM_PER_UNIT[unit]
    out = dict(item)
    for key in ("x", "y", "width", "height"):
        try:
            out[key] = float(item[key]) * scale
        except (KeyError, TypeError, ValueError):
            pass
    return out


def compare_items(review: dict[str, Any], altium: dict[str, Any], unit: str = "mm") -> dict[str, Any]:
    """altium_check for get_harness_drawing_data(live=True).

    review: review_drawing of the saved file; altium: the drawing_items result,
    its locations and sizes in the drawing's unit (drawing_unit).
    Compares, per item the file lists: page, position and size (mm; a size
    only when both sides give one: Altium gives none for texts, the file none
    for an empty component view), title (when both give one), a component
    view's designator and side, a connection table's component, a layout /
    wiring view's border and auto size, a text's text, a note's element texts.
    Callouts have no position in the file and are compared by presence.
    """
    if not altium.get("open"):
        return {"checked": False, "open": False,
                "note": "the drawing is not open in Altium: only the saved file was read"}
    file_items = {str(it["id"]): (page.get("page"), it)
                  for page in review.get("pages", []) for it in page.get("items", [])}
    live = {str(it.get("id")): _in_mm(it, unit) for it in altium.get("items", [])}
    differences: list[dict[str, Any]] = []

    def differ(item_id: str, field: str, saved: Any, held: Any) -> None:
        differences.append({"id": item_id, "field": field, "file": saved, "altium": held})

    for item_id, (page_no, it) in file_items.items():
        a = live.get(item_id)
        if a is None:
            continue
        if page_no is not None and a.get("page") != page_no:
            differ(item_id, "page", page_no, a.get("page"))
        if "x_mm" in it:
            for field, key in (("x_mm", "x"), ("y_mm", "y")):
                if not _close(it.get(field), a.get(key)):
                    differ(item_id, field, it.get(field), a.get(key))
            for field, key in (("width_mm", "width"), ("height_mm", "height")):
                if float(it.get(field) or 0) > 0 and float(a.get(key) or 0) > 0 \
                        and not _close(it.get(field), a.get(key)):
                    differ(item_id, field, it.get(field), a.get(key))
        if it.get("title") and a.get("title") and it["title"] != a["title"]:
            differ(item_id, "title", it["title"], a["title"])
        kind = a.get("type")
        if kind == COMPONENT_VIEW:
            if it.get("designator") is not None and it["designator"] != a.get("designator"):
                differ(item_id, "designator", it["designator"], a.get("designator"))
            side = a.get("view_side")
            side = VIEW_SIDES[side] if isinstance(side, int) and 0 <= side < len(VIEW_SIDES) else side
            if it.get("view_side") is not None and it["view_side"] != side:
                differ(item_id, "view_side", it["view_side"], side)
        elif kind == CONNECTION_TABLE:
            if it.get("component") is not None and it["component"] != a.get("component"):
                differ(item_id, "component", it["component"], a.get("component"))
        elif kind in (WIRING_VIEW, LAYOUT_VIEW):
            for field in ("show_border", "auto_size"):
                if it.get(field) is not None and a.get(field) is not None and it[field] != a[field]:
                    differ(item_id, field, it[field], a[field])
        elif kind == TEXT:
            if it.get("text") is not None and a.get("text") is not None \
                    and _lines(it["text"]) != _lines(a["text"]):
                differ(item_id, "text", it["text"], a["text"])
        elif kind == NOTE:
            if it.get("notes") is not None and a.get("notes") is not None \
                    and [_lines(n) for n in it["notes"]] != [_lines(n) for n in a["notes"]]:
                differ(item_id, "notes", it["notes"], a["notes"])
    missing = sorted(set(file_items) - set(live), key=lambda s: (len(s), s))
    out: dict[str, Any] = {
        "checked": True,
        "open": True,
        "unit": unit,
        "modified_in_altium": bool(altium.get("modified")),
        "items_compared": len(set(file_items) & set(live)),
        "matches": not differences and not missing,
        "differences": differences,
    }
    if missing:
        out["not_in_altium"] = missing
    saved_total, held_total = file_item_count(review), altium.get("item_count")
    if isinstance(held_total, int) and held_total != saved_total:
        out["item_count"] = {"file": saved_total, "altium": held_total}
        out["matches"] = False
    if differences or missing or out.get("item_count"):
        out["note"] = ("Altium holds the drawing differently from the saved file"
                       + (" (it has unsaved changes: save it, or read the file as it is)"
                          if altium.get("modified") else
                          " although it reports no unsaved changes: a script edit through the "
                          "Draftsman API (it does not mark the drawing modified), or the file "
                          "reader is wrong"))
    return out
