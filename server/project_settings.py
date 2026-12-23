"""edit_project_settings: the report modes of the ERC checks and the parameters of
a project, and the parameters of a wiring diagram or layout drawing.

One call edits one file, so exactly one file is saved and a refusal leaves
nothing half done. The values are checked here, the bridge command of the same
name (P10EditSettingsCommand in AltiumScript/other_utils.pas) changes them in
Altium and saves, and the saved file is then read back: only what is in it
counts as written. Altium leaves sections of removed project parameters in the
file: parameter_sections.py says which ones the script erases.

main.py imports this module, which registers its tool on main's server.

Tests (synthetic data, bridge faked): tests/test_project_settings.py.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import altium_install
import erc_modes
import harness_tools
import main
import parameter_sections
from altium_files import long_path
from harness_layout import embedded_models_warning, parse_ldrdoc
from harness_parser import closed_beta_lost_on_save, extract_ole_records
from main import MUTATING_COMMANDS, _tool
from mcp.server.mcpserver import Context

COMMAND = "edit_project_settings"
MUTATING_COMMANDS.add(COMMAND)

PROJECTS = (".prjhar", ".prjpcb")
DOCUMENTS = (".wirdoc", ".ldrdoc")

# The last two kinds (harness_tools.MIN_ALTIUM, ERC_NEW_CHECKS): an older Altium
# has no place for them in its table, and the script would stop there
NEW_CHECKS = {165, 166}


def _check_parameters(parameters: Any) -> tuple[dict[str, str | None], list[str]]:
    """The parameters as text (None: remove), and why they cannot be written."""
    if not isinstance(parameters, dict):
        return {}, ["parameters must be an object {name: value}, null to remove one"]
    out: dict[str, str | None] = {}
    errors = []
    seen = set()
    for name, value in parameters.items():
        if not isinstance(name, str) or not name or name != name.strip() or not name.isprintable():
            errors.append(f"parameter name {name!r}: must be text on one line, without blanks "
                          "around it")
            continue
        if name.lower() in seen:
            errors.append(f"parameter {name!r} is given twice (Altium ignores the case)")
        seen.add(name.lower())
        if value is None:
            out[name] = None
        elif isinstance(value, bool) or not isinstance(value, (str, int, float)):
            errors.append(f"parameter {name!r}: the value must be text, a number or null")
        elif str(value) != str(value).strip() or len(str(value).splitlines()) > 1:
            errors.append(f"parameter {name!r}: a value has one line and no blanks around it")
        else:
            out[name] = str(value)
    return out, errors


def _new_checks_refused() -> list[str]:
    """Why the NEW_CHECKS cannot be set in this Altium; empty when they can."""
    if not altium_install.exe_version(main.altium_bridge.config.altium_exe_path):
        need = ".".join(map(str, harness_tools.MIN_ALTIUM["ERC_NEW_CHECKS"][0]))
        return [" / ".join(repr(erc_modes.KINDS[k][0]) for k in sorted(NEW_CHECKS))
                + f" need Altium {need} or newer, and the version of this one could not be read"]
    return harness_tools.altium_too_old(["ERC_NEW_CHECKS"])


def _values(pairs: list[tuple[str, str]], name: str) -> list[str]:
    return [value for n, value in pairs if n.lower() == name.lower()]


def _read_parameters(path: Path) -> list[tuple[str, str]]:
    """(name, value) of the parameters in the saved file, a name that is there
    twice included; a document's own ones only, "" for one not set ("*")."""
    if path.suffix.lower() in PROJECTS:
        return erc_modes.project_parameters(erc_modes.project_text(path))
    return [(r["Name"], "" if r.get("Text") == "*" else r.get("Text", ""))
            for r in extract_ole_records(path)
            if r.get("RECORD") in ("34", "41") and "OwnerIndex" not in r and r.get("Name")]


def _parameters_written(wanted: dict[str, str | None], before: list[tuple[str, str]],
                        after: list[tuple[str, str]], is_project: bool
                        ) -> tuple[dict[str, dict], list[str]]:
    """{name: {from, to}} and what the saved file does not have as asked."""
    changes, missing = {}, []
    for name, value in wanted.items():
        found = _values(after, name)
        expected = [] if value is None else [value]
        if not is_project:
            # Not set, or not there: the same for a document
            expected = [] if value in (None, "", "*") else [value]
            found = [] if found == [""] else found
        if found != expected:
            missing.append(f"parameter {name}: {', '.join(found) if found else 'not'} in the saved file")
        old = _values(before, name)
        if not is_project and old == [""]:
            old = []
        changes[name] = {"from": old[0] if old else None, "to": found[0] if found else None}
    return changes, missing


