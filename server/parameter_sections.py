"""The [Parameter<n>] sections of a project file that Altium leaves behind.

Altium saves the n parameters of a project, sorted by name, into the sections
[Parameter1] to [Parameter<n>] of the file that is there. Sections beyond n
stay as they were, so after a removal the file has a parameter twice, or still
has the removed one, which is back when the project is opened again.

plan() says which sections that will be. The script (P10EraseSurplus in
AltiumScript/other_utils.pas) erases them right before Altium saves, when the
parameters in Altium are the ones named here; restore() puts them back when
the save fails. Used by project_settings.py.
"""

from __future__ import annotations

import ctypes
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

HEADER = re.compile(rb"\s*\[Parameter(\d+)\]\s*", re.IGNORECASE)


@dataclass
class Plan:
    """What a call that removes parameters does with the sections."""
    count: int                                              # parameters the saved file should have
    merged: dict[str, str] = field(default_factory=dict)    # {name: value} that are there twice
    names: list[str] = field(default_factory=list)          # all that Altium should have then
    first: int = 0                                          # sections to erase, 0: none
    last: int = 0
    reason: str = ""                                        # why none, although some would stay
    before: bytes = b""


def erase_section(path: Path, section: str) -> None:
    """What TIniFile.EraseSection does: the profile functions of Windows."""
    write = ctypes.WinDLL("kernel32", use_last_error=True).WritePrivateProfileStringW
    write.argtypes = [ctypes.c_wchar_p] * 4
    if not write(section, None, None, str(path)):
        raise ctypes.WinError(ctypes.get_last_error())


def _lines_without(data: bytes, first: int, last: int) -> list[bytes]:
    """The lines of the file without the sections first to last. Blank lines
    are left out: Windows adds one for each section it erases."""
    kept, inside = [], False
    for line in data.splitlines():
        if line.lstrip().startswith(b"["):
            header = HEADER.fullmatch(line)
            inside = bool(header) and first <= int(header[1]) <= last
        if not inside and line.strip():
            kept.append(line)
    return kept


def _damages(data: bytes, first: int, last: int) -> bool:
    """Whether erasing changes anything else in the file, tried on a copy.
    Windows reads the file in the ANSI code page and writes it back: with some
    code pages not every byte survives that."""
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "copy.ini"
        copy.write_bytes(data)
        for n in range(last, first - 1, -1):
            erase_section(copy, f"Parameter{n}")
        return _lines_without(copy.read_bytes(), 1, 0) != _lines_without(data, first, last)


def plan(data: bytes, there: list[tuple[str, str]], asked: dict[str, str | None]) -> Plan:
    """For the project file data with the parameters there ((name, value)), when
    those of asked are set, or removed (None)."""
    known = {name.lower() for name in asked}
    others: dict[str, list[tuple[str, str]]] = {}
    for name, value in there:
        if name.lower() not in known:
            others.setdefault(name.lower(), []).append((name, value))
    names = [pairs[0][0] for pairs in others.values()]
    names += [name for name, value in asked.items() if value is not None]
    out = Plan(count=len(names), names=names, before=data)
    out.merged = dict(pairs[0] for pairs in others.values() if len(pairs) > 1)

    numbers = [int(m[1]) for line in data.splitlines() if (m := HEADER.fullmatch(line))]
    unlike = [pairs[0][0] for pairs in others.values() if len({value for _, value in pairs}) > 1]
    if unlike:
        out.merged = {}
        out.reason = (f"the file has {', '.join(unlike)} more than once with different values: "
                      "set the right value in a call that also removes a parameter")
    elif sorted(numbers) != list(range(1, len(there) + 1)):
        out.reason = "the [Parameter] sections of the file are not numbered from 1 on"
    elif len(names) < len(there):
        first, last = len(names) + 1, len(there)
        if _damages(data, first, last):
            out.reason = "Windows would change other text of the file with them"
        else:
            out.first, out.last = first, last
    return out


def restore(path: Path, done: Plan) -> str:
    """After a failed call: put the erased sections back when nothing else in
    the file changed. What to add to the error, "" when nothing was erased."""
    if not done.first:
        return ""
    try:
        now = path.read_bytes()
        if now == done.before:
            return ""
        lines = _lines_without(now, 1, 0)
        if any(lines == _lines_without(done.before, n, done.last)
               for n in range(done.first, done.last + 1)):
            path.write_bytes(done.before)
            return ("The parameter sections already erased from the file were put back. "
                    "Close the project in Altium without saving")
        return ("The file on disk has changed and was not put back: compare it with its "
                "last version")
    except OSError as e:
        return f"The file could not be put back as it was before the call: {e}"
