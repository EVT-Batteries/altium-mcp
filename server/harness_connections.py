"""Connections of a harness wiring diagram, as Altium's harness checks see them.

Works on harness_parser.parse_wirdoc output (one sheet, or every sheet of a
project) and needs no Altium. Ports of Altium 26.12.2 (decompiled):

- Logical signals (RECORD 112): the connections a multi-board design intends.
  Whether one is wired follows SchDataHarnessLogicalSignal.IsFullyConnected;
  wrong pins and shorted nets follow WireTerminatedAtWrongPinCheck and
  ShortedNetsCheck.
- Taps: UnnecessaryTapObjectCheck, UnconnectedTapObjectCheck, UnwiredTapObjectCheck.
- Segments of one wire joined by wire breaks: PartialWiresBaseCollector.

All of them go by the attachments Altium stored (UniqueIDs), never by position: a
wire end that only lies on a pin is open in Altium.

mark_connections is no such port: it groups the pins that the drawn wiring joins,
for the net lists. Altium has no such group (its compile gives one net per wire,
named after the wire; the comment, our net name, joins nothing there).
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable
from typing import Any

# (sheet name, parse_wirdoc output)
Sheet = tuple[str, dict[str, Any]]

# A wire without a net name: no comment ("?" in the reader), or an empty one,
# which Altium saves as "*"
UNNAMED = (None, "", "?", "*")

# Altium's name of each check, with its report level in a new harness project
UNWIRED = ("unwired_connection", "Error", "Unwired connection")
WRONG_PIN = ("wrong_pin", "Error", "Electrical mismatch - wire terminated at a wrong pin")
SHORTED = ("shorted_nets", "Error", "Electrical mismatch - shorted nets")
TAP_UNNECESSARY = ("unnecessary_tap", "Warning", "Unnecessary Tap")
TAP_EMPTY = ("empty_tap", "Warning", "Empty Tap object")
TAP_UNWIRED = ("tap_without_through_wire", "Error", "No tapped Wire in Tap object")
SEGMENTS = (
    "segment_mismatch", "Error", "Mismatched parameters in connected wire segments",
)


class Groups:
    """Union-find over hashable ids."""

    def __init__(self) -> None:
        self._parent: dict[Hashable, Hashable] = {}

    def find(self, item: Hashable) -> Hashable:
        self._parent.setdefault(item, item)
        while self._parent[item] != item:
            self._parent[item] = self._parent[self._parent[item]]
            item = self._parent[item]
        return item

    def join(self, a: Hashable, b: Hashable) -> None:
        self._parent[self.find(a)] = self.find(b)


def _ends(wire: dict[str, Any]) -> tuple[str, str]:
    """UniqueIDs of the objects a wire's two ends are attached to ('' = open)."""
    return wire.get("end_vertex1_conn_uid") or "", wire.get("end_vertex2_conn_uid") or ""


def _end_points(wire: dict[str, Any]) -> list[tuple[float, float]]:
    pts = wire.get("points") or []
    return [(pts[0], pts[1]), (pts[-2], pts[-1])] if len(pts) >= 4 else []


def _taps(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in parsed.get("splices", []) if s.get("style") == "tap"]


def _attached_wires(parsed: dict[str, Any]) -> dict[str, set[str]]:
    """Object UniqueID -> UniqueIDs of the wires ending on it (a tap's through
    wire is not one of them)."""
    at: dict[str, set[str]] = defaultdict(set)
    for w in parsed.get("wires", []):
        for end in _ends(w):
            if end:
                at[end].add(w["unique_id"])
    owners = [p for c in parsed.get("connectors", []) for p in c.get("pins", [])]
    for obj in [*owners, *parsed.get("splices", [])]:
        at[obj.get("unique_id", "")].update(obj.get("connected_wire_uids") or [])
    at.pop("", None)
    return at


