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
| P10b (2026-12-23) | Violations with sheet, object and area; project, `.WirDoc` and `.LdrDoc` parameters added, changed (id kept) and removed, also the last one; check mode set and set back; withdrawn and wrong-group checks refused; parameter and mode of a `.PrjPcb`. Not run: a violation on a board schematic |
| P7 steps 2, 3 (2026-12-23) | Jumper 80 mm and back to the bundle length with its warning; a layout with a cable: `matches` true |
| P11b (2026-12-23) | Tap placed and linked, wrong tap refused, tap linked again after a reroute and in a copied region; connector turned, mirrored, moved and turned back with its wires; kind, twist and shield data in the file. Not run: a two-part connector |
| P3 (2026-12-23) | Callout, component view (`remapped_items`), connection table and a text in a new font copied from another drawing, rendered as in the source; a callout without its view refused |
| P14 (2026-12-23) | Loader check equal (12 blocks, 4 connections), also after `edit_multiboard_schematic`; PDF, SVG and PNG (from the PDF) complete, refusals right, the document unchanged. the same on a system of 5 PCB modules. Not run: the first check of an Altium session, a multi-sheet schematic, unsaved changes |

## Wave 1

**P1, lengths of a crimp (Q1).** Wiring diagram with connector P1, crimp T-1 in pins 1 and 2, pin 3
empty; T-1 and T-2 are two crimps of the DbLib whose table has no length column. The lengths are
RECORD 41 under the crimp, or under the pin (113).

8. **User**: type a strip and a pull-off length in Altium on pin 2's crimp, on the empty pin 3 and on a
   no-connect; save. Expected in the file: integers (5 mm = 1968504). Then put T-2 into both pins:
   the same integers on the crimps.

**P2, a split connector (Q2).** Layout with J1 (three wired pins or more, a physical view) on CP1, a
second point CP2, bundles from both.

3. `connectors=[{"designator": "J1", "view": "physical"}]` on a split connector without a view: same
   split after the project reload.
6. The split of one pin (`"pins": {"J1": ["3"]}` on CP2) and `rerender_views=["J1"]` on a two-part connector with equal designators ("1:1", "2:1").
7. A cable drawn as two objects with one designator, imported: `check_harness_bundles` `matches` true.

**P5, output jobs (Q12).** OutJob with container Reports (generated files, folder Rep, one BOM) and
Docs (PDF, folder Rep2, file d.PDF).

1. Run both: Reports has `output_folder`, `files_written` with the BOM, `output_verified` true.
2. **User**: open the BOM in Excel, run Reports: refused, `locked_files` names it, Altium not called.
3. All outputs of Reports off, run: "No file was written or changed".
4. Reports release managed: `files_written` under the project's output path.

## Wave 2

**P9, multi-board.** Scratch copy of a multi-board project, `MCP_Test_...`.

1. `get_erc_violations(project_path=<the .PrjMbd>)`: refused, names `get_multiboard_data`.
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
4. Two sheets sharing a broken wire: `add_harness_wiring(wire_updates=...)` changes the gauge on one;
   `get_erc_violations` on the .PrjHar: "Mismatched parameters in connected wire segments", both sheets.
5. A crimp with `StripLength` 1574803, saved: `get_harness_data` gives 4.0 mm.

Closed-beta objects (150, 152) cannot be tested without a document that holds them.

**P7, layout drawing against its wiring diagrams.**

1. On an up-to-date layout: change a cable part, a twist and one crimp in the .WirDoc, delete a
   connector alone on its point, save. `get_harness_data(<LdrDoc>, fields=["out_of_date"])`:
   `up_to_date` false, exactly these changes plus the wires of the deleted connector.
   `import_harness_changes`: the same in `changes`, the point in `connection_points_removed`, then
   `out_of_date.up_to_date` true.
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

**P8, drawing against its layout.** Renamed copy of a harness project with an up-to-date .HarDwf
(wiring list, connection table, BOM, layout view).

1. `get_harness_drawing_data(<copy>.HarDwf)`: `out_of_date.out_of_date` false, no `table_out_of_date`,
   `layout_data_out_of_date` or `empty_layout_picture`.
2. Change one bundle length on the .LdrDoc with `edit_harness_layout`, repeat 1:
   `layout_data_out_of_date` names the bundle; table rows with the field length only for wires on it with a
   calculated length.
3. `import_harness_changes` on the .HarDwf, repeat 1: false again. This one checks our reading against what
   Altium writes.
4. **User**: type over one dimension in Draftsman, save: `dimension_overridden`.

**P9b, kit BOM.** Reads saved files only, so nothing runs in Altium. After a restart of the MCP server:

1. `get_kit_bom(file_path=<.PrjMbd>, include_parts=true, csv_path=<new .csv outside the project>)`:
   success, `csv.rows` = lines + parts; **user**: accents and part numbers intact in Excel.
