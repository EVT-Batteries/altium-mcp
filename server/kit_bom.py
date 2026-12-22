"""Kit BOM of a multi-board system: what to buy or build for one system.

The multi-board schematic (.MbsDoc) is the block diagram. Altium's own system
BOM leaves out its Custom Parts, so this module makes the list from the saved
files: one line per harness project, PCB (or nested multi-board) project and
device, with a quantity for one system, and on request the parts of each
harness below its line. It reads through multiboard, harness_parser,
harness_layout and csv_dblib and changes no document.

How the blocks become lines:
- A module names its project; modules with the same project, board and revision
  are one line.
- A Custom Part or Custom Connection is a device. The file keeps no part number
  for the block, only the library components it links, which are often just the
  connectors on the device. A device's part number is, in this order: the
  caller's device_map, a part number parameter of the block, the one linked
  component when its library row states a component type that belongs in a BOM.
  Else it has none. Devices are counted together by part number only: two
  devices with the same connector need not be the same device.
- Linked components are listed under linked_parts, never as lines.
- A harness connection is one harness of its project: the caller's harness_map,
  else the project the schematic links, else the review's match. A match by part
  numbers counts only when every connector fits and every other harness project
  could be read; a match that somebody stated counts, its misfits are issues.
  Connections that fit together on one harness may be that harness drawn in
  pieces: no quantity, unless harness_map names each of them.

A quantity that the files do not settle is None with a quantity_reason, unless
the caller gives it (project_quantities).

The .MbsDoc does not store which variant of a child project the system uses.

Tests (synthetic files): tests/test_kit_bom.py.
"""

from __future__ import annotations

import csv
import io
import os
import re
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from csv_dblib import DbLib, load_dblib
from harness_layout import parse_ldrdoc
from harness_parser import parse_prjhar, parse_wirdoc
from multiboard import parse_prjmbd, review_multiboard

# Names a field goes by, compared without case, spaces and punctuation, the
# first with a value wins. Neither Altium nor a DbLib fixes them: a caller
# whose names differ passes field_names.
FIELD_NAMES = {
    "part_number": ("partnumber", "projectpartnumber", "harnesspartnumber",
                    "assemblypartnumber", "pn"),
    "title": ("projecttitle", "title"),
    "revision": ("projectrevision", "revision", "rev"),
    "description": ("description", "projectdescription", "componentdescription"),
    "manufacturer": ("manufacturer", "manufacturer1", "manufacturername", "mfr", "mfg"),
    "manufacturer_part_number": ("manufacturerpartnumber", "manufacturerpartnumber1",
                                 "manufacturerpart", "mfrpartnumber", "mfgpartnumber", "mpn"),
}
# Names of Altium's component type, and its types that stay out of a BOM as the
# readers name them (harness objects) and as Altium spells them (library rows)
TYPE_NAMES = ("componenttype", "componentkind")
NO_BOM_KINDS = ("graphical", "net_tie_no_bom", "standard_no_bom")
NO_BOM_TYPES = ("graphical", "nettie", "standardnobom")
# Issues of the schematic review that bear on a harness quantity
REVIEW_ISSUES = ("harness_map_unknown", "harness_designator_clash", "harness_designator_mismatch",
                 "no_harness_connector", "entry_part_mismatch", "ambiguous_harness_connector")

CSV_COLUMNS = ("Level", "Kind", "Part Number", "Revision", "Name", "Description", "Manufacturer",
               "Manufacturer Part Number", "Quantity", "Quantity per Harness",
               "Length per Harness (mm)", "Length Total (mm)", "Designators", "In Library", "Notes")


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _natural(text: Any) -> list[tuple[int, int, str]]:
    """Sort key with numbers by value: W2 before W10."""
    return [(0, int(t), "") if t.isdecimal() else (1, 0, t)
            for t in re.split(r"(\d+)", str(text or "").casefold()) if t]


def _path_key(path: Path | str) -> str:
    return os.path.normcase(str(Path(path).resolve()))


class _Fields:
    """Finds a field in a parameter set by its possible names."""

    def __init__(self, names: dict[str, str] | None) -> None:
        unknown = sorted(set(names or {}) - set(FIELD_NAMES))
        if unknown:
            raise ValueError(f"field_names: unknown field(s) {', '.join(unknown)}; "
                             f"known: {', '.join(FIELD_NAMES)}")
        self.names = {k: (_plain(names[k]),) if names and names.get(k) else v
                      for k, v in FIELD_NAMES.items()}

    def pick(self, params: dict[str, str], field: str) -> tuple[str | None, str | None]:
        """(value, name it was found under); an empty one gives (None, name)."""
        by_name = {_plain(k): k for k in params}
        empty = None
        for name in self.names[field]:
            if name in by_name:
                value = (params[by_name[name]] or "").strip()
                if value and value != "*":
                    return value, by_name[name]
                empty = empty or by_name[name]
        return None, empty

    def alternates(self, params: dict[str, str]) -> list[dict[str, str | None]]:
        """Further numbered makers: Manufacturer 2 / Manufacturer Part Number 2, ..."""
        out = []
        by_name = {_plain(k): (v or "").strip() for k, v in params.items()}
        bases = [self.names[f][0].rstrip("0123456789")
                 for f in ("manufacturer", "manufacturer_part_number")]
        for n in range(2, 10):
            maker, number = (by_name.get(f"{base}{n}") or None for base in bases)
            if maker or number:
                out.append({"manufacturer": maker, "manufacturer_part_number": number})
        return out


