"""Multi-board schematic tools (.MbsDoc).

- get_multiboard_data reads the saved schematic and its harness projects
  (multiboard.py) and works without Altium.
- edit_multiboard_schematic edits the saved file (multiboard_edit.py; Altium's
  multi-board editor has no script interface); Altium is asked only to close
  the document before the write and to open it again afterwards.
- get_kit_bom lists what one system is made of, from the saved files
  (kit_bom.py); it works without Altium and writes only the CSV asked for.
- export_multiboard_schematic has Altium draw the schematic into a PDF, SVG or
  PNG file.
- _check_with_altium compares the reading of the file with what Altium's own
  loader finds in it (multiboard_check.py): after an edit, and on request.
- _multiboard_document is that hold on a document the server edits on disk
  (bridge command multiboard_document, AltiumScript/multiboard_document.pas);
  the Draftsman and import tools use it too.

main.py imports this module, which registers its tools on main's server with
main's _tool() (see the note where main.py imports it).

Tests (synthetic data, bridge mocked): tests/test_multiboard.py,
tests/test_multiboard_edit.py, tests/test_multiboard_export.py,
tests/test_kit_bom.py.
"""

import json
import os
import uuid
from pathlib import Path

from altium_files import read_altium_text
from csv_dblib import find_dblib, load_dblib
from main import EXCHANGE_DIR, _disk_source, _tool, altium_bridge, logger
from mcp.server.mcpserver import Context


