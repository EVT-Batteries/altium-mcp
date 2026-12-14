# Handover: altium-mcp harness support

Snapshot of 2026-12-14. A fork of coffeenmusic/altium-mcp (upstream merged up to v0.8.0) that
creates, edits, syncs and verifies Altium Designer harness projects (`.PrjHar`, `.WirDoc`,
`.LdrDoc`, `.HarDwf`) and multi-board schematics with a local CSV-backed DbLib, and stays
generic: no design, workspace, company or user names, no machine paths (`AGENTS.md`).

Read `AGENTS.md` and the skill `.agents/skills/altium-mcp-development/SKILL.md` before touching
anything.

| Where | What |
|---|---|
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Decisions in force (D1-D16 **unreviewed**), approaches that failed (**don't retry them**) |
| [`references/altium-upgrade.md`](.agents/skills/altium-mcp-development/references/altium-upgrade.md) | Decompiling Altium; checklist for a new Altium build; the 26.7.1 -> 26.12.2 findings |
| [`references/altium-api-findings.md`](.agents/skills/altium-mcp-development/references/altium-api-findings.md) | Non-obvious Altium behaviour: bridge, DelphiScript, pump, multi-part connectors, `.LdrDoc` script API, physical views, wire lengths |
| [`references/wirdoc-format.md`](.agents/skills/altium-mcp-development/references/wirdoc-format.md) | File formats: wiring diagrams, layout drawings (26.12 additions), views, Draftsman |
| [`docs/PLAN_BRIDGE_PUMP.md`](docs/PLAN_BRIDGE_PUMP.md) | The pump plan; Phase 4 (upstream PRs) open |
| [`docs/REVIEW_2026-12-01.md`](docs/REVIEW_2026-12-01.md), [`docs/UPSTREAM_SYNC_2026-12-01.md`](docs/UPSTREAM_SYNC_2026-12-01.md) | The 2026-12-01 night run and the upstream v0.8.0 merge (reference) |
| [`HANDOVER_LOG.md`](HANDOVER_LOG.md) | Session history and older snapshots (grep it by date, tool or ID; never read it whole) |

## Current State

| Item | State |
|---|---|
| Altium | **26.12.2** (build 26.12.2.9, `.NET 10`) tested; 26.7.1 still installed beside it. Review of 2026-12-14: no regression in the tools, one in the install discovery (fixed, D13) |
| Branch | `feature/harness-support`, pushed up to `2526ad5` (2026-12-09) |
| Not committed (2026-12-14) | Running Altium wins over the saved path (D13); routing through hand-assigned bundles (D14); `edit_harness_layout` `covering_type` / `closure_type` / `view_rotation` and their reads (D15, D16); skill scripts `decompile_altium.py`, `altium_api_diff.py`, `record_fields_diff.py`; docs |
| Unit tests | 933 passed, 7 skipped (no Altium, no design files) |
| Bridge transport | default `launch`; the pump is opt-in (`auto` / `pump`, config `bridge_transport` or env `ALTIUM_MCP_TRANSPORT`) |
| Verified live | wiring diagrams (`add_harness_wiring`, `sync_harness_library`, `check_harness_wiring`, `get_harness_data`), layouts (`edit_harness_layout`, `import_harness_changes`), Draftsman (`get_harness_drawing_data`, `edit_harness_drawing`, `render_harness_drawing`), multi-board (`get_multiboard_data`, `edit_multiboard_schematic`), `open_project`. On 26.12.2 (2026-12-14): status, open documents, sandbox, `open_project`, a wiring write, a layout import, the new layout options, a PCB iterator probe |

Module map (`server/`): `main.py` (upstream tools, bridge, `_tool`, shared helpers),
`altium_install.py` (finding X2.EXE, its version), `bridge_transport.py` (launch / pump / auto),
`harness_tools.py` (wiring + layout tools), `harness_drawing_tools.py` (Draftsman),
`multiboard_tools.py`; readers and checks `harness_parser.py`, `harness_layout.py`,
`harness_flat_layout.py`, `harness_check.py`, `harness_drawing.py`, `draftsman_view.py`,
`drawing_render.py`, `multiboard.py`, `multiboard_edit.py`, `csv_dblib.py`; Pascal
`AltiumScript/harness_wiring.pas`, `harness_layout.pas`, `multiboard_document.pas`,
`Altium_API.pas` (dispatch), `other_utils.pas`; tests with the synthetic project
`tests/harness_fixture.py`.

## Waiting on the user

1. **Restart the MCP server (or the IDE)** so the new code runs. The running server still holds
   the old Altium path in memory and could launch the old 26.7 install while 26.12 runs;
   `config.json` itself already names the 26.12 install.
2. Review the unreviewed decisions D1-D16 in `docs/DECISIONS.md` (D13-D16 new on 2026-12-14).
3. Close the scratch project `MCP_Test_AD26.PrjHar` (and old `MCP_Test_*` / `AmcpPump_<hash>`
   script projects) in Altium's Projects panel.
4. The user-present pump check (Next Steps 6), then decide on `DEFAULT_MODE = auto`.

## Next Steps

1. **Look at the 26.12 view rotation once on screen**: a scratch layout connector with
   `view_rotation` (the desktop was locked on 2026-12-14, so it was verified only from the
   saved file), and how `flat_layout` places a freely turned view (D16).
2. **Hand-assigned bundle routing on a real assignment**: assign a wire to a detour bundle in
   Altium's Assign Objects to Bundle dialog on a scratch layout, save, and compare
   `get_harness_data` routes / lengths with Altium's (D14, tie-breaks untested).
3. **26.12 features not exposed yet** (members in `altium-upgrade.md`): cable / shield / twist
   `KeepAspect` (free width / height) in `add_harness_wiring`; bundle segment views
   (`SetState_ShowSegmentView`, zoom); `DM_HarnessWiringDiagramFlattened` for project-wide
   checks; the texts of 26.12's new harness ERC checks in `get_erc_violations`; warn when an
   `edit_harness_layout` bundle edit moves a label snapped to that bundle (`snapped_to`).
4. **Probe a script path to the bundle assignment and wire `LengthOffset`**:
   `GetWorkspace.DM_GetHarnessCoreAccess.GetHarnessUtils` returns the full object; whether
   DelphiScript reaches its SCH-only `CreateBundleAssignmentModel` is untested (read-only probe
   first, on a scratch project).
5. **Covering on bundles created in the same `edit_harness_layout` call** (seen 2026-12-09): a
   call that created two bundles and put an existing covering on `[old, new1, new2]` with an end
   offset saved it on the old bundle only, offset 0. Probably the covering's `DES:` items resolve
   before the new bundles exist after the reload. Fix: apply coverings after the reload, or refuse.
6. **Pump** (opt-in): (e) with the user present, a hung command through the pump: no Stop while
   Altium is hung; after a Stop, Altium's access-violation report closed by the server and
   commands falling back to launch; then `DEFAULT_MODE = auto`. (b) sandbox through the pump;
   (c) prune old pump builds in `bridge/pump/`; (d) a dialog raised during a command holds the
   bridge until the 120 s watchdog.
7. **Robustness** (from salitronic/eda-agent, most useful first): Stop only a confirmed halt;
   watch for dialogs during a call (fail at once, naming it); pump shutdown on Altium exit
   (`Client.IsQuitting`); per-request exchange files with a protocol version; a
   `maintenance.json` marker during pump restarts.
8. **Live checks still owed**: `component_updates[].show_comment` (D5) on a multi-part
   connector; a parameter-only `edit_harness_layout` followed by ERC (D2); the multi-part
   connector `part` argument on a real multi-part connector.
9. **`sync_harness_library` part change** with `wire_designator_map`: the old part's values stay in
   every column the new row leaves empty. Delete (or report under `stale_parameters`) the database
   parameters the new row has empty.
10. Smaller: `get_harness_data` locations in DXP units while write tools take mils (report mils);
    Draftsman component views (probe `GetLocalComponentPCBLibraryPath`, a `Footprint Path` field)
    to drop stored projections; `DraftsmanServer` instead of file edits; the upstream issue and
    PR split (plan Phase 4); ruff: add no findings (count `main.py` before and after a change).

## Active Watchouts

- **The user commits and pushes.** Before handing over, `git grep` the change for project,
  company and user names and for absolute paths.
- **One Altium operation at a time.** Announce "using Altium now" / "Altium free" around live
  bursts. On `executor_wedged: true` or "Altium did not start the command (not executed)", stop
  and ask the user to clear Altium.
- **Several Altium builds installed**: the server follows the running one (D13);
  `get_server_status` shows `altium_exe`. Files saved by 26.12 (wiring MinorVersion 12, layout
  17) may not open in older builds.
- **26.12-only setters** (`covering_type`, `closure_type`, `view_rotation`) are refused on older
  builds; any new 26.12 member must be guarded the same way (an unknown member pauses the script).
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
- **Never run a Draftsman import on a renamed `.HarDwf` copy in a project without its
  `.BomDoc`** (endless "missing ActiveBOM document" boxes, wedged executor).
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
