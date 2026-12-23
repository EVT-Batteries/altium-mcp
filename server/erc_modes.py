"""Which checks of a project are switched off (report mode No Report).

Altium reports nothing for a check set to No Report, so a compile that finds
nothing looks the same whether the design is clean or the check is off.
get_erc_violations adds what report() returns to its answers;
edit_project_settings (project_settings.py) looks the checks up by name with
find_modes() and checks the saved file with mode_in_file().

The modes are read from the saved project file: section [Electrical Rules
Check], key Type<kind + 1>, except two kinds stored under a name (KEYS).
Other sections of the file have Type<n> keys too. A key that is missing
(an older file, a kind added since) leaves the check at Altium's default.
Three kinds of a schematic (BY_CONNECTION) ignore their key: Altium takes
their level from [ERC Connection Matrix], one for each pair of what meets.
"""
import codecs
import difflib
import re
from pathlib import Path

from altium_files import read_altium_text

MULTIBOARD_REFUSAL = (
    "Multi-board projects are not checked here: Altium's multi-board "
    "checks run apart from a compile (so a compile would report a false "
    "'no violations') and do not cover Custom Parts. Use "
    "get_multiboard_data: its issues list open and unmatched entries, "
    "stored net name conflicts, harness matching and pin mismatches "
    "and single-device nets."
)

# How the bridge refuses one, before it compiles it (GetERCViolations)
BRIDGE_REFUSAL = "Multi-board project: "

CHECKS = "Electrical Rules Check"
MATRIX = "ERC Connection Matrix"

LEVELS = ("no_report", "warning", "error", "fatal")   # TErrorLevel, the value in the file

# The groups of the Error Reporting tab
DOC = "Documents"
COMP = "Components"
PARAM = "Parameters"
BUS = "Buses"
NET = "Nets"
MISC = "Others"
CONSTRAINT = "Configuration Constraints"
SIGNAL_HARNESS = "Harnesses"
CODE = "Code Symbols"
FSM = "Finite State Machines"
MB_CONN = "Connections"
MB_MATED = "Mated Parts"
WD = "Wiring Diagram"
LD = "Layout Drawing"
ESD = "Electronics System Design"
ESD_I2C = "ESD I2C Interface"
REUSE = "Reuse Blocks"

