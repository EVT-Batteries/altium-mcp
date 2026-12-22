"""List the options, licence checks and menu entries that gate Altium features.

    python altium_options.py "<Altium install>" [--filter REGEX | --all] [--json F] [--txt F]
    python altium_options.py --diff old.json new.json

Reads one install and its decompiled tree (decompile_altium.py; --tree when it is
not ~/.altium-mcp/decomp/src/<version>). Nothing is written to Altium or the
registry. The default filter covers harness, multi-board and Draftsman.

Sections of the output:
  options     Advanced Settings registered with DefineFeature: state, default,
              default in the beta programme, server, where they are read (file:line of the
              tree, offset of the string in native DLLs)
  undeclared  names that nothing registers: asked for in C# (then never true), or a native
              string that only looks like an option (a first part options use, e.g. PCB.x)
  features    methods of the product feature interfaces (ISystemFeatures, ...) and callers
  licences    technology sets checked with IsTechnologySetSupported
  kinds       document kinds and extensions (*.ins)
  commands    processes and menu entries (*.rcs) with the code that decides whether they
              show. An entry in no documentation usually sits behind an option.

What a state means (Altium.InternalOptions, InternalOption<T>.GetValue):
  fsPublic, fsOpenBeta   shown in Advanced Settings; the stored value counts
  fsClosedBeta           hidden, and a stored value is IGNORED (the default applies), unless
                         the beta programme is active (beta extension or a licence with the
                         Beta_Features set)
  fsInDev, fsReleased    the same, and it also takes Altium's development mode
Values are stored under HKCU/Software/Altium/<product>/DesignExplorer/Preferences/
InternalOptions/<name> (TypeName, Value), only after a change; --stored adds them.
"""

import argparse
import json
import re
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SERVER = Path(__file__).resolve().parents[4] / "server"
sys.path.insert(0, str(SERVER))

import altium_install  # noqa: E402

DEFAULT_FILTER = (
    r"harness|\bMBS\b|\bMBA|multi-?board|SystemDesign|SystemLevelDesign|draftsman|PcbDrawing"
    r"|DynamicSymbol|GenericComponent|ConnectionTable|cavity"
)
# Native modules that implement or read options; X2.EXE is beside System/. The product
# feature unit is linked into about 170 DLLs, so scanning them all adds no information.
NATIVE = [
    "X2.EXE", "DXPSDK.dll", "EDPSDK.dll", "AdvSch.dll", "Advpcb.dll", "WorkspaceManager.dll",
    "EDesignData.dll", "ItemManager.dll", "UnifiedComponent.dll", "ProjectReleaser.dll",
    "ScriptingSystem.dll",
]
# Product feature method -> the option its native code reads (WorkspaceManager.dll, export
# GetProductFeatures; disassembled in 26.12). The decompiled tree cannot show this link.
FEATURE_OPTIONS = {"ISystemFeatures.HarnessDynamicSymbols": "HarnessDesign.DynamicSymbol"}
GATES = {
    "fsPublic": "Advanced Settings",
    "fsOpenBeta": "Advanced Settings, marked [Open Beta]",
    "fsClosedBeta": "beta programme only: hidden, stored value ignored",
    "fsInDev": "Altium development mode only: hidden, stored value ignored",
    "fsReleased": "fixed to its default: hidden, stored value ignored",
}

STRING = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
ASK = re.compile(r'\b(?:OptionExists|OptionVisible|ReadFeature\w+|ReadBooleanOption)\(\s*"([^"]+)"')
TECHNOLOGY = re.compile(r'\bIsTechnologySetSupported\(\s*"([^"]+)"')
CALL = re.compile(r"\.(\w+)\(\)")
STATE_METHOD = re.compile(r"^\t(?:\w+ )*void (\w+)\([^)\n]*ref bool (\w*[vV]isible)\b[^)\n]*\)\s*$", re.M)
WIDE = re.compile(rb"(?:[\w.\-]\x00){6,}")
ANSI = re.compile(rb"[A-Za-z][\w.\-]{5,}")
RCS = re.compile(
    r"\b(?P<kind>PL|Tree|Link|Separator)\s+(?P<id>[^\s=']+)(?P<attrs>(?:\s+\w+\s*=\s*(?:'[^']*'|\w+))*)"
    r"|\bEnd\b"
)
ATTR = re.compile(r"(\w+)\s*=\s*(?:'([^']*)'|(\w+))")


