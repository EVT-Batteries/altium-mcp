"""What add_harness_wiring checks and reads back for taps, turned connectors, the
component type of connectors, and the parameters and part of twists and shields.

PlacementPlan refuses (ValueError) what cannot work before anything is sent, gives
the spec records (P11...) and compares the saved sheet with what was asked. Points
are mils here; parse_wirdoc gives DXP units (1 = 10 mils).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from harness_parser import COMPONENT_KIND_NAMES, parse_wirdoc

Point = tuple[float, float]
Record = list[str]  # the fields of one spec record

# A tap stands beside its wire: its location is the end its branch wires end on, and
# the wire through it passes this far from there, in the direction of its orientation
TAP_LENGTH = 100
DIRECTIONS = ((1, 0), (0, 1), (-1, 0), (0, -1))
# side of the through wire the branch leaves on -> orientation of the tap
BRANCH_SIDES = {"left": 0, "down": 1, "right": 2, "up": 3}
AREA_KEYS = {"parameters", "part_number", "source_library", "component_kind"}
CORNERS = ("x1", "y1", "x2", "y2")
_EXACT = 0.01  # mils; on an imperial sheet Altium joins only what meets exactly


def _mils(x: float, y: float) -> Point:
    return (round(x * 10, 4), round(y * 10, 4))


def _text(point: Point) -> str:
    return f"({point[0]:g}, {point[1]:g})"


def _same(a: Point, b: Point) -> bool:
    return abs(a[0] - b[0]) < _EXACT and abs(a[1] - b[1]) < _EXACT


def _is(name: Any, other: Any) -> bool:
    return str(name).strip().upper() == str(other).strip().upper()


def _point(value: Any, where: str) -> tuple[int, int]:
    try:
        x, y = value
        return int(x), int(y)
    except (TypeError, ValueError):
        raise ValueError(f"{where} must be x, y in mils, not {value!r}") from None


def quarter_turns(value: Any, where: str) -> int:
    """An orientation, 0-3 or 0 / 90 / 180 / 270 degrees, as 0-3."""
    if not isinstance(value, bool) and value in (0, 1, 2, 3, 90, 180, 270):
        return int(value) // 90 if value >= 90 else int(value)
    raise ValueError(f"{where}: orientation is 0-3 or 0/90/180/270 degrees, not {value!r}")


def turns(move: dict[str, Any]) -> bool:
    """Whether a connectors entry turns or mirrors the connector."""
    return move.get("orientation") is not None or move.get("mirror") is not None


def moves(move: dict[str, Any]) -> bool:
    """Whether it moves it: one that only turns it needs no x, y."""
    return "x" in move or "y" in move or not turns(move)


def pin_shift(part: dict[str, Any], move: dict[str, Any], hot: dict[str, float]) -> Point:
    """How far (mils) the hot end of a pin goes when a connectors entry moves and
    turns its connector: Altium turns it about its location; a mirrored one is
    turned first, then flipped left to right, whichever was done first."""
    x0, y0 = _mils(part["location"]["x"], part["location"]["y"])
    x, y = _mils(hot["x"], hot["y"])
    dx, dy = x - x0, y - y0
    if turns(move):
        was, mirrored = part.get("orientation", 0), part.get("mirrored", False)
        now = was if move.get("orientation") is None else move["orientation"]
        flipped = mirrored if move.get("mirror") is None else move["mirror"]
        if mirrored:
            dx = -dx
        for _ in range((now - was) % 4):
            dx, dy = -dy, dx
        if flipped:
            dx = -dx
    if moves(move):
        x0, y0 = int(move.get("x", 0)), int(move.get("y", 0))
    return (round(x0 + dx - x, 4), round(y0 + dy - y, 4))


def _on_segment(p: Point, a: Point, b: Point) -> bool:
    """p lies between a and b, on neither."""
    if _same(p, a) or _same(p, b):
        return False
    (px, py), (ax, ay), (bx, by) = p, a, b
    length = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
    if not length:
        return False
    off = abs((bx - ax) * (py - ay) - (by - ay) * (px - ax)) / length
    along = ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / length
    return off < _EXACT and 0 < along < length


def _runs_through(wire: dict[str, Any], p: Point) -> bool:
    points = wire["points"]
    return any(_on_segment(p, a, b) for a, b in zip(points, points[1:]))


class _WiresInCall:
    """The wires and splices of the saved sheet as the records of a call leave
    them, applied in the order the script runs them."""

    def __init__(self, sheet: dict[str, Any], records: list[Record]) -> None:
        self.wires: list[dict[str, Any]] = []
        self.splices: list[dict[str, Any]] = []
        self.copies = False
        if ["CLEAR_EXISTING"] not in records:
            self.wires = [
                {"name": w["designator"], "uid": w["unique_id"],
                 "points": [_mils(*w["points"][i:i + 2]) for i in range(0, len(w["points"]), 2)]}
                for w in sheet["wires"]
            ]
            self.splices = [
                {"name": s["designator"], "uid": s["unique_id"],
                 "at": _mils(s["location"]["x"], s["location"]["y"])}
                for s in sheet["splices"]
            ]
        for kind, *f in records:
            if kind == "DESIGNATOR":
                for o in self.wires + self.splices:
                    if o["uid"] and o["uid"] == f[0]:
                        o["name"] = f[1]
            elif kind == "REMOVE":
                self._remove(f[0], f[1])
            elif kind == "COPYFROM":
                self.copies = True
            elif kind == "SPLICE":
                self.splices.append({"name": f[0], "uid": "", "at": (int(f[1]), int(f[2]))})
            elif kind == "WIRE":
                self.wires.append({"name": f[0], "uid": "", "points": self._points(f[7:])})
            elif kind == "REROUTE":
                wire = next((w for w in self.wires if _is(w["name"], f[0])), None)
                if wire:
                    wire["points"] = self._points(f[6:])

    @staticmethod
    def _points(fields: list[str]) -> list[Point]:
        return [(int(x), int(y)) for x, y in zip(fields[::2], fields[1::2])]

    def _remove(self, by: str, ref: str) -> None:
        lists = {"WIRE": [self.wires], "SPLICE": [self.splices], "UID": [self.wires, self.splices]}
        for objects in lists.get(by, []):
            for o in objects:
                if (o["uid"] == ref) if by == "UID" else _is(o["name"], ref):
                    objects.remove(o)
                    return


def _tap(item: Any) -> dict[str, Any]:
    """A taps entry as {designator, at (its branch end), orientation, on}."""
    if not isinstance(item, dict):
        raise ValueError(f"taps entries must be objects: {item!r}")  # noqa: TRY004
    name = str(item.get("designator") or "").strip()
    if not name:
        raise ValueError(f"taps needs a designator: {item!r}")
    by_wire = bool(item.keys() & {"on", "branch"})
    if by_wire == bool(item.keys() & {"x", "y", "orientation"}):
        raise ValueError(
            f"tap {name}: give on (the point on the through wire, [x, y] mils) and branch (the "
            "side the branch leaves on: left, right, up, down), or x, y (the branch end) and "
            "orientation (0-3, the direction from there to the through wire)"
        )
    if by_wire:
        side = BRANCH_SIDES.get(str(item.get("branch")).strip().lower())
        if side is None:
            raise ValueError(f"tap {name}: branch is left, right, up or down, not {item.get('branch')!r}")
        on = _point(item.get("on"), f"tap {name}: on")
    else:
        side = quarter_turns(item.get("orientation"), f"tap {name}")
        at = _point((item.get("x"), item.get("y")), f"tap {name}: x, y")
    dx, dy = (TAP_LENGTH * v for v in DIRECTIONS[side])
    if by_wire:
        at = (on[0] - dx, on[1] - dy)
    else:
        on = (at[0] + dx, at[1] + dy)
    return {"designator": name, "at": at, "orientation": side, "on": on}


class PlacementPlan:
    """What one call asks for, collected while its records are built. The two
    readers turn a component type and a part (letter or number) into numbers."""

    def __init__(
        self, document_path: str, component_kind: Callable[[Any], int | None], part_id: Callable[[Any], int]
    ) -> None:
        self._path = Path(document_path).resolve()
        self._component_kind = component_kind
        self._part_id = part_id
        self._sheet: dict[str, Any] | None = None
        self._taps: list[dict[str, Any]] = []
        self._turns: list[dict[str, Any]] = []
        self._kinds: dict[str, int] = {}
        self._areas: list[dict[str, Any]] = []

    @property
    def sheet(self) -> dict[str, Any]:
        """The sheet as saved before the call."""
        if self._sheet is None:
            try:
                self._sheet = parse_wirdoc(self._path)
            except (OSError, KeyError, ValueError) as e:
                raise ValueError(f"the saved sheet could not be read to check the call: {e}") from e
        return self._sheet

    def asked(self) -> bool:
        return bool(self._taps or self._turns or self._kinds or self._areas)

    def _kind(self, value: Any, where: str) -> int:
        kind = self._component_kind(value)
        if kind is None:
            raise ValueError(
                f"{where}: unknown component_kind {value!r}; use one of {sorted(COMPONENT_KIND_NAMES.values())}"
            )
        return kind

    # --- Connectors ---------------------------------------------------------------

    def connector_moves(
        self, entries: list[dict[str, Any]], records: list[Record], rewired: set[str]
    ) -> list[dict[str, Any]]:
        """The connectors entries; those that turn a connector are checked, with
        their orientation as 0-3 and its part. records: the call's so far; rewired:
        the wires it places or reroutes itself, which may leave their pins."""
        rewired = {name.upper() for name in rewired}
        out = []
        for entry in entries:
            if not turns(entry):
                out.append(entry)
                continue
            part, several = self._part_to_turn(entry, entries, records)
            name = part["designator"]
            move = {**entry, "designator": name, "unique_id": part["unique_id"]}
            if several or move.get("part") not in (None, ""):
                move["part"] = part["current_part_id"]
            if move.get("orientation") is not None:
                move["orientation"] = quarter_turns(move["orientation"], f"connector {name}")
            if not isinstance(move.get("mirror"), (bool, type(None))):
                raise ValueError(f"connector {name}: mirror is true or false, not {move['mirror']!r}")
            if ("x" in move) != ("y" in move):
                raise ValueError(f"connector {name}: give x and y (mils), or neither to turn it in place")
            follow = entry.get("drag_wires") is not False
            self._turns.append({
                "uid": part["unique_id"],
                "label": name + (f":{chr(64 + part['current_part_id'])}" if several else ""),
                "orientation": part["orientation"] if move.get("orientation") is None else move["orientation"],
                "mirrored": part["mirrored"] if move.get("mirror") is None else move["mirror"],
                "pins": {p["unique_id"]: p["designator"] for p in part["pins"]},
                "held": [(*h, follow and h[1].upper() not in rewired) for h in self._held(part)],
            })
            out.append(move)
        return out

    def _part_to_turn(
        self, entry: dict[str, Any], entries: list[dict[str, Any]], records: list[Record]
    ) -> tuple[dict[str, Any], bool]:
        """The connector (part) an entry turns, and whether it is one of several."""
        name = str(entry.get("designator", "")).strip()
        parts = [c for c in self.sheet["connectors"] if _is(c["designator"], name)]
        if not parts:
            raise ValueError(
                f"connector {name!r} is not on the saved sheet, so it cannot be turned; a new "
                "connector takes orientation and mirror in new_connectors"
            )
        several = len(parts) > 1
        first = parts[0]["current_part_id"]  # the one an entry without part means
        every = {c["unique_id"] for c in parts}
        if entry.get("part") not in (None, ""):
            number = self._part_id(entry["part"])
            parts = [c for c in parts if c["current_part_id"] == number]
            if not parts:
                raise ValueError(f"connector {name} has no part {entry['part']!r} on the saved sheet")
        if len(parts) > 1:
            letters = ", ".join(chr(64 + c["current_part_id"]) for c in parts)
            raise ValueError(f"connector {name} has several parts ({letters}): name the one to turn with part")
        removed = {f[1] for kind, *f in records if kind == "REMOVE"}
        renamed = {f[0] for kind, *f in records if kind == "DESIGNATOR"}
        if parts[0]["unique_id"] in removed or every & renamed:
            raise ValueError(f"connector {name}: turn it in a call that does not rename (any part of) or remove it")
        same = [e.get("part") for e in entries if _is(e.get("designator", ""), name)]
        if [first if p in (None, "") else self._part_id(p) for p in same].count(parts[0]["current_part_id"]) > 1:
            raise ValueError(f"connector {name} is listed twice: give its place and orientation in one entry")
        return parts[0], several

    def _held(self, part: dict[str, Any]) -> list[tuple[str, str, str, bool]]:
        """(unique id, designator, pin unique id, whether linked to it) of the wires
        and no-connects on the pins of a connector; a wire may lie on a pin without
        the link Altium makes when it loads the sheet."""
        ids = {p["unique_id"] for p in part["pins"]}
        by_hot = {(p["hot_end"]["x"], p["hot_end"]["y"]): p["unique_id"] for p in part["pins"]}
        held = []
        for w in self.sheet["wires"]:
            pts = w["points"]
            if len(pts) < 4:
                continue
            for uid, end in ((w["end_vertex1_conn_uid"], pts[:2]), (w["end_vertex2_conn_uid"], pts[-2:])):
                pin = uid if uid in ids else by_hot.get(tuple(end))
                if pin:
                    held.append((w["unique_id"], w["designator"], pin, uid in ids))
        for n in self.sheet["no_connects"]:
            if (n["x"], n["y"]) in by_hot:
                held.append((n["unique_id"], n["name"], by_hot[n["x"], n["y"]], False))
        return held

    @staticmethod
    def turn_record(move: dict[str, Any]) -> list[Any]:
        """P11TURN|unique id|orientation|mirrored|x|y; '' keeps."""
        ori, mirror = move.get("orientation"), move.get("mirror")
        place = [int(move["x"]), int(move["y"])] if moves(move) else ["", ""]
        return ["P11TURN", move["unique_id"], "" if ori is None else ori,
                "" if mirror is None else int(mirror), *place]

    def kind_records(
        self, updates: list[dict[str, Any]], connectors: list[dict[str, Any]], new: set[str], copies: bool
    ) -> list[list[Any]]:
        """P11CONNKIND|unique id|component type for each part of the component_updates
        connectors; '' and the designator at the end for one the call places or
        copies. connectors: SheetInCall's; new: the designators it places, upper case."""
        records = []
        part_ids = {c["unique_id"]: c["current_part_id"] for c in self.sheet["connectors"]}
        for update in updates:
            if update.get("component_kind") is None:
                continue
            name = str(update.get("designator", "")).strip()
            kind = self._kind(update["component_kind"], f"connector {name}")
            parts = [c for c in connectors if _is(c["name"], name) and not c["gone"]]
            if not parts and not copies and name.upper() not in new:
                raise ValueError(f"component_kind: no connector {name!r} on the sheet")
            if len({c["library"] for c in parts}) > 1 or len({part_ids[c["uid"]] for c in parts}) < len(parts):
                raise ValueError(
                    f"component_kind: several connectors are named {name}: give each its own name "
                    "(designator_updates)"
                )
            if self._kinds.setdefault(name.upper(), kind) != kind:
                raise ValueError(f"connector {name}: two different component kinds")
            records += [["P11CONNKIND", c["uid"], kind] for c in parts] or [["P11CONNKIND", "", kind, name]]
        return records

    # --- Taps ---------------------------------------------------------------------

    def tap_records(self, items: list[Any], records: list[Record]) -> list[list[Any]]:
        """P11TAP|designator|x|y|orientation (x, y: its branch end). records: those
        of the call that place, move and remove wires and splices."""
        if not items:
            return []
        state = _WiresInCall(self.sheet, records)
        for item in items:
            tap = _tap(item)
            tap["through"] = self._through_wire(tap, state)
            state.splices.append({"name": tap["designator"], "uid": "", "at": tap["at"]})
            self._taps.append(tap)
        return [["P11TAP", t["designator"], *t["at"], t["orientation"]] for t in self._taps]

    @staticmethod
    def _through_wire(tap: dict[str, Any], state: _WiresInCall) -> str:
        """The designator of the one wire the tap will sit on."""
        name, on, at = tap["designator"], tap["on"], tap["at"]
        for s in state.splices:
            if _is(s["name"], name):
                raise ValueError(f"tap {name}: the sheet has a splice or tap {name} already, at {_text(s['at'])}")
            if _same(s["at"], at):
                raise ValueError(f"tap {name}: {s['name']} is already at its branch end {_text(at)}")
        beside = [w["name"] for w in state.wires if _runs_through(w, at)]
        if beside:
            raise ValueError(
                f"tap {name}: {', '.join(beside)} runs through its branch end {_text(at)}. A tap stands "
                f"beside its wire: the wire passes {TAP_LENGTH} mils away, at {_text(on)}, and only the "
                "branch ends on the tap"
            )
        through = [w for w in state.wires if _runs_through(w, on)]
        if not through:
            corner = [w["name"] for w in state.wires if any(_same(p, on) for p in w["points"])]
            raise ValueError(
                f"tap {name}: no wire passes through {_text(on)}, {TAP_LENGTH} mils from its branch end {_text(at)}"
                + (f" ({', '.join(corner)} only ends or turns there)" if corner else "")
                + ("; wires copied in this call are not known yet: place the tap in the next one"
                   if state.copies else "")
            )
        if len(through) > 1:
            raise ValueError(
                f"tap {name}: {', '.join(w['name'] for w in through)} all pass through {_text(on)}, and "
                "Altium would choose one: give a point only one wire passes"
            )
        if any(_same(p, at) for p in through[0]["points"]):
            raise ValueError(
                f"tap {name}: {through[0]['name']} passes through {_text(on)} but also ends or turns at the "
                f"branch end {_text(at)}; a wire cannot branch off itself"
            )
        return through[0]["name"]

    # --- Twists and shields -------------------------------------------------------

    def areas(
        self, kind: str, items: list[dict[str, Any]], records: list[Record]
    ) -> tuple[list[tuple[dict[str, Any], list[list[Any]]]], list[list[Any]]]:
        """The twists / shields entries that place or move a rectangle, each with the
        records of its data, and the records of the entries that only give data for
        one of the saved sheet, which keeps its place. records: the call's so far."""
        removed = {f[1] for name, *f in records if name == "REMOVE"}
        placed, data = [], []
        for item in items:
            if all(c in item for c in CORNERS) or not item.keys() & {*AREA_KEYS, "unique_id"}:
                placed.append((item, self._placed_area(kind, item)))
            else:
                data.append(self._area_on_sheet(kind, item, removed))
        return placed, data

    def _placed_area(self, kind: str, item: dict[str, Any]) -> list[list[Any]]:
        """The records of the data of an entry with corners."""
        name = str(item.get("designator") or "").strip()
        if "unique_id" in item:
            raise ValueError(
                f"{kind} {name or '?'}: unique_id names one that keeps its place; leave it or the corners out"
            )
        if not item.keys() & AREA_KEYS:
            return []
        if name:
            self._one_of(kind, name, [o for o in self.sheet[f"{kind}s"] if _is(o["designator"], name)])
        return self._area_records(kind, item, "")

    def _area_on_sheet(self, kind: str, item: dict[str, Any], removed: set[str]) -> list[Any]:
        """The record of an entry without corners. The script finds the object by its
        unique id: names need not be unique, and corners off the grid cannot be sent."""
        name, uid = (str(item.get(k) or "").strip() for k in ("designator", "unique_id"))
        where = f"{kind} {' '.join(filter(None, (name, uid))) or '?'}"
        found = [
            o for o in self.sheet[f"{kind}s"]
            if (name or uid) and (not name or _is(o["designator"], name)) and (not uid or o["unique_id"] == uid)
        ]
        if not found or item.keys() & set(CORNERS):
            raise ValueError(
                f"{where}: give x1, y1, x2, y2 (mils), or none of them and the designator or unique_id "
                f"of a {kind} on the saved sheet"
            )
        self._one_of(kind, name, found)
        shape = [k for k in ("rotation", "style", "keep_aspect") if item.get(k) is not None]
        if shape:
            raise ValueError(f"{where}: {', '.join(shape)} needs its corners x1, y1, x2, y2 too")
        if found[0]["unique_id"] in removed:
            raise ValueError(f"{where}: the call removes it")
        if not found[0]["unique_id"]:
            raise ValueError(f"{where}: it has no unique id to find it by; give its corners x1, y1, x2, y2 too")
        records = self._area_records(kind, {**item, "designator": found[0]["designator"]}, found[0]["unique_id"])
        if not records:
            raise ValueError(f"{where}: nothing to set")
        return records[0]

    @staticmethod
    def _one_of(kind: str, name: str, found: list[dict[str, Any]]) -> None:
        if len(found) > 1:
            raise ValueError(
                f"{kind} {name}: {len(found)} have that designator on the saved sheet "
                f"({', '.join(o['unique_id'] for o in found)}): name the one with unique_id, without corners"
            )

    def _area_records(self, kind: str, item: dict[str, Any], uid: str) -> list[list[Any]]:
        """P11AREA|unique id|component type|part number|library[|name|value...] ('' as
        unique id: the twist or shield of the record before; elsewhere: left as it is),
        or none when the entry gives no data."""
        name = str(item.get("designator") or "").strip()
        where = f"{kind} {name or uid or '?'}"
        component_kind: int | str = ""
        if item.get("component_kind") is not None:
            if kind != "shield":
                raise ValueError(f"{where}: a {kind} has no component_kind")
            component_kind = self._kind(item["component_kind"], where)
        parameters = item.get("parameters") or {}
        if not isinstance(parameters, dict):
            raise ValueError(f"{where}: parameters must be an object of names and values")  # noqa: TRY004
        values = {str(k).strip(): str(v) for k, v in parameters.items() if v is not None and str(v).strip()}
        if "" in values:
            raise ValueError(f"{where}: a parameter without a name")
        for reserved in ("Designator", "Comment"):
            if any(_is(k, reserved) for k in values):
                raise ValueError(f"{where}: {reserved} is no parameter to set here")
        if len({k.upper() for k in values}) < len(values):
            raise ValueError(f"{where}: a parameter is given twice (names ignore case)")
        part, library = (str(item.get(k) or "").strip() for k in ("part_number", "source_library"))
        if not values and not part and not library and component_kind == "":
            return []
        self._areas.append({
            "kind": kind, "designator": name, "uid": uid,
            "corners": None if uid else [int(item[c]) for c in CORNERS],
            "component_kind": component_kind, "part_number": part, "source_library": library,
            "parameters": values,
        })
        return [["P11AREA", uid, component_kind, part, library, *(v for pair in values.items() for v in pair)]]

    # --- The saved sheet ----------------------------------------------------------

    def check(self) -> tuple[dict[str, Any], list[str], list[str]]:
        """What the saved sheet has of it, what it lacks (each makes the call fail)
        and warnings."""
        saved = parse_wirdoc(self._path)
        report: dict[str, Any] = {}
        wrong: list[str] = []
        warnings: list[str] = []
        self._check_taps(saved, report, wrong, warnings)
        self._check_turns(saved, report, wrong, warnings)
        self._check_kinds(saved, report, wrong)
        self._check_areas(saved, report, wrong)
        return report, wrong, warnings

    def _check_taps(
        self, saved: dict[str, Any], report: dict[str, Any], wrong: list[str], warnings: list[str]
    ) -> None:
        for tap in self._taps:
            name, at = tap["designator"], tap["at"]
            found = next((s for s in saved["splices"] if _is(s["designator"], name)), None)
            if (
                found is None
                or found["style"] != "tap"
                or found["orientation"] != tap["orientation"]
                or not _same(_mils(found["location"]["x"], found["location"]["y"]), at)
            ):
                wrong.append(f"tap:{name} (not in the saved sheet as asked)")
                continue
            if not _is(found["through_wire"] or "", tap["through"]):
                wrong.append(f"tap:{name} (through wire {found['through_wire']}, expected {tap['through']})")
            if not found["branch_wires"]:
                warnings.append(f"tap {name}: no wire ends at its branch end {_text(at)} yet")
            report.setdefault("taps", []).append({
                "designator": name, "branch_end_mils": list(at), "on_mils": list(tap["on"]),
                "through_wire": found["through_wire"], "branch_wires": found["branch_wires"],
            })

    def _check_turns(
        self, saved: dict[str, Any], report: dict[str, Any], wrong: list[str], warnings: list[str]
    ) -> None:
        connectors = {c["unique_id"]: c for c in saved["connectors"]}
        off = []
        for turn in self._turns:
            label, part = turn["label"], connectors.get(turn["uid"])
            if part is None:
                wrong.append(f"connector_turn:{label} (not found in the saved sheet)")
                continue
            for key in ("orientation", "mirrored"):
                if part[key] != turn[key]:
                    wrong.append(f"connector_turn:{label} ({key} {part[key]}, asked {turn[key]})")
            hot = {p["unique_id"]: _mils(p["hot_end"]["x"], p["hot_end"]["y"]) for p in part["pins"]}
            if hot.keys() != turn["pins"].keys():
                wrong.append(f"connector_turn:{label} (its pins have new unique ids)")
            report.setdefault("connectors_turned", {})[label] = {
                "orientation": part["orientation"], "mirrored": part["mirrored"],
                "pins_mils": {p["designator"]: list(hot[p["unique_id"]]) for p in part["pins"]},
            }
            for uid, name, pin, linked, should_follow in turn["held"]:
                if self._still_on(saved, uid, pin, hot.get(pin), linked):
                    continue
                off.append(f"{name} ({turn['label']}.{turn['pins'][pin]})")
                if should_follow:
                    wrong.append(f"off_pin:{off[-1]}")
        if off:
            report["off_pins"] = off
            warnings.append(
                "off_pins: these wires and no-connects were on a pin of a turned connector and are not any "
                "more; reroute them to connectors_turned pins_mils"
            )

    @staticmethod
    def _still_on(saved: dict[str, Any], uid: str, pin: str, hot: Point | None, linked: bool) -> bool:
        """Whether a wire or no-connect of the sheet is on the pin (and linked to it,
        if it was), or is gone."""
        wire = next((w for w in saved["wires"] if w["unique_id"] == uid), None)
        if wire is not None:
            pts = wire["points"]
            ends = ((wire["end_vertex1_conn_uid"], pts[:2]), (wire["end_vertex2_conn_uid"], pts[-2:]))
            return hot is not None and any(
                (u == pin or not linked) and _same(_mils(*p), hot) for u, p in ends)
        nc = next((n for n in saved["no_connects"] if n["unique_id"] == uid), None)
        return nc is None or (hot is not None and _same(_mils(nc["x"], nc["y"]), hot))

    def _check_kinds(self, saved: dict[str, Any], report: dict[str, Any], wrong: list[str]) -> None:
        for name, kind in self._kinds.items():
            read = {c["component_kind"] for c in saved["connectors"] if _is(c["designator"], name)}
            if read != {COMPONENT_KIND_NAMES[kind]}:
                wrong.append(
                    f"component_kind:{name} ({', '.join(sorted(read)) or 'no such connector'}, "
                    f"asked {COMPONENT_KIND_NAMES[kind]})"
                )
            report.setdefault("component_kinds", {})[name] = ", ".join(sorted(read))

    def _check_areas(self, saved: dict[str, Any], report: dict[str, Any], wrong: list[str]) -> None:
        for area in self._areas:
            kind, name = area["kind"], area["designator"]
            objects = saved[f"{kind}s"]
            if area["uid"]:
                label = f"{kind}:{name or area['uid']}"
                found = next((o for o in objects if o["unique_id"] == area["uid"]), None)
            elif name:
                label = f"{kind}:{name}"
                found = next((o for o in objects if _is(o["designator"], name)), None)
            else:
                x1, y1, x2, y2 = area["corners"]
                corners = [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]
                label = f"{kind}:{','.join(map(str, corners))}"
                found = next((o for o in objects if [round(o[c] * 10) for c in CORNERS] == corners), None)
            if found is None:
                wrong.append(f"{label} (not in the saved sheet)")
                continue
            has = {k.upper(): v for k, v in found["parameters"].items()}
            read: dict[str, Any] = {
                "parameters": {k: has.get(k.upper()) for k in area["parameters"]},
                "part_number": found["part_number"],
                "source_library": found["source_library"],
            }
            wanted = {k: area[k] for k in read if area[k]}
            if area["component_kind"] != "":
                read["component_kind"] = found["component_kind"]
                wanted["component_kind"] = COMPONENT_KIND_NAMES[area["component_kind"]]
            for key, value in wanted.pop("parameters", {}).items():
                if read["parameters"][key] != value:
                    wrong.append(f"{label} ({key} {read['parameters'][key]!r}, asked {value!r})")
            for key, value in wanted.items():
                if read[key] != value:
                    wrong.append(f"{label} ({key} {read[key]!r}, asked {value!r})")
            report.setdefault(f"{kind}_data", {})[name or label] = read


def existing_taps_need_reload(plan: PlacementPlan, records: list[Record]) -> bool:
    """Whether a call changes or copies wires where there are taps: Altium finds the
    wire through a tap only when it loads the document."""
    copied = [r for r in records if r[0] == "COPYFROM" and _copies_wiring(r)]
    if not copied and not any(r[0] in ("WIRE", "REROUTE", "REMOVE") for r in records):
        return False
    return _has_taps(plan.sheet) or any(_source_has_taps(r[1]) for r in copied)


def _copies_wiring(record: Record) -> bool:
    """Whether a COPYFROM record (its fields 8 and 9: the object types left out, and
    the only ones copied) takes wires or splices along."""
    out, only = ((record[i] if len(record) > i else "").split(",") for i in (8, 9))
    return any(t in only if only != [""] else t not in out for t in ("82", "83"))


def _has_taps(sheet: dict[str, Any]) -> bool:
    return any(s["style"] == "tap" for s in sheet["splices"])


def _source_has_taps(path: str) -> bool:
    try:
        return _has_taps(parse_wirdoc(Path(path)))
    except (OSError, KeyError, ValueError):
        return True  # not known: linking again does no harm
