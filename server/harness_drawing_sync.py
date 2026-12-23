"""Is a harness drawing (.HarDwf) out of date with its layout (.LdrDoc)?

Draftsman stores what its tables print (LayoutDrawingData,
WiringListInformationData, BillOfMaterialsInformation) and only reads the
layout again on Import Changes. This compares that stored data with the saved
layout: per table, the rows that are missing, extra or different, judged on
the columns the table shows.

Lengths are page units (1/96 inch) in the drawing and are reported in mm.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from harness_drawing import _child_text, _children, _float, _local
from harness_drawing_info import (
    bom_rows_stored,
    section,
    sections,
    table_columns,
    table_settings,
)

MM_PER_PAGE_UNIT = 25.4 / 96
MM_PER_INTERNAL = 0.0254 / 10000  # a crimp's StripLength is in internal units
LENGTH_TOLERANCE_MM = 0.05
# Altium writes a BOM length with 3 decimals of the layout's unit
BOM_LENGTH_DECIMALS = 0.0005
LIST_LIMIT = 30
ISSUE_LIMIT = 8
# TComponentKind: graphical, net tie (no BOM), standard (no BOM)
NO_BOM_KINDS = ("2", "4", "5")
CAVITY_TYPES = ("crimp", "seal", "plug", "other")  # HarnessCavityPartType
CRIMP_LENGTHS = {"StripLength": "strip_length", "PullOffLength": "pull_off_length"}
_LENGTH_TEXT = re.compile(r"^\s*(-?[\d\s]*[.,]?\d+)\s*(mm|cm|mil|in|ft|m)\s*$")
_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "mil": 0.0254, "in": 25.4, "ft": 304.8}
TABLE_TYPES = ("ConnectionTableData", "WiringListData")
# column type -> the compared field
_COLUMN_FIELDS = {
    "From": "ends", "To": "ends", "ToPin": "ends", "ToPart": "ends", "Part": "ends",
    "Length": "length", "WireLength": "length",
    "Gauge": "param:gauge", "OuterDiameter": "param:outerdiameter",
    "Construction": "param:construction", "Insulation": "param:insulation",
    "Cable": "cable", "Twist": "twist",
}
for _side in ("", "From", "To"):
    for _type in CAVITY_TYPES:
        _COLUMN_FIELDS[_side + _type.capitalize()] = _type
    _COLUMN_FIELDS[_side + "CrimpStripLength"] = "strip_length"
    _COLUMN_FIELDS[_side + "CrimpPullOffLength"] = "pull_off_length"
# a stripe is printed with the colour (ColorName "Red/White", striped cells)
_COLOR_FIELDS = ("param:color", "param:secondary color", "param:tertiary color")
_COLOR_COLUMNS = ("Color", "WireColor", "ColorName", "WireColorName")
_IDENTITY_COLUMNS = ("Pin", "Designator", "WireDesignator")  # name the row
_DEFAULT_FIELDS = {"ends", "length", *_COLOR_FIELDS}
# BOM columns Draftsman works out itself: nothing in the layout to hold against
_COMPUTED_BOM_COLUMNS = ("Quantity", "Line #")
# Altium's own BOM column names (BomExtensions.GetDefaultName): not parameters
# of a layout object, whatever it holds under the same name
_BUILT_IN_BOM_COLUMNS = frozenset(
    (
        "Footprint", "Comment", "Source Designator", "Footprint Description", "Side",
        "Component Kind", "Is BGA", "Group Number", "Pins Count", "FPGA Display Mode",
        "Source Unique Id", "Source Hierarchical Path", "Source Component Library",
        "Source Footprint Library", "Library Ref", "Default PCB 3D Model", "Item GUID",
        "Vault GUID", "Revision GUID", "Is Configurable Footprint",
        "Footprint Configuration", "Height", "Location X", "Location Y", "Rotation",
        "Flipped", *_COMPUTED_BOM_COLUMNS,
    )
)
_PART_NUMBER_COLUMNS = ("Design Item Id", "DesignItemId")
_FIX = (
    "it no longer matches the saved layout; run Altium's Import Changes on the "
    "drawing"
)


def _length_mm(text: str | None) -> tuple[float, float] | None:
    """A BOM length text ('504.05mm') in mm, and how far the true length may
    lie from it for the last digit Altium prints in that unit."""
    m = _LENGTH_TEXT.match(text or "")
    if not m:
        return None
    factor = _MM[m.group(2)]
    value = float(m.group(1).replace(" ", "").replace(",", ".")) * factor
    return value, max(LENGTH_TOLERANCE_MM, BOM_LENGTH_DECIMALS * factor * 1.001)


def _scaled(text: str | None, factor: float) -> float | None:
    value = _float((text or "").replace(",", ".") or None)
    return None if value is None else value * factor


def _same(a: object, b: object, tolerance: float = LENGTH_TOLERANCE_MM) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= tolerance
    return a == b


def _show(value: object) -> object:
    if isinstance(value, float):
        return f"{round(value, 2)} mm"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return "" if value is None else value


def _key(end: str) -> tuple[str, str]:
    part, _, pin = end.rpartition(".")
    return (part, pin) if part else (end, "")


# --- what the layout says now ----------------------------------------------


def _cavities(body: list[dict[str, str]], owned: dict[str, dict[str, str]]) -> dict:
    """{(connector, pin): parts by type and crimp lengths} of every pin, the
    pins of parts that are not placed included (Draftsman lists them too):
    106 connector -> 113 pin -> 131 cavity container -> 106 part."""
    designators: dict[int, str] = {}
    children: dict[int, list[int]] = {}
    for i, r in enumerate(body):
        if "OwnerIndex" in r:
            owner = int(r["OwnerIndex"])
            children.setdefault(owner, []).append(i)
            if r.get("Name") == "Designator" and r.get("RECORD") == "34":
                designators[owner] = r.get("%UTF8%Text", r.get("Text", ""))
    pins: dict[tuple[str, str], tuple[bool, int]] = {}  # -> (drawn, pin index)
    for i, conn in enumerate(body):
        if conn.get("RECORD") != "106" or "OwnerIndex" in conn:
            continue
        current = conn.get("CurrentPartId", "")
        for j in children.get(i, []):
            pin = body[j]
            if pin.get("RECORD") != "113":
                continue
            part = int(pin.get("OwnerPartId", 0) or 0)
            drawn = part <= 0 or str(part) == current
            key = (designators.get(i, ""), pin.get("Designator", ""))
            if key not in pins or (drawn and not pins[key][0]):
                pins[key] = (drawn, j)

    out: dict[tuple[str, str], dict] = {}
    for key, (_, j) in pins.items():
        entry = out[key] = {}
        parts: dict[str, str] = {}  # part uid -> type; Altium writes a crimp twice
        for c in children.get(j, []):
            if body[c].get("RECORD") != "131":
                continue
            number = body[c].get("AssociatedObjectType", "0") or "0"
            kind = CAVITY_TYPES[int(number)] if number in ("0", "1", "2", "3") else "other"
            for p in children.get(c, []):
                part = body[p]
                uid = part.get("UniqueID", "")
                if part.get("RECORD") != "106" or uid in parts:
                    continue
                parts[uid] = kind
                params = owned.get(uid, {})
                comment = params.get("Comment", "")
                if comment.startswith("="):
                    comment = params.get(comment[1:], "")
                name = comment if comment not in ("", "*") else part.get("DesignItemId", "")
                entry.setdefault(kind, []).append(name)
        # Altium reads the pin's own lengths only when it holds no part
        holder = next((u for u, kind in parts.items() if kind == "crimp"), None)
        if holder is None and not parts:
            holder = body[j].get("UniqueID", "")
        for name, field in CRIMP_LENGTHS.items():
            value = _scaled(owned.get(holder or "", {}).get(name), MM_PER_INTERNAL)
            if value is not None:
                entry[field] = value
    return out


def _text(record: dict[str, str], key: str) -> str:
    return record.get("%UTF8%" + key, record.get(key, ""))


def _cabled_wires(body: list[dict[str, str]]) -> set[str]:
    """The UniqueIDs of the wires a layout's cables hold."""
    return {
        value
        for r in body
        if r.get("RECORD") == "124"
        for key, value in r.items()
        if key.startswith("ConnectedWireUniqueId")
    }