@_tool(read_only=True)
async def get_multiboard_data(
    ctx: Context,
    file_path: str = "",
    harness_map: dict | None = None,
    entry_map: dict | None = None,
    include_pins: bool = True,
    include_geometry: bool = False,
    check_with_altium: bool = False,
) -> str:
    """
    Read and review an Altium multi-board schematic (.MbsDoc) against its harness
    projects; read-only, works without Altium on the SAVED files
    (check_with_altium excepted).

    It lists the blocks (Custom Parts, child-project modules, custom_connection
    placed components) with their entries (gender, system, parameters), linked
    library components (a block's components: which entries each one has) and pins (pin name = the net name Altium gives it), and the
    connections (harness, cable, direct, wire, wire_group). Harness and cable
    entries (termination: Connector, CrimpFerrule or WireTermination) mate a block
    entry, or another harness's entry through an inline connector pair (with its pin
    pairs). Direct, wire and wire_group connections list the two block entries they
    mate in ends. A PCB module entry's part_number is its component's comment
    (part_source: comment); a merged entry has merged and components.
    child_projects kinds: harness (harness_designator: its HarnessDesignator
    parameter), pcb, multiboard (a nested project, not followed). conflicts: the net
    name conflicts Altium stored (where, old_net, net, resolved). Different net
    names on two mated pins are normal and not reported.
    Each harness connection is matched to a harness project (.PrjHar) of the
    multi-board project (matched_by: harness_map, harness_designator or
    part_numbers = the library's Mating Part, either way), each harness entry to one
    connector of that project. Nets are traced pin by pin from device pin to device
    pin through the harness wires, inline connectors, the pin pairs of direct, wire,
    wire group and cable connections (traced: false where none are stored) and
    across a PCB module (same net name on the same board only).
    Two harness connections built from the same project are traced as two instances.

    issues (severity error / warning / info):
      dangling_entry - harness entry mating nothing (not a System Entry). Altium only
        joins two harnesses by an inline connector made by placing an entry ON a
        harness line (it splits that harness in two); an open harness end cannot be
        dropped onto another harness.
      net_conflict (unresolved stored conflict), harness_designator_clash (two
      projects name one connection), harness_designator_mismatch (the part numbers
      fit another project better), unconnected_entry, entry_without_component,
      component_not_in_library,
      harness_not_linked (normal unless Altium's beta harness source option is used),
      duplicate_title,
      no_harness_connector (no connector of the matched project mates the device: wrong
        port, key or part; info on a crimp / wire termination end),
      ambiguous_harness_connector (several identical connectors fit: pass entry_map),
      duplicate_harness_connector (different connectors of a harness share a
        designator: none is traced, and an entry one may belong to is in_doubt),
      pin_missing_on_device / pin_missing_on_harness, merged_entry_not_traced,
      wired_to_unused_pin (harness wire on a device pin named NC / RSVD),
      single_device_net (a wired net that reaches no other device pin, with every
        harness connector on it mapped).

    Args:
        file_path: .MbsDoc or .PrjMbd. Default: the first .PrjMbd in the workspace.
        harness_map: {"H_1": "<harness project name or path>"} to force the project of
            a harness connection.
        entry_map: {"H_3": {"Entry_5": "P5"}} to assign harness entries to harness
            connector designators where identical connectors make it ambiguous.
        include_pins: per-pin tables (pin_review) and traced nets (system_nets). Turn
            off for a short structural answer.
        include_geometry: also the drawn shape of each connection (geometry: entry
            points with their connect positions and directions, junctions, line
            segments; y up, grid_size units), to plan edit_multiboard_schematic
            routes.
        check_with_altium: also have Altium's own loader read the document and
            compare its blocks, the entries of each block and the number of
            connections with this reading (altium_check: {ran, matches,
            differences, altium, note} or {ran: false, reason}). Needs a running
            Altium. A document it does not hold is opened and closed again only for
            the first check of an Altium session; the focus is then given back.

    Returns:
        JSON with summary, project, parameters, child_projects, library, blocks,
        connections, inline_links, conflicts, harness_review (matched_project,
        matched_by, entries -> connector or candidates), pin_review [{entry, harness, pins [{pin, device, harness, net}],
        unwired_pins}], system_nets [{harness_nets, devices, unmapped_harness_pins,
        system_entries (System Entry ends on the net: it leaves this schematic there, so
        it is no single_device_net), not_followed (connections the net enters that
        could not be traced)}], issues and (on request) geometry. An entry marked
        System Entry has system: true.
    """
    from multiboard import drawing_geometry, find_workspace_prjmbd, review_multiboard

    p = (
        Path(file_path.strip())
        if file_path and file_path.strip()
        else find_workspace_prjmbd()
    )
    if not p or not p.exists() or p.suffix.lower() not in (".mbsdoc", ".prjmbd"):
        return json.dumps(
            {"success": False, "error": f"No .MbsDoc or .PrjMbd found ('{file_path}')"}
        )
    try:
        data = review_multiboard(
            p, harness_map=harness_map, entry_map=entry_map, include_pins=include_pins
        )
        if include_geometry:
            data["geometry"] = drawing_geometry(data["file_path"])
    except Exception as e:
        logger.error(f"Error reviewing multi-board schematic: {e}")
        return json.dumps({"success": False, "error": f"Could not read {p}: {e!s}"})
    data.update(_disk_source(Path(data["file_path"])))
    if check_with_altium:
        # the path as given finds a document Altium holds under a mapped drive
        document = (
            Path(os.path.abspath(p)) if p.suffix.lower() == ".mbsdoc" else None
        )
        data["altium_check"] = await _check_with_altium(
            document or Path(data["file_path"])
        )
    return json.dumps({"success": True, **data}, indent=2, ensure_ascii=False)


