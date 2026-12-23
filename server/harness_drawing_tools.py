"""Draftsman harness drawing tools (.HarDwf, a harness project's fabrication drawing).

- get_harness_drawing_data reads the saved drawing (harness_drawing.py) and
  works without Altium.
- edit_harness_drawing edits the saved file (Draftsman has no script
  interface); Altium is asked only to close the document before the write and
  to open it again afterwards (multiboard_tools._multiboard_document).
- A multi-board drawing (.MbDwf) is read only: no operation, render or import
  has been tried on one in Altium.
- render_harness_drawing publishes the drawing through its project's OutJob
  in Altium (drawing_render.py) and returns the pages as images.

main.py imports this module, which registers its tools on main's server with
main's _tool() (see the note where main.py imports it).

Tests (synthetic drawings, bridge mocked): tests/test_harness_drawing.py,
tests/test_drawing_placement.py.
"""

import asyncio
import json
import time
from pathlib import Path

from main import EXCHANGE_DIR, _tool, altium_bridge
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.utilities.types import Image as MCPImage
from multiboard_tools import _multiboard_document


MULTIBOARD_SUFFIXES = (".mbdwf", ".mbdot")
_MULTIBOARD_REFUSED = (
    "is a multi-board drawing: it is read only here (get_harness_drawing_data), because editing, "
    "rendering and importing one have never been checked in Altium"
)


@_tool(read_only=True)
async def get_harness_drawing_data(
    ctx: Context,
    document_path: str,
    include_template_items: bool = False,
    issues_only: bool = False,
    live: bool = False,
) -> str:
    """
    Review an Altium Draftsman harness drawing (.HarDwf, the fabrication drawing
    of a harness project) from the saved file. Read-only; Altium is not used
    unless live is set. A multi-board drawing (.MbDwf, .MbDot) is read too:
    pages, items, assembly views (parts, side, scale) and section views, marked
    unverified (not checked against Altium); live is not available for it.

    Reports every page (size, sheet template and whether its file exists, the
    page's own items: id, type and readable kind, title / text, position and
    size in mm from the sheet's bottom-left corner, y up; a connection table,
    wiring list or BOM table its display mode, units, precision, page split and
    columns; a view its scale, rotation and source; a dimension its snaps and
    typed-over value), every harness component view
    (designator, view side, stored projection lines) and the stored component
    projections, and lists issues: missing_template, empty_component_view (an
    empty projection is stored, which Draftsman never recomputes),
    outside_page, overlap (between the page's own items on what they draw: a
    component view's projection - location + bound x scale - and title, a
    callout's text, a table's box and title; layout / wiring views are
    checked on their content instead), covers_layout (an item drawn over the
    layout view's content: bundles, connector pictures, points, notes,
    pictures and texts of the layout drawing, mapped onto the page at the
    view's scale from the layout's content extent at the view's location;
    lists what it covers), todo_text, connector_without_table (a connector of
    the layout that no connection table lists; a table without a component
    lists all, a No Connect table does not count), dimension_overridden,
    dimension_snap_lost, callout_target_missing (a callout on a layout view
    whose object the stored layout picture no longer has: Altium deletes it at
    the next Import Changes).

    out_of_date compares what the drawing stores for its tables with the saved
    layout drawing (Draftsman re-reads the layout only on Import Changes): per
    table the rows missing, extra or differing in a shown column (wiring list,
    connection table, BOM), and differing bundle lengths; issues
    table_out_of_date, layout_data_out_of_date, empty_layout_picture.
    compared: false with a reason when it cannot tell. A match holds for what
    was judged only: not_compared names BOM columns (Quantity, Line #), rows
    and data that could not be.
    document_settings: units, precision, variant, parameters typed over on the
    drawing, and the source document's and project's title block parameters. A callout reports
    callout_type, sources and targets; text only for a custom one (a note
    item gives its note, index in it, text and the number printed; a BOM
    item's number is not stored). A note's first_number is the one printed at
    its first element: Altium counts on through all notes, by page and place
    (null when a position cannot be read). A note's x_mm / y_mm are its top-left
    corner (position "top_left"), other items' the bottom-left one.
    Each page with a layout view reports
    layout_views: the view's content_mm extent [x1, y1, x2, y2].
    The targets of a callout on a layout view say what it points at:
    target_kind connection_point, object, point (a free one) or missing, its
    designator when the layout file gives one, and point_mm on the layout sheet.

    Args:
        document_path: Path to the .HarDwf (.HarDot, .MbDwf, .MbDot).
        include_template_items: Also list the items that come from the sheet
            template (frame, title block).
        issues_only: Only the issues and, per page, its size and layout_views
            (a sanity check of several drawings without their item lists).
        live: Also read the drawing as Altium holds it, when it is open there
            (Altium's Draftsman script API; nothing is opened or changed), and
            add altium_check: per item of the file, its page, position, size,
            title, a component view's designator and side, a connection
            table's component and a text's text as Altium has them, the ones
            that differ (unsaved edits, or a misread file), items Altium
            lacks, and whether the totals agree. open: false when the drawing
            is not open.

    Returns:
        JSON with document, source (the layout drawing it shows),
        document_settings, out_of_date, pages, component_views, projections and
        issues (and altium_check with live).
    """
    from harness_drawing import review_drawing

    p = Path(document_path).resolve() if document_path else None
    kinds = (".hardwf", ".hardot", *MULTIBOARD_SUFFIXES)
    if not p or p.suffix.lower() not in kinds or not p.exists():
        return json.dumps(
            {
                "success": False,
                "error": "document_path to a .HarDwf (or .HarDot template, .MbDwf, .MbDot) is "
                f"required: {document_path!r}",
            }
        )
    multiboard = {}
    if p.suffix.lower() in MULTIBOARD_SUFFIXES:
        multiboard = {
            "drawing_kind": "multi-board",
            "unverified": "read with the harness drawing's reader, not checked against Altium: "
            "items and settings may be incomplete, and overlap / outside_page do not know the "
            "size of an assembly view",
        }
    try:
        review = review_drawing(p, include_template_items=include_template_items)
    except (OSError, ValueError) as e:
        return json.dumps({"success": False, "error": f"drawing not read: {e}"})
    altium_check = None
    if multiboard:
        review["out_of_date"] = {
            "compared": False,
            "reason": "not compared for a multi-board drawing (its source is an assembly, not a layout drawing)",
        }
    if live and multiboard:
        altium_check = {"checked": False, "error": f"{p.name} {_MULTIBOARD_REFUSED}"}
    elif live:
        altium_check = await _drawing_altium_check(p)
    if issues_only:
        # the verdict, not the rows (the issues name the tables)
        verdict = {
            k: v
            for k, v in review.get("out_of_date", {}).items()
            if k in ("compared", "reason", "out_of_date", "summary", "not_compared")
        }
        review = {
            "document": review.get("document"),
            "source": review.get("source"),
            "pages": [
                {
                    k: page[k]
                    for k in ("page", "width_mm", "height_mm", "layout_views")
                    if k in page
                }
                for page in review.get("pages", [])
            ],
            "issues": review.get("issues", []),
        }
        if verdict:
            review["out_of_date"] = verdict
    if altium_check is not None:
        review["altium_check"] = altium_check
    return json.dumps({"success": True, **multiboard, **review}, indent=2, ensure_ascii=False)


