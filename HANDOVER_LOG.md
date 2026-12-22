<!-- ARCHIVE ONLY: Never Read this file in full. Append short session summaries or use Grep for specific run IDs/dates. -->
# Handover log: altium-mcp harness support

Session history moved verbatim out of `HANDOVER.md` on 2026-11-30 (its former "3. History"). The
entries below are newest first, sessions 31 down to the earliest; append new session summaries at
the end of this file. "(uncommitted)" in a heading was true when the entry was written: everything
is committed as of `bc37f12`. Section references (`§4` .. `§9`) point at the handover as it was in
that commit (`git show bc37f12:HANDOVER.md`): §4 / §5 are now `docs/DECISIONS.md`, §6 is
`.agents/skills/altium-mcp-development/references/altium-api-findings.md`, §8 the open work in
`HANDOVER.md`.

### 2026-12-02: pump opted in and retested live; eda-agent review (uncommitted)

The night run of 2026-12-01 (upstream sync, encapsulation, pump) is told in
`docs/REVIEW_2026-12-01.md`; the user pushed its branches, then opted in to `auto`.

- **Opt-in did not take**: the MCP client's env block named the variable after the config.json
  key (`bridge_transport`), which the server never reads; `ALTIUM_MCP_TRANSPORT` is the
  environment name. The server now logs such variables (`misnamed_settings`) and
  `get_server_status` lists them under `ignored_settings`.
- **Live retest in `auto`** (user present): first command started the pump (5.7 s); reads, a
  sandbox run, a write on a renamed scratch harness project (wire parameter + sheet text;
  `wirdoc_diff`: exactly that), `check_harness_wiring`, `get_multiboard_data`, pump stop (next
  command launched) / start (next by pump): all passed, 0 fallbacks. Not covered: PCB tools,
  the hung-command path.
- **Bug fixed: `view_type` screenshots under the pump** refused ("a window of <the user's
  editor> lies over the area"). `SetWindowPos(HWND_TOP, SWP_NOACTIVATE)` from a background process does not
  lift Altium over the foreground window (measured with a probe); a launch used to bring Altium
  to the front first, hiding it. `HWND_TOPMOST` then `HWND_NOTOPMOST` raises it, foreground
  unchanged (measured; the capture then passed through the pump).
- **After a reboot** (Altium restarted, MCP reloaded with the fix): the status named the old
  pump dead (its window gone), the first command started a new one (13.7 s cold; 5.7 s warm
  earlier), the `view_type` capture passed with the editor in front, and a scratch write
  (text rename + parameter) diffed as asked. 0 fallbacks.
- **Check A a with the user** (a read command every 0.5 s while the user worked in Altium):
  selecting, dragging, panning, interactive text placement, an open menu and Ctrl+Z on a
  scratch sheet: 48 of 48 commands by pump, median 350 ms; two took 1.9 / 2.7 s, held while
  a mouse capture or menu was open, as designed; the user saw one Ctrl+Z wait briefly (a
  keystroke during a command waits for it, ~0.3 s) and nothing else. Script editor open and
  typed in: 24 of 24, max 426 ms. Altium closed with the pump resident: exited normally, no
  error box, no X2.EXE left, status "Altium is not running"; reopened: the first command
  started a new pump. Focus never taken in any part.
- **Watchdog**: no `EditScript:Stop` while Altium is hung (`IsHungAppWindow`): the Stop would
  queue and end the command mid-way later (suspected cause of the night run's RCW crash and
  of the `ScriptingSystem.DLL` access violation). Decision in `docs/DECISIONS.md`.
- **eda-agent review** (salitronic/eda-agent at `2c416fd`): resident form woken by
  `WM_COMMAND` on an off-screen button, per-request files, progress-extended deadlines,
  never stops a slow handler (Stop only on a confirmed halt), in-call dialog watch (two looks
  0.5 s apart), relaunch refused while a dialog is up, `close_fds` launches, `IsQuitting`
  shutdown without `ProcessMessages`, `maintenance.json` during restarts. The ideas not yet
  taken are HANDOVER item E.
- Night-run fixes, for the record: harness read tools no longer answer from (or open) a board
  of another open project while a harness project is focused (`HarnessProjectFocused` guard in
  `EnsureDocumentFocused`); `bridge_pump(action="stop")` holds for every server process (marker
  `pump_stopped.txt`); dialog pre-check and handle-free launches. The 9 PCB tools that timed
  out on the pre-merge code pass on the merged code, by pump and by launch.

### Session 31 (2026-11-24): drawing review without the screen, placement clear of the layout (uncommitted)

The user asked to check a Draftsman drawing visually without disturbing whoever works at the
computer, and to keep tables and rear views off the layout view's content.

- **`render_harness_drawing` (new tool, `server/drawing_render.py`):** publishes the saved
  drawing through its project's own OutJob (the first Publish container connected to a
  Draftsman output for that drawing or for all of them; `outjob_path` / `container` to choose)
  and returns pages, or `{"page", "area"}` crops (mm, page bottom-left, y up), rendered with
  **pypdfium2** (new dependency: Apache-2.0 / BSD; `pyproject.toml`, `uv.lock`,
  `requirements.txt`, the fallback list in `start_server.py`). No window is raised and no
  input is used. Why it works now: session 25 tried a *temporary* OutJob, which only prints
  documents of its own project, and the Save As export; the project's own OutJob prints them.
  The bridge passes `DisableDialog=True`, so a second publish overwrites the PDF without a
  prompt (verified). PDF pages = drawing pages (warning when the counts differ). Verified live
  on a 12-page drawing: a 310 x 180 mm area of the E-size page 2 rendered at 131 dpi.
- **Placement geometry (`harness_drawing.py`):**
  - `item_rects`: what each item draws. A component view: location + projection bound x scale
    (its Location is the bound's bottom-left corner, checked against the PDF lines: exact) and
    a title strip above. A callout: its text at the leader's end, placed from its snap point
    through the view's *current* location (so it follows a moved view; the stored PointOnPage
    is stale until Draftsman saves). A table: its box plus title.
  - `layout_view_content`: the layout drawing's objects (bundles per segment, connector pictures'
    visible part or a symbol box, points, notes, pictures, frames, lines, visible texts with
    estimated sizes) mapped onto the page: page = view location + (object - layout content
    minimum) x 0.0254 mm/mil x view scale. Fitted against a published PDF on 37 point names:
    0.000 mm residual (scale 0.9). The view's stored auto Size can be stale (it was 765 x 705 mm
    for content 688 x 635 mm); the mapping only uses its location and scale.
  - Review: `overlap` now compares what items draw (component views used to have 0 x 0 boxes,
    so view overlaps were never seen); new `covers_layout` issue (item, layout view, the layout
    objects covered); `layout_views[].content_mm` per page.
  - `move_item` `clear: true`: nearest grid position (step 2 mm, out to 300 mm) where the item
    with its title and callouts is on the page (10 mm margin) and 3 mm clear of the layout
    content and every other item (sheet-template items too, except page-sized ones). Moves
    apply in order, so free a place before moving another item into it.
- **`get_screenshot` zoom on a layout drawing failed** with "Undeclared identifier: Selection":
  a layout's sheet also owns ObjectId 91 records (they appeared with fixed wire lengths). On a
  layout drawing (document ObjectId 80) `ZoomSchToArea` now reads only the types verified to
  have `Selection` and `BoundingRectangle`: 2, 11, 18, 81, 85, 86, 104 (covering, verified this
  session); other sheets keep the exclusion list (+91).
- **Layout view extent and picture turns (checked on five published drawings, within 1.4 mm):**
  Draftsman sizes a layout view on each connector picture's whole square (plain background
  included), so the page origin is the minimum over those squares and every other object; the
  covered area still uses the visible part. `parse_ldrdoc` `content_half` was turned by the image
  record's own `Orientation`, which does not follow the connector (a connector at 270 deg drew its
  tall picture lying flat while the record said 0): it is now turned by the connector's
  orientation plus the view's `Rotation`. Callout texts sit ~4 mm past the leader end on their
  underline (`CALLOUT_ELBOW_MM`); with that, a callout drawn over a layout note is reported.
- **Layout physical views:** `mirrored` is not applied to a connector's physical view picture
  (a mirrored Y-splitter still showed its unmirrored picture); turn it by 180 degrees instead.
- **Covering offsets:** Altium starts a covering at the **leftmost** outer end of its covered
  chain (smallest x; on a tie the upper one), whatever order the bundles were drawn in. A first
  guess ("start = last vertex") held on one drawing whose bundles all ran right to left and broke
  coverings on drawings drawn left to right; the geometric rule was then predicted and checked
  on screen on four drawings (bundles drawn both ways, vertical ones included) and all eight
  layouts of the design were corrected with it. `parse_ldrdoc` / `get_harness_data` report each
  covering's `start_at` / `end_at` connection points (`_covering_ends`); documented in
  `edit_harness_layout`.
- Tests: `tests/test_drawing_placement.py` (synthetic drawings, layouts and PDFs; the bridge
  mocked). Lint clean. The running MCP server keeps the old code until the IDE restarts; all
  of the above was run through `call_tool.py` with the repository's `.venv`.

### Session 30 (2026-11-19): flat layout in proportion, lanes by collision, labels placed clear (uncommitted)

User review of the flattened layouts: a 19 mm branch drawn as long as (or longer than) a
467 mm trunk bundle, equal legs drawn unequal, bundle labels on top of point names.

- **Cause**: a branch was drawn as a full lane diagonal (lane_number x lane_spacing x sqrt 2)
  PLUS its scaled length, and lane_spacing had to be ~2400 because a connector picture was
  counted as its whole 50 mm square. Labels went to the middle of the longest straight, which
  on a branch is its short end next to the connector.
- **Placement rewrite** (`harness_flat_layout.py`): the trunk, then each side branch (innermost
  first) at the nearest offset clear of everything placed (bundle segments, connector picture
  and text boxes; runs side by side keep lane_spacing, default 400); the bend counts toward
  the drawn length (tail = drawn - bend, min_tail_mils 300); a branch's own run must be
  clear (rollback), its branches then search outward (first version re-tried the parent for
  every failing child: minutes on a 13-bundle layout with photos); a bend blocked at every offset
  turns steeper (60, 75, 90). Ties on wire count: the shorter bundle continues the run (a
  branch always carries its bend). Report `branches_not_clear`.
- **Visible picture part**: `harness_layout.read_image_contents` / `image_extents` decode the
  'Storage' stream (0xD0, name length, FileName, int32 size, zlib BMP) and measure the
  non-background extent about the centre; `parse_ldrdoc` adds `image.content_half` (DXP, turned
  with the image record's Orientation); `_view_box` uses it. A DTM plug fills 84 x 37 % of its
  square.
- **Texts**: each bundle's designator / length pair at the first clear spot (longest straight's
  middle, then towards its ends, then beside a slanted part); point names beside the point
  (8 spots, above first); sizes estimated (60 mil / char, 100 mil high).
- **Graphics**: anchored to the connector whose picture is nearest (box distance, was centre to
  location: a note beside J2 went to J1), placed biggest first, pushed the shortest of four ways.
- Tests: 488 pass, 4 new (equal legs drawn equal, short branch shorter, labels clear, image extents).
- Applied to six real layouts through the dev entry point; re-planning the saved files moves
  nothing.

Second user review (same day): drawings off the sheet's centre, and the visual aids (a photo
behind each plug, arrows from a plug to its "To ..." note) broken by the first re-layout.

- **Lines**: `sheet_graphics` now lists sheet-owned lines / polylines (`lines`: points, width,
  colour, start_shape / end_shape); before, arrows were invisible to every tool and stayed
  behind. `move_objects` moves them, and `{"unique_id", "points": [...]}` gives a polyline new
  vertices (bridge `SETVERTS`, `SetSheetVertices`; `MoveSheetObject` accepts ePolyline /
  eLine). Tested on a scratch copy (three-vertex arrow, offset move), then used.
- **Graphics clusters**: touching graphics (within group_gap_mils 200) form a cluster, split
  so graphics nearest different connectors stay apart (an inset goes with its host picture, a
  line with the picture / note nearest it); `anchors` {uid: designator} overrides the nearest
  guess. A cluster keeps its place relative to its anchor, turned with the connector (each
  graphic keeps its own orientation; an arrow end at the anchor is turned onto it, so the
  arrow is re-pointed); a photo the connector is drawn on (backdrop) only translates and is
  never pushed. Clusters are computed BEFORE placement and reserved in the connector's boxes
  (`reserve_graphics`), so lanes leave room for a photo or note.
- **Centring**: `center` true (the sheet from `parse_ldrdoc(...)["sheet"]`: TSheetStyle
  size table or the custom size, border margin) or an area; everything moves by one
  50-mil-snapped shift, reported as `centered_by_mils`.
- **Placement speed**: a failing sub-branch no longer re-tries its parent (minutes on a
  13-bundle layout with reserved photos); the branch's own run must be clear, its branches
  search outward afterwards (`lay_chain` / `lay_sides`).
- **`find_dblib` skips `*.template.DbLib`**: on a machine where the generated library was
  missing, `sync_harness_library` picked the template and wrote its name into every wire's
  library link (put back by re-running it with `dblib_path`).
- Restoring a layout whose graphics a previous re-layout scattered: plan with the current
  bundles but the connectors, their connection points and the graphics of the older file
  (workspace scratch script; the tool plans from the document's current state).

### Session 29 (2026-11-18/19): flat layout on five more harnesses, picture resize (committed `cea74d0`)

- `flat_layout` connector texts: `connector_texts` "around" (default) puts the designator just
  above the connector's main view picture and the comment / shown parameters in rows below it
  (`text_gap_mils`, `text_row_mils`); "keep" keeps each text's place relative to the body,
  turned with the connector (before, texts only shifted: a turned plug's comment landed on its
  bundle).
- `flat_layout` graphics: a graphic and the graphics inside it (an inset photo) move as one
  group, anchored to the nearest connector OR free end (a leaf connection point without a
  connector, e.g. wire ends on no-connects); after the move a group is pushed clear of the
  bundles (`graphic_clearance_mils`, 100), the connector pictures with their text bands, the
  bundle texts and earlier groups, either vertically away from its anchor or outward, whichever
  is shorter (`report.graphics_pushed`). A re-plan of an already flattened sheet moves nothing.
- `move_objects` entries take `rect: [x1, y1, x2, y2]` (mils): a picture, frame, note or text
  frame is placed at those corners, i.e. moved AND resized (`MOVEOBJ|uid|0|0|x1|y1|x2|y2`;
  Pascal `MoveSheetObject` sets Location / Corner). Verified live on a scratch copy of a
  layout drawing: only the target picture changed (still embedded), bundles / connectors /
  wires untouched.
- New bundles: Altium leaves a new bundle's Comment text SHOWN at the sheet origin (and its
  Description there, hidden); that stretched the Draftsman layout view down to (0, 0). The
  bundle records of a new bundle now place both on its first point, hidden (the comment shown
  only when the call gives one), unless the call places them itself.