def split_args(text: str) -> list[str]:
    """Top-level arguments of a C# call whose text starts right after '('."""
    args, depth, start, i = [], 0, 0, 0
    while i < len(text):
        if text[i] == '"' and (m := STRING.match(text, i)):
            i = m.end()
            continue
        if text[i] in "([{":
            depth += 1
        elif text[i] in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif text[i] == "," and depth == 0:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    return [re.sub(r"^\w+:\s*", "", a) for a in [*args, text[start:i].strip()]]


def literal(arg: str) -> str | bool | int | float:
    if arg in ("true", "false"):
        return arg == "true"
    if m := STRING.fullmatch(arg):
        return re.sub(r"\\(.)", r"\1", m.group(1))
    if arg == "string.Empty":
        return ""
    for number in (int, float):
        try:
            return number(arg)
        except ValueError:
            pass
    return arg


def parse_definitions(text: str, where: str) -> dict[str, dict]:
    """Options registered by DefineFeature(name, state, default[, beta], description, ...)."""
    options: dict[str, dict] = {}
    server = ""
    for n, line in enumerate(text.splitlines(), 1):
        if m := re.search(r"\bServerName = (.+);", line):
            server = str(literal(m.group(1)))
        m = re.match(r'(\s*)DefineFeature\((?=")', line)
        if not m:
            continue
        args = split_args(line[m.end():])
        name, state, default = str(literal(args[0])), args[1].split(".")[-1], literal(args[2])
        # a string option takes the overload with a beta default only with all six arguments
        beta = len(args) > 5 if isinstance(default, str) else not args[3].startswith('"')
        options[name] = {
            "state": state,
            "gate": GATES.get(state, "unknown state"),
            "default": default,
            "beta_default": literal(args[3]) if beta else default,
            "description": str(literal(args[4 if beta else 3])),
            "server": server,
            "conditional": len(m.group(1).expandtabs(4)) > 8,  # registered inside an if
            "defined": f"{where}:{n}",
            "read": [],
            "native": {},
        }
    return options


def state_code(text: str, where: str) -> Iterator[tuple[str, dict]]:
    """(command key, code setting `visible`) of the state methods in one C# file."""
    for m in STATE_METHOD.finditer(text):
        end = text.find("\n\t}", m.end())
        body = text[m.end():end]
        lines = [
            " ".join(s.split())
            for s in re.findall(rf"[^;{{}}]*\b{m.group(2)}\s*=[^=][^;]*;", body)
        ]
        key = re.sub(r"^(?:Command_)?GetState_|(?:Command)?State$", "", m.group(1)).lower()
        line = text.count("\n", 0, m.start()) + 1
        yield key, {"at": f"{where}:{line}", "visible": lines or ["unchanged"]}


def scan_tree(tree: Path) -> dict:
    """One pass over the decompiled C#."""
    files = sorted(tree.rglob("*.cs"))
    # nearly all the time goes into opening the files (virus scanner): read in parallel
    with ThreadPoolExecutor(max_workers=16) as pool:
        contents = pool.map(lambda f: f.read_text(encoding="utf-8", errors="replace"), files)
        texts = {f.relative_to(tree).as_posix(): text for f, text in zip(files, contents)}
    options: dict[str, dict] = {}
    features: dict[str, dict] = {}
    for where, text in texts.items():
        if "DefineFeature(" in text:
            options.update(parse_definitions(text, where))
        if "/RT_ProductFeatureInterfaces/I" in where and where.endswith("Features.cs"):
            for method in re.findall(r"^\s+\w+ (\w+)\(\);", text, re.M):
                key = f"{Path(where).stem}.{method}"
                features[key] = {"option": FEATURE_OPTIONS.get(key, ""), "callers": []}
    by_method: dict[str, list[str]] = {}
    for key in features:
        by_method.setdefault(key.split(".")[1], []).append(key)
    undeclared: dict[str, dict] = {}
    licences: dict[str, dict] = {}
    states: dict[str, list[dict]] = {}
    for where, text in texts.items():
        if "/RT_FeatureNames/" in where:
            continue
        if "isible" in text:
            for key, code in state_code(text, where):
                states.setdefault(key, []).append(code)
        for n, line in enumerate(text.splitlines(), 1):
            at = f"{where}:{n}"
            if '"' in line and "DefineFeature(" not in line:
                for name in STRING.findall(line):
                    if name in options:
                        options[name]["read"].append(at)
                for name in ASK.findall(line):
                    if name not in options:
                        undeclared.setdefault(name, {"read": [], "native": {}})["read"].append(at)
                for name in TECHNOLOGY.findall(line):
                    licences.setdefault(name, {"read": [], "native": {}})["read"].append(at)
            for method in CALL.findall(line):
                for key in by_method.get(method, []):
                    features[key]["callers"].append(at)
    return {"options": options, "undeclared": undeclared, "features": features,
            "licences": licences, "states": states}


