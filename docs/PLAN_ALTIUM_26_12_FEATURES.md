# Plan: Altium 26.8 - 26.12 features the tools do not cover yet

**Status 2026-12-22: plan ready for review, nothing implemented.** Covers what neither this
fork nor upstream v0.8.1 has. Decisions behind it: D46 - D48 in [`DECISIONS.md`](DECISIONS.md)
(unreviewed). Evidence is code reading (tools, decompiled Altium 26.12.2, release notes,
documentation); **no row was tried live yet** unless it says so.

## 1. What is missing

Route: **script** = a member DelphiScript can call exists; **file** = the saved file has to be
read or edited; **none** = Altium offers no way in.

### New in 26.8 - 26.12

| # | Feature | Tools today | Route | Package |
|---|---|---|---|---|
| G1 | **Dynamic symbols and generic components** in a wiring diagram (records 149-152, reference symbols 148). Undocumented; behind the option `HarnessDesign.DynamicSymbol` | Readers skip the records silently: such a connector is missing from every result | file (read). Write: `ReplaceWithDynamicSymbol` exists for a normal component, on a generic one it throws "not implemented"; not planned (D46) | WP1 |
| G2 | **Connection table of a connector** inside a harness document (record 147). Undocumented; behind the option `Harness.ConnectionTable` | Skipped | script: `ISch_HarnessComponent.GetState_ConnectionTable`, `ISch_CustomTable` setters (columns, colours, fonts) | WP1 (read); write not planned (D46) |
| G3 | **Cavity library** (`.CavityLib`, records 139-144) and the cavity view of a connector. Undocumented; no option found, its models are Workspace items | Skipped | file (read) | WP1 (report only) |
| G4 | **3D models embedded in a layout** (Open Beta, `HarnessDesign.Embed3DModel`; the release is not documented) | Unknown effect on the picture reader and `rerender_views`. With the option off, a save removes embedded models | none needed: Altium does it on save | WP7 probe |
| G5 | **Harness check settings**: `DM_GetCustomErcSettings` (new in 26.12), and the report mode of each violation type (`DM_ErrorLevels`, `DM_SetErrorLevels`; older) | Violations are listed; their report modes can be neither read nor set | script | WP4 |
| G6 | **Design Rule Sets** (Open Beta, `PCB.Rules.RuleSets`) | No notion of a set: a rule in a disabled set may look active, `run_drc` cannot name the set | none in the script API (its `TRuleSet` is a set of rule *kinds*); file: to be found | WP8 |
| G7 | **More than 32 signal layers** (Open Beta, `PCB.IncreaseSignalLayers`) | `pcb_layers.py` knows Mid Layer 1-30; two Pascal loops run from `eTopLayer` to `eBottomLayer` / `eMultiLayer`; the API has no `eMidLayer31` | script: V7 layer ids, `TLayerPartitionSet` | WP8 |
| G8 | **Advanced polygon pour** (Open Beta, `PCB.Polygon.AdvancedPour`): true arcs; "Arc Approx." and "Optimal Void Rotation" no longer apply | `place_polygon_pour` still sends both; `render_pcb` and the pour report were never checked on such a pour | script (setters still there) | WP8 |
| G9 | **Hand assignment of wires to bundles** (26.9) | Read, routed, checked (D14, D18) | **none** | - |
| G10 | **Snapping a layout label to its bundle** (26.10) | Read, warned (D20) | **none** | - |
| G11 | `ISch_Pin` defined functions, reference pin id | Not read | script (read, remove; no add) | - (serves G1 only) |

### Fixes in 26.8 - 26.12 that may retire a workaround

| # | Release note | What to recheck |
|---|---|---|
| R1 | 71640 (26.9.1): a script changing a Folder Structure container's path lost the last directory | "OutJob container paths written to the file" |
| R2 | 72829 (26.12.2): a new ActiveBOM was blank on first open | D21 (`new_bom_document`) |
| R3 | 72478, 72562 (26.11.1): layout view gone / "Not-a-Number" after an import into the drawing | Draftsman import in `import_harness_changes` |
| R4 | 68881 (26.8.1), 71159 (26.8.1) | A harness branch with "No Mated Entry" in `multiboard.py`; a container named by a special string (`=Item`) in the OutJob tools |
| R5 | 26.12 guards a view without a picture | Rule "keep a new view hidden until rendered" (HANDOVER Next Step 5) |
| R6 | `GetBundleContent(Bundle)` and `TList` items into typed parameters work | Simplify only where the code is touched anyway |

