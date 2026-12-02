# Handover: altium-mcp harness support

Live snapshot of 2026-12-02 (the pump opted in and retested with the user present), after the
unattended upstream-sync / pump run of 2026-12-01 (the text before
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

Branch `feature/harness-support` holds the night run of 2026-12-01 (upstream v0.8.0 merge
`b912487`, encapsulation `cca727a`..`ec7733b`, pump `f088229`..`b90e805`; per-branch table in
`docs/REVIEW_2026-12-01.md`), pushed by the user on 2026-12-02.

Unit tests: **855 passed, 7 skipped** (pytest, no Altium, no design files); upstream's CI form
(`python -m unittest` of its module list, from `server/`) passes.

**Bridge transport**: default `launch` (as before); the resident bridge ("pump") is opt-in:
`auto` (pump when its ready file, window, token and hash match; else start it; else launch) or
`pump` (never launches) via config.json `bridge_transport` or env `ALTIUM_MCP_TRANSPORT` (an env
variable named like the config key is ignored, logged and listed by `get_server_status`). Live:
the full regression suite passed through the pump with no launch, a third faster; 0 of 45 wakes
took the foreground vs 6 of 6 launches; plan Q8 answered (`EditScript:Stop` ends the pump,
`auto` restarts it). Not the default because a command that **hung** inside the pump, once
stopped, raised an access violation in `ScriptingSystem.DLL` and blocked new pump starts for
the rest of that Altium session (the server now closes both boxes and falls back to launch;
closing the access-violation report is not verified live). Its script project `AmcpPump_<hash>.PrjScr` (one per bridge code hash)
stays in Altium's Projects panel until the user closes it. Tool `bridge_pump`;
`get_server_status` reports the transport.

**2026-12-02**: the user opted in to `auto` (env `ALTIUM_MCP_TRANSPORT`); retested live, all
passed with 0 fallbacks except `view_type` screenshots, which a background Altium could not
be raised for (fixed: topmost / not-topmost raise; verified through the MCP after a reboot,
where `auto` also replaced the pump that died with Altium: cold start 13.7 s). Not covered:
PCB tools, the hung-command path. Details: `HANDOVER_LOG.md` (2026-12-02).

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

How to verify: unit tests, `call_tool.py` with the server's venv (working-tree code; the MCP
daemon keeps old code until the IDE restarts), scratch copies and `wirdoc_diff.py`: dev skill
§2-4 and its checklist.

## Active / Blocked

- **Unreviewed decisions** of the night run (listed in `docs/REVIEW_2026-12-01.md`, recorded in
  `docs/DECISIONS.md`): the user reviews them before pushing. Added 2026-12-02 (unreviewed):
  no watchdog Stop while Altium is hung.
- **Bug: covering Description is not persisted.** `sync_harness_library` on a `.LdrDoc`
  (coverings) reports success and its description says Description is written on coverings,
  but the saved file holds none (every other database parameter is there); BOMs and the
  Manufacturing Data *Coverings* sheet show it empty. Same pattern as cavity / associated parts
  (Altium drops Description parameters on save). Only Tools > Update Parameters From Databases
  fills it today. To do: find where Altium keeps a covering's description (a record property
  such as `ComponentDescription`?), write that, test it on the synthetic fixture from the saved
  file, correct the tool description.
- **A. Pump, open** (opt-in until then; the user runs `auto` since 2026-12-02): (e) verify,
  with the user present, a hung command through the pump: no Stop while Altium is hung, and
  after a Stop Altium's access-violation report closed by the server and commands falling
  back to launch; then set `DEFAULT_MODE` to `auto`.
  (a) done 2026-12-02 with the user (log). (b) `run_altium_script` still launches its sandbox file; it could
  go through the pump (a nested `RunScriptFile` from the handler worked; a sandbox script that
  pauses inside the handler was not tested). (c) Old pump builds in the exchange folder's
  `bridge/pump/` accumulate (one per bridge code hash). (d) A dialog a command raises *while it
  runs* holds the bridge until the 120 s watchdog (only dialogs open before are refused).
