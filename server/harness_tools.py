"""Harness project tools: wiring diagrams (.WirDoc) and layout drawings (.LdrDoc).

- Wiring diagrams: add_harness_wiring, sync_harness_library, sync_harness_wires,
  convert_netlabels_to_text and get_sheet_style run bridge commands
  (AltiumScript/harness_wiring.pas) and need a running Altium.
  check_harness_wiring and get_harness_data read the saved files
  (harness_parser.py, harness_check.py) and work without Altium;
  get_harness_data asks Altium only which harness is focused when no file is
  given.
- Layout drawings: edit_harness_layout (AltiumScript/harness_layout.pas) and
  import_harness_changes (Altium's Import Changes on a layout or Draftsman
  drawing, run as standalone scripts through run_altium_script) need Altium.
  sync_harness_library also writes the coverings of a layout drawing.

main.py imports this module, which registers its tools on main's server with
main's _tool(); the bridge, the logger and the shared helpers come from main
(see the note where main.py imports it).

Tests (synthetic project tests/harness_fixture.py, bridge mocked):
tests/test_harness_parser.py, test_harness_layout.py, test_harness_flat_layout.py,
test_harness_import.py, test_harness_check.py, test_sheet_style.py,
test_bridge_exclusive.py.
"""

import asyncio
import configparser
import json
import os
import re
from pathlib import Path
from typing import Any

import altium_install
import sheet_spec
from altium_files import read_altium_text, write_altium_text
from csv_dblib import (
    ADD_NEVER,
    REMOVE_IF_BLANK,
    UPDATE_ALWAYS,
    UPDATE_NEVER,
    color_to_tcolor,
    find_dblib,
    load_csv_table,
    load_dblib,
)
from harness_flat_layout import FlatLayoutError, plan_flat_layout
from harness_wire_side import DEFAULT_COLUMN as WIRE_SIDE_COLUMN
from harness_wire_side import check_wire_sides, wire_sides_for
import harness_sync
from harness_layout_keys import unknown_keys
from harness_layout import (
    SHEET_STYLE_NAMES,
    SHEET_STYLES,
    build_layout_spec,
    compare_bundle_content,
    compare_wire_lengths,
    check_layout,
    check_wire_lengths,
    embedded_models_warning,
    parse_ldrdoc,
    standard_sheet,
    unrouted_reasons,
)
from harness_layout_pins import (
    check_pins,
    double_note,
    held_pins,
    pins_argument,
    pins_lost_by_import,
)
from harness_parser import (
    COMPONENT_KIND_NAMES,
    TEXT_JUSTIFICATIONS,
    closed_beta_lost_on_save,
    get_harness_wiring_docs,
    objects_in_region,
    parse_prjhar,
    parse_wirdoc,
    sheet_template_file,
)
from harness_placement import PlacementPlan, existing_taps_need_reload, pin_shift, saved_area, turns
from harness_termination import PARAMETERS as LENGTH_KEYS
from harness_termination import LengthPlan, SheetInCall
from harness_units import harness_data_to_mils
from main import (
    EXCHANGE_DIR,
    MUTATING_COMMANDS,
    PRE_OUTPUT_JOB_HOOKS,
    _disk_source,
    _get_active_harness_path,
    _tool,
    altium_bridge,
    logger,
    run_altium_script,
)
from mcp.server.mcpserver import Context
from multiboard_tools import _multiboard_document

HARNESS_SPEC_FILE = EXCHANGE_DIR / "harness_wiring_spec.txt"

# Harness bridge commands that change documents: a timed-out one must not be
# retried blindly (see MUTATING_COMMANDS)
MUTATING_COMMANDS.update({"add_harness_wiring", "edit_harness_layout",
                          "convert_netlabels_to_text", "new_bom_document"})

# Script API a feature needs, by the oldest Altium build that has it (checked from
# X2.EXE's version before anything is sent: an unknown member pauses the script
# mid-edit). Keys: spec record kinds or bridge command names.
MIN_ALTIUM: dict[str, tuple[tuple[int, ...], str]] = {
    "COVTYPE": ((26, 12), "covering_type / closure_type (edit_harness_layout)"),
    "VIEWANGLE": ((26, 12), "view_rotation (edit_harness_layout)"),
    "KEEPASPECT": ((26, 12), "keep_aspect on twists / shields / cables (add_harness_wiring)"),
    "SEGVIEW": ((26, 12), "segment_view on bundles (edit_harness_layout)"),
    "ERC_NEW_CHECKS": ((26, 12), "check_modes for the dynamic symbol and generic component checks"),
}


def altium_too_old(features: set[str] | list[str]) -> list[str]:
    """Errors for the features (MIN_ALTIUM keys) the configured Altium is too
    old for; none when its version cannot be read (the call is then tried)."""
    version = altium_install.exe_version(altium_bridge.config.altium_exe_path)
    if not version:
        return []
    errors = []
    for key in sorted(set(features) & set(MIN_ALTIUM)):
        need, what = MIN_ALTIUM[key]
        if version < need:
            errors.append(
                f"{what} needs Altium {'.'.join(map(str, need))} or newer; this Altium is "
                f"{'.'.join(map(str, version))}"
            )
    return errors


# TSheetOrientation ordinals (ISch_Document.WorkspaceOrientation)
SHEET_ORIENTATIONS = {0: "landscape", 1: "portrait"}


def _spec_line(*fields: Any) -> str:
    """One spec record. Fields are percent-encoded ('%', '|', line breaks), so
    values may contain them; the script decodes them again (SpecField)."""
    return "|".join(
        str(f)
        .replace("%", "%25")
        .replace("|", "%7C")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        for f in fields
    )


def _spec_fields(line: str) -> list[str]:
    """The fields of a _spec_line record."""
    return [
        f.replace("%0A", "\n").replace("%0D", "\r").replace("%7C", "|").replace("%25", "%")
        for f in line.split("|")
    ]


def _param_pairs(params: dict | None) -> list[tuple[str, str]]:
    """Non-empty (name, value) pairs of a parameter dict."""
    return [
        (str(k), str(v))
        for k, v in (params or {}).items()
        if v is not None and str(v).strip()
    ]


def _keep_aspect_line(item: dict) -> list[str]:
    """The KEEPASPECT record for a twist / shield / cable entry's keep_aspect
    (Altium 26.12+), or none when it is not given."""
    if item.get("keep_aspect") is None:
        return []
    return [_spec_line("KEEPASPECT", "1" if item["keep_aspect"] else "0")]


def _wire_color_line(designator: str, item: dict) -> str | None:
    """The WIRECOLOR record of a wire entry: its drawing colour (tcolor) and
    stripe colours (tcolor_secondary / tcolor_tertiary, TColor), each optional;
    None when the entry gives none."""
    values = [item.get(k) for k in ("tcolor", "tcolor_secondary", "tcolor_tertiary")]
    while values and values[-1] is None:
        values.pop()  # stripes not given: the record keeps its old form
    if not values:
        return None
    return _spec_line(
        "WIRECOLOR", designator, *("" if v is None else int(v) for v in values)
    )


def _wire_points(item: dict) -> list[int] | None:
    pts = item.get("points", [])
    if len(pts) < 4 or len(pts) % 2 != 0:
        return None
    return [int(v) for v in pts]


# Cavity slots of a harness connector pin (ISch_HarnessCavityPartsOwner)
CAVITY_TYPES = {"crimp": 0, "terminal": 0, "seal": 1, "plug": 2, "other": 3}
CAVITY_TYPE_NAMES = {0: "crimp", 1: "seal", 2: "plug", 3: "other"}
# Harness shield styles (ISch_HarnessShield.Style)
SHIELD_STYLES = {"shield": 0, "plain": 0, "with_connection": 1, "connected": 1}
# Component kinds of a harness wire (TComponentKind); "standard_no_bom" draws a
# connection (e.g. a bus bar inside a fuse holder) that is not a BOM wire
COMPONENT_KINDS = {name: kind for kind, name in COMPONENT_KIND_NAMES.items()}
# Wire break (cross-sheet connector) styles: the arrows of "right" point away
# from the wire end, those of "left" towards it, whatever the orientation
WIRE_BREAK_STYLES = {"left": 0, "in": 0, "right": 1, "out": 1}


def _component_kind(value: Any) -> int | None:
    if isinstance(value, int) and value in COMPONENT_KIND_NAMES:
        return value
    return COMPONENT_KINDS.get(str(value).strip().lower().replace(" ", "_"))


def _wire_extra_lines(des: str, item: dict) -> list[str]:
    """WIREKIND / WIREPARAMVIS records for a wire's component_kind,
    hide_parameters and show_parameters (des "" = the wire just placed).
    Raises ValueError on an unknown component kind."""
    lines = []
    if item.get("component_kind") is not None:
        kind = _component_kind(item["component_kind"])
        if kind is None:
            raise ValueError(
                f"unknown component_kind {item['component_kind']!r}; "
                f"use one of {sorted(COMPONENT_KINDS)}"
            )
        lines.append(_spec_line("WIREKIND", des, kind))
    for name in item.get("hide_parameters") or []:
        lines.append(_spec_line("WIREPARAMVIS", des, str(name), "1"))
    for name in item.get("show_parameters") or []:
        lines.append(_spec_line("WIREPARAMVIS", des, str(name), "0"))
    return lines


# ObjectIds of the harness connectivity objects copy_objects leaves out unless
# include_wiring is set: wires, splices, no-connects, twists, shields, cables
# and wire breaks
WIRING_OBJECT_IDS = (82, 83, 94, 92, 93, 98, 106)
# copy_objects types -> ObjectIds (connector 81, sheet graphics: eRectangle 4
# = frame, eLabel 22 = text, eNote 2, eTextFrame 13, eImage 11 = picture)
COPY_TYPES = {
    "connector": 81,
    "wire": 82,
    "splice": 83,
    "no_connect": 94,
    "twist": 93,
    "shield": 92,
    "cable": 98,
    "wire_break": 106,
    "frame": 4,
    "text": 22,
    "note": 2,
    "text_frame": 13,
    "picture": 11,
}

# remove_objects types and their REMOVE record kinds
REMOVE_KINDS = {
    "wire": "WIRE",
    "splice": "SPLICE",
    "no_connect": "NOCONNECT",
    "noconnect": "NOCONNECT",
}


def _part_id(value: Any) -> int:
    """Part of a multi-part connector: a letter (A = 1) or a number."""
    text = str(value).strip().upper()
    if text.isdigit() and int(text) > 0:
        return int(text)
    if len(text) == 1 and "A" <= text <= "Z":
        return ord(text) - ord("A") + 1
    raise ValueError(f"part must be a letter (A, B, ...) or a number, got {value!r}")


_ORIENTATIONS = {0: 0, 90: 1, 180: 2, 270: 3}


def _new_connector_lines(items: list | None, document_path: str) -> list[str]:
    """NEWCONNECTOR records for new_connectors. Every part is checked in the
    document's database library (find_dblib) before Altium is called: a part
    number Altium cannot find makes its import open a modal error box that
    stops the bridge run until the watchdog gives up, with the document half
    edited. So a part number the library lacks, a table it does not have, a
    part of another library or no readable library at all is refused (ValueError).
    source_library / source_table default to the library and the table that
    holds the part. Without a comment, the part gets '=<parameter of the key
    column>', as Place > Part gives a database part (the comment shows its part
    number), or the part number when the key column becomes no parameter."""
    lines: list[str] = []
    library = None
    library_tried = False
    for item in items or []:
        if not isinstance(item, dict):
            raise ValueError(f"new_connectors entries must be objects: {item!r}")
        des = str(item.get("designator", "")).strip()
        pn = str(item.get("part_number", "")).strip()
        if not des or not pn:
            raise ValueError(f"new_connectors needs designator and part_number: {item!r}")
        if "x" not in item or "y" not in item:
            raise ValueError(f"new_connectors needs x and y (mils): {item!r}")
        src_lib = str(item.get("source_library", "") or "").strip()
        table = str(item.get("source_table", "") or "").strip()
        comment = str(item.get("comment", "") or "").strip()
        if not library_tried:
            library_tried = True
            lib_path = find_dblib(Path(document_path).resolve())
            if lib_path is None:
                raise ValueError(
                    "new_connectors: no .DbLib found for the document, so the part "
                    "numbers cannot be checked; set ALTIUM_DBLIB_PATH"
                )
            try:
                library = load_dblib(lib_path)
            except (OSError, ValueError, configparser.Error) as e:
                raise ValueError(f"new_connectors: cannot read {lib_path}: {e}") from e
        assert library is not None
        if src_lib and src_lib.lower() != library.name.lower():
            raise ValueError(
                f"new_connectors {des}: {src_lib} is not the document's library "
                f"{library.name}; its part numbers cannot be checked (set "
                "ALTIUM_DBLIB_PATH to it)"
            )
        if table:
            if table not in library.tables:
                raise ValueError(
                    f"new_connectors {des}: {library.name} has no table {table}"
                )
            if pn not in library.tables[table].rows:
                raise ValueError(
                    f"new_connectors {des}: part number {pn} is not in "
                    f"{library.name} / {table}"
                )
        else:
            found = library.find(pn)
            if found is None:
                raise ValueError(
                    f"new_connectors {des}: part number {pn} is in no table of "
                    f"{library.name}"
                )
            table = found[0].name
        src_lib = library.name
        if not comment:
            key = library.tables[table].key_parameter
            comment = f"={key}" if key else pn
        orientation = item.get("orientation")
        if orientation is None:
            ori = -1
        elif int(orientation) in _ORIENTATIONS.values():
            ori = int(orientation)
        elif int(orientation) in _ORIENTATIONS:
            ori = _ORIENTATIONS[int(orientation)]
        else:
            raise ValueError(
                f"new_connectors {des}: orientation is 0-3 or 0/90/180/270 degrees"
            )
        part = item.get("part")
        lines.append(
            _spec_line(
                "NEWCONNECTOR",
                des,
                pn,
                src_lib,
                table,
                int(item["x"]),
                int(item["y"]),
                ori,
                "1" if item.get("mirror") else "0",
                _part_id(part) if part not in (None, "") else 0,
                comment,
            )
        )
    return lines


def _remove_connector_lines(
    item: dict, document_path: str | None, removed: set[str]
) -> list[str]:
    """REMOVE|CONNECTOR records for a connector (every part, or the one named
    by part) and REMOVE|UID records for the no-connects on its pins. Refused
    (ValueError) while a wire not removed in the same call ends on one of its
    pins: deleting it would leave that wire dangling."""
    if not document_path:
        raise ValueError("remove_objects: removing a connector needs document_path")
    try:
        parsed = parse_wirdoc(Path(document_path).resolve())
    except (OSError, KeyError, ValueError) as e:
        raise ValueError(
            f"remove_objects: the saved sheet could not be read to check the connector: {e}"
        ) from None
    uid = str(item.get("unique_id") or "").strip()
    des = str(item.get("designator") or "").strip()
    part = _part_id(item["part"]) if item.get("part") not in (None, "") else None
    parts = [
        c
        for c in parsed.get("connectors", [])
        if (uid and c.get("unique_id") == uid)
        or (
            not uid
            and des
            and c.get("designator") == des
            and (part is None or c.get("current_part_id") == part)
        )
    ]
    label = uid or des + (f":{chr(64 + part)}" if part else "")
    if not parts:
        raise ValueError(f"remove_objects: no connector {label!r} on the saved sheet")
    wired = sorted(
        {
            f"{c['designator']}.{p['designator']} ({p['connected_wire']})"
            for c in parts
            for p in c.get("pins", [])
            if p.get("connected_wire") and p["connected_wire"] not in removed
        }
    )
    if wired:
        raise ValueError(
            f"remove_objects: connector {label!r} is wired ({', '.join(wired)}); "
            "remove or reroute those wires first (in this call or before)"
        )
    lines = [_spec_line("REMOVE", "CONNECTOR", c["unique_id"]) for c in parts]
    hot = {
        (p["hot_end"]["x"], p["hot_end"]["y"]) for c in parts for p in c.get("pins", [])
    }
    for nc in parsed.get("no_connects", []):
        if (nc["x"], nc["y"]) in hot and nc.get("unique_id"):
            lines.append(_spec_line("REMOVE", "UID", nc["unique_id"]))
    return lines


def _remove_object_lines(
    items: list | None, document_path: str | None = None
) -> list[str]:
    """REMOVE records for remove_objects: REMOVE|UID|<unique id>,
    REMOVE|WIRE / SPLICE / NOCONNECT|<designator or no-connect name>,
    REMOVE|TEXT|x|y|<text> or REMOVE|CONNECTOR|<unique id> (with the
    no-connects on its pins). Raises ValueError on a malformed entry or a
    connector that is still wired."""
    lines = []
    # Wires removed in this call no longer hold a connector
    removed = {
        str(i.get("designator") or i.get("name") or "").strip()
        for i in items or []
        if isinstance(i, dict) and str(i.get("type") or "").lower() == "wire"
    }
    for item in items or []:
        if not isinstance(item, dict):
            # ValueError: the caller turns it into the tool's error result
            raise ValueError(f"remove_objects entries must be objects: {item!r}")  # noqa: TRY004
        kind_name = str(item.get("type") or "").strip().lower()
        if kind_name == "connector":
            lines.extend(_remove_connector_lines(item, document_path, removed))
            continue
        uid = str(item.get("unique_id") or "").strip()
        if uid:
            lines.append(_spec_line("REMOVE", "UID", uid))
            continue
        if kind_name == "text":
            text = str(item.get("text") or "")
            if item.get("x") is None or item.get("y") is None or not text:
                raise ValueError(
                    f"remove_objects text entry needs x, y (mils) and text: {item!r}"
                )
            lines.append(
                _spec_line("REMOVE", "TEXT", int(item["x"]), int(item["y"]), text)
            )
            continue
        kind = REMOVE_KINDS.get(kind_name)
        name = str(item.get("designator") or item.get("name") or "").strip()
        if kind is None or not name:
            raise ValueError(
                "remove_objects entry needs a unique_id, or a type (wire, splice, "
                "no_connect, connector) and a designator, or a text with x / y: "
                f"{item!r}"
            )
        lines.append(_spec_line("REMOVE", kind, name))
    return lines


def _copy_object_lines(copies: list | None) -> list[str]:
    """COPYDES / COPYTEXT / COPYFROM records for copy_objects. The renames and
    text replacements of a copy come before its COPYFROM, which uses them up.
    Raises ValueError on a malformed entry."""
    lines = []
    for c in copies or []:
        source = str(c.get("source", "")).strip()
        region = c.get("region") or []
        offset = c.get("offset") or [0, 0]
        if not source or len(region) != 4 or len(offset) != 2:
            raise ValueError(
                "copy_objects entries need source, region [x1, y1, x2, y2] and "
                f"offset [dx, dy] (mils): {c}"
            )
        x1, y1, x2, y2 = (int(v) for v in region)
        for old, new in (c.get("designators") or {}).items():
            lines.append(_spec_line("COPYDES", str(old).strip(), str(new).strip()))
        for old, new in (c.get("replace_text") or {}).items():
            if str(old):
                lines.append(_spec_line("COPYTEXT", str(old), str(new)))
        include = ""
        if c.get("types"):
            unknown = [t for t in c["types"] if str(t).lower() not in COPY_TYPES]
            if unknown:
                raise ValueError(
                    f"copy_objects types {unknown} unknown; use {sorted(COPY_TYPES)}"
                )
            include = ",".join(str(COPY_TYPES[str(t).lower()]) for t in c["types"])
            exclude = ""
        else:
            exclude = (
                "" if c.get("include_wiring") else ",".join(map(str, WIRING_OBJECT_IDS))
            )
        excluded_uids = ",".join(str(u).strip() for u in c.get("exclude") or [])
        fields: list[Any] = [
            "COPYFROM",
            Path(source).resolve(),
            min(x1, x2),
            min(y1, y2),
            max(x1, x2),
            max(y1, y2),
            int(offset[0]),
            int(offset[1]),
            exclude,
            include,
            excluded_uids,
        ]
        while len(fields) > 9 and fields[-1] == "":  # unused filters: as before
            fields.pop()
        lines.append(_spec_line(*fields))
    return lines


def _note_lines(notes: list | None, updates: list | None, moves: list | None) -> list[str]:
    """NOTE / NOTEUPD / MOVEOBJ records (sheet_spec.note_records). Raises
    ValueError on a bad entry."""
    return [_spec_line(*rec) for rec in sheet_spec.note_records(notes, updates, moves)]


def _label_line(nl: dict) -> str | None:
    """LABEL record of a labels entry (None for an empty text). Raises
    ValueError on an unknown justification."""
    text = str(nl.get("text", "")).strip()
    if not text:
        return None
    just = nl.get("justification")
    if just is not None:
        if str(just).lower() not in TEXT_JUSTIFICATIONS:
            raise ValueError(
                f"label justification must be one of {list(TEXT_JUSTIFICATIONS)}: {just!r}"
            )
        just = TEXT_JUSTIFICATIONS.index(str(just).lower())
    # Without font_from the orientation defaults to 0, with it to the source's
    orientation = nl.get("orientation")
    if orientation is None and not nl.get("font_from"):
        orientation = 0
    return _spec_line(
        "LABEL",
        int(nl.get("x", 0)),
        int(nl.get("y", 0)),
        "" if orientation is None else int(orientation),
        text,
        str(nl.get("font_from") or "").strip(),
        sheet_spec.font_spec(nl.get("font")),
        "" if nl.get("color") is None else int(nl["color"]),
        "" if just is None else just,
    )


def _wire_break_orientation(
    x: int, y: int, document_path: str, new_wires: list | None
) -> int | None:
    """Orientation (0-3) that puts a wire break at x, y (mils) on the side
    away from the wire ending there: 0 when the wire runs off to the left,
    2 to the right, 1 down, 3 up. Wires of this call first, then the saved
    sheet; None when no wire ends there."""
    ends: list[tuple[int, int, int, int]] = []
    for w in new_wires or []:
        pts = _wire_points(w)
        if pts:
            ends += [(*pts[0:2], *pts[2:4]), (*pts[-2:], *pts[-4:-2])]
    try:
        for w in parse_wirdoc(Path(document_path).resolve()).get("wires", []):
            p = [round(v * 10) for v in w["points"]]
            if len(p) >= 4:
                ends += [(*p[0:2], *p[2:4]), (*p[-2:], *p[-4:-2])]
    except Exception as e:  # noqa: BLE001 - an unreadable sheet only loses the default
        logger.warning(f"wire break orientation: sheet not read: {e}")
    for ex, ey, nx, ny in ends:
        if (ex, ey) == (x, y):
            if nx < x:
                return 0
            if nx > x:
                return 2
            return 1 if ny < y else 3
    return None


def _cavity_type(value: Any) -> int | None:
    if isinstance(value, int) and value in CAVITY_TYPE_NAMES:
        return value
    return CAVITY_TYPES.get(
        str(value if value is not None else "crimp").strip().lower()
    )


def _part_fields(item: dict) -> list[str]:
    """PartNumber, SourceLibraryName, DatabaseTableName, Description and the
    Name/Value parameter pairs of a harness part (cavity or associated part).

    A "Description" parameter becomes the description: Altium deletes
    Description parameters on these parts whenever it saves the document.
    """
    params = dict(item.get("parameters") or {})
    desc = item.get("description") or params.pop("Description", "")
    params.pop("Description", None)
    fields = [
        str(item.get("part_number") or item.get("terminal") or "").strip(),
        str(item.get("source_library", "")).strip(),
        str(item.get("source_table", "")).strip(),
        str(desc or "").strip(),
    ]
    for pk, pv in _param_pairs(params):
        fields.extend([pk, pv])
    return fields


# Parameters Altium keeps a crimp's lengths in (on the pin while its cavity is
# empty): integer text in internal units, read with int.TryParse
CRIMP_LENGTHS = {"striplength", "pullofflength"}
CRIMP_LENGTH_UNITS = "an integer in Altium's internal units (1 mil = 10000, 1 mm = 393701)"


