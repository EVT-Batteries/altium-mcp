"""Sheets of a Draftsman drawing: add, remove and move them in the saved file.

What Altium 26.12 does (decompiled AddOrRemoveDocumentPageCommand,
MoveDocumentPageCommand, TemplateService; a sheet it added compared with the
file before it):

- A new sheet is one more <Page> and nothing else: no counter, parameter or
  style changes. Its id is the highest page or item id + 1, its items are
  copies of a sheet's template items under the ids after it.
- Altium takes the size from the sheet before the new one and the items from
  the drawing's last sheet; here both come from one sheet, so a drawing with
  several templates gets a sheet whose items fit its size.
- Printed sheet numbers (=SheetNumber, =SheetTotal) are worked out from the
  order of the pages when Altium draws: none is stored.
- The tables of a BOM or wiring list over several sheets store which part they
  print (CurrentPage), not a sheet number: they keep it wherever they stand.
- Callouts read their BOM rows as the drawing's first BOM table shows them,
  and notes are numbered through all sheets: both follow the order of the sheets.
- Moving a sheet to or from the first place, Altium exchanges the templates of
  the two sheets when they differ; here every sheet keeps its own.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from harness_drawing import (
    _VIEW_REFS,
    DrawingEditError,
    DrawingItem,
    HarnessDrawing,
    _append_to_list,
    _bool_option,
    _callout_sources,
    _callout_type,
    _canonical,
    _child_span,
    _child_text,
    _map_styles,
    _parse_fragment,
    _ref_re,
)
from harness_drawing_document import _COMPUTED, _put_section, _sources
from harness_drawing_fields import entries, set_member, whole_number
from harness_drawing_info import _parameters, bom_table_rows, section, sections

BOM, WIRING = "BillOfMaterialsView", "WiringListData"


def _only(op: dict, *keys: str) -> None:
    unknown = sorted(set(op) - {"op", *keys})
    if unknown:
        raise DrawingEditError(f"unknown option {', '.join(unknown)}; give {', '.join(keys)}")


def _same_path(a: str, b: str) -> bool:
    return bool(a and b) and str(Path(a)).lower() == str(Path(b)).lower()


def _items_of(doc: HarnessDrawing, page: int) -> list[DrawingItem]:
    return [i for i in doc.items() if i.page == page]


def _named(items: list[DrawingItem]) -> str:
    return ", ".join(f"{i.id} ({i.type}, page {i.page})" for i in items)


# --- what hangs on the order of the sheets ----------------------------------


def _split_tables(doc: HarnessDrawing) -> dict[tuple, list[tuple[int, DrawingItem]]]:
    """{table: [(part, item)] in sheet order} of the BOMs and wiring lists
    printed in parts."""
    out: dict[tuple, list[tuple[int, DrawingItem]]] = {}
    for item in doc.items():
        e = item.element
        if item.type not in (BOM, WIRING) or _child_text(e, "LimitPageHeight") != "true":
            continue
        group = _child_text(e, "PageGroupId") or "0"
        if item.type == BOM and group == "0":
            continue  # a table of its own
        key = (item.type, group if item.type == BOM else _child_text(e, "BoardSourceName"))
        part = _child_text(e, "CurrentPage") or "1"
        out.setdefault(key, []).append((int(part) if part.isdigit() else 1, item))
    return out


def _parts_out_of_order(doc: HarnessDrawing) -> dict[tuple, str]:
    out = {}
    for key, parts in _split_tables(doc).items():
        if [n for n, _ in parts] != sorted(n for n, _ in parts):
            out[key] = ", ".join(f"part {n} (item {i.id}, page {i.page})" for n, i in parts)
    return out


def _callout_bom(doc: HarnessDrawing) -> tuple[str, object]:
    """(id of the BOM table whose settings callouts read, "" without one; the
    rows it stands for)."""
    first = next((i for i in doc.items() if i.type == BOM), None)
    rows = bom_table_rows(doc.xml, first.element if first else None)
    return first.id if first else "", None if rows is None else [_canonical(r) for r in rows]


def _reads_bom(doc: HarnessDrawing) -> list[str]:
    return [
        i.id for i in doc.items() if i.type == "Callout"
        and any(_callout_type(s) in ("bom_item", "component_parameter") for s in _callout_sources(i.element))
    ]


def _bom_warning(doc: HarnessDrawing, was: tuple[str, object]) -> list[str]:
    now = _callout_bom(doc)
    callouts = _reads_bom(doc)
    if not callouts or now[0] == was[0] or now[1] == was[1]:
        return []
    table = f"BOM table {now[0]}, the first one now" if now[0] else "the project's base BOM"
    return [
        f"callouts {', '.join(callouts)} now read the BOM rows of {table} (before: table {was[0]}), "
        "which differ: check what they print"
    ]


# --- add --------------------------------------------------------------------


def _copy_items(doc: HarnessDrawing, items: list[tuple[DrawingItem, str]], first_id: int) -> str:
    """The template items' XML under consecutive new ids; links among them follow."""
    for item, _ in items:
        if item.type in ("Note", "Callout"):
            raise DrawingEditError(
                f"the sheet template holds a {item.type} (item {item.id}), whose links cannot be "
                "copied: add the sheet in Altium"
            )
    ids = {item.id: str(first_id + n) for n, (item, _) in enumerate(items)}
    links = _ref_re(_VIEW_REFS)
    out = []
    for item, text in items:
        text = text.replace(f"<Id>{item.id}</Id>", f"<Id>{ids[item.id]}</Id>", 1)
        out.append(links.sub(lambda m: m.group(1) + ids.get(m.group(2), m.group(2)), text))
    return "".join(out)


