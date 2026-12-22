"""Reading a Draftsman drawing's settings from its saved XML: table options,
dimensions, views and document settings (title block, units). The keys are
those of Altium's DataSerialization.V1 contracts; where a key has a newer
V2 twin, Altium reads the twin and so does this module.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from harness_drawing import (
    _child_text,
    _children,
    _element_end,
    _float,
    _local,
    _mm,
    _parse_fragment,
    _view_scale,
)

UNITS = ("mm", "mil", "in", "cm", "m", "ft")
UNIT_NAMES = {
    "Metric": "mm", "Imperial": "mil", "Millimeters": "mm", "Mils": "mil",
    "Inches": "in", "Centimeters": "cm", "Meters": "m", "Feet": "ft",
}
DISPLAY_MODES = ("wires", "wires_and_parts", "all_cavities", "no_connect")
WIRE_LIST_COLUMNS = (
    "Designator From To Color Gauge OuterDiameter Construction Insulation "
    "Parameter Length ColorName FromCrimp ToCrimp Cable FromSeal ToSeal "
    "FromPlug ToPlug FromOther ToOther Twist FromCrimpStripLength "
    "FromCrimpPullOffLength ToCrimpStripLength ToCrimpPullOffLength"
).split()
CONNECTION_COLUMNS = (
    "Pin Part WireDesignator WireColor Parameter WireLength WireColorName Crimp "
    "Cable ToPin ToPart Seal Plug Other Twist CrimpStripLength CrimpPullOffLength"
).split()
COLUMN_TYPES = {
    "ConnectionTableData": CONNECTION_COLUMNS,
    "WiringListData": WIRE_LIST_COLUMNS,
}
_TAG = re.compile(r"[^\s/>]+")
BOM_SOURCES = ("board", "project", "active_bom")
NOT_FITTED = ("fitted", "all", "not_fitted", "replaced")
_NO_VARIANT = ("[No Variations]", "[All Variants]")
# VariantSelectionTypeData, the names SelectionTypeV2 numbers
_SELECTIONS = ("AllVariants", "ByVariant", "ShowAsColumns", "ShowOnlyVariations", "ByDocument")
DETAIL_MODES = ("connected", "with_leader", "no_leader")
# BoardAssemblyProjectionSide, the side a multi-board assembly view shows
PROJECTION_SIDES = (
    "Top", "Bottom", "Left", "Right", "Front", "Back",
    "ISO Top", "ISO Bottom", "ISO Front", "ISO Back",
)
DETAIL_SHAPES = ("circle", "rectangle", "custom")

# i:type of an item -> the name Altium shows
ITEM_KINDS = {
    "LayoutDrawingViewData": "Layout Drawing View",
    "WiringDiagramViewData": "Wiring Diagram View",
    "HarnessComponentViewData": "Harness Component View",
    "ConnectionTableData": "Connection Table",
    "WiringListData": "Wiring List",
    "BillOfMaterialsView": "Bill Of Materials",
    "BoardDetailViewData": "Detail View",
    "ComponentViewData": "Component View",
    "BoardAssemblyViewData": "Board Assembly View",
    "BoardFabricationViewData": "Board Fabrication View",
    "BoardProjectionViewData": "Board Isometric View",
    "BoardRealisticViewData": "Board Realistic View",
    "BoardRegionViewData": "Board Region View",
    "BoardSectionViewData": "Board Section View",
    "DrillViewViewData": "Drill Drawing View",
    "DrillViewView": "Drill Drawing View",
    "DrillTableBoardView": "Drill Table",
    "LayerStackLegendView": "Layer Stack Legend",
    "MbaViewData": "Multi-board Assembly View",
    "MbaSectionViewData": "Multi-board Section View",
    "LinearDimension": "Linear Dimension",
    "RadialDimension": "Radial Dimension",
    "DiametralDimension": "Diametral Dimension",
    "AngularDimension": "Angular Dimension",
    "OrdinateDimensionsItem": "Ordinate Dimensions",
    "Picture": "Graphic",
    "Table": "Table",
    "TableItemData": "Table",
    "CenterMark": "Center Mark",
    "DatumFeature": "Datum Feature",
    "SurfaceFinish": "Surface Finish",
    "FeatureControlFrame": "Feature Control Frame",
    "AxisScale": "Axis Scale",
}


def item_kind(item_type: str) -> str:
    return ITEM_KINDS.get(item_type, item_type)


def _number(e: ET.Element, *path: str) -> float | None:
    return _float(_child_text(e, *path))


def _int(e: ET.Element, *path: str) -> int | None:
    text = _child_text(e, *path)
    return int(text) if text and text.lstrip("-").isdigit() else None


def _flag(e: ET.Element, tag: str, default: bool = False) -> bool:
    text = _child_text(e, tag)
    return default if text not in ("true", "false") else text == "true"


def _named(number: int | None, names: tuple[str, ...], default: str | None = None) -> str | None:
    if number is None:
        return default
    return names[number] if 0 <= number < len(names) else str(number)


def _unit(e: ET.Element, v2: str, old: str) -> str:
    """A measurement unit: the V2 number, else the older name."""
    n = _int(e, v2)
    if n is not None:
        return _named(n, UNITS) or ""
    name = _child_text(e, old) or "Metric"
    return UNIT_NAMES.get(name, name)


def table_columns(e: ET.Element, item_type: str) -> list[dict]:
    """Columns of a connection table or wiring list, in display order."""
    names = COLUMN_TYPES[item_type]
    out = []
    for c in _children(e, "Columns", "Items"):
        out.append(
            {
                "name": _child_text(c, "Name") or "",
                "type": _named(_int(c, "ColumnType"), tuple(names), ""),
                "caption": _child_text(c, "Caption") or "",
                "visible": _child_text(c, "Visible") != "false",
                "order": _int(c, "Order") or 0,
                "width": _number(c, "Width"),
                "sort_index": _int(c, "SortIndex") or 0,
            }
        )
    return sorted(out, key=lambda c: c["order"])


def _column_entry(c: dict) -> dict:
    out: dict = {"name": c["name"]}
    if c["caption"] and c["caption"] != c["name"]:
        out["caption"] = c["caption"]
    if c["width"] is not None:
        out["width_mm"] = _mm(c["width"])
    if c["sort_index"]:  # negative: descending
        out["sort"] = c["sort_index"]
    return out


def _page_split(e: ET.Element) -> dict:
    out: dict = {
        "limit_page_height": _flag(e, "LimitPageHeight"),
        "current_page": _int(e, "CurrentPage"),
        "show_empty_lines": _flag(e, "ShowEmptyLines"),
    }
    height = _number(e, "MaxPageHeight")
    if height is not None:
        out["max_page_height_mm"] = _mm(height)
    return out


def table_settings(e: ET.Element, item_type: str) -> dict:
    """How a connection table, wiring list or BOM table is set up. A precision
    of "document" or units of "document" follow the drawing's own settings."""
    if item_type == "BillOfMaterialsView":
        return _bom_settings(e)
    if item_type not in COLUMN_TYPES:
        return {}
    precision = _int(e, "ValuePrecision")
    document_units = _flag(e, "UseDocumentUnits", True)
    out: dict = {
        "units": "document" if document_units else _named(_int(e, "Units") or 0, UNITS),
        "precision": "document" if precision is None or precision < 0 else precision,
    }
    if item_type == "ConnectionTableData":
        out["display_mode"] = _named(_int(e, "DisplayMode") or 0, DISPLAY_MODES)
    else:
        out.update(_page_split(e))
    columns = table_columns(e, item_type)
    out["columns"] = [_column_entry(c) for c in columns if c["visible"]]
    # hidden parameter columns are one per wire parameter: left out
    out["hidden_columns"] = [
        c["name"] for c in columns if not c["visible"] and c["type"] != "Parameter"
    ]
    return out