def _bom_objects(
    layout: dict, body: list[dict[str, str]], owned: dict[str, dict[str, str]], cabled: set[str]
) -> dict[str, dict]:
    """{UniqueID: what a BOM row of it should say} for connectors, wires,
    cables, coverings, labels with a part, and every owned part (crimp, seal,
    plug, associated part). A cable's wires (cabled) have no row, whatever the
    cable's kind; cables of one designator have one together. From
    FlattenedComponentAdaptersCollector.CollectWiresAndCables; the wiring list
    and the connection tables do list these wires
    (HarnessDataRetrievalService.ProcessWireObj)."""
    records = {r["UniqueID"]: r for r in body if r.get("UniqueID")}
    out: dict[str, dict] = {}

    def add(uid: str, name: str, part_number: str, length: dict | None = None) -> None:
        record = records.get(uid, {})
        description = _text(record, "ComponentDescription")
        if record.get("RECORD") == "124":
            description = _text(record, "Description")
        if uid and record.get("ComponentKind") not in NO_BOM_KINDS:
            out[uid] = {
                "name": name,
                "part_number": part_number,
                "length": length["mm"] if length else None,
                # without one Draftsman prints a text of its own ("Covering", "Cable")
                "description": None if description == "*" else description or None,
                "params": owned.get(uid, {}),
            }

    cables: dict[str, list[dict]] = {}
    for c in sorted(layout.get("cables", []), key=lambda c: c["unique_id"]):
        cables.setdefault(c["designator"].lower(), []).append(c)
    for same in cables.values():
        first = same[0]["unique_id"]
        length = next((c["length"] for c in same if c.get("length")), None)
        add(first, same[0]["designator"], records.get(first, {}).get("DesignItemId", ""), length)

    for kind in ("connectors", "wires", "coverings", "layout_labels"):
        for obj in layout.get(kind, []):
            if kind == "layout_labels" and not obj.get("part_number"):
                continue
            if kind == "wires" and obj.get("unique_id") in cabled:
                continue
            add(
                obj.get("unique_id", ""),
                obj.get("designator", ""),
                obj.get("part_number", ""),
                None if kind == "connectors" else obj.get("length"),
            )

    designators = {
        int(r["OwnerIndex"]): _text(r, "Text")
        for r in body
        if r.get("RECORD") == "34" and r.get("Name") == "Designator" and "OwnerIndex" in r
    }
    for r in body:
        if r.get("RECORD") != "106" or "OwnerIndex" not in r:
            continue
        container = body[int(r["OwnerIndex"])]
        owner = int(container.get("OwnerIndex", -1))
        part = r.get("DesignItemId", "")
        if container.get("RECORD") == "131":
            pin = body[owner]
            number = container.get("AssociatedObjectType", "0") or "0"
            kind = CAVITY_TYPES[int(number)] if number in ("0", "1", "2", "3") else "other"
            connector = designators.get(int(pin.get("OwnerIndex", -1)), "")
            name = f"{connector}.{pin.get('Designator', '')}.{kind}"
        else:
            name = f"{designators.get(owner, '')} {part}".strip()
        if r.get("UniqueID") not in out:
            add(r.get("UniqueID", ""), name, part)
    return out