- **F. Physical-view pictures stored empty (detection done 2026-12-02, repair open).** Altium
  sometimes stores a view picture that shows only the pink 3D-body outline box (no model):
  seen after script-driven re-renders (`import_harness_changes`, the `RENDER` step's library
  update) on several layouts, while the same part renders fine on other connectors. Detection
  (uncommitted): `harness_layout.image_stats` (fill of the drawn pixels' box under
  `OUTLINE_ONLY_FILL` = 0.10; real empties 0.010-0.017, good pictures 0.31+), `image.empty` and
  `empty_physical_views` in `parse_ldrdoc` / `get_harness_data`; `edit_harness_layout` and
  `import_harness_changes` report `empty_physical_views` and fail on
  `newly_empty_physical_views`, with a GUI hint. **To do: a forced re-render** (option of
  `edit_harness_layout`, e.g. `connectors: [{..., "view": "rerender"}]` or `rerender: [...]`):
  1. Live test first, on a scratch harness project copy holding an empty view: does the
     `RENDER` library update (`RefreshFromLibrary` -> `UpdateModels`) give a good picture with
     Altium raised (`altium_wanted()`), and an empty one with Altium in the background? That
     tells whether raising Altium is the fix.
  2. Verify from the saved file: a new picture `FileName`, `image.empty` false, the view's
     `ViewSide` / `Rotation` / `Zoom` unchanged; report connectors still empty by name.
  3. Optional: re-render all physical views of a layout in one call (render shading varies
     between sessions: the same part's mean grey 215 vs 169), and flag same-part connectors
     whose shading differs.
  What the GUI does (observed): toggling symbol / physical does not re-render (same as the
  tool's `view`); Properties panel delete Physical View + add again does (new view, new
  picture already turned with the connector: no `Orientation`, no turned copy), but the new
  view starts at Side = Top. Deleting a view by script stays forbidden (watchout below).
- **B. Library tools (pre-existing, seen in the regression)**: `library_name` loses the drive
  letter. A library opened by `create_symbols_batch` is held by Altium under a `C:/...`-style
  path; `Client.GetDocumentByPath` with backslashes does not find it, so it is not closed.
- **C. `CloseObject` with `PromptToSave=False`** still raised "Unsaved Changes" for an edited
  scratch `.SchLib` / `.SchDoc`: save a scratch document before closing it.
- **D. Plan Phase 4, not done**: the upstream issue / PR split. Open an issue with the
  maintainer describing the pump and the harness support first, agree on the split, then PRs
  (pump transport first). README sections per tool family are done.
- **E. Robustness ideas from eda-agent** (salitronic/eda-agent, reviewed 2026-12-02 at
  `2c416fd`; its resident form inspired the pump). Already alike here: progress-extended
  deadlines, request withdrawal, dialog refusal before a launch, handle-free launches, no
  `TTimer` in the pump, a re-entrancy flag; adopted 2026-12-02: no Stop while Altium is hung.
  To do, most useful first:
  1. **Stop only a confirmed halt.** When Altium answers but the command does not, send
     `EditScript:Stop` only on evidence that the script is paused (a script-error box, the
     debugger in front, or an unanswered ping), else report and leave it. They never stop a
     slow handler. Closes the gap the hung check leaves (a command that pumps messages).
  2. **Watch for dialogs during a call** (A d): look at Altium's windows every 0.5 s from 1 s
     in; a dialog seen on two looks in a row fails the call at once, naming it, instead of
     holding the bridge until the watchdog. Answer only script-error boxes (OK, after a
     `snapshot_dialog` picture); report the rest.
  3. **Pump and Altium exit** (A a): check `Client.IsQuitting` in the pump's handler / close
     event and shut down without `ProcessMessages` (theirs raised an access violation in the
     scripting engine when it did).
  4. **Per-request exchange files** (`request_<id>.json` written as `.tmp` then renamed,
     `response_<id>.json`), plus a protocol version in every reply and a sweep of replies
     older than 60 s: removes the shared-file races between server processes for good.
  5. **A `maintenance.json` marker** while a pump restart or recovery runs, so other server
     processes wait for it instead of launching into it.
  6. Small: never open a zero-byte response (they saw an `EFCreateError` modal from it);
     write the last fault to a `last_fault.json` beside the log for post-mortems.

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
7b. Seen in use 2026-12-02 (to check): `get_server_status` keeps the pump `counters` at
   `sent: 0` and `last_used: null` right after a bridge command (`list_open_documents`)
   answered with transport `auto` and the pump running: either the counters live in another
   object than the one the transport updates, or the command took another path; read the
   server log for the call's transport. And `check_harness_wiring` has no way to leave the
   `crossings` list out (a 40-wire sheet with forced crossings answers ~200 entries on every
   check): add `include_crossings` (default true) or return counts only when asked.
8. Ruff (`--extend-select I`, from the repository root): the merge brought upstream's `main.py`
   findings, so older counts no longer apply (last: 215 in `main.py` after the encapsulation,
   most upstream; 6 in `harness_tools.py` / `multiboard_tools.py`). Count before and after a
   change and add none.

## Next Steps

0. **User**: review the unreviewed decisions in `docs/DECISIONS.md`; the user-present check
   A e, then decide on `DEFAULT_MODE = auto`; close `MCP_Test_Pump.PrjHar` (scratch)
   and old `AmcpPump_<hash>.PrjScr` projects in Altium's Projects panel.
1. E 1-3 (halt-only Stop, in-call dialog watch, pump exit), each tested on a scratch copy.
1b. **F (overnight run)**: the forced re-render, live test 1 first on a scratch copy, then the
   option, unit tests, README / tool text; check every layout of the scratch project with
   `get_harness_data` (`empty_physical_views`) afterwards.
2. D: the upstream issue, then the PR split.
3. A b (sandbox through the pump) and A c (prune old pump builds), if wanted; then B, C, E 4-6.
4. Item 1 on a scratch copy of a design with a multi-part connector; item 6 (small).
5. Item 4 probe, then decide whether the stored projections can go.
6. Items 3, 5 and 7 when a project needs them; item 2 after the user answers.

## Active Watchouts

- **The user commits and pushes; do not commit or push unless asked.** Before handing over,
  `git grep` the change for project, company and user names and for absolute paths.
- **One Altium operation at a time.** Recovery is automatic for the server's own scripts; if a
  result says `executor_wedged: true` or "Altium did not start the command (not executed)", stop
  and ask the user to clear Altium. Announce "using Altium now" / "Altium free" around live test
  bursts (scripts steal tab focus and close Error / Warning / Confirm dialogs while running).
- **Keep watchdog stops rare**: 6 in a row on a large board (pre-merge code) crashed Altium
  (.NET AccessViolation in RCW cleanup) and closed the open project group. A test driver stops
  a tool family after its first timeout. Since 2026-12-02 the bridge watchdog sends no Stop
  while Altium is hung (result `still_running: true`, stuck marker set; see
  `docs/DECISIONS.md`): not yet seen live.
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
  saved in that state crashes it on opening). A render can be stored empty (item F): after
  any render or import, read `empty_physical_views` from the saved file.
- **Coverings start at the leftmost outer end of their covered chain** (smallest x, on a tie the
  upper one), whatever order the bundles were drawn in; offsets of a new covering need an empty
  update first (the tool does both).
- **Twisted wires are routed together**: when their routes share no bundle Altium routes none of
  them (`unrouted_reason`).
- **`find_dblib` skips `*.template.DbLib`**; pass `dblib_path` when a machine has more than one
  library, or sync writes the wrong library link into every part.
- Write patch and probe scripts with a file-writing tool, not shell heredocs (the shell eats
  backslashes); `< /dev/null` after a heredoc makes Python start a REPL and hang.
