"""Which pins of a connector each connection point of a layout drawing holds.

Altium names the pins a connection point holds by UniqueID, and routes a wire only
from a held pin. One connector can sit on several points, each with some of its pins
(its wires leave in several branches). An update from the library gives every pin a
new UniqueID, so the split is remembered by what outlives it: Altium's own import
uses the pin's part, display mode, designator and name (PinInfo), and so does this
module. parse_ldrdoc attaches the pins (connector "_pins") and the connectors each
point holds (point "_connectors"); PinPlan follows them through an edit.
"""

from __future__ import annotations

from typing import Any


def _key(pin: dict[str, Any]) -> tuple[int, int, str]:
    return pin["part"], pin["mode"], pin["designator"]


def label_pins(pins: list[dict[str, Any]]) -> None:
    """Give each pin of a connector its "id": the designator, with the part
    ("2:1"), then the name ("2:1:GND") before / after it where several pins share
    it. Pins of alternate display modes are the same pin and share their id."""
    levels = (
        lambda p: p["designator"],
        lambda p: f"{p['part']}:{p['designator']}",
        lambda p: f"{p['part']}:{p['designator']}:{p['name']}",
    )
    for level in levels:
        modes: dict[str, list[int]] = {}
        for p in pins:
            modes.setdefault(level(p), []).append(p["mode"])
        for p in pins:
            seen = modes[level(p)]
            if "id" not in p and (len(set(seen)) == len(seen) or level is levels[-1]):
                p["id"] = level(p)


def pin_ids(pins: list[dict[str, Any]]) -> list[str]:
    """The pins' ids, each once, in natural order (2 before 10)."""
    return sorted({p["id"] for p in pins}, key=lambda d: (len(d), d))


