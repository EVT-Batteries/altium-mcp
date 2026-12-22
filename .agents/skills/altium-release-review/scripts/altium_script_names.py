"""List the names Altium's script engine (System/ScriptingSystem.dll) registers for DelphiScript.

    python altium_script_names.py check "<source>" NAME...      registered or not, where, signature
    python altium_script_names.py used  "<source>" "<folder>"   members the .pas files call that
                                                                are not registered (exit 1 if any)
    python altium_script_names.py dump  "<source>" out.json
    python altium_script_names.py diff  "<old>" "<new>"

<source> is an Altium install folder, a ScriptingSystem.dll or a JSON file written by dump.
NAME is a member or global (DM_Compare), Interface.Member (ISch_HarnessWire.SetState_Color,
inherited members count) or an interface name. Case is ignored, as in DelphiScript.

How the names are stored (Delphi x64 code): one call per member passes the owner (the
interface's GUID, or a class), the name as a UTF-16 literal and the type information of the
method, so owner and signature are readable. Properties pass name, getter, setter and type.
Global functions, objects, constants and type names stand in pointer tables in .data; these
have no readable signature. Record fields (TPolySegment.vx) and published properties
(TOpenDialog.FilterIndex) are not registered: the engine takes them from Delphi's run-time
type information, which is reported as "type information" (weaker, owner not given).

Shows:   an ABSENT interface member is not known to the engine, whatever Rt_* declares.
         A member registered for ANOTHER interface only says nothing for yours.
Does not show:  that a registered call works, that the object can be reached or supports the
         interface, that it runs without a dialog, or that a type name can be used in a `var`
         (interface names are mostly not in the table, and scripts declare variables of them).
         A "global" is a string in a table: nearly always a script name, not certainly. A few
         built-in functions (Inc, Ord, Trunc) show as "only a text".
`used` compares bare member names: it does not infer the type of the variable, so a member of
the wrong interface passes. Standalone names without any trace are listed as a hint only.
"""

import argparse
import json
import re
import struct
import sys
from bisect import bisect_right
from pathlib import Path

DLL = Path("System/ScriptingSystem.dll")
LITERAL = re.compile(rb"\xb0\x04\x02\x00\xff\xff\xff\xff(..)\x00\x00", re.S)
IDENT = re.compile(r"[A-Za-z_]\w*")
LEA_RDX = re.compile(rb"\x48\x8d\x15(....)", re.S)
INTERFACE = re.compile(rb"\x0f([\x02-\xff])(?=[A-Za-z_])")
# record field: type, offset, visibility, name, no attributes
FIELD = re.compile(rb"(?<=\x00\x00\x00\x00\x02)([\x01-\x40])(?=[A-Za-z_])")
# published property without an index: ... index, default, position, name
PUBLISHED = re.compile(rb"\x00\x00\x00\x80.{6}([\x01-\x40])(?=[A-Za-z_])", re.S)
WINDOW = 110  # bytes from the name to the end of the registration call
KEYWORDS = set(
    "and array as begin case const div do downto else end except false finally for function goto "
    "if in is label mod nil not of on or out packed procedure program raise record repeat result "
    "self set shl shr string then to true try type unit until uses var while with xor "
    "break continue exit".split()
)