def current_data(layout_path: Path) -> dict:
    from harness_drawing import read_layout
    from harness_parser import extract_ole_records

    layout = read_layout(layout_path)
    body = extract_ole_records(layout_path, "FileHeader")[1:]
    uid_of_index = {i: r.get("UniqueID", "") for i, r in enumerate(body)}
    owned: dict[str, dict[str, str]] = {}  # owner uid -> parameters
    for r in body:
        if r.get("RECORD") not in ("34", "41") or "OwnerIndex" not in r:
            continue
        owner = uid_of_index.get(int(r["OwnerIndex"]), "")
        name = r.get("Name", "")
        if owner and name:
            owned.setdefault(owner, {})[name] = r.get("%UTF8%Text", r.get("Text", ""))

    cavities = _cavities(body, owned)

    cable_of = {
        w: cable["designator"]
        for cable in layout.get("cables", [])
        for w in cable.get("wires", [])
    }
    wires: dict[str, dict] = {}
    for w in layout["wires"]:
        params = owned.get(w["unique_id"], {})
        params = {k: v for k, v in params.items() if k not in ("Designator", "Comment")}
        length = w.get("length")
        wires[w["designator"]] = {
            "ends": sorted([w["end1"], w["end2"]]),
            "length": length["mm"] if length else None,
            "params": {k.lower(): v for k, v in params.items()},
            "cable": cable_of.get(w["designator"], ""),
            "twist": (w.get("twists") or [""])[0],
            "include_cut": params.get("Include Cut", "Yes").lower() not in ("no", "false"),
        }
    no_connects = {}
    for nc in layout.get("no_connects", []):
        params = owned.get(nc["unique_id"], {})
        no_connects[nc["designator"]] = {
            field: _scaled(params.get(name), MM_PER_INTERNAL)
            for name, field in CRIMP_LENGTHS.items()
        }
    cabled = _cabled_wires(body)
    return {
        "layout": layout,
        "bom_objects": _bom_objects(layout, body, owned, cabled),
        "cabled": cabled,
        "uids": {u for u in uid_of_index.values() if u},
        "wires": wires,
        "cavities": cavities,
        "no_connects": no_connects,
        "connectors": {c["designator"] for c in layout["connectors"]},
        "parts": {
            r.get("UniqueID", "")
            for r in body
            if r.get("RECORD") == "106" and "OwnerIndex" in r
        },
    }