- Finding: Draftsman keeps a layout drawing view (`LayoutDrawingViewData`) at 1:1: a
  `set_view_scale` on it is not kept, and its Size follows the layout's extent (+ ~50 mm). A
  layout that no longer fits its page has to shrink in the `.LdrDoc` (big pictures first).
- Finding: `get_harness_data` silently ignores an unknown keyword (e.g. `document_path` instead
  of `file_path`) and reads the focused project instead; pass `file_path`.

### Session 28 (2026-11-18): flattened harness layout (uncommitted)

- **`edit_harness_layout(flat_layout={...})`** (`server/harness_flat_layout.py`, pure geometry,
  tests in `server/tests/test_harness_flat_layout.py`): lays a layout drawing's bundle tree out
  as a formboard harness from its own topology and sets the physical lengths in the same call.
  Trunk = from the root connector along the bundle with the most wires at each node (ties: the
  longer way), horizontal; every side branch leaves at 45 deg and runs parallel to the trunk in
  a lane of its own (the branch nearest the trunk end takes the innermost lane, a branch with
  branches reserves their lanes outward), branches alternate above / below; drawn lengths
  follow the physical ones but never below `min_bundle_mils`, break symbol where not to scale;
  connectors turned by quarter turns so their body continues the bundle (the body offset from
  the connection point is rotated toward the outward direction); bundle name / length above /
  below the longest straight, point names a row higher and staggered when neighbours touch;
  notes and pictures within `attach_mils` of a connector move with their nearest connector.
  The plan is merged under the call's explicit entries, so anything can still be placed by hand.
  Written for a real harness after a 3D-projected (CAD) flatten drew per-cavity fan legs as
  crossing lines, branches leaving within 15 deg on top of each other and no connectors.
- Live (a 4-connector, 5-bundle harness): 4 connectors moved and turned, 5 bundles redrawn
  with lengths, 16 fixed wire lengths, 24 texts, graphics moved; read back clean
  (`problems` none, no unrouted wire), `length_check` 16 / 16.
- Fixed: `get_harness_data(summary_only=True, expected_lengths=...)` checked the slimmed wire
  records (no lengths) and reported every wire unrouted; the check now runs on the full records
  and the summary keeps `length` / `length_type`.

### Session 27 (2026-11-14): length checks and lighter reads (uncommitted)

From §8 item 10 (carrying cut lengths from a 3D model into a layout):
- **`get_harness_data(expected_lengths={wire: mm}, length_tolerance_mm=0.5)`** (.LdrDoc):
  `length_check` compares each wire's total length as Altium computes it for its length type
  (routed + offset, user, or fixed "MCAD") with the expected list: mismatches with the
  difference, expected wires missing or unrouted, `ok`. Pure function
  `harness_layout.check_wire_lengths` (unit test `TestWireLengthCheck`).
- **`get_harness_data(fields=[...])`**: keep only the named top-level keys (plus file_path,
  summary, units, length_check, source), e.g. `["bundles", "wires"]` for a length check.
- **Units labelled**: every `get_harness_data` answer has `units` (locations in DXP units,
  x 10 for the write tools and zooms; lengths in mils and mm). Locations were left in DXP
  units (converting them would break every caller that already multiplies).
- **Drawing review**: one `missing_template` issue per missing template file with `pages`
  (was one per page; `page` kept = the first).
- Cut lengths in the wiring list: a fixed wire length (`edit_harness_layout(wires=...)`,
  "MCAD CoDesigner" type) = the cut length from CAD, bundles = routed lengths. Verified on a
  two-wire layout (read back: `length_type: mcad`, fixed 647.69 mm, routed 632.49 mm) and the
  drawing re-imported. The `LengthOffset` setter (item 4) is not needed for that and stays open.
- Tests: 472 passed, 7 skipped.

### Session 26 (2026-11-13): area zoom on layout drawings (uncommitted)

- **`get_screenshot(view_type="sch", zoom=[x1, y1, x2, y2])` stopped on every layout drawing**
  with "Undeclared identifier: Selection". The layout's sheet owns harness data records
  (ObjectId 90 wire data, 95, 97) besides its graphics; they have neither `Selection` nor
  `BoundingRectangle`, and `ZoomSchToArea` read `Selection` on every sheet-owned object.
  Excluded now; found with a sandbox loop logging each new ObjectId before the read (dev skill
  §5). Verified live on a layout drawing: 18 objects zoomed, nothing changed in the document.
- Tool description: the area is in true mils; `get_harness_data` reports locations in DXP
  units (10 mils). Passing those unchanged gave `zoom_warning` "no sheet object lies inside".

### Session 25 (2026-11-09): Draftsman page / area screenshots (`3a66f9c`)
Verified after the restart through the MCP on a real six-page drawing: page 4 fitted; an
85 x 80 mm area holding a rear view zoomed x8 and cropped.