def _bom_settings(e: ET.Element) -> dict:
    precision = _int(e, "ValuePrecision")
    source = _int(e, "DataSourceKindV2")
    if source is None:
        old = _child_text(e, "DataSourceKind")
        source = {"Plate": 0, "Project": 1, "ActiveBom": 2}.get(old or "")
    not_fitted = _int(e, "ShowNotFittedV2")
    if not_fitted is None:
        not_fitted = 1 if _flag(e, "ShowNotFitted") else 0
    document_units = _flag(e, "UseDocumentUnits", True)
    out: dict = {
        "data_source": _named(source, BOM_SOURCES),
        "view_mode": (_child_text(e, "ViewMode") or "Base").lower(),
        "not_fitted": _named(not_fitted, NOT_FITTED),
        "variant": _child_text(e, "CurrentVariation", "Variant"),
        "units": "document" if document_units else _unit(e, "UnitsV2", "Units"),
        "precision": "document" if precision is None or precision < 0 else precision,
        "page_group_id": _int(e, "PageGroupId"),
        **_page_split(e),
    }
    # whole mm here (BomPageSet: MmToPx), page units in a wiring list
    height = _number(e, "MaxPageHeight")
    if height is not None:
        out["max_page_height_mm"] = height
    out["columns"] = [
        {"name": _child_text(c, "Name") or "", "width_mm": _mm(_number(c, "Width") or 0.0)}
        for c in _children(e, "ShowedColumns")
    ]
    return out


