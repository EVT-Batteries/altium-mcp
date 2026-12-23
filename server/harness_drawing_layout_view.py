"""Callouts on a layout view of a Draftsman drawing.

What Altium 26.12 does (decompiled LayoutDrawingViewRenderer,
CalloutDrawingItemRenderer, SnapAnchorService):

- The view draws the picture of the layout drawing stored in the file
  (LayoutDrawingData, renewed by Import Changes), in units of 1/96 inch from the
  sheet's top left corner, y down. With AutoSize the view shows the extent of
  what is drawn, else the whole sheet.
- A callout stores the point it snaps to in that picture, with the name of the
  object: it follows the view when that moves or is rescaled. Snap points are
  the connection points, the ends and middles of the lines and outlines of an
  object, and the corners and edge middles of the visible part of its picture.
- An object goes by its designator when it has a BOM row (connectors,
  coverings), else by its unique id (bundles, connection points, pictures).
- After Import Changes Altium looks the object up again and takes its snap point
  nearest to the old one. When the object is gone it deletes the callout, so a
  point that is no snap point of an object must not be stored under its name.
- A free point (item "ContentPoint") is always found and stays where it is on
  the layout sheet, whatever moves there.
- The BOM line number is looked up by the object's name, together with those of
  its associated parts and, on a picture or line (PhysicalModel), of its cavity
  parts. On a connection point only the associated parts have one.
"""

from __future__ import annotations

import base64
import io
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import harness_drawing as hd
from harness_drawing import (
    UNITS_PER_MM,
    DrawingEditError,
    DrawingItem,
    HarnessDrawing,
    _child_text,
    _children,
    _float,
    _local,
    _mm,
    _parse_fragment,
    _view_scale,
)
from harness_drawing_fields import members
from harness_drawing_info import bom_table_rows, sections, view_summary

VIEW = "LayoutDrawingViewData"
FREE_POINT = "ContentPoint"
COMPONENT_REFERENCE, PHYSICAL_MODEL = 10, 11  # DrawingSnapDesignation
_WRAPPERS = ("DocumentMainGroup", "DocumentItemsGroup")
# snap items that belong to the sheet, not to an object: Altium always finds the
# first two (BindSnapAnchor), the others name what lies in no object's group
_SHEET_ITEMS = (FREE_POINT, "ContentArc", "Harness:", *_WRAPPERS)
_NUMBER = r"([-+.\deE]+)"
_POINT = re.compile(rf"<PointData><X>{_NUMBER}</X><Y>{_NUMBER}</Y></PointData>")
_LOCATION = re.compile(rf"<Location><X>{_NUMBER}</X><Y>{_NUMBER}</Y></Location>")
_BOX = re.compile(
    rf"<(?:Dest|Rect)><Height>{_NUMBER}</Height><Width>{_NUMBER}</Width>"
    rf"<X>{_NUMBER}</X><Y>{_NUMBER}</Y></(?:Dest|Rect)>"
)
_NAME = re.compile(r"<Designator>([^<]*)</Designator>")
_KIND = re.compile(r'type="GeometryOperation(\w+)Data"')
_SAME_POINT = 0.01  # page units


@dataclass(frozen=True)
class Snap:
    x: float
    y: float
    designation: int
    middle: bool = True


@dataclass
class Target:
    """An object of the picture and what a callout can snap to on it."""

    name: str
    kind: str  # "connection_point" | "object"
    snaps: list[Snap] = field(default_factory=list)
    images: list[tuple[tuple[float, float, float, float], str]] = field(default_factory=list)
    extent: list[tuple[float, float]] = field(default_factory=list)  # of all it draws but texts

    def points(self) -> list[Snap]:
        while self.images:
            box, bitmap = self.images.pop()
            self.snaps += _outline(_visible(box, bitmap), PHYSICAL_MODEL)
        return self.snaps

    def has_snap(self, x: float, y: float) -> bool:
        return any(_close((s.x, s.y), (x, y)) for s in self.points())

    def looks_like(self, other: Target) -> bool:
        """Drawn at the same place in the same way: Altium's snap points are the
        same too, also those of arcs and rounded rectangles, which are not read."""
        mine, its = ([*t.extent, *((s.x, s.y) for s in t.points())] for t in (self, other))
        return len(mine) == len(its) and all(map(_close, mine, its))


