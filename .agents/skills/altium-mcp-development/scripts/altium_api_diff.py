"""Diff Altium's script API between two versions and flag what the bridge uses.

    python altium_api_diff.py <old>/Altium.Edp.Interfaces <new>/Altium.Edp.Interfaces [pas dir]

Both arguments are decompiled Altium.Edp.Interfaces trees
(decompile_altium.py). Compares every interface of the script-facing
namespaces (folders RT_* / Rt_*) member by member and prints REMOVED, CHANGED
(signature) and ADDED members; a removed or changed member whose name occurs
in the Pascal of the bridge (default: server/AltiumScript of this checkout) is
prefixed USED-BY-MCP. Name matching is textual: check each hit in the code.
"""

import re
import sys
from pathlib import Path

PAS_DEFAULT = Path(__file__).resolve().parents[4] / "server" / "AltiumScript"
MEMBER = re.compile(r"^\s+(?:new\s+)?([\w<>\[\],\. ?]+?)\s+(\w+)\s*(\(([^)]*)\))?\s*(?:;|\{)")


def members(root: Path) -> dict[str, dict[str, str]]:
    """interface ('Rt_Schematic.ISch_Wire') -> member name -> signature(s)."""
    out: dict[str, dict[str, str]] = {}
    for cs in root.rglob("*.cs"):
        rel = cs.relative_to(root).parts
        if not rel or not rel[0].lower().startswith("rt_"):
            continue
        text = cs.read_text(encoding="utf-8", errors="replace")
        found = re.search(r"\binterface\s+(\w+)", text)
        if not found:
            continue
        sigs: dict[str, str] = {}
        for line in text[found.end():].splitlines():
            m = MEMBER.match(line)
            if m and m.group(2) not in ("get", "set", "return"):
                sig = " ".join(line.strip().split())
                sigs[m.group(2)] = f"{sigs[m.group(2)]} | {sig}" if m.group(2) in sigs else sig
        out[f"{rel[0]}.{found.group(1)}"] = sigs
    return out


def main(old_dir: str, new_dir: str, pas_dir: str | None = None) -> None:
    old, new = members(Path(old_dir)), members(Path(new_dir))
    pas = Path(pas_dir) if pas_dir else PAS_DEFAULT
    used = set(re.findall(r"\b\w+\b", "\n".join(
        p.read_text(encoding="utf-8", errors="replace") for p in pas.rglob("*.pas"))))
    print(f"interfaces: {len(old)} -> {len(new)}")
    print("REMOVED interfaces:", sorted(set(old) - set(new)))
    print("ADDED interfaces:", sorted(set(new) - set(old)))
    for iface in sorted(set(old) & set(new)):
        o, n = old[iface], new[iface]
        rows = [("REMOVED", m, o[m]) for m in sorted(set(o) - set(n))]
        rows += [("CHANGED", m, f"{o[m]}  ==>  {n[m]}") for m in sorted(set(o) & set(n)) if o[m] != n[m]]
        rows += [("ADDED", m, n[m]) for m in sorted(set(n) - set(o))]
        for kind, name, sig in rows:
            flag = "USED-BY-MCP " if kind != "ADDED" and name in used else ""
            print(f"{flag}{kind} {iface}.{name}: {sig}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    main(*sys.argv[1:4])