def _bom_key(e: ET.Element) -> tuple[int, str, str, int]:
    """(source, variant, view mode, not fitted) of stored BOM options."""
    source = _int(e, "DataSourceV2")
    if source is None:
        source = {"Plate": 0, "Project": 1, "ActiveBom": 2}.get(_child_text(e, "DataSource") or "", 1)
    not_fitted = _int(e, "ShowNotFittedV2") or 0
    if not not_fitted and _flag(e, "ShowNotFitted"):
        not_fitted = 1
    variant = _child_text(e, "VariantV2") or _child_text(e, "Variant") or ""
    variant = "" if variant in _NO_VARIANT else variant
    return source, variant, _child_text(e, "ViewMode") or "Base", not_fitted


def _bom_sets(xml: str, e: ET.Element | None) -> tuple[list[ET.Element], tuple] | None:
    """(the stored BOMs, the key of the one a BOM table prints; e None: the
    project's base view). None when an older file cannot tell: without
    BomData2 Altium makes the base view's rows of fitted parts from the older
    lists, and no others."""
    spans = sections(xml)
    bom = section(xml, spans, "BillOfMaterialsInformation")
    data = None
    if bom is not None:
        data = next((c for c in bom if _local(c.tag) == "BomData2"), None)
    older = data is None or any(_local(k) == "nil" and v == "true" for k, v in data.attrib.items())
    sets = [] if older else list(data)
    if e is None:
        return None if older else (sets, (1, "", "Base", 0))
    variant = ""
    kind = _int(e, "CurrentVariation", "SelectionTypeV2")
    if kind is None:
        old = _child_text(e, "CurrentVariation", "SelectionType")
        kind = _SELECTIONS.index(old) if old in _SELECTIONS else 0
    named = _child_text(e, "CurrentVariation", "Variant") or ""
    if kind == 1:
        variant = named
    elif kind == 4 or (kind == 0 and named == "Document"):
        options = section(xml, spans, "DocumentOptions")
        if options is not None:
            variant = (
                _child_text(options, "AssemblyVariantV2")
                or _child_text(options, "AssemblyVariant")
                or ""
            )
    variant = "" if variant in _NO_VARIANT else variant
    mode = _child_text(e, "ViewMode") or "Base"
    not_fitted = NOT_FITTED.index(name) if (name := _bom_settings(e)["not_fitted"]) in NOT_FITTED else 0
    if mode == "Consolidated":
        variant, not_fitted = "", 0
    if older and (mode, not_fitted) == ("Base", 0):
        return None
    return sets, (1, variant, mode, not_fitted)


