---
name: altium-mcp-development
description: >-
  How to change, debug and verify the altium-mcp server itself (Python tools in server/main.py,
  the harness parser/router/DbLib modules, and the DelphiScript bridge in server/AltiumScript/)
  without damaging real Altium documents. Use it whenever you modify or add an altium-mcp tool or
  bridge command, investigate why a tool misbehaves or reports success without effect, test a
  change against Altium, verify what a tool really wrote into a .WirDoc/.SchDoc/.LdrDoc, recover
  a wedged Altium script executor, find out how Altium works by decompiling it, trace an Altium
  .NET "Object reference not set" error dialog to its method, or puzzle over odd characters or
  duplicated records in Altium files - even if the user only says "fix the MCP", "the harness
  tool broke" or "check what it did".
---

# altium-mcp Development & Verification

altium-mcp drives a live, single Altium Designer GUI through files and scripts. Its failure modes
are quiet: a script error pauses Altium's debugger with no dialog, a tool can report success while
writing nothing (or writing into the wrong document), and repeated runs can stack duplicate data.
Real designs are binary files in git where a bad write is easy to miss. So the workflow below is
about one thing: make a change, prove on disk what it did, and never let an experiment touch a
real document.

## 0. Keep the server project-agnostic

The server is generic: it is developed while working on real designs, but serves any Altium
user. Code, tool descriptions, defaults, tests, fixtures, this skill and `HANDOVER.md` never
name or assume a particular project, workspace, company or person (see `AGENTS.md`):

- examples use generic names (`P1`, `W1`, `SIG_A`, `CONN-4P`, `my.DbLib`), never a real
  design's sheets, nets or parts; no absolute machine or workspace paths;
- a project's conventions (wire colours, label spacing, drawing standards) stay in that
  project's own instructions; what the server checks by default is documented as a default;
- write a finding from a real design down generically ("a multi-part fuse holder", "a layout
  whose import added connectors"), and leave the design's state to the workspace using it;
- tests use synthetic data (§7), never a design file.

## 1. How a tool call flows

```
MCP tool (server/main.py or a tool module it imports, registered with _tool() /
          _tool(read_only=True))
  -> AltiumBridge.exclusive()        asyncio lock, ensure_paths, ExchangeLock on
                                     C:\Users\Public\altium_mcp\bridge.lock (shared by every
                                     server process), hung-Altium check; raises
                                     BridgeUnavailable (a TimeoutError) before anything is sent
  -> _execute_command_locked         dialog pre-check (_altium_dialog_block: a known box, or the
                                     main window disabled) refuses before anything is sent
  -> request.json (+ spec files)     in C:\Users\Public\altium_mcp\
  -> transport (bridge_transport.py, config "bridge_transport" / ALTIUM_MCP_TRANSPORT):
     launch: X2.EXE -RScriptingSystem:RunScriptFile(bridge\Altium_API_<hash>.pas | Run)
                                     every unit of Altium_API.PrjScr merged into one file by
                                     script_bundle.py (the project itself is only the fallback)
     pump:   PostMessage WM_COMMAND to the resident form (bridge\pump\<hash>\AmcpPump_<hash>
             .PrjScr: the bundle + AltiumScript/pump/ units, started once with RunScript);
             its click handler calls the same Run. Not picked up in 3 s: request withdrawn,
             pump forgotten, `auto` relaunches with a new request id (`pump` mode fails)
  -> Run -> ExecuteCommand           EnsureDocumentFocused (skip-list!) then `case CommandName of`
  -> response.json                   polled by Python (120 s without progress, up to 30 min
                                     while the script reports progress); a command's own
                                     "success": false becomes the failure (_lift_failed_result)
```

- The single-file bundle needs unique routine and global `var` / `const` names across all
  units and no routines that call each other in a cycle. After a Pascal change, build it once:
  `script_bundle.bundle_text(script_bundle.project_units('server/AltiumScript/Altium_API.PrjScr'))`
  (from `server/`); it raises on each of those problems. The pump units
  (`AltiumScript/pump/`, every name `Amcp*`) are never in `Altium_API.PrjScr`: a form unit
  does not compile in a file run. `bridge_transport.build_pump` checks them against the
  bundle; after a change to either, the pump restarts on its next use (new hash).
- Where the code lives: upstream's tools and the shared machinery (`AltiumBridge`,
  `_tool`, `_bridge_json`, `_get_active_harness_path`, screenshots) are in `main.py`; the
  harness tools in `harness_tools.py` (wiring diagrams, layout drawings, import),
  `harness_drawing_tools.py` (Draftsman) and `multiboard_tools.py` (multi-board,
  `_multiboard_document`). These import what they share from `main` and register on its
  server when `main.py` imports them (`main.py` run as a script first registers itself as
  `sys.modules["main"]`). Add harness tools there, not to `main.py`, so upstream merges stay
  clean. Their bridge commands: `harness_wiring.pas`, `harness_layout.pas`,
  `multiboard_document.pas`; a new unit needs a `[DocumentN]` entry in `Altium_API.PrjScr`
  after the units it calls.
