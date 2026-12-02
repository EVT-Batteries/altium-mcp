# Handover: altium-mcp harness support

Live snapshot of 2026-11-30 (the text before this rewrite: `git show bc37f12:HANDOVER.md`). Read
this, then `AGENTS.md` and the skill `.agents/skills/altium-mcp-development/SKILL.md` before
touching anything. This file stays project-agnostic like the code (no design, workspace, company
or user names, no machine paths); the designs the tools were developed on are described
generically, and their own state lives in the workspace that uses the server.

| Where | What |
|---|---|
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Key decisions and why; approaches that failed (**don't retry them**) |
| [`references/altium-api-findings.md`](.agents/skills/altium-mcp-development/references/altium-api-findings.md) (dev skill) | Non-obvious Altium behaviour: bridge and DelphiScript rules, multi-part connectors, ObjectIds, `.LdrDoc` records and script API, physical views, wire lengths |
| [`references/wirdoc-format.md`](.agents/skills/altium-mcp-development/references/wirdoc-format.md) (dev skill) | File formats: wiring diagrams, layout drawings, views, connection point pins, Draftsman lengths |
| [`docs/PLAN_BRIDGE_PUMP.md`](docs/PLAN_BRIDGE_PUMP.md) | Next run: upstream sync, resident bridge (pump), PR-ready harness code |
| [`HANDOVER_LOG.md`](HANDOVER_LOG.md) | Session history 1-31 (archive: grep it by session number, tool name or date; never read it whole) |

## Current State

**Goal**: make the `altium-mcp` server (branch `feature/harness-support`, fork of
coffeenmusic/altium-mcp, upstream merged up to v0.8.0 on branch `sync/upstream-2026-12-01`) reliably create, edit, sync and verify
**Altium Designer 26.7.1 harness projects** (`.PrjHar`, `.WirDoc`, `.LdrDoc`, `.HarDwf`) and
multi-board schematics using a **fully local CSV-backed DbLib** (`*-db.csv` + `.DbLib`), and keep
it **generic**.

| Repository | Branch | HEAD | Working tree |
|---|---|---|---|
| `altium-mcp` | `feature/harness-support` | see `git log` | committed by the user; plan for the next run: `docs/PLAN_BRIDGE_PUMP.md` |

Unit tests on 2026-12-01: **508 passed, 7 skipped** on `feature/harness-support`; **797 passed,
7 skipped** after the upstream v0.8.0 merge; **844 passed, 7 skipped** on
`feature/bridge-pump` (`uv run --with pytest python -m pytest server/tests -q`; no Altium, no
design files).

**Upstream sync (Phase 1 of the plan), 2026-12-01**: merge `b912487` on
`sync/upstream-2026-12-01` (worktree; not yet on `feature/harness-support`), done without
Altium. Review, conflict resolutions, behaviour changes and the **live checks still to run**:
[`docs/UPSTREAM_SYNC_2026-12-01.md`](docs/UPSTREAM_SYNC_2026-12-01.md). In short: the CSV DbLib
reader is now `server/csv_dblib.py` (upstream owns `dblib.py`, an Excel reader); every launch
hands the foreground back (`foreground_guard.py`), deliberate raises call
`foreground_guard.altium_wanted()`; `get_screenshot` has upstream's `target=` form beside the
fork's `view_type` + `document_path` / `zoom` form.

**Encapsulation (plan Phase 4), 2026-12-01**: branch `refactor/harness-modules` moves the
harness tools and bridge commands verbatim into modules and units of their own (module map
below); same tool surface (only the tools/list order differs), bundle routines and tests.
Not yet run live.

**Bridge pump (plan Phases 2-3), 2026-12-01**: prototype run live (answers:
`references/altium-api-findings.md` "Resident bridge (pump)"); integrated on branch
`feature/bridge-pump` (on `refactor/harness-modules`), **opt-in, not yet run live**:
`server/bridge_transport.py` (mode `launch` | `pump` | `auto` from config.json
`bridge_transport` or `ALTIUM_MCP_TRANSPORT`, default `launch`; pump build, wake, start,
withdrawal), Pascal in `server/AltiumScript/pump/` (never in `Altium_API.PrjScr`), tool
`bridge_pump`, transport in `get_server_status`, `dev/focus_probe.py ... pump`. Also for the
launch transport: a dialog pre-check refuses every command (and `run_altium_script`) while
Altium shows a dialog, and launches no longer inherit the server's handles. Decisions (agent,
unreviewed): `docs/DECISIONS.md`.