# --- what the drawing stores -------------------------------------------------


def _tuples(el: ET.Element, name: str) -> dict[str, str]:
    """The string pairs of a Tuple<string, string>[] member."""
    return {
        _child_text(t, "m_Item1") or "": _child_text(t, "m_Item2") or ""
        for t in _children(el, name)
    }


def _stored_bom(el: ET.Element | None, member: str) -> list[dict] | None:
    """The components of one BOM data source, None when it is not stored."""
    if el is None:
        return None
    found = next((c for c in el if _local(c.tag) == member), None)
    if found is None or not len(found):
        return None
    rows = []
    for c in found:
        shown: dict[str, str] = {}
        for pair in _children(c, "NamedParameters", "DisplayValues"):
            column = next((x for x in pair if _local(x.tag) == "m_Item1"), None)
            if column is None:
                continue
            name = _child_text(column, "SchematicParameter") or _child_text(
                column, "BomColumnType"
            )
            if name:
                shown[name] = _child_text(pair, "m_Item2") or ""
        length, tolerance = _length_mm(shown.get("Length")) or (None, LENGTH_TOLERANCE_MM)
        rows.append(
            {
                "designator": _child_text(c, "Designator") or "",
                "id": _child_text(c, "Id") or "",
                "part_number": _child_text(c, "DesignItemId") or "",
                "length": length,
                "tolerance": tolerance,
                "shown": shown,
            }
        )
    return rows


def stored_data(xml: str) -> dict:
    spans = sections(xml)
    out: dict = {"wires": None, "cavities": {}, "no_connects": {}, "bundles": None}
    out["picture_operations"] = 0
    bom = section(xml, spans, "BillOfMaterialsInformation")
    out["bom"] = {
        source: _stored_bom(bom, member)
        for source, member in (
            ("board", "BoardComponents"),
            ("project", "ProjectComponents"),
            ("active_bom", "ActiveBomComponents"),
        )
    }
    printed = {
        r["designator"]: (r["length"], r["tolerance"])
        for r in out["bom"]["project"] or []
        if r["length"] is not None
    }

    layout = section(xml, spans, "LayoutDrawingData")
    if layout is not None:
        out["picture_operations"] = len(_children(layout, "GeometryOperations"))
        out["bundles"] = {
            _child_text(b, "Designator") or "": _scaled(
                _child_text(b, "Length"), MM_PER_PAGE_UNIT
            )
            for b in _children(layout, "Bundles")
        }
        for comp in _children(layout, "Components"):
            des = _child_text(comp, "Designator") or ""
            parts = [p for pin in _children(comp, "Pins") for p in _children(pin, "Parts")]
            for pin in _children(comp, "Pins"):
                out["cavities"].setdefault((des, _child_text(pin, "Designator") or ""), {})
            for part in parts or _children(comp, "CavityParts"):
                entry = out["cavities"].setdefault((des, _child_text(part, "Pin") or ""), {})
                number = _child_text(part, "Type") or "0"
                kind = CAVITY_TYPES[int(number)] if number in ("0", "1", "2", "3") else "other"
                name = _child_text(part, "PartName")
                if name:
                    entry.setdefault(kind, []).append(name)
                if kind == "crimp":
                    params = _tuples(part, "Params")
                    for p, field in CRIMP_LENGTHS.items():
                        value = _scaled(params.get(p), MM_PER_PAGE_UNIT)
                        if value is not None:
                            entry[field] = value
        for nc in _children(layout, "NoConnectObjects"):
            params = _tuples(nc, "Parameters")
            out["no_connects"][_child_text(nc, "Designator") or ""] = {
                field: _scaled(params.get(p), MM_PER_PAGE_UNIT)
                for p, field in CRIMP_LENGTHS.items()
            }

    listing = section(xml, spans, "WiringListInformationData")
    if listing is None:
        return out
    out["wires"] = {}
    for w in _children(listing, "Wires"):
        ends = []
        for side in ("From", "To"):
            no_connect = _child_text(w, side + "NoConnect")
            part = _child_text(w, side + "Component") or ""
            pin = _child_text(w, side + "Pin") or ""
            ends.append((no_connect, part, pin))
        name = _child_text(w, "Designator") or ""
        length = _scaled(_child_text(w, "AutogeneratedLength"), MM_PER_PAGE_UNIT)
        length, tolerance = printed.get(name, (length, LENGTH_TOLERANCE_MM))
        out["wires"][name] = {
            "raw_ends": ends,
            "length": length,
            "tolerance": tolerance,
            "params": {
                (_child_text(p, "Name") or "").lower(): _child_text(p, "Value") or ""
                for p in _children(w, "Parameters")
            },
            "cable": _child_text(w, "Cable") or "",
            "twist": _child_text(w, "Twist") or "",
            "include_cut": _child_text(w, "IncludeCut") != "false",
        }
    return out


