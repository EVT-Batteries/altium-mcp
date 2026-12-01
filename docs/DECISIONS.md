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
- Wire routing/lengths are computed in Python (Altium's `GetBundleContent` is unusable from
  DelphiScript, §5). Manually re-assigned wire paths in Altium are not detected - say so in docs.
- Wire lengths come from bundle lengths (the BOM / Draftsman length is Altium's routed total);
  fixed per-wire lengths only on request.
- Single Altium instance kept (user decision); a second install would need its own license seat.
- Working alongside the user: announce "using Altium now" / "Altium free" around Altium test bursts
  (scripts steal tab focus and close Error/Warning/Confirm dialogs while running).

## Approaches that failed (don't retry)

- WirDoc: GUI "Replace Component" for wires; cavity "Edit" pencil; `Internal_GetState_*`,
  `ShieldPinLocation`, `Obj.Designator` on twists/shields, `DatabaseTableName` on cables.
- **Automatic router** (`reroute_harness_wiring`, removed session 8): stacked wires on shared
  channels, ran channels through connector pins, looped same-side wires through bodies.
- **LdrDoc (session 3):**
  - `Doc.GetBundleContent` without argument: runtime error. `Doc.GetBundleContent(Bundle)` returned
    an object with 0 sub-lines for a bundle carrying no wires, and **crashed** (even `if X = nil`)
    for a bundle carrying wires. Don't use it; compute routes in Python.
  - Covering `SetState_StartPointDistance` / `GetState_StartPointDistance` / `SetStartPoint` /
    `SetEndPoint` / `VerticesCount`: runtime errors (not in the script interface). Use
    `SetState_PhysicalStartPointDistance` / `...End...` inside `BeginUpdate` / `EndUpdate`.
  - `CP.Designator` (connection point): runtime error; use the child designator (ObjectId 25).
  - Ctrl+C on Altium's `TMessageForm` to read its text: copies nothing.
  - `keybd_event` Ctrl+F3 without scan codes: ignored by Altium.
  - `TStringList.AddObject(uid, Obj)` then `List.Objects[i]`: pauses the script; keep objects in
    the sandbox `Obj*` variables or act inside the iterator loop.
- **LdrDoc session 4:**
  - Calling `SCHInterfaces` methods from DelphiScript (`Conn.GetMainPhysicalModel`,
    `UpdatePhysicalModel`, `AddImageParameter`, `SetState_IsMainModel`): runtime error. Only the
    `Rt_Schematic.ISch_*` members are callable, even though the objects implement the others.
  - A new image parameter is never the main model by itself (`IsMainModel` defaults to False and
    its text is re-written from the data fields at every save, so `Text := '...MainModel=True'`
    is useless). Closing + reopening the **document** does not reload it from disk (no import
    runs); only closing + reopening the **project** does.
  - Wire `LengthOffset`, `UserLength` / length type "user", `BundlesToGoThroughUniqueIds`: no
    script setter anywhere (wire data `ISch_HarnessWireData` has only `SetState_Length`).
  - `X2.EXE -REditScript:Stop` while Altium shows a modal .NET error: a second X2 starts and shows
    "There is another instance of running, but it is busy" - recovery then waits on that dialog.
- **LdrDoc session 6:**
  - Routing wires by connector (the parser before session 6): Altium routes by the pin ids a
    connection point lists, so the parser reported routes Altium did not have.
  - New view + project reload + library update in **one** script run: .NET error. Rendering a
    connector whose wires are routed while its new main view is shown without a picture: .NET
    error (`SchHarnessComponent.GetState_OwnBoundingRectangle`), and a file saved in that state
    crashes Altium on opening. Keep new views hidden until rendered; split into runs.
  - Shell heredocs for patch scripts: the shell ate backslashes (`'\'` in Pascal anchors,
    `\b` in paths). Write such scripts with the Write tool.
- Sandbox (upstream's since session 10): scratch variables `S1..S9`, `I1..I9`, `B1..B3`,
  `F1..F4`, `Obj1..Obj9`, `List1..List3` (nil until you create them), `IntMan`, `DbDoc`; an
  undeclared name is refused before Altium runs. `GetFieldFromPipeString` not available.
- Harness wire `ComponentKind` is no DelphiScript property ("Undeclared identifier"): use
  `GetState_ComponentKind` / `SetState_ComponentKind` (session 12).
- Passing a `TList` item straight into a typed routine parameter (`Proc(List[j], ...)`) paused the
  script; assign it to a variable first (session 12).
- `pdftoppm` missing; render PDF pages with `uv run --with pymupdf python -I -c "..."`.