def _crimp_length(value: Any) -> str | None:
    """A crimp length as Altium stores it, or None when value is no such number:
    any other text ("4 mm") shows as 0 in Altium and blank in Draftsman."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text if re.fullmatch(r"[0-9]+", text) and int(text) < 2**31 else None


def _checked_crimp_lengths(item: dict, where: str) -> dict:
    """A crimp entry with its given lengths as Altium stores them; ValueError
    for one that is no integer. Blank ones count as not given."""
    params = dict(item.get("parameters") or {})
    for name, value in _param_pairs(params):
        if name.lower() in CRIMP_LENGTHS:
            params[name] = _crimp_length(item["parameters"][name])
            if params[name] is None:
                raise ValueError(f"{where}: {name} must be {CRIMP_LENGTH_UNITS}, not {value!r}")
    return {**item, "parameters": params}


def _rect(item: dict) -> list[int]:
    return [int(item.get(k, 0)) for k in ("x1", "y1", "x2", "y2")]


def _rotation(item: dict) -> str:
    rot = item.get("rotation")
    return "" if rot is None else str(int(rot) % 4)


def _dragged_wires(
    doc: dict[str, Any], moves: list[dict], skip: set[str]
) -> tuple[list[dict], list[str]]:
    """Reroutes that keep the wires on the pins of moved connectors, as Altium's
    drag does: each wire end on a pin of a moved connector (or part) moves with
    it, the rest of the wire stays (the end segment may turn diagonal). Without
    them a moved connector leaves its wires' ends where they were, off its pins.
    doc is parse_wirdoc of the saved sheet, moves the connectors entries (mils;
    "drag_wires": False skips one), skip the wire designators the call places,
    reroutes or removes. Returns (reroutes, designators of wires that could not
    be dragged because their designator is not unique on the sheet)."""
    shift_by_pin, shift_by_hot = _pin_shifts(doc, moves)
    if not shift_by_pin:
        return [], []
    # the script finds wires by name whatever the case
    skip = {name.upper() for name in skip}
    names = [w["designator"].upper() for w in doc.get("wires", [])]
    reroutes: list[dict] = []
    ambiguous: list[str] = []
    for w in doc.get("wires", []):
        pts = w.get("points") or []
        if len(pts) < 4 or w["designator"].upper() in skip:
            continue
        ends = []
        for i, uid_key in ((0, "end_vertex1_conn_uid"), (len(pts) - 2, "end_vertex2_conn_uid")):
            shift = shift_by_pin.get(w.get(uid_key) or "") or shift_by_hot.get((pts[i], pts[i + 1]))
            if shift:
                ends.append((i, shift))
        if not ends:
            continue
        if names.count(w["designator"].upper()) > 1:
            ambiguous.append(w["designator"])
            continue
        mils = [round(v * 10) for v in pts]
        for i, (dx, dy) in ends:
            mils[i] += round(dx)
            mils[i + 1] += round(dy)
        entry: dict[str, Any] = {"designator": w["designator"], "points": mils}
        for key in ("designator_pos", "comment_pos"):
            if w.get(key):
                entry[key] = [round(w[key]["x"] * 10), round(w[key]["y"] * 10)]
        reroutes.append(entry)
    return reroutes, sorted(set(ambiguous))


def _dragged_no_connects(doc: dict[str, Any], moves: list[dict]) -> list[tuple[str, int, int]]:
    """(unique_id, dx, dy) mils of each no-connect on a pin of a moved
    connector: it moves with the pin, as wires do (_dragged_wires). Without
    it the no-connect stays where the pin was, off the pin."""
    _, shift_by_hot = _pin_shifts(doc, moves)
    out = []
    for nc in doc.get("no_connects", []):
        shift = shift_by_hot.get((nc["x"], nc["y"]))
        if shift and nc.get("unique_id"):
            out.append((nc["unique_id"], round(shift[0]), round(shift[1])))
    return out


def _pin_shifts(
    doc: dict[str, Any], moves: list[dict]
) -> tuple[dict[str, tuple[float, float]], dict[tuple[float, float], tuple[float, float]]]:
    """The (dx, dy) mils each pin of a moved or turned connector moves by, keyed by the
    pin's unique id and by its hot end (DXP units, as parse_wirdoc gives
    them). Entries with "drag_wires": False are left out."""
    shift_by_pin: dict[str, tuple[float, float]] = {}
    shift_by_hot: dict[tuple[float, float], tuple[float, float]] = {}
    for move in moves:
        if move.get("drag_wires") is False:
            continue
        des = str(move.get("designator", "")).strip()
        parts = [c for c in doc.get("connectors", []) if c["designator"] == des]
        if move.get("part") not in (None, ""):
            pid = _part_id(move["part"])
            parts = [c for c in parts if c.get("current_part_id", 1) == pid]
        if not parts:
            continue
        part = parts[0]  # as the script: the first part found without "part"
        for pin in part.get("pins", []):
            dx, dy = pin_shift(part, move, pin["hot_end"])
            if not dx and not dy:
                continue
            shift_by_pin[pin["unique_id"]] = (dx, dy)
            shift_by_hot[(pin["hot_end"]["x"], pin["hot_end"]["y"])] = (dx, dy)
    return shift_by_pin, shift_by_hot


def _wire_label_positions(item: dict, pts: list[int]) -> tuple[list, list]:
    from harness_check import label_positions

    des_pos = item.get("designator_pos")
    com_pos = item.get("comment_pos")
    if not des_pos or not com_pos:
        auto_des, auto_com = label_positions(
            pts, str(item.get("label_position", "above")).lower()
        )
        des_pos = des_pos or auto_des
        com_pos = com_pos or auto_com
    return [int(v) for v in des_pos], [int(v) for v in com_pos]


def _closed_beta_refusal(document_path: str, allow: bool) -> str | None:
    """The answer of a tool that would save a document holding objects Altium drops
    when it loads it, before anything is sent; None when there are none, or allowed."""
    lost = {} if allow else closed_beta_lost_on_save(document_path)
    if not lost:
        return None
    return json.dumps(
        {
            "success": False,
            "error": "nothing sent: the document holds objects of a closed-beta feature ("
            + ", ".join(f"{n} {name}" for name, n in lost.items())
            + ") that Altium drops when it loads the document, so saving it deletes them. "
            "Pass allow_closed_beta_loss=True only if they may go.",
        }
    )


@_tool()
async def add_harness_wiring(
    ctx: Context,
    document_path: str | None = None,
    wires: list | None = None,
    splices: list | None = None,
    no_connects: list | None = None,
    net_labels: list | None = None,
    labels: list | None = None,
    connectors: list | None = None,
    rectangles: list | None = None,
    parts: list | None = None,
    new_connectors: list | None = None,
    wire_updates: list | None = None,
    reroutes: list | None = None,
    cavity_crimps: list | None = None,
    component_updates: list | None = None,
    clear_existing: bool = False,
    sheet_style: str | None = None,
    sheet_template: str | None = None,
    cavity_parts: list | None = None,
    associated_parts: list | None = None,
    twists: list | None = None,
    shields: list | None = None,
    cables: list | None = None,
    wire_breaks: list | None = None,
    label_updates: list | None = None,
    relink: bool = False,
    designator_updates: list | None = None,
    clear_hidden_cavity_parts: list | None = None,
    copy_objects: list | None = None,
    remove_objects: list | None = None,
    notes: list | None = None,
    note_updates: list | None = None,
    move_objects: list | None = None,
    allow_closed_beta_loss: bool = False,
    termination_lengths: list | None = None,
    taps: list | None = None,
    length_unit: str | None = None,
) -> str:
    """
    Add, update or remove connectors, wires, splices, taps, no-connects, text, cavity parts, twists, shields, cables, wire breaks and parameters on a Harness Wiring Diagram (.WirDoc) or Schematic.

    document_path is required: the target is always named explicitly, matched by full path,
    and saved to disk afterwards.

    Parameters are upserted: setting a parameter that already exists updates it and removes
    any duplicates with the same name, so repeated runs never stack conflicting values.
    Any value may contain '|' or line breaks.

    The result reports what was done ("wires_updated", "parameters_set", "crimps", ...) and lists
    every wire, connector, pin or symbol that could not be found under "not_found"; "success" is
    false when anything was not found or the document could not be saved.

    Coordinates Convention:
        All coordinates (points, splices, no-connects, label positions) MUST be specified in true mils,
        the unit get_harness_data reports (the .WirDoc file stores DXP units: 1 DXP unit = 10 mils,
        e.g. a stored X=1640 is 16400 here).

    Args:
        document_path (str): Target .WirDoc / .SchDoc path. Required.
        wires (list): New wires, e.g.:
            [
                {
                    "designator": "W1",
                    "net": "SIG_A",                  # written as the wire's Comment
                    "points": [16700, 8400, 11600, 8400, 11600, 13200, 6500, 13200],
                    "parameters": {"Gauge": "22 AWG", "Color": "Orange"},
                    "tcolor": 42495,                 # optional explicit drawing colour (TColor)
                    # optional stripe colours (TColor); Altium draws a stripe while the wire
                    # carries a "Secondary Color" / "Tertiary Color" parameter (give it too)
                    "tcolor_secondary": 16777215,
                    "label_position": "above",       # "above" (default) or "below"
                    "designator_pos": [13500, 8415], # optional [x, y] in mils
                    "comment_pos": [13875, 8415]     # optional [x, y] in mils
                }
            ]
            points are alternating x, y coordinates in true mils (even length >= 4).
            Omitted label positions default to side-by-side (375 mils apart) at the midpoint of
            the longest horizontal segment.
            Optional on a wire (and on wire_updates): "component_kind" ("standard",
            "standard_no_bom" for a drawn connection that is no BOM wire, e.g. a bus bar
            link; also "mechanical", "graphical", "net_tie_bom", "net_tie_no_bom",
            "jumper"), "hide_parameters" / "show_parameters" (names, e.g. ["Net"]).
        reroutes (list): Move EXISTING wires in place (keeps UniqueID, parameters, colour and
            library link), e.g. [{"designator": "W1", "points": [...]}] with optional
            designator_pos / comment_pos / label_position as for wires.
        splices (list, optional): List of splice dicts, e.g.:
            [
                {"designator": "SP1", "x": 7800, "y": 13300}
            ]
        taps (list): Taps: a branch joined to a wire that runs on uncut, e.g.
            [{"designator": "SP2", "on": [3200, 2000], "branch": "down"}]
            on is the point on the through wire and branch the side the branch leaves on
            (left, right, up, down). The tap stands beside the wire: the branch wire must
            end 100 mils from on, on that side (here at 3200, 1900: "branch_end_mils" in the
            result). Or give that end as x, y with orientation (0-3 or degrees: the
            direction from it to the through wire). Refused, with nothing written, unless
            exactly one wire of the sheet or the call passes on (not its end or a corner).
            The sheet is reloaded, as Altium finds the through wire only then (and again
            whenever a call changes wires on a sheet with taps); "taps" gives the through
            and branch wires of the saved file.
        no_connects (list): List of no-connect dicts, e.g.:
            [
                {"x": 16700, "y": 8100, "name": "NC1", "show_name": False}
            ]
        labels (list): Text strings (ISch_Label, never net labels), e.g.:
            [
                {"x": 16700, "y": 8400, "orientation": 0, "text": "SIG_A"}
            ]
            A new text takes the sheet's default font; to match the texts next to it
            give "font_from": the unique_id of a sheet text (get_harness_data texts)
            whose font, colour, justification and orientation (unless "orientation"
            is given) it copies. Or set "font" ("Arial:10" or {"name", "size"}; texts
            list theirs), "color" (TColor) and "justification" (bottom_left, bottom_center,
            bottom_right, center_left, center, center_right, top_left, top_center,
            top_right: the corner or edge x, y names).
        notes (list): New sheet notes (the yellow note boxes), corners in mils, e.g.
            [{"x1": 2800, "y1": 5050, "x2": 4950, "y2": 5250, "text": "TODO: ...",
              "style_from": "KIPAZCBM"}]
            style_from: the unique_id of a note (get_harness_data notes) whose colours,
            font, border and author the new one takes. Or set area_color / text_color
            (TColor), font ("Arial:10" or {"name", "size"}), show_border, solid,
            alignment (left, center, right), word_wrap. Line breaks in text are kept.
        note_updates (list): Change existing notes by unique_id: "text" (its size,
            colours and font stay), new corners x1, y1, x2, y2 (move / resize) and any
            style field of notes, e.g. [{"unique_id": "KIPAZCBM", "text": "Done"}].
        move_objects (list): Move notes, frames, pictures, texts, text frames, lines and
            polylines (e.g. arrows) by unique_id, e.g. [{"unique_id": "2563fb3b-...",
            "offset": [500, 0]}] (mils), or place a picture, frame, note or text frame at new
            corners (moved and resized): [{"unique_id": ..., "rect": [x1, y1, x2, y2]}] (keep
            a picture's aspect ratio), or give a line / polyline new vertices:
            [{"unique_id": ..., "points": [x1, y1, x2, y2, ...]}] (get_harness_data lists
            them under "lines" with their arrow shapes). Connectors move with connectors,
            wires with reroutes.
        net_labels (list): Deprecated alias of labels.
        wire_updates (list): Parameters to upsert on existing wires, and names of parameters
            to delete from them, e.g.:
            [{"designator": "W1", "parameters": {"Gauge": "22 AWG"}, "tcolor": 0,
              "delete_parameters": ["Wire Gauge"]}]
        cavity_crimps (list): Terminals to put in connector cavities, e.g.:
            [{"connector": "P1", "pin": "1", "terminal": "64900613722DEC",
              "source_library": "my.DbLib", "source_table": "terminals-db.csv",
              "parameters": {"Description": "...", "Manufacturer 1": "..."}}]
            Same as cavity_parts with type "crimp". A crimp put in a cavity keeps the
            cavity's strip and pull-off length (from the crimp before it, or the empty
            cavity), and an emptied cavity keeps them too ("crimp_lengths_kept"), unless
            the entry gives strip_length / pull_off_length (as termination_lengths) or
            parameters gives StripLength / PullOffLength: integers in internal units
            (1 mil = 10000, 1 mm = 393701); other text is refused.
        cavity_parts (list): Parts in connector cavities: crimp terminal, seal, cavity plug or
            any number of "other" parts, e.g.:
            [{"connector": "P1", "pin": "3", "type": "seal", "part_number": "7158-3138",
              "source_library": "my.DbLib", "source_table": "seals-db.csv",
              "description": "...", "parameters": {"Manufacturer 1": "..."}}]
            type is "crimp" (default), "seal", "plug" or "other". The listed parts replace
            what that slot of that cavity held; "part_number": "" only empties the slot.
        associated_parts (list): Parts attached to a connector or splice (boot, backshell,
            wedgelock, heat shrink...), e.g.:
            [{"owner": "P1", "part_number": "DTM04-4P-BOOT", "source_library": "my.DbLib",
              "source_table": "accessories-db.csv", "description": "...", "parameters": {}}]
            The listed parts replace the owner's associated parts; "part_number": "" only
            removes them.
        twists (list): Twist marks; a rectangle in mils across the wires to twist, e.g.
            [{"x1": 13300, "y1": 7900, "x2": 13800, "y2": 8400, "designator": "TW1"}]
            for wires at y 8000 and 8300 (100 mils beyond each wire puts the mark's hook
            tips on them; rotation 1 for a vertical pair).
            Altium links every wire the rectangle crosses or touches. A twist, shield or cable
            with the designator of an existing one is moved / resized to the new rectangle;
            sending the rectangle of an existing one with a new designator re-annotates it
            (or places a new one there, when another entry of the call means the existing one).
            They take "parameters" (e.g. {"Twists per Unit Length": "33"}; one that exists is
            updated), "part_number" and "source_library", shields and cables also
            "component_kind" (as wires). To change only these (and a cable's comment and
            description), leave the corners out: the object then keeps its place. The saved
            values are compared ("twist_data", "shield_data", "cable_data").
            One twist, shield or cable may be drawn in several places (Altium 24.2+): give
            the designator again with the new corners and "another": True. The new object
            takes over the part and parameters of the first (one BOM line; another part is
            refused); the same call again updates it (compared with the saved file: marks
            not saved in Altium yet are not seen). Where several share a designator, name
            one by its "unique_id" (get_harness_data), with corners to move it.
        shields (list): Shields, a rectangle across the shielded wires, e.g.
            [{"x1": 13800, "y1": 7700, "x2": 14300, "y2": 8700, "style": "with_connection",
              "rotation": 0, "designator": "SH1"}]
            style "with_connection" adds the shield's connection pin, where a drain wire
            ends: at rotation 0 the middle of the bottom edge ((x1+x2)/2, min y), rotation 1
            the middle of the right edge, 2 the top edge, 3 the left edge.
        cables (list): Cables (an outer jacket over wires), e.g.
            [{"designator": "C1", "x1": ..., "y1": ..., "x2": ..., "y2": ...,
              "comment": "BELDEN 8771", "part_number": "8771", "source_library": "my.DbLib",
              "parameters": {"Manufacturer": "Belden"}}]
            A cable with the same designator is moved/updated instead of placed again; data
            alone, or one more object of it: see twists.
        Twists, shields and cables take "keep_aspect" (Altium 26.12+, refused on older
            builds): false unlocks the aspect ratio so a later resize in Altium keeps a free
            width and height; true locks it (Altium's default for new ones) and Altium
            snaps the rectangle at once, keeping its width and bottom-left corner: a shield
            or cable becomes twice as high as wide (verified on a cable), a twist square.
            Without keep_aspect the rectangle is placed as given and the lock left as it is
            (get_harness_data reports keep_aspect).
        wire_breaks (list): Wire breaks on free wire ends, e.g. [{"x": 14700, "y": 7700}].
            The break takes the wire's designator; wires with the same designator on other
            sheets of the harness project become one connection.
            Twists, shields, cables and wire breaks are linked to wires only when Altium loads
            a document, so after placing them (or wires on a sheet that has them) the tool
            closes and reopens the saved document ("relinked": true; the undo history is
            lost) and reports the links read back from the file under "links". A
            rectangle that links no wire or a break on no wire end is listed in not_found.
            Placing an identical rectangle (or a twist / shield / cable with the same
            designator) or a break at the same point again updates it.
            A break may give its direction: {"x", "y", "direction": "out"} (arrows away
            from the wire end) or "in" (arrows towards it); the orientation then follows
            from the wire ending there (the symbol on the side away from the wire). Or
            set "style" ("left"/"right") and "orientation" (0-3) explicitly. Sent for an
            existing break, they update it in place.
        relink (bool): Reopen the document after saving to recompute those links even when
            no geometry changed (e.g. twists copied in the GUI keep the copied links), and
            so the project compiler sees changed wire parameters and cavity parts (until
            the reload it reports "Mismatched parameters in connected wire segments").
        label_updates (list): Change existing sheet texts (eLabel), e.g.
            [{"x": 7400, "y": 8200, "text": "OLD", "new_text": "NEW"}]; x/y in mils, the
            label's location; "text" (optional) must match the current text.
        designator_updates (list): Rename existing connectors, wires, splices, cables (Designator)
            or no-connects (name) in place, found by the unique_id get_harness_data reports,
            e.g. [{"unique_id": "QOWDFIRS", "designator": "P3"},
                  {"unique_id": "HDWLTHQJ", "designator": "NC1", "show_name": False}].
            Use it for unannotated objects ("P?", "*") that no designator can address.
            Applied before every other change of the call, so later entries may use the
            new designators. show_name only applies to no-connects.
            Multi-part connectors (each part, e.g. sockets 1-10 / 11-20 of a fuse holder,
            is its own object): renaming one part renames every part of that component
            (same designator and library reference); "part_only": True renames just it.
            Cavity parts, parameters and connector lookups by designator always use the
            part on which the pin is drawn.
        clear_hidden_cavity_parts (list): Connector designators whose pins hidden on
            their part (another part's pins, never shown) are emptied of cavity parts,
            e.g. ["FH1"]: tools that ignored the part used to put terminals there, and
            they stay in the document. get_harness_data lists them per connector under
            "hidden_pin_cavity_parts".
        copy_objects (list): Copy objects from another wiring diagram of an open harness
            project (or from this one), as Altium's copy / paste would: harness
            connectors (with pins, cavity parts and parameters), frames, texts, notes and
            pictures. Every object the source sheet owns whose bounding box lies inside
            region (mils) is copied and moved by offset (mils), e.g.
            [{"source": r"C:/.../Sheet1.WirDoc", "region": [7900, 4200, 15400, 12300],
              "offset": [-1050, 4950], "designators": {"X1": "X7", "X2": "X8"},
              "replace_text": {"#1": "#2"}}]
            designators renames copied connectors (and copied wires / splices);
            replace_text replaces text in copied texts and notes. Harness wiring
            (wires, splices, no-connects, twists, shields, cables, wire breaks) is left
            out unless "include_wiring": True. "types" copies only those kinds of object
            (connector, frame, text, note, text_frame, picture, wire, splice, no_connect,
            twist, shield, cable, wire_break; wiring is copied when listed) and
            "exclude" leaves out objects by unique_id (e.g. notes about lugs a copied
            frame no longer has); get_harness_data(region=...) lists the objects a
            region holds. Copies get new UniqueIds (pins included)
            and are placed before the call's connector moves and wires, so those can
            use them. The result counts them under "copied".
        remove_objects (list): Delete harness wires, splices or no-connects, found by
            designator (a no-connect by its name) or by the unique_id get_harness_data
            reports; sheet texts, found by location (mils) and text; notes, frames,
            pictures and texts by unique_id; connectors, e.g.
            [{"type": "wire", "designator": "W3"}, {"type": "splice", "designator": "SP1"},
             {"type": "no_connect", "designator": "NC9"}, {"unique_id": "QOWDFIRS"},
             {"type": "text", "x": 4300, "y": 11600, "text": "OLD NOTE"},
             {"type": "connector", "designator": "X5"}]
            A connector goes with its pins, cavity parts and associated parts (no longer
            in the BOM), every part of a multi-part one ("part": "B" for one), and the
            no-connects on its pins; it is refused while a wire not removed in the same
            call ends on one of its pins. A unique_id alone never removes a connector
            (not_found): name it with "type": "connector". Removed
            before the call's copies and
            wires (which may reuse the designators), after designator_updates; the
            result counts them under "removed", a missing one is listed in not_found.
            Wires that ended on a removed splice are left with a free end: reroute or
            remove them too. A removed wire's links from a layout drawing (.LdrDoc)
            go with it; import the changes into the layout afterwards.
        new_connectors (list): Place new harness connectors from a database library
            (.DbLib), as Place > Part does: symbol, harness pins, parameters and models
            come from the library row, e.g.
            [{"designator": "P3", "part_number": "CONN-4P", "x": 15000, "y": 7600,
              "source_library": "my.DbLib", "source_table": "connectors.csv",
              "orientation": 0, "mirror": False, "comment": "..."}]
            x, y (mils) is the connector's origin, as connectors moves it.
            Every part is checked in the document's .DbLib (found as
            sync_harness_library finds it, or ALTIUM_DBLIB_PATH) before anything is
            changed: a part number, table or library it cannot confirm is refused,
            because Altium answers an unknown part with a modal error box that stops
            the run. source_library / source_table may be left out: the library and
            the table holding the part number are then used.
            orientation is 0-3 (or 0/90/180/270 degrees), default the library's;
            comment defaults to "=<key column>" (e.g. "=PartNumber", shown as the
            part number, as Place > Part gives a database part) when the table is in
            the document's .DbLib, else to the library's Comment. A multi-part
            connector is one entry per part with "part" ("A", "B" or 1, 2, ...),
            all with the same designator; without it the first part is placed.
            A designator (or that part of it) already on the sheet is listed in
            not_found and nothing is placed for it. Placed after removals and copies and before
            the call's connector moves, cavity parts and wires, so one call can
            place a connector, fill its cavities and wire it. Pins get Altium's
            own new UniqueIds. The result counts them under "connectors_placed".
            Import the changes into the layout drawing afterwards.
        connectors (list): Move placed connectors, e.g. [{"designator": "P1", "x": 5000,
            "y": 8000}] (mils). A multi-part connector (each part its own object, e.g. a
            fuse holder's sockets 1-10 and 11-20) moves the part given by "part" ("A",
            "B", or 1, 2, ...); without it the first part found. associated_parts take
            "part" the same way. The ends of the wires on a moved connector's pins move
            with it, as Altium's drag does (the rest of each wire stays, so an end
            segment may turn diagonal: re-route it), unless the call places, reroutes or
            removes that wire, or the entry has "drag_wires": False (the ends then stay
            off the pins). The result lists them under "wires_dragged". No-connects on
            its pins move with it the same way ("no_connects_dragged": their count).
            "orientation" (0-3 or 0/90/180/270 degrees, counter-clockwise) and "mirror"
            (True / False) turn a placed connector about its location; they are what it has
            afterwards, not a step. x, y may then be left out. Pins keep their unique ids,
            and wires and no-connects follow as above: end segments are likely to turn
            diagonal, so re-route them ("connectors_turned" gives the new pin ends).
            "off_pins" names each wire and no-connect that is no longer on its pin; success
            is false when one should have followed.
        component_updates (list): Parameters to upsert on placed connectors/components, and
            names of parameters to delete from them, e.g.:
            [{"designator": "P1", "parameters": {"Max Operating Temperature": "105°C"},
              "delete_parameters": ["Old Column"]}]
            "show_comment" / "show_designator" (True / False) show or hide the placed
            connector's Comment / Designator text, on every part of a multi-part
            connector, e.g. [{"designator": "X1", "show_comment": False}]
            ("texts_shown_or_hidden" counts them). "component_kind" sets the connector's
            type (as wires, e.g. "standard_no_bom" leaves it out of the BOM), on every
            part; "component_kinds" gives the saved ones.
        clear_existing (bool, optional): If True, removes existing harness wires, splices,
            and harness no-connects (only those) before adding new ones. Defaults to False.
        sheet_style (str, optional): Change the sheet size, e.g. "D" or "A3". Left unchanged
            when omitted. Only the size changes: the graphics of the sheet's template (title
            block, borders, notes) stay where they were, so a sheet with a template gets a
            warning; give sheet_template too.
        sheet_template (str, optional): Apply a sheet template (.WirDot for a wiring diagram,
            .SchDot for a schematic) as Design > Sheet Templates does: its graphics and its
            sheet size replace the current template's. Applied after sheet_style; the saved
            file is checked for the new template ("sheet_template" in the result; success is
            false when it was not applied).
        allow_closed_beta_loss (bool): Save a document holding a dynamic symbol or generic
            component (closed-beta objects) although Altium drops them. Default False: refused.
        termination_lengths (list): Strip and pull-off length of cavities (on the crimp, or
            the pin while there is none) and no-connects (by name or unique_id), e.g.
            [{"connector": "P1", "pin": "1", "strip_length": 5, "pull_off_length": "0.2 in"},
             {"no_connect": "NC1", "strip_length": None}]
            "mm", "mil" or "in"; a plain number is mm; None removes the length. Crimps in
            cavity_crimps / cavity_parts and new no_connects take the same two keys. The
            values are read back from the saved file ("termination_lengths"). With
            designator_updates, connectors and no-connects go by their new names; one the
            call removes is refused.
        length_unit (str): The unit Altium shows the wiring diagram's lengths in, and takes for
            one typed without a unit: "mm", "cm", "m", "in" or "ft". Display only: stored strip
            and pull-off lengths stay the same (they are in internal units). Read back.

    Returns:
        str: JSON string reporting counts, saved state ("view_only" when that is why) and not_found items.
    """
    logger.info(
        f"Adding harness wiring: {len(wires or [])} wires, "
        f"{len(reroutes or [])} reroutes, "
        f"{len(splices or [])} splices, "
        f"{len(no_connects or [])} no-connects, "
        f"{len(labels or net_labels or [])} labels"
    )

    if not document_path:
        return json.dumps({"success": False, "error": "document_path is required"})
    if refusal := _closed_beta_refusal(document_path, allow_closed_beta_loss):
        return refusal

    placement = PlacementPlan(document_path, _component_kind, _part_id)
    lines = [_spec_line("DOCUMENT", Path(document_path).resolve())]
    if clear_existing:
        lines.append("CLEAR_EXISTING")
    if sheet_style:
        style = SHEET_STYLES.get(str(sheet_style).strip().upper())
        if style is None:
            return json.dumps(
                {
                    "success": False,
                    "error": f"unknown sheet_style {sheet_style!r}; "
                    f"use one of {sorted(SHEET_STYLES)}",
                }
            )
        lines.append(_spec_line("SHEET_STYLE", style))
    template_path = None
    if sheet_template:
        template_path = Path(str(sheet_template)).resolve()
        if template_path.suffix.lower() not in (".wirdot", ".schdot"):
            return json.dumps(
                {
                    "success": False,
                    "error": f"sheet_template must be a .WirDot or .SchDot file: "
                    f"{str(template_path)!r}",
                }
            )
        if not template_path.exists():
            return json.dumps(
                {"success": False, "error": f"no such template: {str(template_path)!r}"}
            )
        lines.append(_spec_line("SHEET_TEMPLATE", template_path))
    if length_unit is not None:
        try:
            lines.append(_spec_line(*placement.length_unit_record(length_unit)))
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)})

    for du in designator_updates or []:
        show = du.get("show_name")
        lines.append(
            _spec_line(
                "DESIGNATOR",
                str(du.get("unique_id", "")).strip(),
                str(du.get("designator", "")).strip(),
                "" if show is None else ("1" if show else "0"),
                *(["1"] if du.get("part_only") else []),
            )
        )
    for conn in clear_hidden_cavity_parts or []:
        lines.append(_spec_line("CLEARHIDDEN", str(conn).strip()))
    # Removals come before copies and wires, which may reuse their designators;
    # copies come before connector moves and wires, which may then use them
    try:
        lines.extend(_remove_object_lines(remove_objects, document_path))
        lines.extend(_copy_object_lines(copy_objects))
        lines.extend(_new_connector_lines(new_connectors, document_path))
        rewired = {str(w.get("designator", "")).strip() for w in [*(wires or []), *(reroutes or [])]}
        connectors = placement.connector_moves(
            connectors or [], [_spec_fields(line) for line in lines], rewired
        )
        for c in connectors:
            part = c.get("part")
            if turns(c):  # with its move
                lines.append(_spec_line(*placement.turn_record(c)))
                continue
            lines.append(
                _spec_line(
                    "CONNECTOR",
                    str(c.get("designator", "")).strip(),
                    int(c.get("x", 0)),
                    int(c.get("y", 0)),
                    *([_part_id(part)] if part not in (None, "") else []),
                )
            )
    except (ValueError, OSError) as e:
        return json.dumps({"success": False, "error": str(e)})

    for s in splices or []:
        lines.append(
            _spec_line(
                "SPLICE",
                str(s.get("designator", "SP?")).strip(),
                int(s.get("x", 0)),
                int(s.get("y", 0)),
            )
        )

    for w in wires or []:
        pts = _wire_points(w)
        if pts is None:
            return json.dumps(
                {
                    "success": False,
                    "error": f"wire needs an even count of >=4 coords: {w}",
                }
            )
        des_pos, com_pos = _wire_label_positions(w, pts)
        lines.append(
            _spec_line(
                "WIRE",
                str(w.get("designator", "")).strip(),
                str(w.get("net", "")).strip(),
                "AT",
                *des_pos,
                *com_pos,
                *pts,
            )
        )

        params = dict(w.get("parameters", {}))
        if "gauge" in w and "Gauge" not in params:
            params["Gauge"] = w["gauge"]
        if "color" in w and "Color" not in params:
            params["Color"] = w["color"]
        if "border" in w and "Border" not in params:
            params["Border"] = w["border"]
        for pk, pv in _param_pairs(params):
            lines.append(_spec_line("WIREPARAM", pk, pv))
        line = _wire_color_line("", w)
        if line:
            lines.append(line)
        try:
            lines.extend(_wire_extra_lines("", w))
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)})

    # wires on the pins of moved connectors follow them (rubber band)
    dragged: list[dict] = []
    not_dragged: list[str] = []
    dragged_ncs: list[tuple[str, int, int]] = []
    if connectors and document_path and Path(document_path).is_file():
        skip = {str(w.get("designator", "")).strip() for w in [*(wires or []), *(reroutes or [])]}
        skip |= {
            str(r.get("designator", "")).strip()
            for r in remove_objects or []
            if str(r.get("type", "")).lower() == "wire"
        }
        try:
            sheet = parse_wirdoc(str(Path(document_path).resolve()))
            dragged, not_dragged = _dragged_wires(sheet, connectors, skip)
            removed_uids = {str(r.get("unique_id", "")) for r in remove_objects or []}
            dragged_ncs = [m for m in _dragged_no_connects(sheet, connectors)
                           if m[0] not in removed_uids]
        except (OSError, ValueError, KeyError) as e:
            not_dragged = [f"(sheet not read: {e})"]
    # no-connects on the pins of moved connectors follow them too
    for uid, dx, dy in dragged_ncs:
        lines.append(_spec_line("MOVEOBJ", uid, dx, dy))
    for rr in [*(reroutes or []), *dragged]:
        pts = _wire_points(rr)
        if pts is None:
            return json.dumps(
                {
                    "success": False,
                    "error": f"reroute needs an even count of >=4 coords: {rr}",
                }
            )
        des_pos, com_pos = _wire_label_positions(rr, pts)
        lines.append(
            _spec_line(
                "REROUTE",
                str(rr.get("designator", "")).strip(),
                "AT",
                *des_pos,
                *com_pos,
                *pts,
            )
        )

    try:  # after every record that places, moves or removes a wire or splice
        tap_records = placement.tap_records(taps or [], [_spec_fields(line) for line in lines])
    except ValueError as e:
        return json.dumps({"success": False, "error": str(e)})
    lines.extend(_spec_line(*r) for r in tap_records)

    lengths = LengthPlan()
    for i, nc in enumerate(no_connects or []):
        nc_name = nc.get("name") or nc.get("designator") or f"NC{i + 1}"
        lines.append(
            _spec_line(
                "NOCONNECT",
                int(nc.get("x", 0)),
                int(nc.get("y", 0)),
                nc_name,
                "1" if nc.get("show_name", False) else "0",
            )
        )
        try:
            lengths.add_placed(int(nc.get("x", 0)), int(nc.get("y", 0)), str(nc_name), nc)
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)})

    try:
        for nl in labels or net_labels or []:
            line = _label_line(nl)
            if line:
                lines.append(line)
        lines.extend(_note_lines(notes, note_updates, move_objects))
    except ValueError as e:
        return json.dumps({"success": False, "error": str(e)})

    for r in rectangles or []:
        lines.append(
            _spec_line(
                "RECTANGLE",
                int(r.get("x1", 0)),
                int(r.get("y1", 0)),
                int(r.get("x2", 0)),
                int(r.get("y2", 0)),
                int(r.get("line_width", 2)),
                int(r.get("color", 16711935)),
                int(r.get("area_color", 11599871)),
            )
        )

    for p in parts or []:
        lines.append(
            _spec_line(
                "PART",
                str(p.get("designator", "")).strip(),
                str(p.get("symbol_library", "")).strip(),
                str(p.get("symbol", "")).strip(),
                int(p.get("x", 0)),
                int(p.get("y", 0)),
                int(p.get("orientation", 0)),
                "1" if p.get("mirror", False) else "0",
                str(p.get("comment", "")).strip(),
                str(p.get("description", "")).strip(),
                str(p.get("footprint", "")).strip(),
            )
        )
        for pk, pv in _param_pairs(p.get("parameters")):
            lines.append(_spec_line("PARTPARAM", pk, pv))

    for wu in wire_updates or []:
        w_des = str(wu.get("designator", "")).strip()
        for pk, pv in _param_pairs(wu.get("parameters")):
            lines.append(_spec_line("UPDATE_WIREPARAM", w_des, pk, pv))
        for pk in wu.get("blank_parameters") or []:
            lines.append(_spec_line("UPDATE_WIREPARAM", w_des, str(pk), ""))
        for pk in wu.get("delete_parameters") or []:
            lines.append(_spec_line("DELETE_WIREPARAM", w_des, str(pk)))
        line = _wire_color_line(w_des, wu)
        if line:
            lines.append(line)
        try:
            lines.extend(_wire_extra_lines(w_des, wu))
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)})

    crimp_parts = []
    for cc in cavity_crimps or []:
        terminal = str(
            cc.get("terminal")
            or cc.get("crimp")
            or cc.get("crimp_part_number")
            or cc.get("part_number")
            or ""
        ).strip()
        if terminal:
            crimp_parts.append({**cc, "type": 0, "part_number": terminal})
        elif cc.keys() & LENGTH_KEYS:
            crimp_parts.append({**cc, "type": 0, "part_number": ""})  # refused below
    try:
        for part in crimp_parts + list(cavity_parts or []):
            lengths.add_part(
                str(part.get("connector", "")).strip(),
                str(part.get("pin") or part.get("cavity", "")).strip(),
                part,
                _cavity_type(part.get("type")) == 0,
                str(part.get("part_number") or part.get("terminal") or "").strip(),
            )
        if termination_lengths or lengths.asked():
            sheet = SheetInCall(
                parse_wirdoc(str(Path(document_path).resolve())),
                designator_updates or [],
                [_spec_fields(line)[1:] for line in lines if line.startswith("REMOVE|")],
                clear_existing,
            )
            lengths.add_existing(termination_lengths or [], sheet)
            names = {str(c.get("designator", "")).strip().upper() for c in new_connectors or []}
            lengths.check_targets(sheet, names, copies=bool(copy_objects))
    except (ValueError, OSError, KeyError) as e:
        return json.dumps({"success": False, "error": str(e)})
    lines.extend(_spec_line(*r) for r in lengths.records_before())
    for cp in crimp_parts + list(cavity_parts or []):
        conn_des = str(cp.get("connector", "")).strip()
        pin_des = str(cp.get("pin") or cp.get("cavity", "")).strip()
        cav_type = _cavity_type(cp.get("type"))
        if cav_type is None:
            return json.dumps(
                {
                    "success": False,
                    "error": f"unknown cavity part type {cp.get('type')!r}; "
                    f"use one of {sorted(CAVITY_TYPES)}",
                }
            )
        if conn_des and pin_des:
            if cav_type == 0:
                try:
                    cp = _checked_crimp_lengths(cp, f"{conn_des}.{pin_des}")
                except ValueError as e:
                    return json.dumps({"success": False, "error": str(e)})
                named = lengths.crimp_parameters(conn_des, pin_des)
                if named and _part_fields(cp)[0]:
                    cp = {**cp, "parameters": {**cp["parameters"], **named}}
            lines.append(
                _spec_line("CAVITYPART", conn_des, pin_des, cav_type, *_part_fields(cp))
            )

    for ap in associated_parts or []:
        owner = str(ap.get("owner") or ap.get("connector") or "").strip()
        if not owner:
            continue
        if ap.get("part") not in (None, ""):
            try:
                part = _part_id(ap["part"])
            except ValueError as e:
                return json.dumps({"success": False, "error": str(e)})
            lines.append(_spec_line("ASSOCPARTP", owner, part, *_part_fields(ap)))
        else:
            lines.append(_spec_line("ASSOCPART", owner, *_part_fields(ap)))

    try:
        so_far = [_spec_fields(line) for line in lines]
        placed_twists, twist_data = placement.areas("twist", twists or [], so_far)
        placed_shields, shield_data = placement.areas("shield", shields or [], so_far)
        placed_cables, cable_data = placement.areas("cable", cables or [], so_far)
    except ValueError as e:
        return json.dumps({"success": False, "error": str(e)})
    # from here on only those with a rectangle
    twists, shields, cables = (
        [entry for entry, _, _ in placed] for placed in (placed_twists, placed_shields, placed_cables)
    )
    for t, before, after in placed_twists:
        lines.extend(_spec_line(*r) for r in before)
        lines.append(
            _spec_line(
                "TWIST", *_rect(t), _rotation(t), str(t.get("designator", "")).strip()
            )
        )
        lines.extend(_keep_aspect_line(t))
        lines.extend(_spec_line(*r) for r in after)

    for sh, before, after in placed_shields:
        style = sh.get("style", 0)  # "": as it is
        if style != "" and not isinstance(style, int):
            style = SHIELD_STYLES.get(str(style).strip().lower())
        if style not in (0, 1, ""):
            return json.dumps(
                {
                    "success": False,
                    "error": f"unknown shield style {sh.get('style')!r}; "
                    f"use one of {sorted(SHIELD_STYLES)}",
                }
            )
        lines.extend(_spec_line(*r) for r in before)
        lines.append(
            _spec_line(
                "SHIELD",
                *_rect(sh),
                _rotation(sh),
                style,
                str(sh.get("designator", "")).strip(),
            )
        )
        lines.extend(_keep_aspect_line(sh))
        lines.extend(_spec_line(*r) for r in after)

    for cb, before, after in placed_cables:
        lines.extend(_spec_line(*r) for r in before)
        fields = [
            "CABLE",
            *_rect(cb),
            _rotation(cb),
            str(cb.get("designator", "")).strip(),
            str(cb.get("comment", "")).strip(),
            str(cb.get("part_number", "")).strip(),
            str(cb.get("source_library", "")).strip(),
        ]
        for pk, pv in _param_pairs(cb["parameters"]):
            fields.extend([pk, pv])
        lines.append(_spec_line(*fields))
        lines.extend(_keep_aspect_line(cb))
        lines.extend(_spec_line(*r) for r in after)
    lines.extend(_spec_line(*r) for r in twist_data + shield_data + cable_data)

    for wb in wire_breaks or []:
        x, y = int(wb.get("x", 0)), int(wb.get("y", 0))
        style_key = wb.get("style", wb.get("direction"))
        style: Any = ""
        if style_key is not None:
            style = (
                style_key
                if style_key in (0, 1)
                else WIRE_BREAK_STYLES.get(str(style_key).strip().lower())
            )
            if style is None:
                return json.dumps(
                    {
                        "success": False,
                        "error": f"unknown wire break style/direction {style_key!r}; "
                        f"use one of {sorted(WIRE_BREAK_STYLES)}",
                    }
                )
        orientation: Any = wb.get("orientation")
        if orientation is None and wb.get("direction") is not None:
            orientation = _wire_break_orientation(x, y, document_path, wires)
        orientation = "" if orientation is None else int(orientation) % 4
        extra = [style, orientation] if (style, orientation) != ("", "") else []
        lines.append(_spec_line("WIREBREAK", x, y, *extra))

    for lu in label_updates or []:
        lines.append(
            _spec_line(
                "LABELTEXT",
                int(lu.get("x", 0)),
                int(lu.get("y", 0)),
                str(lu.get("text", "")),
                str(lu.get("new_text", "")),
            )
        )
    if relink:
        lines.append("RELINK")

    if any(cu.get("component_kind") is not None for cu in component_updates or []):
        try:
            sheet = SheetInCall(
                placement.sheet,
                designator_updates or [],
                [_spec_fields(line)[1:] for line in lines if line.startswith("REMOVE|")],
                clear_existing,
            )
            names = {str(c.get("designator", "")).strip().upper() for c in new_connectors or []}
            kind_records = placement.kind_records(
                component_updates, sheet.connectors, names, bool(copy_objects)
            )
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)})
        lines.extend(_spec_line(*r) for r in kind_records)
    for cu in component_updates or []:
        c_des = str(cu.get("designator", "")).strip()
        for pk, pv in _param_pairs(cu.get("parameters")):
            lines.append(_spec_line("UPDATE_COMPPARAM", c_des, pk, pv))
        for pk in cu.get("blank_parameters") or []:
            lines.append(_spec_line("UPDATE_COMPPARAM", c_des, str(pk), ""))
        for pk in cu.get("delete_parameters") or []:
            lines.append(_spec_line("DELETE_COMPPARAM", c_des, str(pk)))
        for key, text in (("show_comment", "Comment"), ("show_designator", "Designator")):
            if cu.get(key) is not None:
                hide = "0" if cu[key] else "1"
                lines.append(_spec_line("COMP_TEXTVIS", c_des, text, hide))
    lines.extend(_spec_line(*r) for r in lengths.records_after())
    if "RELINK" not in lines and not taps:
        try:
            if existing_taps_need_reload(placement, [_spec_fields(line) for line in lines]):
                lines.append("RELINK")
        except ValueError as e:
            logger.warning(f"taps of the sheet not checked: {e}")

    too_old = altium_too_old({line.split("|", 1)[0] for line in lines})
    if too_old:
        return json.dumps({"success": False, "error": "; ".join(too_old)})

    # Spec file and command under one hold of the bridge: another server
    # process must not replace the spec between writing and running it
    try:
        async with altium_bridge.exclusive():
            HARNESS_SPEC_FILE.parent.mkdir(parents=True, exist_ok=True)
            write_altium_text(HARNESS_SPEC_FILE, "\n".join(lines) + "\n")
            response = await altium_bridge._execute_command_locked(
                "add_harness_wiring", {}
            )
    except TimeoutError as e:
        response = {"success": False, "error": str(e)}
    if not response.get("success", False):
        return json.dumps(
            {"success": False, "error": response.get("error", "unknown error")}
        )

    result = response.get("result", {})
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return result
    if (
        isinstance(result, dict)
        and result.get("saved")
        and (twists or shields or cables or wire_breaks)
    ):
        _check_harness_links(
            result, document_path, twists, shields, cables, wire_breaks
        )
    vis = _text_visibility_requests(component_updates)
    if isinstance(result, dict) and result.get("saved") and vis and document_path:
        _check_text_visibility(result, document_path, vis)
    if isinstance(result, dict) and (sheet_template or sheet_style):
        _check_sheet_template(result, document_path, template_path, sheet_style)
    if isinstance(result, dict) and result.get("saved") and lengths.asked():
        _check_termination_lengths(result, document_path, lengths)
    if isinstance(result, dict) and result.get("saved") and placement.asked():
        _check_placement(result, placement)
    if isinstance(result, dict) and dragged_ncs:
        result["no_connects_dragged"] = len(dragged_ncs)
    if isinstance(result, dict) and (dragged or not_dragged):
        result["wires_dragged"] = sorted(r["designator"] for r in dragged)
        if not_dragged:
            result["wires_not_dragged"] = not_dragged
            result.setdefault("warnings", []).append(
                "wires_not_dragged: their designator is not unique on the sheet (or the "
                "sheet could not be read); their ends stay where they were: reroute them"
            )
    return json.dumps(result, indent=2)


def _check_termination_lengths(result: dict, document_path: str, lengths: LengthPlan) -> None:
    """Report the lengths the saved sheet has; fail when one is not as asked."""
    try:
        read, wrong, warnings = lengths.check(parse_wirdoc(str(Path(document_path).resolve())))
    except (OSError, ValueError, KeyError) as e:
        read, wrong = {}, ["termination_lengths"]
        warnings = [f"could not read the lengths back from the saved sheet: {e}"]
    result["termination_lengths"] = read
    if wrong:
        result["success"] = False
        result.setdefault("not_found", []).extend(wrong)
    if warnings:
        result.setdefault("warnings", []).extend(warnings)


def _check_placement(result: dict, placement: PlacementPlan) -> None:
    """Report the taps, turned connectors, component types, twist / shield / cable data
    and length unit the saved sheet has; fail when one is not as asked."""
    try:
        read, wrong, warnings = placement.check()
    except (OSError, ValueError, KeyError) as e:
        read, wrong = {}, ["saved_sheet"]
        warnings = [f"could not read the changes back from the saved sheet: {e}"]
    result.update(read)
    if wrong:
        result["success"] = False
        result.setdefault("not_found", []).extend(wrong)
    if warnings:
        result.setdefault("warnings", []).extend(warnings)


def _check_sheet_template(
    result: dict, document_path: str, template_path: Path | None, sheet_style: str | None
) -> None:
    """Read the saved sheet's template back: report it, fail when a requested
    template is not the one saved, and warn when only the size changed."""
    try:
        saved = sheet_template_file(document_path)
    except (OSError, ValueError, KeyError) as e:
        result.setdefault("warnings", []).append(f"could not read the sheet template: {e}")
        return
    if template_path is not None:
        applied = saved is not None and (
            os.path.normcase(os.path.normpath(saved))
            == os.path.normcase(os.path.normpath(str(template_path)))
        )
        result["sheet_template"] = {
            "requested": str(template_path),
            "saved": saved,
            "applied": applied,
        }
        if not applied:
            result["success"] = False
            result.setdefault("not_found", []).append(f"sheet_template:{template_path}")
    elif sheet_style and saved:
        result.setdefault("warnings", []).append(
            f"sheet_style changed only the sheet size; the template {saved!r} keeps its "
            "graphics (title block, borders) where they were. Pass sheet_template with a "
            "template of the new size."
        )


def _text_visibility_requests(component_updates: list | None) -> dict[str, dict[str, bool]]:
    """{connector designator: {"comment" / "designator": hidden}} asked by
    component_updates' show_comment / show_designator."""
    out: dict[str, dict[str, bool]] = {}
    for cu in component_updates or []:
        for key, text in (("show_comment", "comment"), ("show_designator", "designator")):
            if cu.get(key) is not None:
                des = str(cu.get("designator", "")).strip()
                out.setdefault(des, {})[text] = not cu[key]
    return out