_LEFT_MODIFIED = (
    "rendering left the drawing with unsaved changes in Altium: its own recalculation of the "
    "table boxes, no edit. Saving it in Altium is harmless; until then edit_harness_drawing and "
    "import_harness_changes refuse it"
)


async def _unsaved_in_altium(p: Path) -> bool | None:
    """Does Altium hold unsaved changes of the drawing? None: it did not say."""
    status = await _multiboard_document("status", p)
    return bool(status.get("modified")) if status and status.get("success") else None


async def _left_modified(p: Path, before: bool | None, response: dict) -> dict:
    """left_modified and its note for a render's result, failed or not, when the
    drawing had no unsaved changes before it (_unsaved_in_altium then) and has
    now. response: the bridge's to the render; a stuck Altium is not asked."""
    if response.get("executor_wedged") or response.get("still_running"):
        return {}
    if before is not False or not await _unsaved_in_altium(p):
        return {}
    return {"left_modified": True, "note": _LEFT_MODIFIED}


@_tool()
async def render_harness_drawing(
    ctx: Context,
    document_path: str,
    pages: list | None = None,
    area: dict | None = None,
    dpi: float | None = None,
    outjob_path: str = "",
    container: str = "",
    method: str = "auto",
):
    """
    Look at an Altium Draftsman drawing (.HarDwf) without using the screen:
    publish it to PDF through its project's OutJob and return the pages (or an
    area of one) as images. Unlike get_screenshot(view_type="dwf"), nothing is
    brought to the front and neither mouse nor keyboard is used, so it can run
    while someone works on the computer; Altium does the publish in the
    background (it may show its progress bar).

    method "auto" (default) falls back to "svg" when the project has no such
    container (and none is named): Altium's PcbDrawing:ExportToSvg writes
    each page as Altium holds the drawing (unsaved changes included) and the
    tool draws the pages asked for with resvg. "pdf" never falls back; "svg"
    skips the OutJob. "bitmap" (PcbDrawing:ExportToBitmap) only on request:
    on 26.12 it leaves layout and component views empty (Draftsman draws
    them with DirectX on screen), and a second bitmap export of a drawing in
    one Altium session has crashed Altium (display driver). Both exports
    need the drawing as Altium's active tab: the tool opens it if needed
    (and leaves it open: opened_and_left_open), then shows the document that
    had focus again (focus_restored); Altium itself is not brought to the
    front.

    The container is the first Publish (PDF) container of an OutJob of the
    drawing's project that is connected to a Draftsman output for this drawing
    (or for all drawings); name it with outjob_path / container otherwise.
    The project must be open in Altium and the drawing saved (the PDF shows
    the saved file). The run overwrites that container's own PDF, as running
    the OutJob in Altium does. PDF pages are the drawing's pages in order.

    left_modified true (also beside an error): the drawing had no unsaved changes
    before and has now.
    Altium recalculates the boxes of its tables when it draws them; saving that
    changes nothing on the sheet, but edit_harness_drawing and
    import_harness_changes refuse the drawing until it is saved in Altium (or
    closed without saving). The tool does neither.

    Args:
        document_path: The .HarDwf.
        pages: 1-based pages to return (default all), each fitted to 1600 px
            wide unless dpi is given.
        area: {"page": n, "area": [x1, y1, x2, y2]} mm from the page's
            bottom-left corner, y up (as get_harness_drawing_data reports
            items): that area zoomed to 1600 px wide (at most 600 dpi).
        dpi: Render resolution instead of the default fit.
        outjob_path, container: The OutJob / container to use.
        method: "auto", "pdf", "svg" or "bitmap" (see above).

    Returns:
        A JSON text (method; pdf, outjob, container, or the export folder and
        fallback reason; pages rendered with dpi and pixel size; left_modified
        with its note) followed by one image per page or area.
    """
    from drawing_render import (
        RenderError,
        find_publish_container,
        render_pages,
        wait_for_pdf,
    )
    from harness_drawing import HarnessDrawing

    p = Path(document_path).resolve() if document_path else None
    if p and p.suffix.lower() in MULTIBOARD_SUFFIXES:
        return json.dumps({"success": False, "error": f"{p.name} {_MULTIBOARD_REFUSED}"})
    if not p or p.suffix.lower() != ".hardwf" or not p.exists():
        return json.dumps(
            {"success": False, "error": f"document_path to a .HarDwf is required: {document_path!r}"}
        )
    method = (method or "auto").strip().lower()
    if method not in ("auto", "pdf", "svg", "bitmap"):
        return json.dumps({"success": False, "error": f"method must be auto, pdf, svg or bitmap: {method!r}"})
    if method in ("svg", "bitmap"):
        return await _render_drawing_bitmap(p, pages, area, dpi, f"method {method}", method)
    try:
        target = find_publish_container(p, outjob_path, container)
    except RenderError as e:
        if method == "pdf" or outjob_path or container:
            return json.dumps({"success": False, "error": str(e)})
        # the SVG export, never the bitmap one (D39): that can crash Altium
        # and leaves layout and component views empty
        return await _render_drawing_bitmap(p, pages, area, dpi, str(e), "svg")
    # The run replaces the container's PDF anyway; removing it first keeps
    # Altium from asking whether to overwrite it (a modal box no script answers)
    old_pdf = Path(target.get("output_file") or "")
    if target.get("output_file") and old_pdf.exists():
        try:
            old_pdf.unlink()
        except OSError as e:
            return json.dumps(
                {"success": False, **target, "error": f"{old_pdf} is in use: {e}"}
            )
    unsaved = await _unsaved_in_altium(p)
    started = time.time()
    response = await altium_bridge.execute_command(
        "run_output_jobs",
        {"outjob_path": target["outjob"], "container_names": [target["container"]]},
    )
    if not response.get("success", False):
        left = await _left_modified(p, unsaved, response)
        return json.dumps(
            {"success": False, **target,
             "error": f"publish failed: {response.get('error', 'unknown error')}", **left}
        )
    pdf = await asyncio.to_thread(wait_for_pdf, Path(target["output_dir"]), started)
    left = await _left_modified(p, unsaved, response)
    if pdf is None:
        return json.dumps(
            {
                "success": False,
                **target,
                **left,
                "error": "no PDF written in the container's folder within 90 s "
                "(is the drawing's project open in Altium?)",
            }
        )
    try:
        drawing_pages = len(HarnessDrawing(p).pages())
        info, images = await asyncio.to_thread(render_pages, pdf, pages, area, dpi)
    except (RenderError, OSError, ValueError) as e:
        return json.dumps({"success": False, **target, "pdf": str(pdf), "error": str(e), **left})
    out = {"success": True, "method": "pdf", **target, "pdf": str(pdf), "pages": info}
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf))
    pdf_pages = len(doc)
    doc.close()
    if pdf_pages != drawing_pages:
        out["warning"] = (
            f"the PDF has {pdf_pages} pages, the drawing {drawing_pages}: the container "
            "prints other documents too, so page numbers may not match the drawing's"
        )
    out.update(left)
    return [json.dumps(out, indent=2)] + [MCPImage(data=b, format="png") for b in images]