def _bom_set(found: tuple[list[ET.Element], tuple]) -> ET.Element | None:
    sets, key = found
    return next(
        (s for s in sets for o in s if _local(o.tag) == "Options" and _bom_key(o) == key), None
    )


def bom_rows_stored(xml: str, e: ET.Element) -> bool | None:
    """Does the drawing store the rows this BOM table prints? Altium looks
    them up by variant, view mode and not-fitted setting, in a harness drawing
    always for the project's BOM. None when an older file cannot tell."""
    found = _bom_sets(xml, e)
    return None if found is None else _bom_set(found) is not None


def bom_table_rows(xml: str, e: ET.Element | None) -> list[ET.Element] | None:
    """The stored rows a BOM table prints (e None: the project's base view),
    None when they are not stored."""
    found = _bom_sets(xml, e)
    stored = None if found is None else _bom_set(found)
    return None if stored is None else _children(stored, "Rows")


def _anchors(e: ET.Element) -> list[dict]:
    """The snap anchors of a dimension (any child, or member of an ordinate
    dimension's DimensionAnchors, that names a target item). A point on the
    page (anchor type 0, item 0) measures no item."""
    out = []
    for child in e:
        listed = _local(child.tag) == "DimensionAnchors"
        for anchor in child if listed else [child]:
            target_item = _child_text(anchor, "SnapTargetItemId")
            if not target_item:
                continue
            kind = _child_text(anchor, "AnchorTypeV3") or _child_text(anchor, "AnchorType")
            if target_item == "0" and kind in ("0", "PointOnPage"):
                continue
            out.append(
                {
                    "anchor": _local(child.tag),
                    "item_id": target_item,
                    "target": _child_text(anchor, "Snap", "ItemId"),
                }
            )
    return out


def is_dimension(item_type: str) -> bool:
    return item_type.endswith("Dimension") or item_type == "OrdinateDimensionsItem"


def dimension_summary(e: ET.Element) -> dict:
    out: dict = {"snaps": _anchors(e), "broken_snaps": _flag(e, "HasBrokenSnaps")}
    out["overridden"] = _flag(e, "IsValueOverridden")
    if out["overridden"]:
        value = _number(e, "OverriddenValue")
        if value is not None:
            out["overridden_value_mm"] = _mm(value)
    for key, tag in (("prefix", "TextPrefix"), ("suffix", "TextSuffix")):
        text = _child_text(e, tag)
        if text:
            out[key] = text
    return out


def view_summary(e: ET.Element, item_type: str) -> dict:
    """Scale, rotation and source of a view."""
    out: dict = {}
    if _child_text(e, "Scale", "Numenator") is not None:
        out["scale"] = round(_view_scale(e), 6)
        out["custom_scale"] = _flag(e, "UseCustomScale")
    turns = _int(e, "RotationV2")
    if turns is None:
        old = _child_text(e, "Rotation")
        turns = {"Ccw0": 0, "Ccw90": 1, "Ccw180": 2, "Ccw270": 3}.get(old or "")
    if turns:
        out["rotation"] = turns * 90
    if _child_text(e, "ShowTitle") is not None:
        out["show_title"] = _flag(e, "ShowTitle")
    if item_type == "WiringDiagramViewData":
        out["wiring_source"] = _child_text(e, "SourceDocumentName") or ""
    if item_type == "MbaViewData":
        side = _int(e, "ProjectionParams", "ViewSide")
        out["view_side"] = _named(side, PROJECTION_SIDES)
        # the boards and parts it shows, none stored: all of them
        out["parts"] = [p.text or "" for p in _children(e, "PartNames")]
    if item_type == "MbaSectionViewData":
        out["label"] = _child_text(e, "Label")
        out["source_view"] = _child_text(e, "SourceAssemblyViewId")
    if item_type == "BoardDetailViewData":
        mode = _int(e, "DisplayModeV2")
        shape = _int(e, "Shape")
        out["source_view"] = _child_text(e, "SourceViewId")
        out["label"] = _child_text(e, "Label")
        out["shape"] = _named(shape, DETAIL_SHAPES)
        out["display_mode"] = _named(mode, DETAIL_MODES, (_child_text(e, "DisplayMode") or "").lower())
        x, y = _number(e, "SourceAreaCenter", "X"), _number(e, "SourceAreaCenter", "Y")
        if x is not None and y is not None:
            out["source_center_mm"] = [_mm(x), _mm(y)]
        radius = _number(e, "SourceAreaRadius")
        if radius is not None:
            out["source_radius_mm"] = _mm(radius)
    return out


