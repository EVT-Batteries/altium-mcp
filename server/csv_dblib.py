"""Read CSV-backed Altium database libraries (.DbLib) without Altium.

Harness wires and cavity terminals cannot be picked from a local .DbLib in the
Altium GUI, so the server writes their library link and parameters itself.
This module supplies the rows: it parses the .DbLib (connection string,
tables, field maps), loads each table's CSV, and finds parts by key.

The harness and multi-board tools use it. Upstream's dblib.py reads Excel and
other databases (edit_schematic places a part by its key); the .DbLib's key
fields and field maps are read by its dblib_from_ini, so both agree on them.
"""

from __future__ import annotations

import configparser
import csv
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from dblib import dblib_from_ini, field_maps, table_key

# Columns that drive Altium's library lookup rather than describe the part
SYSTEM_COLUMNS = {"Library Ref", "Library Path", "Footprint Ref", "Footprint Path"}

# A DbLib's field options (Field Mappings tab: Update Values, Add To Design,
# Remove From Design), as RT_Workspace's TParameterUpdateMode / AddMode /
# RemoveMode store them: per field in [FieldMap<n>] Options, 0 there meaning
# the library's Default Actions ([DatabaseLinks] UpdateMode / AddMode /
# RemoveMode). A key missing everywhere: the values below, which are what the
# tools did before they read the options (update, add, remove if blank).
UPDATE_NEVER, UPDATE_ALWAYS = 1, 2
ADD_NEVER, ADD_ALWAYS, ADD_IF_NOT_BLANK = 1, 2, 3
REMOVE_NEVER, REMOVE_IF_BLANK = 1, 2
MODE_FALLBACK = {"update": UPDATE_ALWAYS, "add": ADD_ALWAYS, "remove": REMOVE_IF_BLANK}


@dataclass
class DbTable:
    name: str
    # The key column, and the rows by its value ({column: text})
    key: str
    rows: dict[str, dict[str, str]]
    # Columns whose field map turns them into a system field such as
    # [Library Ref]; they are not copied as parameters
    system_columns: set[str] = field(default_factory=set)
    # The names the table's columns have on a component, in file order: a
    # renamed column's parameter name; excluded columns are left out
    columns: list[str] = field(default_factory=list)
    # Columns mapped to a parameter of another name {column: parameter}, and
    # those mapped to none ([None] on the Field Mappings tab)
    renamed: dict[str, str] = field(default_factory=dict)
    excluded: set[str] = field(default_factory=set)
    # Field options: {parameter name (lower case): {"update"|"add"|"remove":
    # mode}} for columns whose field map sets one, and the library's defaults
    field_modes: dict[str, dict[str, int]] = field(default_factory=dict)
    default_modes: dict[str, int] = field(default_factory=lambda: dict(MODE_FALLBACK))

    def mode(self, column: str, kind: str) -> int:
        """The column's (by its parameter name) Update Values / Add To Design / Remove From Design
        option (kind "update" / "add" / "remove"), its Default resolved."""
        own = self.field_modes.get(column.lower(), {}).get(kind, 0)
        return own or self.default_modes.get(kind) or MODE_FALLBACK[kind]

    @property
    def key_parameter(self) -> str:
        """The parameter the key column becomes, '' when it becomes none."""
        if self.key in self.excluded or self.key in self.system_columns:
            return ""
        return self.renamed.get(self.key, self.key)

    def parameters(self, row: dict[str, str]) -> dict[str, str]:
        """The row's columns that become component parameters, by the names
        the library maps them to."""
        return {
            self.renamed.get(k, k): v
            for k, v in row.items()
            if k
            and v
            and (k not in SYSTEM_COLUMNS or k in self.renamed)
            and k not in self.system_columns
            and k not in self.excluded
        }

    def value(self, row: dict[str, str], name: str) -> str:
        """The row's value of parameter name (any case), else of the column
        called so; '' if it has neither."""
        low = name.lower()
        for named in (self.parameters(row), row):
            for k, v in named.items():
                if k.lower() == low and v:
                    return v
        return ""