def mark_wired_signals(parsed: dict[str, Any]) -> None:
    """Set "wired" on every logical signal of a sheet as Altium computes
    IsFullyConnected: following the wires from one end (through splices, taps,
    no-connects and pins, not through wire breaks), a wire that is attached to
    no pin but the signal's own two has a vertex on the other end. An unwired
    signal whose two ends are joined all the same gets "joined_otherwise"."""
    signals = parsed.get("logical_signals") or []
    if not signals:
        return
    wires = {w["unique_id"]: w for w in parsed.get("wires", [])}
    at = _attached_wires(parsed)
    taps = _taps(parsed)
    through = {t["unique_id"]: t["through_wire_uid"] for t in taps if t["through_wire_uid"]}
    on_wire: dict[str, list[str]] = defaultdict(list)
    for tap, wire in through.items():
        on_wire[wire].append(tap)
    # Not counted among the pins a wire is attached to (GetConnectedToPins)
    joints = {o["unique_id"] for k in ("splices", "wire_breaks") for o in parsed.get(k, [])}
    breaks = {b["unique_id"] for b in parsed.get("wire_breaks", [])}
    spots = {
        p["unique_id"]: (p["hot_end"]["x"], p["hot_end"]["y"])
        for c in parsed.get("connectors", [])
        for p in c.get("pins", [])
    }
    spots.update({n["unique_id"]: (n["x"], n["y"]) for n in parsed.get("no_connects", [])})

    def reaches(start: str, goal: str) -> bool:
        seen: set[str] = set()
        todo = list(at.get(start, ()))
        while todo:
            uid = todo.pop()
            wire = wires.get(uid)
            if wire is None or uid in seen:
                continue
            seen.add(uid)
            ends = [e for e in _ends(wire) if e]
            pts = wire.get("points") or []
            if {e for e in ends if e not in joints} <= {start, goal} and spots[goal] in zip(
                pts[0::2], pts[1::2]
            ):
                return True
            for end in ends:
                if end not in breaks:
                    todo.extend(at.get(end, ()))
                if end in through:
                    todo.append(through[end])
            for tap in on_wire.get(uid, ()):
                todo.extend(at.get(tap, ()))
        return False

    joined = _joined_by_any_means([("", parsed)])
    for s in signals:
        a, b = s["end1_uid"], s["end2_uid"]
        s["wired"] = a in spots and b in spots and (reaches(a, b) or reaches(b, a))
        if not s["wired"] and a in spots and b in spots and joined.find((0, a)) == joined.find((0, b)):
            s["joined_otherwise"] = True


def _joined_by_any_means(sheets: list[Sheet]) -> Groups:
    """What wires join on the sheets, attached to it or only lying on it: objects
    (sheet number, UniqueID, else position) and wires ("wire", id()). Joined
    through pins, splices, taps, no-connects and the breaks of a broken wire."""
    groups = Groups()
    for n, (_, parsed) in enumerate(sheets):
        by_uid = {w["unique_id"]: w for w in parsed.get("wires", []) if w.get("unique_id")}
        at_spot: dict[tuple[float, float], Hashable] = {}
        nodes: set[Hashable] = set()

        def add(uid: str, x: float, y: float) -> Hashable:
            node = (n, uid or (x, y))
            nodes.add(node)
            groups.join(node, at_spot.setdefault((x, y), node))
            return node

        for kind in ("wire_breaks", "no_connects"):
            for o in parsed.get(kind, []):
                add(o["unique_id"], o["x"], o["y"])
        for c in parsed.get("connectors", []):
            for p in c.get("pins", []):
                add(p["unique_id"], p["hot_end"]["x"], p["hot_end"]["y"])
        for s in parsed.get("splices", []):
            node = add(s["unique_id"], s["location"]["x"], s["location"]["y"])
            for uid in (s.get("through_wire_uid"), *(s.get("connected_wire_uids") or [])):
                if uid in by_uid:
                    groups.join(node, ("wire", id(by_uid[uid])))
        for w in parsed.get("wires", []):
            for uid, spot in zip(_ends(w), _end_points(w) or (None, None)):
                end = (n, uid) if (n, uid) in nodes else at_spot.get(spot)
                if end:
                    groups.join(end, ("wire", id(w)))
    for name, segments in _broken_wires(sheets).items():
        if "?" not in name:  # not annotated: possibly different wires
            for _, wire in segments[1:]:
                groups.join(("wire", id(segments[0][1])), ("wire", id(wire)))
    return groups