def _resolve_ends(stored: dict, connectors: set[str]) -> None:
    """A stored end as the layout names it: a splice's pin is stored as "X"."""
    for wire in (stored["wires"] or {}).values():
        ends = []
        for no_connect, part, pin in wire.pop("raw_ends"):
            if no_connect:
                ends.append(no_connect)
            elif part and pin == "X" and part not in connectors:
                ends.append(part)
            else:
                ends.append(f"{part}.{pin}" if part else pin)
        wire["ends"] = sorted(ends)


# --- comparison --------------------------------------------------------------


def _fields_shown(element: ET.Element, item_type: str) -> tuple[set[str], list[str]]:
    """The fields a table prints, and the shown columns that cannot be judged."""
    fields: set[str] = set()
    unjudged: list[str] = []
    columns = table_columns(element, item_type)
    for c in columns:
        if not c["visible"]:
            continue
        if c["type"] == "Parameter":
            fields.add("param:" + c["name"].lower())
        elif c["type"] in _COLOR_COLUMNS:
            fields.update(_COLOR_FIELDS)
        elif c["type"] in _COLUMN_FIELDS:
            fields.add(_COLUMN_FIELDS[c["type"]])
        elif c["type"] not in _IDENTITY_COLUMNS:
            unjudged.append(c["name"] or c["type"])
    return (fields if columns else set(_DEFAULT_FIELDS)), unjudged


def _wire_diffs(name: str, old: dict, new: dict, fields: set[str]) -> list[dict]:
    out = []
    for field in sorted(fields):
        if field.startswith("param:"):
            a, b = old["params"].get(field[6:], ""), new["params"].get(field[6:], "")
        elif field in ("ends", "length", "cable", "twist"):
            a, b = old[field], new[field]
        else:
            continue
        # a wire neither side has a length for (never routed)
        if field == "length" and b is None and not a:
            continue
        if not _same(a, b, old["tolerance"]):
            out.append({"row": name, "field": field, "drawing": _show(a), "layout": _show(b)})
    return out


def _cavity_diffs(
    stored: dict, current: dict, keys: list, fields: set[str]
) -> list[dict]:
    out = []
    for key in keys:
        old, new = stored["cavities"].get(key), current["cavities"].get(key)
        if old is None or new is None:
            continue
        for field in (*CAVITY_TYPES, *CRIMP_LENGTHS.values()):
            if field not in fields:
                continue
            a, b = old.get(field), new.get(field)
            if field in CAVITY_TYPES:
                a, b = sorted(a or []), sorted(b or [])
            if not _same(a, b):
                out.append(
                    {"row": f"{key[0]}.{key[1]}", "field": field,
                     "drawing": _show(a), "layout": _show(b)}
                )
    return out