def scan_native(data: bytes, names: set[str], prefixes: set[str]) -> dict[str, list[str]]:
    """name -> string offsets ('utf16 0x..', 'ansi 0x..') of known names, and of UTF-16 dotted
    names starting like an option (first part in `prefixes`)."""
    found: dict[str, list[str]] = {}
    for m in WIDE.finditer(data):
        name = m.group().decode("utf-16-le")
        head = name.split(".")[0]
        looks = head in prefixes and re.fullmatch(r"\w+(?:\.[A-Z0-9][\w-]*)+", name)
        if name in names or looks:
            found.setdefault(name, []).append(f"utf16 {m.start():#x}")
    for m in ANSI.finditer(data):
        if (name := m.group().decode("ascii")) in names:
            found.setdefault(name, []).append(f"ansi {m.start():#x}")
    return found


def attributes(text: str) -> dict[str, str]:
    return {k.lower(): quoted or bare for k, quoted, bare in ATTR.findall(text)}


def parse_rcs(text: str, file: str) -> tuple[dict[str, dict], list[dict]]:
    """(process launchers by id, menu links with their caption path) of a resource file."""
    launchers: dict[str, dict] = {}
    links: list[dict] = []
    path: list[str | None] = []  # None: an entry that is not a menu
    line, last = 1, 0
    text = re.sub(r"^[ \t]*//.*$", "", text, flags=re.M)
    for m in RCS.finditer(text):
        line += text.count("\n", last, m.start())
        last = m.start()
        if m.group("kind") is None:
            if path:
                path.pop()
            continue
        attrs = attributes(m.group("attrs"))
        at = f"{file}:{line}"
        caption = attrs.get("caption", "").replace("&", "")
        if m.group("kind") == "PL":
            launchers[m.group("id").lower()] = {
                "id": m.group("id"), "command": attrs.get("command", ""), "caption": caption,
                "params": attrs.get("params", ""), "at": at,
            }
        elif m.group("kind") == "Link":
            menu = " > ".join(p for p in path if p)
            links.append({"plid": attrs.get("plid", "").lower(), "menu": menu, "at": at})
        path.append(caption or m.group("id") if m.group("kind") == "Tree" else None)
    return launchers, links


def commands(system: Path, wanted: re.Pattern[str], states: dict[str, list[dict]]) -> dict[str, dict]:
    """Launchers that match by name, or that a matching resource file puts in a menu."""
    launchers: dict[str, dict] = {}
    links: list[dict] = []
    for rcs in sorted(system.glob("*.rcs")):
        found, menu = parse_rcs(rcs.read_text(encoding="cp1252", errors="replace"), rcs.name)
        launchers.update(found)
        links += menu
    menus: dict[str, list[str]] = {}
    for link in links:
        menus.setdefault(link["plid"], []).append(f"{link['menu']} ({link['at']})")
    out = {}
    for plid, launcher in sorted(launchers.items()):
        own = " ".join([launcher["id"], launcher["command"], launcher["caption"], launcher["at"]])
        if wanted.search(own) or any(wanted.search(m) for m in menus.get(plid, [])):
            key = launcher["command"].split(":")[-1].lower()
            every = menus.get(plid, [])
            shown = [m for m in every if wanted.search(m)] or every
            out[launcher["id"]] = {**launcher, "menus": shown, "state": states.get(key, [])}
    return out


