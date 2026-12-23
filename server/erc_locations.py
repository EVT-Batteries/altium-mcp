"""Where a violation of Altium's ERC is.

For each object of a violation Altium gives the sheet, the kind and the name
(a wire's designator, a pin's number), but no coordinates in a harness project.
locate() takes those from the saved sheet: by the object's UniqueID, or, only
when Altium gave none, by its name among the objects of that kind. An id that is
not in the file is an object not saved yet: another one of the same name would
be the wrong place. When nothing settles it, the entry says so.

The bridge command get_erc_violations returns the objects (P10ViolationObjects
in AltiumScript/other_utils.pas).

Tests: tests/test_erc_locations.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from harness_layout import parse_ldrdoc
from harness_parser import object_boxes, parse_prjhar, parse_wirdoc

# Altium's name of an object kind -> the types of _sheet_objects. A wire and a
# bundle are both a Net to it, an intended connection too (IsLogicalSignal)
KINDS = {
    "Net": ("wire", "bundle"),
    "Component": ("connector",),
    "Part": ("connector",),
    "Pin": ("pin",),
    "Splice": ("splice",),
    "Tap": ("splice",),
    "No Connect": ("no_connect",),
    "Cable": ("cable",),
    "Twist": ("twist",),
    "Shield": ("shield",),
    "Connection Point": ("connection_point",),
    "Covering": ("covering",),
    "Layout Label": ("layout_label",),
}
MAX_CANDIDATES = 5


def _mils(points: list[float]) -> list[int]:
    """The box around x, y, x, y, ... (DXP units), in mils."""
    xs, ys = points[0::2], points[1::2]
    return [round(v * 10) for v in (min(xs), min(ys), max(xs), max(ys))]


def _wiring_objects(path: Path) -> list[dict[str, Any]]:
    parsed = parse_wirdoc(path)
    objects = object_boxes(parsed)
    pins = {}
    for connector in parsed["connectors"]:
        for pin in connector["pins"]:
            end, body = pin["hot_end"], pin["location"]
            pins[pin["unique_id"]] = {
                "type": "pin",
                "name": pin["designator"],
                "shown": f"{connector['designator']}.{pin['designator']}",
                "unique_id": pin["unique_id"],
                "bbox": _mils([end["x"], end["y"], body["x"], body["y"]]),
            }
    drawn = {o["unique_id"]: o for o in objects} | pins
    for signal in parsed["logical_signals"]:
        ends = []
        for n in ("end1", "end2"):
            box = drawn.get(signal[f"{n}_uid"], {}).get("bbox")
            ends.append({"object": signal[n], **({"area_mils": box} if box else {})})
        objects.append({"type": "logical_signal", "name": signal["name"],
                        "unique_id": signal["unique_id"], "ends": ends})
    return [*objects, *pins.values()]


def _layout_objects(path: Path) -> list[dict[str, Any]]:
    """The objects of a layout drawing. Wires, splices, cables, ... have no
    place of their own there, so they come without a box."""
    parsed = parse_ldrdoc(path)
    objects = []
    for key, kind in (("connectors", "connector"), ("bundles", "bundle"),
                      ("connection_points", "connection_point"), ("coverings", "covering"),
                      ("layout_labels", "layout_label"), ("wires", "wire"), ("splices", "splice"),
                      ("no_connects", "no_connect"), ("cables", "cable"), ("twists", "twist"),
                      ("shields", "shield")):
        for item in parsed.get(key, []):
            points = item.get("points") or []
            if not points and item.get("location"):
                points = [item["location"]["x"], item["location"]["y"]]
            objects.append({"type": kind, "name": item.get("designator", ""),
                            "unique_id": item.get("unique_id", ""),
                            **({"bbox": _mils(points)} if points else {})})
    return objects


def _sheets(project: Path) -> dict[str, list[Path]]:
    """The harness sheets of a project by file name in lower case."""
    found: dict[str, list[Path]] = {}
    for document in parse_prjhar(project)["documents"]:
        path = project.parent / document["path"]
        if path.suffix.lower() in (".wirdoc", ".ldrdoc"):
            found.setdefault(path.name.lower(), []).append(path)
    return found


class _Reader:
    """The objects of the project's sheets, each sheet read once."""

    def __init__(self, project: Path) -> None:
        self.objects: dict[str, list[dict[str, Any]] | str] = {}
        try:
            self.sheets = _sheets(project)
        except Exception as e:  # noqa: BLE001 - the violation itself still counts
            self.sheets = {}
            self.problem = f"the project file could not be read: {e}"
        else:
            self.problem = "the sheet was not found in the project"

    def read(self, sheet: str) -> list[dict[str, Any]] | str:
        """The objects of a sheet, or why there are none."""
        name = sheet.lower()
        if name not in self.objects:
            paths = self.sheets.get(name, [])
            if len(paths) != 1:
                self.objects[name] = (
                    self.problem if not paths else "the project has several sheets of this name")
            else:
                read = _wiring_objects if name.endswith(".wirdoc") else _layout_objects
                try:
                    self.objects[name] = read(paths[0])
                except Exception as e:  # noqa: BLE001 - as above
                    self.objects[name] = f"the saved sheet could not be read: {e}"
        return self.objects[name]


