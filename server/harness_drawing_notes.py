"""Numbered elements of a Draftsman note, and what a callout shows (own text,
note item, BOM item, component parameter), changed in the saved file.

What Altium 26.12 does with them (decompiled CalloutDrawingItemRenderer):

- A callout names a note element by its Id and prints its number: ids stay
  when elements move, and the border is the note element's own. The numbers
  count on through all notes of the drawing (NoteNumberingService), so a change
  to one note renumbers the next ones too: apply_operations reports it.
- A BOM item prints the line number, and a parameter the value, of the BOM
  row of the component the callout is snapped to; the row is looked up in the
  stored BOM of the drawing's first BOM table (without one: the project's base
  view), "[N/A]" when it is not there.
- The line number is the row's stored "Line #" (EdpBomAdapter takes it from the
  project's BOM document), printed even when it is empty: a BOM document whose
  line numbers were never set gives an empty tag. Only a row stored without the
  column, as from a project without a BOM document, is counted by its place
  (BomDataSetData.ToObject, FindBomGroup).
- Source i belongs to anchor i. The texts of several sources are all shown
  with no border or an underline only; another border shows the first.
"""

from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable

from harness_drawing import (
    _BOM_COLUMNS,
    _OLD_CALLOUT_TYPES,
    DrawingEditError,
    DrawingItem,
    HarnessDrawing,
    _callout_sources,
    _callout_type,
    _child_text,
    _children,
    _escape,
    _local,
    _parse_fragment,
)
from harness_drawing_fields import (
    choice,
    clean_text,
    entries,
    member,
    put_member,
    set_member,
    whole_number,
)
from harness_drawing_info import bom_table_rows
from harness_drawing_tables import BOM, BOM_COLUMN_NAMES, bom_data_columns

# ReferenceBorderStyle, in the order of BorderStyleV2; the older key knows
# the first seven and is written None for the others
BORDERS = (
    "none", "square", "circle", "triangle", "underline", "box", "oblong",
    "circle_gost", "triangle_gost", "hexagon", "flag",
)
_OLD_BORDERS = 7
ACTIONS = {
    "add": {"text", "at", "border"},
    "remove": {"index"},
    "move": {"index", "to"},
    "set": {"index", "text", "border"},
}
SOURCE_TYPES = {
    "custom": {"text"},
    "note_item": {"note_item_id", "index"},
    "bom_item": set(),
    "component_parameter": {"parameter"},
}


def _put_border(fragment: str, border: str) -> str:
    number = BORDERS.index(border)
    old = border.capitalize() if number < _OLD_BORDERS else "None"
    return set_member(set_member(fragment, "BorderStyle", old), "BorderStyleV2", number)


def _border_of(element: str) -> str:
    e = _parse_fragment(element)
    number = _child_text(e, "BorderStyleV2") or ""
    if number.isdigit() and int(number) < len(BORDERS):
        return BORDERS[int(number)]
    return (_child_text(e, "BorderStyle") or "None").lower()


# --- notes -----------------------------------------------------------------------


def _callouts_of(doc: HarnessDrawing) -> dict[str, list[str]]:
    """{note element id: the callouts that show it}."""
    out: dict[str, list[str]] = {}
    for item in doc.items():
        if item.type == "Callout":
            for source in _callout_sources(item.element):
                if _callout_type(source) == "note_item":
                    out.setdefault(_child_text(source, "NoteElementId") or "", []).append(item.id)
    return out


def _new_element(neighbour: str | None, text: str) -> str:
    """A note element with its own id and the numbering look of its neighbour."""
    if neighbour is None:
        neighbour = (
            "<NoteElement><BorderStyle>None</BorderStyle><BorderStyleV2>0</BorderStyleV2>"
            "<FirstLineIndent>0</FirstLineIndent><Id/><Postfix>.</Postfix><Text/></NoteElement>"
        )
    return set_member(put_member(neighbour, "Id", f"<Id>{uuid.uuid4().hex}</Id>"), "Text", text)


def _note(doc: HarnessDrawing, item_id: object) -> DrawingItem:
    item = doc.item(str(item_id))
    if item.type != "Note":
        raise DrawingEditError(f"item {item.id} is a {item.type}, not a note")
    return item