async def _drawing_altium_check(p: Path) -> dict:
    """altium_check of the saved drawing against what Altium holds."""
    from draftsman_live import compare_items, drawing_unit, own_item_ids
    from harness_drawing import HarnessDrawing, review_drawing

    review = review_drawing(p)
    unit = drawing_unit(HarnessDrawing(p).xml)
    response = await altium_bridge.execute_command(
        "drawing_items", {"path": str(p), "ids": own_item_ids(review)})
    if response.get("success", False) and isinstance(response.get("result"), dict):
        return compare_items(review, response["result"], unit)
    return {"checked": False, "error": f"Altium not read: {response.get('error', 'unknown error')}"}


async def _edit_drawing_in_altium(p: Path, results: list, backup: Path, unit: str) -> dict:
    """edit_harness_drawing's altium route: the resolved results of API_OPS
    applied by Altium (bridge command drawing_edit: DraftsmanServer setters,
    positions in the drawing's unit, then save in place), read back with the
    live check."""
    from draftsman_live import edit_records
    from harness_drawing import review_drawing
    from harness_tools import _spec_line

    edits = [_spec_line(*rec) for rec in edit_records(results, unit)]
    response = await altium_bridge.execute_command("drawing_edit", {"path": str(p), "edits": edits})
    out = {"route": "altium", "unit": unit, "results": results, "backup": str(backup), "was_open": True}
    res = response.get("result") if isinstance(response.get("result"), dict) else {}
    if not response.get("success", False):
        return {"success": False, "saved": False, **out,
                "error": f"Altium did not apply the edits: {response.get('error', 'unknown error')}"}
    out["saved"] = bool(res.get("saved"))
    out["altium_check"] = await _drawing_altium_check(p)
    out["issues"] = review_drawing(p)["issues"]
    out["success"] = out["saved"] and bool(out["altium_check"].get("matches"))
    if not out["saved"]:
        out["error"] = "Altium applied the edits but did not save the drawing (it holds them unsaved)"
    elif not out["success"]:
        out["error"] = "saved, but the file and Altium differ afterwards: see altium_check"
    return out


