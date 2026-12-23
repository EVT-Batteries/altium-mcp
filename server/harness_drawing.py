"""Read and edit Altium Draftsman drawings (.HarDwf, .PCBDwf) on the saved file.

Draftsman has no script interface. Its document is the DataContract XML of
``Altium.Designer.PcbDrawing.DataSerialization.V1.DrawingDocumentData``
(decompiled ``Altium.Designer.PcbDrawing.dll``, ``DataSerializationService``),
written through K4os ``LZ4Stream`` (legacy lz4net format): a sequence of
chunks, each ``varint flags`` (1 = compressed, 2 = high compression),
``varint raw length``, ``varint packed length`` (compressed chunks only) and
the chunk's LZ4 block (or its raw bytes). Draftsman also loads the plain XML:
it decompresses only when the file does not start with ``<Doc``.

Page geometry is in 1/96 inch from the sheet's bottom-left corner, y up
(checked in Altium 26.7: a view moved to y = 100 mm sat 100 mm above the
bottom edge); results report millimetres. Items carry ``<Location>`` +
``<Size>`` (views, tables; Location is the bottom-left corner) or ``<Rect>``
(texts); those taken from the sheet template are marked
``OriginatedFromTemplate``. Item ids are unique in the document; Draftsman
takes max + 1 for a new one.

Component views (``HarnessComponentViewData``) draw the stored projection of
their designator and side (``BoardProjectionInformation`` /
``ComponentProjections``). Draftsman computes one only when none is stored
for that designator and side: it asks the harness document for the
connector's PCB library (``GetLocalComponentPCBLibraryPath(SourceLibraryName,
"", DesignItemId)``, a DbLib lookup without its table name), exports the
footprint's 3D body and projects its visible edges along the side's axis
(``ProjectionByOCC``: Top +Z, Bottom -Z, Front -Y, Back +Y, Left -X, Right
+X; view x = up x dir, y = up; Top/Bottom up +Y, others up +Z). When the
library lookup fails it keeps the stored lines, and an empty entry stays
empty for good. ``set_component_projection`` writes lines computed outside
Altium (e.g. build123d ``project_to_viewport`` of the footprint's STEP model
in the same frame: origin, dir, up), in mm with y up; the view draws stored
y downwards, so they are stored with y negated. Draftsman keeps them across
updates.

Edits splice the original XML text (the serializer's own formatting and
namespace prefixes stay), and the result is written back LZ4-compressed.
"""

from __future__ import annotations

import json
import re
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from xml.parsers import expat

CHUNK_COMPRESSED = 1
CHUNK_HIGH_COMPRESSION = 2
# LZ4Stream's default block size; Draftsman writes 1 MiB chunks.
CHUNK_SIZE = 1 << 20

_MIN_MATCH = 4
# LZ4 block rules: the last match starts at least 12 bytes before the end and
# the last 5 bytes are literals.
_MF_LIMIT = 12
_LAST_LITERALS = 5
_MAX_OFFSET = 0xFFFF
_HASH_BITS = 16


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while True:
        if pos >= len(data):
            raise ValueError("truncated varint in LZ4 stream")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def _write_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def lz4_block_decompress(src: bytes, raw_length: int) -> bytes:
    """Decode one LZ4 block of known decompressed size."""
    out = bytearray()
    pos = 0
    end = len(src)
    while pos < end:
        token = src[pos]
        pos += 1
        literals = token >> 4
        if literals == 15:
            while True:
                extra = src[pos]
                pos += 1
                literals += extra
                if extra != 255:
                    break
        out += src[pos : pos + literals]
        pos += literals
        if pos >= end:
            break
        offset = src[pos] | (src[pos + 1] << 8)
        pos += 2
        if offset == 0 or offset > len(out):
            raise ValueError("corrupt LZ4 block: bad match offset")
        match = (token & 0x0F) + _MIN_MATCH
        if token & 0x0F == 15:
            while True:
                extra = src[pos]
                pos += 1
                match += extra
                if extra != 255:
                    break
        start = len(out) - offset
        if match <= offset:
            out += out[start : start + match]
        else:
            # Overlapping copy (run-length style): repeat the window.
            for i in range(match):
                out.append(out[start + i])
    if len(out) != raw_length:
        raise ValueError(
            f"corrupt LZ4 block: {len(out)} bytes decoded, {raw_length} expected"
        )
    return bytes(out)


def _put_length(out: bytearray, value: int) -> None:
    while value >= 255:
        out.append(255)
        value -= 255
    out.append(value)


def lz4_block_compress(src: bytes) -> bytes:
    """Encode one LZ4 block (greedy single-hash matcher, LZ4 'fast' style)."""
    n = len(src)
    out = bytearray()
    anchor = 0
    if n > _MF_LIMIT:
        table: dict[bytes, int] = {}
        match_limit = n - _LAST_LITERALS
        pos = 0
        last_start = n - _MF_LIMIT
        while pos < last_start:
            key = src[pos : pos + _MIN_MATCH]
            ref = table.get(key)
            table[key] = pos
            if ref is None or pos - ref > _MAX_OFFSET:
                pos += 1
                continue
            # Extend the match forward, then back over pending literals.
            length = _MIN_MATCH
            while pos + length < match_limit and src[ref + length] == src[pos + length]:
                length += 1
            while pos > anchor and ref > 0 and src[pos - 1] == src[ref - 1]:
                pos -= 1
                ref -= 1
                length += 1
            literals = pos - anchor
            ml = length - _MIN_MATCH
            out.append((min(literals, 15) << 4) | min(ml, 15))
            if literals >= 15:
                _put_length(out, literals - 15)
            out += src[anchor:pos]
            offset = pos - ref
            out.append(offset & 0xFF)
            out.append(offset >> 8)
            if ml >= 15:
                _put_length(out, ml - 15)
            pos += length
            anchor = pos
            # Seed the table inside the match so the next one can find it.
            if pos - 2 < last_start:
                table[src[pos - 2 : pos + 2]] = pos - 2
    literals = n - anchor
    out.append(min(literals, 15) << 4)
    if literals >= 15:
        _put_length(out, literals - 15)
    out += src[anchor:]
    return bytes(out)


def decode_stream(data: bytes) -> bytes:
    """Return the document XML of a Draftsman file's bytes (plain or LZ4Stream)."""
    if data.startswith((b"<Doc", b"\xef\xbb\xbf<Doc")):
        return data
    out = bytearray()
    pos = 0
    while pos < len(data):
        flags, pos = _read_varint(data, pos)
        raw_length, pos = _read_varint(data, pos)
        compressed = bool(flags & CHUNK_COMPRESSED)
        packed_length = raw_length
        if compressed:
            packed_length, pos = _read_varint(data, pos)
        if flags >> 2:
            raise ValueError("LZ4 chunks with multiple passes are not supported")
        chunk = data[pos : pos + packed_length]
        if len(chunk) != packed_length:
            raise ValueError("truncated LZ4 stream")
        pos += packed_length
        out += lz4_block_decompress(chunk, raw_length) if compressed else chunk
    return bytes(out)


def encode_stream(xml: bytes) -> bytes:
    """Write document XML as Draftsman does (LZ4Stream, 1 MiB chunks)."""
    out = bytearray()
    for start in range(0, len(xml), CHUNK_SIZE):
        raw = xml[start : start + CHUNK_SIZE]
        packed = lz4_block_compress(raw)
        if len(packed) < len(raw):
            out += _write_varint(CHUNK_COMPRESSED)
            out += _write_varint(len(raw))
            out += _write_varint(len(packed))
            out += packed
        else:
            out += _write_varint(0)
            out += _write_varint(len(raw))
            out += raw
    return bytes(out)


def read_drawing_xml(path: Path) -> bytes:
    return decode_stream(path.read_bytes())


def _check_document(xml: str) -> None:
    """Raise unless the text is one well-formed drawing with pages."""
    expat.ParserCreate().Parse(xml, True)
    root = re.search(r"<([A-Za-z_][\w.:-]*)", xml)
    if root is None or root.group(1) != "Document":
        raise ValueError(f"its XML is a {root.group(1) if root else 'text'}, not a Document")
    if "<Pages>" not in xml:
        raise ValueError("it has no pages")


# --- document model -------------------------------------------------------

UNITS_PER_MM = 96.0 / 25.4
INT32_MAX = 2**31 - 1  # the integer members of Altium's contracts are Int32
XSI = "http://www.w3.org/2001/XMLSchema-instance"
# HarnessComponentViewData.ViewSide (BoardAssemblyViewSide, stored as int);
# projections store BoardAssemblyProjectionSide by name.
VIEW_SIDES = ["Top", "Bottom", "Left", "Right", "Front", "Back"]
_ITEM_OPEN = re.compile(r'<Item i:type="([^"]+)"><Id>(-?\d+)</Id>')
_VIEW_TYPES = {
    "HarnessComponentViewData",
    "LayoutDrawingViewData",
    "WiringDiagramViewData",
}
# views with a border and auto size (Draftsman's ShowBorder / AutoSize)
BORDERED_VIEWS = ("LayoutDrawingViewData", "WiringDiagramViewData")


class DrawingEditError(ValueError):
    pass


def _mm(units: float) -> float:
    return round(units / UNITS_PER_MM, 3)


def _units(mm: float) -> float:
    return mm * UNITS_PER_MM


def _fmt(value: float) -> str:
    """Number text as the serializer writes it (shortest round-trip form)."""
    text = repr(float(value))
    return text.removesuffix(".0")


def _element_end(xml: str, start: int, tag: str) -> int:
    """Index just past the element named ``tag`` that opens at ``start``."""
    open_re = re.compile(rf"<{tag}(?=[\s>/])")
    close = f"</{tag}>"
    gt = xml.index(">", start)
    if xml[gt - 1] == "/":
        return gt + 1
    depth = 1
    pos = gt + 1
    while depth:
        nxt_close = xml.index(close, pos)
        m = open_re.search(xml, pos, nxt_close)
        if m:
            gt = xml.index(">", m.start())
            if xml[gt - 1] != "/":
                depth += 1
            pos = gt + 1
        else:
            depth -= 1
            pos = nxt_close + len(close)
    return pos


def _child_span(xml: str, start: int, end: int, tag: str) -> tuple[int, int] | None:
    """Span of the first direct child ``tag`` of the element spanning start:end."""
    pos = xml.index(">", start) + 1
    while pos < end:
        m = re.compile(r"<(/?)([A-Za-z_][\w.:-]*)").search(xml, pos, end)
        if not m or m.group(1):
            return None
        name = m.group(2)
        child_end = _element_end(xml, m.start(), name)
        if name == tag:
            return m.start(), child_end
        pos = child_end
    return None


def _parse_fragment(fragment: str) -> ET.Element:
    """Parse an element cut out of the document (prefixes bound to dummies)."""
    prefixes = set(re.findall(r"</?([A-Za-z_][\w-]*):", fragment))
    prefixes |= set(re.findall(r'\s([A-Za-z_][\w-]*):[\w-]+="', fragment))
    prefixes -= {"xmlns", "xml"}
    decl = " ".join(
        f'xmlns:{p}="{XSI if p == "i" else "urn:" + p}"' for p in sorted(prefixes)
    )
    return ET.fromstring(f"<root {decl}>{fragment}</root>")[0]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(el: ET.Element, *path: str) -> str | None:
    cur: ET.Element | None = el
    for name in path:
        if cur is None:
            return None
        cur = next((c for c in cur if _local(c.tag) == name), None)
    return None if cur is None else cur.text


def _float(text: str | None) -> float | None:
    try:
        return None if text is None else float(text)
    except ValueError:
        return None


def _view_scale(element: ET.Element) -> float:
    """A view's scale (2.0 for 2:1): its custom scale when used, else
    numerator / denominator."""
    if _child_text(element, "UseCustomScale") == "true":
        return _float(_child_text(element, "CustomScale")) or 1.0
    num = _float(_child_text(element, "Scale", "Numenator")) or 1.0
    den = _float(_child_text(element, "Scale", "Denominator")) or 1.0
    return num / den


# CalloutSourceType and BomColumnType, in the order of their numbers
CALLOUT_TYPES = (
    "custom", "note_item", "bom_item", "component_parameter", "board_region",
    "via_structure",
)
_OLD_CALLOUT_TYPES = ("CustomText", "NoteItem", "BomItem", "ComponentParameter")
_BOM_COLUMNS = (
    "Index Pattern Designator Quantity Comment Description SourceDesignator "
    "FootprintDescription Side ComponentKind IsBga GroupNum Pins FpgaDisplayMode "
    "SourceUniqueId SourceHierarchicalPath SourceComponentLibrary "
    "SourceFootprintLibrary SourceLibReference DefaultPcb3DModel ItemGuid VaultGuid "
    "RevisionGuid DesignItemId IsConfigurableFootprint FootprintConfiguration Height "
    "LocationX LocationY Rotation Flipped Parameters Variation"
).split()


def _children(el: ET.Element, *path: str) -> list[ET.Element]:
    """The child elements of the element at path (local names)."""
    for name in path:
        found = next((c for c in el if _local(c.tag) == name), None)
        if found is None:
            return []
        el = found
    return list(el)


def _callout_sources(e: ET.Element) -> list[ET.Element]:
    """Every source of a callout: TargetAnchors, else the older Sources."""
    return _children(e, "TargetAnchors", "Sources") or _children(e, "Sources")


