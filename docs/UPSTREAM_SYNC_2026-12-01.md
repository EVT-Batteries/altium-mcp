# Upstream sync 2026-12-01: review

Merge of `upstream/main` (coffeenmusic/altium-mcp v0.8.0, `7754716`) into
`feature/harness-support` (`4c7f4d9`) on branch `sync/upstream-2026-12-01`, merge commit
`b912487`. Merge base `ce74f33` (v0.7.0 merge, 2026-11-07); 123 upstream commits, 99 fork
commits since the base. Phase 1 of `docs/PLAN_BRIDGE_PUMP.md`. Done without Altium: every
statement below about behaviour inside Altium is from the code, not from a live run (see
[Live checks](#live-checks-still-to-run)).

## Verification (no Altium)

| Check | Before (`4c7f4d9`) | After |
|---|---|---|
| `uv run --with pytest python -m pytest server/tests -q` | 508 passed, 7 skipped | 797 passed, 7 skipped |
| Upstream CI command (`python -m unittest tests.test_... ` from `server/`, 38 modules) | - | 534 tests OK |
| Bundle check (`script_bundle.bundle_text(...)`, from `server/`) | ok | ok (no duplicate routine / global names, no call cycles) |
| Dispatch `case` labels in `Altium_API.pas` | fork 61, upstream 67 | 74 = union, no duplicate |
| Registered MCP tools | - | 103, no duplicate name; manifest and README list all (`test_tool_docs`) |
| `.pas` files | CRLF in the working tree, LF in the index | unchanged (9 files `i/lf w/crlf`) |
| `uvx ruff check --extend-select I server/main.py` (repository root) | 165 | 221 (upstream's `main.py` alone: 234); no new finding in hand-merged code |
| ruff on the other changed Python files | 0-1 each | same; new files clean |

How the merged `main.py` was checked: every top-level definition was compared three ways
(base, fork, upstream): a name changed on one side only must hold that side's text in the
merge, a name changed on both sides was merged by hand and diffed against both. Pascal
units the same way, routine by routine. Scripts used for that are not part of the
repository.

## What upstream changed, by area the fork depends on

### Bridge and sandbox (launch, dialogs, recovery, locks)

- **`foreground_guard.py`** (new): every `X2.EXE` launch (bridge run, `-REditScript:Stop`,
  sandbox run) starts a short-lived watcher that hands the foreground back to the window
  that had it when Altium takes it. It stops when the user moves to another program, after
  3 give-backs, 1 s after the last one, after 30 s, or when `foreground_guard.altium_wanted()`
  is called (a deliberate raise). `AltiumBridge.run_altium_script` skips it while
  `_leave_altium_in_front` is set.
- **`execute_command(..., watcher=, leave_altium_in_front=)`**: a watcher runs beside a
  command once the script has picked the request up and can abort it (script stopped,
  `STOP_SETTLE` wait, locks released after); used by upstream's OutJob tools.
- **`_is_mutating(command, params)`** replaces `command in MUTATING_COMMANDS` (operation-level
  entries such as `geometry.drag`); the fork's harness entries in `MUTATING_COMMANDS` still
  count.
- **`JSONEscapeString`** (`json_utils.pas`) walks the string and writes every non-ASCII or
  control character as `\uXXXX`: responses are pure ASCII whatever code page Altium saves
  with.
- **Sandbox** (`sandbox.py`, `Sandbox.pas`): scripts may declare functions and procedures;
  new pre-run checks (`check_declarations` with reserved words, `check_routines`,
  precedence lint); number helpers (`FmtNum`, `ParseNum`, `FmtMM`, `ParseMM`); per-run
  snapshots of the `.SchDoc` / `.PcbDoc` / `.SchLib` / `.PcbLib` / `.OutJob` / `.PrjPcb`
  files a script names and `rollback_altium_script`; dialog records; the launch guard
  (`on_launch`).

### Shared Pascal helpers

- `other_utils.pas`: `focus_document`, `list_open_documents`, `reload_document`, ECO source
  and target readers, OutJob release / reopen / add-to-project; `EnsureDocumentFocused`
  skip-list gains those commands.
- `schematic_utils.pas`: schematic pins, ports, sheet symbols and entries, wire vertices,
  DbLib part placement, symbol designator records. No routine the fork changed was changed
  upstream.
- `pcb_utils.pas`: query engine, geometry, route_path, DRC on objects, render, stackup.
  No overlap with the fork.

### `main.py` registration and shared helpers

- `_tool()` / `_tool(read_only=True)` unchanged. New `_bridge_json(..., watcher=)`,
  `_guard_foreground`, `_return_foreground`, `_window_surface_rect`, `_window_frame`,
  `_save_debug_screenshot`, window-walk helpers for dialogs and panels.
- `get_screenshot` split into a `target=` form (`_target_screenshot`) and the old
  `view_type` form (`_view_type_screenshot`): main frame found by process, capture cut to
  the drawn frame, refused when another program's window or an Altium dialog covers it,
  every capture saved (`saved_path`).
- New tools: `list_open_documents`, `reload_document`, `query_objects`, `which_rule`,
  `objects_in_area`, `clearance`, `drag_copper`, `route_path`, `check_objects_drc`,
  `render_pcb`, `render_sheet`, `preview_eco`, `compare_netlist`, `create_outjob`,
  `edit_outjob`, `check_hierarchy`, `get_schematic_pins`, `rollback_altium_script`,
  `get_altium_windows`, `dismiss_dialog`.

### `dblib.py`

Upstream added its own `server/dblib.py`: reads an Excel-backed `.DbLib` so `edit_schematic`
can place a part by its key (`place_operation`). The fork's `dblib.py` (added earlier on the
fork) reads CSV-backed libraries for the harness and multi-board tools.

### Packaging

`manifest.json` version 0.8.0 and the new tools; `README.md`; CI (`.github/workflows/tests.yml`)
runs a fixed list of upstream test modules on Windows; `test_tool_docs` requires every
registered tool in the manifest and the README.

## Conflicts and resolutions

| File | Conflict | Resolution | Trade-off |
|---|---|---|---|
| `server/dblib.py` | add/add, two unrelated modules | Upstream's file kept as `dblib.py`, byte for byte; the fork's CSV reader moved to `server/csv_dblib.py`; `main.py`, `multiboard.py`, `tests/test_dblib_find.py`, `tests/test_multiboard.py` and the docs import / name the new module. | Future upstream changes to `dblib.py` merge without conflict. Not merged into one module: upstream's `read_dblib` does not return the CSV connection string (`Dbq=`) the CSV reader needs, so reusing it would mean a second parse or an upstream change. A later PR could teach upstream's `place_operation` CSV tables through `csv_dblib`. |
| `server/main.py` bridge | upstream's `execute_command` locking vs the fork's `exclusive()` | `exclusive(leave_altium_in_front=False)` stays the single hold; it sets the flag for every run while held and resets it. `execute_command` keeps upstream's signature (`watcher`, `leave_altium_in_front`) and goes through `exclusive()`. `stop_script_debugger` and `run_altium_script` start upstream's guard. | A multi-run harness tool can hold Altium in front for all its runs with one flag; none does today. |
| `server/main.py` `get_screenshot` | fork extended the old function (document_path, sheet zoom, Draftsman `dwf` view, multi-board `mbs` view, raise without activation); upstream split it into `target=` and `view_type` forms | Upstream's `get_screenshot` signature plus `document_path` and `zoom`; those two belong to the `view_type` form (refused with `target`), and without `view_type` the view type follows the file extension (`_view_type_for_document`). `_view_type_screenshot` = upstream's capture plus the fork's additions; the Draftsman crop is converted from screen pixels through upstream's surface / frame crop. | Upstream ran the focusing command with `leave_altium_in_front=True` and then activated Altium for the capture. The merge keeps the fork's raise-without-activation instead: the focusing command runs with the guard (Altium's foreground is handed back), the capture raises Altium above the other windows without activating it, and afterwards Altium is lowered behind the user's window or, if it took the foreground anyway, the foreground is handed back. A minimized Altium is still restored and activated. |
| `server/main.py` Draftsman wheel turns | new interaction with the guard | `altium_wanted()` before each raise (so a guard still watching the last `take_view_screenshot` launch does not put the user's window over the view mid-wheel); `_return_foreground` before lowering Altium again. | Between `altium_wanted()` and the end of the wheel turn a late activation of Altium is not undone by the guard but by the explicit give-back in `finally`. |
| `server/main.py` `_run_dpi_aware` | both sides added the same helper | One copy (upstream's text). | none |
| `server/main.py` `set_pcb_layer_visibility` | upstream's layer-name resolution vs the fork's harness-project error | Upstream's body; the fork's `_pcb_only_tool_error` on both error paths. | none |
| `server/main.py` `edit_schematic` | the fork had only moved it (harness code inserted before it) | Upstream's version with `_schematic_pins` / `get_schematic_pins` before it. | none |
| `server/main.py` run_altium_script docstring and lint | both edited | Upstream's checks and text plus the fork's note that a `.WirDoc` / `.LdrDoc` opens as a harness document. | none |
| `server/main.py` imports | the fork had sorted the import block | Upstream's modules added to the fork's blocks (`shutil`, `Awaitable`, `Callable`, `List`, `foreground_guard`, `screenshot_target`, `window_capture`). | none |
| `other_utils.pas` | both appended routines at the end of the unit | Both kept (`GetActiveDocument` then the ECO readers). | none |
| `README.md` | project tools, `get_screenshot` | Upstream's texts plus the fork's harness sentences; `get_screenshot` documents both forms. | none |
| `tests/test_tool_docs.py` (upstream) | reads `annotations.readOnlyHint`; the fork runs mcp 2.x (`read_only_hint`) | Reads either name. | none |
| `manifest.json` / `README.md` | upstream's test requires every tool listed; `render_harness_drawing` was missing | Added. | none |

Auto-merged and reviewed: `Altium_API.pas` (`ExecuteCommand` = fork's own-focus screenshot
path + every dispatch entry of both sides), `schematic_utils.pas`, `Sandbox.pas` (the fork's
harness-aware `OpenSchDoc` kept), `manifest.json`, `sandbox.py`, `sch_edit.py`,
`routing.py`.

## Behaviour changes the harness tools rely on

- **Foreground**: every bridge and sandbox launch now hands the foreground back. Harness
  tools never wanted Altium in front, except the screenshot and the Draftsman navigation,
  which call `altium_wanted()` first. `edit_harness_layout` physical-view rendering and
  `import_harness_changes` now run with the guard: if a view only renders while Altium is
  on screen, this is where it would show (live check 3).
- **`get_screenshot` default**: no `target`, no `view_type` captures the current window
  without switching (upstream). The fork's default was `view_type="pcb"`. Callers that pass
  `view_type` or `document_path` are unaffected.
- **`run_altium_script`**: new pre-run checks (reserved words as names, routine syntax,
  precedence). The `import_harness_changes` open / import / save scripts pass them
  (`tests/test_harness_import.py::TestImportScriptsPassTheSandboxChecks`); they name no
  snapshotted document kind, so nothing is copied aside for them.
- **Responses** are pure ASCII JSON; `json.loads` gives the same strings.
- **Upstream `focus_document` / `get_screenshot(target="document:<file>")`** on a harness
  document (`.WirDoc`, `.LdrDoc`, `.HarDwf`, `.MbsDoc`) is untested: upstream wrote it for
  schematics and boards.

## Risks

1. Screenshot foreground handling is new code in both directions (guard during the focusing
   command, raise without activation, give-back after): only unit-tested for routing.
2. Draftsman crop conversion now goes through upstream's surface / frame crop; on a display
   whose scale differs from the system scale the factors are not 1 (formula from
   `window_capture.visible_crop`), untested live.
3. The covering refusal (another program's always-on-top window over Altium) now applies to
   the fork's harness captures too: a capture that used to succeed with a small overlay is
   refused with an error naming the program.
4. `JSONEscapeString` builds its result one character at a time: slower on very long
   strings; the fork escapes field values only, no whole files.
5. CI (`tests.yml`) lists upstream's test modules only; the fork's harness tests run with
   pytest. Adding them there would make every future upstream change to that one-line list
   conflict.

## Live checks still to run

One call at a time, on a scratch harness project (plan Phase 1 step 3), the IDE restarted on
this branch's code first. Highest priority first:

1. `get_server_status`, then `run_altium_script` with a trivial script: launch, guard,
   sandbox pre-checks; Altium must not keep the foreground.
2. `get_screenshot(view_type="sch", document_path=<scratch .WirDoc>)` and with
   `zoom=[x1, y1, x2, y2]`: the sheet captured, not blank, not covered; the user's window
   keeps the keyboard; `saved_path` present; Altium back behind afterwards.
3. `edit_harness_layout` no-op and one physical-view render on the scratch `.LdrDoc`, then
   `import_harness_changes`: views render with the guard handing the foreground back;
   `success`, `saved: true`.
4. `get_screenshot(view_type="dwf", document_path=<.HarDwf>, zoom={"page": 1, "area": [...]})`:
   wheel turns land on the view (no "covered"), crop matches the area, foreground returned.
5. `add_harness_wiring` (one wire and reroute back; one `new_connectors` part),
   `check_harness_wiring`, `get_harness_data`, `wirdoc_diff.py` on the scratch sheet:
   non-ASCII parameter text (e.g. a degree sign) comes back intact through `\uXXXX`.
6. `get_screenshot(view_type="mbs", document_path=<.MbsDoc>)`.
7. Upstream's `get_screenshot(target="document:<scratch .WirDoc>")` and
   `list_open_documents` with harness documents open: record what they do with harness
   kinds.
8. `sync_harness_library` on a scratch `.WirDoc` (DbLib found through `csv_dblib`).

Close the scratch documents afterwards; never close a project by script.