def _close(a: tuple[float, float], b: tuple[float, float]) -> bool:
    return abs(a[0] - b[0]) <= _SAME_POINT and abs(a[1] - b[1]) <= _SAME_POINT


@dataclass
class Picture:
    sheet: tuple[float, float, float, float]  # x, y, width, height
    drawn: tuple[float, float, float, float] | None
    targets: dict[str, Target]
    parts: dict[str, tuple[list[str], list[str]]]  # name: associated, cavity part ids
    sheet_items: frozenset[str]  # names of snap items that belong to no object


def _visible(box: tuple[float, float, float, float], bitmap: str) -> tuple[float, float, float, float]:
    """The part of a picture's box its opaque pixels fill, as Altium takes it."""
    from PIL import Image

    x, y, w, h = box
    try:
        with Image.open(io.BytesIO(base64.b64decode(bitmap))) as image:
            size = image.size
            found = image.convert("RGBA").getchannel("A").getbbox()
    except (OSError, ValueError):
        return box
    if not found:
        return box
    sx, sy = w / size[0], h / size[1]
    left, top, right, bottom = found
    return x + left * sx, y + top * sy, (right - 1 - left) * sx, (bottom - 1 - top) * sy


def _outline(box: tuple[float, float, float, float], designation: int) -> list[Snap]:
    x, y, w, h = box
    corners = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    return _segments([*corners, corners[0]], designation)


def _segments(points: list[tuple[float, float]], designation: int) -> list[Snap]:
    """Middles and ends of the segments through the points."""
    out = []
    for (x1, y1), (x2, y2) in zip(points, points[1:], strict=False):
        out.append(Snap((x1 + x2) / 2, (y1 + y2) / 2, designation))
        out += [Snap(x1, y1, designation, False), Snap(x2, y2, designation, False)]
    return out


def _points(text: str) -> list[tuple[float, float]]:
    return [(float(x), float(y)) for x, y in _POINT.findall(text)]


def _read_operation(kind: str, text: str, target: Target | None, extent: list[tuple[float, float]]) -> None:
    """Add what one drawing operation gives: its extent, and snaps to the target."""
    designation = int(re.search(r"<SnapDesignation>(\d+)<", text).group(1)) if "<SnapDesignation>" in text else 0
    if kind == "Line":
        points = _points(text)
        extent += points
        if target:
            target.snaps += _segments(points, designation)
    elif kind == "Polygons":
        extent += _points(text)
        filled = "<FillPattern>" in text and "<PenId>-1<" in text
        for outline in re.findall(r"<ArrayOfPointData>(.*?)</ArrayOfPointData>", text, re.DOTALL):
            points = _points(outline)
            if target and len(points) > 2 and not filled:
                target.snaps += _segments(points, 0)
    elif kind == "String":
        found = _LOCATION.search(text)
        if found:  # its size is not stored; its place has been enough so far
            extent.append((float(found.group(1)), float(found.group(2))))
    else:  # an image, rounded rectangle or arc
        found = _BOX.search(text)
        if not found:
            return
        h, w, x, y = (float(v) for v in found.groups())
        extent += [(x, y), (x + w, y + h)]
        bitmap = re.search(r"<Bitmap>([^<]*)</Bitmap>", text)
        if target and bitmap:
            target.images.append(((x, y, w, h), bitmap.group(1)))


