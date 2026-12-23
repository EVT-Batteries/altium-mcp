# Plan: harness and multi-board features the tools do not cover

**Status: approved by the user on 2026-12-22, in work; progress in section 4, live tests with exact
steps in [`LIVE_TESTS_26_12.md`](LIVE_TESTS_26_12.md).** Scope set
by the user (D49, D52): every missing harness and multi-board feature, whatever its age; no PCB
features. The multi-board project is used as the **system block diagram and the source of a kit
BOM** (harnesses, sensors, controllers), not for a 3D assembly of boards. Based on Altium
26.12.2: the whole documentation of these areas, the decompiled code, and the release notes since
the first harness release.

Everything here was read in code or documentation. **Nothing was tried live** except where it says
so; the live queue (section 5) comes before relying on a route marked *probe*.

## 1. Result

| Area | Examined | Covered | Partly | Missing |
|---|---|---|---|---|
| Wiring diagram, checks | 84 | 26 | 21 | 27 (10 more: no tool worth making) |
| Layout drawing, Import Changes | 68 | 24 | 22 | 22 |
| Drawings, BOM, output jobs | 107 | 15 | 28 | 64 |
| Multi-board schematic and assembly | 86 | 11 | 13 | 62 |
| Project features, history, routes in | 82 | 14 | 16 | 49 (3 not applicable) |

The areas overlap, so the rows do not add up to distinct features. Most high and medium rows, and
every defect below, went through a second agent told to disprove them; its verdicts replace the
reviews where they differ. The full tables are local (section 8).

What the first version of this plan had wrong is corrected here without comment; the reasons are
in the check files.

## 2. Defects in today's tools: first

Confirmed in our source; all fixed in wave 1 (section 4). *Run* = reproduced on synthetic or example files; none was run in Altium.

| # | Defect | When | Smallest fix |
|---|---|---|---|
| F1 | **A crimp set by `add_harness_wiring` or replaced by `sync_harness_library` loses `StripLength` / `PullOffLength`** (`AddCavityPart`, `harness_wiring.pas`) | Any cavity crimp, the same part number included, unless the caller passes both; emptying a cavity; filling an empty one leaves them on the pin, where Draftsman no longer looks | Read both from the old crimp, else the pin, before `RemoveAllOfType`; add them to the new crimp unless supplied; remove them from the pin |
| F2 | `sync_harness_library` calls the same two parameters stale and deletes them on request | `delete_stale_parameters=True`, or a list naming them | Add both to `NON_DATABASE_PARAMETERS` |
| F3 | **A connector split over several connection points is silently put on one** (`SyncConnectionPointPins`, `harness_layout.pas`) | All pin ids the points hold are dead: after `rerender_views`, a new physical view, or a library update in Altium. Not after an import. Second way: `objects: [connector]` on one point | Keep pin designators per point before the render, assign by designator afterwards. Until then refuse both for such a connector |
| F4 | A cable, shield or twist drawn as several objects with one designator gives a false bundle mismatch (`harness_layout.py`; *run*) | `check_harness_bundles` and every layout save | Union of the wires per designator, as Altium and `harness_routing.py` do |
| F5 | **Direct, wire and wire-group connections of a `.MbsDoc` are read without ends or pins, no issue raised** (`multiboard.py`; *run*) | Any such connection: the file stores one `entriesConnection`, the reader knows only the list | Read it as a one-item list, set `mated_to` on both entries, add the two kinds |
| F6 | **`swap_entry_parts` mis-edits an entry on such a connection and reports success** (`multiboard_edit.py`; *run*) | Custom Parts: pin pairs keep the other entry's pins. PCB modules: only labels change | Add the singular link to the guard; refuse an entry without `linkedComponent` |
| F7 | `join_harnesses` does not check the type of either connection | `to` is a direct or wire connection | Refuse unless both are harness connections |
| F8 | False `dangling_entry` / `unconnected_entry` on an end marked System Entry; `harness_not_linked` gives advice that cannot be followed (the link is a closed beta) | Always | Read `isSystem`; drop or reword the second |
| F9 | A nested `.PrjMbd` is missing from `child_projects` | Nested multi-board projects | Add the suffix with its own kind |
| F10 | A save that did nothing is reported as saved: the result of `DoFileSave` is ignored | Project in view-only mode | Use the result (*probe*); report `IProject.DM_IsViewOnly` |
| F11 | `connector_without_table` is false when a table shows all connectors (empty `Component`); a No Connect table counts as a table for its connector | Drawing review | Skip display mode 3; an empty `Component` covers all |
| F12 | Callouts always report their stored custom text | BOM-item, note and parameter callouts | Report the type (`SourceTypeV2`); text only for a custom one; all sources and anchors |
| F13 | `copy_item` from another drawing copies line, fill and arrow style ids and target ids unchecked | Copy between drawings | Map or refuse them, as font styles are |
| F14 | The harness DbLib reader takes the first CSV column as key and ignores renamed or excluded fields (`csv_dblib.py`; *run*). `dblib.py` reads them correctly | A library whose key is another column, or with mapped names | Share `dblib.py`'s reading |
| F15 | `run_output_jobs` calls every folder container successful and does not notice a locked target file | Always; a locked file may raise a dialog that blocks the bridge | Compare the folder before and after; try the known targets for writing first |

