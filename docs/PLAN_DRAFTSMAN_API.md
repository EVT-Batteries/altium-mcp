# Plan: Draftsman tooling on Altium's `DraftsmanServer` API

Started 2026-12-15 at the user's request ("transition the Draftsman tooling to the API, and any
file inspection an API does better"). Source: a read of the decompiled 26.12.2 interfaces
(`Altium.Edp.Interfaces/RT_Draftsman/`, 49 files) and their implementation
(`Altium.Designer.PcbDrawing`, adapters in `...Implementation.Hosting.PublicAdapters`), and of
`harness_drawing.py` / `harness_drawing_tools.py`. Nothing below is verified live unless it says
so.

## What the API can and cannot do

- **Open drawings only.** `DraftsmanServer.GetState_DocumentData(fileName)` /
  `GetState_DocumentView(fileName)` find a drawing that has a UI (`FindDocumentUiByFileName`);
  a closed file gives nil. No open, save or close member: open with
  `Client.OpenDocument('HarnessDrawing', path)`, save with `IServerDocument.DoFileSave('')`
  (untested on a drawing).
- **Reads**: pages (`GetState_PageCount`, `GetState_Page(i)`, `GetState_Template`), items
  (`GetState_ItemCount`, `GetState_Item(i)`: id, type, x / y location, x / y size, title of
  element collections), component views (`IDraftsman_ComponentView` on harness component
  views: designator, side, rotation), connection tables (component), BOM tables (data source,
  view mode), layout / wiring views (ShowBorder, AutoSize), text items, note elements.
  Values are in the document's measurement unit (default mm), which the API does not expose.
- **Writes**: `SetState_Location` (any item), `TextItem.SetState_Text`,
  `NoteItem.SetState_ElementText`, `ComponentView.SetState_Component / ViewSide / Rotation`,
  `ConnectionTable.SetState_Component`, BOM `SetState_DataSource / ViewMode`, layout / wiring
  view `SetState_ShowBorder / AutoSize`, `DocumentPage.SetState_Template` (re-applies the
  template: replaces the page's template items and applies its parameters, unlike
  `edit_harness_drawing`'s `set_template`, which re-points the path only).
  Setters assign the model directly: no undo entry; whether they mark the document modified
  and redraw is unknown.
- **Broken or inert in 26.12**: the adapters' `UpdateBoardInformation` never runs (an adapter
  exists only with a UI, the branch runs only without one), so a new designator, side, data
  source or view mode does not refresh the view's board data or projection (an update,
  `PcbDrawing:UpdateBoard`, is needed: modal progress form); `BOM.SetState_Variant` never
  works (`CheckVarianName` inverted); callouts and wiring lists get the base adapter only.
- **Not in the API at all**: page size, template-origin flag, view scale, view title and
  its position, a view's source document, stored component projections, cells / columns of
  BOM, wiring-list and connection tables, adding / copying / deleting items or pages
  (only GUI processes acting on the selection), the layout view's content extent.

## Mapping of the current tools

| Tool / operation | Route |
|---|---|
| `render_harness_drawing` | Done: OutJob PDF, `ExportToSvg` fallback drawn with resvg (D39); `ExportToBitmap` on request only (D31, D32) |
| `get_harness_drawing_data` | Stays file-based (works without Altium, on closed files; projections, sources, page sizes, tables only there). Add a live cross-check of item positions / sizes / view fields when the drawing is open (step 1) |
| `edit_harness_drawing` `move_item`, `set_text`, `set_note_text`, `set_table_component`, `set_view_options` | API when the drawing is open (D36, D38); the file route for closed drawings |
| `set_component_view` (designator, side) | File only: the API setters refresh nothing (inert) |
| `set_template` / `refresh_template` | `set_template` re-points the path in the file; `refresh_template` re-applies the template's items and parameters through Altium (D37) |
| `set_view_scale`, `set_view_title`, `set_component_projection`, `remove_component_projection`, `set_view_source`, `copy_item`, `add_text`, `add_callout`, `delete_item`, `copy_table_format` | File only (no API member) |
| `import_harness_changes` on a drawing | Already `PcbDrawing:UpdateBoard` |

## Probe results (26.12.2, 2026-12-15, sandbox on a scratch drawing, read only)

- `DraftsmanServer.GetState_DocumentData(<full path as Altium holds it>)` returned the open
  drawing; pages, items and every getter below work **late-bound** (`IDispatch` variables, no
  cast needed): `GetState_Id`, `GetState_ItemType` (an integer: the ordinal of
  `TDrawingDocumentItemType`: 2 callout, 15 BOM, 16 note, 21 text, 24 table, 37 wiring
  diagram view, 38 layout view, 39 wiring list, 40 connection table, 41 harness component
  view), `GetState_X/YLocation`, `GetState_X/YSize`, `GetState_Title` (also on views and
  tables, not only element collections), component view `GetState_Component / ViewSide
  (5 = Back) / Rotation`, connection table `GetState_Component`, layout / wiring view
  `GetState_ShowBorder / AutoSize`, BOM `GetState_DataSource / ViewMode`.
