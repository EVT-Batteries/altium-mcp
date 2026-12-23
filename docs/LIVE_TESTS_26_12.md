# Live tests waiting for Altium (feature plan 26.12)

Exact steps for the live queue of [`PLAN_ALTIUM_26_12_FEATURES.md`](PLAN_ALTIUM_26_12_FEATURES.md)
section 5. Everything here is merged with unit tests but **has not run in Altium** unless it says
so (live work runs again since 2026-12-23). Delete a test when it has passed, and set the package's State in the plan.

Rules: one call at a time through `call_tool.py`, renamed scratch copies (`MCP_Test_...`) in a
scratch project (`scripts/regression.py setup`), read the saved file after each step, never a real
document. Stop on "not executed", `executor_wedged` or an unknown dialog.

## Done

| Test | Result (26.12.2, 2026-12-22) |
|---|---|
| Q3 save result | `DoFileSave('')` True, file written, modified flag gone; `IProject.DM_IsViewOnly` False. A failing save cannot be provoked on a licensed seat |
| Q5, reading half | `IProject.DM_ErrorLevels(k)` equals `Type<k+1>` of `[Electrical Rules Check]` for k = 118 - 135. Two keys have names of their own: 120 = `MultiChannelAlternate`, 121 = `AlternateItemFail` |

