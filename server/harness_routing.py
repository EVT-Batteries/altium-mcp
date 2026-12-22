"""Which bundles of a harness layout drawing each wire runs through, as Altium decides it.

A port of Altium's HarnessBundlesContentCollector, HarnessBundlesSubLinesContentCollector
and HarnessBundlesRoute (Altium.Har.Core, decompiled from 26.12.2; 26.7 differs only in
where the hand-assigned bundles are checked), step for step and in Altium's order, so that
ties break the same way:

1. Routes: from every connection point (document order), every simple path over its bundles
   (in the connection point's own bundle order) to every other connection point, plus, for
   each bundle a connection point touches, a route of that bundle alone from the point to
   itself (a wire whose two ends sit in one connection point runs through one such bundle).
   Duplicates are kept, as Altium's MultiMapFast keeps them.
2. Sub-lines: one per cable designator (its wires taken once, sorted by name), then every
   wire (document order). A wire of a cable keeps its own sub-line too.
3. Possible routes of a sub-line: the routes between the connection points holding its two
   ends (a connector's pin is held by the points listing that pin) that pass no other point
   holding one of its ends. A wire ending on a shield's pin takes the routes all the
   shield's wires share that reach its other end.
4. Choice: cables first, then by how few possible routes hold all the bundles assigned by
   hand, then by name; each pulls in the wires it meets at a splice ("neighbours"; at a tap
   its branch wires only: the wire through it is no neighbour of theirs) and its
   twist / shield partners ("associates"), breadth first. A route must hold every assigned
   bundle, reach a connection point of every primary neighbour's possible routes and share a
   bundle with a possible route of every associate. Preferred: one that ends where a routed
   neighbour ends, or shares a bundle with a routed associate; then the shortest (bundle
   Length sum), then the smaller sum of the bundles' indices in the document. A wire of a
   routed cable takes the cable's route when it can. No route: the wire is not routed.

Everything here is pure data; harness_layout.parse_ldrdoc feeds it from the saved file.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from functools import cmp_to_key
from typing import Any

# Routes collected for one drawing before giving up (Altium has no limit; a layout whose
# bundles form many loops would take very long)
ROUTE_LIMIT = 500_000


def alnum_compare(x: str, y: str) -> int:
    """Altium's AlphaNumericComparatorFast: digits compare as numbers, letters case-
    insensitively (case only breaks a tie, lower case first)."""
    i = j = 0
    case = 0
    lx, ly = len(x), len(y)
    while i < lx and j < ly:
        c, d = x[i], y[j]
        cd, dd = c.isdigit(), d.isdigit()
        if not cd and not dd:
            if c != d:
                cl, dl = c.lower(), d.lower()
                if cl != dl:
                    return ord(cl) - ord(dl)
                if case == 0:
                    case = 1 if c != cl else -1
            i += 1
            j += 1
            continue
        if cd and dd:
            k = i
            i += 1
            while i < lx and x[i].isdigit():
                i += 1
            while k < i and x[k] == "0":
                k += 1
            m = j
            j += 1
            while j < ly and y[j].isdigit():
                j += 1
            while m < j and y[m] == "0":
                m += 1
            diff = (i - k) - (j - m)
            if diff:
                return diff
            while k < i:
                diff = ord(x[k]) - ord(y[m])
                if diff:
                    return diff
                k += 1
                m += 1
            continue
        return -1 if cd else 1
    if i < lx:
        return 1
    if j < ly:
        return -1
    return case if case else lx - ly


ALNUM = cmp_to_key(alnum_compare)


@dataclass(frozen=True)
class Route:
    """HarnessBundlesRoute: bundles in order and the connection points along them."""

    bundles: tuple[str, ...] = ()
    cps: tuple[str, ...] = ()
    length: int = 0
    index_sum: float = 0.0

    @property
    def src(self) -> str:
        return self.cps[0] if self.cps else ""

    @property
    def dst(self) -> str:
        return self.cps[-1] if self.cps else ""

    def extend(self, bundle: str, length: int, index: float, src: str, dst: str) -> Route:
        cps = self.cps + (dst,) if self.cps else (src, dst)
        return Route(self.bundles + (bundle,), cps, self.length + length, self.index_sum + index)

    def reversed(self) -> Route:
        return Route(self.bundles[::-1], self.cps[::-1], self.length, self.index_sum)

    def less_than(self, other: Route) -> bool:
        return (self.length, self.index_sum) < (other.length, other.index_sum)

    def contains_all(self, ids: list[str] | None) -> bool:
        return all(i in self.bundles for i in ids or ())

    def contains_any(self, ids) -> bool:
        return any(i in self.bundles for i in ids)

    def contains_any_cp(self, cps) -> bool:
        return any(c in self.cps for c in cps)

    def starts_or_ends_in(self, cp: str) -> bool:
        return cp in (self.src, self.dst)


@dataclass
class Line:
    """A sub-line: a wire, or a cable (all records of one designator)."""

    id: str
    name: str
    is_cable: bool
    via: list[str]
    # (wire uid, end 1 object uid, end 2 object uid); a cable's wires in name order
    conns: list[tuple[str, str, str]] = field(default_factory=list)
    wire_uids: list[str] = field(default_factory=list)  # a cable's wires
    in_cable: bool = False


def route_wires(
    *,
    cp_order: list[str],
    cp_bundles: dict[str, list[str]],
    cp_held: dict[str, list[tuple[str, list[str] | None]]],
    bundles: dict[str, dict[str, Any]],
    wires: list[dict[str, Any]],
    cables: list[dict[str, Any]],
    splices: dict[str, list[str]],
    twists: list[dict[str, Any]],
    shields: list[dict[str, Any]],
    no_connects: set[str],
) -> dict[str, Any]:
    """Altium's bundle routes for every wire and cable of a layout drawing.

    cp_order: connection point UniqueIDs in document order; cp_bundles: each point's
    bundles (its own list order); cp_held: what each point holds, (object uid, pins) with
    pins a list for a connector (its pins the point holds) and None for a splice or
    no-connect; bundles: uid -> {"end1", "end2" (connection point uids or ''), "length"
    (internal units), "index" (position in the document)}; wires: {"uid", "name", "end1",
    "end2", "via", "twists", "shields"} in document order; cables / twists / shields:
    {"uid", "designator", "wire_uids"} (+ "via" for cables); splices: uid -> wire uids.

    Returns {"routes": {line id -> Route or None}, "lines": {id -> Line},
    "wire_line": {wire uid -> its line (a cable's for its wires)}, "reasons":
    {wire uid -> why it has no route}, "incomplete": bool (ROUTE_LIMIT reached)}.
    """
    cp_set = set(cp_order)

    # 1. connection point of every pin / object; routes between connection points
    holders: dict[str, list[str]] = defaultdict(list)
    for cp in cp_order:
        for obj, pins in cp_held.get(cp, []):
            for key in (pins if pins is not None else [obj]):
                holders[key].append(cp)

    cp_routes: dict[tuple[str, str], list[Route]] = defaultdict(list)
    count = [0]
    incomplete = False

    def walk(cp: str, src: str, visited: list[str], org: Route) -> None:
        nonlocal incomplete
        visited.append(cp)
        for b in cp_bundles.get(cp, []):
            data = bundles.get(b)
            if data is None:
                continue
            for end in ("end1", "end2"):
                other = data[end]
                if other and other != cp and other not in visited and other in cp_set:
                    count[0] += 1
                    if count[0] > ROUTE_LIMIT:
                        incomplete = True
                        continue
                    route = org.extend(b, data["length"], data["index"], src, other)
                    cp_routes[(src, other)].append(route)
                    walk(other, src, visited, route)
            cp_routes[(cp, cp)].append(
                Route().extend(b, data["length"], data["index"], cp, cp)
            )
        visited.remove(cp)

    for cp in cp_order:
        walk(cp, cp, [], Route())

    # 2. sub-lines: cables by designator, then every wire
    wire_by_uid = {w["uid"]: w for w in wires}
    lines: list[Line] = []
    wire_line: dict[str, Line] = {}
    by_designator: dict[str, list[dict[str, Any]]] = {}
    for c in cables:
        by_designator.setdefault(c["designator"].lower(), []).append(c)
    for key in sorted(by_designator, key=ALNUM):
        group = sorted(by_designator[key], key=lambda c: (ALNUM(c["designator"]), c["uid"]))
        sub: list[dict[str, Any]] = []
        for c in group:
            for wid in c["wire_uids"]:
                if wid not in wire_line and wid in wire_by_uid and wire_by_uid[wid] not in sub:
                    sub.append(wire_by_uid[wid])
        sub.sort(key=lambda w: ALNUM(w["name"]))
        via: list[str] = []
        for c in group:
            via += [u for u in c.get("via") or [] if u not in via]
        line = Line(
            id=group[0]["uid"],
            name=f"{group[0]['designator']} ({', '.join(w['name'] for w in sub)})",
            is_cable=True,
            via=via,
            conns=[(w["uid"], w["end1"], w["end2"]) for w in sub],
            wire_uids=[w["uid"] for w in sub],
        )
        lines.append(line)
        for w in sub:
            wire_line[w["uid"]] = line
    for w in wires:
        line = Line(
            id=w["uid"], name=w["name"], is_cable=False, via=list(w.get("via") or []),
            conns=[(w["uid"], w["end1"], w["end2"])], in_cable=w["uid"] in wire_line,
        )
        lines.append(line)
        if not line.in_cable:
            wire_line[w["uid"]] = line
    line_by_id = {line.id: line for line in lines}

    # 3. possible routes
    all_cps = list(cp_order)

    def end_lists(line: Line) -> tuple[list[str], list[str]] | None:
        if not line.is_cable:
            _, e1, e2 = line.conns[0]
            if e1 in holders and e2 in holders:
                return list(holders[e1]), list(holders[e2])
            return None
        l1: list[str] = []
        l2: list[str] = []
        swapped: list[tuple[str, str, str]] = []
        for wid, e1, e2 in line.conns:
            v1, v2 = holders.get(e1), holders.get(e2)
            ok1, ok2 = v1 is not None, v2 is not None
            if not ok1 and e1 in no_connects:
                if l1 and len(l1) != len(all_cps):
                    v1 = list(l1)
                    if ok2 and set(v1) & set(v2):
                        v1 = list(l2)
                else:
                    v1 = list(all_cps)
                ok1 = True
            if not ok2 and e2 in no_connects:
                if l2 and len(l2) != len(all_cps):
                    v2 = list(l2)
                    if ok1 and set(v2) & set(v1):
                        v2 = list(l1)
                else:
                    v2 = list(all_cps)
                ok2 = True
            if not ok1 or not ok2:
                return None
            if not l1 and not l2:
                l1, l2 = list(v1), list(v2)
                swapped.append((wid, e1, e2))
                continue
            a = [x for x in l1 if x in v1]
            b = [x for x in l2 if x in v2]
            if a and b:
                l1, l2 = a, b
                swapped.append((wid, e1, e2))
                continue
            a = [x for x in l1 if x in v2]
            b = [x for x in l2 if x in v1]
            if a and b:
                l1, l2 = a, b
                swapped.append((wid, e2, e1))  # SwapEndJunctions
                continue
            return None
        if not (l1 and l2):
            return None
        line.conns = swapped + line.conns[len(swapped):]
        return l1, l2

    possible: dict[str, list[Route]] = defaultdict(list)
    expected: dict[str, list[str]] = {}
    cable_wire_via = {
        wid: line.via for line in lines if line.is_cable and line.via for wid in line.wire_uids
    }
    no_cp: list[Line] = []
    for line in lines:
        ends = end_lists(line)
        if ends is None:
            if not line.is_cable:
                no_cp.append(line)
            continue
        l1, l2 = ends
        expected[line.id] = line.via or cable_wire_via.get(line.id, [])
        for a in l1:
            others1 = [x for x in l1 if x != a]
            for b in l2:
                others2 = [x for x in l2 if x != b]
                for route in cp_routes.get((a, b), []):
                    if not route.contains_any_cp(others1) and not route.contains_any_cp(others2):
                        possible[line.id].append(route)

    shield_by_uid = {s["uid"]: s for s in shields}
    for line in no_cp:  # a wire ending on a shield's pin
        _, e1, e2 = line.conns[0]
        s1, s2 = shield_by_uid.get(e1), shield_by_uid.get(e2)
        if s1 is None and s2 is None:
            continue
        if s2 is None:
            if e2 not in holders:
                break
            shield, far = s1, holders[e2]
        elif s1 is None:
            if e1 not in holders:
                break
            shield, far = s2, holders[e1]
        else:
            continue
        shared: list[Route] | None = None
        for wid in shield["wire_uids"]:
            if wid not in possible:
                break
            shared = list(possible[wid]) if shared is None else [r for r in shared if r in possible[wid]]
            if not shared:
                break
        for route in shared or []:
            if route.contains_any_cp(far):
                possible[line.id].append(route)

    # neighbours (wires met at a splice) and associates (twist / shield partners)
    def related(objs: list[dict[str, Any]]) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = defaultdict(list)
        for o in objs:
            if o["designator"]:
                groups[o["designator"].lower()].append(o["uid"])
        out: dict[str, list[str]] = {}
        for key, uids in groups.items():
            if "?" in key:
                continue
            for u in uids:
                out[u] = [x for x in uids if x != u]
        return out

    related_shields, related_twists = related(shields), related(twists)
    twist_by_uid = {t["uid"]: t for t in twists}

    def neighbours(line: Line) -> list[tuple[Line, bool]]:
        source = line
        if not line.is_cable and wire_line.get(line.id, line).is_cable:
            source = wire_line[line.id]
        result: list[list[tuple[Line, bool]]] = [[], []]
        for wid, *ends in source.conns:
            primary = wid == line.id or line.is_cable
            for side, end in enumerate(ends):
                for other in splices.get(end, []):
                    if other == wid or other not in wire_line:
                        continue
                    nb = wire_line[other]
                    found = next((n for n in result[side] if n[0] is nb), None)
                    if found is None:
                        result[side].append((nb, primary))
                    elif primary and not found[1]:
                        result[side][result[side].index(found)] = (nb, True)
        for side in result:
            side.sort(key=lambda n: ALNUM(n[0].name))
        return result[0] + result[1]

    def associates(line: Line) -> list[Line]:
        if line.is_cable:
            return []
        w = wire_by_uid[line.id]
        out: list[Line] = []
        for objs, rel, table in (
            (w.get("shields") or [], related_shields, shield_by_uid),
            (w.get("twists") or [], related_twists, twist_by_uid),
        ):
            ids = set(objs)
            for o in objs:
                ids.update(rel.get(o, []))
            group: list[Line] = []
            for o in ids:
                for wid in (table.get(o) or {}).get("wire_uids", []):
                    if wid != line.id and wid in wire_line and wire_line[wid] not in group:
                        group.append(wire_line[wid])
            group.sort(key=lambda x: ALNUM(x.name))
            out += group
        return out

    nbrs = {line.id: neighbours(line) for line in lines}
    assoc = {line.id: associates(line) for line in lines}

    # 4. choose
    chosen: dict[str, Route] = {}
    reasons: dict[str, str] = {}

    def with_expected(line_id: str) -> int:
        if line_id not in possible:
            return 2**31 - 1
        exp = expected.get(line_id)
        return len(possible[line_id]) if exp is None else sum(r.contains_all(exp) for r in possible[line_id])

    def neighbourhood_ok(route: Route, line: Line) -> tuple[bool, bool]:
        ok, prio = True, False
        for nb, primary in nbrs[line.id]:
            if not primary:
                continue
            done = chosen.get(nb.id)
            if done and (route.starts_or_ends_in(done.src) or route.starts_or_ends_in(done.dst)):
                prio = True
            if nb.id not in possible:
                continue
            ok = any(
                r.contains_all(expected.get(nb.id)) and route.contains_any_cp((r.src, r.dst))
                for r in possible[nb.id]
            )
            if not ok:
                break
        return ok, prio

    def association_ok(route: Route, line: Line) -> tuple[bool, bool]:
        ok, prio = True, False
        for a in assoc[line.id]:
            done = chosen.get(a.id)
            if done and route.contains_any(done.bundles):
                prio = True
            if a.id not in possible:
                continue
            ok = any(
                r.contains_all(expected.get(a.id)) and route.contains_any(r.bundles)
                for r in possible[a.id]
            )
            if not ok:
                break
        return ok, prio

    order = sorted(
        lines,
        key=lambda ln: (1 if ln.is_cable else 2, with_expected(ln.id), ALNUM(ln.name)),
    )
    for start in order:
        if start.id in chosen:
            continue
        queue: deque[Line] = deque([start])
        seen: set[str] = set()
        while queue:
            line = queue.popleft()
            if line.id in seen:
                continue
            seen.add(line.id)
            if line.id not in possible:
                continue
            queue.extend(nb for nb, _ in nbrs[line.id] if nb.id not in chosen)
            queue.extend(a for a in assoc[line.id] if a.id not in chosen)
            parent = None
            cable = wire_line.get(line.id)
            if not line.is_cable and cable is not None and cable.is_cable and cable.id in chosen:
                cr = chosen[cable.id]
                for r in possible[line.id]:
                    if r == cr or r == cr.reversed():
                        parent = r
                        break
            best: Route | None = None
            best_prio = False
            any_expected = any_neighbour = False
            for r in possible[line.id]:
                if parent is not None and r != parent:
                    continue
                if not r.contains_all(expected.get(line.id)):
                    continue
                any_expected = True
                n_ok, prio = neighbourhood_ok(r, line)
                if not n_ok:
                    continue
                any_neighbour = True
                a_ok, a_prio = association_ok(r, line)
                prio = prio or a_prio
                if not a_ok:
                    continue
                if best is None or (prio == best_prio and r.less_than(best)) or (prio and not best_prio):
                    best, best_prio = r, prio
            if best is not None:
                chosen[line.id] = best
            elif not line.is_cable:
                reasons[line.id] = (
                    "assigned" if not any_expected
                    else "neighbours" if not any_neighbour
                    else "associates"
                )

    return {
        "routes": {line.id: chosen.get(line.id) for line in lines},
        "lines": line_by_id,
        "wire_line": wire_line,
        "possible": possible,
        "holders": holders,
        "reasons": reasons,
        "associates": {k: [a.name for a in v] for k, v in assoc.items()},
        "neighbours": {k: [n.name for n, p in v if p] for k, v in nbrs.items()},
        "incomplete": incomplete,
    }