# Every violation kind in the order of Altium's TErrorKind (26.12): the name and
# group of the Error Reporting tab, and the default level. From the table in
# Altium's WorkspaceManager, which also gives a new project its levels.
KINDS = (
    # 0
    ("Off-grid object", MISC, 1),
    ("Object not completely within sheet boundaries", MISC, 1),
    ("Missing child sheet for sheet symbol", DOC, 2),
    ("Missing sub-Project sheet for component", DOC, 1),
    ("Port not linked to parent sheet symbol", DOC, 2),
    ("Sheet Entry not linked to child sheet", DOC, 2),
    ("Duplicate sheet numbers", DOC, 1),
    ("Unconnected wires", NET, 1),
    ("Unconnected objects in net", NET, 1),
    ("Nets with no driving source", NET, 1),
    # 10
    ("Nets containing floating input pins", NET, 2),
    ("Nets with possible connection problems", NET, 2),
    ("Nets containing multiple similar objects", NET, 2),
    ("Nets with multiple names", NET, 1),
    ("Adding Items from hidden net to net", NET, 1),
    ("Adding hidden net to sheet", NET, 1),
    ("Global Power-Object scope changes", NET, 1),
    ("Net Parameters with no name", NET, 1),
    ("Net Parameters with no value", NET, 1),
    ("Mismatched Bus-Section index ordering", BUS, 1),
    # 20
    ("Mismatched Generics on bus (First Index)", BUS, 1),
    ("Mismatched Generics on bus (Second Index)", BUS, 1),
    ("Mismatched electrical types on bus", BUS, 1),
    ("Bus indices out of range", BUS, 1),
    ("Bus range syntax errors", BUS, 2),
    ("Illegal bus definitions", BUS, 2),
    ("Illegal bus range values", BUS, 2),
    ("Mismatched bus widths", BUS, 1),
    ("Mismatched bus label ordering", BUS, 1),
    ("Mixed generic and numeric bus labeling", BUS, 1),
    # 30
    ("Un-Designated parts requiring annotation", COMP, 1),
    ("Duplicate Part Designators", COMP, 2),
    ("Duplicate Sheet Symbol Names", DOC, 2),
    ("Duplicate Nets", NET, 2),
    ("Components with duplicate pins", COMP, 1),
    ("Sheet Symbol with duplicate entries", COMP, 2),
    ("Sheets containing duplicate ports", NET, 1),
    ("Components containing duplicate sub-parts", COMP, 2),
    ("Mismatched hidden pin connections", COMP, 2),
    ("Mismatched pin visibility", COMP, 2),
    # 40
    ("Same parameter containing different values", PARAM, 0),
    ("Same parameter containing different types", PARAM, 2),
    ("Missing Component Models", COMP, 1),
    ("Models Found in Different Model Locations", COMP, 1),
    ("Missing Component Models in Model Files", COMP, 2),
    ("Duplicate Component Models", COMP, 1),
    ("Missing Component Model Parameters", COMP, 2),
    ("Errors in Component Model Parameters", COMP, 2),
    ("Component Implementations with duplicate pins usage", COMP, 1),
    ("Component Implementations with invalid pin mappings", COMP, 2),
    # 50
    ("Component Implementations with missing pins in sequence", COMP, 1),
    ("Components with duplicate Implementations", COMP, 1),
    ("Unused sub-part in component", COMP, 1),
    ("Extra pin found in component display mode", COMP, 1),
    ("Missing pin found in component display mode", COMP, 1),
    ("Mismatched Bus/Wire object on Wire/Bus", BUS, 2),
    ("Floating net labels", NET, 1),
    ("Floating power objects", NET, 1),
    ("Nets with only one pin", NET, 2),
    ("Signals with no load", NET, 1),
    # 60
    ("Signals with no driver", NET, 2),
    ("Signals with multiple drivers", NET, 2),
    ("Auto-Assigned Ports To Device Pins", NET, 1),
    ("NoError", MISC, 0),
    ("Multiple Top-Level Documents", DOC, 2),
    ("Multiple Configuration Targets", DOC, 3),
    ("Conflicting Constraints", DOC, 2),
    ("Missing Configuration Target", DOC, 2),
    ("Unique Identifiers Errors", DOC, 2),
    ("Missing Positive Net in Differential Pair", NET, 2),
    # 70
    ("Missing Negative Net in Differential Pair", NET, 2),
    ("Same Net used in Multiple Differential Pairs", NET, 2),
    ("Differential Pair Unproperly Connected to Device", NET, 2),
    ("Differential Pair Net Connection Polarity Inversed", NET, 1),
    ("Differential Pair Net Unconnected To Differential Pair Pin", NET, 2),
    ("Constraint Port Without Pin in Configuration", CONSTRAINT, 1),
    ("Constraint Board Not Found in Configuration", CONSTRAINT, 1),
    ("Constraint Connector Creation Failed in Configuration", CONSTRAINT, 1),
    ("Constraint Configuration Has Duplicate Board Instance", CONSTRAINT, 1),
    ("Missing child HDL entity for sheet symbol", DOC, 2),
    # 80
    ("Forbidden OpenBus Link", BUS, 3),
    ("Mismatching Address/Data Widths of OpenBus Ports", BUS, 3),
    ("Conflicting Harness Definition", SIGNAL_HARNESS, 3),
    ("Missing Harness Type on Harness", SIGNAL_HARNESS, 3),
    ("Unknown Harness Type", SIGNAL_HARNESS, 3),
    ("Bus Object on a Harness", NET, 2),
    ("Harness Object on a Wire", NET, 2),
    ("Harness Object on a Bus", NET, 2),
    ("Harness Connector Type Syntax Error", SIGNAL_HARNESS, 1),
    ("Multiple Harness Types on Harness", SIGNAL_HARNESS, 1),
    # 90
    ("Cascaded Interconnects in OpenBus document", BUS, 3),
    ("Arbiter loop in OpenBus document", BUS, 3),
    ("Missing Exported Function in Source File", CODE, 2),
    ("No Exported Functions in Code Symbol", CODE, 2),
    ("Duplicate Code Entry Names in Code Symbol", CODE, 2),
    ("Reserved Names Used in Code Symbol", CODE, 2),
    ("Identifier Case Mismatch Between Code Symbol and Source File", CODE, 2),
    ("HDL Identifier Renamed", DOC, 0),
    ("Ambiguous Device Sheet Path Resolution", DOC, 1),
    ("Sheet Names Clash", DOC, 2),
    # 100
    ("Missing Component Model editor", COMP, 1),
    ("Sheets containing duplicate FSM states", FSM, 2),
    ("No input transitions to FSM state", FSM, 2),
    ("No output transitions from FSM state", FSM, 1),
    ("Multiple transitions between FSM states", FSM, 2),
    ("FSM transition with empty condition", FSM, 2),
    ("No default FSM state specified", FSM, 2),
    ("Unreachable FSM states", FSM, 2),
    ("Unused FSM port", FSM, 1),
    ("Component revision has inapplicable state", COMP, 1),
    # 110
    ("Incorrect link in project variant", MISC, 1),
    ("Component revision is Out of Date", COMP, 1),
    ("Component revision is obsolete", COMP, 1),
    ("Different Net Names", MB_CONN, 2),
    ("Entry Is Empty", MB_MATED, 2),
    ("No Mated Part", MB_MATED, 2),
    ("No Net", MB_CONN, 3),
    ("Unresolved Conflict", MB_CONN, 3),
    ("Circular Document Dependency", DOC, 3),
    ("Unsupported multi-channel alternate item", MISC, 2),
    # 120
    ("Fail to add alternate item", MISC, 3),
    ("External and Schematic Net Names are Unsynchronized", NET, 2),
    ("Component has been deleted", COMP, 1),
    ("Generic Component", COMP, 1),
    ("Floating Directive Object", MISC, 1),
    ("Sheet Symbols with duplicated indexes", COMP, 1),
    ("Duplicated project files", MISC, 1),
    ("Unwired connection", WD, 2),
    ("Unterminated wire", WD, 2),
    ("Electrical mismatch - wire terminated at a wrong pin", WD, 2),
    # 130
    ("Electrical mismatch - shorted nets", WD, 2),
    ("Empty Cable object", WD, 2),
    ("Empty Shield object", WD, 2),
    ("Empty Twist object", WD, 2),
    ("Unconnected Splice object", WD, 2),
    ("Duplicate Designator (WD)", WD, 2),
    ("Unwired shield connection", WD, 2),
    ("Unspecified connector cavities - no part choice for active pins", WD, 1),
    ("Cable with only 1 element", WD, 1),
    ("Shield with only 1 element", WD, 1),
    # 140
    ("Twist with only 1 element", WD, 1),
    ("Splice with only 1 wire", WD, 1),
    ("Wire-net with multiple wire colors", WD, 1),
    ("Unnecessary Splice", WD, 1),
    ("Unnecessary Tap", WD, 1),
    ("Empty Tap object", WD, 1),
    ("No tapped Wire in Tap object", WD, 2),
    ("Orphaned wire - not routed via any bundle", LD, 2),
    ("Orphaned connection point - no wires routed nor objects assigned", LD, 2),
    ("Empty bundle object", LD, 2),
    # 150
    ("Duplicate Designator (LD)", LD, 2),
    ("Unconnected Harness Entry", SIGNAL_HARNESS, 1),
    ("Invalid Connection to a Harness Connector", SIGNAL_HARNESS, 1),
    ("Port with no matching ports", NET, 0),
    ("Functional Block has no implementation", ESD, 0),
    ("Functional Block key components have no implementation", ESD, 0),
    ("Functional Block key components are not properly implemented", ESD, 0),
    ("Interface is not properly implemented", ESD, 0),
    ("I2C Interface has no implementation", ESD_I2C, 0),
    ("I2C Interface implementation has wrong connectivity", ESD_I2C, 0),
    # 160
    ("I2C Interface implementation contains no pull-up resistors", ESD_I2C, 0),
    ("Reuse Block revision has inapplicable state", REUSE, 1),
    ("Reuse Block revision is Out of Date", REUSE, 1),
    ("Direct connection to Reuse Block's object", REUSE, 1),
    ("Mismatched parameters in connected wire segments", WD, 2),
    ("Unused pins in dynamic symbol", WD, 2),
    ("Generic Component Not Replaced With Library Component", WD, 2),
)

