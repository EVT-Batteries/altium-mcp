# Altium API and file-format findings (harness documents, bridge)

Non-obvious findings from developing the harness tools, moved verbatim out of `HANDOVER.md`
("Gotchas / non-obvious findings") on 2026-11-30. They partly overlap `wirdoc-format.md`, which
holds the file formats in full. `§5` below is "Approaches that failed" in `docs/DECISIONS.md`;
`§7` the module map in `HANDOVER.md`. Add new findings under the matching heading.

## General
- **Project parameters in the file** (live 2026-12-23): Altium writes them sorted by name into
  `[Parameter1..n]` and leaves surplus sections of the old file, so a removed one can come back.
- **Violation objects** (live 2026-12-23): `DM_RelatedObjects(i).DM_SchHandle` ends in the object's unique
  id; coordinates of harness objects are always -9999.
- **Turning a placed harness connector** (live 2026-12-23): `Orientation :=` and `Mirror(Location)` between
  `SCHM_BeginModify` / `EndModify`; pin ids stay, wires do not follow. `IsMirrored :=` sets only the flag.
- **Multi-board schematic (26.12, live 2026-12-23).** `SystemDesignServer` is nil until a `.MbsDoc` was
  opened in the session; then `GetDocumentDataByPath` gives blocks, entries and connections. `ExportToPdf`
  and `ExportToSvg` act on the current view, without a dialog.
- **Folder container options** (decompiled and live 2026-12-23): `TimestampFolder` counts only while
  `ReleaseManaged` is 0 (folder `<base path> <date> <time>`); the file name is `OutputFileNameMulti` while
  `UseOutputNameForMulti` is 0 and it is not empty, else the output's name with `UseOutputName` 1.
- **An `.OutJob` without a byte order mark is ANSI** (live 2026-12-23); its status report lists only the
  last output of a run.
- **One Altium operation at a time.** Recovery is automatic; if a result still says
  `executor_wedged: true`, stop and ask the user.
- **The bridge runs one merged script file** (since session 17, upstream's
  `script_bundle.py`; `C:\Users\Public\altium_mcp\bridge\Altium_API_<hash>.pas`): global
  `var` / `const` names and routine names must be unique across ALL units, routines start
  at column 0 and end at a column-0 `end;`, no code outside routines / var / const blocks,
  and no two routines may call each other (cycle). Check a Pascal change with
  `script_bundle.bundle_text(script_bundle.project_units('server/AltiumScript/Altium_API.PrjScr'))`
  before running it. The bundler orders routines callees-first, so "define a function above
  its caller" only matters for the project fallback (used when the bundle cannot be built).
- **Register new tools with `_tool()`** (`_tool(read_only=True)` for readers), never bare
  `mcp.tool()`: it sets `structured_output=False` (otherwise mcp sends each result twice).
- Upstream's sandbox lint refuses e.g. `List1 := TStringList.Create` / `List1.Free` (the
  sandbox owns `List1..List3`: use `.Clear`).
- **DelphiScript: define a function above its first caller in the same unit** (calling one defined
  further down pauses at runtime). Units in `Altium_API.PrjScr` order: ... `other_utils.pas` (Doc3),
  `schematic_utils.pas` (Doc4), `Altium_API.pas` (Doc5), ..., `harness_wiring.pas` (Doc9),
  `harness_layout.pas` (Doc10), `multiboard_document.pas` (Doc11); later units may call
  earlier ones (`Altium_API.pas` also calls later ones, e.g. `pcb_layout.pas`).
- `.pas` files are CRLF in the working tree (git `i/lf w/crlf`); edit with tools that keep CRLF.
- **Never `Client.OpenDocument` an open doc** (reloads from disk); `FindOpenDocument` first.
- Coordinates: files in DXP units (1 = 10 mils); write tools take mils; internal coord = 10000/mil;
  the parsers (`parse_wirdoc`, `parse_ldrdoc`) keep DXP units, `get_harness_data` converts its
  answer to mils last (`harness_units.COORDINATE_KEYS`: add a new coordinate key there); lengths (`LengthLong`, `Physical*`) are internal coords: mm = coord / 10000 * 0.0254.
