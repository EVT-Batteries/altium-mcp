"""Reader for Altium Harness Layout Drawings (.LdrDoc).

A layout drawing is Altium's synchronised copy of a wiring diagram plus the
physical layout: connection points, bundles between them, coverings on the
bundles and layout labels. Wires have no geometry here; Altium routes each
wire through the bundles between the connection points of its two ends
(harness_routing: a port of its bundle content collector) and derives the
wire lengths from the bundle lengths.

Record types (Altium 26.7 to 26.12, FileHeader stream; API ObjectId in brackets):
  106 connector (81), 113 pin (88), 109 layout label (84),
  110 connection point (85), 111 bundle (86), 115 wire, 116 splice,
  120 no-connect, 121 shield, 122 twist, 124 cable, 128 covering (104).
  Altium 26.12 adds records
  that are not read here: 139-144 cavity library objects, 145 / 146 bundle
  segment view and its items, 147 connection table, 149-152 dynamic symbols
  and generic components.
Every object copied from the wiring diagram carries WiringDiagramOriginUniqueId,
the UniqueID of its .WirDoc original. Which components a connection point
holds is stored in the compressed 'HarnessConnectionPointConnector' stream.
"""

from __future__ import annotations

import struct
import zlib
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import olefile
import sheet_spec
from harness_parser import (
    _coord,
    _text,
    _uid_list,
    component_kind,
    document_parameters,
    extract_ole_records,
    sheet_graphics,
)
from harness_length_unit import bundles_after, changed_lengths, unit_risks
from harness_layout_pins import PinPlan, check_pins, label_pins, pin_ids
from harness_layout_points import (
    ShieldPlan,
    check_points,
    connected_shields,
    known_texts,
    link_views,
    lost_with,
    merge_expected,
    parameter_edits,
)
from harness_routing import ALNUM, route_wires

# Internal Altium coordinate units per mil (lengths such as LengthLong)
COORD_PER_MIL = 10000
MM_PER_MIL = 0.0254

CP_STYLES = {0: "circle", 1: "square", 2: "insulator"}
# THarnessWireLengthType: calculated = routed length + LengthOffset, user =
# UserLength, mcad = LengthLong (what a script's SetState_Length sets)
WIRE_LENGTH_TYPES = {0: "calculated", 1: "user", 2: "mcad"}
# TCoveringType / TCoveringClosureType (Altium 26.12+): covering record fields
# HarnessLayoutCoveringType / HarnessLayoutCoveringClosureType (0 is not stored)
COVERING_TYPES = {
    0: "brush", 1: "tubing", 2: "corrugated_tubing", 3: "spiral_wrap", 4: "tape",
    5: "braiding",
}
COVERING_CLOSURES = {0: "standard", 1: "slit", 2: "shrinkable"}
# THarnessBrush (HarnessLayoutBraidBrush): 1-3 are the black / yellow / red weaves


# TColor Altium fills a covering with when it loads one stored without a type and
# with that brush: black, yellow, red weave, any other brush white
WEAVE_COLORS = {1: 0x222222, 2: 0x48B6D9, 3: 0x0000C0}
# TSize of a covering's border, as the Properties panel names them
BORDER_SIZES = {0: "smallest", 1: "small", 2: "medium", 3: "large"}
# Component kinds the Properties panel offers for a covering or layout label
LAYOUT_KINDS = {"standard": 0, "standard_no_bom": 5}
# THarnessLengthUnit of the document
LENGTH_UNITS = {0: "mm", 1: "cm", 2: "m", 3: "in", 4: "ft"}
# TSheetStyle ordinals accepted by ISch_Document.SheetStyle
SHEET_STYLES = {
    "A4": 0,
    "A3": 1,
    "A2": 2,
    "A1": 3,
    "A0": 4,
    "A": 5,
    "B": 6,
    "C": 7,
    "D": 8,
    "E": 9,
    "LETTER": 10,
    "LEGAL": 11,
    "TABLOID": 12,
}
# ...and the names get_sheet_style reports for them (OrCAD sizes are read-only)
SHEET_STYLE_NAMES = {v: k for k, v in SHEET_STYLES.items()} | {
    13: "ORCAD_A",
    14: "ORCAD_B",
    15: "ORCAD_C",
    16: "ORCAD_D",
    17: "ORCAD_E",
}

# Names a caller may set -> stored value ("brush" is not settable: type 0 is
# not stored, and Altium loads a covering without a type as tubing or braiding)
COVERING_TYPE_VALUES = {v: k for k, v in COVERING_TYPES.items() if k}
COVERING_CLOSURE_VALUES = {v: k for k, v in COVERING_CLOSURES.items()}
VIEW_QUARTER_TURNS = {"eRotate90": 1, "eRotate180": 2, "eRotate270": 3}


def _physical_view(
    props: dict[str, str], text: str
) -> tuple[dict[str, Any], dict[str, str]]:
    """(a physical view as parse_ldrdoc reports it, the fields its text stores) from
    its image parameter (LayoutDrawingSymbolModel<n>)."""
    stored = dict(part.split("=", 1) for part in text.split("|") if "=" in part)
    return {
        "name": stored.get("ViewName", ""),
        "type": stored.get("ViewType", ""),
        "side": stored.get("ViewSide", ""),
        "rotation": stored.get("Rotation", ""),
        # the view's own rotation in degrees: RotationAngle (Altium 26.9+, any
        # angle) or else the quarter turn of Rotation
        "rotation_angle": _view_angle(stored),
        "zoom": stored.get("Zoom", ""),
        "main": stored.get("MainModel") == "True",
        # hidden views = the connector shows its symbol
        "hidden": props.get("IsHidden") == "T",
        # the rendered picture (child image), None until Altium has rendered the view
        "image": None,
    }, stored


def _view_angle(view: dict[str, str]) -> float:
    """A physical view's own rotation in degrees (0 <= angle < 360): its
    RotationAngle (Altium 26.9+, free angle), else its quarter-turn Rotation
    (files saved before; Altium falls back the same way)."""
    try:
        angle = float(view["RotationAngle"])
    except (KeyError, ValueError):
        angle = float("nan")
    if angle != angle:  # NaN: not stored
        angle = 90.0 * VIEW_QUARTER_TURNS.get(view.get("Rotation", ""), 0)
    return round(angle % 360, 6)


def covering_type(props: dict[str, str]) -> tuple[str, str]:
    """(type, closure) of a covering record, as Altium loads it: without a
    stored type (a file saved before 26.12, or type 0) a weave brush means
    braiding and anything else tubing (SetCoveringTypeFromHarnessBrush)."""
    closure = COVERING_CLOSURES.get(
        int(props.get("HarnessLayoutCoveringClosureType", 0) or 0), "standard"
    )
    if "HarnessLayoutCoveringType" not in props:
        weave = int(props.get("HarnessLayoutBraidBrush", 0) or 0) in (1, 2, 3)
        return ("braiding" if weave else "tubing"), "standard"
    value = int(props["HarnessLayoutCoveringType"] or 0)
    return COVERING_TYPES.get(value, str(value)), closure


def covering_style(props: dict[str, str]) -> dict[str, Any]:
    """How a covering is drawn and listed, as Altium loads its record (zero and
    false are not stored)."""
    fill = int(props.get("AreaColor", 0) or 0)
    brush = int(props.get("HarnessLayoutBraidBrush", 0) or 0)
    if brush and "HarnessLayoutCoveringType" not in props:
        fill = WEAVE_COLORS.get(brush, 0xFFFFFF)
    size = int(props.get("BorderWidth", 0) or 0)
    return {
        "fill_color": fill,
        "border_color": int(props.get("Color", 0) or 0),
        "border": BORDER_SIZES.get(size, str(size)),
        "transparent": props.get("Transparent") == "T",
        "component_kind": component_kind(props),
    }


def document_settings(records: list[dict[str, str]]) -> dict[str, str | None]:
    """The document's length unit, its sheet size's name ("custom" for a size of
    its own) and orientation, from the header record."""
    head = next((r for r in records if r.get("RECORD") in ("105", "31")), None)
    if head is None:
        return {"length_unit": None, "sheet_style": None, "sheet_orientation": None}
    unit, style = (int(head.get(k, 0) or 0) for k in ("HarnessLengthUnit", "SheetStyle"))
    return {
        "length_unit": LENGTH_UNITS.get(unit, str(unit)),
        "sheet_style": "custom" if head.get("UseCustomSheet") == "T"
        else SHEET_STYLE_NAMES.get(style, str(style)),
        "sheet_orientation": "portrait" if head.get("WorkspaceOrientation") == "1" else "landscape",
    }


def standard_sheet(style: str, orientation: str | None) -> dict[str, Any]:
    """The "sheet" of a drawing with a standard size (a SHEET_STYLES name)."""
    index = SHEET_STYLES[style]
    w, h = SHEET_SIZES[index]
    if orientation == "portrait":
        w, h = h, w
    return {"style": index, "width": w, "height": h, "margin": 20}


# Copies of wiring-diagram objects: RECORD -> output key
SYNCED_OBJECTS = {
    "116": "splices",
    "120": "no_connects",
    "121": "shields",
    "122": "twists",
    "124": "cables",
}
# Text names stored differently on disk: file name -> script name
TEXT_NAMES_ON_DISK = {"LengthParameter": "Length"}
# TTextJustification by index: the corner or edge a text's location names.
# Mirroring an object flips its texts' justification (left <-> right).
TEXT_JUSTIFICATIONS = (
    "bottom_left",
    "bottom_center",
    "bottom_right",
    "center_left",
    "center",
    "center_right",
    "top_left",
    "top_center",
    "top_right",
)


def coord_to_mm(value: float) -> float:
    return round(value / COORD_PER_MIL * MM_PER_MIL, 3)


def mm_to_coord(value: float) -> int:
    return round(value / MM_PER_MIL * COORD_PER_MIL)


def read_connection_point_streams(
    file_path: Path | str,
) -> dict[str, list[dict[str, Any]]]:
    """Objects assigned to each connection point: {cp uid: [{uid, pin_count, pins}]}.

    The 'HarnessConnectionPointConnector' stream is a record header followed
    by a zlib block holding: int32 version, int32 count, then per connection
    point its UniqueID, int32 object count and per object its UniqueID, int32
    pin count and that many pin ids (Pascal strings: length byte + text).
    """
    with olefile.OleFileIO(str(file_path)) as ole:
        if not ole.exists("HarnessConnectionPointConnector"):
            return {}
        data = ole.openstream("HarnessConnectionPointConnector").read()
    start = data.find(b"x\x9c")
    if start < 0:
        return {}
    try:
        blob = zlib.decompress(data[start:])
    except zlib.error:
        return {}

    pos = 0

    def int32() -> int:
        nonlocal pos
        (value,) = struct.unpack_from("<i", blob, pos)
        pos += 4
        return value

    def pstr() -> str:
        nonlocal pos
        size = blob[pos]
        text = blob[pos + 1 : pos + 1 + size].decode("latin-1")
        pos += 1 + size
        return text

    result: dict[str, list[dict[str, Any]]] = {}
    try:
        int32()  # version
        for _ in range(int32()):
            cp_uid = pstr()
            objects = []
            for _ in range(int32()):
                obj_uid = pstr()
                pins = [pstr() for _ in range(int32())]
                objects.append({"uid": obj_uid, "pin_count": len(pins), "pins": pins})
            result[cp_uid] = objects
    except (struct.error, IndexError):
        pass
    return result


def _covering_ends(
    chain_ends: list[str], cp_by_uid: dict[str, dict[str, Any]]
) -> tuple[str | None, str | None]:
    """(start, end) connection points of a covering: the two outer ends of
    its bundle chain (the ends used once). Altium starts a covering at the
    LEFTMOST outer end (smallest x; on a tie the upper one), whatever the
    order the bundles were drawn in: PhysicalStartDistance applies there,
    PhysicalEndDistance at the other end (found on screen on eight layout
    drawings, bundles drawn either way)."""
    outer = [u for u in chain_ends if chain_ends.count(u) == 1 and u in cp_by_uid]
    if len(outer) != 2:
        return None, None

    def key(uid: str) -> tuple[float, float]:
        loc = cp_by_uid[uid]["location"]
        return round(loc["x"], 1), -loc["y"]

    start = min(outer, key=key)
    end = outer[1] if start == outer[0] else outer[0]
    return cp_by_uid[start]["designator"] or start, cp_by_uid[end]["designator"] or end


def read_image_contents(file_path: Path | str) -> dict[str, tuple[float, float]]:
    """Visible extent of each embedded image (the 'Storage' stream), keyed by its FileName:
    (half width, half height) of the non-background part around the image centre, as
    fractions of the image (0.5 = reaches the edge). Altium renders a connector's physical
    view into a square bitmap with a plain background around the part; this is how much of
    the view's box the part really takes.

    The stream is a record header, then per image: 0xD0, a length byte, the name (FileName,
    or FileName|Orientation=... for a turned copy), an int32 size and that many bytes of zlib
    holding a BMP."""
    stats = read_image_stats(file_path)
    return {k: v["extent"] for k, v in stats.items() if v["extent"]}


def read_image_stats(file_path: Path | str) -> dict[str, dict[str, Any]]:
    """image_stats of a saved document's 'Storage' stream ({} without one)."""
    try:
        with olefile.OleFileIO(str(file_path)) as ole:
            if not ole.exists("Storage"):
                return {}
            data = ole.openstream("Storage").read()
    except OSError:
        return {}
    return image_stats(data)


# A physical view picture whose drawn pixels cover less than this share of their own
# bounding box is line work only: Altium rendered the 3D body's outline box without the
# model (seen when a view was re-rendered by a script run; the same part renders as a
# shaded solid that fills 30 % or more of its box).
OUTLINE_ONLY_FILL = 0.10
# Grey-level difference from the background that counts as drawn for that fill. Low, so a
# light part on the white background counts (a near-white connector differs by about 11;
# outline-only pictures fill under 0.02 at any threshold). The extent keeps 12.
EMPTY_CHECK_CONTRAST = 3


def image_extents(data: bytes) -> dict[str, tuple[float, float]]:
    """read_image_contents on the bytes of a 'Storage' stream"""
    return {k: v["extent"] for k, v in image_stats(data).items() if v["extent"]}