# Altium's text of a violation where it differs from the name on the options
# page by more than capitals
VIOLATION_TEXTS = {
    "Component implementation with duplicate pins usage": 48,
    "Multiple harness types on a harness": 89,
    "Missing model editor": 100,
    "Direct connection to Reuse Block''s object": 163,
}

KEYS = {119: "MultiChannelAlternate", 120: "AlternateItemFail"}

# Kinds Altium has withdrawn: it sets them to No Report whenever it loads a
# project and does not show them
WITHDRAWN = {6, 19, 20, 21, 22, 25, 32, 43, 44, 45, 46, 47, 48, 50, 51, 59, 60, 61, 62, 68, 100, 119}
# Kinds nothing in Altium checks any more (OpenBus, HDL), and "NoError"
UNUSED = {63, 80, 81, 90, 91, 97, 112}

# [ERC Connection Matrix]: L<row + 1>=<a letter per column>, N W E F, both in
# this order (TConnectionCode), and what a project without it has
CONNECTIONS = (
    "Input Pin", "IO Pin", "Output Pin", "Open Collector Pin", "Passive Pin", "HiZ Pin",
    "Open Emitter Pin", "Power Pin", "Input Port", "Output Port", "Bidirectional Port",
    "Unspecified Port", "Input Sheet Entry", "Output Sheet Entry", "Bidirectional Sheet Entry",
    "Unspecified Sheet Entry", "Unconnected",
)
DEFAULT_MATRIX = (
    "NNNNNNNNNNNWNNNWW", "NNWNNNNWWWNWNWNWN", "NWEENEEEENEWNEEWN", "NNENNNWEENNWNENWN",
    "NNNNNNNNNNNNNNNNN", "NNENNNNEENNWNENWN", "NNEWNNWEENNWNENWN", "NWEENEENEEENNEENN",
    "NWEENEEEENEWNEEWW", "NWNNNNNENNEWNNEWN", "NNENNNNEEENWNENWN", "WWWWNWWNWWWNWWWNN",
    "NNNNNNNNNNNWNNNWW", "NWEENEEEENEWNEEWW", "NNENNNNEEENWNENWW", "WWWWNWWNWWWNWWWNW",
    "WNNNNNNNWNNNWWWWN",
)
# The cells each of the three kinds asks for: always row <= column, so the
# other half of the matrix has no effect
BY_CONNECTION = {
    8: [(n, 16) for n in range(16)],
    11: [(a, b) for a in range(16) for b in range(a + 1, 16)],
    12: [(n, n) for n in range(16)],
}