class Image:
    """A 64-bit PE file: conversion between file offsets and addresses."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        pe = struct.unpack_from("<I", data, 0x3C)[0] if data[:2] == b"MZ" else -1
        if pe < 0 or data[pe : pe + 4] != b"PE\0\0" or data[pe + 24 : pe + 26] != b"\x0b\x02":
            raise ValueError("not a 64-bit Windows DLL")
        count, optional = struct.unpack_from("<H12xH", data, pe + 6)
        self.base: int = struct.unpack_from("<Q", data, pe + 48)[0]
        self.sections: list[tuple[str, int, int, int]] = []  # name, rva, file offset, size
        for i in range(count):
            at = pe + 24 + optional + 40 * i
            size, rva, raw_size, raw = struct.unpack_from("<4I", data, at + 8)
            name = data[at : at + 8].rstrip(b"\0").decode("latin-1")
            self.sections.append((name, rva, raw, min(size, raw_size)))
        self.sections.sort(key=lambda s: s[1])
        self._rvas = [s[1] for s in self.sections]

    def offset(self, address: int) -> int | None:
        """File offset of a virtual address (image base included)."""
        rva = address - self.base
        i = bisect_right(self._rvas, rva) - 1
        if i < 0:
            return None
        _, start, raw, size = self.sections[i]
        return raw + rva - start if rva - start < size else None

    def address(self, offset: int) -> int:
        for _, start, raw, size in self.sections:
            if raw <= offset < raw + size:
                return self.base + start + offset - raw
        raise ValueError(f"offset {offset:#x} is in no section")

    def section(self, name: str) -> tuple[int, int]:
        """(start, end) file offsets."""
        for section, _, raw, size in self.sections:
            if section == name:
                return raw, raw + size
        raise ValueError(f"no {name} section")

    def pointer(self, offset: int | None) -> int | None:
        """File offset a stored 8-byte address points to."""
        if offset is None or offset + 8 > len(self.data) or offset < 0:
            return None
        return self.offset(struct.unpack_from("<Q", self.data, offset)[0])

    def relative(self, at: int, displacement: int, length: int) -> int | None:
        """Target of a RIP-relative operand of the instruction at file offset `at`."""
        value = struct.unpack_from("<i", self.data, at + displacement)[0]
        return self.offset(self.address(at) + length + value)

    def short(self, offset: int) -> tuple[str, int]:
        """Pascal ShortString at offset -> (text, offset after it)."""
        end = offset + 1 + self.data[offset]
        return self.data[offset + 1 : end].decode("latin-1"), end


def literals(image: Image) -> dict[int, str]:
    """{file offset of the first character: text} of the UTF-16 literals that are identifiers."""
    found = {}
    for m in LITERAL.finditer(image.data):
        size = struct.unpack("<H", m.group(1))[0]
        raw = image.data[m.end() : m.end() + 2 * size + 2]
        if size and raw.endswith(b"\0\0"):
            text = raw[:-2].decode("utf-16le", "replace")
            if text.isascii() and IDENT.fullmatch(text):
                found[m.end()] = text
    return found


def interfaces(image: Image) -> tuple[dict[bytes, str], dict[str, str]]:
    """Run-time type information: ({GUID: interface}, {interface: parent})."""
    guids: dict[bytes, str] = {}
    parents: dict[str, str] = {}
    data = image.data
    for m in INTERFACE.finditer(data):
        name, at = image.short(m.start() + 1)
        if not IDENT.fullmatch(name) or at + 26 > len(data):
            continue
        guid = data[at + 9 : at + 25]
        unit, _ = image.short(at + 25)
        if not re.fullmatch(r"[A-Za-z_][\w.]*", unit) or guid == bytes(16):
            continue
        guids.setdefault(guid, name)
        parent = image.pointer(image.pointer(at))
        if parent is not None and data[parent] == 0x0F:
            parents.setdefault(name, image.short(parent + 1)[0])
    return guids, parents


def type_information(image: Image) -> dict[str, int]:
    """{name: file offset} of record fields and published properties."""
    found: dict[str, int] = {}
    data = image.data
    for pattern, back in ((FIELD, 17), (PUBLISHED, 42)):
        for m in pattern.finditer(data):
            at = m.start(1)
            name, end = image.short(at)
            if not name.isascii() or not IDENT.fullmatch(name) or image.pointer(at - back) is None:
                continue
            if pattern is FIELD and data[end : end + 2] != b"\x02\0":
                continue
            found.setdefault(name, at)
    return found


def signature(image: Image, cell: int | None) -> str | None:
    """'(AName: Type): Result' from the method type a pointer cell names."""
    at = image.pointer(cell)
    if at is None or image.data[at] != 8:  # tkMethod
        return None
    _, at = image.short(at + 1)
    function, count = image.data[at], image.data[at + 1]
    at += 2
    parts = []
    for _ in range(count):
        flags = image.data[at]
        name, at = image.short(at + 1)
        kind, at = image.short(at)
        prefix = "var " if flags & 1 else "out " if flags & 32 else ""
        parts.append(f"{prefix}{name}: {kind}")
    text = f"({'; '.join(parts)})"
    return f"{text}: {image.short(at)[0]}" if function == 1 else text


def class_name(image: Image, cell: int | None) -> str | None:
    """Class whose reference a pointer cell holds (vmtClassName is at -0x88 on x64)."""
    vmt = image.pointer(cell)
    at = image.pointer(vmt - 0x88) if vmt is not None else None
    name = image.short(at)[0] if at is not None else ""
    return name if IDENT.fullmatch(name) else None


def file_version(data: bytes) -> str:
    at = data.find(struct.pack("<II", 0xFEEF04BD, 0x10000))
    if at < 0:
        return "unknown"
    high, low = struct.unpack_from("<II", data, at + 8)
    return f"{high >> 16}.{high & 0xFFFF}.{low >> 16}.{low & 0xFFFF}"


def scan(data: bytes) -> dict:
    """The names in a ScriptingSystem.dll, in the form dump writes."""
    image = Image(data)
    texts = literals(image)
    guids, parents = interfaces(image)
    members: list[dict] = []
    start, end = image.section(".text")

    def text_at(at: int, displacement: int = 3) -> tuple[int, str] | None:
        target = image.relative(at, displacement, displacement + 4)
        return (target, texts[target]) if target in texts else None

    for m in LEA_RDX.finditer(data, start, end):
        at = m.start()
        name = text_at(at)
        if not name:
            continue
        code = data[at + 7 : at + 7 + WINDOW]
        before = data[at - 7 : at - 4]
        cell = image.relative(at - 7, 3, 7) if before in (b"\x48\x8d\x0d", b"\x48\x8b\x0d") else None
        if before == b"\x48\x8d\x0d" and cell is not None:
            guid = data[cell : cell + 16]
            owner = guids.get(guid) or "{" + guid.hex() + "}"
        elif before == b"\x48\x8b\x0d" and class_name(image, cell):
            owner = str(class_name(image, cell))
        elif data[at - 3 : at] == b"\x48\x33\xc9":
            owner = ""  # a global function: no owner
        else:
            continue
        entry = {"name": name[1], "owner": owner, "at": name[0], "kind": "", "type": ""}
        names = [entry]
        indexed = code.startswith(b"\x41\xc7\xc0")  # then the accessors and the type use one form
        for i in range(0, len(code) - 7):
            op = code[i : i + 3]
            here = at + 7 + i
            if op in (b"\x4c\x8b\x05", b"\x4c\x8b\x0d") and not entry["kind"]:
                if found := signature(image, image.relative(here, 3, 7)):
                    entry.update(kind="method" if owner else "function", type=found)
                    break
            elif op in (b"\x4c\x8d\x05", b"\x4c\x8d\x0d") and (accessor := text_at(here)):
                names.append(dict(entry, name=accessor[1], at=accessor[0], kind="accessor"))
            elif op == b"\x48\x8d\x05" and (text := text_at(here)):
                if indexed:
                    names.append(dict(entry, name=text[1], at=text[0], kind="accessor"))
                    continue
                entry.update(kind="property", type=text[1])
                break
            elif op in (b"\x48\x8d\x15", b"\x48\x8d\x0d", b"\x48\x8b\x0d"):  # the next one
                break
        if indexed and len(names) > 1:
            entry.update(kind="property", type=f"[] {names.pop()['name']}")
        if not entry["kind"]:
            continue
        for n in names:
            n["type"] = entry["type"]
            members.append(n)

    globals_: dict[str, int] = {}
    start, end = image.section(".data")
    for (value,), at in zip(
        struct.iter_unpack("<Q", data[start : start + (end - start) // 8 * 8]),
        range(start, end, 8),
        strict=False,
    ):
        target = image.offset(value) if value > image.base else None
        if target in texts:
            globals_.setdefault(texts[target], target)
    known = {e["name"] for e in members} | globals_.keys()
    rest = {text: at for at, text in sorted(texts.items(), reverse=True) if text not in known}
    unique = {(e["name"], e["owner"], e["kind"], e["type"]): e for e in reversed(members)}
    return {
        "format": 1,
        "version": file_version(data),
        "members": sorted(unique.values(), key=lambda e: (e["name"].lower(), e["owner"], e["kind"])),
        "globals": dict(sorted(globals_.items())),
        "parents": dict(sorted(parents.items())),
        "interfaces": sorted(set(guids.values())),
        "type_information": dict(sorted(type_information(image).items())),
        "text_only": dict(sorted(rest.items())),
    }


def load(source: Path) -> dict:
    if source.suffix.lower() == ".json":
        names = json.loads(source.read_text(encoding="utf-8"))
        if names.get("format") != 1:
            raise ValueError(f"{source}: not a dump of this script")
        return names
    dll = source / DLL if source.is_dir() else source
    if not dll.is_file():
        raise ValueError(f"{dll} not found")
    names = scan(dll.read_bytes())
    program = dll.parent.parent / "X2.EXE"  # the DLL itself carries no useful version
    if program.is_file():
        names["version"] = file_version(program.read_bytes())
    if not names["members"]:
        raise ValueError(f"{dll}: no registration found; the storage format may have changed")
    return names


class Names:
    """Lookup, without case."""

    def __init__(self, dump: dict) -> None:
        self.dump = dump
        self.members: dict[str, list[dict]] = {}
        for entry in dump["members"]:
            self.members.setdefault(entry["name"].lower(), []).append(entry)
        self.globals = {n.lower(): (n, at) for n, at in dump["globals"].items()}
        self.interfaces = {n.lower(): n for n in dump["interfaces"]}
        self.parents = {n.lower(): p for n, p in dump["parents"].items()}
        self.text_only = {n.lower(): at for n, at in dump["text_only"].items()}
        self.owners = {e["owner"].lower() for e in dump["members"]}
        self.typed = {n.lower(): at for n, at in dump["type_information"].items()}

    def trace(self, name: str) -> bool:
        """Whether a standalone name occurs in any form."""
        places = (self.members, self.globals, self.interfaces, self.owners, self.text_only)
        return any(name.lower() in place for place in places)

    def ancestry(self, owner: str) -> list[str]:
        chain = [owner]
        while (parent := self.parents.get(chain[-1].lower())) and parent not in chain:
            chain.append(parent)
        return chain

    def check(self, name: str) -> tuple[str, list[str]]:
        """(registered / type information / interface / ABSENT, report lines)."""
        owner, _, member = name.rpartition(".")
        found = self.members.get(member.lower(), [])
        if owner:
            chain = [o.lower() for o in self.ancestry(owner)]
            own = [e for e in found if e["owner"].lower() in chain]
            if not own:
                other = sorted({e["owner"] or "(global)" for e in found})
                note = f"; the name is registered for {', '.join(other)}" if other else ""
                known = owner.lower() in self.interfaces or owner.lower() in self.owners
                return "ABSENT", [f"NOT for {owner}{'' if known else ' (unknown owner)'}{note}"]
            found = own
        lines = [
            f"{e['kind']} {e['owner'] + '.' if e['owner'] else ''}{e['name']}"
            f"{'' if e['type'].startswith('(') else ': '}{e['type']}  @{e['at']:#x}"
            for e in found
        ]
        if not owner and (hit := self.globals.get(name.lower())):
            lines.append(f"global {hit[0]} (name table, no signature)  @{hit[1]:#x}")
        if lines:
            return "registered", lines
        if name.lower() in self.interfaces:
            own = {e["name"] for e in self.dump["members"] if e["owner"].lower() == name.lower()}
            chain = " > ".join(self.ancestry(self.interfaces[name.lower()]))
            return "interface", [f"{chain}; {len(own)} own members: {', '.join(sorted(own))}"]
        if (at := self.typed.get(name.lower())) is not None:
            return "type information", [f"record field or published property  @{at:#x}"]
        if (at := self.text_only.get(name.lower())) is not None:
            return "ABSENT", [f"only a text @{at:#x}, no registration found: treat as absent"]
        return "ABSENT", ["no such name"]


def strip_pascal(text: str) -> str:
    """Source with comments and string constants blanked, line breaks kept."""
    pattern = re.compile(r"'(?:[^'\n]|'')*'|//[^\n]*|\{.*?\}|\(\*.*?\*\)", re.S)
    return pattern.sub(lambda m: "''" if m[0][0] == "'" else re.sub(r"[^\n]", " ", m[0]), text)


def pascal_names(text: str) -> tuple[dict[str, int], dict[str, int], set[str]]:
    """({member: first line}, {standalone name: first line}, declared names in lower case)."""
    text = strip_pascal(text)
    members: dict[str, int] = {}
    names: dict[str, int] = {}
    for m in re.finditer(r"(?<![\w.$#])(\.\s*)?([A-Za-z_]\w*)|(?<=[\w)\]^])\s*\.\s*([A-Za-z_]\w*)", text):
        member = m[3] or (m[2] if m[1] else None)
        target = members if member else names
        target.setdefault(member or m[2], text.count("\n", 0, m.start()) + 1)
    declared = {m[1] for m in re.finditer(r"\b(?:procedure|function|program|unit)\s+(\w+)", text, re.I)}
    for m in re.finditer(r"([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)\s*:(?!=)", text):
        declared.update(re.findall(r"\w+", m[1]))
    for m in re.finditer(r"\b(?:const|var|type)\b(.*?)(?=\b(?:procedure|function|begin)\b)", text, re.S | re.I):
        declared.update(re.findall(r"^\s*(\w+)\s*=", m[1], re.M))
        declared.update(re.findall(r"\w+", re.sub(r"[:=][^;]*;", " ", m[1])))
    return members, names, {d.lower() for d in declared}


def used(names: Names, folder: Path) -> tuple[int, dict[str, str], dict[str, str], dict[str, str]]:
    """(members checked, {not registered: place}, {type information only: place}, {untraced: place})."""
    files = sorted(folder.rglob("*.pas")) if folder.is_dir() else [folder]
    if not files:
        raise ValueError(f"{folder}: no .pas file")
    members: dict[str, str] = {}
    loose: dict[str, str] = {}
    declared: set[str] = set()
    for file in files:
        found, single, own = pascal_names(file.read_text(encoding="utf-8", errors="replace"))
        declared |= own
        for source, target in ((found, members), (single, loose)):
            for name, line in source.items():
                target.setdefault(name.lower(), f"{name}  {file.name}:{line}")
    unregistered = {n: place for n, place in members.items() if n not in names.members}
    typed = {n: place for n, place in unregistered.items() if n in names.typed}
    missing = {n: place for n, place in unregistered.items() if n not in typed}
    unplaced = {
        n: place
        for n, place in loose.items()
        if n not in declared | KEYWORDS and not names.trace(n)
    }
    return len(members), missing, typed, unplaced


def difference(old: dict, new: dict) -> list[str]:
    def rows(dump: dict) -> dict[str, set[str]]:
        table: dict[str, set[str]] = {}
        for e in dump["members"]:
            table.setdefault(f"{e['owner']}.{e['name']}".lstrip("."), set()).add(e["type"])
        for name in dump["globals"]:
            table.setdefault(name, set()).add("(global)")
        return table

    before, after = rows(old), rows(new)
    lines = [f"- {n} {' | '.join(sorted(before[n]))}" for n in sorted(before.keys() - after.keys())]
    lines += [f"+ {n} {' | '.join(sorted(after[n]))}" for n in sorted(after.keys() - before.keys())]
    lines += [
        f"~ {n} {' | '.join(sorted(before[n]))} -> {' | '.join(sorted(after[n]))}"
        for n in sorted(before.keys() & after.keys())
        if before[n] != after[n]
    ]
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, extra in (("check", "names"), ("used", "folder"), ("dump", "output"), ("diff", "new")):
        command = commands.add_parser(name)
        command.add_argument("source", type=Path)
        if extra == "names":
            command.add_argument("names", nargs="+")
        else:
            command.add_argument(extra, type=Path)
        if name == "used":
            command.add_argument("--ignore", action="append", default=[], metavar="NAME")
    args = parser.parse_args(argv)
    try:
        dump = load(args.source)
        if args.command == "diff":
            other = load(args.new)
            print(f"{dump['version']} -> {other['version']}")
            print("\n".join(difference(dump, other)) or "no difference")
            return 0
        if args.command == "dump":
            args.output.write_text(json.dumps(dump, indent=0) + "\n", encoding="utf-8")
            print(
                f"{dump['version']}: {len(dump['members'])} members, "
                f"{len(dump['globals'])} globals -> {args.output}"
            )
            return 0
        names = Names(dump)
        if args.command == "check":
            absent = 0
            for name in args.names:
                state, lines = names.check(name)
                absent += state == "ABSENT"
                print(f"{state:<16}  {name}")
                print("\n".join(f"    {line}" for line in lines))
            return 1 if absent else 0
        count, missing, typed, unplaced = used(names, args.folder)
        for name in args.ignore:
            missing.pop(name.lower(), None)
        print(f"{dump['version']}: {count} members used, {len(missing)} not registered")
        for name in sorted(missing):
            print(f"  NOT REGISTERED  {missing[name]}")
        for name in sorted(typed):
            print(f"  type information only  {typed[name]}")
        for name in sorted(unplaced):
            print(f"  hint, no trace of the name  {unplaced[name]}")
        return 1 if missing else 0
    except (ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