def document_kinds(system: Path) -> dict[str, dict]:
    kinds = {}
    for ins in sorted(system.glob("*.ins")):
        text = ins.read_text(encoding="cp1252", errors="replace")
        for block in re.split(r"^\s*EditorWindowKind\b", text, flags=re.M)[1:]:
            attrs = attributes(block)  # its own Name comes first, then those of its editor bars
            if name := re.search(r"\bName\s*=\s*'([^']*)'", block):
                kinds[name.group(1)] = {
                    "extension": attrs.get("newwindowextention", ""),  # Altium's spelling
                    "description": attrs.get("windowkinddescription", ""),
                    "ins": ins.name,
                }
    return kinds


def stored_values(install: Path) -> dict[str, str]:
    """Values the user's registry holds for this install's options (read only)."""
    import winreg

    def subkeys(key: winreg.HKEYType) -> list[str]:
        return [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]

    values: dict[str, str] = {}
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, altium_install.BUILDS_KEY) as builds:
        for product in subkeys(builds):
            with winreg.OpenKey(builds, product) as key:
                if Path(winreg.QueryValueEx(key, "ProgramsInstallPath")[0]) != install:
                    continue
            path = rf"Software\Altium\{product}\DesignExplorer\Preferences\InternalOptions"
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as root:
                    for name in subkeys(root):
                        with winreg.OpenKey(root, name) as key:
                            values[name] = str(winreg.QueryValueEx(key, "Value")[0])
            except FileNotFoundError:
                pass  # nothing changed yet, or an option without a value
    return values


def inventory(install: Path, tree: Path, pattern: str, binaries: list[Path]) -> dict:
    wanted = re.compile(pattern, re.I)
    found = scan_tree(tree)
    options, undeclared, licences = found["options"], found["undeclared"], found["licences"]
    names = set(options) | set(undeclared) | set(licences)
    prefixes = {n.split(".")[0] for n in options if "." in n} - {"System"}
    for binary in binaries:
        for name, at in scan_native(binary.read_bytes(), names, prefixes).items():
            group = next((g for g in (options, licences) if name in g), undeclared)
            group.setdefault(name, {"read": [], "native": {}})["native"][binary.name] = at

    def keep(group: dict[str, dict], *fields: str) -> dict[str, dict]:
        return {
            k: v for k, v in sorted(group.items())
            if wanted.search(" ".join([k, *(str(v.get(f, "")) for f in fields)]))
        }

    system = install / "System"
    return {
        "version": ".".join(map(str, altium_install.exe_version(str(install / "X2.EXE")))),
        "filter": pattern,
        "assemblies": sorted(p.name for p in tree.iterdir() if p.is_dir()),
        "binaries": [b.name for b in binaries],
        "options": keep(options, "description", "server"),
        "undeclared": keep(undeclared),
        "features": keep(found["features"], "option"),
        "licences": keep(licences),
        "kinds": keep(document_kinds(system), "description", "ins"),
        "commands": commands(system, wanted, found["states"]),
    }


def places(entry: dict) -> list[str]:
    lines = [f"    read     {at}" for at in entry["read"]]
    return lines + [f"    native   {dll}: {', '.join(at)}" for dll, at in sorted(entry["native"].items())]


def as_text(data: dict) -> str:
    out = [f"Altium {data['version']}, filter: {data['filter']}", "", "== options"]
    for name, o in data["options"].items():
        beta = "" if o["beta_default"] == o["default"] else f", in the beta programme {o['beta_default']}"
        stored = f", stored {o['stored']}" if "stored" in o else ""
        out += [
            f"{name}  [{o['state']}]  default {o['default']}{beta}{stored}",
            f"    {o['description']}",
            f"    gate     {o['gate']}" + (" (registered on a condition)" if o["conditional"] else ""),
            f"    defined  {o['defined']} (server '{o['server']}')",
            *places(o),
        ]
    out += ["", "== undeclared names (nothing registers them)"]
    for name, o in data["undeclared"].items():
        out += [name, *places(o)]
    out += ["", "== product feature methods"]
    for name, f in data["features"].items():
        out += [f"{name}" + (f"  reads option {f['option']}" if f["option"] else "")]
        out += [f"    called   {at}" for at in f["callers"]]
    out += ["", "== licence technology sets"]
    for name, o in data["licences"].items():
        out += [name, *places(o)]
    out += ["", "== document kinds"]
    out += [f"{k}  .{v['extension']}  {v['description']} ({v['ins']})" for k, v in data["kinds"].items()]
    out += ["", "== commands"]
    for c in data["commands"].values():
        params = f"  params {c['params']}" if c["params"] else ""
        out.append(f"{c['command']}  '{c['caption']}'{params}  {c['at']}")
        out += [f"    menu     {m}" for m in c["menus"]]
        out += [f"    visible  {s['at']}: {' '.join(s['visible'])}" for s in c["state"]]
    return "\n".join(out) + "\n"