@_tool()
async def get_kit_bom(
    ctx: Context,
    file_path: str = "",
    include_parts: bool = False,
    harness_map: dict | None = None,
    device_map: dict | None = None,
    field_names: dict | None = None,
    dblib_path: str = "",
    csv_path: str = "",
    overwrite: bool = False,
    project_quantities: dict | None = None,
) -> str:
    """
    Kit BOM of a multi-board system: what to buy or build for ONE system, from the
    SAVED files, without Altium (whose own system BOM leaves out Custom Parts). It
    changes no design file; it writes a CSV only when csv_path is given.

    One line per harness project, PCB or nested multi-board project, cable and device
    (Custom Part, Custom Connection) of the multi-board schematic, with part number,
    description, manufacturer data from the database library (.DbLib) and quantity.
    Nothing is dropped: what has no part number, project or library row is a line with
    an issue, and a quantity the files do not settle is null with quantity_reason.

    How to use it: call it without include_parts first and settle the lines whose
    quantity is null or part number is missing (harness_map, project_quantities,
    device_map). Then, for the parts, pass include_parts with csv_path: the parts of a
    whole system are a long answer, and with a CSV they are only in the file.

    - harness: quantity = the harness connections of the project: by harness_map, else
      the project the schematic links, else as get_multiboard_data matches them. Null
      when a match by part numbers fits only in part, another harness project's wiring
      diagram is missing or damaged, or several connections fit together on one harness
      (harness_map naming each says that they are several). A connection without a project is a line of its own.
    - pcb / multiboard: quantity = the modules that use the project; a child project
      no module uses is a line with quantity null. Variants are not in the file.
    - device: the file has no part number for the block, only the components it links,
      often just its connectors. Used, in this order: device_map, a part number
      parameter of the block, the one linked component whose library row states a
      component type that belongs in a BOM (part_number_source: linked_component; may be
      only a connector).
      Without a part number each block is a line; same_linked_parts_as names blocks
      that link the same components. Linked components are in linked_parts, never lines.

    Args:
        file_path: .PrjMbd or .MbsDoc. Default: the first .PrjMbd in the workspace.
        include_parts: each harness's own parts under its line: connectors, crimps,
            seals, plugs, associated parts, wires, cables, coverings, labels, with
            quantity_per_harness and quantity_total (all harnesses of the line); wires,
            cables and coverings also length_mm_per_harness / length_mm_total from the
            layout drawing (null with length_missing where one has none).
            parts_left_out: objects that are no BOM part, with the reason.
        harness_map: {"H_1": "<harness project name or path>"}; H_1 must be a harness
            connection of the schematic.
        device_map: {"MOD_1": "<part number>"}, or {"MOD_2": {"part_number": "...",
            "same_as": "MOD_1", "separate": true}}: same_as = both blocks are one
            device; separate = a device of its own although it shows other connectors
            than another block of the same part number.
        field_names: names used here for part_number, title, revision, description,
            manufacturer, manufacturer_part_number (project parameters and library
            columns), when the common ones do not fit, e.g. {"part_number": "Item No"}.
        dblib_path: the CSV-backed .DbLib. Default: found from the schematic's folder.
        csv_path: full path of a .csv to write as well (UTF-8 with byte order mark; Level 1
            = line, 2 = part of the harness above, its Quantity being the total). Text
            that would run as a formula gets a leading apostrophe.
        overwrite: replace csv_path if it is a kit BOM this tool wrote; no other file is
            ever replaced.
        project_quantities: {"<child project name or path>": number in one system} for
            harness and board projects, e.g. one the schematic does not show. The line
            says quantity_source: caller; a number that contradicts the schematic is
            used and is an issue (quantity_contradicts_schematic).

    Returns:
        JSON (no indentation) with success, project, library, library_columns (columns
        used), summary, lines, issues [{severity, type, where, detail}] and csv {path,
        rows, escaped_cells}. With a CSV written, lines have parts_count in place of
        parts, and parts_only_in_csv is their number. If the CSV cannot be written: success false, error, and the BOM.
    """
    from kit_bom import build_kit_bom, check_csv_path, write_csv
    from multiboard import find_workspace_prjmbd

    p = Path(file_path.strip()) if file_path.strip() else find_workspace_prjmbd()
    if not p or not p.exists() or p.suffix.lower() not in (".mbsdoc", ".prjmbd"):
        return json.dumps(
            {"success": False, "error": f"No .MbsDoc or .PrjMbd found ('{file_path}')"}
        )
    if dblib_path and not Path(dblib_path).is_file():
        return json.dumps({"success": False, "error": f"No library {dblib_path}"})
    try:
        if csv_path:
            check_csv_path(csv_path, overwrite)
        bom = build_kit_bom(
            p, harness_map, device_map, field_names, dblib_path or None, include_parts,
            project_quantities,
        )
    except Exception as e:
        logger.error(f"Error making the kit BOM: {e}")
        return json.dumps({"success": False, "error": f"No kit BOM for {p}: {e!s}"})
    result = {"success": True, **bom, **_disk_source(Path(bom["file_path"]))}
    if csv_path:
        try:
            result["csv"] = write_csv(bom, csv_path, overwrite)
        except (OSError, ValueError) as e:
            error = f"The CSV was not written: {e!s}"
            result = {"success": False, "error": error} | {k: v for k, v in result.items() if k != "success"}
        else:
            for line in result["lines"]:
                if "parts" in line:
                    line["parts_count"] = len(line.pop("parts"))
            if include_parts:
                result["parts_only_in_csv"] = sum(
                    x.get("parts_count", 0) for x in result["lines"]
                )
    return json.dumps(result, ensure_ascii=False)