Tools that are done, committed and verified live:

- **Wiring diagrams** (`.WirDoc`): `add_harness_wiring` (wires, splices, no-connects, twists,
  cavity and associated parts, multi-part connectors, wire breaks; `copy_objects` copies placed
  connectors, frames, texts, notes and pictures from another sheet or project; `new_connectors`
  places a DbLib connector by part number, `references/wirdoc-format.md`; `remove_objects`),
  `sync_harness_library`, `check_harness_wiring`,
  `get_harness_data` (`region`, `fields`, `expected_lengths`).
- **Layout drawings** (`.LdrDoc`): `edit_harness_layout` (connectors, physical views, connection
  points, bundles, coverings, labels, texts, notes, pictures, lines, fixed wire lengths,
  `merge_bundles`, `move_objects`, `flat_layout` with clusters and centring, connection point pin
  repair, crash-safe view rendering), `import_harness_changes` (Altium's own Import Changes, on
  layouts and drawings).
- **Draftsman drawings** (`.HarDwf`): `get_harness_drawing_data`, `edit_harness_drawing` (tables,
  component views with stored projections, callouts, texts, `move_item` with `clear`),
  `render_harness_drawing` (publishes through the project's own OutJob, no window raised),
  `get_screenshot` page / area zoom.
- **Multi-board** (`.MbsDoc`): `get_multiboard_data`, `edit_multiboard_schematic`.

Module map (`server/`): `main.py` (upstream's tools, the bridge, `_tool`, shared helpers),
`harness_tools.py` (wiring diagram and layout drawing tools, `import_harness_changes`),
`harness_drawing_tools.py` (Draftsman tools), `multiboard_tools.py` (multi-board tools,
`_multiboard_document`); these three register on main's server when `main.py` imports them.
`harness_parser.py` (`.WirDoc` reader), `harness_layout.py` (`.LdrDoc` reader, spec builder,
checks), `harness_flat_layout.py`,
`harness_check.py`, `harness_drawing.py` / `draftsman_view.py` / `drawing_render.py` (Draftsman),
`multiboard.py` / `multiboard_edit.py`, `csv_dblib.py` (CSV-backed DbLib reader; upstream's
`dblib.py` reads Excel DbLibs for `edit_schematic`), `sandbox.py` / `script_bundle.py` /
`exchange_lock.py` / `win_processes.py` / `altium_install.py` (upstream runner and bridge),
`AltiumScript/harness_wiring.pas` / `harness_layout.pas` / `multiboard_document.pas` (harness
bridge commands), `Altium_API.pas` (dispatch), `other_utils.pas` (document focus); `tests/` with the synthetic project `harness_fixture.py`. Dev
skill scripts: `call_tool.py`, `wirdoc_diff.py`, `r2r_method_at.py`.

How to verify (PowerShell, from the repository root):

```powershell
uv run --with pytest python -m pytest server/tests -q
uvx ruff check --extend-select I server/harness_layout.py server/harness_parser.py server/harness_check.py
# call working-tree tool code directly (the MCP daemon keeps old code until the IDE restarts)
$py = (Get-ChildItem "$env:USERPROFILE\.altium-mcp\venvs\*\Scripts\python.exe" | Select-Object -First 1).FullName
& $py .agents/skills/altium-mcp-development/scripts/call_tool.py get_screenshot '{"view_type": "sch", "document_path": "<path>.LdrDoc"}'
& $py .agents/skills/altium-mcp-development/scripts/call_tool.py edit_harness_layout '@kwargs.json'
```

Live checks: `success: true`, `saved: true`, empty `not_found`; reread with `parse_ldrdoc` /
`get_harness_data`; screenshot; `git status`; close scratch documents in Altium
(`WorkspaceManager:CloseObject`, `PromptToSave=False`).

## Active / Blocked

- **Bug (found 2026-12-01): covering Description is not persisted.** `sync_harness_library` on a
  `.LdrDoc` (coverings only) reports success and counts the parameters, and its description
  says the Description column is written as a Description parameter on coverings, but the
  saved file holds no Description for the covering (every other database parameter is there);
  BOMs and the Manufacturing Data *Coverings* sheet show an empty Description. Same pattern as
  cavity / associated parts, where Altium drops Description parameters on save. Only Altium's
  Tools > Update Parameters From Databases (coverings selected) fills it today. To do: find
  where Altium keeps a covering's description (a record property such as
  `ComponentDescription`, as on associated parts?), write that, read it back from the saved
  file in a test on the synthetic fixture, and correct the tool description.
0. **Bridge pump**: the next work (`docs/PLAN_BRIDGE_PUMP.md`).
   - **Next: [`docs/PLAN_BRIDGE_PUMP.md`](docs/PLAN_BRIDGE_PUMP.md)**: upstream sync and
     encapsulation done, pump integrated (Current State); open: the pump's live checks (Next
     Steps 0), then Phase 4 PRs. Still open: a dialog a command raises *while it runs* holds
     the bridge until the 120 s watchdog (only dialogs open before a command are refused).