### Documented, older than 26.8, and also missing

Found while checking the documentation against the code. Not 26.12 features, but the same
packages touch the same files.

| # | Capability | Tools today | Route | Package |
|---|---|---|---|---|
| H1 | **Taps** (a splice of style Inline: the main wire runs through unbroken) | Read as an ordinary splice; **the wire running through is stored apart** (`ConnectedInlineWireId` in Altium's model) and is not in the reader's wire list, so a net through a tap looks open. Not writable | file (read), script (`ISch_HarnessSplice.SetState_Style`) | WP2 |
| H2 | Covering weave (black / yellow / red) and BOM kind; layout label BOM kind | Weave read only to tell braiding apart; kinds not reported | script (`SetState_Brush`, `SetState_ComponentKind`) | WP3 |
| H3 | Physical view side, zoom, style | Read; "change them in Altium" | none direct (keys inside the picture parameter); probe | WP3 probe |
| H4 | Strip and pull-off length of a crimp or no-connect | Only as free cavity parameters (`StripLength`, `PullOffLength`); not reported by name, units not handled | script | WP2 |
| H5 | Drawing tables: display mode (Wires Only, Wires & Parts, All Cavities, No Connect), units, precision, page height limit | Neither reported nor editable; `copy_table_format` copies columns only | file | WP5 |
| H6 | Drawing: detail views, dimensions | Not described in the review (generic items) | file | WP5 (read) |
| H7 | ASCII `.WirDoc` / `.LdrDoc` | Refused as "not a valid Altium OLE compound document" | file | WP1 (name the cause) |
| H8 | Import from a multi-board project into the wiring diagram (`HarnessDesignator`) | No tool | GUI dialogs (definition, change order); probe whether a silent run exists | WP6 probe |
| H9 | Annotation commands | Renaming by `designator_updates` only | processes `WorkspaceManager:ConfigureAnnotate...`; most open a dialog | - (renaming covers it) |

### Covered (checked, no work)

Free view rotation, segment view, `keep_aspect`, covering type / closure, stripe colours,
snapped label warning, connection point style and associated parts, bundle break symbol, manual
bundle length, label alignment and first line, all 24 documented violation types (passed
through from Altium's own compile), wire `Include Cut` / bending radius / thickness (free
parameters), wire breaks, shields with connection, cavity types, `.WirDot` templates.

Nothing to do: pin length default, .NET 10, Open CASCADE, Constraint Manager, importers,
Workspace component editing (no tool of ours works there).

## 2. Findings that shape the work

- **Altium may delete dynamic symbols on load.** With `HarnessDesign.DynamicSymbol` off,
  loading a document removes every dynamic symbol and generic component from it and marks it
  modified (`SchHarnessDynamicSymbol` / `SchHarnessGenericComponent.HandleAfterImportEvent`).
  Our tools save after an edit, so an edit could make that loss permanent. Read from the code,
  not seen live. This is why WP1 comes first.
- **The option names** come from the strings of `AdvSch.dll`, `Advpcb.dll` and
  `WorkspaceManager.dll`. `Harness.ConnectionTable` counts only when the option exists and is
  true. The default of `HarnessDesign.DynamicSymbol` was not determined: whether Place >
  Generic Component shows in a wiring diagram tells.
- How a script reads an Advanced Settings option is unknown (probe in WP7). Until then a tool
  detects a feature by what the file holds, not by the option.

## 3. How the work is split

One **lead agent** owns the integration branch and Altium. **Package agents** (subagents) do
research, code and unit tests, each in its own git worktree, and never touch Altium.

Rules for a package agent (put them in its brief):

1. Work only in your worktree and the files your package lists. Pascal routine and global
   names start with your package's prefix (one merged script: names must be unique).
2. **No Altium**: no altium-mcp tool, no `call_tool.py`, no `X2.EXE`, nothing in the exchange
   folder. Do not commit to another branch, push, or edit `HANDOVER*.md` / `DECISIONS.md`:
   report proposed decisions, the lead numbers them.
3. Project-agnostic (`AGENTS.md`); tests from synthetic records in `harness_fixture.py`; `.pas`
   and docs stay CRLF; no reformatting.
4. A member new in 26.x goes through `MIN_ALTIUM` (D19). Check every script member in the
   decompiled `Rt_*` interface first: an unknown one pauses the script.
5. Run your own test files, `ruff check --select F,E9` on changed files and
   `script_bundle.bundle_text(...)`. The lead runs the whole suite.
6. Hand back: the diff summary, test results, proposed decisions, doc text, and a **live test
   script** (exact calls, expected answers, what to diff) for the lead.

Rules for the lead:

- Merge one package at a time: review the diff, whole test suite, then its live test.
- **The live queue is strictly serial**: one call at a time, one agent, renamed scratch copies
  (`MCP_Test_*`) of synthetic or copied projects, never a real document, never close a project by
  script. Stop on `executor_wedged` / "not executed" and ask the user.
- A package whose live test fails goes back to its agent; the queue moves on.

### Waves

| Wave | Parallel packages | Starts when |
|---|---|---|
| 0 | Lead only: integration branch from the accepted v0.8.1 merge; live probe Q0 | The user accepted the merge and this plan |
| 1 | WP1, WP4, WP5 | Wave 0 done |
| 2 | WP2, WP3, WP6 | WP1 merged (same reader files) |
| 3 | WP7, WP8 | Wave 2 merged; WP8 only if the user wants it here (section 5) |

WP2 and WP3 both add spec records to `harness_tools.py`: WP2 owns the wiring half, WP3 the
layout half, and the lead merges WP2 first.

## 4. Packages

**WP1 Read what 26.12 can store, and never lose it** (G1, G2, G3, H7).
Files: `harness_parser.py`, `harness_layout.py` (readers), `harness_check.py`, the write entry
points of `harness_tools.py`; prefix `Wp1`.
- `get_harness_data` reports `unsupported_objects` (type, count, designators, unique ids) for
  records 139-144 and 147-152; `check_harness_wiring` lists dynamic / generic connectors as not
  checked. An ASCII file gets an error that says so and how to save it as binary.
- Tools that save a wiring diagram or layout refuse a file holding records 149-152 unless the
  caller passes an explicit override, and name the reason (section 2).
- Done when: synthetic files with each record type are reported, refused and overridden as
  above, and files without them give byte-equal results to today.
- Live: today's answers unchanged on a scratch project (regression only; no test file with these
  objects exists unless the user creates one, section 5).