def distinct_names(items: Iterable[tuple[str, str, str]]) -> list[str]:
    """A text of its own for each (name, id, sheet): "name (id)", with the sheet
    where several have that (a copied sheet keeps its UniqueIDs), numbered where
    even this repeats."""
    items = list(items)
    names = [f"{name} ({uid})" for name, uid, _ in items]
    count = Counter(names)
    names = [
        f"{name} ({uid}, {sheet})" if sheet and count[text] > 1 else text
        for text, (name, uid, sheet) in zip(names, items)
    ]
    count, seen = Counter(names), Counter()
    for n, text in enumerate(names):
        if count[text] > 1:
            seen[text] += 1
            names[n] = f"{text} #{seen[text]}"
    return names


def _join_shared_pins(sheets: list[Sheet], groups: Groups) -> None:
    """Join the copies of a pin that several parts of a connector show."""
    sheet_no = {id(c): n for n, (_, p) in enumerate(sheets) for c in p.get("connectors", [])}
    for _, parts in connector_parts(sheets):
        copies: dict[tuple[str, int], Hashable] = {}
        for c in parts:
            nth: Counter[str] = Counter()  # pins of one number on one part stay apart
            for p in c.get("pins", []) if len(parts) > 1 else []:
                number = p["designator"]
                node = _pin_node(sheet_no[id(c)], p)
                if number:
                    groups.join(node, copies.setdefault((number, nth[number]), node))
                    nth[number] += 1


def _pin_node(sheet_no: int, pin: dict[str, Any]) -> Hashable:
    """A pin's id in _joined_by_any_means."""
    return sheet_no, pin["unique_id"] or (pin["hot_end"]["x"], pin["hot_end"]["y"])


def mark_connections(sheets: list[Sheet]) -> None:
    """Set "connection" on every pin: the same text on all pins the wiring joins,
    on one sheet or over the wire breaks of a project's sheets, None on a pin
    without a wire. It is the first designator of the connection's wires, with
    the wire's UniqueID where that names several (distinct_names). A pin that
    several parts of a connector show is one pin: its wires are joined.

    A pin whose wires have no net name gets a "net" label all the same: a name
    another wire or pin of its connection has, else the connection
    ("net_unnamed": True). Called again with more sheets, it corrects these."""
    groups = _joined_by_any_means(sheets)
    all_wires = [(sheet, w) for sheet, parsed in sheets for w in parsed.get("wires", [])]
    sheet_of = {id(w): sheet for sheet, w in all_wires}
    reached = {groups.find(("wire", id(w))) for _, w in all_wires}
    wired = {
        id(p)
        for n, (_, parsed) in enumerate(sheets)
        for c in parsed.get("connectors", [])
        for p in c.get("pins", [])
        if groups.find(_pin_node(n, p)) in reached
    }
    _join_shared_pins(sheets, groups)
    wires: dict[Hashable, list[dict[str, Any]]] = defaultdict(list)
    for _, w in all_wires:
        wires[groups.find(("wire", id(w)))].append(w)
    pins: dict[Hashable, list[dict[str, Any]]] = defaultdict(list)
    for n, (_, parsed) in enumerate(sheets):
        for c in parsed.get("connectors", []):
            for p in c.get("pins", []):
                p["connection"] = None
                if p.pop("net_unnamed", False):
                    p["net"] = None
                if id(p) in wired:
                    pins[groups.find(_pin_node(n, p))].append(p)
    for joined in wires.values():  # W2 before W10
        joined.sort(key=lambda w: [
            (int(t), "") if t.isdecimal() else (0, t)
            for t in re.split(r"([0-9]+)", w["designator"])
        ])
    heads = Counter(joined[0]["designator"] for joined in wires.values())
    taken = {w["net"] for joined in wires.values() for w in joined}
    taken |= {p["net"] for found in pins.values() for p in found}
    exact_names = distinct_names(
        (w["designator"], str(w["unique_id"] or w["index"]), sheet_of[id(w)])
        for w, *_ in wires.values()
    )
    for (root, joined), exact in zip(wires.items(), exact_names):
        first = joined[0]["designator"]
        connection = exact if heads[first] > 1 else first
        found = pins.get(root, [])
        named = next((x["net"] for x in [*joined, *found] if x["net"] not in UNNAMED), None)
        for p in found:
            p["connection"] = connection
            if p["net"] in UNNAMED:
                p["net"] = named or (exact if connection in taken else connection)
                if not named:
                    p["net_unnamed"] = True