A clean result can also be false because of settings, not a bug: a check set to No Report is not
run at all (C1 below).

## 3. Packages

Route: **file** = our reader or a file edit; **script** = the member is registered in the script
engine; **process** = a server process without a dialog. Value is for someone designing harnesses.

### Wiring diagram

| # | Missing | Value | Route |
|---|---|---|---|
| W1 | **Taps**: style and the wire running through; nets through a tap look open today | high | file: `Style=1`, `ConnectedObjectUniqueId` |
| W2 | **Logical signals** (record 112): the connections the multi-board design intends. Unwired, wrong-pin and shorted nets checked without Altium | high | file |
| W3 | Strip and pull-off length by name, with units, on crimp, bare pin and no-connect (integer, 1 mil = 10000); write them | high | file; script: parameters, `SetState_StripLength` / `SetState_PullOfLength` (so spelled on the crimp) |
| W4 | Closed-beta objects (150, 152; also 139-144, 147): report them; refuse to save a document holding 150 / 152 | low, but cheap and prevents loss | file |
| W5 | Wire segments of one designator that differ between sheets; wire drawing colours read back; ASCII file named as the cause of a refusal | medium | file |
| W6 | Place a tap; second object of the same cable / shield / twist | medium | script, *probe* |
| W7 | Shield and twist parameters and library part; connector component kind; rotate / mirror a placed connector; document length unit | medium | script, *probe* |

### Layout drawing