def _callout_type(source: ET.Element) -> str:
    """SourceTypeV2, else the older SourceType."""
    number = _child_text(source, "SourceTypeV2")
    if number and number.isdigit():
        n = int(number)
        return CALLOUT_TYPES[n] if n < len(CALLOUT_TYPES) else number
    old = _child_text(source, "SourceType") or "CustomText"
    return CALLOUT_TYPES[_OLD_CALLOUT_TYPES.index(old)] if old in _OLD_CALLOUT_TYPES else old


def _custom_text(e: ET.Element) -> str:
    """The text a callout stores and shows: only a custom first source's."""
    sources = _callout_sources(e)
    if not sources or _callout_type(sources[0]) != "custom":
        return ""
    return _child_text(sources[0], "CustomText") or ""


def _source_summary(source: ET.Element, notes: dict[str, dict]) -> dict:
    """What a callout source shows, as far as the file says it. The stored
    CustomText is kept whatever the type, so it is given for a custom one only."""
    kind = _callout_type(source)
    out: dict = {"type": kind}
    if kind == "custom":
        out["text"] = _child_text(source, "CustomText") or ""
    elif kind == "note_item":
        note = notes.get(_child_text(source, "NoteElementId") or "")
        if note:
            out["note"] = note
    elif kind == "component_parameter":
        name = _child_text(source, "ComponentParameter", "SchematicParameter")
        number = _child_text(source, "ComponentParameter", "BomColumnTypeV2")
        if not name and number and number.isdigit() and int(number) < len(_BOM_COLUMNS):
            name = _BOM_COLUMNS[int(number)]
        name = name or _child_text(source, "ComponentParameter", "BomColumnType")
        if name:
            out["parameter"] = name
    return out


@dataclass
class DrawingItem:
    page: int  # 1-based page index
    page_id: str
    id: str
    type: str
    start: int
    end: int
    element: ET.Element

    @property
    def from_template(self) -> bool:
        return _child_text(self.element, "OriginatedFromTemplate") == "true"

    def box(self) -> tuple[float, float, float, float] | None:
        """(x, y, width, height) in page units, when the item has one."""
        e = self.element
        x = _float(_child_text(e, "Location", "X"))
        y = _float(_child_text(e, "Location", "Y"))
        w = _float(_child_text(e, "Size", "Width"))
        h = _float(_child_text(e, "Size", "Height"))
        if x is None:
            x = _float(_child_text(e, "Rect", "X"))
            y = _float(_child_text(e, "Rect", "Y"))
            w = _float(_child_text(e, "Rect", "Width"))
            h = _float(_child_text(e, "Rect", "Height"))
        if x is None or y is None:
            return None
        return x, y, w or 0.0, h or 0.0

    def place(self) -> tuple[float, float] | None:
        """The item's stored position (page units, y up): the bottom-left corner of
        its box, but a note's top-left one. Altium stores a note's Location as
        StartPoint and works its height out from the texts when it draws
        (NoteDocumentItemData, NoteDrawingItemRenderer.CalculateBoundsImpl)."""
        if self.type != "Note":
            box = self.box()
            return None if box is None else box[:2]
        x = _float(_child_text(self.element, "StartPoint", "X"))
        y = _float(_child_text(self.element, "StartPoint", "Y"))
        return None if x is None or y is None else (x, y)

    def summary(self, notes: dict[str, dict] | None = None) -> dict:
        """notes: note_elements of the item's document, for note callouts."""
        import harness_drawing_info as info

        e = self.element
        out: dict = {"id": self.id, "type": self.type, "kind": info.item_kind(self.type)}
        title = _child_text(e, "Title")
        text = _child_text(e, "Text")
        if title:
            out["title"] = title
        if text:
            out["text"] = text
        box = self.box()
        if box:
            out["x_mm"], out["y_mm"] = _mm(box[0]), _mm(box[1])
            out["width_mm"], out["height_mm"] = _mm(box[2]), _mm(box[3])
        if self.type == "HarnessComponentViewData":
            out["designator"] = _child_text(e, "Designator")
            side = _child_text(e, "ViewSide")
            out["view_side"] = (
                VIEW_SIDES[int(side)]
                if side and side.isdigit() and int(side) < len(VIEW_SIDES)
                else side
            )
        if self.type == "ConnectionTableData":
            out["component"] = _child_text(e, "Component")
        if self.type in BORDERED_VIEWS:
            for key, tag in (("show_border", "ShowBorder"), ("auto_size", "AutoSize")):
                value = _child_text(e, tag)
                if value is not None:
                    out[key] = value == "true"
        if self.type == "Note":
            place = self.place()
            if place:
                out["x_mm"], out["y_mm"] = _mm(place[0]), _mm(place[1])
                out["position"] = "top_left"
            elements = next((c for c in e if _local(c.tag) == "Elements"), None)
            if elements is not None:
                found = [n for n in elements if _local(n.tag) == "NoteElement"]
                out["notes"] = [_child_text(n, "Text") or "" for n in found]
                first = (notes or {}).get(_child_text(found[0], "Id") or "") if found else None
                if first:  # printed at the note's first element (None: unknown)
                    out["first_number"] = first["number"]
        if self.type == "Callout":
            sources = [_source_summary(s, notes or {}) for s in _callout_sources(e)]
            anchors = _children(e, "TargetAnchors", "Anchors") or [
                c for c in e if _local(c.tag) == "TargetAnchor"
            ]
            targets = [
                {
                    "item_id": _child_text(a, "SnapTargetItemId"),
                    "target": _child_text(a, "Snap", "ItemId"),
                }
                for a in anchors
            ]
            if sources:
                out["callout_type"] = sources[0]["type"]
                if "text" in sources[0]:
                    out["text"] = sources[0]["text"]
            out["sources"] = sources
            first = targets[0] if targets else {"item_id": None, "target": None}
            out["target_item"], out["target"] = first["item_id"], first["target"]
            out["targets"] = targets
        source = _child_text(e, "BoardSourceName")
        if source:
            out["source"] = source
        out.update(info.table_settings(e, self.type))
        if info.is_dimension(self.type):
            out.update(info.dimension_summary(e))
        elif self.type != "BillOfMaterialsView" and self.type.endswith(("View", "ViewData")):
            out.update(info.view_summary(e, self.type))
        return out


class HarnessDrawing:
    """A Draftsman document's XML with item and projection lookup."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.xml = read_drawing_xml(path).decode("utf-8")
            _check_document(self.xml)
        except (ValueError, IndexError, expat.ExpatError) as e:
            raise ValueError(f"{path.name} is not a readable Draftsman drawing: {e}") from None
        self.changed = False

    # pages and items are re-derived from the text after every edit
    def pages(self) -> list[dict]:
        out = []
        start = self.xml.index("<Pages>")
        end = _element_end(self.xml, start, "Pages")
        pos = start + len("<Pages>")
        while True:
            p = self.xml.find("<Page>", pos, end)
            if p < 0:
                break
            p_end = _element_end(self.xml, p, "Page")
            out.append({"start": p, "end": p_end})
            pos = p_end
        for i, page in enumerate(out, 1):
            seg = self.xml[page["start"] : page["end"]]
            page["index"] = i
            page["id"] = re.search(r"<Id>(-?\d+)</Id>", seg).group(1)
            m = re.search(r"<TemplateFileName>([^<]*)</TemplateFileName>", seg)
            page["template"] = m.group(1) if m else ""
            sz = _child_span(self.xml, page["start"], page["end"], "Size")
            size = _parse_fragment(self.xml[sz[0] : sz[1]]) if sz else None
            page["width"] = (
                _float(_child_text(size, "Width")) if size is not None else None
            )
            page["height"] = (
                _float(_child_text(size, "Height")) if size is not None else None
            )
        return out

    def items(self) -> list[DrawingItem]:
        out = []
        for page in self.pages():
            items_span = _child_span(self.xml, page["start"], page["end"], "Items")
            if not items_span:
                continue
            pos = items_span[0] + len("<Items>")
            while True:
                m = _ITEM_OPEN.search(self.xml, pos, items_span[1])
                if not m:
                    break
                end = _element_end(self.xml, m.start(), "Item")
                out.append(
                    DrawingItem(
                        page=page["index"],
                        page_id=page["id"],
                        id=m.group(2),
                        type=m.group(1),
                        start=m.start(),
                        end=end,
                        element=_parse_fragment(self.xml[m.start() : end]),
                    )
                )
                pos = end
        return out

    def _notes_in_order(self) -> list[tuple[DrawingItem, bool]]:
        """The notes as Altium counts through them (NoteNumberingService): page
        by page, by position (place): left to right then top down; NotesOrder 1:
        top down first. False beside the notes of a page whose order is unknown:
        several, and the position of one cannot be read."""
        import harness_drawing_info as info

        options = info.section(self.xml, info.sections(self.xml), "DocumentOptions")
        down_first = options is not None and _child_text(options, "NotesOrder") == "1"

        def order(item: DrawingItem) -> tuple:
            x, y = item.place() or (0.0, 0.0)
            return item.page, *((-y, x) if down_first else (x, -y)), int(item.id)

        notes = sorted((i for i in self.items() if i.type == "Note"), key=order)
        unknown = {
            n.page for n in notes
            if n.place() is None and sum(m.page == n.page for m in notes) > 1
        }
        return [(n, n.page not in unknown) for n in notes]

    def note_elements(self) -> dict[str, dict]:
        """{note element id: {item_id, index (1-based, in its note), number (as
        printed: counted through all notes of the drawing; None when their order
        is unknown), text}}."""
        out = {}
        number = 0
        for item, known in self._notes_in_order():
            elements = [
                n for n in _children(item.element, "Elements")
                if _local(n.tag) == "NoteElement"
            ]
            for index, n in enumerate(elements, 1):
                number += 1
                out[_child_text(n, "Id") or ""] = {
                    "item_id": item.id,
                    "index": index,
                    "number": number if known else None,
                    "text": _child_text(n, "Text") or "",
                }
        out.pop("", None)
        return out

    def callout_numbers(self) -> dict[tuple[str, str], int | None]:
        """{(callout id, note element id): the note number it prints, None unknown}."""
        if "<SourceTypeV2>1<" not in self.xml and "<SourceType>NoteItem<" not in self.xml:
            return {}
        notes = self.note_elements()
        return {
            (item.id, ref): notes[ref]["number"]
            for item in self.items() if item.type == "Callout"
            for source in _callout_sources(item.element) if _callout_type(source) == "note_item"
            if (ref := _child_text(source, "NoteElementId") or "") in notes
        }

    def item(self, item_id: str | int) -> DrawingItem:
        found = [i for i in self.items() if i.id == str(item_id)]
        if not found:
            raise DrawingEditError(f"no item with id {item_id}")
        return found[0]

    def projections(self) -> list[dict]:
        out = []
        for m in re.finditer(
            r"<ComponentProjectionData>.*?</ComponentProjectionData>",
            self.xml,
            re.DOTALL,
        ):
            el = _parse_fragment(m.group(0))
            lines = next((c for c in el if _local(c.tag) == "DrawingLines"), None)
            bound = next((c for c in el if _local(c.tag) == "Bound"), None)
            bvals = (
                {_local(c.tag): _float(c.text) for c in bound}
                if bound is not None
                else {}
            )
            out.append(
                {
                    "designator": _child_text(el, "Designator"),
                    "view_side": _child_text(el, "ViewSide"),
                    "lines": 0 if lines is None else len(lines),
                    "width_mm": _mm(bvals.get("_width") or 0.0),
                    "height_mm": _mm(bvals.get("_height") or 0.0),
                    "start": m.start(),
                    "end": m.end(),
                }
            )
        return out

    def _replace(self, start: int, end: int, text: str) -> None:
        self.xml = self.xml[:start] + text + self.xml[end:]
        self.changed = True

    def _set_child(self, item: DrawingItem, path: list[str], value: str) -> None:
        start, end = item.start, item.end
        for name in path:
            span = _child_span(self.xml, start, end, name)
            if not span:
                raise DrawingEditError(
                    f"item {item.id} ({item.type}) has no {'/'.join(path)}"
                )
            start, end = span
        tag = path[-1]
        self._replace(start, end, f"<{tag}>{_escape(value)}</{tag}>")

    def save(self, path: Path | None = None) -> None:
        (path or self.path).write_bytes(encode_stream(self.xml.encode("utf-8")))


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --- placement geometry ---------------------------------------------------
# Rectangles are (x1, y1, x2, y2) in page units (1/96 inch), y up.

Rect = tuple[float, float, float, float]

MM_PER_MIL = 0.0254
PAGE_CHAR_MM = 1.8  # a title / callout character at the document font
PAGE_TEXT_MM = 4.0  # their height
CALLOUT_ELBOW_MM = 4.5  # a callout's leader end to the far side of its elbow
LAYOUT_CHAR_MILS = 55.0  # a character of a layout drawing text
LAYOUT_TEXT_MILS = 90.0  # its height
CONNECTOR_SYMBOL_MILS = 250.0  # half size of a connector drawn as its symbol
POINT_MILS = 40.0  # half size of a connection point
COVER_MIN_MM = 0.5  # least overlap (both ways) that counts as covering
BUNDLE_MILS = 20.0  # half width of a bundle line


def _overlaps(a: Rect, b: Rect, margin: float = 0.0) -> bool:
    return (
        a[0] < b[2] + margin
        and b[0] < a[2] + margin
        and a[1] < b[3] + margin
        and b[1] < a[3] + margin
    )


def _overlap_size(a: Rect, b: Rect) -> tuple[float, float]:
    return min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])


def _shifted(r: Rect, dx: float, dy: float) -> Rect:
    return r[0] + dx, r[1] + dy, r[2] + dx, r[3] + dy


def _resolved_title(element: ET.Element) -> str:
    """A view's title as drawn: =ViewScale as 2:1 / 1:2, =ComponentName as
    the designator."""
    title = _child_text(element, "Title") or ""
    s = _view_scale(element)
    scale = f"{s:g}:1" if s >= 1 else f"1:{1 / s:g}"
    return title.replace("=ViewScale", scale).replace(
        "=ComponentName", _child_text(element, "Designator") or ""
    )


def projection_bounds(doc: HarnessDrawing) -> dict[tuple[str, str], dict]:
    """(designator, side name) -> the stored projection's bound (x, y, width,
    height in page units; y as stored, i.e. negated)."""
    out = {}
    for p in doc.projections():
        seg = doc.xml[p["start"] : p["end"]]
        bound = {
            k: float(v) for k, v in re.findall(r"<a:_(\w+)>([^<]+)</a:_\w+>", seg)
        }
        if {"x", "y", "width", "height"} <= bound.keys():
            out[(p["designator"], p["view_side"])] = bound
    return out


def _view_body(item: DrawingItem, bounds: dict) -> Rect | None:
    """A component view's drawn projection: its location is the bottom-left
    corner of the projection's bound, scaled."""
    box = item.box()
    if box is None:
        return None
    designator = _child_text(item.element, "Designator") or ""
    side = _side_name(_child_text(item.element, "ViewSide") or "0")
    b = bounds.get((designator, side))
    s = _view_scale(item.element)
    w, h = (b["width"] * s, b["height"] * s) if b else (_units(20.0), _units(20.0))
    return box[0], box[1], box[0] + w, box[1] + h