def _compare_table(element: ET.Element, item_type: str, stored: dict, current: dict) -> dict:
    fields = _fields_shown(element, item_type)[0]
    component, mode = "", 0
    if item_type == "ConnectionTableData":
        component = _child_text(element, "Component") or ""
        mode = int(_child_text(element, "DisplayMode") or 0)
    old_all = stored["wires"] or {}
    new_all = current["wires"]
    no_connects = set(stored["no_connects"]) | set(current["no_connects"])

    def listed(wire: dict) -> bool:
        if item_type == "WiringListData":
            return wire["include_cut"]
        if mode == 3:
            return any(e in no_connects for e in wire["ends"])
        return not component or any(_key(e)[0] == component for e in wire["ends"])

    old = {n: w for n, w in old_all.items() if listed(w)}
    new = {n: w for n, w in new_all.items() if listed(w)}
    differ: list[dict] = []
    for name in sorted(set(old) & set(new)):
        differ += _wire_diffs(name, old[name], new[name], fields)
    for name in sorted(no_connects):
        a, b = stored["no_connects"].get(name), current["no_connects"].get(name)
        if a is None or b is None or not any(name in w["ends"] for w in new.values()):
            continue
        for field in CRIMP_LENGTHS.values():
            if field in fields and not _same(a[field], b[field]):
                differ.append(
                    {"row": name, "field": field, "drawing": _show(a[field]),
                     "layout": _show(b[field])}
                )
    wired = {_key(e) for w in (*old.values(), *new.values()) for e in w["ends"]}
    keys = sorted(set(stored["cavities"]) | set(current["cavities"]))
    if mode == 0 or item_type == "WiringListData":
        keys = [k for k in keys if k in wired]
    elif mode == 3:
        keys = []
    if component:
        keys = [k for k in keys if k[0] == component]
    differ += _cavity_diffs(stored, current, keys, fields)
    missing, extra = set(new) - set(old), set(old) - set(new)
    if item_type == "ConnectionTableData" and mode in (1, 2):
        rows_new = _unwired_rows(current, new_all, component, mode)
        rows_old = _unwired_rows(stored, old_all, component, mode)
        # a pin that gained or lost its wire is already told by the wire
        ends_old = {_key(e) for w in old_all.values() for e in w["ends"]}
        ends_new = {_key(e) for w in new_all.values() for e in w["ends"]}
        missing |= {f"{c}.{p}" for c, p in rows_new - rows_old - ends_old}
        extra |= {f"{c}.{p}" for c, p in rows_old - rows_new - ends_new}
    return {"missing": sorted(missing), "extra": sorted(extra), "differ": differ}


def _unwired_rows(data: dict, wires: dict, component: str, mode: int) -> set:
    """The rows a connection table adds for pins without a wire: with parts
    only (display mode 1), or every one (2, all cavities)."""
    wired = {_key(e) for w in wires.values() for e in w["ends"]}
    return {
        key
        for key, entry in data["cavities"].items()
        if key not in wired
        and (not component or key[0] == component)
        and (mode == 2 or entry)
    }