- Pure-Python tools (`get_harness_data`, parser, router, `csv_dblib.py`) read **saved files** with
  olefile and never touch Altium; unsaved Altium edits are invisible to them.
- `add_harness_wiring` writes `harness_wiring_spec.txt`: one record per line, `|`-separated,
  every field percent-encoded by `_spec_line` (`%`→`%25`, `|`→`%7C`, CR/LF→`%0D`/`%0A`) and decoded
  by `SpecField` in Pascal. Build new records with `_spec_line`, read them with `SpecField`.
- A new bridge command needs: a `case` entry in `Altium_API.pas`, and - if it manages its own
  document - an entry in the `EnsureDocumentFocused` skip-list in `other_utils.pas` (otherwise
  Altium first tries to focus a PCB and fails with "No PCB document found").
- Write tools must take an explicit `document_path`, find it with `FindOpenDocument` before
  `Client.OpenDocument` (re-opening an open document reloads it from disk and discards unsaved
  edits), resolve it with `SchServer.GetSchDocumentByPath`, and compare **full** paths. Never use
  `GetCurrentSchDocument` as the target: after a script run the focus is often elsewhere.

## 2. Ground rules for testing

1. **One Altium operation at a time.** Every agent, subagent and server process shares one Altium
   and one exchange folder. Do not run Altium-touching calls in parallel.
2. **Never test a write on a real document.** Copy it to a scratch folder under a *different file
   name* (`MCP_Test_<what>.WirDoc`) and keep an untouched `.orig` copy for diffing. A different
   name matters: Altium and older code match documents by file name, so a same-named copy can
   make a "test" land in the real document. For a `.LdrDoc`, copy the **whole harness project**
   under the new name (rename every file; in the `.PrjHar`, replace the old base name) and open
   that project first: a layout drawing needs its wiring diagram, and physical views need a
   project reload. A `.WirDoc` needs a project too: opened on its own it loads as an empty
   plain schematic (document ObjectId 32 instead of 79). Copy the `.PrjHar`, keep only the
   `[Document*]` sections of the copied sheets and point them at the renamed copies.
   A copied `.HarDwf` still names the original layout and wiring diagram by full path:
   re-point it (`edit_harness_drawing` `set_layout_source`, and `set_view_source` for each
   wiring diagram view) before an import, which otherwise opens the original sheet.
3. **Check the real file is untouched** afterwards (`git status`, file mtime), and close scratch
   documents in Altium when done (see §5).
4. **Tool results are claims, not evidence.** Results now carry `saved`, `not_found` and counts;
   still diff the file on disk (§4) before concluding a change works.

## 3. Running the code you just changed

The MCP server is a long-lived process started by the IDE. Editing `.py` files does not reload it:
calls through the MCP keep running the old Python until the IDE/server restarts. The DelphiScript
side, by contrast, is reloaded from disk on every script run.