Other open work, none of it blocking the tools above:

1. **Multi-part connector `part` argument** (connector / associated part of a multi-part
   connector): live-tested on a single-part connector only. Try it on a real multi-part one.
2. **View options**: should a new physical view copy side / zoom from a template connector?
   Open question for the user (the options are settable only through the GUI; `Replicate` of an
   existing view carries them).
3. **Not supported, no script setter found**: wire `LengthOffset`, user length, manual wire paths
   (`BundlesToGoThroughUniqueIds`). Decompiling how the Properties panel sets `LengthOffset` would
   let a wiring list show cut lengths with termination allowances.
4. **Draftsman component views**: the native component-view lookup fails, so the tool stores
   projections that the agent computes (a CAD session). To isolate: probe
   `GetLocalComponentPCBLibraryPath` on the open harness document with and without the table
   name; test a `Footprint Path` DbLib field. If a library change fixes it, removing the stored
   projections lets Draftsman draw the views itself. A helper taking footprint + side and
   returning the lines would save steps meanwhile.
5. **`DraftsmanServer` script API** could replace some file edits of `edit_harness_drawing` (item
   locations, page templates) while the drawing is open.
6. **`get_harness_data` units**: it reports locations in DXP units (10 mils) while every write
   tool and `get_screenshot(zoom)` take mils. Report mils (or both, labelled).
7. Optional: move the open / import / save of `import_harness_changes` into the bridge (the
   sandbox flow works).
8. Pre-existing ruff findings (from the repository root, `--extend-select I`): `main.py` 221
   after the v0.8.0 merge, most in upstream code; after the encapsulation 215 in `main.py` and
   the other 6 in `harness_tools.py` / `multiboard_tools.py`. Compare counts before and after
   a change.

## Next Steps

