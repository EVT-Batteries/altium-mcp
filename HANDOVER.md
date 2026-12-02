# Handover: altium-mcp harness support

Live snapshot of 2026-12-01, after the unattended upstream-sync / pump run (the text before
this rewrite: `git show 9d25349:HANDOVER.md`). Read this, then `AGENTS.md` and the skill
`.agents/skills/altium-mcp-development/SKILL.md` before touching anything. This file stays
project-agnostic like the code (no design, workspace, company or user names, no machine
paths); the designs the tools were developed on are described generically, and their own
state lives in the workspace that uses the server.

| Where | What |
|---|---|
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Key decisions and why (several **unreviewed**, taken in the night run); approaches that failed (**don't retry them**) |
| [`docs/REVIEW_2026-12-01.md`](docs/REVIEW_2026-12-01.md) | The night run for the user: what was done per phase, regression evidence, decisions to review, incidents, what needs the user |
| [`docs/UPSTREAM_SYNC_2026-12-01.md`](docs/UPSTREAM_SYNC_2026-12-01.md) | Upstream v0.8.0 merge: conflicts, resolutions, behaviour changes |
| [`docs/PLAN_BRIDGE_PUMP.md`](docs/PLAN_BRIDGE_PUMP.md) | The plan (phases 0-5); Phase 4 PRs still open |
| [`references/altium-api-findings.md`](.agents/skills/altium-mcp-development/references/altium-api-findings.md) (dev skill) | Non-obvious Altium behaviour: bridge and DelphiScript rules, the pump's live answers, multi-part connectors, ObjectIds, `.LdrDoc` records and script API, physical views, wire lengths |
| [`references/wirdoc-format.md`](.agents/skills/altium-mcp-development/references/wirdoc-format.md) (dev skill) | File formats: wiring diagrams, layout drawings, views, connection point pins, Draftsman lengths |
| [`HANDOVER_LOG.md`](HANDOVER_LOG.md) | Session history 1-31 (archive: grep it by session number, tool name or date; never read it whole) |

## Current State

**Goal**: make the `altium-mcp` server (fork of coffeenmusic/altium-mcp, upstream merged up to
v0.8.0) reliably create, edit, sync and verify **Altium Designer 26.7.1 harness projects**
(`.PrjHar`, `.WirDoc`, `.LdrDoc`, `.HarDwf`) and multi-board schematics using a **fully local
CSV-backed DbLib** (`*-db.csv` + `.DbLib`), and keep it **generic**.

Branch `feature/harness-support` now holds all of the night run (fast-forwarded to the pump
branch's last commit); nothing is pushed: the user reviews and pushes. The stack, each branch
on the previous one:

| Branch | Commits | What |
|---|---|---|
| `feature/harness-support` (before) | `4c7f4d9` | state before the run |
| `sync/upstream-2026-12-01` | `b912487` merge of upstream `ce74f33..7754716` (v0.8.0), `6312627` review doc | Phase 1: [`docs/UPSTREAM_SYNC_2026-12-01.md`](docs/UPSTREAM_SYNC_2026-12-01.md) |
| `refactor/harness-modules` | `cca727a`, `899858d`, `ec7733b` | Phase 4 encapsulation: tools to `harness_tools.py`, `harness_drawing_tools.py`, `multiboard_tools.py`; Pascal to `harness_wiring.pas`, `harness_layout.pas`, `multiboard_document.pas` |
| `feature/bridge-pump` | `f088229`, `58ed251`, `6896ed2`, `da3e2bd`, `fbc6ad8` (stop marker), `b1e28db` (harness focus guard), `9d25349`, `b90e805` (hung-command recovery; default back to `launch`) | Phases 2-3: the resident bridge |

Unit tests: **848 passed, 7 skipped** (pytest, no Altium, no design files); upstream's CI form
(`python -m unittest` of its module list, from `server/`) passes.

**Bridge transport**: default `launch` (as before); the resident bridge ("pump") is opt-in:
`auto` (pump when its ready file, window, token and hash match; else start it; else launch) or
`pump` (never launches) via config.json `bridge_transport` or env `ALTIUM_MCP_TRANSPORT`. Live:
the full regression suite passed through the pump with no launch, a third faster; 0 of 45 wakes
took the foreground vs 6 of 6 launches; plan Q8 answered (`EditScript:Stop` ends the pump,
`auto` restarts it). Not the default because a command that **hung** inside the pump, once
stopped, raised an access violation in `ScriptingSystem.DLL` and blocked new pump starts for
the rest of that Altium session (the server now closes both boxes and falls back to launch;
closing the access-violation report is not verified live). Its script project `AmcpPump_<hash>.PrjScr` (one per bridge code hash)
stays in Altium's Projects panel until the user closes it. Tool `bridge_pump`;
`get_server_status` reports the transport.

**Fixed in the night run**: harness read tools no longer answer from (or open) a board of
another open project while a harness project is focused (`HarnessProjectFocused` guard in
`EnsureDocumentFocused`); `bridge_pump(action="stop")` holds for every server process (marker
`pump_stopped.txt`) until a start; dialog pre-check and handle-free launches (watchouts). The 9
PCB tools that timed out on the pre-merge code pass on the merged code, by pump and by launch.

Tools done and verified live (details in the README and tool descriptions): **wiring
diagrams** `add_harness_wiring`, `sync_harness_library`, `check_harness_wiring`,
`get_harness_data`; **layout drawings** `edit_harness_layout`, `import_harness_changes`;
**Draftsman** `get_harness_drawing_data`, `edit_harness_drawing`, `render_harness_drawing`,
`get_screenshot` page / area zoom; **multi-board** `get_multiboard_data`,
`edit_multiboard_schematic`.

Module map (`server/`): `main.py` (upstream's tools, the bridge, `_tool`, shared helpers);
`bridge_transport.py` (launch / pump / auto; pump Pascal in `AltiumScript/pump/`);
`harness_tools.py` (wiring and layout tools, import), `harness_drawing_tools.py` (Draftsman),
`multiboard_tools.py` (these three register on main's server when `main.py` imports them);
readers and checks `harness_parser.py`, `harness_layout.py`, `harness_flat_layout.py`,
`harness_check.py`, `harness_drawing.py` / `draftsman_view.py` / `drawing_render.py`,
`multiboard.py` / `multiboard_edit.py`, `csv_dblib.py` (CSV DbLib; upstream's `dblib.py` reads
Excel DbLibs); upstream runner `sandbox.py`, `script_bundle.py`, `exchange_lock.py`,
`foreground_guard.py`, ...; Pascal `AltiumScript/harness_wiring.pas` / `harness_layout.pas` /
`multiboard_document.pas`, `Altium_API.pas` (dispatch), `other_utils.pas` (document focus);
`tests/` with the synthetic project `harness_fixture.py`. Dev skill scripts `call_tool.py`,
`wirdoc_diff.py`, `r2r_method_at.py`; `dev/focus_probe.py` (foreground / latency).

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
`get_harness_data`; screenshot; `git status`; save, then close scratch documents in Altium
(`WorkspaceManager:CloseObject`).

## Active / Blocked

- **Unreviewed decisions** of the night run (listed in `docs/REVIEW_2026-12-01.md`, recorded in
  `docs/DECISIONS.md`): the user reviews them before pushing.
- **Bug: covering Description is not persisted.** `sync_harness_library` on a `.LdrDoc`
  (coverings) reports success and its description says Description is written on coverings,
  but the saved file holds none (every other database parameter is there); BOMs and the
  Manufacturing Data *Coverings* sheet show it empty. Same pattern as cavity / associated parts
  (Altium drops Description parameters on save). Only Tools > Update Parameters From Databases
  fills it today. To do: find where Altium keeps a covering's description (a record property
  such as `ComponentDescription`?), write that, test it on the synthetic fixture from the saved
  file, correct the tool description.
- **A. Pump, open** (opt-in until then): (e) with the user present, opt in (`auto`) and verify
  that a hung command through the pump ends with Altium's access-violation report closed by
  the server and commands falling back to launch; then set `DEFAULT_MODE` to `auto`.
  (a) user-present checks: Altium's script editor and an interactive click
  placement while the pump is resident; closing Altium with the pump resident (no hang on exit;
  next command cold-starts). (b) `run_altium_script` still launches its sandbox file; it could
  go through the pump (a nested `RunScriptFile` from the handler worked; a sandbox script that
  pauses inside the handler was not tested). (c) Old pump builds in the exchange folder's
  `bridge/pump/` accumulate (one per bridge code hash). (d) A dialog a command raises *while it
  runs* holds the bridge until the 120 s watchdog (only dialogs open before are refused).
- **B. Library tools (pre-existing, seen in the regression)**: `library_name` loses the drive
  letter. A library opened by `create_symbols_batch` is held by Altium under a `C:/...`-style
  path; `Client.GetDocumentByPath` with backslashes does not find it, so it is not closed.
- **C. `CloseObject` with `PromptToSave=False`** still raised "Unsaved Changes" for an edited
  scratch `.SchLib` / `.SchDoc`: save a scratch document before closing it.
- **D. Plan Phase 4, not done**: the upstream issue / PR split. Open an issue with the
  maintainer describing the pump and the harness support first, agree on the split, then PRs
  (pump transport first). README sections per tool family are done.

Other open work, none of it blocking the tools above:

1. **Multi-part connector `part` argument**: live-tested on a single-part connector only; try
   a real multi-part one.
2. **View options**: should a new physical view copy side / zoom from a template connector?
   Open question for the user (settable only through the GUI; `Replicate` carries them).
3. **No script setter found**: wire `LengthOffset`, user length, manual wire paths
   (`BundlesToGoThroughUniqueIds`). Decompiling how the Properties panel sets `LengthOffset`
   would let a wiring list show cut lengths with termination allowances.
4. **Draftsman component views**: the native lookup fails, so the tool stores projections the
   agent computes. Probe `GetLocalComponentPCBLibraryPath` on the open harness document with
   and without the table name; test a `Footprint Path` DbLib field. If that fixes it, drop the
   stored projections; meanwhile a footprint + side -> lines helper would save steps.
5. **`DraftsmanServer` script API** could replace some file edits of `edit_harness_drawing`
   (item locations, page templates) while the drawing is open.
6. **`get_harness_data` units**: locations in DXP units (10 mils) while every write tool and
   `get_screenshot(zoom)` take mils. Report mils (or both, labelled).
7. Optional: move the open / import / save of `import_harness_changes` into the bridge.
8. Ruff (`--extend-select I`, from the repository root): the merge brought upstream's `main.py`
   findings, so older counts no longer apply (last: 215 in `main.py` after the encapsulation,
   most upstream; 6 in `harness_tools.py` / `multiboard_tools.py`). Count before and after a
   change and add none.

## Next Steps

0. **User**: review `docs/REVIEW_2026-12-01.md` and the unreviewed decisions in
   `docs/DECISIONS.md`; restart the IDE so the MCP server loads the new code; close
   `AmcpPump_<hash>.PrjScr` and the scratch projects in Altium's Projects panel; the
   user-present checks (A a, A e); push when satisfied.
1. D: the upstream issue, then the PR split.
2. A b (sandbox through the pump) and A c (prune old pump builds), if wanted; then B, C, A d.
3. Item 1 on a scratch copy of a design with a multi-part connector; item 6 (small).
4. Item 4 probe, then decide whether the stored projections can go.
5. Items 3, 5 and 7 when a project needs them; item 2 after the user answers.

## Active Watchouts

- **The user commits and pushes; do not commit or push unless asked.** Before handing over,
  `git grep` the change for project, company and user names and for absolute paths.
- **One Altium operation at a time.** Recovery is automatic for the server's own scripts; if a
  result says `executor_wedged: true` or "Altium did not start the command (not executed)", stop
  and ask the user to clear Altium. Announce "using Altium now" / "Altium free" around live test
  bursts (scripts steal tab focus and close Error / Warning / Confirm dialogs while running).
- **Keep watchdog stops rare**: 6 in a row on a large board (pre-merge code) crashed Altium
  (.NET AccessViolation in RCW cleanup) and closed the open project group. A test driver stops
  a tool family after its first timeout.
- **A launch while Altium shows a modal dialog starts a second Altium instance** ("another
  instance ... busy"); both transports refuse with the dialog named: answer it (or ask the
  user), never relaunch past it.
- **Launched X2.EXE inherits handles**: the server launches with `DEVNULL`, no inheritance; a
  test driver must give its child processes files, not pipes (an inherited pipe hung a runner
  for hours).
- **Never test a write on a real document**: renamed scratch copies inside a scratch `.PrjHar`,
  diffed, closed in Altium afterwards; never close a project by script on the user's session.
  Close a scratch document in Altium before overwriting it on disk (the file-changed prompt
  blocks the bridge). A `.WirDoc` opened outside its harness project loads as an empty schematic.
- **Never recreate wiring diagram objects**: the layout links to them by UniqueID; edits move
  objects in place. Never copy a `.WirDoc` on disk inside a project (every UniqueID duplicated).
- **Never `Client.OpenDocument` a document that is already open** (it reloads from disk):
  `FindOpenDocument` first.
- **The running MCP server keeps old code until the IDE restarts**: run changed tools through
  `call_tool.py` with the server's venv. A bridge code change gives a new pump hash: `auto`
  restarts the pump (one brief window flash, one more `AmcpPump_<hash>.PrjScr` in the panel).
- **Bridge = one merged script file**: routine and global names unique across all units, no call
  cycles, routines at column 0; check a Pascal change with `script_bundle.bundle_text(...)` before
  running it. Pump units (`AltiumScript/pump/`, names `Amcp*`) never go into `Altium_API.PrjScr`.
  Register tools with `_tool()` / `_tool(read_only=True)`. `.pas` files are CRLF.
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