def image_stats(data: bytes) -> dict[str, dict[str, Any]]:
    """Per embedded image of a 'Storage' stream, keyed by its FileName (turned copies
    left out): "extent" = image_extents' (half width, half height) fractions, None when
    the picture is blank; "fill" = drawn pixels / their bounding box area (0 when
    blank); "empty" = True when the picture shows no part: blank, or line work only
    (fill under OUTLINE_ONLY_FILL, the outline box Altium draws when the 3D model did
    not render). Images that cannot be decoded are left out."""
    out: dict[str, dict[str, Any]] = {}
    i = 0
    while True:
        i = data.find(bytes([0xD0]), i)
        if i < 0 or i + 2 >= len(data):
            break
        n = data[i + 1]
        j = i + 2 + n
        if j + 6 > len(data) or data[j + 4:j + 5] != b"x":
            i += 1
            continue
        (size,) = struct.unpack_from("<i", data, j)
        name = data[i + 2:j].decode("latin-1")
        blob = data[j + 4:j + 4 + size]
        i = j + 4 + max(size, 0)
        key = name.split("|", 1)[0]
        if "|" in name or key in out:
            continue
        try:
            from PIL import Image, ImageChops
            import io
            im = Image.open(io.BytesIO(zlib.decompress(blob))).convert("RGB")
        except Exception:  # not an image we can read: no content box
            continue
        w, h = im.size
        if w <= 0 or h <= 0:
            continue
        bg = Image.new("RGB", im.size, im.getpixel((0, 0)))
        diff = ImageChops.difference(im, bg).convert("L")
        mask = diff.point(lambda v: 255 if v > 12 else 0)
        box = mask.getbbox()
        faint = diff.point(lambda v: 255 if v > EMPTY_CHECK_CONTRAST else 0)
        faint_box = faint.getbbox()
        if not faint_box:
            out[key] = {"extent": None, "fill": 0.0, "empty": True}
            continue
        drawn = faint.histogram()[255]
        fill = drawn / max(1, (faint_box[2] - faint_box[0]) * (faint_box[3] - faint_box[1]))
        if not box:
            # only faint pixels: a part, but too light for the extent mask
            out[key] = {
                "extent": None,
                "fill": round(fill, 3),
                "empty": fill < OUTLINE_ONLY_FILL,
            }
            continue
        out[key] = {
            "extent": (
                max(w / 2 - box[0], box[2] - w / 2) / w,
                max(h / 2 - box[1], box[3] - h / 2) / h,
            ),
            "fill": round(fill, 3),
            "empty": fill < OUTLINE_ONLY_FILL,
        }
    return out


def _points(props: dict[str, str]) -> list[float]:
    pts: list[float] = []
    for i in range(1, int(props.get("LocationCount", 0) or 0) + 1):
        pts.extend([_coord(props, f"X{i}"), _coord(props, f"Y{i}")])
    return pts


def _length(props: dict[str, str], key: str) -> dict[str, float]:
    value = int(props.get(key) or 0)
    return {"mils": value / COORD_PER_MIL, "mm": coord_to_mm(value)}


def _wire_length(wire: dict[str, Any], routed: int | None) -> dict[str, float] | None:
    """A wire's total length as Altium computes it for its length type
    (routed in internal coords, None when the wire has no route)."""
    kind = wire["length_type"]
    if kind == "user":
        return wire["user_length"]
    if kind == "mcad":
        return wire["fixed_length"]
    if routed is None:
        return None
    value = routed + round(wire["length_offset"]["mils"] * COORD_PER_MIL)
    return {"mils": value / COORD_PER_MIL, "mm": coord_to_mm(value)}


def _set_jumper_length(wire: dict[str, Any]) -> None:
    """A routed wire whose route starts and ends at one connection point: Altium
    turns it into a user length when it builds the bundle content, copying the
    length it had (HarnessBundleSubLineContent.BundlesRoute,
    SchHarnessWireData.SetLengthType): the route's without the offset, or the
    fixed one."""
    kind = wire["length_type"]
    wire["length_type_in_file"] = kind
    wire["length_type"] = "user"
    if kind == "calculated":
        wire["length"] = dict(wire["routed_length"])


NO_MODEL = "00000000-0000-0000-0000-000000000000"


def _embedded_models(records: list[dict[str, str]]) -> dict[str, Any]:
    """The 3D models the drawing stores (stream 'Files', named by the ModelFileId
    of each picture parameter) and the connectors / connection points they show."""
    models: set[str] = set()
    owners: set[int] = set()
    for props in records:
        if props.get("IsImageParameter") != "T" or "OwnerIndex" not in props:
            continue
        for part in _text(props, "Text").split("|"):
            key, _, value = part.partition("=")
            if key == "ModelFileId" and value and value != NO_MODEL:
                models.add(value.lower())
                owner = int(props["OwnerIndex"])
                while "OwnerIndex" in records[owner]:
                    owner = int(records[owner]["OwnerIndex"])
                owners.add(owner)
    names = {
        _text(props, "Text") or "?"
        for props in records
        if props.get("RECORD") == "34"
        and props.get("Name") == "Designator"
        and int(props.get("OwnerIndex", -1)) in owners
    } if owners else set()
    return {"count": len(models), "of": sorted(names)}


def embedded_models_warning(
    before: dict[str, Any], after: dict[str, Any] | None = None
) -> str | None:
    """A warning about the 3D models stored in a layout drawing (parse_ldrdoc
    output): before a save, that Altium may drop them; with the drawing read back
    after the save, how many it dropped. None when there is nothing to say."""
    had = (before.get("embedded_3d_models") or {}).get("count", 0)
    if not had:
        return None
    option = "the option HarnessDesign.Embed3DModel"
    if after is None:
        return (
            f"the drawing stores {had} embedded 3D model{'s' if had > 1 else ''}: Altium "
            f"drops them at any save while {option} is off on this computer"
        )
    left = (after.get("embedded_3d_models") or {}).get("count", 0)
    if left >= had:
        return None
    return (
        f"the save dropped {had - left} of {had} embedded 3D models: {option} is off "
        "on this computer. Turn it on and save the drawing in Altium to store them again"
    )


def _cable_length(wires: list[dict[str, Any]]) -> tuple[dict[str, float] | None, str]:
    """(length, length type) of a cable: its longest wire, offset included, and
    its wires' common type, else user (HarnessBundleSubCableContent). No length
    when one of its wires has none."""
    kinds = {w["length_type"] for w in wires}
    kind = kinds.pop() if len(kinds) == 1 else "user"
    lengths = [w["length"] for w in wires]
    if not lengths or None in lengths:
        return None, kind
    return dict(max(lengths, key=lambda length: length["mils"])), kind