def _callout_rect(
    item: DrawingItem, views: dict[str, DrawingItem], bounds: dict, layout_point: Callable
) -> tuple[str | None, Rect] | None:
    """(target view id, rectangle of the callout's text) from the point it
    snaps to on its view (so it follows a moved view) plus its leader.
    layout_point: (layout view, x, y in its picture) -> the point on the page."""
    e = item.element
    target = _child_text(e, "TargetAnchor", "SnapTargetItemId")
    view = views.get(target or "")
    sx = _float(_child_text(e, "TargetAnchor", "Snap", "Points", "PointData", "X"))
    sy = _float(_child_text(e, "TargetAnchor", "Snap", "Points", "PointData", "Y"))
    px = py = None
    if view is not None and view.type == "LayoutDrawingViewData":
        point = layout_point(view, sx, sy) if sx is not None and sy is not None else None
        px, py = point or (None, None)
    elif view is not None and sx is not None and sy is not None:
        designator = _child_text(view.element, "Designator") or ""
        side = _side_name(_child_text(view.element, "ViewSide") or "0")
        b = bounds.get((designator, side))
        box = view.box()
        if b and box:
            s = _view_scale(view.element)
            px = box[0] + (sx - b["x"]) * s
            py = box[1] + (b["y"] + b["height"] - sy) * s
    if px is None:
        px = _float(_child_text(e, "TargetAnchor", "PointOnPage", "X"))
        py = _float(_child_text(e, "TargetAnchor", "PointOnPage", "Y"))
    if px is None or py is None:
        return None
    lx = _float(_child_text(e, "Leader", "X")) or 0.0
    ly = _float(_child_text(e, "Leader", "Y")) or 0.0
    # a number or value Draftsman works out when it draws is taken as 4 characters
    text = _custom_text(e) or "XXXX"
    tx, ty = px + lx, py + ly
    # the text sits past the elbow (~4 mm beyond the leader's end) on its underline
    # (checked against a published PDF: within 1 mm)
    w = _units(CALLOUT_ELBOW_MM + PAGE_CHAR_MM * len(text))
    x1, x2 = (tx - w, tx) if lx < 0 else (tx, tx + w)
    return target, (x1, ty - _units(0.5), x2, ty + _units(PAGE_TEXT_MM + 1.0))


def item_rects(doc: HarnessDrawing) -> dict[str, dict]:
    """Every page item's drawn rectangles: {id: {"page", "type", "rects",
    "target"}}. A component view is its projection (location + bound x scale)
    and its title above it; a callout the text at its leader's end (target:
    the view it snaps to); a table, text or other boxed item its box, plus a
    title strip above when it shows one. Layout and wiring views are left out
    (their content: layout_view_content)."""
    from harness_drawing_layout_view import page_points

    items = doc.items()
    bounds = projection_bounds(doc)
    layout_point = page_points(doc)
    views = {i.id: i for i in items if i.type in ("HarnessComponentViewData", "LayoutDrawingViewData")}
    out: dict[str, dict] = {}
    for i in items:
        if i.type in ("LayoutDrawingViewData", "WiringDiagramViewData"):
            continue
        rects: list[Rect] = []
        target = None
        if i.type == "HarnessComponentViewData":
            body = _view_body(i, bounds)
            if body:
                rects.append(body)
        elif i.type == "Callout":
            found = _callout_rect(i, views, bounds, layout_point)
            if found:
                target, r = found
                rects.append(r)
        else:
            box = i.box()
            if box and box[2] > 0 and box[3] > 0:
                rects.append((box[0], box[1], box[0] + box[2], box[1] + box[3]))
            elif box and i.type == "Text":
                text = _child_text(i.element, "Text") or ""
                rects.append(
                    (
                        box[0],
                        box[1],
                        box[0] + _units(PAGE_CHAR_MM * len(text)),
                        box[1] + _units(PAGE_TEXT_MM),
                    )
                )
        if rects and _child_text(i.element, "ShowTitle") == "true":
            title = _resolved_title(i.element) or "Title"
            top = max(r[3] for r in rects)
            left = rects[0][0]
            rects.append(
                (
                    left,
                    top + _units(0.5),
                    left + _units(PAGE_CHAR_MM * len(title)),
                    top + _units(1.0 + PAGE_TEXT_MM),
                )
            )
        if rects:
            out[i.id] = {
                "page": i.page,
                "type": i.type,
                "rects": rects,
                "target": target,
                "from_template": i.from_template,
            }
    return out


def _text_rect_mils(
    t: dict, content: str
) -> tuple[float, float, float, float] | None:
    """A layout text's rectangle (mils) from its anchor and justification."""
    if t.get("hidden") or "x" not in t:
        return None
    x, y = t["x"] * 10, t["y"] * 10
    w, h = LAYOUT_CHAR_MILS * max(len(content), 1), LAYOUT_TEXT_MILS
    just = t.get("justification") or "bottom_left"
    if just.endswith("right"):
        x -= w
    elif just.endswith("center") or just == "center":
        x -= w / 2
    if just.startswith("top"):
        y -= h
    elif just.startswith("center"):
        y -= h / 2
    return x, y, x + w, y + h


def layout_content_mils(layout: dict) -> list[tuple[str, Rect]]:
    """The objects a layout drawing shows, (label, rectangle in mils):
    bundles (per segment), connectors (their picture's visible part, or a
    symbol-sized box), connection points, notes, pictures, frames, lines and
    the visible texts (sizes estimated)."""
    out: list[tuple[str, Rect]] = []

    def add(label: str, x1: float, y1: float, x2: float, y2: float) -> None:
        out.append((label, (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))))

    for b in layout.get("bundles", []):
        p = [v * 10 for v in b.get("points", [])]
        for k in range(0, len(p) - 3, 2):
            add(
                f"bundle {b['designator']}",
                min(p[k], p[k + 2]) - BUNDLE_MILS,
                min(p[k + 1], p[k + 3]) - BUNDLE_MILS,
                max(p[k], p[k + 2]) + BUNDLE_MILS,
                max(p[k + 1], p[k + 3]) + BUNDLE_MILS,
            )
    for c in layout.get("connectors", []):
        x, y = c["location"]["x"] * 10, c["location"]["y"] * 10
        shown = [v for v in c.get("views", []) if not v.get("hidden") and v.get("image")]
        label = f"connector {c['designator']}"
        if shown:
            im = shown[0]["image"]
            ch = im.get("content_half")
            if ch:
                add(label, x - ch[0] * 10, y - ch[1] * 10, x + ch[0] * 10, y + ch[1] * 10)
            else:
                add(label, im["x1"] * 10, im["y1"] * 10, im["x2"] * 10, im["y2"] * 10)
        else:
            s = CONNECTOR_SYMBOL_MILS
            add(label, x - s, y - s, x + s, y + s)
    for cp in layout.get("connection_points", []):
        x, y = cp["location"]["x"] * 10, cp["location"]["y"] * 10
        add(f"point {cp['designator']}", x - POINT_MILS, y - POINT_MILS,
            x + POINT_MILS, y + POINT_MILS)
    for n in layout.get("notes", []):
        add(f"note '{(n.get('text') or '')[:30]}'", n["x1"] * 10, n["y1"] * 10,
            n["x2"] * 10, n["y2"] * 10)
    for kind in ("pictures", "frames"):
        for p in layout.get(kind, []):
            if {"x1", "y1", "x2", "y2"} <= p.keys():
                add(kind[:-1], p["x1"] * 10, p["y1"] * 10, p["x2"] * 10, p["y2"] * 10)
    for ln in layout.get("lines", []):
        p = [v * 10 for v in ln.get("points", [])]
        if len(p) >= 4:
            add("line", min(p[0::2]), min(p[1::2]), max(p[0::2]), max(p[1::2]))
    for kind in ("connectors", "connection_points", "bundles", "coverings", "layout_labels"):
        for o in layout.get(kind, []):
            des = o.get("designator") or ""
            for name, t in (o.get("texts") or {}).items():
                low = name.lower()
                if low == "designator":
                    content = des
                elif low == "comment":
                    content = o.get("part_number") or o.get("comment") or ""
                elif low == "length" and isinstance(o.get("length"), dict):
                    content = f"{o['length'].get('mm', 0):.2f}mm"
                else:
                    content = str((o.get("parameters") or {}).get(name, "XXXXXXXX"))
                r = _text_rect_mils(t, content)
                if r:
                    out.append((f"text {des} {name}", r))
    return out


def layout_view_content(
    view: DrawingItem, layout: dict
) -> tuple[list[tuple[str, Rect]], Rect | None]:
    """The layout objects a layout view shows, as page rectangles, and their
    extent. Draftsman draws the layout's content extent at the view's scale
    (mm per mil = 0.0254 x scale) with its bottom-left corner at the view's
    location (checked against a published PDF: every point name within 0.01
    mm)."""
    raw = layout_content_mils(layout)
    box = view.box()
    if not raw or box is None:
        return [], None
    # Draftsman sizes the view on each connector picture's whole square (its plain
    # background included), while what covers the drawing is the part shown
    squares = [
        (v["image"]["x1"] * 10, v["image"]["y1"] * 10)
        for c in layout.get("connectors", [])
        for v in c.get("views", [])
        if not v.get("hidden") and v.get("image")
    ]
    min_x = min([r[0] for _, r in raw] + [min(s[0] for s in squares)] if squares else [r[0] for _, r in raw])
    min_y = min([r[1] for _, r in raw] + [min(s[1] for s in squares)] if squares else [r[1] for _, r in raw])
    k = _units(MM_PER_MIL * _view_scale(view.element))  # page units per mil
    out = [
        (
            label,
            (
                box[0] + (r[0] - min_x) * k,
                box[1] + (r[1] - min_y) * k,
                box[0] + (r[2] - min_x) * k,
                box[1] + (r[3] - min_y) * k,
            ),
        )
        for label, r in raw
    ]
    extent = (
        min(r[0] for _, r in out),
        min(r[1] for _, r in out),
        max(r[2] for _, r in out),
        max(r[3] for _, r in out),
    )
    return out, extent


# the last layout drawing read, keyed by (path, mtime, size): every clear move of a
# call and every check of a review reads the same one
_LAYOUT_CACHE: dict[tuple[str, int, int], dict] = {}