class PinPlan:
    """The pins on each connection point, from parse_ldrdoc output, and what an edit
    makes of them. Points are UniqueIDs, or DES:<designator> for new ones."""

    def __init__(self, layout: dict[str, Any]) -> None:
        connectors = [c for c in layout.get("connectors", []) if c.get("unique_id")]
        points = layout.get("connection_points", [])
        self.names = {c["unique_id"]: c.get("designator", "") for c in connectors}
        self.pins: dict[str, list[dict[str, Any]]] = {
            c["unique_id"]: c.get("_pins") or [] for c in connectors
        }
        self.point_names = {
            cp["unique_id"]: cp["designator"] or cp["unique_id"]
            for cp in points
        }
        # connector -> point -> UniqueIDs of the pins it holds
        self.points: dict[str, dict[str, list[str]]] = {u: {} for u in self.pins}
        # connector -> points naming pins that no longer exist
        self.stale: dict[str, list[str]] = {}
        for cp in points:
            for uid, stale in (cp.get("_connectors") or {}).items():
                self.points.setdefault(uid, {})[cp["unique_id"]] = [
                    p["uid"] for p in self.pins.get(uid, []) if cp["unique_id"] in p["points"]
                ]
                if stale:
                    self.stale.setdefault(uid, []).append(cp["unique_id"])
        self.before = {u: {r: list(p) for r, p in m.items()} for u, m in self.points.items()}
        self.claimed: dict[str, dict[str, str]] = {}  # connector -> pin id -> point
        self.whole: set[str] = set()  # connectors moved as a whole
        self.freed: set[str] = set()  # split connectors taken off one of their points

    def split(self, conn: str) -> bool:
        """Several points hold the connector."""
        return len(self.points.get(conn, {})) > 1

    def name(self, point: str) -> str:
        return self.point_names.get(point) or point.removeprefix("DES:")

    def find_connector(self, name: str) -> tuple[str | None, str]:
        """(UniqueID, '') of the connector with this designator or UniqueID, or
        (None, why)."""
        hits = [u for u, d in self.names.items() if name in (u, d)]
        if len(hits) == 1:
            return hits[0], ""
        return None, (
            f"'{name}' names several connectors; give the one meant by its unique_id"
            if hits else f"no connector '{name}'"
        )

    def move_whole(self, conn: str, point: str) -> str:
        """The connector with all its pins to one point. Returns an error or ''."""
        if conn in self.claimed:
            return f"{self.names[conn]} is assigned both whole (objects) and by pins"
        self.whole.add(conn)
        self.points[conn] = {point: [p["uid"] for p in self.pins.get(conn, [])]}
        return ""

    def release(self, conn: str, point: str) -> None:
        if self.split(conn):
            self.freed.add(conn)
        self.points.get(conn, {}).pop(point, None)

    def assign(self, conn: str, point: str, wanted: Any) -> str:
        """Make point hold exactly the pins `wanted` (ids, or "all") of a connector,
        taken from the points holding them. Returns an error or ''."""
        name = self.names[conn]
        if conn in self.whole:
            return f"{name} is assigned both whole (objects) and by pins"
        by_id: dict[str, list[str]] = {}
        for p in self.pins[conn]:
            by_id.setdefault(p["id"], []).append(p["uid"])
        if wanted == "all":
            wanted = list(by_id)
        if not isinstance(wanted, (list, tuple)) or not wanted:
            return f"pins of {name}: give a list of pins or \"all\" (release takes {name} off the point)"
        ids = list(dict.fromkeys(str(w).strip() for w in wanted))
        for pin in ids:
            if pin not in by_id:
                like = pin_ids([p for p in self.pins[conn] if p["designator"] == pin])
                return (
                    f"{name} has several pins '{pin}': give one of {', '.join(like)}"
                    if like else f"{name} has no pin '{pin}'"
                )
            other = self.claimed.get(conn, {}).get(pin)
            if other is not None and other != point:
                return f"pin {name}.{pin} is given to both {self.name(other)} and {self.name(point)}"
        for pin in ids:
            self.claimed.setdefault(conn, {})[pin] = point
        uids = [u for pin in ids for u in by_id[pin]]
        points = {
            ref: [u for u in held if u not in uids]
            for ref, held in self.points[conn].items()
            if ref != point
        }
        # a point left with no pin of the connector no longer holds it
        self.points[conn] = {ref: held for ref, held in points.items() if held}
        self.points[conn][point] = uids
        return ""

    def _by_uid(self, conn: str) -> dict[str, dict[str, Any]]:
        return {p["uid"]: p for p in self.pins.get(conn, [])}

    def unassigned(self, conn: str) -> list[str]:
        """Ids of the pins no point holds (in any display mode)."""
        held = {u for uids in self.points[conn].values() for u in uids}
        ids = {p["id"] for p in self.pins[conn] if p["uid"] in held}
        return pin_ids([p for p in self.pins[conn] if p["id"] not in ids])

    def dropped(self) -> list[str]:
        """Warnings: pins the edit takes off every point, of connectors that stay on one."""
        out = []
        for conn, points in self.points.items():
            if not points:
                continue
            was = {u for uids in self.before.get(conn, {}).values() for u in uids}
            now = {u for uids in points.values() for u in uids}
            lost = pin_ids([p for p in self.pins.get(conn, []) if p["uid"] in was - now])
            if lost:
                out.append(
                    f"connector {self.names.get(conn, conn)}: pins {', '.join(lost)} are on no "
                    "connection point now (a wire on them is not routed)"
                )
        return out

    def _pin_records(self, kind: str, conn: str) -> list[list[Any]]:
        """One record per point and pin: kind, point, connector, part, display mode,
        designator, name ('' = any, else '=' + the name)."""
        points = self.points[conn]

        def held_by(uid: str) -> set[str]:
            return {ref for ref, uids in points.items() if uid in uids}

        places: dict[tuple[int, int, str], list[set[str]]] = {}
        for p in self.pins[conn]:
            places.setdefault(_key(p), []).append(held_by(p["uid"]))
        by_uid = self._by_uid(conn)
        records: list[list[Any]] = []
        for ref, uids in points.items():
            for p in (by_uid[u] for u in uids):
                same = places[_key(p)]
                name = "" if all(s == same[0] for s in same) else f"={p['name']}"
                rec = [kind, ref, conn, *_key(p), name]
                if rec not in records:
                    records.append(rec)
        return records

    def assign_records(self, records: list[list[Any]]) -> list[list[Any]]:
        """The CPASSIGN / CPUNASSIGN records of an edit, with those of connectors
        assigned by pins replaced by their final state."""
        out = [r for r in records if r[2] not in self.claimed]
        for conn in self.claimed:
            old, new = self.before[conn], self.points[conn]
            out += [["CPUNASSIGN", ref, conn] for ref in old if ref not in new]
            out += [["CPASSIGN", ref, conn] for ref in new if ref not in old]
            out.append(["CPPINCLEAR", conn])
            out += self._pin_records("CPPIN", conn)
        return out

    def _remembered(self, conn: str) -> bool:
        """The connector's pins cannot all go to one point when their ids are lost: it
        is split, or its point holds only some of them on purpose."""
        points = self.points[conn]
        if len(points) > 1:
            return True
        if not points or self._unknown(conn):
            return False
        held = next(iter(points.values()))
        return bool(held) and len(held) < len(self.pins[conn])

    def _unknown(self, conn: str) -> list[str]:
        """Points naming pins that no longer exist while pins are held by none: which
        pins they held cannot be told."""
        if conn in self.claimed or conn in self.whole or not self.unassigned(conn):
            return []
        return [p for p in self.stale.get(conn, []) if p in self.points[conn]]

    def memory(self) -> list[list[Any]]:
        """PINMEM records: the pins of every connector that is split or held in part,
        to be given back after an update from the library renewed their ids."""
        return [
            rec for conn in self.points if self._remembered(conn)
            for rec in self._pin_records("PINMEM", conn)
        ]

    def expected(self) -> dict[str, dict[str, list[str]]]:
        """{connector: {point: pin ids}} of the same connectors, to check the save."""
        out = {}
        for conn, points in self.points.items():
            if self._remembered(conn) or conn in self.claimed:
                by_uid = self._by_uid(conn)
                out[conn] = {r: pin_ids([by_uid[u] for u in uids]) for r, uids in points.items()}
        return out

    def render_problem(self, conn: str) -> str:
        """Why the split of a connector could not be restored after its view is
        rendered (its pins get new ids then), or ''."""
        if not self.split(conn):
            return ""
        name = self.names.get(conn, conn)
        unknown = self._unknown(conn)
        if unknown:
            return (
                f"connector '{name}' is split over {', '.join(map(self.name, self.points[conn]))}, "
                f"and {', '.join(map(self.name, unknown))} names pins that no longer exist: which "
                f"point held {', '.join(self.unassigned(conn))} is unknown. Assign them first "
                "(connection_points: pins)"
            )
        by_place: dict[tuple[Any, ...], set[str]] = {}
        for p in self.pins[conn]:
            place = {r for r, uids in self.points[conn].items() if p["uid"] in uids}
            if by_place.setdefault((*_key(p), p["name"]), place) != place:
                return (
                    f"connector '{name}': pins '{p['id']}' cannot be told apart (same part, "
                    "designator and name) but are on different connection points; a rendered "
                    "view gives them new ids, so the split could not be restored"
                )
        return ""