def parse_ldrdoc(file_path: Path | str) -> dict[str, Any]:
    """Layout drawing objects of a saved .LdrDoc.

    Coordinates are DXP units (1 = 10 mils), lengths are given in mils and mm.
    Wire routes are Altium's (harness_routing, a port of its bundle content
    collector): bundles assigned by hand ("via_bundles", Assign Objects to
    Bundle), splice neighbours, twist / shield partners and cables included.
    An unrouted wire carries an "unrouted_reason". Bundles list their
    "wires" and "cables" (Altium lists a routed cable instead of its wires).
    A "jumper" (route within one connection point) has length_type "user", as
    Altium makes it; length_type_in_file is what the file stores. A cable's
    "length" is its longest wire's.
    A connection point's "pins" are those it holds of each connector, its "shields"
    the shields with connection, its "views" its physical model. Keys
    starting with "_" are for build_layout_spec, not for a tool's answer.
    """
    raw = extract_ole_records(file_path, "FileHeader")
    records = raw[1:]
    cp_objects = read_connection_point_streams(file_path)
    image_contents: dict[str, dict[str, Any]] | None = None

    connectors: dict[int, dict[str, Any]] = {}
    pins: dict[str, dict[str, Any]] = {}  # pin uid -> pin
    cps: dict[int, dict[str, Any]] = {}
    cp_assoc_containers: dict[int, int] = {}  # RECORD 125 index -> cp index
    cp_assoc_parts: dict[int, dict[str, Any]] = {}  # owned RECORD 106 index -> part
    bundles: dict[int, dict[str, Any]] = {}
    labels: dict[int, dict[str, Any]] = {}
    coverings: dict[int, dict[str, Any]] = {}
    wires: dict[int, dict[str, Any]] = {}
    synced: dict[int, dict[str, Any]] = {}
    image_views: dict[int, dict[str, Any]] = {}  # image parameter index -> view
    view_turns: dict[int, int] = {}  # image parameter index -> quarter turns drawn
    segment_views: dict[int, dict[str, Any]] = {}  # bundle index -> its segment view

    for idx, props in enumerate(records):
        rtype = props.get("RECORD")
        owned = "OwnerIndex" in props
        if rtype == "106" and not owned:
            connectors[idx] = {
                "designator": "?",
                "part_number": _text(props, "DesignItemId"),
                "lib_reference": _text(props, "LibReference"),
                "location": {
                    "x": _coord(props, "Location.X"),
                    "y": _coord(props, "Location.Y"),
                },
                "orientation": int(props.get("Orientation", 0) or 0) * 90,
                "mirrored": props.get("IsMirrored") == "T",
                "unique_id": props.get("UniqueID", ""),
                "origin_uid": props.get("WiringDiagramOriginUniqueId", ""),
                "views": [],
                "pin_uids": [],
                "texts": {},
            }
        elif rtype == "125" and owned:
            owner = int(props["OwnerIndex"])
            if owner in cps:
                cp_assoc_containers[idx] = owner
        elif rtype == "106" and owned:
            owner = int(props["OwnerIndex"])
            if owner in cp_assoc_containers:
                part = {
                    "part_number": _text(props, "DesignItemId"),
                    "source_library": _text(props, "SourceLibraryName"),
                    "source_table": _text(props, "DatabaseTableName"),
                    "description": _text(props, "ComponentDescription"),
                    "component_kind": component_kind(props),
                    "parameters": {},
                    "_uid": props.get("UniqueID", ""),
                }
                cp_assoc_parts[idx] = part
                cps[cp_assoc_containers[owner]]["associated_parts"].append(part)
        elif rtype == "113" and owned:
            owner = int(props["OwnerIndex"])
            if owner in connectors:
                uid = props.get("UniqueID", "")
                pins[uid] = {
                    "connector_index": owner,
                    "designator": props.get("Designator", ""),
                    "uid": uid,
                    "name": _text(props, "Name"),
                    "part": int(props.get("OwnerPartId", 0) or 0),
                    "mode": int(props.get("OwnerPartDisplayMode", 0) or 0),
                    "points": [],
                }
                connectors[owner]["pin_uids"].append(uid)
        elif rtype == "110" and not owned:
            cps[idx] = {
                "designator": "",
                "location": {
                    "x": _coord(props, "Location.X"),
                    "y": _coord(props, "Location.Y"),
                },
                "orientation": int(props.get("Orientation", 0) or 0) * 90,
                "style": CP_STYLES.get(int(props.get("Style", 0) or 0), "circle"),
                "show_name": props.get("ShowName") == "T",
                "unique_id": props.get("UniqueID", ""),
                "bundle_uids": _uid_list(
                    props, "ConnectedBundlesUniqueIdsCount", "ConnectedBundleUniqueId"
                ),
                "associated_parts": [],
                "parameters": {},
                "_parameter_texts": {},
                "views": [],
                "texts": {},
            }
        elif rtype == "111" and not owned:
            bundles[idx] = {
                "designator": "",
                "comment": "",
                "points": _points(props),
                "length": _length(props, "LengthLong"),
                "drawn_length": _length(props, "DrawnLength"),
                "length_set_manually": props.get("IsLengthSetManually") == "T",
                "show_break_symbol": props.get("ShowBreakSymbol") == "T",
                "line_width": int(props.get("LineWidth", 0) or 0),
                "unique_id": props.get("UniqueID", ""),
                "end1_uid": props.get("EndVertex1ConnectedObjectUniqueID", ""),
                "end2_uid": props.get("EndVertex2ConnectedObjectUniqueID", ""),
                "texts": {},
                # for the routing (popped at the end): internal units, document position
                "_length_raw": int(props.get("LengthLong", 0) or 0),
                "_index": idx,
            }
        elif rtype == "109" and not owned:
            labels[idx] = {
                "designator": "",
                "text": props.get("Text", ""),
                "location": {
                    "x": _coord(props, "Location.X"),
                    "y": _coord(props, "Location.Y"),
                },
                "orientation": int(props.get("Orientation", 0) or 0) * 90,
                "alignment": int(props.get("Alignment", 0) or 0),
                "show_only_first_line": props.get("ShowOnlyFirstLine") == "T",
                "part_number": _text(props, "DesignItemId"),
                "source_library": _text(props, "SourceLibraryName"),
                "component_kind": component_kind(props),
                "unique_id": props.get("UniqueID", ""),
                # Altium 26.10+: a label snapped to a bundle follows it
                # (UniqueID here, bundle designator after the read)
                "snapped_to": props.get("CoveredItemId", "") or None,
                "parameters": {},
                "texts": {},
            }
        elif rtype == "128" and not owned:
            count = int(props.get("CoveredItemsCount", 0) or 0)
            kind, closure = covering_type(props)
            coverings[idx] = {
                "designator": "",
                "covering_type": kind,
                "closure_type": closure,
                **covering_style(props),
                "part_number": _text(props, "DesignItemId"),
                "source_library": _text(props, "SourceLibraryName"),
                "component_kind": component_kind(props),
                "thickness": int(props.get("Thickness", 0) or 0),
                "start_offset": _length(props, "PhysicalStartDistance"),
                "end_offset": _length(props, "PhysicalEndDistance"),
                "length": _length(props, "PhysicalLength"),
                "unique_id": props.get("UniqueID", ""),
                "item_uids": [
                    props[f"CoveredItemId{i}"]
                    for i in range(count)
                    if f"CoveredItemId{i}" in props
                ],
                "parameters": {},
                "texts": {},
            }
        elif rtype == "145" and owned:
            # a bundle's segment view (26.12+): its wires' cross-section
            try:
                zoom = float(props.get("Zoom", "") or 0) or None
            except ValueError:
                zoom = None
            segment_views[int(props["OwnerIndex"])] = {
                "x": _coord(props, "Location.X"),
                "y": _coord(props, "Location.Y"),
                "zoom": zoom,
            }
        elif rtype == "115":
            wires[idx] = {
                "designator": props.get("Name", ""),
                "net": props.get("Comment", ""),
                "description": props.get("Description", ""),
                "part_number": _text(props, "DesignItemId"),
                "unique_id": props.get("UniqueID", ""),
                "origin_uid": props.get("WiringDiagramOriginUniqueId", ""),
                "end1_uid": props.get("EndVertex1ConnectedObjectUniqueID", ""),
                "end2_uid": props.get("EndVertex2ConnectedObjectUniqueID", ""),
                "twist_uids": _uid_list(
                    props, "ConnectedTwistsUniqueIdsCount", "ConnectedTwistUniqueId"
                ),
                "shield_uids": _uid_list(
                    props, "ConnectedShieldsUniqueIdsCount", "ConnectedShieldUniqueId"
                ),
                "length_type": WIRE_LENGTH_TYPES.get(
                    int(props.get("LengthType", 0) or 0), "calculated"
                ),
                "fixed_length": _length(props, "LengthLong"),
                "user_length": _length(props, "UserLength"),
                "length_offset": _length(props, "LengthOffset"),
                "via_bundle_uids": _uid_list(
                    props,
                    "BundlesToGoThroughUniqueIdsCount",
                    "BundleToGoThroughUniqueId",
                ),
            }
        elif rtype in SYNCED_OBJECTS and not owned:
            synced[idx] = {
                "kind": SYNCED_OBJECTS[rtype],
                "designator": props.get("Designator", ""),
                "unique_id": props.get("UniqueID", ""),
                "origin_uid": props.get("WiringDiagramOriginUniqueId", ""),
                "wire_uids": _uid_list(
                    props, "ConnectedWiresUniqueIdsCount", "ConnectedWireUniqueId"
                ),
                # a cable's bundles assigned by hand bind the wires without
                # their own assignment
                "via_bundle_uids": _uid_list(
                    props,
                    "BundlesToGoThroughUniqueIdsCount",
                    "BundleToGoThroughUniqueId",
                ),
            }
            if rtype == "121":
                synced[idx]["style"] = int(props.get("Style", 0) or 0)
                synced[idx]["drain_wires"] = _uid_list(
                    props, "ConnectedPinWiresUniqueIdsCount", "ConnectedPinWireUniqueId"
                )
        elif rtype == "30" and owned and int(props["OwnerIndex"]) in image_views:
            image_views[int(props["OwnerIndex"])]["image"] = {
                "x1": _coord(props, "Location.X"),
                "y1": _coord(props, "Location.Y"),
                "x2": _coord(props, "Corner.X"),
                "y2": _coord(props, "Corner.Y"),
                "file_name": props.get("FileName", ""),
            }
            if image_contents is None:
                image_contents = read_image_stats(file_path)
            stats = image_contents.get(props.get("FileName", "")) or {}
            if stats:
                # True: the stored picture shows no part (see image_stats)
                image_views[int(props["OwnerIndex"])]["image"]["empty"] = stats["empty"]
            ext = stats.get("extent")
            # a view turned by a free angle (not a quarter turn): its picture's
            # extent within the box is not modelled, so no content_half
            free_angle = (
                image_views[int(props["OwnerIndex"])].get("rotation_angle", 0) % 90 != 0
            )
            # nor is how the picture of a connection point's view is turned
            if ext and not free_angle and int(props["OwnerIndex"]) in view_turns:
                # the visible part, about the box centre (DXP units): half width / height
                # as drawn. Altium turns the stored picture with the connector (and the
                # view's rotation); the image record's own Orientation does not follow
                # it (a connector at 270 deg drew its tall picture lying flat while the
                # record said 0), so it is not used.
                turns = view_turns.get(int(props["OwnerIndex"]), 0)
                hx, hy = ext if turns % 2 == 0 else ext[::-1]
                im = image_views[int(props["OwnerIndex"])]["image"]
                im["content_half"] = [round(hx * abs(im["x2"] - im["x1"]), 3), round(hy * abs(im["y2"] - im["y1"]), 3)]
        elif rtype in ("34", "41") and owned:
            owner = int(props["OwnerIndex"])
            name, val = props.get("Name", ""), _text(props, "Text")
            if owner in wires and name.lower() == "thickness" and val.strip():
                wires[owner]["thickness"] = val
            is_view = (
                name.startswith("LayoutDrawingSymbolModel")
                and props.get("IsImageParameter") == "T"
            )
            just = int(props.get("Justification", 0) or 0)
            text = {
                "x": _coord(props, "Location.X"),
                "y": _coord(props, "Location.Y"),
                "hidden": props.get("IsHidden") == "T",
                "justification": TEXT_JUSTIFICATIONS[just]
                if 0 <= just < len(TEXT_JUSTIFICATIONS)
                else str(just),
            }
            # Texts as the script names them (a bundle's length is stored as
            # LengthParameter); a connector's hidden parameters are left out
            text_name = TEXT_NAMES_ON_DISK.get(name, name)
            if owner in connectors:
                if not is_view and (
                    not text["hidden"] or name in ("Designator", "Comment")
                ):
                    connectors[owner]["texts"][text_name] = text
                if name == "Designator":
                    connectors[owner]["designator"] = val
                elif is_view:
                    image_views[idx], _ = _physical_view(props, val)
                    angle = image_views[idx]["rotation_angle"]
                    # quarter turns the picture is drawn with: the connector's
                    # orientation plus the view's own rotation (a free angle
                    # rounds to the nearest quarter turn)
                    view_turns[idx] = int(connectors[owner].get("orientation", 0) or 0) // 90 + round(angle / 90)
                    connectors[owner]["views"].append(image_views[idx])
            elif owner in cp_assoc_parts:
                if rtype == "41" and name and name not in ("Designator", "Comment"):
                    cp_assoc_parts[owner]["parameters"][name] = val
            elif owner in cps and is_view:
                image_views[idx], stored = _physical_view(props, val)
                image_views[idx]["_part_uid"] = stored.get("AssociatedPartUniqueId", "")
                cps[owner]["views"].append(image_views[idx])
            elif owner in cps and rtype == "41" and name not in ("", "Designator", "Comment"):
                cps[owner]["parameters"][name] = val
                cps[owner]["_parameter_texts"][name] = text
                if not text["hidden"]:
                    cps[owner]["texts"][name] = text
            else:
                target = (
                    cps.get(owner)
                    or bundles.get(owner)
                    or labels.get(owner)
                    or coverings.get(owner)
                )
                if target is not None:
                    if owner in coverings or owner in labels:
                        if rtype == "41" and name and name not in ("Designator", "Comment"):
                            target["parameters"][name] = val
                        if not text["hidden"] or name in ("Designator", "Comment"):
                            target["texts"][text_name] = text
                    else:
                        target["texts"][text_name] = text
                if target is not None and name in ("Designator", "Comment"):
                    target[name.lower()] = val
                if owner in cps and name == "Designator":
                    cps[owner]["designator_location"] = {
                        "x": _coord(props, "Location.X"),
                        "y": _coord(props, "Location.Y"),
                    }

    # Altium draws a connection point's name by its text's IsHidden; ShowName
    # is only read when it imports an old drawing
    for cp in cps.values():
        if "Designator" in cp["texts"]:
            cp["show_name"] = not cp["texts"]["Designator"]["hidden"]
        link_views(cp)

    # Which connection point holds each connector / splice / no-connect
    by_uid = {c["unique_id"]: c for c in connectors.values()}
    synced_by_uid = {s["unique_id"]: s for s in synced.values()}
    cp_by_uid = {cp["unique_id"]: cp for cp in cps.values()}
    holder: dict[str, str] = {}  # object uid -> cp uid
    # Altium finds a connector wire's connection point by the pin ids the
    # point holds for that connector, not by the connector: pin uid -> cp uid
    pin_holder: dict[str, str] = {}
    for c in connectors.values():
        c["_pins"] = [pins[u] for u in c["pin_uids"]]
        label_pins(c["_pins"])
    names = [c["designator"] for c in connectors.values()]
    shield_names = connected_shields([s for s in synced.values() if s["kind"] == "shields"])
    for cp in cps.values():
        cp["objects"] = []
        cp["shields"] = []
        cp["_shields"] = []  # uids of the shields it holds, with connection or not
        cp["pins"] = {}
        cp["_connectors"] = {}  # connector uid -> held ids of pins that are gone
        for obj in cp_objects.get(cp["unique_id"], []):
            holder[obj["uid"]] = cp["unique_id"]
            for pin_uid in obj.get("pins", []):
                pin_holder[pin_uid] = cp["unique_id"]
            target = by_uid.get(obj["uid"]) or synced_by_uid.get(obj["uid"])
            cp["objects"].append(target["designator"] if target else obj["uid"])
            if target and target.get("kind") == "shields":
                cp["_shields"].append(obj["uid"])
                if obj["uid"] in shield_names:
                    cp["shields"].append(shield_names[obj["uid"]])
            conn = by_uid.get(obj["uid"])
            if conn is None:
                continue
            own = set(conn["pin_uids"])
            mine = [pins[u] for u in obj.get("pins", []) if u in own]
            for pin in mine:
                pin["points"].append(cp["unique_id"])
            dead = len(obj.get("pins", [])) - len(mine)
            cp["_connectors"][obj["uid"]] = dead
            shared_name = names.count(conn["designator"]) > 1
            key = obj["uid"] if shared_name else conn["designator"]
            cp["pins"][key] = pin_ids(mine)
            if dead:
                cp.setdefault("dead_pin_ids", {})[key] = dead

    for bidx, view in segment_views.items():
        if bidx in bundles:
            bundles[bidx]["segment_view"] = view
    bundle_by_uid = {b["unique_id"]: b for b in bundles.values()}
    # each connection point's bundles in its own order (Altium walks them so)
    cp_bundle_order = {cp["unique_id"]: list(cp["bundle_uids"]) for cp in cps.values()}
    for b in bundles.values():
        for end in ("end1", "end2"):
            cp = cp_by_uid.get(b[f"{end}_uid"])
            b[f"{end}_connection_point"] = cp["designator"] if cp else None
    for cp in cps.values():
        cp["bundles"] = [
            bundle_by_uid[u]["designator"] or u
            for u in cp.pop("bundle_uids")
            if u in bundle_by_uid
        ]
    for cov in coverings.values():
        items = []
        chain_ends: list[str] = []
        for uid in cov.pop("item_uids"):
            target = bundle_by_uid.get(uid) or cp_by_uid.get(uid) or by_uid.get(uid)
            items.append((target["designator"] or uid) if target else uid)
            if uid in bundle_by_uid:
                chain_ends += [bundle_by_uid[uid]["end1_uid"], bundle_by_uid[uid]["end2_uid"]]
        cov["items"] = items
        cov["start_at"], cov["end_at"] = _covering_ends(chain_ends, cp_by_uid)
    for lab in labels.values():
        snapped = lab["snapped_to"]
        if snapped in bundle_by_uid:
            lab["snapped_to"] = bundle_by_uid[snapped]["designator"] or snapped

    # Wire ends -> "J1.3" / "SP1", and their connection points
    def end_of(uid: str) -> tuple[str, str | None]:
        if uid in pins:
            pin = pins[uid]
            conn = connectors[pin["connector_index"]]
            return f"{conn['designator']}.{pin['designator']}", pin_holder.get(uid)
        if uid in synced_by_uid:
            obj = synced_by_uid[uid]
            return obj["designator"], holder.get(uid)
        return uid, None

    def bundle_names(uids: list[str]) -> list[str]:
        return [(bundle_by_uid[u]["designator"] or u) if u in bundle_by_uid else u for u in uids]

    # Files before minor version 9 may list other objects than bundles as a wire's
    # assigned bundles; Altium drops those when it loads such a file
    old_file = int((raw[0] if raw else {}).get("MinorVersion", 99) or 99) < 9

    def assigned(uids: list[str]) -> list[str]:
        return [u for u in uids if u in bundle_by_uid] if old_file else list(uids)

    synced_kind: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in synced.values():
        synced_kind[s["kind"]].append(s)
    for s in synced_kind["cables"]:
        s["_via"] = assigned(s["via_bundle_uids"])
        s["via_bundles"] = bundle_names(s["_via"])
    for s in synced.values():
        s.pop("via_bundle_uids")
    wire_list = sorted(wires.items())
    routing = route_wires(
        cp_order=[cp["unique_id"] for _, cp in sorted(cps.items())],
        cp_bundles=cp_bundle_order,
        cp_held={
            cp_uid: [
                (obj["uid"], list(obj.get("pins", [])) if obj["uid"] in by_uid else None)
                for obj in objs
            ]
            for cp_uid, objs in cp_objects.items()
        },
        bundles={
            b["unique_id"]: {
                "end1": b["end1_uid"] if b["end1_uid"] in cp_by_uid else "",
                "end2": b["end2_uid"] if b["end2_uid"] in cp_by_uid else "",
                "length": b["_length_raw"],
                "index": b["_index"],
            }
            for b in bundles.values()
        },
        wires=[
            {
                "uid": w["unique_id"],
                "name": w["designator"],
                "end1": w["end1_uid"],
                "end2": w["end2_uid"],
                "via": assigned(w["via_bundle_uids"]),
                "twists": w["twist_uids"],
                "shields": w["shield_uids"],
            }
            for _, w in wire_list
        ],
        cables=[
            {"uid": s["unique_id"], "designator": s["designator"],
             "wire_uids": s["wire_uids"], "via": s["_via"]}
            for s in synced_kind["cables"]
        ],
        splices={s["unique_id"]: s["wire_uids"] for s in synced_kind["splices"]},
        twists=[
            {"uid": s["unique_id"], "designator": s["designator"], "wire_uids": s["wire_uids"]}
            for s in synced_kind["twists"]
        ],
        shields=[
            {"uid": s["unique_id"], "designator": s["designator"], "wire_uids": s["wire_uids"]}
            for s in synced_kind["shields"]
        ],
        no_connects={s["unique_id"] for s in synced_kind["no_connects"]},
    )

    routes: dict[int, list[dict[str, Any]] | None] = {}
    for idx, w in wires.items():
        (end1, _), (end2, _) = end_of(w["end1_uid"]), end_of(w["end2_uid"])
        w["end1"], w["end2"] = end1, end2
        uid = w["unique_id"]
        line = routing["wire_line"].get(uid)
        own_via = assigned(w.pop("via_bundle_uids"))
        via = own_via or (line.via if line is not None and line.is_cable else [])
        w["via_bundles"] = bundle_names(via)
        route = routing["routes"].get(uid)
        routes[idx] = [bundle_by_uid[b] for b in route.bundles] if route else None
        held = [set(routing["holders"].get(w[k], ())) for k in ("end1_uid", "end2_uid")]
        if route.src == route.dst if route else len(held[0]) == 1 and held[0] == held[1]:
            w["jumper"] = True
        if route is not None:
            continue
        loose = [e for e, u in ((end1, w["end1_uid"]), (end2, w["end2_uid"]))
                 if u not in routing["holders"]]
        why = routing["reasons"].get(uid)
        if loose and uid not in routing["possible"]:
            w["unrouted_reason"] = (
                f"held by no connection point: {', '.join(loose)}"
            )
        elif uid not in routing["possible"] and w.get("jumper"):
            w["unrouted_reason"] = (
                "a jumper within one connection point, which has no bundle to run through"
            )
        elif uid not in routing["possible"]:
            w["unrouted_reason"] = "no bundle path joins the connection points of its ends"
        elif why == "assigned":
            w["unrouted_reason"] = (
                "no bundle path between its ends runs through all its assigned "
                f"bundles ({', '.join(w['via_bundles'])})"
            )
        elif why == "neighbours":
            w["unrouted_reason"] = (
                "no route meets the routes of the wires it joins at a splice ("
                + ", ".join(routing["neighbours"].get(uid, [])) + ")"
            )
        elif why == "associates":
            kind = "twisted" if w["twist_uids"] else "shielded"
            w["unrouted_reason"] = (
                f"{kind} with {', '.join(routing['associates'].get(uid, []))}, but their "
                "routes share no bundle (Altium routes the wires of a twist or shield "
                "together)"
            )
    if routing["incomplete"]:
        for w in wires.values():
            w.setdefault(
                "route_warning",
                "the bundles form too many loops to list every route; routes may differ "
                "from Altium's",
            )

    for b in bundles.values():
        b["wires"] = []
    unrouted = []
    for idx, w in wires.items():
        route = routes[idx]
        if route is None:
            w["route"] = None
            w["routed_length"] = None
            w["length"] = _wire_length(w, None)
            unrouted.append(w["designator"])
            continue
        w["route"] = [b["designator"] or b["unique_id"] for b in route]
        # round, not int: 8159.8425 mils * 10000 is 81598424.99999 in floats
        total = sum(round(b["length"]["mils"] * COORD_PER_MIL) for b in route)
        w["routed_length"] = {"mils": total / COORD_PER_MIL, "mm": coord_to_mm(total)}
        w["length"] = _wire_length(w, total)
        if w.get("jumper"):
            _set_jumper_length(w)
        for b in route:
            b["wires"].append(w["designator"])
    # Cables: Altium lists a routed cable in its bundles instead of its wires
    for b in bundles.values():
        b["cables"] = []
    # All objects of one designator are one cable (case ignored), whose line
    # carries the id of one of them
    wire_by_uid = {w["unique_id"]: w for w in wires.values()}
    cable_lines = {
        s["designator"].lower(): routing["lines"][s["unique_id"]]
        for s in synced_kind["cables"]
        if s["unique_id"] in routing["lines"]
    }
    for s in synced_kind["cables"]:
        line = cable_lines.get(s["designator"].lower())
        route = routing["routes"].get(line.id) if line is not None else None
        s["route"] = (
            [bundle_by_uid[b]["designator"] or b for b in route.bundles] if route else None
        )
        s["length"], s["length_type"] = _cable_length(
            [wire_by_uid[u] for u in line.wire_uids] if line is not None else []
        )
        if route:
            for b in route.bundles:
                listed = bundle_by_uid[b]["cables"]
                if s["designator"].lower() not in (c.lower() for c in listed):
                    listed.append(s["designator"])
    for b in bundles.values():
        b.pop("_length_raw")
        b.pop("_index")
    for s in synced.values():
        s.pop("_via", None)

    twist_by_uid = {
        s["unique_id"]: s["designator"]
        for s in synced.values()
        if s["kind"] == "twists"
    }
    for w in wires.values():
        w["twists"] = [twist_by_uid.get(u, u) for u in w.pop("twist_uids")]
        w.pop("shield_uids")
        for key in ("end1_uid", "end2_uid"):
            w.pop(key)

    for c in connectors.values():
        c["connection_point"] = (
            cp_by_uid.get(holder.get(c["unique_id"], "")) or {}
        ).get("designator")
        holding = [cp for cp in cps.values() if c["unique_id"] in cp["_connectors"]]
        if len(holding) > 1:
            c["connection_points"] = [cp["designator"] or cp["unique_id"] for cp in holding]
        twice = [p for p in c["_pins"] if len(p["points"]) > 1]
        if twice:
            c["pins_on_several_points"] = pin_ids(twice)
        # Pins no connection point holds: their wires cannot be routed (a
        # connection point keeping the ids of pins replaced by an update
        # from the library holds none)
        c["pin_count"] = len(c["pin_uids"])
        c["unassigned_pins"] = sorted(
            (pins[u]["designator"] for u in c.pop("pin_uids") if u not in pin_holder),
            key=lambda d: (len(d), d),
        )
    synced_lists: dict[str, list[dict[str, Any]]] = {
        k: [] for k in SYNCED_OBJECTS.values()
    }
    for s in synced.values():
        wire_des = {w["unique_id"]: w["designator"] for w in wires.values()}
        s["wires"] = [wire_des.get(u, u) for u in s.pop("wire_uids")]
        if "drain_wires" in s:
            s["drain_wires"] = [wire_des.get(u, u) for u in s["drain_wires"]]
        s["connection_point"] = (
            cp_by_uid.get(holder.get(s["unique_id"], "")) or {}
        ).get("designator")
        synced_lists[s.pop("kind")].append(s)

    by_des = lambda items: sorted(items, key=lambda o: o.get("designator") or "")
    graphics = sheet_graphics(records)
    return {
        "file_path": str(Path(file_path).resolve()),
        "summary": {
            "connector_count": len(connectors),
            "connection_point_count": len(cps),
            "bundle_count": len(bundles),
            "covering_count": len(coverings),
            "layout_label_count": len(labels),
            "wire_count": len(wires),
            "unrouted_wire_count": len(unrouted),
            "note_count": len(graphics["notes"]),
            "picture_count": len(graphics["pictures"]),
        },
        "connectors": by_des(connectors.values()),
        "connection_points": by_des(cps.values()),
        "bundles": by_des(bundles.values()),
        "coverings": by_des(coverings.values()),
        "layout_labels": by_des(labels.values()),
        "wires": by_des(wires.values()),
        "unrouted_wires": sorted(unrouted),
        "empty_physical_views": empty_physical_views(connectors.values()),
        "embedded_3d_models": _embedded_models(records),
        "texts_at_origin": texts_at_origin(
            connectors.values(),
            cps.values(),
            bundles.values(),
            coverings.values(),
            labels.values(),
        ),
        **{k: by_des(v) for k, v in synced_lists.items()},
        # Sheet graphics: notes, frames, pictures, texts and lines the sheet owns
        **graphics,
        "document_parameters": document_parameters(records),
        "sheet": sheet_size(records),
        **document_settings(records),
    }