def _add_parameters(doc: HarnessDrawing, template: HarnessDrawing) -> list[str]:
    """The template's document parameters the drawing does not have, as Altium
    adds them with a template (none is overwritten)."""
    ours, theirs = sections(doc.xml), sections(template.xml)
    known = {*_parameters(section(doc.xml, ours, "Parameters")), *_sources(doc.xml), *_COMPUTED, "Revision"}
    span, own = theirs.get("Parameters"), ours.get("Parameters")
    added, names = [], []
    for fragment in entries(template.xml[span[0] : span[1]] if span else None, "DrawingDocumentParameterData"):
        name = _child_text(_parse_fragment(fragment), "Name") or ""
        if name and name not in known:
            names.append(name)
            added.append(fragment)
    if added:
        present = entries(doc.xml[own[0] : own[1]] if own else None, "DrawingDocumentParameterData")
        _put_section(doc, "Parameters", f"<Parameters>{''.join(present + added)}</Parameters>")
    return names


def _from_template_file(doc: HarnessDrawing, path: str) -> tuple[str, list[tuple[DrawingItem, str]], list[str]]:
    """(page XML, its items, added parameters) from a sheet template file no
    sheet of the drawing uses yet. Its styles and parameters are added to doc."""
    if not Path(path).is_file():
        raise DrawingEditError(f"template file not found: {path!r}")
    full = str(Path(path).resolve())
    try:
        template = HarnessDrawing(Path(full))
        page = template.pages()[0]
    except (ValueError, IndexError, OSError) as e:
        raise DrawingEditError(f"{path} is not a readable sheet template: {e}") from None
    items = [i for i in template.items() if i.page == 1]
    fragment = template.xml[page["start"] : page["end"]]
    fragment = set_member(fragment, "SheetSizingMode", "FromTemplate")
    fragment = set_member(fragment, "TemplateFileName", full)
    if not items:
        return fragment, [], _add_parameters(doc, template)
    mark = "\x00"  # between the items: no XML holds it
    text, additions, _ = _map_styles(
        doc, template, items[0], mark.join(template.xml[i.start : i.end] for i in items)
    )
    for list_tag, style in additions:
        _append_to_list(doc, list_tag, style)
    texts = [set_member(t, "OriginatedFromTemplate", True) for t in text.split(mark)]
    return fragment, list(zip(items, texts, strict=True)), _add_parameters(doc, template)


def op_add_sheet(doc: HarnessDrawing, op: dict) -> dict:
    """One more sheet after a sheet (default the last), without own items."""
    _only(op, "after", "template", "from_page")
    pages = doc.pages()
    count = len(pages)
    if not count:
        raise DrawingEditError("the drawing has no sheet to add one to")
    after = whole_number(op.get("after", count), "after", 1, count)
    template = str(op.get("template") or "").strip()
    if "template" in op and not template:
        raise DrawingEditError("template is the path of a sheet template file")
    if template and "from_page" in op:
        raise DrawingEditError("give template or from_page, not both")
    model: dict | None
    if template:
        same = [p for p in pages if _same_path(p["template"], template)]
        model = same[-1] if same else None
    else:
        model = pages[whole_number(op.get("from_page", after), "from_page", 1, count) - 1]
    out: dict = {"page": after + 1}
    names: list[str] = []
    before = doc.xml, doc.changed
    try:
        if model is not None:
            fragment = doc.xml[model["start"] : model["end"]]
            items = [
                (i, doc.xml[i.start : i.end]) for i in _items_of(doc, model["index"]) if i.from_template
            ]
            out["like_page"] = model["index"]
        else:
            fragment, items, names = _from_template_file(doc, template)
        new_id = max([int(i.id) for i in doc.items()] + [int(p["id"]) for p in pages]) + 1
        fragment = set_member(fragment, "Id", new_id)
        span = _child_span(fragment, 0, len(fragment), "Items")
        copied = f"<Items>{_copy_items(doc, items, new_id + 1)}</Items>" if items else "<Items/>"
        if span is None:
            raise DrawingEditError(f"page {out.get('like_page', 1)} has no Items list")
        fragment = fragment[: span[0]] + copied + fragment[span[1] :]
        at = doc.pages()[after - 1]["end"]
        doc._replace(at, at, fragment)
    except DrawingEditError:
        doc.xml, doc.changed = before
        raise
    page = doc.pages()[after]
    out |= {
        "page_id": page["id"], "template": page["template"],
        "template_items": len(items), "pages": count + 1,
    }
    if names:
        out["added_parameters"] = names
    return out


