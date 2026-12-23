# Decisions: altium-mcp harness support

Moved verbatim out of `HANDOVER.md` on 2026-11-30. Append new decisions and failed approaches here
with their session or date. Project-agnostic like the rest of the repository (`AGENTS.md`). In the
moved text `§6` is `.agents/skills/altium-mcp-development/references/altium-api-findings.md` and
`§5` the second chapter of this file.

## Key decisions and why

- **DB is the single source of truth**; parameters written by `sync_harness_library`, never typed.
- **Edits move objects in place** (keep UniqueIDs): the `.LdrDoc` links every object to its WirDoc
  original by UniqueID (`WiringDiagramOriginUniqueId`). Never recreate WirDoc wires.
- **New connectors come from the library or are copied** (session 13, revised 2026-12-01):
  `copy_objects` replicates a placed one (with its cavity parts and parameters) and renews every
  UniqueId, so copies never share ids with the source. Session 13 held that a script cannot place
  a DbLib harness connector; it only tried replicating a `.SchLib` symbol (a plain component, 26).
  An empty harness component (81) registered on the sheet loads the part from the DbLib when its
  `DesignItemId` changes between `PreProcess_Import_FromUser` and `PostProcess_Import_FromUser`
  (`new_connectors`, HANDOVER item 0). Copying a whole `.WirDoc` on disk would duplicate every
  UniqueId inside one project.
- **Stay on this fork; replace the per-call X2.EXE launch by a resident script** (user,
  2026-12-01): Altium forces itself to the front on every `RunScriptFile` launch (measured;
  `X2.EXE` imports `AttachThreadInput` / `SetForegroundWindow`), whatever the launcher. Restarting
  on `salitronic/eda-agent` (resident bridge, no harness support) would mean porting and
  re-verifying every harness tool; instead sync with upstream, port the resident-bridge idea
  (eda-agent credited) and keep the harness code bridge-independent and PR-ready. Plan:
  `docs/PLAN_BRIDGE_PUMP.md`.