# Standard sheet sizes (DXP units, landscape) by TSheetStyle ordinal
SHEET_SIZES = {0: (1150, 760), 1: (1550, 1110), 2: (2230, 1570), 3: (3150, 2230), 4: (4460, 3150),
               5: (950, 750), 6: (1500, 950), 7: (2000, 1500), 8: (3200, 2000), 9: (4200, 3200),
               10: (1100, 850), 11: (1400, 850), 12: (1700, 1100)}


def sheet_size(records: list[dict[str, str]]) -> dict[str, Any] | None:
    """The drawing's sheet (its header record, RECORD 105 in a layout drawing): size and
    border margin in DXP units; None when the style is unknown."""
    head = next((r for r in records if r.get("RECORD") in ("105", "31")), None)
    if head is None:
        return None
    style = int(head.get("SheetStyle", 0) or 0)
    if head.get("UseCustomSheet") == "T":
        w, h = int(head.get("CustomX", 0) or 0), int(head.get("CustomY", 0) or 0)
    elif style in SHEET_SIZES:
        w, h = SHEET_SIZES[style]
        if head.get("WorkspaceOrientation") == "1":
            w, h = h, w
    else:
        return None
    margin = int(head.get("CustomMarginWidth", 20) or 20) if head.get("UseCustomSheet") == "T" else 20
    return {"style": style, "width": w, "height": h, "margin": margin}


# --- Edit spec ---------------------------------------------------------------
# edit_harness_layout sends one record per line to ExecuteEditHarnessLayout
# (harness_layout.pas). Coordinates are mils, lengths internal coords; an
# empty field keeps the current value. References to objects created in the
# same run are 'DES:<designator>', all others UniqueIDs.

CP_STYLE_IDS = {name: idx for idx, name in CP_STYLES.items()}
# Connector views: "physical" = picture of the footprint's 3D model (Altium
# renders it), "symbol" = the schematic symbol
CONNECTOR_VIEWS = ("physical", "symbol")
# Designator of a new connection point, from the point (mils); Altium puts
# it near the sheet origin. About where imported connection points have it.
CP_DESIGNATOR_OFFSET = (200, 400)
# A designator further than this from its connection point (mils) was left
# behind by an earlier move and is put back at CP_DESIGNATOR_OFFSET
CP_DESIGNATOR_MAX_OFFSET = 1500


def compare_bundle_content(
    layout: dict[str, Any], altium_bundles: list[dict[str, Any]]
) -> list[str]:
    """Differences between the wires parse_ldrdoc routes through each bundle and
    the wires Altium itself holds in it (bridge command layout_bundle_content:
    [{"unique_id", "lines": [{"name", "wires"}]}]). A cable counts as its wires.
    The objects of a cable drawn several times with one designator (case
    ignored) are one cable: its wires are theirs together, and a wire of several
    cables belongs to the first. Empty when they agree."""
    cable_wires: dict[str, set[str]] = defaultdict(set)
    taken: set[str] = set()
    for name in sorted({c["designator"].lower() for c in layout.get("cables", [])}, key=ALNUM):
        for c in layout["cables"]:
            if c["designator"].lower() == name:
                cable_wires[name] |= set(c.get("wires", [])) - taken
        taken |= cable_wires[name]
    ours: dict[str, tuple[str, set[str]]] = {}
    for b in layout.get("bundles", []):
        wires = set(b.get("wires", []))
        for c in b.get("cables", []):
            wires |= cable_wires.get(c.lower(), set())
        ours[b["unique_id"]] = (b["designator"] or b["unique_id"], wires)
    problems = []
    seen = set()
    for ab in altium_bundles:
        uid = ab.get("unique_id", "")
        seen.add(uid)
        theirs: set[str] = set()
        for line in ab.get("lines", []):
            theirs |= set(line.get("wires") or [line.get("name", "")])
        if uid not in ours:
            problems.append(f"bundle {uid}: in Altium's drawing, not in the saved file")
            continue
        name, mine = ours[uid]
        if mine != theirs:
            parts = []
            if theirs - mine:
                parts.append(f"Altium also routes {', '.join(sorted(theirs - mine))}")
            if mine - theirs:
                parts.append(f"Altium does not route {', '.join(sorted(mine - theirs))}")
            problems.append(f"bundle {name}: {'; '.join(parts)}")
    for uid in set(ours) - seen:
        problems.append(f"bundle {ours[uid][0]}: in the saved file, not in Altium's drawing")
    return problems


def compare_wire_lengths(
    layout: dict[str, Any], altium_lengths: list[dict[str, Any]]
) -> tuple[int, list[str]]:
    """Differences between each wire's length in parse_ldrdoc output (route length,
    and total for its length type) and Altium's own (bridge command
    layout_bundle_content: [{"wire", "total", "routed"}] in internal units, one entry
    per bundle the wire runs through). Returns (wires compared, problems)."""
    by_name = {w["designator"]: w for w in layout.get("wires", [])}
    theirs: dict[str, tuple[int, int]] = {}
    for entry in altium_lengths:
        theirs.setdefault(entry.get("wire", ""), (int(entry["total"]), int(entry["routed"])))

    def coords(length: dict[str, float] | None) -> int | None:
        return None if length is None else round(length["mils"] * COORD_PER_MIL)

    problems = []
    for name, (total, routed) in sorted(theirs.items()):
        w = by_name.get(name)
        if w is None:
            problems.append(f"wire {name}: has a length in Altium, not in the saved file")
            continue
        mine_routed, mine_total = coords(w.get("routed_length")), coords(w.get("length"))
        if mine_routed is None:
            problems.append(
                f"wire {name}: Altium routes it ({coord_to_mm(routed)} mm), "
                "the saved file reads as unrouted"
            )
        elif mine_routed != routed:
            problems.append(
                f"wire {name}: route length {coord_to_mm(mine_routed)} mm, "
                f"Altium {coord_to_mm(routed)} mm"
            )
        elif mine_total != total:
            problems.append(
                f"wire {name}: length ({w.get('length_type')}) "
                f"{None if mine_total is None else coord_to_mm(mine_total)} mm, "
                f"Altium {coord_to_mm(total)} mm"
            )
    return len(theirs), problems


def unrouted_reasons(layout: dict[str, Any]) -> dict[str, str]:
    """Why a wire of parse_ldrdoc output is unrouted, where it is not just a
    missing bundle path (twisted wires that share no bundle)."""
    return {
        w["designator"]: w["unrouted_reason"]
        for w in layout.get("wires", [])
        if w.get("unrouted_reason")
    }


def check_wire_lengths(
    layout: dict[str, Any], expected: dict[str, float], tolerance_mm: float = 0.5
) -> dict[str, Any]:
    """Compare each wire's total length (as Altium computes it for its length type:
    routed + offset, user or fixed) with expected lengths in mm, e.g. cut lengths
    from a 3D model. Returns the wires outside the tolerance, the expected wires the
    layout lacks or has unrouted, and how many matched."""
    by_name = {w["designator"]: w for w in layout.get("wires", [])}
    mismatches, missing, unrouted = [], [], []
    matched = 0
    for name, mm in expected.items():
        w = by_name.get(name)
        if w is None:
            missing.append(name)
            continue
        total = (w.get("length") or {}).get("mm")
        if total is None:
            unrouted.append(name)
            continue
        diff = round(total - float(mm), 3)
        if abs(diff) > tolerance_mm:
            mismatches.append(
                {
                    "wire": name,
                    "expected_mm": float(mm),
                    "layout_mm": total,
                    "difference_mm": diff,
                    "length_type": w.get("length_type"),
                    "route": w.get("route", []),
                }
            )
        else:
            matched += 1
    return {
        "tolerance_mm": tolerance_mm,
        "checked": len(expected),
        "matched": matched,
        "mismatches": mismatches,
        "missing_wires": missing,
        "unrouted_wires": unrouted,
        "ok": not (mismatches or missing or unrouted),
    }


def _mils(point: dict[str, float]) -> tuple[int, int]:
    return round(point["x"] * 10), round(point["y"] * 10)


def _orientation_index(value: Any) -> int:
    """0-3 from an orientation in degrees (0, 90, 180, 270)."""
    deg = int(value)
    if deg % 90:
        raise ValueError(f"orientation must be a multiple of 90 degrees, got {value}")
    return deg // 90 % 4


def _rotate(dx: int, dy: int, quarter_turns: int) -> tuple[int, int]:
    """(dx, dy) turned counter-clockwise by quarter_turns x 90 degrees."""
    for _ in range(quarter_turns % 4):
        dx, dy = -dy, dx
    return dx, dy


def _rendered_main_view(views: list[dict[str, Any]]) -> bool:
    """True when a connector has a rendered main physical view (shown or not)."""
    return any(
        v["type"] == "ePhysicalView" and v["main"] and v.get("image") for v in views
    )


def _shows_unrendered_view(views: list[dict[str, Any]]) -> bool:
    """True when a physical view is shown without any picture: Altium's
    SchHarnessComponent.GetState_OwnBoundingRectangle raises a .NET error on it (once the
    connector's wires are routed, and when the file is opened)."""
    return any(
        v.get("type") == "ePhysicalView" and not v.get("hidden") and not v.get("image")
        for v in views
    )


def texts_at_origin(*groups: Iterable[dict[str, Any]]) -> list[str]:
    """Shown texts ("<designator>.<text name>") of connectors, connection points,
    bundles, coverings and layout labels that sit at the sheet origin: a text
    Altium created without a place (a new bundle's name and length, texts an
    update from the library re-created). Such a text stretches the Draftsman
    layout view down to the corner; place it with edit_harness_layout texts."""
    found = []
    for group in groups:
        for obj in group:
            for name, text in (obj.get("texts") or {}).items():
                if not text.get("hidden") and not text.get("x") and not text.get("y"):
                    found.append(f"{obj.get('designator') or obj.get('unique_id')}.{name}")
    return sorted(found)


def empty_physical_views(connectors: Iterable[dict[str, Any]]) -> list[str]:
    """Designators of connectors whose shown physical view stores a picture without the
    part (image.empty: Altium drew only an outline box or nothing; it keeps such a
    picture until the view is rendered again) or no picture at all (Altium raises a .NET
    error on it)."""
    return sorted(
        {
            c.get("designator") or ""
            for c in connectors
            for v in c.get("views", [])
            if v.get("type") == "ePhysicalView"
            and not v.get("hidden")
            and (not v.get("image") or v["image"].get("empty"))
        },
        key=lambda d: (len(d), d),
    )