def _first_only(points: dict[str, list[str]]) -> tuple[dict[str, list[str]], list[str]]:
    """({point: pin ids} with each pin on the first point that names it, the pins
    several points name): an assignment gives a pin to one point."""
    out: dict[str, list[str]] = {}
    seen: set[str] = set()
    double: list[str] = []
    for ref, ids in points.items():
        double += [i for i in ids if i in seen and i not in double]
        out[ref] = [i for i in ids if i not in seen]
        seen.update(ids)
    return out, double


def double_note(name: str, points: dict[str, list[str]]) -> list[str]:
    """A note naming the pins of a connector that several points held, if any."""
    double = _first_only(points)[1]
    if not double:
        return []
    return [
        f"connector {name}: pins {', '.join(double)} were on several connection points; "
        "given to the first of them only"
    ]


def pins_argument(expected: dict[str, dict[str, list[str]]]) -> list[dict[str, Any]]:
    """edit_harness_layout connection_points entries that give the pins back, a pin
    of several points to the first."""
    out: dict[str, dict[str, Any]] = {}
    for conn, points in expected.items():
        for ref, ids in _first_only(points)[0].items():
            if ids:
                key = {"designator": ref[4:]} if ref.startswith("DES:") else {"unique_id": ref}
                out.setdefault(ref, {**key, "pins": {}})["pins"][conn] = ids
    return list(out.values())


def held_pins(layout: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    """{connector: {point: pin ids}} of a drawing."""
    plan = PinPlan(layout)
    out = {}
    for conn, points in plan.points.items():
        by_uid = plan._by_uid(conn)
        out[conn] = {r: pin_ids([by_uid[u] for u in uids]) for r, uids in points.items()}
    return out


def check_pins(layout: dict[str, Any], expected: dict[str, dict[str, list[str]]]) -> list[str]:
    """Differences between the pins the points of a re-read drawing hold and
    PinPlan.expected()."""
    now = PinPlan(layout)
    held = held_pins(layout)
    refs = {f"DES:{name}": uid for uid, name in now.point_names.items()}
    problems = []
    for conn, points in expected.items():
        if conn not in now.pins:
            problems.append(f"connector {conn}: not in the saved drawing")
            continue
        found = held[conn]
        wanted = {refs.get(r, r): ids for r, ids in points.items()}
        for ref in dict.fromkeys([*wanted, *found]):
            want, have = wanted.get(ref, []), found.get(ref, [])
            if want != have:
                problems.append(
                    f"connection point {now.name(ref)}: holds pins "
                    f"{', '.join(have) or 'none'} of {now.names[conn]} in the saved drawing, "
                    f"not {', '.join(want) or 'none'}"
                )
    return problems


def pins_lost_by_import(
    before: dict[str, Any], after: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """(connection_points entries that give a split connector the pins back that an
    import left on no point, notes), as far as the drawing before it names their
    point and that point still holds the connector."""
    was, now = PinPlan(before), PinPlan(after)
    held = held_pins(after)
    wanted: dict[str, dict[str, list[str]]] = {}
    notes: list[str] = []
    for conn, points in was.expected().items():
        if conn not in now.pins:
            continue
        loose = set(now.unassigned(conn))
        back = {ref: [i for i in points.get(ref, []) if i in loose] for ref in held[conn]}
        if any(back.values()):
            full = {ref: ids + back[ref] for ref, ids in held[conn].items()}
            notes += double_note(now.names[conn], full)
            wanted[conn] = {ref: ids for ref, ids in _first_only(full)[0].items() if back[ref]}
    return pins_argument(wanted), notes
