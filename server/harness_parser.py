"""Parser for Altium Harness documents (.WirDoc, .LdrDoc) and projects (.PrjHar).

Enables reading, inspecting, and rule-checking Altium Harness Wiring Diagrams,
Layout Drawings, and Project files directly without requiring Altium GUI
compilation or licensing.
"""

from __future__ import annotations

import configparser
import re
import struct
from decimal import Decimal
from pathlib import Path
from typing import Any

import olefile

from harness_connections import (
    UNNAMED,
    Groups,
    connector_parts,
    mark_connections,
    mark_wired_signals,
    wiring_issues,
)


def parse_pipe_record(text: str) -> dict[str, str]:
    """Parse an Altium pipe-delimited record into a dictionary.

    Format: |KEY1=VAL1|KEY2=VAL2|...
    """
    record: dict[str, str] = {}
    for part in text.split("|"):
        if "=" in part:
            key, value = part.split("=", 1)
            record[key.strip()] = value
    return record


def extract_ole_records(
    file_path: Path | str, stream_name: str = "FileHeader"
) -> list[dict[str, str]]:
    """Extract and parse length-prefixed pipe records from an Altium OLE stream.

    In Altium compound documents (.WirDoc, .LdrDoc, .SchDoc), streams like
    'FileHeader' contain sequential blocks structured as:
      [uint32 little-endian length][payload string (UTF-8 / Latin-1)][null-byte]
    """
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    if not olefile.isOleFile(str(path)):
        raise ValueError(
            _text_format_reason(path)
            or f"File is not a valid Altium OLE compound document: {path}"
        )

    with olefile.OleFileIO(str(path)) as ole:
        if not ole.exists(stream_name):
            raise KeyError(f"Stream '{stream_name}' not found in {path.name}")
        with ole.openstream(stream_name) as stream:
            data = stream.read()

    offset = 0
    records: list[dict[str, str]] = []

    while offset + 4 <= len(data):
        block_len = struct.unpack("<I", data[offset : offset + 4])[0]
        offset += 4
        if offset + block_len > len(data):
            break
        block = data[offset : offset + block_len]
        offset += block_len

        records.append(_decode_record(block.rstrip(b"\x00")))

    return records


def _text_format_reason(path: Path) -> str | None:
    """Why a file Altium saved as text (its header names an "Ascii File" or a
    "JSON File" instead of a "Binary File") cannot be read; None for any other."""
    with path.open("rb") as file:
        found = re.search(rb"(Ascii|JSON) File Version", file.read(1024), re.IGNORECASE)
    if not found:
        return None
    return (
        f"{path} is saved in Altium's {found[1].decode().upper()} text format, which these "
        "tools cannot read: save it in the binary format (Altium: File > Save As)"
    )


def sheet_template_file(file_path: Path | str) -> str | None:
    """The sheet template a saved .WirDoc / .SchDoc / .LdrDoc uses (its
    TemplateFileName, a .WirDot / .SchDot path as Altium stored it), or None
    when the sheet has no template."""
    for record in extract_ole_records(file_path, "FileHeader"):
        for key, value in record.items():
            if key.lower() == "templatefilename" and value.strip():
                return value.strip()
    return None


def _decode_record(block: bytes) -> dict[str, str]:
    """Fields of one record, each decoded the way Altium wrote it.

    Plain fields are in the ANSI code page (cp1252), with '|' inside a value
    escaped as byte 0x8E. Non-ASCII text also comes as a '%UTF8%<key>' field
    holding the UTF-8 form (there '|' is escaped as U+00A6 '¦'), which wins
    over the plain one. Decoding the whole record at once mangles one or the
    other.
    """
    fields = parse_pipe_record(block.decode("latin-1"))  # byte-preserving
    record: dict[str, str] = {}
    utf8: dict[str, str] = {}
    for key, value in fields.items():
        raw = value.encode("latin-1")
        if key.startswith("%UTF8%"):
            utf8[key[6:]] = raw.decode("utf-8", errors="replace").replace("¦", "|")
        else:
            record[key] = raw.replace(b"\x8e", b"|").decode("cp1252", errors="replace")
    record.update(utf8)
    return record


def _coord(props: dict[str, str], key: str) -> int | float:
    """Coordinate in DXP units (10 mils): integer field plus its 1/100000 _Frac.

    Altium omits either field when it is zero, so both are optional.
    """
    whole = int(props.get(key) or 0)
    frac = int(props.get(f"{key}_Frac") or 0)
    return whole + frac / 100000 if frac else whole


# AssociatedObjectType of a cavity container (RECORD 131); omitted for crimps
CAVITY_PART_TYPES = {0: "crimp", 1: "seal", 2: "plug", 3: "other"}
# TComponentKind of a harness wire (RECORD 107 ComponentKind, absent = standard)
COMPONENT_KIND_NAMES = {
    0: "standard",
    1: "mechanical",
    2: "graphical",
    3: "net_tie_bom",
    4: "net_tie_no_bom",
    5: "standard_no_bom",
    6: "jumper",
}
# Wire-crossing harness objects: RECORD -> output key
RECT_OBJECTS = {"117": "shields", "118": "twists", "123": "cables"}


def _text(props: dict[str, str], key: str) -> str:
    """Field value, with Altium's '*' (not set) as empty."""
    value = props.get(key, "")
    return "" if value == "*" else value


def component_kind(props: dict[str, str]) -> str:
    """The component type of a component record (RECORD 106), a name of
    COMPONENT_KIND_NAMES. Altium keeps the newer types in keys of their own,
    with ComponentKind=0 beside them: ComponentKindVersion3 (jumper), then
    ComponentKindVersion2 (standard, no BOM). The other harness objects write
    every type in ComponentKind, which this reads as well."""

    def number(key: str) -> int:
        return int(props.get(key, 0) or 0)

    kind = 6 if number("ComponentKindVersion3") == 6 else number("ComponentKindVersion2")
    if kind < 5:
        kind = number("ComponentKind")
    return COMPONENT_KIND_NAMES.get(kind, "standard")


# Altium's THarnessLengthUnit
LENGTH_UNITS = {0: "mm", 1: "cm", 2: "m", 3: "in", 4: "ft"}


def _length_unit(records: list[dict[str, str]]) -> str:
    """The unit a wiring diagram shows its lengths in, from its sheet record; Altium
    leaves mm out."""
    sheet = next((r for r in records if r.get("RECORD") == "104"), {})
    unit = int(sheet.get("HarnessLengthUnit", 0) or 0)
    return LENGTH_UNITS.get(unit, str(unit))


def document_parameters(records: list[dict[str, str]]) -> dict[str, str]:
    """The document's parameters (title block: Title, Revision, DrawnBy, ...): the
    parameter records without an owner. Those not set ("*") are left out."""
    return {
        props["Name"]: _text(props, "Text")
        for props in records
        if props.get("RECORD") in ("34", "41")
        and "OwnerIndex" not in props
        and props.get("Name")
        and _text(props, "Text")
    }


def _uid_list(props: dict[str, str], count_key: str, item_key: str) -> list[str]:
    count = int(props.get(count_key, 0) or 0)
    return [
        props[f"{item_key}{i}"]
        for i in range(1, count + 1)
        if f"{item_key}{i}" in props
    ]


# Objects of closed-beta Altium features, by RECORD. Altium releases without the
# feature drop those of CLOSED_BETA_LOST when they load the document, so that any
# save removes them.
CLOSED_BETA_RECORDS = {
    "139": "cavity_library",
    "140": "cavity",
    "141": "cavity_component",
    "142": "cavity_view",
    "143": "cavity_crimp",
    "144": "cavity_seal",
    "147": "connection_table",
    "150": "dynamic_symbol",
    "152": "generic_component",
}
CLOSED_BETA_LOST = ("150", "152")


def closed_beta_lost_on_save(file_path: Path | str) -> dict[str, int]:
    """Objects (kind -> count) of a saved harness document that Altium drops when
    it loads it: they are gone after any save. Finds them in the text formats too,
    which the reader itself refuses. {} for a missing or unreadable file."""
    path = Path(file_path)
    try:
        kinds = [r.get("RECORD") for r in extract_ole_records(path)]
    except (OSError, ValueError, KeyError):
        try:  # a document saved as text
            data = path.read_bytes()
        except OSError:
            return {}
        kinds = [k.decode() for k in re.findall(rb"\|RECORD=(\d+)\b", data)]
        # JSON names the objects instead of numbering them
        for name in re.findall(rb'"ObjectType":\s*"Harness(DynamicSymbol|GenericComponent)"', data):
            kinds.append("150" if name == b"DynamicSymbol" else "152")
    counts = {CLOSED_BETA_RECORDS[k]: kinds.count(k) for k in CLOSED_BETA_LOST}
    return {name: n for name, n in counts.items() if n}