def _read_geometry(fragment: str) -> tuple[dict[str, Target], list[tuple[float, float]], frozenset[str]]:
    """(objects, extent points, names of snap items that belong to the sheet)."""
    sheet_items = set(_SHEET_ITEMS)
    targets: dict[str, Target] = {}
    extent: list[tuple[float, float]] = []
    names: list[str] = []
    for _, start, end in members(fragment):
        text = fragment[start:end]
        kind = _KIND.search(text, 0, 200)
        kind = kind.group(1) if kind else ""
        if kind == "BeginGroup":
            name = _NAME.search(text)
            name = _parse_fragment(name.group(0)).text or "" if name else ""
            if name == "DocumentItemsGroup":
                sheet_items.update(n for n in names if n)  # the sheet's own groups around it
                names = ["" for _ in names]
            names.append("" if name in _WRAPPERS else name)
        elif kind == "EndGroup":
            if names:
                names.pop()
        elif kind and not kind.endswith("Clip"):
            owner = next((n for n in reversed(names) if n), "")
            target = targets.setdefault(owner, Target(owner, "object")) if owner else None
            drawn: list[tuple[float, float]] = []
            _read_operation(kind, text, target, drawn)
            extent += drawn
            if target and kind != "String":
                target.extent += drawn
    for name in sheet_items:
        targets.pop(name, None)
    return targets, extent, frozenset(sheet_items)


def _part_ids(element: ET.Element, *path: str) -> list[str]:
    return [c.text for c in _children(element, *path) if c.text]


@lru_cache(maxsize=2)
def _read_picture(xml: str) -> Picture:
    parts = {name: xml[start:end] for name, start, end in members(xml)}
    bounds = _parse_fragment(parts["Bounds"])
    sheet = tuple(_float(_child_text(bounds, k)) or 0.0 for k in ("X", "Y", "Width", "Height"))
    targets, extent, sheet_items = _read_geometry(parts.get("GeometryOperations", "<GeometryOperations/>"))
    held: dict[str, tuple[list[str], list[str]]] = {}
    for component in _parse_fragment(parts.get("Components", "<Components/>")):
        cavities = [_child_text(c, "PartId") or "" for c in _children(component, "CavityParts")]
        held[_child_text(component, "Designator") or ""] = _part_ids(component, "AssociatedParts"), cavities
    for point in _parse_fragment(parts.get("ConnectionPoints", "<ConnectionPoints/>")):
        name = _child_text(point, "Id") or ""
        x, y = (_float(_child_text(point, "Location", k)) for k in ("X", "Y"))
        if name and x is not None and y is not None:
            mark = targets[name].extent if name in targets else []
            targets[name] = Target(
                name, "connection_point", [Snap(x, y, COMPONENT_REFERENCE)], extent=mark
            )
            held.setdefault(name, (_part_ids(point, "AssociatedParts"), []))
    drawn = None
    if extent:
        xs, ys = zip(*extent, strict=True)
        drawn = min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
    return Picture(sheet, drawn, targets, held, sheet_items)


def picture(doc: HarnessDrawing) -> Picture | None:
    """The layout picture the drawing stores, None without one it can read."""
    span = sections(doc.xml).get("LayoutDrawingData")
    if span is None:
        return None
    try:
        return _read_picture(doc.xml[span[0] : span[1]])
    except (KeyError, ValueError, ET.ParseError):
        return None


# --- the view on its page ---------------------------------------------------