async def _multiboard_document(action: str, path: Path, **params) -> dict | None:
    """Altium's hold on a document the server edits on disk (.MbsDoc, .HarDwf):
    {open, modified} after the action (status / close / open), or None when
    Altium could not be asked."""
    try:
        response = await altium_bridge.execute_command(
            "multiboard_document",
            {"action": action, "document_path": str(path), **params},
        )
    except Exception as e:
        logger.warning(f"multiboard_document {action} failed: {e}")
        return None
    if not response.get("success", False):
        return {"success": False, "error": response.get("error", "unknown error")}
    result = response.get("result", {})
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return {
                "success": False,
                "error": f"unexpected Altium reply: {result[:200]!r}",
            }
    return result


async def _check_with_altium(path: Path) -> dict:
    """Altium's loader against the reading of the saved .MbsDoc:
    {ran: True, matches, differences, altium[, note]} or {ran: False, reason}."""
    from multiboard import parse_mbsdoc
    from multiboard_check import altium_counts, differences

    reply = await _multiboard_document("loaded", path)
    if reply is None:
        return {"ran": False, "reason": "Altium could not be asked"}
    if not reply.get("success"):
        return {"ran": False, "reason": reply.get("error", "unknown error")}
    try:
        found = differences(parse_mbsdoc(path), reply)
        counts = altium_counts(reply)
    except Exception as e:
        logger.warning(f"check with Altium failed: {e}")
        return {"ran": False, "reason": str(e)}
    check = {"ran": True, "matches": not found, "differences": found, "altium": counts}
    if found and not any(counts.values()):
        # Altium shows a file it cannot load as an empty document
        check["warning"] = (
            "Altium loads the document as EMPTY: it cannot load the file. Do not "
            "save it in Altium, which would overwrite the file with the empty one"
        )
    if reply.get("left_open"):
        check["opened_and_left_open"] = True
    if reply.get("modified"):
        check["note"] = (
            "Altium holds the document with unsaved changes: it was compared as "
            "Altium holds it, not as saved"
        )
    return check


EXPORT_SUFFIXES = {".pdf": "pdf", ".svg": "svg", ".png": "png"}
# Longest path Windows programs without long path support can write
MAX_PATH_LENGTH = 259


def _export_refusal(source: Path | None, output: str, overwrite: bool) -> str | None:
    """Why this export must not be asked of Altium, or None."""
    if not source or source.suffix.lower() != ".mbsdoc" or not source.is_file():
        return "file_path to an existing .MbsDoc is required"
    if not output:
        return "output_path is required"
    out = Path(output)
    if not out.is_absolute():
        return f"output_path must be a full path: {output}"
    if out.suffix.lower() not in EXPORT_SUFFIXES:
        return "output_path must end in .pdf, .svg or .png"
    # Altium's process parameters are Name=Value pairs separated by '|'
    if "|" in output or "=" in output:
        return f"output_path must contain neither '|' nor '=': {output}"
    if not out.parent.is_dir():
        return f"the folder of output_path does not exist: {out.parent}"
    if out.is_dir():
        return f"output_path is a folder: {output}"
    if out.exists() and not overwrite:
        return f"{output} exists: pass overwrite=True to replace it"
    return None


def _draft_for(out: Path, suffix: str) -> Path:
    """The file Altium writes first, beside out. It is created and removed here:
    Altium answers a file it cannot write with a modal box. Raises OSError."""
    draft = out.with_name(f"amcp_{uuid.uuid4().hex[:8]}{suffix}")
    if max(len(str(out)), len(str(draft))) > MAX_PATH_LENGTH:
        raise OSError(f"the path is too long (over {MAX_PATH_LENGTH} characters)")
    with draft.open("xb"):
        pass
    draft.unlink()
    return draft


