"""Settings of a whole Draftsman drawing, changed in the saved file: units,
precision, decimal separator, and the parameters typed on the drawing (title
block texts such as "=CheckedBy").

Altium 26.12 resolves "=Name" in this order (DocumentParameterService): names
it works out itself, a value typed on the drawing, version control, the
project's parameter, the source document's (the layout drawing). A typed value
therefore hides the project's for good, an empty one does not count, and one
under a name Altium works out itself is dropped on load or never shown. Names
are compared case by case.

A schematic parameter without a value holds "*". Altium stores it as it is on
Import Changes and Draftsman filters it nowhere: the title block prints "*".
"""

from __future__ import annotations

import re
from collections.abc import Callable

from harness_drawing import (
    DrawingEditError,
    HarnessDrawing,
    _child_text,
    _escape,
    _parse_fragment,
)
from harness_drawing_fields import (
    BASE_MEMBERS,
    choice,
    clean_text,
    entries,
    put_member,
    set_member,
    whole_number,
)
from harness_drawing_info import UNITS, _parameters, document_info, section, sections, table_settings

# names files had before MeasurementSystemV2; the others were written as Metric
_OLD_UNITS = {"mil": "Imperial", "in": "Inches"}
MAX_PRECISION = 5
SEPARATORS = (".", ",")
# DocumentParameterService, FillSystemParametersList and GetParameterValue:
# worked out by Altium, a typed value is dropped or never shown
_COMPUTED = frozenset(
    (
        "BOMPageNumber", "BOMTotalPages", "CurrentDate", "CurrentTime",
        "DocumentFullPathAndName", "DocumentName", "DocumentScale", "DocumentUnits",
        "ModifiedDate", "ProjectName", "SheetNumber", "SheetNumber_OneSheet",
        "SheetTotal", "ViewLayerName", "ViewSide", "ViewScale", "ViewLabel",
        "ViewVariantName", "FootprintName", "ComponentName", "Application_BuildNumber",
        "HoleName", "VariantName", "BoardArea", "BoardDensity", "BoardHeight",
        "BoardWidth", "ComponentsArea", "Hole_Size_Min", "Total_Thickness",
        "VersionControl_RevNumber", "VersionControl_RevNumberShort",
        "VersionControl_PrjFolderRevNumber", "VersionControl_PrjFolderRevNumberShort",
        "VersionControl_PCBDocumentRevNumber", "VersionControl_PCBDocumentRevNumberShort",
    )
)
_NO_VALUE = ("", "*")  # "*": a schematic parameter nobody filled in
_LAYOUT = "source document (the layout drawing)"


def _put_section(doc: HarnessDrawing, name: str, xml: str) -> None:
    """Replace a direct child of the document element, or add it in order."""
    spans = sections(doc.xml)
    if name in spans:
        doc._replace(*spans[name], xml)
        return
    after = [span[0] for tag, span in spans.items() if tag not in BASE_MEMBERS and tag > name]
    at = min(after) if after else max(span[1] for span in spans.values())
    doc._replace(at, at, xml)


def op_set_document_options(doc: HarnessDrawing, op: dict) -> dict:
    """The drawing's own units, precision and decimal separator."""
    allowed = ("units", "precision", "decimal_separator")
    unknown = sorted(set(op) - {"op", *allowed})
    if unknown:
        raise DrawingEditError(f"unknown option {', '.join(unknown)}; give {', '.join(allowed)}")
    given = [k for k in allowed if k in op]
    if not given or any(op[k] is None for k in given):
        raise DrawingEditError(f"give a value for {', '.join(given or allowed)}")
    was = document_info(doc.xml)
    wanted: dict = {}
    if "units" in op:
        wanted["units"] = choice(op["units"], "units", UNITS)
    if "precision" in op:
        wanted["precision"] = whole_number(op["precision"], "precision", 0, MAX_PRECISION)
    if "decimal_separator" in op:
        wanted["decimal_separator"] = choice(op["decimal_separator"], "decimal_separator", SEPARATORS)
    if wanted.keys() - {"units"}:
        span = sections(doc.xml).get("DocumentOptions")
        if span is None:
            raise DrawingEditError(
                "the drawing stores no DocumentOptions: open and save it in Altium first"
            )
        options = doc.xml[span[0] : span[1]]
        if "precision" in wanted:
            options = set_member(options, "PrimaryNominalPrecision", wanted["precision"])
        if "decimal_separator" in wanted:
            options = set_member(options, "DecimalSeparator", wanted["decimal_separator"])
        doc._replace(*span, options)
    if "units" in wanted and wanted["units"] != was.get("units"):
        units = wanted["units"]
        old = _OLD_UNITS.get(units, "Metric")
        _put_section(doc, "MeasurementSystem", f"<MeasurementSystem>{old}</MeasurementSystem>")
        _put_section(
            doc, "MeasurementSystemV2",
            f"<MeasurementSystemV2>{UNITS.index(units)}</MeasurementSystemV2>",
        )
    now = document_info(doc.xml)
    for key, value in wanted.items():
        if now.get(key) != value:
            raise DrawingEditError(f"{key} reads back as {now.get(key)!r}, not {value!r}")
    out: dict = {
        "changes": [
            {"option": k, "was": was.get(k), "now": v} for k, v in wanted.items() if was.get(k) != v
        ]
    }
    for key, name in (("units", "tables_with_own_units"), ("precision", "tables_with_own_precision")):
        if key in wanted:
            own = [
                i.id for i in doc.items()
                if table_settings(i.element, i.type).get(key, "document") != "document"
            ]
            if own:  # they keep theirs: set_table_options
                out[name] = own
    return out