To exercise new Python immediately, call the tool function directly with the server's own venv
(`~/.altium-mcp/venvs/<key>/Scripts/python.exe`; the key changes with the requirements, so glob
for it) using the bundled runner:

```
<venv python> .agents/skills/altium-mcp-development/scripts/call_tool.py <tool_name> '<json kwargs>'
<venv python> .agents/skills/altium-mcp-development/scripts/call_tool.py <tool_name> @kwargs.json
```

It imports `server/main.py` from this checkout (which imports the harness tool modules),
finds the tool in `main` or one of those modules and prints its return value. This is the
official tool entry point, not an ad-hoc script: it gets the same validation, encoding and locking.
Pure-Python modules (`harness_parser`, `harness_check`, `csv_dblib`) can be imported the same way.

Remember the old daemon is still running: if you call the *MCP* tool `run_altium_script` before a
restart, an old server may rewrite the tracked `server/SandboxScript/Sandbox.pas`; restore it with
`git checkout -- server/SandboxScript/Sandbox.pas`.

## 4. Verifying what was written

Run the bundled diff on the scratch copy before and after an operation:

```
<venv python> .agents/skills/altium-mcp-development/scripts/wirdoc_diff.py before.WirDoc after.WirDoc [W1 W2 ...]
<venv python> .agents/skills/altium-mcp-development/scripts/wirdoc_diff.py doc.WirDoc          # single-file audit
```

It reports record-count changes per record type, top-level text lost or added, wire UniqueIDs
changed, wire end attachments changed, objects carrying duplicate parameter names, and per-wire
detail for the designators you list. Read it against what the operation was supposed to do:

| Symptom in the diff | Usual meaning |
|---|---|
| Wire `UniqueID changed` | wires were deleted and recreated; `.LdrDoc`/BOM links to them break |
| `RECORD 14` (rectangles) or `RECORD 4` (text) count dropped | a "clear" removed user graphics/text |
| Duplicate parameter names grow on each run | a code path appends instead of upserting (`UpsertSchParameter`) |
| End attachments changed | an edit moved or reversed wire endpoints |
| No change at all after a "successful" write | wrong document, nothing matched, or the save failed |

Some patterns are **normal Altium serialization**, not bugs - check `references/wirdoc-format.md`
before "fixing" them (e.g. every cavity component is written twice with the same UniqueID, so its
parameters appear twice; text with non-ASCII exists in a plain and a `%UTF8%` field). Script API,
bridge and layout findings that are not file format: `references/altium-api-findings.md`.

Before a merge that touches the bridge or several tools, run the whole path once on scratch copies:
`scripts/regression.py` (`setup`, `run`, `compare`; usage in its header) calls 31 tool steps in
sequence, stops at the first wedge, and compares the answers of two checkouts.

Finally, for anything visual (routing, labels, graphics) take a screenshot of the scratch document
(`get_screenshot(view_type="sch", document_path=...)`) and look at it.