def _modes_written(wanted: dict[int, int], before: str, after: str
                   ) -> tuple[dict[str, dict], list[str]]:
    """The same for the report modes."""
    changes, missing = {}, []
    for kind, level in wanted.items():
        name, _, default = erc_modes.KINDS[kind]
        old, new = erc_modes.mode_in_file(before, kind), erc_modes.mode_in_file(after, kind)
        if new != level:
            missing.append(f"check {name}: {_mode_name(new)} in the saved file, "
                           f"not {_mode_name(level)}")
        changes[name] = {"from": _mode_name(default if old is None else old), "to": _mode_name(new)}
    return changes, missing


def _other_changes(asked: dict[str, str | None], modes: dict[int, int],
                   before: list[tuple[str, str]], after: list[tuple[str, str]],
                   text: str, new_text: str) -> list[str]:
    """What the save changed besides the parameters and modes asked for: Altium's
    copy was not what the file had. Not listed: a parameter without a value, a
    mode the file did not have (Altium adds its defaults), a withdrawn check
    (Altium switches it off when it loads a project)."""
    changes = []
    known = {name.lower() for name in asked}
    names = {name.lower(): name for name, _ in [*after, *before] if name.lower() not in known}
    for name in names.values():
        old, new = ([v for v in _values(pairs, name) if v] for pairs in (before, after))
        if sorted(old) != sorted(new):
            changes.append(f"parameter {name}: {', '.join(old) or 'none'} -> "
                           f"{', '.join(new) or 'none'}")
    for kind, (name, _, _) in enumerate(erc_modes.KINDS):
        old_mode = erc_modes.mode_in_file(text, kind)
        new_mode = erc_modes.mode_in_file(new_text, kind)
        if kind in modes or kind in erc_modes.WITHDRAWN or old_mode in (None, new_mode):
            continue
        changes.append(f"check {name}: {_mode_name(old_mode)} -> {_mode_name(new_mode)}")
    return changes


def _mode_name(level: int | None) -> str | None:
    known = level is not None and level < len(erc_modes.LEVELS)
    return erc_modes.LEVELS[level] if known else level


def _checks_off(text: str, harness: bool, wanted: dict[int, int]) -> list[str]:
    """The checks now off: those on by Altium's default, and any this call set."""
    mine = {erc_modes.KINDS[k][0] for k, level in wanted.items() if level == 0}
    return [c["check"] for c in erc_modes.checks_off(text, harness)
            if c["default"] != "no_report" or c["check"] in mine]