| # | Missing | Value | Route |
|---|---|---|---|
| L1 | **Which pins of a connector each connection point holds**: report, write. Same data as F3 | high | script: `AddPin`, `RemovePin` |
| L2 | Is the layout out of date: today only missing wires and wire part numbers are compared. Add designators, wire ends, splices, cables, twists, shields, cavities, parameters; the same in the import report, with removed connection points | medium | file: port `SynchronizationObjectsComparator` |
| L3 | Shields with connection on a connection point; parameters of a point; its physical model filed under `texts` | medium | script, *probe* for the shield id; file |
| L4 | Jumper wires (Altium makes them user length), cable length = longest wire | medium | file; *probe* |
| L5 | Covering fill colour, border, transparency; component kind of coverings and labels (a label's decides whether it is in the BOM); length unit; sheet size | medium | script. The weave cannot be set: it follows from type `braiding` and the fill colour |
| L6 | Warn before saving a layout with embedded 3D models: any save removes them while `HarnessDesign.Embed3DModel` is off (the default) | medium | file |

### Drawings and outputs

| # | Missing | Value | Route |
|---|---|---|---|
| D1 | **Is the drawing out of date**: compare the data stored for its tables with the layout; empty stored layout picture | high | file |
| D2 | **Table options**: display mode, units, precision (connection table, wiring list), page split (wiring list, BOM table only), single columns. A connection table has no stored page height | high | file |
| D3 | Dimensions with a typed-over value or a lost snap | medium | file |
| D4 | Document parameters (title block), units; view scale and source; detail views and other items by type | high (parameters), medium | file |
| D5 | Write BOM-item, note and parameter callouts, note elements, sheets (refuse to remove the last one) | medium | file; process `PcbDrawing:AddSheet`; *probe* |
| D6 | Create a harness drawing | medium | script `Client.OpenNewDocument`, *probe* |
| D7 | Multi-board drawings (`.MbDwf`, `.MbDot`): every drawing tool refuses the suffix | medium | file, same classes; render *probe* |
| D8 | Output job options: columns, grouping and sorting of a BOM output, one PDF or several, order; output from scratch | medium | file; script `CreateOutputer`, *probe* |

### Checks and project

| # | Missing | Value | Route |
|---|---|---|---|
| C1 | **Report mode of each check**: say which are off with every ERC result; set modes by name (names mapped in our code) | high | file `Type<kind+1>`; script `DM_ErrorLevels`, `DM_SetErrorLevels`; saving is a *probe* |
| C2 | Where a violation is (sheet, coordinates) | medium | script `DM_RelatedObjects`, *probe* |
| C3 | Project parameters: write (remove the old one first: adding appends) | medium | script `DM_AddParameter`, `DM_RemoveParameterByName`, *probe* |
| C4 | Document parameters of `.WirDoc` / `.LdrDoc`: report, set; the drawing takes them over | medium | file; script *probe* |
| C5 | Create an empty wiring diagram, layout drawing, system schematic | medium | script `Client.OpenNewDocument`, *probe* |
| C6 | Compare two versions of a harness (two files) | medium | our readers |

### Multi-board schematic

| # | Missing | Value | Route |
|---|---|---|---|
| M1 | **Pin maps, tracing through direct and cable connections and between PCB modules** (their part comes from `entryPinMap` and the component's `comment`) | high | file |
| M2 | **Net conflicts** (list; differing net names are normal, no warning); termination type (entry parameter `SystemDesign_ComponentTerminationType`); gender, merged entries, Custom Connections, parameters | high (conflicts), medium | file |
| M3 | **Harness project to harness connection by `HarnessDesignator`** (project parameter), part numbers only as a fallback | high | file |
| M4 | **Kit BOM**: one line per harness project and per device (sensor, controller, module) with part number, description, manufacturer data from the DbLib, quantity; optionally each harness's own parts below it. Report devices without a part number instead of dropping them. JSON and CSV | high | file: `.MbsDoc`, the `.PrjMbd`'s child projects, harness readers, DbLib. Altium cannot do it: its system BOM leaves out Custom Parts, and takes the rest from the assembly document after Update All Parts |
| M5 | **Export the schematic** as a drawing (PDF for several sheets, SVG, bitmap) | high: it is the block diagram | process `SystemDesigner:ExportTo...` with `Path`, *probe* |
| M6 | Check our file edits with Altium's own loader | medium | script `SystemDesignServer.GetDocumentDataByPath`, *probe* |
| M7 | `get_erc_violations` on a `.PrjMbd`: keep refusing it, but say why (Altium's multi-board checks run apart from a compile and do not cover Custom Parts) and name `get_multiboard_data`'s own issues instead | medium | our text |

Applying Import From / Update Child Projects / Update Assembly stays with the user: every path ends
in the change order dialog.

## 4. How the work is split

Lead and package agents as in D47: agents write code and unit tests in their own worktree and never
touch Altium; the lead merges one package at a time and runs everything live. **The lead keeps the
State column current** (open, in work, merged `<commit>`, live passed, blocked: why): a new session
continues from it.

| Wave | Package | Rows | Owns | Model | Live | State |
|---|---|---|---|---|---|---|
| 1 Defects | P1 | F1, F2, F14, F10 (wiring) | `harness_wiring.pas`, wiring half of `harness_tools.py`, `csv_dblib.py` | Opus | Q1, Q3 | merged `105a81d`, live passed; lengths typed by hand with the user |
| 1 | P2 | F3, F4, F10 (layout), L1 | `harness_layout.pas`, `harness_layout.py`, layout half of `harness_tools.py` | Opus | Q2, Q3 | merged `e2e995f`, live passed |
| 1 | P3 | F11 - F13 | `harness_drawing.py` | Sonnet | Q4 | merged `f50104b`, live passed |
| 1 | P4 | F5 - F9 | `multiboard.py`, `multiboard_edit.py`, `multiboard_tools.py` | Sonnet | - | merged `e108821` |
| 1 | P5 | F15 | output jobs in `main.py`, `other_utils.pas` | Sonnet | Q12 | merged `6fb8e89`, live passed; locked file with the user |
| 2 Reading | P6 | W1 - W5 | `harness_parser.py`, `harness_check.py`, `harness_routing.py` | Opus | regression | merged `7cbc85c`, connections and connector parts after it (P6b), live passed; steps with objects placed by hand with the user |
| 2 | P7 | L2, L4, L6 | `harness_layout.py`, import half of `harness_tools.py` | Opus | regression | merged `e41c14f`, layout save guard after it (P7b); live passed (defects fixed by FX1); embedded models with the user |
| 2 | P8 | D1, read half of D2, D3, D4 | `harness_drawing.py`, `draftsman_view.py` | Sonnet | - | merged `4dde0f4`, live passed; overridden dimension with the user |
| 2 | P9 | M1 - M3, M7 | `multiboard.py`, `multiboard_tools.py` | Sonnet | - | merged `18e7a50`, step 1 passed, the rest with the user |
| 2 | P9b | M4 kit BOM, after P9 | new module `kit_bom.py` and its tool | Opus | - | merged `20495fe`, file check passed |
| 2 | P10 | C1, C2 | ERC part of `main.py`, `other_utils.pas` | Opus | Q5, Q6 | merged `1cc6e7c` (C1 reading); C1 writing, C2, project and document parameters of C3 (P10b) merged after it; live passed, steps with the user open |
| 3 Writing | P11 | W6, W7, L3, L5 | wiring and layout Pascal, `harness_tools.py` | Opus | Q7, Q8 | merged `f6124dd` (offline part), layout part live passed, wiring lengths typed by hand open; W6 and W7 (P11b) merged after it, live passed; L3 (P11c) and L4 merged, live passed; second object of one cable / shield / twist, length unit of a wiring diagram and cables edited without corners in work (P11d, probes passed) |
| 3 | P12 | write half of D2, D4; D5, D6, D7 | `harness_drawing*.py`, `draftsman_live.py` | Opus | Q4, Q9, Q12 | merged `7254295`, live passed; sheets and callouts on a layout view (P12b) merged after it, live passed; D6 blocked on Q9, D7 render, import and edit on a real `.MbDwf` |
| 3 | P13 | C3 - C6 | new small modules, `other_utils.pas` | Sonnet | Q8, Q9 | merged `d44c2ff` (C6, reading halves of C3 and C4), comparison live passed, edits by hand with the user; C3 and C4 writing done in P10b; C5 blocked on Q9 |
| 3 | P14 | M5, M6 | `multiboard_tools.py`, `multiboard_document.pas` | Sonnet | Q10 | merged, live passed |
| 3 | P15 | D8 | `outjob_edit.py` and its tools | Sonnet | Q12 | merged `3536b14`, output from scratch (P15b) `4c39184`; live passed, two options fixed after it (D97); with the user: Excel template, variant, BOM document source |

A wave's packages run in parallel, P9b after P9. A wave starts when the one before is merged and
its live tests are done or listed as blocked. A row marked *probe* is written only after its probe
passed; if it failed, record it under "Approaches that failed" and drop the row.

Rules for a package agent, for its brief:

1. Work in your worktree (one of this repository, outside the checkout a running server uses:
   that server reads its `.pas` files on every call) and the files your package owns. Pascal names start with the package's
   prefix (`P1` ...): the units are merged into one script.
2. No Altium: no altium-mcp tool, no `call_tool.py`, no `X2.EXE`, nothing in the exchange folder.
   No push, no edit of `HANDOVER*.md` or `DECISIONS.md`: propose decisions, the lead numbers them.
3. Project-agnostic (`AGENTS.md`); tests from `harness_fixture.py`; `.pas` stay CRLF.
4. Before calling a script member: `altium_script_names.py check "<install>" Interface.Member`
   (skill `altium-release-review`), always with its interface. A member new in 26.x goes through
   `MIN_ALTIUM` (D19).
5. Before writing a file key: read Altium's exporter and importer. Some keys are recomputed at save;
   BOM table options have a second, `V2` key that must be written too.
6. Run your own test files, one pytest process at a time (some tests share files and fail under
   pytest-xdist; the whole suite takes one to two minutes), `ruff check --select F,E9` and `script_bundle.bundle_text(...)`. Hand back: diff
   summary, results, proposed decisions, doc text, and the exact live test with expected answers.

The live queue is serial: one call at a time, renamed scratch copies, never a real document, never
close a project by script. Stop on `executor_wedged` or "not executed" and ask the user.

## 5. Live queue

| Order | Test | Expected | User |
|---|---|---|---|
| Q1 | F1, F2: lengths typed in Altium on a crimp, an empty cavity and a no-connect; then replace the crimp | Stored as integers in the three places; kept by the fixed tool | types the lengths |
| Q2 | F3, L1: split a connector over two points, save, reopen, re-render | Wires take two branches before and after | - |
| Q3 | F10: result of `DoFileSave`; `DM_IsViewOnly` | True and False on a licensed seat | - |
| Q4 | Drawings with F11 - F13 and D2 options changed; import, render | Options kept and drawn | - |
| Q5 | C1: `DM_ErrorLevels(127)` against `Type128`; set to 0, save, compile | Same number; one line changes; that violation is gone | - |
| Q6 | C2: one unwired signal, `DM_RelatedObjects(0)` | Sheet name and coordinates | - |
| Q7 | W6: splice with style 1 on the middle of a wire | `Style=1` and the through wire's id in the file | - |
| Q8 | W7, L3, L4, C3, C4: one call each | Value in the saved file, ids kept | - |
| Q9 | C5, D6: `Client.OpenNewDocument` with `HarnessWiringDiagram`, `HarnessLayoutDrawing`, `HarnessDrawing`, `SdDoc` | A valid empty document, no dialog | present |
| Q10 | M6, then M5 | Counts equal `get_multiboard_data`; PDF and SVG written, document unmodified, no dialog | - |
| Q12 | D7 render, D8, F15 with a target file open | SVG per sheet; the locked file reported before the run | present for F15 |
| Q14 | Pump with a hung command, hand-assigned bundle, shown view without a picture (HANDOVER Next Steps) | As described there | present, last one may crash Altium |

Tests marked *present* or needing the user's hands are collected and done with the user at the
end; they block no other package. Afterwards the regression of [`UPSTREAM_SYNC_2026-12-21.md`](UPSTREAM_SYNC_2026-12-21.md)
with `scripts/regression.py` of the skill `altium-mcp-development`.

## 6. Not possible, and why

| Feature | Reason |
|---|---|
| Generic components, dynamic symbols (Place > Generic Component) | `HarnessDesign.DynamicSymbol` is a **closed beta**, off. It is not listed in Advanced Settings and a stored value is ignored unless Altium's beta features are enabled for the user. No check of plan or sign-in in that path. With it off, Altium removes records 150 and 152 when it loads a document |
| Connection table on a layout connector; link of a harness project to a multi-board connection; harness entity / cavity model | Closed betas too: `Harness.ConnectionTable`, `MBS.HarnessSource`, `EDMS.HarnessEntityModel`. With `MBS.HarnessSource` off, Altium drops harness definitions from a `.MbsDoc` it opens and saves; our file edit keeps them |
| Assigning wires to bundles by hand, wire length offset and user length, snapping a label, side / zoom of a physical view | No registered script member, no process, nothing in Altium's SDK. Altium rewrites a view's picture parameter at every save, so changing its text does not hold. One untried way in: section 7, I1 |
| Annotation commands | Every path ends in a dialog, the quiet ones too. Our tools number through `designator_updates` |
| Reading or editing a `.BomDoc` | The calls that give access to a BOM manager are not registered. Read the BOM from an exported file |
| Custom ERC settings (`DM_GetCustomErcSettings`) | Returns nothing in a harness project |
| Variants | Not supported by Altium in harness and multi-board projects |
| Altium's own MCP server, Altium SDK | The server covers schematics only. The SDK is a closed beta; it writes assemblies, but adds nothing for the harness rows above |

User-switchable options that matter here (Preferences > System > General > Advanced, open beta,
off): `HarnessDesign.Embed3DModel`, `MBS.PlaceWire` (Place > Wire in a system schematic).

No Altium fix since 26.7 retires one of our workarounds.

## 7. Later: ideas kept, not in this plan

| # | Idea | What it needs first |
|---|---|---|
| I1 | **Settings without a script route by editing the saved file**: wires assigned to bundles, wire length offset and user length, label snapping, view side / zoom. Either the binary records, or a copy saved as ASCII, changed, and saved back as binary | The conditions below (D53) |
| I2 | Physical assembly (`.MbaDoc`, ZIP with JSON; an OLE file is the legacy format): parts, positions, mates; update, collision check, STEP / Parasolid export (processes `MultiBoardAssembly:...`) | A use for 3D assemblies (D52). An assembly of the old geometry engine opened with the new one can lose all its mates: read `DocumentVersion` and the option `System.MBAEngine.UseOpenCascade` first, refuse on a mismatch, work on a copy |
| I3 | Altium's multi-board checks (`WorkspaceManager:RunERC` with `ObjectKind=Document`), and out-of-date check of a schematic (`DM_Compare`; True also after an aborted comparison) | PCB modules in the schematic: neither covers Custom Parts |
| I4 | Closed betas of section 6 | Altium opening them: `altium_options.py --diff` on the next version |

**Conditions for I1** (D53). Editing an Altium file directly is allowed in principle, as a tool of
this server, never as an ad-hoc script, and only when:

1. Altium offers no built-in way (script, process) for the same thing: check again on each version.
2. Exporter and importer of the key were read, and every other record that has to agree with it.
   The value is one Altium itself could have written: compare with a file where a person set it.
3. Altium does not have the document open; a backup is kept; unknown records and keys stay byte
   for byte.
4. Proof on a scratch copy: open, compile without new violations, save, reopen: value kept,
   nothing else changed (`record_fields_diff.py`), bundle check equal to Altium's.
5. The tool verifies its own result and restores the backup when a check fails.

## 8. Evidence

Local, not in the repository (skill `altium-release-review` says how to make them again):

| What | Where |
|---|---|
| Review tables, 26.12.2 | `~/.altium-mcp/reviews/26.12.2/`: `wiring.md`, `layout.md`, `drawing_outputs.md`, `multiboard.md`, `history_routes_project.md`, `release_sweep.md`; verdicts in `check_wiring_layout_drawing.md` and `check_multiboard_routes.md` |
| Documentation snapshot | `~/.altium-mcp/docs/26.12_2026-12-22/`, 512 pages |
| Feature gates | `~/.altium-mcp/decomp/notes_26.12.2_feature_gates.md`, `options_26.12.2.json` |
| Registered script names | `~/.altium-mcp/decomp/script_names_26.12.2.json` |
| Decompiled code | `~/.altium-mcp/decomp/src/26.12.2/`, 69 assemblies |

Not read: the Open Beta list on Altium's site (`/improvements-beta`, 403 for scripts; the option
list above comes from the code), text inside screenshots, release notes of unrelated categories and
before 20.0.9. Not checked a second time: the rows named in section 8 of
`check_multiboard_routes.md` and those marked "not re-read" in `check_wiring_layout_drawing.md`.