class _Bom:
    """Issues and library look-ups shared by all lines."""

    def __init__(self, db: DbLib | None, fields: _Fields) -> None:
        self.db = db
        self.fields = fields
        self.issues: list[dict[str, str]] = []
        self.missing: dict[str, set[str]] = defaultdict(set)
        self.no_maker: dict[str, set[str]] = defaultdict(set)
        self.columns: dict[str, set[str]] = defaultdict(set)

    def issue(self, severity: str, kind: str, where: str, detail: str,
              line: dict[str, Any] | None = None) -> None:
        self.issues.append({"severity": severity, "type": kind, "where": where, "detail": detail})
        if line is not None:
            line.setdefault("notes", []).append(detail)

    def look_up(self, part_number: str | None, params: dict[str, str] | None = None,
                table: str = "") -> dict[str, str] | None:
        """The library row of a part as {column and parameter name: value}."""
        if not self.db or not part_number:
            return None
        found = self.db.placed({"PartNumber": part_number, "Design Item Id": part_number,
                                "Source Table": table, **{k: v for k, v in (params or {}).items() if v}})
        if not found:
            return None
        return {**found[2], **found[1].parameters(found[2])}

    def describe(self, part_number: str | None, where: Iterable[str], params: dict[str, str] | None = None,
                 table: str = "", description: str = "", expected: bool = True) -> dict[str, Any]:
        """Description and manufacturer of a part: from the library, else what
        the drawing itself carries. expected: a part the library should have."""
        row = self.look_up(part_number, params, table)
        source = row if row is not None else (params or {})
        out: dict[str, Any] = {}
        for field in ("description", "manufacturer", "manufacturer_part_number"):
            out[field], name = self.fields.pick(source, field)
            if row is not None and name:
                self.columns[field].add(name)
        out["description"] = out["description"] or description or None
        others = self.fields.alternates(source)
        if others:
            out["alternate_manufacturers"] = others
        out["in_library"] = (row is not None) if self.db and part_number else None
        if part_number and self.db and expected:
            if row is None:
                self.missing[part_number].update(where)
            elif not out["manufacturer_part_number"]:
                self.no_maker[part_number].update(where)
        return out

    def close(self) -> None:
        """The issues gathered per part."""
        def text(places: set[str]) -> str:
            return ", ".join(sorted(places, key=_natural))

        for part, places in sorted(self.missing.items()):
            self.issue("warning", "part_not_in_library", text(places), f"{part} is not in {self.db.name}")
        for part, places in sorted(self.no_maker.items()):
            self.issue("info", "no_manufacturer_part_number", text(places),
                       f"{part}: its row in {self.db.name} gives no manufacturer part number (a column "
                       "of another name: pass field_names)")


def _component_type(row: dict[str, str] | None) -> str | None:
    """The component type a library row states."""
    return next((v for k, v in (row or {}).items() if _plain(k) in TYPE_NAMES and _plain(v or "")), None)


# --- parts of one harness -------------------------------------------------


def _item(role: str, designator: str, obj: dict[str, Any], part_number: str | None = None,
          **more: Any) -> dict[str, Any]:
    params = {k: v for k, v in (obj.get("parameters") or {}).items() if v and v != "*"}
    return {
        "role": role,
        "designator": designator,
        "part_number": part_number or params.get("PartNumber") or obj.get("design_item_id")
        or obj.get("part_number") or None,
        "params": params,
        "table": obj.get("source_table", ""),
        "description": obj.get("description") or "",
        "kind": obj.get("component_kind", "standard"),
        "unknown": None,
        **more,
    }


def _attached(owner: str, parts: list[dict[str, Any]], role: str | None = None) -> list[dict[str, Any]]:
    return [_item(role or p.get("type", "associated"), owner, p, uid=p.get("unique_id")) for p in parts]


def _one_per_designator(sheets: list[dict[str, Any]], key: str, role: str) -> list[dict[str, Any]]:
    """The connectors / wires / cables / shields of all sheets, one per
    designator: the parts of a multi-part connector and a wire that goes on
    across a wire break or on another sheet are one object. Objects that share
    a designator any other way make the quantity unknown."""
    groups: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for n, sheet in enumerate(sheets):
        for k, obj in enumerate(sheet.get(key, [])):
            name = obj.get("designator") or "?"
            groups.setdefault(f"{name}#{n}.{k}" if "?" in name else name.casefold(), []).append((n, obj))
    out = []
    for group in groups.values():
        first = _item(role, group[0][1].get("designator") or "?", group[0][1])
        first["objects"] = [obj for _, obj in group]
        out.append(first)
        name = first["designator"]
        if "?" in name and group[0][1].get("part_count", 1) > 1:
            first["unknown"] = f"{name} is a part of a multi-part connector without a designator"
        if len(group) == 1:
            continue
        if role == "connector":
            ids = [obj.get("current_part_id") for _, obj in group]
            fine = len(set(ids)) == len(ids) and all(obj.get("part_count", 1) > 1 for _, obj in group)
        elif role == "wire":
            broken = {b.get("wire") for s in sheets for b in s.get("wire_breaks", [])}
            fine = len({n for n, _ in group}) == len(group) or name in broken
        else:
            fine = True  # Altium itself takes them by designator
        numbers = {_item(role, name, obj)["part_number"] for _, obj in group}
        if not fine or len(numbers) > 1:
            first["unknown"] = f"{len(group)} {role}s are designated {name}" + (
                f" ({', '.join(sorted(str(p) for p in numbers))})" if len(numbers) > 1 else "")
    return out


def _wire_lengths(layouts: list[dict[str, Any]]) -> dict[str, tuple[float | None, str | None]]:
    """{wire: (mm, None) or (None, why)} from the layout drawings."""
    found: dict[str, list[tuple[float | None, str | None]]] = defaultdict(list)
    for layout in layouts:
        for w in layout.get("wires", []):
            mm = (w.get("length") or {}).get("mm")
            why = ("its length in the layout drawing is 0" if mm == 0 else
                   w.get("unrouted_reason") or "no length in the layout drawing")
            found[w["designator"]].append((mm, None) if mm else (None, why))
    out = {}
    for name, values in found.items():
        lengths = {mm for mm, _ in values if mm}
        out[name] = ((lengths.pop(), None) if len(lengths) == 1 else
                     (None, "the layout drawings give different lengths") if lengths else values[0])
    return out


