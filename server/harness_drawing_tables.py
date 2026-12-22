"""Options and single columns of a placed Draftsman table (connection table,
wiring list, BOM table), changed in the saved file.

What Altium 26.12 does with them (decompiled Altium.Designer.PcbDrawing):

- A connection table and a wiring list store no rows. Altium works them out
  each time it draws, from the wires and pins the last Import Changes stored,
  so changed options and columns need no import.
- A BOM table prints a stored set of rows (BomData2), looked up by view mode,
  not-fitted setting and variant. With a combination that has no stored set
  the table is empty until Import Changes.
- A stored column of a connection table or wiring list is matched to
  Altium's own list by type and Name. One that does not match ends the
  reading there, and one missing from the file comes back with Altium's
  default: so Name is never changed (the header is Caption) and a column is
  hidden, not deleted.
- In a harness drawing a BOM table always lists the project's BOM: the stored
  data source is not used.
- The BOM tables of one page group (PageGroupId above 0) share their columns
  and page height; only the page differs.
- MaxPageHeight is page units in a wiring list, whole mm in a BOM table.
"""

from __future__ import annotations

from collections.abc import Callable

from harness_drawing import (
    _BOM_COLUMNS,
    DrawingEditError,
    DrawingItem,
    HarnessDrawing,
    _bool_option,
    _child_text,
    _children,
    _escape,
    _float,
    _fmt,
    _local,
    _mm,
    _parse_fragment,
    _units,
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
from harness_drawing_info import (
    COLUMN_TYPES,
    DISPLAY_MODES,
    NOT_FITTED,
    UNITS,
    bom_rows_stored,
    section,
    sections,
    table_settings,
)

CONNECTION, WIRING, BOM = "ConnectionTableData", "WiringListData", "BillOfMaterialsView"
TABLES = {CONNECTION: "connection table", WIRING: "wiring list", BOM: "BOM table"}
VIEW_MODES = ("base", "flat", "consolidated")
_PAGE = ("limit_page_height", "max_page_height_mm", "current_page", "show_empty_lines")
OPTIONS = {
    CONNECTION: ("display_mode", "units", "precision"),
    WIRING: ("units", "precision", *_PAGE),
    BOM: ("units", "precision", *_PAGE, "page_group_id", "view_mode", "not_fitted"),
}
_ONLY = {
    "display_mode": "only a connection table has it",
    "page_group_id": "only a BOM table has it",
    "view_mode": "only a BOM table has it",
    "not_fitted": "only a BOM table has it",
    "data_source": "in a harness drawing Altium always lists the project's BOM, "
    "whatever source a BOM table stores",
    **{key: "Altium stores no page height for a connection table" for key in _PAGE},
}
MAX_PRECISION = 5
# the unit names files had before UnitsV2; the others were written as Metric
_OLD_UNITS = {"mil": "Imperial", "in": "Inches"}
# members the BOM tables of a page group share (BillOfMaterialsView)
GROUP_MEMBERS = (
    "EvenRowColor", "IsShowTitle", "IsTableHeaderBottom", "LabelFontStyleId",
    "LimitPageHeight", "LineStyleId", "MaxPageHeight", "NonEvenRowColor",
    "ShowEmptyLines", "ShowedColumns", "TextColor", "Title", "UseDocumentFont",
)
_GROUP_OPTIONS = ("limit_page_height", "max_page_height_mm", "show_empty_lines")
_STALE_BOX = (
    "the stored box keeps its old size until Altium draws and saves the drawing: "
    "check overlaps after that"
)

ALIGNMENTS = ("left", "center", "right")
COLUMN_KEYS = ("name", "visible", "caption", "width_mm", "align", "sort", "allow_unknown")
# built-in columns whose Name is not their type's
_COLUMN_NAMES = {
    CONNECTION: {"WireDesignator": "Designator", "WireColor": "Color",
                 "WireLength": "Length", "WireColorName": "ColorName"},
    WIRING: {},
}
# BomExtensions.GetDefaultName, for the column types whose name differs
_BOM_NAMES = {
    "Index": "Line #", "Pattern": "Footprint", "SourceDesignator": "Source Designator",
    "FootprintDescription": "Footprint Description", "ComponentKind": "Component Kind",
    "IsBga": "Is BGA", "GroupNum": "Group Number", "Pins": "Pins Count",
    "FpgaDisplayMode": "FPGA Display Mode", "SourceUniqueId": "Source Unique Id",
    "SourceHierarchicalPath": "Source Hierarchical Path",
    "SourceComponentLibrary": "Source Component Library",
    "SourceFootprintLibrary": "Source Footprint Library",
    "SourceLibReference": "Library Ref", "DefaultPcb3DModel": "Default PCB 3D Model",
    "ItemGuid": "Item GUID", "VaultGuid": "Vault GUID", "RevisionGuid": "Revision GUID",
    "DesignItemId": "Design Item Id", "IsConfigurableFootprint": "Is Configurable Footprint",
    "FootprintConfiguration": "Footprint Configuration", "LocationX": "Location X",
    "LocationY": "Location Y",
}
BOM_COLUMN_NAMES = {
    t: _BOM_NAMES.get(t, t) for t in _BOM_COLUMNS if t not in ("Parameters", "Variation")
}
_NUMBER_COLUMNS = ("Line #", "Quantity", "Pins Count")
_BOM_WIDTH = 132.28346456692913  # Altium's width of a new BOM column (35 mm)


# --- the tables an operation names --------------------------------------------


def _targets(doc: HarnessDrawing, op: dict) -> tuple[list[DrawingItem], list[DrawingItem]]:
    """(tables the operation names, every table of the drawing's own)."""
    if ("item_id" in op) == ("item_ids" in op):
        raise DrawingEditError("give item_id or item_ids")
    wanted = op["item_ids"] if "item_ids" in op else [op["item_id"]]
    if not isinstance(wanted, (list, tuple)) or not wanted:
        raise DrawingEditError("item_ids is a list of table ids")
    ids = list(dict.fromkeys(str(i) for i in wanted))
    items = doc.items()
    found = {i.id: i for i in items}
    for i in ids:
        if i not in found:
            raise DrawingEditError(f"no item with id {i}")
        if found[i].from_template:
            raise DrawingEditError(f"item {i} comes from the sheet template")
        if found[i].type not in TABLES:
            raise DrawingEditError(f"item {i} is a {found[i].type}, not a table")
    tables = [i for i in items if i.type in TABLES and not i.from_template]
    return [i for i in tables if i.id in ids], tables


def _group(e) -> str:
    return _child_text(e, "PageGroupId") or "0"


def _page_mates(targets: list[DrawingItem], tables: list[DrawingItem]) -> list[DrawingItem]:
    """The BOM tables that share a page group with a target, targets left out."""
    groups = {_group(t.element) for t in targets if t.type == BOM} - {"0"}
    ids = {t.id for t in targets}
    return [t for t in tables if t.type == BOM and _group(t.element) in groups and t.id not in ids]


def _replace_items(doc: HarnessDrawing, items: list[DrawingItem], new: dict[str, str]) -> None:
    """Put the changed items back, from the end so that no span moves."""
    for item in sorted(items, key=lambda i: -i.start):
        if new[item.id] != doc.xml[item.start : item.end]:
            doc._replace(item.start, item.end, new[item.id])


# --- options --------------------------------------------------------------------


def _wanted_options(op: dict) -> dict:
    """The options of the operation, their values checked."""
    out: dict = {}
    known = sorted({k for keys in OPTIONS.values() for k in keys})
    given = [k for k in op if k not in ("op", "item_id", "item_ids")]
    if not given:
        raise DrawingEditError(f"give at least one option: {', '.join(known)}")
    names = {"display_mode": DISPLAY_MODES, "units": (*UNITS, "document"),
             "view_mode": VIEW_MODES, "not_fitted": NOT_FITTED}
    for key in given:
        value = op[key]
        if key not in known and key != "data_source":
            raise DrawingEditError(f"unknown option {key}")
        if value is None:
            raise DrawingEditError(f"{key} has no value")
        if key in names:
            out[key] = choice(value, key, names[key])
        elif key == "precision":
            document = str(value).strip().lower() == "document"
            out[key] = "document" if document else whole_number(value, key, 0, MAX_PRECISION)
        elif key == "max_page_height_mm":
            height = None if isinstance(value, bool) else _float(str(value))
            if height is None or not 1 <= height < 100000:
                raise DrawingEditError(f"max_page_height_mm is a height in mm, 1 or more: {value!r}")
            out[key] = height
        elif key in ("limit_page_height", "show_empty_lines"):
            out[key] = _bool_option(op, key)
        elif key == "data_source":
            out[key] = value
        else:
            out[key] = whole_number(value, key, 1 if key == "current_page" else 0)
    return out


def _check_options(item: DrawingItem, wanted: dict) -> None:
    """Refuse what this table does not have, or would not act on."""
    for key in wanted:
        if key not in OPTIONS[item.type]:
            raise DrawingEditError(
                f"item {item.id} is a {TABLES[item.type]}: no option {key} ({_ONLY[key]})"
            )
    now = table_settings(item.element, item.type)
    limited = wanted.get("limit_page_height", now.get("limit_page_height"))
    idle = [k for k in _PAGE[1:] if wanted.get(k)]
    if idle and not limited:
        raise DrawingEditError(
            f"item {item.id}: {', '.join(idle)} acts only with limit_page_height true"
        )
    if wanted.get("limit_page_height"):
        if not wanted.get("max_page_height_mm", now.get("max_page_height_mm")):
            raise DrawingEditError(f"item {item.id} has no page height: give max_page_height_mm")
    if item.type == BOM and wanted.get("view_mode", now["view_mode"]) == "consolidated":
        if wanted.get("not_fitted", now["not_fitted"]) != "fitted":
            raise DrawingEditError(
                f"item {item.id}: a consolidated BOM lists fitted parts only (not_fitted: fitted)"
            )


def _set_option(fragment: str, item_type: str, key: str, value) -> str:
    bom = item_type == BOM
    if key == "display_mode":
        return set_member(fragment, "DisplayMode", DISPLAY_MODES.index(value))
    if key == "units":
        if value != "document":
            number = UNITS.index(value)
            if bom:
                fragment = set_member(fragment, "Units", _OLD_UNITS.get(value, "Metric"))
                fragment = set_member(fragment, "UnitsV2", number)
            else:
                fragment = set_member(fragment, "Units", number)
        return set_member(fragment, "UseDocumentUnits", value == "document")
    if key == "precision":
        return set_member(fragment, "ValuePrecision", -1 if value == "document" else value)
    if key == "max_page_height_mm":
        return set_member(fragment, "MaxPageHeight", round(value) if bom else _fmt(_units(value)))
    if key == "view_mode":
        return set_member(fragment, "ViewMode", value.capitalize())
    if key == "not_fitted":
        number = NOT_FITTED.index(value)
        fragment = set_member(fragment, "ShowNotFitted", number != 0)
        return set_member(fragment, "ShowNotFittedV2", number)
    tag = {"limit_page_height": "LimitPageHeight", "current_page": "CurrentPage",
           "show_empty_lines": "ShowEmptyLines", "page_group_id": "PageGroupId"}[key]
    return set_member(fragment, tag, value)


def _stored_as_asked(item: DrawingItem, fragment: str, wanted: dict) -> None:
    now = table_settings(_parse_fragment(fragment), item.type)
    for key, value in wanted.items():
        same = now[key] == value
        if key == "max_page_height_mm":
            same = abs(now[key] - value) <= (0.5 if item.type == BOM else 0.001)
        if not same:
            raise DrawingEditError(
                f"item {item.id}: {key} reads back as {now[key]!r}, not {value!r}"
            )


def _option_changes(item: DrawingItem, fragment: str) -> list[dict]:
    was = table_settings(item.element, item.type)
    now = table_settings(_parse_fragment(fragment), item.type)
    return [
        {"item_id": item.id, "option": k, "was": was.get(k), "now": now.get(k)}
        for k in OPTIONS[item.type]
        if was.get(k) != now.get(k)
    ]


def _check_groups(doc: HarnessDrawing, tables: list[DrawingItem], new: dict[str, str]) -> None:
    """The tables of a joined page group must agree on what they share."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for t in tables:
        if t.type == BOM:
            fragment = new.get(t.id) or doc.xml[t.start : t.end]
            groups.setdefault(_group(_parse_fragment(fragment)), []).append((t.id, fragment))
    for group, listed in groups.items():
        if group == "0" or not any(i in new for i, _ in listed):
            continue
        (first, model), *others = listed
        for other, fragment in others:
            differ = [m for m in GROUP_MEMBERS if member(model, m) != member(fragment, m)]
            if differ:
                raise DrawingEditError(
                    f"tables {first} and {other} of page group {group} differ in "
                    f"{', '.join(differ)}: the pages of one BOM share these, make them equal first"
                )


def op_set_table_options(doc: HarnessDrawing, op: dict) -> dict:
    """Options of placed tables: OPTIONS lists what each kind has."""
    targets, tables = _targets(doc, op)
    wanted = _wanted_options(op)
    for item in targets:
        _check_options(item, wanted)
    joins = "page_group_id" in wanted
    shared = {k: v for k, v in wanted.items() if k in _GROUP_OPTIONS}
    mates = _page_mates(targets, tables) if shared and not joins else []
    new: dict[str, str] = {}
    for item, options in [(t, wanted) for t in targets] + [(m, shared) for m in mates]:
        fragment = doc.xml[item.start : item.end]
        for key, value in options.items():
            fragment = _set_option(fragment, item.type, key, value)
        # Altium reads the page keys of a BOM table only when its page is not 0
        if item.type == BOM and "current_page" not in options and {*_PAGE, "page_group_id"} & set(options):
            if (_child_text(item.element, "CurrentPage") or "0") == "0":
                fragment = set_member(fragment, "CurrentPage", 1)
        _stored_as_asked(item, fragment, options)
        new[item.id] = fragment
    if joins:
        _check_groups(doc, tables, new)
    touched = [t for t in tables if t.id in new]
    changes = [c for t in touched for c in _option_changes(t, new[t.id])]
    out: dict = {"item_ids": [t.id for t in touched], "changes": changes}
    if mates:
        out["same_page_group"] = [m.id for m in mates]
    notes = []
    empty = [
        t.id for t in touched
        if t.type == BOM
        and any(c["item_id"] == t.id and c["option"] in ("view_mode", "not_fitted") for c in changes)
        and bom_rows_stored(doc.xml, _parse_fragment(new[t.id])) is False
    ]
    if empty:
        out["needs_import"] = True
        notes.append(
            f"BOM table {', '.join(empty)} prints no row until import_harness_changes: the "
            "drawing stores none for this view mode, not-fitted setting and variant"
        )
    if wanted.get("current_page", 1) > 1:
        notes.append(
            "past the table's last page a wiring list shows its last page and a BOM table only its header"
        )
    if any(c["option"] not in ("units", "precision", "page_group_id") for c in changes):
        notes.append(_STALE_BOX)
    if notes:
        out["notes"] = notes
    _replace_items(doc, touched, new)
    return out


# --- columns ---------------------------------------------------------------------


def _wanted_columns(op: dict) -> list[dict]:
    columns = op.get("columns")
    if columns is None and op.get("order") is None:
        raise DrawingEditError("give columns and / or order")
    if columns is not None and (not isinstance(columns, list) or not columns):
        raise DrawingEditError("columns is a list of {name, ...}")
    out: list[dict] = []
    for c in columns or []:
        name = str(c.get("name") or "").strip() if isinstance(c, dict) else ""
        if not name:
            raise DrawingEditError(f"a column needs its name: {c!r}")
        unknown = sorted(set(c) - set(COLUMN_KEYS))
        if unknown:
            raise DrawingEditError(f"column {name}: unknown {', '.join(unknown)}")
        empty = sorted(k for k in c if c[k] is None)
        if empty:
            raise DrawingEditError(f"column {name}: {', '.join(empty)} has no value")
        column: dict = {
            "name": clean_text(name, "the column name"),
            "visible": _bool_option(c, "visible") is not False,
            "allow_unknown": _bool_option(c, "allow_unknown") is True,
        }
        if "caption" in c:
            column["caption"] = clean_text(c["caption"], f"the caption of {name}")
        if "width_mm" in c:
            width = None if isinstance(c["width_mm"], bool) else _float(str(c["width_mm"]))
            if width is None or not 0 <= width < 10000:
                raise DrawingEditError(
                    f"column {name}: width_mm is a width, 0 for automatic: {c['width_mm']!r}"
                )
            column["width_mm"] = width
        if "align" in c:
            column["align"] = choice(c["align"], f"align of {name}", ALIGNMENTS)
        if "sort" in c:
            column["sort"] = whole_number(c["sort"], f"sort of {name}", -99, 99)
        if name.lower() in {x["name"].lower() for x in out}:
            raise DrawingEditError(f"column {name} is given twice")
        out.append(column)
    return out


def _stored_column(entry: str, item_type: str) -> dict:
    """What a stored column says, in the words of the operation."""
    e = _parse_fragment(entry)
    out: dict = {
        "name": _child_text(e, "Name") or "",
        "width_mm": _mm(_float(_child_text(e, "Width")) or 0.0),
    }
    if item_type == BOM:  # it lists the shown columns, in display order
        out["visible"] = True
        out["align"] = (_child_text(e, "Align") or "").lower()
        out["sort"] = {"true": 1, "false": -1}.get(_child_text(e, "Order") or "", 0)
        return out
    names = COLUMN_TYPES[item_type]
    number = int(_child_text(e, "ColumnType") or 0)
    align = int(_child_text(e, "HorizontalAlignment") or 0)
    out["type"] = names[number] if 0 <= number < len(names) else str(number)
    out["align"] = ALIGNMENTS[align] if 0 <= align < len(ALIGNMENTS) else str(align)
    out["caption"] = _child_text(e, "Caption") or ""
    out["visible"] = _child_text(e, "Visible") != "false"
    out["sort"] = int(_child_text(e, "SortIndex") or 0)
    out["order"] = int(_child_text(e, "Order") or 0)
    return out


def _column_entries(fragment: str, item_type: str) -> list[str]:
    if item_type == BOM:
        return entries(member(fragment, "ShowedColumns"), "BomColumnInfo")
    listed = member(fragment, "Columns")
    return entries(member(listed, "Items") if listed else None, "DataTableColumnData")


def _find(columns: list[dict], name: str) -> int | None:
    """Index of the column called name: its Name, else the type of one of
    Altium's own columns (every wire parameter has the type Parameter)."""

    def own(i: int) -> bool:
        return columns[i].get("type") != "Parameter"

    low = name.lower()
    hits = [i for i, c in enumerate(columns) if c.get("name", "").lower() == low]
    if not hits:
        hits = [i for i, c in enumerate(columns) if own(i) and c.get("type", "").lower() == low]
    # a wire parameter may be called like one of Altium's columns, or like
    # another parameter but for its case
    for better in (own, lambda i: columns[i].get("name") == name):
        if len(hits) > 1:
            hits = [i for i in hits if better(i)] or hits
    if len(hits) > 1:
        raise DrawingEditError(f"{name!r} matches {len(hits)} columns")
    return hits[0] if hits else None


def _ordered(item: DrawingItem, shown: list[dict], order: object) -> list[int]:
    """Indexes into shown, in the order asked: every shown column, once."""
    if not isinstance(order, list):
        raise DrawingEditError("order is the list of the shown columns' names")
    out: list[int] = []
    for name in order:
        i = _find(shown, str(name))
        if i is None:
            raise DrawingEditError(f"item {item.id}: order names {name!r}, which is not shown")
        if i in out:
            raise DrawingEditError(f"item {item.id}: order names {name!r} twice")
        out.append(i)
    missing = [c["name"] for i, c in enumerate(shown) if i not in out]
    if missing:
        raise DrawingEditError(f"item {item.id}: order leaves out the shown {', '.join(missing)}")
    return out


def _wire_parameters(xml: str) -> list[str]:
    """Parameter names of the wires the drawing stores: each can be a column."""
    listing = section(xml, sections(xml), "WiringListInformationData")
    if listing is None:
        return []
    names = (
        _child_text(p, "Name")
        for wire in _children(listing, "Wires")
        for p in _children(wire, "Parameters")
    )
    return list(dict.fromkeys(n for n in names if n))


def _new_wire_column(doc: HarnessDrawing, item: DrawingItem, name: str, order: int) -> str:
    """A column the file does not list: one of Altium's, or a wire parameter."""
    names = _built_in_names(item.type)
    kind = next((t for t, n in names.items() if name.lower() in (t.lower(), n.lower())), None)
    if kind is not None:
        name = names[kind]
    else:
        parameters = _wire_parameters(doc.xml)
        stored = next((p for p in parameters if p.lower() == name.lower()), None)
        if stored is None:
            raise DrawingEditError(
                f"item {item.id}: no column {name!r}. A {TABLES[item.type]} has "
                f"{', '.join(names.values())}; parameters of the stored wires: "
                f"{', '.join(parameters) or 'none'}"
            )
        kind, name = "Parameter", stored
    return (
        f"<DataTableColumnData><Caption>{_escape(name)}</Caption>"
        f"<ColumnType>{COLUMN_TYPES[item.type].index(kind)}</ColumnType>"
        f"<HorizontalAlignment>1</HorizontalAlignment><Name>{_escape(name)}</Name>"
        f"<Order>{order}</Order><SortIndex>0</SortIndex><Visible>true</Visible>"
        "<Width>0</Width></DataTableColumnData>"
    )


def _built_in_names(item_type: str) -> dict[str, str]:
    """{type: Name} of the columns Altium lists itself."""
    renamed = _COLUMN_NAMES[item_type]
    return {t: renamed.get(t, t) for t in COLUMN_TYPES[item_type] if t != "Parameter"}


def _wire_columns(doc: HarnessDrawing, item: DrawingItem, wanted: list[dict], order) -> str:
    """A connection table's or wiring list's XML with changed columns."""
    fragment = doc.xml[item.start : item.end]
    found = _column_entries(fragment, item.type)
    if not found:
        raise DrawingEditError(
            f"item {item.id} stores no columns (Altium shows its default ones): copy them "
            "from another table with copy_table_format"
        )
    names = _built_in_names(item.type)
    columns = [_stored_column(e, item.type) for e in found]
    for c in columns:
        if c["type"] != "Parameter" and names.get(c["type"], "").lower() != c["name"].lower():
            raise DrawingEditError(
                f"item {item.id} has a column {c['name']!r} this Altium does not know: it ignores "
                "the columns after it; open and save the drawing in Altium first"
            )
    for want in wanted:
        i = _find(columns, want["name"])
        if i is None:
            i = len(found)
            found.append(_new_wire_column(doc, item, want["name"], max(c["order"] for c in columns) + 1))
            columns.append({})
        entry = set_member(found[i], "Visible", want["visible"])
        if "caption" in want:
            entry = set_member(entry, "Caption", want["caption"])
        if "width_mm" in want:
            entry = set_member(entry, "Width", _fmt(_units(want["width_mm"])))
        if "align" in want:
            entry = set_member(entry, "HorizontalAlignment", ALIGNMENTS.index(want["align"]))
        if "sort" in want:
            entry = set_member(entry, "SortIndex", want["sort"])
        found[i], columns[i] = entry, _stored_column(entry, item.type)
    shown = [i for i, c in enumerate(columns) if c["visible"]]
    if not shown:
        raise DrawingEditError(f"item {item.id}: the last shown column cannot be hidden")
    ranks = [abs(columns[i]["sort"]) for i in shown if columns[i]["sort"]]
    if any("sort" in w for w in wanted) and len(set(ranks)) != len(ranks):
        raise DrawingEditError(f"item {item.id}: two shown columns have the same sort priority")
    if order is not None:
        numbers = [c["order"] for c in columns]
        if len(set(numbers)) != len(numbers):  # doubled: number all of them anew
            by_order = sorted(range(len(columns)), key=lambda i: (numbers[i], i))
            numbers = [by_order.index(i) for i in range(len(columns))]
        slots = sorted(numbers[i] for i in shown)
        for slot, at in zip(slots, _ordered(item, [columns[i] for i in shown], order), strict=True):
            numbers[shown[at]] = slot
        found = [
            e if columns[i]["order"] == numbers[i] else set_member(e, "Order", numbers[i])
            for i, e in enumerate(found)
        ]
    listed = member(fragment, "Columns") or "<Columns/>"
    listed = put_member(listed, "Items", f"<Items>{''.join(found)}</Items>")
    return put_member(fragment, "Columns", listed)


def bom_data_columns(xml: str) -> dict[str, tuple[str, str, str, str]] | None:
    """The columns the stored BOM rows have a value for: {name: (type, its
    number, data type, parameter)}. None without rows."""
    bom = section(xml, sections(xml), "BillOfMaterialsInformation")
    if bom is None:
        return None
    rows = [row for data in _children(bom, "BomData2") for row in _children(data, "Rows")]
    out: dict[str, tuple[str, str, str, str]] = {}
    for row in rows:
        for pair in _children(row, "NamedParameters", "DisplayValues"):
            column = next((c for c in pair if _local(c.tag) == "m_Item1"), None)
            if column is None:
                continue
            kind = _child_text(column, "BomColumnType") or ""
            parameter = _child_text(column, "SchematicParameter") or ""
            name = parameter or BOM_COLUMN_NAMES.get(kind)
            if name:
                number = _child_text(column, "BomColumnTypeV2") or str(_BOM_COLUMNS.index(kind))
                out[name] = (kind, number, _child_text(column, "DataType") or "0", parameter)
    return out if rows else None


def _bom_columns(doc: HarnessDrawing, item: DrawingItem, wanted: list[dict], order, known: list[str]) -> str:
    """A BOM table's XML with changed columns: it lists the shown ones only."""
    fragment = doc.xml[item.start : item.end]
    found = _column_entries(fragment, BOM)
    columns = [_stored_column(e, BOM) for e in found]
    for want in wanted:
        i = _find(columns, want["name"])
        if not want["visible"]:
            if i is None:
                raise DrawingEditError(f"item {item.id}: column {want['name']} is not shown")
            del found[i], columns[i]
            continue
        if i is None:
            i = len(found)
            name = next((n for n in known if n.lower() == want["name"].lower()), want["name"])
            found.append(_new_bom_column(name))
            columns.append({})
        entry = found[i]
        if "width_mm" in want:
            entry = set_member(entry, "Width", _fmt(_units(want["width_mm"])))
        if "align" in want:
            entry = set_member(entry, "Align", want["align"].capitalize())
        if "sort" in want:
            value = {1: "<Order>true</Order>", -1: "<Order>false</Order>"}
            entry = put_member(entry, "Order", value.get(want["sort"], '<Order i:nil="true"/>'))
        found[i], columns[i] = entry, _stored_column(entry, BOM)
    if not found:
        raise DrawingEditError(f"item {item.id}: the last shown column cannot be removed")
    if order is not None:
        found = [found[i] for i in _ordered(item, columns, order)]
    found = [
        e if member(e, "Id") == f"<Id>{i}</Id>" else set_member(e, "Id", i)
        for i, e in enumerate(found)
    ]
    return put_member(fragment, "ShowedColumns", f"<ShowedColumns>{''.join(found)}</ShowedColumns>")


def _new_bom_column(name: str) -> str:
    text = _escape(name)
    return (
        f"<BomColumnInfo><Align>Center</Align><DataType>{2 if name in _NUMBER_COLUMNS else 0}"
        f'</DataType><Id>-1</Id><Name>{text}</Name><Order i:nil="true"/>'
        f"<SourcePattern>{{{text}}}</SourcePattern><Width>{_fmt(_BOM_WIDTH)}</Width></BomColumnInfo>"
    )


def _check_bom_columns(doc: HarnessDrawing, touched: list[DrawingItem], wanted: list[dict]) -> tuple[list[str], list[str]]:
    """(the column names Altium can fill, notes); refuses what it cannot do."""
    stored = bom_data_columns(doc.xml)
    known = [*BOM_COLUMN_NAMES.values(), *(stored or [])]
    have = {n.lower() for n in known}
    for t in touched:
        have |= {(_child_text(c, "Name") or "").lower() for c in _children(t.element, "ShowedColumns")}
    notes = []
    for w in wanted:
        if "caption" in w:
            raise DrawingEditError(
                f"column {w['name']}: a BOM table takes its headers from the project's BOM "
                "document (the column's alias), not from the drawing"
            )
        if abs(w.get("sort", 0)) > 1:
            raise DrawingEditError(
                f"column {w['name']}: sort of a BOM column is 1, -1 or 0 (the first sorted column leads)"
            )
        if not w["visible"] or w["name"].lower() in have:
            continue
        if stored is not None and not w["allow_unknown"]:
            raise DrawingEditError(
                f"no stored BOM row has a column {w['name']!r}; they have "
                f"{', '.join(sorted(stored))} (allow_unknown: true adds it anyway)"
            )
        notes.append(f"column {w['name']} stays empty unless the project's BOM has that parameter")
    return known, notes


def _column_state(fragment: str, item_type: str) -> tuple[dict[tuple, dict], list[str]]:
    """({column: what it says}, names of the shown ones in display order)."""
    found = [_stored_column(e, item_type) for e in _column_entries(fragment, item_type)]
    shown = [c for c in found if c["visible"]]
    if item_type != BOM:
        shown.sort(key=lambda c: c["order"])
    return {(c.get("type"), c["name"]): c for c in found}, [c["name"] for c in shown]


def _column_changes(item: DrawingItem, old: str, new: str, ordered: bool) -> list[dict]:
    was, was_shown = _column_state(old, item.type)
    now, now_shown = _column_state(new, item.type)
    out = []
    for key in dict.fromkeys([*was, *now]):
        a, b = was.get(key, {"visible": False}), now.get(key, {"visible": False})
        out += [
            {"item_id": item.id, "column": key[1], "option": k, "was": a.get(k), "now": b[k]}
            for k in ("visible", "caption", "width_mm", "align", "sort")
            if k in b and a.get(k) != b[k]
        ]
    if ordered and was_shown != now_shown:
        out.append({"item_id": item.id, "option": "order", "was": was_shown, "now": now_shown})
    return out


def op_set_table_columns(doc: HarnessDrawing, op: dict) -> dict:
    """Show, hide, add, rename, size, align, sort and order single columns."""
    unknown = sorted(set(op) - {"op", "item_id", "item_ids", "columns", "order"})
    if unknown:
        raise DrawingEditError(f"unknown {', '.join(unknown)}")
    targets, tables = _targets(doc, op)
    wanted, order = _wanted_columns(op), op.get("order")
    if len({t.type for t in targets}) > 1:
        raise DrawingEditError("tables of different kinds: give each kind its own operation")
    mates = _page_mates(targets, tables)
    ids = {t.id for t in (*targets, *mates)}
    touched = [t for t in tables if t.id in ids]
    notes: list[str] = []
    if targets[0].type == BOM:
        known, notes = _check_bom_columns(doc, touched, wanted)
        new = {t.id: _bom_columns(doc, t, wanted, order, known) for t in touched}
    else:
        new = {t.id: _wire_columns(doc, t, wanted, order) for t in touched}
    changes = [
        c for t in touched
        for c in _column_changes(t, doc.xml[t.start : t.end], new[t.id], order is not None)
    ]
    _replace_items(doc, touched, new)
    out: dict = {"item_ids": [t.id for t in touched], "changes": changes}
    if mates:
        out["same_page_group"] = [m.id for m in mates]
    if changes:
        notes.append(_STALE_BOX)
    if notes:
        out["notes"] = notes
    return out


OPERATIONS: dict[str, Callable[[HarnessDrawing, dict], dict]] = {
    "set_table_options": op_set_table_options,
    "set_table_columns": op_set_table_columns,
}