def _compare_bom(rows: list[dict], columns: list[str], current: dict) -> tuple[dict, list[str]]:
    """A BOM data source against the layout: the diff, and what of the shown
    columns and rows cannot be judged."""
    wanted = current["bom_objects"]
    by_name = {r["designator"]: r for r in rows}
    by_id = {r["id"]: r for r in rows if r["id"]}
    missing, differ, used = [], [], set()
    unjudged: list[str] = []
    not_held: dict[str, list[str]] = {}  # column -> rows whose object lacks it
    held = {name for obj in wanted.values() for name in obj["params"]}
    parameters = []
    for column in columns:
        if column in ("Designator", "Length", "Description", *_PART_NUMBER_COLUMNS):
            continue
        if column in held and column not in _BUILT_IN_BOM_COLUMNS:
            parameters.append(column)
        else:
            unjudged.append(f"BOM column {column}")
    if "Description" in columns:
        parameters.append("Description")
    for uid, obj in sorted(wanted.items(), key=lambda x: x[1]["name"]):
        name = obj["name"]
        row = by_id.get(uid) or by_name.get(name)
        if row is None:
            missing.append(name)
            continue
        used.add(id(row))
        values = [("length", row["length"], obj["length"])]
        if uid not in current["parts"]:  # a part's row is named by Draftsman
            values.append(("designator", row["designator"], name))
        # a wire's row may name the wire itself instead of its part
        if obj["part_number"] and row["part_number"] != row["id"]:
            values.append(("part_number", row["part_number"], obj["part_number"]))
        elif obj["part_number"]:
            unjudged += [
                f"BOM column {c} of wires and cables" for c in columns if c in _PART_NUMBER_COLUMNS
            ]
        for column in parameters:
            old = row["shown"].get(column, "")
            if old.startswith("="):
                unjudged.append(f"BOM column {column} (unresolved in the drawing)")
                continue
            if column == "Description":
                new = obj["description"]
                if new is None:
                    if old:
                        unjudged.append("BOM column Description of parts without one")
                    continue
            elif column not in obj["params"]:
                # the drawing has the value from elsewhere (the library, a BOM document)
                if old:
                    not_held.setdefault(column, []).append(name)
                continue
            else:
                new = obj["params"][column]
                if new.startswith("="):
                    new = obj["params"].get(new[1:], "")
                new = "" if new == "*" else new
            values.append((column, old, new))
        for field, a, b in values:
            if a is not None and b is not None and not _same(a, b, row["tolerance"]):
                differ.append({"row": name, "field": field, "drawing": _show(a), "layout": _show(b)})
    extra = []
    for r in rows:
        if id(r) in used:
            continue
        if r["id"] not in current["uids"] or r["id"] in current["cabled"]:
            extra.append(r["designator"])
        else:
            unjudged.append(f"BOM row {r['designator']}")
    for column, names in not_held.items():
        more = f" and {len(names) - ISSUE_LIMIT} more" if len(names) > ISSUE_LIMIT else ""
        unjudged.append(
            f"BOM column {column} of {', '.join(names[:ISSUE_LIMIT])}{more}: the layout holds none"
        )
    return {"missing": missing, "extra": sorted(extra), "differ": differ}, unjudged


def _compare_bundles(stored: dict, current: dict) -> dict:
    old = stored["bundles"] or {}
    new = {
        b["designator"]: b["length"]["mm"] if b.get("length") else None
        for b in current["layout"].get("bundles", [])
    }
    differ = [
        {"row": n, "field": "length", "drawing": _show(old[n]), "layout": _show(new[n])}
        for n in sorted(set(old) & set(new))
        if old[n] is not None and new[n] is not None and not _same(old[n], new[n])
    ]
    return {"missing": sorted(set(new) - set(old)), "extra": sorted(set(old) - set(new)), "differ": differ}


def _trimmed(diff: dict) -> dict:
    out = {k: diff[k][:LIST_LIMIT] for k in ("missing", "extra", "differ")}
    out["counts"] = {k: len(diff[k]) for k in ("missing", "extra", "differ")}
    return out


def _issue(kind: str, diff: dict, **where) -> dict:
    out = {"kind": kind, "severity": "warning", **where}
    for key in ("missing", "extra"):
        if diff[key]:
            out[key] = diff[key][:ISSUE_LIMIT]
    if diff["differ"]:
        first = diff["differ"][0]
        out["differ_count"] = len(diff["differ"])
        out["first_difference"] = (
            f"{first['row']} {first['field']}: drawing {first['drawing']!r}, "
            f"layout {first['layout']!r}"
        )
    out["detail"] = _FIX
    return out


def check_out_of_date(items: list, xml: str, source: str | None) -> tuple[dict, list[dict]]:
    """The out_of_date report of a drawing and its issues. items: the
    drawing's DrawingItems; source: the .LdrDoc it reads."""
    if not source or Path(source).suffix.lower() != ".ldrdoc":
        return {"compared": False, "reason": "the drawing names no layout drawing"}, []
    if not Path(source).exists():
        return {"compared": False, "reason": f"the layout drawing is missing: {source}"}, []
    try:
        return _check(items, xml, source)
    except Exception as e:  # noqa: BLE001 - the review stands without this check
        return {"compared": False, "reason": f"not compared: {type(e).__name__}: {e}"}, []