@dataclass
class DbLib:
    path: Path | None
    name: str
    tables: dict[str, DbTable]

    def find(self, part_number: str) -> tuple[DbTable, dict[str, str]] | None:
        for table in self.tables.values():
            row = table.rows.get(part_number)
            if row is not None:
                return table, row
        return None

    def placed(
        self, params: dict[str, str]
    ) -> tuple[str, DbTable, dict[str, str]] | None:
        """(key, table, row) of the part a placed object is, by its parameters.
        PartNumber decides, first in the object's Source Table. In a table with
        another key and a PartNumber column of its own, PartNumber is only data:
        there the key's parameter does, as in Altium, else the Design Item Id."""
        pn = params.get("PartNumber") or ""
        own = self.tables.get(params.get("Source Table") or "")

        def keyed(table: DbTable) -> list[tuple[str, DbTable, dict[str, str]]]:
            if table.key_parameter.lower() == "partnumber":
                return []
            if pn and "PartNumber" not in table.columns:
                return []  # written there as the link, not as a column
            keys = (params.get(n) for n in (table.key_parameter, "Design Item Id"))
            return [(k, table, table.rows[k]) for k in keys if k in table.rows]

        if own is not None:
            for hit in keyed(own):
                if pn and own.parameters(hit[2]).get("PartNumber") == pn:
                    return hit
            if pn in own.rows:
                return pn, own, own.rows[pn]
        found = self.find(pn) if pn else None
        if found is not None:
            return pn, *found
        for table in [own, *self.tables.values()] if own else self.tables.values():
            hits = keyed(table)
            same = [h for h in hits if table.parameters(h[2]).get("PartNumber") == pn]
            # another PartNumber is another part, except in the object's own table
            if same or (hits and (table is own or not pn)):
                return (same or hits)[0]
        return None


