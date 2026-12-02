# Plan: upstream sync, resident bridge ("pump"), PR-ready harness code

Written 2026-12-01, for an unattended (overnight) run. Project-agnostic like the rest of this
repository. Read `AGENTS.md`, `HANDOVER.md` and the dev skill
(`.agents/skills/altium-mcp-development/SKILL.md`) first.

## Why

1. **Focus.** Every bridge or sandbox call launches
   `X2.EXE -RScriptingSystem:RunScriptFile(...)`. The running Altium then brings itself to the
   front (measured 2026-12-01: 9 of 21 launches, 1-2 s after the launch, while the user typed in
   another window). `X2.EXE` imports `AttachThreadInput` + `SetForegroundWindow` +
   `BringWindowToTop`: Altium forces the activation itself, so no launch variant prevents it.
   Measured with `dev/focus_probe.py`:

   | Launch | Took the foreground | Launch to script done |
   |---|---|---|
   | `cmd /c` + X2.EXE (today) | 2 of 6 | 1.1-2.1 s |
   | X2.EXE directly | 2 of 5 | 1.1-2.1 s |
   | `SW_SHOWNOACTIVATE` / `SW_SHOWMINNOACTIVE` | 2 of 2 | 1.1 s |
   | WMI `Win32_Process.Create` (no foreground rights) | 3 of 7 | 3.3-5.0 s |

   Altium runs no DDE server (a wildcard DDE connect lists none), so DDE is no way in either.
2. **Speed and robustness.** Each call pays the X2.EXE start (about 1 s) and can fail with
   "Altium did not start the command".
3. **Prior art.** `salitronic/eda-agent` (Apache-2.0) keeps a script resident in Altium and wakes
   it per request with a window message; its code says it wakes "in <1 ms without stealing focus".
   Its documented pitfalls are listed in Phase 2. Altium's own MCP server (an extension, AD 26.5+,
   add-on licence) is schematic-only with no harness, script or DbLib support: not a substitute.
4. **Staying mergeable.** Upstream (`coffeenmusic/altium-mcp`, MIT) had 123 commits since our
   last merge (merge base `ce74f33`, 2026-11-07) and touches the same hot files
   (`main.py`, `schematic_utils.pas`, `other_utils.pas`, `Altium_API.pas`, `Sandbox.pas`,
   `dblib.py`, README, manifest). The harness work and the pump may become upstream PRs, so the
   code must be well encapsulated and documented.