def op_edit_note_element(doc: HarnessDrawing, op: dict) -> dict:
    """Add, remove, move or change one numbered element of a note."""
    item = _note(doc, op.get("item_id"))
    if item.from_template:
        raise DrawingEditError(f"item {item.id} comes from the sheet template")
    action = choice(op.get("action"), "action", tuple(ACTIONS))
    extra = sorted(set(op) - {"op", "item_id", "action"} - ACTIONS[action])
    if extra:
        raise DrawingEditError(f"{action} does not take {', '.join(extra)}")
    fragment = doc.xml[item.start : item.end]
    found = entries(member(fragment, "Elements"), "NoteElement")
    ids = [_child_text(_parse_fragment(e), "Id") or "" for e in found]
    text = clean_text(op["text"], "the text") if op.get("text") is not None else None
    if text is not None and not text.strip():
        raise DrawingEditError("text is empty")
    border = choice(op["border"], "border", BORDERS) if "border" in op else None
    changes: list[dict] = []
    index = 0
    if action == "add":
        if text is None:
            raise DrawingEditError("add needs a text")
        index = whole_number(op.get("at", len(found) + 1), "at", 1, len(found) + 1)
        neighbour = found[min(max(index - 2, 0), len(found) - 1)] if found else None
        element = _new_element(neighbour, text)
        if border:
            element = _put_border(element, border)
        found.insert(index - 1, element)
        changes.append({"index": index, "option": "element", "was": None, "now": text})
    else:
        index = whole_number(op.get("index"), "index", 1, len(found))
    if action == "remove":
        if len(found) == 1:
            raise DrawingEditError(
                f"element {index} is the only element of note {item.id}: Altium keeps one "
                "(delete_item removes the note)"
            )
        users = _callouts_of(doc).get(ids[index - 1])
        if users:
            raise DrawingEditError(
                f"element {index} is shown by callout {', '.join(users)}: delete or change that first"
            )
        was = _child_text(_parse_fragment(found[index - 1]), "Text")
        changes.append({"index": index, "option": "element", "was": was, "now": None})
        del found[index - 1]
    elif action == "move":
        to = whole_number(op.get("to"), "to", 1, len(found))
        if to != index:
            changes.append({"index": index, "option": "index", "was": index, "now": to})
        found.insert(to - 1, found.pop(index - 1))
        index = to
    elif action == "set":
        if text is None and border is None:
            raise DrawingEditError("set needs text and / or border")
        element = found[index - 1]
        for key, was, now in (
            ("text", _child_text(_parse_fragment(element), "Text") or "", text),
            ("border", _border_of(element), border),
        ):
            if now is not None and now != was:
                changes.append({"index": index, "option": key, "was": was, "now": now})
                element = set_member(element, "Text", now) if key == "text" else _put_border(element, now)
        found[index - 1] = element
    if changes:
        fragment = put_member(fragment, "Elements", f"<Elements>{''.join(found)}</Elements>")
        doc._replace(item.start, item.end, fragment)
    out: dict = {"item_id": item.id, "action": action, "index": index, "changes": changes}
    out["texts"] = [_child_text(_parse_fragment(e), "Text") or "" for e in found]
    return out


# --- callout sources ---------------------------------------------------------------


def _source_xml(kind: str, border: str, text: str = "", note_id: str = "", column: tuple | None = None) -> str:
    number = tuple(SOURCE_TYPES).index(kind)
    # the members are always written; Altium uses the one of the source type
    kind_name, kind_number, data_type, parameter = column or ("Designator", "2", "0", "")
    borders = _put_border("<CalloutSource><BorderStyle/><BorderStyleV2/></CalloutSource>", border)
    return borders.replace(
        "</CalloutSource>",
        f"<ComponentParameter><BomColumnType>{kind_name}</BomColumnType><BomColumnTypeV2>"
        f"{kind_number}</BomColumnTypeV2><DataType>{data_type}</DataType>"
        '<ParameterSource i:nil="true"/><ParameterSourceV2 i:nil="true"/>'
        + (f"<SchematicParameter>{_escape(parameter)}</SchematicParameter>" if parameter else "<SchematicParameter/>")
        + f"</ComponentParameter><CustomText>{_escape(text)}</CustomText>"
        f"<NoteElementId>{note_id or uuid.uuid4().hex}</NoteElementId>"
        f"<SourceType>{_OLD_CALLOUT_TYPES[number]}</SourceType><SourceTypeV2>{number}</SourceTypeV2>"
        "<SymbolReference>0.5</SymbolReference><TextAboveLine/>"
        "<TextAboveReference>0.5</TextAboveReference><TextBelowLine/>"
        "<TextBelowReference>0.5</TextBelowReference></CalloutSource>",
    )


def _parameter_column(doc: HarnessDrawing, name: str) -> tuple[str, str, str, str]:
    """(BomColumnType, its number, data type, parameter) of a component value."""
    stored = bom_data_columns(doc.xml) or {}
    for known, column in stored.items():
        if known.lower() == name.lower():
            return column
    for kind, known in BOM_COLUMN_NAMES.items():
        if known.lower() == name.lower():
            return kind, str(_BOM_COLUMNS.index(kind)), "0", ""
    raise DrawingEditError(
        f"no stored BOM row has a parameter {name!r}; they have {', '.join(sorted(stored)) or 'none'}"
    )


def _bom_row(doc: HarnessDrawing, designator: str) -> tuple[bool, ET.Element | None, int]:
    """(does the drawing store the BOM rows callouts look up, the component's,
    its place among them from 1)."""
    first = next((i for i in doc.items() if i.type == BOM), None)
    rows = bom_table_rows(doc.xml, first.element if first else None)
    for place, row in enumerate(rows or [], 1):
        if any(_child_text(c, "Designator") == designator for c in _children(row, "Components")):
            return True, row, place
    return rows is not None, None, 0