@_tool()
async def export_multiboard_schematic(
    ctx: Context,
    file_path: str,
    output_path: str,
    overwrite: bool = False,
    max_width: int = 0,
    max_height: int = 0,
    page: int = 1,
) -> str:
    """
    Export an Altium multi-board schematic (.MbsDoc), the system's block diagram,
    as a PDF, SVG or PNG drawing, through Altium (no dialog; the .MbsDoc is not
    changed). Altium draws the document it holds, so unsaved changes show. A
    document Altium does not hold is opened for the export and stays open
    (opened_and_left_open; closing right after an export has crashed Altium). The
    document that had the focus is shown again.

    PDF has one page per sheet. PNG is one sheet (page), rendered here from
    Altium's PDF export (Altium's own bitmap export leaves the blocks out). SVG
    takes the first sheet's size and draws every sheet into that one picture: use
    PDF or PNG for a schematic of several sheets.

    Args:
        file_path: The .MbsDoc.
        output_path: Full path of the file to write; .pdf, .svg or .png picks the
            format. Its folder must exist; it must contain neither '|' nor '='.
        overwrite: Replace output_path if it exists (only after a good export).
        max_width, max_height: PNG only: the picture is scaled, keeping its
            shape, to fit into these pixels (at most 20000 each, 50 million in
            all). 0 = no limit; both 0 = longest side 4000 pixels.
        page: PNG only: the sheet to draw, 1-based.

    Returns:
        JSON with success, output_path, bytes, sheets, opened_and_left_open and
        warnings; for a PNG also page and px [width, height].
    """
    from multiboard import read_mbsdoc_parts
    from multiboard_picture import MAX_PIXELS, page_to_png

    def failed(error: str) -> str:
        return json.dumps({"success": False, "error": error})

    # abspath, not resolve(): a mapped or subst drive resolved to its target
    # would miss the document Altium holds and export the saved file instead
    source = Path(os.path.abspath(file_path.strip())) if file_path.strip() else None
    output = output_path.strip()
    error = _export_refusal(source, output, overwrite)
    if error:
        return failed(error)
    out = Path(output)
    kind = EXPORT_SUFFIXES[out.suffix.lower()]
    if (max_width or max_height) and (kind != "png" or min(max_width, max_height) < 0):
        return failed("max_width and max_height are pixel limits of a .png export")
    if max(max_width, max_height) > MAX_PIXELS:
        return failed(f"max_width and max_height are at most {MAX_PIXELS}")
    try:
        sheets = sum(
            name.lower().startswith("pages/") for name in read_mbsdoc_parts(source)
        )
    except Exception as e:
        return failed(f"Could not read {source}: {e!s}")
    if page != 1 and kind != "png":
        return failed("page chooses the sheet of a .png export")
    if not 1 <= page <= max(sheets, 1):
        return failed(f"page {page}: the schematic has {sheets} sheets")

    # Altium writes a file of its own name first: the result is known to be new,
    # and an existing file stays until there is one to replace it with
    asked = "pdf" if kind == "png" else kind
    try:
        draft = _draft_for(out, ".pdf" if kind == "png" else out.suffix)
    except OSError as e:
        return failed(f"cannot write {out}: {e!s}")
    picture = draft.with_suffix(".png") if kind == "png" else None
    params = {"output_path": str(draft), "export_format": asked}
    error, size, reply, pixels = None, 0, None, None
    try:
        reply = await _multiboard_document("export", source, **params)
        if reply is None or not reply.get("success"):
            reason = (reply or {}).get("error", "Altium could not be asked")
            error = f"{reason} (if Altium still runs the export, it writes {draft})"
        elif not (draft.is_file() and draft.stat().st_size):
            error = "Altium wrote no file (in view-only mode the export is disabled)"
        else:
            if picture:
                pixels = page_to_png(draft, picture, page, max_width, max_height)
            done = picture or draft
            size = done.stat().st_size
            os.replace(done, out)
    except Exception as e:  # the PDF renderer raises its own kinds
        error = f"Could not write {out}: {e!s}"
    for made in filter(None, (draft, picture)):
        try:
            made.unlink(missing_ok=True)
        except OSError as e:
            error = f"{error or 'Export done'}; could not remove {made}: {e!s}"
    if error:
        return failed(error)
    result = {"success": True, "output_path": str(out), "bytes": size, "sheets": sheets}
    if reply.get("left_open"):
        result["opened_and_left_open"] = True
    if pixels:
        result.update(page=page, px=pixels)
    warnings = []
    if reply.get("modified"):
        warnings.append("Altium holds unsaved changes: the export shows them")
    if sheets > 1 and kind == "svg":
        warnings.append(
            f"{sheets} sheets are drawn into one picture of the first sheet's size, "
            "probably overlaid: use a .pdf or .png output_path"
        )
    if warnings:
        result["warnings"] = warnings
    return json.dumps(result, indent=2, ensure_ascii=False)


