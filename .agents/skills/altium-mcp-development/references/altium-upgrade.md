# Decompiling Altium and reviewing an Altium update

How to read Altium's own code, and the checklist for a new Altium build: first no regression,
then which new features the tools should cover. Last done for 26.7.1 -> 26.12.2 (2026-12-14);
its findings are at the end.

## Decompiling

- ILSpy's command line: NuGet package `ilspycmd` **9.x** (9.0.0.7889 and 9.1.0.7988 used),
  unzipped to `~/.altium-mcp/decomp/ilspycmd/pkg` (the `pkg` level matters: the script looks
  for `pkg/tools/net8.0/any/ilspycmd.dll`); it runs on any installed .NET 8+ runtime, no SDK.
  (11.x ships per-platform packages, `ilspycmd.win-x64`, instead.) Decompiling the default
  assemblies plus Draftsman takes a few minutes.
- An older build can be uninstalled while the registry still lists it: keep its decompiled
  tree as the baseline (`src/<version>/`), since it cannot be decompiled again.
  Altium 26.12 itself runs on .NET 10; its assemblies decompile the same way.
- `scripts/decompile_altium.py "<Altium install>" [assemblies] [--extension <Draftsman folder>]`
  writes `~/.altium-mcp/decomp/src/<X2.EXE version>/<assembly>/` (kept out of temp folders,
  which cleanups wipe). Look there first; decompile again after an update.