def sections(xml: str) -> dict[str, tuple[int, int]]:
    """The direct children of the document element: name -> (start, end)."""
    start = xml.index("<Document")
    out: dict[str, tuple[int, int]] = {}
    pos = xml.index(">", start) + 1
    while True:
        lt = xml.index("<", pos)
        if xml.startswith("</", lt):
            return out
        name = _TAG.match(xml, lt + 1).group(0)
        pos = _element_end(xml, lt, name)
        out.setdefault(name, (lt, pos))


def section(xml: str, spans: dict[str, tuple[int, int]], name: str) -> ET.Element | None:
    span = spans.get(name)
    return None if span is None else _parse_fragment(xml[span[0] : span[1]])


def _parameters(el: ET.Element | None, *path: str) -> dict[str, str]:
    if el is None:
        return {}
    return {
        name: _child_text(p, "Value") or ""
        for p in _children(el, *path)
        if (name := _child_text(p, "Name"))
    }


def _named_parameters(found: dict[str, str]) -> dict:
    return {
        "values": {k: v for k, v in found.items() if v},
        "empty": sorted(k for k, v in found.items() if not v),
    }


def document_info(xml: str) -> dict:
    """The drawing's units, precision, variant and title block parameters."""
    spans = sections(xml)
    out: dict = {}
    number = section(xml, spans, "MeasurementSystemV2")
    if number is not None and (number.text or "").isdigit():
        out["units"] = _named(int(number.text), UNITS)
    else:
        old = section(xml, spans, "MeasurementSystem")
        if old is not None and old.text:
            out["units"] = UNIT_NAMES.get(old.text, old.text)
    options = section(xml, spans, "DocumentOptions")
    if options is not None:
        precision = _int(options, "PrimaryNominalPrecision")
        if precision is not None:
            out["precision"] = precision
        separator = _child_text(options, "DecimalSeparator")
        if separator:
            out["decimal_separator"] = separator
        out["remove_leading_zeros"] = _flag(options, "RemoveLeadingZeros")
        if _int(options, "DualUnitsV2") is not None or _child_text(options, "DualUnits"):
            out["dual_units"] = _unit(options, "DualUnitsV2", "DualUnits")
        variant = _child_text(options, "AssemblyVariantV2") or _child_text(options, "AssemblyVariant")
        if variant:
            out["variant"] = variant
    # the drawing's own parameters stay nil unless typed over: not "empty"
    own = _parameters(section(xml, spans, "Parameters"))
    typed = {k: v for k, v in own.items() if v}
    if typed:
        out["parameters"] = {"values": typed}
    data = section(xml, spans, "ParametersData")
    source = {
        **_parameters(data, "PCBParameters"),
        **_parameters(data, "PCBParametersV2"),
    }
    if source:
        out["source_document_parameters"] = _named_parameters(source)
    project = _parameters(data, "ProjectParameters")
    if project:
        out["project_parameters"] = _named_parameters(project)
    for key, tag in (("last_update", "LastUpdate"), ("source_document", "SourceDocumentName")):
        el = section(xml, spans, tag)
        if el is not None and el.text:
            out[key] = el.text
    return out