PROJECT_SUFFIXES = (".prjhar", ".prjpcb", ".prjmbd")


def _parent_multiboard_project(project: Path) -> Path | None:
    """The multi-board project (.PrjMbd, in the project's folder or one of its two
    parent folders) that lists project as a child subproject, or None."""
    for folder in [project.parent, *list(project.parents)[1:3]]:
        for mbd in sorted(folder.glob("*.PrjMbd")):
            try:
                lines = read_altium_text(mbd).splitlines()
            except OSError:
                continue
            for line in lines:
                if line.startswith("DocumentPath=") and (
                    (mbd.parent / line.split("=", 1)[1].strip()).resolve() == project
                ):
                    return mbd
    return None


@_tool()
async def open_project(ctx: Context, project_path: str) -> str:
    """
    Open a project in Altium: a harness project (.PrjHar), a PCB project (.PrjPcb)
    or a multi-board project (.PrjMbd), as File > Open Project does. Tools such as
    import_harness_changes, run_output_jobs and render_harness_drawing need the
    project open.

    A project already open (also as a subproject of an open multi-board project) is
    left as it is. A .PrjHar / .PrjPcb that a .PrjMbd beside it (same folder or up to
    two folders above) lists as a child subproject is opened through that .PrjMbd:
    opened on its own, Altium would put it at the top level outside its multi-board
    project. Nothing is closed.

    Args:
        project_path: Full path of the .PrjHar, .PrjPcb or .PrjMbd.

    Returns:
        JSON with success, project_path, opened_via (the project actually opened),
        was_open and open.
    """
    path = Path(project_path).resolve() if project_path else None
    if not path or not path.exists() or path.suffix.lower() not in PROJECT_SUFFIXES:
        return json.dumps(
            {
                "success": False,
                "error": f"project_path to an existing .PrjHar, .PrjPcb or .PrjMbd is required: {project_path!r}",
            }
        )
    status = await _multiboard_document("status", path)
    if status is None or not status.get("success"):
        return json.dumps(
            {
                "success": False,
                "error": (status or {}).get("error", "Altium could not be asked"),
            }
        )
    result = {"project_path": str(path), "was_open": bool(status.get("open"))}
    target = path
    if not status.get("open"):
        parent = (
            _parent_multiboard_project(path) if path.suffix.lower() != ".prjmbd" else None
        )
        target = parent or path
        opened = await _multiboard_document("open", target)
        if opened is None or not opened.get("success"):
            return json.dumps(
                {
                    **result,
                    "success": False,
                    "error": (opened or {}).get("error", "Altium could not be asked"),
                }
            )
        if target != path:
            status = await _multiboard_document("status", path)
        else:
            status = opened
    result.update(
        opened_via=str(target),
        open=bool(status and status.get("open")),
    )
    result["success"] = result["open"]
    if not result["open"]:
        result["error"] = "Altium did not open the project"
    return json.dumps(result, indent=2)


