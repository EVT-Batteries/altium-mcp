# Handover: altium-mcp harness support

Snapshot of 2026-12-23, feature plan in work. A fork of coffeenmusic/altium-mcp (upstream merged up to v0.8.1) that
creates, edits, syncs and verifies Altium Designer harness projects (`.PrjHar`, `.WirDoc`,
`.LdrDoc`, `.HarDwf`) and multi-board schematics with a local CSV-backed DbLib, and stays
generic: no design, workspace, company or user names, no machine paths (`AGENTS.md`).

Read `AGENTS.md` and the skill `.agents/skills/altium-mcp-development/SKILL.md` before touching
anything.

| Where | What |
|---|---|
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Decisions in force (D1-D12 **unreviewed**, rechecked on 26.12 and against Altium's documentation in tables there; D13-D21 accepted; D22-D24, D26-D29 **unreviewed**; D25, D30, D31, D49, D50, D52, D53 the user's; D32-D43, D46, D47, D51 **unreviewed**; D44, D45 accepted with the merge; everything from D54 on **unreviewed**), approaches that failed, each tagged with the Altium build it was last tried on |
| [`docs/PLAN_ALTIUM_26_12_FEATURES.md`](docs/PLAN_ALTIUM_26_12_FEATURES.md) | **The next work**: defects of today's tools, every harness and multi-board feature the tools lack, the packages for subagents, the serial live queue, what is impossible and why |
| [`docs/LIVE_TESTS_26_12.md`](docs/LIVE_TESTS_26_12.md) | Exact live tests of the merged packages, each with its result; the ones that need the user |
| Skill [`altium-release-review`](.agents/skills/altium-release-review/SKILL.md) | How to review an Altium release: documentation snapshot, decompiling, feature options, script names, coverage review |
| [`docs/PLAN_DRAFTSMAN_API.md`](docs/PLAN_DRAFTSMAN_API.md) | What Draftsman's script API can and cannot do, the tool-by-tool route, the steps; the other file readers worth an API cross-check |
| [`references/altium-upgrade.md`](.agents/skills/altium-mcp-development/references/altium-upgrade.md) | Findings of the 26.7.1 -> 26.12.2 review, feature gates; every 26.7 workaround rechecked on 26.12; state of the local decompiled trees |
| [`references/altium-api-findings.md`](.agents/skills/altium-mcp-development/references/altium-api-findings.md) | Non-obvious Altium behaviour: bridge, DelphiScript, pump, multi-part connectors, `.LdrDoc` script API, physical views, wire lengths |
| [`references/wirdoc-format.md`](.agents/skills/altium-mcp-development/references/wirdoc-format.md) | File formats: wiring diagrams, layout drawings (26.12 additions), views, Draftsman |
| [`docs/PLAN_BRIDGE_PUMP.md`](docs/PLAN_BRIDGE_PUMP.md) | The pump plan; Phase 4 (upstream PRs) open |
| [`docs/UPSTREAM_SYNC_2026-12-21.md`](docs/UPSTREAM_SYNC_2026-12-21.md) | The upstream v0.8.1 merge: what upstream changed, conflicts and resolutions (D44, D45), the live regression (pre-merge against merged) |
| [`docs/REVIEW_2026-12-01.md`](docs/REVIEW_2026-12-01.md), [`docs/UPSTREAM_SYNC_2026-12-01.md`](docs/UPSTREAM_SYNC_2026-12-01.md) | The 2026-12-01 night run and the upstream v0.8.0 merge (reference) |
| [`HANDOVER_LOG.md`](HANDOVER_LOG.md) | Session history and older snapshots (grep it by date, tool or ID; never read it whole) |

## Current State

