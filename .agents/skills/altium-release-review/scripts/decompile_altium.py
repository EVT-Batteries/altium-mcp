"""Decompile the Altium assemblies the MCP depends on, for one Altium install.

    python decompile_altium.py "<Altium install>" [group | assembly | glob ...] [--force]
    python decompile_altium.py "<Altium install>" --list ["<regex>"]
    python decompile_altium.py "<Altium install>" --status

Writes C# to ~/.altium-mcp/decomp/src/<X2.EXE version>/<assembly>/, so two
installs can be diffed folder by folder (altium_api_diff.py, diff -r). Without
names, every group of GROUPS is decompiled; an assembly already there is
skipped. An assembly is decompiled into <assembly>.partial and renamed when
ILSpy succeeded, so a failed run never leaves a tree that looks complete, and
--force replaces a tree only by a finished new one.

--list names the managed assemblies of the install whose bytes match a regex
(default: harness and multi-board names) and that are not decompiled yet: run
it on a new build, it finds the assemblies GROUPS does not know. --status
checks the stored trees (no project file, no .cs file, methods ILSpy could not
decompile). --out writes to another root, to compare a tree with a fresh one.

Native DLLs (AdvSch, Advpcb, WorkspaceManager, ScriptingSystem, X2.EXE) cannot
be decompiled; altium_options.py reads their strings.

Needs ILSpy's command line: the NuGet package ilspycmd 9.x unzipped to
~/.altium-mcp/decomp/ilspycmd/pkg (its tools/net8.0/any/ilspycmd.dll runs on an
installed .NET 8+ runtime; 11.x ships per-platform packages instead). Install the
.NET runtime the build targets too (26.12: .NET 10): without it framework types
stay unresolved, and a diff against another build is mostly noise. Draftsman
is an extension: its folder is found from the install's product id under
C:/ProgramData/Altium, or passed with --extension.
"""

import argparse
import fnmatch
import re
import shutil
import struct
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SERVER = Path(__file__).resolve().parents[4] / "server"
sys.path.insert(0, str(SERVER))

import altium_install  # noqa: E402

DECOMP = Path.home() / ".altium-mcp" / "decomp"
ILSPY = DECOMP / "ilspycmd" / "pkg" / "tools" / "net8.0" / "any" / "ilspycmd.dll"
PROGRAM_DATA = Path(r"C:\ProgramData\Altium")

# Names or globs of assemblies (file name without .dll), looked up in System/, its
# subfolders and the Draftsman extension.
GROUPS: dict[str, list[str]] = {
    # Rt_* = the script API; the rest implements projects, ERC and Import Changes
    "interfaces": ["Altium.Edp.Interfaces", "Altium.Edp.Classes", "Altium.Dxp.Interfaces"],
    # wiring diagram, layout drawing, cavity library, Workspace harness items, Properties panel
    "harness": [
        "Altium.Har.*",
        "Altium.Harness*",
        "InteractiveProperties.Providers.Harness.*",
    ],
    # .MbsDoc (SystemDesign, SD) and .MbaDoc (MultiBoardAssembly, MBA)
    "multiboard": [
        "Altium.Designer.SystemDesign*",
        "MultiBoardAssembly*",
        "InteractiveProperties.Providers.SD.*",
        "InteractiveProperties.Providers.MBA.*",
    ],
    "draftsman": ["Altium.Designer.PcbDrawing*"],
    # engine objects, file formats (FileFormatV5), commands, compile, checks
    "sch": [
        "Altium.Sch.*",
        "InteractiveProperties.Providers.SCH.DataModel",
        "InteractiveProperties.Providers.SCH.Contracts",
        "Altium.Comparison.Sch",
    ],
    "workspace": ["Altium.WorkspaceManager.*"],
    # Advanced Settings (internal options), their dialog, the Preferences pages
    "options": [
        "Altium.InternalOptions*",
        "Altium.OptionsPages.Service",
        "Altium.SystemPreferences",
        "Altium.Dxp.Classes",
    ],
}
LIST_REGEX = r"Harness|Altium\.Har\.|MultiBoard|SystemDesign"
ILSPY_ERROR = re.compile(r"Error decompiling|could not be decompiled|/\*Error: ")


def is_managed(dll: Path) -> bool:
    """True when the PE file has a CLI header (a .NET assembly)."""
    with dll.open("rb") as fh:
        head = fh.read(4096)
    try:
        pe = struct.unpack_from("<I", head, 0x3C)[0]
        if head[:2] != b"MZ" or head[pe : pe + 4] != b"PE\0\0":
            return False
        pe32_plus = struct.unpack_from("<H", head, pe + 24)[0] == 0x20B
        clr = pe + 24 + (112 if pe32_plus else 96) + 14 * 8
        return struct.unpack_from("<II", head, clr)[1] > 0
    except struct.error:
        return False


def draftsman_folder(install: Path) -> Path | None:
    """Extensions/Draftsman of the product whose registered install path is `install`."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, altium_install.BUILDS_KEY) as builds:
            for i in range(winreg.QueryInfoKey(builds)[0]):
                product = winreg.EnumKey(builds, i)
                with winreg.OpenKey(builds, product) as key:
                    path = winreg.QueryValueEx(key, "ProgramsInstallPath")[0]
                folder = PROGRAM_DATA / product / "Extensions" / "Draftsman"
                if Path(path) == install and folder.is_dir():
                    return folder
    except (ImportError, OSError):
        pass
    return None


def assemblies(folders: list[Path]) -> dict[str, Path]:
    """name -> DLL for every DLL in the folders; the copy nearest a folder's root wins."""
    found: dict[str, Path] = {}
    for folder in folders:
        for dll in sorted(folder.rglob("*.dll"), key=lambda p: (len(p.parts), str(p))):
            found.setdefault(dll.stem, dll)
    return found