def _printed_value(row: ET.Element, place: int, column: tuple[str, str, str, str]) -> str:
    """What a callout prints of the BOM row (its place from 1) for the column:
    the stored value, "" for one the row lacks, except a line number it does not
    store at all, which Altium counts."""
    kind, _, _, parameter = column
    for pair in _children(row, "NamedParameters", "DisplayValues"):
        stored = next((c for c in pair if _local(c.tag) == "m_Item1"), None)
        if stored is None or (_child_text(stored, "BomColumnType") or "") != kind:
            continue
        if (_child_text(stored, "SchematicParameter") or "").lower() == parameter.lower():
            return (_child_text(pair, "m_Item2") or "").strip()
    return str(place) if kind == "Index" else ""


_LINE_NUMBER = ("Index", "0", "0", "")
_SET_LINE_NUMBERS = (
    "set them in Altium (the project's .BomDoc in Base view, Set line numbers button), save it, "
    "then import_harness_changes on the drawing"
)


def callout_sources(doc: HarnessDrawing, op: dict, designator: str) -> tuple[list[dict], list[str]]:
    """What a new callout shows: ([{type, xml, point_mm, text?, bom_line?}], notes)."""
    given = op.get("sources")
    if given is not None and op.get("text") is not None:
        raise DrawingEditError("give text or sources, not both")
    if given is None:
        given = [{"type": "custom", "text": op.get("text")}]
    if not isinstance(given, list) or not given:
        raise DrawingEditError("sources is a list of {type, ...}")
    border = choice(op["border"], "border", BORDERS) if "border" in op else "underline"
    if len(given) > 1 and border not in ("none", "underline"):
        raise DrawingEditError(
            f"with a {border} border Altium shows only the first source: several need none or underline"
        )
    out: list[dict] = []
    notes: list[str] = []
    for source in given:
        if not isinstance(source, dict):
            raise DrawingEditError(f"a source is {{type, ...}}: {source!r}")
        kind = choice(source.get("type"), "type", tuple(SOURCE_TYPES))
        extra = sorted(set(source) - {"type", "point_mm"} - SOURCE_TYPES[kind])
        if extra:
            raise DrawingEditError(f"a {kind} source does not take {', '.join(extra)}")
        entry: dict = {"type": kind, "point_mm": source.get("point_mm", op.get("point_mm"))}
        if kind == "custom":
            text = clean_text(source.get("text") or "", "the text").strip()
            if not text:
                raise DrawingEditError("text is required")
            entry["text"] = text
            entry["xml"] = _source_xml(kind, border, text)
        elif kind == "note_item":
            note = _note(doc, source.get("note_item_id"))
            elements = [n for n in _children(note.element, "Elements") if _local(n.tag) == "NoteElement"]
            index = whole_number(source.get("index"), "index", 1, len(elements))
            element = elements[index - 1]
            if "border" in op:
                raise DrawingEditError(
                    "a note item is drawn with its note element's border: edit_note_element sets it"
                )
            entry["xml"] = _source_xml(kind, border, note_id=_child_text(element, "Id") or "")
        else:
            column = None
            if kind == "component_parameter":
                name = str(source.get("parameter") or "").strip()
                if not name:
                    raise DrawingEditError("a component_parameter source needs its parameter")
            stored, row, place = _bom_row(doc, designator)
            if stored and row is None:
                raise DrawingEditError(
                    f"{designator} is in no row of the BOM the drawing's callouts read (the first BOM "
                    "table's): it would print [N/A]"
                )
            if not stored:
                notes.append(
                    f"the {kind} prints [N/A] until import_harness_changes: the drawing stores no BOM "
                    "rows for its first BOM table"
                )
                if kind == "bom_item":
                    notes.append(
                        "after it the tag stays empty unless the project's BOM document has line "
                        f"numbers: {_SET_LINE_NUMBERS}"
                    )
            if kind == "component_parameter":
                column = _parameter_column(doc, name)
            wanted = column or _LINE_NUMBER
            printed = "" if row is None else _printed_value(row, place, wanted)
            if row is not None and not printed:
                if wanted[0] == "Index":
                    raise DrawingEditError(
                        f"the BOM row of {designator} has no line number: the callout would print "
                        f"an empty tag. The BOM's line numbers are not set; {_SET_LINE_NUMBERS}"
                    )
                raise DrawingEditError(
                    f"{designator} has no value for {name} in its stored BOM row: the callout "
                    "would print nothing (after a library change, import_harness_changes stores it)"
                )
            if printed and kind == "bom_item":
                entry["bom_line"] = printed
            entry["xml"] = _source_xml(kind, border, column=column)
        out.append(entry)
    return out, notes


OPERATIONS: dict[str, Callable[[HarnessDrawing, dict], dict]] = {
    "edit_note_element": op_edit_note_element,
}