Decision (user, 2026-12-01): stay on this fork; sync with upstream first; then port the pump idea
(our own code, eda-agent credited for the design); keep harness code bridge-independent so a later
move (eda-agent, Altium's extension) stays cheap. Revisit restarting on eda-agent only if the pump
fails here, upstream stalls, or eda-agent shows interest in harness support.

## Ground rules for the unattended run

- **Commits**: the user commits. Unless the user granted commit rights for this run at kickoff,
  leave each phase as a reviewed working tree (Phase 1: an uncommitted merge on its own branch)
  and stop at the phase gate with commit messages ready. Never push.
- **Altium**: one operation at a time; scratch copies only (renamed, in a scratch `.PrjHar`),
  never a real design; never close a project by script; another agent may be using SolidWorks,
  never Altium. If `executor_wedged: true` or "not executed": stop, write it down, continue
  only with work that needs no Altium.
- **No blind retries**: the same approach failing twice ends that step; record it in
  `docs/DECISIONS.md` (approaches that failed) and go on to the next independent step.
- **Project-agnostic**: no project, company or user names or paths; `git grep` before handing over.
- Every phase ends with: unit tests green, the bundle check
  (`script_bundle.bundle_text(...)`, from `server/`), `HANDOVER.md` updated, commit message ready.

## Kickoff checklist (with the user, before the run)

- [ ] Working trees committed (fork and workspace); IDE restarted on the committed code.
- [ ] Commit rights for this run? (yes: one commit per phase on the branches below; no: stop at
      the Phase 1 gate.)
- [ ] Altium open, no dialog, the user's own documents saved; the user away from the PC.
- [ ] A scratch harness project for live checks (copy one sheet + `.PrjHar` under a new name;
      keep only that sheet's `[Document]` section; `ALTIUM_DBLIB_PATH` if outside the library
      tree). Note its path in `HANDOVER.md`.

## Phase 0: baseline (15 min, no Altium)

- `git status` clean on `feature/harness-support`; note HEAD.
- Unit tests: record the pass count (2026-12-01: 508 passed, 7 skipped).
- `git fetch upstream`; record `upstream/main` HEAD and `git rev-list --count <merge-base>..upstream/main`.

## Phase 1: bring the harness branch up to date with upstream

1. **Review first** (no edits): `git log --oneline <merge-base>..upstream/main` and
   `git diff --stat <merge-base> upstream/main`. Classify every upstream change touching our
   files: bridge / sandbox (launch, dialogs, recovery, locks), shared Pascal helpers, `main.py`
   tool registration and shared helpers, `dblib.py`, packaging. Note what changes behaviour our
   harness tools rely on (e.g. sandbox dialog closing, `exclusive()`, `_tool()`, response
   handling, `SpecField` / spec format). Write the summary into `HANDOVER.md` (short) and
   anything durable into `docs/DECISIONS.md`.
2. **Merge** on a branch `sync/upstream-<date>` from `feature/harness-support`:
   `git merge upstream/main` (no rebase: keeps the fork's history mergeable). Resolve conflicts
   by keeping upstream's structure and re-applying ours on top; where both changed one routine,
   prefer upstream's version plus our addition, never silently drop either side.
3. **Verify**: unit tests (expect upstream's new tests too), bundle check, ruff on changed files
   (compare counts with before), then a live smoke test on the scratch project, one call at a time:
   `get_server_status`, `get_harness_data` (file), `add_harness_wiring` (one wire + reroute back,
   one `new_connectors` part), `check_harness_wiring`, `edit_harness_layout` (no-op),
   `get_screenshot(sch)`, `run_altium_script` (trivial). Diff the scratch sheet
   (`wirdoc_diff.py`); close scratch documents.
4. **Gate**: tests green, smoke test clean, summary written, commit message ready (merge commit
   naming the upstream range). Without commit rights, stop here.

## Phase 2: pump prototype (needs Altium, PC free)

Goal: answer the open questions with the smallest possible code, measured with
`dev/focus_probe.py` (add a `pump` variant).

Design to prototype (after eda-agent, our own code):

- Altium side: a resident script unit with a small form (`.pas` + `.dfm`) holding an off-screen
  1x1 button (caption e.g. `altium_mcp_wake`, `TabStop = False`). Its `OnClick` handler, **defined
  in the form's own unit**, reads `request.json`, runs the existing `ExecuteCommand`, writes
  `response.json`, and returns. A `ready` file in the exchange folder carries the form's window
  handle and the bundle hash.
- Python side: write the request, then `PostMessageW(form, WM_COMMAND, 0, button)` (find the
  button with `EnumWindows` filtered by the Altium pid + `FindWindowExW` by caption; re-validate a
  cached handle with `IsWindow` before each post).
- Start: one X2.EXE launch per Altium session (one foreground switch), or the user runs it.

Pitfalls documented by eda-agent (do not rediscover):

- `TTimer` polling leaks about 2 KB of script heap per event (5.2 GB in 20 h at 30 ms): wake by
  message, keep any timer to a slow watchdog at most.
- A form event handler resolves only in the form's own unit; a handler in another unit never
  fires, silently.
- A blocking loop in a resident script hung Altium on exit: return between requests.
- Modal dialogs: watch for one (every ~0.5 s, after 1 s) and report it instead of waiting out the
  timeout (cf. "Could not find component in available libraries.", item 0 of `HANDOVER.md`).
- A request that crashes mid-edit leaves state behind: reset per request; a stopped script
  (`EditScript:Stop`) kills the pump, so the next call must detect it and restart.

Questions the prototype must answer (record each answer in
`references/altium-api-findings.md`):

1. Does `RunScriptFile` on a `.pas` load its `.dfm` (a form in a single-file run), or does the
   pump need a script project (`RunScript`; projects leak ~100 window handles per run, acceptable
   once per session)?
2. Does the form have to be visible for the message to be handled? Can it be minimized, or
   off-screen, without its button stopping to work?
3. Foreground: zero switches over 20 wakes while the user's window is in front (focus_probe).
4. Latency per call versus today (expect the ~1-2 s launch to disappear).
5. Memory and handles: X2.EXE private bytes and GDI/USER handle counts over 200 trivial requests.
6. Can the pump run our whole bundle (`ExecuteCommand`) unchanged, including commands that open,
   close and reload documents (`edit_harness_layout` RELOADPROJECT / RENDER runs)?
7. Sandbox: can `run_altium_script` go through the pump (e.g. the handler calls
   `RunScriptFile` for the sandbox file), or does it keep the launch?
8. Recovery: what happens on a runtime error inside a request (debugger pause): is the pump still
   alive after `EditScript:Stop`? How does Altium closing behave with the pump resident?
9. Does the pump block the user's own scripts or the script editor?

Gate: questions 1-3 answered yes (or with a workaround) -> Phase 3. Otherwise record the failure
in `docs/DECISIONS.md` and implement the fallback instead: hand the foreground back after each
launch (`_bring_to_front`-style `AttachThreadInput` + `SetForegroundWindow` to the window that was
in front before the launch).

Status 2026-12-01: run live with a prototype (variant A, script project); gate passed (1: a
project, not a file; 2: start shown, then hide; 3: 0 of 25 wakes took the foreground). Answers
in `references/altium-api-findings.md` ("Resident bridge (pump)"); question 8 answered the
same night with the production pump (a Stop ends the pump; `auto` restarts it).

## Phase 3: integrate the pump (opt-in first)

- A transport interface in `AltiumBridge`: `LaunchTransport` (today's behaviour) and
  `PumpTransport`; config `bridge_transport = "launch" | "pump" | "auto"` (default `launch` until
  verified, then `auto`: pump when its ready file, window and a ping answer, else launch and
  optionally start the pump).
- Keep the exchange lock, request ids, progress file and watchdog unchanged; the pump changes only
  how a request is started.
- Lifecycle tool (e.g. `bridge_pump(action="start" | "stop" | "status")`), and `get_server_status`
  reports the transport in use.
- Unit tests with mocks (no Altium): transport selection, stale handle, dead pump -> launch
  fallback, ready-file parsing. Live: the Phase 1 smoke test through the pump, focus_probe with the
  pump variant, a 200-request soak.
- Docs: README (how it works, how to start it), dev skill §1 (call flow) and §5 (recovery),
  `references/altium-api-findings.md`, `docs/DECISIONS.md`.
- Status 2026-12-01: implemented on branch `feature/bridge-pump` (`server/bridge_transport.py`,
  `server/AltiumScript/pump/`, tool `bridge_pump`, dialog pre-check for both transports,
  `dev/focus_probe.py pump`), unit-tested, verified live the same night (regression suite
  through the pump, focus probe, hash restart, stop, Q8); default kept at `launch` after a hung
  command through the pump blocked further pump starts (DECISIONS). Open: verify the
  automatic close of the scripting engine's access-violation report, then flip to `auto`;
  the checks that need the user (script editor / click placement, Altium close).

## Phase 4: make it PR-ready (encapsulation and docs)

Targets, smallest first; each PR self-contained, tested with synthetic data, documented:

1. **Pump transport** (generic, useful to every user): the transport interface, the resident
   unit and form, the config switch, the focus measurement script, docs. Credit eda-agent for the
   design in the README / module docstring.
2. **Harness file readers** (no Altium needed): `harness_parser.py`, `harness_layout.py` readers,
   `harness_check.py`, `csv_dblib.py`, with `tests/harness_fixture.py`.
3. **Harness wiring tools**: `add_harness_wiring`, `sync_harness_library`, `check_harness_wiring`,
   `get_harness_data`, with the Pascal commands in their own unit(s).
4. **Layout drawings**, 5. **Draftsman drawings**, 6. **Multi-board**.

Encapsulation work (only where it cuts merge conflicts or makes a PR reviewable; no big-bang
reorganisation):

- Move harness Pascal out of `schematic_utils.pas` into harness units (e.g. `harness_wiring.pas`,
  `harness_layout.pas`), with the dispatch in `Altium_API.pas` reduced to one `case` line each.
- Move harness tool bodies out of `main.py` into a harness module that registers its tools
  (`main.py` keeps only imports / registration), so upstream changes to `main.py` stop colliding.
- One docstring per module saying what it does, what it needs (Altium or saved files only) and
  where its tests are; README sections per tool family.
- Status 2026-12-01: the three items above are done on branch `refactor/harness-modules`
  (`harness_tools.py`, `harness_drawing_tools.py`, `multiboard_tools.py`; `harness_wiring.pas`,
  `harness_layout.pas`, `multiboard_document.pas`; decision in `docs/DECISIONS.md`), verified
  live with the regression suite (results identical to the merged branch).
- Before opening anything upstream: open an issue with the maintainer describing the pump and the
  harness support, and agree on the split.

## Phase 5: wrap-up (every run)

- `HANDOVER.md`: state per phase, open questions, the scratch project used, what needs the user.
- Commit messages for each repository changed (fork first, then the workspace pointer).
- Scratch documents closed in Altium; `git status` checked; `Sandbox.pas` clean.

## Artifacts

- `dev/focus_probe.py`: the foreground / latency measurement (2026-12-01 results above).
- eda-agent files worth reading (design only, Apache-2.0):
  `src/eda_agent/bridge/altium_bridge.py` (wake, dialog watch, crash recovery),
  `scripts/altium/Dispatcher.pas`, `scripts/altium/StatusForm.pas` / `.dfm`.