HARNESS_GROUPS = {WD, LD}
# Not of a schematic: other project types, and the removed FPGA documents
OTHER_THAN_PCB = {WD, LD, MB_CONN, MB_MATED, CONSTRAINT, CODE, FSM}


def file_key(kind: int) -> str:
    return KEYS.get(kind, f"Type{kind + 1}")


def project_text(path: Path) -> str:
    """The file as Altium decodes it: by its byte order mark, else ANSI."""
    data = path.read_bytes()
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    return read_altium_text(path)


def sections(text: str) -> dict[str, dict[str, str]]:
    """The sections of a project file (names in lower case) as Altium reads
    them: the first of two equal keys counts, and a section may be split."""
    found: dict[str, dict[str, str]] = {}
    keys: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            keys = found.setdefault(line[1:-1].lower(), {})
        elif "=" in line:
            key, value = line.split("=", 1)
            keys.setdefault(key.strip(), value.strip())
    return found


def _level(value: str | None, default: int) -> int:
    try:
        level = int(value or "")
    except ValueError:
        return default
    return level if level >= 0 else default


def applies(kind: int, harness: bool) -> bool:
    """Whether Altium has the check for a harness project (or else a board)."""
    group = KINDS[kind][1]
    return group in HARNESS_GROUPS if harness else group not in OTHER_THAN_PCB