- Units: mm from the page's bottom-left corner on a drawing in mm; locations and sizes of
  views and tables equal `get_harness_drawing_data`'s to the rounding (e.g. a layout view at
  143.48 / 132.16, 334.06 x 133.35 in both). Texts, lines and notes report size 0 (the file
  has their box). A copy set to mil gave mil (all 17 items matched after conversion, D38).
- Template items (about 155 per page here: texts 21, lines 1, rectangles 17 / 18, pictures
  22) are listed with the drawing's own and carry no flag; the cross-check should compare
  only ids the file reader lists without `from_template`.
- The path must be the one Altium holds (backslashes, its case): a forward-slash or
  lower-case path gave nil. The bridge passes the open document's own `FileName`.
- `GetState_Text` reads a text item; `SetState_Location(x, y)` moves an item at once but
  leaves `Modified` False; after `Modified := True`, `DoFileSave('')` saved the drawing with
  no dialog and the move was in the file.

## Steps

1. **Done (D35)**: bridge command `drawing_items`, `get_harness_drawing_data(live=True)`
   `altium_check`. What follows is the original text of the step.
   **Read cross-check (low risk).** Probes done (above). Bridge command `drawing_items` (new unit, skip-list entry):
   per page the items with id, type, location, size, and the view fields above, read from the
   open drawing. Probes first, one question per sandbox run, on a scratch drawing: item
   enumeration and the late-bound cast by item type; the unit (compare with the file's
   `MeasurementSystem`); file-name matching of `GetState_DocumentData` (case, slashes).
   `get_harness_drawing_data(live=True)` then reports `altium_check` (items whose position or
   size differs from the saved file, e.g. unsaved moves), as `bundle_check` does for layouts.
2. **Done for `move_item` / `set_text` (D36)**: bridge command `drawing_edit`,
   `edit_harness_drawing(route=...)`. `set_component_view` stays a file edit (inert setters).
   Original text: **API writes for open drawings.** Probes: does `SetState_Location` mark the drawing modified
   and redraw; does `DoFileSave('')` save a drawing without a prompt or WPF box. If both hold,
   `edit_harness_drawing` applies `move_item` / `set_text` / `set_component_view` through the
   API when Altium holds the drawing, instead of close / write / reopen (which needs a saved
   drawing and reloads it), and reads the result back with step 1. A designator or side change
   still needs an update for its projection: say so in the result.
3. **Done (D37)**: `refresh_template` through `SetState_Template`. Finding: it re-applies
   the template's items and parameters but keeps the page's template path and size (it is
   no template switch; `set_template` re-points the path in the file).
4. **Done (D38)**: every unit (mm, mil, in, cm, m, ft: `drawing_unit`, conversion in
   `edit_records` / `compare_items`; live on a mil copy), and three more operations on
   both routes: `set_table_component`, `set_view_options` (border, auto size),
   `set_note_text`. Left with no API member or an inert setter: see the mapping table.
5. Re-check the inert setters on each new Altium build (`references/altium-upgrade.md`).

Risks: the drawing has to be open (opening makes it Altium's active tab; the tool shows the
previous document again, as D31 does); modal progress forms and WPF boxes on updates; a crash
after closing a drawing (D32): never close one the call opened; no undo for API writes, so
take the same file backup first. A second `ExportToBitmap` of a drawing in one Altium
session crashed Altium (D32): look with the OutJob PDF or the SVG export (D39).

## Other file readers (same study, 2026-12-15)

Keep the file readers (`harness_parser`, `harness_layout`, `multiboard`, `csv_dblib`,
`outjob_parser`, the schematic checks): they work without Altium, on closed files and on the
saved state the tools report. Worth a probe as cross-checks, not replacements:

1. Multi-board: `ISystemDesignServerModule.GetDocumentDataByPath` -> `ISdDocument` (modules,
   connections, nets with pins and mated pins, conflicts) to check `multiboard.py`'s traced
   nets and report Altium's own pin-net conflicts. Reachability from DelphiScript unproven.
2. Layout wire lengths: done (D40). `check_harness_bundles` compares route and total length
   of every routed wire with `GetState_AutogeneratedLength` / `GetState_TotalLength`.
3. Harness nets: done as far as Altium goes (D41). A harness document's `DM_Nets` /
   `DM_HarnessNets` are one net per wire with the pins at its ends; the flattened wiring
   diagram has no nets. `check_harness_wiring(altium_check=True)` compares each wire's end
   pins; merged nets (splices, bus links, wire breaks, other harnesses) only item 1 can check.