def diff(old: dict, new: dict) -> str:
    """Added, removed and changed entries; places (file:line, offsets) are not compared."""
    places = {"read", "native", "callers", "defined", "at", "stored", "gate"}
    out = [f"{old['version']} -> {new['version']}"]
    if old["filter"] != new["filter"]:
        out.append("WARNING: the two files were made with different filters")
    if missing := sorted(set(new["assemblies"]) ^ set(old["assemblies"])):
        out.append(f"WARNING: decompiled in one build only: {', '.join(missing)}")
    for section in ("options", "undeclared", "features", "licences", "kinds", "commands"):
        a, b = old[section], new[section]
        ignored = places | ({"menus", "state"} if section == "commands" else set())
        rows = [f"ADDED    {k}  {b[k].get('state', '') if section == 'options' else ''}".rstrip()
                for k in sorted(set(b) - set(a))]
        rows += [f"REMOVED  {k}" for k in sorted(set(a) - set(b))]
        for k in sorted(set(a) & set(b)):
            changed = [f"{f}: {a[k].get(f)!r} -> {b[k].get(f)!r}" for f in sorted({*a[k], *b[k]} - ignored)
                       if a[k].get(f) != b[k].get(f)]
            if section == "commands":
                before, after = ([s["visible"] for s in x[k]["state"]] for x in (a, b))
                changed += [f"visible: {before} -> {after}"] if before != after else []
                before, after = ([m.rsplit(" (", 1)[0] for m in x[k]["menus"]] for x in (a, b))
                changed += [f"menus: {before} -> {after}"] if before != after else []
            rows += [f"CHANGED  {k}  {'; '.join(changed)}"] if changed else []
        if rows:
            out += ["", f"== {section}", *rows]
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("install", nargs="?", type=Path, help="Altium install folder (holds X2.EXE)")
    ap.add_argument("--tree", type=Path, help="decompiled tree of that build")
    ap.add_argument("--filter", default=DEFAULT_FILTER, metavar="REGEX", help="names to list")
    ap.add_argument("--all", action="store_true", help="list everything")
    ap.add_argument("--binaries", nargs="+", default=NATIVE, help="native modules to search")
    ap.add_argument("--stored", action="store_true", help="add the values stored in the registry")
    ap.add_argument("--json", type=Path, help="write the JSON used by --diff")
    ap.add_argument("--txt", type=Path, help="write the report there instead of printing it")
    ap.add_argument("--diff", nargs=2, type=Path, metavar=("OLD", "NEW"), help="compare two JSON files")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    if args.diff:
        old, new = (json.loads(p.read_text(encoding="utf-8")) for p in args.diff)
        print(diff(old, new), end="")
        return 0
    if not args.install:
        ap.error("an install folder or --diff is needed")
    version = altium_install.exe_version(str(args.install / "X2.EXE"))
    if not version:
        ap.error(f"no readable X2.EXE in {args.install}")
    tree = args.tree or Path.home() / ".altium-mcp/decomp/src" / ".".join(map(str, version[:3]))
    if not tree.is_dir():
        ap.error(f"no decompiled tree {tree}: run decompile_altium.py first")
    binaries = [args.install / b if b.lower() == "x2.exe" else args.install / "System" / b for b in args.binaries]
    for binary in [b for b in binaries if not b.is_file()]:
        print(f"absent: {binary}", file=sys.stderr)
        binaries.remove(binary)
    data = inventory(args.install, tree, "." if args.all else args.filter, binaries)
    if not data["options"]:
        print("no option matches, or Altium.WorkspaceManager.DataModel and Altium.InternalOptions "
              "(DefineFeature) are not decompiled", file=sys.stderr)
    if args.stored:
        for name, value in stored_values(args.install).items():
            if name in data["options"]:
                data["options"][name]["stored"] = value
    if args.json:
        args.json.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    if args.txt:
        args.txt.write_text(as_text(data), encoding="utf-8")
    else:
        print(as_text(data), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