# Lengths Altium keeps as parameters of a crimp, a pin with an empty cavity or a
# no-connect: integer text in internal units (1 mil = 10000), "*" = not set
_TERMINATION_LENGTHS = {"striplength": "strip_length", "pullofflength": "pull_off_length"}


def _altium_integer(text: str) -> int | None:
    """An integer as .NET's NumberStyles.Any reads it in the invariant culture
    ("1574803.0", "1,000", "1e6"; not its parentheses, currency and trailing signs)."""
    if not re.fullmatch(r"\s*[+-]?[0-9][0-9,]*(\.[0-9]*)?([eE][+-]?[0-9]{1,3})?\s*", text):
        return None
    value = Decimal(text.strip().replace(",", ""))
    return int(value) if value == value.to_integral_value() and abs(value) < 2**63 else None


def termination_lengths(params: dict[str, str]) -> dict[str, dict[str, Any]]:
    """strip_length / pull_off_length ({"raw", "mm"}) of an object's parameters,
    those set only. raw is the stored integer, or the text when it is none
    ("4 mm"): mm is then None, as Altium reads no length either. Integers are read
    as for its no-connects and manufacturing data; Draftsman reads only plain digits
    on a crimp or other cavity part."""
    lengths: dict[str, dict[str, Any]] = {}
    for name, text in params.items():
        key = _TERMINATION_LENGTHS.get(name.lower())
        if key is None or text.strip() in ("", "*"):
            continue
        value = _altium_integer(text)
        if value is None:
            lengths[key] = {"raw": text, "mm": None}
        else:
            lengths[key] = {"raw": value, "mm": round(value * 0.0254 / 10000, 3)}
    return lengths


def _pin_hot_end(props: dict[str, str]) -> tuple[float, float]:
    """The end of a pin (RECORD 113) that wires connect to."""
    x, y, length = (_coord(props, k) for k in ("Location.X", "Location.Y", "PinLength"))
    return [(x + length, y), (x, y + length), (x - length, y), (x, y - length)][
        int(props.get("PinConglomerate", 0)) & 0x03
    ]


def shield_pin(shield: dict[str, Any]) -> dict[str, float] | None:
    """Connection pin of a "shield with connection" (style 1), where a drain
    wire ends: the middle of the bottom edge, turned with the rotation
    (1 right edge, 2 top, 3 left). None for a plain shield."""
    if shield.get("style") != 1:
        return None
    x1, y1, x2, y2 = shield["x1"], shield["y1"], shield["x2"], shield["y2"]
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    return [
        {"x": cx, "y": y1},
        {"x": x2, "y": cy},
        {"x": cx, "y": y2},
        {"x": x1, "y": cy},
    ][shield.get("rotation", 0) % 4]


# TTextJustification by index: the corner or edge a text's location names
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
# Note alignment (RECORD 209 Alignment)
NOTE_ALIGNMENTS = ("center", "left", "right")
# Frame line style (RECORD 14 LineStyleExt; absent = solid)
LINE_STYLES = ("solid", "dashed", "dotted", "dash_dotted")


def _rect(props: dict[str, str]) -> dict[str, float]:
    """Normalised corners (DXP units) of a Location / Corner record."""
    xa, xb = _coord(props, "Location.X"), _coord(props, "Corner.X")
    ya, yb = _coord(props, "Location.Y"), _coord(props, "Corner.Y")
    return {"x1": min(xa, xb), "y1": min(ya, yb), "x2": max(xa, xb), "y2": max(ya, yb)}


def note_text(value: str) -> str:
    """Text of a note as written: Altium stores a line break as '~1'."""
    return value.replace("~1", "\n")


def font_table(records: list[dict[str, str]]) -> dict[int, dict[str, Any]]:
    """The sheet's font table (RECORD 104: FontName<n>, Size<n>, Bold<n>, ...)
    by the index texts and notes store in FontID. The index is the file's own:
    Altium's font ids in memory differ, so fonts are given by name and size."""
    sheet = next((r for r in records if r.get("RECORD") == "104"), {})
    fonts: dict[int, dict[str, Any]] = {}
    for n in range(1, int(sheet.get("FontIdCount", 0) or 0) + 1):
        fonts[n] = {
            "name": sheet.get(f"FontName{n}", ""),
            "size": int(sheet.get(f"Size{n}", 0) or 0),
            "bold": sheet.get(f"Bold{n}") == "T",
            "italic": sheet.get(f"Italic{n}") == "T",
        }
    return fonts


def sheet_graphics(records: list[dict[str, str]]) -> dict[str, list[dict[str, Any]]]:
    """Notes (RECORD 209), frames (14), pictures (30), texts (4) and lines
    (polylines 6, lines 13: e.g. arrows) the sheet itself owns (records with no
    OwnerIndex: connector bodies, the sheet template and a connector's title are
    owned). Same records in a wiring diagram and a layout drawing. Coordinates
    DXP units (1 = 10 mils); fonts as {name, size, bold, italic} from the
    sheet's font table. A line gives its points [x1, y1, x2, y2, ...], width,
    colour and its end shapes (start_shape / end_shape: 0 none, 1 arrow, ...)."""
    fonts = font_table(records)
    notes: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    pictures: list[dict[str, Any]] = []
    texts: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    for props in records:
        if "OwnerIndex" in props:
            continue
        rtype = props.get("RECORD")
        uid = props.get("UniqueID", "")
        if rtype == "209":
            align = int(props.get("Alignment", 0) or 0)
            notes.append(
                {
                    "text": note_text(props.get("Text", "")),
                    **_rect(props),
                    "font": fonts.get(int(props.get("FontID", 1) or 1)),
                    "area_color": int(props.get("AreaColor", 0) or 0),
                    "text_color": int(props.get("TextColor", 0) or 0),
                    "show_border": props.get("ShowBorder") == "T",
                    "solid": props.get("IsSolid") == "T",
                    "alignment": NOTE_ALIGNMENTS[align]
                    if 0 <= align < len(NOTE_ALIGNMENTS)
                    else str(align),
                    "word_wrap": props.get("WordWrap") == "T",
                    "collapsed": props.get("Collapsed") == "T",
                    "unique_id": uid,
                }
            )
        elif rtype == "14":
            style = int(props.get("LineStyleExt", props.get("LineStyle", 0)) or 0)
            frames.append(
                {
                    **_rect(props),
                    "line_width": int(props.get("LineWidth", 0) or 0),
                    "line_style": LINE_STYLES[style]
                    if 0 <= style < len(LINE_STYLES)
                    else str(style),
                    "color": int(props.get("Color", 0) or 0),
                    "area_color": int(props.get("AreaColor", 0) or 0),
                    "solid": props.get("IsSolid") == "T",
                    "transparent": props.get("Transparent") == "T",
                    "unique_id": uid,
                }
            )
        elif rtype == "30":
            pictures.append(
                {
                    **_rect(props),
                    "file_name": props.get("FileName", ""),
                    "embedded": props.get("EmbedImage") == "T",
                    "keep_aspect": props.get("KeepAspect") == "T",
                    "orientation": int(props.get("Orientation", 0) or 0),
                    "unique_id": uid,
                }
            )
        elif rtype in ("6", "13"):
            if rtype == "6":
                pts = []
                for i in range(1, int(props.get("LocationCount", 0) or 0) + 1):
                    pts.extend([_coord(props, f"X{i}"), _coord(props, f"Y{i}")])
            else:
                pts = [_coord(props, "Location.X"), _coord(props, "Location.Y"),
                       _coord(props, "Corner.X"), _coord(props, "Corner.Y")]
            if len(pts) < 4:
                continue
            lines.append(
                {
                    "points": pts,
                    "kind": "polyline" if rtype == "6" else "line",
                    "line_width": int(props.get("LineWidth", 0) or 0),
                    "color": int(props.get("Color", 0) or 0),
                    "start_shape": int(props.get("StartLineShape", 0) or 0),
                    "end_shape": int(props.get("EndLineShape", 0) or 0),
                    "unique_id": uid,
                }
            )
        elif rtype == "4":
            text = props.get("Text", "").strip()
            if not text:
                continue
            just = int(props.get("Justification", 0) or 0)
            texts.append(
                {
                    "text": text,
                    "x": _coord(props, "Location.X"),
                    "y": _coord(props, "Location.Y"),
                    "color": props.get("Color", ""),
                    "font": fonts.get(int(props.get("FontID", 1) or 1)),
                    "orientation": int(props.get("Orientation", 0) or 0),
                    "justification": TEXT_JUSTIFICATIONS[just]
                    if 0 <= just < len(TEXT_JUSTIFICATIONS)
                    else str(just),
                    "mirrored": props.get("IsMirrored") == "T",
                    "unique_id": uid,
                }
            )
    return {"notes": notes, "frames": frames, "pictures": pictures, "texts": texts, "lines": lines}