def connector_parts(sheets: list[Sheet]) -> list[tuple[str, list[dict[str, Any]]]]:
    """The connectors of the sheets, each (sheet of its first part, its objects in
    part order). The parts of one connector, on any sheet, have one designator
    (annotated), one symbol, source library and part count, and each part occurs
    once. Any others that share a designator are different connectors.

    Modelled on Altium's MultipartComponentData, but not the same: that compares
    the vault GUIDs too, which the reader does not have for connectors, and
    Altium's collector (MultipartComponentBaseCollector) picks the group of an
    object by its designator alone."""
    objects = [(sheet, c) for sheet, parsed in sheets for c in parsed.get("connectors", [])]
    groups: list[list[tuple[str, dict[str, Any]]]] = []
    for sheet, c in sorted(objects, key=lambda o: (o[1]["current_part_id"], o[1]["unique_id"])):
        group = None
        if c["part_count"] > 1 and "?" not in c["designator"]:
            group = next(
                (
                    g
                    for g in groups
                    if all(
                        g[0][1][k] == c[k]
                        for k in ("designator", "lib_reference", "source_library", "part_count")
                    )
                    and c["current_part_id"] not in [o["current_part_id"] for _, o in g]
                ),
                None,
            )
        if group is None:
            groups.append([(sheet, c)])
        else:
            group.append((sheet, c))
    order = {id(c): n for n, (_, c) in enumerate(objects)}
    groups.sort(key=lambda g: min(order[id(c)] for _, c in g))
    return [(g[0][0], [c for _, c in g]) for g in groups]


def _issue(check: tuple[str, str, str], sheet: str, detail: str, wires: Iterable[str] = (),
           at: dict[str, float] | None = None) -> dict[str, Any]:
    kind, level, name = check
    return {"kind": kind, "level": level, "type": name, "sheet": sheet,
            "detail": f"{sheet}: {detail}", "wires": sorted(set(wires)), "at": at}


def _broken_wires(sheets: list[Sheet]) -> dict[str, list[tuple[int, dict[str, Any]]]]:
    """Designator (case folded) -> its segments (sheet number, wire): the wires
    of that designator ending on a wire break of the same name, on any sheet."""
    segments: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for n, (_, parsed) in enumerate(sheets):
        breaks = {
            (key, (b.get("designator") or "").casefold())
            for b in parsed.get("wire_breaks", [])
            for key in (b.get("unique_id"), (b["x"], b["y"]))
            if key and b.get("designator")
        }
        for w in parsed.get("wires", []):
            name = w.get("designator", "").casefold()
            if any((k, name) in breaks for k in [*_ends(w), *_end_points(w)]):
                segments[name].append((n, w))
    return {name: found for name, found in segments.items() if len(found) > 1}


