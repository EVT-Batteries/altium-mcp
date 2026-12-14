"""Decompile the Altium assemblies the MCP depends on, for one Altium install.

    python decompile_altium.py "<Altium install folder>" [assembly ...]

Writes C# to ~/.altium-mcp/decomp/src/<X2.EXE version>/<assembly>/ (an assembly
already there is skipped), so two installs can be diffed folder by folder
(references/altium-upgrade.md). Needs ILSpy's command line: the NuGet package
ilspycmd 9.x unzipped to ~/.altium-mcp/decomp/ilspycmd/pkg (its
tools/net8.0/any/ilspycmd.dll runs on an installed .NET 8+ runtime; 11.x ships
per-platform packages instead). Draftsman lives in an extension folder under
C:/ProgramData/Altium/<product>/Extensions/Draftsman: pass that folder with
--extension to decompile Altium.Designer.PcbDrawing too.
"""

import argparse
import subprocess
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parents[4] / "server"
sys.path.insert(0, str(SERVER))

import altium_install  # noqa: E402

DECOMP = Path.home() / ".altium-mcp" / "decomp"
ILSPY = DECOMP / "ilspycmd" / "pkg" / "tools" / "net8.0" / "any" / "ilspycmd.dll"
DEFAULT_ASSEMBLIES = [
    "Altium.Edp.Interfaces",  # Rt_* = the script API
    "Altium.Sch.DataModel",  # engine objects, file formats (FileFormatV5)
    "Altium.Sch.Core",
    "Altium.Har.Core",  # wiring -> layout sync, bundle content
    "Altium.Har.Base",
    "Altium.Har.LayoutDrawing",
    "Altium.Har.WiringDiagram",
    "Altium.Har.Validation",
    "InteractiveProperties.Providers.Harness.DataModel",  # the Properties panel
    "Altium.Designer.SystemDesign",  # multi-board schematic
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("install", help="Altium install folder (holds X2.EXE and System/)")
    ap.add_argument("assemblies", nargs="*", default=DEFAULT_ASSEMBLIES)
    ap.add_argument("--extension", help="Draftsman extension folder (Altium.Designer.PcbDrawing)")
    args = ap.parse_args()

    if not ILSPY.is_file():
        print(f"ilspycmd not found at {ILSPY}", file=sys.stderr)
        return 2
    install = Path(args.install)
    version = altium_install.exe_version(str(install / "X2.EXE"))
    if not version:
        print(f"no readable X2.EXE in {install}", file=sys.stderr)
        return 2
    system = install / "System"
    out_root = DECOMP / "src" / ".".join(map(str, version[:3]))
    jobs = [(system / f"{a}.dll", [system]) for a in args.assemblies]
    if args.extension:
        ext = Path(args.extension)
        jobs.append((ext / "Altium.Designer.PcbDrawing.dll", [system, ext]))
    for dll, refs in jobs:
        dst = out_root / dll.stem
        if not dll.is_file():
            print(f"absent  {dll.name}")
            continue
        if dst.is_dir():
            print(f"have    {dst}")
            continue
        dst.mkdir(parents=True)
        cmd = ["dotnet", str(ILSPY), "-p", "-o", str(dst), *[a for r in refs for a in ("-r", str(r))], str(dll)]
        log = dst.with_suffix(".log")
        with log.open("w", encoding="utf-8") as fh:
            done = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, check=False)
        print(f"{'ok' if done.returncode == 0 else 'FAILED'}      {dst}")
    print(f"output: {out_root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