def _check_text_visibility(
    result: dict, document_path: str, wanted: dict[str, dict[str, bool]]
) -> None:
    """Compare the saved connectors' Comment / Designator visibility with what was
    asked; a difference goes to not_found and fails the call."""
    try:
        data = parse_wirdoc(Path(document_path).resolve())
    except Exception as e:  # noqa: BLE001 - report, never fail the write
        result.setdefault("warnings", []).append(f"text visibility not verified: {e}")
        return
    parts: dict[str, list[dict]] = {}
    for c in data.get("connectors", []):
        parts.setdefault(c.get("designator", ""), []).append(c)
    misses = result.setdefault("not_found", [])
    for des, texts in wanted.items():
        for text, hidden in texts.items():
            for c in parts.get(des, []):
                if c.get(f"{text}_hidden", False) != hidden:
                    misses.append(
                        f"connector_text:{des}.{text} still {'shown' if hidden else 'hidden'}"
                    )
                    result["success"] = False
                    break


def _check_harness_links(
    result: dict,
    document_path: str,
    twists: list | None,
    shields: list | None,
    cables: list | None,
    wire_breaks: list | None,
) -> None:
    """Read the links Altium computed back from the saved file into
    result["links"]; a rectangle linking no wire or a break on no wire goes to
    not_found (and success becomes false)."""
    try:
        data = parse_wirdoc(Path(document_path).resolve())
    except Exception as e:  # noqa: BLE001 - report, never fail the write
        result.setdefault("warnings", []).append(f"links not verified: {e}")
        return
    misses = result.setdefault("not_found", [])
    links: dict[str, list] = {}

    for kind, items in (("twist", twists), ("shield", shields), ("cable", cables)):
        for item in items or []:
            obj = saved_area(data.get(f"{kind}s", []), item, by_name=kind == "cable")
            label = f"{kind}@{','.join(str(v) for v in _rect(item))}"
            if obj is None or not obj["wires"]:
                misses.append(f"{label} (links no wire)")
            entry = {"rect_mils": _rect(item), "wires": obj["wires"] if obj else []}
            if obj and obj.get("designator"):
                entry["designator"] = obj["designator"]
            if kind == "shield" and obj:
                entry["drain_wires"] = obj["drain_wires"]
                pin = obj.get("pin")
                entry["pin_mils"] = [pin["x"] * 10, pin["y"] * 10] if pin else None
            if kind == "cable":
                entry["designator"] = item.get("designator", "")
            if item.get("another") and obj:
                entry["unique_id"] = obj["unique_id"]
            links.setdefault(f"{kind}s", []).append(entry)

    breaks = {(b["x"], b["y"]): b for b in data.get("wire_breaks", [])}
    for wb in wire_breaks or []:
        x, y = int(wb.get("x", 0)), int(wb.get("y", 0))
        brk = breaks.get((x / 10, y / 10))
        if brk is None or not brk["wire"]:
            misses.append(f"wire_break@{x},{y} (no wire end there)")
        links.setdefault("wire_breaks", []).append(
            {"at_mils": [x, y], "wire": brk["wire"] if brk else None}
        )
    result["links"] = links
    if misses:
        result["success"] = False


HARNESS_LAYOUT_SPEC_FILE = EXCHANGE_DIR / "harness_layout_spec.txt"