- **Pump transport: a generated script project, opt-in, `launch` stays the default** (plan
  Phase 3, 2026-12-01/02, taken by the agent without the user: unreviewed). Live: the
  regression suite passed through the pump (175 of 175 steps, no launch, 0 of 45 wakes took
  the foreground, suite a third faster) and `auto` was the default for a while; set back to
  `launch` because a command that **hung** while running in the pump, once stopped by the
  watchdog, raised an access violation in `ScriptingSystem.DLL` and left the scripting engine
  refusing every new pump start ("Another script executing now") until Altium restarts.
  The server now closes that report and the refused start's box itself (unit-tested; closing
  the report not verified live, the session could not start a pump to reproduce it), so
  `auto` degrades to launching instead of blocking. Flip to `auto` once that is verified with
  the user present (`DEFAULT_MODE` in `bridge_transport.py`). The pump is
  variant A of the prototype: a script project [bridge bundle, `amcp_pump_core.pas`,
  `AmcpPumpForm.pas` + `.dfm`] generated in the exchange folder and named after the hash of
  all four, started once with `RunScript`; the pump units live in `AltiumScript/pump/`, never
  in `Altium_API.PrjScr` (the launched bundle must not contain a form unit). Config
  `bridge_transport` / `ALTIUM_MCP_TRANSPORT`: `launch` (the default, `DEFAULT_MODE` in
  `bridge_transport.py`: one launch per command), `auto` (pump when its ready file, window,
  token and hash match; else start it; else launch) and `pump` (pump only, a command fails
  rather than launch). Trade-offs: the project costs ~100 window handles per
  start and stays in the Projects panel until the user closes it (never by script); a
  Pascal change means one more start (new hash). Auto starts at most 5 times per server
  process and not within 120 s of a failed start, so two servers with different code (two
  hashes) cannot restart it back and forth forever. The form starts shown and is hidden by
  the server with `ShowWindow(SW_HIDE)` (a form hidden at start has no window to post to);
  `offscreen` placement at start would avoid the flash but was not measured. The pickup
  limit is 3 s (pump median 25 ms) and a missed pickup withdraws the request before any
  fallback (single consumer of `request.json`, plus a 1 s grace watching `progress.txt`),
  so a command never runs twice. Every `EditScript:Stop` forgets the pump (question 8,
  measured: the Stop does end the pump's script, its window is gone). A
  `bridge_pump(action="stop")` holds for every server process (marker file
  `pump_stopped.txt`) until a start. Wakes are not posted while Altium's UI thread is in a menu, a move/size loop or
  a mouse capture (waits up to 5 s; `auto` then launches, as before). `run_altium_script`
  keeps launching (its recovery assumes a launched run; a nested run inside the pump's
  handler worked but a paused one was not tested).
- **The bridge watchdog never stops a command while Altium's UI thread is hung**
  (2026-12-02, agent, unreviewed; idea from eda-agent, which never stops a slow handler and
  sends `EditScript:Stop` only to a halted script). At the response timeout, if
  `sandbox.altium_hung()` (`IsHungAppWindow` on an X2.EXE window), the command is still
  running: the result is `still_running: true`, the stuck marker is set and nothing is
  sent. A Stop is a window message the busy thread does not read: it would wait and end the
  command wherever it next pumps messages (suspected cause of the RCW access-violation crash
  and of the `ScriptingSystem.DLL` access violation after a pump command hung), or its
  launch would meet a busy Altium. `run_altium_script` already behaved so. If the command
  was in fact paused, the next command (refused by `exclusive()` until Altium answers) finds
  the marker and runs the usual recovery on an idle or paused executor. Not covered: a
  command that keeps pumping messages (Altium not "hung") while it overruns is still stopped.
- **Refuse before sending when Altium shows a dialog; launch without inherited handles**
  (2026-12-01, after a live incident; unreviewed). A launch into an Altium with a modal
  dialog open starts a second X2.EXE stuck at "another instance ... is busy", and a posted
  wake would run in the dialog's loop: every bridge command and `run_altium_script` now
  checks first (known dialog classes, or Altium's main window disabled, which any modal
  dialog does) and names the dialog. With a stuck script of ours, its error boxes are
  cleared first, as the relaunch path did. Every launch redirects stdin/stdout/stderr to
  `DEVNULL` (an X2.EXE that became the GUI kept the server's stdio pipe open).
- **Two DbLib readers, two modules** (upstream sync, 2026-12-01): upstream added its own
  `server/dblib.py` (Excel-backed libraries, `edit_schematic` part placement). It keeps that
  name unchanged; the fork's CSV reader is `server/csv_dblib.py`. Upstream changes to
  `dblib.py` then merge without conflicts; upstream's `read_dblib` does not return the CSV
  connection string, so its helpers are not reused. Review:
  `docs/UPSTREAM_SYNC_2026-12-01.md`.
- **Harness tools in their own modules, importing from `main`** (plan Phase 4, 2026-12-01,
  taken by the agent without the user: unreviewed): `harness_tools.py`,
  `harness_drawing_tools.py` and `multiboard_tools.py` hold the moved tool bodies verbatim and
  do `from main import _tool, altium_bridge, ...`; `main.py` imports them where the harness code
  started, after everything they import is defined. Chosen over a `register(tool, bridge, ...)`
  function (it would wrap every tool in a closure or rewrite each body to reach main's names
  through a parameter: no longer a pure move) and over moving the bridge out of `main.py`
  (collides with upstream and the pump work). Cost: `main.py` run as a script registers itself
  as `sys.modules["main"]` first, else the tool modules would load a second server; tests patch
  a moved tool's names in its module, not in `main`; the tools/list order changed (the moved
  tools register together). `wiring` and `layout` stay one module: `_sync_layout_from_library`
  calls `edit_harness_layout`, which uses the wiring spec helpers. Pascal: `harness_wiring.pas`,
  `harness_layout.pas`, `multiboard_document.pas` (Document9..11, after the units they call).
- **Screenshots raise Altium without activating it, also after the foreground guard**
  (upstream sync, 2026-12-01): upstream's `view_type` capture lets Altium keep the foreground
  for the focusing command and activates it for the capture. The merge keeps the fork's way:
  the focusing command runs with the guard, the capture raises Altium above the other windows
  without activation (`altium_wanted()` first, so a running guard does not cover it), then
  lowers it or hands the foreground back. Minimized Altium: restored and activated.
- **No automatic router** (session 8): the agent routes by the drawing style, `check_harness_wiring`
  proves it.
- **Layout objects are tracked by UniqueID, designators only name them** (session 14): an
  imported layout carries many unannotated `B?` / `CP?` objects, so anything keyed by
  designator (positions, post-call checks) picks the wrong one. A shared designator in a request
  is refused rather than guessed.
- **A placed text is bottom-left unless asked otherwise** (session 14): `[x, y]` must mean the
  same corner whatever mirroring left on the text, or the agent cannot plan positions.
- Layout tool design: coordinates in **mils** (as `add_harness_wiring`); lengths in **mm**
  (`length_mm`, offsets `start_offset_mm`/`end_offset_mm`); bundles may be given as `from`/`to`
  connection-point designators + optional `via` points (Python builds the exact end points from CP
  locations, so ends land exactly on the CPs); Python resolves designators -> UniqueIDs from the
  saved file and sends UIDs to Pascal; save, then **close + reopen + save** (bundle/CP links are
  reliable only after a reload, see §6), then verify by `parse_ldrdoc` and screenshot.
- Wire routing/lengths are computed in Python (`harness_routing.py`, a port of Altium's
  collector including hand-assigned bundles, D14) and checked against Altium's own
  `GetBundleContent` after every layout save (D18).
- Wire lengths come from bundle lengths (the BOM / Draftsman length is Altium's routed total);
  fixed per-wire lengths only on request.
- Single Altium instance kept (user decision); a second install would need its own license seat.
- Working alongside the user: announce "using Altium now" / "Altium free" around Altium test bursts
  (scripts steal tab focus and close Error/Warning/Confirm dialogs while running).

### 2026-12-02, branch `fix/parallel-harness-tools` (taken without the user: UNREVIEWED)

- **D1 Covering / layout label Description stays a parameter, written last and not reloaded.**
  Altium 26.7 drops a parameter named `Description` from an owner that is no description owner
  (`SchDataParameter.UpdateOwner`) whenever it loads the document; coverings and layout labels
  are none, yet Manufacturing Data reads `GetParameterByName("Description")`. No other storage
  survives a load. So `edit_harness_layout` sends Description parameters in a last run of their
  own (no reload after it), verifies them in the saved file, and warns that they last until the
  layout is next loaded. Alternative not taken: a differently named parameter (survives, but no
  report reads it).
- **D2 Parameter-only layout edits no longer reload the drawing** (`OBJPARAM` / `OBJDELPARAM`
  leave `GeoChanged`): parameters change no bundle or connection-point link; the reload only cost
  time and, for Description, the value. ERC on a layout was not re-checked after this change.
- **D3 `rerender_views` refreshes the connector from its library without a project reload**
  (`RENDER` = `RefreshFromLibrary` on the existing view, then a run with no records repairs the
  connection-point pins). Verified live on scratch copies, launch and pump transport (Altium in
  the background): 6 of 6 empty views came back with their part; view side, rotation, zoom,
  routing and connector parameters unchanged. Options `"empty"`, `"all"` or a list; a connector
  in symbol view is refused rather than switched.
- **D4 Emptiness check at grey-level contrast > 3** (`EMPTY_CHECK_CONTRAST`), extent mask kept
  at > 12: a near-white part (11 levels from the background) read as empty (fill 0.091 under
  0.10, now 0.907; real empties 0.016-0.020 at any threshold). The extent keeps its threshold so
  flat layouts already drawn do not move.
- **D5 Connector Comment / Designator visibility on wiring diagrams** through
  `component_updates[].show_comment` / `show_designator` (`COMP_TEXTVIS`, every part of a
  multi-part connector), checked against the saved file (parser `comment_hidden` /
  `designator_hidden`). Verified live on a scratch wiring diagram (three lug / flag connectors
  hidden, the others untouched, no other record changed) and, 2026-12-14, on a two-part
  connector (both parts hidden, nothing else changed).
- **D6 Library file names split at '/' too** (`FileNameOf`), kept as a harmless guard: live, the
  old code already named a library opened by a `C:/...` path right, so it was not the cause.
- **D8 Library tools pass `long_path(library_path)`** (`get_symbol_primitives`,
  `get_footprint_primitives`, `search_library_symbol`, as `create_symbols_batch`): Altium holds
  a library under the path form it was opened with, and `Client.GetDocumentByPath` with
  backslashes missed one opened by `C:/...` (verified live, then fixed and re-checked).
- **D9 `edit_harness_layout` skips the pin-repair run for connectors no connection point
  holds**: the repair cannot give them pins, so such a connector made every call a run of its
  own with nothing to do.
- **D7 Empty `response.json` is never opened; the last failed bridge command goes to
  `last_fault.json`** beside the log (eda-agent ideas, HANDOVER item E6; pytest keeps it in a
  temp folder through `tests/conftest.py`). E1-E5 left for a session with the user present:
  they change when the server stops Altium.

### 2026-12-09 (taken without the user's review of the code: UNREVIEWED)

- **D10 `import_harness_changes` refuses to save a layout import that replaced connectors whose
  wiring-diagram originals are unchanged**; it discards the import, reloads the harness project
  from disk (`RELOADPROJECT`, as `edit_harness_layout` does for new views) and imports once
  more; still replaced, it saves nothing and reports `connectors_replaced` (restart Altium).
  `reload_project=True` reloads before the first import. Both are refused while a document or a project
  file has unsaved changes (D98). Why: Altium's stale in-memory model
  of the wiring diagrams made an import drop and re-create every connector of a layout (all
  wires unrouted), and the trigger could not be reproduced (`altium-api-findings.md`, "How
  Import Changes matches layout objects"). The check needs one more script run per import
  (the layout's connectors in memory). Alternatives not taken: always reloading the project
  before an import (closes every tab of a `.PrjMbd` family for a case that is rare); checking
  only after the save (the broken layout would already be on disk).
- **D11 `run_output_jobs` writes a harness project's covering / layout label descriptions again
  before a BOM or Manufacturing Data output.** The loss on load is Altium's (D1; decompiled
  2026-12-09: the `Description` branch of `SchDataParameter.UpdateOwner` neither attaches nor
  keeps the parameter, `GetParameterByName` matches names the same case-insensitive way, and
  the Manufacturing Data Coverings sheet reads the layout's parameter, not the database), so no
  name, storage or BOM option survives it. A hook (`main.PRE_OUTPUT_JOB_HOOKS`, filled by
  `harness_tools`) runs when the OutJob (`outjob_path` given) is listed by a `.PrjHar` in its
  folder and a requested container runs an output of type `BOM_*`: every layout drawing of the
  project gets each covering's and label's Description (database row, else the saved file) in
  a parameters-only `edit_harness_layout` and is left open, so the report reads it from
  memory. The saved file cannot show whether the open document still holds it, so it is
  written every time (one layout save per run). Not done: Draftsman imports and PDFs (their
  BOM shows Altium's fixed "Covering"); a run without `outjob_path` (the OutJob is unknown
  until Altium picks it); outputs generated from Altium's GUI (Tools > Update Parameters From
  Databases, coverings only, stays the manual step). Alternative not taken: a separate tool the
  caller must remember (the session-ordering rule it would keep is what failed in practice).
- **D12 `open_project` opens a project, never closes one** (user request: tools needing an
  open project made the agent ask the user to open it). It uses the existing
  `multiboard_document` open (`WorkspaceManager:OpenObject`, `ObjectKind=Project`), leaves an
  open project (also a subproject of an open `.PrjMbd`) as it is, and opens a `.PrjHar` /
  `.PrjPcb` that a `.PrjMbd` in its folder or up to two folders above lists through that
  `.PrjMbd`: opened alone, Altium puts a child at the top level outside its multi-board project
  (HANDOVER_LOG session 22). Live-checked on a scratch harness project. Not done: closing
  (closing a child subproject closes its whole `.PrjMbd`; the user closes projects).

### D1-D12 rechecked on Altium 26.12.2 (2026-12-14, before the user's review)

Static: the decompiled 26.12 code against 26.7. Live: scratch harness project.

| Decision | Concern on 26.12 |
|---|---|
| D1, D11 | Unchanged: `SchDataParameter.UpdateOwner` still drops `Description` on an owner that is no description owner; coverings and layout labels are none |
| D2 | Holds. None of the four layout ERC checks reads a parameter; live: a parameter-only edit (covering Comment + a parameter, no reload), then a compile in Altium: 0 violations; both values survive a later reload |
| D3 | Holds: same `Rt_` members; live: `rerender_views="all"` re-rendered 3 views, pins re-synced, bundle check matches |
| D4, D7 | Python choices, no Altium dependency |
| D5 | Same `Rt_` members (`GetState_SchComment` / `SchDesignator`, `SetState_IsHidden`) |
| D6, D8 | D8 still needed, live: an open document is not found by its forward-slash path (`Client.GetDocumentByPath`; case does not matter). D6 is our own Pascal guard |
| D9 | Holds: our own repair logic; the connection point interfaces are unchanged |
| D10 | Still needed: matching by `WiringDiagramOriginId` and remove + re-create of an unmatched object unchanged; the component update action changed (cavity data, default views) |
| D12 | Native, not settled statically; the behaviour (open a child through its `.PrjMbd`) is safe on either build. Not probed live (it leaves a scratch multi-board project for the user to close) |

### 2026-12-14, Altium 26.12.2 review (D13-D20 reviewed and accepted by the user on 2026-12-14)

Review method and findings: `.agents/skills/altium-mcp-development/references/altium-upgrade.md`.

- **D13 A running Altium wins over the saved `altium_exe_path`** when the two differ
  (`altium_install.running_instead_of`, `AltiumConfig.discover_altium`, saved to `config.json`).
  An update into a new folder leaves the old `X2.EXE`, which still exists, so the saved path was
  kept and launches would have started a second, older Altium. Alternatives not taken: the newest
  registered build always (overrides a hand-picked older install even when that one runs);
  in memory only (the next launch with no Altium running would start the old build again).
- **D14 `parse_ldrdoc` routes wires exactly as Altium does** (user, 2026-12-14: mirror 26.12
  exactly, and make sure every bundle's wire assignment is right whatever the mirror says).
  `harness_routing.py` ports `HarnessBundlesContentCollector`, `HarnessBundlesSubLinesContentCollector`
  and `HarnessBundlesRoute` step for step, in Altium's order (pins held by several points,
  single-bundle routes inside one point, cables first, splice neighbours, twist / shield
  partners incl. same-designator ones, shield-pin wires, hand-assigned bundles, length then
  document-index tie-break, duplicate routes kept as `MultiMapFast` keeps them). It replaced the
  shortest-path mirror, which since 26.7 had missed Altium's rule that a wire with both ends in
  one connection point runs through one adjacent bundle: on a real layout 14 short jumpers
  (fixed lengths, so no length changed) were missing from a bundle. Verified on all 8 real
  layouts (78 bundles) against Altium's own content. Route enumeration is capped at
  `ROUTE_LIMIT` (500 000; Altium has none) with a `route_warning`.
- **D15 Covering type / closure and free view rotation are written through the 26.12 script
  setters, refused on older builds** (user, 2026-12-14: check the version for every tool or
  option an older build does not support) (`COVTYPE` / `VIEWANGLE` records; version from X2.EXE's
  version resource, `altium_install.exe_version`). An unknown member would pause the bridge
  script mid-edit. "brush" (type 0) is not offered: 0 is not stored, and Altium loads a covering
  without a type as tubing or braiding. Verified live on a scratch layout (saved file re-read).
- **D16 A view turned by a free angle gets no `content_half`** (the picture's extent inside its
  box is not modelled for non-quarter turns); `harness_flat_layout` and the drawing review then
  use the whole box. A free angle rounds to the nearest quarter turn for the rest.

- **D17 `ALTIUM_MCP_EXE` pins the Altium build** (user request, 2026-12-14: change the path in
  the MCP configuration, not in code or `config.json`). The executable or its install folder; it
  wins over `config.json` and over a running Altium of another install (an explicit choice), is
  never saved, and is read again before every command. A value naming no `X2.EXE` is logged and
  reported (`altium_exe_env_problem`) and discovery carries on. Named like `ALTIUM_MCP_HOME` /
  `ALTIUM_MCP_TRANSPORT`. Alternative not taken: refusing every command while the variable is
  wrong (a typo would block the server; the status names it instead).

- **D18 Every layout save is checked against Altium's own bundle content** (D14, user
  requirement): `edit_harness_layout` and `import_harness_changes` end with the read-only bridge
  command `layout_bundle_content` (per bundle: `GetBundleContent` lines and their wires) and
  compare it with the saved file (`bundle_check`); a mismatch fails the call. Also a tool,
  `check_harness_bundles`. Costs one more bridge run per call (0.4 s through the pump). A
  closed layout is opened and closed again, never saved. Alternative not taken: trusting the
  port alone (it was wrong twice before).
- **D19 One version gate for features newer builds added** (D15): `harness_tools.MIN_ALTIUM`
  maps spec records / bridge commands to the oldest Altium that has their script API;
  `altium_too_old` refuses them before anything is sent (version from X2.EXE; unreadable =
  tried). New 26.12-only features register there.
- **D20 Snapped layout labels warn** (26.10+): moving or turning a label snapped to a bundle, or
  editing a bundle that carries snapped labels, adds a warning; Altium keeps such labels on
  their bundle and snapping is not script-callable (no `Rt_` member).

### 2026-12-14, new machine

- **D21 `import_harness_changes` gives a Draftsman drawing's project a default `.BomDoc`
  first** (user, 2026-12-14: add a BOM document with Altium's default settings and tell the
  user; replaces the agent's first version, which refused the import). When the `.PrjHar`
  beside the drawing that lists it lists no `.BomDoc` (`_drawing_without_bom`), the bridge
  command `new_bom_document` creates `<project>.BomDoc` as File > New > ActiveBOM does
  (`Client.OpenNewDocument('BOM', ...)`, `SetFileName`, save, close) and adds it to the
  project, which Altium saves (`AddDocumentToProject`: refused when the project has unsaved
  changes); a file of that name already on disk is added as it is. The result carries
  `bom_document_added` with a note for the user; a failure stops that drawing before any import
  is sent. Why: without a BOM document Draftsman stops the import at a modal box per view and
  table and the executor wedges (failed approaches, first entry). Verified live on 26.12 on a
  scratch project: BOM created and listed, import saved, no box.

### 2026-12-14, Next Steps work (taken by the agent: UNREVIEWED)

- **D22 An empty database value is handled by the DbLib's own field options** (revised the same
  night after the documentation check below; first version in `HANDOVER_LOG.md`, 2026-12-14
  night). `sync_harness_library` follows what Altium documents for Update Parameters From
  Database: per column, the `.DbLib`'s Remove From Design ("only if blank in database"
  deletes, `emptied_parameters_deleted`; "Do not remove" keeps the parameter and, with Update
  Values on, blanks its value, `emptied_parameters_blanked`), Update Values "Do not update"
  (an object's value is left as it is) and Add To Design "Do not add" (no parameter is added
  that the object lacks; both `held_by_field_options`). Read from `[FieldMap<n>]` `Options`,
  "Default" (0) meaning the file's `[DatabaseLinks]` `AddMode` / `RemoveMode` / `UpdateMode`
  (`RT_Workspace.TParameter*Mode`); a key missing everywhere, and a single CSV without a
  `.DbLib`, behave as before (update, add, remove if blank). On wires, connectors, coverings
  and layout labels; cavity parts are replaced whole. Comment, Description and the built-in
  wire properties are never blanked or deleted for being empty; an emptied stripe colour is
  deleted, as Altium removes the parameter for an empty colour name (D26). Live on 26.12
  (scratch wiring diagram, scratch `.DbLib` with "Do not remove" and one field "only if
  blank"): the blanked parameter saved with an empty value, the other deleted, the stripe set.
  Alternative not taken: always deleting (the first version; it overrode a library set to
  keep blank parameters).
- **D23 A covering on bundles drawn in the same `edit_harness_layout` call is sent once more
  after the reload** (`after_reload_records`, result `coverings_refreshed`), and a covering whose
  bundles change keeps the offset the call does not give. Live on 26.12: before, the covering's
  stored length left out the new bundles (they reach their connection points only on load) and
  an existing start offset was reset to 0 by the item change. The 2026-12-09 report (items lost
  on a real 26.7 layout) did not reproduce on 26.12. Alternative not taken: refusing such a call
  (two calls for one edit).
- **D24 Old pump builds are pruned**: `build_pump` keeps the current build and the 3 used last
  (`PUMP_BUILDS_KEPT`; another server process may run an older one) in `bridge/pump/`, folders
  named by 12 hex digits only; others (prototypes, a user's) are never touched.
- **D25 WPF "Error" boxes are closed like Altium's other error boxes** (user, 2026-12-15: yes,
  as the server already closes Altium's Error / Information boxes, so this is not its only
  "GUI clicker"; first version, named only, in `HANDOVER_LOG.md` 2026-12-15).
  `sandbox.Dialog.is_error_box` counts a WPF window (`HwndWrapper[X2.EXE;;...]`) titled "Error"
  (Draftsman's / ActiveBOM's "Missing ActiveBom document" boxes), so the sandbox recovery, the
  sandbox run loop and helper runs close it (WM_CLOSE, picture saved first where the caller
  snapshots). WPF windows with another title ("Unsaved Changes", panels) are never touched; the
  dialog pre-check names an "Error" one as one the recovery closes. Unit-tested; not yet seen
  live on a real box (raising one needs a Draftsman update without a `.BomDoc`, which D21 now
  prevents).

- **D26 Wire stripe colours come from database columns named as Altium names them**
  (`Secondary Color`, `Tertiary Color`; `SCHInterfaces.Consts`): `sync_harness_library` copies
  them as parameters (Altium draws a stripe only while the wire carries the parameter,
  `HarnessWire.SetPart`) and sets the stripe drawing colours from them (`WIRECOLOR` record,
  `SetState_SecondaryColor` / `SetState_TertiaryColor`, script members since 26.7, so no
  version gate); `add_harness_wiring` takes `tcolor_secondary` / `tcolor_tertiary`. Names are
  mapped like Color (`color_map`). Both names count as built-in wire properties (never stale).
  Verified live on 26.12: parameter and `SecondaryColor` saved (the drawing not seen: the
  workstation was locked). Alternative not taken: splitting a Color value such as "Red/White"
  (Altium shows Color, Secondary and Tertiary joined by "/", so the primary would read twice).
- **D27 `get_screenshot` refuses while the workstation is locked**: Windows 10/11 draw the lock
  screen on the user's own desktop (input desktop still "Default", WTS reported the session
  unlocked, `SwitchDesktop` succeeded: all measured on a locked Windows 11 session), so the
  capture returned the lock screen as if it were Altium. The test: explorer's full-screen
  `LockScreenBackstopFrame` window is visible, or the input desktop is not "Default" or cannot
  be opened. Not yet checked on an unlocked session (the window may exist hidden: only a
  visible one refuses).
- **D28 `flat_layout` keeps a note or picture off its own connector's picture and texts**: a
  cluster used to skip every box of the connector it travels with, so a note could end on that
  connector's comment (seen live, 2026-12-14). Only the places the connector reserved for its
  own clusters are skipped now; a cluster lying on the picture from the start is a backdrop
  and stays, as before.
- **D29 Moving a connector drags the wires on its pins** (`add_harness_wiring` `connectors`):
  the bridge moves a connector with `MoveByXY`, which left every wire end on its pins where it
  was, off the pins, and the saved sheet lost those attachments (found live 2026-12-14 on a
  multi-part connector: 16 wires detached). The tool now reroutes, in the same call, each wire
  with an end on a pin of a moved connector or part: that end moves with it, the rest stays,
  as Altium's drag does (an end segment may turn diagonal; the routing procedure re-routes
  it). Not for wires the call places, reroutes or removes; `"drag_wires": False` keeps the old
  behaviour; a wire whose designator is not unique on the sheet is listed under
  `wires_not_dragged` (`REROUTE` finds wires by designator). Verified live: 16 wires followed,
  attachments and UniqueIDs unchanged, and moving back restored the sheet exactly.
  Alternative not taken: moving the wire ends in the script (the Python reader already knows
  each wire's pin, and the reroute record is verified).

### 2026-12-15 (D30, D31: the user's decisions; D32-D34 taken by the agent: UNREVIEWED)

- **D30 `get_harness_data` reports sheet coordinates in mils** (user, 2026-12-15: switch, fix
  the callers, no regressions). The read tool gave Altium's DXP units (1 = 10 mils) while the
  write tools (`add_harness_wiring`, `edit_harness_layout`) and `get_screenshot`'s zoom take
  mils, so every caller had to multiply by 10, and a forgotten or doubled factor put wires and
  texts in the wrong place. The parsers keep DXP units, as the files store them, because the
  checks, router and layout code work in those; `get_harness_data` converts its answer last,
  from an explicit per-object list of coordinate keys (`harness_units.COORDINATE_KEYS`).
  Lengths (mils and mm), `objects_in_region` (already mils), angles, zooms, size codes and
  colours stay as they are; values stay exact (an int when whole, else 4 decimals). Not
  taken: converting inside the parsers (changes every internal consumer), a blind "multiply
  every number" (would scale lengths, zooms and size codes). The generic tools' harness
  fallbacks (`get_project_components`, `get_component_data`, `get_schematic_data`,
  `get_component_pins` on a `.PrjHar` / `.WirDoc`) still report DXP units: they imitate the
  schematic tools' formats. Callers that multiplied by 10 are now 10x off.
- **D31 `render_harness_drawing` falls back to `PcbDrawing:ExportToBitmap`** (route now the
  SVG export, the bitmap on request only: D39) (user,
  2026-12-15: the agent's recommendation) when the project has no Publish container for the
  drawing and none is named (`method="auto"`, the default; `"pdf"` never falls back,
  `"bitmap"` skips the OutJob). Bridge command `export_drawing_bitmap`: shows the drawing
  (opens it when closed), sends `PcbDrawing:ExportToBitmap` with `Client.SendMessage`, shows
  the document that had focus again (`focus_restored`); the pages are cut like the PDF's.
  It draws the drawing as Altium holds it (unsaved changes included), and Altium scales each
  page to min(MaxWidth / width, MaxHeight / height) (`BitmapExportingService.SaveToBitmap`),
  so the tool sends both, sized for the asked resolution (an area of 200 mm at 1600 px: the
  page at 3200 px wide). Verified live on 26.12: fallback, area crop at 203 dpi, focus back
  on the wiring diagram, drawing unmodified. Alternatives not taken: replacing the OutJob PDF
  (the export makes the drawing Altium's active tab for a moment; the PDF route never does),
  not using it (no render at all without an OutJob).
- **D32 A drawing opened for an export stays open**: on 2026-12-15 Altium crashed (access
  violation in the display driver, `nvwgf2umx.dll`) at `Client.CloseDocument` right after two
  exports of a just-opened drawing in one sandbox run; three bridge runs had opened, exported
  and closed without harm. The result says `opened_and_left_open`. Alternative not taken:
  closing after `PcbDrawing:WaitForRenderIdle` (unproven, and a crash loses the user's open
  projects). **Second crash, without a close** (2026-12-15 09:10): two bridge exports of the
  same open drawing two minutes apart (`render_harness_drawing(method="bitmap")`, page 2,
  then an area: pages 2484 px wide); the second wrote all its pages, then Altium hung and
  died 46 s later in the same driver (`nvwgf2umx.dll`, c0000005). Two failed `get_screenshot`
  attempts had shown the drawing between the two. So the export itself, repeated in one
  Altium session, is the likely trigger, not the close. Open: whether the bitmap fallback
  stays automatic (Waiting on the user in HANDOVER).
- **D33 Nothing is sent to Altium after it exited**: every `X2.EXE -R...` (EditScript:Stop,
  the recovery's probe run) starts a new, empty Altium when none runs, so after the crash
  above the recovery hid the crash and left the user an Altium without their projects.
  `Sandbox.recover` / `stop_debugger` / `probe` and `AltiumBridge.stop_script_debugger` now
  send nothing when no X2.EXE runs (`altium_exited` in the result), and `run_altium_script`
  notices the X2.EXE it ran in ending mid-run and fails at once with "Altium exited during the
  run". An unknown process list counts as running (old behaviour).
- **D34 No-connects on a moved connector's pins move with it** (extends D29): seen live on
  2026-12-15, `connectors` moved a connector and left its six no-connects where its pins had
  been. `_dragged_no_connects` sends a `MOVEOBJ` per no-connect whose location is a moved
  pin's hot end (`MoveSheetObject` now takes harness no-connects, ObjectId 94, move only);
  result `no_connects_dragged`. `"drag_wires": False` keeps them too. Verified live: 6
  no-connects followed, saved on the pins.

### 2026-12-15, Draftsman API (user: transition the Draftsman tooling; D35-D39 taken by the agent: UNREVIEWED)

- **D35 `get_harness_drawing_data(live=True)` checks the saved file against Altium**: bridge
  command `drawing_items` reads the drawing's own items (ids from the file reader; template
  items carry no flag in the API) through `DraftsmanServer`, late bound; nothing is opened.
  `altium_check` lists per item what differs (page, position, size when both give one,
  title, a component view's designator / side, a connection table's component, a text's
  text), items Altium lacks, unequal totals, and Altium's modified flag. The file reader
  stays the source of the review (it works without Altium, on closed files, and holds what
  the API lacks). Verified live: 17 items matched; an item moved through the API was named.
- **D36 `edit_harness_drawing` lets Altium apply `move_item` / `set_text` on an open
  drawing** (`route="auto"`, default; `"file"` forces the file edit, `"altium"` refuses when
  the API cannot): when the drawing is open, has no unsaved changes, is in mm
  (`MeasurementSystemV2` 0) and every operation is one of those two, the operations are
  resolved in memory as before (validation, `clear` search), then bridge command
  `drawing_edit` sets them with `SetState_Location` / `SetState_Text`, marks the drawing
  modified (the setters do not) and saves it with `DoFileSave('')`; the result carries
  `altium_check`. Nothing is closed or reloaded (the file route closes and reopens the
  drawing). Verified live on 26.12: a move and a text with `|` and a non-ASCII letter saved,
  read back from the file, drawn by Altium. Alternatives not taken: the API for
  `set_component_view` (its designator / side setters refresh nothing, the old projection
  would stay), keeping every edit on the file route.
- **D37 `refresh_template` re-applies a sheet template through Altium only**: the
  `edit_harness_drawing` operation `{pages?, template?}` (default every page, each with its
  own template file) becomes `TEMPLATE|page|path` records of `drawing_edit`:
  `DocumentPage.SetState_Template` -> `TemplateService.ApplySheetTemplateToPage` clears the
  page's template items, clones the template's first page's items in (new ids) and merges
  the template's parameters (`SmartCopyParameterList`, existing values kept). It keeps the
  page's template path and size and silently does nothing for a missing file (the tool
  checks the file first); the file route refuses it. `set_template` stays the path-only
  file edit. Verified live on 26.12 with a scratch copy of a template: 155 template items
  re-created, the page's path kept, saved, file and Altium matching. Alternative not taken:
  rebuilding template items in the file (copying Altium's clone and parameter merge).
- **D38 The Altium route takes every unit and three more operations** (2026-12-15):
  - Units: the API reads and writes in the drawing's `MeasurementSystem`
    (`DrawingDocumentItemAdapter.UnitsToPoints` / `PointsToValue`; mm, mil, in, cm, m, ft;
    `MeasurementSystemV2` in the file, else the older `MeasurementSystem` Metric / Imperial /
    Inches, else mm, as Draftsman loads it). `draftsman_live.drawing_unit` reads it;
    `drawing_edit` records carry positions in that unit (9 decimals) and `altium_check`
    converts Altium's values to mm. The file stores 1/96 inch whatever the unit. Verified
    live: a scratch copy set to mil matched the file on all 17 items.
  - New operations, both routes (file edit when the drawing is closed):
    `set_table_component` (a connection table's connector, `""` for all;
    `ConnectionTable.SetState_Component`), `set_view_options` (a layout / wiring view's
    `ShowBorder`, `AutoSize`), `set_note_text` (a note's element, 1-based;
    `NoteItem.SetState_ElementText`). The review now lists views' `show_border` /
    `auto_size` and a note's `notes`, and `altium_check` compares them (line breaks
    normalised: the bridge's JSON gives CRLF as `\n`). The GUI's property panel sets the same
    model properties (`ExecutePropertyChangeCommand`). Verified live on 26.12: the three in
    one call saved, file and Altium matching; the retargeted table drew the other
    connector's rows at once. The border was not checked by eye (the export that would have
    shown it crashed Altium, D32).
  - Not taken: BOM data source / view mode and a component view's designator / side through
    the API (their setters refresh nothing, `UpdateBoardInformation` never runs with a UI).
- **D39 `render_harness_drawing` falls back to the SVG export, the bitmap only on request**
  (2026-12-15; the user approved making the bitmap opt-in and one SVG test; the SVG fallback
  is the agent's, UNREVIEWED). Changes D31's route, not its intent (a picture without an
  OutJob). `method="auto"` without a container now uses `PcbDrawing:ExportToSvg` (same bridge
  command, `format: svg`; no size parameters): Altium writes every page, the tool draws the
  pages asked for with resvg (`resvg-py`, new dependency, MIT, local wheels) at the width
  `bitmap_export_width` gives, then crops as before. `"svg"` asks for it directly;
  `"bitmap"` only on request. Why: the bitmap leaves layout and component views empty
  (its WPF context counts as a screen, and Draftsman skips board views there while drawing
  them with DirectX), and two bitmap runs crashed Altium (D32). The SVG context is neither
  screen nor WPF: board views come out as geometry with their pictures. Verified live on
  26.12: three SVG exports of the scratch drawing, no crash; the layout view, the rear view,
  the tables and the D38 border all drawn; page 2 in 2.9 s at 1600 px. It still makes the
  drawing Altium's active tab (the D3D11 view is shown), so a crash cannot be ruled out.
  Alternatives not taken: no fallback (no picture without an OutJob), a temporary OutJob
  (changes the project), CairoSVG (needs the Cairo DLL on Windows), PyMuPDF (AGPL).

### 2026-12-15, API cross-checks of the file readers (user: continue with the 26.12 API; D40-D41 taken by the agent: UNREVIEWED)

- **D40 `check_harness_bundles` also compares every routed wire's length with Altium's**
  (2026-12-15, agent, UNREVIEWED). Bridge command `layout_bundle_content` now also returns,
  per wire of each bundle's content, `ISch_HarnessWireData.GetState_TotalLength` (what the
  BOM and Draftsman's wiring list print: route + offset, user or MCAD length by length
  type) and `GetState_AutogeneratedLength` (the route length; a runtime value Altium sets
  while it collects bundle content, never saved). `harness_layout.compare_wire_lengths`
  compares both, in internal units, with `parse_ldrdoc`'s `routed_length` / `length`;
  differences join the bundle `mismatches`, so `edit_harness_layout` and
  `import_harness_changes` flag them too. First run found a reader bug, fixed: route
  lengths summed `int(mils * 10000)` per bundle, losing a unit to float error (1-2 units,
  1e-4 mil). Verified live on 26.12: 8 real layout drawings, 138 wires, all equal.
  Alternatives not taken: a separate tool (the bundle check already opens the drawing and
  collects the content), a tolerance instead of the rounding fix.
- **D41 `check_harness_wiring(altium_check=True)` compares each wire's end pins with
  Altium's harness compile** (2026-12-15, agent, UNREVIEWED). New read-only bridge command
  `harness_wire_pins`: compiles the sheet (`IDocument.DM_Compile`: a project compile skips
  documents once the project counts as compiled, and harness documents then report 0
  nets) and lists `DM_Nets`. In a harness document these are one net per wire, named after
  it, holding the component pins its ends are attached to (`DM_Part.DM_PhysicalDesignator`
  + `DM_Id`; `DM_PinNumber` / `DM_NetName` are empty there); `DM_HarnessNets` (layout
  drawings) are the same per wire, and `DM_HarnessWiringDiagramFlattened` holds components
  but no nets. So Altium has no merged harness net to check `harness_parser`'s net tracing
  against; what it can check is the input of that tracing, which pins each wire reaches.
  The parser now records them (`end_pins` on each wire: by attachment, else on a pin's hot
  end), so a wire lying on a hot end without being attached shows up. Opt-in (default
  False) so the check stays file-only by default. Verified live on 26.12: 12 real wiring
  diagrams, 166 wires, all equal. Merged nets across splices and harnesses: the multi-board
  probe (plan doc, item 1).

### 2026-12-21, layout connectors' wire side (user: add a wire-side check to altium-mcp; D42 shaped by the user's request, D43 the user's)

- **D42 A layout connector's wire side comes from its part, and every layout result checks it**
  (2026-12-21, user request, details by the agent, UNREVIEWED). A layout connected the wrong
  face of three connectors to their bundles (each a quarter turn off) and no check saw it:
  `flat_layout` only keeps the body beyond the connection point. Nothing in the file says
  which face is the wire side, so it comes from the part: a database library column
  (default `Layout Wire Side`, values `+X` / `-X` / `+Y` / `-Y`: the direction in the
  physical view picture at orientation 0), or `wire_sides` per call (designator or part
  number). `harness_wire_side.py` (pure geometry) compares it, turned as Altium draws the
  picture, with the direction the connector's bundle leaves its connection point.
  `get_harness_data` (layouts), `edit_harness_layout` and `import_harness_changes` report
  `wire_side_check`; a connector the call placed or turned facing away fails
  `edit_harness_layout`, any other is a warning. `flat_layout` turns connectors with a known
  wire side to face their bundle, the body straight behind the point. Picture turn (26.12):
  `GeneratePhysicalView` never mirrors the bitmap; a mirrored connector's picture turns
  clockwise with its orientation (a plug at 270 mirrored drew its wire side up, at 180
  mirrored left), so `flat_layout`'s orientation for a mirrored connector now changes by
  -90 per quarter turn of its body (it turned picture and body opposite ways before).
  Verified on a scratch copy: P1 turned 90 failed the call with orientation 0 as the fix;
  `flat_layout` restored every orientation; 2 real layouts read from the library column,
  8 connectors, all facing. Alternatives not taken: a check of the body offset only (a
  connector a quarter turn off passes it), a wire side derived from the 3D model (the
  footprint's top view does not show which face takes the wires reliably).
- **D43 `edit_harness_drawing` `set_layout_source` re-points a drawing at a moved layout**
  (2026-12-21, user, UNREVIEWED in detail). Every Draftsman item stores its layout's full
  path (`BoardSourceName`, with an XML namespace on some items; a layout view also as
  `SourceDocumentName`); a moved project leaves the old one. Altium still finds the layout
  through the project, but the review could not map the layout view. The operation
  replaces only the element text (`_set_child` rewrites the element and would drop the
  namespace), every stored `.LdrDoc` path that differs, or those equal to `from`. Verified
  on a scratch copy and a real drawing (11 items), review maps the layout view again.

### 2026-12-21, upstream v0.8.1 merge (user: merge upstream, upstream's version wherever possible; merge with D44, D45 accepted by the user on 2026-12-22)

Review of the merge: [`UPSTREAM_SYNC_2026-12-21.md`](UPSTREAM_SYNC_2026-12-21.md).

- **D44 `get_erc_violations` keeps the harness path and takes upstream's suppressed
  violations** (2026-12-21, agent, UNREVIEWED). Upstream made the tool leave out violations
  a No ERC directive suppresses (`suppressed`, `include_suppressed`) and calls the bridge
  through `_simple_command`; the fork's body answers harness projects from their files plus
  Altium's harness ERC. Kept the fork's body; `include_suppressed` goes to the compile of a
  `.PrjPcb`, and the harness `altium_erc` also reports `suppressed`. Alternative not taken:
  upstream's `_simple_command` body (a harness project would lose its file checks, since a
  compile returns no flattened document for it).
- **D45 The library symbol loader uses `FileNameOf`** (2026-12-21, agent, UNREVIEWED).
  Upstream moved `LibraryPath` / `SourceLibraryName` from `PlaceSchComponent` into
  `LoadLibSymbol`, with `ExtractFileName`; the fork had changed that line to `FileNameOf`
  (`ExtractFileName` splits only at `\`, so `C:/dir/lib.SchLib` gave `/dir/lib.SchLib`).
  Upstream's structure kept, `FileNameOf` in the loader. Alternative not taken: upstream's
  line as is (the `/` path bug again). A small upstream PR.

### 2026-12-22, plan for the 26.8 - 26.12 features (user: list what neither side covers and plan it for subagents; D49, D50, D52, D53 the user's; D46, D47, D51 taken by the agent: UNREVIEWED)

Plan: [`PLAN_ALTIUM_26_12_FEATURES.md`](PLAN_ALTIUM_26_12_FEATURES.md). Nothing implemented.

- **D46 Closed-beta objects are read, reported and protected, not written** (2026-12-22,
  agent, UNREVIEWED; narrowed the same day after the feature gates were traced): dynamic
  symbols, generic components, the native connection table, the cavity library. They sit behind
  closed beta options (`HarnessDesign.DynamicSymbol`, `Harness.ConnectionTable`,
  `EDMS.HarnessEntityModel`) that a user cannot switch on. With the first one off, Altium
  removes records 150 and 152 (not 149 / 151, their schematic-sheet versions) from a harness
  document it loads, so a tool that saves afterwards would make the loss permanent: such a file
  is to be refused unless the caller overrides. Alternatives not taken: tools to place them
  (no user can have the feature without Altium's beta programme); skipping them silently as
  today.
- **D47 Subagents write code and unit tests in worktrees; one lead runs everything live**
  (2026-12-22, agent, UNREVIEWED; the split is the user's request). Packages own their
  files, merge one at a time, and hand the lead a live test script. Altium sees one call at a
  time from one agent, on scratch copies. Alternative not taken: each package tests itself
  live (one Altium, one exchange folder).
- **D48** (PCB rows to upstream): replaced by D49, text in `HANDOVER_LOG.md` (2026-12-22).
- **D49 Scope: all missing harness and multi-board features, no PCB** (2026-12-22, user):
  older gaps count as much as the 26.8 - 26.12 ones; PCB features (rule sets, more than 32
  signal layers, advanced pours) are dropped for now.
- **D50 Defects before features** (2026-12-22, proposed by the agent, accepted by the user): the review found fifteen
  defects in today's tools (plan section 2), some losing data or reporting success wrongly.
  They are the first wave, then reading, then writing. Alternative not taken: fixing each with
  the feature package that touches the same file (wrong answers would stay for longer).
- **D51 One skill for release reviews** (2026-12-22, user asked for a skill and helper scripts;
  the split is the agent's, UNREVIEWED): `altium-release-review` holds the procedure and the
  documentation, decompile, option and script-name helpers; findings stay in
  `altium-mcp-development/references/altium-upgrade.md`. Documentation text and decompiled code
  stay outside the repository. Altium's printer-friendly pages are not used by the script:
  `robots.txt` closes them and the site answers with a bot challenge.
- **D52 Multi-board = system block diagram and kit BOM; no 3D assembly for now** (2026-12-22,
  user): the schematic shows the system, and the BOM lists harnesses, sensors and controllers.
  The physical assembly, Altium's multi-board checks and the out-of-date comparison (PCB modules
  only) are kept as ideas (plan section 7). A kit BOM tool of our own is added, since Altium's
  system BOM leaves out Custom Parts.
- **D53 Direct edits of Altium files: possible, never first** (2026-12-22, user): not where Altium
  has built-in support for the same feature, and only when it is certain that the edit is valid
  and cannot break the file. Kept for later; the conditions are in the plan, section 7.

### 2026-12-22, feature plan implementation (user: implement waves 1 to 3; decisions taken by the agent: UNREVIEWED)

One entry per package of [`PLAN_ALTIUM_26_12_FEATURES.md`](PLAN_ALTIUM_26_12_FEATURES.md), section 4.

- **D54 Multi-board connections without connection entries (P4)**: a direct, wire or wire group
  connection lists the two block entries in `ends`, and `mated_to` of each names the other block
  entry; `traced: false` says that nets are not followed through it. Not taken: a connection
  name in `mated_to` (there is no connection entry to name). `harness_not_linked` stays as an
  info with a text that no longer advises what only a closed beta can do; not taken: dropping it.
  A net that leaves through a System Entry is no `single_device_net`.
- **D56 Copying a drawing item between drawings or pages (P3)**: line, fill, font and arrow styles
  are mapped to an equal style of the target, or their definition is added; not taken: refusing
  when the style is missing (copies between differing drawings would fail). A callout, dimension or
  detail view whose view has no single match on the target page (same source file, connector and side)
  is refused; not taken: dropping the link, or matching by designator only (wrong part). Copied
  notes get new element ids where the target has them already, a split BOM's page group a free
  number. A copy with board region fills is refused. That Draftsman draws added style definitions
  is not tested live yet.
- **D57 Output jobs are checked on disk (P5, `output_check.py`)**: a generated-files container that
  wrote nothing is a failure, but only where Altium's code settles which folder it writes to
  (release managed, or a plain base path); a time stamp, a missing key, an archive or copy output
  and a shared folder give `output_verified: false`. Not taken: never failing. Altium's own
  "Status Report.Txt" does not count as an output. Locked reports refuse the run only in a
  container's own folder; not taken: checking the whole project output folder (an unrelated open
  workbook would block it). The folder rules come from decompiled code, not from a live run.
- **D58 Strip and pull-off lengths follow the cavity (P1)**: a new crimp takes them from the old
  crimp, else from the pin; the caller's values win; an emptied cavity gets them on the pin. Not
  taken: dropping them there, as Altium does. A length that is not an integer in internal units
  is refused (converting units is W3). An integer length column of the library wins over the
  typed value. The two are never stale parameters.
- **D59 PartNumber decides the library row of a placed part (P1)**: `csv_dblib.py` reads the DbLib's
  key and field mappings as `dblib.py` does, but an object's `PartNumber`, first in its own Source
  Table, comes before the key's parameter; the latter counts only where PartNumber is ordinary data.
  Not taken: always the key's parameter, as Altium does (it would undo a PartNumber changed by hand).
  A parameter named like an excluded (`[None]`) column is reported as stale, not deleted.
- **D60 A save counts only when Altium says so (P1, P2; F10)**: `DoFileSave` returned True and the
  document is no longer modified (probed live 2026-12-22: True, file written). `view_only` names a
  project in view-only mode; that branch cannot be provoked on a licensed seat.
- **D61 A split connector keeps its split (P2, `harness_layout_pins.py`)**: which pins each
  connection point holds is remembered from the saved file by part, display mode and designator
  and given back after renders and imports. Not taken: a script variable (lost on the project
  reload). A split whose pin ids are already dead in the file stays unassigned and is reported;
  not taken: all pins on the first point. A connector held in part keeps only its held pins
  after a render, as in Altium's import. `pins` of a point is exact: it takes pins from other
  points; not taken: only adding. Moving a split connector moves all points that hold only it.
- **D62 Tests cannot reach Altium**: an audit hook in `tests/conftest.py` stops any start of X2.EXE and
  any write to the exchange folder unless `ALTIUM_INTEGRATION=1`. Reason: a test that mocked
  `execute_command` instead of `_execute_command_locked` drew into a running Altium (2026-12-22;
  only its own synthetic sheets). Not taken: relying on the rule in the skill.
- **D63 Multi-board nets, pin by pin (P9)**: one net name joins pins only inside one PCB module, not
  across boards, Custom Parts or a module that is itself a multi-board project; not taken: joining by
  name everywhere (each board has its own GND). A wire that ends nowhere is judged before that join,
  and pads that share a number count as one place. A connection without stored pin pairs makes the net
  `not_followed`, not a `single_device_net`. An unmatched harness is not traced through the
  schematic's own connections. In a merged entry repeated pins are named `<component>-<pin>`; its
  harness is not traced (`merged_entry_not_traced`).
- **D64 HarnessDesignator beats part numbers (P9)**: it is the link Altium itself keeps. Two projects
  with one designator, or part numbers that fit another project better, are issues; not taken: letting
  the part numbers win silently.
- **D65 Intended connections and broken wires (P6, `harness_connections.py`)**: a logical signal counts
  as wired through stored attachments only, as in Altium; `joined_otherwise` marks a wire that merely
  lies there; not taken: accepting the position. Segments of a broken wire: a parameter only some
  segments have is no difference, an empty text ("*") equals a missing one. A net through a tap takes
  the name of the wire running through; not taken: calling different names an issue. The issues use
  Altium's default levels, not the project's.
- **D66 No save of a document with closed-beta objects (P6, P7b)**: every tool that saves a wiring
  diagram or a layout drawing refuses it unless `allow_closed_beta_loss=True`, because Altium drops
  the objects on load and an import cannot bring them back. An import of several drawings starts none
  while one holds any; the description refresh skips such a drawing with an error. Not taken: only
  reporting them; importing the other drawings. The guard reads the file only, so a user with
  Altium's beta feature on must pass the argument too.
- **D67 A layout drawing says whether it is out of date (P7, `harness_sync.py`)**: the saved files are
  compared by the rules of Altium's own import; `null` with a reason when it cannot be told. Connectors
  whose pins a rendered view replaced are listed (`connectors_with_renewed_pins`), not counted, though
  an import would update them; not taken: counting them (every view render would flag the drawing).
  After an import it decides the repeat and the failure too (D98).
- **D68 Stored 3D models of a layout: warn, not refuse (P7)**: a save may drop them, and the server
  cannot read Altium's option. Not taken: refusing (it would block every edit of such a drawing).
- **D69 Switched-off checks (P10, `erc_modes.py`)**: read from the saved project file, not through
  `DM_ErrorLevels` (a kind an older Altium lacks could stop the script). Checks off by Altium's default
  are in the list, last, but cause no note; not taken: hiding them. Three net checks follow the
  connection matrix, so they are listed "by connection" and single pairs in `connections_off`. A file
  without a `[Design]` section is no project file: modes unknown. The modified flag is read before the
  compile, which can set it itself. Seven kinds nothing in Altium checks any more are left out.
- **D70 A drawing says whether it is out of date (P8, `harness_drawing_sync.py`)**: judged on the data
  each table prints, shown columns only; not taken: all stored data (it would flag changes no sheet
  shows). A shown column that cannot be judged is named in `not_compared`. The layout compared is
  the drawing's own source document; not taken: a file of the same name beside it. A typed-over
  dimension is an info, since it may be deliberate; a lost anchor is a warning.
- **D71 Pins are grouped by connection (P6b, `harness_connections.py`)**: unnamed wires (comment `*`) are
  nets of their own, labelled with their wire's designator. Two separate wires of one real name stay one
  net: our convention, Altium's compile has one net per wire (D41); not taken: splitting them, which
  would change every existing result.
- **D72 Parts of one connector (P6b)**: same designator, library symbol and source library, each part
  once. Different connectors with one designator are an error and none is traced; not taken: the first
  one (a guess would give wrong device pins).
- **D73 Kit BOM quantities are never guessed (P9b, `kit_bom.py`)**: a project is settled by
  `harness_map`, then the schematic's link, `HarnessDesignator`, part numbers; a part-number match that
  fits only in part gives null. A number the caller gives is used even when it contradicts the schematic,
  with an issue. Not taken: 0 or 1 for a harness no connection uses.
- **D74 Devices in a kit BOM (P9b)**: counted together by part number only; not taken: by identical
  connectors (two sensors can share one). A linked component names the device only when its library row
  says it is a BOM part. A cable replaces its wires and is as long as its longest wire, as in Altium.
- **D75 `get_kit_bom` is not marked read-only (P9b)**: it can write a CSV, and clients may approve
  read-only tools unasked. It writes only to the path given and replaces only its own files.
- **D76 A report stays on its BOM document (P15)**: a BOM output whose source is a BOM document and that
  has no General item takes columns, grouping, sorting, filter and quantity from there; any BOM edit
  would end that, so it is refused unless `replace_bom_document_settings`. Not taken: editing with a note.
- **D77 Output job edits name every side effect (P15)**: a folder on a release managed container turns
  release managed off (Altium ignores the folder otherwise); a variant for one output gives the others
  the variant the file had. Refused: a variant when the scope comes from the project configuration, a file
  name with one PDF per output. A column Altium does not know is refused unless `allow_unknown`: an
  OutJob cannot list the parameters of a design.
- **D78 Termination lengths (P11)**: a plain number is mm (not taken: mils, like coordinates). Lengths of
  existing cavities and no-connects have an argument of their own, `termination_lengths` (not taken: a key
  of `component_updates`), and go by the names the call leaves (not taken: refusing every call that also
  renames). In a cavity without a crimp the length goes on the pin, with a warning: no output reads it.
- **D79 A layout's length unit is guarded, not display only (P11)**: Altium compares typed with drawn bundle
  lengths to 0.001 of the document's unit and drops a typed length that is closer. Such a unit is refused
  and the bundles named. A wire Thickness without a unit is refused only while a segment view is shown.
  Not taken: a warning alone.
- **D80 Weave of a covering (P11)**: it is the type `braiding` drawn in the fill colour (decompiled code);
  no `weave` option. The fill of files saved before covering types is reported as Altium loads it.
- **D81 Table columns of a drawing (P12)**: built-in columns are hidden and renamed by caption only (not
  taken: deleting them or changing Name, Altium restores the column or stops reading the list). BOM headers
  are not renamed here: they come from the BOM document's alias. Options shared by a BOM page group change
  on all its tables. A BOM table without stored rows is reported as such, not compared.
- **D82 Title block values of a drawing (P12)**: a parameter with a project or layout value needs
  `override`; "*" counts as no value. Names Altium works out itself are refused: typed, they never show.
- **D83 A callout that would print nothing is refused (P12)**: no BOM row for the connector, or no value for
  the parameter. Way round: fill the library value, then `import_harness_changes`. Not taken: "[N/A]".
- **D84 Limits of a drawing's numbers (P12)**: whole numbers fit Altium's Int32 members, a view scale is
  0.0001 up to 10000.
- **D85 `changed: false` means everything is equal (P13)**: a difference that `compare_harness_versions`
  sees only in the raw records or bytes (sheet size or template, another document of the project) gives
  null with `not_compared` (not taken: true, or silence). A re-saved `.HarDwf`, `.BomDoc` or `.OutJob`
  therefore gives null. Positions and editor settings are no differences.
- **D86 How a comparison pairs objects (P13)**: by UniqueID, then by a designator that is unique on both
  sides when something else agrees too (not taken: by designator alone). An identical part placed anew and
  a wire drawn the other way round are no change. Wiring sheets are compared as one harness, layouts
  drawing by drawing.
- **D87 An output from scratch is made by Altium (P15b)**: `create_output` lets Altium create it in a
  scratch OutJob and copies its keys (not taken: writing default settings of our own). It keeps what Altium
  gives it, `OutputEnabled` 0 and an empty document path; it runs from a container all the same (live
  2026-12-23). A type the tool does not know needs its `category`.
- **D88 An OutJob without a byte order mark is ANSI (P15b)**: Altium reads it so; writing UTF-8 garbled
  accented names. A character outside the code page is refused. A file an older version of the tool wrote in
  UTF-8 is read as Altium reads it: rename the output by its number (not taken: guessing per line).
- **D89 Multi-board export (P14)**: PDF and SVG by Altium's own processes, PNG rendered here from its PDF.
  A document opened for the export stays open (Altium has crashed when one was closed right after an
  export), the focus is given back. SVG of several sheets only warns.
- **D90 Altium's loader as a second reader (P14)**: `check_with_altium` and every
  `edit_multiboard_schematic` compare blocks, entries and connections with it; a difference is reported
  and never undoes an edit. An empty document in Altium means that it cannot load the file: do not save it.
- **D91 A tap has exactly one through wire (P11b)**: the call is refused, nothing written, unless one wire
  runs on past the point; with several Altium takes the first in the file. A sheet with taps is reloaded
  whenever a call changes its wires (undo history lost): Altium links the through wire only on load.
- **D92 Orientation and mirror of a placed connector are states, not steps (P11b)**: wires and no-connects
  follow by default; `drag_wires: false` leaves them and names them in `off_pins`. Mirrored with
  `Mirror(Location)`: setting `IsMirrored` turns only the flag, per the decompiled code.
- **D93 Twists and shields without corners keep their place (P11b)**: only data is written, found by unique
  id. A shared designator is refused unless `unique_id` is given. A repeated designator moves the
  existing mark; a second object of one name: D106.
- **D94 `edit_project_settings` changes one open project or document per call (P10b)**: parameters and check
  modes by name, saved and read back; refused while it has unsaved changes. Setting a check to No Report is
  allowed and warned about. Other changes a save brings are named, not undone.
- **D95 A removed project parameter leaves the file (P10b)**: Altium writes its n parameters into sections 1
  to n and leaves the rest of the old file, so the surplus sections are erased right before the save, only
  when Altium holds exactly the expected parameters. Not taken: erasing after the save (a change from
  outside the open project could raise a prompt).
- **D96 Place of a violation (P10b)**: sheet, kind and object from Altium, the area from the saved sheet by
  unique id; by name only when Altium gives no id. An object that is not on the saved sheet has no place.
- **D97 Folder options that Altium would ignore (P15c)**: `timestamp_folder` true on a release managed
  container is refused (Altium stamps only manually managed folders), and so is turning release managed on
  while it is set, and a time stamp on an absolute path; `name_files_by_output` true also switches a custom file name off (`UseOutputNameForMulti`),
  since Altium takes that name first; false leaves it off. Not taken: turning release managed off without
  being asked.
- **D98 An import is repeated once from disk when the saved layout still differs (FX1)**: Altium can import
  from a wiring diagram it holds in an older state. The saved files decide; the project is reloaded and the
  import run once more, with at most one reload per call. Never while a document or a project file has
  unsaved changes: Altium asks "Save changes?" for a modified project file although `PromptToSave=False` is
  passed, and the script hangs, so `reload_project=true` is refused then as well. A second import that
  changes nothing while the files still differ is reported as a failure (`nothing_to_import`). Not taken:
  success with a warning, which hid the original defect.
- **D99 The drawing check compares what Altium lists (FX1)**: wires inside a cable have no BOM row, the cable
  has; cables of one designator share it. What the layout does not hold is named in `not_compared`, not
  reported as a difference; a parameter deleted from a layout object is therefore only named there.
- **D103 Sheets of a drawing by editing the file (P12b, `harness_drawing_pages.py`)**: size, template and
  template items come from one model sheet; a page written this way equals Altium's own. A moved sheet keeps
  its template. Not the only sheet; own items only with `delete_items`; items other sheets point at never. Not
  taken: `PcbDrawing:AddSheet`, which needs the drawing shown and adds only after the current page.
- **D104 Callouts on a layout view (P12b, `harness_drawing_layout_view.py`)**: tied to a real snap point of the
  object, or to a free point that follows no object; a source that would print "[N/A]" is refused; one target
  for all sources.
- **D100 Parameters of a connection point (P11c)**: read under `parameters`, shown ones also in `texts` with
  their place, as for coverings; its physical model under `views`. Names Altium drops on load are refused.
- **D101 Shields on a connection point (P11c)**: `shields` holds one, `release` takes it off; `objects` refuses
  a shield, and a point that holds one is not deleted. A drain wire whose shield is on no point follows only a
  route shared by all the shield's wires.
- **D102 `edit_harness_layout` refuses unknown keys (P11c)**: a wrong key in an entry was ignored and the call
  reported success.
- **D105 Cable data without corners (P11d)**: a `cables` entry without corners changes only its data, never
  its place. The object is found by unique id, also by the library sync. Not taken: sending the saved corners
  back by name, which moved or stacked the wrong cable (names repeat, corners lie off the grid).
- **D106 Several objects of one designator (P11d)**: cables, twists and shields only, as Altium allows.
  `another: true` places one, `unique_id` names it afterwards; a shared name alone is refused. The BOM has one
  line per designator, so a new object takes over the data of the first, another part is refused, and data
  that differ give a warning.
- **D107 Length unit of a wiring diagram (P11d)**: display only, stored lengths are internal units; no guard,
  unlike the layout drawing (D79).
- **D108 Marks are changed by unique id (P11d)**: also a named one with corners. The tool decides from the saved
  sheet which object an entry means, whatever the order of the entries; a call in which two entries could mean
  one object is refused, never guessed. A moved shield keeps its style
  unless one is given (it was reset to the plain style).
- **D55 Live regression driver in the skill** (`scripts/regression.py`): `setup`, `run`,
  `compare`; stops at the first wedge, dialog or "not executed". Not taken: keeping it as a
  session script.

### Documentation check of the agent's decisions (2026-12-14 night)

Against Altium's harness documentation (`altium.com/documentation/altium-designer/harness-design`
and its pages on wiring diagrams, layout drawings, manufacturing drawings and validation), the
Database Library pages (Field Mappings, Updating Components) and the ActiveBOM page.

| Decision | Documentation | Result |
|---|---|---|
| D1, D11 | Coverings / layout labels take "the parameters of the chosen component" when one is assigned; nothing on where Description comes from or on its loss | Not covered; the tool already does what is documented (parameters from the part) |
| D2, D5, D9 | Not described | Not covered |
| D3 | Tools > Update from Libraries (per object or all) for out-of-date layout objects, documented for Workspace libraries | Agrees: `rerender_views` uses the same refresh, from the DbLib |
| D10 | Design > Import Wiring Diagram imports later changes too; matching of objects not described | Not covered |
| D12 | A harness project is added to a multi-board project and shown inside it | Agrees (the tool opens it there) |
| D21 | An ActiveBOM document must be added before a manufacturing drawing's views; one per project | Agrees (the tool adds one only when none is listed) |
| D22 | Field options decide: Remove From Design "only if blank", else the blank value is assigned | **Conflicted**: aligned (D22 revised) |
| D23 | Coverings placed along bundles; offsets and bundle changes not described. A `Length` parameter on a covering overrides its length for the BOM (knowledge base) | Not covered |
| D24, D25, D7, D4, D6, D8, D13-D20 | Server internals or decompiled behaviour | Not applicable |

## Approaches that failed (don't retry)

Each entry names the Altium build it was last tried on: `[26.7]` = found on 26.7 or an
earlier build and not retried since; `[26.12: ...]` = the result of a retry on 26.12.2
(2026-12-14): "static" = the decompiled 26.12 code settles it, "live" = a sandbox probe on a
scratch project. `[any build]` = not an Altium limitation. The release notes 26.8 - 26.12
and the documentation were read again on 2026-12-22: none opens a way for an entry below,
and no fix since 26.7 retires a workaround. An entry that now works says so and stays here
for its history. Before trying a new member, check that the script engine knows it:
`altium_script_names.py check` (skill `altium-release-review`).

- [26.12: live] **PNG of a multi-board schematic by Altium** (`SystemDesigner:ExportToBitmap`,
  2026-12-23): only the sheet frame and the grid are drawn, no blocks, connections or texts, and nothing
  is written unless both `MaxWidth` and `MaxHeight` are passed. Render the PDF export instead.
- [26.12: static, not run] **Annotation commands without a dialog** (`AnnotateQuiet`, Annotate
  All, Reset Duplicate; 2026-12-22): called with `showDialog: false` they still end in a Yes/No,
  information or error box (`AnnotationUtils`), and nothing is applied without a Yes. Over the
  bridge that blocks. Use `designator_updates`.
- [26.12: static, not run] **A `.BomDoc` through the BOM script interfaces** (`RT_BOM2`,
  2026-12-22): the calls that return a BOM manager are not registered in the script engine.
- [26.12: static, not run] **Custom ERC settings of a harness project**
  (`DM_GetCustomErcSettings`, 2026-12-22): returns nil there. `DM_ErrorLevels` is the route.
- [26.12: static, not run] **Import from a multi-board project, or Update Child Projects,
  without a dialog** (2026-12-22): every path opens the change order dialog.

- [26.12: same, live; the tool now adds a default `.BomDoc` first (D21)] **Draftsman import into a renamed
  scratch copy of a `.HarDwf` in a project without its ActiveBOM document** (2026-12-02 on
  26.7, again 2026-12-14 on 26.12 with the user present): `import_harness_changes` waits on
  modal "Missing ActiveBom document" boxes (`BoardDataRetrievalService.CheckActiveBom`: one
  for the drawing and one per view / table needing project data, in each update pass; 7 in two
  passes for a drawing with a layout view, a BOM, a wiring list and three connection tables),
  and the executor wedges (`PcbDrawing:UpdateBoard`, no result after 180 s). The boxes are WPF
  windows (`HwndWrapper[...]`, title "Error"), which the sandbox recovery does not answer. On
  26.12 the boxes end once each is closed (26.7: Altium was ended in Task Manager); the
  executor then works again. The drawing also stores its source layout by absolute path. A
  scratch project with a `.HarDwf` needs its `.BomDoc` too.

- [26.12: fails, live] **`PcbDrawing:ExportToBitmap` through `ResetParameters` /
  `AddStringParameter` (or `AddIntegerParameter`) / `RunProcess`** (2026-12-15): `FileName`
  arrives, `MaxWidth` / `MaxHeight` do not (pages always at 96 dpi). `Client.SendMessage(
  'PcbDrawing:ExportToBitmap', 'FileName=...|MaxWidth=...|MaxHeight=...', 255,
  Client.CurrentView)` passes them (D31).
- [26.12: crashed Altium, live] **Closing a just-opened Draftsman drawing right after
  exporting it** (two `ExportToBitmap` in one sandbox run, then `Client.CloseDocument`,
  2026-12-15): access violation in the display driver, Altium gone (D32).
- [26.12: crashed Altium, live] **A second `ExportToBitmap` of the same drawing in one
  Altium session** (two `render_harness_drawing(method="bitmap")` calls, 2026-12-15): pages
  written, then a hang and the same display-driver crash (D32).

- [26.7, not retried: GUI] WirDoc: GUI "Replace Component" for wires; cavity "Edit" pencil.
- [26.12: still fails, static] `Internal_GetState_*`, `Obj.Designator` on twists / shields,
  `DatabaseTableName` on cables: no `Rt_` member in either build (a cable has
  `GetState_SchDesignator`).
- [26.12: the property still fails, static; use the getter] `ShieldPinLocation` as a property.
  `GetState_ShieldPinLocation()` is an `Rt_` member in 26.7 and 26.12 (not run live: no design
  has a shield); `harness_parser.shield_pin` computes the same point as Altium's
  `SchDataHarnessShield.GetShieldPinLocation`, so nothing needs it.
- [any build] **Automatic router** (`reroute_harness_wiring`, removed session 8): stacked wires
  on shared channels, ran channels through connector pins, looped same-side wires through
  bodies.
- **LdrDoc (session 3):**
  - [26.12: works, live] `Doc.GetBundleContent(Bundle)` with a typed bundle variable: the
    bridge command `layout_bundle_content` (D18) reads every bundle's lines and wires on 26.12
    (78 bundles of 8 layouts), and session 6 already read it per bundle on 26.7. Session 3 saw
    0 sub-lines and a crash for a bundle carrying wires, probably from connection points still
    listing stale pin ids (fixed session 6). Without an argument it is still a runtime error
    (the parameter is required in both builds).
  - [26.12: still fails, static] Covering `SetState_StartPointDistance` /
    `GetState_StartPointDistance` / `SetStartPoint` / `SetEndPoint` / `VerticesCount`: not in
    the script interface. Use `SetState_PhysicalStartPointDistance` / `...End...` inside
    `BeginUpdate` / `EndUpdate`.
  - [26.12: still fails, static] `CP.Designator` (connection point, an `ISch_Label` with no
    designator member); use the child designator (ObjectId 25).
  - [26.7, not retried: superseded] Ctrl+C on Altium's `TMessageForm` to read its text: copies
    nothing. The sandbox saves a picture of every dialog it answers (`dialog_snapshots`).
  - [26.7, not retried: superseded] `keybd_event` Ctrl+F3 without scan codes: ignored by
    Altium. Recovery uses `X2.EXE -REditScript:Stop`.
  - [26.12: still fails, live] `TStringList.AddObject(uid, Obj)` then `List.Objects[i]` with a
    schematic object: 26.7 paused the script; 26.12 returns nil (a call on it then stops the
    script). A plain object (`Client`) reads back. Keep objects in a `TList`, the sandbox
    `Obj*` variables, or act inside the iterator loop.
- **LdrDoc session 4:**
  - [26.12: still fails, static] Calling `SCHInterfaces` methods from DelphiScript
    (`Conn.GetMainPhysicalModel`, `UpdatePhysicalModel`, `AddImageParameter`,
    `SetState_IsMainModel`): runtime error. Only the `Rt_Schematic.ISch_*` members are
    callable, and 26.12 adds none of these (`ISch_ImageParameter` gained only
    `SetState_RotationAngle`).
  - [26.12: still so, static] A new image parameter is never the main model by itself
    (`IsMainModel` defaults to False, has no `Rt_` setter, and its text is re-written from the
    data fields at every save, so `Text := '...MainModel=True'` is useless). Closing +
    reopening the **document** does not reload it from disk (no import runs); only closing +
    reopening the **project** does.
  - [26.12: fails, live] **`GetWorkspace.DM_GetHarnessCoreAccess.GetHarnessUtils.DataModelUtils`
  for manual bundle assignment** (`CreateBundleAssignmentModel`, the model behind Assign Objects
  to Bundle): the chain reaches the object (none nil), but `CreateBundleAssignmentModel` is
  "Undeclared identifier": the class also implements `Rt_Schematic.ISch_HarnessDataModelUtils`,
  and DelphiScript dispatches only that interface's members (`GetComponentSubPartsInfo`).
  Same rule as every other `SCHInterfaces` call.
- [26.12: still fails, static] Wire `LengthOffset`, `UserLength` / length type "user",
    `BundlesToGoThroughUniqueIds`: no script setter anywhere. `ISch_HarnessWireData` has
    `SetState_Length` and only getters for the hand-assigned bundles
    (`BundleToGoThroughUniqueId`, `...AssignmentsCount`); `ISch_HarnessUtils.DataModelUtils()`
    offers only `GetComponentSubPartsInfo`.
  - [26.7, not retried: the dialog pre-check now refuses first] `X2.EXE -REditScript:Stop`
    while Altium shows a modal .NET error: a second X2 starts and shows "There is another
    instance of running, but it is busy" - recovery then waits on that dialog.
- **LdrDoc session 6:**
  - [any build] Routing wires by connector (the parser before session 6): Altium routes by the
    pin ids a connection point lists, so the parser reported routes Altium did not have.
  - [26.12: crash path guarded, static; live not retried] New view + project reload + library
    update in **one** script run: .NET error. Rendering a connector whose wires are routed while
    its new main view is shown without a picture: .NET error
    (`SchHarnessComponent.GetState_OwnBoundingRectangle`), and a file saved in that state
    crashes Altium on opening. 26.12 checks `GetState_Model() != null` there, and every other
    dereference of a view's picture in `Altium.Sch.DataModel` / `Altium.Har.*` is guarded.
    Keep new views hidden until rendered and the runs split until a live probe on a scratch
    copy shows it (HANDOVER Next Steps); the hidden step also keeps empty renders off the sheet.
  - [any build] Shell heredocs for patch scripts: the shell ate backslashes (`'\'` in Pascal
    anchors, `\b` in paths). Write such scripts with the Write tool.
- Sandbox (upstream's since session 10): scratch variables `S1..S9`, `I1..I9`, `B1..B3`,
  `F1..F4`, `Obj1..Obj9`, `List1..List3` (nil until you create them), `IntMan`, `DbDoc`; an
  undeclared name is refused before Altium runs. [26.12: still not available, live]
  `GetFieldFromPipeString` ("Undeclared identifier").
- [26.12: still so, static] Harness wire `ComponentKind` is no DelphiScript property
  ("Undeclared identifier"): `Rt_` has only `GetState_ComponentKind` / `SetState_ComponentKind`
  (session 12).
- [26.12: works, live] Passing a `TList` item straight into a typed routine parameter
  (`Proc(List[j], ...)`): it paused the script in session 12 (2026-10-27, when the bridge still
  ran as a script project); on 26.12 a sandbox file run passes harness components straight
  from a `TList` into a typed parameter with further arguments. The bridge keeps assigning to
  a variable first (harmless).
- [26.7, not retried: the generated project works] **Pump as one bundled script file with a
  sibling `.dfm`** (`RunScriptFile`, 2026-12-01): "Undeclared identifier: AmcpPumpForm"; a file
  run loads no form. **Pump started hidden** (hidden through VCL by its start procedure): no
  window to post to. **Form created in code** (no `.dfm`): not tried, run-time `OnClick`
  binding unverified and a wake into freed script code may crash X2.EXE. Use the generated
  script project.
- [any build: per machine] `pdftoppm` may be missing; `uv run --with pymupdf python -I -c "..."`
  renders PDF pages everywhere.