Layout drawings (`.LdrDoc`): read them back with `harness_layout.parse_ldrdoc` (bundle ends,
`unrouted_wires`, connectors' `unassigned_pins`, wire `length`). Its routes come from
`harness_routing.py`, a step-for-step port of Altium's `HarnessBundlesContentCollector`; after a
routing or length change run `check_harness_bundles` (bridge command `layout_bundle_content`:
`Doc.GetBundleContent(Bundle)` per bundle; it compares each bundle's wires and each wire's
route and total length, D40), which `edit_harness_layout` and `import_harness_changes` also
run after every save. Wiring diagrams: `check_harness_wiring(altium_check=True)` compares each
wire's end pins (`parse_wirdoc` `end_pins`) with Altium's harness compile (bridge command
`harness_wire_pins`, D41). Draftsman: `get_harness_drawing_data(live=True)` and the `altium`
route of `edit_harness_drawing` compare the file with Altium's drawing (D35-D38). The reader alone has been wrong twice: it
once routed by connector while Altium routes by pin, and until 26.12 it took the shortest path
only (missing, e.g., wires whose two ends sit in one connection point).

## 5. DelphiScript survival

- `try/except` does **not** catch runtime errors (bad property, nil object, bad conversion). The
  script pauses in Altium's debugger, nothing comes back, and every later script silently does
  nothing. Recover with: `"<Altium install>\X2.EXE" -REditScript:Stop` (Altium's path is in
  `~/.altium-mcp/config.json` as `altium_exe_path`).
- **Recovery is automatic, and only for scripts the MCP started; ask the user only when it
  fails.** A script the user is running or debugging is never stopped.
  - Sandbox (`sandbox.Sandbox.recover`, `server/sandbox.py`): after a compile or run-time error
    it answers Altium's Error/Information boxes and Draftsman's WPF "Error" boxes (Confirm and
    Warning boxes, and other WPF windows, may be the user's and are left alone), runs
    `EditScript:Stop` and confirms with a probe script, up to three times. With no X2.EXE
    running it sends nothing (`altium_exited`): any `X2.EXE -R...` would start a new, empty
    Altium and hide a crash (D33). `executor_wedged: false` means the executor is free: fix your script before
    rerunning it. `executor_wedged: true`: **do not retry**; ask the user to close the open
    dialog, stop the paused script (Ctrl+F3 in its tab) or restart Altium, and do non-Altium
    work while you wait.
  - Bridge (`AltiumBridge._execute_command_locked`): a command that started but gave no
    response within 120 s writes `C:\Users\Public\altium_mcp\mcp_script_stuck.txt` and sends
    `EditScript:Stop`. When Altium does not pick up a request within 20 s, the debugger is
    stopped and the launch retried only while that marker exists; otherwise the result is
    "Altium did not start the command (not executed)" and nothing was stopped. Pass that on to
    the user rather than retrying.
  - Dialog pre-check (both transports and the sandbox): a visible Altium dialog, or Altium's
    main window disabled by one, refuses the command before anything is sent ("Altium shows
    a dialog (...)"). A launch into a modal Altium starts a second X2.EXE stuck at "another
    instance ... is busy". With the stuck marker set, a script-error box is answered by the
    sandbox recovery and refused-launch Error boxes are closed first. Otherwise ask the user
    to answer the named dialog.
  - Watchdog: at the response timeout a command is stopped only if Altium answers window
    messages; while `sandbox.altium_hung()` it is left running (`still_running: true`, stuck
    marker set), since a queued Stop would end it mid-command later.
  - Pump (`bridge_transport.py`): every `EditScript:Stop` (watchdog or sandbox recovery)
    takes it out of use (`pump_ready.json` deleted), since the Stop ends its script (measured:
    its window is gone afterwards; a Stop of a command still running in the pump can raise an
    access violation in ScriptingSystem.DLL, which the server closes, and block new pump
    starts until Altium restarts); a pump that does not pick a request up within 3 s too. `auto` starts it
    again on a later command (at most 5 times per server, not within 120 s of a failed
    start); `bridge_pump(action="start")` resets both limits. A failed start that left a
    script-error box or "Select Item To Run" is cleaned up by the server. Its script project
    stays in Altium's Projects panel: the user closes it there.
- Sandbox scripts are checked before they run: assigning an undeclared plain name is refused.
  Declare your own `var` block or use the scratch variables listed in the
  `run_altium_script` description (`S1..S9`, `I1..I9`, `B1..B3`, `F1..F4`, `Obj1..Obj9`,
  `List1..List3`). A script that reaches outside Altium (files, other programs, COM, DLLs,
  other scripts) is refused unless the user set `ALTIUM_MCP_SCRIPT_HOST_ACCESS=1`; the
  tools' own standalone scripts (`import_harness_changes`) must pass without it
  (`tests/test_harness_import.py`).
- Within one `.pas` unit, define a function above its first caller; calling one defined further
  down pauses the script at runtime. (The bridge bundle reorders routines callees-first, but
  keep the order: the script-project fallback and sandbox scripts do not.)
- The sandbox owns `List1..List3`: `.Clear` them, never `TStringList.Create` / `.Free` them
  (the pre-run lint refuses that, and other calls known to crash Altium).
- Prototype unknown API calls with the `run_altium_script` sandbox first. Log a step before each
  risky statement (`SandboxLog('...')`); the last logged step tells you what died. Create your own
  `TStringList` objects rather than relying on provided ones. No inline variable declarations.
- Coordinates: `Point(MilsToCoord(mils), MilsToCoord(mils))`; raw integers land in `_Frac` units.
- In the sandbox the `Obj1..Obj9` scratch variables are `IDispatch` (late bound):
  `if Obj1.Modified then` always reads False, while `BoolToStr(Obj1.Modified, True)` reads
  the real value. Test a late-bound Boolean property as `BoolToStr(..., True) = 'True'`, or
  declare a typed variable. This hid a working import for a whole session (2026-10-29).
- `IDocument.DM_OpenAndFocusDocument` (open a document through its project, as the Projects
  panel does) on a document that is already open reloads it from disk once the run returns,
  discarding unsaved changes: call it only for a closed document, `Client.ShowDocument`
  otherwise.
- A save from a bridge run wrote a layout without the import
  (`Sch:ImportChangesFromWiringDiagram`) Altium held in memory while the bridge ran as the
  `Altium_API.PrjScr` script project; since it runs a bundled script file, as the sandbox
  does, the save keeps the import (verified 2026-11-04). `import_harness_changes` still
  opens, imports and saves through `run_altium_script` (it works; moving it into the bridge
  is optional). Verify any process-driven change (`RunProcess`) on the saved file, not by
  the `Modified` flag.
- `Replicate` keeps every UniqueId (the object, its pins, its parameters). Renew them on a copy
  (`RenewUniqueIds` in `harness_wiring.pas`) before registering it, or wires and layout
  drawings cannot tell copy and source apart. `add_harness_wiring(copy_objects=...)` does this;
  reuse `CopyHarnessObjects` rather than writing another copy loop.
- Sheet-owned objects are those whose `Container.ObjectId` is the document's own ObjectId (79
  on a wiring diagram, 32 on a schematic); everything else travels with its parent.
- Persist explicitly: `ServerDoc.Modified := True; ServerDoc.DoFileSave('')`, then report
  `not DocumentModified(ServerDoc)` as the real save status.
- Never read `IServerDocument.Modified` directly in a condition or an assignment: in a
  script it then always reads False, even right after `Modified := True` (verified
  2026-11-09: `if Doc.Modified` False, `BoolToStr(Doc.Modified, True)` 'True'). Use
  `DocumentModified(Doc)` (`other_utils.pas`), which reads it through `BoolToStr`.
- A schematic object's `Selection` only resolves late-bound: in the bridge it is "Undeclared
  identifier" on a typed `ISch_GraphicalObject`, and late-bound (`Sel : IDispatch; Sel := Obj`)
  it stops the script on the iterator's internal objects. Touch it only on objects the sheet
  owns (`Container.ObjectId = Doc.ObjectId`). `BoundingRectangle` the other way round: read
  it typed (late-bound it has crashed Altium). See `ZoomSchToArea` in `other_utils.pas`.
  Sheet-owned is not enough on a layout drawing: its sheet also owns harness data records
  (ObjectId 90 wire data, 95, 97) with neither `Selection` nor `BoundingRectangle`; reading
  either stops the script ("Undeclared identifier: Selection"). Layout graphics that do have
  both: 2, 11, 18, 81, 85, 86. To find such a type, iterate the sheet's objects in a sandbox
  run and `SandboxLog` each new ObjectId before touching the property: the last logged id is
  the culprit.
- `Sch:Zoom` parameters are those of the menu commands in Altium's
  `System\advsch.rcs` (`PLSch:Zoom*`): zoom to selection is `Object=Selected` (not
  `Action=Selected`, which does nothing), fit sheet `Action=Document`, `ZoomLevel=<x>`.
  Zoom area / around point are interactive. Draftsman's are in its extension's
  `Altium.Designer.PcbDrawing.rcs`: `FitSheet` fits the page under the view centre (pages are
  stacked top to bottom), `Zoom Action=In` doubles around the view centre, `Action=Area` /
  `Point` are interactive. Draftsman's script API is `DraftsmanServer` (unit `RT_Draftsman`:
  pages, items, `PointToScreen`); its WPF view ignores posted wheel messages and posted
  modifier keys, so `get_screenshot` scrolls it with real wheel input, only while the user
  is idle and with Altium raised but never activated (`HANDOVER_LOG.md` session 25). Never take the
  user's foreground or cursor while they work: their clicks and keys land in Altium.
- An interface missing from the scripting docs: read its members and parameter names from
  the .NET metadata (`System\Altium.Edp.Interfaces.dll`, namespace `Rt_*` / `RT_*`, e.g. with a
  small ECMA-335 table reader) before probing; a `var` parameter shows as a by-ref type.
- Font ids: a text's or note's `FontID` in memory indexes Altium's font manager, while the
  saved file's `FontID` indexes the sheet's own font table (RECORD 104 `FontName<n>` /
  `Size<n>`); the two differ (a label set to id 3 was saved as 2). Give fonts by name and size
  (`FontIDFromSpec('Arial:10')`); `harness_parser.font_table` resolves a file's ids.
- A note's line break is stored as `~1`; set `Text` with CR LF.
- Keep CRLF line endings in `.pas` files (check: every line should end in `\r`).
- Close a scratch document without saving:
  ```
  ResetParameters; AddStringParameter('Action', 'Close');
  AddStringParameter('FileName', <full path>); AddStringParameter('PromptToSave', 'False');
  RunProcess('WorkspaceManager:CloseObject');
  ```
  That has left a saved lone scratch `.WirDoc` (in no project) open; close such a document
  with `Obj1 := Client.GetDocumentByPath(<full path>); Client.CloseDocument(Obj1);` and check
  `Client.GetDocumentByPath` returns nil afterwards.
- **Never close a project by script.** `WorkspaceManager:CloseObject` with
  `ObjectKind=Project` ignores `FileName` and closes the *focused* project: on 2026-10-26 it
  closed the user's whole multiboard project group (and raised a save prompt that wedged the
  executor) instead of the scratch `.PrjHar`. Close the scratch documents as above and ask the
  user to close the scratch project in the Projects panel. Opening is safe: open a scratch
  project with the `open_project` tool (D12; a child subproject goes through its `.PrjMbd`).