| P1 steps 1 - 7, 9 (2026-12-23) | As expected. Each parameter of a crimp stands twice in the file with one UniqueID: Altium's serialization |
| P2 steps 1, 2, 4, 5 | As expected; `connection_point_pins_synced` adds up the runs of a call (4 for a re-render of a connector on two points) |
| P11 steps 1 - 11, 13 | As expected in the saved file; the look of the braid not seen (screenshot refused, a foreign window over Altium) |
| P10 steps 1, 3 | As expected (step 3 with the check switched off by script) |
| Q5b set a check's mode | `DM_SetErrorLevels(k, 0)`, `DM_SetModified`, `DoFileSave('')`: only `Type<k+1>` changes, the violation is gone; Altium adds its missing defaults (`Type166`, `Type167`) |
| Q6 place of a violation | `DM_RelatedObjects(0)`: sheet name and `PrimaryId=<designator>` in `DM_FullCrossProbeString`; coordinates always -9999 |
| Q7 tap | Style 1 and orientation by script, then a reload: through wire and branch linked. A tap lies 100 mil beside the wire, its orientation points at the wire |
| Q8, wiring and project half | Twist parameter, connector component kind, rotation and mirroring (pin ids kept, wires detached), document parameter, project parameter saved. `DM_AddParameter` appends, `DM_RemoveParameterByName` removes one of a name |
| Q10 multi-board | `SystemDesignServer` is nil until a .MbsDoc was opened; then `GetDocumentDataByPath`: 12 virtual modules with equal entry counts, 4 connections, as our reader. `ExportToSvg`, `ExportToPdf`: written, no dialog, document unmodified |
| Q12, output from scratch | `CreateOutputer('Report', 'BOM_PartType', name)` adds the output; an unknown type gives nil. Altium moves `[OutputGroup1]` to the end and renews `TargetPrinter` |
| P15b `create_output` (2026-12-23) | Created with and without a document path, both run from their container; accented name and folder right in Altium; unknown type, equal name and a character outside the code page refused, file unchanged. The status report lists only the last output of a run, and two BOM outputs with one file name overwrite each other |
| P5 steps 1, 3, 4 (2026-12-23) | Folder, files and `output_verified` right; a container without an output reported as failed; release managed: files under the project's output path |
| P15 options (2026-12-23) | BOM columns, grouping, sorting and CSV as set; a BOM that follows the BOM document refused without `replace_bom_document_settings`; PDF pages in the order set; one PDF per output with the outputs' names; PDF/A-2b in the file; subfolder by output name; folder of a release managed PDF container counts. View "flat" is saved but gave the same harness BOM as "base". Found and fixed: `timestamp_folder` on a release managed container (Altium ignores it, now refused) and `name_files_by_output` beside a custom file name (D97) |
| P8 steps 1 - 3 (2026-12-23) | An up-to-date drawing reports nothing; a changed bundle length names the bundle and the wires on it; clean again after the import |
| P12 steps 1 - 7 (2026-12-23) | As expected and rendered: table options and columns, page height in mm, flat BOM (rows after the import), units, title block values, note numbers after an edit and a move, callouts. A `bom_item` callout needs line numbers in the BOM first, else it is refused |
| P2 step 6 (2026-12-23) | One pin of a connector on a second point, then its view rendered again: split kept, bundles match |
| P6 steps 4, 5 (2026-12-23) | A gauge changed on one of two sheets: "Mismatched parameters in connected wire segments" with the wire on both sheets (after `relink`); strip length 1574803 read as 4.0 mm |
| P9 step 1, P9b (2026-12-23) | `.PrjMbd` refused with the way to `get_multiboard_data`; kit BOM file written, not overwritten unless asked |
| P13 (2026-12-23) | Original against edited scratch sheet: the wires, cable, no-connects and parameters changed since are listed, no other |
| P11c (2026-12-23) | Parameters of a connection point set, changed, blanked, deleted, and kept through a move, a view render and an import; a new point with a parameter; a shield with a drain wire held by a point: in the file, routes equal to Altium's; not deleted while it holds the shield, released and taken again; an unknown key refused |
| P10b (2026-12-23) | Violations with sheet, object and area; project, `.WirDoc` and `.LdrDoc` parameters added, changed (id kept) and removed, also the last one; check mode set and set back; withdrawn and wrong-group checks refused; parameter and mode of a `.PrjPcb`. Not run: a violation on a board schematic |
| FX1 import and drawing checks (2026-12-23) | A stale wire description: `attempts` 2, `project_reloaded`, up to date; nothing to import: one attempt; unsaved project file: refused with the reason, the project stays open; drawing with a cable: no false difference, a wire taken out of the cable reported until the drawing is imported; a note moved to the exact place. Found and fixed: an explicit reload of an unsaved project hung on Altium's question |
| P7 steps 2, 3 (2026-12-23) | Jumper 80 mm and back to the bundle length with its warning; a layout with a cable: `matches` true |
| P2 steps 3, 7 (2026-12-23) | A connector without a view split over two points, then given its physical view: split kept after the reload. Two wires of a twist split over two points are reported as unrouted with that reason. One cable as two objects of one designator (placed by script): both linked, imported and routed, `matches` true |
| P7 step 1 (2026-12-23) | Cable part, twist, crimp and a deleted connector: `out_of_date` lists exactly these and its three wires, the import does the same and removes its point, then up to date. A wired connector is not removed without its wires. Found: a cable named without corners went to 0, 0 (fixed, P11d) |
| P12b (2026-12-23) | Sheet added with its template, moved, removed; the last items guarded; callouts on a connector, bundle, covering, connection point and free point drawn on their objects, moved with the view, kept by an import; the callout of a deleted covering went with it; a BOM callout without line numbers refused |
| P11d (2026-12-23) | Data of a named and of an unnamed cable off the grid set, moved together with data, renamed, component type, library sync with three cables: read back, no rectangle moved, wires still linked. A second twist, shield and cable of one designator: linked, data taken over, repeating the call adds none; an ambiguous name and another part refused. Length unit cm and back to mm. A shield moved without `style` keeps its pin. A new mark at the place of one that moves away in the same call: both right, also when repeated; a new name given twice refused |
| Regression (2026-12-23, final code of the three waves) | 31 entries on a fresh scratch copy: equal to the run of the same day before the last packages, except fields that are new; the screenshot step not run (workstation locked) |
| P11b (2026-12-23) | Tap placed and linked, wrong tap refused, tap linked again after a reroute and in a copied region; connector turned, mirrored, moved and turned back with its wires; kind, twist and shield data in the file. A two-part connector: one part turned and turned back with its 16 wires |
| P3 (2026-12-23) | Callout, component view (`remapped_items`), connection table and a text in a new font copied from another drawing, rendered as in the source; a callout without its view refused |
| P14 (2026-12-23) | Loader check equal (12 blocks, 4 connections), also after `edit_multiboard_schematic`; PDF, SVG and PNG (from the PDF) complete, refusals right, the document unchanged. the same on a system of 5 PCB modules. Not run: the first check of an Altium session, a multi-sheet schematic, unsaved changes |

## Wave 1

**P1, lengths of a crimp (Q1).** Wiring diagram with connector P1, crimp T-1 in pins 1 and 2, pin 3
empty; T-1 and T-2 are two crimps of the DbLib whose table has no length column. The lengths are
RECORD 41 under the crimp, or under the pin (113).

8. **User**: type a strip and a pull-off length in Altium on pin 2's crimp, on the empty pin 3 and on a
   no-connect; save. Expected in the file: integers (5 mm = 1968504). Then put T-2 into both pins:
   the same integers on the crimps.