@_tool()
async def edit_harness_layout(
    ctx: Context,
    document_path: str = "",
    connectors: list | None = None,
    connection_points: list | None = None,
    bundles: list | None = None,
    coverings: list | None = None,
    layout_labels: list | None = None,
    delete: list | None = None,
    wires: list | None = None,
    dry_run: bool = False,
    notes: list | None = None,
    note_updates: list | None = None,
    move_objects: list | None = None,
    copy_region: list | None = None,
    merge_bundles: list | None = None,
    flat_layout: dict | None = None,
    rerender_views: list | str | None = None,
    wire_sides: dict | None = None,
    wire_side_column: str = WIRE_SIDE_COLUMN,
    allow_closed_beta_loss: bool = False,
    length_unit: str | None = None,
    sheet_style: str | None = None,
) -> str:
    """
    Create, move, edit and delete objects on a Harness Layout Drawing (.LdrDoc): connectors
    (including their physical / symbol view), connection points, bundles, coverings, layout
    labels and wire lengths.

    Objects are named by designator (unnamed ones by the unique_id get_harness_data reports)
    and edited in place, so their links to the wiring diagram survive. A designator several
    objects share (unannotated "B?" bundles, "CP?" points) is refused: give "unique_id"
    (with or without the designator). Coordinates are true
    mils (as get_harness_data reports them), lengths mm, orientations degrees
    (0, 90, 180, 270). Omitted fields keep their value. An entry with a key its list does
    not take is refused before anything is written; the error lists the accepted keys.

    Altium connects bundle ends to the connection points under them when it loads a drawing,
    so after a geometry change the tool saves, closes, reopens and saves the drawing again
    ("reloaded": true; the undo history is lost), then reads it back: "bundles" lists each
    bundle the call drew or moved with its ends and lengths, "problems" what did not connect
    or lost a connection (success is false then), "unrouted_wires" the wires with no bundle
    path between the connection points of their two ends ("newly_unrouted_wires": those
    this call left without one). The wires of a twist are routed together: twisted wires
    whose routes share no bundle are all unrouted ("unrouted_reasons" says so); give them a
    common bundle before they part.

    Args:
        document_path (str): Target .LdrDoc. Required.
        connectors (list): Move / turn / mirror connectors, e.g.
            [{"designator": "P5", "x": 22900, "y": 8900, "orientation": 270, "mirrored": True}].
            The connector's own connection point (CP_P5) follows with the same offset, turned
            with the connector, unless it is given a position in connection_points or here as
            "connection_point": {"x": ..., "y": ...}; bundles on it follow too.
            "view": "physical" shows the connector as a picture of its footprint's 3D model
            (top view, 50 mm box, turned with the connector), "symbol" as its schematic
            symbol, e.g. [{"designator": "P2", "view": "physical"}]. As Altium's Properties
            panel does, "symbol" hides the connector's views and "physical" shows them again.
            A connector that has never had a rendered view gets a new one: Altium renders
            the picture only after loading the project from disk, so after saving the edits
            the tool closes and reopens the whole harness project (its other tabs close too)
            and then updates the connector from its library, each in a script run of its own
            (in one run Altium raised a .NET error) (as changing its part does: database parameters are refreshed,
            its pins in the layout get new UniqueIDs, wires stay linked; a connector split
            over several connection points stays split, see rerender_views). Refused, with
            nothing rendered, while a document or a project file that reload closes has
            unsaved changes. A new view's side and zoom are Altium's defaults (change them
            in Altium).
            "view_rotation": degrees (any angle, counter-clockwise) turns the connector's
            physical views by that free angle, as the Properties panel's Model Rotation
            does (Altium 26.12+; refused on an older Altium), e.g. [{"designator": "P2",
            "view_rotation": 30}]; it is added to the connector's own orientation.
            get_harness_data reports views[].rotation_angle.
        rerender_views (list | str): Render the shown physical view of existing connectors
            again from their library part, e.g. ["P2", "J4"], "empty" (every connector
            whose stored picture shows no part: get_harness_data empty_physical_views) or
            "all" (every connector showing a physical view). The view keeps its side,
            rotation and zoom; no project reload. As a part change does, it refreshes the
            connector's database parameters and gives its layout pins new UniqueIDs: the
            tool then gives the connection points their pins back in a run of its own, a
            split connector's by part and designator. Refused before anything is written
            when its split could not be restored for certain (pins that cannot be told
            apart, or a point naming pins that are gone).
            The result's "views_rerendered" lists the connectors with a new picture that
            shows their part; one still empty fails the call ("problems").
        connection_points (list): New or existing connection points, e.g.
            [{"designator": "CP1", "x": 12000, "y": 12000, "style": "circle",
              "show_name": True, "orientation": 0, "objects": ["SP1"],
              "designator_pos": [12200, 12400]}].
            style is "circle", "square" or "insulator". show_name shows or hides the
            name (its Designator text). "objects" are connectors, splices or
            no-connects (a free wire end) to hold here (taken from the connection point holding
            them); "release" removes held ones; "new_designator" renames. A wire is routed
            through the bundles between the connection points holding its two ends, so every
            splice and wire-end no-connect needs one. "pins" puts one connector on several
            points (its wires leave in several branches): {"designator": "CP2", "pins":
            {"P3": ["1", "2"]}} makes CP2 hold exactly these pins of P3, taken from the points
            holding them; "all" takes every pin, which ends a split. Pins are named as
            get_harness_data lists them per point ("2:1" = pin 1 of part 2, where parts share
            a designator). A split connector in "objects" is refused unless its pins are named
            there too; a bundle to it names the point. Pins left on no point are a warning, a
            wired one is a problem. "shields" are shields with connection (style 1) to hold
            here, taken from any other point, "release" removes one: without a point its drain
            wire only follows a route shared by all the shield's wires, else it is unrouted.
            "parameters" {name: value} adds or changes
            parameters (new ones hidden), "blank_parameters" [names] empties, "delete_parameters"
            [names] removes them, e.g. {"designator": "CP1", "parameters": {"Shrink Length":
            "25 mm"}}. Comment and Description are refused: Altium drops them from a connection
            point when it loads the drawing. Each is checked in the saved file. Moving a
            connection point moves the ends of its bundles (a straight end segment stays
            straight).
        bundles (list): New or existing bundles, e.g.
            [{"designator": "B1", "from": "CP_J1", "to": "CP1", "via": [[12000, 17300]],
              "length_mm": 254, "show_break_symbol": True, "line_width": 2, "comment": ""}].
            from/to are connection points (or connectors, meaning their own connection
            point); via are the bend points between them. Instead of from/to/via, "points"
            [x1, y1, x2, y2, ...] with both ends exactly on connection points. "length_mm":
            a number sets the physical length manually, None returns it to the drawn length.
            New bundles without a designator are named B<n>. A new bundle's name and length
            go to the middle of its longest segment (above / below a horizontal one, right
            of any other) unless "texts" places them; Altium would leave them at the sheet
            origin. Drawing a bundle across a connection point does not split it: give one
            bundle per span. "segment_view" (Altium 26.12+, refused on older builds): the
            bundle's segment view, the cross-section of its wires: true shows it (Altium
            puts a new one at the bundle's middle), false removes it, or {"x": mils,
            "y": mils, "zoom": 1.5} places and scales it (shown). get_harness_data reports
            each bundle's segment_view (x, y in mils, zoom).
        coverings (list): New or existing coverings (sleeves, tape, tubes) on bundles, e.g.
            [{"designator": "COV1", "bundles": ["B1", "B2"], "part_number": "...",
              "source_library": "my.DbLib", "thickness": 3,
              "start_offset_mm": -10, "end_offset_mm": 0}].
            Offsets are from the ends of the covered bundles: negative insets the covering,
            positive extends it past the end. Altium starts a covering at the LEFTMOST
            outer end of its covered chain (smallest x; on a tie the upper one), whatever
            order the bundles were drawn in: get_harness_data reports each covering's
            start_at / end_at connection points; inset the connector end with the
            offset of that side. "bundles" replaces the covered bundles.
            "covering_type" (tubing, corrugated_tubing, spiral_wrap, tape, braiding) and
            "closure_type" (standard, slit, shrinkable) set what Altium 26.12+ draws and
            lists for it (refused on an older Altium); a new covering is tubing, standard.
            get_harness_data reports both for every covering.
            Drawing: "fill_color", "border_color" (TColor), "border" (smallest, small,
            medium, large), "transparent" (bool), e.g. {"designator": "COV1",
            "covering_type": "braiding", "fill_color": 192} for a red weave: the type gives
            the pattern, drawn in exactly the fill colour.
            "component_kind": "standard_no_bom" leaves it out of the BOM, "standard" lists it.
        layout_labels (list): New or existing layout labels, e.g.
            [{"designator": "L1", "text": "LABEL", "x": 10000, "y": 17300,
              "orientation": 0, "alignment": 1, "show_only_first_line": False,
              "part_number": "...", "source_library": "..."}].
            "component_kind" as for coverings.
        delete (list): Designators / unique ids of bundles, coverings, layout labels or
            connection points (which must hold nothing) to remove.
        wires (list): Fixed total wire lengths, e.g. [{"designator": "W1", "length_mm": 520}];
            None returns the wire to the length of its bundle route. Altium shows a fixed
            length as length type "MCAD CoDesigner" and no longer follows bundle changes.
            A jumper (both ends in one connection point) always ends as a user length.
        dry_run (bool): Only validate and return the spec records.

    Texts: every connector, connection point, bundle, covering and layout label takes
    "texts" to place or hide its texts, e.g. {"designator": "B1", "texts": {"designator":
    [3500, 15030], "length": [3380, 14880], "comment": {"hidden": True}}}: name -> [x, y]
    (mils, the text's bottom-left corner) or {"x", "y", "hidden", "justification"}. Names
    are Altium's (Designator, Comment, a bundle's Length, or a parameter name such as a
    connector's PartNumber, shown with "hidden": False), any case. Positions are absolute
    and applied after the call's moves. A placed text is justified bottom-left, so x, y is
    its bottom-left corner, unless "justification" names the corner or edge x, y is:
    bottom_left, bottom_center, bottom_right, center_left, center, center_right, top_left,
    top_center or top_right (mirroring an object turns its texts' left into right).
    get_harness_data reports each object's texts (mils) with their justification.

    Altium routes a wire through the bundles only from pins a connection point holds by
    UniqueID. An update from the library, and Altium's own import, give pins new UniqueIDs
    and leave the old ones in the connection points, so no wire gets routed. Every call
    repairs that ("connection_point_pins_synced"); a call with only document_path does just
    the repair. A split connector gets its pins back point by point, never all on one point;
    when the saved drawing no longer tells which point held them they stay unassigned (name
    them with "pins"). get_harness_data lists each connector's "unassigned_pins".

    Wire lengths for the fabrication drawing: a wire's length is the sum of the physical
    lengths of the bundles on its route (bundle "length_mm", independent of the drawn
    length) plus its offset, unless a fixed length is set (wires).

    The drawing's own graphics (get_harness_data lists notes, pictures, frames and texts
    with their unique_id):
      notes: new notes, as add_harness_wiring's (corners in mils, text, style_from: the
        unique_id of a note to take colours and font from, or area_color, text_color,
        font, show_border, solid, alignment, word_wrap).
      note_updates: [{"unique_id", "text"?, "x1".."y2"?, <style>}] change a note's text
        (size and style stay), move / resize it.
      move_objects: [{"unique_id", "offset": [dx, dy]}] move notes, pictures, frames,
        texts, lines and polylines (mils); [{"unique_id", "rect": [x1, y1, x2, y2]}] places
        a picture, frame, note or text frame at new corners (moved and resized; keep a
        picture's aspect); [{"unique_id", "points": [x1, y1, ...]}] gives a line or
        polyline (an arrow: "lines" in get_harness_data) new vertices.
      copy_region: [{"region": [x1, y1, x2, y2], "offset": [dx, dy], "types": ["note",
        "picture"], "exclude": [unique ids], "replace_text": {"OLD": "NEW"}}] copy the
        graphics inside the region (all of note, picture, frame, text, text_frame unless
        types narrows it), moved by offset: e.g. the note and picture a neighbouring
        connector has, for a new connector.
      delete also takes their unique ids (connectors and wires are never deleted).
    merge_bundles: [{"connection_point": "CP5"}] or [{"bundles": ["B3", "B4"]}] joins
    the two bundles at a connection point that holds nothing (a bend left by a
    re-branch; a warning names the parameters and parts that go with it): the first stays (designator, comment, texts) and is drawn over both, the
    second and the point are deleted; its length is the sum of both when either was set
    manually, else computed from the drawing; coverings on the second cover the first.

    flat_layout: lay the whole bundle tree out as a flattened (formboard) harness and set
    the physical lengths in the same call, e.g. {"root": "P1", "lengths": {"B1": 170.2,
    "B2": 4.4}}. The trunk (from the root connector along the bundle with the most wires;
    ties: the shorter bundle, as a branch is drawn with its bend) is horizontal, root on the
    left. Every side branch leaves at 45 degrees and runs parallel to the trunk at the
    nearest offset clear of everything placed before it (bundles, connector pictures, their
    texts): branches never cross or overlap, alternate above / below (first_side "up" |
    "down"), leave room for the notes / photos their connector carries (reserve_graphics),
    and turn steeper (60 - 90 degrees) when a 45 degree bend is blocked. Drawn lengths follow the physical ones at one scale
    (mils per mm; default: the trunk fills width_mils, 8000), a branch's bend included, but
    stay >= min_bundle_mils (400), with the break symbol on bundles not drawn to scale.
    lane_spacing (400 mils): least offset between two runs side by side; clearance_mils
    (100) around pictures and texts; min_tail_mils (300): straight end after a branch's
    bend; origin [x, y] (mils) of the root's connection point (default where it is).
    A connector picture counts by the part it shows (the stored view bitmap's non-background
    extent, get_harness_data views[].image.content_half), not its whole square.
    Connectors are turned by quarter turns so their body lies beyond their connection point,
    and a connector whose wire side is known (wire_sides below) so that its wire side faces
    its bundle (report: oriented_by_wire_side; wire_side_unknown: connectors that only kept
    their quarter turn, which can be a quarter turn off);
    their designator goes just above their view picture and the comment / shown parameters
    in rows below it (connector_texts "around", default; "keep": each text keeps its place
    relative to the body, turned with it). Each bundle's designator and length go as a pair
    (designator above, length below) at the first clear place along it (its longest
    straight's middle, then towards its ends, then beside a slanted part); point names
    beside the point, above first (sizes estimated: text_char_mils 60, text_height_mils 100;
    place_texts: False keeps texts). Needs one tree (no loop); explicit connectors /
    connection_points / bundles entries of the same call override the computed ones.
    Graphics (notes, pictures, lines / arrows) travel in clusters (touching within
    group_gap_mils 200: a photo and its inset, an arrow and its note), each with the
    connector (or free wire end) nearest it within attach_mils (6000; 0 = none), or the one
    named in anchors {graphic unique_id: designator}: a cluster keeps its place relative to
    it, turned with a turned connector, an arrow end at it stays on it, a photo the
    connector is drawn on stays under it; connectors reserve their clusters' room while the
    branches are placed (reserve_graphics, True); a cluster still in the way is pushed the
    shortest of four ways (graphics_pushed). center: true moves the whole drawing to the
    middle of its sheet (or [x1, y1, x2, y2] mils: of that area). The result's "flat_layout"
    reports trunk, scale, extent, centered_by_mils and branches_not_clear (branches that
    found no clear lane; placed at their farthest try).

    Wire side: a connector's wires leave one face of the part, and on a layout that face
    belongs at its connection point, facing its bundle. A part's wire side is the direction
    it points in the physical view picture at orientation 0: "+X", "-X", "+Y" or "-Y".
    It is read from the column wire_side_column (default "Layout Wire Side") of the part's
    row in the document's database library (found as sync_harness_library finds it), or
    given in wire_sides ({designator or part number: "+X"}, which wins). flat_layout turns
    connectors with it; after every save the result's "wire_side_check" lists each
    connector (faces, bundle_direction, ok, fix_orientation when wrong), the problems and
    the connectors without a wire side (unknown). A connector this call placed or turned
    whose wire side does not face its bundle makes success false. Altium draws the picture
    unmirrored, turned counter-clockwise by the orientation (plus the view's own
    rotation), and clockwise on a mirrored connector.
    Not supported (Altium's script interface has no setter): wire length offsets
    ("Offset Length", calculated type), user-defined wire lengths and manual wire paths
    (Altium's Assign Objects to Bundle). get_harness_data reports all of them once set in
    Altium (length_type, length_offset, via_bundles, length) and routes wires through
    their assigned bundles.

    allow_closed_beta_loss (bool): Save a drawing holding a dynamic symbol or generic
    component (closed-beta objects) although Altium drops them. Default False: refused,
    a dry run too.

    length_unit (str): The document's length unit: "mm", "cm", "m", "in" or "ft". Altium
    shows lengths in it, takes a bundle length within 0.001 of it from the drawn one as not
    set by hand (the drawn length replaces it: refused, naming the bundles) and reads a wire
    Thickness without a unit in it (refused while a segment view is shown).
    sheet_style (str): Sheet size, e.g. "A3" or "D", as in add_harness_wiring: the
    template's graphics stay where they are.

    Returns:
        str: JSON with success, saved, reloaded, counts (texts_placed, ...), not_found,
             warnings (also when the save dropped 3D models stored in the drawing),
             bundles, problems, unrouted_wires and newly_unrouted_wires;
             view_only when Altium saved nothing because the project is view-only;
             pins_to_give_back (connection_points entries for a next call) when a split
             connector lost pins;
             when a shown physical view stores a picture without its part:
             empty_physical_views, newly_empty_physical_views (a render of this call
             came out empty: success false) and a hint how to re-render.
    """
    if not document_path:
        return json.dumps({"success": False, "error": "document_path is required"})
    doc_path = Path(document_path).resolve()
    if doc_path.suffix.lower() != ".ldrdoc" or not doc_path.exists():
        return json.dumps(
            {"success": False, "error": f"not an existing .LdrDoc: {doc_path}"}
        )
    if errors := unknown_keys({
        "connectors": connectors,
        "connection_points": connection_points,
        "bundles": bundles,
        "coverings": coverings,
        "layout_labels": layout_labels,
        "wires": wires,
        "notes": notes,
        "note_updates": note_updates,
        "move_objects": move_objects,
        "copy_region": copy_region,
        "merge_bundles": merge_bundles,
    }):
        return json.dumps({"success": False, "errors": errors}, indent=2)
    if refusal := _closed_beta_refusal(str(doc_path), allow_closed_beta_loss):
        return refusal
    flat_report = None
    try:
        layout = parse_ldrdoc(doc_path)
        if flat_layout:
            sides, _lib = _layout_wire_sides(doc_path, layout, wire_sides, wire_side_column)
            flat_options = dict(flat_layout)
            flat_options["wire_sides"] = {
                **{d: v["wire_side"] for d, v in sides.items() if "wire_side" in v},
                **(flat_layout.get("wire_sides") or {}),
            }
            new_style = str(sheet_style or "").strip().upper()
            # "center" means the sheet this call leaves
            plan = plan_flat_layout(
                layout if new_style not in SHEET_STYLES else {
                    **layout, "sheet": standard_sheet(new_style, layout.get("sheet_orientation"))
                },
                flat_options,
            )
            flat_report = plan["report"]
            connectors = _merge_items(plan["connectors"], connectors)
            connection_points = _merge_items(plan["connection_points"], connection_points)
            bundles = _merge_items(plan["bundles"], bundles)
            move_objects = (plan.get("move_objects") or []) + list(move_objects or [])
        spec = build_layout_spec(
            layout,
            connectors=connectors,
            connection_points=connection_points,
            bundles=bundles,
            coverings=coverings,
            layout_labels=layout_labels,
            delete=delete,
            wires=wires,
            notes=notes,
            note_updates=note_updates,
            move_objects=move_objects,
            copy_region=copy_region,
            merge_bundles=merge_bundles,
            length_unit=length_unit,
            sheet_style=sheet_style,
        )
    except FlatLayoutError as e:
        return json.dumps({"success": False, "error": f"flat_layout: {e}"})
    except (KeyError, TypeError, ValueError, IndexError) as e:
        return json.dumps({"success": False, "error": f"invalid request: {e!r}"})
    rerender = _rerender_targets(layout, rerender_views, spec["errors"])
    # A render renews the pins' ids: refuse it where a split could not be restored
    view_uids = [r[1] for r in spec["records"] if r[0] == "VIEW" and str(r[3]) == "1"]
    spec["errors"] += [
        spec["render_problems"][uid]
        for uid in dict.fromkeys([*view_uids, *(c["unique_id"] for c in rerender)])
        if uid in spec["render_problems"]
    ]
    spec["errors"] += altium_too_old({r[0] for r in spec["records"]})
    if spec["errors"]:
        return json.dumps(
            {"success": False, "errors": spec["errors"], "warnings": spec["warnings"]},
            indent=2,
        )
    # Every run also repairs the connection points' pin lists (Altium routes
    # wires only from pins a connection point holds), so a call without
    # changes still runs when pins are held by none. Only for connectors a
    # connection point holds: the repair cannot give one in none its pins
    if (
        not spec["records"]
        and not rerender
        and not any(
            c.get("unassigned_pins") and c.get("connection_point") is not None
            for c in layout["connectors"]
        )
    ):
        if rerender_views == "empty":
            return json.dumps(
                {"success": True, "views_rerendered": [], "note": "no empty physical view"}
            )
        return json.dumps({"success": False, "error": "nothing to change"})
    models = embedded_models_warning(layout)
    lines = [_spec_line("DOCUMENT", str(doc_path))]
    records, desc_records = _split_description_records(spec["records"])
    if not records:
        records, desc_records = desc_records, []
    lines += [_spec_line(*rec) for rec in records]
    desc_lines = [lines[0]] + [_spec_line(*rec) for rec in desc_records]
    rerender_uids = [c["unique_id"] for c in rerender]
    # The pins of split connectors by designator, for every run that repairs pins
    memory = [_spec_line(*rec) for rec in spec["pin_memory"]]
    if dry_run:
        lines += [_spec_line("RENDER", uid) for uid in rerender_uids]
        lines += desc_lines[1:]
        return json.dumps(
            {
                "success": True,
                "dry_run": True,
                "records": lines,
                **({"after_reload_records": [_spec_line(*r) for r in spec["after_reload_records"]]}
                   if spec.get("after_reload_records") else {}),
                **({"pin_memory": memory} if memory else {}),
                "warnings": [*spec["warnings"], *([models] if models else [])],
                "expect": spec["expect"],
                **({"flat_layout": flat_report} if flat_report else {}),
            },
            indent=2,
        )

    async def run(spec_lines: list[str]) -> dict[str, Any]:
        """One bridge run; "not_run" when Altium gave no answer."""
        no_repair = ("RELOADPROJECT", "RENDER", "SHOWVIEW")
        if not any(ln.split("|")[0] in no_repair for ln in spec_lines):
            spec_lines = [*spec_lines, *memory]
        write_altium_text(HARNESS_LAYOUT_SPEC_FILE, "\n".join(spec_lines) + "\n")
        response = await altium_bridge._execute_command_locked(
            "edit_harness_layout", {}
        )
        if not response.get("success", False):
            return {
                "success": False,
                "error": response.get("error", "unknown error"),
                "not_run": True,
            }
        out = response.get("result", {})
        if isinstance(out, str):
            try:
                out = json.loads(out)
            except ValueError:
                return {"success": False, "error": out}
        return out

    try:
        async with altium_bridge.exclusive():
            HARNESS_LAYOUT_SPEC_FILE.parent.mkdir(parents=True, exist_ok=True)
            result = await run(lines)
            pending = result.get("render_pending") or []
            repaired = False
            if result.get("saved") and pending:
                # New views render only after a project reload. Altium raised
                # a .NET error when the reload and the rendering ran in the
                # same script run as the edits, so each gets a run of its own.
                # The connectors to render hold no pins meanwhile (rendering one
                # with routed wires raised that error too); the last run, with
                # no records, gives them their pins back.
                steps = [await run([lines[0], _spec_line("RELOADPROJECT")])]
                blank: list[str] = []
                if steps[-1].get("success"):
                    to_render = pending + [u for u in rerender_uids if u not in pending]
                    rerender_uids = []
                    render_steps, blank = await _render_and_show(
                        run, lines[0], doc_path, to_render
                    )
                    steps += render_steps
                    # its last run repairs the pins, unless the first did not save
                    repaired = bool(render_steps[0].get("saved"))
                answered = not steps[-1].get("not_run")
                rendered = sum(s.get("views_rendered", 0) for s in steps)
                result["views_rendered"] = rendered
                result["connection_point_pins_synced"] = result.get(
                    "connection_point_pins_synced", 0
                ) + sum(s.get("connection_point_pins_synced", 0) for s in steps)
                result["not_found"] = result.get("not_found", []) + [
                    miss for s in steps for miss in s.get("not_found", [])
                ]
                result["render_pending"] = [] if rendered and not blank else pending
                result["reloaded"] = bool(steps[-1].get("saved"))
                failed = next((s for s in steps if not s.get("success")), None)
                if failed is not None:
                    result["success"] = False
                    if failed.get("error"):
                        result["error"] = f"views not rendered: {failed['error']}"
                if blank:
                    result["success"] = False
                    result["views_without_part"] = blank
                    result.setdefault("error", _blank_views_error(blank))
            else:
                answered = True
            if result.get("saved") and view_uids and not repaired and answered:
                # The first run took the pins of the connectors to render off their
                # points, and nothing was rendered: give them back all the same
                back = await run([lines[0]])
                result["connection_point_pins_synced"] = result.get(
                    "connection_point_pins_synced", 0
                ) + back.get("connection_point_pins_synced", 0)
                if not back.get("saved"):
                    result["success"] = False
                    result.setdefault(
                        "error", f"pins not given back: {back.get('error', 'not saved')}"
                    )
            if result.get("saved") and rerender_uids:
                # An existing view renders from the library without a project
                # reload; the update leaves the connector's pins out of their
                # connection points, which a run with no records repairs
                steps, blank = await _render_and_show(run, lines[0], doc_path, rerender_uids)
                if blank:
                    result["views_without_part"] = blank
                result["views_rendered"] = result.get("views_rendered", 0) + sum(
                    s.get("views_rendered", 0) for s in steps
                )
                result["connection_point_pins_synced"] = result.get(
                    "connection_point_pins_synced", 0
                ) + sum(s.get("connection_point_pins_synced", 0) for s in steps)
                result["not_found"] = result.get("not_found", []) + [
                    miss for s in steps for miss in s.get("not_found", [])
                ]
                result["reloaded"] = bool(result.get("reloaded")) or any(
                    s.get("reloaded") for s in steps
                )
                failed = next((s for s in steps if not s.get("saved")), None)
                if failed is not None:
                    result["success"] = False
                    result["saved"] = False
                    result["error"] = (
                        f"views not re-rendered: {failed.get('error', 'not saved')}"
                    )
                    if failed.get("view_only"):
                        result["view_only"] = True
            after_reload = spec.get("after_reload_records") or []
            if result.get("saved") and after_reload:
                # Coverings on bundles drawn in this call, once more now that
                # the reload linked those bundles to their connection points
                again = await run([lines[0], *(_spec_line(*rec) for rec in after_reload)])
                result["coverings_refreshed"] = again.get("coverings_updated", 0)
                result["not_found"] = result.get("not_found", []) + list(
                    again.get("not_found", [])
                )
                if not again.get("saved"):
                    result["success"] = False
                    result["saved"] = False
                    result["error"] = (
                        "coverings not refreshed after the reload: "
                        f"{again.get('error', 'not saved')}"
                    )
            if result.get("saved") and len(desc_lines) > 1:
                # Last, in a run that reloads nothing: loading a layout drops
                # the Description parameter of coverings and layout labels
                desc = await run(desc_lines)
                result["parameters_set"] = result.get("parameters_set", 0) + desc.get(
                    "parameters_set", 0
                )
                result["not_found"] = result.get("not_found", []) + list(
                    desc.get("not_found", [])
                )
                if not desc.get("saved"):
                    result["success"] = False
                    result["saved"] = False
                    result["error"] = (
                        f"descriptions not saved: {desc.get('error', 'unknown error')}"
                    )
    except TimeoutError as e:
        result = {"success": False, "error": str(e)}
    # Not saved can mean that a later run failed: an earlier one may have saved
    dropped = [] if result.get("saved") else _dropped_models(layout, str(doc_path))
    if "saved" not in result:
        return json.dumps(
            {
                "success": False,
                "error": result.get("error", "unknown error"),
                **({"warnings": dropped} if dropped else {}),
                **_pins_to_give_back(doc_path, layout, spec["expect"]["pins"]),
            }
        )
    result.update(_pins_to_give_back(doc_path, layout, spec["expect"]["pins"]))
    if spec["warnings"]:
        result["warnings"] = spec["warnings"]
    if dropped:
        result["warnings"] = [*result.get("warnings", []), *dropped]
    if flat_report:
        result["flat_layout"] = flat_report
    if result.get("saved"):
        try:
            after = parse_ldrdoc(doc_path)
        except Exception as e:  # noqa: BLE001 - report, never fail the write
            result.setdefault("warnings", []).append(f"not verified: {e}")
        else:
            models = embedded_models_warning(layout, after)
            if models:
                result.setdefault("warnings", []).append(models)
            problems, found = check_layout(after, spec["expect"], before=layout)
            result["bundles"] = found
            if sheet_style:
                _check_sheet_template(result, str(doc_path), None, sheet_style)
            # The routes reported come from the saved file: check them against
            # Altium's own bundle content (user requirement, D14)
            result["bundle_check"] = await _altium_bundle_check(doc_path, after)
            problems = problems + [
                f"bundle content differs from Altium's: {m}"
                for m in result["bundle_check"].get("mismatches", [])
            ]
            result["unrouted_wires"] = after["unrouted_wires"]
            result["newly_unrouted_wires"] = sorted(
                set(after["unrouted_wires"]) - set(layout["unrouted_wires"])
            )
            reasons = unrouted_reasons(after)
            if reasons:
                result["unrouted_reasons"] = reasons
            empty = _empty_views_report(layout, after)
            if empty:
                result.update(empty)
                if empty.get("newly_empty_physical_views"):
                    problems = problems + [
                        f"physical view rendered without its part: {d}"
                        for d in empty["newly_empty_physical_views"]
                    ]
            if rerender:
                done, still = _rerender_report(rerender, after)
                result["views_rerendered"] = done
                problems = problems + [
                    f"physical view not re-rendered with its part: {d}" for d in still
                ]
            if desc_records:
                problems = problems + [
                    f"Description not in the saved file: {who}"
                    for who in _missing_descriptions(after, desc_records)
                ]
                result.setdefault("warnings", []).append(DESCRIPTION_VOLATILE_WARNING)
            # every connector's wire side against its bundle; a wrong one this call
            # placed or turned is a problem, any other a warning
            sides = _wire_side_report(doc_path, after, wire_sides, wire_side_column)
            result["wire_side_check"] = sides
            touched = {str(c.get("designator") or "") for c in connectors or []}
            for row in sides["connectors"]:
                if row["ok"]:
                    continue
                line = next(p for p in sides["problems"] if p.startswith(f"{row['designator']}:"))
                if row["designator"] in touched:
                    problems = problems + [f"wire side: {line}"]
                else:
                    result.setdefault("warnings", []).append(f"wire side: {line}")
            result.setdefault("warnings", []).extend(
                f"wire side: {p}" for p in sides["problems"] if "is not +X" in p
            )
            if not result["warnings"]:
                del result["warnings"]
            if problems:
                result["problems"] = problems
                result["success"] = False
    return json.dumps(result, indent=2)


def _pins_to_give_back(
    doc_path: Path, before: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any]:
    """{"pins_to_give_back": connection_points entries} when the call changed the pins
    in the saved drawing and the split connectors' are not on their points, else {}
    (nothing written: the drawing still has them). "pins_to_give_back_notes" names
    the pins several points held."""
    if not expected:
        return {}
    try:
        now = parse_ldrdoc(doc_path)
    except Exception:  # noqa: BLE001 - the caller reports an unreadable file
        return {}
    was, held = held_pins(before), held_pins(now)
    if all(was.get(c) == held.get(c) for c in expected) or not check_pins(now, expected):
        return {}
    names = {c["unique_id"]: c["designator"] for c in before["connectors"]}
    notes = [n for c, points in expected.items() for n in double_note(names.get(c, c), points)]
    return {
        "pins_to_give_back": pins_argument(expected),
        **({"pins_to_give_back_notes": notes} if notes else {}),
    }


def _layout_wire_sides(
    doc_path: Any,
    layout: dict[str, Any],
    overrides: dict | None = None,
    column: str = WIRE_SIDE_COLUMN,
) -> tuple[dict[str, dict[str, str]], str | None]:
    """Each layout connector's wire side ({designator: {"wire_side" | "invalid",
    "source"}}): overrides by designator or part number, then the part's row in the
    document's database library (column), and the library's path."""
    library, lib_path = None, None
    try:
        found = find_dblib(Path(doc_path).resolve())
        if found:
            library, lib_path = load_dblib(found), str(found)
    except (OSError, ValueError, configparser.Error):
        library = None
    return wire_sides_for(layout, library, column, overrides), lib_path


def _wire_side_report(
    doc_path: Any,
    layout: dict[str, Any],
    overrides: dict | None = None,
    column: str = WIRE_SIDE_COLUMN,
) -> dict[str, Any]:
    """check_wire_sides on a parsed layout, with the library it read and the column."""
    sides, lib_path = _layout_wire_sides(doc_path, layout, overrides, column)
    report = check_wire_sides(layout, sides)
    report["column"] = column
    report["dblib"] = lib_path
    return report


async def _altium_bundle_check(doc_path: Any, layout: dict[str, Any]) -> dict[str, Any]:
    """Compare the wires each bundle carries in parse_ldrdoc output with what
    Altium itself routes through it (read-only bridge command; a closed drawing
    is opened and closed again). Never raises."""
    import main  # defined after main imports this module

    try:
        res, err = await main._bridge_json("layout_bundle_content", {"document_path": str(doc_path)})
    except Exception as e:  # noqa: BLE001 - a check, never fail the caller
        return {"checked": False, "error": str(e)}
    if res is None or not res.get("success") or not isinstance(res.get("bundles"), list):
        return {"checked": False, "error": err or (res or {}).get("error", "no reply")}
    problems = compare_bundle_content(layout, res["bundles"])
    lengths_checked, length_problems = compare_wire_lengths(
        layout, res.get("wire_lengths") or []
    )
    problems = problems + length_problems
    out: dict[str, Any] = {"checked": True, "bundles": len(res["bundles"]),
                           "wire_lengths": lengths_checked, "matches": not problems}
    if res.get("modified"):
        out["note"] = ("the drawing has unsaved changes in Altium: the saved file was "
                       "compared with Altium's memory")
    if problems:
        out["mismatches"] = problems
    return out


async def _altium_wire_pin_check(file_path: Any) -> dict[str, Any]:
    """Compare the connector pins each wire of a saved .WirDoc reaches with those
    Altium's harness compile attaches it to (read-only bridge command
    harness_wire_pins). Never raises."""
    import harness_check
    import main  # defined after main imports this module

    path = Path(file_path)
    try:
        res, err = await main._bridge_json(
            "harness_wire_pins", {"document_path": str(path.resolve())}
        )
    except Exception as e:  # noqa: BLE001 - a check, never fail the caller
        return {"checked": False, "error": str(e)}
    if res is None or not res.get("success") or not isinstance(res.get("wires"), list):
        return {"checked": False, "error": err or (res or {}).get("error", "no reply")}
    count, problems = harness_check.compare_wire_pins(parse_wirdoc(path), res["wires"])
    out: dict[str, Any] = {"checked": True, "wires": count, "matches": not problems}
    if res.get("modified"):
        out["note"] = ("the sheet has unsaved changes in Altium: the saved file was "
                       "compared with Altium's memory")
    if problems:
        out["mismatches"] = problems
    return out


@_tool(read_only=True)
async def check_harness_bundles(ctx: Context, document_path: str) -> str:
    """
    Check that the wires every bundle of a harness layout drawing (.LdrDoc) carries,
    as get_harness_data reports them, are the wires Altium itself routes through it.

    get_harness_data computes each wire's bundle route from the saved file the way
    Altium does (its bundle content collector, ported from Altium 26.12: assigned
    bundles, splice neighbours, twist / shield partners, cables, tie-breaks). This asks
    Altium for its own bundle content (read-only; a closed drawing is opened and closed
    again, nothing is saved) and compares, bundle by bundle, the wires (a cable counts
    as its wires), then each routed wire's route length and total length (for its
    length type: route + offset, user or fixed; the length the BOM and the
    Draftsman wiring list print). edit_harness_layout and import_harness_changes run
    the same check after every save. The harness project must be open in Altium.

    Args:
        document_path (str): The .LdrDoc.

    Returns:
        str: JSON with success, matches, bundles and wire_lengths (counts checked)
             and mismatches ("bundle B3: Altium also routes W7", "wire W2: route
             length 410.5 mm, Altium 398.2 mm"); note when Altium holds unsaved
             changes (then the saved file was compared with Altium's memory).
             out_of_date: whether the saved drawing still matches the wiring diagrams
             (see get_harness_data; it does not change matches).
    """
    path = Path(document_path)
    if path.suffix.lower() != ".ldrdoc" or not path.is_file():
        return json.dumps({"success": False, "error": f"not a saved .LdrDoc: {document_path}"})
    layout = parse_ldrdoc(path)
    check = await _altium_bundle_check(path, layout)
    return json.dumps(
        {
            "success": bool(check.get("checked")),
            **check,
            "out_of_date": harness_sync.out_of_date(path, layout),
        },
        indent=2,
        ensure_ascii=False,
    )


DESCRIPTION_VOLATILE_WARNING = (
    "Altium drops the Description parameter of coverings and layout labels whenever it "
    "loads the layout drawing (reopening it, a project reload, restarting Altium); it is "
    "in the saved file and in the open document now. run_output_jobs (with outjob_path) "
    "writes it again before a BOM / Manufacturing Data output; for outputs run from Altium "
    "itself, run the sync again after the layout has been reopened."
)


def _holds_part(connector: dict[str, Any]) -> bool:
    """True when the connector's main physical view (shown or hidden) stores a
    picture that shows its part (parse_ldrdoc image.empty False)."""
    return any(
        v.get("type") == "ePhysicalView"
        and v.get("main")
        and v.get("image")
        and not v["image"].get("empty")
        for v in connector.get("views") or []
    )


def _blank_views_error(designators: list[str]) -> str:
    return (
        "physical view rendered without its part, left hidden (symbol view): "
        + ", ".join(designators)
        + ". Altium's library gave no 3D picture: check that the part's footprint has a "
        "3D model, and that Altium has loaded the current library (refresh it or restart "
        "Altium after a library change), then set the view again."
    )


