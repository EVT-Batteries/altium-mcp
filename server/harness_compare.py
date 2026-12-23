"""Compare two saved versions of a harness: what a reviewer of a change wants to
know (compare_harness_versions). Reads files only, never Altium.

Synchronised objects (connectors, wires, splices, ...) are compared with
harness_sync, by UniqueID and by the rules of Altium's own import. On top of it:

- An object whose UniqueID changed (sheet copied, part replaced) is paired by its
  designator when the rest agrees, instead of reading as removed + added.
- Connections are compared pin by pin ("P1.1" - "J1.3"), whatever the wires are
  called (connections made, broken, moved).
- Bundles, coverings, connection points and labels of layout drawings, sheet
  texts and notes, document and project parameters are compared too.
- What only moved on the sheet is one count.

"changed": false means that everything compared in the two versions is equal. When
nothing listed differs but something else does (not_compared_records), or a part
of the versions could not be compared, it is null and not_compared says what.

Tests (synthetic data): tests/test_harness_compare.py.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass, field, replace
from itertools import combinations
from pathlib import Path
from typing import Any, Callable

import harness_sync
from harness_connections import Groups, mark_connections
from harness_layout import parse_ldrdoc
from harness_parser import extract_ole_records, parse_prjhar, parse_wirdoc_records
from harness_routing import ALNUM
from main import _tool
from mcp.server.mcpserver import Context

MAX_LISTED = 10  # changes per kind, and differences of one object, unless include_all
SUFFIXES = {".wirdoc": "wiring", ".ldrdoc": "layout", ".prjhar": "project"}
GIT_TIMEOUT = 60
INCOMPLETE_NOTE = (
    "only the listed properties are compared; true does not mean that the list is "
    "complete"
)

Rows = list[dict[str, Any]]


class CompareError(Exception):
    """The versions cannot be compared; the message says why."""


# --- Reading -------------------------------------------------------------------


@dataclass
class Sheet:
    name: str
    records: list[dict[str, str]]  # FileHeader records, header first
    parsed: dict[str, Any]
    path: Path


@dataclass
class Version:
    wiring: list[Sheet] = field(default_factory=list)
    layouts: list[Sheet] = field(default_factory=list)
    project_parameters: dict[str, str] = field(default_factory=dict)
    # other documents a project lists (file name -> content, None when missing)
    others: dict[str, bytes | None] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)  # of those, why not read
    revision: bool = False  # written from a git revision


def _sheet(path: Path) -> Sheet:
    try:
        records = extract_ole_records(path, "FileHeader")
        if not records or "HEADER" not in records[0]:
            raise CompareError(f"not a readable harness document: {path.name}")
        if path.suffix.lower() == ".ldrdoc":
            parsed = parse_ldrdoc(path)
        else:
            parsed = parse_wirdoc_records(records, path)
    except CompareError:
        raise
    except Exception as e:  # noqa: BLE001 - reported: never "no difference"
        raise CompareError(f"cannot read {path.name}: {e}") from e
    return Sheet(path.name, records, parsed, path.resolve())


def read_version(path: Path, locate: Callable | None = None) -> Version:
    """A .WirDoc, a .LdrDoc, or a .PrjHar with all its wiring diagrams and layout
    drawings. A listed one that is missing is an error. locate: DocumentPath ->
    file (default: from the project's folder)."""
    locate = locate or (lambda doc: path.parent / doc)
    out = Version()
    kind = SUFFIXES[path.suffix.lower()]
    if kind == "wiring":
        out.wiring.append(_sheet(path))
    elif kind == "layout":
        out.layouts.append(_sheet(path))
    else:
        project = parse_prjhar(path)
        out.project_parameters = project["project_parameters"]
        target = {"HarnessWiringDiagram": out.wiring, "HarnessLayoutDrawing": out.layouts}
        for doc in project["documents"]:
            if doc["kind"] not in target:
                name = Path(doc["path"].replace("\\", "/")).name
                try:
                    file = locate(doc["path"])
                except CompareError:  # a library elsewhere: no reason to fail
                    out.others[name] = None
                    out.skipped[name] = "outside the file's repository"
                    continue
                out.others[name] = (
                    file.read_bytes().replace(b"\r\n", b"\n") if file.is_file() else None
                )
                continue
            file = locate(doc["path"])
            if not file.is_file():
                raise CompareError(f"{path.name} lists a missing document: {doc['path']}")
            target[doc["kind"]].append(_sheet(file))
    if len(out.wiring) > 1:
        mark_connections([(s.name, s.parsed) for s in out.wiring])
    return out


# --- A git revision ------------------------------------------------------------


def _git(folder: Path, *args: str) -> bytes:
    try:
        run = subprocess.run(
            ["git", "-C", str(folder), *args],
            stdin=subprocess.DEVNULL,  # never the server's own stdin
            capture_output=True,
            timeout=GIT_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CompareError(f"git did not run: {e}") from e
    if run.returncode:
        message = run.stderr.decode("utf-8", "replace").strip() or "git failed"
        raise CompareError(f"git {args[0]}: {message}")
    return run.stdout


def checkout_revision(
    path: Path, revision: str, folder: Path
) -> tuple[Path, str, Callable]:
    """Write path (and, for a project, the documents it listed then) as of revision
    below folder, from path's own repository. Returns (the file, commit id,
    read_version's locate: the written copy of a document, never today's)."""
    if revision.startswith("-"):
        raise CompareError(f"not a git revision: {revision!r}")
    path = path.resolve()
    top = Path(_git(path.parent, "rev-parse", "--show-toplevel").decode("utf-8").strip())
    top = top.resolve()
    try:
        commit = _git(
            top, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"
        ).decode("ascii").strip()
    except CompareError as e:
        raise CompareError(f"not a commit of the file's repository: {revision!r}") from e

    def write(file: Path) -> Path:
        try:
            name = file.resolve().relative_to(top)
        except ValueError:
            raise CompareError(f"outside the file's repository: {file.name}") from None
        content = _git(top, "show", f"{commit}:{name.as_posix()}")
        if content.startswith(b"version https://git-lfs"):
            raise CompareError(f"{file.name} is a Git LFS pointer in {revision}")
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    target = write(path)

    def locate(doc: str) -> Path:
        # (path.parent / doc) is doc itself when the project holds an absolute path
        original = (path.parent / doc).resolve()
        if not original.is_relative_to(top):
            raise CompareError(f"outside the file's repository: {original.name}")
        return folder / original.relative_to(top)

    if path.suffix.lower() == ".prjhar":
        for doc in parse_prjhar(target)["documents"]:
            if doc["kind"] in ("HarnessWiringDiagram", "HarnessLayoutDrawing"):
                write(path.parent / doc["path"])
                continue
            try:
                write(path.parent / doc["path"])
            except CompareError:
                pass  # not in that commit: reads as missing there
    return target, commit, locate


# --- Snapshots -----------------------------------------------------------------


def _wiring_snapshot(sheets: list[Sheet]) -> harness_sync.Snapshot:
    """harness_sync.wiring_snapshot plus the wires an import leaves out (a free
    end) and the fields it does not compare."""
    out = harness_sync.wiring_snapshot([s.records for s in sheets])
    held = {part for uid in out["wires"] for part in uid.split("#")}
    known = {uid for objects in out.values() for uid in objects}
    for sheet in sheets:
        doc = harness_sync._Records(sheet.records[1:])
        for i, props in doc.top():
            uid = props.get("UniqueID", "")
            if harness_sync.WIRING_RECORDS.get(props.get("RECORD", "")) != "wires":
                continue
            if uid in held:
                continue
            wire = doc.simple(i, "wires", origin=False)
            for name, (kind, uids) in wire.links.items():
                wire.links[name] = (kind, frozenset(u for u in uids if u in known))
            out["wires"][uid] = wire
    keys = {part: uid for objects in out.values() for uid in objects for part in uid.split("#")}
    _relink_all(out, sheets, keys)
    for sheet in sheets:
        parsed = sheet.parsed
        for c in parsed["connectors"]:
            obj = out["connectors"].get(keys.get(c["unique_id"], ""))
            if obj is None:
                continue
            obj.fields.update(
                symbol=c["lib_reference"], comment=c["comment"], description=c["description"]
            )
            for p in c["pins"]:
                if pin := obj.pins.get(p["unique_id"]):
                    pin.fields["name"] = p["name"]
                    pin.fields["no-connect"] = p["is_no_connect"]
        for w in parsed["wires"]:
            if obj := out["wires"].get(keys.get(w["unique_id"], "")):
                for key in ("secondary", "tertiary", "border"):
                    obj.fields.setdefault(f"{key} colour", w[f"tcolor_{key}"])
        for s in parsed["splices"]:
            if obj := out["splices"].get(keys.get(s["unique_id"], "")):
                obj.parameters = sorted(s["parameters"].items())
    # a wire break is known by its name: another id is no other end of the wire
    breaks = {
        p["UniqueID"]: f"wire break {p.get('Text', '')}".strip()
        for sheet in sheets
        for p in sheet.records[1:]
        if p.get("RECORD") == "130" and p.get("UniqueID")
    }
    for wire in out["wires"].values():
        wire.fields["ends"] = tuple(breaks.get(u, u) for u in wire.fields["ends"])
    _number_pins(out)
    return out


def _number_pins(snapshot: harness_sync.Snapshot) -> None:
    """A pin's number as a field: compare_snapshots does not compare it."""
    for connector in snapshot["connectors"].values():
        for pin in connector.pins.values():
            pin.fields["number"] = pin.designator


def _relink_all(
    out: harness_sync.Snapshot, sheets: list[Sheet], keys: dict[str, str]
) -> None:
    """The references to wires again, now that those with a free end are there:
    wiring_snapshot dropped them."""

    def links(obj: harness_sync.Obj, read: harness_sync.Obj) -> None:
        for name, (kind, uids) in read.links.items():
            obj.links[name] = (kind, frozenset(keys[u] for u in uids if u in keys))

    for sheet in sheets:
        doc = harness_sync._Records(sheet.records[1:])
        for i, props in doc.top():
            uid = keys.get(props.get("UniqueID", ""), "")
            kind = harness_sync.WIRING_RECORDS.get(props.get("RECORD", ""))
            if kind and kind != "wires" and uid in out[kind]:
                links(out[kind][uid], doc.simple(i, kind, origin=False))
                if kind in ("splices", "twists", "no_connects"):
                    comment = doc.texts(i)[0].get("Comment", "")
                    out[kind][uid].fields["comment"] = comment
            elif props.get("RECORD") == "106" and uid in out["connectors"]:
                for p, pin in doc.pins(i):
                    if target := out["connectors"][uid].pins.get(pin.get("UniqueID", "")):
                        links(target, doc.pin(p, origin=False))


def _layout_keys(sheet: Sheet) -> dict[str, str]:
    """UniqueID of a layout object -> its id in layout_snapshot."""
    return {
        p["UniqueID"]: harness_sync._canonical(
            p.get("WiringDiagramOriginUniqueId") or f"?{p['UniqueID']}"
        )
        for p in sheet.records[1:]
        if p.get("UniqueID")
    }


def _layout_snapshot(sheet: Sheet) -> harness_sync.Snapshot:
    out = harness_sync.layout_snapshot(sheet.records)
    keys = _layout_keys(sheet)
    for w in sheet.parsed["wires"]:
        if obj := out["wires"].get(keys.get(w["unique_id"], "")):
            length = w.get("length")
            obj.fields["length mm"] = _mm(length)
            obj.fields["length type"] = w.get("length_type")
            obj.fields["route"] = tuple(w.get("route") or ())
    _number_pins(out)
    return out


def _graphics(sheets: list[Sheet], layout: bool) -> dict[str, list[str]]:
    """Object id in the snapshot -> where it is drawn."""
    found: dict[str, list[str]] = {}
    for sheet in sheets:
        keys = _layout_keys(sheet) if layout else {}
        for kind, names in (
            ("connectors", ("location", "orientation", "mirrored", "texts")),
            ("wires", ("points", "designator_pos", "comment_pos")),
            ("splices", ("location",)),
            ("no_connects", ("location", "x", "y")),
            ("twists", ("x1", "y1", "x2", "y2")),
            ("shields", ("x1", "y1", "x2", "y2")),
            ("cables", ("x1", "y1", "x2", "y2")),
        ):
            for o in sheet.parsed.get(kind, []):
                if uid := o.get("unique_id", ""):
                    drawn = json.dumps([o.get(n) for n in names], sort_keys=True)
                    found.setdefault(keys.get(uid, uid), []).append(drawn)
    return found


def _drawn(graphics: dict[str, list[str]], uid: str) -> list[str]:
    return sorted(g for part in uid.split("#") for g in graphics.get(part, []))


# --- Pairing objects whose UniqueID changed ------------------------------------


def _by_name(objects: dict[str, Any], ids: list[str], name: Callable) -> dict[Any, str]:
    """name -> id for the ids whose name no other of them has."""
    named = {uid: name(objects[uid]) for uid in ids}
    count = Counter(named.values())
    return {n: uid for uid, n in named.items() if n and "?" not in str(n) and count[n] == 1}


def _pairs(
    old: dict[str, Any], new: dict[str, Any], name: Callable, agrees: Callable
) -> dict[str, str]:
    """{old id: new id} for objects only one side has under their id, of one name."""
    a = _by_name(old, [u for u in old if u not in new], name)
    b = _by_name(new, [u for u in new if u not in old], name)
    return {
        a[n]: b[n]
        for n in sorted(a.keys() & b.keys(), key=str)
        if agrees(old[a[n]], new[b[n]])
    }


def pair_snapshots(
    old: harness_sync.Snapshot, new: harness_sync.Snapshot
) -> tuple[harness_sync.Snapshot, dict[str, int], dict[str, str]]:
    """old with the ids of new for the objects that are the same by designator but
    got another UniqueID; how many of each kind were paired so; and {old id: new}."""
    names = {**harness_sync._labels(old), **harness_sync._labels(new)}

    def labels(uids: Any) -> set[str]:
        return {names[u] for u in uids if u in names}

    def members(obj: harness_sync.Obj) -> set[str]:
        return labels(obj.links.get("wires", ("", ()))[1])

    def same_part(a: harness_sync.Obj, b: harness_sync.Obj) -> bool:
        x, y = a.fields.get("part"), b.fields.get("part")
        return bool(x and y and x[0]) and x[0].lower() == y[0].lower()

    def agrees(kind: str, a: harness_sync.Obj, b: harness_sync.Obj) -> bool:
        if kind == "connectors":
            was = {p.designator for p in a.pins.values()}
            now = {p.designator for p in b.pins.values()}
            return same_part(a, b) or 2 * len(was & now) >= max(1, min(len(was), len(now)))
        if kind == "wires":
            was, now = labels(a.fields["ends"]), labels(b.fields["ends"])
            return bool(was & now) or (
                a.fields["comment"] == b.fields["comment"]
                and (same_part(a, b) or not (was or now))
            )
        return bool(members(a) & members(b)) or not (members(a) or members(b))

    def name(obj: harness_sync.Obj) -> str:
        """The designator; an object without one (a twist) is named by its wires."""
        return obj.designator.lower() or " ".join(sorted(members(obj)))

    alias: dict[str, str] = {}
    counts: dict[str, int] = {}
    for kind in harness_sync.KINDS:
        found = _pairs(
            old[kind], new[kind], name,
            lambda a, b, kind=kind: agrees(kind, a, b),
        )
        alias.update(found)
        if found:
            counts[kind] = len(found)
    # pins of one connector under other ids
    for uid, a in old["connectors"].items():
        b = new["connectors"].get(alias.get(uid, uid))
        if b is not None:
            alias.update(_pairs(a.pins, b.pins, lambda p: p.designator, lambda *_: True))

    def renamed(obj: harness_sync.Obj) -> harness_sync.Obj:
        return replace(
            obj,
            links={
                n: (kind, frozenset(alias.get(u, u) for u in uids))
                for n, (kind, uids) in obj.links.items()
            },
            fields={
                k: tuple(alias.get(u, u) for u in v) if k == "ends" else v
                for k, v in obj.fields.items()
            },
            pins={alias.get(u, u): renamed(p) for u, p in obj.pins.items()},
        )

    return {
        kind: {alias.get(u, u): renamed(o) for u, o in objects.items()}
        for kind, objects in old.items()
    }, counts, alias


def _without_ids(snapshot: harness_sync.Snapshot) -> harness_sync.Snapshot:
    """A part placed anew with the same data is no change between versions, and a
    wire drawn the other way round none either."""

    def parts(obj: harness_sync.Obj) -> None:
        # sorted: the order of the records is none of the harness
        obj.parts = {
            n: sorted((("", *p[1:]) for p in listed), key=repr)
            for n, listed in obj.parts.items()
        }

    for objects in snapshot.values():
        for obj in objects.values():
            parts(obj)
            for pin in obj.pins.values():
                parts(pin)
            if "ends" in obj.fields:
                obj.fields["ends"] = tuple(sorted(obj.fields["ends"]))
    return snapshot


# --- Wires interrupted by wire breaks -----------------------------------------

# A segment's end (an object id, "" + sheet name between two breaks) -> its values
Segments = dict[str, dict[str, Any]]


def _segments(
    sheets: list[Sheet], snapshot: harness_sync.Snapshot
) -> dict[str, tuple[str, bool, Segments]]:
    """Wire designator (lower case) -> (designator, interrupted, its segments)."""
    joined = {part for uid in snapshot["wires"] if "#" in uid for part in uid.split("#")}
    breaks = {
        p.get("UniqueID") for s in sheets for p in s.records[1:] if p.get("RECORD") == "130"
    }
    out: dict[str, tuple[str, bool, Segments]] = {}
    for sheet in sheets:
        records = {
            p["UniqueID"]: p for p in sheet.records[1:]
            if p.get("RECORD") == "107" and p.get("UniqueID")
        }
        for wire in sheet.parsed["wires"]:
            props = records.get(wire["unique_id"])
            if props is None:
                continue
            ends = sorted(
                end for n in (1, 2)
                if (end := props.get(f"EndVertex{n}ConnectedObjectUniqueID"))
                and end not in breaks
            )
            values = {
                "part": wire["design_item_id"],
                "part library": wire["source_library"],
                "part revision": wire.get("revision_guid", ""),
                "comment": wire["net"],
                "description": wire["description"],
                "colour": wire["tcolor"],
                **{
                    f"{k} colour": wire[f"tcolor_{k}"]
                    for k in ("secondary", "tertiary", "border")
                },
                "parameter": wire["parameters"],
            }
            name = wire["designator"].lower()
            shown, interrupted, found = out.get(name, (wire["designator"], False, {}))
            found[ends[0] if ends else f" {sheet.name}"] = values
            out[name] = (shown, interrupted or wire["unique_id"] in joined, found)
    return out


def _segment_rows(
    old: dict, new: dict, alias: dict[str, str], names: dict[str, str]
) -> Rows:
    """What differs on the single segments of interrupted wires: the joined wire
    of an import keeps only one value of each."""
    rows: Rows = []
    for name in sorted(old.keys() & new.keys()):
        (_, broken_a, a), (shown, broken_b, b) = old[name], new[name]
        if not (broken_a or broken_b):
            continue
        a = {alias.get(end, end): v for end, v in a.items()}
        texts = []
        for end in sorted(a.keys() | b.keys()):
            # a wire in one piece on one side: its values against every segment
            x = a.get(end) or (next(iter(a.values())) if len(a) == 1 else None)
            y = b.get(end) or (next(iter(b.values())) if len(b) == 1 else None)
            at = f"segment at {names.get(end, end.strip())}"
            if x is None or y is None:
                texts.append(f"{at}: {'added' if x is None else 'removed'}")
                continue
            texts += [
                f"{at}: {t}" for key in y for t in _value_changes(x[key], y[key], key)
            ]
        if texts:
            rows.append({"designator": shown, "change": "updated", "differences": texts})
    return rows


# --- Connections ---------------------------------------------------------------


def _wiring_groups(sheets: list[Sheet]) -> list[set[tuple[str, str]]]:
    """The pins the wiring joins, as (connector designator, pin designator)."""
    groups: dict[str, set[tuple[str, str]]] = {}
    for sheet in sheets:
        for c in sheet.parsed["connectors"]:
            for p in c["pins"]:
                if p["connection"]:
                    groups.setdefault(p["connection"], set()).add(
                        (c["designator"], p["designator"])
                    )
    return list(groups.values())


def _layout_groups(snapshot: harness_sync.Snapshot) -> list[set[tuple[str, str]]]:
    """The same of a layout drawing: its wires joined at splices and taps."""
    groups = Groups()
    for wire in snapshot["wires"].values():
        first, second = wire.fields["ends"]
        if first and second:
            groups.join(first, second)
    for uid, splice in snapshot["splices"].items():
        for through in splice.links.get("wire it sits on", ("", frozenset()))[1]:
            if wire := snapshot["wires"].get(through):
                groups.join(uid, wire.fields["ends"][0])
    found: dict[Any, set[tuple[str, str]]] = {}
    for connector in snapshot["connectors"].values():
        for uid, pin in connector.pins.items():
            found.setdefault(groups.find(uid), set()).add(
                (connector.designator, pin.designator)
            )
    return list(found.values())


def compare_connections(
    old: list[set[tuple[str, str]]],
    new: list[set[tuple[str, str]]],
    renamed: dict[str, str],
) -> dict[str, Any]:
    """Pin to pin connections made, broken and moved (a pin that left one partner
    for another). renamed: connector designators old -> new, not a rewiring."""

    def pairs(groups: list, names: dict[str, str]) -> set[tuple[str, str]]:
        out: set[tuple[str, str]] = set()
        for group in groups:
            pins = sorted({f"{names.get(c, c)}.{p}" for c, p in group}, key=ALNUM)
            out.update(combinations(pins, 2))
        return out

    def order(pair: tuple[str, str]) -> tuple:
        return ALNUM(pair[0]), ALNUM(pair[1])

    was, now = pairs(old, renamed), pairs(new, {})
    broken = sorted(was - now, key=order)
    made = sorted(now - was, key=order)
    # A pin in few changed pairs is the one that moved: it lost one partner and
    # got one, where the other end of the pair may be a splice's many pins.
    weight = Counter(pin for pair in [*broken, *made] for pin in pair)
    free: dict[str, list[tuple[str, str]]] = {}
    for pair in made:
        for pin in pair:
            free.setdefault(pin, []).append(pair)
    used: set[tuple[str, str]] = set()
    done: set[tuple[str, str]] = set()
    moved: list[dict[str, str]] = []
    ends = sorted(
        ((pin, pair) for pair in broken for pin in pair),
        key=lambda e: (weight[e[0]], ALNUM(e[0]), order(e[1])),
    )
    for pin, pair in ends:
        if pair in done:
            continue
        other = next((m for m in free.get(pin, []) if m not in used), None)
        if other is not None:
            used.add(other)
            done.add(pair)
            moved.append({
                "pin": pin,
                "from": pair[1] if pair[0] == pin else pair[0],
                "to": other[1] if other[0] == pin else other[0],
            })
    moved.sort(key=lambda m: (ALNUM(m["pin"]), ALNUM(m["from"])))
    left = [p for p in broken if p not in done]
    found = {
        "made": [list(p) for p in made if p not in used],
        "broken": [list(p) for p in left],
        "moved": moved,
    }
    return {k: v for k, v in found.items() if v}


# --- Objects that are not synchronised -----------------------------------------


@dataclass
class Item:
    name: str
    fields: dict[str, Any]
    drawn: str = ""


class Ref(str):
    """A reference in an item's field: compared by id, shown by name."""

    shown: str

    def __new__(cls, uid: str, shown: str) -> Ref:
        ref = super().__new__(cls, uid)
        ref.shown = shown
        return ref

    def __str__(self) -> str:
        return self.shown

    def __format__(self, spec: str) -> str:
        return format(self.shown, spec)


def _mm(length: dict[str, float] | None) -> float | None:
    return round(length["mm"], 2) if length else None


def _names(values: Any) -> list[str]:
    return sorted((str(v) for v in values or ()), key=ALNUM)


def _mils(point: dict[str, float]) -> str:
    return f"({round(point['x'] * 10)}, {round(point['y'] * 10)})"


def _aliased(value: Any, alias: dict[str, str]) -> Any:
    """An item field with its references under the other version's ids."""
    if isinstance(value, Ref):
        uid = str.__str__(value)
        return Ref(alias.get(uid, uid), value.shown)
    if isinstance(value, list):
        return [_aliased(v, alias) for v in value]
    if isinstance(value, dict):
        return {_aliased(k, alias): v for k, v in value.items()}
    return value


def _bundle_parameters(sheet: Sheet) -> dict[str, dict[str, str]]:
    records = sheet.records[1:]
    out: dict[str, dict[str, str]] = {}
    for p in records:
        if p.get("RECORD") != "41" or "OwnerIndex" not in p or p.get("IsImageParameter") == "T":
            continue
        owner = records[int(p["OwnerIndex"])]
        name = p.get("Name", "")
        if owner.get("RECORD") == "111" and name not in (
            "Designator", "Comment", "Length", "LengthParameter"
        ):
            out.setdefault(owner.get("UniqueID", ""), {})[name] = p.get("Text", "")
    return out


def _layout_items(sheet: Sheet) -> dict[str, dict[str, Item]]:
    """Connection points, then bundles, then what lies on them: a later kind
    refers to an earlier one by id (Ref)."""
    parsed = sheet.parsed
    parameters = _bundle_parameters(sheet)
    points = {
        p["unique_id"]: p["designator"] or f"unnamed connection point at {_mils(p['location'])}"
        for p in parsed["connection_points"]
    }
    bundles = {b["unique_id"]: b["designator"] or "unnamed bundle" for b in parsed["bundles"]}
    unnamed = _readable([sheet])
    designators = {
        o["designator"] for k in ("connection_points", "bundles") for o in parsed[k]
    }

    def ref(value: str | None) -> str | None:
        """The parser names what has a designator by it, else by its UniqueID."""
        if value in designators:
            return value
        shown = points.get(value) or bundles.get(value)
        return Ref(value, shown) if shown else value

    def shown(values: list[str]) -> list[str]:
        return _names(bundles.get(v) or unnamed.get(v, v) for v in values)

    def items(
        kind: str, fields: Callable, drawn: tuple[str, ...], name: Callable
    ) -> dict[str, Item]:
        return {
            o["unique_id"]: Item(
                o["designator"] or name(o),
                {"designator": o["designator"], **fields(o)},
                json.dumps([o.get(n) for n in drawn], sort_keys=True),
            )
            for o in parsed[kind]
        }

    connectors = parsed["connectors"]
    keys = _layout_keys(sheet)  # a connector under its id in the snapshot

    def held(point: dict[str, Any]) -> dict[Ref, str]:
        """The living pins of each connector on a connection point (a pin that no
        longer exists routes no wire: the parser leaves it out of "pins")."""
        out: dict[Ref, str] = {}
        for name, pins in point["pins"].items():
            # named by its designator, by its UniqueID where several share one
            for c in connectors:
                if name in (c["unique_id"], c["designator"]) and pins:
                    uid = keys.get(c["unique_id"], c["unique_id"])
                    out[Ref(uid, c["designator"])] = ", ".join(pins)
        return out

    def ends(b: dict[str, Any]) -> list[Ref]:
        uids = (b["end1_uid"], b["end2_uid"])
        return sorted((Ref(u, points[u]) for u in uids if u in points), key=str)

    return {
        "connection_points": items("connection_points", lambda p: {
            "style": p["style"],
            "pins": held(p),
            "objects": shown(p["objects"]),
            "bundles": shown(p["bundles"]),
            "parts": _names(
                " ".join([
                    a["part_number"],
                    *(f"{k}={v}" for k, v in sorted(a["parameters"].items())),
                ])
                for a in p["associated_parts"]
            ),
        }, ("location", "orientation", "texts"), lambda p: points[p["unique_id"]]),
        "bundles": items("bundles", lambda b: {
            "length mm": _mm(b["length"]),
            "drawn length mm": _mm(b["drawn_length"]),
            "length set manually": b["length_set_manually"],
            "break symbol": b["show_break_symbol"],
            "comment": b["comment"],
            "ends": ends(b),
            "wires": _names(b["wires"]),
            "cables": _names(b["cables"]),
            "parameters": parameters.get(b["unique_id"], {}),
        }, ("points", "line_width", "texts", "segment_view"),
            lambda b: "unnamed bundle " + " - ".join(str(e) for e in ends(b))),
        "coverings": items("coverings", lambda c: {
            "type": c["covering_type"],
            "closure": c["closure_type"],
            "part": c["part_number"],
            "library": c["source_library"],
            "thickness": c["thickness"],
            "start offset mm": _mm(c["start_offset"]),
            "end offset mm": _mm(c["end_offset"]),
            "length mm": _mm(c["length"]),
            "items": sorted((ref(v) for v in c["items"]), key=str),
            "start at": ref(c["start_at"]),
            "end at": ref(c["end_at"]),
            "comment": c.get("comment", ""),
            "parameters": c["parameters"],
        }, ("texts",), lambda c: f"unnamed covering {c['part_number']}"),
        "layout_labels": items("layout_labels", lambda t: {
            "text": t["text"],
            "part": t["part_number"],
            "snapped to": ref(t["snapped_to"]),
            "parameters": t["parameters"],
        }, ("location", "orientation", "alignment", "texts"),
            lambda t: t["text"] or "unnamed label"),
    }


# Sheet graphics: kind -> (its position keys, its name)
GRAPHICS: dict[str, tuple[tuple[str, ...], Callable]] = {
    "texts": (("x", "y"), lambda o: o["text"][:60]),
    "notes": (("x1", "y1", "x2", "y2"), lambda o: o["text"][:60]),
    "pictures": (("x1", "y1", "x2", "y2"), lambda o: f"picture {o['file_name']}"),
    "frames": (("x1", "y1", "x2", "y2"), lambda o: "frame"),
    "lines": (("points",), lambda o: "line"),
}


def _sheet_items(sheets: list[Sheet]) -> dict[str, dict[str, Item]]:
    out: dict[str, dict[str, Item]] = {kind: {} for kind in GRAPHICS}
    for sheet in sheets:
        for kind, (place, name) in GRAPHICS.items():
            for o in sheet.parsed.get(kind, []):
                fields = {
                    k: v for k, v in o.items() if k not in (*place, "unique_id")
                }
                # its shape is what it is, where it lies is not
                if "x2" in o and kind != "notes":
                    fields["size"] = [round(o["x2"] - o["x1"], 4), round(o["y2"] - o["y1"], 4)]
                if "points" in o:
                    x, y = o["points"][:2]
                    fields["shape"] = [
                        round(v - (y if i % 2 else x), 4) for i, v in enumerate(o["points"])
                    ]
                if kind in ("texts", "notes"):
                    fields = {"text": o["text"]}
                uid = o.get("unique_id") or f"?{len(out[kind])} {sheet.name}"
                out[kind][uid] = Item(
                    name(o), fields, json.dumps([o.get(n) for n in place])
                )
    return out


def _value_changes(old: Any, new: Any, name: str) -> list[str]:
    def shown(v: Any) -> str:
        return "(none)" if v in ("", None, []) else str(v)

    if isinstance(old, list) and isinstance(new, list):
        gone, come = Counter(old) - Counter(new), Counter(new) - Counter(old)
        parts = [f"+{v}" for v in come.elements()] + [f"-{v}" for v in gone.elements()]
        return [f"{name}: {' '.join(parts)}"] if parts else []
    if isinstance(old, dict) and isinstance(new, dict):
        return [
            # "P1 pins", but "parameters Color"
            f"{f'{k} {name}' if name == 'pins' else f'{name} {k}'}: "
            f"{shown(old.get(k))} -> {shown(new.get(k))}"
            for k in sorted(old.keys() | new.keys(), key=str)
            if old.get(k) != new.get(k)
        ]
    return [] if old == new else [f"{name}: {shown(old)} -> {shown(new)}"]


def compare_items(
    old: dict[str, Item], new: dict[str, Item], kind: str
) -> tuple[Rows, int, dict[str, str]]:
    """(rows, objects only drawn elsewhere, {old id: new id} of those paired by
    name). Paired by UniqueID, else by name when the two share something they are
    made of, else when nothing but the id differs."""
    shared = {
        "bundles": ("ends", "wires"),
        "connection_points": ("objects", "bundles"),
        "coverings": ("items", "part"),
        "layout_labels": ("text",),
        "texts": ("text",),
        "notes": ("text",),
        "pictures": ("file_name",),
        "frames": ("size",),
        "lines": ("shape",),
    }[kind]

    def agrees(a: Item, b: Item) -> bool:
        if a.name.startswith("unnamed ") and not any(a.fields.get(k) for k in shared):
            return True
        for key in shared:
            x, y = a.fields.get(key), b.fields.get(key)
            if x and y and (set(x) & set(y) if isinstance(x, list) else x == y):
                return True
        return False

    alias = _pairs(old, new, lambda o: o.name.lower(), agrees)
    old = {alias.get(u, u): o for u, o in old.items()}
    # the same thing under another id (several of one name)
    free: dict[str, list[str]] = {}
    for uid, item in new.items():
        if uid not in old:
            free.setdefault(repr(sorted(item.fields.items())), []).append(uid)
    for uid in [u for u in old if u not in new]:
        if found := free.get(repr(sorted(old[uid].fields.items()))):
            alias[uid] = found.pop(0)
            old[alias[uid]] = old.pop(uid)
    rows: Rows = []
    moved = 0
    for uid in dict.fromkeys([*old, *new]):
        a, b = old.get(uid), new.get(uid)
        row = {"designator": (b or a).name}
        if a is None or b is None:
            rows.append({**row, "change": "added" if a is None else "removed"})
            continue
        texts = [
            t
            for name in dict.fromkeys([*b.fields, *a.fields])
            for t in _value_changes(a.fields.get(name), b.fields.get(name), name)
        ]
        if texts:
            rows.append({**row, "change": "updated", "differences": texts})
        elif a.drawn != b.drawn:
            moved += 1
    rows.sort(key=lambda r: (ALNUM(r["designator"]), r["change"], r.get("differences", [])))
    return rows, moved, alias


# --- Everything else ----------------------------------------------------------

# Where and how something is drawn: nothing of the harness
DRAWING_KEYS = re.compile(
    r"^(Location\.|Corner\.|DefaultDesignatorPosition\.|TextMargin|[XY]\d)|_Frac$|"
    r"^(LocationCount|FontID|Justification|IsHidden|IndexInSheet|OwnerIndex|UniqueID|"
    r"WiringDiagramOriginUniqueId|IsNotAccesible|ReadOnlyState|Orientation|IsMirrored|"
    r"Rotation|RotationAngle|LineWidth|PinConglomerate|PinLength|StartAngle|EndAngle|"
    r"ShowName|Alignment|WordWrap|Collapsed|ClipToRect)$"
)
SHEET_RECORDS = ("31", "104", "105")  # of their settings only these are the sheet
SHEET_KEYS = ("SheetStyle", "UseCustomSheet", "CustomX", "CustomY", "TemplateFileName")
REFERENCE_KEYS = re.compile(r"UniqueI[dD]|CoveredItemId|LogicalSignalConnection")
RECORD_NAMES = {
    "4": "text", "14": "frame", "30": "picture", "34": "designator", "41": "parameter",
    "104": "sheet", "105": "sheet", "106": "connector", "107": "wire", "108": "splice",
    "109": "label", "110": "connection point", "111": "bundle", "112": "logical signal",
    "113": "pin", "115": "wire", "116": "splice", "117": "shield", "118": "twist",
    "119": "no-connect", "120": "no-connect", "121": "shield", "122": "twist",
    "123": "cable", "124": "cable", "128": "covering", "130": "wire break",
    "209": "note", "6": "polyline", "28": "text frame", "39": "sheet template",
}

Signature = tuple  # (record type, its fields, its children)


def _signatures(sheets: list[Sheet]) -> Counter:
    """Every top record of the sheets with all it owns, without positions and
    with references by what they refer to instead of ids."""
    found: Counter = Counter()
    for sheet in sheets:
        records = sheet.records[1:]
        children: dict[int, list[int]] = {}
        for i, p in enumerate(records):
            if "OwnerIndex" in p:
                children.setdefault(int(p["OwnerIndex"]), []).append(i)
        by_uid = {p["UniqueID"]: i for i, p in enumerate(records) if p.get("UniqueID")}

        def signature(i: int, follow: bool) -> Signature:
            props = records[i]
            kind = props.get("RECORD", "")
            fields: list[tuple[str, str]] = []
            for key, value in props.items():
                if key == "RECORD" or value in ("", "*") or DRAWING_KEYS.search(key):
                    continue
                if kind in SHEET_RECORDS and key not in SHEET_KEYS:
                    continue
                if REFERENCE_KEYS.search(key) and not key.endswith("Count"):
                    key = re.sub(r"\d+", "", key)
                    if value in by_uid:
                        value = repr(signature(by_uid[value], False)) if follow else ""
                elif key == "TemplateFileName":
                    value = re.split(r"[\\/]", value)[-1]
                fields.append((key, value))
            owned = tuple(sorted(
                signature(c, follow) for c in children.get(i, [])
                if records[c].get("IsImageParameter") != "T"
            ))
            return kind, tuple(sorted(fields)), owned

        for i, p in enumerate(records):
            if "OwnerIndex" not in p and p.get("RECORD", "0") != "0":
                found[signature(i, True)] += 1
    return found


def _flat(signature: Signature, path: str = "") -> Counter:
    kind, fields, owned = signature
    name = path + RECORD_NAMES.get(kind, f"record {kind}")
    out = Counter((name, key, value) for key, value in fields)
    out[(name, "", "")] += 1
    for child in owned:
        out.update(_flat(child, f"{name} "))
    return out


def not_compared_records(old: list[Sheet], new: list[Sheet], what: str) -> list[str]:
    """What differs between the records of two sides, [] when nothing does."""
    a, b = _signatures(old), _signatures(new)
    if a == b:
        return []
    gone: Counter = Counter()
    come: Counter = Counter()
    for side, out in ((a - b, gone), (b - a, come)):
        for signature, count in side.items():
            for key, n in _flat(signature).items():
                out[key] += n * count
    keys: dict[str, set[str]] = {}
    for name, key, _ in (gone - come) + (come - gone):
        keys.setdefault(name, set()).add(key or "number")
    found = [
        f"{what}: {name} records differ in {', '.join(sorted(k)[:8])}"
        for name, k in sorted(keys.items())
    ]
    return found[:MAX_LISTED] or [f"{what}: records differ in how they belong together"]


# --- The comparison ------------------------------------------------------------


@dataclass
class Block:
    """What changed between the wiring diagrams, or between two layout drawings."""

    rows: dict[str, Rows] = field(default_factory=dict)  # kind -> changes
    connections: dict[str, Any] = field(default_factory=dict)
    paired: Counter = field(default_factory=Counter)
    moved: int = 0


def _compare_sheets(old: list[Sheet], new: list[Sheet], layout: bool) -> Block:
    """The sheets of each side taken together; layout: at most one drawing each."""
    block = Block()
    if layout:
        a, b = (_layout_snapshot(s[0]) if s else _wiring_snapshot([]) for s in (old, new))
    else:
        a, b = _wiring_snapshot(old), _wiring_snapshot(new)
    # before pairing: it renames the joined ids that say a wire is interrupted
    segments = (None, None) if layout else (_segments(old, a), _segments(new, b))
    a, paired, alias = pair_snapshots(a, b)
    synced = alias
    block.paired.update(paired)
    names = {**harness_sync._labels(a), **harness_sync._labels(b)}
    if not layout:
        if found := _segment_rows(*segments, alias, names):
            block.rows["wire_segments"] = found
    a, b = _without_ids(a), _without_ids(b)
    changed: set[tuple[str, str]] = set()
    for row in harness_sync.compare_snapshots(a, b):
        if row["change"] == "pins_renewed":
            continue
        row.pop("pins_renewed", None)
        kind = row.pop("kind")
        block.rows.setdefault(kind, []).append(row)
        changed.add((kind, row["designator"]))
    was, now = _graphics(old, layout), _graphics(new, layout)
    before = {new_id: old_id for old_id, new_id in alias.items()}  # was: old ids
    for kind in harness_sync.KINDS:
        for uid, obj in b[kind].items():
            if (
                uid in a[kind]
                and (kind, obj.designator or uid) not in changed
                and _drawn(was, before.get(uid, uid)) != _drawn(now, uid)
            ):
                block.moved += 1
    x = _layout_items(old[0]) if layout and old else {}
    y = _layout_items(new[0]) if layout and new else {}
    x.update(_sheet_items(old))
    y.update(_sheet_items(new))
    # old -> new id: of the synchronised objects, then of the items paired so far
    alias = dict(synced)
    for kind in dict.fromkeys([*y, *x]):
        for item in x.get(kind, {}).values():
            item.fields = {k: _aliased(v, alias) for k, v in item.fields.items()}
        rows, moved, by_name = compare_items(x.get(kind, {}), y.get(kind, {}), kind)
        alias.update(by_name)
        if rows:
            block.rows[kind] = rows
        block.moved += moved
        if by_name:
            block.paired[kind] += len(by_name)
    if layout:
        groups = _layout_groups(a), _layout_groups(b)
    else:
        groups = _wiring_groups(old), _wiring_groups(new)
    renamed = {
        c.designator: b["connectors"][uid].designator
        for uid, c in a["connectors"].items()
        if uid in b["connectors"]
    }
    block.connections = compare_connections(*groups, renamed)
    return block


def _document_pairs(
    old: list[Sheet], new: list[Sheet]
) -> list[tuple[Sheet | None, Sheet | None]]:
    """Documents of two versions paired by file name; a single one left on each
    side is the same document under another name."""
    a = {s.name.lower(): s for s in old}
    b = {s.name.lower(): s for s in new}
    pairs: list = [(a[n], b[n]) for n in sorted(a.keys() & b.keys())]
    left = [a[n] for n in sorted(a.keys() - b.keys())]
    right = [b[n] for n in sorted(b.keys() - a.keys())]
    if len(left) == 1 and len(right) == 1:
        return [*pairs, (left[0], right[0])]
    return [*pairs, *((s, None) for s in left), *((None, s) for s in right)]


def _capped(items: list, everything: bool) -> list:
    if everything or len(items) <= MAX_LISTED:
        return items
    return [*items[:MAX_LISTED], f"... and {len(items) - MAX_LISTED} more"]


def _section(blocks: list[tuple[str, Block]], everything: bool) -> dict[str, Any]:
    """One wiring or layout section of the answer. blocks: (document name, or ""
    when there is only one, block)."""
    rows: dict[str, Rows] = {}
    connections: dict[str, list] = {}
    for name, block in blocks:
        for kind, found in block.rows.items():
            rows.setdefault(kind, []).extend(
                {**r, "document": name} if name else r for r in found
            )
        for key, found in block.connections.items():
            connections.setdefault(key, []).extend(found)
    out: dict[str, Any] = {}
    if rows:
        out["counts"] = {k: dict(Counter(r["change"] for r in v)) for k, v in rows.items()}
        out["changes"] = {
            kind: _capped(
                [
                    {**r, "differences": _capped(r["differences"], everything)}
                    if "differences" in r else r
                    for r in found
                ],
                everything,
            )
            for kind, found in rows.items()
        }
    if connections:
        out["connections"] = {
            "counts": {k: len(v) for k, v in connections.items()},
            **{k: _capped(v, everything) for k, v in connections.items()},
        }
    return out


def _object_ids(sheet: Sheet) -> Counter:
    """UniqueIDs of the objects (not the parameter records) a sheet has."""
    return Counter(
        p["UniqueID"]
        for p in sheet.records[1:]
        if p.get("UniqueID") and "OwnerIndex" not in p
        and p.get("RECORD") not in ("34", "41")
    )


def _ids_on_several(sheets: list[Sheet]) -> set[str]:
    count: Counter = Counter()
    for sheet in sheets:
        count.update(set(_object_ids(sheet)))
    return {uid for uid, n in count.items() if n > 1}


def _by_sheet(sheets: list[Sheet], shared: set[str]) -> list[Sheet]:
    """The sheets with the shared ids, and the references to them, told apart by
    sheet (they are local to one)."""
    if not shared:
        return sheets
    out = []
    for sheet in sheets:
        suffix = f"@{sheet.name.lower()}"
        records = [
            {
                k: v + suffix if v in shared and REFERENCE_KEYS.search(k) else v
                for k, v in props.items()
            }
            for props in sheet.records
        ]
        parsed = parse_wirdoc_records(records, sheet.path)
        out.append(replace(sheet, records=records, parsed=parsed))
    mark_connections([(s.name, s.parsed) for s in out])
    return out


# What an object without a designator is called instead of its UniqueID
UNNAMED_KINDS = ("108", "110", "111", "116", "117", "118", "119", "120", "123", "128", "130")


def _readable(sheets: list[Sheet]) -> dict[str, str]:
    """UniqueID -> "unnamed splice at (x, y)"."""
    out: dict[str, str] = {}
    # a designator that reads like an id stays as it is
    designators = {
        p.get("Text") for s in sheets for p in s.records[1:] if p.get("Name") == "Designator"
    }
    for sheet in sheets:
        for p in sheet.records[1:]:
            if p.get("RECORD") not in UNNAMED_KINDS or not p.get("UniqueID"):
                continue
            text = f"unnamed {RECORD_NAMES[p['RECORD']]}"
            if "Location.X" in p or "Location.Y" in p:
                x, y = (int(p.get(f"Location.{c}", 0) or 0) * 10 for c in "XY")
                text += f" at ({x}, {y})"
            for uid in (p["UniqueID"], p.get("WiringDiagramOriginUniqueId")):
                if uid and uid not in designators:
                    out[uid] = out[f"?{uid}"] = text
    return out


def _named(value: Any, names: dict[str, str]) -> Any:
    """The answer with names for the UniqueIDs left in its texts."""
    if isinstance(value, dict):
        return {k: _named(v, names) for k, v in value.items()}
    if isinstance(value, list):
        return [_named(v, names) for v in value]
    if isinstance(value, str):
        return re.sub(
            r"(?<![^\s(\[,+#-])\??[\w@.]+(?:-[\w@.]+)*(?![^\s)\],#:'])",
            lambda m: names.get(m.group(0), m.group(0)),
            value,
        )
    return value


def compare_versions(old: Version, new: Version, everything: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {}
    paired: Counter = Counter()
    moved = 0
    documents: dict[str, list[str]] = {}
    parameters: list[dict[str, Any]] = []
    shared = _ids_on_several(old.wiring) | _ids_on_several(new.wiring)
    wiring = _by_sheet(old.wiring, shared), _by_sheet(new.wiring, shared)
    records: list[tuple[list[Sheet], list[Sheet], str]] = []
    names: dict[str, str] = {}
    for layout, a, b in ((False, *wiring), (True, old.layouts, new.layouts)):
        if not (a or b):
            continue
        names.update(_readable(a + b))
        pairs = _document_pairs(a, b)
        for x, y in pairs:
            if x is None:
                documents.setdefault("added", []).append(y.name)
            elif y is None:
                documents.setdefault("removed", []).append(x.name)
            elif changes := _value_changes(
                x.parsed["document_parameters"], y.parsed["document_parameters"], "parameter"
            ):
                parameters.append({"document": y.name, "differences": changes})
        if layout:  # drawing by drawing
            blocks = [
                (
                    (y or x).name if len(pairs) > 1 else "",
                    _compare_sheets([x] if x else [], [y] if y else [], True),
                )
                for x, y in pairs
            ]
            records += [
                ([x], [y], f"layout drawing {y.name}") for x, y in pairs if x and y
            ]
        else:  # the sheets together are the harness
            blocks = [("", _compare_sheets(a, b, False))]
            records.append((a, b, "wiring diagrams"))
        for _, block in blocks:
            paired.update(block.paired)
            moved += block.moved
        if section := _section(blocks, everything):
            out["layout" if layout else "wiring"] = section
    for key, gone in (("added", new.others.keys() - old.others.keys()),
                      ("removed", old.others.keys() - new.others.keys())):
        if gone:
            documents.setdefault(key, []).extend(sorted(gone))
    if changes := _value_changes(old.project_parameters, new.project_parameters, "parameter"):
        out["project_parameters"] = changes
    if parameters:
        out["document_parameters"] = parameters
    if documents:
        out["documents"] = documents
    listed = bool(out)

    missing = []
    for name in sorted(old.others.keys() & new.others.keys()):
        a, b = old.others[name], new.others[name]
        if why := old.skipped.get(name) or new.skipped.get(name):
            missing.append(f"{name}: {why}, so it is not compared")
        elif a != b and (a is None or b is None):
            where = "in that revision" if old.revision and a is None else "in both versions"
            missing.append(f"{name}: not {where}, so it is not compared")
        elif a != b:
            missing.append(
                f"{name}: its content differs, and this kind of document is not compared"
            )
    if not (old.wiring or old.layouts or new.wiring or new.layouts):
        missing.append("neither version has a wiring diagram or a layout drawing")
    if not listed:
        for a, b, what in records:
            missing += not_compared_records(a, b, what)
    if paired:
        out["paired_by_designator"] = dict(paired)
    warnings = [
        f"{len(shared)} UniqueIDs are used on more than one wiring diagram (copied "
        "sheets); they are compared diagram by diagram"
    ] if shared else []
    warnings += [
        f"{count} UniqueIDs are used twice in {sheet.name} ({side}); one object of each "
        "is compared"
        for side, version in (("old", old), ("new", new))
        for sheet in version.wiring + version.layouts
        if (count := sum(n > 1 for n in _object_ids(sheet).values()))
    ]
    if warnings:
        out["warnings"] = warnings
    out = _named(out, names)
    if missing:
        out["not_compared"] = missing
    changed = True if listed else None if missing else False
    if changed:
        out["note"] = INCOMPLETE_NOTE
    return {"changed": changed, "moved_only": moved, **out}


def compare_files(
    new_path: str, old_path: str = "", revision: str = "", everything: bool = False
) -> dict[str, Any]:
    """compare_harness_versions without the tool: see there."""
    if bool(old_path) == bool(revision):
        raise CompareError("give either old_path or revision")
    new = Path(new_path)
    old = Path(old_path) if old_path else new
    for path in (old, new):
        if path.suffix.lower() not in SUFFIXES:
            raise CompareError(f"not a .WirDoc, .LdrDoc or .PrjHar: {path.name}")
        if not path.is_file():
            raise CompareError(f"no such file: {path}")
    if old.suffix.lower() != new.suffix.lower():
        raise CompareError(f"two different kinds of file: {old.suffix} and {new.suffix}")
    after = read_version(new)
    locate = None
    with tempfile.TemporaryDirectory(prefix="harness_compare_") as folder:
        source: dict[str, str] = {"path": str(old.resolve())}
        if revision:
            old, source["commit"], locate = checkout_revision(
                new, revision, Path(folder).resolve()
            )
        before = read_version(old, locate)
        before.revision = bool(revision)
        result = compare_versions(before, after, everything)
    if old_path and Path(old_path).resolve() != new.resolve():
        both = {s.path for s in before.wiring + before.layouts} & {
            s.path for s in after.wiring + after.layouts
        }
        if both:
            result.setdefault("not_compared", []).extend(
                f"both projects list the same file: {path.name}" for path in sorted(both)
            )
            result["changed"] = result["changed"] or None
    return {"success": True, "old": source, "new": {"path": str(new.resolve())}, **result}


@_tool(read_only=True)
async def compare_harness_versions(
    ctx: Context,
    new_path: str,
    old_path: str = "",
    revision: str = "",
    include_all: bool = False,
) -> str:
    """
    Compare two versions of a harness from the SAVED files: what changed from old to
    new. Read-only, works without Altium (unsaved edits are not included).

    Only the listed properties are compared: changed true does not mean that the
    list is complete. Not looked at: whether a text is shown or hidden, and what a
    picture shows (its file name and size are compared). Ids of pins that no longer
    exist, which a connection point may still hold, are ignored.

    Takes two .WirDoc, two .LdrDoc or two .PrjHar (all their wiring diagrams as one
    harness, and their layout drawings), or one file and a git revision of it.

    Answer: changed (false: everything is equal; null: nothing listed differs, but
    not_compared says what else does or could not be compared); wiring and / or layout, each with counts and changes per kind
    (connectors, wires, wire_segments, splices, no_connects, shields, twists,
    cables, bundles, coverings, connection_points, layout_labels, texts, notes,
    pictures, frames, lines; added / removed /
    updated with differences "part: A -> B") and connections (pin to pin, whatever
    the wires are called: made, broken, and moved = a pin that left one partner for
    another); project_parameters; document_parameters (title block); documents added
    or removed. moved_only counts objects that only moved on the sheet.
    paired_by_designator counts objects with another UniqueID (sheet copied, part
    replaced) recognised by their designator.

    Args:
        new_path (str): The newer .WirDoc, .LdrDoc or .PrjHar.
        old_path (str): The older file of the same kind. Or give revision.
        revision (str): A git revision (commit, tag, HEAD~1) of new_path, read from
            its own repository, instead of old_path.
        include_all (bool): List every change and difference (default: the first 10
            of each kind).
    """
    try:
        result = await asyncio.to_thread(
            compare_files, new_path, old_path, revision, include_all
        )
    except CompareError as e:
        result = {"success": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 - a tool answers, it does not raise
        result = {"success": False, "error": f"could not compare: {e!r}"}
    return json.dumps(result, indent=2, ensure_ascii=False)