BITMAP_RUNS_KEPT = 5  # export folders kept in EXCHANGE_DIR/drawing_bitmaps


async def _render_drawing_bitmap(p: Path, pages, area, dpi, reason: str, method: str = "svg"):
    """render_harness_drawing through PcbDrawing:ExportToSvg (method "svg";
    the tool draws the pages asked for with resvg) or PcbDrawing:ExportToBitmap
    ("bitmap"), bridge command export_drawing_bitmap: the pages as Altium
    holds the drawing, written into a folder of their own, then cut like the
    PDF pages."""
    import shutil

    from drawing_render import (
        RenderError,
        bitmap_export_width,
        page_bitmaps,
        render_bitmaps,
        svg_pages_to_png,
    )
    from harness_drawing import HarnessDrawing, _mm

    try:
        sizes = [(_mm(pg["width"] or 0.0), _mm(pg["height"] or 0.0))
                 for pg in HarnessDrawing(p).pages()]
        if not sizes or any(w <= 0 or h <= 0 for w, h in sizes):
            raise RenderError("the drawing's saved file gives no page size")
        width = bitmap_export_width(sizes, pages, area, dpi)
        # Altium scales a page by min(MaxWidth / width, MaxHeight / height),
        # a missing MaxHeight being the page's own: send one that never binds
        height = int(width * max(h / w for w, h in sizes)) + 1
    except (RenderError, OSError, ValueError) as e:
        return json.dumps({"success": False, "method": method, "fallback_reason": reason, "error": str(e)})
    root = Path(EXCHANGE_DIR) / "drawing_bitmaps"
    folder = root / f"{time.strftime('%Y%m%d_%H%M%S')}_{p.stem}"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        old = sorted((d for d in root.iterdir() if d.is_dir() and d != folder), key=lambda d: d.stat().st_mtime)
        for d in old[: max(0, len(old) - (BITMAP_RUNS_KEPT - 1))]:
            shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass
    ext = "svg" if method == "svg" else "png"
    params = {"path": str(p), "file_name": str(folder / f"{p.stem}.{ext}"), "format": ext}
    if ext == "png":
        params.update({"max_width": str(width), "max_height": str(height)})
    unsaved = await _unsaved_in_altium(p)
    response = await altium_bridge.execute_command("export_drawing_bitmap", params)
    left = await _left_modified(p, unsaved, response)
    base = {"method": method, "fallback_reason": reason, "folder": str(folder), **left}
    if not response.get("success", False):
        return json.dumps({"success": False, **base,
                           "error": f"export failed: {response.get('error', 'unknown error')}"})
    focus = response.get("result", {})
    focus = focus if isinstance(focus, dict) else {}
    pngs = page_bitmaps(folder, ext)
    if not pngs:
        return json.dumps({"success": False, **base, "error": f"Altium wrote no page {ext.upper()}"})
    try:
        if ext == "svg":
            needed = [int(area.get("page", 1))] if area else list(pages or range(1, len(pngs) + 1))
            pngs = await asyncio.to_thread(svg_pages_to_png, pngs, needed, width)
        info, images = await asyncio.to_thread(render_bitmaps, pngs, sizes[: len(pngs)], pages, area, dpi)
    except (RenderError, OSError, ValueError) as e:
        return json.dumps({"success": False, **base, "error": str(e)})
    out = {"success": True, **base,
           "focus_restored": bool(focus.get("focus_restored")),
           "previous_document": focus.get("previous_document", ""),
           # a drawing opened for the export stays open (closing it right
           # after an export once crashed Altium in the display driver)
           "opened_and_left_open": bool(focus.get("opened")),
           "pages": info}
    if len(pngs) != len(sizes):
        out["warning"] = f"Altium wrote {len(pngs)} pages, the saved drawing has {len(sizes)}"
    return [json.dumps(out, indent=2)] + [MCPImage(data=b, format="png") for b in images]


