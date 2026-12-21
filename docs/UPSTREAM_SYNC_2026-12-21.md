# Upstream sync 2026-12-21: review

Merge of `upstream/main` (coffeenmusic/altium-mcp v0.8.1, `e4b2263`) into
`feature/harness-support` (`07f7ba6`) on branch `sync/upstream-2026-12-21`. Merge base
`7754716` (v0.8.0, merged on 2026-12-01: [`UPSTREAM_SYNC_2026-12-01.md`](UPSTREAM_SYNC_2026-12-01.md));
33 upstream commits, 151 fork commits since the base. Upstream's text is kept wherever both
sides changed one place; the fork's additions sit on top of it.

## What upstream changed

| Area | Change | Effect on the fork |
|---|---|---|
| Altium 26.12 | PcbLib tools no longer read a library footprint's `I_ObjectAddress` (26.12 raises an access violation a script cannot catch, upstream issue #116): footprints are recognised by name, registration messages dropped (`pcb_utils.pas`) | Taken as is. The fork had no PcbLib change; `get_footprint_primitives` now dumps a footprint on 26.12 (verified live). The fork's harness Pascal reads `I_ObjectAddress` of schematic / harness objects only, verified on 26.12 on 2026-12-14/15. |
| `run_altium_script` | Scripts that reach outside Altium (programs, files, COM, DLLs, other scripts) are refused unless the user sets `ALTIUM_MCP_SCRIPT_HOST_ACCESS=1` (#126) | `import_harness_changes` runs its open / import / save scripts through `run_altium_script`: they pass the check (unit test added in `test_harness_import.py`, verified live). |
| ERC | `get_erc_violations` leaves out violations a No ERC directive suppresses, counts them in `suppressed`, `include_suppressed` lists them | Merged by hand: D44. |
| Schematic | `edit_schematic`: `replace_component` (also from a `.SchLib`), DbLib part placement from Access and other databases (`dblib.py`), `add_no_erc` suppresses all, junction colour; a placed part gets its own unique id | Taken as is; the library symbol loader moved, D45. |
| Other | `preview_eco` compares pins through the footprint's pin map; sandbox lint (all 13 built-ins, text outside ASCII); OutJob PDF wait; pour shapes in `render_pcb` / `objects_in_area`; `create_footprints_batch` keeps objects on unknown layers; `dev/render_sheet.py` removed | Taken as is. |

## Conflicts and resolutions

| File | Conflict | Resolution |
|---|---|---|
| `README.md` | `get_erc_violations` text | Upstream's text plus the fork's harness sentence. |
| `server/main.py` `get_erc_violations` | Upstream's `include_suppressed` vs the fork's harness path | D44: the fork's body (harness file checks, Altium's harness ERC), `include_suppressed` passed to the compile of a `.PrjPcb`; both docstring paragraphs. |
| `server/AltiumScript/schematic_utils.pas` header | Both added a header (fork: a comment on `REPLACEALL`; upstream: the `var` block of `edit_schematic`'s replacement state) | Both, the comment first. |
| `server/AltiumScript/schematic_utils.pas` `PlaceSchComponent` | Upstream moved `LibraryPath` / `SourceLibraryName` into `LoadLibSymbol`; the fork had changed `ExtractFileName` to `FileNameOf` there | D45: upstream's structure, `FileNameOf` in `LoadLibSymbol`. |

Auto-merged and checked: `Altium_API.pas` (80 dispatch entries = the fork's 80, which hold
all 67 of upstream's; no duplicate), `other_utils.pas`, `Sandbox.pas`, `sandbox.py`,
`test_sandbox.py`, `manifest.json` (0.8.1), `dev/README.md`. Every line upstream added
since v0.8.0 is in the merged files except the four the resolutions above replace on
purpose (a line-by-line check; the script is not part of the repository). Files only
upstream changed are byte-identical to upstream.

## Verification

| Check | Result |
|---|---|
| Unit tests (`uv run --with pytest python -m pytest server/tests -q`) | 1068 passed, 7 skipped (before: 1032, 7); with the host-access test |
| Bundle (`script_bundle.bundle_text(...)`) | ok: unique routine / global names, no call cycles |
| `ruff check --select F,E9` on changed Python files | 1 finding, F541 in `main.py`, upstream's (unchanged since 2025) |
| `.pas` line endings | CRLF in the working tree |

**Live regression** (Altium 26.12.2, 2026-12-21): the same scripted suite of 27 steps on two
renamed scratch copies of a small harness project (wiring diagram, layout, Draftsman drawing,
OutJob), run A with the pre-merge code (a worktree of `07f7ba6`), run B with the merged code,
one call at a time through the launch transport; then 13 bridge steps of B again through the
pump (`ALTIUM_MCP_TRANSPORT=auto`). Steps: server status, open documents, `set_layout_source`
on the drawing, `open_project`, `get_harness_data` (project, sheet, layout),
`check_harness_wiring(altium_check)`, `check_harness_bundles`, `get_erc_violations` (harness),
`get_project_components`, `get_sheet_style`, `get_harness_drawing_data` (file, live),
`get_multiboard_data`, `add_harness_wiring` (a text; a reroute onto the wire's own points),
`sync_harness_library`, `import_harness_changes` (layout, drawing),
`edit_harness_layout` (pin repair only), `get_screenshot`, `run_altium_script`,
`render_harness_drawing`; run B also `include_suppressed`, a refused host-access script and
`get_footprint_primitives` (inventory and dump) on a scratch `.PcbLib`.

| Result | |
|---|---|
| Status per step | A and B equal on all 27 shared steps; B's 4 own steps as intended |
| Answers | equal after normalising names, ids and times, except B's harness `altium_erc` carrying `suppressed` (D44) |
| Files written | wiring diagram and layout: same record types and fields in A and B; against the originals one text added, no wire changed, no duplicate parameters (`wirdoc_diff.py`), the layout's volatile covering `Description` dropped by Altium's reload (D1) in both |
| Pump | 13 of 13 passed, answers equal to launch where the document state was equal |
| Real documents | untouched (mtimes, `git status`) |

Not passed in either run, for reasons outside the code: `get_screenshot` (another program's
window covered Altium), `edit_harness_layout` with only a path ("nothing to change": the pin
lists were already clean). Not covered: PCB board tools (no board open; upstream's own changes),
`edit_schematic`'s new operations (upstream's).

Found while testing (setup, not code): a renamed scratch copy of a `.HarDwf` still names the
real `.WirDoc` in its wiring diagram view, so Draftsman's import opened the real sheet
(read only, unmodified). Re-point it with `set_view_source` besides `set_layout_source`
(skill §2).

## PR candidates for upstream

- D45 (`FileNameOf` for `/`-separated library paths) is a two-line fix to upstream code.
- The harness tools stay in their own modules (`harness_tools.py`, `harness_drawing_tools.py`,
  `multiboard_tools.py`, their `.pas` units); `main.py` and the shared units carry the fork's
  hooks (harness fallbacks of the inspection tools, `EnsureDocumentFocused` skip-list,
  dispatch entries). Upstream PR split: pump plan Phase 4 (`PLAN_BRIDGE_PUMP.md`).