def find_modes(wanted: dict, harness: bool) -> tuple[dict[int, int], list[str]]:
    """{kind: level} for {check name: level name} (names in any case, or a
    violation's text), and why the others cannot be set."""
    kinds = {name.lower(): kind for kind, (name, _, _) in enumerate(KINDS)}
    usable = {name: kind for name, kind in kinds.items()
              if applies(kind, harness) and kind not in WITHDRAWN | UNUSED | set(BY_CONNECTION)}
    project = "a harness project" if harness else "a board project"
    modes: dict[int, int] = {}
    errors = []
    kinds |= {text.lower(): kind for text, kind in VIOLATION_TEXTS.items()}
    for check, level in wanted.items():
        kind = kinds.get(str(check).strip().lower())
        if kind is None:
            close = [repr(KINDS[usable[n]][0]) for n in
                     difflib.get_close_matches(str(check).strip().lower(), usable, n=3)]
            errors.append(f"no check is named {check!r}" + (
                f"; close: {', '.join(close)}" if close else
                " (names as in Project Options > Error Reporting)"))
            continue
        name, group, _ = KINDS[kind]
        if not applies(kind, harness):
            errors.append(f"{name!r} is a check of the group {group}: Altium does not run it "
                          f"in {project}")
        elif kind in BY_CONNECTION:
            errors.append(f"{name!r} has no mode of its own: Altium takes it from the "
                          "connection matrix (Project Options > Connection Matrix)")
        elif kind in WITHDRAWN | UNUSED:
            errors.append(f"{name!r} is withdrawn: Altium no longer runs this check")
        elif level not in LEVELS:
            errors.append(f"{name!r}: the mode must be one of {', '.join(LEVELS)}, not {level!r}")
        elif kind in modes:
            errors.append(f"{name!r} is given twice")
        else:
            modes[kind] = LEVELS.index(level)
    return modes, errors


def mode_in_file(text: str, kind: int) -> int | None:
    """The level of a check as the text of a project file has it; None when
    the key is missing or unreadable (Altium then takes KINDS' default)."""
    level = _level(sections(text).get(CHECKS.lower(), {}).get(file_key(kind)), -1)
    return level if level >= 0 else None


def project_parameters(text: str) -> list[tuple[str, str]]:
    """(name, value) of every parameter in the text of a project file, a name
    that is there twice included."""
    return [(keys["Name"], keys.get("Value", "")) for section, keys in sections(text).items()
            if re.fullmatch(r"parameter\d+", section) and keys.get("Name")]


def _silent_cells(text: str) -> dict[int, list[tuple[int, int]]]:
    """For each kind of BY_CONNECTION its cells that are No Report. A row or
    letter Altium cannot read counts as its default."""
    rows = sections(text).get(MATRIX.lower(), {})

    def silent(cell: tuple[int, int]) -> bool:
        a, b = cell
        letter = rows.get(f"L{a + 1}", "")[b:b + 1]
        return (letter if letter and letter in "NWEF" else DEFAULT_MATRIX[a][b]) == "N"
    return {kind: [c for c in cells if silent(c)] for kind, cells in BY_CONNECTION.items()}


def connections_off(text: str) -> list[str]:
    """The pairs of the connection matrix of a .PrjPcb that are No Report and
    are not by Altium's default. Those of a kind that is off altogether are
    left out: checks_off has the kind."""
    return [f"{CONNECTIONS[a]} / {CONNECTIONS[b]}"
            for kind, silent in _silent_cells(text).items() if len(silent) < len(BY_CONNECTION[kind])
            for a, b in silent if DEFAULT_MATRIX[a][b] != "N"]