def _wired_groups(sheets: list[Sheet]) -> Groups:
    """The objects (sheet number, UniqueID) that wires join, as Altium's checks
    collect them: a wire broken over several places counts as one wire between
    its two outer ends when it has exactly two (HarnessCompoundWire)."""
    groups = Groups()
    breaks = [{b["unique_id"] for b in p.get("wire_breaks", [])} for _, p in sheets]
    taps_on: dict[tuple[int, str], list[str]] = defaultdict(list)
    for n, (_, parsed) in enumerate(sheets):
        for t in _taps(parsed):
            if t["through_wire_uid"]:
                taps_on[(n, t["through_wire_uid"])].append(t["unique_id"])

    def join(ends: list[tuple[int, str]], segments: list[tuple[int, dict[str, Any]]]) -> None:
        groups.join(*ends)
        for n, w in segments:
            for tap in taps_on.get((n, w["unique_id"]), ()):
                groups.join(ends[0], (n, tap))

    done: set[tuple[int, str]] = set()
    for segments in _broken_wires(sheets).values():
        segments = [(n, w) for n, w in segments if all(_ends(w))]
        outer = [(n, e) for n, w in segments for e in _ends(w) if e not in breaks[n]]
        if len(segments) > 1 and len(outer) == 2:
            join(outer, segments)
            done.update((n, w["unique_id"]) for n, w in segments)
    for n, (_, parsed) in enumerate(sheets):
        for w in parsed.get("wires", []):
            if all(_ends(w)) and (n, w["unique_id"]) not in done:
                join([(n, e) for e in _ends(w)], [(n, w)])
    return groups


def signal_issues(sheets: list[Sheet]) -> list[dict[str, Any]]:
    """Unwired connections, wires on a wrong pin and shorted nets, judged by the
    sheets' logical signals. Sheets without any give nothing."""
    if not any(parsed.get("logical_signals") for _, parsed in sheets):
        return []
    issues: list[dict[str, Any]] = []
    wired = _wired_groups(sheets)
    for n, (sheet, parsed) in enumerate(sheets):
        signals = parsed.get("logical_signals") or []
        # Altium keys an end on a no-connect by an empty id, which makes one
        # net of all of them; here each keeps its own
        intended = Groups()
        names: dict[str, str] = {}
        for s in signals:
            intended.join(s["end1_uid"], s["end2_uid"])
            names.update({s["end1_uid"]: s["end1"], s["end2_uid"]: s["end2"]})
        pins = {
            p["unique_id"] for c in parsed.get("connectors", []) for p in c.get("pins", [])
        } & set(names)

        def same_net(uid: str) -> set[str]:
            return {p for p in pins if wired.find((n, p)) == wired.find((n, uid))}

        def foreign(uid: str) -> list[str]:
            """Pins of other signals that wires join to this one."""
            return sorted(p for p in same_net(uid) if intended.find(p) != intended.find(uid))

        def wires_of(uid: str) -> list[str]:
            net = wired.find((n, uid))
            return [
                w["designator"]
                for w in parsed.get("wires", [])
                if any(e and wired.find((n, e)) == net for e in _ends(w))
            ]

        shorted: set[str] = set()
        for s in signals:
            label = f"'{s['name']}' ({s['end1']} - {s['end2']})"
            if not s["wired"]:
                why = (
                    ": the wiring joins them, but through a wire break or another pin, or "
                    "with a wire end lying on its pin unattached; Altium counts none of these"
                    if s.get("joined_otherwise") else ""
                )
                issues.append(_issue(UNWIRED, sheet, f"{label} is not wired{why}"))
                for here, other in (("end2", "end1"), ("end1", "end2")):
                    wrong = foreign(s[f"{here}_uid"])
                    if wrong:
                        issues.append(_issue(
                            WRONG_PIN, sheet,
                            f"{label}: {s[here]} is wired to "
                            f"{', '.join(names[p] for p in wrong)} of another connection, "
                            f"not to {s[other]}",
                            wires_of(s[f"{here}_uid"]),
                        ))
                        break
            elif s["end2_uid"] not in shorted and foreign(s["end2_uid"]):
                net = same_net(s["end2_uid"])
                shorted |= net
                joined = sorted(
                    {x["name"] for x in signals if {x["end1_uid"], x["end2_uid"]} & net}
                )
                issues.append(_issue(
                    SHORTED, sheet,
                    f"wires join the connections {', '.join(repr(x) for x in joined)} "
                    f"(pins {', '.join(sorted(names[p] for p in net))})",
                    wires_of(s["end2_uid"]),
                ))
    return issues