# --- remove -----------------------------------------------------------------


def _pointing_at(doc: HarnessDrawing, page: int) -> list[tuple[DrawingItem, list[str]]]:
    """Items of other sheets that name an item of this one, and those items."""
    items = doc.items()
    here = {i.id for i in items if i.page == page}
    notes = {ref: n["item_id"] for ref, n in doc.note_elements().items() if n["item_id"] in here}
    links = _ref_re(_VIEW_REFS)
    out = []
    for item in items:
        if item.page == page:
            continue
        found = {m.group(2) for m in links.finditer(doc.xml[item.start : item.end])} & here
        if item.type == "Callout":
            refs = {_child_text(s, "NoteElementId") or "" for s in _callout_sources(item.element)
                    if _callout_type(s) == "note_item"}
            found |= {notes[r] for r in refs if r in notes}
        if found:
            out.append((item, sorted(found, key=int)))
    return out


def op_remove_sheet(doc: HarnessDrawing, op: dict) -> dict:
    """Remove a sheet; its own items only with delete_items."""
    _only(op, "page", "delete_items")
    pages = doc.pages()
    page = whole_number(op.get("page"), "page", 1, len(pages))
    delete = _bool_option(op, "delete_items")
    if len(pages) == 1:
        raise DrawingEditError("it is the drawing's only sheet: Altium keeps at least one")
    own = [i for i in _items_of(doc, page) if not i.from_template]
    if own and not delete:
        raise DrawingEditError(
            f"page {page} holds {_named(own)}: move them (copy_item to another page, delete_item) or "
            "pass delete_items: true to remove them with it"
        )
    pointing = _pointing_at(doc, page)
    if pointing:
        raise DrawingEditError(
            "items on other sheets point at items of this one: "
            + "; ".join(f"{_named([i])} at {', '.join(ids)}" for i, ids in pointing)
            + ". Delete or re-point them first"
        )
    warnings = []
    for parts in _split_tables(doc).values():
        lost = [n for n, i in parts if i.page == page]
        left = [i.id for _, i in parts if i.page != page]
        if lost and left:
            warnings.append(
                f"part {', '.join(map(str, lost))} of a table over several sheets goes with it: its rows "
                f"are printed nowhere now (remaining parts: items {', '.join(left)})"
            )
    was = _callout_bom(doc)
    doc._replace(pages[page - 1]["start"], pages[page - 1]["end"], "")
    warnings += _bom_warning(doc, was)
    out: dict = {"page": page, "page_id": pages[page - 1]["id"], "pages": len(pages) - 1}
    if own:
        out["removed_items"] = [{"id": i.id, "type": i.type} for i in own]
    if warnings:
        out["warnings"] = warnings
    return out


# --- move -------------------------------------------------------------------


def op_move_sheet(doc: HarnessDrawing, op: dict) -> dict:
    """Move a sheet to another place; the others close up."""
    _only(op, "page", "to")
    pages = doc.pages()
    page = whole_number(op.get("page"), "page", 1, len(pages))
    to = whole_number(op.get("to"), "to", 1, len(pages))
    if page == to:
        raise DrawingEditError(f"the sheet is already page {to}")
    was_bom, was_parts = _callout_bom(doc), _parts_out_of_order(doc)
    order = [p["index"] for p in pages]
    order.insert(to - 1, order.pop(page - 1))
    texts = [doc.xml[p["start"] : p["end"]] for p in pages]
    doc._replace(pages[0]["start"], pages[-1]["end"], "".join(texts[n - 1] for n in order))
    out: dict = {"page": page, "to": to, "order": order}
    warnings = [
        f"the parts of a table over several sheets are out of order now: {parts}"
        for key, parts in _parts_out_of_order(doc).items() if key not in was_parts
    ]
    warnings += _bom_warning(doc, was_bom)
    if warnings:
        out["warnings"] = warnings
    templates = {pages[n - 1]["template"].lower() for n in (page, to)}
    if 1 in (page, to) and len(templates) > 1:
        out["notes"] = [
            "every sheet keeps its own template; Altium's own move exchanges them when the first sheet "
            "is involved (for templates with a first-sheet title block)"
        ]
    return out


OPERATIONS: dict[str, Callable[[HarnessDrawing, dict], dict]] = {
    "add_sheet": op_add_sheet,
    "remove_sheet": op_remove_sheet,
    "move_sheet": op_move_sheet,
}