**WP2 Taps and strip lengths** (H1, H4).
Files: `harness_parser.py`, `harness_check.py`, `harness_routing.py`, wiring half of
`harness_tools.py`, `harness_wiring.pas`; prefix `Wp2`.
- Find the file keys of the style and the inline wire (`SchDataHarnessSplice`), report
  `style: splice | tap` and `through_wire`, trace nets through it, port the three tap checks
  (unconnected, unnecessary, unwired). Write: `splices[].style`.
- Report `strip_length` / `pull_off_length` of crimps and no-connects with units; accept them in
  `cavity_parts` and `no_connects`.
- Done when: the reader's nets through a tap equal Altium's (`altium_check`, D41) live.
- Live: place a tap on a scratch sheet, reopen, compare nets, compile, screenshot.

**WP3 Layout properties** (H2, H3 probe).
Files: `harness_layout.py`, layout half of `harness_tools.py`, `harness_layout.pas`; prefix `Wp3`.
- `coverings[].weave`, `coverings[].component_kind`, `layout_labels[].component_kind`: read,
  write, verify after the save.
- H3: a sandbox probe script that changes side / zoom through the picture parameter, renders and
  reopens. If the value does not survive, record it as a failed approach and stop there.
- Live: one covering and one label of each kind, saved file diffed (`record_fields_diff.py`), BOM
  row present or absent as the kind says.

**WP4 Harness check settings** (G5).
Files: `other_utils.pas`, `main.py` (`get_erc_violations`) or a small module of its own; prefix
`Wp4`.
- Read each harness violation type's report mode and the custom check settings; set modes by
  name (no report, warning, error, fatal). Map the names to `TErrorKind` from the decompiled
  interface.
- Done when: a mode set by the tool is in the saved `.PrjHar` and changes the next compile.
- Live: turn one type off and on in a scratch project; diff the project file.