def _read_csv_table(path: Path, name: str, key_column: str = "") -> DbTable:
    """The CSV's rows by key_column (any case), or by the first column when
    the library names none or one the file does not have."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        key = reader.fieldnames[0] if reader.fieldnames else "PartNumber"
        for column in reader.fieldnames or []:
            if column and column.lower() == key_column.lower():
                key = column
                break
        rows = {}
        for row in reader:
            clean = {k: (v or "").strip() for k, v in row.items() if k}
            if clean.get(key):
                rows[clean[key]] = clean
    columns = [c for c in reader.fieldnames or [] if c]
    return DbTable(name=name, key=key, rows=rows, columns=columns)


def _apply_field_maps(table: DbTable, maps: list[dict]) -> None:
    """Give a table just read the names, exclusions and options of its field
    maps (dblib.field_maps); a map of a column the CSV lacks is ignored."""
    by_name = {c.lower(): c for c in table.columns}
    for m in maps:
        column = by_name.get(m["field"].lower())
        if column is None:
            continue
        name = m["parameter"].strip()
        if m["unmapped"] or name.lower() == "[none]":
            table.excluded.add(column)
            continue
        if name.lower() == "[description]":
            name = "Description"
        if name.startswith("["):
            table.system_columns.add(column)
        elif name and name != column:
            table.renamed[column] = name
        modes = {
            kind: _as_mode(m["options"].get(f"{kind.capitalize()}Mode"))
            for kind in MODE_FALLBACK
        }
        if any(modes.values()):
            table.field_modes[table.renamed.get(column, column).lower()] = {
                k: v for k, v in modes.items() if v
            }
    table.columns = [
        table.renamed.get(c, c) for c in table.columns if c not in table.excluded
    ]


def _as_mode(text: str | None) -> int:
    try:
        return int(text or 0)
    except ValueError:
        return 0


def load_csv_table(path: Path | str) -> DbLib:
    """A single CSV as a one-table library (no .DbLib)."""
    path = Path(path)
    table = _read_csv_table(path, path.name)
    return DbLib(path=None, name="", tables={table.name: table})


def load_dblib(path: Path | str) -> DbLib:
    """Parse a CSV-backed .DbLib and load its enabled tables."""
    path = Path(path)
    ini = configparser.ConfigParser(interpolation=None, strict=False)
    ini.optionxform = str
    ini.read(path, encoding="utf-8-sig")

    conn = ini.get("DatabaseLinks", "ConnectionString", fallback="")
    if "Text Driver" not in conn and "Extensions=csv" not in conn:
        raise ValueError(
            f"{path.name}: only CSV-backed database libraries are supported"
        )
    match = re.search(r"Dbq=([^;\"]+)", conn)
    csv_dir = Path(match.group(1)) if match else path.parent
    # The stored folder is absolute and often points at another checkout
    # (template files, other machines); the tables next to the DbLib win then
    if not csv_dir.is_dir():
        csv_dir = path.parent

    defaults = {
        kind: _as_mode(ini.get("DatabaseLinks", f"{kind.capitalize()}Mode", fallback=""))
        or MODE_FALLBACK[kind]
        for kind in MODE_FALLBACK
    }
    lib = dblib_from_ini(ini, path)
    tables: dict[str, DbTable] = {}
    for name in lib["tables"]:
        table_path = csv_dir / name
        if name and table_path.exists():
            table = _read_csv_table(table_path, name, table_key(lib, name))
            table.default_modes = dict(defaults)
            _apply_field_maps(table, field_maps(lib, name))
            tables[name] = table
    return DbLib(path=path, name=path.name, tables=tables)


def _dblibs_below(folder: Path) -> Iterator[Path]:
    """The .DbLib files in folder, then those one and two levels below it, by
    path within a level. A folder that cannot be read (deleted meanwhile, no
    access) is skipped."""
    level = [folder]
    for _ in range(3):
        files: list[Path] = []
        below: list[Path] = []
        for parent in level:
            try:
                with os.scandir(parent) as entries:
                    for entry in entries:
                        if entry.name.lower().endswith(".dblib"):
                            files.append(parent / entry.name)
                        elif entry.is_dir():
                            below.append(parent / entry.name)
            except OSError:
                continue
        yield from sorted(files)
        level = below


def find_dblib(start: Path | str) -> Path | None:
    """The database library for a document: $ALTIUM_DBLIB_PATH, or the first
    .DbLib found walking up from start (in each folder, then one and two
    levels below it) whose tables can be loaded. A '*.template.DbLib' (the
    template a setup script turns into the machine's library) is never taken:
    its name would be written into every part's library link."""
    env = os.environ.get("ALTIUM_DBLIB_PATH")
    if env and Path(env).exists():
        return Path(env)
    start = Path(start)
    for folder in [start, *start.parents] if start.is_dir() else start.parents:
        for candidate in _dblibs_below(folder):
            if candidate.stem.lower().endswith(".template"):
                continue
            try:
                if load_dblib(candidate).tables:
                    return candidate
            except (OSError, ValueError, configparser.Error):
                continue
    return None


# Default wire drawing colours. Keys are lower-case colour names as used in a
# wire database's Color column; a striped name ("White/Red") uses its base.
DEFAULT_COLORS = {
    "black": "#000000",
    "brown": "#A52A2A",
    "red": "#FF0000",
    "orange": "#FFA500",
    "yellow": "#FFFF00",
    "green": "#008000",
    "blue": "#0000FF",
    "violet": "#EE82EE",
    "purple": "#800080",
    "gray": "#808080",
    "grey": "#808080",
    "white": "#FFFFFF",
    "pink": "#FFC0CB",
    "tan": "#D2B48C",
    "light blue": "#ADD8E6",
    "light green": "#90EE90",
}


def color_to_tcolor(name: str, color_map: dict[str, str | int] | None = None) -> int | None:
    """Altium TColor (0x00BBGGRR) for a colour name, or None if unknown.

    color_map entries ("#RRGGBB" or a TColor int) extend or override the
    defaults; names are matched case-insensitively.
    """
    colors: dict[str, str | int] = dict(DEFAULT_COLORS)
    colors.update({k.lower(): v for k, v in (color_map or {}).items()})
    key = (name or "").strip().lower()
    value = colors.get(key)
    if value is None and "/" in key:
        value = colors.get(key.split("/", 1)[0].strip())
    if value is None:
        return None
    if isinstance(value, int):
        return value
    rgb = value.lstrip("#")
    r, g, b = int(rgb[0:2], 16), int(rgb[2:4], 16), int(rgb[4:6], 16)
    return r | (g << 8) | (b << 16)