# Rough text size in DXP units (1 = 10 mils) for bounding boxes
_CHAR_WIDTH = 6
_TEXT_HEIGHT = 10


def _bbox(x1: float, y1: float, x2: float, y2: float) -> list[float]:
    return [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]


def object_boxes(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    """Every sheet object of parse_wirdoc output with its bounding box in mils
    ([x1, y1, x2, y2]): type, name (designator, text or file name) and
    unique_id. Text boxes are estimated (about 60 mils a character, 100 mils
    high, from the text's justification); a connector's box covers its body,
    pins and title, not its pin names' full width."""

    def mils(box: list[float]) -> list[int]:
        return [round(v * 10) for v in box]

    out: list[dict[str, Any]] = []

    def add(kind: str, name: str, uid: str, box: list[float]) -> None:
        out.append({"type": kind, "name": name, "unique_id": uid, "bbox": mils(box)})

    for c in parsed.get("connectors", []):
        box = c.get("bbox")
        if box:
            add("connector", c.get("designator", "?"), c.get("unique_id", ""), box)
    for w in parsed.get("wires", []):
        pts = w.get("points") or []
        if len(pts) >= 2:
            xs, ys = pts[0::2], pts[1::2]
            add("wire", w.get("designator", "?"), w.get("unique_id", ""),
                [min(xs), min(ys), max(xs), max(ys)])
    for s in parsed.get("splices", []):
        x, y = s["location"]["x"], s["location"]["y"]
        add("splice", s.get("designator", "?"), s.get("unique_id", ""), _bbox(x - 2, y - 2, x + 2, y + 2))
    for n in parsed.get("no_connects", []):
        add("no_connect", n.get("name", ""), n.get("unique_id", ""), _bbox(n["x"] - 2, n["y"] - 2, n["x"] + 2, n["y"] + 2))
    for b in parsed.get("wire_breaks", []):
        add("wire_break", b.get("designator", ""), b.get("unique_id", ""), _bbox(b["x"] - 5, b["y"] - 5, b["x"] + 5, b["y"] + 5))
    for key, kind in (("twists", "twist"), ("shields", "shield"), ("cables", "cable")):
        for o in parsed.get(key, []):
            add(kind, o.get("designator", ""), o.get("unique_id", ""), [o["x1"], o["y1"], o["x2"], o["y2"]])
    for n in parsed.get("notes", []):
        add("note", n["text"], n["unique_id"], [n["x1"], n["y1"], n["x2"], n["y2"]])
    for f in parsed.get("frames", []):
        add("frame", "", f["unique_id"], [f["x1"], f["y1"], f["x2"], f["y2"]])
    for p in parsed.get("pictures", []):
        add("picture", p["file_name"], p["unique_id"], [p["x1"], p["y1"], p["x2"], p["y2"]])
    for t in parsed.get("texts", []):
        width = max(1, len(t["text"])) * _CHAR_WIDTH
        just = t.get("justification", "bottom_left")
        x, y = t["x"], t["y"]
        x1 = x - width if just.endswith("right") else x - width / 2 if just.endswith("center") else x
        y1 = y - _TEXT_HEIGHT if just.startswith("top") else y - _TEXT_HEIGHT / 2 if just.startswith("center") else y
        if t.get("orientation", 0) % 2:  # vertical text: width runs along y
            add("text", t["text"], t["unique_id"], [x - _TEXT_HEIGHT, y, x, y + width])
        else:
            add("text", t["text"], t["unique_id"], [x1, y1, x1 + width, y1 + _TEXT_HEIGHT])
    return out


def objects_in_region(parsed: dict[str, Any], region: list[int]) -> dict[str, Any]:
    """Objects whose box lies inside region (mils, [x1, y1, x2, y2]) and those
    only partly inside, from object_boxes(). copy_objects copies an object
    only when Altium's own bounding box lies inside its region."""
    x1, y1, x2, y2 = min(region[0], region[2]), min(region[1], region[3]), max(region[0], region[2]), max(region[1], region[3])
    inside, partly = [], []
    for o in object_boxes(parsed):
        bx1, by1, bx2, by2 = o["bbox"]
        if bx1 >= x1 and by1 >= y1 and bx2 <= x2 and by2 <= y2:
            inside.append(o)
        elif bx1 < x2 and bx2 > x1 and by1 < y2 and by2 > y1:
            partly.append(o)
    return {"region": [x1, y1, x2, y2], "inside": inside, "partly_inside": partly}


def parse_wirdoc(file_path: Path | str) -> dict[str, Any]:
    """Parse an Altium Harness Wiring Diagram (.WirDoc) or Layout Drawing (.LdrDoc).

    Extracts placed connectors (RECORD=106), connector pins (RECORD=113),
    parameters/designators (RECORD=34 and RECORD=41), and net labels (RECORD=4).

    Returns:
        Structured dictionary containing connectors, pins, nets, and summary.
    """
    raw_records = extract_ole_records(file_path, "FileHeader")
    if not raw_records:
        return {"error": "Empty or invalid FileHeader stream", "connectors": []}
    return parse_wirdoc_records(raw_records, file_path)


def parse_wirdoc_records(
    raw_records: list[dict[str, str]], file_path: Path | str
) -> dict[str, Any]:
    """parse_wirdoc on already extracted records (record 0 is the header)."""
    # Record 0 is the stream header (|HEADER=...|Weight=...|...)
    header_rec = raw_records[0] if raw_records else {}
    records = raw_records[1:]  # 0-indexed matches internal Altium OwnerIndex

    connectors: dict[int, dict[str, Any]] = {}
    wires_dict: dict[int, dict[str, Any]] = {}
    splices_dict: dict[int, dict[str, Any]] = {}
    no_connects: dict[int, dict[str, Any]] = {}
    net_labels: list[dict[str, Any]] = []
    texts_list: list[dict[str, Any]] = []
    pins_by_index: dict[int, dict[str, Any]] = {}
    # Components nested in pin cavities (RECORD 106 owned by a RECORD 131
    # cavity container owned by the pin) or attached to a connector/splice
    # (106 in a RECORD 125 container), resolved after the first pass
    cavity_parts: list[tuple[int, int, dict[str, str]]] = []
    # Parameters of records not otherwise collected (e.g. cavity parts)
    other_params: dict[int, dict[str, str]] = {}
    # Twists, shields, cables (rectangles across wires) and wire breaks
    rect_objects: dict[int, dict[str, Any]] = {}
    wire_breaks: list[dict[str, Any]] = []
    # Drawn connections of the multi-board design (RECORD 112)
    signal_records: list[dict[str, str]] = []
    # Wire UniqueID -> UniqueIDs of the taps it runs through
    inline_taps: dict[str, list[str]] = {}
    # Closed-beta objects: count per kind, record numbers of the component-like
    # ones and the hot ends of their pins
    beta_counts: dict[str, int] = {}
    beta_components: set[int] = set()
    beta_pin_ends: list[tuple[float, float]] = []
    # Points of each connector's own graphics (body, title) for its bbox
    extents: dict[int, list[tuple[float, float]]] = {}

    # First pass: collect connectors, wires, splices, parameters, pins, and net labels
    for idx, props in enumerate(records):
        rtype = props.get("RECORD")
        if rtype in CLOSED_BETA_RECORDS:
            kind = CLOSED_BETA_RECORDS[rtype]
            beta_counts[kind] = beta_counts.get(kind, 0) + 1
            if rtype in CLOSED_BETA_LOST:
                beta_components.add(idx)

        if rtype == "106" and "OwnerIndex" in props:
            # Crimp/seal/plug in a cavity or an associated part, not a placed connector
            cavity_parts.append((int(props["OwnerIndex"]), idx, props))
        elif rtype in RECT_OBJECTS and "OwnerIndex" not in props:
            xa, xb = _coord(props, "Location.X"), _coord(props, "Corner.X")
            ya, yb = _coord(props, "Location.Y"), _coord(props, "Corner.Y")
            obj: dict[str, Any] = {
                "kind": RECT_OBJECTS[rtype],
                "x1": min(xa, xb),
                "y1": min(ya, yb),
                "x2": max(xa, xb),
                "y2": max(ya, yb),
                "designator": "",
                "rotation": int(props.get("Rotation", 0) or 0),
                "unique_id": props.get("UniqueID", ""),
                "wire_uids": _uid_list(
                    props, "ConnectedWiresUniqueIdsCount", "ConnectedWireUniqueId"
                ),
                "parameters": {},
                # stored inverted (FileFormatV5: Export_Boolean(!GetKeepAspect())):
                # "KeepAspect=T" in the file is an unlocked aspect ratio
                "keep_aspect": str(props.get("KeepAspect", "")).upper() not in ("T", "TRUE"),
            }
            obj["part_number"] = _text(props, "DesignItemId")
            obj["source_library"] = _text(props, "SourceLibraryName")
            if rtype == "117":
                obj["style"] = int(props.get("Style", 0) or 0)
                obj["drain_wire_uids"] = _uid_list(
                    props, "ConnectedPinWiresUniqueIdsCount", "ConnectedPinWireUniqueId"
                )
            if rtype in ("117", "123"):
                obj["comment"] = ""
                obj["component_kind"] = component_kind(props)
            rect_objects[idx] = obj
        elif rtype == "130":  # Wire break (cross-sheet connector)
            wire_breaks.append(
                {
                    "designator": props.get("Text", ""),
                    "x": _coord(props, "Location.X"),
                    "y": _coord(props, "Location.Y"),
                    # style 0 = arrows towards the wire end ("in"), 1 = away
                    # ("out"); orientation 0 = symbol right of the wire end,
                    # 1 above, 2 left, 3 below
                    "style": int(props.get("Style", 0) or 0),
                    "orientation": int(props.get("Orientation", 0) or 0),
                    "unique_id": props.get("UniqueID", ""),
                    "wire_uid": props.get("ConnectedObjectUniqueId", ""),
                    "wire": None,
                }
            )
        elif rtype == "106":  # Harness Connector
            connectors[idx] = {
                "index": idx,
                "designator": "?",
                "lib_reference": props.get("LibReference", ""),
                "source_library": _text(props, "SourceLibraryName"),
                "description": props.get("ComponentDescription", ""),
                "comment": props.get("ComponentDescription", ""),
                "location": {
                    "x": _coord(props, "Location.X"),
                    "y": _coord(props, "Location.Y"),
                },
                # quarter turns counter-clockwise about the location, then flipped
                # left to right when mirrored
                "orientation": int(props.get("Orientation", 0) or 0),
                "mirrored": props.get("IsMirrored") == "T",
                "unique_id": props.get("UniqueID", ""),
                # Each part of a multi-part connector is its own object with
                # all pins; only those of its current part are drawn on it
                "current_part_id": int(props.get("CurrentPartId", 1) or 1),
                "part_count": max(1, int(props.get("PartCount", 2) or 2) - 1),
                "design_item_id": _text(props, "DesignItemId"),
                "source_table": _text(props, "DatabaseTableName"),
                "component_kind": component_kind(props),
                "pins": [],
                "parameters": {},
                "associated_parts": [],
            }
        elif rtype == "107":  # Harness Wire
            count = int(props.get("LocationCount", 0))
            pts = []
            for vi in range(1, count + 1):
                pts.extend([_coord(props, f"X{vi}"), _coord(props, f"Y{vi}")])
            wires_dict[idx] = {
                "index": idx,
                "designator": "?",
                "net": "?",
                "points": pts,
                "design_item_id": props.get("DesignItemId", ""),
                "source_library": props.get("SourceLibraryName", ""),
                "unique_id": props.get("UniqueID", ""),
                "end_vertex1_conn_uid": props.get(
                    "EndVertex1ConnectedObjectUniqueID", ""
                ),
                "end_vertex2_conn_uid": props.get(
                    "EndVertex2ConnectedObjectUniqueID", ""
                ),
                "component_kind": COMPONENT_KIND_NAMES.get(
                    int(props.get("ComponentKind", 0) or 0), "standard"
                ),
                "description": "",  # its Description parameter, set below
                # drawing colours (TColor), under the names the write tool takes;
                # Altium omits black (0)
                "tcolor": int(props.get("Color", 0) or 0),
                "tcolor_secondary": int(props.get("SecondaryColor", 0) or 0),
                "tcolor_tertiary": int(props.get("TertiaryColor", 0) or 0),
                "tcolor_border": int(props.get("BorderColor", 0) or 0),
                "parameters": {},
                # parameters drawn on the sheet besides designator and comment
                "shown_parameters": [],
            }
            for key, field in (
                ("vault_guid", "VaultGUID"),
                ("item_guid", "ItemGUID"),
                ("revision_guid", "RevisionGUID"),
            ):
                if props.get(field):  # a workspace library part
                    wires_dict[idx][key] = props[field]
            inline_taps[props.get("UniqueID", "")] = _uid_list(
                props, "ConnectedInlineSplicesUniqueIdsCount", "ConnectedInlineSpliceUniqueId"
            )
        elif rtype == "108":  # Harness Splice
            sx = _coord(props, "Location.X")
            sy = _coord(props, "Location.Y")
            conn_count = int(props.get("ConnectedWiresUniqueIdsCount", 0))
            conn_wire_uids = [
                props[f"ConnectedWireUniqueId{ci}"]
                for ci in range(1, conn_count + 1)
                if f"ConnectedWireUniqueId{ci}" in props
            ]
            splices_dict[idx] = {
                "index": idx,
                "designator": "?",
                # A tap joins its branch wires, which end on it, to the wire
                # running through it (Altium: THarnessSpliceStyle.eInline)
                "style": "tap" if props.get("Style") == "1" else "splice",
                "location": {
                    "x": sx,
                    "y": sy,
                },
                "unique_id": props.get("UniqueID", ""),
                "connected_wires_count": conn_count,
                "connected_wire_uids": conn_wire_uids,
                "associated_parts": [],
            }
            if splices_dict[idx]["style"] == "tap":
                splices_dict[idx].update(
                    orientation=int(props.get("Orientation", 0) or 0),
                    through_wire=None,
                    through_wire_uid=props.get("ConnectedObjectUniqueId", ""),
                    branch_wires=[],
                )
        elif rtype == "119":  # Harness No-Connect
            no_connects[idx] = {
                "x": _coord(props, "Location.X"),
                "y": _coord(props, "Location.Y"),
                "name": props.get("Text", ""),
                "unique_id": props.get("UniqueID", ""),
            }
        elif rtype == "112":  # Harness Logical Signal
            signal_records.append(props)
        elif rtype in ("14", "4") and int(props.get("OwnerIndex", -1)) in connectors:
            # A connector's body rectangle and title: part of its bounding box
            # (only the part drawn on this part object; other parts' bodies
            # are listed too and carry their OwnerPartId)
            owner = int(props["OwnerIndex"])
            if int(props.get("OwnerPartId", 0) or 0) in (
                -1,
                0,
                connectors[owner]["current_part_id"],
            ):
                pts = [(_coord(props, "Location.X"), _coord(props, "Location.Y"))]
                if rtype == "14":
                    pts.append((_coord(props, "Corner.X"), _coord(props, "Corner.Y")))
                extents.setdefault(owner, []).extend(pts)
        elif rtype in ["34", "41"]:  # Component / Wire / Splice Parameter
            owner = int(props.get("OwnerIndex", -1))
            name = props.get("Name", "")
            val = props.get("Text", "")
            if owner in connectors:
                if name in ("Designator", "Comment"):
                    connectors[owner][f"{name.lower()}_hidden"] = (
                        props.get("IsHidden") == "T"
                    )
                if name == "Designator" and val:
                    connectors[owner]["designator"] = val
                elif name:
                    if name != "PinUniqueId":
                        connectors[owner]["parameters"][name] = val
                    if name == "Comment" and val:
                        connectors[owner]["comment"] = val
            elif owner in wires_dict:
                # Visible label positions (hidden ones need no clearance)
                if (
                    name in ("Designator", "Comment")
                    and "Location.X" in props
                    and props.get("IsHidden") != "T"
                ):
                    wires_dict[owner][f"{name.lower()}_pos"] = {
                        "x": _coord(props, "Location.X"),
                        "y": _coord(props, "Location.Y"),
                    }
                if name == "Designator" and val:
                    wires_dict[owner]["designator"] = val
                elif name == "Comment" and val:
                    wires_dict[owner]["net"] = val
                elif name:
                    wires_dict[owner]["parameters"][name] = val
                    if rtype == "41" and props.get("IsHidden") != "T":
                        wires_dict[owner]["shown_parameters"].append(name)
            elif owner in splices_dict and name == "Designator" and val:
                splices_dict[owner]["designator"] = val
            elif owner in rect_objects and name:
                obj = rect_objects[owner]
                value = "" if val == "*" else val
                if name in ("Designator", "Comment"):
                    obj[name.lower()] = value
                else:
                    obj["parameters"][name] = value
            elif name and rtype == "41":
                other_params.setdefault(owner, {})[name] = val
        elif rtype == "113":  # Harness Connector Pin
            owner = int(props.get("OwnerIndex", -1))
            if owner in connectors:
                x_base = _coord(props, "Location.X")
                y_base = _coord(props, "Location.Y")
                length = _coord(props, "PinLength")
                orient = int(props.get("PinConglomerate", 0)) & 0x03
                hx, hy = _pin_hot_end(props)

                conn_count = int(props.get("ConnectedWiresUniqueIdsCount", 0))
                conn_wire_uids = [
                    props[f"ConnectedWireUniqueId{ci}"]
                    for ci in range(1, conn_count + 1)
                    if f"ConnectedWireUniqueId{ci}" in props
                ]

                pins_by_index[idx] = {
                    "designator": props.get("Designator", ""),
                    "name": props.get("Name", ""),
                    "electrical": int(props.get("Electrical", 0)),
                    "location": {
                        "x": x_base,
                        "y": y_base,
                    },
                    "hot_end": {
                        "x": hx,
                        "y": hy,
                    },
                    "length": length,
                    "orientation": orient,
                    "unique_id": props.get("UniqueID", ""),
                    "connected_wire_uids": conn_wire_uids,
                    "connected_wire": None,
                    "net": None,
                    "is_no_connect": False,
                    "no_connect_id": None,
                    "owner_part_id": int(props.get("OwnerPartId", 0) or 0),
                    "cavity_parts": [],
                }
                connectors[owner]["pins"].append(pins_by_index[idx])
            elif owner in beta_components:
                beta_pin_ends.append(_pin_hot_end(props))
        elif rtype in [
            "4",
            "25",
        ]:  # 4: sheet text (valid), 25: net label (invalid in a harness project)
            text = props.get("Text", "").strip()
            # Text owned by a connector (e.g. its title) belongs to it, not the sheet
            if text and "OwnerIndex" not in props:
                (texts_list if rtype == "4" else net_labels).append(
                    {
                        "text": text,
                        "x": _coord(props, "Location.X"),
                        "y": _coord(props, "Location.Y"),
                        "color": props.get("Color", ""),
                        "unique_id": props.get("UniqueID", ""),
                    }
                )

    # Cavity contents: 106 -> 131 cavity container (AssociatedObjectType =
    # slot) -> 113 pin; associated parts: 106 -> 125 -> connector 106 or
    # splice 108. Altium writes each crimp twice with the same UniqueID;
    # keep one.
    for container_idx, part_idx, props in cavity_parts:
        container = records[container_idx] if container_idx < len(records) else {}
        params = {
            k: v
            for k, v in other_params.get(part_idx, {}).items()
            if k != "Comment" and v != "*"
        }
        owner_idx = int(container.get("OwnerIndex", -1))
        if container.get("RECORD") == "125":
            owner = connectors.get(owner_idx) or splices_dict.get(owner_idx)
            parts = owner["associated_parts"] if owner else None
            part_type = None
        else:
            pin = pins_by_index.get(owner_idx)
            parts = pin["cavity_parts"] if pin else None
            part_type = CAVITY_PART_TYPES.get(
                int(container.get("AssociatedObjectType", 0) or 0), "other"
            )
        if parts is None:
            continue
        uid = props.get("UniqueID", "")
        known = next((p for p in parts if p["unique_id"] == uid), None)
        if known is not None:  # second copy of the part, which holds its parameters
            known["parameters"].update(params)
            continue
        part = {
            "part_number": _text(props, "DesignItemId"),
            "source_library": _text(props, "SourceLibraryName"),
            "source_table": _text(props, "DatabaseTableName"),
            "description": _text(props, "ComponentDescription"),
            "component_kind": component_kind(props),
            "unique_id": uid,
            "parameters": params,
        }
        if part_type is not None:
            part = {"type": part_type, **part}
        parts.append(part)

    # Strip and pull-off lengths: on a crimp, on the pin of an empty cavity (on a
    # filled one they are left over: Altium reads the crimp's) or on a no-connect
    for idx, pin in pins_by_index.items():
        for part in pin["cavity_parts"]:
            if part["type"] == "crimp":
                part.update(termination_lengths(part["parameters"]))
        lengths = termination_lengths(other_params.get(idx, {}))
        if lengths and pin["cavity_parts"]:
            pin["unused_lengths"] = lengths
        else:
            pin.update(lengths)
    for idx, nc in no_connects.items():
        nc.update(termination_lengths(other_params.get(idx, {})))
    no_connects_list = list(no_connects.values())
    for idx, s in splices_dict.items():
        s["parameters"] = {
            k: "" if v == "*" else v for k, v in other_params.get(idx, {}).items()
        }

    for w in wires_dict.values():
        text = w["parameters"].get("Description", "")
        w["description"] = "" if text == "*" else text

    logical_signals = _logical_signals(signal_records, connectors, no_connects_list)

    # Pins not drawn on their part object belong to another part of the
    # connector (which lists them itself): drop them, but report cavity parts
    # left in them (written by tools that ignored the part)
    for c in connectors.values():
        visible = []
        for pin in c["pins"]:
            owner_part = pin.pop("owner_part_id")
            if owner_part <= 0 or owner_part == c["current_part_id"]:
                visible.append(pin)
                continue
            if pin["cavity_parts"]:
                c.setdefault("hidden_pin_cavity_parts", []).append(
                    {
                        "pin": pin["designator"],
                        "part_numbers": [p["part_number"] for p in pin["cavity_parts"]],
                    }
                )
        c["pins"] = visible

    # Bounding box (DXP units) of each connector: location, body, title, pins
    for idx, c in connectors.items():
        pts = [(c["location"]["x"], c["location"]["y"]), *extents.get(idx, [])]
        for pin in c["pins"]:
            pts.append((pin["location"]["x"], pin["location"]["y"]))
            pts.append((pin["hot_end"]["x"], pin["hot_end"]["y"]))
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        c["bbox"] = [min(xs), min(ys), max(xs), max(ys)]

    # Wires linked to twists/shields/cables and wire breaks, by designator
    wire_des_by_uid = {w["unique_id"]: w["designator"] for w in wires_dict.values()}
    rect_lists: dict[str, list[dict[str, Any]]] = {k: [] for k in RECT_OBJECTS.values()}
    for obj in rect_objects.values():
        obj["wires"] = [wire_des_by_uid.get(u, u) for u in obj.pop("wire_uids")]
        if "drain_wire_uids" in obj:
            obj["drain_wires"] = [
                wire_des_by_uid.get(u, u) for u in obj.pop("drain_wire_uids")
            ]
            obj["pin"] = shield_pin(obj)
        rect_lists[obj.pop("kind")].append(obj)
    for brk in wire_breaks:
        wire = next(
            (
                w
                for w in wires_dict.values()
                if w["unique_id"] == brk["wire_uid"]
                or brk["unique_id"]
                in (w["end_vertex1_conn_uid"], w["end_vertex2_conn_uid"])
                or (
                    len(w["points"]) >= 4
                    and (brk["x"], brk["y"])
                    in (
                        (w["points"][0], w["points"][1]),
                        (w["points"][-2], w["points"][-1]),
                    )
                )
            ),
            None,
        )
        brk["wire"] = wire["designator"] if wire else None
        brk.pop("wire_uid")

    # Resolve comment if "=PartNumber" or empty
    for c in connectors.values():
        if c.get("comment") == "=PartNumber" or not c.get("comment"):
            c["comment"] = c["parameters"].get(
                "PartNumber",
                c["parameters"].get("Manufacturer Part Number 1", c["description"]),
            )

    # Second pass: Associate No-Connect directives to pins
    for c in connectors.values():
        for pin in c["pins"]:
            hx, hy = pin["hot_end"]["x"], pin["hot_end"]["y"]
            for nc in no_connects_list:
                if (nc["x"] == hx and nc["y"] == hy) or (
                    nc["unique_id"] and nc["unique_id"] == pin["unique_id"]
                ):
                    pin["is_no_connect"] = True
                    pin["no_connect_id"] = nc["name"]
                    break

    # Third pass: Associate wires to pins and splices
    pin_by_uid = {}
    pin_by_hotend = {}
    for c in connectors.values():
        for pin in c["pins"]:
            pin_by_uid[pin["unique_id"]] = (c, pin)
            pin_by_hotend[(pin["hot_end"]["x"], pin["hot_end"]["y"])] = (c, pin)

    splice_by_uid = {}
    splice_by_loc = {}
    for s in splices_dict.values():
        splice_by_uid[s["unique_id"]] = s
        splice_by_loc[(s["location"]["x"], s["location"]["y"])] = s

    end_pins: dict[int, list[dict[str, Any]]] = {}  # the same, as pin records
    for w in wires_dict.values():
        pts = w["points"]
        # [connector, pin] at each end attached to a connector pin
        w["end_pins"] = []
        end_pins[id(w)] = []
        if len(pts) >= 4:
            e1 = (pts[0], pts[1])
            e2 = (pts[-2], pts[-1])
            w_net = w["net"] if w["net"] not in UNNAMED else None

            # Endpoint 1
            matched_pin1 = pin_by_uid.get(
                w["end_vertex1_conn_uid"]
            ) or pin_by_hotend.get(e1)
            if matched_pin1:
                c1, p1 = matched_pin1
                w["end_pins"].append([c1["designator"], p1["designator"]])
                end_pins[id(w)].append(p1)
                p1["connected_wire"] = w["designator"]
                if w_net and not p1["net"]:
                    p1["net"] = w_net

            # Endpoint 2
            matched_pin2 = pin_by_uid.get(
                w["end_vertex2_conn_uid"]
            ) or pin_by_hotend.get(e2)
            if matched_pin2:
                c2, p2 = matched_pin2
                w["end_pins"].append([c2["designator"], p2["designator"]])
                end_pins[id(w)].append(p2)
                p2["connected_wire"] = w["designator"]
                if w_net and not p2["net"]:
                    p2["net"] = w_net

    # Fourth pass: Trace and propagate nets across splices
    wire_groups = Groups()
    # each tap's through wire, else its first branch wire
    taps: list[dict[str, Any] | None] = []
    for s in splices_dict.values():
        s_loc = (s["location"]["x"], s["location"]["y"])
        s_uid = s["unique_id"]
        splice_wires = []
        for w in wires_dict.values():
            pts = w["points"]
            if len(pts) >= 4:
                e1 = (pts[0], pts[1])
                e2 = (pts[-2], pts[-1])
                if (
                    w["end_vertex1_conn_uid"] == s_uid
                    or w["end_vertex2_conn_uid"] == s_uid
                    or e1 == s_loc
                    or e2 == s_loc
                    or w["unique_id"] in s["connected_wire_uids"]
                ):
                    splice_wires.append(w)
        for w in splice_wires[1:]:
            wire_groups.join(id(w), id(splice_wires[0]))
        if s["style"] == "tap":
            through = next(
                (
                    w
                    for w in wires_dict.values()
                    if (w["unique_id"] and w["unique_id"] == s["through_wire_uid"])
                    or (not s["through_wire_uid"] and s_uid in inline_taps[w["unique_id"]])
                ),
                None,
            )
            branches = [w for w in splice_wires if w is not through]
            s["branch_wires"] = [w["designator"] for w in branches]
            if through is not None:
                s["through_wire"] = through["designator"]
                s["through_wire_uid"] = through["unique_id"]
                for w in branches:
                    wire_groups.join(id(w), id(through))
            taps.append(through or next(iter(branches), None))
            continue

        splice_pins = []
        splice_net_names = []
        for w in splice_wires:
            if w["net"] not in UNNAMED:
                splice_net_names.append(w["net"])
            for pt in [
                (w["points"][0], w["points"][1]),
                (w["points"][-2], w["points"][-1]),
            ]:
                if pt in pin_by_hotend:
                    splice_pins.append(pin_by_hotend[pt][1])

        chosen_net = None
        if splice_net_names:
            chosen_net = splice_net_names[0]
        else:
            for p in splice_pins:
                if p["net"]:
                    chosen_net = p["net"]
                    break

        if chosen_net:
            for p in splice_pins:
                p["net"] = chosen_net

    # A net through a tap is one net: every wire joined by taps and splices around
    # it. It takes the name of the wire through the first tap, else of the first
    # wire that has one.
    named: set[Any] = set()
    for first in taps:
        if first is None or wire_groups.find(id(first)) in named:
            continue
        group = wire_groups.find(id(first))
        named.add(group)
        members = [w for w in wires_dict.values() if wire_groups.find(id(w)) == group]
        pins = [p for w in members for p in end_pins[id(w)]]
        names = [w["net"] for w in [first, *members] if w["net"] not in UNNAMED]
        names += [p["net"] for p in pins if p["net"]]
        for p in pins if names else ():
            p["net"] = names[0]

    # Fifth pass: Spatial fallback for net labels touching pins
    for c in connectors.values():
        for pin in c["pins"]:
            if not pin["net"]:
                hx, hy = pin["hot_end"]["x"], pin["hot_end"]["y"]
                px, py = pin["location"]["x"], pin["location"]["y"]
                candidates = [
                    nl["text"]
                    for nl in net_labels
                    if (abs(nl["y"] - hy) <= 8 and abs(nl["x"] - hx) <= 45)
                    or (abs(nl["y"] - py) <= 8 and abs(nl["x"] - px) <= 45)
                ]
                if candidates:
                    pin["net"] = candidates[0]

    connector_list = sorted(connectors.values(), key=lambda c: c["designator"])
    total_pins = sum(len(c["pins"]) for c in connector_list)
    connected_pins = sum(
        sum(
            1
            for p in c["pins"]
            if p["net"] is not None or p.get("connected_wire") is not None
        )
        for c in connector_list
    )

    wires_list = sorted(wires_dict.values(), key=lambda w: w["designator"])
    splices_list = sorted(splices_dict.values(), key=lambda s: s["designator"])
    graphics = sheet_graphics(records)
    # Sheet texts with their font, orientation and justification
    texts_list = graphics["texts"]

    result = {
        "file_path": str(Path(file_path).resolve()),
        "header": {
            "version": header_rec.get("HEADER", ""),
            "minor_version": header_rec.get("MinorVersion", ""),
            "unique_id": header_rec.get("UniqueID", ""),
        },
        "summary": {
            "connector_count": len(connector_list),
            "wire_count": len(wires_list),
            "splice_count": len(splices_list),
            "no_connect_count": len(no_connects_list),
            "total_pins": total_pins,
            "connected_pins": connected_pins,
            "text_count": len(texts_list),
            "net_label_count": len(net_labels),
            "unique_net_count": 0,  # _index_nets
            "twist_count": len(rect_lists["twists"]),
            "shield_count": len(rect_lists["shields"]),
            "cable_count": len(rect_lists["cables"]),
            "wire_break_count": len(wire_breaks),
            "note_count": len(graphics["notes"]),
            "frame_count": len(graphics["frames"]),
            "picture_count": len(graphics["pictures"]),
        },
        "connectors": connector_list,
        "wires": wires_list,
        "splices": splices_list,
        "twists": rect_lists["twists"],
        "shields": rect_lists["shields"],
        "cables": sorted(rect_lists["cables"], key=lambda c: c["designator"]),
        "wire_breaks": wire_breaks,
        "no_connects": no_connects_list,
        "logical_signals": logical_signals,
        "texts": texts_list,
        "notes": graphics["notes"],
        "frames": graphics["frames"],
        "pictures": graphics["pictures"],
        "lines": graphics["lines"],
        "net_labels": net_labels,
        "document_parameters": document_parameters(records),
        **({"length_unit": _length_unit(records)} if Path(file_path).suffix.lower() == ".wirdoc" else {}),
        "nets": [],
        "net_connections": {},
    }
    mark_connections([("", result)])
    _index_nets(result)
    mark_wired_signals(result)
    # Counts of what most sheets do not have: absent when 0
    for key, count in (
        ("tap_count", len(taps)),
        ("logical_signal_count", len(logical_signals)),
        ("unwired_signal_count", sum(not s["wired"] for s in logical_signals)),
    ):
        if count:
            result["summary"][key] = count
    if beta_counts:
        result["closed_beta_objects"] = {
            "counts": beta_counts,
            "lost_on_save": [
                name for r in CLOSED_BETA_LOST if (name := CLOSED_BETA_RECORDS[r]) in beta_counts
            ],
            # hot ends of their pins, which no connector lists
            "pin_ends_mils": [[round(v * 10, 4) for v in end] for end in beta_pin_ends],
        }
    return result


def _index_nets(parsed: dict[str, Any]) -> None:
    """Set a sheet's net lists (nets, net_connections: net -> its pins) from the
    nets of its pins."""
    nets_to_pins: dict[str, list[dict[str, Any]]] = {}
    for c in parsed["connectors"]:
        for pin in c["pins"]:
            if pin["net"]:
                nets_to_pins.setdefault(pin["net"], []).append(
                    {
                        "connector": c["designator"],
                        "pin": pin["designator"],
                        "pin_name": pin["name"],
                        "electrical": pin["electrical"],
                    }
                )
    parsed["net_connections"] = nets_to_pins
    parsed["nets"] = sorted({nl["text"] for nl in parsed["net_labels"]}.union(nets_to_pins))
    parsed["summary"]["unique_net_count"] = len(parsed["nets"])


def _logical_signals(
    signal_records: list[dict[str, str]],
    connectors: dict[int, dict[str, Any]],
    no_connects: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The connections a multi-board design intends (RECORD 112), each between two
    connector pins ("P1.1") or no-connects ("NC1"). connectors with all their
    pins, those of other parts included."""
    names = {nc["unique_id"]: nc["name"] for nc in no_connects}
    names |= {c["unique_id"]: c["designator"] for c in connectors.values()}
    names |= {
        p["unique_id"]: f"{c['designator']}.{p['designator']}"
        for c in connectors.values()
        for p in c["pins"]
    }
    signals = []
    for props in signal_records:
        signal: dict[str, Any] = {"name": props.get("Name", "")}
        for n in ("1", "2"):
            # an end on a no-connect has no pin
            uid = props.get(f"HarnessLogicalSignalConnection{n}Pin") or props.get(
                f"HarnessLogicalSignalConnection{n}Comp", ""
            )
            signal[f"end{n}"] = names.get(uid) or f"(not on the sheet: {uid or 'no object'})"
            signal[f"end{n}_uid"] = uid
        signal["system_design_unique_id"] = props.get("SystemDesignUniqueId", "")
        signal["unique_id"] = props.get("UniqueID", "")
        signals.append(signal)
    return signals


def parse_prjhar(file_path: Path | str) -> dict[str, Any]:
    """Parse an Altium Harness Project file (.PrjHar).

    Extracts project settings, parameters, and associated design documents.
    """
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Project not found: {path}")

    config = configparser.ConfigParser(interpolation=None, strict=False)
    # Altium project files are Windows UTF-8 with BOM or ANSI/Latin-1
    try:
        config.read(str(path), encoding="utf-8-sig")
    except UnicodeDecodeError:
        config.read(str(path), encoding="latin-1")

    documents: list[dict[str, str]] = []
    parameters: dict[str, str] = {}
    repeated: list[str] = []  # names listed twice (the last value is reported)

    for section in config.sections():
        if section.lower().startswith("document"):
            doc_path = config.get(section, "DocumentPath", fallback="")
            if doc_path:
                ext = Path(doc_path).suffix.lower()
                kind_map = {
                    ".wirdoc": "HarnessWiringDiagram",
                    ".ldrdoc": "HarnessLayoutDrawing",
                    ".bomdoc": "BOM",
                    ".hardwf": "HarnessDrawing",
                }
                documents.append(
                    {
                        "path": doc_path,
                        "kind": kind_map.get(ext, "Unknown"),
                    }
                )
        elif section.lower().startswith("parameter"):
            name = config.get(section, "Name", fallback="")
            val = config.get(section, "Value", fallback="")
            if name:
                if name in parameters and name not in repeated:
                    repeated.append(name)
                parameters[name] = val

    return {
        "project_path": str(path.resolve()),
        "parameters": parameters,
        "project_parameters": dict(parameters),
        **({"repeated_project_parameters": repeated} if repeated else {}),
        "documents": documents,
        "document_count": len(documents),
    }


def find_workspace_harness(start_dir: Path | str | None = None) -> Path | None:
    """Find the most relevant .PrjHar or .WirDoc file in the workspace or search paths."""
    start = Path(start_dir) if start_dir else Path.cwd()
    curr = start.resolve()
    for _ in range(5):
        # Look for .PrjHar first
        prjhars = list(curr.glob("*.PrjHar")) + list(curr.glob("*/*.PrjHar"))
        if prjhars:
            return prjhars[0]
        # Look for .WirDoc
        wirdocs = list(curr.glob("*.WirDoc")) + list(curr.glob("*/*.WirDoc"))
        if wirdocs:
            return wirdocs[0]
        if curr.parent == curr:
            break
        curr = curr.parent
    return None


def get_harness_wiring_docs(file_path: Path | str) -> list[Path]:
    """Get all .WirDoc Path objects from a .PrjHar or single .WirDoc."""
    p = Path(file_path)
    if not p.exists():
        return []
    if p.suffix.lower() == ".prjhar":
        prj = parse_prjhar(p)
        docs: list[Path] = []
        for doc in prj["documents"]:
            if doc["kind"] == "HarnessWiringDiagram":
                w_path = p.parent / doc["path"]
                if w_path.exists():
                    docs.append(w_path)
        return docs
    elif p.suffix.lower() in [".wirdoc", ".ldrdoc"]:
        return [p]
    return []


def parse_harness_sheets(file_path: Path | str) -> list[tuple[Path, dict[str, Any]]]:
    """Every wiring diagram of a .PrjHar (or the one .WirDoc) with its
    parse_wirdoc output, the connections and unnamed nets of its pins taken over
    all sheets: a wire broken over two of them is one connection."""
    sheets = [(doc, parse_wirdoc(doc)) for doc in get_harness_wiring_docs(file_path)]
    if len(sheets) > 1:
        mark_connections([(doc.name, parsed) for doc, parsed in sheets])
        for _, parsed in sheets:
            _index_nets(parsed)
    return sheets


def get_harness_components(
    file_path: Path | str, include_parameters: bool = False
) -> list[dict[str, Any]]:
    """Get standardized component list from a .WirDoc or .PrjHar file.

    Compatible with the output format of `get_project_components`.
    """
    all_components: list[dict[str, Any]] = []

    for w_path, data in parse_harness_sheets(file_path):
        for c in data.get("connectors", []):
            comp: dict[str, Any] = {
                "designator": c["designator"],
                "comment": c["comment"],
                "description": c["description"],
                "lib_reference": c["lib_reference"],
                "sheet": w_path.name,
                "document_path": str(w_path.resolve()),
                "location": c["location"],
                "pin_count": len(c["pins"]),
                "pins": c["pins"],
            }
            if include_parameters:
                comp["parameters"] = c.get("parameters", {})
            all_components.append(comp)

    return all_components


def get_harness_designators(file_path: Path | str) -> list[str]:
    """Get all component designators in a harness document or project."""
    components = get_harness_components(file_path, include_parameters=False)
    return [comp["designator"] for comp in components if comp.get("designator")]


def get_harness_component_data(
    file_path: Path | str, cmp_designators: list[str] | None = None
) -> dict[str, Any]:
    """Get detailed component data for requested designators (or all).

    Compatible with `get_component_data`.
    """
    all_components = get_harness_components(file_path, include_parameters=True)
    if not cmp_designators:
        return {"components": all_components}

    matched: list[dict[str, Any]] = []
    missing: list[str] = []
    comp_map = {c["designator"]: c for c in all_components}

    for des in cmp_designators:
        if des in comp_map:
            matched.append(comp_map[des])
        else:
            missing.append(des)

    res: dict[str, Any] = {"components": matched}
    if missing:
        res["missing_designators"] = missing
    return res


def get_harness_schematic_data(
    file_path: Path | str, cmp_designators: list[str] | None = None
) -> list[dict[str, Any]]:
    """Get schematic component data for requested designators (or all).

    Compatible with `get_schematic_data`.
    """
    all_components = get_harness_components(file_path, include_parameters=True)
    if not cmp_designators:
        return all_components

    des_set = set(cmp_designators)
    return [c for c in all_components if c["designator"] in des_set]


def get_harness_component_pins(
    file_path: Path | str, cmp_designators: list[str] | None = None
) -> list[dict[str, Any]]:
    """Get pin data for requested components (or all).

    Compatible with `get_component_pins`.
    """
    all_components = get_harness_components(file_path, include_parameters=False)
    des_set = set(cmp_designators) if cmp_designators else None

    result: list[dict[str, Any]] = []
    for c in all_components:
        if des_set is not None and c["designator"] not in des_set:
            continue
        result.append(
            {
                "designator": c["designator"],
                "x": c["location"]["x"],
                "y": c["location"]["y"],
                "rotation": 0,
                "layer": "HarnessWiringDiagram",
                "sheet": c["sheet"],
                "pins": c["pins"],
            }
        )
    return result


def get_harness_nets(file_path: Path | str) -> list[str]:
    """Get all unique net names across a harness project or document."""
    nets: set[str] = set()
    for _, data in parse_harness_sheets(file_path):
        nets.update(data.get("nets", []))
    return sorted(nets)


def get_harness_net_connections(
    file_path: Path | str, net_names: list[str] | None = None
) -> list[dict[str, Any]]:
    """Get pin connections for specified nets (or all nets).

    Compatible with `get_net_connections`.
    """
    all_connections: dict[str, list[dict[str, Any]]] = {}

    for w_path, data in parse_harness_sheets(file_path):
        for net, pins in data.get("net_connections", {}).items():
            if net not in all_connections:
                all_connections[net] = []
            for p in pins:
                all_connections[net].append(
                    {
                        "component": p["connector"],
                        "designator": p["connector"],
                        "pin": p["pin"],
                        "pad": p["pin"],
                        "pin_name": p["pin_name"],
                        "sheet": w_path.name,
                    }
                )

    net_filter = set(net_names) if net_names else None
    results: list[dict[str, Any]] = []

    for net_name in sorted(all_connections.keys()):
        if net_filter is not None and net_name not in net_filter:
            continue
        results.append(
            {
                "net": net_name,
                "pins": all_connections[net_name],
                "pin_count": len(all_connections[net_name]),
            }
        )

    return results


def get_harness_property_names(file_path: Path | str) -> list[str]:
    """Get all property and parameter names available across harness components."""
    components = get_harness_components(file_path, include_parameters=True)
    prop_names: set[str] = set()
    for comp in components:
        for k in comp:
            if k != "parameters":
                prop_names.add(k)
        for pk in comp.get("parameters", {}):
            prop_names.add(pk)
    return sorted(prop_names)


def get_harness_property_values(
    file_path: Path | str, property_name: str
) -> list[dict[str, Any]]:
    """Get the value of a specific property for all harness components."""
    components = get_harness_components(file_path, include_parameters=True)
    values: list[dict[str, Any]] = []
    for comp in components:
        des = comp["designator"]
        val = None
        if property_name in comp:
            val = comp[property_name]
        elif property_name in comp.get("parameters", {}):
            val = comp["parameters"][property_name]

        if val is not None:
            values.append(
                {
                    "designator": des,
                    property_name: val,
                }
            )
    return values


def get_harness_erc_violations(file_path: Path | str) -> dict[str, Any]:
    """Perform rule check on harness documents (.WirDoc / .PrjHar).

    Detects:
    - Unannotated designators (e.g. 'P?')
    - Duplicate designators
    - Unconnected pins
    - Single-pin nets
    - Missing component references (no LibReference or PartNumber)
      (the parts of a multi-part connector count as one connector)
    - Altium's checks of the intended connections of a multi-board design
      (unwired, wrong pin, shorted nets), of taps and of the segments of a broken
      wire (harness_connections), under Altium's names and default levels
    """
    violations: list[dict[str, str]] = []

    seen_designators: dict[str, str] = {}
    # net -> its pins; a pin that several parts of a connector show counts once
    all_net_connections: dict[str, dict[Any, str]] = {}

    parsed_sheets = parse_harness_sheets(file_path)
    sheets: list[tuple[str, dict[str, Any]]] = [(doc.name, data) for doc, data in parsed_sheets]
    parts_of = {id(c): parts for _, parts in connector_parts(sheets) for c in parts}

    def is_open(pin: dict[str, Any]) -> bool:
        return not (pin.get("net") or pin.get("is_no_connect") or pin.get("connected_wire"))

    for doc, data in parsed_sheets:
        for c in data.get("connectors", []):
            des = c["designator"]
            parts = parts_of[id(c)]
            is_first = c is parts[0]
            # 1. Unannotated designator check
            if "?" in des:
                violations.append(
                    {
                        "level": "Error",
                        "type": "Unannotated Designator",
                        "detail": (
                            f"Component has unannotated designator '{des}' in {doc.name}"
                        ),
                    }
                )
            # 2. Duplicate designator check
            elif is_first and des in seen_designators:
                violations.append(
                    {
                        "level": "Error",
                        "type": "Duplicate Designator",
                        "detail": (
                            f"Duplicate designator '{des}' found in {doc.name} "
                            f"(also in {seen_designators[des]})"
                        ),
                    }
                )
            elif is_first:
                seen_designators[des] = doc.name

            # 3. Missing part number / lib reference check
            if (
                is_first
                and not c.get("lib_reference")
                and not any(o.get("parameters", {}).get("PartNumber") for o in parts)
            ):
                violations.append(
                    {
                        "level": "Warning",
                        "type": "Missing Component Reference",
                        "detail": (
                            f"Component '{des}' has no library reference or "
                            f"PartNumber in {doc.name}"
                        ),
                    }
                )

            # Check pins. A pin that several parts show is open when it is open on
            # all of them, and reported on the first
            elsewhere = {
                p["designator"]
                for n, o in enumerate(parts)
                for p in o.get("pins", [])
                if o is not c and (not is_open(p) or any(c is later for later in parts[n + 1 :]))
            }
            for pin in c.get("pins", []):
                p_des = pin["designator"]
                p_net = pin.get("net")
                if is_open(pin):
                    if p_des in elsewhere:
                        continue
                    violations.append(
                        {
                            "level": "Warning",
                            "type": "Unconnected Pin",
                            "detail": (
                                f"Unconnected pin {des}.{p_des} "
                                f"({pin.get('name', '')}) in {doc.name}"
                            ),
                        }
                    )
                elif p_net:
                    key = (id(parts[0]), p_des) if len(parts) > 1 and p_des else id(pin)
                    all_net_connections.setdefault(p_net, {})[key] = f"{des}.{p_des}"

    # 4. Single pin nets check
    for net, pins in all_net_connections.items():
        if len(pins) == 1:
            violations.append(
                {
                    "level": "Warning",
                    "type": "Single Pin Net",
                    "detail": f"Net '{net}' has only 1 connection ({next(iter(pins.values()))})",
                }
            )

    violations += [
        {k: issue[k] for k in ("level", "type", "detail")} for issue in wiring_issues(sheets)
    ]

    fatal_count = sum(1 for v in violations if v["level"] == "Fatal")
    error_count = sum(1 for v in violations if v["level"] == "Error")
    warning_count = sum(1 for v in violations if v["level"] == "Warning")

    return {
        "total": len(violations),
        "fatal": fatal_count,
        "errors": error_count,
        "warnings": warning_count,
        "violations": violations,
        "source": "harness_erc",
    }