def tap_issues(sheets: list[Sheet]) -> list[dict[str, Any]]:
    """Taps without a branch, without a through wire, or with neither."""
    issues = []
    for sheet, parsed in sheets:
        for t in _taps(parsed):
            through, branches = t["through_wire"], t["branch_wires"]
            if through and branches:
                continue
            check, what = (
                (TAP_UNNECESSARY, f"on wire {through} has no branch wire") if through
                else (TAP_UNWIRED, f"has the branch {', '.join(branches)} but sits on no wire")
                if branches
                else (TAP_EMPTY, "has no wire")
            )
            issues.append(_issue(check, sheet, f"Tap {t['designator']} {what}",
                                 [through] if through else branches, t["location"]))
    return issues


# What Altium compares between the segments of a broken wire, besides the
# comment, description and parameters: the drawing colours and the library link
_SEGMENT_FIELDS = ("tcolor", "tcolor_secondary", "tcolor_tertiary", "tcolor_border")
_SEGMENT_LINKS = ("design_item_id", "source_library", "vault_guid", "item_guid", "revision_guid")


def _segment_values(wire: dict[str, Any]) -> dict[str, tuple[str, Any]]:
    """Field (case folded) -> (its name, value) of one segment. An empty text is
    stored as "*"; "?" is the reader's word for no comment."""
    net = wire.get("net", "")
    values = {
        "comment": ("Comment", "" if net in ("?", "*") else net),
        "description": ("Description", wire.get("description", "")),
    }
    for name, value in (wire.get("parameters") or {}).items():
        if name.casefold() != "description":
            values[name.casefold()] = (name, "" if value == "*" else value)
    for key in (*_SEGMENT_FIELDS, *_SEGMENT_LINKS):
        values[key] = (key, wire.get(key) or (0 if key in _SEGMENT_FIELDS else ""))
    return values


def _difference(found: list[tuple[str, str, Any]]) -> str | None:
    """How the segments differ in one field, from (sheet, field name, value) of
    each that has it; None when they agree. A library link is compared
    regardless of case."""
    by_value: dict[Any, tuple[str, list[str]]] = {}
    for sheet, name, value in found:
        same = value.casefold() if name in _SEGMENT_LINKS else value
        by_value.setdefault((name, same), (value, []))[1].append(sheet)
    if len(by_value) < 2:
        return None
    names = list(dict.fromkeys(name for name, _ in by_value))
    parts = [
        ("empty" if value == "" else str(value)) + f" ({', '.join(dict.fromkeys(on))})"
        for value, on in by_value.values()
    ]
    return f"{' / '.join(names)}: {' / '.join(parts)}"


def segment_issues(sheets: list[Sheet]) -> list[dict[str, Any]]:
    """Wires drawn in several segments joined by wire breaks, on one sheet or on
    several, whose net, parameters, drawing colours or library link differ. A
    parameter only some of the segments have is no difference, as in Altium."""
    issues = []
    for name, segments in _broken_wires(sheets).items():
        if "?" in name:  # not annotated: possibly different wires
            continue
        fields: dict[str, list[tuple[str, str, Any]]] = defaultdict(list)
        for n, wire in segments:
            for key, (field, value) in _segment_values(wire).items():
                fields[key].append((sheets[n][0], field, value))
        differing = [d for found in fields.values() if (d := _difference(found))]
        if differing:
            on_sheets = ", ".join(dict.fromkeys(sheets[n][0] for n, _ in segments))
            wire = segments[0][1]["designator"]
            issues.append(_issue(
                SEGMENTS, on_sheets,
                f"The {len(segments)} segments of wire {wire} differ: {'; '.join(differing)}",
                [wire],
            ))
    return issues


def wiring_issues(sheets: list[Sheet]) -> list[dict[str, Any]]:
    """Every issue of this module, for one sheet or a project's sheets: {"kind",
    "level" (Altium's default), "type" (Altium's name of the check), "sheet",
    "detail", "wires", "at" (DXP units, or None)}."""
    return [*signal_issues(sheets), *tap_issues(sheets), *segment_issues(sheets)]