## 6. Finding out how Altium works

Altium's documentation of its script API and file formats is thin. Read its code instead of
guessing:

- **Documentation, decompiled code, feature options, new Altium builds**: skill
  `altium-release-review` (scripts to search a documentation snapshot, decompile, list options and
  check script members). The decompiled C# is in `~/.altium-mcp/decomp/src/<version>/<assembly>/`:
  look there first. Findings so far: `references/altium-upgrade.md`.
- **Only `Rt_*` members (`Rt_Schematic.ISch_*`, ...) are callable from DelphiScript.** The
  objects also implement `SCHInterfaces.*`, but calling those members is a runtime error. Check a
  member exists in `Altium.Edp.Interfaces/Rt_Schematic/<interface>.cs` before probing it, and that
  the script engine knows it: `altium_script_names.py check "<install>" Interface.Member` (same
  skill). Declared but not registered has always failed.
- **Map a .NET error dialog to its method.** The dialog says "Object reference not set to an
  instance of an object at <address>. <dll>, Base Address: <base>". The assemblies are
  ReadyToRun (precompiled), so `<address> - <base>` names a method:
  `uv run .agents/skills/altium-mcp-development/scripts/r2r_method_at.py <dll> <offset hex>`.
  Then read that method in the decompiled code. That is how the layout render crash was found
  (`SchHarnessComponent.GetState_OwnBoundingRectangle`, see `references/wirdoc-format.md`).