@_tool()
async def edit_project_settings(
    ctx: Context,
    file_path: str,
    parameters: dict | None = None,
    check_modes: dict | None = None,
) -> str:
    """
    Set parameters of a project, wiring diagram or layout drawing, and the
    report mode of a project's ERC checks (Project Options > Error Reporting).

    One call edits and saves one file, file_path:
      * a .PrjHar or .PrjPcb: project parameters and check_modes. The project
        must be open in Altium (open_project).
      * a .WirDoc or .LdrDoc: its document parameters (title block: Title,
        Revision, DrawnBy, ...). Its project must be open; a closed document
        is opened and left open. A drawing made from it takes them over at
        its next import.
    Saving would also save what the user changed there, so a project or
    document with unsaved changes in Altium is refused: save it there first.
    Nothing else is saved.

    A check set to no_report reports nothing any more: real errors stay hidden.
    The result names every check now off. Prefer fixing the violation, or a
    No ERC directive on the sheet, and switch a check off only when the user
    wants it.

    Args:
        file_path (str): Full path of the project or document.
        parameters (dict): {name: value}; null removes the parameter. Names
            are matched in any case. A value is one line of text.
        check_modes (dict): Projects only. {check: mode}: the check's name as
            in checks_off and the violations' type of get_erc_violations, e.g.
            {"Unterminated wire": "warning"}; mode is no_report, warning,
            error or fatal. A harness project takes the checks of Wiring
            Diagram and Layout Drawing. Checks that follow the connection
            matrix have no mode of their own.

    Returns:
        str: JSON read back from the saved file: success (false when a value is
             not there, listed in not_written), parameters and check_modes as
             {name: {from, to}}, after check_modes also checks_off [check]
             (switched off in this project, by this call or before), warnings
             (also when the save changed anything else in the file).
             A refused call saves nothing and has error or errors; the text says
             when Altium is left with an unsaved change.
    """
    path = Path(long_path(os.path.abspath(file_path))) if file_path else Path()
    suffix = path.suffix.lower()

    def refused(*errors: str) -> str:
        return json.dumps({"success": False, "file_path": str(path), "errors": list(errors)},
                          indent=2, ensure_ascii=False)

    if suffix not in PROJECTS + DOCUMENTS:
        return refused("file_path must be a .PrjHar, .PrjPcb, .WirDoc or .LdrDoc")
    if not path.is_file():
        return refused("file_path not found")
    if not os.access(path, os.W_OK):
        return refused("the file is read-only")
    if not parameters and not check_modes:
        return refused("nothing to change: give parameters or check_modes")
    is_project, harness = suffix in PROJECTS, suffix == ".prjhar"

    values, errors = _check_parameters(parameters) if parameters else ({}, [])
    modes: dict[int, int] = {}
    if check_modes and not is_project:
        errors.append("check_modes belong to the project: give its .PrjHar or .PrjPcb")
    elif check_modes and not isinstance(check_modes, dict):
        errors.append("check_modes must be an object {check: mode}")
    elif check_modes:
        modes, mode_errors = erc_modes.find_modes(check_modes, harness)
        errors += mode_errors
        if NEW_CHECKS & set(modes):
            errors += _new_checks_refused()
    if errors:
        return refused(*errors)

    layout = None
    warnings = []
    try:
        before = _read_parameters(path)
        text = erc_modes.project_text(path) if is_project else ""
        if suffix == ".ldrdoc":
            layout = parse_ldrdoc(path)
    except Exception as e:  # noqa: BLE001 - any unreadable file is refused
        return refused(f"the file could not be read: {e}")
    if is_project and "design" not in erc_modes.sections(text):
        return refused("the file does not read as a project file")
    if not is_project and (lost := closed_beta_lost_on_save(path)):
        return refused("the document holds objects of a closed-beta feature ("
                       + ", ".join(f"{n} {name}" for name, n in lost.items())
                       + ") that Altium drops when it loads it: any save deletes them")

    line = harness_tools._spec_line
    records = [line("MODE", kind, level) for kind, level in modes.items()]
    for name, value in values.items():
        # For a document also how many the file has: the script refuses when it
        # finds fewer, since it would then add one that is there already
        count = [] if is_project else [len(_values(before, name))]
        if value is not None:
            records.append(line("PARAM", name, value, *count))
        else:
            records.append(line("REMOVE", name, *(["", *count] if count else [])))
    plan = None
    if is_project and None in values.values():
        try:
            plan = parameter_sections.plan(path.read_bytes(), before, values)
        except OSError as e:
            return refused(f"the file could not be read: {e}")
        # One left of what is there twice, in Altium as well
        records += [line("PARAM", name, value) for name, value in plan.merged.items()]
        if plan.first:
            records += [line("HAS", name) for name in plan.names]
            records.append(line("ERASE", plan.first, plan.last))
    result, error = await main._bridge_json(COMMAND, {"file_path": str(path), "records": records})
    if error:
        if plan and (restored := parameter_sections.restore(path, plan)):
            error = f"{error}. {restored}"
        return json.dumps({"success": False, "file_path": str(path), "error": error},
                          indent=2, ensure_ascii=False)

    out: dict[str, Any] = {"success": True, "file_path": str(path)}
    try:
        after = _read_parameters(path)
        new_text = erc_modes.project_text(path) if is_project else ""
    except Exception as e:  # noqa: BLE001 - written, but nothing proves it
        return json.dumps({**out, "success": False,
                           "error": f"Altium saved the file, but it could not be read back: {e}"},
                          indent=2, ensure_ascii=False)
    missing: list[str] = []
    if values:
        out["parameters"], missing = _parameters_written(values, before, after, is_project)
    if modes:
        out["check_modes"], not_set = _modes_written(modes, text, new_text)
        missing += not_set
        out["checks_off"] = _checks_off(new_text, harness, modes)
        silent = [name for name, change in out["check_modes"].items() if change["to"] == "no_report"]
        if silent:
            warnings.append(f"No Report: Altium no longer reports {', '.join(silent)}, so a clean "
                            "result says nothing about them")
    known = dict(values)
    if plan:
        known |= plan.merged
        if len(after) != plan.count:
            reason = plan.reason or result.get("not_erased")
            warnings.append(f"the saved file has {len(after)} parameters instead of {plan.count}: "
                            "Altium leaves the last sections of the file when it has fewer"
                            + (f". They were not erased: {reason}" if reason else ""))
        elif plan.merged:
            warnings.append(f"{', '.join(plan.merged)} was in the file more than once with one "
                            "value: one is left")
    if others := _other_changes(known, modes, before, after, text, new_text):
        warnings.append("the save changed more than was asked: " + "; ".join(others))
    if layout and embedded_models_warning(layout):
        warnings += harness_tools._dropped_models(layout, str(path))
    if missing:
        out.update(success=False, not_written=missing)
    if warnings:
        out["warnings"] = warnings
    return json.dumps(out, indent=2, ensure_ascii=False)