Follow-up (uncommitted): **the real input disturbed the user.** A click of the user's landed in
Altium while the cursor was borrowed (it drew a selection window on the drawing), and a Ctrl+F
typed while Altium was briefly in front opened Draftsman's Find dialog. Now:
- **Idle gate:** each wheel turn waits for 2 s without any user input (`GetLastInputInfo`,
  `DWF_IDLE_SECONDS`, at most `DWF_IDLE_WAIT` 30 s, else the call fails: "the PC was in
  use").
- **Stop conditions:** no turn starts while a mouse button or a modifier is down; a turn stops
  ("interrupted") if the cursor moves while it is borrowed, and the cursor is then left where
  the user put it.
- **Short hold:** the cursor rests on the view for about 0.15 s (WPF reads the real cursor
  position when it handles the wheel).
- **No activation:** Altium is **raised without being activated** (`SetWindowPos HWND_TOP`
  with `SWP_NOACTIVATE`): the wheel goes to the window under the cursor, Shift+wheel still
  scrolls sideways, and the keyboard stays with the user's window. Altium is then put back
  just behind that window.
- **All screenshots:** the capture uses the same raise for every view type (verified on a
  `.WirDoc` and on the drawing); only a minimized Altium is still restored and activated.

Tried and dropped:
- **PDF route** (render pages from a PDF, no input at all):
  - A temporary OutJob only prints documents of its own project ("Missing file").
  - `PcbDrawing:ExportToPdf` shows a standard Save As dialog. The server can fill it with
    window messages: `WM_SETTEXT` on Edit id 1001, then `WM_COMMAND` IDOK to the dialog, since
    a posted `BM_CLICK` on the button is ignored.
  - The export then failed on a font the drawing template uses and the machine lacks
    (Century Gothic regular, `GOTHIC.TTF`).
  - It would need a PDF renderer dependency (pypdfium2).
  - The user chose the idle-gated input for now.
`get_screenshot(view_type="dwf", document_path=..., zoom=...)`: `"document"` (every page,
`PcbDrawing:ViewFit`), a page number (1-based, review numbering) or `{"page": n, "area":
[x1, y1, x2, y2]}` (mm, page bottom-left, y up), the capture then cropped to the area. New module
`server/draftsman_view.py` (geometry, tests `tests/test_draftsman_view.py`); bridge
`DraftsmanViewStep` in `other_utils.pas` (param `dwf_view` = `action;page index;steps;rect`,
actions locate / fit / zoom / document), driven step by step from `_navigate_draftsman` in
`main.py`. Verified live on the scratch pigtail drawing (5 pages): pages 1, 2, 4, 5, document,
a 60 x 50 mm area holding a rear view (x4, cropped), page 9 refused.
- **Draftsman has a script API** (no decompiling needed; read from the .NET metadata of
  `System\Altium.Edp.Interfaces.dll`, unit `RT_Draftsman`): the global `DraftsmanServer`
  (`IDraftsman_ServerInterface`) gives `GetState_DocumentData(FileName)` (pages: count, items
  with type / title / location / size in mm, page template get / set) and
  `GetState_DocumentView(FileName)` with `PointToScreen(PageIndex, var X, var Y)` /
  `ScreenToPoint` (mm from the page's bottom-left <-> physical screen pixels). Declare the
  variables typed (`IDraftsman_DocumentView`...); late-bound calls fail. No selection, zoom or
  page command.
- **Navigation**: pages are stacked top to bottom in one view; `PcbDrawing:FitSheet` fits the
  page under the view centre, `Zoom Action=In` doubles around the view centre. The server
  scrolls with **real** wheel input: posted `WM_MOUSEWHEEL` worked once and then never again
  (WPF only takes it while it believes the mouse is over the view; a posted `WM_MOUSEMOVE`
  does not make it so) and posted modifier flags are ignored (WPF reads the real keyboard).
  So Altium comes to the front, the cursor rests on the view centre for each wheel turn
  (Shift held for horizontal) and is put back; nothing is sent when another window covers that
  point. 50 px per notch, measured per call. A fitted page has no sideways scroll range, so an
  area is centred and zoomed in rounds; the view does not scroll past a page edge, so an area
  near a side edge gets less zoom. Ctrl+wheel does not zoom in Draftsman. A bridge run's
  `Client.ShowDocument` keeps the scroll position.

### Session 24 (2026-11-09): sheet graphics, connector removal, layout merges, zoom
The §8 to-do list, worked through with live tests on a renamed scratch copy of a two-connector
pigtail harness project (`MCP_Test_Reg.*` in the session scratch folder; wiring diagram,
layout, Draftsman drawing). New module `server/sheet_spec.py` (note / move / region-copy
records shared by the wiring and layout tools); tests `tests/test_sheet_graphics.py` and
new cases in the parser, checker, layout and drawing suites.
- **Readers** (`harness_parser.sheet_graphics`, used by `parse_wirdoc` and `parse_ldrdoc`):
  notes (RECORD 209: text with `~1` line breaks decoded, corners, font, colours, border,
  alignment), frames (sheet RECORD 14: corners, line style / width, colours), pictures
  (RECORD 30) and texts (font, orientation, justification), each with its unique_id. Fonts
  come from the sheet's font table (RECORD 104) as {name, size, bold, italic}: the file's
  `FontID` is that table's index, not Altium's in-memory id (verified: a label set to id 3
  was saved as 2). Connectors get a `bbox`; `get_harness_data(region=[...])` lists the
  objects inside / partly inside an area (`objects_in_region`).
- **`add_harness_wiring`**: `remove_objects` also takes notes, frames, pictures and texts by
  unique_id, and connectors (`type: connector`, every part or `part`; with the no-connects
  on their pins), refused while a wire not removed in the same call ends on a pin (checked
  on the saved sheet before Altium is called). `notes` (new note; `style_from` replicates a
  note's style), `note_updates` (text / corners / style), `move_objects` (notes, frames,
  pictures, texts). `labels` take `font_from` (unique_id of a text: font, colour,
  justification, orientation), `font` ("Arial:10") and `justification`. `copy_objects`
  takes `types` and `exclude` (unique ids). `connectors` and `associated_parts` take
  `part` (`CONNECTOR|..|<part id>`, new record `ASSOCPARTP`). Live: cross-project copy of a
  connector (another open harness project as source) with crimps, note copy filtered by
  type + exclude, two-line note, font_from, removal of the copied connector (diff: all its
  records gone, wires untouched), refusal of a wired one, `part` A found / B not_found.
- **`check_harness_wiring`**: wires keyed by UniqueID (`W? (<uid>)` when a designator does not
  name one wire); `wire_in_frame` / `label_in_frame` warnings for wires (and labels) inside
  the frame of a connector they do not end on (wires ending inside the frame, on a splice
  there, belong to it); a label ending within 120 mils left of a vertical run is beside it.
- **`edit_harness_layout`**: `notes`, `note_updates`, `move_objects`, `copy_region` (the
  drawing's notes / pictures / frames / texts in a region, offset, `replace_text`), `delete`
  of graphics by unique_id, and `merge_bundles` (two bundles through an empty connection
  point; manual lengths added, coverings moved to the kept bundle). Live: split + merge
  back (156.52 mm = 96.52 + 60 manual, wire lengths unchanged), region copy, deletes.
- **`import_harness_changes`** layout report: `connectors_added` / `splices_added` (location,
  own connection point with location, show_name, holds) and `*_removed`. Live: a connector
  copied into the wiring diagram came back as added with its `CP_<des>`.
- **Draftsman**: `add_text` (page position, or centred on a point of a component view's
  projection; font family / size / bold reused or added as a FontStyle; colour; rotation);
  verified that a Text item's `Rect` X, Y is its bottom-left corner. The review (and the
  drawing import report) lists `connector_without_table` for layout connectors no connection
  table names (source layout read from the drawing's BoardSourceName).
- **`get_screenshot(view_type="sch", zoom=...)`**: "document" or an area [x1, y1, x2, y2]
  mils: the sheet objects inside it are selected, `Sch:Zoom Object=Selected`, the selection
  restored. `Action=Rectangle`, `Action=Selected`, `Sch:ZoomSelected` do nothing from a
  script; the right parameters are in `System\advsch.rcs`. `Selection` only resolves
  late-bound and only on sheet-owned objects (dev skill §5).
- **Not done** here: Draftsman page navigation / zoom for screenshots (done in session 25).
- Multi-part `part` was tested live on a single-part connector only (A found, B not_found).

### Session 23 (2026-11-09): upstream v0.6.2 + v0.7.0 merged (uncommitted merge)
`origin/main` (`ce74f33`, 27 commits: PCB layout / routing tools `get_layout`, `place_copper`,
`get_unrouted_connections`, `fanout_pads`, `route_connections`; `project_path` on
`get_erc_violations` / `get_project_components`; `board_path` on `place_components`;
`_bridge_json`; `create_symbols_batch` long library paths, `PINFUNC`) merged into
`feature/harness-support`. Conflicts: README, manifest, `other_utils.pas`, `main.py`.
- `get_project_info` keeps our child-subproject listing; `TargetProject` (upstream) falls back
  to our `FocusedDesignProject` instead of the raw focused project, so harness / multi-board
  focus still resolves.
- `get_erc_violations` / `get_project_components`: upstream `project_path` plus our harness
  fallback. A `.PrjHar` `project_path` is accepted and read from the saved files (never sent
  to Altium); a `.PrjPcb` goes to Altium; no path compiles the focused project and falls back
  to the focused harness. Tests: `tests/test_compile_project_path.py`.
- **`IServerDocument.Modified` read directly is always False in a script** (upstream finding,
  reproduced here with a sandbox probe: after `Modified := True`, `if Doc.Modified` False,
  `BoolToStr(Doc.Modified, True)` 'True'). Upstream's `DocumentModified()` now replaces every
  direct read of ours: `multiboard_document` status / close (it could close a document with
  unsaved edits, and the "no unsaved changes" guard of `edit_multiboard_schematic` /
  `edit_harness_drawing` never tripped), `get_project_info` states, `UnsavedProjectDocuments`
  (the import / project reload guard never tripped), the `saved` / `relinked` / `reloaded`
  reports after `DoFileSave` (always true before), `get_active_document` `document_modified`.
  `DocumentModified` moved up next to `FindOpenDocument` (its first caller).
- Regression: disk tools (`get_harness_data` on every `.PrjHar` / `.WirDoc` / `.LdrDoc`,
  `check_harness_wiring` on every `.WirDoc`, `get_harness_drawing_data` on every `.HarDwf`,
  `get_multiboard_data`; 49 calls) byte-identical between pre-merge `7ec4b71` and the merge.
  Live with the merged bundle: `get_server_status`, `get_project_info`, `get_erc_violations` /
  `get_project_components` (focused and `.PrjHar` path), `get_screenshot` (WirDoc, LdrDoc,
  mbs, dwf), `add_harness_wiring` (labels, wire_updates, remove_objects; `saved: true`,
  UniqueIDs kept) and `sync_harness_library` on a renamed scratch copy of a wiring diagram,
  `edit_harness_drawing` / `edit_multiboard_schematic` dry runs. Not run live:
  `import_harness_changes`, `edit_harness_layout` writes, `copy_objects`, the new PCB tools.

### Session 22 (2026-11-06): Multi-board (`.PrjMbd`) subproject visibility and lifecycle (uncommitted)
In Altium's Projects panel, child subprojects (`.PrjHar`, `.PrjPcb`) of an open multi-board project
(`.PrjMbd`) live nested under the `.PrjMbd` (never at the top level), and `Project.DM_LogicalDocuments`
on the `.PrjMbd` lists them with `DM_DocumentKind = 'HarnessDesign'` or `'PcbProject'`.
- **Child subproject visibility in `get_project_info` & `get_active_document` (`other_utils.pas`, `main.py`):**
  Previously `GetProjectInfo` called `Client.GetDocumentByPath` on every `DM_LogicalDocuments` entry
  of a `.PrjMbd`, reporting every child `.PrjHar`/`.PrjPcb` as `"state": "closed"`. `GetProjectInfo` now
  detects child project entries (`IsChildProjectEntry`), looks up each child `IProject` in
  `GetWorkspace.DM_Projects` (`FindOpenProjectByPath`), reports its state (`open` / `modified` / `closed`),
  rolls up `modified_document_count` and `schematic_sheet_count` across child subprojects, includes a
  `subprojects` array (`[{project_path, kind, state, modified_document_count, documents}]`) when the
  focused project is a `.PrjMbd`, and includes `parent_project_path` (from `ParentMultiboardProject`)
  when a child subproject is focused (also added to `GetActiveDocument`).
- **Auto-loading missing child subprojects (`EnsureMultiboardSubprojectsOpen`):**
  Project and document lookups (`FindProjectOfDocument`, `ProjectPathOfDocument`, `UnsavedProjectDocuments`,
  `FocusedDesignProject`, `FocusBoardForCommand`, `EnsureDocumentFocused`, `GetOpenOutputJob`,
  `GetActiveDocument`) ensure every existing child `.PrjHar`/`.PrjPcb` listed by an open `.PrjMbd` is
  loaded into `GetWorkspace.DM_Projects`. `FocusBoardForCommand` also searches child `.PrjPcb` subprojects
  of a focused `.PrjMbd` in its first pass.
- **Preserving `.PrjMbd` hierarchy on document and project reloads (`schematic_utils.pas`):**
  Altium's `WorkspaceManager:CloseObject` (`ObjectKind=Project`) on a child subproject of an open `.PrjMbd`
  closes the entire parent `.PrjMbd` and all of its child subprojects; reopening only the child `.PrjHar`
  stranded it at the top level and left the `.PrjMbd` and sibling subprojects closed. `RELOADPROJECT` now
  checks `UnsavedProjectDocuments` across the parent `.PrjMbd` and all its child subprojects before closing,
  and reopens the parent `.PrjMbd` afterwards so all child subprojects remain nested under it. In addition,
  the document-reload steps in `ExecuteAddHarnessWiring` and `ExecuteEditHarnessLayout` previously called
  `RunProcess('WorkspaceManager:CloseObject')` with `FileName=DocPath` and no `ObjectKind`, which in Altium
  closed the focused project (`.PrjMbd`) and reopened the document under `"Free Documents"`; both now use
  `Client.CloseDocument(ServerDoc)` (matching `ExecuteMultiboardDocument`), closing only the document tab.
- **Allowing `edit_harness_layout` to delete or release connection points holding deleted splice/no-connect IDs (`harness_layout.py`):**
  When Altium's `Import Changes` removes a splice or no-connect from a `.LdrDoc`, it deletes the record
  (`RECORD=116`/`119`) so the object is no longer in `layout["splices"]`/`layout["no_connects"]`, but leaves
  the deleted object's `UniqueID` in the connection point's `ConnectionPointAssignedObjects` stream
  (`cp["objects"]`). `build_layout_spec` now filters `cp["objects"]` to live objects (`[o for o in cps[ref].get("objects", []) if o in held]`)
  before checking whether `delete` is blocked, and allows `release` to unassign a stale `UniqueID` directly.
- **Preventing `"Free Documents"` from clobbering focused project tracking (`Altium_API.pas`, `other_utils.pas`):**
  When all editor tabs are closed in Altium, `GetWorkspace.DM_FocusedProject` can report `"Free Documents"`,
  which `IsScriptProject` previously treated as a design project and wrote to `last_project.txt`. Added
  `IsNonDesignProject` and `FocusedDesignProject` so `EnsureDesignProjectFocused`, `GetProjectInfo`,
  `GetERCViolations`, `GetProjectComponents`, and `GetActiveDocument` resolve the active or remembered
  design project reliably even when all document tabs are closed.
- **`import_harness_changes` on `.PrjMbd` (`main.py`):** `_harness_import_targets` and `import_harness_changes`
  also accept a `.PrjMbd` path, expanding to the layouts and Draftsman drawings of its child `.PrjHar`
  subprojects.

### Session 21 (2026-11-05): `add_harness_wiring(remove_objects=...)` (uncommitted)
Wiring could be moved and renamed but not deleted (a splice that became unnecessary had to be
deleted in the GUI). `remove_objects` deletes harness wires, splices and no-connects by
designator / name, any of them by `unique_id` (a connector's is refused, `not_found`), and
sheet texts by location (mils) + exact text (`FindLabelAt`). Spec record
`REMOVE|WIRE|SPLICE|NOCONNECT|UID|<key>` / `REMOVE|TEXT|x|y|<text>`, written after the
`DESIGNATOR` records and before copies and wires (which may reuse the designators); the
result counts `removed`. New `FindHarnessNoConnect` (schematic_utils.pas). Unit tests 402
passed (2 new: record order / encoding, invalid entries never reach the bridge). Live on a
renamed scratch copy of a real sheet with `call_tool.py`: a wire, a splice (its associated part
goes with it) and a no-connect removed, a missing designator and a connector UniqueID listed in
`not_found`, a text removed by location + text and one with the wrong text refused;
`wirdoc_diff` showed only the intended records gone, no wire UniqueID changed. Then used on a
real sheet together with `reroutes` and `wire_updates` (`Comment`); the layout import
afterwards dropped the removed wires and kept every other wire routed. The running MCP server
needs a restart to expose the argument.

### Session 20 (2026-11-05): connection tables for new connectors (uncommitted)
`edit_harness_drawing` `copy_item` takes `component` for a connection table (its `<Component>`;
Draftsman stores no rows and fills them from the layout on update), and the review reports each
connection table's `component`. Used after connectors were added to a layout by an import: copy
an existing table per new connector, then `import_harness_changes` on the drawing. Unit tests
400 passed. Live-tested on a real drawing (the tables filled with the right height).

### Session 19 (2026-11-04): the six bugs of the session 17 regression
All six of §8 item 8 fixed (details there), each reproduced and verified live on scratch
projects, unit tests 392 -> 399 passed: same-sheet `copy_objects` (cavity / associated parts
replicated per copy), covering offsets on new coverings, twisted-wire routing in the layout
parser, `import_harness_changes` (bridge save verified; pin repair only for wired pins),
no-connect wire ends in `check_harness_wiring`, sheet texts under `texts`. Also: the sandbox
helper `OpenSchDoc` opens a `.WirDoc` / `.LdrDoc` as a harness document (as `SCH` it loaded
an empty plain schematic). The Rt_Schematic interfaces were listed by .NET reflection on
`Altium.Edp.Interfaces.dll` (`[Reflection.Assembly]::LoadFrom` with an `AssemblyResolve`
handler to the System folder), no decompiler needed: `ISch_HarnessCavityPartsOwner` has
`GetItem` / `GetFirst` / `SetItem`, `ISch_HarnessAssociatedPartsOwner` `GetAssociatedPart`.

### Session 17 (2026-11-03): upstream v0.6.1 merged (uncommitted merge)
Asked: merge upstream release v0.6.1 (synced to `origin/main`, 119 commits since our 0.5.1
merge base `9ad05d3`) into `feature/harness-support`, keep every harness / multi-board
feature working, regression-test all our tools.
- **What upstream brought**: the bridge runs the units merged into ONE script file
  (`script_bundle.py`, `RunScriptFile`; running the script project leaked ~100 window
  handles per call), a cross-server exchange lock (`exchange_lock.py`), progress-aware
  timeouts and `MUTATING_COMMANDS`, `_lift_failed_result` (a command's own
  `success: false` becomes the failure), `ensure_paths` (no file dialog before the client's
  initialize), `sandbox.altium_hung` / `ALTIUM_HUNG_ERROR`, sandbox lint (refuses known
  crash calls, e.g. freeing `List1`), Altium resource guard (`altium_limit_problem`),
  rotating log, `_tool(read_only=...)` decorator (tool annotations, `structured_output=False`),
  screenshots that bring Altium to the front for ~1 s and hand the foreground back, PCB
  tools (`run_drc`, `create_pcb_rule`, `place_vias`, `place_polygon_pour`, `place_cutout`,
  `check_routing`, `route_track`, silkscreen and label-block tools), `edit_schematic`,
  `check_schematic`, `get_project_components` filters / pages, `get_outjob_settings` sections.
- **Resolution decisions**:
  - mcp stays on **2.x** (`MCPServer`; upstream pins 1.30, `<2`): `pyproject`, lock and
    `requirements.txt` are ours (unchanged, so the server venv key is unchanged); upstream's
    `_tool()` works on mcp 2.2 (`annotations`, `structured_output`, `instructions` exist).
    Every tool is registered with `_tool()`; our read-only ones (`get_harness_data`,
    `check_harness_wiring`, `get_multiboard_data`, `get_harness_drawing_data`,
    `get_sheet_style`) with `read_only=True`.
  - `AltiumBridge.exclusive()` (our multi-run hold used by `add_harness_wiring`,
    `edit_harness_layout`) is rebuilt on upstream's pieces: asyncio lock, `ensure_paths`,
    `ExchangeLock(BRIDGE_LOCK_FILE)` (path re-read at each hold, tests patch it) with
    `LOCK_TIMEOUT`, `altium_hung`. It raises `BridgeUnavailable` (a `TimeoutError`, so the
    old callers' `except TimeoutError` still report it); `execute_command` = exclusive +
    `_execute_command_locked(..., timeout)` + `_lift_failed_result`.
  - `get_screenshot`: upstream's function plus our `document_path`, `mbs` / `dwf` kinds
    and harness kinds (`sch` accepts wiring diagrams and layout drawings, `pcb` a PcbLib),
    `.PrjHar` / `.PrjMbd` window titles; upstream's strict focus check kept (our 2026-10-16
    "capture whatever is focused" fallback dropped); PrintWindow dropped for upstream's
    bring-to-front + BitBlt. Pascal: `take_view_screenshot` left the focus skip-list;
    `ExecuteCommand` skips `EnsureDocumentFocused` only when the request names a
    `document_path` or the view is `mbs` / `dwf` (`OwnFocus`), so a plain PCB screenshot
    focuses the board again.
  - `get_project_components`: upstream's filters / paging, plus our harness fallback (its
    `parameters` are a dict: names filtered before `project_components.select`).
  - Bundle compatibility: our `schematic_utils.pas` redeclared `const REPLACEALL` (also in
    `Altium_API.pas`); harmless across project units, a redeclaration in one file: removed.
    Routine names are unique across units and the call graph has no cycle (the bundler
    checks both); every unit is still CRLF.
  - `tkinter` import guarded (upstream imports it at module top; the uv 3.10 test Python
    has no Tk): without Tk, `verify_paths` reports instead of asking.
  - `MUTATING_COMMANDS` += `add_harness_wiring`, `edit_harness_layout`,
    `convert_netlabels_to_text`. Manifest: was stale (listed the removed
    `reroute_harness_wiring`, lacked 7 of our tools); now equal to the registered tools.
- **Unit tests**: 369 passed, 7 skipped, 13 failed = exactly the 13 pre-existing failures
  (compared test by test with a worktree of the pre-merge HEAD placed beside `altium-mcp/`,
  where the sample paths resolve). Two tests updated for upstream behaviour
  (`get_project_components` pages at ~60 kB: walk `next_offset`; the bridge passes a timeout
  argument). New `tests/test_bridge_exclusive.py` (6): lock held by another server, hung
  Altium, missing Altium, failure inside a result, `add_harness_wiring` on a busy bridge.
- **Live regression** (renamed scratch copies of a two-pin pigtail harness project as
  `MCP_Test_Reg` / `MCP_Test_Reg2` and of a multi-board schematic as `MCP_Test_Mbs`, merged
  code called directly with the server venv): the merged 746 kB bundle compiles and runs;
  `get_server_status`, `get_project_info`, `run_altium_script` (incl. lint refusal and
  clean recovery from a script error), `get_screenshot` (`sch` WirDoc / LdrDoc, `dwf`,
  `mbs`; reported kinds right), `add_harness_wiring` (copy, wires, no-connects, text,
  twist + relink, wire_updates; then reroute, splice, wire break, designator_updates by
  UniqueID, label_updates, component_updates, associated_parts), `sync_harness_library`,
  `sync_harness_wires`, `get_sheet_style`, `convert_netlabels_to_text`,
  `import_harness_changes` (layout + drawing), `edit_harness_layout` (connector move, CPs
  holding no-connects, bundles with lengths, covering, label, fixed wire length, text,
  physical view with project reload + render + pin repair), `edit_harness_drawing` (closed
  and open document), `edit_multiboard_schematic` (closed and open), all readers, every
  harness fallback of the generic tools and the PCB-only error explanation. Each write
  checked on disk (`wirdoc_diff.py`, parsers): UniqueIDs kept, no duplicate parameters.
  Real documents untouched (mtimes). Findings that are NOT from the merge (each reproduced
  with the pre-merge code): §8 item 8.

### Session 16 (2026-10-29/30): `import_harness_changes` (`1a93e86`)
Asked: run Altium's "Import Changes From ..." for layout and Draftsman drawings (three
layouts had been imported before their wires were synced: no wire part in the layout, so none
in the drawings' BOM / wiring list).
- **Altium's commands** (decompiled `Altium.Har.LayoutDrawing` / `Altium.Har.Core`, Draftsman
  `.rcs`): layout `Sch:ImportChangesFromWiringDiagram` (`HarnessLayoutDrawingServerDocument.
  ImportChangesFromWiringDiagram` -> `HarnessChangesWatcher.SynchroniseWiringDiagramToLayoutDrawing`
  -> `WiringLayoutSynchronizer`, applied directly, no ECO dialog; updates wires in place, same
  UniqueIDs); Draftsman `PcbDrawing:UpdateBoard` ("Import Changes From <layout>", self-closing
  progress form; stored component projections survive, tables grow down from their top edge).
- **Tool** `import_harness_changes(document_path)`: `.LdrDoc`, `.HarDwf` or `.PrjHar` (layouts
  then drawings). Bridge command `import_harness_changes` = read-only check (kind, open project,
  no unsaved document in the project, was_open); then three standalone scripts through
  `run_altium_script` (`_OPEN_SCRIPT` / `_IMPORT_SCRIPT` / `_SAVE_SCRIPT` on `_FOCUS_PRELUDE`:
  open a closed document with `DM_OpenAndFocusDocument`, show an open one, check document and
  project focus). A layout is then compared with the saved wiring diagrams
  (`_layout_sync_gaps`: missing wires, other part) and imported again after a longer wait while
  they differ (`HARNESS_IMPORT_WAITS`); pin repair via `edit_harness_layout` when a connector
  has unassigned pins; documents that were not open are closed again. Report:
  `_layout_import_report` / `_drawing_import_report`.
- **Findings** (also in the dev skill, §5): a save from a bridge run wrote the layout without
  the in-memory import (cause not found; typed `IServerDocument`, focus on the doc did not
  help); sandbox `if Obj.Modified then` on the IDispatch scratch variables always reads False
  (use `BoolToStr`); `DM_OpenAndFocusDocument` on an open document reloads it after the run.
- Verified on 15 renamed scratch copies of a two-pin pigtail harness project, then on three
  real harness projects: all 7 wires got their wire part, layout connectors / CPs / bundles /
  routes unchanged against HEAD, drawings carry the wire data, projections kept. 17 unit tests (`test_harness_import.py`); suite 192 passed, 13 pre-existing
  failures. After the user's MCP restart (2026-10-30) the tool ran through the MCP on a
  four-sheet harness project: three wires got their wire part, geometry unchanged, drawing
  updated.
- Docs: README tool list (also `edit_harness_layout`, `get_multiboard_data`,
  `edit_multiboard_schematic`, missing until now), dev skill §5.

### Session 15 (2026-10-29): Draftsman harness drawings
Asked: can the MCP review / modify `.HarDwf`, clean up a harness drawing, and fix its
harness component view, which showed nothing (wanted: connector front / back pin views).
- **Format** (`references/wirdoc-format.md`, "Draftsman drawings"): LZ4Stream-framed
  DataContract XML; pure-Python LZ4 block codec in `server/harness_drawing.py` (no new
  dependency; ~1.5 s to write a 19 MB document, output ~ Altium's size). Geometry 1/96 in,
  bottom-left origin, y up.
- **Why component views were empty** (decompiled `Altium.Designer.PcbDrawing.dll`, Draftsman
  extension; `Altium.Sch.Core` `ComponentServiceProvider`; `Altium.Edp.Classes`
  `ComponentServiceByLibraryId`): Draftsman finds the connector's PCB library through the DbLib
  with an empty table name and needs the footprint's 3D body exported to BREP; it computes a
  projection only when none is stored and keeps the old lines on failure. All eight drawings
  tested held an empty P1/J1 Top entry, so no update could ever fill them. The failing step of
  the native lookup was not isolated (live call of `GetLocalComponentPCBLibraryPath` from
  DelphiScript not tried on an open harness project); removing the stale entry lets Draftsman
  retry.
- **Fix**: `set_component_projection` stores lines computed outside Altium (build123d
  `project_to_viewport` of the STEP extracted with altium-society `extract_step_model`, in
  Draftsman's frame); Draftsman keeps them. Calibrated live on renamed scratch copies
  (`dwftest\MCP_Test_Dwf*.HarDwf`, opened as free documents with a non-existent source path):
  lines stored y-up rendered upside down, so the tool stores -y; a view moved to (100, 100) mm
  sat 100 mm from the sheet's bottom-left corner.
- **Tools**: `get_harness_drawing_data` (pages, templates, items, component views, projections,
  issues), `edit_harness_drawing` (ops `set_component_view`, `set_view_title`,
  `set_component_projection`, `remove_component_projection`, `copy_item`, `move_item`,
  `set_text`, `delete_item`, `set_template`; closes / writes / reopens like
  `edit_multiboard_schematic`, backup in `C:\Users\Public\altium_mcp\backups`).
  `get_screenshot(view_type="dwf")`. Bridge: `SchDocumentKind` maps `.HarDwf` ->
  `HarnessDrawing`; `multiboard_document` opens with `SchDocumentKind` (was `SdDoc` only) and
  serves both editors. Live-tested status -> close -> write -> reopen on an open scratch drawing.
- Applied to a real harness drawing. Tests
  `tests/test_harness_drawing.py` (14); suite 172 passed, same 13 pre-existing failures.
- Second part (after an IDE restart, tools tested through the MCP): `add_callout` (custom-text
  callout snapped to a projection point; page point = view Location + (point - bound min) x
  scale, matched the user's GUI callout exactly; `Leader` = text offset from the anchor; Draftsman
  re-places snapped callouts when the view moves / rescales), `copy_table_format` (`Columns` of
  connection tables / wiring lists, `ShowedColumns` of BOMs; also from another drawing),
  callout text / target in the review. Verified live on page-only scratch copies
  (`dwftest\MCP_Prev_*.HarDwf`, `PcbDrawing:FitSheet` / `Zoom Action=Out`): the JAE MX84 rear view
  (staggered rows) showed Draftsman draws projections unmirrored. Draftsman stores a table's new
  size only when it saves, so the review reads old table sizes until then. Tests 16.
- Third part (rollout to eight drawings + a template project): fixed `copy_table_format`
  editing several tables at stale offsets (it worked on the first drawing only because all column
  blocks had the same length; now from the end of the document; regression test); `add_callout`
  adds Draftsman's default arrow style (`ArrowStyles/ArrowStyleData Id 1`) when the drawing has
  none - callouts referencing a missing arrow style are not drawn (found on a pigtail drawing);
  `set_view_scale` (any view, e.g. a layout at 0.75); `.HarDot` accepted by both drawing tools
  and mapped to `HarnessDrawing` in `SchDocumentKind`. Tests 17; suite 175 passed, same 13
  pre-existing failures. Which model side is a connector's rear (wire side) differs per
  library model: find it per part on asymmetric features.

### Session 14 (2026-10-28): layout text justification, CP names, unnamed objects (`1fa3dfe`)
Found while tidying the layout of a high-voltage harness with ring lugs:
- **`show_name` on a connection point now hides / shows its name.** Altium draws the name by
  its Designator text's `IsHidden`; `ShowName` is only read when it imports an old drawing
  (decompiled `SchHarnessLayoutConnectionPoint.HandleAfterImportEvent`). `CPOINT` sets both;
  `parse_ldrdoc` reports `show_name` from the text (it reported `ShowName`, so a shown name
  read as hidden).
- **Texts keep a justification, and mirroring flips it** (`SchLabel.Mirror` ->
  `MirrorJustification`): a bundle length placed while a mirrored lug sat on its connection point
  became bottom-right, so `[x, y]` named its right end and the text overlapped its neighbour.
  A placed text is now set bottom-left (what the docs promised) unless `texts` gives
  `"justification"` (9 names, `TEXT_JUSTIFICATIONS`); `TEXT` record field 6, Pascal
  `PlaceChildText(..., Just)`. `get_harness_data` reports each text's `justification`.
  `IsMirrored` alone does not flip the glyphs and is left as it is.
- Verified on a renamed scratch copy (`MCP_Test_HV`) with `call_tool.py`: raw records
  and `parse_ldrdoc` read back as intended (CP_X1 shown, CP1 hidden, B14 length J 2 -> 0, B15
  kept bottom-right on request, B13 name centred), no wire unrouted, real files untouched. Not
  re-checked by screenshot then (the user was working in Altium); after the IDE restart the
  MCP daemon reported `justification` / `show_name` from the new code and a screenshot showed
  B14's length starting at its anchor, B15's ending there, CP_X1 named and CP1 not.
- **Unnamed objects sharing a designator ('B?', 'CP?') are told apart by UniqueID.**
  `edit_harness_layout` keyed connection point positions and the bundles it checks after the
  call by designator, so of 22 bundles all named `B?` it checked one arbitrary bundle against
  another's ends (false `problems`, `success: false` on that layout), and naming a 'CP?'
  by unique_id in `from` / `to` or moving one could use another 'CP?''s position. Now
  `cp_pos` and `expect["bundles"]` are keyed by UniqueID (new objects: `DES:<designator>`),
  `check_layout` compares bundle ends by UniqueID and labels shared names `B? (<uid>)`, and an
  item, `from` / `to`, covering bundle or delete naming a shared designator is an error
  ("give the one meant by its unique_id"); with `unique_id` given too the uid is used.
  Re-ran the HV lug swap on the scratch copy (`hvt\MCP_Test_HV.pre.LdrDoc` = the layout
  before, `hvt\t2.json`): `success: true`, 12 bundles checked one by one, no problems, no
  unrouted wire (the same call had reported a false problem). Test
  `test_unnamed_objects_sharing_a_designator`; `expect` assertions now by UniqueID.
- Tests `test_justification`, `TestParseTexts`, `test_unnamed_objects_sharing_a_designator`;
  suite 158 passed, same 13 pre-existing failures.

### Session 13 (2026-10-27/28): copy objects between wiring diagrams (`a29063e`)
- **`add_harness_wiring(copy_objects=[...])`**: copies onto the target every object the source
  sheet owns whose bounding box lies inside `region` (mils), moved by `offset`, with
  `designators` renames (connectors, wires, splices) and `replace_text` (texts, notes, text
  frames). Harness wiring (82, 83, 94, 92, 93, 98, 106) is left out unless `include_wiring`.
  Spec: `COPYDES` / `COPYTEXT` records before their `COPYFROM` (Pascal `CopyHarnessObjects`,
  `RenewUniqueIds`, `NewSchUniqueId` in `schematic_utils.pas`); emitted before connector moves
  and wires, so a call can copy lugs and wire them. Result: `"copied"`; an empty region or
  unopenable source goes to `not_found` (`copy_region:` / `copy_source:`).
- Why: Altium harness connectors cannot be placed from a desktop DbLib by script; copying a
  placed one (Replicate) is how a sheet is replicated (one sheet of lugs onto its twin, 23
  objects).
- Verified on renamed scratch copies in a scratch project, then on the real sheet: record counts
  per type exact, 0 UniqueIds shared with the source (377 new), wires drawn in the same call
  attached to the copied pins, `check_harness_wiring` identical to the source sheet. Unit tests
  `test_add_harness_wiring_copy_objects{,_malformed}`; suite 155 passed, same 13 pre-existing
  failures.
- Limits: the source must be a wiring diagram of an open harness project (a lone `.WirDoc`
  opens empty, §6); only sheet-owned objects whose whole bounding box is inside `region` are
  taken; copied wires (`include_wiring`) keep their Comment (net) and parameters, so rename and
  re-net them with `wire_updates`; layout drawings are not touched (update the `.LdrDoc` from the
  wiring diagram in Altium afterwards).
- Docs (2026-10-28): AGENTS / skill `altium-harness-engineering` (Step 3, troubleshooting),
  dev skill (§2 scratch project for a `.WirDoc`, §5 `Replicate`), `references/wirdoc-format.md`
  (ObjectIds: text label is 22, not 4), `dev/SHEET_DUPLICATION.md` (harness sheets).

### Session 12 (2026-10-27): multi-part connectors, wire kinds, wire break direction (`e2e1203`)
- **Multi-part connectors fixed** (§8 item 1 of session 9): `PinOnPart` (pin `OwnerPartId` 0 or the
  object's `CurrentPartID`), `FindComponentWithPin` (CAVITYPART uses the part showing the pin) and
  `SiblingParts` (same designator + `LibReference`, other part id): `designator_updates` on one
  part renames every part (`part_only` for one), `component_updates` reach every part.
  `get_harness_data` reports `current_part_id` / `part_count` per part object, lists only its
  visible pins and reports `hidden_pin_cavity_parts`. New `clear_hidden_cavity_parts` (record
  `CLEARHIDDEN`); `sync_harness_library` uses it automatically and reports
  `hidden_pin_cavity_parts_removed`. The old workaround on a two-part fuse holder left 64
  stray terminals (4 per pin) on part A's hidden pins 11-20; sync removed them.
- **Wire component kind**: `component_kind` on `wires` / `wire_updates` (record `WIREKIND`,
  `SetState_ComponentKind`; the `ComponentKind` property does not exist in DelphiScript);
  `standard_no_bom` draws a connection that is not a BOM wire (bus bar links). Parser:
  wire `component_kind`.
- **Parameter visibility**: `hide_parameters` / `show_parameters` on wires (record `WIREPARAMVIS`).
  Parser: wire `shown_parameters` (visible parameters besides designator / comment).
- **Wire break direction**: `wire_breaks` take `direction` (`out` = style 1 `>>` away from the
  wire end, `in` = style 0 `<<` towards it, verified on screenshots) with the orientation derived
  from the wire ending there (0 wire runs left, 2 right, 1 down, 3 up), or explicit `style` /
  `orientation`; an existing break is updated in place. Parser: break `style` / `orientation`.
- **Altium's built-in wire parameters** (Color, Gauge, Min. Bending Radius, Thickness, Include
  Cut: what a GUI-placed wire gets, `RegisterDefaultParameters`) are now marked name-read-only
  (`ReadOnlyState = 1`) when written, like Altium does, so script and GUI wires match.
- **Compiler sees parameter changes only after a reload**: after a sync, ERC reported
  "Mismatched parameters in connected wire segments" on wire-break pairs whose saved parameters
  were identical; `relink=True` (reload) cleared it. `RELINK` now always reloads (also sheets
  without twists / breaks) and `sync_harness_library` passes `relink=True`.
- Tests: 3 new (`test_parse_multipart_connector`, `..._kinds_visibility_breaks`,
  `..._rejects_unknown_kind_and_style`); 153 passed, same 13 old failures. Verified live on
  scratch copies of a sheet with that fuse holder (`MCP_Test_Multi`, `MCP_Test_TopRun`), then
  applied to the four sheets of a real harness.

### Session 11 (2026-10-27): harness entry components (`aedbea7`)
- `edit_multiboard_schematic` gains `assign_entry_parts` and the tool-level shortcut
  `assign_harness_parts`, which expands to one `assign_entry_parts` per connection from the
  review's `harness_review` match. `assign_entry_parts` writes what Altium writes when a
  harness entry carrying a component mates a device entry (decompiled
  `EntriesConnectionEditor.MateEntries`, `PhysicalConnectionEditor.MatePinsByCreatingConnection`):
  - a component of the connection, its pins mapped to the entry in `entryPinMap`;
  - one `__logicalPinToPinConnection` per pin in the `entriesConnections` link, with entry1's
    pin as `pin1`;
  - each harness pin's `ExternalNetName` taken from the device pin.

  Unlike Altium, which pairs pins in sorted order, it pairs by pin number. The entry and the
  component are renamed after the connector designator.
- Review: an entry's component designator settles its connector (no `entry_map` needed).
  New issues: `harness_entry_without_part` (info) and `entry_part_mismatch` (error).
  `harness_review` rows gain `connector_part`.
- Verified on scratch copy `mbs_test\MCP_Test_Assign.MbsDoc`: Altium loads it, and an Altium
  save keeps the 20 components, 228 pin pairs and net names. Then applied to a real system
  schematic: 0 errors, 82 nets.
- Also found by decompiling: Cable and Direct connections can start only on a module entry
  that has no connection yet (`ModuleEntryDragDropBehavior.CanEnter`). Direct lines never
  branch, and a branch only joins a line of the same type (`CanConnectToHost`).

### Session 10 (2026-10-26): multi-board schematic, upstream merge repair (`81280f9`, `0bdbf41`, `8681502`)
- New read-only `get_multiboard_data` (`multiboard.py`, tests `tests/test_multiboard.py`): parses
  a `.MbsDoc` (ZIP of JSON: `logical.json` + `Pages/*.json`, member names stored with `\`),
  matches harness connections to the `.PrjHar` children of the `.PrjMbd` by connector part
  numbers (DbLib `Mating Part`, either way), assigns entries to harness connectors (`entry_map`
  for identical ones) and traces nets through wired pins only (no-connect pins keep callout
  text as net name) and inline connector pin pairs. Each harness connection is one instance,
  so a harness project used twice (one per module) is traced twice.
- Format and editor behaviour from decompiled `Altium.Designer.SystemDesign.dll`
  (`LogicalObjects.Serialization.V1`, `CommandBuilder.CreateInlineConnection`,
  `ModuleEntryCreator.PlaceEntryOnConnection`): inline connectors only come from placing an
  entry on a harness line (split); no join of two harnesses exists.
- Write support: `edit_multiboard_schematic` (`multiboard_edit.py`, tests
  `tests/test_multiboard_edit.py`) edits the saved JSON: `swap_entry_parts`, `join_harnesses`
  (inline pair + new branch, splits the target line), `set_title`. New bridge command
  `multiboard_document` (status / close / open, kind `SdDoc`) so the file is only written while
  Altium does not hold it (refused with unsaved edits); backup in
  `C:\Users\Public\altium_mcp\backups`. `get_screenshot(view_type="mbs")` captures a `.MbsDoc`;
  `get_multiboard_data(include_geometry=True)` lists entry points, junctions and segments.
- Format facts used: ids are max + 1 per space on load (logical / drawing); lines run between
  connect positions (entry position + direction x gridSize); Python `ZipInfo()` turns `\` into
  `/` in member names on Windows (set `.filename` afterwards). Verified live on scratch copies:
  Altium loads the result, and an Altium re-save keeps every added object (it only renumbers
  system parameters and styles). Then applied to a real system schematic (an entry part
  swap, one harness joined to another through an inline 6-way pair): 0 errors, all 82 traced
  nets closed.
- **Upstream 0.5.1 merged** (`6a76414`, repaired in `0bdbf41`): our Ctrl+F3 recovery,
  `_blocking_altium_dialogs` and `test_script_recovery.py` are gone; script recovery is upstream's
  (`server/sandbox.py` for sandbox runs, the `mcp_script_stuck.txt` marker + `EditScript:Stop`
  for bridge timeouts; see the dev skill §5). `requirements.txt` re-exported from `uv.lock`
  (olefile was missing).
- Layout: a connection point may hold a no-connect (`8681502`; a pigtail's free wire ends,
  no-connects TERM1/TERM2, sit in CP1/CP3).

### Session 9 (2026-10-22): limitations found while wiring a real harness (no code change)
Three tool limitations, details in §6 "Multi-part connectors", "Cavity parts and ERC",
"Checker and duplicate designators"; fixes in §8.

### Session 8 (2026-10-22): router replaced by a checker
- Twists and shields are found by designator (`FindHarnessByChildDesignator`), so resending one
  with its designator moves / resizes it. Verified on scratch `twist\MCP_Test_Twist.WirDoc`.
- `reroute_harness_wiring` and `harness_router.py` removed (user decision): on every real sheet its
  dry run was worse than the routing in place (16 / 41 wire stretches drawn on top of each other on
  two sense sheets, 6 crossings vs 1 and 7 segments through connectors on a comm sheet).
  New read-only `check_harness_wiring` (`harness_check.py`, also home of `label_positions`);
  parser reports visible wire label positions (`designator_pos` / `comment_pos`). Routing is done
  by the agent, following the drawing style of the project it works on.
  Tests: 11 new in `test_harness_check.py`; 106 passed, same 15 old failures.
- Twist style (default): rectangle 100 mils beyond each wire so the hook tips land on
  the wires, 500 mils along (vertical pair `rotation: 1`). `check_harness_wiring` checks the style
  and twists on labels.

### Session 7 (2026-10-22): text placement
- `edit_harness_layout` takes `texts` on connectors, connection points, bundles, coverings and
  layout labels: {name: [x, y] or {x, y, hidden}} (mils, bottom-left of the text; names as
  Altium's script names them: Designator, Comment, Length, any parameter, any case). New
  `TEXT|owner ref|name|x|y|hidden` record (`PlaceChildText` in `schematic_utils.pas`: children
  of ObjectId 25 + `eParameter` matched by `Name`), emitted after all other records; result
  count `texts_placed`. `parse_ldrdoc` / `get_harness_data` report each object's `texts`
  (a bundle's `LengthParameter` on disk is reported as `Length`). 2 new tests (104 passed, same
  15 old failures). Verified on the scratch copy `txt\MCP_Test_Txt` (positions survive save +
  close/reopen), then on a real drawing.
- `get_screenshot` once returned the same stale frame three times (title changed, pixels not);
  it recovered by itself. A view-only sandbox `RunProcess('Sch:Zoom')` with `Action=Document`
  shows more of the sheet for a screenshot.

### Session 6 (2026-10-22): wires routed in Altium, render crash fixed (committed `50148ce`)
- **User report: bundles showed no wires in Altium.** Cause: the connection point stream names,
  per connector held, the UniqueIDs of its pins, and Altium maps wire ends to connection points
  only through those (`HarnessBundlesContentCollector`). Altium's own import and every update
  from the library leave ids of pins that no longer exist -> no wire routed, bundles empty, wire
  lengths 0. Our parser had routed by connector, so it hid it.
- Fix: Pascal `ConnectorPinIds` + `SyncConnectionPointPins(Doc, Release)` (drop stale ids; an
  entry left empty gets all the connector's pins unless another CP holds some); runs in every
  `edit_harness_layout` call (`connection_point_pins_synced`); a call with only
  `document_path` runs when pins are unassigned. `read_connection_point_streams` returns
  `pins`; `parse_ldrdoc` routes by pin (`pin_holder`) and reports connectors'
  `unassigned_pins`; `check_layout` flags wired pins held by no CP.
- Verified in Altium: `Doc.GetBundleContent(B).GetSubLinesContentCount` per bundle = parser
  (4/22/37/10/8/9/9/12), and all 40 wires' `GetState_TotalLength` = parser `length` (incl. manual
  bundle length and fixed wire length).
- **Fabrication drawing:** Draftsman's wiring list (decompiled `Altium.Designer.PcbDrawing.dll`,
  Draftsman extension folder under ProgramData) shows the BOM "Length" parameter, which Altium
  builds from the routed total (`HarnessComponentBridgeToLine`) and which ignores a "Length"
  parameter on the wire.
- **Render crash (the .NET error):** mapped the dialog address (`Altium.Sch.DataModel.dll` + 0x28B842)
  through the ReadyToRun runtime-function table (scratch `r2rmap.py`, `pefile` + `dnfile`) to
  `SchHarnessComponent.GetState_OwnBoundingRectangle`: a main view that is shown but has no
  picture yet. Once pins were held (wires routed) Altium asks for it; a file saved so even
  crashes on opening. Fix: a new / unrendered view is created and kept **hidden** until it is
  rendered; the render is split into separate bridge runs (edits + save -> `RELOADPROJECT` ->
  `RENDER|uid` (refresh + show) -> a run with no records (pin repair)), orchestrated in
  `main.edit_harness_layout`; the connector to render holds no pins until the last run.
  Verified live: P2 -> physical in one call, no dialog, project reload from disk clean.
- `_blocking_altium_dialogs` worked live twice (reported the .NET "Error" instead of hanging).
- Tests: 102 passed, 7 skipped, same 15 pre-existing failures (new: pin check, repair-only
  call, nothing-to-change, 4-run render).
- Scratch: `ldr\s6_crash_on_open.LdrDoc.bak` (the file that crashed on opening),
  `ldr\s7_after_render.LdrDoc.bak` (good, current), `r2rmap.py <dll> <rva hex>`, `dwf\`
  (decompiled Draftsman), probes `pins1`, `route1-3`, `prjclose`, `prjopen`.

### Session 5 (2026-10-21): .NET error fixed, views + wire lengths finished (committed `50148ce`)
- **Cause of the .NET error:** the VIEW record removed image parameters with `RemoveSchObject`.
  The connector caches its main view (`SchDataHarnessComponent.GetMainPhysicalModel`, reset only
  by Altium's own `RemovePhysicalModel` or a load from disk), so the cache pointed at a removed
  parameter. Decompiled GUI code (`SchHarnessPhysicalModelsCollectionViewModel.VisibleModelType`)
  shows Altium's Symbol / Physical switch never removes views: it only sets `IsHidden` on all of
  them. A hidden main view = symbol drawn (`SchDataIteratorFilterCurrentPartPrimitives`).
- **Fix (Pascal VIEW):** symbol = `IsHidden := True` on every image parameter; physical =
  `IsHidden := False` on all, a new parameter only when there is none; the project reload +
  library refresh only for field 4 = `1` (no rendered main view yet) or a new parameter. Object
  references are set to nil before the project closes. Record: `VIEW|uid|physical|symbol|render`.
- Python: `parse_ldrdoc` views get `hidden` (`IsHidden=T`); helpers `_rendered_main_view`,
  `_shows_physical` used by the builder and `check_layout`.
- **Modal-dialog guard (`main.py`):** `_blocking_altium_dialogs()` (Altium's main window is
  disabled while a modal window is up; closable boxes are dismissed first, then the titles of
  what stays are returned) is checked before the bridge writes a request, before a sandbox run
  and in `_recover_script_executor` (no `X2.EXE` launched; `executor_wedged: true` + "ask the
  user" text with the titles). Verified live that it returns [] when Altium is free. (Removed
  with the upstream 0.5.1 merge, session 10.)
- Tests: 10 new (`TestViewsAndWireLengths` 7, recovery 3). Docs: `wirdoc-format.md` (view / wire
  data rows + "Connector views"), dev skill §5 (guard).
- **Verified live on the scratch project** (each read back, no dialog after any call): P1 ->
  symbol (hidden, no reload) and back to physical; then one call J1 -> symbol + P2 -> physical
  (new view: project reload + render) + W1 600 mm + W2 calculated + B1 300 mm manual: `success`,
  `reloaded`, P2 rendered, all 8 bundles connected, 0 unrouted wires.
- Seen, not investigated: the Projects panel lists `Sandbox.PrjScr` several times (one more
  entry after sandbox runs / project reloads).

### Session 4 (2026-10-21): connector views + wire lengths (finished in session 5)
User request: "find a way to change the connector view to physical (we made footprints with 3D
models; default is the symbol view), same for wire length offsets or any missing LdrDoc feature;
reverse-engineer / disassemble Altium DLLs if needed". Findings in §6 "Physical views and wire
lengths":
- `edit_harness_layout(connectors=[{"designator", "view": "physical"|"symbol"}],
  wires=[{"designator", "length_mm": number|None}])`. Builder (`harness_layout.build_layout_spec`):
  `VIEW|connector uid|physical|symbol` (only when the view differs), `WIRELEN|wire data uid|coord`
  (0 = calculated); CONNECTOR records only when x/y/orientation/mirrored given;
  `expect.views` / `expect.wire_lengths` checked by `check_layout`.
- Pascal (`schematic_utils.pas`): helpers `ProjectPathOfDocument`, `UnsavedProjectDocuments`,
  `RefreshFromLibrary` above `ExecuteEditHarnessLayout`; WIRELEN = `SetState_Length` on the wire
  data (ObjectId 90; `FindLayoutObject` includes 90). Physical views added: refuse when a project
  document is unsaved (`physical_view_not_rendered:` in not_found), else close the **project** +
  reopen it + reopen the drawing, `RefreshFromLibrary` each such connector, save (`reloaded`).
  Result adds `views_changed`, `wire_lengths_set`.
- `parse_ldrdoc`: wires get `length_type` (calculated / user / mcad), `fixed_length`,
  `user_length`, `length_offset`, `via_bundles` (manual path constraints) and `length` (total per
  type); connector views get `image` (box of the rendered picture, None = not rendered).
- First live run saved the right result but hit a .NET "Object reference not set" dialog; the
  script hung behind it ~3.5 h until the user dismissed it. Fixed in session 5.

### Session 3 (2026-10-21), committed in `d071658`: `edit_harness_layout`
- **`edit_harness_layout` MCP tool** (`main.py`): connectors (move / orientation deg / mirror; their
  own CP follows with the turned offset, bundles on it follow), connection_points (new / move /
  style / show_name / orientation / rename / `objects` assign / `release`, designator placed),
  bundles (`from`/`to` CP or connector + `via`, or `points`; `length_mm` number or None = auto;
  break symbol, line width, comment; new ones auto-named B<n>), coverings (bundles, part, library,
  thickness, start/end offsets mm), layout_labels, delete, dry_run. Spec builder
  `harness_layout.build_layout_spec` (records + errors + warnings + expected bundle ends), check
  `check_layout` (expected ends, and bundles that LOST a connection), result has `bundles`,
  `problems`, `unrouted_wires`, `newly_unrouted_wires`.
- Pascal `ExecuteEditHarnessLayout` + helpers `ChildDesignatorText`, `FindLayoutObject`
  (uid or `DES:<designator>`), `PlaceChildDesignator`, `SetBundleVertices` at the end of
  `schematic_utils.pas`; `case` entry in `Altium_API.pas`; skip-list entry in `other_utils.pas`.
  Saves, then close + reopen + save when geometry changed (`reloaded`).
- `get_harness_data` on `.LdrDoc` returns `parse_ldrdoc` output (designators / summary_only).
- Tests `server/tests/test_harness_layout.py` (17). Docs: `references/wirdoc-format.md`
  "Layout drawings" section.
- One bug found and fixed on the way (a bundle named only for a property change did not follow
  its moved CP and got disconnected).

### Earlier sessions (committed in `bc7853f` / `249e925` and before, condensed)
- Rework: honest results, parameter upsert, `document_path` required, `dblib.py` +
  `sync_harness_library`, `get_sheet_style`, bridge lock.
- WirDoc features: `add_harness_wiring(cavity_parts, associated_parts, twists, shields, cables,
  wire_breaks, label_updates, relink, designator_updates)`; `get_harness_data` returns all of them.
- Our own script-engine recovery (Ctrl+F3 injection, `_recover_script_executor`) was replaced by
  upstream's recovery in session 10 (see there).
- **Layout drawings open/screenshot**: `other_utils.pas` `SchDocumentKind(path)`
  ('HarnessWiringDiagram' / 'HarnessLayoutDrawing' / 'SCH') + `IsHarnessDocumentKind`; used by
  `EnsureDocumentFocused`, the screenshot path in `Altium_API.pas` and the zoom check.
  `get_screenshot(view_type="sch", document_path=<.LdrDoc>)` works.
- `call_tool.py` saves image results to `%TEMP%\altium_mcp_<tool>_<ns>.png` and prints the path.
- **The 13 long-standing test failures** (tests reading real design files that had since
  changed) were replaced in session 18 by tests on the synthetic fixture project
  (`tests/harness_fixture.py`); no test reads a design file any more.


### 2026-12-14: Altium 26.12.2 review; HANDOVER rewritten

Altium Designer 26.12.2 (build 9, folder AD26, .NET 10) installed beside 26.7.1 (ADAgile).
Release notes 26.8-26.12.2 read; the assemblies of both builds decompiled and diffed
(`references/altium-upgrade.md`, findings there). Regression fixed: the saved `altium_exe_path`
(the old install, still present) would have started a second Altium (D13). Routing mirror now
follows hand-assigned bundles (D14); new reads (covering type / closure, view rotation angle,
snapped labels, cable assignments) and writes (`covering_type`, `closure_type`,
`view_rotation`, D15). Live smoke test on a renamed scratch harness project on 26.12.2: status,
open documents, sandbox, `open_project`, `add_harness_wiring` (diffed), `import_harness_changes`,
`edit_harness_layout` new options (saved file re-read), PCB iterator probe on a new unsaved
board. Screenshots not taken (desktop locked). Unit tests 912 -> 933. Skill scripts added:
`decompile_altium.py`, `altium_api_diff.py`, `record_fields_diff.py`.

#### The HANDOVER.md it replaced (snapshot of 2026-12-02 / 2026-12-09), verbatim

    # Handover: altium-mcp harness support

    Live snapshot of 2026-12-02 (the pump opted in and retested with the user present), after the
    unattended upstream-sync / pump run of 2026-12-01 (the text before
    this rewrite: `git show 9d25349:HANDOVER.md`). Read this, then `AGENTS.md` and the skill
    `.agents/skills/altium-mcp-development/SKILL.md` before touching anything. This file stays
    project-agnostic like the code (no design, workspace, company or user names, no machine
    paths); the designs the tools were developed on are described generically, and their own
    state lives in the workspace that uses the server.

    | Where | What |
    |---|---|
    | [`docs/DECISIONS.md`](docs/DECISIONS.md) | Key decisions and why (several **unreviewed**, taken in the night run); approaches that failed (**don't retry them**) |
    | [`docs/REVIEW_2026-12-01.md`](docs/REVIEW_2026-12-01.md) | The night run for the user: what was done per phase, regression evidence, decisions to review, incidents, what needs the user |
    | [`docs/UPSTREAM_SYNC_2026-12-01.md`](docs/UPSTREAM_SYNC_2026-12-01.md) | Upstream v0.8.0 merge: conflicts, resolutions, behaviour changes |
    | [`docs/PLAN_BRIDGE_PUMP.md`](docs/PLAN_BRIDGE_PUMP.md) | The plan (phases 0-5); Phase 4 PRs still open |
    | [`references/altium-api-findings.md`](.agents/skills/altium-mcp-development/references/altium-api-findings.md) (dev skill) | Non-obvious Altium behaviour: bridge and DelphiScript rules, the pump's live answers, multi-part connectors, ObjectIds, `.LdrDoc` records and script API, physical views, wire lengths |
    | [`references/wirdoc-format.md`](.agents/skills/altium-mcp-development/references/wirdoc-format.md) (dev skill) | File formats: wiring diagrams, layout drawings, views, connection point pins, Draftsman lengths |
    | [`HANDOVER_LOG.md`](HANDOVER_LOG.md) | Session history 1-31 (archive: grep it by session number, tool name or date; never read it whole) |

    ## Current State

    **Goal**: make the `altium-mcp` server (fork of coffeenmusic/altium-mcp, upstream merged up to
    v0.8.0) reliably create, edit, sync and verify **Altium Designer 26.7.1 harness projects**
    (`.PrjHar`, `.WirDoc`, `.LdrDoc`, `.HarDwf`) and multi-board schematics using a **fully local
    CSV-backed DbLib** (`*-db.csv` + `.DbLib`), and keep it **generic**.

    Branch `feature/harness-support` holds the night run of 2026-12-01 (upstream v0.8.0 merge
    `b912487`, encapsulation `cca727a`..`ec7733b`, pump `f088229`..`b90e805`; per-branch table in
    `docs/REVIEW_2026-12-01.md`), pushed by the user on 2026-12-02.

    **Not committed (2026-12-09)**: `import_harness_changes` checks each layout import before the
    save for connectors Altium dropped and re-created although their wiring-diagram originals are
    unchanged (stale in-memory model in a long session; all wires unrouted): discard, project
    reload, one more import, else nothing saved (`connectors_replaced`); `reload_project` option
    (D10, unreviewed). Live on a scratch project through `call_tool.py`: the normal path, and the
    forced replacement path (discard without prompt, reload, re-import, nothing saved, file
    unchanged). The trigger of the stale state was not reproduced (`altium-api-findings.md`).

    Unit tests: **894 passed, 7 skipped** (pytest, no Altium, no design files); upstream's CI form
    (`python -m unittest` of its module list, from `server/`) passed before 2026-12-02 (not re-run
    since).

    **Branch `fix/parallel-harness-tools` (2026-12-02, unattended, not committed)**, on top of
    `bfb602e`: covering / label Description written last (D1, D2), `rerender_views` (item F, D3),
    light-part emptiness check (D4), connector Comment / Designator visibility (D5), library file
    names (item B, D6), empty-response guard and `last_fault.json` (item E6, D7); decisions in
    `docs/DECISIONS.md` (2026-12-02, unreviewed). Live-verified on scratch copies: D1-D5, then
    used on a real workspace (10 empty views re-rendered on 4 layouts, 44 covering descriptions,
    19 connector comments hidden). Not live: D6, D7.

    **Bridge transport**: default `launch` (as before); the resident bridge ("pump") is opt-in:
    `auto` (pump when its ready file, window, token and hash match; else start it; else launch) or
    `pump` (never launches) via config.json `bridge_transport` or env `ALTIUM_MCP_TRANSPORT` (an env
    variable named like the config key is ignored, logged and listed by `get_server_status`). Live:
    the full regression suite passed through the pump with no launch, a third faster; 0 of 45 wakes
    took the foreground vs 6 of 6 launches; plan Q8 answered (`EditScript:Stop` ends the pump,
    `auto` restarts it). Not the default because a command that **hung** inside the pump, once
    stopped, raised an access violation in `ScriptingSystem.DLL` and blocked new pump starts for
    the rest of that Altium session (the server now closes both boxes and falls back to launch;
    closing the access-violation report is not verified live). Its script project `AmcpPump_<hash>.PrjScr` (one per bridge code hash)
    stays in Altium's Projects panel until the user closes it. Tool `bridge_pump`;
    `get_server_status` reports the transport.

    **2026-12-02**: the user opted in to `auto` (env `ALTIUM_MCP_TRANSPORT`); retested live, all
    passed with 0 fallbacks except `view_type` screenshots, which a background Altium could not
    be raised for (fixed: topmost / not-topmost raise; verified through the MCP after a reboot,
    where `auto` also replaced the pump that died with Altium: cold start 13.7 s). Not covered:
    PCB tools, the hung-command path. Details: `HANDOVER_LOG.md` (2026-12-02).

    Tools done and verified live (details in the README and tool descriptions): **wiring
    diagrams** `add_harness_wiring`, `sync_harness_library`, `check_harness_wiring`,
    `get_harness_data`; **layout drawings** `edit_harness_layout`, `import_harness_changes`;
    **Draftsman** `get_harness_drawing_data`, `edit_harness_drawing`, `render_harness_drawing`,
    `get_screenshot` page / area zoom; **multi-board** `get_multiboard_data`,
    `edit_multiboard_schematic`.

    Module map (`server/`): `main.py` (upstream's tools, the bridge, `_tool`, shared helpers);
    `bridge_transport.py` (launch / pump / auto; pump Pascal in `AltiumScript/pump/`);
    `harness_tools.py` (wiring and layout tools, import), `harness_drawing_tools.py` (Draftsman),
    `multiboard_tools.py` (these three register on main's server when `main.py` imports them);
    readers and checks `harness_parser.py`, `harness_layout.py`, `harness_flat_layout.py`,
    `harness_check.py`, `harness_drawing.py` / `draftsman_view.py` / `drawing_render.py`,
    `multiboard.py` / `multiboard_edit.py`, `csv_dblib.py` (CSV DbLib; upstream's `dblib.py` reads
    Excel DbLibs); upstream runner `sandbox.py`, `script_bundle.py`, `exchange_lock.py`,
    `foreground_guard.py`, ...; Pascal `AltiumScript/harness_wiring.pas` / `harness_layout.pas` /
    `multiboard_document.pas`, `Altium_API.pas` (dispatch), `other_utils.pas` (document focus);
    `tests/` with the synthetic project `harness_fixture.py`. Dev skill scripts `call_tool.py`,
    `wirdoc_diff.py`, `r2r_method_at.py`; `dev/focus_probe.py` (foreground / latency).

    How to verify: unit tests, `call_tool.py` with the server's venv (working-tree code; the MCP
    daemon keeps old code until the IDE restarts), scratch copies and `wirdoc_diff.py`: dev skill
    §2-4 and its checklist.

    ## Active / Blocked

    - **Covering on bundles created in the same `edit_harness_layout` call** (seen 2026-12-09 on a
      real layout, not fixed): a call that created two bundles and put an existing covering on
      `[old bundle, new1, new2]` with an end offset saved the covering on the old bundle only, end
      offset 0 (`problems` reported the offset). A second call with only the covering worked.
      Probable cause: the covering's `DES:` items resolve before the new bundles exist after the
      reload. Fix idea: apply coverings after the reload, or refuse with a clear message.
    - **Unreviewed decisions** of the night run (listed in `docs/REVIEW_2026-12-01.md`, recorded in
      `docs/DECISIONS.md`): the user reviews them before pushing. Added 2026-12-02 (unreviewed):
      no watchdog Stop while Altium is hung.
    - **Covering / layout label Description: written, but Altium drops it on every load** (D1,
      `references/altium-api-findings.md`). The tool saves it last and verifies it. Used in a real
      workspace 2026-12-02 (8 layouts, 44 coverings): sync, Draftsman import and Manufacturing Data
      in one Altium session give every description in the Manufacturing Data Coverings sheet. A
      Draftsman BOM table shows Altium's fixed "Covering" in its Description column whatever the
      parameter (finding). Idea, not done: a tool option or note pointing a drawing's BOM at another
      column. Since 2026-12-09 `run_output_jobs` writes the descriptions again before a harness
      BOM / Manufacturing Data output (D11). Live-checked on a renamed scratch harness project
      (one covering, project opened in Altium, then Manufacturing Data): without the hook the
      Coverings sheet's Description was empty, with it (`call_tool.py run_output_jobs`) it held
      the database description.
    - **Live checks still owed**: `component_updates[].show_comment` (D5) on a multi-part
      connector; a parameter-only `edit_harness_layout` followed by ERC (D2).
    - **A. Pump, open** (opt-in until then; the user runs `auto` since 2026-12-02): (e) verify,
      with the user present, a hung command through the pump: no Stop while Altium is hung, and
      after a Stop Altium's access-violation report closed by the server and commands falling
      back to launch; then set `DEFAULT_MODE` to `auto`.
      (a) done 2026-12-02 with the user (log). (b) `run_altium_script` still launches its sandbox file; it could
      go through the pump (a nested `RunScriptFile` from the handler worked; a sandbox script that
      pauses inside the handler was not tested). (c) Old pump builds in the exchange folder's
      `bridge/pump/` accumulate (one per bridge code hash). (d) A dialog a command raises *while it
      runs* holds the bridge until the 120 s watchdog (only dialogs open before are refused).
    - **F. Empty physical-view pictures: repair done 2026-12-02** (`rerender_views`, D3, D4).
      Why Altium stores them empty is still unknown (not Altium being in the background). Optional
      next: flag same-part connectors whose shading differs (render shading varies between
      sessions: the same part's mean grey 215 vs 169) and re-render them with `"all"`.
    - **B. Library tools: done 2026-12-02** (D8, verified live): Altium holds a library under the
      path form it was opened with, and `Client.GetDocumentByPath` with backslashes misses one
      opened by `C:/...`; `get_symbol_primitives`, `get_footprint_primitives` and
      `search_library_symbol` now pass `long_path(library_path)`, as `create_symbols_batch`
      already did. `library_name` was right in the same test (D6 harmless, not the cause).
    - **C. `CloseObject` with `PromptToSave=False`** still raised "Unsaved Changes" for an edited
      scratch `.SchLib` / `.SchDoc`: save a scratch document before closing it.
    - **D. Plan Phase 4, not done**: the upstream issue / PR split. Open an issue with the
      maintainer describing the pump and the harness support first, agree on the split, then PRs
      (pump transport first). README sections per tool family are done.
    - **E. Robustness ideas from eda-agent** (salitronic/eda-agent, reviewed 2026-12-02 at
      `2c416fd`; its resident form inspired the pump). Already alike here: progress-extended
      deadlines, request withdrawal, dialog refusal before a launch, handle-free launches, no
      `TTimer` in the pump, a re-entrancy flag; adopted 2026-12-02: no Stop while Altium is hung.
      To do, most useful first:
      1. **Stop only a confirmed halt.** When Altium answers but the command does not, send
         `EditScript:Stop` only on evidence that the script is paused (a script-error box, the
         debugger in front, or an unanswered ping), else report and leave it. They never stop a
         slow handler. Closes the gap the hung check leaves (a command that pumps messages).
      2. **Watch for dialogs during a call** (A d): look at Altium's windows every 0.5 s from 1 s
         in; a dialog seen on two looks in a row fails the call at once, naming it, instead of
         holding the bridge until the watchdog. Answer only script-error boxes (OK, after a
         `snapshot_dialog` picture); report the rest.
      3. **Pump and Altium exit** (A a): check `Client.IsQuitting` in the pump's handler / close
         event and shut down without `ProcessMessages` (theirs raised an access violation in the
         scripting engine when it did).
      4. **Per-request exchange files** (`request_<id>.json` written as `.tmp` then renamed,
         `response_<id>.json`), plus a protocol version in every reply and a sweep of replies
         older than 60 s: removes the shared-file races between server processes for good.
      5. **A `maintenance.json` marker** while a pump restart or recovery runs, so other server
         processes wait for it instead of launching into it.
      6. Done 2026-12-02 (D7, not live): an empty response is never opened; the last failed
         bridge command is in `last_fault.json` beside the log. Item 2 would have saved 180 s on
         2026-12-02: a Draftsman error box raised during a sandbox import held the call until its
         watchdog.

    Other open work, none of it blocking the tools above:

    1. **Multi-part connector `part` argument**: live-tested on a single-part connector only; try
       a real multi-part one.
    2. **View options**: should a new physical view copy side / zoom from a template connector?
       Open question for the user (settable only through the GUI; `Replicate` carries them).
    3. **No script setter found**: wire `LengthOffset`, user length, manual wire paths
       (`BundlesToGoThroughUniqueIds`). Decompiling how the Properties panel sets `LengthOffset`
       would let a wiring list show cut lengths with termination allowances.
    4. **Draftsman component views**: the native lookup fails, so the tool stores projections the
       agent computes. Probe `GetLocalComponentPCBLibraryPath` on the open harness document with
       and without the table name; test a `Footprint Path` DbLib field. If that fixes it, drop the
       stored projections; meanwhile a footprint + side -> lines helper would save steps.
    5. **`DraftsmanServer` script API** could replace some file edits of `edit_harness_drawing`
       (item locations, page templates) while the drawing is open.
    6. **`get_harness_data` units**: locations in DXP units (10 mils) while every write tool and
       `get_screenshot(zoom)` take mils. Report mils (or both, labelled).
    7. Optional: move the open / import / save of `import_harness_changes` into the bridge.
    7b. `get_server_status` showed pump `counters` `sent: 0` and `last_used: null` right after a
       bridge command: the code updates and reads one object, and every bridge command sets
       `last_used`, so the status most likely came from another server process (another client's,
       or a restarted one). It now reports `server_pid` / `server_started` (2026-12-02): compare
       them next time. `check_harness_wiring(include_crossings=False)` leaves the list out (done).
    8. Ruff (`--extend-select I`, from the repository root): the merge brought upstream's `main.py`
       findings, so older counts no longer apply (last: 215 in `main.py` after the encapsulation,
       most upstream; 6 in `harness_tools.py` / `multiboard_tools.py`). Count before and after a
       change and add none.

    ## Next Steps

    0. **User**: review the unreviewed decisions in `docs/DECISIONS.md`; the user-present check
       A e, then decide on `DEFAULT_MODE = auto`; close `MCP_Test_Pump.PrjHar` (scratch)
       and old `AmcpPump_<hash>.PrjScr` projects in Altium's Projects panel.
    0b. **User**: review D1-D10 (`docs/DECISIONS.md`, 2026-12-02 and 2026-12-09); restart the MCP
       after merging so the new code runs.
    1. The live checks owed above (D5, D6, D2 + ERC, Description in a `.HarDwf` import).
    1b. E 1-3 (halt-only Stop, in-call dialog watch, pump exit), each tested on a scratch copy.
    2. D: the upstream issue, then the PR split.
    3. A b (sandbox through the pump) and A c (prune old pump builds), if wanted; then B, C, E 4-5.
    4. Item 1 on a scratch copy of a design with a multi-part connector; item 6 (small).
    5. Item 4 probe, then decide whether the stored projections can go.
    6. Items 3, 5 and 7 when a project needs them; item 2 after the user answers.
    7. **Idea (2026-12-09)**: `sync_harness_library` with `wire_designator_map` moving a wire to
       another part keeps the old part's values in every column the new row leaves empty (seen: a
       bend radius, a linear weight, a current rating and the distributor link of the old part stayed
       on the wire; removed by hand with `wire_updates` `delete_parameters`). On a part change, delete
       (or at least report under `stale_parameters`) the database parameters the new row has empty.

    ## Active Watchouts

    - **New bundle texts at the sheet origin** (2026-12-09): Altium creates a bundle with all its
      texts at (0, 0); `edit_harness_layout` moved only Comment / Description, so a new bundle
      without `texts` kept its name and length at the origin, and the Draftsman layout view (which
      spans everything on the sheet) grew past its page. Fixed: name and length default to the
      middle of the bundle's longest segment (above / below a horizontal one, right of any other);
      unit tests cover it, not yet seen live on a newly created bundle. A new covering's texts land
      on its bundle with the comment shown (not at the origin): place them with `texts`.
    - **Physical views rendered without a picture** (2026-12-07): a layout render after a library
      change on disk (a footprint added while Altium had the `.PcbLib` loaded) stored no picture;
      `RENDER` showed it, Altium raised the `GetState_OwnBoundingRectangle` .NET error and the pin
      repair never ran (every wire of the connector unrouted). Fixed: `RENDER` keeps views hidden,
      `SHOWVIEW` shows only views whose saved picture holds the part, the pin repair always runs,
      `empty_physical_views` lists shown views without any picture, `view: "symbol"` hides them.
      Unit tests cover it; live-verified on a real layout through `call_tool.py`. Not yet tried:
      the `rerender_views` path live.
    - **Drawings made from a template project** (2026-12-07): `edit_harness_drawing` gained
      `set_view_source` (a wiring diagram view left on the template's `.WirDoc` is drawn empty; the
      review reports `wiring_view_source`), `copy_item` `from_document` / `page` (refused when the
      item uses a font style the target lacks) and `set_component_projection` `step_file`
      (`step_projection.py`, build123d run with `uv run --script`, so `uv` must be on PATH).
      `render_harness_drawing` read the folder from the OutJob's cached `OutputFilePath` (another
      project's after a copy) and hung on Altium's overwrite question: it now uses the base path and
      removes the old PDF first; `edit_outjob set_container` clears the cached paths with a new
      folder and takes `prompt_overwrite`. Unit tests cover them; live-used on a real drawing via
      `call_tool.py` (projections of three connector models, copies from a backup, publish without
      prompt). `title_position` offsets run downward (y down): undocumented before, now in the skill.
    - **Sheet templates** (2026-12-07): `add_harness_wiring(sheet_style=...)` changes only the size;
      the template's graphics (title block, borders, notes) stay where they were. Change size with
      `sheet_template` (`Sch:ChangeCurrentTemplate`, parameters `FileName` + `Silent=True`, read
      from AdvSch.dll; no dialog, verified on a scratch sheet C -> D -> C, wiring unchanged).
      `get_sheet_style` reports `template_file` from the saved file.

    - **The user commits and pushes; do not commit or push unless asked.** Before handing over,
      `git grep` the change for project, company and user names and for absolute paths.
    - **One Altium operation at a time.** Recovery is automatic for the server's own scripts; if a
      result says `executor_wedged: true` or "Altium did not start the command (not executed)", stop
      and ask the user to clear Altium. Announce "using Altium now" / "Altium free" around live test
      bursts (scripts steal tab focus and close Error / Warning / Confirm dialogs while running).
    - **Keep watchdog stops rare**: 6 in a row on a large board (pre-merge code) crashed Altium
      (.NET AccessViolation in RCW cleanup) and closed the open project group. A test driver stops
      a tool family after its first timeout. Since 2026-12-02 the bridge watchdog sends no Stop
      while Altium is hung (result `still_running: true`, stuck marker set; see
      `docs/DECISIONS.md`): not yet seen live.
    - **A launch while Altium shows a modal dialog starts a second Altium instance** ("another
      instance ... busy"); both transports refuse with the dialog named: answer it (or ask the
      user), never relaunch past it.
    - **Launched X2.EXE inherits handles**: the server launches with `DEVNULL`, no inheritance; a
      test driver must give its child processes files, not pipes (an inherited pipe hung a runner
      for hours).
    - **Never test a write on a real document**: renamed scratch copies inside a scratch `.PrjHar`,
      diffed, closed in Altium afterwards; never close a project by script on the user's session.
      Open one with `open_project` (D12), which only opens.
      Close a scratch document in Altium before overwriting it on disk (the file-changed prompt
      blocks the bridge). A `.WirDoc` opened outside its harness project loads as an empty schematic.
    - **Never recreate wiring diagram objects**: the layout links to them by UniqueID; edits move
      objects in place. Never copy a `.WirDoc` on disk inside a project (every UniqueID duplicated).
    - **Never `Client.OpenDocument` a document that is already open** (it reloads from disk):
      `FindOpenDocument` first.
    - **The running MCP server keeps old code until the IDE restarts**: run changed tools through
      `call_tool.py` with the server's venv. A bridge code change gives a new pump hash: `auto`
      restarts the pump (one brief window flash, one more `AmcpPump_<hash>.PrjScr` in the panel).
    - **Bridge = one merged script file**: routine and global names unique across all units, no call
      cycles, routines at column 0; check a Pascal change with `script_bundle.bundle_text(...)` before
      running it. Pump units (`AltiumScript/pump/`, names `Amcp*`) never go into `Altium_API.PrjScr`.
      Register tools with `_tool()` / `_tool(read_only=True)`. `.pas` files are CRLF.
    - **Layout bundle and connection point links are reliable only after a reload**: save, close,
      reopen, save, then verify from the file.
    - **Physical views**: never remove an image parameter by script (stale main-model cache, .NET
      NullReference dialog); hide it. Keep a new view hidden until rendered and split view creation,
      project reload and library update into separate script runs (one run crashes Altium, and a file
      saved in that state crashes it on opening). A render can be stored empty (item F): after
      any render or import, read `empty_physical_views` from the saved file and repair with
      `edit_harness_layout(rerender_views="empty")`.
    - **Never run a Draftsman import on a renamed `.HarDwf` copy in a project without its
      `.BomDoc`**: on 2026-12-02 that raised endless "missing ActiveBOM document" boxes, wedged
      the executor and Altium had to be ended (the drawing also keeps its source layout by
      absolute path). Scratch projects with a drawing keep the ActiveBOM document.
    - **Coverings' and layout labels' `Description` lasts until the drawing is next loaded** (D1):
      `run_output_jobs` with `outjob_path` writes it again before a harness BOM / Manufacturing
      Data output (D11, `layout_descriptions_refreshed` in its result); outputs run from Altium's
      GUI still need Tools > Update Parameters From Databases (coverings only) first.
    - **Coverings start at the leftmost outer end of their covered chain** (smallest x, on a tie the
      upper one), whatever order the bundles were drawn in; offsets of a new covering need an empty
      update first (the tool does both).
    - **Twisted wires are routed together**: when their routes share no bundle Altium routes none of
      them (`unrouted_reason`).
    - **`find_dblib` skips `*.template.DbLib`**; pass `dblib_path` when a machine has more than one
      library, or sync writes the wrong library link into every part.
    - Write patch and probe scripts with a file-writing tool, not shell heredocs (the shell eats
      backslashes); `< /dev/null` after a heredoc makes Python start a REPL and hang.

### 2026-12-14 (later): D13-D17 accepted; exact routing port; workarounds rechecked

User accepted D13-D17 and asked for an exact 26.12 routing mirror, a guarantee that bundle wire
assignments are right, version checks for every newer-build feature, and a recheck of every 26.7
workaround. Done: `harness_routing.py` ports `HarnessBundlesContentCollector` (D14); bridge command
`layout_bundle_content`, tool `check_harness_bundles` and an automatic `bundle_check` after every
layout save (D18); `MIN_ALTIUM` / `altium_too_old` (D19); snapped-label warnings (D20). Finding:
the old shortest-path mirror missed 14 wires of one bundle on a real layout (wires with both ends in
one connection point run through one adjacent bundle in Altium; their lengths were fixed, so no
length changed). Live: `check_harness_bundles` on all 8 real layouts, 78 bundles, all match;
`edit_harness_layout` and `import_harness_changes` on a renamed scratch copy of the largest layout,
bundle_check 35/35. Workaround recheck (three read-only reviews of the decompiled code): table in
`references/altium-upgrade.md`; nothing obsolete without a probe, candidates listed. Tests 958.

### 2026-12-14 (new machine): D18-D20 accepted; failed approaches retried on 26.12

User accepted D18-D20 as recommended and asked to tag every failed approach with the build it
failed on (`[26.7]`, committed `21090ff`), then retry each on 26.12. New machine: only 26.12.2
installed (26.7.1 still registered, folder gone); decompiled 26.12.2 (default assemblies +
Draftsman, ilspycmd 9.0.0.7889 moved under `pkg/`); an earlier partial 26.7.1 tree became the
baseline `src/26.7.1/`. Static recheck against both builds' `Rt_Schematic` interfaces; live
sandbox probes on the scratch project `MCP_Test_Hv26` (wiring + layout of a small harness, no
drawing), read-only, files unchanged afterwards:
`GetFieldFromPipeString` still undeclared; `TStringList.AddObject` + `Objects[i]` with harness
objects returns nil (26.7 paused); a `TList` item straight into a typed parameter works with
harness components. `GetBundleContent(Bundle)` already worked (session 6, D18). Shown view
without picture: every dereference guarded in 26.12 code, live repro not run (needs a new wired
connector and a project reload). Not retried: Draftsman import without `.BomDoc` (wedged Altium),
GUI items, superseded recovery tricks, pump-as-file. Tests 958 passed, 7 skipped.

### 2026-12-14 (new machine, later): Draftsman import without `.BomDoc` retried live; D21

With the user present: scratch project `MCP_Test_Dwf26` (wiring, layout, drawing; no `.BomDoc`),
`import_harness_changes` on the drawing: no result after 180 s, executor wedged, as on 26.7.
Modal WPF "Error" box "Missing ActiveBom document" over Draftsman's progress dialog; 7 boxes in
two update passes (1 closed by `dismiss_dialog`, 6 by the user), then the run ended and the
executor worked again (26.7 needed Task Manager). Closing the modified scratch drawing with
`CloseObject PromptToSave=False` raised Draftsman's WPF "Unsaved Changes" prompt and wedged the
close; the user chose Don't Save, the next command recovered. No file saved, real files
untouched. D21: `import_harness_changes` refuses a drawing whose `.PrjHar` lists no `.BomDoc`
(`_drawing_without_bom`, 2 tests); verified through `call_tool.py` on the same scratch drawing
(refused, nothing sent).

### 2026-12-14 (later): D1-D12 rechecked on 26.12, D21 reworked, Next Steps 1, 3, 5, 6c, 7a, 9

User: work the Next Steps cheapest first; D21 adds a default `.BomDoc` (with a note to the user)
instead of refusing; recheck D1-D12 on 26.12 before the review. Scratch project: a copy of
`MCP_Test_Dwf26` (wiring, layout, drawing) in the session scratchpad.
- D1-D12: static recheck (read-only helper over the decompiled code) plus live probes D2
  (parameter-only edit, Altium compile 0 violations, values survive a reload), D3 (re-render
  3 views), D8 (forward-slash path not found by `Client.GetDocumentByPath`). None changes;
  table in `docs/DECISIONS.md`. `altium-upgrade.md` corrected for D10 (component update action
  changed in 26.12).
- D21: bridge command `new_bom_document` (`Client.OpenNewDocument('BOM')`, `SetFileName`,
  save, close, `AddDocumentToProject`); live: BOM created and listed, drawing import saved, no box.
- Step 1: free view rotation seen on screen (picture turned about its centre, pin line and
  connection point unchanged); `flat_layout` keeps the angle; it placed a comment under a moved
  note (new Next Step).
- Step 3: `DM_ExistingViolations` adds nothing; `DM_Compile` of a `.PrjHar` runs Altium's harness
  checks (now `altium_erc` in `get_erc_violations`); `PcbDrawing:ExportToBitmap` works (folder
  must exist; focuses the drawing); `Sch:ChangeCurrentTemplate` works.
- Step 5 (D23): not reproduced as reported (items lost); found instead a stale covering length
  and a reset start offset; fixed by a post-reload covering run and offset carry-over, live.
- Step 6c (D24) pump build pruning; 7a (D25) WPF boxes named in the pre-check; 9 (D22) emptied
  database columns deleted by `sync_harness_library` (unit-tested only).
Tests 965 passed, 7 skipped. Real documents untouched; the scratch project stays open in Altium.

## 2026-12-14 night: D22 first version (superseded by the revised D22)

- **D22 `sync_harness_library` deletes a database column the object's row leaves empty**
  (`emptied_parameters_deleted`): on wires, connectors, coverings and layout labels (cavity parts
  already dropped them). After a part change through `wire_designator_map` the old part's value
  stayed in every column the new row has empty. Comment and Description are kept (Altium shows
  the one; D1 governs the other), and so are the built-in wire properties. Alternative not taken:
  reporting them under `stale_parameters` for the user to choose (they are not stale: the column
  exists, the database says "no value", and the database is the source of truth).

## 2026-12-14 night (agent alone, user away; commits made at the user's request)

- Documentation check of the agent's decisions against Altium's harness, DbLib and ActiveBOM
  pages (table in `docs/DECISIONS.md`): D22 conflicted (Altium follows the DbLib's field
  options) and was aligned; D3, D12, D21 agree; the rest is not covered by the docs.
- Done: D22 aligned (field options, live on a scratch DbLib); wire stripe colours from
  `Secondary Color` / `Tertiary Color` columns (D26, live: parameter and colour saved);
  `get_screenshot` refuses on a locked workstation (D27, live while locked); `flat_layout`
  keeps notes off their own connector's picture and texts (D28, reproduced offline, unit
  test); `keep_aspect` on twists / shields / cables and `segment_view` on bundles (26.12,
  live); moved connectors drag their wires (D29, live on a two-part connector, 16 wires);
  D5 live on a multi-part connector.
- Probes: manual bundle assignment through the harness utilities fails (Rt interface only);
  Draftsman's footprint lookup fails with the empty table name it passes, works with the
  table name; the flattened wiring diagram not exposed (nothing the file reader lacks).
- Not done (need the user, a visual check, or risk a crash): pump hang test, hand
  assignment, shown-view probe, transport robustness items, DraftsmanServer, upstream PRs.
- Tests 979 passed, 7 skipped. Real documents untouched; scratch projects left open in Altium.


## 2026-12-15: user decisions D25 / D30 / D31; visual checks; crash during an export probe

- D25 as it stood before the user's decision (2026-12-14): "**D25 WPF boxes are named in the
  dialog pre-check, not answered**: a modal `HwndWrapper` window reads "WPF box '<title>' ...
  close it in Altium". Whether the sandbox recovery should close Draftsman's / ActiveBOM's WPF
  "Error" boxes stays open (it would change what the server closes without the user)."
- The user decided: close WPF "Error" boxes (D25), `get_harness_data` in mils (D30, done by a
  subagent; skills in the library submodule fixed too), ExportToBitmap as the fallback renderer
  (D31, the agent's recommendation). The scratch projects of 2026-12-14 were closed by the user.
- Visual checks owed since the locked night run, on a renamed scratch copy of a small harness
  project (wiring, layout, drawing; no OutJob): wire stripe drawn (red centre row on a yellow
  wire, D26), segment view shown with its leader, dragged wires on the moved connector's pins
  (D29), `get_screenshot` works on an unlocked session (D27). Found: the moved connector's
  no-connects stayed behind (fixed, D34).
- ExportToBitmap: `RunProcess` dropped MaxWidth / MaxHeight (pages at 96 dpi); a sandbox probe
  compared `Client.SendMessage` (4000 px pages) and `RunProcess`, then closed the just-opened
  drawing: Altium crashed in the display driver (`nvwgf2umx.dll`, access violation), and the
  recovery's Stop / probe launches started a new, empty Altium. The agent reopened the user's
  projects with `open_project` (the multi-board project with its subprojects, the two other
  harness projects); their documents had no unsaved changes. Fixes: D32 (no close after an
  export), D33 (nothing sent to a gone Altium).
- Research (subagents, read-only): the `DraftsmanServer` API covers only part of the Draftsman
  tooling (open drawings only, no save, no add / delete / copy, no projections, scales, titles,
  table cells of BOM / wiring list / connection tables; several setters refresh nothing);
  file readers vs Altium's API: keep the readers, three cross-checks worth probing (multi-board
  `ISdDocument`, per-wire lengths from `ISch_HarnessWireData`, `DM_HarnessNets`).

## 2026-12-21: upstream v0.8.1 merged; live regression pre-merge against merged

- Merge of upstream `e4b2263` (v0.8.1, 33 commits) on `sync/upstream-2026-12-21`, committed
  locally at the user's request. Upstream's text kept wherever both sides changed one place;
  three conflicts merged by hand (README, `get_erc_violations` = D44, the library symbol
  loader = D45). Review: `docs/UPSTREAM_SYNC_2026-12-21.md`.
- Live, Altium 26.12.2: the same 27-step suite on renamed scratch copies of a small harness
  project, pre-merge worktree against merged code, equal step for step; 13 bridge steps
  through the pump. Upstream's 26.12 PcbLib fix verified (`get_footprint_primitives` dump).
  Found: a copied `.HarDwf` names the original wiring diagram, so an import opened it (read
  only; skill §2 now says to re-point it). Real documents untouched; scratch projects left
  open in Altium for the user to close.
- Tests 1068 passed, 7 skipped; a host-access assertion added for the import scripts.

## 2026-12-22: 26.8 - 26.12 feature gaps listed and planned (documents only)

- Release notes 26.8.1 - 26.12.2, the "new" page and the harness documentation read; the Open
  Beta page refused the fetch (HTTP 403). Every item checked against the tools, the script API
  diff of 26.7.1 and 26.12.2 (318 added members) and the decompiled code. Plan:
  `docs/PLAN_ALTIUM_26_12_FEATURES.md`; decisions D46-D48 (unreviewed). No code changed, Altium
  not used, no commit.
- Found: what gates the undocumented objects (`HarnessDesign.DynamicSymbol`,
  `Harness.ConnectionTable`); Altium removes dynamic symbols and generic components on load while
  the option is off; the reader misses the wire running through a tap.
- Next Step 1 of the previous HANDOVER (Draftsman API, done apart from a live move on a drawing in
  mil; scratch copy `milfree/MCP_Test_Mil.HarDwf` in that session's scratchpad) moved to the
  "Smaller" item.

## 2026-12-22: decisions replaced after the full 26.12 review

D46 as first written (narrowed: only records 150 / 152 are at risk, the options are closed betas):

- **D46 Undocumented 26.12 objects are read, reported and protected, not written**
  (2026-12-22, agent, UNREVIEWED): dynamic symbols, generic components, the native
  connection table, the cavity library. They are in no release note and on no documentation
  page; the first two sit behind the option `HarnessDesign.DynamicSymbol`, the table behind
  `Harness.ConnectionTable`. With the first option off, Altium removes those symbols from a
  document it loads, so a tool that saves afterwards could lose them: such a file is to be
  refused unless the caller overrides. Alternatives not taken: tools to place them now (the
  behaviour can still change; a generic component has no script way to be replaced);
  skipping them silently as today.

D48 (replaced by D49, user: harness and multi-board only):

- **D48 The PCB rows go to upstream** (2026-12-22, agent, UNREVIEWED): rule sets, more than 32
  signal layers and advanced pours concern upstream's tools and are Open Beta, so they are
  written on upstream's `main` as small pull requests, after the harness packages.
  Alternative not taken: fork-only changes in upstream's files (more merge conflicts).