**WP5 Drawing tables, detail views, dimensions** (H5, H6).
Files: `harness_drawing.py`, `harness_drawing_tools.py`, `draftsman_live.py`; no Pascal.
- Review reports display mode, units, precision and page limit of connection tables and wiring
  lists, and detail views and dimensions by type with their targets. New operation
  `set_table_options`; `copy_table_format` takes the options too.
- Live: change each option on a scratch `.HarDwf` (views re-pointed first, skill §2), import,
  render, compare.

**WP6 Multi-board** (R4 first half, H8 probe).
Files: `multiboard.py`, `multiboard_tools.py`; prefix `Wp6`.
- A connection with "No Mated Entry" is read and reported, not an error.
- H8: read the import command in the decompiled code; say whether it can run without its dialogs.
  No tool in this package.

**WP7 Rechecks and probes** (R1, R2, R3, R4 second half, R5, G4, option readout).
Research part by an agent (decompiled code, one probe script per item); everything else is live
and the lead's. R5 can crash Altium: only with the user present, last in the queue, nothing else
open. Each result goes into the workaround table of `references/altium-upgrade.md`; a retired
workaround is removed in a commit of its own.

**WP8 PCB** (G6, G7, G8). Upstream's tools: written on upstream's `main` as separate small
changes, so each can be a pull request.
Files: `pcb_layers.py`, `pcb_layout.py`, `render.py`, `pcb_utils.pas`, `pcb_layout.pas`,
`main.py` (PCB tools); prefix `Wp8`.
- G7 first (layer names and loops from the board's own stack); G8 leaves out the two settings that
  no longer apply and says so; G6: find where a `.PcbDoc` stores the sets, report a rule's set and
  whether it is enabled, nothing more.
- Live: needs a scratch board and the three options switched on by the user.

### Live queue

| Order | Test | User needed |
|---|---|---|
| Q0 | Server status, open documents; is Place > Generic Component shown in a wiring diagram? | A look at the menu |
| Q1 | WP1 regression, WP4, WP5 | No |
| Q2 | WP2, WP3 (with the H3 probe) | No |
| Q3 | WP7: R1, R2, R3, R4, option readout | No |
| Q4 | Pump with a hung command (HANDOVER Next Step 2), hand-assigned bundle (Next Step 3) | Yes |
| Q5 | WP8 boards, G4: Advanced Settings changed, Altium restarted | Yes |
| Q6 | R5 (Next Step 5) | Yes, may crash Altium |

After the queue: the 27-step regression of
[`UPSTREAM_SYNC_2026-12-21.md`](UPSTREAM_SYNC_2026-12-21.md) once more, launch and pump. Its
driver script was a session scratch file: put a generic version in the skill's `scripts/` in
wave 0.

## 5. For the user to decide

1. **Scope**: WP1 - WP7 as above. The older gaps (H rows) are included because they share files;
   say so if only the 26.12 rows should be done.
2. **WP8 (PCB)**: recommended as pull requests to upstream, after the harness packages, not as
   fork-only code. All three features are Open Beta and off unless switched on.
3. **Undocumented objects (G1 - G3)**: recommended is read, report and protect only (D46), until
   Altium documents them.
4. **A test file**: a wiring diagram with one generic component and one dynamic symbol, if the
   menu offers them, would turn section 2's first finding into a live test.

## 6. Not possible, not planned

Hand assignment of wires to bundles, wire length offset and user length, label snapping: no
setter a script can call (`DECISIONS.md`, failed approaches). `.CavityLib` editing and generic
component replacement: Workspace or search-dialog results. Check again with the next Altium
build (`references/altium-upgrade.md`).

## Sources

| Source, read 2026-12-22 | Result |
|---|---|
| `altium.com/documentation/altium-designer/public-release-notes`, `/new` | 26.8.1, 26.9.1, 26.10.1, 26.11.1, 26.12.2 (newest, 2026-11-19), whole |
| `/harness-design` and its pages (wiring diagram, layout drawing, validating, manufacturing drawing, workspace component, template documents), `/quicknav/harness-design-objects`, `/preferences/harness-design` | Whole, except the opening of "Adding Layout Labels" (option list), read in part |
| `/improvements-beta` (Open Beta list) | **Not read, HTTP 403**: an Open Beta feature named only there is missing here |
| Script API 26.7.1 against 26.12.2 | `~/.altium-mcp/decomp/api_diff_26.7.1_26.12.2.txt` |