0. **Pump live checks** (branch `feature/bridge-pump`, one call at a time, server restarted
   after each config change; PowerShell `$env:ALTIUM_MCP_TRANSPORT = "pump"` before
   `call_tool.py`, or `"bridge_transport"` in the data folder's `config.json`):
   a. default `launch`: `get_server_status` shows `mode: launch`; one command works; with a
      modal Altium dialog open a command is refused naming it, and no second X2.EXE appears;
   b. `bridge_pump(action="start")`: one flash, window hidden, `AmcpPump_<hash>.PrjScr` in the
      Projects panel, foreground given back, `status.pump.running: true`;
   c. mode `pump`: the regression suite (includes document open / close / reload, question
      6); `last_used: pump`; no `fallbacks`; `dev/focus_probe.py <X2> <exchange> <work> pump`
      x20: no `altium_took_foreground`;
   d. question 8: a `pump_crash` request (the prototype client's `crash`), then a command in
      `auto`: watchdog Stop, pump forgotten, restarted (new token); record whether the old
      pump survived the Stop (if so, forgetting the pump on every Stop could be relaxed);
   e. `auto`: edit a comment in a bridge unit -> next command restarts the pump (new hash, old
      one stopped); `bridge_pump(action="stop")` -> commands launch, no restart;
      an open Altium menu delays a command up to 5 s, then it launches;
   f. close Altium with the pump resident: no hang on exit; next command cold-starts by launch.
   Then flip `DEFAULT_MODE` to `AUTO` in `bridge_transport.py` (one line) and update README.
1. Merge order: live checks of [`docs/UPSTREAM_SYNC_2026-12-01.md`](docs/UPSTREAM_SYNC_2026-12-01.md),
   merge `sync/upstream-2026-12-01`, review and merge `refactor/harness-modules`
   (`git diff --color-moved`), then `feature/bridge-pump`; then plan Phase 4 (PRs).
2. Item 1 on a scratch copy of a design with a multi-part connector.
3. Item 6 (small, removes a recurring mistake when building a zoom from read data).
4. Item 4 probe, then decide whether the stored projections can go.
5. Items 3, 5 and 7 when a project needs them; item 2 after the user answers.

## Active Watchouts

- **The user commits; do not commit or push unless asked.** Before handing over, `git grep` the
  change for project, company and user names and for absolute paths.
- **One Altium operation at a time.** Recovery is automatic for the server's own scripts; if a
  result says `executor_wedged: true` or "Altium did not start the command (not executed)", stop
  and ask the user to clear Altium. Announce "using Altium now" / "Altium free" around live test
  bursts (scripts steal tab focus and close Error / Warning / Confirm dialogs while running).
- **Never test a write on a real document**: renamed scratch copies inside a scratch `.PrjHar`,
  diffed, closed in Altium afterwards; never close a project by script on the user's session.
  Close a scratch document in Altium before overwriting it on disk (the file-changed prompt
  blocks the bridge). A `.WirDoc` opened outside its harness project loads as an empty schematic.
- **Never recreate wiring diagram objects**: the layout links to them by UniqueID; edits move
  objects in place. Never copy a `.WirDoc` on disk inside a project (every UniqueID duplicated).
- **Never `Client.OpenDocument` a document that is already open** (it reloads from disk):
  `FindOpenDocument` first.
- **The running MCP server keeps old code until the IDE restarts**: run changed tools through
  `call_tool.py` with the server's venv.
- **Bridge = one merged script file**: routine and global names unique across all units, no call
  cycles, routines at column 0; check a Pascal change with `script_bundle.bundle_text(...)` before
  running it. Register tools with `_tool()` / `_tool(read_only=True)`. `.pas` files are CRLF.
- **Layout bundle and connection point links are reliable only after a reload**: save, close,
  reopen, save, then verify from the file.
- **Physical views**: never remove an image parameter by script (stale main-model cache, .NET
  NullReference dialog); hide it. Keep a new view hidden until rendered and split view creation,
  project reload and library update into separate script runs (one run crashes Altium, and a file
  saved in that state crashes it on opening).
- **Coverings start at the leftmost outer end of their covered chain** (smallest x, on a tie the
  upper one), whatever order the bundles were drawn in; offsets of a new covering need an empty
  update first (the tool does both).
- **Twisted wires are routed together**: when their routes share no bundle Altium routes none of
  them (`unrouted_reason`).
- **`find_dblib` skips `*.template.DbLib`**; pass `dblib_path` when a machine has more than one
  library, or sync writes the wrong library link into every part.
- Write patch and probe scripts with a file-writing tool, not shell heredocs (the shell eats
  backslashes); `< /dev/null` after a heredoc makes Python start a REPL and hang.