def _harness_items(sheets: list[dict[str, Any]], layouts: list[dict[str, Any]]
                   ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(BOM items, objects left out with the reason) of a harness project.
    Splices, twists and no-connects are never BOM parts in Altium."""
    items: list[dict[str, Any]] = []
    left_out: list[dict[str, Any]] = []
    lengths = _wire_lengths(layouts)
    no_length = (None, "not in the layout drawing" if layouts else "no layout drawing")

    def leave(item: dict[str, Any], reason: str) -> None:
        left_out.append({"designator": item["designator"], "role": item["role"],
                         "part_number": item["part_number"], "reason": reason})

    for conn in _one_per_designator(sheets, "connectors", "connector"):
        objects = conn.pop("objects")
        items.append(conn)
        seen: set[str] = set()
        for obj in objects:
            for part in _attached(conn["designator"], obj.get("associated_parts", [])):
                if part["uid"] and part["uid"] in seen:
                    continue  # listed by every part of a multi-part connector
                seen.add(part["uid"])
                items.append(part)
            for pin in obj.get("pins", []):
                items += _attached(f"{conn['designator']}.{pin['designator']}", pin.get("cavity_parts", []))
            for hidden in obj.get("hidden_pin_cavity_parts", []):
                for number in hidden["part_numbers"]:
                    leave(_item("cavity part", f"{conn['designator']}.{hidden['pin']}", {}, number),
                          "in a cavity of a pin that this part of the connector does not show")
    for sheet in sheets:
        for splice in sheet.get("splices", []):
            items += _attached(splice["designator"], splice.get("associated_parts", []))

    in_cable: dict[str, str] = {}
    for cable in _one_per_designator(sheets, "cables", "cable"):
        wires = sorted({w for obj in cable.pop("objects") for w in obj.get("wires", [])}, key=_natural)
        in_cable |= dict.fromkeys(wires, cable["designator"])
        # Altium: a cable is as long as its longest wire
        each = [lengths.get(w, no_length) for w in wires]
        short = [f"{w}: {why}" for w, (mm, why) in zip(wires, each, strict=True) if mm is None]
        cable["length"] = ((None, "; ".join(short)) if short else
                           (max(mm for mm, _ in each), None) if each else (None, "it holds no wire"))
        items.append(cable)
    for wire in _one_per_designator(sheets, "wires", "wire"):
        wire.pop("objects")
        name = wire["designator"]
        if name in in_cable:
            leave(wire, f"conductor of cable {in_cable[name]}")
            continue
        wire["length"] = lengths.get(name, no_length)
        items.append(wire)
    for shield in _one_per_designator(sheets, "shields", "shield"):
        wires = {w for obj in shield.pop("objects") for w in obj.get("wires", [])}
        cables = sorted({in_cable[w] for w in wires if w in in_cable}, key=_natural)
        if cables:
            leave(shield, f"shield of cable {', '.join(cables)}")
            continue
        shield["length"] = (None, "the file keeps no length for a shield")
        items.append(shield)

    several = ("the project has several layout drawings, which may show the same part twice"
               if len(layouts) > 1 else None)
    for layout in layouts:
        for cov in layout.get("coverings", []):
            mm = (cov.get("length") or {}).get("mm")
            items.append(_item("covering", cov.get("designator") or "?", cov, unknown=several,
                               length=(mm, None) if mm else (None, "no length in the layout drawing")))
        for label in layout.get("layout_labels", []):
            item = _item("label", label.get("designator") or "?", label, unknown=several)
            if item["part_number"]:
                items.append(item)
            else:
                leave(item, "layout label without a library part")
        for point in layout.get("connection_points", []):
            for part in _attached(point.get("designator") or "?", point.get("associated_parts", [])):
                items.append({**part, "unknown": several})

    counted = []
    for item in items:
        if item["kind"] in NO_BOM_KINDS:
            leave(item, f"component type {item['kind']}")
        else:
            counted.append(item)
    return counted, left_out


def _times(value: float | None, quantity: int | None) -> float | None:
    return None if value is None or quantity is None else round(value * quantity, 3)


def _harness_parts(project: Path, line: dict[str, Any], bom: _Bom) -> None:
    """Add the harness's own parts to its line: per harness and in total."""
    sheets, layouts, broken = [], [], []
    name = line["name"]
    for doc in parse_prjhar(project)["documents"]:
        reader = {"HarnessWiringDiagram": parse_wirdoc, "HarnessLayoutDrawing": parse_ldrdoc}.get(doc["kind"])
        if reader is None:
            continue
        path = project.parent / doc["path"].replace("\\", "/")
        wiring = doc["kind"] == "HarnessWiringDiagram"
        if not path.exists():  # an issue already: _unusable_documents
            if wiring:
                broken.append(path.name)
            continue
        try:
            data = reader(path)
            if data.get("error"):
                raise ValueError(data["error"])
        except (OSError, ValueError, KeyError) as e:
            if wiring:  # an issue already
                broken.append(path.name)
            else:
                bom.issue("warning", "unreadable_document", name,
                          f"{path.name} could not be read ({e}): its lengths, coverings and labels are not in "
                          "the parts", line)
            continue
        (sheets if wiring else layouts).append(data)
    if not sheets and not broken:
        bom.issue("warning", "no_wiring_diagram", name, "the project lists no wiring diagram: no parts", line)
    if not layouts:
        bom.issue("warning", "no_layout_drawing", name,
                  "no layout drawing was read: no wire lengths, coverings or labels", line)

    items, left_out = _harness_items(sheets, layouts)
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        by_length = "length" in item
        # Parts without a number are told apart by what they are
        key = (item["part_number"], by_length) if item["part_number"] else (
            None, by_length, item["role"], item["description"])
        groups[key].append(item)

    quantity = line["quantity"]
    no_total = None if quantity is not None else f"harness quantity unknown: {line['quantity_reason']}"
    parts = []
    for group in groups.values():
        first = next((i for i in group if i["params"]), group[0])
        number = first["part_number"]
        reasons = sorted({i["unknown"] for i in group if i["unknown"]}, key=_natural)
        if broken:
            reasons.insert(0, f"not read: {', '.join(broken)}")
        each = None if reasons else len(group)
        part: dict[str, Any] = {
            "part_number": number,
            "roles": sorted({i["role"] for i in group}),
            **bom.describe(number, [name], first["params"], first["table"], first["description"]),
            "quantity_per_harness": each,
            "quantity_total": _times(each, quantity),
        }
        if reasons:
            part["quantity_found"] = len(group)
            part["quantity_reason"] = "; ".join(reasons)
        elif no_total:
            part["quantity_reason"] = no_total
        if "length" in first:
            gaps = {i["designator"]: i["length"][1] for i in group if i["length"][0] is None}
            known = round(sum(i["length"][0] or 0 for i in group), 3)
            mm = None if gaps or each is None else known
            part["length_mm_per_harness"] = mm
            part["length_mm_total"] = _times(mm, quantity)
            if gaps:
                part["length_mm_known"] = known
                part["length_missing"] = dict(sorted(gaps.items(), key=lambda g: _natural(g[0])))
        places = Counter(i["designator"] for i in group)
        part["designators"] = [p if n == 1 else f"{p} (x{n})"
                               for p, n in sorted(places.items(), key=lambda p: _natural(p[0]))]
        parts.append(part)
    parts.sort(key=lambda p: (p["roles"][0], p["part_number"] is None, _natural(p["part_number"]),
                              _natural(p["designators"][0])))
    line["parts"] = parts
    line["parts_left_out"] = sorted(left_out, key=lambda o: (_natural(o["designator"]), o["role"],
                                                             str(o["part_number"])))
    for part in parts:
        if not part["part_number"]:
            bom.issue("warning", "part_without_part_number", name,
                      f"{part['roles'][0]} {', '.join(part['designators'])} has no part number")
        if part.get("quantity_found"):
            bom.issue("warning", "part_quantity_unknown", name,
                      f"{part['part_number'] or part['roles'][0]}: {part['quantity_reason']}")
        if part.get("length_missing"):
            bom.issue("warning", "length_missing", name,
                      f"{part['part_number'] or part['roles'][0]}: no length for "
                      f"{', '.join(part['length_missing'])}")


# --- lines ----------------------------------------------------------------


def _line(kind: str, name: str | None, part_number: str | None, source: str | None,
          quantity: int | None, reason: str | None = None) -> dict[str, Any]:
    line = {"kind": kind, "name": name, "part_number": part_number, "part_number_source": source,
            "quantity": quantity}
    if quantity is None:
        line["quantity_reason"] = reason
    return line


def _project_line(kind: str, path: Path, quantity: int | None, reason: str | None,
                  bom: _Bom, part_number: str | None = None) -> dict[str, Any]:
    """A line for a project: its project parameters say what it is."""
    line = _line(kind, path.stem, part_number, "device_map" if part_number else None, quantity, reason)
    params: dict[str, str] = {}
    exists = path.exists()
    if exists:
        params = parse_prjhar(path)["parameters"]  # every project file has this layout
    absent = []
    for field in ("part_number", "title", "revision", "description"):
        value, name = bom.fields.pick(params, field)
        if field == "part_number":
            if value and not part_number:
                line["part_number"], line["part_number_source"] = value, f"project parameter {name}"
            unset = (f"project parameter {name} is empty" if name else
                     "no project parameter gives one (another name: pass field_names)")
        else:
            line[field] = value
            if not value and field != "description":
                absent.append(field)
    details = bom.describe(line["part_number"], [path.stem], params, expected=False)
    line.update(details, description=line["description"] or details["description"], project_path=str(path))
    if not exists:
        bom.issue("error", "missing_project_file", path.stem, f"{path} does not exist", line)
        return line
    if not line["part_number"]:
        bom.issue("warning", "project_without_part_number", path.stem, f"no part number: {unset}", line)
    if absent:
        bom.issue("info", "project_parameter_missing", path.stem,
                  f"no project parameter for {' and '.join(absent)}", line)
    return line


def _unusable_documents(path: Path) -> list[tuple[str, bool, str]]:
    """(name, whether it is a wiring diagram, what is wrong) of the files a
    harness project lacks or whose wiring cannot be read; the project file
    itself counts as its wiring diagrams."""
    if not path.exists():
        return [(path.name, True, "does not exist")]
    out = []
    for d in parse_prjhar(path)["documents"]:
        doc = path.parent / d["path"].replace("\\", "/")
        wiring = d["kind"] == "HarnessWiringDiagram"
        if not wiring and d["kind"] != "HarnessLayoutDrawing":
            continue
        if not doc.exists():
            out.append((doc.name, wiring, "does not exist"))
        elif wiring:
            try:
                error = parse_wirdoc(doc).get("error")
            except (OSError, ValueError, KeyError) as e:
                error = str(e)
            if error:
                out.append((doc.name, True, f"could not be read ({error})"))
    return out


def _linked_name(row: dict[str, Any], names: Iterable[str]) -> str:
    """The project a harness connection links in the schematic: the one of
    names, compared without case as Windows compares paths, else as stored."""
    stored = Path((row["linked_project"] or "").replace("\\", "/")).stem
    return stored if stored in names else next(
        (n for n in names if n.casefold() == stored.casefold()), stored)


def _fit_together(ends: list[set[str]]) -> bool:
    """Whether every end can have a harness connector of its own among those
    it fits (bipartite matching)."""
    holder: dict[str, int] = {}

    def place(n: int, tried: set[str]) -> bool:
        for connector in sorted(ends[n] - tried):
            tried.add(connector)
            if connector not in holder or place(holder[connector], tried):
                holder[connector] = n
                return True
        return False

    return all(place(n, set()) for n in range(len(ends)))


def _given_quantities(given: dict[str, int], children: list[dict[str, Any]]) -> dict[str, int]:
    """project_quantities by project file."""
    out: dict[str, int] = {}
    for name, number in given.items():
        if type(number) is not int or number < 0:
            raise ValueError(f"project_quantities: {name} needs a whole number from 0, not {number!r}")
        found = {_path_key(c["path"]) for c in children if name == c["name"] or _path_key(c["path"]) == _path_key(name)}
        if len(found) != 1:
            raise ValueError(f"project_quantities: {name} is " + (
                "the name of several child projects, pass the path" if found
                else "no child project of the multi-board project"))
        key = found.pop()
        if key in out:
            raise ValueError(f"project_quantities: {name} is given twice")
        out[key] = number
    return out


def _use_given(line: dict[str, Any], given: int, low: int, high: int | None, bom: _Bom) -> None:
    """Take the caller's quantity; low..high is what the schematic allows."""
    known, reason = line["quantity"], line.pop("quantity_reason", None)
    line["quantity"], line["quantity_source"] = given, "caller"
    line.setdefault("notes", []).append(
        "quantity given by the caller (project_quantities)" + (f"; the schematic alone: {reason}" if reason else ""))
    if given < low or (high is not None and given > high):
        shows = str(known) if known is not None else f"{low} to {high}" if high is not None else f"at least {low}"
        bom.issue("warning", "quantity_contradicts_schematic", line["name"],
                  f"the caller gives {given}, the schematic shows {shows}", line)


def _harness_lines(review: dict[str, Any], guesses: dict[str, tuple[str | None, str | None]],
                   children: list[dict[str, Any]], given: dict[str, int], bom: _Bom,
                   include_parts: bool) -> list[dict[str, Any]]:
    """guesses: {connection: (project, how)} as the review matched them before
    it was told the projects that the schematic links."""
    projects = [c for c in children if c["kind"] == "harness"]
    names = Counter(c["name"] for c in projects)
    given_names = {c["name"] for c in projects if _path_key(c["path"]) in given}
    unread: dict[str, str] = {}  # projects that part numbers cannot be compared with
    for child in projects:
        unusable = _unusable_documents(Path(child["path"]))
        for doc, wiring, wrong in unusable if Path(child["path"]).exists() else ():
            bom.issue("error" if wiring else "warning",
                      "missing_document" if wrong == "does not exist" else "unreadable_document", child["name"],
                      f"{doc} {wrong}: " + (
                          "the harness's parts are not known, nor which connections it fits" if wiring else
                          "its lengths, coverings and labels are not known"))
        sheets = [f"{doc} of {child['name']} {wrong}" for doc, wiring, wrong in unusable if wiring]
        if sheets:
            unread[child["name"]] = ", ".join(sheets)
    misfits = defaultdict(list)
    for i in review["issues"]:
        if i["severity"] == "error" and i["type"] in ("no_harness_connector", "entry_part_mismatch"):
            misfits[i["where"].rpartition(".")[0]].append(f"{i['where']}: {i['detail']}")

    used: dict[str, list[tuple[str, str]]] = defaultdict(list)
    doubts: dict[str, dict[str, str]] = defaultdict(dict)  # project -> connection -> why
    maybe: dict[str, list[str]] = defaultdict(list)
    ends: dict[str, list[set[str]]] = {}  # per entry the harness connectors it may be
    loose = []
    for row in review["harness_review"]:
        where, match, how = row["connection"], row["matched_project"], row["matched_by"]
        linked = _linked_name(row, names)
        guess, guessed_by = guesses[where]
        far = bool(linked) and linked not in names and how != "harness_map"
        if how == "harness_map" and guessed_by != "harness_map":
            how = "linked_project"
        elif linked and linked == match and how != "harness_map":
            how = "linked_project"
        if linked and how == "harness_map" and linked != match:
            bom.issue("warning", "harness_link_mismatch", where,
                      f"the schematic links {linked}, but {match} is used (harness_map)")
        elif linked and how == "linked_project" and guess and guess != linked:
            bom.issue("warning", "harness_link_mismatch", where,
                      f"the schematic links {linked}, which is used, but {guess} fits by {guessed_by}")
        claimants = {c["name"] for c in projects
                     if (c.get("harness_designator") or "").casefold() == where.casefold()} or set(names)
        rivals = sorted(unread.keys() & claimants - {match}, key=_natural)
        if match and not far:
            used[match].append((where, how))
            fits = [{e["connector"]} if "connector" in e else set(e.get("candidates", [])) for e in row["entries"]]
            ends[where] = [f for f in fits if f]
            if how == "part_numbers":
                why = misfits[where] + [f"{where} may be another harness: {unread[n]}" for n in rivals]
                if why:
                    doubts[match][where] = "; ".join(why)
                for name in rivals:
                    maybe[name].append(where)
            continue
        candidates = [] if far else sorted({*row["candidates"], *rivals}, key=_natural)
        for name in candidates:
            maybe[name].append(where)
        loose.append((where, candidates, linked if far else None))

    def one_harness(a: str, b: str) -> bool:
        """Whether two connections of a project may be one harness drawn in
        pieces; the caller's harness_map says that each is a harness."""
        return (bool(ends[a] and ends[b]) and not (a in mapped and b in mapped)
                and _fit_together(ends[a] + ends[b]))

    mapped = {c for uses in used.values() for c, how in uses if how == "harness_map"}
    least: dict[str, int] = {}  # harnesses that the connections of a project are at least
    lines = []
    for child in projects:
        name, path = child["name"], Path(child["path"])
        connections = sorted((c for c, _ in used[name]), key=_natural)
        reasons = [doubts[name][c] for c in connections if c in doubts[name]]
        if maybe[name]:
            reasons.append(f"{', '.join(maybe[name])} may be this project or another"
                           + (f" ({unread[name]})" if name in unread else ""))
        elif not connections:
            reasons.append("no harness connection of the schematic matches this project"
                           + (f" ({unread[name]})" if name in unread else "")
                           + ": draw a harness connection for it in the multi-board schematic, or name its "
                           "connection in harness_map or its number in project_quantities")
        pieces = [a for a in connections if any(one_harness(a, b) for b in connections if b != a)]
        if pieces:
            reasons.append(f"{' and '.join(pieces)} fit together on one harness: one drawn as several connections, "
                           "or several harnesses (settle it with harness_map or project_quantities)")
        several = names[name] > 1 and bool(connections or maybe[name])
        if several:
            reasons.append(f"{names[name]} harness projects are named {name}")
        line = _project_line("harness", path, None if reasons else len(connections), "; ".join(reasons) or None, bom)
        line["connections"] = connections
        line["matched_by"] = dict(sorted(used[name], key=lambda u: _natural(u[0])))
        apart: list[str] = []
        for c in connections:
            if c not in doubts[name] and not any(one_harness(c, other) for other in apart):
                apart.append(c)
        least[name] = 0 if several else len(apart)
        if _path_key(path) in given:
            most = len(connections) + len(maybe[name])
            _use_given(line, given[_path_key(path)], least[name], most or None, bom)
        elif reasons:
            bom.issue("warning", "harness_quantity_unknown", name, line["quantity_reason"], line)
        if include_parts and path.exists():
            _harness_parts(path, line, bom)
        lines.append(line)

    by_name = {c["designator"]: c for c in review["connections"] if c["kind"] == "harness"}
    uncounted = {c["name"] for c in projects if given.get(_path_key(c["path"]), 0) > least[c["name"]]}
    for where, candidates, far in loose:
        # The caller's number may hold this connection already
        counted = sorted(given_names & set(candidates) if candidates else () if far else uncounted, key=_natural)
        line = _line("harness", None, None, None, None if counted else 1,
                     f"it may be in the number given for {', '.join(counted)}")
        line["connections"] = [where]
        line["candidates"] = candidates
        line["linked_parts"] = _carried(by_name[where])
        why = [unread[n] for n in candidates if n in unread]
        bom.issue("error", "harness_without_project", where,
                  (f"the schematic links {far}, which is no child project of the multi-board project" if far
                   else f"it may be {' or '.join(candidates)}" + (f" ({'; '.join(why)})" if why else "")
                   if candidates else "no harness project of the multi-board project fits")
                  + "; pass harness_map", line)
        lines.append(line)
    return lines


def _carried(connection: dict[str, Any]) -> list[dict[str, Any]]:
    """The connectors a harness or cable connection carries, for information."""
    return [{"entries": [e["designator"]], "part_number": p or None}
            for e in connection["entries"] for p in e["inline_part_numbers"]]


def _device_units(blocks: list[dict[str, Any]], device_map: dict[str, Any], bom: _Bom
                  ) -> list[dict[str, Any]]:
    """The blocks as devices: blocks that device_map joins (same_as) are one."""
    known = {b["designator"] for b in blocks if b["designator"]}
    settings: dict[str, dict[str, Any]] = {}
    for name, value in device_map.items():
        value = {"part_number": value} if isinstance(value, str) else value
        if not isinstance(value, dict) or set(value) - {"part_number", "same_as", "separate"}:
            raise ValueError(f"device_map {name}: a part number, or a dict with part_number, "
                             "same_as and / or separate")
        for ref in (name, value.get("same_as")):
            if ref and ref not in known:
                raise ValueError(f"device_map: {ref} is no block of the schematic")
        settings[name] = value

    def root(name: str) -> str:
        seen = [name]
        while settings.get(name, {}).get("same_as"):
            name = settings[name]["same_as"]
            if name in seen:
                raise ValueError(f"device_map: same_as goes round in a circle at {name}")
            seen.append(name)
        return name

    units: dict[Any, dict[str, Any]] = {}
    for n, b in enumerate(blocks):
        name = b["designator"]
        unit = units.setdefault(root(name) if name else n, {"blocks": [], "part_numbers": set(),
                                                            "separate": False})
        unit["blocks"].append(b)
        own = settings.get(name, {})
        unit["separate"] |= bool(own.get("separate"))
        if own.get("part_number"):
            unit["part_numbers"].add(own["part_number"].strip())
    for unit in units.values():
        names = Counter(b["designator"] for b in unit["blocks"] if b["designator"])
        twice = [f"{n} blocks are designated {d}" for d, n in names.items() if n > 1]
        if len(unit["part_numbers"]) > 1:
            raise ValueError(f"device_map: {', '.join(names)} are one device with several part numbers "
                             f"({', '.join(sorted(unit['part_numbers']))})")
        unit["part_number"] = next(iter(unit["part_numbers"]), None)
        unit["unknown"] = "; ".join(twice) + ": one device drawn twice, or two" if twice else None
        unit["designators"] = sorted(names, key=_natural) or ["?"]
    return list(units.values())


def _linked_parts(unit: dict[str, Any], bom: _Bom) -> list[dict[str, Any]]:
    """The library components a device's blocks link."""
    out = []
    for b in unit["blocks"]:
        for c in b["components"]:
            part = c["part_number"] or None
            row = bom.look_up(part, table=c["table"])
            entry = {"entries": [f"{b['designator']}.{e}" for e in c["entries"]], "part_number": part,
                     "in_library": (row is not None) if bom.db and part else None,
                     "table": c["table"]}
            kind = _component_type(row)
            if kind and _plain(kind) in NO_BOM_TYPES:
                entry["no_bom_type"] = kind
            entry["type_known"] = bool(kind)
            out.append(entry)
    return sorted(out, key=lambda p: _natural(" ".join(p["entries"])))


def _name_device(unit: dict[str, Any], bom: _Bom) -> None:
    """Settle a device's part number, or say why it has none."""
    unit["linked"] = linked = _linked_parts(unit, bom)
    unit["source"] = "device_map" if unit["part_number"] else None
    unit["why"] = None
    if unit["part_number"]:
        return
    own = {}
    for b in unit["blocks"]:
        value, name = bom.fields.pick(b.get("parameters", {}), "part_number")
        if value:
            own[value] = f"block parameter {name}"
    if len(own) == 1:
        ((unit["part_number"], unit["source"]),) = own.items()
        return
    numbered = [p for p in linked if p["part_number"]]
    candidates = [p for p in linked if not p.get("no_bom_type")]
    if own:
        unit["why"] = f"its blocks give several part numbers ({', '.join(sorted(own))})"
    elif not numbered:
        unit["why"] = "it links no library component"
    elif not candidates:
        unit["why"] = (f"its linked component(s) {', '.join(sorted({p['part_number'] for p in numbered}))} "
                       f"are of type {numbered[0]['no_bom_type']} in the library, so not what is bought")
    elif len(candidates) > 1 or not candidates[0]["part_number"]:
        unit["why"] = (f"it links {len(linked)} components "
                       f"({', '.join(sorted({p['part_number'] for p in numbered}))}), none of which is "
                       "known to be the device itself")
    elif not candidates[0]["type_known"]:
        part = candidates[0]["part_number"]
        unit["why"] = f"it links {part}, which may be only a connector on it: " + (
            "nothing says what it is without a library" if not bom.db else
            "it is not in the library" if not candidates[0]["in_library"] else
            "its library row states no component type")
    else:
        unit["part_number"], unit["source"] = candidates[0]["part_number"], "linked_component"


def _device_lines(blocks: list[dict[str, Any]], device_map: dict[str, Any], bom: _Bom
                  ) -> list[dict[str, Any]]:
    units = _device_units(blocks, device_map, bom)
    groups: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for n, unit in enumerate(units):
        _name_device(unit, bom)
        groups[unit["part_number"] or n].append(unit)
    lines = []
    for group in groups.values():
        group.sort(key=lambda u: _natural(u["designators"][0]))
        first = group[0]
        part = first["part_number"]
        names = [d for u in group for d in u["designators"]]
        where = ", ".join(names)
        titles = {b["designator"] or "?": b["title"] for u in group for b in u["blocks"] if b["title"]}
        reasons = [u["unknown"] for u in group if u["unknown"]]
        # Two blocks that show different connectors of one part number may be
        # one device drawn in two pieces
        sets = [(u, {p["part_number"] for p in u["linked"]}) for u in group if not u["separate"]]
        pieces = sorted({d for i, (a, sa) in enumerate(sets) for b, sb in sets[i + 1:]
                         if sa and sb and not sa & sb
                         for u in (a, b) for d in u["designators"]}, key=_natural)
        if pieces:
            reasons.append(f"{', '.join(pieces)} link different components: one device drawn in several "
                           "blocks, or several devices (device_map: same_as or separate)")
        line = _line("device", ", ".join(dict.fromkeys(titles.values())) or None, part, first["source"],
                     None if reasons else len(group), "; ".join(reasons) or None)
        table = next((p["table"] for p in first["linked"] if p["part_number"] == part), "")
        line.update(bom.describe(part, names, table=table))
        line["designators"] = names
        line["titles"] = titles
        line["linked_parts"] = [{k: v for k, v in p.items() if k not in ("table", "type_known")}
                                for u in group for p in u["linked"]]
        if reasons:
            bom.issue("warning", "device_quantity_unknown", where, line["quantity_reason"], line)
        if first["source"] == "linked_component":
            bom.issue("info", "part_number_from_linked_component", where,
                      f"{part} is taken from the component the block links; if that is only a connector, "
                      "name the device in device_map", line)
        if not part:
            bom.issue("warning", "device_without_part_number", where,
                      f"no part number: {first['why']}; name it in device_map", line)
        lines.append(line)
    # Hint only: the same connectors do not make the same device
    alike: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for line in lines:
        links = tuple(sorted(str(p["part_number"]) for p in line["linked_parts"]))
        if links and not line["part_number"]:
            alike[links].append(line)
    for same in alike.values():
        for line in same if len(same) > 1 else []:
            line["same_linked_parts_as"] = sorted(
                (d for o in same if o is not line for d in o["designators"]), key=_natural)
    return lines


def _module_lines(modules: list[dict[str, Any]], children: list[dict[str, Any]], folders: list[Path],
                  device_map: dict[str, Any], given: dict[str, int], bom: _Bom) -> list[dict[str, Any]]:
    """Lines of the modules by their project, and of the child projects no module uses."""
    listed = {_path_key(c["path"]): c for c in children if c["kind"] != "harness"}

    def project_of(block: dict[str, Any]) -> Path:
        stored = block["source"]["sourceProject"].replace("\\", "/")
        paths = [(folder / stored).resolve() for folder in folders]
        return next((p for p in paths if _path_key(p) in listed),
                    next((p for p in paths if p.exists()), paths[0]))

    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for unit in _device_units(modules, device_map, bom):
        block = unit["blocks"][0]
        path = project_of(block)
        unit["project"] = path
        unit["source"] = block["source"]
        groups[(_path_key(path), *(block["source"].get(k, "") for k in ("boardFileName", "revisionName")),
                unit["part_number"] or "")].append(unit)
    lines = []
    lines_of = Counter(key for key, *_ in groups)
    for (key, board, revision, part), group in groups.items():
        path = group[0]["project"]
        if key in given and lines_of[key] > 1:
            raise ValueError(f"project_quantities: {path.stem} has {lines_of[key]} lines (boards, revisions or part "
                             "numbers), one number does not say how many of each")
        names = sorted((d for u in group for d in u["designators"]), key=_natural)
        reasons = [u["unknown"] for u in group if u["unknown"]]
        kind = "multiboard" if path.suffix.lower() == ".prjmbd" else "pcb"
        line = _project_line(kind, path, None if reasons else len(group), "; ".join(reasons) or None,
                             bom, part or None)
        line["designators"] = names
        blocks = [b for u in group for b in u["blocks"]]
        line["titles"] = {b["designator"] or "?": b["title"] for b in blocks if b["title"]}
        if board:
            line["board_file"] = board
        if revision:
            line["source_revision"] = revision
        line["linked_parts"] = [
            {"entries": [e["label"]], "part_number": e["part_number"], "part_source": e.get("part_source")}
            for b in blocks for e in b["entries"] if e["part_number"]]
        if key in given:
            _use_given(line, given[key], 1 if reasons else len(group),
                       sum(len(u["blocks"]) for u in group), bom)
        elif reasons:
            bom.issue("warning", "device_quantity_unknown", ", ".join(names), line["quantity_reason"], line)
        if key not in listed and path.exists():
            bom.issue("info", "project_not_listed", path.stem,
                      "used by a module, but no child project of the multi-board project", line)
        lines.append(line)
    used = {key for key, *_ in groups}
    for key, child in listed.items():
        if key in used:
            continue
        reason = ("no module of the schematic uses this project: place a module for it in the multi-board "
                  "schematic, or give its number in project_quantities")
        line = _project_line(child["kind"], Path(child["path"]), None, reason, bom)
        line["designators"] = []
        if key in given:
            _use_given(line, given[key], 0, None, bom)
        else:
            bom.issue("warning", "project_not_used", child["name"], reason, line)
        lines.append(line)
    for line in lines:
        if line["kind"] == "multiboard":
            bom.issue("info", "nested_multiboard", line["name"],
                      "a multi-board project of its own: what it holds is not listed here", line)
    return lines


def _other_connections(connections: list[dict[str, Any]], bom: _Bom) -> list[dict[str, Any]]:
    """Cables are things to buy or build, counted by part number as devices
    are; loose wires carry no part at all."""
    lines = []
    cables: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for n, c in enumerate(sorted(connections, key=lambda c: _natural(c["designator"]))):
        if c["kind"] == "cable":
            part, _ = bom.fields.pick(c.get("parameters", {}), "part_number")
            cables[part or n].append(c)
        elif c["kind"] not in ("harness", "direct"):
            bom.issue("info", "connection_not_counted", c["designator"],
                      f"{c['kind']} connection: the schematic keeps no part for it, so it has no line")
    for group in cables.values():
        part, name = bom.fields.pick(group[0].get("parameters", {}), "part_number")
        names = [c["designator"] for c in group]
        line = _line("cable", None, part, f"connection parameter {name}" if part else None, len(group))
        line.update(bom.describe(part, names))
        line["connections"] = names
        line["linked_parts"] = [p for c in group for p in _carried(c)]
        if not part:
            bom.issue("warning", "cable_without_part_number", ", ".join(names),
                      "a cable has no project, and no parameter of it gives a part number", line)
        lines.append(line)
    return lines


def build_kit_bom(
    path: Path | str,
    harness_map: dict[str, str] | None = None,
    device_map: dict[str, Any] | None = None,
    field_names: dict[str, str] | None = None,
    dblib_path: Path | str | None = None,
    include_parts: bool = False,
    project_quantities: dict[str, int] | None = None,
) -> dict[str, Any]:
    """The kit BOM of a .PrjMbd or .MbsDoc for one system (see the module's text).

    device_map: {"MOD_1": "<part number>"} or {"MOD_1": {"part_number": ...,
    "same_as": "<block>", "separate": True}}: same_as says that both blocks are
    one device, separate that a block is a device of its own.
    field_names: {field of FIELD_NAMES: the name used here} for project
    parameters and library columns.
    project_quantities: {"<child project name or path>": number} for one system,
    used in place of what the schematic shows.
    """
    fields = _Fields(field_names)
    harness_map = harness_map or {}
    review = review_multiboard(path, harness_map=harness_map, dblib_path=dblib_path, include_pins=False)
    unknown = sorted(set(harness_map) - {r["connection"] for r in review["harness_review"]}, key=_natural)
    if unknown:
        raise ValueError(f"harness_map: {', '.join(unknown)} is no harness connection of the schematic")
    # The schematic's own link says more than part numbers: review against it
    guesses = {r["connection"]: (r["matched_project"], r["matched_by"]) for r in review["harness_review"]}
    harnesses = {c["name"] for c in review["child_projects"] if c["kind"] == "harness"}
    links = {r["connection"]: name for r in review["harness_review"]
             if (name := _linked_name(r, harnesses)) in harnesses and r["connection"] not in harness_map}
    if any(guesses[where][0] != name for where, name in links.items()):
        review = review_multiboard(path, harness_map={**harness_map, **links}, dblib_path=dblib_path,
                                   include_pins=False)
    db = load_dblib(review["library"]) if review["library"] else None
    bom = _Bom(db, fields)
    schematic = Path(review["file_path"])
    if db is None:
        bom.issue("warning", "library_not_found", schematic.name,
                  "no CSV-backed database library (.DbLib) could be read: descriptions and manufacturers "
                  "are only what the drawings carry, and component types are not known")
    children, folders = [], [schematic.parent]
    if review["project"] is None:
        bom.issue("warning", "no_multiboard_project", schematic.name,
                  "no .PrjMbd lists this schematic: its harness projects are not known")
    else:
        project = Path(review["project"])
        folders.append(project.parent)
        seen: set[str] = set()
        for child in review["child_projects"]:
            if _path_key(child["path"]) not in seen:
                seen.add(_path_key(child["path"]))
                children.append(child)
        for doc in parse_prjmbd(project)["documents"]:
            suffix = Path(doc).suffix.lower()
            if suffix.startswith(".prj") and _path_key(project.parent / doc) not in seen:
                bom.issue("warning", "other_child_project", Path(doc).name,
                          "a child project of a kind this BOM does not know")
            elif suffix == ".mbsdoc" and _path_key(project.parent / doc) != _path_key(schematic):
                bom.issue("warning", "schematic_not_read", Path(doc).name,
                          f"the project has another multi-board schematic; only {schematic.name} was read")
    # entry_map is an argument of the review, not of this BOM
    bom.issues += [{**i, "detail": i["detail"].removesuffix("; pass entry_map")}
                   for i in review["issues"] if i["type"] in REVIEW_ISSUES]
    given = _given_quantities(project_quantities or {}, children)

    modules = [b for b in review["blocks"] if b["kind"] == "module" and b["source"]]
    devices = [b for b in review["blocks"] if not (b["kind"] == "module" and b["source"])]
    device_map = device_map or {}
    known = {b["designator"] for b in review["blocks"]}
    unknown = [n for n in device_map if n not in known]
    if unknown:
        raise ValueError(f"device_map: {', '.join(unknown)} is no block of the schematic")
    maps = [{n: v for n, v in device_map.items() if n in {b["designator"] for b in part}}
            for part in (modules, devices)]
    lines = (_harness_lines(review, guesses, children, given, bom, include_parts)
             + _module_lines(modules, children, folders, maps[0], given, bom)
             + _device_lines(devices, maps[1], bom)
             + _other_connections(review["connections"], bom))
    order = ("harness", "cable", "pcb", "multiboard", "device")
    lines.sort(key=lambda x: (order.index(x["kind"]), x["name"] is None if x["kind"] == "harness" else False,
                              _natural((x.get("designators") or x.get("connections") or [""])[0]
                                       if x["kind"] == "device" or x["name"] is None else x["name"]),
                              _natural(x.get("project_path")), _natural(x["part_number"])))
    lines = [{"line": n, **x} for n, x in enumerate(lines, 1)]
    bom.close()
    ranks = ("error", "warning", "info")
    bom.issues.sort(key=lambda i: (ranks.index(i["severity"]), i["type"], _natural(i["where"]), i["detail"]))
    severities = Counter(i["severity"] for i in bom.issues)
    return {
        "file_path": review["file_path"],
        "project": review["project"],
        "library": review["library"],
        "library_columns": {k: sorted(v) for k, v in sorted(bom.columns.items())},
        "summary": {
            "lines": len(lines),
            "lines_by_kind": {k: n for k in order if (n := sum(x["kind"] == k for x in lines))},
            "without_part_number": sum(not x["part_number"] for x in lines),
            "quantity_unknown": sum(x["quantity"] is None for x in lines),
            "errors": severities["error"],
            "warnings": severities["warning"],
            "infos": severities["info"],
        },
        "lines": lines,
        "issues": bom.issues,
    }


# --- CSV ------------------------------------------------------------------


def _source_paths(bom: dict[str, Any]) -> set[str]:
    """The files the BOM came from, whether or not they exist."""
    paths = [Path(p) for p in (bom["file_path"], bom["project"], bom["library"]) if p]
    projects = [Path(x["project_path"]) for x in bom["lines"] if x.get("project_path")]
    for project in [*projects, *([Path(bom["project"])] if bom["project"] else [])]:
        paths.append(project)
        if project.exists():
            paths += [project.parent / d["path"].replace("\\", "/") for d in parse_prjhar(project)["documents"]]
    return {_path_key(p) for p in paths}


def check_csv_path(text: str, overwrite: bool, sources: set[str] = frozenset()) -> Path:
    """The path to write the CSV to; ValueError when it must not be written."""
    path = Path(text)
    if not path.is_absolute() or path.suffix.lower() != ".csv":
        raise ValueError(f"csv_path must be a full path ending in .csv: {text!r}")
    if not path.parent.is_dir():
        raise ValueError(f"the folder {path.parent} does not exist")
    if _path_key(path) in sources:
        raise ValueError(f"{path} is a source file of the project")
    if path.exists():
        if not overwrite:
            raise ValueError(f"{path} exists; pass overwrite=True to replace it")
        # Never a library table or any other CSV
        with open(path, "rb") as f:
            start = f.read(4096)
        if start.decode("utf-8-sig", errors="replace").split("\r\n", 1)[0] != ",".join(CSV_COLUMNS):
            raise ValueError(f"{path} is no kit BOM written by this tool: not overwritten")
    return path


def _csv_rows(bom: dict[str, Any]) -> list[list[Any]]:
    rows = []
    for x in bom["lines"]:
        places = x.get("designators") or x.get("connections") or []
        known = {None: "", True: "yes", False: "no"}[x.get("in_library")]
        rows.append([1, x["kind"], x["part_number"], x.get("revision"), x.get("title") or x["name"],
                     x.get("description"), x.get("manufacturer"), x.get("manufacturer_part_number"),
                     x["quantity"], None, None, None, ", ".join(places), known,
                     "; ".join(dict.fromkeys(x.get("notes", [])))])
        for p in x.get("parts", []):
            notes = [p["quantity_reason"]] if p.get("quantity_reason") else []
            notes += [f"no length for {d}: {why}" for d, why in p.get("length_missing", {}).items()]
            known = {None: "", True: "yes", False: "no"}[p["in_library"]]
            rows.append([2, " / ".join(p["roles"]), p["part_number"], None, None, p["description"],
                         p["manufacturer"], p["manufacturer_part_number"], p["quantity_total"],
                         p["quantity_per_harness"], p.get("length_mm_per_harness"),
                         p.get("length_mm_total"), ", ".join(p["designators"]), known, "; ".join(notes)])
    return rows


def csv_text(bom: dict[str, Any]) -> tuple[str, int]:
    """(the CSV, cells that got an apostrophe). A text cell that a spreadsheet
    would run as a formula (= + - @, or a tab / line break first) starts with an
    apostrophe instead, which shows it as text; a lone + or - is no formula."""
    escaped = 0

    def cell(value: Any) -> Any:
        nonlocal escaped
        if isinstance(value, str) and value.strip(" ") not in ("+", "-") and (
                value[:1] in ("\t", "\r", "\n") or value.lstrip()[:1] in ("=", "+", "-", "@")):
            escaped += 1
            return "'" + value
        return "" if value is None else value

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    writer.writerows([cell(v) for v in row] for row in _csv_rows(bom))
    return out.getvalue(), escaped


def write_csv(bom: dict[str, Any], text: str, overwrite: bool = False) -> dict[str, Any]:
    """Write the BOM to a CSV (UTF-8 with BOM, so that Excel reads it as UTF-8)."""
    path = check_csv_path(text, overwrite, _source_paths(bom))
    content, escaped = csv_text(bom)
    data = content.encode("utf-8-sig")
    # Beside the target and then renamed: a failure leaves what was there
    handle, temporary = tempfile.mkstemp(".tmp", path.stem, path.parent)
    try:
        with open(handle, "wb") as f:
            f.write(data)
        if overwrite:
            os.replace(temporary, path)
        else:  # Windows refuses it when the file has appeared since the check
            os.rename(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
    return {"path": str(path), "rows": len(_csv_rows(bom)), "escaped_cells": escaped}
