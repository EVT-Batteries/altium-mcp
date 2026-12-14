# Decompiling Altium and reviewing an Altium update

How to read Altium's own code, and the checklist for a new Altium build: first no regression,
then which new features the tools should cover. Last done for 26.7.1 -> 26.12.2 (2026-12-14);
its findings are at the end.

## Decompiling

- ILSpy's command line: NuGet package `ilspycmd` **9.x** (9.1.0.7988 used), unzipped to
  `~/.altium-mcp/decomp/ilspycmd/pkg`; `tools/net8.0/any/ilspycmd.dll` runs on any installed
  .NET 8+ runtime, no SDK. (11.x ships per-platform packages, `ilspycmd.win-x64`, instead.)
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
   file format, defaults changed.
3. **Menus and processes**: diff the `System\*.rcs` / `*.ins` files of both installs (text):
   new process names (`Sch:PlaceHarnessCavity`, ...), document kinds (`.CavityLib`).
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
- **New, not exposed yet**: `ISch_HarnessCable/Shield/Twist.SetState_KeepAspect` (False =
  free width / height; stored inverted as `KeepAspect=T`), `ISch_HarnessBundle.
  SetState_ShowSegmentView` / `GetState_SegmentView` (`Zoom`), `IHarnessProject.
  DM_HarnessWiringDiagramFlattened`, `DM_ExistingViolations`, `ISch_Pin` defined functions.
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
  `BundleToGoThroughUniqueId<n>` list, which existed before; Altium takes the shortest route
  holding all of them. `parse_ldrdoc` now does the same (before: shortest path only).
- Draftsman and the multi-board schematic model: no change that touches the readers.