@_tool()
async def edit_harness_drawing(
    ctx: Context,
    document_path: str,
    operations: list,
    dry_run: bool = False,
    route: str = "auto",
) -> str:
    """
    Edit an Altium Draftsman harness drawing (.HarDwf, or a .HarDot template) on
    the saved file:
    component views and their projections, item positions and texts, sheets and
    sheet templates.

    Most operations edit the saved file, as Draftsman's script interface
    cannot: if Altium holds the document it must have no unsaved changes
    (save it first); the tool closes it, writes the file (backup in
    C:/Users/Public/altium_mcp/backups) and opens it again. When the drawing
    is open in Altium (no unsaved changes) and every operation is move_item,
    set_text, set_note_text, set_table_component or set_view_options, Altium
    applies them itself through its Draftsman API (in the drawing's unit,
    converted from mm) and saves the drawing in place (route "altium":
    nothing is closed or reloaded; the result's altium_check compares the
    saved file with what Altium holds afterwards). Operations apply in order; if one fails
    nothing is written. Positions are mm from the sheet's
    bottom-left corner, y up (a view's position is its bottom-left corner).
    Review with get_harness_drawing_data and look with
    get_screenshot(view_type="dwf", document_path=...).

    Component views: Draftsman draws the projection stored for the view's
    designator and side, and computes one only when none is stored, from the
    connector footprint's 3D body found through the database library (the
    lookup passes no table name). When that fails, as it has for every
    connector of a CSV-backed DbLib tested so far, an empty projection is stored and
    never recomputed. Store the visible edges of the footprint's 3D model
    with set_component_projection step_file (the STEP as it lies in the
    footprint, e.g. extracted with altium-society extract_step_model): the
    tool projects it with build123d (shape.project_to_viewport, run with uv in
    an environment of its own) in Draftsman's frame per side, dir / up: Top
    (0,0,1)/(0,1,0), Bottom (0,0,-1)/(0,1,0), Front (0,-1,0)/(0,0,1), Back
    (0,1,0)/(0,0,1), Left (-1,0,0)/(0,0,1), Right (1,0,0)/(0,0,1); curves split
    into 0.25 mm lines. Draftsman keeps them.

    Wiring diagram views show the .WirDoc named in the view; a drawing made
    from another project's template keeps that project's, and the view is
    drawn empty (review issue wiring_view_source): set_view_source.

    Operations (dicts with "op"):
      set_component_view {item_id, designator?, view_side?, scale?}
          view_side Top|Bottom|Left|Right|Front|Back; scale e.g. 4 (4:1)
      set_view_scale {item_id, scale}    any view: 2 (2:1), 0.5 (1:2), 0.75
      set_table_options {item_id | item_ids, option: value, ...}
          An option the table's kind does not have is refused.
            all three    units "mm" | mil | in | cm | m | ft | document,
                         precision 0-5 | "document"
            connection   display_mode "wires" | wires_and_parts |
            table        all_cavities | no_connect
            wiring list  limit_page_height true, with max_page_height_mm 120,
            and BOM      current_page 2, show_empty_lines true
            BOM          view_mode "base" | flat | consolidated, not_fitted
                         "fitted" | all | not_fitted | replaced,
                         page_group_id 1 (tables that are pages of one BOM
                         share columns and page height: all are changed)
          needs_import in the result: that BOM view is not stored yet, the
          table prints no row until import_harness_changes.
      set_table_columns {item_id | item_ids, columns?, order?}
          columns [{name, visible?, caption?, width_mm? (0 automatic), align?
          left | center | right, sort? (1 first, -1 descending, 0 none)}], e.g.
          [{"name": "Crimp", "caption": "Contact"}, {"name": "Twist",
          "visible": false}]: a named column is shown, and added when missing
          (a wire or BOM parameter by its name); order: every shown column's
          name. A BOM header comes from the project's BOM document (no
          caption); a BOM column no stored row has needs allow_unknown: true.
      set_document_options {units?, precision?, decimal_separator?}
          The drawing's own, e.g. {"units": "mm", "precision": 1}.
      set_parameters {parameters: {name: value | null}, override?, add?}
          Values typed on the drawing for "=Name" texts (title block), e.g.
          {"CheckedBy": "A. B."}; null clears one. Refused for a name the
          project or the layout has a value for (it would be hidden:
          override: true) and for those Altium works out (SheetNumber...).
      set_view_title {item_id, title?, title_position?}
          any view; title may use =ComponentName, =ViewScale; title_position
          "auto" (Draftsman centres it above the view) or [dx_mm, dy_mm]
      set_component_projection {designator, view_side, lines_mm | lines_file
                                | step_file}
          lines [[x1, y1, x2, y2], ...] in mm, view frame, y up; lines_file a
          JSON file with that list or {side: list}; step_file a STEP model
          (footprint frame) whose visible edges from view_side are computed.
          Replaces the stored one.
      set_view_source {item_id, document}
          The .WirDoc a wiring diagram view shows (full path, must exist).
      set_layout_source {document, from?}
          The .LdrDoc the drawing reads (full path, must exist): every
          item stores it, and a moved or renamed project leaves the old
          path (Altium still finds the layout through the project, but the
          review cannot map the layout view). Replaces each stored .LdrDoc
          path that differs, or only those equal to from.
      remove_component_projection {designator, view_side?}
          Drop stored projections so Draftsman computes them again on update.
      copy_item {item_id, x_mm?, y_mm?, designator?, view_side?, scale?,
                 component?, from_document?, page?}
          Copy an item on its page under a new id (e.g. a second view), or
          from another .HarDwf (from_document; e.g. a backup or a drawing of
          the same template) onto page (1-based, default the item's page
          number). Line, fill, font and arrow styles keep their look (an equal
          style here is used, else it is added: remapped_styles), a note callout
          needs the same note here. Onto another page or from another drawing, a
          callout's or dimension's view must have one match on that page (same
          source, connector and side; remapped_items), else the copy is refused;
          component: the connector a copied connection table lists (e.g.
          a table for a connector added to the layout; Draftsman fills
          its rows from the layout, the review reports each table's
          component).
      add_callout {item_id, text | sources, point_mm, leader_mm?, border?}
          Callout on a component view with a text (e.g. "Pin 1") or sources:
          [{type: "bom_item"} | {type: "component_parameter", parameter} |
          {type: "note_item", note_item_id, index} | {type: "custom", text}],
          each with its own point_mm if wanted. border "underline" (default),
          none, circle, box...; several sources need underline or none.
          Snapped to point_mm [x, y] of its projection (same frame as the lines);
          leader_mm [dx, dy] places the text on the page (default [10, 10]).
          Draftsman keeps it on the point when the view moves or rescales.
          A bom_item prints the BOM row's line number (bom_line in the
          result); refused while the BOM document's line numbers are not set.
          Adds Draftsman's default arrow style when the document has none
          (a callout without it is not drawn).
      add_callout {item_id: a layout view, target | point_mm, text | sources,
                   leader_mm?, border?}
          target: a designator (connector, covering, bundle, connection point)
          or an object's unique id in the layout. Snapped to the middle of the
          line, outline or picture side that faces the text, or with point_mm
          (mm on the layout sheet from its bottom-left corner) to the snap point
          nearest it. It follows the view, and the object after Import Changes
          (Altium deletes it when the object is gone). point_mm alone is a free
          point of the sheet, which follows no object. One target for all
          sources. bom_item and component_parameter only for an object with a
          BOM row, bom_item on a connection point for its associated parts;
          underline or none also prints the line numbers of associated and
          cavity parts (notes), circle or box the first only.
      add_text {text, page?, x_mm, y_mm | item_id, point_mm; font?, font_style_id?,
                color?, rotation?, horizontal_alignment?, vertical_alignment?,
                width_mm?, height_mm?}
          A free text: at x_mm / y_mm (its box's bottom-left corner) on page
          (default 1), or centred on point_mm [x, y] of a component view's
          projection (item_id; the frame of set_component_projection), e.g.
          cavity numbers on a rear view. font {family, size (pt), bold}
          reuses or adds a document font style (default Arial 8); color
          [r, g, b]; rotation 0 / 90 / 180 / 270; the box is sized from the
          font unless width_mm / height_mm are given. Unlike a callout, it
          does not follow the view when the view moves.
      copy_table_format {from_item_id, from_document?, item_ids?}
          Copy a connection table's / wiring list's columns or a BOM's
          shown columns (set, order, visibility, sort, widths) onto the
          other tables of that type (or item_ids); from_document takes the
          reference table from another .HarDwf. Tables keep their content
          and position; check widths and overlaps on a screenshot.
      move_item {item_id, x_mm, y_mm, clear?, margin_mm?, search_mm?, step_mm?}
          clear: true takes the position nearest x_mm / y_mm (default: where
          it is) where the item, its title and the callouts on it stay on
          the page (page_margin_mm 10) and clear (margin_mm 3) of the layout
          view's content and of the other items, searched on a step_mm (2)
          grid out to search_mm (300); the result gives requested_mm. A note
          is placed by its top-left corner, without clear. Moves
          apply in order: free a place before moving another item into it.
      set_text {item_id, text}           Text items
      set_note_text {item_id, index, text}
          A note's numbered element (index 1-based in it; the review lists a
          note's texts under notes).
      edit_note_element {item_id, action, ...}
          action "add" {text, at?, border?}, "remove" {index}, "move" {index,
          to}, "set" {index, text?, border?}; 1-based in the note. One a
          callout shows is not removed. Altium numbers through all notes:
          renumbered_callouts lists the callouts of any note whose printed
          number changes (also after moving, copying or deleting a note).
      set_table_component {item_id, component}
          The connector a connection table lists ("" for every connector);
          Draftsman fills the rows from the layout.
      set_view_options {item_id, show_border?, auto_size?}
          A layout or wiring diagram view's border, and auto size (the
          view's box follows its content).
      delete_item {item_id}              not template items
      add_sheet {after?, from_page? | template?}
          A sheet after page `after` (default the last), without own items:
          size, template and template items of from_page (default: of page
          after), or of a sheet template file (a sheet of the drawing that uses
          it already is taken as the model). Printed sheet numbers follow.
          Later operations of the same call use the new page numbers, also
          after remove_sheet and move_sheet.
      remove_sheet {page, delete_items?}
          Not the only sheet; own items need delete_items true (listed in
          removed_items); refused while items of other sheets point at one of
          its (note callouts, detail views).
      move_sheet {page, to}
          The sheet becomes page to; order lists the old page numbers in the new
          order. Every sheet keeps its template. warnings (also of remove_sheet):
          parts of a table over several sheets out of order or lost, callouts
          that read another BOM table now.
      set_template {to, pages? | from?}  point pages (1-based) or every page
          using template path "from" at an existing sheet template file
          (the path only: the template's items stay as they are)
      refresh_template {pages?, template?}  Altium only (the drawing open
          in Altium): clear the pages' (1-based, default all) template items
          and copy them in again from template (default each page's own
          template file), with its parameters, as after editing the template.
          Page size and template path stay: re-point them with set_template.

    Args:
        document_path: Path to the .HarDwf.
        operations: List of operations.
        dry_run: Apply in memory and report (the new operations list their
            changes as was / now), write nothing.
        route: "auto" (default: Altium's API when it can, see above), "file"
            (always the file edit) or "altium" (refused when the API cannot
            do every operation).

    Returns:
        JSON with success, route, results per operation, saved, backup,
        was_open, reopened (file route) or altium_check (altium route) and
        the review's issues after the edit.
    """
    import shutil
    from datetime import datetime

    from draftsman_live import API_ONLY_OPS, API_OPS, drawing_unit
    from harness_drawing import (
        DrawingEditError,
        HarnessDrawing,
        apply_operations,
        read_drawing_xml,
        review_drawing,
    )

    if (route or "auto").strip().lower() not in ("auto", "file", "altium"):
        return json.dumps({"success": False, "error": f"route must be auto, file or altium: {route!r}"})
    p = Path(document_path).resolve() if document_path else None
    if p and p.suffix.lower() in MULTIBOARD_SUFFIXES:
        return json.dumps({"success": False, "saved": False, "error": f"{p.name} {_MULTIBOARD_REFUSED}"})
    if not p or p.suffix.lower() not in (".hardwf", ".hardot") or not p.exists():
        return json.dumps(
            {
                "success": False,
                "error": f"document_path to a .HarDwf (or .HarDot template) is required: {document_path!r}",
            }
        )
    if not isinstance(operations, list) or not operations:
        return json.dumps(
            {"success": False, "error": "operations must be a non-empty list"}
        )
    try:
        doc = HarnessDrawing(p)
        results = apply_operations(doc, operations)
    except (DrawingEditError, OSError, ValueError) as e:
        return json.dumps({"success": False, "error": str(e), "saved": False})
    if dry_run:
        return json.dumps(
            {"success": True, "dry_run": True, "saved": False, "results": results},
            indent=2,
            ensure_ascii=False,
        )

    status = await _multiboard_document("status", p)
    was_open = bool(status and status.get("success") and status.get("open"))
    if status and status.get("success") and status.get("modified"):
        return json.dumps(
            {
                "success": False,
                "saved": False,
                "error": "Altium has unsaved changes in the document; save or discard them first "
                "(after a render or print and no edit they are Altium's own recalculation of the "
                "table boxes, harmless to save)",
            }
        )
    backup_dir = EXCHANGE_DIR / "backups"
    backup = backup_dir / f"{p.stem}.{datetime.now():%Y%m%d_%H%M%S}{p.suffix}"
    route = (route or "auto").strip().lower()
    api_ok = (was_open and p.suffix.lower() == ".hardwf"
              and all(op.get("op") in API_OPS for op in operations))
    api_only = sorted({op.get("op") for op in operations} & API_ONLY_OPS)
    if (route == "altium" or api_only) and not (api_ok and route != "file"):
        return json.dumps({
            "success": False, "saved": False,
            "error": (f"{', '.join(api_only)}: only Altium can do it; " if api_only else "")
                     + "the altium route needs the drawing open in Altium (no unsaved "
                     f"changes) and only {sorted(API_OPS)} operations"})
    try:  # before the document is closed: a failure leaves everything as it is
        backup_dir.mkdir(exist_ok=True)
        shutil.copy2(p, backup)
    except OSError as e:
        return json.dumps({"success": False, "saved": False, "error": f"no backup written: {e}"})
    if route in ("auto", "altium") and api_ok:
        return json.dumps(
            await _edit_drawing_in_altium(p, results, backup, drawing_unit(doc.xml)),
            indent=2, ensure_ascii=False)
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
    wrong = None
    try:
        doc.save()
    except (OSError, ValueError) as e:
        wrong = f"write failed: {e}"
    if wrong is None:
        failed = "the written file did not read back as edited"
        try:
            if read_drawing_xml(p) != doc.xml.encode("utf-8"):
                wrong = f"{failed} (another content)"
        except (OSError, ValueError, IndexError) as e:
            wrong = f"{failed} ({e})"
    restored = False
    if wrong:
        try:
            shutil.copy2(backup, p)
            restored = p.read_bytes() == backup.read_bytes()
        except OSError as e:
            wrong += f"; the backup could not be put back: {e}"
    reopened = None
    if was_open:
        opened = await _multiboard_document("open", p)
        reopened = bool(opened and opened.get("success") and opened.get("open"))
    if wrong:
        return json.dumps(
            {
                "success": False,
                "saved": False,
                "restored": restored,
                "error": f"{wrong}; "
                + ("the original is back" if restored else f"restore it from {backup}"),
                "backup": str(backup),
                "was_open": was_open,
                "reopened": reopened,
            }
        )
    review = review_drawing(p)
    return json.dumps(
        {
            "success": True,
            "saved": True,
            "read_back": True,
            "route": "file",
            "results": results,
            "backup": str(backup),
            "was_open": was_open,
            "reopened": reopened,
            "issues": review["issues"],
        },
        indent=2,
        ensure_ascii=False,
    )