def read_layout(path: Path) -> dict:
    """parse_ldrdoc, once per saved version of the file."""
    from harness_layout import parse_ldrdoc

    try:
        stat = Path(path).stat()
        key = (str(Path(path).resolve()).lower(), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return parse_ldrdoc(path)  # let the parser say what is wrong
    layout = _LAYOUT_CACHE.get(key)
    if layout is None:
        layout = parse_ldrdoc(path)
        _LAYOUT_CACHE.clear()
        _LAYOUT_CACHE[key] = layout
    return layout


def page_layout_content(
    doc: HarnessDrawing, page: int
) -> list[tuple[str, str, list[tuple[str, Rect]], Rect | None]]:
    """(view id, source path, content rectangles, extent) for each layout view
    on a page whose layout drawing can be read."""
    out = []
    for i in doc.items():
        if i.page != page or i.type != "LayoutDrawingViewData":
            continue
        source = _child_text(i.element, "BoardSourceName") or ""
        src = Path(source)
        if not src.is_absolute():
            src = doc.path.parent / src
        if not src.exists():
            continue
        try:
            layout = read_layout(src)
        except (OSError, ValueError, KeyError, IndexError):
            # an unreadable layout: nothing to check its content against
            continue
        rects, extent = layout_view_content(i, layout)
        out.append((i.id, str(src), rects, extent))
    return out


def _covered(rects: list[Rect], content: list[tuple[str, Rect]], min_mm: float) -> list[str]:
    """Labels of the layout objects the rectangles cover by more than
    min_mm in both directions."""
    m = _units(min_mm)
    hits: list[str] = []
    for r in rects:
        for label, c in content:
            if _overlaps(r, c):
                ox, oy = _overlap_size(r, c)
                if ox > m and oy > m and label not in hits:
                    hits.append(label)
    return hits


# --- review ---------------------------------------------------------------


def _stale_wiring_views(path: Path, items: list[DrawingItem]) -> list[dict]:
    """Wiring diagram views showing a .WirDoc that does not exist or lies outside
    the drawing's project folder (a drawing made from another project's template,
    a renamed wiring diagram): Draftsman draws them empty."""
    out = []
    for i in items:
        if i.type != "WiringDiagramViewData":
            continue
        src = _child_text(i.element, "SourceDocumentName") or ""
        if src and Path(src).exists() and Path(src).parent == Path(path).parent:
            continue
        out.append(
            {
                "kind": "wiring_view_source",
                "page": i.page,
                "item": i.id,
                "source": src,
                "detail": "the view shows a wiring diagram that is missing or not this "
                "project's; point it at the project's .WirDoc with set_view_source",
            }
        )
    return out


def review_drawing(path: Path, include_template_items: bool = False) -> dict:
    """Pages, items, component views and their projections, and issues."""
    from harness_drawing_layout_view import review_callouts

    doc = HarnessDrawing(path)
    pages = doc.pages()
    items = doc.items()
    projections = doc.projections()
    rects_by_item = item_rects(doc)
    issues: list[dict] = []

    out_pages = []
    notes = doc.note_elements()
    # One issue per missing template file, naming every page that uses it (a five-page
    # drawing on one moved template repeated the same issue five times).
    missing: dict[str, dict] = {}
    for page in pages:
        template = page["template"]
        exists = bool(template) and Path(template).exists()
        if template and not exists:
            if template in missing:
                missing[template]["pages"].append(page["index"])
            else:
                missing[template] = {
                    "kind": "missing_template",
                    "page": page["index"],
                    "pages": [page["index"]],
                    "template": template,
                    "detail": "the sheet template file of these pages does not exist; "
                    "Altium cannot update the pages from it",
                }
                issues.append(missing[template])
        page_items = [i for i in items if i.page == page["index"]]
        own = [i for i in page_items if not i.from_template]
        out_pages.append(
            {
                "page": page["index"],
                "id": page["id"],
                "width_mm": _mm(page["width"] or 0.0),
                "height_mm": _mm(page["height"] or 0.0),
                "template": template,
                "template_exists": exists,
                "template_items": len(page_items) - len(own),
                "items": [
                    i.summary(notes)
                    for i in (page_items if include_template_items else own)
                ],
            }
        )
        # placement checks on the page's own items
        boxes = [(i, i.box()) for i in own if i.box()]
        for i, (x, y, w, h) in boxes:
            if page["width"] and (
                x < 0 or y < 0 or x + w > page["width"] or y + h > page["height"]
            ):
                issues.append(
                    {
                        "kind": "outside_page",
                        "page": page["index"],
                        "item": i.id,
                        "type": i.type,
                    }
                )
        # overlaps between the page's own items, on what they draw (a component
        # view: its projection and title; a callout: its text); a layout / wiring
        # view's box includes its whitespace, where tables and notes are placed
        # on purpose, so it is checked on its content instead (covers_layout)
        drawn = {k: v for k, v in rects_by_item.items() if v["page"] == page["index"]
                 and not v["from_template"]}
        ids = list(drawn)
        for a in range(len(ids)):
            for b in range(a + 1, len(ids)):
                da, db = drawn[ids[a]], drawn[ids[b]]
                # a callout sits on its own view
                if da["target"] == ids[b] or db["target"] == ids[a]:
                    continue
                best = (0.0, 0.0)
                for ra in da["rects"]:
                    for rb in db["rects"]:
                        ox, oy = _overlap_size(ra, rb)
                        if ox > 0 and oy > 0 and ox * oy > best[0] * best[1]:
                            best = (ox, oy)
                if best[0] > 0:
                    issues.append(
                        {
                            "kind": "overlap",
                            "page": page["index"],
                            "items": [ids[a], ids[b]],
                            "types": [da["type"], db["type"]],
                            "overlap_mm": [_mm(best[0]), _mm(best[1])],
                        }
                    )
        layout_views = page_layout_content(doc, page["index"])
        if layout_views:
            out_pages[-1]["layout_views"] = [
                {
                    "item": vid,
                    "source": src,
                    "content_mm": [_mm(v) for v in extent] if extent else None,
                }
                for vid, src, _, extent in layout_views
            ]
        for vid, _, content, _ in layout_views:
            for iid, d in drawn.items():
                hits = _covered(d["rects"], content, COVER_MIN_MM)
                if hits:
                    issues.append(
                        {
                            "kind": "covers_layout",
                            "page": page["index"],
                            "item": iid,
                            "type": d["type"],
                            "layout_view": vid,
                            "covers": hits[:12],
                            "covers_count": len(hits),
                            "detail": "the item is drawn over the layout view's "
                            "content; move it (move_item with clear: true finds "
                            "the nearest free place)",
                        }
                    )
        for i in own:
            text = (_child_text(i.element, "Text") or "") + (
                _child_text(i.element, "Title") or ""
            )
            if "TODO" in text.upper():
                issues.append(
                    {
                        "kind": "todo_text",
                        "page": page["index"],
                        "item": i.id,
                        "text": text,
                    }
                )

    views = []
    for i in items:
        if i.type != "HarnessComponentViewData":
            continue
        s = i.summary()
        proj = next(
            (
                p
                for p in projections
                if p["designator"] == s["designator"]
                and p["view_side"] == s["view_side"]
            ),
            None,
        )
        s["page"] = i.page
        s["projection_lines"] = proj["lines"] if proj else None
        views.append(s)
        if not proj or not proj["lines"]:
            issues.append(
                {
                    "kind": "empty_component_view",
                    "page": i.page,
                    "item": i.id,
                    "designator": s["designator"],
                    "view_side": s["view_side"],
                    "detail": (
                        "an empty projection is stored for this designator and side; "
                        "Draftsman never recomputes it (its library lookup failed). "
                        "Write lines with set_component_projection"
                        if proj
                        else "no projection stored; Draftsman computes one on update"
                    ),
                }
            )

    source = next(
        (s for i in items if (s := _child_text(i.element, "BoardSourceName"))), None
    )
    issues.extend(review_callouts(doc, items, out_pages))
    issues.extend(_connectors_without_table(source, items))
    issues.extend(_stale_wiring_views(path, items))
    try:
        issues.extend(_dimension_issues(items))
    except Exception as e:  # noqa: BLE001 - said, not fatal to the review
        issues.append(
            {
                "kind": "dimension_check_failed",
                "severity": "info",
                "detail": f"dimensions not checked: {type(e).__name__}: {e}",
            }
        )

    from harness_drawing_info import document_info
    from harness_drawing_sync import check_out_of_date

    try:
        settings = document_info(doc.xml)
    except Exception as e:  # noqa: BLE001 - said, not fatal to the review
        settings = {"error": f"not read: {type(e).__name__}: {e}"}
    # Altium imports from the document's source; the items name it too
    layout = settings.get("source_document", "")
    if not (layout.lower().endswith(".ldrdoc") and Path(layout).exists()):
        layout = source or layout
    out_of_date, stale = check_out_of_date(items, doc.xml, layout)
    issues.extend(stale)
    return {
        "document": str(path),
        "source": source,
        "document_settings": settings,
        "out_of_date": out_of_date,
        "pages": out_pages,
        "component_views": views,
        "projections": [
            {k: v for k, v in p.items() if k not in ("start", "end")}
            for p in projections
        ],
        "issues": issues,
    }


def _dimension_issues(items: list[DrawingItem]) -> list[dict]:
    """dimension_overridden (a typed value that no longer follows the
    measurement) and dimension_snap_lost (Draftsman says so, or an anchor names
    an item that is not on the dimension's page)."""
    from harness_drawing_info import dimension_summary, is_dimension

    pages: dict[str, int] = {i.id: i.page for i in items}
    out = []
    for i in items:
        if not is_dimension(i.type):
            continue
        d = dimension_summary(i.element)
        where = {"page": i.page, "item": i.id, "type": i.type}
        if d["overridden"]:
            out.append(
                {
                    "kind": "dimension_overridden",
                    "severity": "info",
                    **where,
                    **{k: d[k] for k in ("overridden_value_mm",) if k in d},
                    "detail": "the value was typed over and does not follow the drawing",
                }
            )
        lost = [a["item_id"] for a in d["snaps"] if pages.get(a["item_id"]) != i.page]
        if d["broken_snaps"] or lost:
            out.append(
                {
                    "kind": "dimension_snap_lost",
                    "severity": "warning",
                    **where,
                    "missing_items": lost,
                    "detail": "the dimension no longer measures what it pointed at",
                }
            )
    return out


def _connectors_without_table(source: str | None, items: list[DrawingItem]) -> list[dict]:
    """connector_without_table issues: connectors of the layout drawing the
    drawing reads (its source, a .LdrDoc) that no connection table lists. A
    table without a Component lists every connector; a No Connect table
    (display mode 3) lists unused cavities only and does not count.
    Draftsman's update adds no table for a connector new to the layout; the
    fix is copy_item of a connection table with component."""
    if not source or Path(source).suffix.lower() != ".ldrdoc" or not Path(source).exists():
        return []
    try:
        layout = read_layout(Path(source))
    except Exception:  # noqa: BLE001 - the review stands without this check
        return []
    listed = {
        _child_text(i.element, "Component") or ""
        for i in items
        if i.type == "ConnectionTableData"
        and _child_text(i.element, "DisplayMode") != "3"
    }
    if "" in listed:
        return []
    seen: set[str] = set()
    out = []
    for c in layout["connectors"]:
        des = c.get("designator") or ""
        if not des or des in listed or des in seen:
            continue
        seen.add(des)
        out.append(
            {
                "kind": "connector_without_table",
                "designator": des,
                "part_number": c.get("part_number", ""),
                "pin_count": c.get("pin_count"),
                "detail": "no connection table lists this connector of the layout; "
                "add one with copy_item of a connection table and component",
            }
        )
    return out


# --- edits ----------------------------------------------------------------


def _side_name(value: str | int) -> str:
    if isinstance(value, int) or str(value).isdigit():
        idx = int(value)
        if 0 <= idx < len(VIEW_SIDES):
            return VIEW_SIDES[idx]
    for name in VIEW_SIDES:
        if str(value).lower() == name.lower():
            return name
    raise DrawingEditError(f"view_side must be one of {VIEW_SIDES}: {value!r}")


def _projection_xml(designator: str, side: str, lines_mm: list) -> str:
    if not lines_mm:
        raise DrawingEditError("lines_mm is empty")
    parts = []
    xs: list[float] = []
    ys: list[float] = []
    for line in lines_mm:
        if not isinstance(line, (list, tuple)) or len(line) != 4:
            raise DrawingEditError(f"each line is [x1, y1, x2, y2] in mm: {line!r}")
        # The view draws stored y downwards (checked in Altium 26.7: a Back
        # view stored y-up showed the latch at the bottom), so store -y.
        x1, y1, x2, y2 = (_units(float(v)) for v in line)
        y1, y2 = -y1, -y2
        xs += [x1, x2]
        ys += [y1, y2]
        parts.append(
            "<DrawingLineData>"
            f"<End><X>{_fmt(x2)}</X><Y>{_fmt(y2)}</Y></End><EndZ>0</EndZ>"
            f"<Start><X>{_fmt(x1)}</X><Y>{_fmt(y1)}</Y></Start><StartZ>0</StartZ>"
            "</DrawingLineData>"
        )
    bound = (
        '<Bound xmlns:a="http://schemas.datacontract.org/2004/07/System.Windows">'
        f"<a:_height>{_fmt(max(ys) - min(ys))}</a:_height>"
        f"<a:_width>{_fmt(max(xs) - min(xs))}</a:_width>"
        f"<a:_x>{_fmt(min(xs))}</a:_x><a:_y>{_fmt(min(ys))}</a:_y></Bound>"
    )
    return (
        f"<ComponentProjectionData>{bound}<Designator>{_escape(designator)}</Designator>"
        f"<DistanceToBoardEdge>0</DistanceToBoardEdge>"
        f"<DrawingLines>{''.join(parts)}</DrawingLines><ViewSide>{side}</ViewSide>"
        "</ComponentProjectionData>"
    )


def _step_projection(step_file: str, side: str) -> list:
    """Visible edges of a STEP model from a view side (step_projection.py, run
    with uv in an environment of its own: build123d stays out of the server's)."""
    import shutil
    import subprocess
    import tempfile

    step = Path(step_file)
    if not step.exists():
        raise DrawingEditError(f"step_file {step} does not exist")
    uv = shutil.which("uv")
    if not uv:
        raise DrawingEditError("step_file needs uv (https://docs.astral.sh/uv/) on PATH")
    script = Path(__file__).with_name("step_projection.py")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "lines.json"
        run = subprocess.run(
            [uv, "run", "--script", str(script), str(step), side, str(out)],
            capture_output=True,
            text=True,
            timeout=600,
        )
        if run.returncode != 0 or not out.exists():
            raise DrawingEditError(
                f"projection of {step.name} failed: {(run.stderr or run.stdout)[-800:]}"
            )
        lines = json.loads(out.read_text(encoding="utf-8"))
    if not lines:
        raise DrawingEditError(f"projection of {step.name} from {side} has no lines")
    return lines


def _projection_lines(op: dict, side: str) -> list:
    """lines_mm, lines_file (JSON [[x1, y1, x2, y2], ...] or {side: [...]}) or
    step_file (the model's visible edges from that side)."""
    if op.get("lines_mm"):
        return op["lines_mm"]
    if op.get("step_file"):
        return _step_projection(str(op["step_file"]), side)
    if not op.get("lines_file"):
        raise DrawingEditError("lines_mm, lines_file or step_file is required")
    try:
        data = json.loads(Path(op["lines_file"]).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise DrawingEditError(f"lines_file not read: {e}") from None
    if isinstance(data, dict):
        data = next((v for k, v in data.items() if k.lower() == side.lower()), None)
        if data is None:
            raise DrawingEditError(f"lines_file has no '{side}' entry")
    return data


def _op_set_component_projection(doc: HarnessDrawing, op: dict) -> dict:
    designator = op.get("designator")
    if not designator:
        raise DrawingEditError("designator is required")
    side = _side_name(op.get("view_side", "Top"))
    lines = _projection_lines(op, side)
    new = _projection_xml(designator, side, lines)
    replaced = 0
    for p in reversed(doc.projections()):
        if p["designator"] == designator and p["view_side"] == side:
            doc._replace(p["start"], p["end"], "")
            replaced += 1
    start = doc.xml.find("<BoardProjectionInformation>")
    if start < 0:
        raise DrawingEditError("the document has no BoardProjectionInformation")
    end = _element_end(doc.xml, start, "BoardProjectionInformation")
    span = _child_span(doc.xml, start, end, "ComponentProjections")
    if span is None:
        raise DrawingEditError("the document has no ComponentProjections list")
    s, e = span
    if doc.xml[s:e].endswith("/>"):
        doc._replace(s, e, f"<ComponentProjections>{new}</ComponentProjections>")
    else:
        close = e - len("</ComponentProjections>")
        doc._replace(close, close, new)
    return {
        "designator": designator,
        "view_side": side,
        "lines": len(lines),
        "replaced": replaced,
    }


def _op_remove_component_projection(doc: HarnessDrawing, op: dict) -> dict:
    designator = op.get("designator")
    side = _side_name(op["view_side"]) if op.get("view_side") is not None else None
    removed = 0
    for p in reversed(doc.projections()):
        if p["designator"] == designator and side in (None, p["view_side"]):
            doc._replace(p["start"], p["end"], "")
            removed += 1
    if not removed:
        raise DrawingEditError(f"no projection stored for {designator} {side or ''}")
    return {"designator": designator, "view_side": side, "removed": removed}


def _op_set_component_view(doc: HarnessDrawing, op: dict) -> dict:
    item = doc.item(op.get("item_id"))
    if item.type != "HarnessComponentViewData":
        raise DrawingEditError(f"item {item.id} is a {item.type}, not a component view")
    out: dict = {"item_id": item.id}
    if op.get("designator"):
        doc._set_child(item, ["Designator"], op["designator"])
        out["designator"] = op["designator"]
        item = doc.item(item.id)
    if op.get("view_side") is not None:
        side = _side_name(op["view_side"])
        doc._set_child(item, ["ViewSide"], str(VIEW_SIDES.index(side)))
        out["view_side"] = side
        item = doc.item(item.id)
    if op.get("scale") is not None:
        out["scale"] = _set_scale(doc, item, op["scale"])
    return out


def _set_scale(doc: HarnessDrawing, item: DrawingItem, value) -> str | float:
    # EffectiveScaleValue: UseCustomScale ? CustomScale : Numenator / Denominator
    scale = _float(str(value))
    if scale is None or not 0.0001 <= scale < 10000:
        raise DrawingEditError(f"scale must be a number from 0.0001 to 10000: {value!r}")
    num, den = (round(scale), 1) if scale >= 1 else (1, round(1 / scale))
    exact = abs(num / den - scale) < 1e-9
    if exact:
        doc._set_child(item, ["Scale", "Numenator"], str(num))
        doc._set_child(doc.item(item.id), ["Scale", "Denominator"], str(den))
    doc._set_child(doc.item(item.id), ["UseCustomScale"], "false" if exact else "true")
    doc._set_child(doc.item(item.id), ["CustomScale"], _fmt(scale))
    return f"{num}:{den}" if exact else scale


def _op_set_view_scale(doc: HarnessDrawing, op: dict) -> dict:
    """Scale of any view (layout, wiring diagram, component, detail): e.g. 2
    (2:1), 0.5 (1:2), 0.75 (custom)."""
    item = doc.item(op.get("item_id"))
    # every view kind keeps its scale in the same members (BoardViewBaseData)
    if item.type not in _VIEW_TYPES and _child_text(item.element, "UseCustomScale") is None:
        raise DrawingEditError(f"item {item.id} is a {item.type}, not a view")
    if op.get("scale") is None:
        raise DrawingEditError("scale is required")
    return {"item_id": item.id, "scale": _set_scale(doc, item, op["scale"])}


def _op_set_view_source(doc: HarnessDrawing, op: dict) -> dict:
    """The wiring diagram (.WirDoc) a wiring diagram view shows. A drawing
    made from another project's template, or a renamed wiring diagram, leaves
    the old path, and Draftsman then draws the view empty."""
    item = doc.item(op.get("item_id"))
    if item.type != "WiringDiagramViewData":
        raise DrawingEditError(f"item {item.id} is a {item.type}, not a wiring diagram view")
    document = str(op.get("document") or "")
    if Path(document).suffix.lower() != ".wirdoc":
        raise DrawingEditError("document must be a .WirDoc")
    if not Path(document).exists():
        raise DrawingEditError(f"{document} does not exist")
    old = _child_text(item.element, "SourceDocumentName") or ""
    doc._set_child(item, ["SourceDocumentName"], str(Path(document)))
    return {"item_id": item.id, "document": str(Path(document)), "was": old}


_LAYOUT_SOURCE_RE = re.compile(
    r"(<(BoardSourceName|SourceDocumentName)\b[^>]*>)([^<]*)(</\2>)"
)


def _op_set_layout_source(doc: HarnessDrawing, op: dict) -> dict:
    """The layout drawing (.LdrDoc) the drawing's items read. Every item stores
    its source's full path (BoardSourceName; a layout view also as its
    SourceDocumentName), and a moved or renamed project leaves the old one:
    Altium still finds the layout through the project, but the stored path no
    longer names a file. Replaces each stored .LdrDoc path that differs from
    document, or only the paths equal to "from" when given."""
    document = str(op.get("document") or "")
    if Path(document).suffix.lower() != ".ldrdoc":
        raise DrawingEditError("document must be a .LdrDoc")
    if not Path(document).exists():
        raise DrawingEditError(f"{document} does not exist")
    new = str(Path(document))
    old_only = str(op["from"]) if op.get("from") else None

    def norm(p: str) -> str:
        return str(p).replace("/", "\\").lower()

    was: dict[str, int] = {}

    def repl(m: re.Match) -> str:
        value = m.group(3).replace("&amp;", "&")
        stale = (
            norm(value) == norm(old_only)
            if old_only
            else value.lower().endswith(".ldrdoc") and norm(value) != norm(new)
        )
        if not stale:
            return m.group(0)
        was[value] = was.get(value, 0) + 1
        return f"{m.group(1)}{_escape(new)}{m.group(4)}"

    xml = _LAYOUT_SOURCE_RE.sub(repl, doc.xml)
    if was:
        doc.xml = xml
        doc.changed = True
    return {"document": new, "replaced": sum(was.values()), "was": was}


def _title_element(doc: HarnessDrawing, item: DrawingItem) -> tuple[int, int]:
    """Span of the view's linked title text (ElementItemData named Title)."""
    items = _child_span(doc.xml, item.start, item.end, "ElementItems")
    if items:
        pos = items[0]
        while m := re.compile(r"<ElementItemData[\s>]").search(doc.xml, pos, items[1]):
            end = _element_end(doc.xml, m.start(), "ElementItemData")
            if "<Name>Title</Name>" in doc.xml[m.start() : end]:
                return m.start(), end
            pos = end
    raise DrawingEditError(f"item {item.id} ({item.type}) has no title")


def _op_set_view_title(doc: HarnessDrawing, op: dict) -> dict:
    """A view's title text and position: title_position "auto" (Draftsman
    places it) or [dx_mm, dy_mm] from the view's position (y up)."""
    item = doc.item(op.get("item_id"))
    if item.type not in _VIEW_TYPES:
        raise DrawingEditError(f"item {item.id} is a {item.type}, not a view")
    out: dict = {"item_id": item.id}
    if op.get("title") is not None:
        title = str(op["title"])
        start, end = _title_element(doc, item)
        span = _child_span(doc.xml, start, end, "Title")
        doc._replace(span[0], span[1], f"<Title>{_escape(title)}</Title>")
        doc._set_child(doc.item(item.id), ["Title"], title)
        out["title"] = title
    position = op.get("title_position")
    if position is not None:
        if position == "auto":
            manual, dx, dy = "false", 0.0, 0.0
        elif isinstance(position, (list, tuple)) and len(position) == 2:
            manual, dx, dy = (
                "true",
                _units(float(position[0])),
                _units(float(position[1])),
            )
        else:
            raise DrawingEditError(
                f'title_position is "auto" or [dx_mm, dy_mm]: {position!r}'
            )
        for path, value in (
            (["ManualPositioning"], manual),
            (["ManualOffset", "X"], _fmt(dx)),
            (["ManualOffset", "Y"], _fmt(dy)),
        ):
            start, end = _title_element(doc, doc.item(item.id))
            for name in path:
                span = _child_span(doc.xml, start, end, name)
                if not span:
                    raise DrawingEditError(f"item {item.id} title has no {name}")
                start, end = span
            doc._replace(start, end, f"<{path[-1]}>{value}</{path[-1]}>")
        out["title_position"] = position
    return out


def _clear_position(doc: HarnessDrawing, item: DrawingItem, op: dict) -> tuple[float, float]:
    """The position (page units) nearest the requested x_mm / y_mm where the
    item - with its title and the callouts on it - lies inside the page and
    clear (by margin_mm) of the layout views' content and of every other item
    on the page (sheet template items included, except page-sized ones such as
    the frame). Searched on a grid of step_mm out to search_mm."""
    box = item.box()
    if box is None:
        if item.type == "Note":
            raise DrawingEditError(
                f"item {item.id}: clear needs the item's height, which a note does not "
                "store; give x_mm and y_mm (its top-left corner)"
            )
        raise DrawingEditError(f"item {item.id} ({item.type}) has no position")
    rects_all = item_rects(doc)
    mine = rects_all.get(item.id, {"rects": [(box[0], box[1], box[0], box[1])]})["rects"]
    mine = list(mine) + [
        r
        for k, v in rects_all.items()
        if v["target"] == item.id
        for r in v["rects"]
    ]
    page = next(p for p in doc.pages() if p["index"] == item.page)
    pw, ph = page["width"] or 0.0, page["height"] or 0.0
    obstacles: list[Rect] = []
    for k, v in rects_all.items():
        if k == item.id or v["target"] == item.id or v["page"] != item.page:
            continue
        for r in v["rects"]:
            # the frame / border of a sheet template covers the whole page
            if (r[2] - r[0]) * (r[3] - r[1]) > 0.3 * pw * ph:
                continue
            obstacles.append(r)
    for _, _, content, _ in page_layout_content(doc, item.page):
        obstacles += [r for _, r in content]
    margin = _units(float(op.get("margin_mm", 3.0)))
    edge = _units(float(op.get("page_margin_mm", 10.0)))
    step = _units(float(op.get("step_mm", 2.0)))
    search = _units(float(op.get("search_mm", 300.0)))
    want_dx = _units(float(op["x_mm"])) - box[0]
    want_dy = _units(float(op["y_mm"])) - box[1]
    ext = (
        min(r[0] for r in mine),
        min(r[1] for r in mine),
        max(r[2] for r in mine),
        max(r[3] for r in mine),
    )
    # only obstacles the item can reach within the search
    reach = _shifted(ext, want_dx, want_dy)
    reach = (reach[0] - search - margin, reach[1] - search - margin,
             reach[2] + search + margin, reach[3] + search + margin)
    near = [r for r in obstacles if _overlaps(r, reach)]

    def fits(dx: float, dy: float) -> bool:
        e = _shifted(ext, dx, dy)
        if e[0] < edge or e[1] < edge or e[2] > pw - edge or e[3] > ph - edge:
            return False
        hit = [o for o in near if _overlaps(e, o, margin)]
        if not hit:
            return True
        return not any(
            _overlaps(_shifted(r, dx, dy), o, margin) for r in mine for o in hit
        )

    rings = int(search / step)
    for ring in range(rings + 1):
        cands = []
        for i in range(-ring, ring + 1):
            for j in (-ring, ring) if abs(i) != ring else range(-ring, ring + 1):
                cands.append((i * i + j * j, i, j))
        for _, i, j in sorted(set(cands)):
            dx, dy = want_dx + i * step, want_dy + j * step
            if fits(dx, dy):
                return box[0] + dx, box[1] + dy
    raise DrawingEditError(
        f"item {item.id}: no clear place within {op.get('search_mm', 300.0)} mm of "
        f"({op['x_mm']}, {op['y_mm']})"
    )


def _op_move_item(doc: HarnessDrawing, op: dict) -> dict:
    item = doc.item(op.get("item_id"))
    if "x_mm" not in op or "y_mm" not in op:
        if not op.get("clear"):
            raise DrawingEditError("x_mm and y_mm are required")
        x, y = item.place() or (0.0, 0.0)
        op = {**op, "x_mm": _mm(x), "y_mm": _mm(y)}
    if op.get("clear"):
        cx, cy = _clear_position(doc, item, op)
        op = {**op, "requested_mm": [op["x_mm"], op["y_mm"]],
              "x_mm": round(_mm(cx), 3), "y_mm": round(_mm(cy), 3)}
    x, y = _fmt(_units(float(op["x_mm"]))), _fmt(_units(float(op["y_mm"])))
    holders = ("StartPoint",) if item.type == "Note" else ("Location", "Rect")
    holder = next((h for h in holders if _child_span(doc.xml, item.start, item.end, h)), None)
    if not holder:
        raise DrawingEditError(f"item {item.id} ({item.type}) has no position")
    doc._set_child(item, [holder, "X"], x)
    doc._set_child(doc.item(item.id), [holder, "Y"], y)
    out = {"item_id": item.id, "x_mm": op["x_mm"], "y_mm": op["y_mm"]}
    if "requested_mm" in op:
        out["requested_mm"] = op["requested_mm"]
    return out


# The document's style lists and the item elements that name their entries by id
# (an id of 0 or less is no style). The tags are the DataMember names and the
# list entries the DataContract names: tables write <LineStyle>, a designator
# <FontStyle>, and a fill style is stored as <FillStyle>.
_STYLE_KINDS = (
    ("line", "LineStyles", "LineStyleData", r"\w*LineStyle(?:Id)?|StyleId|PenId"),
    ("fill", "FillStyles", "FillStyle", r"\w*Fill(?:ing)?StyleId|\w*FillId"),
    ("font", "FontStyles", "FontStyleData", r"\w*FontStyle(?:Id)?|TextFontId|FontId"),
    ("arrow", "ArrowStyles", "ArrowStyleData", r"ArrowStyle(?:Id)?"),
)
_VIEW_REFS = r"SnapTargetItemId|SourceViewId|SourceAssemblyViewId"


def _ref_re(tags: str) -> re.Pattern:
    """An element of one of these tags holding an id: (opening tag, id)."""
    return re.compile(rf"(<(?:\w+:)?(?:{tags})(?:\s[^>]*)?>)(\d+)(?=</)")


def _canonical_text(text: str | None) -> str:
    """The text, a number to 9 digits: Altium's last ones differ from file to
    file (a line of 0.2 mm is 0.7559055118110237 or ...238)."""
    text = (text or "").strip()
    return f"{float(text):.9g}" if re.fullmatch(r"-?\d+\.\d{9,}", text) else text


def _canonical(el: ET.Element, skip: str = "") -> tuple:
    return (
        _local(el.tag),
        tuple(sorted(el.attrib.items())),
        _canonical_text(el.text),
        tuple(_canonical(c) for c in el if _local(c.tag) != skip),
    )


def _styles(xml: str, list_tag: str, data_tag: str) -> dict[str, tuple[str, tuple]]:
    """{id: (XML, what it looks like)} of a style list."""
    start = xml.find(f"<{list_tag}>")
    if start < 0:
        return {}
    segment = xml[start : _element_end(xml, start, list_tag)]
    out = {}
    for m in re.finditer(rf"<{data_tag}[\s>].*?</{data_tag}>", segment, re.DOTALL):
        el = _parse_fragment(m.group(0))
        out[_child_text(el, "Id") or ""] = (m.group(0), _canonical(el, skip="Id"))
    return out


def _append_to_list(doc: HarnessDrawing, list_tag: str, fragment: str) -> None:
    m = re.search(rf"<{list_tag}(?=[\s/>])", doc.xml)
    if not m:
        raise DrawingEditError(f"the document has no {list_tag} list")
    end = _element_end(doc.xml, m.start(), list_tag)
    if doc.xml[m.start() : end].endswith("/>"):
        doc._replace(m.start(), end, f"<{list_tag}>{fragment}</{list_tag}>")
    else:
        close = end - len(f"</{list_tag}>")
        doc._replace(close, close, fragment)


def _map_styles(
    doc: HarnessDrawing, source_doc: HarnessDrawing, item: DrawingItem, text: str
) -> tuple[str, list[tuple[str, str]], dict]:
    """The item's XML naming doc's style ids for the styles it has in
    source_doc, the (list, XML) definitions doc has to add for that, and the
    changed ids as {kind: {old: new}}."""
    additions: list[tuple[str, str]] = []
    changed: dict[str, dict[str, str]] = {}
    for kind, list_tag, data_tag, tags in _STYLE_KINDS:
        pattern = _ref_re(tags)
        used = sorted({m.group(2) for m in pattern.finditer(text)} - {"0"}, key=int)
        if not used:
            continue
        theirs = _styles(source_doc.xml, list_tag, data_tag)
        missing = [i for i in used if i not in theirs]
        if missing:
            raise DrawingEditError(
                f"item {item.id} uses {kind} style(s) {', '.join(missing)}, which "
                "its own drawing does not define"
            )
        ours = _styles(doc.xml, list_tag, data_tag)
        looks = {i: look for i, (_, look) in ours.items()}
        mapping = {}
        for old in used:
            fragment, look = theirs[old]
            same = [i for i, other in looks.items() if other == look]
            if old in same:
                continue
            if same:
                mapping[old] = same[0]
                continue
            new = str(max((int(i) for i in looks), default=0) + 1)
            looks[new] = look
            mapping[old] = new
            additions.append(
                (list_tag, re.sub(r"<Id>\d+</Id>", f"<Id>{new}</Id>", fragment))
            )
        if mapping:
            changed[kind] = mapping
            text = pattern.sub(
                lambda m: m.group(1) + mapping.get(m.group(2), m.group(2)), text
            )
    return text, additions, changed


def _view_identity(item: DrawingItem) -> tuple | None:
    """What makes a view of another drawing the same one: the source drawing
    and, for a component view, connector and side."""
    e = item.element
    source = _child_text(e, "BoardSourceName") or _child_text(e, "SourceDocumentName")
    source = (source or "").replace("/", "\\").lower()
    if item.type == "HarnessComponentViewData":
        side = _side_name(_child_text(e, "ViewSide") or "0")
        return item.type, source, _child_text(e, "Designator") or "", side
    if item.type in ("LayoutDrawingViewData", "WiringDiagramViewData"):
        return item.type, source
    return None


def _map_views(
    doc: HarnessDrawing,
    source_doc: HarnessDrawing,
    item: DrawingItem,
    text: str,
    page_no: int,
    new_id: str,
) -> tuple[str, dict[str, str]]:
    """The item's XML pointing at the views on doc's page that match those it
    points at in source_doc, and {old id: new id}; refuses when one has no
    single match."""
    pattern = _ref_re(_VIEW_REFS)
    refs = sorted({m.group(2) for m in pattern.finditer(text)} - {"0"}, key=int)
    theirs = {i.id: i for i in source_doc.items()}
    here = [i for i in doc.items() if i.page == page_no]
    mapping: dict[str, str] = {}
    for ref in refs:
        if ref == item.id:
            mapping[ref] = new_id
            continue
        view = theirs.get(ref)
        identity = _view_identity(view) if view else None
        found = [i for i in here if identity and _view_identity(i) == identity]
        what = f"{view.type} {' '.join(identity[2:])}".strip() if identity else "no view"
        if len(found) != 1:
            raise DrawingEditError(
                f"item {item.id} points at item {ref} ({what}), and page {page_no} "
                f"of this drawing has {len(found)} views of the same connector, side "
                "and source; a link holds only within a page (copy that view there "
                "first; add_callout makes a new callout)"
            )
        if view.type == "HarnessComponentViewData":
            key = (identity[2], identity[3])
            a = projection_bounds(source_doc).get(key)
            b = projection_bounds(doc).get(key)
            if a and b and any(abs(a[k] - b[k]) > 0.01 for k in a):
                raise DrawingEditError(
                    f"item {item.id} points into the view of {what}, whose stored "
                    "projection differs here: the point would sit elsewhere"
                )
        if view.type == "LayoutDrawingViewData" and source_doc is not doc:
            from harness_drawing_layout_view import check_same_target

            check_same_target(doc, source_doc, item, ref)
        mapping[ref] = found[0].id
    text = pattern.sub(lambda m: m.group(1) + mapping.get(m.group(2), m.group(2)), text)
    return text, {k: v for k, v in mapping.items() if k != v}


def _renew_note_ids(doc: HarnessDrawing, item: DrawingItem, text: str) -> str:
    """A note's XML with a new id for every element whose id doc already has."""
    taken = doc.note_elements()
    for element in _children(item.element, "Elements"):
        old = _child_text(element, "Id")
        if old in taken:
            text = text.replace(f"<Id>{old}</Id>", f"<Id>{uuid.uuid4().hex}</Id>")
    return text


def _renew_page_group(doc: HarnessDrawing, text: str) -> tuple[str, dict[str, str]]:
    """A table split over pages shares a PageGroupId with its other pages: a
    copy from another drawing must not join an unrelated group here."""
    pattern = _ref_re("PageGroupId")
    taken = {int(m.group(2)) for m in pattern.finditer(doc.xml)} - {0}
    free = max(taken, default=0) + 1
    if free > INT32_MAX:
        free = next(n for n in range(1, INT32_MAX) if n not in taken)
    mapping = {
        m.group(2): str(free)
        for m in pattern.finditer(text)
        if int(m.group(2)) in taken
    }
    text = pattern.sub(lambda m: m.group(1) + mapping.get(m.group(2), m.group(2)), text)
    return text, mapping


def _check_note_links(
    doc: HarnessDrawing, source_doc: HarnessDrawing, item: DrawingItem
) -> None:
    """A note callout names a note's element by id: it must be the same here."""
    if item.type != "Callout":
        return
    ours, theirs = doc.note_elements(), source_doc.note_elements()
    for source in _callout_sources(item.element):
        if _callout_type(source) != "note_item":
            continue
        ref = _child_text(source, "NoteElementId") or ""
        a, b = theirs.get(ref), ours.get(ref)
        if not a or not b or a["text"] != b["text"]:
            raise DrawingEditError(
                f"item {item.id} shows a note item that this drawing has with another text"
                if b else
                f"item {item.id} shows a note item this drawing does not have "
                "(copy its note first)"
            )


def _op_copy_item(doc: HarnessDrawing, op: dict) -> dict:
    """Copy an item under a new id: onto its own page, or from another drawing
    (from_document, a .HarDwf) onto page (1-based, default the item's page number);
    optional x_mm / y_mm, for a component view designator / view_side / scale, and
    for a connection table component (the connector it lists; Draftsman fills its
    rows from the layout, none are stored)."""
    source_doc = doc
    if op.get("from_document"):
        source_doc = HarnessDrawing(Path(op["from_document"]))
    item = source_doc.item(op.get("item_id"))
    if item.from_template:
        raise DrawingEditError(f"item {item.id} comes from the sheet template")
    if "component" in op and item.type != "ConnectionTableData":
        raise DrawingEditError(
            f"item {item.id} is a {item.type}; component only applies to a "
            "connection table"
        )
    ids = [int(i.id) for i in doc.items()] + [int(p["id"]) for p in doc.pages()]
    new_id = str(max(ids) + 1)
    text = source_doc.xml[item.start : item.end]
    text = text.replace(f"<Id>{item.id}</Id>", f"<Id>{new_id}</Id>", 1)
    links: dict = {}
    foreign = source_doc is not doc
    page_no = int(op.get("page", item.page))
    # all is checked before the document is changed. Ids mean something only in
    # their own drawing, and a view link only on its own page
    if foreign and _children(item.element, "RegionFillStyleIds"):
        raise DrawingEditError(
            f"item {item.id} stores fill styles per board region, which cannot be "
            "copied from another drawing"
        )
    if foreign:
        _check_note_links(doc, source_doc, item)
    if item.type == "Note":
        text = _renew_note_ids(doc, item, text)
    if foreign or page_no != item.page:
        text, views = _map_views(doc, source_doc, item, text, page_no, new_id)
        if views:
            links["remapped_items"] = views
    if not foreign and "page" not in op:
        doc._replace(item.end, item.end, text)
    else:
        page = next((p for p in doc.pages() if p["index"] == page_no), None)
        if page is None:
            raise DrawingEditError(f"no page {page_no}")
        if not _child_span(doc.xml, page["start"], page["end"], "Items"):
            raise DrawingEditError(f"page {page_no} has no Items list")
        if foreign:
            text, groups = _renew_page_group(doc, text)
            text, additions, styles = _map_styles(doc, source_doc, item, text)
            for list_tag, fragment in additions:
                _append_to_list(doc, list_tag, fragment)
            if groups:
                links["remapped_page_group"] = groups
            if styles:
                links["remapped_styles"] = styles
            page = next(p for p in doc.pages() if p["index"] == page_no)
        span = _child_span(doc.xml, page["start"], page["end"], "Items")
        if doc.xml[span[0] : span[1]].endswith("/>"):
            doc._replace(span[0], span[1], f"<Items>{text}</Items>")
        else:
            close = span[1] - len("</Items>")
            doc._replace(close, close, text)
    out: dict = {"item_id": item.id, "new_item_id": new_id, **links}
    if "x_mm" in op or "y_mm" in op:
        x, y = doc.item(new_id).place() or (0.0, 0.0)
        move = {
            "item_id": new_id,
            "x_mm": op.get("x_mm", _mm(x)),
            "y_mm": op.get("y_mm", _mm(y)),
        }
        _op_move_item(doc, move)
        out["x_mm"], out["y_mm"] = move["x_mm"], move["y_mm"]
    if op.get("component"):
        doc._set_child(doc.item(new_id), ["Component"], str(op["component"]))
        out["component"] = str(op["component"])
    view = {k: op[k] for k in ("designator", "view_side", "scale") if k in op}
    if view:
        out.update(
            {
                k: v
                for k, v in _op_set_component_view(
                    doc, {"item_id": new_id, **view}
                ).items()
                if k != "item_id"
            }
        )
    return out


def _snap_number(value: float) -> str:
    """A double as .NET writes it in a snap id (shortest round-trip)."""
    text = repr(float(value))
    return text.removesuffix(".0")


# Draftsman's default arrow (what the GUI adds with the document's first
# callout); a callout whose ArrowStyleId is not defined is not drawn.
_ARROW_STYLE_1 = (
    "<ArrowStyleData><FullLength>24</FullLength><HeadStyle>FilledArrow</HeadStyle>"
    "<HeadStyleV2>1</HeadStyleV2><Id>1</Id><Length>12.47244094488189</Length>"
    "<Width>4.1574803149606305</Width></ArrowStyleData>"
)


def _ensure_arrow_style(doc: HarnessDrawing) -> None:
    start = doc.xml.find("<ArrowStyles")
    if start < 0:
        raise DrawingEditError("the document has no ArrowStyles list")
    end = _element_end(doc.xml, start, "ArrowStyles")
    if re.search(r"<ArrowStyleData>.*?<Id>1</Id>", doc.xml[start:end], re.DOTALL):
        return
    if doc.xml[start:end].endswith("/>"):
        doc._replace(start, end, f"<ArrowStyles>{_ARROW_STYLE_1}</ArrowStyles>")
    else:
        close = end - len("</ArrowStyles>")
        doc._replace(close, close, _ARROW_STYLE_1)


def _projection_point_on_page(
    doc: HarnessDrawing, view: DrawingItem, point: list | tuple
) -> tuple[float, float, float, float]:
    """(page x, page y) in page units of a point of a component view's
    projection (point in mm, the frame of set_component_projection, y up), and
    the point as stored (x, -y in page units). Page point = view location +
    (point - bound min) x scale, matched Draftsman's own callouts."""
    designator = _child_text(view.element, "Designator") or ""
    side = _side_name(_child_text(view.element, "ViewSide") or "0")
    proj = next(
        (
            p
            for p in doc.projections()
            if p["designator"] == designator and p["view_side"] == side
        ),
        None,
    )
    if proj is None or not proj["lines"]:
        raise DrawingEditError(f"no projection stored for {designator} {side}")
    seg = doc.xml[proj["start"] : proj["end"]]
    bound = {k: float(v) for k, v in re.findall(r"<a:_(\w+)>([^<]+)</a:_\w+>", seg)}
    scale = _view_scale(view.element)
    box = view.box() or (0.0, 0.0, 0.0, 0.0)
    # stored projection: x as given, y negated (see _projection_xml)
    sx, sy = _units(float(point[0])), -_units(float(point[1]))
    page_x = box[0] + (sx - bound["x"]) * scale
    page_y = box[1] + (bound["y"] + bound["height"] - sy) * scale
    return page_x, page_y, sx, sy


def _font_style_id(doc: HarnessDrawing, font: dict) -> str:
    """Id of the document font style with this family, size (pt) and
    boldness; a new style (max id + 1) when there is none."""
    family = str(font.get("family") or "Arial")
    size = _fmt(float(font.get("size") or 8))
    bold = bool(font.get("bold"))
    start = doc.xml.find("<FontStyles>")
    if start < 0:
        raise DrawingEditError("the document has no FontStyles list")
    end = _element_end(doc.xml, start, "FontStyles")
    ids = []
    for m in re.finditer(r"<FontStyleData>.*?</FontStyleData>", doc.xml[start:end], re.DOTALL):
        el = _parse_fragment(m.group(0))
        sid = _child_text(el, "Id") or "0"
        ids.append(int(sid))
        if (
            _child_text(el, "FamilyName") == family
            and _fmt(_float(_child_text(el, "Size")) or 0) == size
            and (_child_text(el, "Decorations") == "Bold") == bold
        ):
            return sid
    new_id = str(max(ids, default=0) + 1)
    data = (
        f"<FontStyleData><Decorations>{'Bold' if bold else 'None'}</Decorations>"
        f"<DecorationsV2>{2 if bold else 0}</DecorationsV2><FamilyName>{_escape(family)}"
        f"</FamilyName><Id>{new_id}</Id><Size>{size}</Size></FontStyleData>"
    )
    close = end - len("</FontStyles>")
    doc._replace(close, close, data)
    return new_id


_ALIGN_H = {"left": "Left", "center": "Center", "right": "Right"}
_ALIGN_V = {"top": "Top", "center": "Center", "bottom": "Bottom"}


def _op_add_text(doc: HarnessDrawing, op: dict) -> dict:
    """A free text on a page: at x_mm / y_mm on page (1-based), or centred on
    point_mm of a component view's projection (item_id; e.g. cavity numbers on
    a rear view). font: {family, size (pt), bold} (a document font style is
    reused or added) or font_style_id; color [r, g, b]; rotation 0, 90, 180 or
    270; horizontal / vertical alignment within the text box."""
    text = str(op.get("text", ""))
    if not text.strip():
        raise DrawingEditError("text is required")
    if op.get("font_style_id") is not None:
        style_id = str(int(op["font_style_id"]))
    else:
        style_id = _font_style_id(doc, op.get("font") or {})
    size_pt = 8.0
    fm = re.search(
        rf"<FontStyleData>(?:(?!</FontStyleData>).)*<Id>{style_id}</Id><Size>([^<]+)</Size>",
        doc.xml,
        re.DOTALL,
    )
    if fm:
        size_pt = float(fm.group(1))
    elif op.get("font_style_id") is not None:
        raise DrawingEditError(f"no font style {style_id}")
    rotation = int(op.get("rotation", 0)) % 360
    if rotation % 90:
        raise DrawingEditError("rotation must be 0, 90, 180 or 270")
    lines = text.split("\n")
    # Text box from the font size (1 pt = 96 / 72 page units)
    pt = 96 / 72
    width = _units(float(op["width_mm"])) if op.get("width_mm") else max(len(s) for s in lines) * size_pt * 0.62 * pt + 4
    height = _units(float(op["height_mm"])) if op.get("height_mm") else len(lines) * size_pt * 1.25 * pt + 2
    if op.get("item_id") is not None:
        view = doc.item(op["item_id"])
        if view.type != "HarnessComponentViewData":
            raise DrawingEditError(f"item {view.id} is a {view.type}, not a component view")
        point = op.get("point_mm")
        if not (isinstance(point, (list, tuple)) and len(point) == 2):
            raise DrawingEditError("point_mm is [x, y] in the projection frame (mm)")
        cx, cy, _, _ = _projection_point_on_page(doc, view, point)
        page_index = view.page
        h_align, v_align = "Center", "Center"
    else:
        if "x_mm" not in op or "y_mm" not in op:
            raise DrawingEditError("give x_mm, y_mm and page, or item_id and point_mm")
        page_index = int(op.get("page", 1))
        cx = cy = None
        h_align = _ALIGN_H.get(str(op.get("horizontal_alignment", "left")).lower())
        v_align = _ALIGN_V.get(str(op.get("vertical_alignment", "top")).lower())
        if not h_align or not v_align:
            raise DrawingEditError(
                f"alignments: horizontal {sorted(_ALIGN_H)}, vertical {sorted(_ALIGN_V)}"
            )
    page = next((p for p in doc.pages() if p["index"] == page_index), None)
    if page is None:
        raise DrawingEditError(f"no page {page_index}")
    box_w, box_h = (height, width) if rotation in (90, 270) else (width, height)
    if cx is not None:
        x, y = cx - box_w / 2, cy - box_h / 2
    else:
        x, y = _units(float(op["x_mm"])), _units(float(op["y_mm"]))
    color = op.get("color") or [0, 0, 0]
    if len(color) != 3:
        raise DrawingEditError("color is [r, g, b]")
    r, g, b = (int(v) for v in color)
    ids = [int(i.id) for i in doc.items()] + [int(p["id"]) for p in doc.pages()]
    new_id = str(max(ids) + 1)
    item = (
        f'<Item i:type="Text"><Id>{new_id}</Id><Anchor>Top Left</Anchor>'
        "<OriginatedFromTemplate>false</OriginatedFromTemplate>"
        "<ClipToBounds>false</ClipToBounds>"
        f"<Color><A>255</A><B>{b}</B><G>{g}</G><R>{r}</R></Color>"
        f"<FillStyleId>1</FillStyleId><FontStyleId>{style_id}</FontStyleId>"
        f"<HorizontalAlignment>{h_align}</HorizontalAlignment>"
        f"<Rect><Height>{_fmt(box_h)}</Height><Width>{_fmt(box_w)}</Width>"
        f"<X>{_fmt(x)}</X><Y>{_fmt(y)}</Y></Rect>"
        f"<Rotation>Ccw{rotation}</Rotation><Rotation2>{rotation}</Rotation2>"
        f"<Text>{_escape(text.replace(chr(10), chr(13) + chr(10)))}</Text>"
        "<UseDocumentFont>false</UseDocumentFont><Version>1</Version>"
        f"<VerticalAlignment>{v_align}</VerticalAlignment></Item>"
    )
    span = _child_span(doc.xml, page["start"], page["end"], "Items")
    if not span:
        raise DrawingEditError(f"page {page_index} has no item list")
    close = span[1] - len("</Items>")
    doc._replace(close, close, item)
    return {
        "new_item_id": new_id,
        "page": page_index,
        "text": text,
        "x_mm": _mm(x),
        "y_mm": _mm(y),
        "width_mm": _mm(box_w),
        "height_mm": _mm(box_h),
        "font_style_id": style_id,
    }


def _callout_anchor(
    view_id: str, designator: str, page_x: float, page_y: float, sx: float, sy: float,
    designation: int = 0,
) -> str:
    """A snap to a point of a component view's projection (page point, and the
    point as stored: _projection_point_on_page) or of a layout view's picture."""
    snap_id = f"GI|{designator}|Point: {_snap_number(sx)}, {_snap_number(sy)}"
    return (
        "<AnchorType>Snap</AnchorType><AnchorType2>Snap</AnchorType2>"
        "<AnchorTypeV3>2</AnchorTypeV3>"
        f"<ContentPoint><X>{_fmt(page_x)}</X><Y>{_fmt(page_y)}</Y></ContentPoint>"
        f"<PointOnPage><X>{_fmt(page_x)}</X><Y>{_fmt(page_y)}</Y></PointOnPage>"
        f'<Snap><Arc i:nil="true"/><GroupId>GI</GroupId><ItemId>{_escape(designator)}'
        f"</ItemId><Points><PointData><X>{_fmt(sx)}</X><Y>{_fmt(sy)}</Y></PointData>"
        '</Points><PointsZ xmlns:a="http://schemas.microsoft.com/2003/10/'
        'Serialization/Arrays"><a:double>0</a:double></PointsZ>'
        f"<SnapDesignation>{designation}</SnapDesignation><SnapType>0</SnapType></Snap>"
        "<SnapDesignationData>None</SnapDesignationData>"
        f"<SnapDesignationDataV2>{designation}</SnapDesignationDataV2>"
        f"<SnapId>{_escape(snap_id)}</SnapId><SnapIdV2>{_escape(snap_id)}</SnapIdV2>"
        "<SnapPointOffset><X>0</X><Y>0</Y></SnapPointOffset>"
        f"<SnapTargetItemId>{view_id}</SnapTargetItemId>"
    )


def _component_callout(
    doc: HarnessDrawing, view: DrawingItem, op: dict
) -> tuple[list[dict], list[str], list[str], tuple[float, float]]:
    """(sources, notes, one anchor per source, the first one's point on the page)
    of a callout on a component view."""
    if view.type != "HarnessComponentViewData":
        raise DrawingEditError(f"item {view.id} is a {view.type}, not a component view or layout view")
    if "target" in op:
        raise DrawingEditError("target is for a callout on a layout view; here point_mm says where")
    from harness_drawing_notes import callout_sources

    designator = _child_text(view.element, "Designator") or ""
    shown, notes = callout_sources(doc, op, designator)
    placed = []
    for source in shown:
        point = source["point_mm"]
        if not (isinstance(point, (list, tuple)) and len(point) == 2):
            raise DrawingEditError("point_mm is [x, y] in the projection frame (mm)")
        placed.append(_projection_point_on_page(doc, view, point))
    anchors = [_callout_anchor(view.id, designator, *p) for p in placed]
    return shown, notes, anchors, placed[0][:2]


def _op_add_callout(doc: HarnessDrawing, op: dict) -> dict:
    """A callout on a component view (text, or sources: harness_drawing_notes),
    snapped to a point of its projection: point_mm [x, y] in the frame of
    set_component_projection (mm, y up), leader_mm [dx, dy] the text's offset
    on the page from that point (mm, y up). Draftsman keeps the callout on the
    point when the view moves or is rescaled (it stores the snap). On a layout
    view: harness_drawing_layout_view."""
    view = doc.item(op.get("item_id"))
    leader = op.get("leader_mm", [10, 10])
    lx, ly = _units(float(leader[0])), _units(float(leader[1]))
    target: dict = {}
    if view.type == "LayoutDrawingViewData":
        from harness_drawing_layout_view import layout_callout

        shown, notes, anchors, (page_x, page_y), target = layout_callout(doc, view, op, (lx, ly))
    else:
        shown, notes, anchors, (page_x, page_y) = _component_callout(doc, view, op)
    ids = [int(i.id) for i in doc.items()] + [int(p["id"]) for p in doc.pages()]
    new_id = str(max(ids) + 1)
    sources = [s["xml"] for s in shown]
    _ensure_arrow_style(doc)
    elbow = "Left" if float(leader[0]) < 0 else "Right"
    item = (
        f'<Item i:type="Callout"><Id>{new_id}</Id><Anchor>Top Left</Anchor>'
        "<OriginatedFromTemplate>false</OriginatedFromTemplate>"
        "<ArrowStyleId>1</ArrowStyleId><BackgroundColor><A>0</A><B>255</B><G>255</G>"
        "<R>255</R></BackgroundColor><BorderAutoSize>true</BorderAutoSize>"
        "<BorderHeight>37.79527559055118</BorderHeight><BorderLineStyleId>2"
        "</BorderLineStyleId><BorderWidth>37.79527559055118</BorderWidth>"
        "<ElbowLength>7.559055118110236</ElbowLength>"
        f"<ElbowPosition>{elbow}</ElbowPosition>"
        f"<ElbowPositionV2>{0 if elbow == 'Right' else 1}</ElbowPositionV2>"
        "<ElbowStyle>ElbowBeforeTag</ElbowStyle><ElbowStyleV2>1</ElbowStyleV2>"
        "<FontStyleId>1</FontStyleId><ForegroundTextColor><A>255</A><B>0</B><G>0</G>"
        f"<R>192</R></ForegroundTextColor><Leader><X>{_fmt(lx)}</X><Y>{_fmt(ly)}</Y>"
        "</Leader><LineStyleId>2</LineStyleId><Prefix/>"
        f"<Sources>{sources[0]}</Sources><Symbol>0</Symbol>"
        "<SymbolContour>false</SymbolContour><SymbolReference>0.5</SymbolReference>"
        f"<TargetAnchor>{anchors[0]}</TargetAnchor><TargetAnchors><Anchors>"
        + "".join(f"<DimensionAnchor>{a}</DimensionAnchor>" for a in anchors)
        + f"</Anchors><Sources>{''.join(sources)}</Sources></TargetAnchors>"
        "<UseDocumentFont>true</UseDocumentFont></Item>"
    )
    page = next(p for p in doc.pages() if p["index"] == view.page)
    items = _child_span(doc.xml, page["start"], page["end"], "Items")
    close = items[1] - len("</Items>")
    doc._replace(close, close, item)
    out: dict = {"item_id": view.id, "new_item_id": new_id, **target}
    if "text" in shown[0]:
        out["text"] = shown[0]["text"]
    out.update({"x_mm": _mm(page_x), "y_mm": _mm(page_y)})
    if op.get("sources"):
        out["sources"] = [s["type"] for s in shown]
    lines = [s["bom_line"] for s in shown if "bom_line" in s]
    if lines:
        out["bom_line"] = lines[0]
    if notes:
        out["notes"] = list(dict.fromkeys(notes))
    return out


# What a table's "format" is: the column set, order, visibility and sorting.
_TABLE_FORMAT = {
    "ConnectionTableData": "Columns",
    "WiringListData": "Columns",
    "BillOfMaterialsView": "ShowedColumns",
}


def _op_copy_table_format(doc: HarnessDrawing, op: dict) -> dict:
    """Copy a table's columns (set, order, visibility, sort, widths) onto other
    tables of its type: from_item_id in this drawing, or in from_document (a
    .HarDwf); targets item_ids, or every table of that type in this drawing."""
    source_doc = doc
    if op.get("from_document"):
        source_doc = HarnessDrawing(Path(op["from_document"]))
    source = source_doc.item(op.get("from_item_id"))
    tag = _TABLE_FORMAT.get(source.type)
    if not tag:
        raise DrawingEditError(
            f"item {source.id} is a {source.type}; tables are {sorted(_TABLE_FORMAT)}"
        )
    span = _child_span(source_doc.xml, source.start, source.end, tag)
    if not span:
        raise DrawingEditError(f"item {source.id} has no {tag}")
    columns = source_doc.xml[span[0] : span[1]]
    wanted = [str(i) for i in op["item_ids"]] if op.get("item_ids") else None
    changed = []
    # from the end, so a replacement does not move the items still to do
    for item in reversed(doc.items()):
        if item.type != source.type or item.from_template:
            continue
        if wanted is not None and item.id not in wanted:
            continue
        if source_doc is doc and item.id == source.id:
            continue
        target = _child_span(doc.xml, item.start, item.end, tag)
        if not target:
            raise DrawingEditError(f"item {item.id} has no {tag}")
        if doc.xml[target[0] : target[1]] != columns:
            doc._replace(target[0], target[1], columns)
            changed.append(item.id)
    missing = sorted(set(wanted or []) - {i.id for i in doc.items()})
    if missing:
        raise DrawingEditError(f"no item with id {', '.join(missing)}")
    return {"from_item_id": source.id, "type": source.type, "changed": changed[::-1]}


def _op_set_text(doc: HarnessDrawing, op: dict) -> dict:
    item = doc.item(op.get("item_id"))
    if item.type != "Text":
        raise DrawingEditError(
            f"item {item.id} is a {item.type}; set_text edits Text items"
        )
    doc._set_child(item, ["Text"], str(op.get("text", "")))
    return {"item_id": item.id, "text": op.get("text", "")}


def _op_set_table_component(doc: HarnessDrawing, op: dict) -> dict:
    """The connector a connection table lists ("" lists every connector);
    Draftsman fills the rows from the layout, none are stored."""
    item = doc.item(op.get("item_id"))
    if item.type != "ConnectionTableData":
        raise DrawingEditError(
            f"item {item.id} is a {item.type}; set_table_component edits connection tables"
        )
    if "component" not in op or op["component"] is None:
        raise DrawingEditError("component is required (\"\" for every connector)")
    component = str(op["component"]).strip()
    doc._set_child(item, ["Component"], component)
    return {"item_id": item.id, "component": component}


def _bool_option(op: dict, key: str) -> bool | None:
    value = op.get(key)
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if str(value).strip().lower() in ("true", "1", "yes"):
        return True
    if str(value).strip().lower() in ("false", "0", "no"):
        return False
    raise DrawingEditError(f"{key} must be true or false: {value!r}")


def _op_set_view_options(doc: HarnessDrawing, op: dict) -> dict:
    """A layout or wiring diagram view's border and auto size (the view's box
    follows its content)."""
    item = doc.item(op.get("item_id"))
    if item.type not in BORDERED_VIEWS:
        raise DrawingEditError(
            f"item {item.id} is a {item.type}; set_view_options edits layout and "
            "wiring diagram views"
        )
    out: dict = {"item_id": item.id}
    for key, tag in (("show_border", "ShowBorder"), ("auto_size", "AutoSize")):
        value = _bool_option(op, key)
        if value is not None:
            doc._set_child(doc.item(item.id), [tag], "true" if value else "false")
            out[key] = value
    if len(out) == 1:
        raise DrawingEditError("give show_border and / or auto_size")
    return out


def _note_element_spans(doc: HarnessDrawing, item: DrawingItem) -> list[tuple[int, int]]:
    span = _child_span(doc.xml, item.start, item.end, "Elements")
    spans: list[tuple[int, int]] = []
    if not span or doc.xml[span[1] - 2] == "/":
        return spans
    pos = doc.xml.index(">", span[0]) + 1
    close = span[1] - len("</Elements>")
    for m in re.finditer(r"<NoteElement(?=[\s>/])", doc.xml[pos:close]):
        start = pos + m.start()
        if spans and start < spans[-1][1]:
            continue  # nested (none seen), skip
        spans.append((start, _element_end(doc.xml, start, "NoteElement")))
    return spans


def _op_set_note_text(doc: HarnessDrawing, op: dict) -> dict:
    """The text of a note's numbered element (index 1-based within the note;
    the printed number counts through all notes)."""
    item = doc.item(op.get("item_id"))
    if item.type != "Note":
        raise DrawingEditError(f"item {item.id} is a {item.type}; set_note_text edits notes")
    spans = _note_element_spans(doc, item)
    try:
        index = int(op.get("index"))
    except (TypeError, ValueError):
        raise DrawingEditError(f"index (1-based) is required: {op.get('index')!r}") from None
    if not 1 <= index <= len(spans):
        raise DrawingEditError(f"note {item.id} has {len(spans)} elements: index {index}")
    start, end = spans[index - 1]
    text = _child_span(doc.xml, start, end, "Text")
    if not text:
        raise DrawingEditError(f"note {item.id} element {index} has no Text")
    value = str(op.get("text", ""))
    doc._replace(text[0], text[1], f"<Text>{_escape(value)}</Text>")
    return {"item_id": item.id, "index": index, "text": value}


def _op_delete_item(doc: HarnessDrawing, op: dict) -> dict:
    item = doc.item(op.get("item_id"))
    if item.from_template:
        raise DrawingEditError(f"item {item.id} comes from the sheet template")
    doc._replace(item.start, item.end, "")
    return {"item_id": item.id, "type": item.type, "page": item.page}


def _op_set_template(doc: HarnessDrawing, op: dict) -> dict:
    """Point pages at another sheet template file (``pages``: 1-based indexes,
    or omit with ``from`` to replace every page using that path)."""
    to = op.get("to")
    if not to or not Path(to).exists():
        raise DrawingEditError(f"template file not found: {to!r}")
    to = str(Path(to).resolve())
    wanted = op.get("pages")
    old = op.get("from")
    if wanted is None and not old:
        raise DrawingEditError("give pages or from")
    changed = []
    for page in reversed(doc.pages()):
        if wanted is not None and page["index"] not in wanted:
            continue
        if old and str(Path(page["template"])).lower() != str(Path(old)).lower():
            continue
        span = _child_span(doc.xml, page["start"], page["end"], "TemplateFileName")
        if not span:
            continue
        doc._replace(
            span[0], span[1], f"<TemplateFileName>{_escape(to)}</TemplateFileName>"
        )
        changed.append(page["index"])
    if not changed:
        raise DrawingEditError("no page matched")
    return {"pages": sorted(changed), "template": to}


def _op_refresh_template(doc: HarnessDrawing, op: dict) -> dict:
    """Check a refresh_template operation (pages: 1-based, default all;
    template: a sheet template file, default each page's own) and resolve it
    to {"pages": [{page, template}]}. The file is not changed: only Altium
    can re-apply a template (edit_harness_drawing's altium route)."""
    pages = doc.pages()
    wanted = op.get("pages") or list(range(1, len(pages) + 1))
    out = []
    for n in wanted:
        if not isinstance(n, int) or not 1 <= n <= len(pages):
            raise DrawingEditError(f"page {n!r}: the drawing has {len(pages)} pages")
        template = op.get("template") or pages[n - 1]["template"]
        if not template or not Path(template).is_file():
            raise DrawingEditError(f"page {n}: template file not found: {template!r}")
        out.append({"page": n, "template": str(Path(template).resolve())})
    return {"pages": out}


OPERATIONS = {
    "set_component_projection": _op_set_component_projection,
    "remove_component_projection": _op_remove_component_projection,
    "set_component_view": _op_set_component_view,
    "set_view_title": _op_set_view_title,
    "set_view_scale": _op_set_view_scale,
    "move_item": _op_move_item,
    "copy_item": _op_copy_item,
    "set_view_source": _op_set_view_source,
    "set_layout_source": _op_set_layout_source,
    "add_callout": _op_add_callout,
    "add_text": _op_add_text,
    "copy_table_format": _op_copy_table_format,
    "set_text": _op_set_text,
    "set_note_text": _op_set_note_text,
    "set_table_component": _op_set_table_component,
    "set_view_options": _op_set_view_options,
    "delete_item": _op_delete_item,
    "set_template": _op_set_template,
    "refresh_template": _op_refresh_template,
}


def _all_operations() -> dict:
    """OPERATIONS and those of the modules built on this one."""
    from harness_drawing_document import OPERATIONS as document_operations
    from harness_drawing_notes import OPERATIONS as note_operations
    from harness_drawing_pages import OPERATIONS as page_operations
    from harness_drawing_tables import OPERATIONS as table_operations

    return {
        **OPERATIONS, **table_operations, **document_operations, **note_operations,
        **page_operations,
    }


# operations after which Altium may number the note elements anew
_RENUMBERING = (
    "edit_note_element", "move_item", "copy_item", "delete_item", "remove_sheet", "move_sheet",
)


def apply_operations(doc: HarnessDrawing, operations: list) -> list[dict]:
    """Apply operations in order; raises DrawingEditError on the first failure."""
    results = []
    known = _all_operations()
    for n, op in enumerate(operations, 1):
        if not isinstance(op, dict) or op.get("op") not in known:
            raise DrawingEditError(
                f"operation {n}: op must be one of {sorted(known)}: {op!r}"
            )
        was = doc.callout_numbers() if op["op"] in _RENUMBERING else {}
        try:
            result = known[op["op"]](doc, op)
        except DrawingEditError as e:
            raise DrawingEditError(f"operation {n} ({op['op']}): {e}") from None
        now = doc.callout_numbers() if was else {}
        renumbered = [
            {"item_id": key[0], "was": number, "now": now[key]}
            for key, number in was.items()
            if now.get(key, number) != number
        ]
        if renumbered:
            result["renumbered_callouts"] = renumbered
        results.append({"op": op["op"], **result})
    return results