def _shows_physical(views: list[dict[str, Any]]) -> bool:
    """True when a connector is drawn as its physical view, not its symbol."""
    return any(
        v["type"] == "ePhysicalView"
        and v["main"]
        and v.get("image")
        and not v.get("hidden")
        for v in views
    )


def _flag(value: Any) -> str:
    if value is None:
        return ""
    return "1" if bool(value) else "0"


def _text_records(
    ref: str,
    texts: Any,
    owner: str,
    errors: list[str],
    known: dict[str, Any] | None = None,
) -> list[list[Any]]:
    """TEXT records placing or hiding texts of one object. texts is {name:
    [x, y] or {"x", "y", "hidden", "justification"}} in mils; names as Altium's
    script names them (Designator, Comment, Length, or a parameter name), any
    case. A placed text is justified bottom-left (x, y is its bottom-left
    corner) unless a justification (TEXT_JUSTIFICATIONS) is given: a text
    mirrored with its owner is otherwise justified right. known: the object's
    texts from parse_ldrdoc, to check the names against."""
    if not texts:
        return []
    if not isinstance(texts, dict):
        errors.append(f"{owner}: texts must be {{name: [x, y] or {{x, y, hidden}}}}")
        return []
    names = {n.lower(): n for n in known or {}}
    records: list[list[Any]] = []
    for name, pos in texts.items():
        name = str(name).strip()
        just = None
        if isinstance(pos, dict):
            x, y, hidden = pos.get("x"), pos.get("y"), pos.get("hidden")
            just = pos.get("justification")
        elif isinstance(pos, (list, tuple)) and len(pos) == 2:
            (x, y), hidden = pos, None
        else:
            x = y = hidden = None
        if (
            not name
            or (x is None) != (y is None)
            or (x is None and hidden is None and just is None)
        ):
            errors.append(f"{owner}: text '{name}' needs [x, y] or {{x, y, hidden}}")
            continue
        if known is not None and name.lower() not in names:
            errors.append(f"{owner}: no text '{name}' (has {sorted(known)})")
            continue
        if just is None:
            just_id = "" if x is None else 0
        elif str(just).lower() in TEXT_JUSTIFICATIONS:
            just_id = TEXT_JUSTIFICATIONS.index(str(just).lower())
        else:
            errors.append(
                f"{owner}: text '{name}': justification must be one of "
                f"{list(TEXT_JUSTIFICATIONS)}"
            )
            continue
        records.append(
            [
                "TEXT",
                ref,
                names.get(name.lower(), name),
                "" if x is None else int(x),
                "" if y is None else int(y),
                _flag(hidden),
                just_id,
            ]
        )
    return records


NEW_BUNDLE_TEXT_GAP = 30  # mils between a bundle line and its name / length


