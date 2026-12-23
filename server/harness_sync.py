"""Is a layout drawing (.LdrDoc) up to date with its wiring diagrams (.WirDoc)?

Altium answers that in memory when it imports changes (Altium.Har.Core,
WiringLayoutSynchronizer and SynchronizationObjectsComparator). This module reads
the same facts from the saved files and compares them with the same rules:

- A layout object belongs to the wiring object its WiringDiagramOriginUniqueId
  names; one without a counterpart is added or removed.
- Connector: designator, pins (their wires, cavity parts and parameters),
  parameters, associated parts, part. Its comment, description and pin names are
  not compared.
- Wire: name, comment, description, colour (the main one), part, ends, shields,
  twists, cables, inline splices, parameters.
- Splice: designator, style, associated parts, wires, and the wire of an inline
  one. No-connect: designator, wires, parameters. Twist: the same. Shield:
  comment, part and drain wires too. Cable: comment, description and part too.
- Part: ItemGUID, VaultGUID, RevisionGUID, DesignItemId, SourceLibraryName (case
  ignored) and ComponentKind.
- Only a wire connected at both ends, and to something that is imported, counts.
- The parts of a wire interrupted by wire breaks (same name, two real ends in all)
  are one wire, and the placed parts of a multi-part connector one connector; their
  id is the ids of the parts joined by '#'.

Not compared, because the import does not change it: secondary colours, pin
names, a splice's parameters. Not compared here although Altium does: the content
of a dynamic symbol (RECORD 150).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from harness_parser import (
    CAVITY_PART_TYPES,
    _text,
    _uid_list,
    extract_ole_records,
    parse_prjhar,
)
from harness_routing import ALNUM

KINDS = ("connectors", "wires", "splices", "no_connects", "shields", "twists", "cables")
WIRING_RECORDS = {
    "107": "wires", "108": "splices", "119": "no_connects", "117": "shields",
    "118": "twists", "123": "cables",
}
LAYOUT_RECORDS = {
    "115": "wires", "116": "splices", "120": "no_connects", "121": "shields",
    "122": "twists", "124": "cables",
}
# Pin parameters the import leaves out (LayoutDrawing pins never carry them)
IGNORED_PIN_PARAMETERS = {"pinuniqueid", "hiddennetname", "pinselectionmemory", "defaultnet"}
PIN_HIDDEN = 0x04  # PinConglomerate
SHIELD_WITH_CONNECTION = 1
INLINE_SPLICE = 1
MAX_LISTED = 10  # objects, and differences of one object, named in a summary

Parameters = list[tuple[str, str]]


@dataclass
class Obj:
    """One harness object, its references as origin ids."""

    kind: str
    designator: str
    # Compared fields in order: name -> value (text, tuple or number)
    fields: dict[str, Any] = field(default_factory=dict)
    parameters: Parameters = field(default_factory=list)
    # Reference lists: name -> (kind of the objects, ids)
    links: dict[str, tuple[str, frozenset[str]]] = field(default_factory=dict)
    # Connector pins: id -> Obj (designator = pin designator)
    pins: dict[str, Obj] = field(default_factory=dict)
    # Parts it owns: name -> [(id, designator, part, parameters)]
    parts: dict[str, list[tuple[str, str, tuple[str, ...], Parameters]]] = field(
        default_factory=dict
    )


Snapshot = dict[str, dict[str, Obj]]


def _canonical(uid: str) -> str:
    """An id joined from parts, whatever their order."""
    return "#".join(sorted(uid.split("#")))


def _number(props: dict[str, str], key: str, default: int = 0) -> int:
    try:
        return int(props.get(key) or default)
    except ValueError:
        return default


def _part(props: dict[str, str]) -> tuple[str, ...]:
    """Which part an object is. SourceLibraryName last: see _joined_part."""
    return (
        _text(props, "DesignItemId"),
        str(_number(props, "ComponentKind")),
        _text(props, "VaultGUID").lower(),
        _text(props, "ItemGUID").lower(),
        _text(props, "RevisionGUID").lower(),
        _text(props, "SourceLibraryName"),
    )


class _Records:
    """The records of one document with their children."""

    def __init__(self, records: list[dict[str, str]]) -> None:
        self.records = records
        self.children: dict[int, list[int]] = defaultdict(list)
        for i, props in enumerate(records):
            if "OwnerIndex" in props:
                self.children[int(props["OwnerIndex"])].append(i)

    def top(self) -> list[tuple[int, dict[str, str]]]:
        return [(i, p) for i, p in enumerate(self.records) if "OwnerIndex" not in p]

    def texts(self, i: int) -> tuple[dict[str, str], Parameters]:
        """(the object's own texts such as Designator and Comment, its parameters).
        Altium stores an own text with IndexInSheet -1."""
        own: dict[str, str] = {}
        parameters: Parameters = []
        for c in self.children[i]:
            props = self.records[c]
            if props.get("RECORD") not in ("34", "41"):
                continue
            name, text = props.get("Name", ""), _text(props, "Text")
            if (
                props["RECORD"] == "34"
                or props.get("IndexInSheet") == "-1"
                or name in ("Designator", "Comment")
            ):
                own[name] = text
            elif props.get("IsImageParameter") != "T":
                parameters.append((name, text))
        return own, parameters

    def parts(self, i: int, container: str, origin: bool) -> dict[int, list]:
        """The parts in the containers (RECORD 125 associated, 131 cavity) of an
        object, by AssociatedObjectType. Altium writes each part of a cavity twice
        with one UniqueID, the parameters below one of them."""
        out: dict[int, list] = {}
        for c in self.children[i]:
            if self.records[c].get("RECORD") != container:
                continue
            found: dict[str, tuple] = {}
            for p in self.children[c]:
                props = self.records[p]
                if props.get("RECORD") != "106":
                    continue
                own, parameters = self.texts(p)
                uid = props.get("UniqueID", "")
                name = own.get("Designator", "")
                if uid in found:
                    name = name or found[uid][1]
                    parameters = parameters or found[uid][3]
                key = props.get("WiringDiagramOriginUniqueId", "") if origin else uid
                found[uid] = (key, name, _part(props), parameters)
            if found:
                kind = _number(self.records[c], "AssociatedObjectType")
                out.setdefault(kind, []).extend(found.values())
        return out

    def pins(self, i: int) -> list[tuple[int, dict[str, str]]]:
        """The component's visible pins in its display mode."""
        comp = self.records[i]
        modes = _number(comp, "DisplayModeCount", 1) > 1
        return [
            (c, props)
            for c in self.children[i]
            if (props := self.records[c]).get("RECORD") == "113"
            and (
                not _number(props, "PinConglomerate") & PIN_HIDDEN
                or comp.get("ShowHiddenPins") == "T"
            )
            and (
                not modes
                or _number(props, "OwnerPartDisplayMode") == _number(comp, "DisplayMode")
            )
        ]

    def pin(self, i: int, origin: bool) -> Obj:
        props = self.records[i]
        _, parameters = self.texts(i)
        wires = _uid_list(props, "ConnectedWiresUniqueIdsCount", "ConnectedWireUniqueId")
        return Obj(
            kind="pins",
            designator=props.get("Designator", ""),
            parameters=[p for p in parameters if p[0].lower() not in IGNORED_PIN_PARAMETERS],
            links={"wires": ("wires", frozenset(wires))},
            parts={
                CAVITY_PART_TYPES.get(kind, str(kind)): parts
                for kind, parts in self.parts(i, "131", origin).items()
            },
        )

    def simple(self, i: int, kind: str, origin: bool) -> Obj:
        """A wire, splice, no-connect, shield, twist or cable."""
        props = self.records[i]
        own, parameters = self.texts(i)

        def text(name: str) -> str:
            return own.get(name) or _text(props, name)

        def ids(name: str) -> tuple[str, frozenset[str]]:
            count, item = {
                "wires": ("ConnectedWiresUniqueIdsCount", "ConnectedWireUniqueId"),
                "drain wires": ("ConnectedPinWiresUniqueIdsCount", "ConnectedPinWireUniqueId"),
                "shields": ("ConnectedShieldsUniqueIdsCount", "ConnectedShieldUniqueId"),
                "twists": ("ConnectedTwistsUniqueIdsCount", "ConnectedTwistUniqueId"),
                "cables": ("ConnectedCablesUniqueIdsCount", "ConnectedCableUniqueId"),
                "splices": (
                    "ConnectedInlineSplicesUniqueIdsCount", "ConnectedInlineSpliceUniqueId",
                ),
            }[name]
            return ("wires" if "wires" in name else name), frozenset(_uid_list(props, count, item))

        obj = Obj(
            kind=kind,
            designator=own.get("Designator")
            or _text(props, "Name" if kind == "wires" else "Designator")
            or _text(props, "Text"),
        )
        if kind == "wires":
            obj.fields["comment"] = text("Comment")
            obj.fields["description"] = text("Description")
            obj.fields["colour"] = _number(props, "Color")
            obj.fields["part"] = _part(props)
            obj.fields["ends"] = (
                props.get("EndVertex1ConnectedObjectUniqueID", ""),
                props.get("EndVertex2ConnectedObjectUniqueID", ""),
            )
            for name in ("shields", "twists", "cables", "splices"):
                obj.links[name] = ids(name)
            obj.parameters = parameters
            return obj
        obj.links["wires"] = ids("wires")
        if kind == "splices":
            style = _number(props, "Style")
            obj.fields["style"] = style
            obj.parts["associated"] = self.parts(i, "125", origin).get(0, [])
            if style == INLINE_SPLICE:
                obj.links["wire it sits on"] = (
                    "wires",
                    frozenset(filter(None, [props.get("ConnectedObjectUniqueId", "")])),
                )
            return obj  # its parameters are not compared
        obj.parameters = parameters
        if kind in ("shields", "cables"):
            obj.fields["comment"] = text("Comment")
            obj.fields["part"] = _part(props)
        if kind == "cables":
            obj.fields["description"] = text("Description")
        if kind == "shields":
            obj.fields["style"] = _number(props, "Style")
            if obj.fields["style"] == SHIELD_WITH_CONNECTION:
                obj.links["drain wires"] = ids("drain wires")
        return obj


def _relink(snapshot: Snapshot, name_of) -> None:
    """Every reference to an object as name_of(its id); None drops it."""

    def links(obj: Obj) -> None:
        for name, (kind, uids) in obj.links.items():
            obj.links[name] = (kind, frozenset(n for u in uids if (n := name_of(u, kind))))

    for objects in snapshot.values():
        for obj in objects.values():
            links(obj)
            for pin in obj.pins.values():
                links(pin)
            if "ends" in obj.fields:
                obj.fields["ends"] = tuple(name_of(u, "") or u for u in obj.fields["ends"])


# --- Layout drawing ------------------------------------------------------------


def layout_snapshot(records: list[dict[str, str]]) -> Snapshot:
    """What a layout drawing holds of its wiring diagrams (records: its FileHeader
    records, header first), each object under the id of its original."""
    doc = _Records(records[1:])
    out: Snapshot = {kind: {} for kind in KINDS}
    origin_of: dict[str, str] = {}

    def origin(props: dict[str, str]) -> str:
        uid = props.get("UniqueID", "")
        # an object without original: under its own id, so it reads as removed
        name = _canonical(props.get("WiringDiagramOriginUniqueId") or f"?{uid}")
        origin_of[uid] = name
        return name

    for i, props in doc.top():
        kind = LAYOUT_RECORDS.get(props.get("RECORD", ""))
        if kind:
            out[kind][origin(props)] = doc.simple(i, kind, origin=True)
        elif props.get("RECORD") == "106":
            own, parameters = doc.texts(i)
            connector = Obj(
                kind="connectors",
                designator=own.get("Designator", ""),
                fields={"part": _part(props)},
                parameters=parameters,
                parts={"associated": doc.parts(i, "125", True).get(0, [])},
            )
            for p, pin in doc.pins(i):
                connector.pins[origin(pin)] = doc.pin(p, origin=True)
            out["connectors"][origin(props)] = connector
    # A reference names the layout object, or still the wiring object itself
    known = {name for objects in out.values() for name in objects}

    def name_of(uid: str, kind: str) -> str | None:
        name = origin_of.get(uid) or _canonical(uid)
        return name if not kind or name in known else None

    _relink(out, name_of)
    return out


# --- Wiring diagrams -----------------------------------------------------------


def _joined_wires(
    wires: dict[str, Obj], breaks: set[str]
) -> dict[str, tuple[str, Obj]]:
    """Wires interrupted by wire breaks: part id -> (joined id, joined wire).
    The parts have one name (case ignored) and both ends connected, and exactly two
    ends in all sit on something else than a wire break (PartialWiresBaseCollector)."""
    named: dict[str, list[str]] = defaultdict(list)
    for uid, w in wires.items():
        if all(w.fields["ends"]):
            named[w.designator.lower()].append(uid)
    out: dict[str, tuple[str, Obj]] = {}
    for uids in named.values():
        ends = [e for u in uids for e in wires[u].fields["ends"] if e not in breaks]
        if len(uids) < 2 or len(ends) != 2:
            continue
        parts = [wires[u] for u in uids]
        part_ids = {w.fields["part"] for w in parts}
        part = min(part_ids, key=lambda p: (p[3], p[0].lower()))
        if len(part_ids) > 1:
            part = (*part[:5], None)  # Altium mixes up the library name then
        parameters: dict[str, tuple[str, str]] = {}
        for name, text in (p for w in parts for p in w.parameters):
            old = parameters.get(name.lower())
            if old is None:
                parameters[name.lower()] = (name, text)
            else:
                parameters[name.lower()] = (
                    min(old[0], name, key=ALNUM), min(old[1], text, key=ALNUM),
                )
        joined = Obj(
            kind="wires",
            designator=parts[0].designator,
            fields={
                "comment": min((w.fields["comment"] for w in parts), key=ALNUM),
                "description": min((w.fields["description"] for w in parts), key=ALNUM),
                "colour": min(w.fields["colour"] for w in parts),
                "part": part,
                "ends": tuple(ends),
            },
            parameters=list(parameters.values()),
            links={
                name: (kind, frozenset().union(*(w.links[name][1] for w in parts)))
                for name, (kind, _) in parts[0].links.items()
            },
        )
        uid = _canonical("#".join(uids))
        for u in uids:
            out[u] = (uid, joined)
    return out


def _joined_connectors(docs: list[_Records]) -> list[list[tuple[_Records, int]]]:
    """The components that are one connector: alone, or the placed parts of a
    multi-part one (same designator and part, each part number once)."""
    groups: list[list[tuple[_Records, int]]] = []
    open_groups: dict[tuple, list[list[tuple[_Records, int]]]] = defaultdict(list)
    components = [
        (doc, i) for doc in docs for i, p in doc.top() if p.get("RECORD") == "106"
    ]
    components.sort(
        key=lambda c: (
            _number(c[0].records[c[1]], "CurrentPartId", 1),
            c[0].records[c[1]].get("UniqueID", ""),
        )
    )
    for doc, i in components:
        props = doc.records[i]
        count = _number(props, "PartCount", 2) - 1
        designator = doc.texts(i)[0].get("Designator", "")
        if count <= 1 or "?" in designator:
            groups.append([(doc, i)])
            continue
        part = _part(props)
        key = (designator, props.get("LibReference", ""), part[5], *part[2:5])
        number = _number(props, "CurrentPartId", 1)
        for group in open_groups[key]:
            taken = {_number(d.records[k], "CurrentPartId", 1) for d, k in group}
            if len(group) < count and number not in taken:
                group.append((doc, i))
                break
        else:
            open_groups[key].append([(doc, i)])
            groups.append(open_groups[key][-1])
    return groups


def _wiring_connector(group: list[tuple[_Records, int]]) -> tuple[str, Obj]:
    doc, first = group[0]
    props = doc.records[first]
    parameters: dict[str, tuple[str, str]] = {}
    pins: list[tuple[str, Obj, bool]] = []  # (id, pin, shared by the parts)
    placed = {_number(d.records[i], "CurrentPartId", 1) for d, i in group}
    several = _number(props, "PartCount", 2) - 1 > 1
    parts: list = []
    for n, (d, i) in enumerate(group):
        current = _number(d.records[i], "CurrentPartId", 1)
        texts = d.texts(i)[1]
        if len(group) == 1:
            all_parameters = texts
        for name, text in texts:
            parameters.setdefault(name, (name, text))
        parts += d.parts(i, "125", False).get(0, [])
        for p, pin in d.pins(i):
            part = _number(pin, "OwnerPartId")
            if several and part > 0 and part != current and (n or part in placed):
                continue
            pins.append((pin.get("UniqueID", ""), d.pin(p, False), several and part <= 0))
    kept: dict[str, Obj] = {}
    shared: dict[str, str] = {}
    for uid, pin, common in pins:
        if common and pin.designator in shared:
            # A pin all parts share: the first that has cavity parts, else the first
            old = shared[pin.designator]
            if pin.parts and not kept[old].parts:
                del kept[old]
            else:
                continue
        if common:
            shared[pin.designator] = uid
        kept[uid] = pin
    return (
        _canonical("#".join(d.records[i].get("UniqueID", "") for d, i in group)),
        Obj(
            kind="connectors",
            designator=doc.texts(first)[0].get("Designator", ""),
            fields={"part": _part(props)},
            parameters=all_parameters if len(group) == 1 else list(parameters.values()),
            pins=kept,
            parts={"associated": parts},
        ),
    )


def wiring_snapshot(documents: list[list[dict[str, str]]]) -> Snapshot:
    """What an import takes from a project's wiring diagrams (their FileHeader
    records, header first), each object under its id."""
    docs = [_Records(records[1:]) for records in documents]
    out: Snapshot = {kind: {} for kind in KINDS}
    wires: dict[str, Obj] = {}
    breaks: set[str] = set()
    for doc in docs:
        for i, props in doc.top():
            kind = WIRING_RECORDS.get(props.get("RECORD", ""))
            uid = _canonical(props.get("UniqueID", ""))
            if kind == "wires":
                wires[uid] = doc.simple(i, kind, origin=False)
            elif kind:
                out[kind][uid] = doc.simple(i, kind, origin=False)
            elif props.get("RECORD") == "130":
                breaks.add(uid)
    for group in _joined_connectors(docs):
        uid, connector = _wiring_connector(group)
        out["connectors"][uid] = connector

    joined = _joined_wires(wires, breaks)
    # Imported: wires met from an imported object, connected at both ends
    reached: set[str] = set()
    for kind, objects in out.items():
        for obj in objects.values():
            reached |= obj.links.get("wires", ("", frozenset()))[1]
            for pin in obj.pins.values():
                reached |= pin.links["wires"][1]
    for uid in reached:
        w = wires.get(uid)
        if w is not None and all(w.fields["ends"]):
            name, whole = joined.get(uid, (uid, w))
            out["wires"][name] = whole
    known = {name for objects in out.values() for name in objects}

    def name_of(uid: str, kind: str) -> str | None:
        name = joined[uid][0] if uid in joined else _canonical(uid)
        return name if not kind or name in known else None

    _relink(out, name_of)
    return out


# --- Comparison ----------------------------------------------------------------


def _labels(*snapshots: Snapshot) -> dict[str, str]:
    names: dict[str, str] = {}
    for snapshot in snapshots:
        for objects in snapshot.values():
            for uid, obj in objects.items():
                names[uid] = obj.designator or uid
                for pin_uid, pin in obj.pins.items():
                    names[pin_uid] = f"{obj.designator}.{pin.designator}"
    return names


def _shown(value: Any) -> str:
    return str(value) if value not in ("", None) else "(none)"


def _part_texts(old: tuple[str, ...], new: tuple[str, ...], what: str) -> list[str]:
    """Differences between two parts; None in either one is not compared."""
    if None not in (old[5], new[5]) and old[5].lower() != new[5].lower():
        library = [f"{what} library: {_shown(old[5])} -> {_shown(new[5])}"]
    else:
        library = []
    if old[0].lower() != new[0].lower():
        return [f"{what}: {_shown(old[0])} -> {_shown(new[0])}", *library]
    if old[2:5] != new[2:5]:
        return [f"{what} {_shown(new[0])}: another revision in the managed library", *library]
    if old[1] != new[1]:
        return [f"{what} {_shown(new[0])}: component type {old[1]} -> {new[1]}", *library]
    return library


def _parameter_texts(old: Parameters, new: Parameters) -> list[str]:
    """Altium's rule: as many, and every new name and value among the old."""
    if len(old) == len(new) and set(new) <= set(old):
        return []
    was, now = dict(old), dict(new)
    texts = [
        f"parameter {name}: {_shown(was.get(name))} -> {_shown(now.get(name))}"
        if name in was and name in now
        else f"parameter {name}: {'removed' if name in was else 'added'}"
        for name in dict.fromkeys([*now, *was])
        if was.get(name) != now.get(name)
    ]
    return texts or [f"parameters: {len(old)} -> {len(new)}"]


def _parts_texts(old: list, new: list, what: str) -> list[str]:
    """Differences between two ordered lists of parts."""
    if len(old) != len(new):
        names = [", ".join(p[2][0] or p[1] or "?" for p in parts) for parts in (old, new)]
        return [f"{what}: {_shown(names[0])} -> {_shown(names[1])}"]
    texts: list[str] = []
    for (uid1, des1, part1, par1), (uid2, des2, part2, par2) in zip(old, new, strict=True):
        if des1.lower() != des2.lower():
            texts.append(f"{what} designator: {_shown(des1)} -> {_shown(des2)}")
        found = _part_texts(part1, part2, what)
        found += [f"{what} {t}" for t in _parameter_texts(par1, par2)]
        if not found and _canonical(uid1) != _canonical(uid2):
            found = [f"{what} {_shown(part2[0])}: placed anew"]
        texts += found
    return texts


def _renewed_pins(old: Obj, new: Obj) -> dict[str, str]:
    """Pins of a connector that a view rendered in the layout drawing replaced: they
    no longer name their originals. {id in old: id of the pin in new with the same
    designator}."""
    lost = {u: p.designator for u, p in old.pins.items() if u.startswith("?")}
    free = {u: p.designator for u, p in new.pins.items() if u not in old.pins}
    by_name = {
        name: uid for uid, name in free.items() if list(free.values()).count(name) == 1
    }
    return {
        u: by_name[name]
        for u, name in lost.items()
        if name in by_name and list(lost.values()).count(name) == 1
    }


def _repeated_parameters(old: Obj, new: Obj) -> Parameters:
    """Parameters old lacks that only repeat a cavity part of the pin new (Crimp = the
    crimp's part number). A pin replaced by a rendered view has lost them, but the
    cavity part itself is still there and is compared."""
    had = {name for name, _ in old.parameters}
    parts = {
        (kind, part[0]) for kind, listed in new.parts.items() for _, _, part, _ in listed
    }
    return [p for p in new.parameters if p[0] not in had and (p[0].lower(), p[1]) in parts]


def _differences(
    old: Obj, new: Obj, names: dict[str, str], gone: dict[str, set[str]], joined: bool = False
) -> list[str]:
    """How new differs from old. References to objects that were added or removed
    as a whole (gone) are not repeated. The ends of a wire joined from parts have
    no order: it follows the order of the parts."""

    def listed(uids: Any) -> str:
        return _shown(", ".join(sorted((names.get(u, u) for u in uids), key=ALNUM)))

    texts: list[str] = []
    if old.designator != new.designator:
        texts.append(f"designator: {_shown(old.designator)} -> {_shown(new.designator)}")
    for name in dict.fromkeys([*new.fields, *old.fields]):
        a, b = old.fields.get(name), new.fields.get(name)
        if name == "part":
            texts += _part_texts(a, b, "part")
        elif name == "ends":
            if Counter(a) != Counter(b) if joined else a != b:
                texts.append(
                    f"ends: {' - '.join(_shown(names.get(u, u)) for u in a)} -> "
                    f"{' - '.join(_shown(names.get(u, u)) for u in b)}"
                )
        elif a != b:
            texts.append(f"{name}: {_shown(a)} -> {_shown(b)}")
    for name in dict.fromkeys([*new.links, *old.links]):
        kind, now = new.links.get(name, ("", frozenset()))
        kind2, was = old.links.get(name, ("", frozenset()))
        if (was ^ now) - gone[kind or kind2]:
            texts.append(f"{name}: {listed(was)} -> {listed(now)}")
    for name in dict.fromkeys([*new.parts, *old.parts]):
        what = f"{name} part"
        texts += _parts_texts(old.parts.get(name, []), new.parts.get(name, []), what)
    texts += _parameter_texts(old.parameters, new.parameters)
    for uid in dict.fromkeys([*new.pins, *old.pins]):
        a, b = old.pins.get(uid), new.pins.get(uid)
        if a is None or b is None:
            pin = a or b
            texts.append(f"pin {pin.designator}: {'added' if a is None else 'removed'}")
            continue
        # not compared: a pin's own designator, and what compare_snapshots calls renewed
        a = replace(a, designator=b.designator)
        repeated = _repeated_parameters(a, b)
        b = replace(b, parameters=[p for p in b.parameters if p not in repeated])
        texts += [f"pin {b.designator} {t}" for t in _differences(a, b, names, gone)]
    return texts


def _ends_renamed(obj: Obj, alias: dict[str, str]) -> Obj:
    ends = obj.fields.get("ends")
    if not ends or not alias.keys() & set(ends):
        return obj
    return replace(obj, fields={**obj.fields, "ends": tuple(alias.get(u, u) for u in ends)})


def compare_snapshots(old: Snapshot, new: Snapshot) -> list[dict[str, Any]]:
    """What turns old into new: [{"kind", "designator", "change": "added" / "removed" /
    "updated", "differences": ["part: A -> B", ...] (updated only)}], in the order of
    KINDS and by name.

    Not counted as a difference, although Altium's import updates the connector: pins
    of old that lack the id of their original, or a parameter that only repeats their
    cavity part, as after a view rendered in the layout drawing replaced them. Such a
    connector has "pins_renewed": True on its row, or a row of its own with the change
    "pins_renewed" when nothing else differs."""
    names = _labels(old, new)
    renewed: set[str] = set()
    alias: dict[str, str] = {}
    connectors = dict(old["connectors"])
    for uid, b in new["connectors"].items():
        a = connectors.get(uid)
        if a is None:
            continue
        pairs = _renewed_pins(a, b)
        if pairs:
            alias.update(pairs)
            pins = {pairs.get(u, u): pin for u, pin in a.pins.items()}
            a = connectors[uid] = replace(a, pins=pins)
        if pairs or any(
            _repeated_parameters(a.pins[u], pin) for u, pin in b.pins.items() if u in a.pins
        ):
            renewed.add(uid)
    old = {**old, "connectors": connectors}
    gone: dict[str, set[str]] = defaultdict(set)
    for kind in KINDS:
        gone[kind] = set(old[kind]) ^ set(new[kind])
    out: list[dict[str, Any]] = []
    for kind in KINDS:
        rows = []
        for uid in dict.fromkeys([*old[kind], *new[kind]]):
            a, b = old[kind].get(uid), new[kind].get(uid)
            row = {"kind": kind, "designator": (b or a).designator or uid}
            if a is None or b is None:
                rows.append({**row, "change": "added" if a is None else "removed"})
            elif texts := _differences(_ends_renamed(a, alias), b, names, gone, "#" in uid):
                rows.append({**row, "change": "updated", "differences": texts})
                if kind == "connectors" and uid in renewed:
                    rows[-1]["pins_renewed"] = True
            elif kind == "connectors" and uid in renewed:
                rows.append({**row, "change": "pins_renewed"})
        out += sorted(rows, key=lambda r: ALNUM(r["designator"]))
    return out


# --- Files ---------------------------------------------------------------------


def read_layout(path: Path | str) -> Snapshot | None:
    """layout_snapshot of a saved .LdrDoc; None when it cannot be read."""
    try:
        return layout_snapshot(extract_ole_records(path, "FileHeader"))
    except Exception:  # noqa: BLE001 - the caller reports what it needs of the file
        return None


def summarize(changes: list[dict[str, Any]]) -> dict[str, Any]:
    """compare_snapshots output for a tool's answer: {"counts": {"wires": {"added": 1,
    "updated": 2}, ...}, "first": the first MAX_LISTED changes (with as many
    differences each), "connectors_with_renewed_pins"}; empty keys left out."""
    real = [c for c in changes if c["change"] != "pins_renewed"]
    counts: dict[str, dict[str, int]] = {}
    for c in real:
        kind = counts.setdefault(c["kind"], {})
        kind[c["change"]] = kind.get(c["change"], 0) + 1
    first = []
    for c in real[:MAX_LISTED]:
        texts = c.get("differences", [])
        if len(texts) > MAX_LISTED:
            more = f"... and {len(texts) - MAX_LISTED} more"
            c = {**c, "differences": [*texts[:MAX_LISTED], more]}
        first.append(c)
    renewed = [
        c["designator"] for c in changes
        if c["change"] == "pins_renewed" or c.get("pins_renewed")
    ]
    return {
        **({"counts": counts, "first": first} if real else {}),
        **({"connectors_with_renewed_pins": renewed} if renewed else {}),
    }


_ORPHAN = "the layout object names no wiring object: an import neither updates nor removes it"
_SHIELD_STYLE = "an import takes a drain connection added to a shield, not one taken away"


def split_unimportable(
    old: Snapshot, changes: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """compare_snapshots output (old: the layout) as (what an import changes, what no
    import ever does, each with its "reason"). Altium's importer copies every field
    compared here once its own comparison sees a difference, except for two cases:

    - WiringLayoutSynchronizer.CollectLayoutObjects passes over a layout object without
      the id of its original, so it is never removed (its original is added beside it).
    - SynchronizationObjectsComparator compares a plain shield with a layout shield that
      has a drain connection as two plain ones: that connection alone is no difference."""
    orphans = Counter(
        (kind, obj.designator or uid)
        for kind, objects in old.items()
        for uid, obj in objects.items()
        if uid.startswith("?")
    )
    plain = f"style: {SHIELD_WITH_CONNECTION} -> 0"
    imported, never = [], []
    for c in changes:
        key = (c["kind"], c["designator"])
        texts = c.get("differences", [])
        if c["change"] == "removed" and orphans[key]:
            orphans[key] -= 1
            never.append({**c, "reason": _ORPHAN})
        elif c["kind"] == "shields" and plain in texts and all(
            t == plain or t.startswith("drain wires: ") for t in texts
        ):
            never.append({**c, "reason": _SHIELD_STYLE})
        else:
            imported.append(c)
    return imported, never


def difference_texts(report: dict[str, Any]) -> list[str]:
    """One line for each change listed first in an out_of_date report."""
    out = []
    for c in report.get("first", []):
        texts = c.get("differences")
        what = f"{c['kind'].replace('_', '-')[:-1]} {c['designator']}"
        if texts:
            more = f" (and {len(texts) - 1} more)" if len(texts) > 1 else ""
            out.append(f"{what} {texts[0]}{more}")
        else:
            out.append(f"{what} not {c['change']}")
    return out


def points_to_remove(layout: dict[str, Any], removed: list[str]) -> list[str]:
    """Connection points Altium removes with the connectors it removes (removed:
    designators): those that hold only that connector, and all its pins. layout:
    parse_ldrdoc output."""
    pin_count = {c["designator"]: c.get("pin_count") for c in layout.get("connectors", [])}
    return [
        cp["designator"] or cp["unique_id"]
        for cp in layout.get("connection_points", [])
        if len(held := cp.get("objects", [])) == 1
        and held[0] in removed
        and len(cp.get("pins", {}).get(held[0], [])) == pin_count.get(held[0])
    ]


def project_of(layout_path: Path) -> Path | None:
    """The harness project (.PrjHar) in the drawing's folder that lists it."""
    for project in sorted(layout_path.parent.glob("*.PrjHar")):
        for doc in parse_prjhar(project)["documents"]:
            if (project.parent / doc["path"]).resolve() == layout_path.resolve():
                return project
    return None


def out_of_date(layout_path: Path | str, layout: dict[str, Any] | None = None) -> dict[str, Any]:
    """What Altium's Import Changes would change in a saved layout drawing, from the
    saved files alone: {"up_to_date": True / False, "project", summarize()'s keys,
    "connection_points_to_remove" (needs layout, its parse_ldrdoc output),
    "not_imported" (split_unimportable: differences that stay, not counted)}.
    up_to_date is None with a "reason" when that cannot be told. Never raises."""
    path = Path(layout_path)
    try:
        project = project_of(path)
        if project is None:
            return {"up_to_date": None, "reason": "no .PrjHar beside the drawing lists it"}
        sheets = [
            project.parent / doc["path"]
            for doc in parse_prjhar(project)["documents"]
            if doc["kind"] == "HarnessWiringDiagram"
        ]
        missing = [s.name for s in sheets if not s.is_file()]
        if missing or not sheets:
            why = f"wiring diagrams not found: {', '.join(missing)}" if missing else (
                "the project has no wiring diagram"
            )
            return {"up_to_date": None, "reason": why}
        source = wiring_snapshot([extract_ole_records(s, "FileHeader") for s in sheets])
        drawn = layout_snapshot(extract_ole_records(path, "FileHeader"))
        changes, never = split_unimportable(drawn, compare_snapshots(drawn, source))
    except Exception as e:  # noqa: BLE001 - extra information, never fails the caller
        return {"up_to_date": None, "reason": f"not compared: {e}"}
    summary = summarize(changes)
    out: dict[str, Any] = {
        "up_to_date": "counts" not in summary, "project": project.name, **summary,
    }
    if never:
        out["not_imported"] = never[:MAX_LISTED]
    removed = [
        c["designator"] for c in changes
        if c["kind"] == "connectors" and c["change"] == "removed"
    ]
    if layout and (points := points_to_remove(layout, removed)):
        out["connection_points_to_remove"] = points
    return out