async def _render_and_show(
    run: Any, doc_line: str, doc_path: Path, uids: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Render the connectors' views from the library (kept hidden), then show only
    those whose saved picture holds the part, then repair the connection point pins.

    Showing a main view without its picture makes Altium raise a .NET error
    (SchHarnessComponent.GetState_OwnBoundingRectangle), also when the saved file is
    opened, so a render that brought no picture (no 3D model, a stale library in
    Altium's memory) leaves the connector in its symbol view. The pin repair runs
    whenever the render saved, so a failed render never leaves wires unrouted.

    Returns the runs' results (views_rendered counts the views shown) and the
    designators of the connectors left hidden."""
    steps = [await run([doc_line] + [_spec_line("RENDER", u) for u in uids])]
    steps[0]["views_rendered"] = 0
    if not steps[0].get("saved"):
        return steps, []
    try:
        after = parse_ldrdoc(doc_path)
    except Exception as e:  # noqa: BLE001 - nothing is shown unverified
        after = {"connectors": []}
        steps[0].setdefault("warnings", []).append(f"render not verified: {e}")
    by_uid = {c["unique_id"]: c for c in after.get("connectors", [])}
    show = [u for u in uids if _holds_part(by_uid.get(u, {}))]
    blank = [by_uid.get(u, {}).get("designator") or u for u in uids if u not in show]
    if show:
        shown = await run([doc_line] + [_spec_line("SHOWVIEW", u) for u in show])
        shown["views_rendered"] = len(show) if shown.get("saved") else 0
        steps.append(shown)
    steps.append(await run([doc_line]))
    return steps, blank


def _shown_views(connector: dict[str, Any]) -> list[dict[str, Any]]:
    return [v for v in connector.get("views") or [] if not v.get("hidden")]


def _view_pictures(connector: dict[str, Any]) -> list[str]:
    return [(v.get("image") or {}).get("file_name", "") for v in _shown_views(connector)]


def _rerender_targets(
    layout: dict[str, Any], wanted: list | str | None, errors: list[str]
) -> list[dict[str, Any]]:
    """Connectors of `layout` whose shown physical view rerender_views names
    ("empty", "all" or designators / unique ids); problems go to errors."""
    if not wanted:
        return []
    conns = layout.get("connectors", [])
    if wanted == "all":
        return [c for c in conns if _shown_views(c)]
    if wanted == "empty":
        empty = set(layout.get("empty_physical_views") or [])
        return [c for c in conns if c.get("designator") in empty and _shown_views(c)]
    if isinstance(wanted, str):
        wanted = [wanted]
    targets = []
    for name in wanted:
        hits = [c for c in conns if name in (c.get("designator"), c.get("unique_id"))]
        if len(hits) != 1:
            errors.append(
                f"rerender_views: {'no' if not hits else 'more than one'} connector {name!r}"
            )
        elif not _shown_views(hits[0]):
            errors.append(
                f"rerender_views: {name} shows no physical view (set view: physical)"
            )
        elif hits[0] not in targets:
            targets.append(hits[0])
    return targets


def _rerender_report(
    targets: list[dict[str, Any]], after: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """(connectors with a new picture that shows their part, the others), from the
    saved layout."""
    by_uid = {c["unique_id"]: c for c in after.get("connectors", [])}
    empty = set(after.get("empty_physical_views") or [])
    done, still = [], []
    for c in targets:
        now = by_uid.get(c["unique_id"], {})
        name = c.get("designator") or c["unique_id"]
        new_pictures = set(_view_pictures(now)) - set(_view_pictures(c))
        if new_pictures and now.get("designator") not in empty:
            done.append(name)
        else:
            still.append(name)
    return done, still


def _split_description_records(
    records: list[list[Any]],
) -> tuple[list[list[Any]], list[list[Any]]]:
    """(other records, OBJPARAM records that set a Description parameter)."""
    desc = [
        r
        for r in records
        if r[0] == "OBJPARAM" and len(r) > 2 and str(r[2]).lower() == "description"
    ]
    return [r for r in records if not (r in desc)], desc


def _missing_descriptions(
    layout: dict[str, Any], desc_records: list[list[Any]]
) -> list[str]:
    """Owners of desc_records whose saved Description differs from the value set
    (designator, else the record's reference)."""
    owners: dict[str, dict[str, Any]] = {}
    for obj in layout.get("coverings", []) + layout.get("layout_labels", []):
        owners[obj["unique_id"]] = obj
        if obj.get("designator"):
            owners[f"DES:{obj['designator']}"] = obj
    missing = []
    for rec in desc_records:
        ref, value = str(rec[1]), str(rec[3])
        obj = owners.get(ref)
        params = {k.lower(): v for k, v in ((obj or {}).get("parameters") or {}).items()}
        if params.get("description") != value:
            missing.append((obj or {}).get("designator") or ref)
    return missing


def _empty_views_report(
    before: dict[str, Any] | None, after: dict[str, Any]
) -> dict[str, Any]:
    """Connectors whose shown physical view stores a picture without the part
    (parse_ldrdoc empty_physical_views), and those that were not so before (a render
    of this call came out empty). {} when there are none."""
    now = after.get("empty_physical_views") or []
    if not now:
        return {}
    was = set((before or {}).get("empty_physical_views") or [])
    return {
        "empty_physical_views": now,
        "newly_empty_physical_views": [d for d in now if d not in was],
        "empty_physical_views_hint": (
            "Altium stored the view's picture without the 3D model (outline box only). "
            "It keeps it until the view is rendered again; switching between symbol "
            "and physical view does not re-render. Render it again with "
            "edit_harness_layout(rerender_views=[...] or \"empty\"). By hand in Altium: "
            "Properties panel, delete the Physical View, add it again (it starts at "
            "Side = Top: set the side back), save."
        ),
    }


def _merge_items(computed: list, given: list | None) -> list:
    """computed entries with the given ones merged over them (same designator / unique_id),
    given entries for other objects appended."""
    out = [dict(c) for c in computed]
    for g in given or []:
        key = g.get("designator") or g.get("unique_id")
        hit = next((c for c in out if key and key in (c.get("designator"), c.get("unique_id"))), None)
        if hit is None:
            out.append(g)
        else:
            texts = {**(hit.get("texts") or {}), **(g.get("texts") or {})}
            hit.update(g)
            if texts:
                hit["texts"] = texts
    return out


def _failed_write(response: dict[str, Any]) -> dict[str, Any]:
    """The tool result for a failed write command: its error, and saved /
    view_only (the project is open in view-only mode) when the script says so."""
    out = {"success": False, "error": response.get("error", "unknown error")}
    result = response.get("result")
    if isinstance(result, dict):
        out.update({k: result[k] for k in ("saved", "view_only") if k in result})
    return out


@_tool()
async def convert_netlabels_to_text(
    ctx: Context, document_path: str = "", allow_closed_beta_loss: bool = False
) -> str:
    """Convert all net labels (eNetLabel, RECORD=25) in a Harness Wiring Diagram (.WirDoc)
    or Schematic back to standard text strings (ISch_Label, RECORD=4).

    Args:
        document_path (str): Absolute or relative path to target .WirDoc file. Required.
        allow_closed_beta_loss (bool): Save a document holding a dynamic symbol or generic
            component (closed-beta objects) although Altium drops them. Default False: refused.

    Returns:
        str: JSON string reporting conversion status, count and whether the document was saved.
    """
    logger.info(f"Converting netlabels to text strings for doc: {document_path}")
    if not document_path:
        return json.dumps({"success": False, "error": "document_path is required"})
    if refusal := _closed_beta_refusal(document_path, allow_closed_beta_loss):
        return refusal
    doc_path = str(Path(document_path).resolve())

    response = await altium_bridge.execute_command(
        "convert_netlabels_to_text", {"document_path": doc_path}
    )
    if not response.get("success", False):
        return json.dumps(_failed_write(response))

    result = response.get("result", {})
    if isinstance(result, str):
        try:
            return json.dumps(json.loads(result), indent=2)
        except ValueError:
            return result
    return json.dumps(result, indent=2)


@_tool(read_only=True)
async def get_sheet_style(ctx: Context, document_path: str = "") -> str:
    """Report the sheet size (A4, A3, ..., A-E, LETTER, ...) of a Harness Wiring Diagram
    (.WirDoc) or Schematic (.SchDoc), as Altium currently holds it (unsaved edits included).

    Read-only: the document is opened in Altium only if it is not open yet, and is never
    modified or saved.

    Args:
        document_path (str): Path to the target .WirDoc or .SchDoc. Required.

    Returns:
        str: JSON with "sheet_style" (a name add_harness_wiring's sheet_style accepts, an
        ORCAD_* size, or "CUSTOM" when a custom sheet size is in use), "standard_style"
        (the standard size selected underneath), "sheet_style_index" (TSheetStyle ordinal),
        "use_custom_sheet", "orientation", "sheet_size_mils" [x, y], "document" and
        "opened" (True when this call had to open the document), and "template_file": the
        sheet template the SAVED file uses (.WirDot / .SchDot path), or null.
    """
    if not document_path:
        return json.dumps({"success": False, "error": "document_path is required"})
    doc = Path(document_path).resolve()
    if doc.suffix.lower() not in (".wirdoc", ".schdoc"):
        return json.dumps(
            {"success": False, "error": f"not a .WirDoc or .SchDoc: {str(doc)!r}"}
        )
    if not doc.exists():
        return json.dumps({"success": False, "error": f"no such file: {str(doc)!r}"})

    response = await altium_bridge.execute_command(
        "get_sheet_style", {"document_path": str(doc)}
    )
    if not response.get("success", False):
        return json.dumps(
            {"success": False, "error": response.get("error", "unknown error")}
        )
    result = response.get("result", {})
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return json.dumps(
                {
                    "success": False,
                    "error": f"unexpected Altium reply: {result[:200]!r}",
                }
            )
    if not result.get("success", False):
        return json.dumps(
            {"success": False, "error": result.get("error", "unknown error")}
        )

    index = int(result.get("sheet_style_index", -1))
    standard = SHEET_STYLE_NAMES.get(index)
    custom = bool(result.get("use_custom_sheet", False))
    out: dict[str, Any] = {
        "success": True,
        "document": result.get("document", str(doc)),
        "sheet_style": "CUSTOM" if custom else standard,
        "standard_style": standard,
        "sheet_style_index": index,
        "use_custom_sheet": custom,
        "orientation": SHEET_ORIENTATIONS.get(int(result.get("orientation_index", -1))),
        "sheet_size_mils": [
            result.get("sheet_size_x_mils"),
            result.get("sheet_size_y_mils"),
        ],
        "opened": bool(result.get("opened", False)),
    }
    try:
        out["template_file"] = sheet_template_file(doc)
    except (OSError, ValueError, KeyError):
        out["template_file"] = None
    if standard is None:
        out["warning"] = f"unknown TSheetStyle ordinal {index}"
    return json.dumps(out, indent=2)


@_tool(read_only=True)
async def check_harness_wiring(
    ctx: Context, file_path: str, include_crossings: bool = True, altium_check: bool = False
) -> str:
    """Check the drawing of an Altium Harness Wiring Diagram (.WirDoc); read-only.

    Run it after placing or moving wires (add_harness_wiring wires / reroutes / twists),
    together with a screenshot: it sees the whole sheet, including what a screenshot shows
    too small or off-screen. It reads the SAVED file and works without Altium;
    altium_check=True also asks Altium (harness project open) which connector pins each
    wire is attached to.

    errors: diagonal segments; wire ends on no pin hot end, splice or wire break; wires
    drawn on top of each other (shared stretch); wires running through another
    connector's pins.
    warnings: crossings with < 100 mils straight next to them; parallel horizontal runs
    < 100 mils apart; vertical runs < 200 mils apart; vertical runs in front of pin names
    or pin callout text (+ 150 mils); wire labels on other wires, labels, sheet text or
    pin names; labels away from their wire; twist marks linking other than 2 wires, on
    wire labels, or not in the sheet style (rectangle 100 mils beyond each wire so the
    hook tips land on the wires, 500 mils along them).
    Crossings are counted and listed but are not problems: those forced by the pin order
    of two connectors cannot be routed away.

    Also Altium's own checks, at its default levels, by the attachments in the file:
    unwired_connection, wrong_pin and shorted_nets (errors) against the connections a
    multi-board design intends (logical signals; a sheet without any gets none),
    unnecessary_tap, empty_tap (warnings), tap_without_through_wire and segment_mismatch
    (errors: segments of one broken wire that differ in net, parameters, colours or
    library link; this sheet only, get_erc_violations compares all sheets of a project).

    Args:
        file_path: Full path to the .WirDoc.
        include_crossings: False leaves the crossings list out (summary.crossings still
            counts them): a sheet with many forced crossings answers much shorter.
        altium_check: True compiles the sheet in Altium (read-only, nothing opened or
            saved) and compares, wire by wire, the connector pins its ends reach in the
            saved file (attached, or lying on a pin's hot end) with the pins Altium
            attaches it to. A wire end lying on a hot end without being attached reads
            as connected in the file but is open in Altium, its BOM and its drawings.

    Returns:
        JSON with clean (no problems at all), summary (wire_count, crossings, errors,
        warnings, by_type), problems [{severity, type, wires, detail, at (mils)}] and
        crossings [{wires, at}] (each list capped at 200 entries); with altium_check,
        altium_check {checked, wires, matches, mismatches, note} (a mismatch also makes
        clean false).
    """
    import harness_check

    if not file_path or Path(file_path).suffix.lower() != ".wirdoc":
        return json.dumps(
            {"success": False, "error": "file_path to a .WirDoc is required"}
        )
    try:
        result = harness_check.check_harness_wiring(file_path)
    except Exception as e:
        logger.error(f"Error checking harness wiring: {e}")
        return json.dumps(
            {"success": False, "error": f"Failed to check {file_path}: {e!s}"}
        )
    if not include_crossings:
        result.pop("crossings", None)
    if altium_check:
        result["altium_check"] = await _altium_wire_pin_check(file_path)
        if result["altium_check"].get("mismatches"):
            result["clean"] = False
    return json.dumps(
        {"success": True, "file_path": str(Path(file_path).resolve()), **result},
        indent=2,
    )


# Parameters a synced object carries that are no database column: the library
# link, Altium's own fields and its built-in harness wire properties. Never
# reported as stale.
NON_DATABASE_PARAMETERS = {
    "comment",
    "description",
    "designator",
    "partnumber",
    "design item id",
    "source library",
    "source table",
    "library reference",
    "crimp",
    "net",
    "systemdesignuniqueid",
    # Lengths typed on a cavity's crimp
    *CRIMP_LENGTHS,
    # Altium's built-in harness wire properties (read-only parameters)
    "gauge",
    "color",
    "border",
    "min. bending radius",
    "thickness",
    "include cut",
    "secondary color",
    "tertiary color",
}


def _awg(text: str | None) -> str | None:
    """Gauge number in a text like '22 AWG (Twisted Pair)'."""
    match = re.search(r"(\d+(?:/\d+)?)\s*AWG", text or "", re.IGNORECASE)
    return match.group(1) if match else None


# Database columns Altium draws as a wire's stripes (SCHInterfaces.Consts
# cSecondaryColorParameterName / cTertiaryColorParameterName) and the update keys
# that carry their drawing colours
STRIPE_COLUMNS = (("Secondary Color", "tcolor_secondary"), ("Tertiary Color", "tcolor_tertiary"))
# an empty stripe colour is no stripe: Altium's SetState_SecondaryColorName('')
# removes the parameter, so an emptied one is deleted, never blanked
STRIPE_NAMES = {c.lower() for c, _ in STRIPE_COLUMNS}

# Database columns never deleted or blanked for being empty in the row: Altium
# shows them (Comment) or keeps them only until the next load (Description, D1)
EMPTIED_KEPT = {"comment", "description"}


def _table_mode(table: Any, column: str, kind: str, fallback: int) -> int:
    """The DbLib field option of a column (csv_dblib.DbTable.mode); fallback
    for a table without options (a test double)."""
    mode = getattr(table, "mode", None)
    return mode(column, kind) if mode else fallback


def _stale_parameters(
    where: str,
    table: Any,
    params: dict[str, str],
    new: dict[str, str] | None,
    not_stale: set[str],
    delete_stale: bool | list | None,
    delete_names: set[str] | None,
    stale: dict[str, list[str]],
    stale_deleted: dict[str, list[str]],
    emptied: dict[str, list[str]],
    blanked: dict[str, list[str]] | None = None,
    to_blank: list[str] | None = None,
) -> list[str]:
    """The parameters of one synced object to delete, recording each in
    stale / stale_deleted / emptied under where. Stale: no column of its
    database table (a column renamed or deleted since the last sync, or a
    part of another table), deleted only when delete_stale says so. A column
    the row leaves empty (only when new, the parameters its row gives, is
    passed) is handled as Altium's Update Parameters From Database does, by
    the DbLib's field options (D22): Remove From Design "only if blank in
    database" deletes it (emptied); otherwise, with Update Values on, its value
    is blanked (appended to to_blank, recorded in blanked); else it stays."""
    columns = {c.lower() for c in table.columns}
    given = {n.lower() for n in (new or {})}
    to_delete = []
    for name in params:
        low = name.lower()
        if low in not_stale and not (low in STRIPE_NAMES and low in columns):
            continue
        if low in columns:
            if new is not None and low not in given and low not in EMPTIED_KEPT:
                if (
                    _table_mode(table, name, "remove", REMOVE_IF_BLANK) == REMOVE_IF_BLANK
                    or low in STRIPE_NAMES
                ):
                    emptied.setdefault(name, []).append(where)
                    to_delete.append(name)
                elif (
                    str(params[name] or "").strip()
                    and _table_mode(table, name, "update", UPDATE_ALWAYS) == UPDATE_ALWAYS
                    and to_blank is not None
                ):
                    to_blank.append(name)
                    if blanked is not None:
                        blanked.setdefault(name, []).append(where)
            continue
        if delete_stale is True or (delete_names is not None and low in delete_names):
            stale_deleted.setdefault(name, []).append(where)
            to_delete.append(name)
        else:
            stale.setdefault(name, []).append(where)
    return to_delete


def _apply_field_options(
    where: str,
    table: Any,
    write: dict[str, str],
    current: dict[str, str],
    held: dict[str, list[str]],
) -> None:
    """Drop from write the database columns the DbLib's field options keep
    out, as Altium's update does: Update Values "Do not update" for a
    parameter the object has, Add To Design "Do not add" for one it lacks
    (blank values are never written). The table's key column (the part link)
    is always written. Each one dropped is recorded in held under where."""
    columns = {c.lower() for c in getattr(table, "columns", [])}
    key = str(getattr(table, "key_parameter", "")).lower()
    have = {k.lower() for k in current}
    for name in list(write):
        low = name.lower()
        if low not in columns or low == key:
            continue
        if low in have:
            out = _table_mode(table, name, "update", UPDATE_ALWAYS) == UPDATE_NEVER
        else:
            out = _table_mode(table, name, "add", 0) == ADD_NEVER
        if out:
            del write[name]
            held.setdefault(name, []).append(where)


async def _sync_harness_from_library(
    ctx: Context,
    document_path: str | None,
    library: Any,
    sync_wires: bool,
    sync_cavities: bool,
    sync_connectors: bool,
    wire_designator_map: dict | None,
    cavity_map: dict | None,
    color_map: dict | None,
    parameter_aliases: dict | None,
    extra_wire_parameters: dict | None,
    source_library_name: str | None,
    sync_associated: bool = False,
    sync_cables: bool = False,
    associated_map: dict | None = None,
    delete_stale_parameters: bool | list | None = None,
) -> dict[str, Any]:
    """Shared engine of sync_harness_library and sync_harness_wires."""
    target_path = str(Path(document_path).resolve())
    src_lib = source_library_name or library.name
    aliases = parameter_aliases or {}
    doc_data = parse_wirdoc(target_path)
    unresolved: list[dict[str, str]] = []
    warnings: list[str] = []

    def with_aliases(params: dict[str, str]) -> dict[str, str]:
        out = dict(params)
        for alias, column in aliases.items():
            if params.get(column):
                out[alias] = params[column]
        return out

    # Stale parameters: on a synced object but no column of its database
    # table (a column renamed or deleted since the last sync)
    not_stale = NON_DATABASE_PARAMETERS | {
        n.lower() for n in [*aliases, *(extra_wire_parameters or {})]
    }
    if isinstance(delete_stale_parameters, (list, tuple, set)):
        delete_names = {str(n).lower() for n in delete_stale_parameters}
    else:
        delete_names = None
    stale: dict[str, list[str]] = {}
    stale_deleted: dict[str, list[str]] = {}
    emptied: dict[str, list[str]] = {}
    blanked: dict[str, list[str]] = {}
    held: dict[str, list[str]] = {}

    def stale_in(
        where: str,
        table: Any,
        params: dict[str, str],
        new: dict[str, str] | None = None,
        to_blank: list[str] | None = None,
    ) -> list[str]:
        """Record the stale parameter names of one object; return those to delete.
        With new (the parameters its database row gives), a column of the table
        the row leaves empty is deleted or blanked by the DbLib's field options
        (D22): after a part change it would keep the old part's value."""
        return _stale_parameters(
            where, table, params, new, not_stale, delete_stale_parameters,
            delete_names, stale, stale_deleted, emptied, blanked, to_blank,
        )

    wire_updates = []
    if sync_wires:
        des_map = wire_designator_map or {}
        for w in doc_data.get("wires", []):
            des = w.get("designator", "").strip()
            if not des or des == "?":
                continue
            wp = w.get("parameters", {})
            mapped = des_map.get(des)
            placed = None if mapped else library.placed(wp)
            part_num = (
                mapped
                or (placed and placed[0])
                or wp.get("PartNumber")
                or wp.get("Design Item Id")
                or w.get("design_item_id")
            )
            if not part_num:
                gauge = _awg(wp.get("Gauge") or wp.get("Wire Gauge"))
                color = wp.get("Color", "").lower()
                matches = [
                    pn
                    for table in library.tables.values()
                    for pn, row in table.rows.items()
                    if table.value(row, "Color").lower() == color
                    and _awg(table.value(row, "Wire Gauge") or table.value(row, "Gauge"))
                    == gauge
                ]
                if len(matches) != 1:
                    unresolved.append(
                        {
                            "designator": des,
                            "reason": f"{len(matches)} database rows match gauge "
                            f"{gauge!r} and color {color!r}",
                        }
                    )
                    continue
                part_num = matches[0]
            found = placed[1:] if placed else library.find(part_num)
            if found is None:
                unresolved.append(
                    {
                        "designator": des,
                        "reason": f"PartNumber {part_num!r} not in database",
                    }
                )
                continue
            table, row = found
            params = with_aliases(table.parameters(row))
            params.update(extra_wire_parameters or {})
            params["Design Item Id"] = part_num
            # a library with another key may have a PartNumber of its own
            params.setdefault("PartNumber", part_num)
            params["Source Table"] = table.name
            if src_lib:
                params["Source Library"] = src_lib
            _apply_field_options(des, table, params, wp, held)
            update: dict[str, Any] = {"designator": des, "parameters": params}
            to_blank: list[str] = []
            to_delete = stale_in(des, table, wp, with_aliases(table.parameters(row)), to_blank)
            if to_delete:
                update["delete_parameters"] = to_delete
            if to_blank:
                update["blank_parameters"] = to_blank
            color = table.value(row, "Color")
            tcolor = color_to_tcolor(color, color_map)
            if tcolor is not None:
                update["tcolor"] = tcolor
            elif color:
                warnings.append(
                    f"{des}: no drawing colour for {color!r}; pass color_map"
                )
            # stripes: Altium's own parameter names, drawn while the wire carries them
            for column, key in STRIPE_COLUMNS:
                given = table.parameters(row)
                name = next((c for c in given if c.lower() == column.lower()), None)
                if not name or name not in params:
                    continue
                stripe = color_to_tcolor(given[name], color_map)
                if stripe is not None:
                    update[key] = stripe
                else:
                    warnings.append(
                        f"{des}: no drawing colour for {column} {given[name]!r}; pass color_map"
                    )
            wire_updates.append(update)

    def library_parts(
        where: str,
        part_numbers: list[str],
        current: list[dict] | None = None,
        crimp: bool = False,
    ) -> list[dict] | None:
        """Database-backed part dicts for part_numbers, or None (reported)
        when one is not in the database: a slot is replaced as a whole, so
        it is left alone rather than losing that part. Parameters the
        current part of the same number carries that are no database column
        (typed in Altium) are kept, unless they are stale ones to delete:
        replacing the part would otherwise drop them. A crimp's lengths are
        not sent from the saved file: the script carries over those in memory."""
        kept = {
            p["part_number"]: p.get("parameters", {})
            for p in current or []
            if p.get("part_number")
        }
        parts = []
        for pn in part_numbers:
            found = library.find(pn)
            if found is None:
                unresolved.append(
                    {"designator": where, "reason": f"part {pn!r} not in database"}
                )
                return None
            table, row = found
            params = with_aliases(table.parameters(row))
            for name in [n for n in params if crimp and n.lower() in CRIMP_LENGTHS]:
                if _crimp_length(params[name]) is None:
                    warnings.append(
                        f"{where}: {name} {params[name]!r} of {pn} in {table.name} left "
                        f"out: it is not {CRIMP_LENGTH_UNITS}"
                    )
                    del params[name]
            columns = {c.lower() for c in table.columns}
            dropped = set(stale_in(f"{where} {pn}", table, kept.get(pn, {})))
            for name, value in kept.get(pn, {}).items():
                if (
                    name not in params
                    and not (crimp and name.lower() in CRIMP_LENGTHS)
                    and name != "Description"
                    and value
                    and name.lower() not in columns  # emptied in the database
                    and name not in dropped
                ):
                    params[name] = value
            parts.append(
                {
                    "part_number": pn,
                    "source_library": src_lib,
                    "source_table": table.name,
                    "description": params.pop("Description", ""),
                    "parameters": params,
                }
            )
        return parts

    cavity_parts = []
    if sync_cavities:
        wanted: dict[tuple[str, str], dict[int, list[str]]] = {}
        for conn, pins in (cavity_map or {}).items():
            for pin, spec in pins.items():
                slots = spec if isinstance(spec, dict) else {"crimp": spec}
                for slot, pns in slots.items():
                    cav_type = _cavity_type(slot)
                    if cav_type is None:
                        unresolved.append(
                            {
                                "designator": f"{conn}.{pin}",
                                "reason": f"unknown cavity slot {slot!r}",
                            }
                        )
                        continue
                    pn_list = pns if isinstance(pns, list) else [pns]
                    wanted.setdefault((str(conn), str(pin)), {})[cav_type] = [
                        str(p) for p in pn_list if p
                    ]
        for c in doc_data.get("connectors", []):
            for pin in c.get("pins", []):
                key = (c["designator"], pin["designator"])
                slots: dict[int, list[str]] = {}
                for part in pin.get("cavity_parts", []):
                    cav_type = _cavity_type(part.get("type", "crimp"))
                    if part.get("part_number"):
                        slots.setdefault(cav_type, []).append(part["part_number"])
                slots.update(wanted.pop(key, {}))
                where = f"{key[0]}.{key[1]}"
                for cav_type, pns in sorted(slots.items()):
                    if not pns:  # emptied by cavity_map
                        cavity_parts.append(
                            {
                                "connector": key[0],
                                "pin": key[1],
                                "type": cav_type,
                                "part_number": "",
                            }
                        )
                        continue
                    current = [
                        p
                        for p in pin.get("cavity_parts", [])
                        if _cavity_type(p.get("type", "crimp")) == cav_type
                    ]
                    for part in library_parts(where, pns, current, cav_type == 0) or []:
                        cavity_parts.append(
                            {
                                "connector": key[0],
                                "pin": key[1],
                                "type": cav_type,
                                **part,
                            }
                        )
        for conn, pin in wanted:
            unresolved.append(
                {"designator": f"{conn}.{pin}", "reason": "pin not found on the sheet"}
            )

    associated_parts = []
    if sync_associated:
        wanted_assoc = {
            str(k): [str(p) for p in v if p] for k, v in (associated_map or {}).items()
        }
        owners = [*doc_data.get("connectors", []), *doc_data.get("splices", [])]
        for owner in owners:
            des = owner["designator"]
            current = [
                p["part_number"]
                for p in owner.get("associated_parts", [])
                if p["part_number"]
            ]
            pns = wanted_assoc.pop(des, current)
            if not pns:
                if current:  # emptied by associated_map
                    associated_parts.append({"owner": des, "part_number": ""})
                continue
            for part in library_parts(des, pns, owner.get("associated_parts")) or []:
                associated_parts.append({"owner": des, **part})
        for des in wanted_assoc:
            unresolved.append(
                {
                    "designator": des,
                    "reason": "connector or splice not found on the sheet",
                }
            )

    # Cables carry their database columns as parameters (they keep a
    # Description parameter, unlike cavity parts)
    cable_updates = []
    if sync_cables:
        for cb in doc_data.get("cables", []):
            if not cb.get("part_number"):
                continue
            found = library.find(cb["part_number"])
            if found is None:
                unresolved.append(
                    {
                        "designator": cb.get("designator") or "cable",
                        "reason": f"PartNumber {cb['part_number']!r} not in database",
                    }
                )
                continue
            if not cb["unique_id"]:
                unresolved.append(
                    {
                        "designator": cb.get("designator") or "cable",
                        "reason": "it has no unique id to find it by",
                    }
                )
                continue
            table, row = found
            cable_updates.append(
                {
                    "unique_id": cb["unique_id"],  # names and corners need not be exact
                    "part_number": cb["part_number"],
                    "source_library": src_lib,
                    "parameters": {
                        k: v
                        for k, v in with_aliases(table.parameters(row)).items()
                        if k.strip().upper() != "DESIGNATOR"
                    },
                }
            )

    # Connectors were placed from the DbLib by Altium itself, so they already
    # carry the database columns as parameters. Refresh only those that exist
    # and differ (e.g. values mangled by an earlier wrong CSV encoding); never
    # add parameters Altium did not place.
    component_updates = []
    if sync_connectors:
        refreshed: set[str] = set()
        for c in doc_data.get("connectors", []):
            current = c.get("parameters", {})
            placed = library.placed(current)
            part_num = placed[0] if placed else current.get("PartNumber")
            # the parts of a multi-part connector are updated together
            if not part_num or c["designator"] in refreshed:
                continue
            refreshed.add(c["designator"])
            found = placed[1:] if placed else library.find(part_num)
            if found is None:
                unresolved.append(
                    {
                        "designator": c["designator"],
                        "reason": f"PartNumber {part_num!r} not in database",
                    }
                )
                continue
            table, row = found
            changed = {
                name: value
                for name, value in table.parameters(row).items()
                if name in current and current[name] != value
            }
            _apply_field_options(c["designator"], table, changed, current, held)
            to_blank = []
            to_delete = stale_in(
                c["designator"], table, current, table.parameters(row), to_blank
            )
            if changed or to_delete or to_blank:
                component_updates.append(
                    {
                        "designator": c["designator"],
                        "parameters": changed,
                        "delete_parameters": to_delete,
                        **({"blank_parameters": to_blank} if to_blank else {}),
                    }
                )

    # Cavity parts in pins hidden on their part of a multi-part connector
    # were put there by tools that ignored the part: never valid, removed
    hidden_parts = {
        c["designator"]: c["hidden_pin_cavity_parts"]
        for c in doc_data.get("connectors", [])
        if sync_cavities and c.get("hidden_pin_cavity_parts")
    }
    if hidden_parts:
        warnings.append(
            "cavity parts removed from pins hidden on their part of multi-part "
            f"connector(s) {sorted(hidden_parts)} (see hidden_pin_cavity_parts_removed)"
        )

    if (
        wire_updates
        or cavity_parts
        or component_updates
        or associated_parts
        or cable_updates
        or hidden_parts
    ):
        res_str = await add_harness_wiring(
            ctx,
            document_path=target_path,
            wire_updates=wire_updates,
            cavity_parts=cavity_parts,
            component_updates=component_updates,
            associated_parts=associated_parts,
            cables=cable_updates,
            clear_hidden_cavity_parts=sorted(hidden_parts),
            # the project compiler sees changed wire parameters and cavity
            # parts only after the sheet is reloaded
            relink=True,
            allow_closed_beta_loss=True,  # both callers have checked it
        )
        try:
            res_json = json.loads(res_str)
        except ValueError:
            res_json = {"success": False, "raw": res_str}
    else:
        res_json = {"success": True, "note": "nothing to update"}

    if stale:
        warnings.append(
            f"{len(stale)} parameter name(s) under stale_parameters are no column of their "
            "database table any more (renamed or deleted) and were kept: ask the user whether "
            "to keep or delete them, then run again with delete_stale_parameters=True (all) "
            "or a list of the names to delete"
        )

    return {
        "success": bool(res_json.get("success")) and not unresolved,
        "document_path": target_path,
        "source_library": src_lib,
        "wires_synced_count": res_json.get("wires_updated", len(wire_updates)),
        "cavities_synced_count": res_json.get(
            "crimps",
            sum(1 for p in cavity_parts if p["type"] == 0 and p["part_number"]),
        ),
        "cavity_parts_synced_count": res_json.get(
            "cavity_parts", sum(1 for p in cavity_parts if p["part_number"])
        ),
        "associated_parts_synced_count": res_json.get(
            "associated_parts", sum(1 for p in associated_parts if p["part_number"])
        ),
        "cables_synced_count": res_json.get("cables", len(cable_updates)),
        "connectors_refreshed": {
            u["designator"]: sorted(u["parameters"])
            for u in component_updates
            if u["parameters"]
        },
        "stale_parameters": {name: sorted(set(w)) for name, w in sorted(stale.items())},
        "stale_parameters_deleted": {
            name: sorted(set(w)) for name, w in sorted(stale_deleted.items())
        },
        "emptied_parameters_deleted": {
            name: sorted(set(w)) for name, w in sorted(emptied.items())
        },
        "emptied_parameters_blanked": {
            name: sorted(set(w)) for name, w in sorted(blanked.items())
        },
        "held_by_field_options": {
            name: sorted(set(w)) for name, w in sorted(held.items())
        },
        "parameters_deleted_count": res_json.get("parameters_deleted", 0),
        "hidden_pin_cavity_parts_removed": hidden_parts,
        "unresolved": unresolved,
        "warnings": warnings,
        "altium_response": res_json,
    }


def _dropped_models(before: dict[str, Any], layout_path: str) -> list[str]:
    """The warning about embedded 3D models a save of the layout drawing dropped
    (before: the drawing as parsed before it), as a list; empty when none. The file
    tells: a tool whose last run failed can have saved it in an earlier one."""
    if not embedded_models_warning(before):
        return []
    try:
        lost = embedded_models_warning(before, parse_ldrdoc(layout_path))
    except Exception as e:  # noqa: BLE001 - report, never fail the write
        return [f"embedded 3D models not checked after the save: {e}"]
    return [lost] if lost else []


async def _sync_layout_from_library(
    ctx: Context,
    document_path: str,
    library: Any,
    sync_coverings: bool = True,
    sync_labels: bool = True,
    sync_associated: bool = True,
    covering_map: dict | None = None,
    associated_map: dict | None = None,
    parameter_aliases: dict | None = None,
    source_library_name: str | None = None,
    delete_stale_parameters: bool | list | None = None,
) -> dict[str, Any]:
    """Sync coverings, layout labels and connection-point associated parts of a
    .LdrDoc from a local CSV-backed .DbLib."""
    target_path = str(Path(document_path).resolve())
    src_lib = source_library_name or library.name
    aliases = parameter_aliases or {}
    layout = parse_ldrdoc(target_path)
    unresolved: list[dict[str, str]] = []
    warnings: list[str] = []

    def with_aliases(params: dict[str, str]) -> dict[str, str]:
        out = dict(params)
        for alias, column in aliases.items():
            if params.get(column):
                out[alias] = params[column]
        return out

    not_stale = NON_DATABASE_PARAMETERS | {n.lower() for n in aliases}
    if isinstance(delete_stale_parameters, (list, tuple, set)):
        delete_names = {str(n).lower() for n in delete_stale_parameters}
    else:
        delete_names = None
    stale: dict[str, list[str]] = {}
    stale_deleted: dict[str, list[str]] = {}
    emptied: dict[str, list[str]] = {}
    blanked: dict[str, list[str]] = {}
    held: dict[str, list[str]] = {}

    def stale_in(
        where: str,
        table: Any,
        params: dict[str, str],
        new: dict[str, str] | None = None,
        to_blank: list[str] | None = None,
    ) -> list[str]:
        return _stale_parameters(
            where, table, params, new, not_stale, delete_stale_parameters,
            delete_names, stale, stale_deleted, emptied, blanked, to_blank,
        )

    def build_param_update(
        where: str,
        pn: str,
        current_params: dict[str, str],
    ) -> dict[str, Any] | None:
        found = library.find(pn)
        if found is None:
            unresolved.append(
                {"designator": where, "reason": f"PartNumber {pn!r} not in database"}
            )
            return None
        table, row = found
        params = with_aliases(table.parameters(row))
        # a table keyed by another column can have a PartNumber of its own
        params.setdefault("PartNumber", pn)
        params["Source Table"] = table.name
        if src_lib:
            params["Source Library"] = src_lib
        to_blank: list[str] = []
        to_delete = stale_in(
            where, table, current_params, with_aliases(table.parameters(row)), to_blank
        )
        _apply_field_options(where, table, params, current_params, held)
        update: dict[str, Any] = {
            "part_number": pn,
            "source_library": src_lib,
            "comment": pn,
            "parameters": params,
        }
        if to_delete:
            update["delete_parameters"] = to_delete
        if to_blank:
            update["blank_parameters"] = to_blank
        return update

    cov_updates = []
    if sync_coverings:
        cov_map = {str(k): str(v) for k, v in (covering_map or {}).items()}
        for cov in layout.get("coverings", []):
            des = cov.get("designator") or cov["unique_id"]
            pn = cov_map.pop(des, None) or cov.get("part_number") or ""
            if not pn:
                continue
            upd = build_param_update(des, pn, cov.get("parameters", {}))
            if upd is not None:
                cov_updates.append({"unique_id": cov["unique_id"], **upd})
        for des in cov_map:
            unresolved.append(
                {"designator": des, "reason": "covering not found on the layout"}
            )

    lbl_updates = []
    if sync_labels:
        for lbl in layout.get("layout_labels", []):
            des = lbl.get("designator") or lbl["unique_id"]
            pn = lbl.get("part_number") or ""
            if not pn:
                continue
            upd = build_param_update(des, pn, lbl.get("parameters", {}))
            if upd is not None:
                lbl_updates.append({"unique_id": lbl["unique_id"], **upd})

    cp_updates = []
    cp_assoc_count = 0
    if sync_associated:
        wanted_assoc = {
            str(k): [str(p) for p in v if p] for k, v in (associated_map or {}).items()
        }
        for cp in layout.get("connection_points", []):
            des = cp.get("designator") or cp["unique_id"]
            cur_parts = cp.get("associated_parts", [])
            current_pns = [p["part_number"] for p in cur_parts if p.get("part_number")]
            pns = wanted_assoc.pop(des, current_pns)
            if not pns:
                if current_pns:
                    cp_updates.append({"unique_id": cp["unique_id"], "associated_parts": []})
                continue
            kept = {
                p["part_number"]: p.get("parameters", {})
                for p in cur_parts
                if p.get("part_number")
            }
            resolved_parts = []
            ok = True
            for pn in pns:
                found = library.find(pn)
                if found is None:
                    unresolved.append(
                        {"designator": des, "reason": f"part {pn!r} not in database"}
                    )
                    ok = False
                    break
                table, row = found
                params = with_aliases(table.parameters(row))
                columns = {c.lower() for c in table.columns}
                dropped = set(stale_in(f"{des} {pn}", table, kept.get(pn, {})))
                for name, value in kept.get(pn, {}).items():
                    if (
                        name not in params
                        and name != "Description"
                        and value
                        and name.lower() not in columns
                        and name not in dropped
                    ):
                        params[name] = value
                resolved_parts.append(
                    {
                        "part_number": pn,
                        "source_library": src_lib,
                        "source_table": table.name,
                        "description": params.pop("Description", ""),
                        "parameters": params,
                    }
                )
            if ok:
                cp_updates.append(
                    {"unique_id": cp["unique_id"], "associated_parts": resolved_parts}
                )
                cp_assoc_count += len(resolved_parts)
        for des in wanted_assoc:
            unresolved.append(
                {
                    "designator": des,
                    "reason": "connection point not found on the layout",
                }
            )

    if cov_updates or lbl_updates or cp_updates:
        res_str = await edit_harness_layout(
            ctx,
            document_path=target_path,
            coverings=cov_updates or None,
            layout_labels=lbl_updates or None,
            connection_points=cp_updates or None,
            allow_closed_beta_loss=True,  # sync_harness_library has checked it
        )
        try:
            res_json = json.loads(res_str)
        except ValueError:
            res_json = {"success": False, "raw": res_str}
    else:
        res_json = {"success": True, "note": "nothing to update"}
    if DESCRIPTION_VOLATILE_WARNING in (res_json.get("warnings") or []):
        warnings.append(DESCRIPTION_VOLATILE_WARNING)
    warnings += _dropped_models(layout, target_path)

    if stale:
        warnings.append(
            f"{len(stale)} parameter name(s) under stale_parameters are no column of their "
            "database table any more (renamed or deleted) and were kept: ask the user whether "
            "to keep or delete them, then run again with delete_stale_parameters=True (all) "
            "or a list of the names to delete"
        )

    return {
        "success": bool(res_json.get("success")) and not unresolved,
        "document_path": target_path,
        "source_library": src_lib,
        "coverings_synced_count": len(cov_updates),
        "layout_labels_synced_count": len(lbl_updates),
        "associated_parts_synced_count": res_json.get(
            "associated_parts_set", cp_assoc_count
        ),
        "parameters_set_count": res_json.get("parameters_set", 0),
        "stale_parameters": {name: sorted(set(w)) for name, w in sorted(stale.items())},
        "stale_parameters_deleted": {
            name: sorted(set(w)) for name, w in sorted(stale_deleted.items())
        },
        "emptied_parameters_deleted": {
            name: sorted(set(w)) for name, w in sorted(emptied.items())
        },
        "emptied_parameters_blanked": {
            name: sorted(set(w)) for name, w in sorted(blanked.items())
        },
        "held_by_field_options": {
            name: sorted(set(w)) for name, w in sorted(held.items())
        },
        "parameters_deleted_count": res_json.get("parameters_deleted", 0),
        "unresolved": unresolved,
        "warnings": warnings,
        "altium_response": res_json,
    }


@_tool()
async def sync_harness_library(
    ctx: Context,
    document_path: str,
    dblib_path: str | None = None,
    wires: bool = True,
    cavities: bool = True,
    connectors: bool = True,
    wire_designator_map: dict | None = None,
    cavity_map: dict | None = None,
    color_map: dict | None = None,
    parameter_aliases: dict | None = None,
    associated_parts: bool = True,
    cables: bool = True,
    associated_map: dict | None = None,
    delete_stale_parameters: bool | list | None = None,
    coverings: bool = True,
    layout_labels: bool = True,
    covering_map: dict | None = None,
    allow_closed_beta_loss: bool = False,
) -> str:
    """Link harness wires, cavity parts, associated parts, cables, coverings and layout labels to a local CSV-backed .DbLib and copy their parameters.

    Accepts either a Harness Wiring Diagram (.WirDoc) or a Harness Layout Drawing (.LdrDoc).
    Altium's harness editor cannot pick symbol-less parts (wires, cavity parts, coverings,
    layout labels, associated parts) from a desktop .DbLib, so this tool writes the library
    link (Design Item Id, Source Library, Source Table) and every part parameter from the
    database row directly onto the document, then saves and reloads it. Running it again
    updates values in place (no duplicates). On cavity and associated parts, the Description
    column becomes the component description (Altium drops Description parameters on those
    parts when saving); on coverings and layout labels it is written as a Description parameter,
    which BOMs and Manufacturing Data read, in a last save with no reload. Altium drops that
    parameter whenever it loads the layout (reopening it, a project reload, a restart):
    run_output_jobs (with outjob_path) writes it again before a harness project's BOM /
    Manufacturing Data output; for outputs run from Altium itself, sync again after the layout
    was reopened (the result warns).

    Wires are matched by wire_designator_map, else their PartNumber / Design Item Id, else the one
    row whose gauge and Color match the wire's. Cavity slots (crimp, seal, plug, other),
    connector/splice/connection-point associated parts, coverings and layout labels keep their
    current parts unless cavity_map / associated_map / covering_map assign others. Anything that
    cannot be matched is listed under "unresolved" and left unchanged.

    Stale parameters - on a synced wire, cavity part, associated part, connector, covering or
    layout label but no column of its database table any more (the column was renamed or deleted)
    - are listed under "stale_parameters" ({name: [objects]}) and kept. Ask the user whether to
    keep or delete them, then run again with delete_stale_parameters. The library link, Comment,
    Description, Net, SystemDesignUniqueId, a crimp's StripLength / PullOffLength (kept in
    every sync, also when another crimp is assigned) and Altium's built-in wire properties
    (Gauge, Color, Secondary / Tertiary Color, Border, Min. Bending Radius, Thickness, Include
    Cut) are never stale. Database columns named "Secondary Color" / "Tertiary Color" also set the wire's
    stripe drawing colours (names as for Color, color_map applies).
    Rows are found by the .DbLib's key field (the first column if it names none), and its
    field mappings apply: a renamed column is written under its parameter name, one mapped to
    [None] is not written. Column names in this description mean those parameter names.
    The .DbLib's field options (Field Mappings / Default Actions) apply as in Altium's
    Update Parameters From Database: a column the object's database row leaves empty (e.g.
    after a part change through wire_designator_map, the old part's value) is deleted
    ("emptied_parameters_deleted") when Remove From Design is "only if blank in database",
    else blanked ("emptied_parameters_blanked") when Update Values is on; Comment and
    Description are kept. Update Values "Do not update" keeps an object's value, Add To Design
    "Do not add" adds no parameter it lacks ("held_by_field_options"). Cavity parts are
    replaced whole and take every column. A single CSV (no .DbLib) updates, adds and removes.

    Args:
        document_path: Target .WirDoc or .LdrDoc path. Required.
        dblib_path: The .DbLib to read. Defaults to $ALTIUM_DBLIB_PATH, else the first .DbLib
            found walking up from the document (in each folder and up to two levels below).
        wires: Sync harness wires on a .WirDoc (default True).
        cavities: Sync cavity parts - crimps, seals, plugs, other on a .WirDoc (default True).
        connectors: Refresh placed connectors' existing database parameters whose values differ
            from the database row on a .WirDoc (default True; Altium's "Update Parameters From Database").
        associated_parts: Sync connector/splice associated parts (.WirDoc) or connection-point
            associated parts (.LdrDoc) (default True).
        cables: Refresh placed cables that have a part number from their database row on a
            .WirDoc (default True).
        coverings: Sync layout coverings that have a part number on a .LdrDoc (default True).
        layout_labels: Sync layout labels that have a part number on a .LdrDoc (default True).
        wire_designator_map: Wire designator -> part number, e.g. {"W1": "5875 BK005"}.
        cavity_map: Cavity parts to assign: {connector: {pin: part number}} for the crimp, or
            {connector: {pin: {slot: part number(s)}}} with slot "crimp", "seal", "plug" or
            "other" (a list for several "other" parts; an empty list empties the slot), e.g.
            {"J1": {"1": "1060-20-0122", "3": {"crimp": "1060-20-0122", "seal": "0413-204-2005"},
                    "4": {"plug": "114017"}}}.
        associated_map: Associated parts to assign: {connector, splice or connection point:
            [part numbers]}, e.g. {"J1": ["DTM04-4P-BOOT"]}; an empty list removes them.
        covering_map: Coverings to assign on a .LdrDoc: {covering designator: part number},
            e.g. {"COV1": "SLEEVE-12"}.
        color_map: Extra wire drawing colours, {name: "#RRGGBB"}, on top of the defaults
            (black, brown, red, orange, yellow, green, blue, violet, purple, gray/grey, white,
            pink, tan, light blue, light green). Striped names use their base colour.
        parameter_aliases: Extra parameter names copied from a column, {alias: column},
            e.g. {"Gauge": "Wire Gauge"}.
        delete_stale_parameters: True deletes every stale parameter, a list deletes the stale
            parameters of those names (e.g. ["Wire Gauge", "VoltageRating"]); default None
            only reports them. Only ever applied to stale parameters.
        allow_closed_beta_loss (bool): Save a document holding a dynamic symbol or generic
            component (closed-beta objects) although Altium drops them. Default False: refused.

    Returns:
        str: JSON with counts, stale_parameters, stale_parameters_deleted,
        emptied_parameters_deleted / _blanked, held_by_field_options, unresolved items,
        warnings and Altium's report.
    """
    if not document_path or not Path(document_path).exists():
        return json.dumps(
            {
                "success": False,
                "error": f"document_path to an existing .WirDoc or .LdrDoc is required: {document_path!r}",
            }
        )
    doc_suffix = Path(document_path).suffix.lower()
    if doc_suffix not in (".wirdoc", ".ldrdoc"):
        return json.dumps(
            {
                "success": False,
                "error": f"document_path must be a .WirDoc or .LdrDoc: {document_path!r}",
            }
        )
    if refusal := _closed_beta_refusal(document_path, allow_closed_beta_loss):
        return refusal
    lib_path = (
        Path(dblib_path) if dblib_path else find_dblib(Path(document_path).resolve())
    )
    if not lib_path or not lib_path.exists():
        return json.dumps(
            {
                "success": False,
                "error": "No .DbLib found; pass dblib_path or set ALTIUM_DBLIB_PATH",
            }
        )
    try:
        library = load_dblib(lib_path)
    except (OSError, ValueError) as e:
        return json.dumps({"success": False, "error": f"Cannot read {lib_path}: {e}"})

    if doc_suffix == ".ldrdoc":
        result = await _sync_layout_from_library(
            ctx,
            document_path,
            library,
            sync_coverings=coverings,
            sync_labels=layout_labels,
            sync_associated=associated_parts,
            covering_map=covering_map,
            associated_map=associated_map,
            parameter_aliases=parameter_aliases,
            source_library_name=None,
            delete_stale_parameters=delete_stale_parameters,
        )
    else:
        result = await _sync_harness_from_library(
            ctx,
            document_path,
            library,
            sync_wires=wires,
            sync_cavities=cavities,
            sync_connectors=connectors,
            wire_designator_map=wire_designator_map,
            cavity_map=cavity_map,
            color_map=color_map,
            parameter_aliases=parameter_aliases,
            extra_wire_parameters=None,
            source_library_name=None,
            sync_associated=associated_parts,
            sync_cables=cables,
            associated_map=associated_map,
            delete_stale_parameters=delete_stale_parameters,
        )
    result["dblib_path"] = str(lib_path)
    return json.dumps(result, indent=2)


# Output types whose reports read a covering's / layout label's Description
# parameter from the open layout drawing: Manufacturing Data and the BOMs
# (OutJob output types BOM_*).
DESCRIPTION_READING_OUTPUT_PREFIX = "BOM_"


def _layout_description_updates(
    layout: dict[str, Any], library: Any | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """(covering updates, layout label updates, objects without a description)
    writing each covering's and layout label's Description: its database row's
    Description column when its part number is in the library, else the
    Description the saved file still holds."""
    updates: dict[str, list[dict[str, Any]]] = {"coverings": [], "layout_labels": []}
    without: list[str] = []
    for kind in updates:
        for obj in layout.get(kind, []):
            text = ""
            pn = obj.get("part_number") or ""
            if library is not None and pn:
                found = library.find(pn)
                if found is not None:
                    table, row = found
                    text = table.parameters(row).get("Description", "")
            if not text:
                saved = {k.lower(): v for k, v in (obj.get("parameters") or {}).items()}
                text = saved.get("description", "")
            if text:
                updates[kind].append(
                    {"unique_id": obj["unique_id"], "parameters": {"Description": text}}
                )
            else:
                without.append(obj.get("designator") or obj["unique_id"])
    return updates["coverings"], updates["layout_labels"], without


async def _refresh_layout_descriptions(
    ctx: Context, layout_path: Path, library: Any | None
) -> dict[str, Any]:
    """Write the Description parameter of every covering and layout label of
    one layout drawing again (Altium drops it whenever it loads the drawing,
    and the saved file cannot tell whether the open document still has it).
    Opens the drawing if needed and leaves it open: a report run afterwards
    reads the open document, a closed one would be loaded without it. A drawing
    with closed-beta objects is not saved: an error saying what the reports lack."""
    entry: dict[str, Any] = {"document": str(layout_path)}
    try:
        layout = parse_ldrdoc(str(layout_path))
    except Exception as e:  # noqa: BLE001 - reported per document
        entry.update(success=False, error=f"could not read the saved file: {e}")
        return entry
    covs, lbls, without = _layout_description_updates(layout, library)
    entry["refreshed"] = len(covs) + len(lbls)
    if without:
        entry["without_description"] = without
    if not covs and not lbls:
        entry["success"] = True
        return entry
    if lost := closed_beta_lost_on_save(str(layout_path)):
        error = (
            f"the reports can lack the Description of {len(covs) + len(lbls)} coverings / "
            "layout labels: it was not written, because the drawing holds objects of a "
            f"closed-beta feature ({', '.join(f'{n} {name}' for name, n in lost.items())}) "
            "that Altium drops when it loads the drawing, so saving it deletes them. Only if "
            "they may go: run sync_harness_library(allow_closed_beta_loss=True) on this "
            ".LdrDoc (edit_harness_layout with the same argument when none of its parts is "
            "in the library), then the output jobs again"
        )
        entry.update(success=False, refreshed=0, error=error)
        return entry
    raw = await edit_harness_layout(
        ctx,
        document_path=str(layout_path),
        coverings=covs or None,
        layout_labels=lbls or None,
    )
    try:
        res = json.loads(raw)
    except ValueError:
        res = {"success": False, "error": raw}
    entry["success"] = bool(res.get("success"))
    for key in ("error", "problems", "not_found"):
        if res.get(key):
            entry[key] = res[key]
    if dropped := _dropped_models(layout, str(layout_path)):
        entry["warnings"] = dropped
    return entry


def _outjob_harness_project(outjob: Path) -> Path | None:
    """The harness project (.PrjHar) in the OutJob's folder that lists it."""
    for prj in sorted(outjob.parent.glob("*.PrjHar")):
        for line in read_altium_text(prj).splitlines():
            if line.startswith("DocumentPath=") and (
                (prj.parent / line.split("=", 1)[1].strip()).resolve() == outjob
            ):
                return prj
    return None


def _outjob_reads_layout_descriptions(outjob: Path, container_names: list) -> bool:
    """Whether a container of container_names generates an output that reads
    covering / layout label descriptions (DESCRIPTION_READING_OUTPUT_PREFIX)."""
    from outjob_parser import parse_outjob

    wanted = {str(n).strip().lower() for n in container_names or []}
    for out in parse_outjob(str(outjob), include_raw=False).get("outputs", []):
        if not str(out.get("type") or "").startswith(DESCRIPTION_READING_OUTPUT_PREFIX):
            continue
        if wanted & {str(c).lower() for c in out.get("connected_containers") or []}:
            return True
    return False


async def _refresh_descriptions_before_outputs(
    ctx: Context, outjob_path: str, container_names: list
) -> tuple[str, dict[str, Any]] | None:
    """run_output_jobs hook: before a harness project's BOM or Manufacturing
    Data runs, write its layouts' covering / layout label descriptions again so
    the reports have them. Nothing for other projects, other outputs or an
    unnamed OutJob."""
    if not outjob_path:
        return None
    outjob = Path(outjob_path).resolve()
    if not outjob.exists():
        return None
    project = _outjob_harness_project(outjob)
    if project is None or not _outjob_reads_layout_descriptions(outjob, container_names):
        return None
    layouts = [
        d for d in _harness_import_targets(project) if d.suffix.lower() == ".ldrdoc"
    ]
    lib_path = find_dblib(project)
    library = None
    warnings = []
    if lib_path and lib_path.exists():
        try:
            library = load_dblib(lib_path)
        except (OSError, ValueError) as e:
            warnings.append(f"cannot read {lib_path}: {e}; descriptions kept from the saved files")
    else:
        warnings.append("no .DbLib found; descriptions kept from the saved files")
    documents = [
        await _refresh_layout_descriptions(ctx, d, library) for d in layouts if d.exists()
    ]
    report: dict[str, Any] = {
        "success": all(d.get("success") for d in documents),
        "dblib_path": str(lib_path) if library is not None else None,
        "documents": documents,
    }
    if warnings:
        report["warnings"] = warnings
    return "layout_descriptions_refreshed", report


PRE_OUTPUT_JOB_HOOKS.append(_refresh_descriptions_before_outputs)


@_tool()
async def sync_harness_wires(
    ctx: Context,
    document_path: str | None = None,
    wires_db_path: str | None = None,
    source_library_name: str | None = None,
    wire_designator_map: dict | None = None,
    color_map: dict | None = None,
    allow_closed_beta_loss: bool = False,
) -> str:
    """Synchronize harness wire parameters, design item IDs, and visual colors from a wire database CSV onto a .WirDoc.

    Wire-only variant of sync_harness_library, kept for existing workflows. On top of the database
    columns it writes the legacy parameters Gauge (from Wire Gauge), VoltageRating (from Voltage
    Rating), Border=None and ComponentType=Wire.

    Because Altium Designer's harness engine rejects desktop .DbLib components in the GUI
    'Replace Component' dialog, this tool writes the library link and all parameters itself and
    saves the document. Parameters are updated in place (no duplicates).

    Args:
        document_path (str): Target .WirDoc file path. Required.
        wires_db_path (str, optional): Path to the wire database CSV. If omitted, uses the
            ALTIUM_WIRES_DB_PATH environment variable, else the .DbLib found walking up from the
            document (see sync_harness_library).
        source_library_name (str, optional): Name of the parent database library (e.g. 'components.DbLib').
        wire_designator_map (dict, optional): Wire designator -> PartNumber, e.g. {"W1": "5875 BK005"}.
            Otherwise each wire is resolved from its PartNumber / Design Item Id, or from the one
            database row matching both its gauge and color. Wires that cannot be resolved
            unambiguously are listed under "unresolved" and left unchanged.
        color_map (dict, optional): Extra wire drawing colours, {name: "#RRGGBB"}.
        allow_closed_beta_loss (bool): Save a document holding a dynamic symbol or generic
            component (closed-beta objects) although Altium drops them. Default False: refused.

    Returns:
        str: JSON string detailing updated wires, unresolved wires and Altium's report.
    """
    if not document_path or not Path(document_path).exists():
        return json.dumps(
            {
                "success": False,
                "error": f"document_path to an existing .WirDoc is required: {document_path!r}",
            }
        )
    if refusal := _closed_beta_refusal(document_path, allow_closed_beta_loss):
        return refusal

    csv_path = wires_db_path or os.environ.get("ALTIUM_WIRES_DB_PATH")
    try:
        if csv_path:
            library = load_csv_table(Path(csv_path).resolve())
            if not source_library_name:
                found = find_dblib(Path(csv_path).resolve().parent)
                source_library_name = found.name if found else None
            db_label = str(Path(csv_path).resolve())
        else:
            lib_path = find_dblib(Path(document_path).resolve())
            if not lib_path:
                return json.dumps(
                    {
                        "success": False,
                        "error": "Wire database not found. Please provide wires_db_path.",
                    }
                )
            library = load_dblib(lib_path)
            db_label = str(lib_path)
    except (OSError, ValueError) as e:
        return json.dumps(
            {"success": False, "error": f"Cannot read wire database: {e}"}
        )

    result = await _sync_harness_from_library(
        ctx,
        document_path,
        library,
        sync_wires=True,
        sync_cavities=False,
        sync_connectors=False,
        wire_designator_map=wire_designator_map,
        cavity_map=None,
        color_map=color_map,
        parameter_aliases={"Gauge": "Wire Gauge", "VoltageRating": "Voltage Rating"},
        extra_wire_parameters={"Border": "None", "ComponentType": "Wire"},
        source_library_name=source_library_name,
    )
    result["wires_db_path"] = db_label
    return json.dumps(result, indent=2)


@_tool(read_only=True)
async def get_harness_data(
    ctx: Context,
    file_path: str = "",
    summary_only: bool = False,
    designators: list | None = None,
    region: list | None = None,
    fields: list | None = None,
    expected_lengths: dict | None = None,
    length_tolerance_mm: float = 0.5,
) -> str:
    """
    Read an Altium Harness Wiring Diagram (.WirDoc) or Harness Project (.PrjHar).

    Works without Altium GUI and on files that are not open. It extracts
    connectors (with associated parts), pins (with cavity parts: crimp, seal, plug,
    other), wires, splices, twists, shields, cables, wire breaks and net labels from
    the SAVED file (unsaved Altium edits are not included). If file_path is omitted,
    it reads the harness project or document Altium has focused.

    Coordinates are mils, as the write tools take them. Twists, shields and cables are
    rectangles x1/y1/x2/y2 with the wires they link; a shield with connection
    (style 1) also gives its pin and drain_wires. Wire breaks give the wire they sit on;
    wires with the same designator on other sheets of the project are one connection.
    Connectors give their orientation (0-3, quarter turns counter-clockwise), mirrored and
    component_kind; twists, shields and cables their part_number, source_library and
    parameters (several of one designator are one object drawn in several places).
    Each pin's connection is the same text on all pins the wiring joins; its net is a
    label: on a wire without a name the wire's designator (net_unnamed).
    A splice with style "tap" sits on through_wire and joins branch_wires to it: one net,
    named after the through wire. logical_signals are the connections the multi-board
    design intends (name, end1 / end2 as "P1.3" or a no-connect, wired as Altium judges it;
    joined_otherwise: joined in a way Altium does not count). Wires give their drawing
    colours (tcolor, tcolor_secondary, tcolor_tertiary, tcolor_border: Altium colour
    numbers). strip_length / pull_off_length ({raw, mm}; mm null when not a number) stand
    on a crimp, on the pin of an empty cavity or on a no-connect; unused_lengths are left
    on the pin of a filled cavity. document_parameters (wiring diagram and layout
    drawing) are the title block's (Title, Revision, DrawnBy, ...; those set), length_unit
    (both) the unit Altium shows lengths in (mm, cm, m, in, ft); a
    project gives project_parameters. closed_beta_objects counts objects of Altium's
    closed-beta features; those in lost_on_save disappear at any save (kept whatever
    fields asks for).

    A layout drawing (.LdrDoc) gives connectors (location, orientation, views, connection
    point), connection_points (objects held, shields: those with connection among them,
    parameters, associated_parts, views: its physical model with the associated_part it
    shows; bundles), bundles (points, length and drawn
    length in mils and mm, end connection points, wires), coverings (with covering_type and
    closure_type, fill_color, border_color, border, transparent, component_kind), layout_labels
    (component_kind; snapped_to: the bundle a label follows, Altium 26.10+),
    wires (ends as "P3.12" / "SP1", route = the bundles Altium routes the wire through,
    computed from the saved file with a port of Altium's own bundle content collector:
    bundles assigned by hand (via_bundles, or the cable's), wires met at a splice, twist /
    shield partners, cables first, the shortest route, then document order; a wire whose
    ends sit in one connection point runs through one of its bundles; check_harness_bundles
    compares it with Altium itself; routed_length), bundles' wires and cables,
    unrouted_wires, splices, twists, cables, no_connects and shields (style 1 = with
    connection, drain_wires, connection_point). A connector view gives its
    rotation_angle (degrees, Altium 26.12's free Model Rotation; the quarter-turn rotation
    of older files). Every connector, connection point, bundle, covering and label lists its
    texts (designator, comment, a bundle's length; a connector's shown parameters) with
    position, hidden flag and justification (the corner or edge the position names); a
    connection point's show_name is whether its Designator text is shown, and its pins are
    those it holds, per connector ("2:1" = pin 1 of part 2, where parts share a designator;
    dead_pin_ids: held ids of pins that no longer exist). A connector split over several
    points lists them in connection_points (connection_point is then one of them);
    unassigned_pins are held by none, pins_on_several_points by more than one. A wire with
    jumper true starts and ends at one connection point: Altium gives it a user length. A
    cable's length is its longest wire's. Edit it with edit_harness_layout.

    out_of_date (layout) tells whether the drawing still matches its project's saved wiring
    diagrams, by the rules of Altium's own import: up_to_date (null with a reason when it
    cannot be told), counts per kind (added / removed / updated by an import), the first
    changes with their differences ("part: A -> B": layout -> wiring diagrams),
    connection_points_to_remove with their connector, and connectors_with_renewed_pins:
    their pins lack the id of their original or the parameter naming their crimp, as
    after a view was rendered in the drawing; not counted in up_to_date, but an import
    updates them. not_imported lists differences no import ever settles (a layout object
    without the id of its original, a drain connection taken away from a shield), each with
    its reason; not counted either. Bring it up to date with import_harness_changes.
    embedded_3d_models counts the 3D models stored in the drawing; when there are any,
    warnings says that a save may drop them.

    Both document types also list the graphics the sheet owns, each with its unique_id
    (what remove_objects / note_updates / move_objects / delete address): notes (text,
    corners, font, colours, border, alignment), frames (rectangles: corners, line
    style and width, colours), pictures (corners, file name), texts (with font
    {name, size, bold, italic}, orientation and justification; font_from in
    add_harness_wiring copies them) and lines (lines and polylines, e.g. arrows: points,
    width, colour, start_shape / end_shape). A layout drawing also gives its sheet (style,
    width / height and border margin, mils), sheet_style, sheet_orientation and, per view
    picture,
    image.content_half: the half size of the part the picture shows (its plain background
    left out), and image.empty: True when the stored picture shows no part (Altium drew
    only an outline box or nothing; it keeps that picture until the view is rendered
    again). empty_physical_views lists the connectors whose shown physical view has
    such a picture. texts_at_origin lists shown texts ("B3.Designator") left at the
    sheet origin, e.g. by an update from the library: each stretches the Draftsman
    layout view down to the corner; it is kept whatever fields asks for.
    wire_side_check (layout): each connector shown in its physical view, whether its wire
    side faces its bundle (from its part's "Layout Wire Side" column in the database
    library: "+X" / "-X" / "+Y" / "-Y", the direction in the picture at orientation 0),
    fix_orientation for one that does not, problems, and unknown (no wire side); kept
    whatever fields asks for when it has problems. See edit_harness_layout.

    region [x1, y1, x2, y2] (mils) adds objects_in_region: the sheet objects (connectors,
    wires, splices, no-connects, wire breaks, twists, shields, cables, notes, frames,
    pictures, texts) whose bounding box (mils) lies inside it, and those only partly
    inside: what add_harness_wiring copy_objects with that region would take, to
    choose a region without a screenshot. Boxes are estimates (text from its length,
    a connector over its body, title and pins; Altium's own box can be slightly larger),
    so keep a margin. Wiring diagrams only.

    A full wiring diagram can be very large; use summary_only, designators or fields to
    keep the answer small.

    Units: every sheet coordinate (locations, points, corners, pin hot ends and pin
    lengths, text positions, bounding boxes, sheet size and margin, a view picture's
    content_half, a segment view's x / y) is in mils, the unit the write tools
    (add_harness_wiring, edit_harness_layout) and get_screenshot's zoom take, so a value
    passes to them as it is (the files themselves store DXP units, 1 = 10 mils).
    Lengths are given in mils and mm; the answer's "units" block says so.

    Args:
        file_path (str, optional): Full path to the .WirDoc, .LdrDoc, or .PrjHar file.
            Defaults to empty string (the document focused in Altium).
        summary_only (bool): Connectors without pins, wires without geometry. Default False.
        designators (list, optional): Only these connectors (with their pins) and the wires
            that touch them.
        region (list, optional): [x1, y1, x2, y2] in mils; adds objects_in_region.
        fields (list, optional): Keep only these top-level keys (plus file_path, summary,
            units and source), e.g. ["bundles", "wires"] to check a layout's lengths
            (a 40-wire layout answers ~60 kB otherwise, mostly texts and no-connects).
        expected_lengths (dict, optional, .LdrDoc): {wire: mm}, e.g. cut lengths from a
            3D model. Adds length_check: each wire's total length as Altium computes it
            (routed + offset, user or fixed) against it, the wires outside
            length_tolerance_mm (default 0.5) with the difference, and the expected wires
            the layout lacks or leaves unrouted.

    Returns:
        str: JSON with file_path, summary (connector_count, total_pins,
             connected_pins, text_count, net_label_count), connectors (designator,
             lib_reference, description, location, unique_id, associated_parts, pins
             with nets and cavity_parts), wires, splices, twists, shields, cables,
             wire_breaks, no_connects, logical_signals, texts (sheet texts; never nets), net_labels
             (net labels, invalid in a harness project; convert_netlabels_to_text
             fixes them) and source.
    """
    try:
        p: Path | None = None
        if file_path and file_path.strip():
            p = Path(file_path.strip())
        else:
            p = await _get_active_harness_path()

        if not p or not p.exists():
            return json.dumps(
                {
                    "error": (
                        f"File not found: '{file_path}'. No active harness project (.PrjHar) "
                        "or wiring diagram (.WirDoc) detected in the current workspace."
                    )
                }
            )

        if p.suffix.lower() == ".prjhar":
            data = parse_prjhar(p)
        elif p.suffix.lower() == ".ldrdoc":
            data = parse_ldrdoc(p)
            data["out_of_date"] = harness_sync.out_of_date(p, data)
            models = embedded_models_warning(data)
            if models:
                data["warnings"] = [models]
            if designators:
                wanted = set(designators)
                data["connectors"] = [
                    c for c in data["connectors"] if c["designator"] in wanted
                ]
                data["wires"] = [
                    w
                    for w in data["wires"]
                    if {w["end1"].split(".")[0], w["end2"].split(".")[0]} & wanted
                ]
            # on the whole layout (bundle directions), before any summary
            data["wire_side_check"] = _wire_side_report(p, parse_ldrdoc(p))
            if designators:
                wanted = set(designators)
                data["wire_side_check"]["connectors"] = [
                    r for r in data["wire_side_check"]["connectors"] if r["designator"] in wanted
                ]
            if expected_lengths:
                # on the full wire records: the summary below drops each wire's length
                data["length_check"] = check_wire_lengths(
                    data, expected_lengths, length_tolerance_mm
                )
            if summary_only:
                for c in data["connectors"]:
                    c.pop("views", None)
                data["wires"] = [
                    {
                        "designator": w["designator"],
                        "end1": w["end1"],
                        "end2": w["end2"],
                        "routed_length": w["routed_length"],
                        "length": w.get("length"),
                        "length_type": w.get("length_type"),
                        **({"jumper": True} if w.get("jumper") else {}),
                    }
                    for w in data["wires"]
                ]
            for kind in ("connectors", "connection_points"):  # keys for the edit tool only
                data[kind] = [
                    {k: v for k, v in o.items() if not k.startswith("_")}
                    for o in data.get(kind, [])
                ]
        elif p.suffix.lower() == ".wirdoc":
            data = parse_wirdoc(p)
            if region is not None:
                if len(region) != 4:
                    return json.dumps(
                        {"error": "region must be [x1, y1, x2, y2] in mils"}
                    )
                data["objects_in_region"] = objects_in_region(
                    data, [int(v) for v in region]
                )
            if designators:
                wanted = set(designators)
                data["connectors"] = [
                    c for c in data["connectors"] if c["designator"] in wanted
                ]
                touching = {
                    pin["connected_wire"]
                    for c in data["connectors"]
                    for pin in c["pins"]
                    if pin.get("connected_wire")
                }
                data["wires"] = [
                    w for w in data["wires"] if w["designator"] in touching
                ]
                for key in ("twists", "shields", "cables"):
                    data[key] = [
                        o
                        for o in data.get(key, [])
                        if touching & set(o["wires"] + o.get("drain_wires", []))
                    ]
                data["wire_breaks"] = [
                    b for b in data.get("wire_breaks", []) if b["wire"] in touching
                ]
                data["logical_signals"] = [
                    s
                    for s in data["logical_signals"]
                    if {s["end1"].rsplit(".", 1)[0], s["end2"].rsplit(".", 1)[0]} & wanted
                ]
            if summary_only:
                data["connectors"] = [
                    {
                        "designator": c["designator"],
                        "comment": c["comment"],
                        "lib_reference": c["lib_reference"],
                        "location": c["location"],
                        "pin_count": len(c["pins"]),
                    }
                    for c in data["connectors"]
                ]
                data["wires"] = [
                    {
                        "designator": w["designator"],
                        "net": w["net"],
                        "part_number": w.get("design_item_id", ""),
                    }
                    for w in data["wires"]
                ]
                data.pop("texts", None)
                data.pop("net_labels", None)
                data.pop("net_connections", None)
                data.pop("logical_signals", None)
        else:
            return json.dumps(
                {
                    "error": f"Unsupported file type '{p.suffix}'. Expected .WirDoc, .LdrDoc, or .PrjHar"
                }
            )
        if expected_lengths and p.suffix.lower() != ".ldrdoc":
            return json.dumps(
                {"error": "expected_lengths needs a layout drawing (.LdrDoc)"}
            )
        data["units"] = {
            "locations": "mils, as the write tools and get_screenshot's zoom take them",
            "lengths": "mils and mm, as labelled",
        }
        if fields:
            keep = set(fields) | {"file_path", "summary", "units", "length_check"}
            if data.get("texts_at_origin"):
                keep.add("texts_at_origin")  # a warning: kept whatever fields asks for
            if data.get("warnings"):
                keep.add("warnings")
            sync = data.get("out_of_date") or {}
            if sync.get("up_to_date") is False or any(
                sync.get(k) for k in ("connectors_with_renewed_pins", "not_imported")
            ):
                keep.add("out_of_date")
            if (data.get("wire_side_check") or {}).get("problems"):
                keep.add("wire_side_check")
            if (data.get("closed_beta_objects") or {}).get("lost_on_save"):
                keep.add("closed_beta_objects")
            data = {k: v for k, v in data.items() if k in keep}
        # last: the parsers (and objects_in_region above) work in DXP units
        data = harness_data_to_mils(data)
    except Exception as e:
        return json.dumps({"error": f"Could not parse harness document: {e}"})
    data.update(_disk_source(p))
    return json.dumps(data, indent=2, ensure_ascii=False)


def _harness_import_targets(path: Path) -> list[Path]:
    """The documents import_harness_changes updates for path: the document
    itself, a harness project's layout drawings followed by its Draftsman
    drawings (a drawing shows its layout, so the layout goes first), or every
    child harness subproject of a multi-board project (.PrjMbd)."""
    suffix = path.suffix.lower()
    if suffix == ".prjmbd":
        subprojects = [
            (path.parent / line.split("=", 1)[1].strip()).resolve()
            for line in read_altium_text(path).splitlines()
            if line.startswith("DocumentPath=")
        ]
        return [
            target
            for sub in subprojects
            if sub.suffix.lower() == ".prjhar" and sub.exists()
            for target in _harness_import_targets(sub)
        ]
    if suffix != ".prjhar":
        return [path]
    docs = [
        (path.parent / line.split("=", 1)[1].strip()).resolve()
        for line in read_altium_text(path).splitlines()
        if line.startswith("DocumentPath=")
    ]
    return [d for d in docs if d.suffix.lower() == ".ldrdoc"] + [
        d for d in docs if d.suffix.lower() == ".hardwf"
    ]


def _drawing_without_bom(drawing: Path) -> Path | None:
    """The .PrjHar beside a Draftsman drawing that lists it but no BOM
    document (.BomDoc), else None. Draftsman then shows a modal "Missing
    ActiveBom document" box (a WPF window) for the drawing and for every
    view or table that needs project data, in each update pass, and an
    import waits on them past the bridge's timeout (Altium 26.7 and 26.12)."""
    if drawing.suffix.lower() != ".hardwf":
        return None
    for project in sorted(drawing.parent.glob("*.PrjHar")):
        try:
            docs = [
                (project.parent / line.split("=", 1)[1].strip()).resolve()
                for line in read_altium_text(project).splitlines()
                if line.startswith("DocumentPath=")
            ]
        except OSError:
            continue
        if drawing.resolve() in docs and not any(
            d.suffix.lower() == ".bomdoc" for d in docs
        ):
            return project
    return None


async def _add_bom_document(project: Path) -> dict[str, Any]:
    """Create <project name>.BomDoc beside a .PrjHar with Altium's default
    ActiveBOM settings (as File > New > ActiveBOM) and add it to the project,
    which Altium saves. A file of that name already there is added as it is.
    Altium refuses when the project has unsaved changes."""
    import main  # defined after main imports this module

    bom = project.with_suffix(".BomDoc")
    result, error = await main._bridge_json(
        "new_bom_document",
        {"project_path": str(project), "bom_path": str(bom), "name": bom.stem},
    )
    if result is None:
        return {"success": False, "error": error}
    if _drawing_without_bom_in(project):
        return {
            "success": False,
            "error": f"Altium reported success, but {project.name} lists no .BomDoc",
        }
    return {
        "success": True,
        "bom_document": str(bom),
        "created": bool(result.get("created")),
        "project": str(project),
    }


def _drawing_without_bom_in(project: Path) -> bool:
    """True when the saved .PrjHar lists no BOM document (.BomDoc)."""
    try:
        text = read_altium_text(project)
    except OSError:
        return True
    return not any(
        line.startswith("DocumentPath=") and line.strip().lower().endswith(".bomdoc")
        for line in text.splitlines()
    )


def _layout_import_report(
    before: dict[str, Any], after: dict[str, Any]
) -> dict[str, Any]:
    """What a layout import changed: wires whose part or description changed,
    wires added / removed, connectors and splices added / removed (with where
    Altium put the new ones and their connection point), and the routing state
    afterwards."""
    old = {w["designator"]: w for w in before["wires"]}
    new = {w["designator"]: w for w in after["wires"]}
    cps = {cp["designator"]: cp for cp in after.get("connection_points", [])}

    def key(o: dict[str, Any]) -> str:
        # The wiring-diagram original names an object across imports
        return o.get("origin_uid") or o.get("unique_id") or o.get("designator", "")

    def placed(o: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {"designator": o.get("designator", "")}
        if "location" in o:
            out["location_mils"] = [round(o["location"]["x"] * 10), round(o["location"]["y"] * 10)]
        cp = cps.get(o.get("connection_point") or "")
        if cp is not None:
            out["connection_point"] = {
                "designator": cp["designator"],
                "location_mils": [round(cp["location"]["x"] * 10), round(cp["location"]["y"] * 10)],
                "show_name": cp.get("show_name"),
                "holds": cp.get("objects", []),
            }
        else:
            out["connection_point"] = None
        return out

    def changes(kind: str) -> dict[str, list]:
        was = {key(o): o for o in before.get(kind, [])}
        now = {key(o): o for o in after.get(kind, [])}
        return {
            f"{kind}_added": [placed(now[k]) for k in now if k not in was],
            f"{kind}_removed": sorted(was[k].get("designator", "") for k in was if k not in now),
        }

    moved = {**changes("connectors"), **changes("splices")}
    updated = [
        {
            "designator": name,
            "part_before": old[name].get("part_number", ""),
            "part_after": w.get("part_number", ""),
            "description": w.get("description", ""),
        }
        for name, w in new.items()
        if name in old
        and (
            old[name].get("part_number") != w.get("part_number")
            or old[name].get("description") != w.get("description")
        )
    ]
    return {
        **moved,
        "wires_updated": updated,
        "wires_added": sorted(set(new) - set(old)),
        "wires_removed": sorted(set(old) - set(new)),
        "wires_without_part": sorted(
            name for name, w in new.items() if not w.get("part_number")
        ),
        "connection_points_removed": sorted(
            cp["designator"] or cp["unique_id"]
            for cp in before.get("connection_points", [])
            if cp["unique_id"]
            not in {c["unique_id"] for c in after.get("connection_points", [])}
        ),
        "unrouted_wires": after["unrouted_wires"],
        "newly_unrouted_wires": sorted(
            set(after["unrouted_wires"]) - set(before["unrouted_wires"])
        ),
        "unrouted_reasons": unrouted_reasons(after),
        "unassigned_pins": {
            c["designator"]: c["unassigned_pins"]
            for c in after["connectors"]
            if c.get("unassigned_pins")
        },
    }


def _report_layout_changes(
    doc: Path, before: harness_sync.Snapshot | None, entry: dict[str, Any]
) -> None:
    """Add "changes" to an import's entry: every synchronised object it added,
    removed or updated, and in what (before: read_layout of the drawing before it)."""
    after = harness_sync.read_layout(doc) if before is not None else None
    if before is None or after is None:
        return
    try:
        entry["changes"] = harness_sync.summarize(
            harness_sync.compare_snapshots(before, after)
        )
    except Exception as e:  # noqa: BLE001 - the drawing is saved: keep the answer
        entry["changes"] = {"error": f"not compared: {e!r}"}


def _drawing_import_report(
    before: dict[str, Any], after: dict[str, Any]
) -> dict[str, Any]:
    """What a Draftsman update changed: items moved, resized, added or
    removed, and component projections it emptied."""

    def items(review: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {it["id"]: it for page in review["pages"] for it in page["items"]}

    def lines(review: dict[str, Any]) -> dict[tuple[str, str], int]:
        return {
            (p["designator"], p["view_side"]): p["lines"] for p in review["projections"]
        }

    def top_left(it: dict[str, Any]) -> tuple[float, float]:
        # Positions are bottom-left corners; a table that grows keeps its top
        y = (it.get("y_mm") or 0) + (it.get("height_mm") or 0)
        return it.get("x_mm") or 0, y

    old, new = items(before), items(after)
    moved, resized = [], []
    for item_id, it in new.items():
        prev = old.get(item_id)
        if prev is None:
            continue
        if any(abs(a - b) > 0.01 for a, b in zip(top_left(prev), top_left(it))):
            moved.append(item_id)
        if (prev.get("width_mm"), prev.get("height_mm")) != (
            it.get("width_mm"),
            it.get("height_mm"),
        ):
            resized.append(item_id)
    old_lines, new_lines = lines(before), lines(after)
    return {
        "items_moved": moved,
        "items_resized": resized,
        "items_added": sorted(set(new) - set(old)),
        "items_removed": sorted(set(old) - set(new)),
        "projections_emptied": [
            f"{des} {side}"
            for (des, side), n in old_lines.items()
            if n and not new_lines.get((des, side))
        ],
        "issues": after["issues"],
    }


@_tool()
async def import_harness_changes(
    ctx: Context,
    document_path: str,
    reload_project: bool = False,
    allow_closed_beta_loss: bool = False,
) -> str:
    """
    Run Altium's "Import Changes From ..." on a harness project's layout drawing
    (.LdrDoc) or Draftsman fabrication drawing (.HarDwf), and save it.

    A layout drawing takes the changes of the project's wiring diagrams (Design >
    Import Changes From <project>: wire parts and parameters, new / removed wires,
    connectors, splices...; applied at once, no ECO dialog). Altium's import leaves
    connection points naming pins that no longer exist, so the tool then runs the
    pin repair of edit_harness_layout when a connector has unassigned pins. A
    Draftsman drawing re-reads its layout drawing (Tools > Import Changes From
    <layout>): BOM, wiring list, connection tables, layout view; the component
    projections stored with edit_harness_drawing are kept. Draftsman needs the
    project's BOM document (.BomDoc): when the .PrjHar lists none, the tool
    first creates <project>.BomDoc with Altium's default ActiveBOM settings (as
    File > New > ActiveBOM), adds it to the project and saves the project
    (bom_document_added in the result: tell the user).

    document_path may be a .PrjHar (or a .PrjMbd to import all of its child
    .PrjHar subprojects): its layout drawings are imported first, then its
    Draftsman drawings. The harness project must be open in Altium with no
    unsaved changes in any of its documents (only the import is saved; a layout
    is then compared with the saved wiring diagrams, and while it differs the
    project is reloaded from disk, as below, and imported once more). One call
    reloads the project at most once per document, a reload asked for with
    reload_project included, and never while a document or a project file it
    closes has unsaved changes. A document that was not open is closed again
    afterwards.
    The import and the save run as standalone scripts (run_altium_script), so a
    sandbox recovery may follow a script error.

    Altium matches each layout object to its wiring-diagram original through
    its own in-memory model of the wiring diagrams. When that model has gone
    stale in a long session, the import drops connectors whose originals are
    unchanged and places them again (out of their connection points, wires
    unrouted). Before each save, the tool compares the layout's connectors in
    memory with the saved layout; on such a replacement it discards the
    import, closes and reopens the harness project from disk (a child of an
    open .PrjMbd reopens with its parent and sibling projects; their tabs
    close) and imports again. Still replaced, nothing is saved and the result
    lists connectors_replaced (restart Altium, then import again).

    Args:
        document_path: Full path to a .LdrDoc, .HarDwf, .PrjHar or .PrjMbd.
        reload_project: Reload the harness project from disk before the first
            import (as above), e.g. after connectors were copied, renamed or
            removed on the wiring diagrams in this Altium session. Refused, with
            nothing imported, while the project file itself has unsaved changes too:
            Altium would ask about them. Save the project there first.
        allow_closed_beta_loss: Save a layout drawing holding a dynamic symbol or
            generic component (closed-beta objects) although Altium drops them and the
            import cannot bring them back. Default False: refused, and with several
            drawings none is imported while one of them holds any.

    Returns:
        JSON with success and, per document, changed / saved and a report: for a
        layout connectors_added / splices_added (each with location_mils where
        Altium put it, at its wiring-diagram coordinates, and its connection_point:
        designator, location_mils, show_name, what it holds; Altium gives each new
        connector a point of its own, offset from it, with its name shown, so place
        both with edit_harness_layout), connectors_removed / splices_removed,
        connection_points_removed (Altium removes a connector's own point with it),
        wires_updated (part before / after), wires_added, wires_removed,
        changes (all the import changed, cables, twists, shields, no-connects, cavity
        parts and parameters included: counts per kind and the first ones with their
        differences, "part: before -> after"), out_of_date (get_harness_data's: what
        still differs from the saved wiring diagrams: success false, the error names the
        first differences, or why the project could not be reloaded and what to do;
        its not_imported, which no import settles, does not count), nothing_to_import
        (beside such a failure: Altium, the project just reloaded, found nothing to
        import; look in Altium whether the layout is right as it is),
        wires_without_part, unrouted_wires, newly_unrouted_wires, unassigned_pins,
        pin_repair and, when a shown physical view stores a picture without its part,
        empty_physical_views / newly_empty_physical_views (the import re-rendered it
        empty: success false) with a hint, project_reloaded when the project was
        reloaded, connectors_replaced (success false, not saved) as above,
        wire_side_check (edit_harness_layout's: each connector's wire side against
        its bundle, from the database library's "Layout Wire Side" column; a
        connector facing away is a warning: turn it with edit_harness_layout); for a
        drawing items_moved, items_resized, items_added, items_removed,
        projections_emptied and the review's issues.
    """
    from harness_drawing import review_drawing

    path = Path(document_path).resolve() if document_path else None
    if (
        not path
        or not path.exists()
        or path.suffix.lower() not in (".ldrdoc", ".hardwf", ".prjhar", ".prjmbd")
    ):
        return json.dumps(
            {
                "success": False,
                "error": (
                    "document_path to a .LdrDoc, .HarDwf, .PrjHar or .PrjMbd "
                    f"is required: {document_path!r}"
                ),
            }
        )
    targets = _harness_import_targets(path)
    if not targets:
        return json.dumps(
            {
                "success": False,
                "error": f"{path.name} has no layout or Draftsman drawing",
            }
        )
    refused = [
        {"document": str(doc), **json.loads(refusal)}
        for doc in targets
        if doc.suffix.lower() == ".ldrdoc"
        and (refusal := _closed_beta_refusal(str(doc), allow_closed_beta_loss))
    ]
    if refused:
        error = "; ".join(f"{Path(d['document']).name}: {d['error']}" for d in refused)
        return json.dumps(
            {"success": False, "error": error, "documents": refused},
            indent=2,
            ensure_ascii=False,
        )

    documents = []
    stuck_at = ""  # the document after which Altium cannot be used (altium_answers)
    for doc in targets:
        is_layout = doc.suffix.lower() == ".ldrdoc"
        entry: dict[str, Any] = {"document": str(doc)}
        documents.append(entry)
        if stuck_at:
            entry.update(
                success=False,
                error=f"not imported after the failure at {stuck_at}: see its error",
            )
            continue
        if not doc.exists():
            entry.update(success=False, error="file not found")
            continue
        no_bom = _drawing_without_bom(doc)
        if no_bom:
            added = await _add_bom_document(no_bom)
            if not added["success"]:
                entry.update(
                    success=False,
                    error=(
                        f"{no_bom.name} has no BOM document (.BomDoc), without "
                        "which Draftsman stops the import at one modal 'Missing "
                        "ActiveBom document' box per view and table, and adding "
                        f"one failed: {added['error']}. Nothing was imported"
                    ),
                )
                continue
            entry["bom_document_added"] = {
                **added,
                "note": (
                    f"{no_bom.name} had no BOM document, which a Draftsman "
                    f"import needs: {Path(added['bom_document']).name} was "
                    + ("created with Altium's default ActiveBOM settings and "
                       if added["created"] else "(already on disk) ")
                    + "added to the project (project saved). Tell the user; "
                    "its columns and options can be changed in Altium"
                ),
            }
        try:
            before = parse_ldrdoc(doc) if is_layout else review_drawing(doc)
        except Exception as e:  # noqa: BLE001 - report per document
            entry.update(success=False, error=f"could not read the saved file: {e}")
            continue
        synced_before = harness_sync.read_layout(doc) if is_layout else None
        run = await _run_harness_import(
            doc, before if is_layout else None, reload_project
        )
        opened = run["open"] or {}
        entry.update(opened)
        entry.update(run["result"])
        entry["document"] = str(doc)
        entry["attempts"] = run["attempts"]
        if run["sync_gaps"]:
            entry["sync_gaps"] = run["sync_gaps"]
        answers = run["altium_answers"]
        if entry.get("changed") and entry.get("saved"):
            await _report_harness_import(ctx, doc, is_layout, before, entry, answers)
            _report_layout_changes(doc, synced_before, entry)
        elif is_layout and (dropped := _dropped_models(before, str(doc))):
            entry.setdefault("warnings", []).extend(dropped)
        if is_layout and entry.get("saved"):
            entry["out_of_date"] = harness_sync.out_of_date(doc)
            if entry["out_of_date"]["up_to_date"] is False:
                entry["success"] = False
                entry.setdefault("error", f"{_STILL_DIFFERS}: see out_of_date")
        if not answers:
            stuck_at = doc.name
            if opened.get("success") and not opened.get("was_open"):
                entry["closed"] = False
        elif opened.get("success") and not opened.get("was_open"):
            closed = await _multiboard_document("close", doc)
            entry["closed"] = bool(
                closed and closed.get("success") and not closed.get("open")
            )
    return json.dumps(
        {
            "success": all(d.get("success") for d in documents),
            "documents": documents,
        },
        indent=2,
        ensure_ascii=False,
    )


def _layout_sync_gaps(layout: dict[str, Any], project: Path) -> list[str]:
    """Wires of the project's wiring diagrams the saved layout does not carry
    as they are: missing, or with another part number. Empty when in sync."""
    source = {
        w["unique_id"]: w
        for wirdoc in get_harness_wiring_docs(project)
        for w in parse_wirdoc(wirdoc)["wires"]
    }
    in_layout = {w["designator"] for w in layout["wires"]}
    gaps = [
        f"{name}: not in the layout"
        for name in sorted({w["designator"] for w in source.values()} - in_layout)
    ]
    for w in layout["wires"]:
        src = source.get(w.get("origin_uid"))
        if src and (src.get("design_item_id") or "") != (w.get("part_number") or ""):
            gaps.append(
                f"{w['designator']}: part {w.get('part_number') or '(none)'}, "
                f"wiring diagram {src.get('design_item_id') or '(none)'}"
            )
    return gaps


_STILL_DIFFERS = "the saved layout still differs from the wiring diagrams"
_NOTHING_FOUND = (
    ". With the project freshly loaded Altium found nothing to import: either it does not "
    "import these differences, and the rest of the layout is up to date, or the import did "
    "not run. Compare the first one in Altium"
)


def _layout_differences(doc: Path, layout: dict[str, Any], project: Path) -> list[str]:
    """What the saved layout still lacks of its wiring diagrams, as texts: the first
    changes of harness_sync.out_of_date, without those no import ever makes. When the
    files cannot be compared so, the wires and wire parts only (_layout_sync_gaps)."""
    report = harness_sync.out_of_date(doc)
    if report["up_to_date"] is None:
        return _layout_sync_gaps(layout, project)
    return [] if report["up_to_date"] else harness_sync.difference_texts(report)


# Seconds to wait before each import attempt. A layout still differing from its
# wiring diagrams after the first is imported again from the reloaded project, or,
# when that attempt had reloaded it already, after the longer wait: Altium imports
# from a model in memory that script edits of a wiring diagram do not always refresh.
HARNESS_IMPORT_WAITS = (1.0, 5.0)

# Standalone scripts (run_altium_script) that open, import and save, each a run
# of its own. Written so because a save in a bridge run wrote the layout
# without the import Altium held in memory (2026-10-29), while the same save
# as a standalone script wrote it. The bridge then ran as a script project;
# since it runs a script file (upstream v0.6.1) a bridge save keeps the import
# (verified 2026-11-04), so these steps could move into the bridge. Every
# script first focuses the document as the Projects panel does - a closed one
# is opened through its project (IDocument.DM_OpenAndFocusDocument), an open
# one only shown: on an open document DM_OpenAndFocusDocument reloads it from
# disk once the run
# returns, discarding its unsaved changes - and checks that the document and
# its project are focused; S2 holds the error if not.
_FOCUS_PRELUDE = """S1 := '{path}';
S2 := '';
S4 := '';
Obj3 := nil;
for I1 := 0 to GetWorkspace.DM_ProjectCount - 1 do
begin
    Obj1 := GetWorkspace.DM_Projects(I1);
    for I2 := 0 to Obj1.DM_LogicalDocumentCount - 1 do
        if UpperCase(Obj1.DM_LogicalDocuments(I2).DM_FullPath) = UpperCase(S1) then
        begin
            Obj3 := Obj1.DM_LogicalDocuments(I2);
            S4 := Obj1.DM_ProjectFullPath;
        end;
end;
if Obj3 = nil then
    S2 := 'error: no open project holds the document'
else
begin
    Obj5 := Client.GetDocumentByPath(S1);
    if Obj5 = nil then
    begin
        SandboxLog('open');
        Obj3.DM_OpenAndFocusDocument;
    end
    else
        Client.ShowDocument(Obj5);
    Obj4 := Client.GetCurrentView;
    if (Obj4 = nil) or (UpperCase(Obj4.OwnerDocument.FileName) <> UpperCase(S1)) then
        S2 := 'error: Altium did not focus the document'
    else if (UpperCase(GetWorkspace.DM_FocusedProject.DM_ProjectFullPath) <> UpperCase(S4)) then
        S2 := 'error: Altium did not focus the project of the document';
end;
"""

_OPEN_SCRIPT = (
    _FOCUS_PRELUDE
    + """if S2 <> '' then
    ResultText := S2
else
    ResultText := 'opened';"""
)

_IMPORT_SCRIPT = (
    _FOCUS_PRELUDE
    + """if S2 <> '' then
    ResultText := S2 + '; nothing was imported'
else
begin
    SandboxLog('{process}');
    ResetParameters;
    RunProcess('{process}');
    ResultText := 'imported';
end;"""
)

_SAVE_SCRIPT = (
    _FOCUS_PRELUDE
    + """if S2 <> '' then
    ResultText := S2 + '; nothing was saved'
else if Obj5 = nil then
    ResultText := 'error: the document is not open in Altium'
else
begin
    // Obj5 is late bound: 'if Obj5.Modified then' always reads False
    B1 := 0;
    S5 := 'True';
    if BoolToStr(Obj5.Modified, True) = 'True' then
    begin
        B1 := 1;
        SandboxLog('save');
        S5 := BoolToStr(Obj5.DoFileSave(''), True);
    end;
    // A view-only project ignores both the modified mark and the save
    if BoolToStr(GetWorkspace.DM_FocusedProject.DM_IsViewOnly, True) = 'True' then
        ResultText := 'error: the document was not saved: its project is view-only in Altium'
    else if (S5 <> 'True') or (BoolToStr(Obj5.Modified, True) = 'True') then
        ResultText := 'error: the document was not saved'
    else
        ResultText := 'saved ' + IntToStr(B1);
end;"""
)

# The layout's connectors as Altium holds them after an import, before the
# save: one "<UniqueId>=<designator>" line each (_layout_connectors_in_memory).
_LAYOUT_CONNECTORS_SCRIPT = (
    _FOCUS_PRELUDE
    + """if S2 <> '' then
    ResultText := S2
else
begin
    SandboxLog('read connectors');
    Obj6 := SchServer.GetSchDocumentByPath(S1);
    S3 := 'LAYOUT_CONNECTORS';
    if Obj6 <> nil then
    begin
        Obj7 := Obj6.SchIterator_Create;
        Obj7.AddFilter_ObjectSet(MkSet(81));
        Obj8 := Obj7.FirstSchObject;
        while Obj8 <> nil do
        begin
            if Obj8.Container.ObjectId = Obj6.ObjectId then
                S3 := S3 + #13#10 + Obj8.UniqueId + '=' + Obj8.Designator.Text;
            Obj8 := Obj7.NextSchObject;
        end;
        Obj6.SchIterator_Destroy(Obj7);
        ResultText := S3;
    end
    else
        ResultText := 'error: Altium has no layout drawing at that path';
end;"""
)

# Drop an import Altium holds in memory: mark the document unmodified and
# close it, which then asks nothing (WorkspaceManager:CloseObject with
# PromptToSave False still raised a save prompt on a modified layout).
_DISCARD_SCRIPT = """S1 := '{path}';
Obj5 := Client.GetDocumentByPath(S1);
if Obj5 = nil then
    ResultText := 'discarded'
else
begin
    SandboxLog('discard');
    Obj5.SetModified(False);
    Client.CloseDocument(Obj5);
    if Client.GetDocumentByPath(S1) = nil then
        ResultText := 'discarded'
    else
        ResultText := 'error: the document is still open in Altium';
end;"""


def _parse_layout_connectors(text: str) -> list[tuple[str, str]] | None:
    """(UniqueId, designator) of each layout connector _LAYOUT_CONNECTORS_SCRIPT
    listed, or None when text is not its answer."""
    lines = text.replace("\r", "").split("\n")
    if not lines or lines[0] != "LAYOUT_CONNECTORS":
        return None
    out = []
    for line in lines[1:]:
        uid, sep, designator = line.partition("=")
        if sep:
            out.append((uid, designator))
    return out


def _wiring_component_uids(project: Path) -> set[str]:
    """UniqueIds of the connectors and splices in the project's saved wiring
    diagrams: the originals a layout object's origin id may name."""
    uids: set[str] = set()
    for wirdoc in get_harness_wiring_docs(project):
        parsed = parse_wirdoc(wirdoc)
        for kind in ("connectors", "splices"):
            uids.update(o.get("unique_id", "") for o in parsed.get(kind, []))
    uids.discard("")
    return uids


def _replaced_connectors(
    before: dict[str, Any], in_memory: list[tuple[str, str]], wiring_uids: set[str]
) -> list[str]:
    """Designators of layout connectors an import dropped and placed again
    although their wiring-diagram original is unchanged.

    Altium's import updates a layout connector in place when it finds the
    wiring object its origin id names, and otherwise removes it and creates a
    new one (new UniqueId, out of its connection point, wires unrouted). A
    connector of the saved layout whose UniqueId is gone after the import,
    while every wiring object its origin id names (a multi-part connector
    joins its parts' ids with '#') is still in the saved wiring diagrams, was
    replaced by mistake: Altium matched it against a stale in-memory model of
    the wiring diagrams. A connector whose original was deleted or swapped
    is a real replacement and is not listed."""
    now = {uid for uid, _ in in_memory}
    out = set()
    for conn in before.get("connectors", []):
        uid = conn.get("unique_id") or ""
        origin = conn.get("origin_uid") or ""
        if not uid or not origin or uid in now:
            continue
        if all(part in wiring_uids for part in origin.split("#")):
            out.add(conn.get("designator") or uid)
    return sorted(out)


# A failed bridge command or script run says with these that Altium is stuck
_STUCK_KEYS = ("executor_wedged", "still_running", "altium_exited")


async def _reload_harness_project(doc: Path) -> dict[str, Any]:
    """Close the layout's harness project and open it again (edit_harness_layout's
    RELOADPROJECT run; a child of an open .PrjMbd reopens with its parent), so
    Altium rebuilds its model of the wiring diagrams from the saved files.
    Refused while a document of the project or a project file it closes has unsaved
    changes: "unsaved" names them. Any other failure leaves open whether Altium
    still answers."""
    lines = [_spec_line("DOCUMENT", str(doc)), _spec_line("RELOADPROJECT")]
    try:
        async with altium_bridge.exclusive():
            HARNESS_LAYOUT_SPEC_FILE.parent.mkdir(parents=True, exist_ok=True)
            write_altium_text(HARNESS_LAYOUT_SPEC_FILE, "\n".join(lines) + "\n")
            response = await altium_bridge._execute_command_locked(
                "edit_harness_layout", {}
            )
    except TimeoutError as e:
        return {"success": False, "error": str(e)}
    if not response.get("success", False):
        stuck = {k: response[k] for k in _STUCK_KEYS if response.get(k)}
        return {"success": False, "error": response.get("error", "unknown error"), **stuck}
    out = response.get("result", {})
    if isinstance(out, str):
        try:
            out = json.loads(out)
        except ValueError:
            return {"success": False, "error": out}
    if not out.get("project_reloaded"):
        out = {**out, "success": False}
        out.setdefault("error", "project not reloaded")
    return out


def _import_left_behind(out: dict[str, Any], process: str) -> dict[str, bool]:
    """What a failed run of _IMPORT_SCRIPT (run_altium_script's reply) may have left
    in Altium, as _checked_import's keys. The script logs process right before it
    runs it. Without that step nothing was imported, unless the script may still
    start (launched, no step logged yet) or go on (executor_wedged)."""
    steps = out.get("steps")
    if process in (steps or []):
        return {"import_held": True}
    never_started = steps is None or out.get("error") == "compile error"
    if out.get("executor_wedged") or not (steps or never_started):
        return {"import_held": True, "no_answer": True}
    return {}


async def _harness_import_script(template: str, doc: Path, process: str = "") -> dict:
    """Run one of the import scripts on doc: {"success", "text"} or an error.
    process: of _IMPORT_SCRIPT, whose error comes with _import_left_behind."""
    script = template.format(path=str(doc).replace("'", "''"), process=process)
    out = json.loads(await run_altium_script(None, script, 180))
    text = str(out.get("result", ""))
    if not out.get("success"):
        return {
            "success": False,
            "error": out.get("altium_message") or out.get("error", "script failed"),
            "executor_wedged": out.get("executor_wedged", False),
            **{k: True for k in _STUCK_KEYS[1:] if out.get(k)},
            **(_import_left_behind(out, process) if process else {}),
        }
    if text.startswith("error: "):
        view_only = {"view_only": True} if "is view-only" in text else {}
        return {"success": False, "error": text[len("error: ") :], **view_only}
    return {"success": True, "text": text}


_REPLACED_HINT = (
    "Altium's import dropped and placed again connectors whose wiring-diagram "
    "originals are unchanged (they would leave their connection points and "
    "unroute their wires): its in-memory model of the wiring diagrams no "
    "longer matched the saved files."
)


async def _checked_import(
    doc: Path,
    process: str,
    before: dict[str, Any] | None,
    project: Path,
    reload_first: bool,
    reloaded: bool,
) -> dict[str, Any]:
    """Altium's import into doc (open and focused), not saved. For a layout
    (before: the saved layout as parsed), the connectors Altium then holds are
    compared with before (_replaced_connectors). When the import replaced
    connectors by mistake, it is discarded, the project is reloaded from disk
    and the import runs once more; replaced again, it is discarded and the
    result fails with connectors_replaced. reload_first reloads the project
    before the first import.
    reloaded: this call of the tool has reloaded it already, which it does once.
    "project_reloaded" is set when a reload ran, "no_answer" when Altium may be
    stuck (a reload failed, but not for unsaved changes), still holds the import
    that should be discarded or may yet run it, "import_held" when a failure left,
    or with "no_answer" may have left, an import in Altium that nobody tried to
    discard."""
    replaced_before = False

    async def reload() -> dict[str, Any]:
        nonlocal reloaded
        out = await _reload_harness_project(doc)
        if not out.get("success"):
            why = str(out.get("error", "unknown error")).removeprefix("project not reloaded: ")
            if out.get("unsaved"):
                why = (
                    f"unsaved changes in {out['unsaved']}. Save them in Altium (or discard "
                    "them), then import again"
                )
            return {
                "success": False,
                "error": f"project not reloaded: {why}",
                **({} if out.get("unsaved") else {"no_answer": True}),
                **{k: out[k] for k in _STUCK_KEYS if out.get(k)},
            }
        reloaded = True
        return await _harness_import_script(_OPEN_SCRIPT, doc)

    def done(out: dict[str, Any]) -> dict[str, Any]:
        return {**out, "project_reloaded": True} if reloaded else out

    if reload_first:
        shown = await reload()
        if not shown.get("success"):
            return done(shown)
    wiring_uids: set[str] | None = None
    while True:
        result = await _harness_import_script(_IMPORT_SCRIPT, doc, process)
        if not result.get("success"):
            return done(result)
        if before is None:
            return done(result)
        read = await _harness_import_script(_LAYOUT_CONNECTORS_SCRIPT, doc)
        if not read.get("success"):
            return done({**read, "import_held": True})
        in_memory = _parse_layout_connectors(read["text"])
        if in_memory is None:
            return done(
                {
                    "success": False,
                    "error": f"unexpected answer listing the connectors: {read['text'][:200]!r}",
                    "import_held": True,
                }
            )
        now = {uid for uid, _ in in_memory}
        if any(
            c.get("unique_id") and c.get("origin_uid") and c["unique_id"] not in now
            for c in before.get("connectors", [])
        ):
            if wiring_uids is None:
                wiring_uids = _wiring_component_uids(project)
            replaced = _replaced_connectors(before, in_memory, wiring_uids)
        else:
            replaced = []
        if not replaced:
            return done(result)
        failed: dict[str, Any] = {
            "success": False,
            "saved": False,
            "connectors_replaced": replaced,
        }
        discarded = await _harness_import_script(_DISCARD_SCRIPT, doc)
        if not discarded.get("success"):
            failed["error"] = (
                f"{_REPLACED_HINT} The import could not be discarded and is still "
                f"unsaved in Altium ({discarded.get('error')}): close the layout "
                "without saving."
            )
            # marked unmodified, so no other document may be built from it
            failed["no_answer"] = True
            failed.update({k: discarded[k] for k in _STUCK_KEYS if discarded.get(k)})
            return done(failed)
        if reloaded:
            failed["error"] = (
                f"{_REPLACED_HINT} It did so {'again ' if replaced_before else ''}after the "
                "project was reloaded from disk; that import was not saved. Restart Altium "
                "and import again."
            )
            return done(failed)
        replaced_before = True
        shown = await reload()
        if not shown.pop("success"):
            why = shown.pop("error")
            failed.update(shown, error=f"{_REPLACED_HINT} That import was not saved; {why}")
            return done(failed)


async def _drop_unsaved_import(doc: Path) -> tuple[bool, bool]:
    """After a failed import: (discarded, Altium shows doc as saved again)."""
    if not (await _harness_import_script(_DISCARD_SCRIPT, doc)).get("success"):
        return False, False
    shown = await _harness_import_script(_OPEN_SCRIPT, doc)
    return True, bool(shown.get("success"))


async def _run_harness_import(
    doc: Path, before: dict[str, Any] | None = None, reload_project: bool = False
) -> dict[str, Any]:
    """Check (bridge command import_harness_changes), then open, import and
    save one document, each a standalone script run (_FOCUS_PRELUDE). A layout
    (before: its saved state as parsed) is checked before each save for
    connectors the import replaced by mistake (_checked_import: discarded,
    project reloaded, imported again) and against the wiring diagrams after
    the save (_layout_differences); while they differ, the project is reloaded
    from disk, once per call and only when nothing in it is unsaved, and imported
    once more. reload_project reloads it before the first import already.
    Returns {"open": the check's result or None, "result": {success, saved,
    changed} or the failed step's error (saved, changed: what an earlier attempt
    put on disk), "attempts", "sync_gaps", "altium_answers": Altium can be asked
    for more and holds the drawing as saved}."""

    def early(opened: dict | None, result: dict[str, Any]) -> dict[str, Any]:
        answers = not any(result.get(k) for k in _STUCK_KEYS)
        return {"open": opened, "result": result, "attempts": 0, "sync_gaps": [],
                "altium_answers": answers}

    try:
        response = await altium_bridge.execute_command(
            "import_harness_changes", {"document_path": str(doc)}
        )
    except TimeoutError as e:
        response = {"success": False, "error": str(e)}
    if not response.get("success", False):
        stuck = {k: response[k] for k in _STUCK_KEYS if response.get(k)}
        return early(None, {"success": False, "error": response.get("error", "unknown error"), **stuck})
    opened = response.get("result", {})
    if isinstance(opened, str):
        try:
            opened = json.loads(opened)
        except ValueError:
            opened = {
                "success": False,
                "error": f"unexpected Altium reply: {opened[:200]!r}",
            }
    if not opened.get("success"):
        return early(opened, opened)
    shown = await _harness_import_script(_OPEN_SCRIPT, doc)
    if not shown.get("success"):
        return early(opened, shown)

    attempts = 0
    gaps: list[str] = []
    changed = saved_now = False
    reloaded = False
    answers = True
    result: dict[str, Any] = {}
    is_layout = doc.suffix.lower() == ".ldrdoc"
    project = Path(opened.get("project") or "")
    for wait in HARNESS_IMPORT_WAITS:
        attempts += 1
        reload_first = reload_project if attempts == 1 else not reloaded
        if attempts == 1 or not reload_first:
            await asyncio.sleep(wait)
        result = await _checked_import(
            doc,
            opened.get("process", ""),
            before if is_layout else None,
            project,
            reload_first,
            reloaded=reloaded,
        )
        reloaded = bool(result.pop("project_reloaded", False))
        answers = not result.pop("no_answer", False)
        held = bool(result.pop("import_held", False))
        if result.get("success"):
            result = await _harness_import_script(_SAVE_SCRIPT, doc)
            held = not result.get("success")
        if not result.get("success"):
            answers = answers and not any(result.get(k) for k in _STUCK_KEYS)
            if held:
                discarded = False
                if answers:
                    discarded, answers = await _drop_unsaved_import(doc)
                result["error"] = f"{result.get('error')}. " + (
                    "The import was discarded"
                    if discarded
                    else "The import may still be unsaved in Altium: close the document "
                    "there without saving"
                )
            elif answers and "connectors_replaced" in result:  # discarded, so closed
                answers = bool((await _harness_import_script(_OPEN_SCRIPT, doc)).get("success"))
            if attempts > 1:  # the first import is on disk
                result.update(
                    saved=True,
                    changed=changed,
                    error=f"{_STILL_DIFFERS} ({'; '.join(gaps[:3])}) and could not be "
                    f"imported once more: {result.get('error')}",
                )
            break
        saved_now = result.pop("text") == "saved 1"
        changed = changed or saved_now
        result.update(saved=True, changed=changed)
        if not is_layout:
            break
        # The saved layout is the reference for the next attempt's check
        before = parse_ldrdoc(doc)
        gaps = _layout_differences(doc, before, project)
        if not gaps:
            break
    if reloaded:
        result["project_reloaded"] = True
    if gaps and result.get("success"):
        result.update(
            success=False,
            error=f"{_STILL_DIFFERS} after a second import"
            + (", the project reloaded from disk" if reloaded else "")
            + f": {'; '.join(gaps[:3])}",
        )
        if reloaded and not saved_now:
            # no success: an import that did not run looks the same
            result["nothing_to_import"] = True
            result["error"] += _NOTHING_FOUND
    return {
        "open": opened, "result": result, "attempts": attempts, "sync_gaps": gaps,
        "altium_answers": answers,
    }


_NOT_ASKED = (
    "Altium was not asked after the failure (see error): it may be stuck, or hold an import "
    "that is not saved. Close the drawing there without saving, then import again"
)


async def _report_harness_import(
    ctx: Context, doc: Path, is_layout: bool, before: dict[str, Any], entry: dict,
    altium_answers: bool = True,
) -> None:
    """After an import: repair a layout's connection point pins, and add what
    changed to entry (success False when wires lost their route or a drawing
    lost a component projection). Not altium_answers: from the saved file alone,
    without the repair and the bundle check."""
    from harness_drawing import review_drawing

    if not is_layout:
        entry.update(_drawing_import_report(before, review_drawing(doc)))
        if entry["projections_emptied"]:
            entry["success"] = False
        return
    after = parse_ldrdoc(doc)
    # Repair only pins that carry a wire: an unassigned pin without one routes
    # nothing, and the repair costs a save and reload of the drawing
    wired = {w.get(end) for w in after["wires"] for end in ("end1", "end2")}
    unheld = any(
        f"{c['designator']}.{p}" in wired
        for c in after["connectors"]
        for p in c.get("unassigned_pins", [])
    )
    if unheld and not altium_answers:
        entry["pin_repair"] = {"success": False, "error": f"not repaired: {_NOT_ASKED}"}
        entry["success"] = False
    elif unheld:
        # A split connector's pins go back to the points that held them before
        lost, notes = pins_lost_by_import(before, after)
        repair = json.loads(
            await edit_harness_layout(
                ctx,
                str(doc),
                allow_closed_beta_loss=True,  # import_harness_changes has checked it
                **({"connection_points": lost} if lost else {}),
            )
        )
        entry["pin_repair"] = {
            k: repair.get(k)
            for k in ("success", "saved", "connection_point_pins_synced", "error", "errors")
            if k in repair
        }
        if notes:
            entry["pin_repair"]["notes"] = notes
        if not repair.get("success"):
            entry["success"] = False
        after = parse_ldrdoc(doc)
    entry.update(_layout_import_report(before, after))
    entry.update(_empty_views_report(before, after))
    models = embedded_models_warning(before, after)
    if models:
        entry.setdefault("warnings", []).append(models)
    if altium_answers:
        entry["bundle_check"] = await _altium_bundle_check(doc, after)
    else:
        entry["bundle_check"] = {"checked": False, "error": _NOT_ASKED}
    # connectors the import placed (or left) with their wire side away from their
    # bundle: reported, to be turned with edit_harness_layout
    sides = _wire_side_report(doc, after)
    entry["wire_side_check"] = sides
    if sides["problems"]:
        entry.setdefault("warnings", []).extend(f"wire side: {p}" for p in sides["problems"])
    if (
        entry["newly_unrouted_wires"]
        or entry.get("newly_empty_physical_views")
        or entry["bundle_check"].get("mismatches")
    ):
        entry["success"] = False