def _new_bundle_label_texts(points: list[int]) -> dict[str, dict[str, Any]]:
    """Default Designator and Length places of a new bundle (flat points, mils):
    at the middle of its longest segment (a horizontal one on a tie), the name
    just above and the length just below a horizontal one, both right of any
    other (name over length)."""
    segs = [
        (points[i], points[i + 1], points[i + 2], points[i + 3])
        for i in range(0, len(points) - 2, 2)
    ]
    ax, ay, zx, zy = max(
        segs, key=lambda s: ((s[2] - s[0]) ** 2 + (s[3] - s[1]) ** 2, s[1] == s[3])
    )
    mx, my = round((ax + zx) / 2), round((ay + zy) / 2)
    gap = NEW_BUNDLE_TEXT_GAP
    if ay == zy:
        return {
            "Designator": {"x": mx, "y": my + gap, "justification": "bottom_center"},
            "Length": {"x": mx, "y": my - gap, "justification": "top_center"},
        }
    return {
        "Designator": {"x": mx + gap, "y": my + gap // 3, "justification": "bottom_left"},
        "Length": {"x": mx + gap, "y": my - gap // 3, "justification": "top_left"},
    }


def _follow_end(points: list[int], at_start: bool, x: int, y: int) -> list[int]:
    """Bundle points (flat, mils) with one end moved to (x, y). The vertex next
    to it moves along the segment's axis, so a straight end segment stays
    straight (horizontal or vertical) when the bundle has a bend."""
    pts = list(points)
    n = len(pts) // 2
    end = 0 if at_start else n - 1
    nxt = 1 if at_start else n - 2
    old_x, old_y = pts[2 * end], pts[2 * end + 1]
    if n >= 3:
        if pts[2 * nxt + 1] == old_y:  # horizontal end segment
            pts[2 * nxt + 1] = y
        elif pts[2 * nxt] == old_x:  # vertical end segment
            pts[2 * nxt] = x
    pts[2 * end], pts[2 * end + 1] = x, y
    return pts


def _merge_bundle_edits(
    layout: dict[str, Any],
    merges: list[dict[str, Any]] | None,
    keyed: Any,
    errors: list[str],
) -> dict[str, list[Any]]:
    """Deletions, bundle edits and covering edits that join two bundles
    through the connection point between them, when it holds nothing (a bend
    left by a re-branch). A merge names {"connection_point": cp} (the two
    bundles at it) or {"bundles": [first, second]} (sharing a point). The
    first bundle stays (designator, comment, texts) and is drawn over both;
    the second and the point are deleted. Its length is the sum of both when
    either was set manually, else computed from the drawing. Coverings on the
    second bundle cover the first instead."""
    out: dict[str, list[Any]] = {"delete": [], "bundles": [], "coverings": [], "warnings": []}
    if not merges:
        return out
    cps = keyed(layout["connection_points"])
    bundles = keyed(layout["bundles"])
    by_uid = {b["unique_id"]: b for b in layout["bundles"]}

    def name(b: dict[str, Any]) -> str:
        return b["designator"] or b["unique_id"]

    for m in merges:
        if not isinstance(m, dict):
            errors.append(f"merge_bundles entries must be objects: {m!r}")
            continue
        if m.get("connection_point"):
            cp = cps.get(str(m["connection_point"]).strip())
            if cp is None:
                errors.append(f"merge_bundles: no connection point {m['connection_point']!r}")
                continue
            pair = [
                b
                for b in layout["bundles"]
                if cp["unique_id"] in (b["end1_uid"], b["end2_uid"])
            ]
        else:
            names = m.get("bundles") or []
            pair = [bundles.get(str(n).strip()) for n in names]
            if len(names) != 2 or None in pair:
                errors.append(f"merge_bundles: bundles must name two bundles: {names!r}")
                continue
            shared = {pair[0]["end1_uid"], pair[0]["end2_uid"]} & {
                pair[1]["end1_uid"],
                pair[1]["end2_uid"],
            }
            cp = next(
                (c for c in layout["connection_points"] if c["unique_id"] in shared), None
            )
            if cp is None:
                errors.append(
                    f"merge_bundles: {name(pair[0])} and {name(pair[1])} share no "
                    "connection point"
                )
                continue
        label = cp["designator"] or cp["unique_id"]
        if len(pair) != 2:
            errors.append(
                f"merge_bundles: connection point {label} joins {len(pair)} bundles, not 2"
            )
            continue
        if cp.get("objects"):
            errors.append(
                f"merge_bundles: connection point {label} holds {cp['objects']}; "
                "only an empty point can be merged away"
            )
            continue
        first, second = pair
        if first["unique_id"] == second["unique_id"]:
            errors.append(f"merge_bundles: {name(first)} would merge with itself")
            continue
        p1 = [round(v * 10) for v in first["points"]]
        p2 = [round(v * 10) for v in second["points"]]
        # first ends at the point, second starts there
        if first["end1_uid"] == cp["unique_id"]:
            p1 = [v for i in range(len(p1) - 2, -1, -2) for v in p1[i : i + 2]]
        if second["end2_uid"] == cp["unique_id"]:
            p2 = [v for i in range(len(p2) - 2, -1, -2) for v in p2[i : i + 2]]
        points = p1 + p2[2:]
        # A point where the line runs straight on is no vertex
        n = len(p1) // 2 - 1
        if 0 < n < len(points) // 2 - 1:
            (ax, ay), (bx, by), (cx, cy) = (points[2 * k : 2 * k + 2] for k in (n - 1, n, n + 1))
            if (ax == bx == cx) or (ay == by == cy):
                points = points[: 2 * n] + points[2 * n + 2 :]
        edit: dict[str, Any] = {"unique_id": first["unique_id"], "points": points}
        if first["length_set_manually"] or second["length_set_manually"]:
            edit["length_mm"] = round(first["length"]["mm"] + second["length"]["mm"], 3)
        out["bundles"].append(edit)
        out["delete"] += [second["unique_id"], cp["unique_id"]]
        if lost := lost_with(cp):
            out["warnings"].append(
                f"connection point {label}, which the merge deletes, carries {lost}: gone "
                "with it unless set on another point"
            )
        merged = {second["unique_id"], second["designator"], cp["unique_id"], cp["designator"]} - {""}
        for cov in layout.get("coverings", []):
            items = cov.get("items", [])
            if not merged & set(items):
                continue
            keep = [i for i in items if i not in merged]
            refs = []
            for item in keep:
                b = bundles.get(item) or by_uid.get(item)
                if b is None:
                    errors.append(
                        f"merge_bundles: covering {cov['designator'] or cov['unique_id']} "
                        f"also covers {item!r}, which is no bundle; edit it by hand"
                    )
                    refs = None
                    break
                refs.append(b["unique_id"])
            if refs is None:
                continue
            if first["unique_id"] not in refs:
                refs.append(first["unique_id"])
            out["coverings"].append({"unique_id": cov["unique_id"], "bundles": refs})
        for w in layout.get("wires", []):
            if set(w.get("via_bundles") or []) & merged:
                out["warnings"].append(
                    f"wire {w['designator']}: its manual route names "
                    f"{name(second)}, which the merge deletes; route it again in Altium"
                )
    return out


def build_layout_spec(
    layout: dict[str, Any],
    connectors: list[dict[str, Any]] | None = None,
    connection_points: list[dict[str, Any]] | None = None,
    bundles: list[dict[str, Any]] | None = None,
    coverings: list[dict[str, Any]] | None = None,
    layout_labels: list[dict[str, Any]] | None = None,
    delete: list[str] | None = None,
    wires: list[dict[str, Any]] | None = None,
    notes: list[dict[str, Any]] | None = None,
    note_updates: list[dict[str, Any]] | None = None,
    move_objects: list[dict[str, Any]] | None = None,
    copy_region: list[dict[str, Any]] | None = None,
    merge_bundles: list[dict[str, Any]] | None = None,
    length_unit: str | None = None,
    sheet_style: str | None = None,
) -> dict[str, Any]:
    """Spec records for edit_harness_layout from the parse_ldrdoc() output of
    the saved drawing and the requested changes.

    notes / note_updates / move_objects / copy_region edit the drawing's own
    graphics (sheet_spec); delete also takes their unique ids. merge_bundles
    joins two bundles through a connection point that holds nothing
    (_merge_bundle_edits).

    Returns {"records": [[field, ...], ...], "errors": [...], "warnings": [...],
    "pin_memory": [PINMEM records, for every run that repairs connection point pins],
    "render_problems": {connector uid: why its pins could not be given back after a
    render}, "expect": {"bundles": {bundle uid (new: designator): [from_cp, to_cp]},
    "views": {connector: view}, "wire_lengths": {wire: mm or None}}}, connection
    points by UniqueID (new: DES:<designator>). Records are only usable when
    errors is empty. Objects are named by designator, or by unique_id when they
    have none or share it with others (unnamed 'B?' bundles): a shared designator
    is an error; coordinates are mils, lengths mm.
    """
    errors: list[str] = []
    warnings: list[str] = []
    view_records: list[list[Any]] = []
    # connector designator -> view rotation in degrees
    expect_view_angles: dict[str, float] = {}
    expect_views: dict[str, str] = {}

    conns = {c["designator"]: c for c in layout["connectors"]}

    def shared(items: list[dict[str, Any]]) -> set[str]:
        """Designators several objects carry (unnamed ones, e.g. 'B?')."""
        seen: set[str] = set()
        dup: set[str] = set()
        for o in items:
            if o.get("designator"):
                (dup if o["designator"] in seen else seen).add(o["designator"])
        return dup

    def keyed(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Objects by UniqueID and by designator, except shared designators."""
        dup = shared(items)
        table = {o["unique_id"]: o for o in items}
        table.update(
            {
                o["designator"]: o
                for o in items
                if o.get("designator") and o["designator"] not in dup
            }
        )
        return table

    shared_names = set().union(
        *(
            shared(layout[kind])
            for kind in ("connection_points", "bundles", "coverings", "layout_labels")
        )
    )

    def ambiguous(name: Any) -> bool:
        """True, with an error, when name is a designator several objects share."""
        name = str(name or "").strip()
        if name in shared_names:
            errors.append(
                f"'{name}' names several objects; give the one meant by its unique_id"
            )
            return True
        return False

    cps = keyed(layout["connection_points"])
    # A no-connect at a wire end (a free end, e.g. a loose contact) is held like a splice
    held = {
        o["designator"]: o
        for o in [
            *layout["connectors"],
            *layout.get("splices", []),
            *layout.get("no_connects", []),
        ]
    }
    holder = {
        obj: cp for cp in layout["connection_points"] for obj in cp.get("objects", [])
    }
    pin_plan = PinPlan(layout)
    shield_plan = ShieldPlan(layout)
    expect_parameters: dict[str, dict[str, Any]] = {}  # point -> parameters set / gone

    existing_bundles = keyed(layout["bundles"])
    existing_coverings = keyed(layout["coverings"])
    existing_labels = keyed(layout["layout_labels"])

    def item_key(item: dict[str, Any]) -> str:
        """The designator, or the unique_id when there is none or the
        designator is shared."""
        des = str(item.get("designator") or "").strip()
        uid = str(item.get("unique_id") or "").strip()
        return uid if uid and (not des or des in shared_names) else des or uid

    # Sheet graphics (notes, frames, pictures, texts) by UniqueID
    graphics = {
        g["unique_id"]: g
        for key in ("notes", "frames", "pictures", "texts", "lines")
        for g in layout.get(key, [])
        if g.get("unique_id")
    }

    # Bundles merged through a connection point holding nothing: the CP and
    # the second bundle are deleted, the first one redrawn over both
    merge = _merge_bundle_edits(layout, merge_bundles, keyed, errors)
    delete = [*(delete or []), *merge["delete"]]
    bundles = [*(bundles or []), *merge["bundles"]]
    coverings = [*(coverings or []), *merge["coverings"]]
    warnings.extend(merge["warnings"])

    # Deletions first: what they remove cannot be edited or followed
    deleted: set[str] = set()  # unique ids
    delete_records: list[list[Any]] = []
    for ref in delete or []:
        ref = str(ref).strip()
        if ref in graphics:
            delete_records.append(["DELETE", ref])
            continue
        if ambiguous(ref):
            continue
        obj = (
            existing_bundles.get(ref)
            or existing_coverings.get(ref)
            or existing_labels.get(ref)
            or cps.get(ref)
        )
        if obj is None:
            errors.append(
                f"delete: no bundle, covering, label, connection point, note, "
                f"picture, frame or text '{ref}'"
            )
            continue
        if ref in cps:
            live_objs = [o for o in cps[ref].get("objects", []) if o in held]
            live_objs += shield_plan.on(cps[ref]["unique_id"])
            if live_objs:
                errors.append(
                    f"delete: connection point '{ref}' holds {live_objs}; "
                    "assign them to another connection point first"
                )
                continue
        deleted.add(obj["unique_id"])
        delete_records.append(["DELETE", obj["unique_id"]])

    # Final position (mils) of every connection point, by UniqueID (new ones:
    # DES:<designator>, as the script finds them)
    cp_pos: dict[str, tuple[int, int]] = {}
    for cp in layout["connection_points"]:
        if cp["unique_id"] not in deleted:
            cp_pos[cp["unique_id"]] = _mils(cp["location"])
    cp_moves: dict[str, dict[str, Any]] = {}  # cp uid -> {x, y, des_x, des_y}

    def move_cp(cp: dict[str, Any], x: int, y: int, des_pos: Any = None) -> None:
        old_x, old_y = _mils(cp["location"])
        des = cp.get("designator_location")
        if des_pos:
            dx, dy = int(des_pos[0]), int(des_pos[1])
        elif des:
            dx, dy = _mils(des)
            dx, dy = x + dx - old_x, y + dy - old_y
            if max(abs(dx - x), abs(dy - y)) > CP_DESIGNATOR_MAX_OFFSET:
                dx, dy = x + CP_DESIGNATOR_OFFSET[0], y + CP_DESIGNATOR_OFFSET[1]
        else:
            dx, dy = x + CP_DESIGNATOR_OFFSET[0], y + CP_DESIGNATOR_OFFSET[1]
        cp_moves[cp["unique_id"]] = {"x": x, "y": y, "des_x": dx, "des_y": dy}
        cp_pos[cp["unique_id"]] = (x, y)

    connector_records: list[list[Any]] = []
    text_records: list[list[Any]] = []
    cp_records: list[list[Any]] = []
    assign_records: list[list[Any]] = []
    cp_assoc_records: list[list[Any]] = []
    param_records: list[list[Any]] = []
    # Connection points given a position explicitly
    placed_cps = set()
    for c in connection_points or []:
        if "x" in c or "y" in c:
            cp = cps.get(item_key(c))
            placed_cps.add(cp["unique_id"] if cp else item_key(c))

    for item in connectors or []:
        des = item_key(item)
        conn = conns.get(des)
        if conn is None:
            errors.append(f"connector '{des}' not found in the layout drawing")
            continue
        old_x, old_y = conn["location"]["x"] * 10, conn["location"]["y"] * 10
        x = int(item.get("x", round(old_x)))
        y = int(item.get("y", round(old_y)))
        try:
            ori = (
                _orientation_index(item["orientation"])
                if item.get("orientation") is not None
                else conn["orientation"] // 90
            )
        except ValueError as e:
            errors.append(f"connector '{des}': {e}")
            continue
        mirror = item.get("mirrored")
        view = item.get("view")
        if view is not None:
            view = str(view).lower()
            if view not in CONNECTOR_VIEWS:
                errors.append(
                    f"connector '{des}': view must be one of {sorted(CONNECTOR_VIEWS)}"
                )
                continue
            if (view == "physical") != _shows_physical(conn["views"]) or (
                view == "symbol" and _shows_unrendered_view(conn["views"])
            ):
                # render: no view to show yet, Altium must render one
                render = view == "physical" and not _rendered_main_view(conn["views"])
                view_records.append(["VIEW", conn["unique_id"], view, _flag(render)])
            expect_views[des] = view
        if item.get("view_rotation") is not None:
            try:
                angle = round(float(item["view_rotation"]) % 360, 6)
            except (TypeError, ValueError):
                errors.append(f"connector '{des}': view_rotation must be degrees")
                continue
            if not conn["views"] and view != "physical":
                errors.append(f"connector '{des}': view_rotation needs a physical view")
                continue
            view_records.append(["VIEWANGLE", conn["unique_id"], angle])
            expect_view_angles[des] = angle
        # A connector's hidden parameters can be shown too: names unchecked
        text_records += _text_records(
            conn["unique_id"], item.get("texts"), f"connector '{des}'", errors
        )
        if not {"x", "y", "orientation", "mirrored"} & item.keys():
            continue
        connector_records.append(
            ["CONNECTOR", conn["unique_id"], x, y, ori, _flag(mirror)]
        )
        # Its own connection point travels with it (Altium leaves it
        # elsewhere): same offset, turned with the connector
        # (a split connector: all of its points; "connection_point" places the
        # one get_harness_data reports)
        reported = cps.get(conn.get("connection_point") or "")
        others = [
            cps[u] for u in pin_plan.before.get(conn["unique_id"], {})
            if cps[u] is not reported and u not in deleted
        ]
        if reported is None and len(others) == 1:
            reported, others = others[0], []  # a point without a name of its own
        if reported is None and item.get("connection_point"):
            warnings.append(
                f"connector '{des}': connection_point x, y not used: "
                + (
                    "it is on several points without a name of their own; place them in "
                    "connection_points by unique_id"
                    if others
                    else "no connection point holds it"
                )
            )
        for own in [reported, *others]:
            target = item.get("connection_point") if own is reported else None
            if own is None or own["unique_id"] in placed_cps:
                continue
            if len(own.get("objects", [])) > 1 and not target:
                warnings.append(
                    f"connector '{des}': connection point {own['designator']} also holds "
                    f"{[o for o in own['objects'] if o != des]}; not moved"
                )
                continue
            if target:
                cx, cy = int(target["x"]), int(target["y"])
            else:
                cpx, cpy = _mils(own["location"])
                dx, dy = cpx - round(old_x), cpy - round(old_y)
                if mirror is not None and bool(mirror) != conn["mirrored"]:
                    dx = -dx
                dx, dy = _rotate(dx, dy, ori - conn["orientation"] // 90)
                cx, cy = x + dx, y + dy
            move_cp(own, cx, cy)

    for item in connection_points or []:
        des = item_key(item)
        if ambiguous(des):
            continue
        cp = cps.get(des)
        if cp is not None and cp["unique_id"] in deleted:
            errors.append(f"connection point '{des}' is both edited and deleted")
            continue
        style = item.get("style")
        if style is not None and str(style).lower() not in CP_STYLE_IDS:
            errors.append(
                f"connection point '{des}': style must be one of {sorted(CP_STYLE_IDS)}"
            )
            continue
        style_id = "" if style is None else CP_STYLE_IDS[str(style).lower()]
        try:
            ori = (
                ""
                if item.get("orientation") is None
                else _orientation_index(item["orientation"])
            )
        except ValueError as e:
            errors.append(f"connection point '{des}': {e}")
            continue
        des_pos = item.get("designator_pos")
        if cp is None:
            if not des or "x" not in item or "y" not in item:
                errors.append(
                    f"new connection point '{des}' needs a designator, x and y"
                )
                continue
            x, y = int(item["x"]), int(item["y"])
            dx, dy = (
                (int(des_pos[0]), int(des_pos[1]))
                if des_pos
                else (x + CP_DESIGNATOR_OFFSET[0], y + CP_DESIGNATOR_OFFSET[1])
            )
            show = _flag(item.get("show_name"))
            cp_records.append(["CPOINT", "", des, x, y, style_id, show, ori, dx, dy])
            ref = f"DES:{des}"
            cp_pos[ref] = (x, y)
        else:
            if "x" in item or "y" in item or des_pos:
                cur_x, cur_y = cp_pos[cp["unique_id"]]
                x, y = int(item.get("x", cur_x)), int(item.get("y", cur_y))
                move_cp(cp, x, y, des_pos)
            mv = cp_moves.get(cp["unique_id"])
            new_des = str(item.get("new_designator") or "").strip()
            cp_records.append(
                [
                    "CPOINT",
                    cp["unique_id"],
                    new_des,
                    *((mv["x"], mv["y"]) if mv else ("", "")),
                    style_id,
                    _flag(item.get("show_name")),
                    ori,
                    *((mv["des_x"], mv["des_y"]) if mv else ("", "")),
                ]
            )
            ref = cp["unique_id"]
        text_records += _text_records(
            ref,
            item.get("texts"),
            f"connection point '{des}'",
            errors,
            None if cp is None else known_texts(cp, item),
        )
        recs, wanted_params, bad_params, param_notes = parameter_edits(
            item, ref, cp, f"connection point '{des}'"
        )
        param_records += recs
        if wanted_params:
            before = expect_parameters.get(ref)
            expect_parameters[ref] = (
                merge_expected(before, wanted_params) if before else wanted_params
            )
        errors += bad_params
        warnings += param_notes
        point_pins: dict[str, Any] = {}  # connector uid -> pins named for this point
        named_pins = item.get("pins") or {}
        if not isinstance(named_pins, dict):
            errors.append(
                f"connection point '{des}': pins must be {{connector: [pins] or \"all\"}}"
            )
            named_pins = {}
        for conn_name, wanted in named_pins.items():
            conn_uid, why = pin_plan.find_connector(str(conn_name))
            if conn_uid is None:
                errors.append(f"connection point '{des}': pins: {why}")
            else:
                point_pins[conn_uid] = wanted
        for obj_des in item.get("objects") or []:
            obj = held.get(obj_des)
            shield_uid = None if obj is not None else shield_plan.find(obj_des)[0]
            if shield_uid is not None:
                if ref not in shield_plan.points[shield_uid]:
                    errors.append(
                        f"connection point '{des}': '{obj_des}' is a shield; name it in "
                        '"shields"'
                    )
                continue
            if obj is None:
                errors.append(
                    f"connection point '{des}': no connector, splice or no-connect "
                    f"'{obj_des}'"
                )
                continue
            if obj["unique_id"] in point_pins:
                continue
            if pin_plan.split(obj["unique_id"]):
                where = ", ".join(map(pin_plan.name, pin_plan.points[obj["unique_id"]]))
                errors.append(
                    f"connection point '{des}': connector '{obj_des}' is split over {where}; "
                    f"name its pins for this point (\"pins\": {{\"{obj_des}\": [...]}}, or "
                    '"all" to put the whole connector here)'
                )
                continue
            if obj["unique_id"] in pin_plan.freed:
                # split until an earlier entry released one of its points: all its
                # pins, the released ones too, whichever point still holds the rest
                why = pin_plan.assign(obj["unique_id"], ref, "all")
                if why:
                    errors.append(f"connection point '{des}': {why}")
                continue
            if obj["unique_id"] in pin_plan.claimed:
                errors.append(
                    f"connection point '{des}': {obj_des} is assigned both whole (objects) and by pins"
                )
                continue
            old = holder.get(obj_des)
            if (
                old is not None
                and cp is not None
                and old["unique_id"] == cp["unique_id"]
            ):
                continue
            if old is not None:
                assign_records.append(
                    ["CPUNASSIGN", old["unique_id"], obj["unique_id"]]
                )
            assign_records.append(["CPASSIGN", ref, obj["unique_id"]])
            holder[obj_des] = cp or {"unique_id": ref, "designator": des}
            if obj["unique_id"] in pin_plan.pins:
                why = pin_plan.move_whole(obj["unique_id"], ref)
                if why:
                    errors.append(f"connection point '{des}': {why}")
        for obj_des in item.get("release") or []:
            obj = held.get(obj_des)
            if obj is None and shield_plan.release(obj_des, ref):
                continue
            old = holder.get(obj_des)
            if obj is not None and ref in pin_plan.points.get(obj["unique_id"], {}):
                old = cp or {"unique_id": ref}  # one of the points of a split connector
                pin_plan.release(obj["unique_id"], ref)
            if old is None or cp is None or old["unique_id"] != cp["unique_id"]:
                errors.append(f"connection point '{des}': does not hold '{obj_des}'")
                continue
            obj_uid = obj["unique_id"] if obj is not None else obj_des
            assign_records.append(["CPUNASSIGN", old["unique_id"], obj_uid])
            if (holder.get(obj_des) or {}).get("unique_id") == old["unique_id"]:
                holder.pop(obj_des)
        named_shields = item.get("shields") or []
        if not isinstance(named_shields, (list, tuple)):
            errors.append(f"connection point '{des}': shields must be a list")
            named_shields = []
        for name in named_shields:
            why = shield_plan.assign(name, ref)
            if why:
                errors.append(f"connection point '{des}': {why}")
        for conn_uid, wanted in point_pins.items():
            why = pin_plan.assign(conn_uid, ref, wanted)
            if why:
                errors.append(f"connection point '{des}': {why}")
        if "associated_parts" in item and item["associated_parts"] is not None:
            parts = item["associated_parts"]
            if not isinstance(parts, list):
                errors.append(f"connection point '{des}': associated_parts must be a list")
            elif not parts:
                cp_assoc_records.append(["CPASSOC", ref, "", "", "", ""])
            else:
                for p in parts:
                    if not isinstance(p, dict):
                        errors.append(
                            f"connection point '{des}': associated_parts entries must be objects"
                        )
                        continue
                    params = dict(p.get("parameters") or {})
                    desc = p.get("description") or params.pop("Description", "")
                    params.pop("Description", None)
                    rec: list[Any] = [
                        "CPASSOC",
                        ref,
                        str(p.get("part_number") or "").strip(),
                        str(p.get("source_library") or "").strip(),
                        str(p.get("source_table") or "").strip(),
                        str(desc or "").strip(),
                    ]
                    for pk, pv in params.items():
                        if pv is not None and str(pv).strip():
                            rec.extend([str(pk), str(pv)])
                    cp_assoc_records.append(rec)

    assign_records = pin_plan.assign_records(assign_records) + shield_plan.records()
    warnings.extend(pin_plan.dropped())

    # Connector connection points moved above but not listed explicitly
    listed = {r[1] for r in cp_records if r[1]}
    for uid, mv in cp_moves.items():
        if uid not in listed:
            cp_records.append(
                [
                    "CPOINT",
                    uid,
                    "",
                    mv["x"],
                    mv["y"],
                    "",
                    "",
                    "",
                    mv["des_x"],
                    mv["des_y"],
                ]
            )

    def cp_ref(name: Any) -> str | None:
        """Key in cp_pos of the connection point named by a CP designator or
        UniqueID, or of a connector's own connection point."""
        name = str(name or "").strip()
        if ambiguous(name):
            return None
        cp = cps.get(name)
        if cp is None and len(conns.get(name, {}).get("connection_points") or []) > 1:
            errors.append(
                f"connector '{name}' is on several connection points "
                f"({', '.join(conns[name]['connection_points'])}): name the one meant"
            )
            return None
        if cp is None and name in conns:
            cp = cps.get(conns[name].get("connection_point") or "")
        key = cp["unique_id"] if cp is not None else f"DES:{name}"
        return key if key in cp_pos else None

    bundle_records: list[list[Any]] = []
    # Ends (connection point keys as in cp_pos) of the bundles the call draws
    # or moves, by bundle UniqueID (new bundles: designator)
    expect: dict[str, list[str]] = {}
    redrawn: set[str] = set()
    used_names = {b["designator"] for b in layout["bundles"] if b["designator"]}
    new_bundles: set[str] = set()
    expect_segment_views: dict[str, list[Any]] = {}

    for item in bundles or []:
        key = item_key(item)
        if ambiguous(key):
            continue
        bundle = existing_bundles.get(key) if key else None
        if bundle is not None and bundle["unique_id"] in deleted:
            errors.append(f"bundle '{key}' is both edited and deleted")
            continue
        des = key
        if bundle is None and not des:
            n = 1
            while f"B{n}" in used_names:
                n += 1
            des = f"B{n}"
        used_names.add(des)

        points: list[int] | None = None
        ends: list[str] | None = None
        if item.get("from") or item.get("to"):
            a, b = cp_ref(item.get("from")), cp_ref(item.get("to"))
            if a is None or b is None:
                errors.append(
                    f"bundle '{des}': from/to must name connection points or "
                    f"connectors with one (got {item.get('from')!r}, {item.get('to')!r})"
                )
                continue
            points = [*cp_pos[a]]
            for v in item.get("via") or []:
                points.extend([int(v[0]), int(v[1])])
            points.extend(cp_pos[b])
            ends = [a, b]
        elif item.get("points"):
            points = [int(v) for v in item["points"]]
            if len(points) < 4 or len(points) % 2:
                errors.append(f"bundle '{des}': points must be x1, y1, x2, y2, ...")
                continue
            by_pos = {pos: name for name, pos in cp_pos.items()}
            a = by_pos.get((points[0], points[1]))
            b = by_pos.get((points[-2], points[-1]))
            if a is None or b is None:
                errors.append(
                    f"bundle '{des}': both ends must lie exactly on connection points"
                )
                continue
            ends = [a, b]
        elif bundle is None:
            errors.append(f"new bundle '{des}' needs from/to or points")
            continue

        if "length_mm" in item:
            length = (
                "AUTO"
                if item["length_mm"] is None
                else mm_to_coord(float(item["length_mm"]))
            )
            # The script reads lengths as 32-bit integers (internal coords)
            if length != "AUTO" and not 0 < length < 2**31:
                errors.append(
                    f"bundle '{des}': length_mm must be between 0 and "
                    f"{coord_to_mm(2**31 - 1):.0f}"
                )
                continue
        else:
            length = ""
        new_des = des if bundle is None else str(item.get("new_designator") or "")
        record = [
            "BUNDLE",
            "" if bundle is None else bundle["unique_id"],
            new_des,
            str(item.get("comment", "")) if "comment" in item else "",
            length,
            _flag(item.get("show_break_symbol")),
            "" if item.get("line_width") is None else int(item["line_width"]),
        ]
        if points is not None:
            record.extend(points)
        bundle_records.append(record)
        texts = item.get("texts")
        if bundle is None and points is not None and (texts is None or isinstance(texts, dict)):
            # Altium puts all texts of a new bundle (designator, length, comment
            # shown, description) at the sheet origin, which stretches the layout's
            # drawing view down to it: name and length beside the bundle's longest
            # segment, comment and description on its first point, the comment
            # shown only when there is one
            given = {str(k).lower() for k in (texts or {})}
            default = {
                **_new_bundle_label_texts(points),
                "Comment": {"x": points[0], "y": points[1], "hidden": not item.get("comment")},
                "Description": {"x": points[0], "y": points[1], "hidden": True},
            }
            texts = {**{k: v for k, v in default.items() if k.lower() not in given}, **(texts or {})}
        text_records += _text_records(
            f"DES:{des}" if bundle is None else bundle["unique_id"],
            texts,
            f"bundle '{des}'",
            errors,
            None if bundle is None else bundle.get("texts"),
        )
        if item.get("segment_view") is not None:
            seg = _segment_view_record(
                f"DES:{des}" if bundle is None else bundle["unique_id"],
                item["segment_view"], f"bundle '{des}'", errors,
            )
            if seg:
                text_records.append(seg)
                expect_segment_views[des if bundle is None else bundle["unique_id"]] = seg
        if bundle is None:
            new_bundles.add(des)
        elif points is not None:
            redrawn.add(bundle["unique_id"])
        if ends:
            expect[des if bundle is None else bundle["unique_id"]] = ends
        if (
            points is not None
            and len(points) == 4
            and points[0] != points[2]
            and points[1] != points[3]
        ):
            warnings.append(f"bundle '{des}' is drawn diagonally (no via points)")

    # Bundles on moved connection points follow them: Altium connects bundle
    # ends to connection points by position when it loads the drawing
    for bundle in layout["bundles"]:
        uid = bundle["unique_id"]
        if uid in deleted or uid in redrawn:
            continue
        pts = [round(v * 10) for v in bundle["points"]]
        changed = False
        for end, at_start in (("end1_uid", True), ("end2_uid", False)):
            mv = cp_moves.get(bundle[end])
            if mv:
                pts = _follow_end(pts, at_start, mv["x"], mv["y"])
                changed = True
        if changed:
            bundle_records.append(["BUNDLE", uid, "", "", "", "", "", *pts])
            expect[uid] = [bundle.get("end1_uid") or "", bundle.get("end2_uid") or ""]

    covering_records: list[list[Any]] = []
    after_reload_records: list[list[Any]] = []
    # covering (UniqueID, or designator of a new one) -> {"start"/"end": mm}
    expect_cov_offsets: dict[str, dict[str, float]] = {}
    # covering -> {"covering_type" / "closure_type": name}
    expect_cov_types: dict[str, dict[str, str]] = {}
    style_records: list[list[Any]] = []
    # ("covering" / "layout label", UniqueID or new designator, field, value)
    expect_styles: list[tuple[str, str, str, Any]] = []
    for item in coverings or []:
        key = item_key(item)
        if ambiguous(key):
            continue
        cov = existing_coverings.get(key) if key else None
        if cov is not None and cov["unique_id"] in deleted:
            errors.append(f"covering '{key}' is both edited and deleted")
            continue
        refs: list[str] | None = None
        if item.get("bundles") is not None:
            refs = []
            for name in item["bundles"]:
                if ambiguous(name):
                    continue
                b = existing_bundles.get(name)
                if b is not None and b["unique_id"] not in deleted:
                    refs.append(b["unique_id"])
                elif name in new_bundles:
                    refs.append(f"DES:{name}")
                else:
                    errors.append(f"covering '{key}': no bundle '{name}'")
            if not refs:
                errors.append(f"covering '{key}': no bundle to cover")
                continue
        elif cov is None:
            errors.append(f"new covering '{key}' needs bundles")
            continue

        def offset(
            name: str, item: dict[str, Any] = item, cov: dict[str, Any] | None = cov,
            refs: list[str] | None = refs,
        ) -> Any:
            if item.get(name) is not None:
                return mm_to_coord(float(item[name]))
            # New items reset both offsets in Altium: keep the one not given
            old = (cov or {}).get(name.removesuffix("_mm"))
            if refs is not None and old and old.get("mm"):
                return mm_to_coord(float(old["mm"]))
            return ""

        offsets = {
            side: float(item[f"{side}_offset_mm"])
            for side in ("start", "end")
            if item.get(f"{side}_offset_mm") is not None
        }
        if offsets:
            expect_cov_offsets[key if cov is None else cov["unique_id"]] = offsets
        cov_ref = f"DES:{key}" if cov is None else cov["unique_id"]
        covering_records.append(
            [
                "COVERING",
                "" if cov is None else cov["unique_id"],
                key if cov is None else str(item.get("new_designator") or ""),
                str(item.get("part_number") or ""),
                str(item.get("source_library") or ""),
                "" if item.get("thickness") is None else int(item["thickness"]),
                offset("start_offset_mm"),
                offset("end_offset_mm"),
                *(refs if refs is not None else []),
            ]
        )
        if refs and any(r.startswith("DES:") for r in refs):
            # Bundles drawn in this call reach their connection points only
            # when the drawing is loaded again: until then Altium computes the
            # covering's length and offsets without them. Send it once more
            # after the reload (named by its final designator if new).
            final = f"DES:{key}" if cov is None else cov["unique_id"]
            after_reload_records.append(
                ["COVERING", final, "", "", "", "",
                 offset("start_offset_mm"), offset("end_offset_mm"), *refs]
            )
        kinds = {}
        for field, names in (
            ("covering_type", COVERING_TYPE_VALUES),
            ("closure_type", COVERING_CLOSURE_VALUES),
        ):
            if item.get(field) is not None:
                name = str(item[field]).strip().lower().replace(" ", "_")
                if name not in names:
                    errors.append(
                        f"covering '{key}': {field} must be one of {sorted(names)}"
                    )
                else:
                    kinds[field] = name
        if kinds:
            covering_records.append(
                [
                    "COVTYPE",
                    cov_ref,
                    COVERING_TYPE_VALUES.get(kinds.get("covering_type"), ""),
                    COVERING_CLOSURE_VALUES.get(kinds.get("closure_type"), ""),
                ]
            )
            expect_cov_types[key if cov is None else cov["unique_id"]] = kinds
        style = _style_values(item, COVERING_STYLE, f"covering '{key}'", errors)
        if style:
            style_records.append(
                ["P11COVSTYLE", cov_ref, *(style.get(f, "") for f in COVERING_STYLE)]
            )
            expect_styles += [
                ("covering", key if cov is None else cov["unique_id"], f, item[f]) for f in style
            ]
        if item.get("comment") is not None:
            param_records.append(["OBJPARAM", cov_ref, "Comment", str(item["comment"])])
        for pk, pv in (item.get("parameters") or {}).items():
            if pv is not None and str(pv).strip():
                param_records.append(["OBJPARAM", cov_ref, str(pk), str(pv)])
        for pname in item.get("blank_parameters") or []:
            if str(pname).strip():
                param_records.append(["OBJPARAM", cov_ref, str(pname).strip(), ""])
        for pname in item.get("delete_parameters") or []:
            if str(pname).strip():
                param_records.append(["OBJDELPARAM", cov_ref, str(pname).strip()])
        text_records += _text_records(
            cov_ref,
            item.get("texts"),
            f"covering '{key}'",
            errors,
            None if cov is None else cov.get("texts"),
        )

    label_records: list[list[Any]] = []
    for item in layout_labels or []:
        key = item_key(item)
        if ambiguous(key):
            continue
        lbl = existing_labels.get(key) if key else None
        if lbl is not None and lbl["unique_id"] in deleted:
            errors.append(f"layout label '{key}' is both edited and deleted")
            continue
        if lbl is None and ("x" not in item or "y" not in item or not item.get("text")):
            errors.append(f"new layout label '{key}' needs text, x and y")
            continue
        try:
            ori = (
                ""
                if item.get("orientation") is None
                else _orientation_index(item["orientation"])
            )
        except ValueError as e:
            errors.append(f"layout label '{key}': {e}")
            continue
        pos: tuple[Any, Any] = ("", "")
        if item.get("x") is not None or item.get("y") is not None:
            cur_x, cur_y = _mils(lbl["location"]) if lbl else (0, 0)
            pos = (int(item.get("x", cur_x)), int(item.get("y", cur_y)))
        if lbl is not None and lbl.get("snapped_to") and (
            pos != ("", "") or ori != ""
        ):
            warnings.append(
                f"layout label '{key}' is snapped to bundle {lbl['snapped_to']}: Altium "
                "(26.10+) keeps it on the bundle, so a new position or orientation does not "
                "hold; unsnap it in Altium first"
            )
        lbl_ref = f"DES:{key}" if lbl is None else lbl["unique_id"]
        label_records.append(
            [
                "LABEL",
                "" if lbl is None else lbl["unique_id"],
                key if lbl is None else str(item.get("new_designator") or ""),
                str(item.get("text") or ""),
                *pos,
                ori,
                "" if item.get("alignment") is None else int(item["alignment"]),
                _flag(item.get("show_only_first_line")),
                str(item.get("part_number") or ""),
                str(item.get("source_library") or ""),
            ]
        )
        kind = _style_values(item, LABEL_STYLE, f"layout label '{key}'", errors)
        if kind:
            style_records.append(["P11LABELKIND", lbl_ref, kind["component_kind"]])
            expect_styles.append((
                "layout label", key if lbl is None else lbl["unique_id"],
                "component_kind", item["component_kind"],
            ))
        if item.get("comment") is not None:
            param_records.append(["OBJPARAM", lbl_ref, "Comment", str(item["comment"])])
        for pk, pv in (item.get("parameters") or {}).items():
            if pv is not None and str(pv).strip():
                param_records.append(["OBJPARAM", lbl_ref, str(pk), str(pv)])
        for pname in item.get("blank_parameters") or []:
            if str(pname).strip():
                param_records.append(["OBJPARAM", lbl_ref, str(pname).strip(), ""])
        for pname in item.get("delete_parameters") or []:
            if str(pname).strip():
                param_records.append(["OBJDELPARAM", lbl_ref, str(pname).strip()])
        text_records += _text_records(
            lbl_ref,
            item.get("texts"),
            f"layout label '{key}'",
            errors,
            None if lbl is None else lbl.get("texts"),
        )

    wire_records: list[list[Any]] = []
    expect_lengths: dict[str, float | None] = {}
    wires_by_des = {w["designator"]: w for w in layout.get("wires", [])}
    for item in wires or []:
        des = item_key(item)
        wire = wires_by_des.get(des)
        if wire is None:
            errors.append(f"wire '{des}' not found in the layout drawing")
            continue
        if "length_mm" not in item:
            errors.append(f"wire '{des}': give length_mm (a number, or None)")
            continue
        if item["length_mm"] is None:
            coord = 0
        else:
            coord = mm_to_coord(float(item["length_mm"]))
            if not 0 < coord < 2**31:
                errors.append(
                    f"wire '{des}': length_mm must be between 0 and "
                    f"{coord_to_mm(2**31 - 1):.0f}"
                )
                continue
        if coord == 0 and wire.get("jumper"):
            warnings.append(
                f"wire '{des}' is a jumper (both ends in one connection point): Altium "
                "turns its calculated length into a user length, which no longer "
                "follows the bundle"
            )
        wire_records.append(["WIRELEN", wire["unique_id"], coord])
        expect_lengths[des] = None if coord == 0 else coord_to_mm(coord)

    graphics_records: list[list[Any]] = []
    try:
        graphics_records += sheet_spec.copy_region_records(copy_region)
        graphics_records += sheet_spec.note_records(notes, note_updates, move_objects)
    except ValueError as e:
        errors.append(str(e))
    for rec in graphics_records:
        uid = rec[1] if rec[0] in ("NOTEUPD", "MOVEOBJ") else None
        if uid is not None and uid not in graphics:
            errors.append(f"{rec[0].lower()}: no note, picture, frame or text '{uid}'")
        if rec[0] == "NOTE" and rec[5] and rec[5] not in graphics:
            errors.append(f"notes: style_from '{rec[5]}' is no note of the drawing")

    settings = _document_settings(length_unit, sheet_style, errors)
    if settings:
        style_records.append(_document_record(settings, layout))

    # Labels snapped to a bundle (Altium 26.10+) follow it when it changes
    edited = {rec[1] for rec in bundle_records if rec[1]}
    edited_names = {b["designator"] for b in layout["bundles"] if b["unique_id"] in edited}
    for lbl in layout.get("layout_labels", []):
        if lbl.get("snapped_to") and lbl["snapped_to"] in edited_names:
            warnings.append(
                f"layout label '{lbl.get('designator') or lbl['unique_id']}' is snapped to "
                f"bundle {lbl['snapped_to']}, which this call changes: Altium moves the "
                "label along with it"
            )

    moved_shields = shield_plan.expected()
    unit = settings.get("length_unit")
    lengths = {}
    if unit:
        lengths = bundles_after(
            layout, [*delete_records, *bundle_records, *expect_segment_views.values()]
        )
        unit_errors, unit_warnings = unit_risks(layout, lengths, unit)
        errors += unit_errors
        warnings += unit_warnings

    return {
        "records": [
            *delete_records,
            *connector_records,
            *view_records,
            *cp_records,
            *assign_records,
            *cp_assoc_records,
            *bundle_records,
            *covering_records,
            *label_records,
            *param_records,
            *wire_records,
            *graphics_records,
            # Last: texts of objects created above, and after connector moves
            *text_records,
            *style_records,
        ],
        "after_reload_records": after_reload_records,
        "pin_memory": pin_plan.memory(),
        "render_problems": {
            uid: why for uid in pin_plan.pins if (why := pin_plan.render_problem(uid))
        },
        "errors": errors,
        "warnings": warnings,
        "expect": {
            "bundles": expect,
            "views": expect_views,
            "wire_lengths": expect_lengths,
            "covering_offsets": expect_cov_offsets,
            "covering_types": expect_cov_types,
            "view_angles": expect_view_angles,
            "segment_views": expect_segment_views,
            "pins": pin_plan.expected(),
            **({"styles": expect_styles} if expect_styles else {}),
            **({"point_parameters": expect_parameters} if expect_parameters else {}),
            **({"shields": moved_shields} if moved_shields else {}),
            **({"document": settings} if settings else {}),
            **({"bundle_lengths": lengths} if lengths else {}),
        },
    }


def _color(value: Any) -> int | None:
    ok = isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 0xFFFFFF
    return value if ok else None


def _name_in(names: dict[str, int]) -> Any:
    return lambda value: names.get(value) if isinstance(value, str) else None


# Field of a covering -> (its spec value or None, what is allowed), in the order
# of the P11COVSTYLE record
LABEL_STYLE: dict[str, tuple[Any, str]] = {
    "component_kind": (_name_in(LAYOUT_KINDS), f"one of {list(LAYOUT_KINDS)}"),
}
COVERING_STYLE: dict[str, tuple[Any, str]] = {
    "fill_color": (_color, "a TColor (0 to 16777215)"),
    "border_color": (_color, "a TColor (0 to 16777215)"),
    "border": (
        _name_in({v: k for k, v in BORDER_SIZES.items()}), f"one of {list(BORDER_SIZES.values())}"
    ),
    "transparent": (
        lambda v: ("1" if v else "0") if isinstance(v, bool) else None, "true or false"
    ),
    **LABEL_STYLE,
}


def _style_values(
    item: dict[str, Any], fields: dict[str, tuple[Any, str]], what: str, errors: list[str]
) -> dict[str, Any]:
    """Spec values of the given fields; an error for one Altium does not offer."""
    values = {}
    for field, (convert, allowed) in fields.items():
        if item.get(field) is None:
            continue
        value = convert(item[field])
        if value is None:
            errors.append(f"{what}: {field} must be {allowed}, not {item[field]!r}")
        else:
            values[field] = value
    return values


def _document_settings(
    length_unit: Any, sheet_style: Any, errors: list[str]
) -> dict[str, str]:
    """The document settings asked for, named as parse_ldrdoc reports them."""
    settings = {}
    for field, value, names in (
        ("length_unit", length_unit, {n: n for n in LENGTH_UNITS.values()}),
        ("sheet_style", sheet_style, {n.lower(): n for n in SHEET_STYLES}),
    ):
        if value is None:
            continue
        name = names.get(str(value).strip().lower())
        if name is None:
            errors.append(f"{field} must be one of {list(names.values())}, not {value!r}")
        else:
            settings[field] = name
    return settings


def _document_record(settings: dict[str, str], layout: dict[str, Any]) -> list[Any]:
    """P11DOC|<length unit>|<sheet style>|<1: leave the custom sheet size>; a sheet
    with a custom size ignores the style."""
    unit, style = settings.get("length_unit"), settings.get("sheet_style")
    return [
        "P11DOC",
        "" if unit is None else {v: k for k, v in LENGTH_UNITS.items()}[unit],
        "" if style is None else SHEET_STYLES[style],
        "1" if style is not None and layout.get("sheet_style") == "custom" else "",
    ]


def _segment_view_record(
    ref: str, spec: Any, what: str, errors: list[str]
) -> list[Any] | None:
    """SEGVIEW record of a bundle's segment_view (Altium 26.12+): true / false,
    or {"show": true, "x": mils, "y": mils, "zoom": factor} (x and y together;
    a new view starts at the bundle's middle)."""
    if isinstance(spec, bool):
        spec = {"show": spec}
    if not isinstance(spec, dict):
        errors.append(f"{what}: segment_view must be true, false or an object")
        return None
    show = spec.get("show", True)
    if not isinstance(show, bool):
        errors.append(f"{what}: segment_view.show must be true or false")
        return None
    x, y, zoom = spec.get("x"), spec.get("y"), spec.get("zoom")
    if (x is None) != (y is None):
        errors.append(f"{what}: segment_view needs both x and y")
        return None
    try:
        xy = ("", "") if x is None else (int(round(float(x))), int(round(float(y))))
        z = "" if zoom is None else float(zoom)
    except (TypeError, ValueError):
        errors.append(f"{what}: segment_view x, y and zoom must be numbers")
        return None
    if z != "" and not 0 < z <= 100:
        errors.append(f"{what}: segment_view.zoom must be above 0 (1 = Altium's default)")
        return None
    if not show and (x is not None or zoom is not None):
        errors.append(f"{what}: a hidden segment view takes no x, y or zoom")
        return None
    return ["SEGVIEW", ref, "1" if show else "0", *xy, "" if z == "" else repr(z)]


def check_layout(
    layout: dict[str, Any],
    expect: dict[str, Any],
    before: dict[str, Any] | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Problems and the state of the expected bundles in a re-read drawing:
    every expected bundle must exist with both ends on the expected connection
    points, and no bundle connected at both ends before the edit (before =
    parse_ldrdoc output of the drawing then) may have lost an end. The points of a
    split connector must hold the pins expect["pins"] gives them.

    expect["bundles"] maps a bundle's UniqueID (or designator) to its ends:
    connection point UniqueIDs, or DES:<designator> / a designator."""
    problems: list[str] = []
    found: list[dict[str, Any]] = []
    expected = expect.get("bundles", {})
    names = [b["designator"] for b in layout["bundles"] if b["designator"]]
    # Unnamed bundles share a designator ('B?'): name them by UniqueID too
    dup = {n for n in names if names.count(n) > 1}
    bundles = {b["unique_id"]: b for b in layout["bundles"]}
    bundles.update(
        {b["designator"]: b for b in layout["bundles"] if b["designator"] not in dup}
    )
    cp_names = {
        cp["unique_id"]: cp["designator"] for cp in layout.get("connection_points", [])
    }

    def label(b: dict[str, Any]) -> str:
        des = b["designator"]
        return f"{des} ({b['unique_id']})" if not des or des in dup else des

    def end_name(ref: str) -> str:
        return cp_names.get(ref) or ref.removeprefix("DES:")

    def same_end(ref: str, uid: Any, name: Any) -> bool:
        return ref == uid or ref.removeprefix("DES:") == name

    for old in (before or {}).get("bundles", []):
        b = bundles.get(old["unique_id"])
        if (
            b is not None
            and old["unique_id"] not in expected
            and (old["designator"] in dup or old["designator"] not in expected)
            and old.get("end1_connection_point")
            and old.get("end2_connection_point")
            and not (b.get("end1_connection_point") and b.get("end2_connection_point"))
        ):
            problems.append(
                f"bundle {label(b)}: lost its connection to a connection point"
            )
    wired = {w.get(end) for w in layout.get("wires", []) for end in ("end1", "end2")}
    for c in layout["connectors"]:
        loose = [
            p for p in c.get("unassigned_pins", []) if f"{c['designator']}.{p}" in wired
        ]
        if loose:
            problems.append(
                f"connector {c['designator']}: wired pins {', '.join(loose)} are held "
                "by no connection point (their wires cannot be routed)"
                + (
                    "; name their point: connection_points "
                    f'[{{"designator": ..., "pins": {{"{c["designator"]}": [...]}}}}]'
                    if c.get("connection_points") or any(p["points"] for p in c.get("_pins", []))
                    else ""
                )
            )
    problems += check_pins(layout, expect.get("pins") or {})
    problems += check_points(
        layout, expect.get("point_parameters") or {}, expect.get("shields") or {}
    )
    if before is not None:
        twice = {
            c["unique_id"]: c.get("pins_on_several_points", []) for c in before["connectors"]
        }
        for c in layout["connectors"]:
            new = [
                p for p in c.get("pins_on_several_points", [])
                if p not in twice.get(c["unique_id"], [])
            ]
            if new:
                problems.append(
                    f"connector {c['designator']}: pins {', '.join(new)} are on several "
                    "connection points now"
                )
    for key, ends in expected.items():
        b = bundles.get(key)
        if b is None:
            problems.append(f"bundle {key}: not in the saved drawing")
            continue
        got = [b.get("end1_connection_point"), b.get("end2_connection_point")]
        uids = [b.get("end1_uid"), b.get("end2_uid")]
        if None in got:
            problems.append(
                f"bundle {label(b)}: end not connected to a connection point ({got})"
            )
        elif all(ends) and not any(
            same_end(ends[0], uids[i], got[i])
            and same_end(ends[1], uids[1 - i], got[1 - i])
            for i in (0, 1)
        ):
            problems.append(
                f"bundle {label(b)}: connects {got}, "
                f"expected {[end_name(e) for e in ends]}"
            )
        found.append(
            {
                "designator": label(b),
                "from": got[0],
                "to": got[1],
                "length_mm": b["length"]["mm"],
                "drawn_length_mm": b["drawn_length"]["mm"],
                "length_set_manually": b["length_set_manually"],
                "wires": len(b["wires"]),
            }
        )
    conns = {c["designator"]: c for c in layout["connectors"]}
    for des, view in expect.get("views", {}).items():
        views = conns[des]["views"] if des in conns else []
        if (view == "physical") != _shows_physical(views) or (
            view == "symbol" and _shows_unrendered_view(views)
        ):
            problems.append(f"connector {des}: view is not {view} in the saved drawing")
    wires = {w["designator"]: w for w in layout.get("wires", [])}
    for des, mm in expect.get("wire_lengths", {}).items():
        w = wires.get(des)
        if w is None:
            problems.append(f"wire {des}: not in the saved drawing")
        elif w.get("jumper"):
            # Altium may already have turned the length set into a user length
            kind = w.get("length_type_in_file", w["length_type"])
            length, routed = w.get("length"), w.get("routed_length")
            if mm is None and kind == "mcad":
                problems.append(f"wire {des}: length is still {kind}")
            elif mm is None and length and routed and abs(length["mm"] - routed["mm"]) > 0.01:
                problems.append(
                    f"wire {des}: length is still {length['mm']} mm, its bundle route is "
                    f"{routed['mm']} mm"
                )
            elif mm is not None and abs(((w["length"] or {}).get("mm") or 0) - mm) > 0.01:
                problems.append(f"wire {des}: length not set to {mm} mm")
        elif mm is None and w["length_type"] != "calculated":
            problems.append(f"wire {des}: length is still {w['length_type']}")
        elif mm is not None and (
            w["length_type"] != "mcad" or abs(w["fixed_length"]["mm"] - mm) > 0.01
        ):
            problems.append(f"wire {des}: length not set to {mm} mm")
    coverings = {c["unique_id"]: c for c in layout.get("coverings", [])}
    coverings.update(
        {c["designator"]: c for c in layout.get("coverings", []) if c["designator"]}
    )
    for key, offsets in expect.get("covering_offsets", {}).items():
        c = coverings.get(key)
        if c is None:
            problems.append(f"covering {key}: not in the saved drawing")
            continue
        for side, mm in offsets.items():
            if abs(c[f"{side}_offset"]["mm"] - mm) > 0.01:
                problems.append(
                    f"covering {c['designator'] or key}: {side} offset is "
                    f"{c[f'{side}_offset']['mm']} mm in the saved drawing, not {mm} mm"
                )
    for key, kinds in expect.get("covering_types", {}).items():
        c = coverings.get(key)
        if c is None:
            problems.append(f"covering {key}: not in the saved drawing")
            continue
        for field, name in kinds.items():
            if c.get(field) != name:
                problems.append(
                    f"covering {c['designator'] or key}: {field} is {c.get(field)} "
                    f"in the saved drawing, not {name}"
                )
    labels = {o[k]: o for k in ("unique_id", "designator") for o in layout.get("layout_labels", [])}
    for what, key, field, value in expect.get("styles", []):
        obj = (coverings if what == "covering" else labels).get(key)
        if obj is None:
            problems.append(f"{what} {key}: not in the saved drawing")
        elif obj.get(field) != value:
            problems.append(
                f"{what} {obj['designator'] or key}: {field} is {obj.get(field)} in the saved "
                f"drawing, not {value}"
            )
    problems += changed_lengths(layout, expect.get("bundle_lengths", {}))
    for field, value in expect.get("document", {}).items():
        if layout.get(field) != value:
            problems.append(f"{field} is {layout.get(field)} in the saved drawing, not {value}")
    for key, rec in expect.get("segment_views", {}).items():
        b = bundles.get(key)
        if b is None:
            problems.append(f"bundle {key}: not in the saved drawing")
            continue
        view = b.get("segment_view")
        if rec[2] == "0":
            if view:
                problems.append(f"bundle {label(b)}: its segment view is still shown")
            continue
        if not view:
            problems.append(f"bundle {label(b)}: no segment view in the saved drawing")
            continue
        if rec[3] != "" and (round(view["x"] * 10) != rec[3] or round(view["y"] * 10) != rec[4]):
            problems.append(
                f"bundle {label(b)}: segment view at {round(view['x'] * 10)}, "
                f"{round(view['y'] * 10)} mils in the saved drawing, not {rec[3]}, {rec[4]}"
            )
        if rec[5] != "" and abs((view.get("zoom") or 0) - float(rec[5])) > 1e-6:
            problems.append(
                f"bundle {label(b)}: segment view zoom {view.get('zoom')} in the saved "
                f"drawing, not {rec[5]}"
            )
    by_des = {c["designator"]: c for c in layout.get("connectors", [])}
    for des, angle in expect.get("view_angles", {}).items():
        views = (by_des.get(des) or {}).get("views") or []
        wrong = [v["rotation_angle"] for v in views if abs(v.get("rotation_angle", 0) - angle) > 1e-3]
        if not views or wrong:
            problems.append(
                f"connector {des}: view rotation is {wrong or 'not stored'} in the saved "
                f"drawing, not {angle}"
            )
    return problems, found