def select(names: list[str], available: dict[str, Path]) -> tuple[list[Path], list[str]]:
    """(DLLs, names that match nothing) for groups, assembly names and globs."""
    patterns = [p for n in names for p in GROUPS.get(n, [n])]
    chosen: dict[str, Path] = {}
    absent = []
    for pattern in patterns:
        hits = [n for n in available if fnmatch.fnmatch(n.lower(), pattern.lower())]
        if not hits:
            absent.append(pattern)
        chosen.update((n, available[n]) for n in hits)
    return [chosen[n] for n in sorted(chosen)], absent


def tree_problem(tree: Path) -> str:
    """Why a decompiled tree is not usable, or '' (ILSpy writes the .csproj last)."""
    if not any(tree.glob("*.csproj")):
        return "no project file: the run was interrupted"
    if next(tree.rglob("*.cs"), None) is None:
        return "no .cs file"
    return ""


def decompile(dll: Path, out_root: Path, refs: list[Path], force: bool) -> str:
    """Decompile one DLL; returns the status line."""
    dst = out_root / dll.stem
    if dst.is_dir() and not force and not tree_problem(dst):
        return f"have    {dst.name}"
    if not is_managed(dll):
        return f"native  {dll.name} (not a .NET assembly)"
    partial = out_root / f"{dll.stem}.partial"
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    log = out_root / f"{dll.stem}.log"
    cmd = ["dotnet", str(ILSPY), "-p", "-o", str(partial)]
    cmd += [a for r in refs for a in ("-r", str(r))] + [str(dll)]
    with log.open("w", encoding="utf-8") as fh:
        code = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, check=False).returncode
    problem = f"ilspycmd exit code {code}" if code else tree_problem(partial)
    if problem:
        return f"FAILED  {dll.stem}: {problem}; see {log}"
    old = out_root / f"{dll.stem}.old"
    if dst.is_dir():
        dst.rename(old)
    partial.rename(dst)
    shutil.rmtree(old, ignore_errors=True)
    return f"ok      {dst.name}"


def status(out_root: Path) -> None:
    for tree in sorted(p for p in out_root.iterdir() if p.is_dir()):
        files = list(tree.rglob("*.cs"))
        errors = sum(
            bool(ILSPY_ERROR.search(f.read_text(encoding="utf-8", errors="replace"))) for f in files
        )
        problem = "leftover of an interrupted run" if tree.suffix == ".partial" else tree_problem(tree)
        note = f"  {errors} file(s) with ILSpy errors" if errors else ""
        print(f"{'BAD' if problem else 'ok':4}{len(files):6} files  {tree.name}  {problem}{note}")


def list_missing(available: dict[str, Path], out_root: Path, regex: str) -> None:
    """Managed assemblies whose metadata or strings match, without a decompiled tree."""
    wanted = re.compile(regex.encode())

    def matches(dll: Path) -> int:
        # without its zero bytes a UTF-16 string reads like an ANSI one
        return len(wanted.findall(dll.read_bytes().replace(b"\0", b""))) if is_managed(dll) else 0

    dlls = [dll for name, dll in sorted(available.items()) if not (out_root / name).is_dir()]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for dll, hits in zip(dlls, pool.map(matches, dlls)):
            if hits:
                print(f"{hits:5} matches  {dll.stat().st_size / 1e6:6.1f} MB  {dll}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("install", type=Path, help="Altium install folder (holds X2.EXE and System/)")
    ap.add_argument("names", nargs="*", help=f"groups ({', '.join(GROUPS)}), assembly names or globs")
    ap.add_argument("--extension", type=Path, help="Draftsman extension folder (default: found)")
    ap.add_argument("--force", action="store_true", help="decompile again, replace finished trees")
    ap.add_argument("--list", nargs="?", const=LIST_REGEX, metavar="REGEX",
                    help="list matching assemblies that are not decompiled")
    ap.add_argument("--status", action="store_true", help="check the stored trees")
    ap.add_argument("--out", type=Path, help="output root (default: decomp/src/<version>)")
    ap.add_argument("--jobs", type=int, default=2, help="assemblies decompiled at once")
    args = ap.parse_intermixed_args()  # names may follow the options

    version = altium_install.exe_version(str(args.install / "X2.EXE"))
    if not version:
        print(f"no readable X2.EXE in {args.install}", file=sys.stderr)
        return 2
    out_root = args.out or DECOMP / "src" / ".".join(map(str, version[:3]))
    if args.status:
        status(out_root)
        return 0
    system = args.install / "System"
    extension = args.extension or draftsman_folder(args.install)
    if not extension:
        print("Draftsman extension not found: pass --extension", file=sys.stderr)
    folders = [system, *([extension] if extension else [])]
    available = assemblies(folders)
    if args.list:
        list_missing(available, out_root, args.list)
        return 0

    if not ILSPY.is_file():
        print(f"ilspycmd not found at {ILSPY}", file=sys.stderr)
        return 2
    dlls, absent = select(args.names or list(GROUPS), available)
    for name in absent:
        print(f"absent  {name}")
    failed = False
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for line in pool.map(lambda dll: decompile(dll, out_root, folders, args.force), dlls):
            failed |= line.startswith("FAILED")
            print(line, flush=True)
    print(f"output: {out_root}")
    return 1 if failed or (absent and args.names) else 0


if __name__ == "__main__":
    sys.exit(main())