- **Probe read-only first, one question per sandbox run**, on the scratch project. Altium
  reacts to some changes after the script returns: a sequence that works as separate runs (edit
  + save, project reload, library update) can fail inside one run. When a multi-step write fails
  but each step works alone, split it into several bridge runs from Python (see
  `edit_harness_layout`'s `RELOADPROJECT` / `RENDER` runs).
- Write probe and patch scripts with the Write tool, not shell heredocs: the shell has eaten
  backslashes (`'\'` in Pascal, `\b` in paths) and silently broken anchors or text.

## 7. Unit tests

```
uv run --with pytest python -m pytest server/tests -q      # from the altium-mcp root
```

Tests must never reach the live bridge. Under pytest `conftest.py` blocks it (`ReachedAltium` when
a test would start X2.EXE or write the exchange folder; not under plain `unittest`): a test that
raises it has not mocked the call. Follow the existing fixtures in
`server/tests/test_harness_parser.py`:

- mock `main.altium_bridge._execute_command_locked` (what both `execute_command` and
  `add_harness_wiring` call), not `execute_command`; it is awaited as
  `(command, params, timeout)` from `execute_command`, so compare `await_args.args[:2]`.
  `exclusive()` also calls `ensure_paths` and `sandbox.altium_hung` (real checks of the
  machine): patch them, as `tests/test_bridge_exclusive.py` does, when a test must not
  depend on an installed or running Altium; to run `_execute_command_locked` itself (transport
  changes), follow `tests/test_bridge_transport.py`: exchange files patched into a temp folder,
  a fake `Win32` for the pump window and a `serve()` that answers as `Run` does;
- patch a name where the code under test looks it up: a tool module binds what it imports
  (`from main import EXCHANGE_DIR`, `from harness_layout import parse_ldrdoc`), so a
  `main.X` patch does not reach `harness_tools` / `harness_drawing_tools` /
  `multiboard_tools`. The bridge object is shared: `main.altium_bridge...` mocks reach all;
- patch `harness_tools.HARNESS_SPEC_FILE` (layout tool:
  `harness_tools.HARNESS_LAYOUT_SPEC_FILE`) and `main.BRIDGE_LOCK_FILE` into a temp folder;
  for the layout tool also patch `harness_tools.parse_ldrdoc` with synthetic layouts
  (`tests/test_harness_layout.py`), and give the bridge mock a `side_effect` when one call
  makes several bridge runs;
- patch `harness_tools._get_active_harness_path` (and `main._get_active_harness_path` for
  main's inspection fallbacks) when a fallback needs an "active" harness (point it at the
  fixture project);
- use synthetic data only, so tests run in any checkout and publish no design data:
  - `tests/harness_fixture.py` writes a generic harness project as real compound files
    (`make_fixture_project(folder)`: a `.PrjHar`, a complete main sheet with two 4-way
    connectors, crimps, a boot, a splice, a twist and a no-connect, and a second sheet with
    a wire break, an unwired pin and an unannotated connector). Tests that read files
    (`parse_wirdoc`, the `get_harness_*` helpers, ERC, `check_harness_wiring`, the tool
    fallbacks) use it; extend its sheets, or add records with `_Sheet` and
    `write_wirdoc`, when a test needs another object;
  - `harness_parser.parse_wirdoc_records(records, path)` for parser corner cases;
  - never a real design file, and no path outside the repository.

The live-Altium suite (`test_altium_script.py`) only runs with `ALTIUM_INTEGRATION=1`.
Lint new modules with `uvx ruff check --extend-select I <files>`.

## 8. Before you call it done

- Unit tests pass; new behaviour has a test (including the failure/`not_found` path).
- The change was exercised live on a scratch copy and diffed (§4); visuals screenshotted.
- Real documents untouched; scratch documents closed in Altium; `Sandbox.pas` clean.
- Report what you verified and what you could not (e.g. "Python side tested directly; the running
  MCP server still has the old code until the IDE restarts").