2. The same call again: refused, the file exists. With `overwrite=true`: replaced.

## Wave 3

**P15, output job options (Q12).** Scratch copy of a project with a variant "V1"; OutJob with a BOM output
(source: the project), two schematic prints, a PDF container Docs and a folder container Files. Each step
is `edit_outjob`, then `run_output_jobs`; **user**: compare with the OutJob opened in Altium.

1. `set_bom_columns` ["Designator", "Comment", "Quantity"], `set_bom_grouping` ["Comment"],
   `set_bom_sorting` [{"column": "Designator", "descending": true}], `set_bom_options` format "csv",
   quantity 3: the CSV has these columns, order, grouping and sorting.
2. A BOM output without a General item, source the project: `set_bom_columns`, the CSV has those columns.
   The same on a .BomDoc source: refused; with `replace_bom_document_settings` true the report matches the
   list in the reply, not the BOM document.
3. `set_bom_options` view "flat", then `template` <an Excel template> with format "excel_automation",
   `not_fitted` true: as set.
4. `set_output_order` Docs [print 2, print 1]: PDF pages in that order.
5. `set_container` Docs `one_file_per_output` true: one PDF per output; note names and folder, all in
   `files_written`. Then `pdf_a` "2b", `one_file_per_output` false: the PDF's properties show PDF/A-2b.
6. `set_container` Files `timestamp_folder` true: a new stamped folder, not verified. Then false,
   `name_files_by_output` true, `subfolder` "output_name": note where the files land.
7. `set_container` Files `release_managed` true. On a release managed PDF container `add_container` with a
   file name only stays managed; `set_container` folder "Out": the PDF lands in Out, managed is off, and
   the result says so.
8. `set_variant` "V1" for the file, then "" for one print: the others stay on V1.

**P11, strip lengths and layout style.** Layout:

8. Look of COV1 as `braiding`, `fill_color` 192, `border_color` 255, opaque: exactly RGB 192,0,0 with a bright
   red border. **User**, wiring: the panel shows 5 mm on a crimp given `strip_length` 5.
12. A custom sheet size (**user** sets it), then `sheet_style` "A3": UseCustomSheet absent, SheetStyle=1.
13. **User**, optional: metres in the GUI, move CP1, save: B1 takes the drawn length (proves D79).

**P12, drawing edits (Q4).** Renamed scratch copy of a harness project whose `.HarDwf` has a connection
table (CT), a wiring list (WL), a BOM table, two notes of 2 or more elements and a component view with a
projection. After each `edit_harness_drawing`: `success`, `read_back` true, `reopened` true if it was open;
then `render_harness_drawing`.

1. `set_table_options` CT `display_mode` "all_cavities", `units` "in", `precision` 1; `set_table_columns` CT
   [{"name": "Crimp", "caption": "Contact"}]; `set_table_options` WL `limit_page_height` true,
   `max_page_height_mm` 60: every cavity, inches with 1 decimal, header "Contact", WL cut at 60 mm.
2. `set_table_options` BOM `limit_page_height` true, `max_page_height_mm` 60: at most 60 mm high, not 16
   (confirms the mm unit).
3. `set_table_options` BOM `view_mode` "flat": `needs_import`, `bom_tables_without_rows` in the review, an
   empty table. After `import_harness_changes`: rows printed, the key gone, steps 1 and 2 kept.
4. `set_document_options` `units` "mil", `decimal_separator` ","; `set_parameters` {<a name a title block text
   shows>: "TEST"}: both visible. A title block text whose layout parameter is "*": note what is printed
   (expected "*"), then type a value without override. **User**: save in Altium, read again: all kept.
5. Callout with `note_item` on the second note. `edit_note_element` add "TEST" at 1 in the first note, then
   move the first note below and right of the second: the printed numbers match `renumbered_callouts` and
   `first_number`.
6. `add_callout` with `bom_item` (border circle), with `component_parameter` "Description", and with
   `bom_item` + `custom`: the BOM line number in a circle, the description, both texts, no "[N/A]". A
   parameter without a value: refused.
7. Repeat the import and the render: all of it still there.
8. **User**: save a filled `.MbDwf`; `get_harness_drawing_data`: parts, side and scale as Altium shows them.

**P13, version comparison (no call to Altium; the user edits the files).** Scratch copy of a harness project,
committed in a git folder of its own. After each step **user** saves in Altium, then
`compare_harness_versions(new_path=<.PrjHar>, revision="HEAD")`:

1. Change one wire's part: `changed` true, `wiring.counts` {"wires": {"updated": 1}}, the difference
   "part: A -> B", no `connections`. Undo it.
2. Save again without an edit: `changed` false.
3. Change only the sheet size: `changed` null, `not_compared` names SheetStyle. Undo it.
4. Copy a sheet in Altium (new UniqueIDs) and compare the copy with the original: `changed` false,
   `paired_by_designator` filled.