- Assemblies, in `<Altium install>\System\`: `Altium.Edp.Interfaces` (`Rt_*` namespaces = the
  script API), `Altium.Sch.DataModel` (engine objects; file formats in `FileFormatV5`,
  `PhysicalModelUtils`), `Altium.Har.Core` (wiring -> layout sync, bundle content and routes),
  `Altium.Har.Base`, `Altium.Har.LayoutDrawing`, `Altium.Har.WiringDiagram`,
  `Altium.Har.Validation`, `InteractiveProperties.Providers.Harness.*` (what the Properties
  panel does: the GUI's own way to change something), `Altium.Designer.SystemDesign`
  (multi-board schematic). Draftsman is an extension:
  `C:\ProgramData\Altium\<product {GUID}>\Extensions\Draftsman\Altium.Designer.PcbDrawing.dll`.
- **Only `Rt_*` members are callable from DelphiScript** (`Rt_Schematic.ISch_*`, `RT_PCB.IPCB_*`,
  `RT_Workspace.*`). The objects also implement `SCHInterfaces.*`; calling those members is a
  runtime error. Check a member exists in `Altium.Edp.Interfaces/Rt_Schematic/<interface>.cs`.
- ReadyToRun: crash addresses map to methods with `scripts/r2r_method_at.py` (R2R header 9.1
  in 26.7, 16.0 in 26.12: both read).

## Reviewing a new build

Several builds can be installed side by side (`HKLM\SOFTWARE\Altium\Builds`: `Version`,
`ProgramsInstallPath`); the old one is the baseline.

1. **Paths**: `ALTIUM_MCP_EXE` (the MCP client's `env`) pins a build; without it the server
   drives the running Altium even when `config.json` names another install
   (`altium_install.running_instead_of`). `get_server_status` shows `altium_exe` and
   `altium_exe_source`. Point the variable at the new install when moving to it.
2. **Release notes**: `altium.com/documentation/altium-designer/public-release-notes` and
   `.../new` for every release since the baseline; harness, multi-board, Draftsman, scripting,
   file format, defaults changed. Then the documentation pages of those areas: features older
   than the baseline turn up there. Bug fixes count too: one can retire a workaround.
3. **Menus and processes**: diff the `System\*.rcs` / `*.ins` files of both installs (text):
   new process names (`Sch:PlaceHarnessCavity`, ...), document kinds (`.CavityLib`). A name
   in no release note is probably behind an Advanced Settings option: look for
   `OptionExists(` and `ISystemFeatures` in the decompiled code, and for the option names
   (UTF-16 strings such as `HarnessDesign.`) in `AdvSch.dll` and `Advpcb.dll`.
4. **Script API**: decompile `Altium.Edp.Interfaces` of both, then
   `scripts/altium_api_diff.py <old> <new>`: `USED-BY-MCP` rows are members the bridge calls
   that were removed or changed. Check each in the Pascal (matching is by name).
5. **Behaviour and formats**: `diff -r -u -w` the other decompiled assemblies (skip
   `*.csproj`, `AssemblyInfo.cs`, resources) and read the hunks for file-format exporters /
   importers, Import Changes, bundle routing, ERC texts. Large diffs: split per assembly over
   read-only helpers; never let one touch Altium.
6. **Unit tests**, then a **live smoke test** on a renamed scratch copy of a small harness
   project (skill §2): `get_server_status`, `list_open_documents`, a sandbox run, `open_project`,
   an `add_harness_wiring` write + `wirdoc_diff.py`, `import_harness_changes` on the layout,
   `parse_ldrdoc` before / after, and `scripts/record_fields_diff.py old.LdrDoc new.LdrDoc` to
   see what the new build writes. PCB API changes need a PCB: a new unsaved board
   (`CreateNewDocumentFromDocumentKind('PCB')`) in a sandbox run, closed unmodified afterwards.
7. Update the docs: README (tested version), these references, `wirdoc-format.md`.

## 26.7.1 -> 26.12.2 (2026-12-14)

No regression found: unit tests, the live smoke test above on 26.12.2 and the source diffs.

- **Formats**: wiring diagram MinorVersion 11 -> 12, layout drawing 15 -> 17; files saved by
  26.12 may be refused by older builds. New record ids 139-152 (cavity library objects, bundle
  segment view 145 / items 146, connection table 147, dynamic symbols and generic components);
  the readers skip unknown records. Details: `wirdoc-format.md` "Altium 26.12".
- **Script API** (`altium_api_diff.py`): nothing the bridge uses was removed. `RT_PCB`
  iterators' `AddFilter_LayerSet` gained an overload (`TLayerPartitionSet`); `AllLayers` and
  `MkSet(...)` still resolve (probed). Grid / dimension getters return double instead of float.
  `ISch_Component.ChooseFromLibrary` returns an interface; `ApplyChosenComponent` is gone
  (unused here).
- **New script members used**: `ISch_HarnessLayoutCovering.SetState_CoveringType` /
  `SetState_CoveringClosureType` and `ISch_ImageParameter.SetState_RotationAngle` (degrees),
  verified live and exposed in `edit_harness_layout` (refused on older builds,
  `altium_install.exe_version`).
- **New, exposed since 2026-12-14** (refused on older builds through `MIN_ALTIUM`):
  `ISch_HarnessCable/Shield/Twist.SetState_KeepAspect` (`add_harness_wiring` `keep_aspect`;
  stored inverted, `KeepAspect=T` = unlocked; locking snaps a cable to height = 2 x width,
  keeping width and bottom-left corner, verified live) and `ISch_HarnessBundle.
  SetState_ShowSegmentView` / `GetState_SegmentView` (`MoveToXY`, `SetState_Zoom`;
  `edit_harness_layout` `bundles[].segment_view`; file record 145 owned by the bundle, a new
  one at the bundle's middle with zoom 2, verified live).
- **Not covered yet**: full list, routes and work packages in
  `docs/PLAN_ALTIUM_26_12_FEATURES.md` (2026-12-22). Undocumented and gated: dynamic symbols
  and generic components by `HarnessDesign.DynamicSymbol` (off: Altium removes them from a
  document it loads), the native connection table by `Harness.ConnectionTable`; for the
  cavity library no option was found. `TRuleSet` in the PCB API is a set of rule kinds, not a
  Design Rule Set.
- **New, not exposed on purpose**: `IHarnessProject.DM_HarnessWiringDiagramFlattened` (the compiled
  view of what `parse_wirdoc` reads from the files), `DM_ExistingViolations` (adds nothing
  to `DM_Compile`), `ISch_Pin` defined functions.
- **Still no script setter**: manual bundle assignment (`AddBundleToGoThroughUniqueId`, the
  new `IHarnessBundleAssignmentModel`) and wire `LengthOffset` / user length exist only on
  `SCHInterfaces`. Untested way in: `GetWorkspace.DM_GetHarnessCoreAccess.GetHarnessUtils`
  returns the full object, whose SCH-only methods DelphiScript may or may not reach.
- **Behaviour**: Import Changes also copies wire secondary / tertiary / border colours, adds
  default physical views to components with defined cavity views and re-snaps layout labels
  snapped to a bundle (a bundle edit now moves / turns such a label). The default harness pin
  length of new pins is 7.5 mm (metric documents). ERC gains custom checks (dynamic symbols,
  generic components) with texts not seen yet.
- **Routing**: the 26.9 Assign Objects to Bundle dialog writes the wire's (or cable's)
  `BundleToGoThroughUniqueId<n>` list, which existed before. 26.7 and 26.12 share the same
  collector (26.12 only checks the assigned bundles later, so it can list every possible route
  in the dialog). `harness_routing.py` ports it (D14); every layout save is checked against
  Altium's own bundle content (D18, `check_harness_bundles`).
- Draftsman and the multi-board schematic model: no change that touches the readers.
- **PcbLib footprints** (found upstream, issue #116; merged 2026-12-21):
  `IPCB_LibComponent.I_ObjectAddress` raises an access violation that `try` does not catch,
  so the script stops. Upstream's PcbLib tools recognise a footprint by name and send no
  registration message for it; never read that member on 26.12. The `I_ObjectAddress` of
  schematic and harness objects still works (the harness units use it, verified live).

## 26.7 workarounds rechecked on 26.12 (2026-12-14)

From the decompiled code of both builds; "probe" = not settled without a live test.

| Workaround | Verdict on 26.12 |
|---|---|
| New connectors from a DbLib (`new_connectors`: empty component + `DesignItemId` between `PreProcess/PostProcess_Import_FromUser`; `copy_objects` + `RenewUniqueIds`) | Still needed. Generic components (`Sch:PlaceGenericComponent`) are replaced only from a GUI search result (`IComponentSearchResult`, not constructible by script) |
| Cavity parts and DbLib links written as parameters (`cavity_crimps`, `cavity_parts`, `sync_harness_library`) | Still needed. The Harness Cavity Library (`.CavityLib`) is a managed (Workspace) cavity model, not a DbLib part picker |
| Twists / shields / cables link to wires only on load (reopen) | Still needed: no `Rt_` relink, wiring diagram code unchanged |
| `Sch:ChangeCurrentTemplate` (`FileName`, `Silent=True`) for sheet templates | Still works (live 2026-12-14: C -> D -> C on a scratch wiring diagram, no dialog, saved file checked) |
| Net labels invalid on harness sheets | Still so |
| Pin hot ends from the stored `PinLength` (26.12 default 7.5 mm for new pins) | Nothing to change: no fixed length assumed |
| Covering / label `Description` dropped on load (D1, D11); Draftsman BOM "Covering" | Still needed (code unchanged) |
| New physical views: separate runs for reload and library update; keep a view hidden until rendered | Still needed as a sequence (no `Rt_` render call). 26.12 null-guards `GetState_OwnBoundingRectangle`, and every other dereference of a view's picture is guarded, so the .NET error of a shown view without a picture is probably gone: probe on a scratch copy before relaxing the keep-hidden rule |
| Bundle ends linked to connection points by position on load (save, close, reopen) | Still needed (`HarnessLayoutDrawingAutoConnector` unchanged) |
| Connection points keep stale pin ids (`SyncConnectionPointPins`) | Still needed (sync code unchanged) |
| Coverings start at the leftmost end; empty update before offsets | Still needed (moved into `BundleTreeBase`, same rule) |
| New bundle texts at the sheet origin | Still needed |
| Import: open / import / save as standalone runs | Reason gone (the bridge runs a script file since 2026-11-04); moving it into the bridge is optional |
| Import: stale in-memory model re-creates connectors (D10) | Still needed: matching by `WiringDiagramOriginId` and remove + re-create of an unmatched object unchanged (`WiringLayoutSynchronizer`, `ActionsFactory`); the component update action changed (`HarnessSynchronizationHarnessComponent`: `CopyCavityData`, `AddDefaultPhysicalViewsIfNone`; dynamic-symbol actions; editable generic components skipped) |
| No script setter for wire `LengthOffset`, user length, hand-assigned bundles | Still none: `SCHInterfaces` only; `GetHarnessUtils()` exposes only `ISch_HarnessUtils.DataModelUtils()` |
| Twisted wires routed together | Still so (association check); now part of the routing port |
| Draftsman component projections stored by us (CSV DbLib lookup fails) | Still needed: live, `GetLocalComponentPCBLibraryPath` fails with the empty table name Draftsman passes and works with the table name (multi-table CSV DbLib); `HarnessDataRetrievalService` unchanged |
| `edit_harness_drawing` edits the file | Still needed; `DraftsmanServer` (unchanged) could set locations, page template, component / side / rotation and cell text on an open drawing only |
| `render_harness_drawing` publishes through an OutJob PDF | Still the default; without a Publish container `PcbDrawing:ExportToSvg` since 2026-12-15 (D39; the bitmap only on request: empty board views, crashes, D32). `ExportToBitmap` (D31): on the **focused** drawing (open it as kind `HarnessDrawing`, `Client.ShowDocument`), parameters through `Client.SendMessage` (RunProcess drops MaxWidth / MaxHeight), `<name> - page<n>.png` per page, no dialog, drawing unmodified; the folder must exist (else `EOleException` from the handler). `ExportToSvg` the same with `FileName`. Cost: the drawing is Altium's active tab for the export (the tool shows the previous document again), and a drawing it opened stays open (D32) |
| Multi-board schematic edited as JSON | Still needed (script API read-only) |
| `get_erc_violations` compiles the project | `DM_ExistingViolations` adds nothing: `DM_ViolationCount` already keeps the last compile between runs (`compile=False`). Found on the way: `DM_Compile` of a `.PrjHar` runs Altium's harness checks (Duplicate Designator (LD), Empty bundle object, ...), now returned as `altium_erc` for a `.PrjHar` |
| OutJob container paths written to the file | Still needed |
| DelphiScript quirks (`Modified` via `BoolToStr`, `CloseObject` on projects, path forms) | Scripting engine, not decompiled: assume unchanged |

The "Approaches that failed" in `docs/DECISIONS.md` were retried on 26.12 the same day (static
from the decompiled code, live in sandbox runs on a scratch project); each entry names its
result. Two now work: `GetBundleContent(Bundle)` and a `TList` item passed straight into a typed
parameter.

New since 26.10: a layout label snapped to a bundle is moved back onto it by Altium whenever its
text, orientation or bundle changes; snapping is not script-callable (D20 warns). Wire stripe
colours (`ISch_HarnessWire.SecondaryColor` / `TertiaryColor` / `BorderColor`) have had script
setters since 26.7 and now reach the layout: `sync_harness_library` could draw striped wires.