def _place(found: dict[str, Any]) -> dict[str, Any]:
    return {"kind": found["type"], "object": found.get("shown") or found["name"],
            **({"area_mils": found["bbox"]} if "bbox" in found else {}),
            **({"ends": found["ends"]} if "ends" in found else {})}


def _locate(related: dict[str, Any], reader: _Reader | None, unsaved: set[str]) -> dict[str, Any]:
    probe = dict(part.split("=", 1) for part in str(related.get("probe") or "").split("|")
                 if "=" in part)
    name = probe.get("PrimaryId", "")
    kind = related.get("kind") or ""
    sheet = related.get("sheet") or ""
    out: dict[str, Any] = {"sheet": sheet, "kind": kind, "object": name}
    if reader is None:
        return out
    objects = reader.read(sheet)
    if isinstance(objects, str):
        return {**out, "note": f"no position: {objects}"}
    # Altium's handle is "<document id>\<UniqueID>"
    uid = str(related.get("handle") or "").rsplit("\\", 1)[-1]
    matches = [o for o in objects if uid and o["unique_id"] == uid]
    if not uid and not name:
        return {**out, "note": "no position: Altium gives no name for the object"}
    if not uid:
        kinds = ("logical_signal",) if probe.get("IsLogicalSignal") == "True" else KINDS.get(kind, ())
        matches = [o for o in objects if o["type"] in kinds and o["name"] == name]
    if not matches:
        return {**out, "note": "no position: not on the saved sheet"}
    if len(matches) > 1:
        places = sorted((_place(m) for m in matches), key=lambda p: p["object"])
        return {**out, "note": f"no position: {len(matches)} objects of the saved sheet fit",
                "candidates": places[:MAX_CANDIDATES]}
    out.update(_place(matches[0]))
    if "area_mils" not in out and "ends" not in out:
        out["note"] = "no position: a layout drawing does not draw it as an object of its own"
    elif sheet.lower() in unsaved:
        out["note"] = "position from the saved file; the sheet has unsaved changes in Altium"
    return out


def locate(violations: list[dict[str, Any]] | None, project: str | Path,
           unsaved: list[str] | None = None) -> None:
    """Replace the bridge's "objects" of each violation by "where": [{sheet,
    kind, object, area_mils [x1, y1, x2, y2] or a note why there is none}].
    A board project's sheets are not read: sheet and name only. unsaved: full
    paths of the sheets with unsaved changes in Altium."""
    project = Path(project)
    reader = _Reader(project) if project.suffix.lower() == ".prjhar" else None
    names = {Path(path).name.lower() for path in unsaved or []}
    for violation in violations or []:
        related = violation.pop("objects", None)
        total = violation.pop("object_count", 0)
        if not related:
            continue
        violation["where"] = [_locate(item, reader, names) for item in related]
        if total > len(related):
            violation["object_count"] = total