- Bash heredoc + `< /dev/null` on the same python command: stdin goes to /dev/null and python starts
  a REPL (hangs). Write scripts to files in the scratchpad instead.
- **Multi-part connectors (found session 9 on a two-part fuse holder, parts A = sockets
  1-10, B = 11-20; fixed session 12).** Each placed
  part is its own component object (own UniqueID) carrying *all 40 pins*; only the pins whose
  `OwnerPartId` = the part's `CurrentPartId` are visible, the others sit hidden at the same
  relative positions (a hidden pin can share a visible pin's hot end). Every lookup by
  designator + pin must use the part showing the pin (`FindComponentWithPin`); renaming one part
  must rename all (`SiblingParts`). Before session 12 cavity parts landed on hidden pins and sync
  stacked them there (no rename workaround needed any more).
- **Cavity parts, wire parameters and ERC:** what `sync_harness_library` writes is saved, but
  Altium's compiler (`get_erc_violations`) keeps the old state ("Unspecified connector cavities -
  no part choice for active pins", "Mismatched parameters in connected wire segments") until the
  document is reloaded; `add_harness_wiring(relink=True)` reloads it, and sync now does so
  itself (session 12). A connector modelled as a single part (ring lugs, PartNumber on the lug itself)
  always gets this warning when wired: its one cavity is empty by design (adding the lug as crimp
  would count it twice in the BOM).
- **Checker and duplicate designators:** `check_harness_wiring` keys wires by designator, so two
  unannotated `W?` wires merge: a twist on such a pair reports wrong hook positions and a label
  "off its wire". Annotate the wires before trusting those warnings. Identical `X?` connectors
  also gave a false `through_connector` error (session 13; gone once annotated).
- **In-memory ObjectIds on a wiring diagram (probed session 13):** the document is 79 (a plain
  schematic is 32), text label 22, rectangle 4, note 2, image 11, text frame 13, template 42,
  document parameter 27, harness connector 81, wire 82. (File RECORD numbers differ: label 4,
  rectangle 14, image 30, note 209.) Sheet-owned objects have `Container.ObjectId` = 79.
- **`Replicate` keeps every UniqueId** (object, pins, parameters): a copy must renew them
  (`RenewUniqueIds`, `SetState_UniqueId`), or pins share ids across sheets.
- **A `.WirDoc` opened outside its harness project** (`Client.OpenDocument` on a free file) loads
  as an empty plain schematic (ObjectId 32, only document parameters). Test on scratch copies
  inside a scratch `.PrjHar` (copy the project file, keep `[Document*]` of the copied sheets,
  rename their paths), and ask the user to close that project afterwards.
- **Draftsman's message boxes are WPF windows** (class `HwndWrapper[DefaultDomain;;<guid>]`,
  title only, no readable text; 26.12, verified 2026-12-14): its "Missing ActiveBom document"
  error and its "Unsaved Changes" prompt. Since D25 (2026-12-15) the sandbox recovery and run
  loops close the ones titled "Error" (WM_CLOSE) and leave every other WPF window; the dialog
  pre-check sees them all (Altium's main window is disabled) and `get_altium_windows` lists
  them as modal. `dismiss_dialog` closes one (close box: OK for an error box, Cancel for a
  prompt).
- **Process parameters: `Client.SendMessage` where `RunProcess` drops them**:
  `RunProcess('PcbDrawing:ExportToBitmap')` after `AddStringParameter` / `AddIntegerParameter`
  passed `FileName` but not `MaxWidth` / `MaxHeight` (26.12, 2026-12-15). `Client.SendMessage(
  '<Server>:<Process>', 'Name=Value|Name=Value', 255, Client.CurrentView)` passes the whole
  string as written. Check a process's parameters against its handler in the decompiled code
  (`DXP.Utils.GetParamterValue`) and against the output.
- **`PcbDrawing:ExportToBitmap`** (`DrawingServerModule.OnExportToBitmapCommand` ->
  `Altium.Designer.PcbDrawing.Importers.dll` `BitmapExportingService`, in the Draftsman
  extension folder, not in `System\`): one `<FileName stem> - page<n>.png` per page; each page
  scaled by min(MaxWidth / width, MaxHeight / height) of its sheet size in points (1/96 in),
  up as well as down; a missing value means the sheet's own size (96 dpi). Acts on the focused
  drawing view; the folder must exist. Two faults on 26.12: the bitmap's WPF context counts as
  a screen (`ScreenDrawingContextWrapper.IsScreen`), so `BoardViewRendererBase` skips layout
  and component views that Draftsman draws with DirectX on screen (they come out empty); and
  closing the drawing after an export, or a second export of it in one session, crashed Altium
  in the D3D11 display driver (D32). Use `ExportToSvg` instead (D39).
- **`PcbDrawing:ExportToSvg`** (`FileName=` only, `SvgExportingService`): one
  `<FileName stem> - page<n>.svg` per page, sized in points (1/96 in), everything drawn as
  geometry (`SvgDrawingContextWrapper`: no screen, no WPF, no off-screen render), board
  pictures embedded. Acts on the focused drawing view. A missing folder gives no file and no
  error. `render_harness_drawing` draws the pages with resvg (`resvg-py`).
- **Draftsman's script API (`DraftsmanServer`)** reaches open drawings only, by the exact path
  Altium holds (`Doc.FileName`; another case or forward slashes give nil). Hold items in
  `IDispatch` variables: every typed getter / setter of the item's own interface then works
  late bound (`GetState_Component`, `GetState_Text`, ...). `GetState_ItemType` is the ordinal of
  `TDrawingDocumentItemType`. Setters change the model at once but leave `Modified` False:
  set `Doc.Modified := True` before `Doc.DoFileSave('')` (no dialog on 26.12). What it can and
  cannot do: `docs/PLAN_DRAFTSMAN_API.md`.
- **Any `X2.EXE -R...` starts Altium when it is not running**: a Stop or probe run sent after a
  crash brings up a new, empty Altium (D33). Check for an X2.EXE process first.
- **`WorkspaceManager:CloseObject` with `PromptToSave=False` still prompts for a modified
  Draftsman drawing** ("Save changes?" with Save / Don't Save / Cancel), and the closing script
  waits on it. Close a scratch `.HarDwf` only unmodified, or let the user answer.
  The same for a **project** whose project file is modified ("Unsaved Changes", seen live):
  check the project files too before a script closes one (`P7UnsavedInReload`).

## Resident bridge (pump): live answers (2026-12-01, Altium 26.7, prototype of `bridge_transport.py`)
The nine questions of `docs/PLAN_BRIDGE_PUMP.md` (Phase 2). Design after salitronic/eda-agent.
1. **Form in a single-file run: no.** `RunScriptFile` on one bundled `.pas` with a sibling
   `.dfm` of the same name fails: script error "Undeclared identifier: AmcpPumpForm" (the
   sandbox-style recovery cleared it). A generated script **project** [bundle, core unit, form
   unit + `.dfm`] started with
   `X2.EXE -RScriptingSystem:RunScript(ProjectName=<prj>|ProcName=AmcpPumpForm.pas>AmcpPumpStart)`
   works, 4.8 s per start on a loaded Altium. A form created in code (no `.dfm`) was not tried:
   binding `OnClick` at run time is unverified and a wake into freed script code risks an
   access violation in X2.EXE.
2. **Visibility**: the wake works with the form shown, minimized, off-screen (`SetWindowPos`)
   and hidden with `ShowWindow(SW_HIDE)` behind VCL's back. A form **started** hidden
   (the prototype's `hidden` placement, hidden through VCL by the start procedure) has no window
  to find, as if VCL never created the
   handle, the pump is unreachable. So: start shown, hide from Python right after the ready
   file appears (one brief flash per Altium session).
3. **Foreground**: 0 of 20 pings and 0 of 5 `list_open_documents` through the pump took the
   foreground; the launch path took it 6 of 6 (without the give-back guard). Production pump
   (`bridge_transport.py`): 0 of 20 more (`dev/focus_probe.py ... pump`), median 82 ms.
   Consequence: Altium stays behind the user's window, and `SetWindowPos(HWND_TOP,
   SWP_NOACTIVATE)` from the server does not lift it over the foreground window (measured
   2026-12-02; launches had hidden this by bringing Altium up first). `HWND_TOPMOST` then
   `HWND_NOTOPMOST` (both `SWP_NOACTIVATE`) does, foreground unchanged
   (`_raise_without_activating`).
4. **Latency**: ping median 25 ms (min 18, max 34); `list_open_documents` 123 ms;
   `get_project_info` 391 ms via the pump vs 4994 ms via a launch (pickup ~4 s on a loaded Altium).
5. **Soak, 200 requests**: private bytes +0 MB, GDI +0, USER +0, kernel handles +5. No leak.
6. **Whole bundle unchanged**: `get_project_info` gives the same result through pump and
   launch, and names the design project, not the pump's script project. The whole live
   regression suite (every tool: harness wiring / layout / drawing writes, project reloads,
   physical-view renders, imports, PCB and schematic edits, libraries) passed through the
   production pump in `pump` mode with no launch, results identical to the launch run; the
   suite took about a third less time.
7. **Nested script run**: `ScriptingSystem:RunScriptFile` started from inside the pump's
   handler ran (done 0.02 s after the handler returned), no dialog. `run_altium_script` still
   launches its sandbox file: its recovery (`EditScript:Stop`, probes) assumes a launched run,
   and a sandbox script that pauses in the debugger inside the pump's handler was not tested.
8. **Run-time error inside a request, `EditScript:Stop`**: a request that hit a run-time
   error in the pump (`pump_crash`, through the bridge) paused silently (no dialog); the 120 s
   watchdog sent `EditScript:Stop`, which cleared it **and ended the pump** (its window was
   gone). The next command in `auto` started a new pump (4.6 s) and succeeded. So the server
   takes the pump out of use after every Stop, and a launched X2.EXE does not keep the pump
   alive across a Stop. A command that **hung** while running in the pump
   (`create_footprints_batch`, which also hangs by launch) behaved worse: the watchdog's Stop
   raised "Access violation ... in module 'ScriptingSystem.DLL'" (an "Error" box of class
   `TShowException`, "Send and Close"); Altium survived, launches kept working, but every new
   pump start (`RunScript` of the pump project) was refused with "Another script executing
   now" for the rest of that Altium session. Altium closing with the pump resident: not
   tested (needs the user).
9. **Other scripts**: a launched `RunScriptFile` still runs while the pump is resident, and
   the pump survives it. Stop + restart in the same Altium session works (new token);
   negligible handle cost.
- **Modal dialog vs launch** (incident, same night): while Altium showed "Unsaved Changes",
  an `X2.EXE -R...` launch did not reach it: a second Altium instance started and stopped at
  "There is another instance of running, but it is busy at the moment. Cannot proceed with the
  request." Check for a dialog before sending anything (both transports). A launched X2.EXE
  also inherits the launcher's std handles: one that became the Altium GUI kept a pipe open;
  launch with stdin/stdout/stderr redirected to `DEVNULL`.

## `.LdrDoc` format and API (verified 2026-10-21 on a scratch copy, Altium 26.7.1)
- Open kind: `Client.OpenDocument('HarnessLayoutDrawing', path)`; `SchServer.GetSchDocumentByPath`
  works, document `ObjectId = 80`. Open the scratch **project** first (`WorkspaceManager:OpenObject`,
  `ObjectKind=Project`) so the LdrDoc has its wiring diagram.
- OLE streams: `FileHeader` (records), `HarnessConnectionPointConnector` (zlib after a header:
  int32 version, int32 CP count, per CP: pstr uid, int32 n, per object: pstr uid, int32 pin count,
  pin ids; pstr = length byte + latin-1 text; the pin ids are not referenced anywhere else),
  `Storage` (embedded images/models), `Additional`.

| RECORD | API ObjectId | Object | Key fields |
|---|---|---|---|
| 106 (top-level) | 81 | connector | `Location`, `Orientation` (0-3), `IsMirrored`, `WiringDiagramOriginUniqueId`, `DesignItemId`; child 41 `LayoutDrawingSymbolModel<n>` with `IsImageParameter=T` and `Text` = `ViewName=..|ViewSide=eTopView|Rotation=eRotate0|Zoom=1|Width|Height|MainModel=True|ViewType=ePhysicalView|...` (its own `Location`) + child RECORD 30 image |
| 113 | - | pin | `WiringDiagramOriginUniqueId`, `ConnectedWireUniqueId<n>` |
| 110 | 85 | connection point | `Location`, `Orientation`, `Style` (0 circle, 1 square, 2 insulator), `ShowName`, `Text=CP1`, `ConnectedBundleUniqueId<n>`; designator = child 34 (`CP_J1` for a connector's own CP, `CP1` for a new one) |
| 111 | 86 | bundle | `LocationCount`, `X1..`/`Y1..`, `LineWidth`, `Length` (DXP), `LengthLong`, `DrawnLength`, `IsLengthSetManually`, `ShowBreakSymbol`, `EndVertex1/2ConnectedObjectUniqueID` (= CP uids); children 34 Designator, 41 Comment / Description / `LengthParameter` |
| 128 | 104 | covering | `Thickness`, `BorderWidth`, `AreaColor`, `Transparent`, `Length`, `PhysicalStartDistance`, `PhysicalEndDistance`, `PhysicalLength`, `CoveredItemsCount`, `CoveredItemType=86`, `CoveredItemId<i>` (0-based), `DesignItemId`; child 34 designator |
| 109 | 84 | layout label | `Location`, `Text`, `Alignment`, `TextColor`, `AreaColor`, `DesignItemId`; children 34 designator (auto `L1`), 41 Comment |
| 115 | 90 (eHarnessWireData) | wire (no geometry) | `Name`, `Comment`, `Description`, `Color`, `DesignItemId`, `EndVertex1/2ConnectedObjectUniqueID` (layout pin / splice uids), `ConnectedTwistUniqueId<n>`; when not default: `LengthType` (0 calculated, 1 user, 2 MCAD), `Length`/`LengthLong`, `UserLength`, `LengthOffset`, `BundlesToGoThroughUniqueIdsCount`/`BundleToGoThroughUniqueId<n>` |
| 41 + `IsImageParameter=T` | 100 (eImageParameter) | connector view | child of the connector; name `LayoutDrawingSymbolModel<n>`; child RECORD 30 = rendered picture (`EmbedImage=T`, bitmap in `Storage`); no library path / model name stored (resolved from the connector's PCBLIB implementation at render time) |
| 116 / 120 / 122 | ? | splice / no-connect / twist | `Designator`, `WiringDiagramOriginUniqueId`, `ConnectedWireUniqueId<n>`; no location (they live in connection points) |
| 105 / 39 / 28 / 30 | - | sheet header / template (`.LdrDot`) / text frame / image | template objects are owned by the RECORD 39 |

- Every imported connector gets its own connection point (CP_<designator>) holding it and all its
  pins. **Splices are in no CP after import** -> wires to splices stay unrouted until a CP holds the
  splice (`CP.AddConnector(spliceUid)` works, persisted in the stream).
- **Bundle creation (works):** `SchObjectFactory(86, 1)`, `Location`, `VerticesCount`,
  `Vertex[i] := Point(MilsToCoord(x), MilsToCoord(y))`, register + `SCHM_PrimitiveRegistration`.
  Ends must sit exactly on CP locations. End connections + length were live for the first two
  bundles, but one bundle (designator set via `Obj.Designator.Text` **before** registering) saved
  unconnected with length 0 and only connected after close + reopen -> always set designators after
  registering and reload before verifying.
- Bundle props (work): `Obj.Designator.Text`, `Obj.Comment.Text`, `SetState_IsLengthSetManually`,
  `SetState_Length(coord)`, `SetState_ShowBreakSymbol`, `LineWidth`, `GetState_Length`,
  `GetState_DrawnLength`, `GetState_EndVertex1/2ConnectedConnectionPointUniqueId`.
- **CP (works):** factory(85), `Location`, `SetState_Style(n)`, `GetState_ConnectorsCount`,
  `GetState_Connector(i).GetState_UniqueId` / `.GetState_PinsCount`, `AddConnector(uid)`
  (tested with a splice uid), `RemoveConnector(uid)` (call reached; result not yet read back),
  `GetState_ConnectedBundlesCount`. A CP dropped on a bundle splits it (GUI behaviour).
- **Covering (works):** `F := SchObjectFactory(104, 1); F.AddBundleItem(Bundle)` (also
  `AddConnectionPointItem(CP)`, `AddComponentItem(Comp, FirstPin, LastPin)`, `RemoveAllItems`),
  register, then `BeginUpdate; SetState_PhysicalStartPointDistance(c); SetState_PhysicalEndPointDistance(c);
  SetState_Thickness(n); EndUpdate`; `DesignItemId`; `Designator` property works. Semantics:
  `PhysicalLength = covered length + start + end` -> **negative offset = inset from that end,
  positive = extends past it** (verified visually: -1000/-2000 mils inset the drawn covering).
- **Layout label (works):** factory(84), `Location`, `Text`, register, `Designator.Text`,
  `DesignItemId`, `Orientation`, `GetState_ShowOnlyFirstLine` / `SetState_ShowOnlyFirstLine`,
  `SetState_Alignment`, `SetState_TextColor`, `SetState_ComponentKind`.
- **A covering's or layout label's `Description` parameter does not survive a load**
  (2026-12-02, decompiled and live): `SchDataParameter.UpdateOwner` attaches a loaded parameter
  named `Description` only to description owners (bundles, wires, cables, ...) and drops it
  otherwise. Written and saved it is in the file (and in memory); after closing and reopening
  the drawing it is gone, and the next save writes the file without it. Manufacturing Data
  (`FlattenedDocumentAdapter.ProcessCovering` / labels) reads exactly that parameter. Whatever
  writes it (tool or GUI Update Parameters From Databases), it lasts until the next load:
  generate the reports in the same Altium session (verified 2026-12-02: sync, Draftsman import,
  Manufacturing Data in one session put every covering's description in the Coverings sheet).
  No workaround inside the file (2026-12-09, decompiled): the branch matches the name
  case-insensitively and never falls through to the generic "keep as parameter" path, and
  `GetParameterByName` matches the same way, so any name the reports find is dropped too. The
  BOM's "include parameters from database" option does not reach the Coverings sheet, which
  reads `covering.GetParameterByName("Description")`. `run_output_jobs` therefore writes the
  descriptions again before a harness BOM / Manufacturing Data output (D11).
  A Draftsman BOM's Description column shows the component description, which Altium fixes to
  the text "Covering" for every covering (`HarnessComponentBridgeToLayoutCovering.
  GetComponentDescription` returns `Resources.Covering`): no parameter changes that cell.
- Script-facing interfaces are `Rt_Schematic.ISch_Harness*` in
  `<Altium install>\System\Altium.Edp.Interfaces.dll` (not the `SCH.*` SDK ones, not
  `SCHInterfaces.*`). Dump members / signatures with the scratch scripts in §7
  (`dump_meta.ps1 <dll> '<type regex>' -Members`, `sig.ps1 <dll> '<type regex>' '<method regex>'`;
  ECMA type codes: 08 = I4, 0a = I8, 05 = U1, 02 = bool, 0e = string).
- Session 3 probes: connector `MoveToXY` + `Orientation` move its views but put its CP somewhere
  unrelated (dashed line) -> tool places the CP; CP `Location :=` leaves its designator behind,
  `MoveToXY` moves it; moving a CP does NOT move bundle vertices, and on reload a bundle end off
  its CP is disconnected (links are positional, computed on load); `RemoveConnector` and
  `RemoveSchObject` on a bundle work; `SourceLibraryName` works on coverings and labels;
  `TStringList.AddObject` with schematic objects cannot be read back (26.12: `Objects[i]` is
  nil). Full list: `wirdoc-format.md`.
- Closing a layout drawing's tab and reopening it (`WorkspaceManager:CloseObject` on the file +
  `Client.OpenDocument`) does NOT re-import the file, but it did recompute bundle links (session
  3 relied on that and it worked). Closing + reopening the project re-imports.
- **How Import Changes matches layout objects** (2026-12-08/09, decompiled `Altium.Har.Core`
  `Synchronization/WiringLayoutSynchronizer.cs` + `Actions/ActionsFactory.cs`, Altium 26.7):
  it maps every layout object by its `WiringDiagramOriginId`, then looks each object of the
  project's harness model of the wiring diagrams up by that model's `Id`. Found: the layout
  object is updated in place (`HarnessSynchronizationUpdateHarnessComponent`, same UniqueId).
  Not found: a new one is created (new UniqueId, a connection point of its own, wires unrouted)
  and the unvisited old one removed. Multi-part components (`GetPartsCount() > 1`) are matched
  first, under an id joining their parts' UniqueIds with `#`.
  - In a long session that model can go stale: an import replaced 16 one-pin connectors whose
    origin ids matched the saved wiring diagrams exactly (file and in-memory `UniqueId` alike).
    The same files imported cleanly in a renamed scratch copy, and in the real project after an
    Altium restart. The trigger was not found: a `copy_objects` copy, a swap (rename, copy,
    remove) and an `edit_harness_layout` length write followed by imports in one session did
    not reproduce it. `import_harness_changes` therefore lists the layout's connectors in
    memory after each import (before the save) and treats a connector of the saved layout
    whose UniqueId is gone while its origin is still a saved wiring object as a spurious
    replacement: the import is discarded (`SetModified(False)` + `Client.CloseDocument`; a
    `WorkspaceManager:CloseObject` with `PromptToSave=False` on the modified layout raised a
    save prompt and wedged the executor), the project is reloaded (`RELOADPROJECT`) and the
    import runs once more; replaced again, nothing is saved.

## Physical views and wire lengths (session 4, from decompiling + live probes)
Decompiled with ILSpy (`decompile_altium.py`, skill `altium-release-review`). Useful
assemblies in `<Altium install>\System\`: `Altium.Sch.DataModel` (engine objects, file format
`FileFormatV5`, `PhysicalModelUtils`, `SchPhysicalModelsOwnerImplementation`, `FootprintRetriever`,
`SchDataImporterDocumentV5`), `Altium.Har.Core` (wiring -> layout sync), `Altium.Har.LayoutDrawing`
(server document: `FileSave` -> `UpdatePhysicalModels` only embeds model files),
`InteractiveProperties.Providers.Harness.*` (Properties panel), `Altium.Edp.Interfaces`
(`Rt_Schematic` = script interfaces, `SCHInterfaces` = internal, not scriptable).
- **How Altium draws a physical view:** a connector shows its symbol unless it has a main image
  parameter (`IsMainModel`); `UpdatePhysicalModel(param)` renders a bitmap of the footprint's 3D
  model (`PcbLibraryUtils.Create3DModelBitmap`, 50 x 50 mm box, rotated with the connector) into a
  child image and centres it on the connector. The footprint is found by `FootprintRetriever` from
  the connector's DbLib part + its current PCBLIB implementation.
- **The picture is never mirrored** (`GeneratePhysicalView` regenerates it unmirrored); it is
  turned by the connector's orientation plus the view's own rotation, counter-clockwise, and
  clockwise on a mirrored connector (26.12, seen live: 270 mirrored drew like 90 unmirrored).
  `harness_wire_side.picture_angle` models it (D42).
- **Recipe that works from DelphiScript (verified on P2 of the scratch copy, picture checked):**
  1. `P := SchServer.SchObjectFactory(100, eCreate_Default); P.Name := 'LayoutDrawingSymbolModel1';
     P.IsHidden := False; Conn.AddSchObject(P)` + `SCHM_PrimitiveRegistration`; save.
  2. Close the project (`WorkspaceManager:CloseObject`, `ObjectKind=Project`, `PromptToSave=False`),
     reopen it (`WorkspaceManager:OpenObject`), open the drawing: the import
     (`SchDataImporterDocumentV5.UpdatePhysicalModelsAfterImport`) makes the first image parameter
     of a connector without a main one the main model.
  3. Update the connector from its library: `PN := Conn.DesignItemId; Conn.DesignItemId :=
     'MCP_TMP_REFRESH'; Conn.PreProcess_Import_FromUser; Conn.DesignItemId := PN;
     Conn.PostProcess_Import_FromUser` (`SchComponent.UpdateFromLibraryIfNecessary` updates when the
     part number changed since PreProcess; for harness components it ends in
     `FootprintRetriever.UpdateModels()` = renders every image parameter). Save.
  Without step 2 the picture is rendered but sits at the sheet origin and is not shown.
  Shortcut that also works: `Replicate` an existing main image parameter of another connector,
  add the copy, then step 3 (copies `IsMainModel=True`) - needs one physical connector already.
- **Side effects of step 3** (= Altium's own update from library): the connector's pins and
  symbol primitives in the layout get new UniqueIDs (pins keep `WiringDiagramOriginUniqueId` and
  wire links; wire routes, CP assignment and the CP stream pin ids were unchanged in the diff),
  `ComponentDescription` and DB parameters refreshed from the DbLib. If the part is not in its
  library the update fails and leaves the placeholder part number: `RefreshFromLibrary` restores it.
- **Empty renders:** a render can store a picture with only the 3D-body outline box (pink,
  ~4 kB zlib vs 8-60 kB) while the same part renders fine on another connector; seen after
  script-driven library updates / imports. Not caused by Altium being in the background: a
  `RefreshFromLibrary` of the existing view through the pump, Altium behind other windows,
  rendered 5 of 5 empties with their part (2026-12-02); no project reload needed, the view keeps
  side / rotation / zoom, only the connection points need their pins back (one more run).
  `edit_harness_layout(rerender_views=...)` does that. `parse_ldrdoc` flags empties
  (`image.empty`, `empty_physical_views`; a near-white part counts as drawn since the check
  uses contrast > 3). In the GUI,
  toggling symbol / physical only hides / shows the stored picture; deleting the view in the
  Properties panel and adding Physical View again renders a new one (side resets to Top). A
  fresh render is drawn already turned with the connector (image `Orientation` 0, no
  `|Orientation=` copy in `Storage`).
- **Symbol view:** hide every image parameter (`IsHidden := True`), as the GUI switch does;
  never remove one by script (stale main-model cache -> .NET NullReference dialog, session 5).
- **View options** (side top/bottom/front/..., zoom, rotation, line view `eLineView`): stored in
  the data fields, settable only through the GUI (the text is overwritten at save). Copying a
  parameter with `Replicate` carries them.
- **Wire lengths:** wire data objects (ObjectId 90) are iterable from the document;
  `SetState_Length(coord)` sets `Length` and `LengthType = eMCADCoDesigner` (2) = fixed total length
  (`GetTotalLength`: calculated -> routed + `LengthOffset`, user -> `UserLength`, MCAD -> `Length`);
  `SetState_Length(0)` -> calculated again. Verified live. `GetState_AutogeneratedLength` is a runtime
  value set while Altium collects bundle content: it reads 0 until then, the route length
  after `Doc.GetBundleContent(Bundle)` (26.12); `GetState_TotalLength` is then the printed
  length for the length type. `layout_bundle_content` reports both (D40).
- **Harness nets** (26.12): a harness document's `DM_Nets` (wiring diagram) and
  `DM_HarnessNets` (layout) are one net per wire (`DM_FullNetName` = wire name; pins via
  `DM_Part.DM_PhysicalDesignator` + `DM_Id`, `DM_PinNumber` empty); both count 0 until the
  document itself is compiled (`IDocument.DM_Compile`; a project compile skips documents once
  the project counts as compiled). `DM_HarnessWiringDiagramFlattened` has no nets (D41).
- **Other LdrDoc objects** placed by the GUI: notes (`eNote`) and text frames (plain schematic
  primitives; text frame = RECORD 28, note record not checked); tables belong to the Draftsman
  drawing (.HarDwf), not the LdrDoc. Not supported by the tool yet.