def _turn(x: float, y: float, degrees: int) -> tuple[float, float]:
    """A direction turned counter-clockwise by a multiple of 90 degrees (y up)."""
    for _ in range(degrees // 90 % 4):
        x, y = -y, x
    return x, y


def _rotation(view: DrawingItem) -> int:
    return int(view_summary(view.element, view.type).get("rotation") or 0)


def page_point(view: DrawingItem, stored: Picture, x: float, y: float) -> tuple[float, float] | None:
    """Where a point of the picture lies on the sheet (page units, y up)."""
    box = view.box()
    if box is None:
        return None
    shown = stored.drawn if _child_text(view.element, "AutoSize") == "true" else None
    left, top, width, height = shown or stored.sheet
    scale = _view_scale(view.element)
    px, py = box[0] + (x - left) * scale, box[1] + (top + height - y) * scale
    cx, cy = box[0] + width * scale / 2, box[1] + height * scale / 2
    dx, dy = _turn(px - cx, py - cy, _rotation(view))
    return cx + dx, cy + dy


def page_points(doc: HarnessDrawing) -> Callable[[DrawingItem, float, float], tuple[float, float] | None]:
    """page_point for doc's picture, which is read when first needed."""
    read: list[Picture | None] = []

    def point(view: DrawingItem, x: float, y: float) -> tuple[float, float] | None:
        if not read:
            read.append(picture(doc))
        return page_point(view, read[0], x, y) if read[0] else None

    return point


# --- targets ----------------------------------------------------------------


def _layout_names(doc: HarnessDrawing, view: DrawingItem) -> dict[str, list[str]]:
    """{unique id: designators} from the layout drawing the view shows, empty
    when it cannot be read."""
    path = Path(_child_text(view.element, "BoardSourceName") or "")
    if not path.is_absolute():
        path = doc.path.parent / path
    if not path.is_file():
        return {}
    try:
        layout = hd.read_layout(path)
    except (OSError, ValueError, KeyError, IndexError):
        return {}
    out: dict[str, list[str]] = {}
    for objects in layout.values():
        for o in objects if isinstance(objects, list) else []:
            if isinstance(o, dict) and o.get("unique_id") and o.get("designator"):
                out.setdefault(str(o["unique_id"]), []).append(str(o["designator"]))
    return out


def _find_target(doc: HarnessDrawing, view: DrawingItem, stored: Picture, name: str) -> tuple[Target, str]:
    """(the object, its designator when the name was one of the layout file)."""
    if name in stored.targets:
        return stored.targets[name], ""
    names = _layout_names(doc, view)
    ids = [uid for uid, own in names.items() if name in own]
    if len(ids) > 1:
        raise DrawingEditError(f"the layout has {len(ids)} objects named {name} ({', '.join(ids)}): give the unique id")
    if ids and ids[0] in stored.targets:
        return stored.targets[ids[0]], name
    if ids:
        raise DrawingEditError(
            f"{name} is not in the layout picture the drawing stores: import_harness_changes first"
        )
    raise DrawingEditError(
        f"the layout picture has no object {name}"
        + ("" if names else " (the layout file could not be read: give the unique id, or the designator "
           "of a connector or covering)")
    )


def _layout_point(stored: Picture, point: object) -> tuple[float, float]:
    """point_mm (on the layout sheet from its bottom left corner, y up) in the picture."""
    try:
        if not isinstance(point, (list, tuple)):
            raise TypeError
        x, y = (float(v) * UNITS_PER_MM for v in point)
    except (TypeError, ValueError):
        raise DrawingEditError(
            "point_mm is [x, y] on the layout sheet, mm from its bottom left corner"
        ) from None
    left, top, width, height = stored.sheet
    if not (0 <= x <= width and 0 <= y <= height):
        raise DrawingEditError(f"point_mm is outside the layout sheet ({_mm(width)} x {_mm(height)} mm)")
    return left + x, top + height - y


def _choose(target: Target, view: DrawingItem, stored: Picture, op: dict, leader: tuple[float, float]) -> Snap:
    snaps = target.points()
    if not snaps:
        raise DrawingEditError(
            f"{target.name} has no line, outline or picture in the layout picture to snap to; "
            "give point_mm without a target"
        )
    if op.get("point_mm") is not None:
        if target.kind == "connection_point":
            raise DrawingEditError(f"{target.name} is one point: leave point_mm out")
        x, y = _layout_point(stored, op["point_mm"])
        return min(snaps, key=lambda s: (s.x - x) ** 2 + (s.y - y) ** 2)
    # the middle that faces the text
    dx, dy = _turn(*leader, -_rotation(view))
    return max((s for s in snaps if s.middle), key=lambda s: s.x * dx - s.y * dy)


# --- the callout ------------------------------------------------------------


def _bom_components(doc: HarnessDrawing) -> list[tuple[str, str]] | None:
    """(id, designator) of the components in the BOM rows callouts read."""
    first = next((i for i in doc.items() if i.type == "BillOfMaterialsView"), None)
    rows = bom_table_rows(doc.xml, first.element if first else None)
    if rows is None:
        return None
    return [
        (_child_text(c, "Id") or "", _child_text(c, "Designator") or "")
        for row in rows for c in _children(row, "Components")
    ]


def _source_designator(
    doc: HarnessDrawing, op: dict, stored: Picture, target: Target | None, snap: Snap
) -> tuple[str, list[str]]:
    """(designator whose BOM row the sources read, notes); refuses the sources
    that print nothing on this target."""
    given = op.get("sources")
    given = [s for s in given if isinstance(s, dict)] if isinstance(given, list) else []
    if any("point_mm" in s for s in given):
        raise DrawingEditError("a callout on a layout view has one point for all its sources")
    kinds = {str(s.get("type")).strip().lower() for s in given}
    if not kinds & {"bom_item", "component_parameter"}:
        return "", []
    if target is None:
        raise DrawingEditError("a free point has no BOM row: give the target the callout is about")
    rows = _bom_components(doc)
    associated, cavities = stored.parts.get(target.name, ([], []))
    by_name = {name: name for _, name in rows or []}
    by_id = {ident: name for ident, name in rows or [] if ident}
    with_it = [name for part in associated if (name := by_name.get(part) or by_id.get(part))]
    if target.kind == "connection_point":
        if "component_parameter" in kinds:
            raise DrawingEditError("a connection point has no parameters: Altium prints [N/A]")
        if not with_it:
            raise DrawingEditError(
                f"connection point {target.name} has no associated part in the BOM the callouts read: "
                "it would print [N/A]"
            )
        more, designator = with_it[1:], with_it[0]
    else:
        if snap.designation == PHYSICAL_MODEL:
            with_it += [by_id[part] for part in cavities if part in by_id]
        more, designator = with_it, target.name
    border = str(op.get("border", "underline")).strip().lower()
    if more and "bom_item" in kinds and border in ("underline", "none"):
        return designator, [
            f"Altium prints {len(more)} more line numbers beside it (associated and cavity parts); a "
            "circle or box border shows the first only"
        ]
    return designator, []


def layout_callout(
    doc: HarnessDrawing, view: DrawingItem, op: dict, leader: tuple[float, float]
) -> tuple[list[dict], list[str], list[str], tuple[float, float], dict]:
    """What add_callout needs on a layout view: (sources, notes, one anchor per
    source, the point on the page, what the result says of the target)."""
    from harness_drawing_notes import callout_sources

    stored = picture(doc)
    if stored is None:
        raise DrawingEditError("the drawing stores no layout picture that can be read: import_harness_changes first")
    name = str(op.get("target") or "").strip()
    out: dict = {}
    notes: list[str] = []
    target = None
    if name:
        target, designator = _find_target(doc, view, stored, name)
        snap = _choose(target, view, stored, op, leader)
        out = {"target": target.name, "target_kind": target.kind}
        if designator:
            out["designator"] = designator
    elif op.get("point_mm") is None:
        raise DrawingEditError(
            "give target (a connector's or covering's designator, or an object's unique id) or point_mm "
            "on the layout sheet"
        )
    else:
        snap = Snap(*_layout_point(stored, op["point_mm"]), 0)
        out = {"target": FREE_POINT, "target_kind": "point"}
        notes.append("a free point stays where it is on the layout sheet: it does not follow an object")
    row_of, more = _source_designator(doc, op, stored, target, snap)
    shown, said = callout_sources(doc, {**op, "point_mm": None}, row_of)
    place = page_point(view, stored, snap.x, snap.y)
    if place is None:
        raise DrawingEditError(f"item {view.id} ({view.type}) has no position")
    anchor = hd._callout_anchor(view.id, out["target"], *place, snap.x, snap.y, snap.designation)
    return shown, [*notes, *more, *said], [anchor] * len(shown), place, out


# --- existing callouts ------------------------------------------------------


def _anchors(item: DrawingItem) -> list[ET.Element]:
    e = item.element
    return _children(e, "TargetAnchors", "Anchors") or [c for c in e if _local(c.tag) == "TargetAnchor"]


def _anchor_point(anchor: ET.Element) -> tuple[str, float, float] | None:
    x, y = (_float(_child_text(anchor, "Snap", "Points", "PointData", k)) for k in ("X", "Y"))
    name = _child_text(anchor, "Snap", "ItemId")
    return None if name is None or x is None or y is None else (name, x, y)


def check_same_target(
    doc: HarnessDrawing, source_doc: HarnessDrawing, item: DrawingItem, view_id: str
) -> None:
    """A callout copied from another drawing must find its point in this one's
    picture: a snap point there, or any point of an object that looks the same."""
    if item.type != "Callout":
        return
    stored, source = picture(doc), picture(source_doc)
    if stored is None or source is None:
        return
    for anchor in _anchors(item):
        found = _anchor_point(anchor)
        if _child_text(anchor, "SnapTargetItemId") != view_id or not found:
            continue
        name, x, y = found
        if name in source.sheet_items:
            continue
        if name not in stored.targets:
            raise DrawingEditError(
                f"item {item.id} points at {name}, which the layout picture of this drawing does not have"
            )
        here, there = stored.targets[name], source.targets.get(name)
        if not here.has_snap(x, y) and not (there and here.looks_like(there)):
            raise DrawingEditError(
                f"item {item.id} points at {name}, which sits elsewhere or looks different in this "
                "drawing's layout picture: add_callout makes a new callout"
            )


def review_callouts(doc: HarnessDrawing, items: list[DrawingItem], out_pages: list[dict]) -> list[dict]:
    """Say in the page summaries what each callout on a layout view points at;
    the issues of those whose object is gone."""
    views = {i.id: i for i in items if i.type == VIEW}
    stored = picture(doc) if views and any(i.type == "Callout" for i in items) else None
    if stored is None:
        return []
    summaries = {s["id"]: s for page in out_pages for s in page["items"]}
    names: dict[str, dict[str, list[str]]] = {}
    issues = []
    for item in items:
        if item.type != "Callout":
            continue
        for n, anchor in enumerate(_anchors(item)):
            view = views.get(_child_text(anchor, "SnapTargetItemId") or "")
            found = _anchor_point(anchor)
            if view is None or found is None:
                continue
            name, x, y = found
            target = stored.targets.get(name)
            left, top, _, height = stored.sheet
            said: dict = {
                "target_kind": "point" if name in stored.sheet_items else target.kind if target else "missing",
                "point_mm": [_mm(x - left), _mm(top + height - y)],
            }
            if view.id not in names:
                names[view.id] = _layout_names(doc, view)
            own = names[view.id].get(name)
            if own:
                said["designator"] = own[0]
            if item.id in summaries:
                summaries[item.id]["targets"][n].update(said)
            if said["target_kind"] == "missing":
                issues.append(
                    {
                        "kind": "callout_target_missing", "page": item.page, "item": item.id,
                        "target": name, "layout_view": view.id,
                        "detail": "the layout picture has no such object any more: Altium deletes the "
                        "callout at the next Import Changes; delete it or make a new one with add_callout",
                    }
                )
    return issues