def checks_off(text: str, harness: bool) -> list[dict]:
    """The checks set to No Report in the text of a .PrjHar or .PrjPcb: those
    someone switched off first, then those off by Altium's default."""
    found = sections(text)
    modes = found.get(CHECKS.lower(), {})
    silent = _silent_cells(text)
    off = []
    for kind, (name, group, default) in enumerate(KINDS):
        if not applies(kind, harness) or kind in WITHDRAWN or kind in UNUSED:
            continue
        if kind in BY_CONNECTION:
            if len(silent[kind]) == len(BY_CONNECTION[kind]):
                off.append({"check": name, "group": group, "key": MATRIX, "default": "by connection"})
        elif _level(modes.get(file_key(kind)), default) == 0:
            off.append({"check": name, "group": group, "key": file_key(kind),
                        "default": LEVELS[default]})
    # A kind of a newer Altium: without a name, but not passed over in silence
    for key, value in modes.items():
        number = key[4:]
        if key.startswith("Type") and number.isdigit() and int(number) > len(KINDS) \
                and _level(value, 1) == 0:
            off.append({"check": f"{key} (not known to this server)", "group": "unknown",
                        "key": key, "default": "unknown"})
    if not harness:
        # Checks of the company's Workspace, "<name>|<level>"; only boards have them
        for key, value in found.get("custom electrical rules check", {}).items():
            name, _, level = value.rpartition("|")
            if name and _level(level, 1) == 0:
                off.append({"check": name.strip('"'), "group": "Custom Checks", "key": key,
                            "default": "unknown"})
    return sorted(off, key=lambda c: c["default"] == "no_report")


def _missing_sections(text: str, harness: bool) -> list[str]:
    """The sections with report modes that the file lacks or has empty."""
    found = sections(text)
    wanted = {CHECKS: r"Type\d+"} if harness else {CHECKS: r"Type\d+", MATRIX: r"L\d+"}
    return [f"[{name}]" for name, key in wanted.items()
            if not any(re.fullmatch(key, k) for k in found.get(name.lower(), {}))]


def _unknown(why: str) -> dict:
    return {"checks_off": None, "checks_off_note":
            f"The report modes are not known, so checks may be switched off: {why}"}


def report(project_path: str | Path, altium_total: int | None,
           project_unsaved: bool | None = None, own_checks: bool = False) -> dict:
    """checks_off for an ERC answer and, when there is something to say,
    connections_off and checks_off_note. altium_total is the number of
    violations Altium found (None: it was not asked), project_unsaved whether
    the project has unsaved changes there (None: unknown), own_checks whether
    the answer also lists this server's own checks of the saved files.
    checks_off is None when the modes are unknown."""
    path = Path(project_path)
    if path.suffix.lower() not in (".prjhar", ".prjpcb"):
        return _unknown("no project file to read them from")
    harness = path.suffix.lower() == ".prjhar"
    try:
        text = project_text(path)
    except OSError as e:
        return _unknown(str(e))
    if "design" not in sections(text):
        return _unknown(f"{path.name} does not read as a project file")
    off = checks_off(text, harness)
    pairs = [] if harness else connections_off(text)
    # Those off by Altium's default are in the list only: they are off in every project
    switched = sum(c["default"] != "no_report" for c in off)
    notes = []
    if altium_total == 0 and (switched or pairs):
        what = [f"{switched} of the checks that are on by default"] if switched else []
        if pairs:
            what.append(f"{len(pairs)} pair{'s' * (len(pairs) > 1)} of the connection matrix "
                        "(connections_off)")
        notes.append(f"Altium found no violations, but this project sets {' and '.join(what)} to "
                     "No Report: it reports nothing for those.")
    if off and own_checks:
        notes.append("checks_off concerns Altium's checks (altium_erc). The violations at the "
                     "top come from this server's own checks, which no report mode switches off.")
    missing = _missing_sections(text, harness)
    if missing:
        notes.append(f"The project file has no report modes in {' and '.join(missing)}: "
                     "Altium's defaults are assumed there.")
    if project_unsaved:
        notes.append("The project has unsaved changes in Altium: checks_off is from the saved "
                     "file and may differ from the modes Altium used.")
    return {"checks_off": off, **({"connections_off": pairs} if pairs else {}),
            **({"checks_off_note": " ".join(notes)} if notes else {})}