def _sources(xml: str) -> dict[str, tuple[str, str]]:
    """{name: (where from, value)} of the parameters Altium would show when
    the drawing has none of its own: the project's come first."""
    data = section(xml, sections(xml), "ParametersData")
    out = {
        name: (_LAYOUT, value)
        for tag in ("PCBParameters", "PCBParametersV2")
        for name, value in _parameters(data, tag).items()
    }
    out.update({n: ("project", v) for n, v in _parameters(data, "ProjectParameters").items()})
    return out


def _shown_in_an_item(xml: str, name: str) -> bool:
    return re.search(rf"={re.escape(_escape(name))}(?!\w)", xml) is not None


def _check_parameter(
    doc: HarnessDrawing, op: dict, name: str, value: object, typed: dict, sources: dict
) -> None:
    where, current = sources.get(name, ("", ""))
    if name == "Revision":
        raise DrawingEditError(
            "Revision comes from the project or its source document, Altium drops one typed on "
            "the drawing" + (f" (now {current!r}, from the {where})" if where else "")
        )
    if name in _COMPUTED:
        raise DrawingEditError(f"{name} is a value Altium works out itself: it never shows a typed one")
    known = {*typed, *sources, *_COMPUTED, "Revision"}
    if name not in known:
        alike = sorted(k for k in known if k.lower() == name.lower())
        if alike:
            raise DrawingEditError(f"no parameter {name!r}: Altium compares case, use {alike[0]}")
    if value is None:
        if not typed.get(name):
            raise DrawingEditError(f"{name} is not typed on the drawing: nothing to clear")
        return
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise DrawingEditError(f"the value of {name} must be a text or null: {value!r}")
    if not str(value).strip():
        raise DrawingEditError(f"Altium takes an empty value of {name} as not typed: null clears it")
    if current not in _NO_VALUE and not typed.get(name) and op.get("override") is not True:
        raise DrawingEditError(
            f"{name} is {current!r} from the {where}: change it there, or pass override: true to "
            "type a value on this drawing that hides it, also when it changes later"
        )
    if name not in known and op.get("add") is not True and not _shown_in_an_item(doc.xml, name):
        raise DrawingEditError(
            f"no parameter {name!r} and no text of the drawing shows ={name}: add: true makes it anyway"
        )


def op_set_parameters(doc: HarnessDrawing, op: dict) -> dict:
    """Values typed on the drawing, by parameter name; null clears one."""
    unknown = sorted(set(op) - {"op", "parameters", "override", "add"})
    if unknown:
        raise DrawingEditError(f"unknown {', '.join(unknown)}")
    values = op.get("parameters")
    if not isinstance(values, dict) or not values:
        raise DrawingEditError("parameters is {name: value}")
    spans = sections(doc.xml)
    span = spans.get("Parameters")
    typed = _parameters(section(doc.xml, spans, "Parameters"))
    sources = _sources(doc.xml)
    found = entries(doc.xml[span[0] : span[1]] if span else None, "DrawingDocumentParameterData")
    names = [_child_text(_parse_fragment(e), "Name") or "" for e in found]
    changes = []
    for name, value in values.items():
        name = clean_text(name, "the name")
        _check_parameter(doc, op, name, value, typed, sources)
        text = None if value is None else clean_text(value, f"the value of {name}")
        stored = '<Value i:nil="true"/>' if text is None else f"<Value>{_escape(text)}</Value>"
        was = typed.get(name) or None
        if was == text:
            continue
        if name in names:
            i = names.index(name)
            found[i] = put_member(found[i], "Value", stored)
        else:
            names.append(name)
            found.append(
                f"<DrawingDocumentParameterData><Name>{_escape(name)}</Name>{stored}"
                '<Version i:nil="true"/></DrawingDocumentParameterData>'
            )
        change: dict = {"parameter": name, "was": was, "now": text}
        if name in sources:
            where, current = sources[name]
            change["shows" if text is None else "hides"] = {"source": where, "value": current}
        changes.append(change)
    if changes:
        _put_section(doc, "Parameters", f"<Parameters>{''.join(found)}</Parameters>")
    return {"changes": changes}


OPERATIONS: dict[str, Callable[[HarnessDrawing, dict], dict]] = {
    "set_document_options": op_set_document_options,
    "set_parameters": op_set_parameters,
}