| Item | State |
|---|---|
| Altium | **26.12.2** (build 26.12.2.9, `.NET 10`), the only build on the current machine (26.7.1 is still in the registry, its folder gone); `ALTIUM_MCP_EXE` pins it. Review of 2026-12-14: no regression in the tools, one in the install discovery (fixed, D13) |
| Decompiled | `~/.altium-mcp/decomp/src/26.12.2/`: 69 assemblies (clean copies of 12 in `src_clean/`, use them for the next diff); baseline `src/26.7.1/` holds five, 26.7 can no longer be decompiled here |
| Coverage review | 2026-12-22, whole documentation and code: 427 capabilities examined, 90 covered; 15 defects found in the tools |
| Feature plan | waves 1 (defects F1 - F15) and 2 (readers, out-of-date checks, multi-board trace, `get_kit_bom`, switched-off checks) and 3 (writers) merged, each package read by a second reader and **run live on scratch copies** (results: `docs/LIVE_TESTS_26_12.md`). In work: P11d (cables edited without corners, a second object of one cable / shield / twist, length unit of a wiring diagram). Waiting: C5 and D6 (probe Q9 can crash Altium), D7 (needs a real `.MbDwf`), the second object of one name (W6). Branch `feat/harness-gaps`, State column in the plan |
| Failed approaches | all retried on 26.12 (2026-12-14), each tagged with its result in `docs/DECISIONS.md`: two now work (`GetBundleContent(Bundle)`, `TList` items into typed parameters), the shown-view-without-picture crash is guarded in code (live check open), the Draftsman import without `.BomDoc` still wedges (the tool now adds a default `.BomDoc` first, D21), the rest still fail or were not retried for a stated reason |
| Branch | `feature/harness-support`, pushed 2026-12-22: contains the upstream v0.8.1 merge (accepted) and the feature plan. `sync/upstream-2026-12-21` is merged into it |
| Upstream | v0.8.1 (`e4b2263`) merged: its 26.12 PcbLib fix, script host-access refusal, ERC suppression, `replace_component` and DbLib work taken as is; three conflicts merged by hand (D44, D45) |
| Running MCP server | restarted 2026-12-23 on `feature/harness-support`; what is only on `feat/harness-gaps` needs the fast-forward and another restart |
| Routing | `harness_routing.py` (port of Altium's collector) matched Altium's own bundle content on all 8 real layouts (78 bundles); the old shortest-path mirror missed 14 wires in one bundle |
| Unit tests | 2175 passed, 7 skipped (no Altium, no design files); set `TMP` / `TEMP` to an own folder when several runs share the machine |
| Bridge transport | default `launch`; the pump is opt-in (`auto` / `pump`, config `bridge_transport` or env `ALTIUM_MCP_TRANSPORT`) |
| Verified live | 2026-12-21 (upstream merge): a 27-step regression on renamed scratch copies, pre-merge against merged code, equal step for step (launch), 13 bridge steps through the pump; `get_footprint_primitives` dumps a footprint on 26.12 (`docs/UPSTREAM_SYNC_2026-12-21.md`). 2026-12-15: wire lengths against Altium on 8 real layouts (138 wires, D40) and wire end pins on 12 real wiring diagrams (166 wires, D41), all equal; Draftsman API read check, in-place edit, template refresh, a drawing in mil, table component / view border / note text (D35-D38), the SVG render fallback (D39: layout and component views drawn), stripe, segment view, dragged wires and no-connects, screenshots unlocked. Earlier: wiring diagrams (`add_harness_wiring`, `sync_harness_library`, `check_harness_wiring`, `get_harness_data`), layouts (`edit_harness_layout`, `import_harness_changes`), Draftsman (`get_harness_drawing_data`, `edit_harness_drawing`, `render_harness_drawing`), multi-board (`get_multiboard_data`, `edit_multiboard_schematic`), `open_project`. On 26.12.2 (2026-12-14): status, open documents, sandbox, `open_project`, a wiring write, a layout import, the new layout options, a PCB iterator probe |

Module map (`server/`): `main.py` (upstream tools, bridge, `_tool`, shared helpers),
`altium_install.py` (finding X2.EXE, its version), `harness_routing.py` (wire -> bundle routes), `bridge_transport.py` (launch / pump / auto),
`harness_tools.py` (wiring + layout tools), `harness_drawing_tools.py` (Draftsman),
`multiboard_tools.py`; readers and checks `harness_parser.py`, `harness_layout.py`, `harness_layout_points.py` (connection points: parameters, shields), `harness_layout_keys.py` (keys a layout entry takes),
`harness_flat_layout.py`, `harness_wire_side.py`, `harness_check.py`, `harness_drawing.py`, `draftsman_view.py`,
`drawing_render.py`, `multiboard.py`, `multiboard_edit.py`, `csv_dblib.py`, `harness_connections.py`
(which pins the wiring joins, parts of a connector), `harness_sync.py` (layout against wiring diagrams),
`harness_drawing_sync.py` (drawing against layout), `harness_drawing_info.py`, `kit_bom.py`,
`erc_modes.py` (switched-off checks), `output_check.py`, `harness_termination.py` (strip lengths by name),
`harness_length_unit.py` (what a layout's unit changes), `harness_drawing_tables.py`,
`harness_drawing_document.py`, `harness_drawing_notes.py`, `harness_drawing_fields.py`,
`harness_drawing_pages.py` (sheets), `harness_drawing_layout_view.py` (callouts on a layout view) (drawing edits),
`harness_compare.py` (two versions of a harness), `harness_placement.py` (taps, turns, twist / shield data),
`erc_locations.py` (place of a violation), `project_settings.py` and `parameter_sections.py`
(`edit_project_settings`), `outjob_edit.py`, `outjob_create.py`, `multiboard_check.py` (our reader against
Altium's), `multiboard_picture.py` (export of the block diagram); Pascal
`AltiumScript/harness_wiring.pas`, `harness_layout.pas`, `multiboard_document.pas`,
`Altium_API.pas` (dispatch), `other_utils.pas`; tests with the synthetic project
`tests/harness_fixture.py`.

## Waiting on the user

1. Review D1-D12, D22-D24, D26-D29, D32-D43, D46, D47, D51 and all from D54 on (`docs/DECISIONS.md`); D39
   makes the SVG export `render_harness_drawing`'s fallback (the bitmap on request only); D40 /
   D41 add Altium cross-checks of wire lengths and wire end pins; D42 the layout connectors'
   wire-side check (`harness_wire_side.py`), D43 `set_layout_source`.
2. Restart the MCP server after `feature/harness-support` moves to `feat/harness-gaps`.
3. Close the scratch projects `MCP_Test_...` in Altium's Projects panel.
4. The tests marked for the user in `docs/LIVE_TESTS_26_12.md`; with the user present also Next Steps 2, 3
   and 5 (Q9 and Q14 of the plan's live queue).

## Next Steps

0. **Finish the packages in work** (plan, State column), each with its steps in
   `docs/LIVE_TESTS_26_12.md`, then fast-forward `feature/harness-support`.
1. **Feature plan** (`docs/PLAN_ALTIUM_26_12_FEATURES.md`, approved 2026-12-22): wave 1 fixed the
   defects F1 - F15, wave 2 completed the readers and added the kit BOM, wave 3 the writers. The
   State column of its section 4 says what is done. Code and unit tests by subagents in
   worktrees, everything live in one serial queue (D47). Steps 2, 3 and 5 below are its Q14,
   step 4 is its M6; step 6 is independent.
2. **Pump, with the user present**: a hung command through the pump: no Stop while Altium is
   hung; after a Stop, Altium's access-violation report closed by the server and commands
   falling back to launch; then `DEFAULT_MODE = auto`. Also (b) sandbox through the pump,
   (d) a dialog raised during a command holds the bridge until the 120 s watchdog (failing at
   once, naming the dialog, belongs here too).
3. **Hand-assigned bundle routing on a real assignment** (needs the user's hands): assign a wire
   to a detour bundle in Altium's Assign Objects to Bundle dialog on a scratch layout, save, run
   `check_harness_bundles` (D14 / D18). No script route exists (failed approaches).
4. **Multi-board API cross-check** (`docs/PLAN_DRAFTSMAN_API.md`, last section, item 1; items 2 and 3 done: D40,
   D41): `ISystemDesignServerModule.GetDocumentDataByPath` -> `ISdDocument` nets (pins,
   mated pins, conflicts) against `multiboard.py`'s traced nets; reachability from
   DelphiScript unproven, probe first. The only place Altium merges nets across splices and
   harnesses (a harness document's nets are one per wire, D41).
5. **Shown physical view without a picture** (relax the keep-hidden rule?): reproduce live with a
   connector copied onto a scratch wiring diagram, wired, imported into the layout, given a view
   that is shown before `RENDER`, saved, project reloaded, then reopened. Can crash Altium.
6. **Robustness** (from salitronic/eda-agent; change what the server stops, so with the user):
   Stop only a confirmed halt; pump shutdown on Altium exit (`Client.IsQuitting`); per-request
   exchange files with a protocol version; a `maintenance.json` marker during pump restarts.
   The bridge watchdog could also notice Altium exiting mid-command, as `run_altium_script`
   now does (D33). **Long steps without progress** (2026-12-15, a 5 MB layout with many
   connector pictures): `edit_harness_layout(rerender_views=[2 views])` and its pin repair each
   passed 120 s without progress and finished 30-60 s later (Altium not responding meanwhile);
   the result said "outcome unknown" and the second run of the re-render (the pin repair) was
   never started, leaving the views' pins unassigned until a repair-only call. One
   `run_output_jobs` with 5 containers hit the watchdog after the fabrication PDF (about 65 s)
   and was Stopped before BOM / Manufacturing Data. Report progress from these runs (per view,
   per container), or let the watchdog wait while Altium is busy but alive, as it already does
   while `sandbox.altium_hung()`.
7. Smaller: **Draftsman API** (`docs/PLAN_DRAFTSMAN_API.md`, done: D35-D38): a live move on a
   drawing in mil (unit-tested only), the inert setters on a new Altium build; D25 on a real WPF "Error" box (unit-tested only); the generic tools' harness
   fallbacks still in DXP units (D30); the upstream issue and PR split (pump plan Phase 4);
   ruff: add no findings (`main.py` has 1, F541, upstream's).

## Active Watchouts

- **The user commits and pushes.** Before handing over, `git grep` the change for project,
  company and user names and for absolute paths.
- **One Altium operation at a time.** Announce "using Altium now" / "Altium free" around live
  bursts. On `executor_wedged: true` or "Altium did not start the command (not executed)", stop
  and ask the user to clear Altium.
- **Several Altium builds installed**: `ALTIUM_MCP_EXE` pins one (D17); without it the server
  follows the running one (D13). `get_server_status` shows `altium_exe` and its source. Files saved by 26.12 (wiring MinorVersion 12, layout
  17) may not open in older builds.
- **26.12-only setters** (`covering_type`, `closure_type`, `view_rotation`) are refused on older
  builds through `MIN_ALTIUM` (D19); register every new 26.12 member there (an unknown member
  pauses the script).
- **Not covered by a live run**: the cases listed as open in `docs/LIVE_TESTS_26_12.md`. Run them on
  scratch copies first: a mistake in Pascal pauses Altium's script debugger mid-edit.
- **A layout import can use the wiring diagram Altium holds in memory**: after a change of the
  `.WirDoc` the import repeats itself once after a project reload (`attempts`, `project_reloaded`), but not
  while a project file has unsaved changes: save the project first (D98).
- **Multi-board schematic**: a net listed as `not_followed` goes on through a connection without
  stored pin pairs. Altium's own multi-board checks run only in Altium.
- **Clean check results**: Altium reports nothing for a check set to No Report. `get_erc_violations`
  lists those in `checks_off` and `connections_off`; read them before calling a project clean.
- **Closed-beta objects** (records 150, 152): Altium removes them when it loads a harness document.
  The tools refuse to save one that holds them (D66).
- **Embedded 3D models of a layout**: any save removes them while `HarnessDesign.Embed3DModel` is
  off (the default). The tools warn when a save dropped them (D68).
- **Unnamed wires** (comment `*`): `net` is a label; group pins by `connection`.
- **Bundle routes**: never trust the reader alone; `edit_harness_layout` / `import_harness_changes`
  fail on a `bundle_check` mismatch with Altium (D18). A snapped layout label follows its bundle
  (26.10+): moves of it do not hold (D20 warns).
- **The running MCP server keeps old code until the IDE restarts**: run changed tools through
  `scripts/call_tool.py` with the server's venv. A bridge code change gives a new pump hash.
- **Never test a write on a real document**: renamed scratch copies inside a scratch project,
  diffed, closed in Altium afterwards; never close a project by script; open one with
  `open_project`. Close a scratch document in Altium before overwriting it on disk.
- **Never recreate wiring diagram objects** (the layout links by UniqueID); never copy a
  `.WirDoc` on disk inside a project; never `Client.OpenDocument` an open document.
- **Bridge = one merged script file**: unique routine / global names, no call cycles; check with
  `script_bundle.bundle_text(...)`; pump units never in `Altium_API.PrjScr`; `.pas` files CRLF.
- **Layout links are reliable only after a reload**: save, close, reopen, save, verify from file.
- **Physical views**: never remove an image parameter by script; keep a new view hidden until
  rendered; split view creation, project reload and library update into separate runs; after a
  render or import read `empty_physical_views` and repair with `rerender_views="empty"`.
- **A Draftsman drawing needs its project's `.BomDoc`**: without it an import waits on modal
  "Missing ActiveBom document" boxes and wedges the executor; `import_harness_changes` now adds
  `<project>.BomDoc` with Altium's defaults first and reports `bom_document_added` (D21): tell
  the user. Any other Draftsman update outside that tool still needs it.
- **Draftsman's boxes are WPF windows**: the recovery closes the "Error" ones (D25), never
  others; closing a modified `.HarDwf` prompts "Save changes?" even with `PromptToSave=False`:
  close a scratch drawing only unmodified, or ask the user to answer.
- **`ExportToBitmap` can crash Altium** (D32) and leaves layout and component views empty:
  `render_harness_drawing` uses it only with `method="bitmap"`; its fallback is the SVG export
  (D39). Never close a drawing right after an export; an export leaves a drawing it opened
  open.
- **Nothing is sent to an Altium that exited** (D33): a crash ends the call with
  `altium_exited`; ask the user to start Altium, or reopen their projects with `open_project`.
- **`get_harness_data` gives mils** (D30): never multiply its locations by 10 again.
- **`sync_harness_library` follows the DbLib's field options** (D22): with Remove From Design
  "Do not remove", an emptied column is blanked, not deleted; "Do not update" / "Do not add"
  hold values back (`held_by_field_options`).
- **Moving a connector drags its wires' ends** (D29): re-route the end segments afterwards;
  `drag_wires: False` keeps the old behaviour (ends left off the pins).
- **`get_screenshot` refuses on a locked workstation** (D27): nothing visual can be checked then.
- **Covering / layout label `Description` lasts until the drawing is next loaded** (D1);
  `run_output_jobs` with `outjob_path` rewrites it before harness BOM outputs (D11).
- **Coverings start at the leftmost outer end of their covered chain**; offsets of a new
  covering need an empty update first (the tool does both).
- **Twisted wires are routed together**: no shared bundle, none routed (`unrouted_reason`).
- **`find_dblib` skips `*.template.DbLib`**; pass `dblib_path` when a machine has several.
- **A launch while Altium shows a modal dialog starts a second instance**: both transports
  refuse with the dialog named; never relaunch past it.
- **Keep watchdog stops rare** (6 in a row once crashed Altium); no Stop while Altium is hung.
- Write patch and probe scripts with a file-writing tool, not shell heredocs (the shell eats
  backslashes).