def _check(items: list, xml: str, source: str) -> tuple[dict, list[dict]]:
    stored = stored_data(xml)
    tables = [i for i in items if i.type in TABLE_TYPES]
    boms = [i for i in items if i.type == "BillOfMaterialsView"]
    views = [i for i in items if i.type == "LayoutDrawingViewData"]
    if not (tables or boms or views):
        return {"compared": False, "reason": "no table and no layout view to compare"}, []
    current = current_data(Path(source))
    _resolve_ends(stored, current["connectors"])

    report: dict = {"compared": True, "layout": source, "tables": []}
    not_compared: list[str] = []
    issues: list[dict] = []
    checked = 0
    for item in tables:
        diff = _compare_table(item.element, item.type, stored, current)
        not_compared += [
            f"table column {c}" for c in _fields_shown(item.element, item.type)[1]
        ]
        checked += 1
        if not any(diff.values()):
            continue
        where = {"item": item.id, "page": item.page}
        entry = {**where, "type": item.type}
        if item.type == "ConnectionTableData":
            entry["component"] = _child_text(item.element, "Component") or ""
        report["tables"].append({**entry, **_trimmed(diff)})
        issues.append(_issue("table_out_of_date", diff, **where))

    by_source: dict[str, list] = {}
    without_rows: list[str] = []
    for item in boms:
        if bom_rows_stored(xml, item.element) is False:
            without_rows.append(item.id)
            issues.append(
                {
                    "kind": "table_out_of_date",
                    "severity": "warning",
                    "item": item.id,
                    "page": item.page,
                    "detail": "the drawing stores no BOM rows for the table's view mode, "
                    "not-fitted setting and variant, so it prints none; run Altium's "
                    "Import Changes on the drawing",
                }
            )
        else:
            # a harness drawing lists the project's BOM, whatever source it stores
            by_source.setdefault("project", []).append(item)
    for name, group in by_source.items():
        rows = stored["bom"].get(name)
        if rows is None:
            not_compared.append(f"BOM data of source {name}")
            continue
        columns = [
            c["name"]
            for item in group
            for c in table_settings(item.element, item.type)["columns"]
        ]
        diff, unjudged = _compare_bom(rows, list(dict.fromkeys(columns)), current)
        not_compared += unjudged
        checked += len(group)
        if not any(diff.values()):
            continue
        where = {"item": group[0].id, "page": group[0].page}
        report["tables"].append(
            {**where, "type": "BillOfMaterialsView", "items": [i.id for i in group],
             "data_source": name, **_trimmed(diff)}
        )
        issues.append(_issue("table_out_of_date", diff, **where))

    if views:
        # labels, coverings and positions are only a picture in the drawing
        not_compared.append(
            "layout view picture (labels, coverings, positions): only bundle "
            "lengths are compared"
        )
        if not stored["picture_operations"]:
            issues.append(
                {
                    "kind": "empty_layout_picture",
                    "severity": "warning",
                    "item": views[0].id,
                    "page": views[0].page,
                    "detail": "the drawing stores no picture of the layout, so its "
                    "layout view is empty; run Altium's Import Changes on the drawing",
                }
            )
        if stored["bundles"] is not None:
            diff = _compare_bundles(stored, current)
            if any(diff.values()):
                report["bundles"] = _trimmed(diff)
                issues.append(
                    _issue("layout_data_out_of_date", diff, item=views[0].id, page=views[0].page)
                )
    stale = len(report["tables"]) + ("bundles" in report)
    report["out_of_date"] = bool(issues)
    if without_rows:
        report["bom_tables_without_rows"] = without_rows
    none = "no table with rows" if without_rows else "no table"
    judged = " in what could be judged (see not_compared)" if not_compared else ""
    if stale:
        summary = f"{len(report['tables'])} of {checked} tables out of date" + (
            ", bundle lengths differ" if "bundles" in report else ""
        )
    elif checked:
        summary = f"{checked} tables match the saved layout{judged}"
    elif stored["bundles"] is not None:
        summary = f"{none}; bundle lengths match the saved layout{judged}"
    else:
        summary = f"{none} and no bundle data to compare" + (" (see not_compared)" if not_compared else "")
    if without_rows:
        summary += f"; {len(without_rows)} BOM tables print no rows"
    report["summary"] = summary
    if not_compared:
        report["not_compared"] = list(dict.fromkeys(not_compared))[:LIST_LIMIT]
    return report, issues