**P5, output jobs.** **User**: open the BOM of a folder container in Excel, run the container: refused,
`locked_files` names it, Altium not called.

**P9, multi-board.** Scratch copy of a multi-board project, `MCP_Test_...`.

2. **User**: in the schematic, import a harness project for one harness connection (Altium writes
   `HarnessDesignator`), save all. `get_multiboard_data`: `matched_by` is `harness_designator`.
3. **User**: rename a net on one PCB of the project, Design > Import Changes on the multi-board
   schematic, leave the conflict unresolved, save. `conflicts` lists the pin with both names and
   there is a `net_conflict` issue.

**P6, wiring reading.** Steps 1 - 3 need objects placed by hand.

1. **User**: on a scratch sheet a wire P1.1 - J1.1 (net A), a tap on it with a branch to J1.2 (net B);
   save. `get_harness_data`: `style` "tap", `through_wire` and `branch_wires` right, both J1 pins on
   net A. `check_harness_wiring(altium_check=True)`: no mismatch.
2. **User**: delete the branch, save. `check_harness_wiring`: `unnecessary_tap`; the same in Altium's
   Messages after Validate.
3. **User**: on a copy of a sheet with logical signals swap two wire ends at one connector, save.
   `check_harness_wiring`: 2 `unwired_connection`, 2 `wrong_pin`; the same in Messages.

Closed-beta objects (150, 152) cannot be tested without a document that holds them.

**P7, layout drawing against its wiring diagrams.**

4. **User**: turn on `HarnessDesign.Embed3DModel`, save a layout with a physical view:
   `embedded_3d_models.count` above 0. Turn it off, then any `edit_harness_layout`: success, with the
   warning "dropped N of N".

**P10, switched-off checks.** Scratch `MCP_Test_ERC.PrjHar`: one wire with a free end, "Unterminated
wire" (Type129) on, saved. First run of the changed `GetERCViolations`: do step 1 before anything else.

2. **User**: set "Unterminated wire" to No Report, OK, do not save. Repeat: violation gone,
   `project_unsaved` true, the note says that the file may differ.
4. Focus a scratch .PrjMbd, call without a path: refused without a compile, names `get_multiboard_data`.
5. **User**: on a scratch .PrjPcb set one pair of the connection matrix that is on by default to No
   Report, save. The pair is in `connections_off`, and a clean result has the note.

**P8, drawing against its layout.** **User**: type over one dimension in Draftsman, save:
`get_harness_drawing_data` reports `dimension_overridden`.

## Wave 3

**P15, output job options.** Scratch copy of a project with a variant "V1". Each step is `edit_outjob`, then
`run_output_jobs`; **user**: compare with the OutJob opened in Altium.

1. A BOM output on a .BomDoc source with `replace_bom_document_settings` true: the report matches the list
   in the reply, not the BOM document.
2. `set_bom_options` `template` <an Excel template> with format "excel_automation" (starts Excel),
   `not_fitted` true: as set.
3. `set_variant` "V1" for the file, then "" for one print: the others stay on V1.

**P11, strip lengths and layout style.** Layout:

8. Look of COV1 as `braiding`, `fill_color` 192, `border_color` 255, opaque: exactly RGB 192,0,0 with a bright
   red border. **User**, wiring: the panel shows 5 mm on a crimp given `strip_length` 5.
12. A custom sheet size (**user** sets it), then `sheet_style` "A3": UseCustomSheet absent, SheetStyle=1.
13. **User**, optional: metres in the GUI, move CP1, save: B1 takes the drawn length (proves D79).

**P12, drawing edits.** On the scratch drawing `MCP_Test_T3_Harness.HarDwf`:

1. **User**: save it in Altium, then `get_harness_drawing_data`: the table options, units, title block
   parameters and callouts set by the tools are all kept.
2. **User**: save a filled `.MbDwf`; `get_harness_drawing_data`: parts, side and scale as Altium shows them.

**P13, version comparison (no call to Altium; the user edits the files).** Scratch copy of a harness project,
committed in a git folder of its own. After each step **user** saves in Altium, then
`compare_harness_versions(new_path=<.PrjHar>, revision="HEAD")`:

1. Change one wire's part: `changed` true, `wiring.counts` {"wires": {"updated": 1}}, the difference
   "part: A -> B", no `connections`. Undo it.
2. Save again without an edit: `changed` false.
3. Change only the sheet size: `changed` null, `not_compared` names SheetStyle. Undo it.
4. Copy a sheet in Altium (new UniqueIDs) and compare the copy with the original: `changed` false,
   `paired_by_designator` filled.