@_tool()
async def edit_multiboard_schematic(
    ctx: Context,
    document_path: str,
    operations: list,
    dry_run: bool = False,
) -> str:
    """
    Edit an Altium multi-board schematic (.MbsDoc): re-assign Custom Part
    connectors, join two harnesses with an inline connector, rename blocks.

    Altium's multi-board editor has no script interface, so the tool edits the saved
    file: if Altium holds the document it must have no unsaved changes (save it
    first); the tool closes it, writes the file (backup in
    C:/Users/Public/altium_mcp/backups), and opens it again. Operations apply in
    order; if one fails nothing is written. Plan routes with
    get_multiboard_data(include_geometry=True) and check the result with it and
    get_screenshot(view_type="mbs", document_path=...).

    operations (each a dict with "op"):
      {"op": "swap_entry_parts", "block": "MOD_5", "entries": ["J3", "J4"]}
          Swap the linked components (and designators) of two entries of a block;
          harnesses stay drawn where they are, so each now mates the other part.
          Custom Part entries only; refused on a direct or wire connection.
          Use it when a harness is plugged into the wrong one of two connectors.
      {"op": "join_harnesses", "entry": "H_1.Entry_4", "to": "H_5",
       "part": "DTM04-6P", "mate_part": "DTM06-6S", "attach": [x, y],
       "via": [[x, y], ...], "entry_gender": "male"}
          (both must be harness connections) Make an open harness end an inline connector (part) mated with a new entry
          of the other harness (mate_part), drawn two grid steps further along the
          end's direction - what Altium does when an entry is placed on a harness
          line. A new branch runs from the new entry's connect position through the
          optional via corners to attach: a junction of the other harness or a point
          on one of its lines (that line is split there). Every leg must be
          horizontal or vertical. Pins are copied from a component of the same part
          in the document, else numbered after a harness connector of that part in
          the multi-board project; pins pair by number.
      {"op": "set_title", "block": "MOD_2", "title": "Module #1 (High Side)"}
      {"op": "assign_entry_parts", "connection": "H_1",
       "entries": {"Entry_1": {"part": "MX34028SF1", "designator": "P1"}}}
          Give harness entries their connector component (the harness side of the
          system BOM): pins numbered after the harness connector of that part,
          mapped to the entry and mated by number with the device entry it plugs
          into (each takes the device pin's net name); the entry and component are
          named after the designator ("rename_entry": false keeps the entry name).
          An entry already carrying the part (inline connector) only gets the
          designator.
      {"op": "assign_harness_parts", "connections": ["H_1"], "entry_map": {...}}
          assign_entry_parts for every entry from its match with the harness
          project's connectors (get_multiboard_data harness_review); connections
          defaults to all harness connections, entry_map settles entries that fit
          several identical connectors. Unmatched entries are listed in skipped.

    Args:
        document_path: The .MbsDoc.
        operations: List of operations (see above).
        dry_run: Apply in memory and report, write nothing.

    Returns:
        JSON with success, results per operation, saved, backup, reopened, the
        review summary and issues of the saved document (get_multiboard_data,
        without pins) and altium_check: Altium's own loader's blocks, entries per
        block and number of connections compared with the saved file as read here
        ({ran, matches, differences, altium[, warning]}). The edit stands whatever
        it says; ran false (with reason) means nothing was compared. The first check
        of an Altium session may open and close the .MbsDoc (the focus is given
        back). A warning means Altium loads the file as empty: do not save it
        there.
    """
    import shutil
    from datetime import datetime

    from multiboard import (
        _harness_connectors,
        find_prjmbd,
        parse_prjmbd,
        review_multiboard,
    )
    from multiboard_edit import MbsDocument, MbsEditError, apply_operations

    p = Path(document_path).resolve() if document_path else None
    if not p or p.suffix.lower() != ".mbsdoc" or not p.exists():
        return json.dumps(
            {
                "success": False,
                "error": f"document_path to a .MbsDoc is required: {document_path!r}",
            }
        )
    if not isinstance(operations, list) or not operations:
        return json.dumps(
            {"success": False, "error": "operations must be a non-empty list"}
        )

    # assign_harness_parts: one assign_entry_parts per connection, from the
    # entries' match with the harness projects' connectors
    expanded: list = []
    skipped: list[dict] = []
    for op in operations:
        if not (isinstance(op, dict) and op.get("op") == "assign_harness_parts"):
            expanded.append(op)
            continue
        wanted = op.get("connections")
        for row in review_multiboard(
            p, entry_map=op.get("entry_map"), include_pins=False
        )["harness_review"]:
            if wanted and row["connection"] not in wanted:
                continue
            entries = {}
            for e in row["entries"]:
                name = e["entry"].split(".", 1)[1]
                if e.get("connector") and e.get("connector_part"):
                    entries[name] = {
                        "part": e["connector_part"],
                        "designator": e["connector"],
                    }
                else:
                    skipped.append(
                        {
                            "entry": e["entry"],
                            "reason": f"connector candidates {e['candidates']}; pass entry_map"
                            if e.get("candidates")
                            else f"several harness connectors are called {e['in_doubt']}; "
                            "annotate them first"
                            if e.get("in_doubt")
                            else "no harness connector matched",
                        }
                    )
            if not row["matched_project"]:
                skipped.append(
                    {
                        "entry": row["connection"],
                        "reason": f"no single harness project matches (candidates {row['candidates']})",
                    }
                )
            elif entries:
                expanded.append(
                    {
                        "op": "assign_entry_parts",
                        "connection": row["connection"],
                        "entries": entries,
                    }
                )
    operations = expanded
    if not operations:
        return json.dumps(
            {"success": False, "error": "nothing to assign", "skipped": skipped}
        )

    # Pins and library links for new harness-side components
    parts = {
        op.get(k)
        for op in operations
        if isinstance(op, dict) and op.get("op") == "join_harnesses"
        for k in ("part", "mate_part")
    } | {
        (spec if isinstance(spec, str) else spec.get("part"))
        for op in operations
        if isinstance(op, dict)
        and op.get("op") == "assign_entry_parts"
        and isinstance(op.get("entries"), dict)
        for spec in op["entries"].values()
        if isinstance(spec, (str, dict))
    }
    parts -= {None}
    pin_sources: dict[str, list[str]] = {}
    libraries: dict[str, tuple[str, str]] = {}
    if parts:
        prj = find_prjmbd(p)
        for child in parse_prjmbd(prj)["child_projects"] if prj else []:
            if child["kind"] != "harness" or not Path(child["path"]).exists():
                continue
            for k in _harness_connectors(Path(child["path"])):
                if k["part_number"] in parts and k["part_number"] not in pin_sources:
                    pin_sources[k["part_number"]] = list(k["pins"])
        dbp = find_dblib(p.parent)
        if dbp:
            try:
                db = load_dblib(dbp)
                for part in parts:
                    found = db.find(part)
                    if found:
                        libraries[part] = (db.name, found[0].name)
            except Exception as e:
                logger.warning(f"database library not read: {e}")

    try:
        doc = MbsDocument(p)
        results = apply_operations(doc, operations, pin_sources, libraries)
    except MbsEditError as e:
        return json.dumps({"success": False, "error": str(e), "saved": False})
    if dry_run:
        return json.dumps(
            {
                "success": True,
                "dry_run": True,
                "saved": False,
                "results": results,
                "skipped": skipped,
            },
            indent=2,
        )

    status = await _multiboard_document("status", p)
    was_open = bool(status and status.get("success") and status.get("open"))
    if status and status.get("success") and status.get("modified"):
        return json.dumps(
            {
                "success": False,
                "saved": False,
                "error": "Altium has unsaved changes in the document; save or discard them first",
            }
        )
    if was_open:
        closed = await _multiboard_document("close", p)
        if not closed or not closed.get("success") or closed.get("open"):
            return json.dumps(
                {
                    "success": False,
                    "saved": False,
                    "error": f"could not close the document in Altium: {closed}",
                }
            )
    backup_dir = EXCHANGE_DIR / "backups"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / f"{p.stem}.{datetime.now():%Y%m%d_%H%M%S}{p.suffix}"
    shutil.copy2(p, backup)
    try:
        doc.save()
    except OSError as e:
        return json.dumps(
            {
                "success": False,
                "saved": False,
                "error": f"write failed: {e}",
                "backup": str(backup),
            }
        )
    reopened = None
    if was_open:
        opened = await _multiboard_document("open", p)
        reopened = bool(opened and opened.get("success") and opened.get("open"))
    review = review_multiboard(p, include_pins=False)
    # Altium that could not be asked a moment ago is not asked again
    if status and status.get("success"):
        check = await _check_with_altium(p)
    else:
        reason = (status or {}).get("error", "Altium could not be asked")
        check = {"ran": False, "reason": reason}
    return json.dumps(
        {
            "success": True,
            "saved": True,
            "results": results,
            "skipped": skipped,
            "backup": str(backup),
            "was_open": was_open,
            "reopened": reopened,
            "altium_check": check,
            "summary": review["summary"],
            "issues": review["issues"],
        },
        indent=2,
        ensure_ascii=False,
    )
