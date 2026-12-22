"""Strip and pull-off lengths for add_harness_wiring, given by name and with a
unit: what is asked, the spec records for it and the check of the saved file.

Altium keeps them as parameters StripLength / PullOffLength, integer text in
internal units (1 mil = 10000), on the crimp in a cavity, on the pin while the
cavity holds no crimp, and on a no-connect.
"""

from __future__ import annotations

import re
from decimal import Decimal
from fractions import Fraction
from typing import Any

PARAMETERS = {"strip_length": "StripLength", "pull_off_length": "PullOffLength"}
RECORD = "P11LENGTH"
# Internal units per unit, exact
_UNITS = {"mm": Fraction(10000 * 10000, 254), "mil": Fraction(10000), "in": Fraction(10_000_000)}
_LENGTH = re.compile(r"\s*([0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*(mm|mil|in|)\s*", re.IGNORECASE)

Cavity = tuple[str, str]  # connector designator (upper case), pin
Values = dict[str, str]  # strip_length / pull_off_length: internal units, "" removes


def internal_length(value: Any) -> str | None:
    """A length ("5 mm", "200 mil", "0.2 in", a plain number is mm) as Altium
    stores it, rounded as its own converter does (half to even). None for
    anything else, or from 2**31 on (Draftsman reads no more)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    match = _LENGTH.fullmatch(value if isinstance(value, str) else format(Decimal(str(value)), "f"))
    if match is None:
        return None
    units = round(Fraction(match[1]) * _UNITS[match[2].lower() or "mm"])
    return str(units) if units < 2**31 else None


def named_lengths(item: dict[str, Any], where: str) -> Values:
    """The strip_length / pull_off_length an entry gives; None removes one."""
    values = {}
    for name in PARAMETERS:
        if name not in item:
            continue
        text = "" if item[name] is None else internal_length(item[name])
        if text is None:
            raise ValueError(
                f"{where}: {name} must be a length such as 5 (mm), \"5 mm\", \"200 mil\" or "
                f"\"0.2 in\", or null to remove it, not {item[name]!r}"
            )
        values[name] = text
    return values


class SheetInCall:
    """The connectors and no-connects of the saved sheet as a call leaves them:
    renamed first, then removed, as the script does. Each is {name, was, uid, pins,
    gone}."""

    def __init__(
        self,
        sheet: dict[str, Any],
        renames: list[dict[str, Any]],
        removals: list[list[str]],
        clear_existing: bool,
    ) -> None:
        self.connectors = [
            {"name": c["designator"], "was": c["designator"], "uid": c["unique_id"],
             "library": c.get("lib_reference"), "gone": False,
             "pins": {p["designator"] for p in c["pins"]}}
            for c in sheet["connectors"]
        ]
        self.no_connects = [
            {"name": n["name"], "was": n["name"], "uid": n["unique_id"], "gone": clear_existing,
             "at": (round(n["x"] * 10), round(n["y"] * 10))}
            for n in sheet["no_connects"]
        ]
        for r in renames:
            uid, name = (str(r.get(k, "")).strip() for k in ("unique_id", "designator"))
            for o in self.no_connects:
                if o["uid"] == uid:
                    o["name"] = name
            hit = next((c for c in self.connectors if c["uid"] == uid), None)
            if hit is not None:
                parts = [hit] if r.get("part_only") else [
                    c for c in self.connectors
                    if (c["name"], c["library"]) == (hit["name"], hit["library"])]
                for c in parts:
                    c["name"] = name
        for kind, ref, *_ in removals:
            for o in self.connectors if kind == "CONNECTOR" else self.no_connects:
                if o["uid"] == ref and kind in ("UID", "CONNECTOR") or (
                    kind == "NOCONNECT" and o["name"].upper() == ref.upper()
                ):
                    o["gone"] = True


def _new_name(objects: list[dict[str, Any]], name: str) -> str | None:
    """What the call renames the object of that name to, None when it does not."""
    return next((o["name"] for o in objects
                 if o["was"].upper() == name.upper() != o["name"].upper()), None)


class LengthPlan:
    """The lengths one call asks for: collected first, then written as records,
    then compared with the saved file."""

    def __init__(self) -> None:
        self._cavities: dict[Cavity, Values] = {}
        self._crimped: set[Cavity] = set()  # cavities a crimp of this call goes into
        self._raw: dict[Cavity, set[str]] = {}  # given in parameters as integers
        self._names: dict[Cavity, tuple[str, str]] = {}  # as given
        self._placed: list[tuple[int, int, str, Values]] = []  # new no-connects with lengths
        self._new: list[tuple[int, int, str]] = []  # every new no-connect
        self._no_connects: dict[str, tuple[str, Values]] = {}  # by unique id: label, values

    def _cavity(self, connector: str, pin: str, values: Values) -> None:
        cavity = (connector.upper(), pin)
        self._names.setdefault(cavity, (connector, pin))
        known = self._cavities.setdefault(cavity, {})
        for name, text in values.items():
            if known.setdefault(name, text) != text:
                raise ValueError(f"{connector}.{pin}: two different values for {name}")
        for name in known:
            if PARAMETERS[name].lower() in self._raw.get(cavity, ()):
                raise ValueError(
                    f"{connector}.{pin}: give {name} or the parameter {PARAMETERS[name]}, not both"
                )

    def add_part(
        self, connector: str, pin: str, item: dict[str, Any], crimp: bool, part_number: str
    ) -> None:
        """A cavity part of the call (before its record is built)."""
        where = f"{connector}.{pin}"
        values = named_lengths(item, where)
        if values and not (connector and pin):
            raise ValueError(f"{where}: a length needs connector and pin")
        if values and not crimp:
            raise ValueError(f"{where}: only a crimp has {' / '.join(values)}")
        if values and not part_number:
            raise ValueError(
                f"{where}: no crimp is given; set the lengths of a cavity as it is with "
                "termination_lengths"
            )
        if not crimp or not part_number:
            return
        cavity = (connector.upper(), pin)
        self._crimped.add(cavity)
        self._raw.setdefault(cavity, set()).update(
            str(k).lower() for k, v in (item.get("parameters") or {}).items()
            if v is not None and str(v).strip()
        )
        self._cavity(connector, pin, values)

    def add_placed(self, x: int, y: int, name: str, item: dict[str, Any]) -> None:
        """A no-connect the call places."""
        self._new.append((x, y, name))
        if values := named_lengths(item, f"no-connect {name}"):
            self._placed.append((x, y, name, values))

    def add_existing(self, entries: list[Any], sheet: SheetInCall) -> None:
        """The termination_lengths entries."""
        for entry in entries:
            known = {"connector", "pin", "no_connect", "unique_id", *PARAMETERS}
            targets = (
                [k for k in ("connector", "no_connect", "unique_id") if entry.get(k)]
                if isinstance(entry, dict) and set(entry) <= known else []
            )
            by_pin = targets == ["connector"]
            if len(targets) != 1 or by_pin != (entry.get("pin") not in (None, "")):
                raise ValueError(
                    "termination_lengths: an entry is {connector, pin} or {no_connect} or "
                    f"{{unique_id}} with strip_length and / or pull_off_length, not {entry!r}"
                )
            ref = str(entry[targets[0]]).strip()
            label = f"{ref}.{str(entry['pin']).strip()}" if by_pin else ref
            values = named_lengths(entry, label)
            if not values:
                raise ValueError(f"termination_lengths: {label} gives no length")
            if by_pin:
                self._cavity(ref, str(entry["pin"]).strip(), values)
                continue
            if targets == ["no_connect"]:
                named = [n for n in sheet.no_connects if n["name"].upper() == ref.upper()]
                new_name = _new_name(sheet.no_connects, ref)
                if not named and new_name is not None:
                    raise ValueError(
                        f"termination_lengths: the call renames {ref} to {new_name}: use that name"
                    )
            else:
                named = [n for n in sheet.no_connects if n["uid"] == ref]
            found = [n["uid"] for n in named if not n["gone"]]
            if named and not found:
                raise ValueError(f"termination_lengths: the call removes no-connect {ref}")
            if len(found) != 1:
                raise ValueError(
                    f"termination_lengths: {len(found)} no-connects {ref!r} in the saved sheet"
                    + (f"; name one by unique_id: {', '.join(found)}" if found else "")
                )
            if found[0] in self._no_connects:
                raise ValueError(f"termination_lengths: no-connect {ref!r} is given twice")
            self._no_connects[found[0]] = (label, values)

    def check_targets(self, sheet: SheetInCall, new_connectors: set[str], copies: bool) -> None:
        """Refuse lengths for a connector the call removes or renames (unless it
        may place one of that name) and for a new no-connect that is not the only
        one of its name at its place."""
        for cavity, values in self._cavities.items():
            if not values or copies or cavity[0] in new_connectors:
                continue
            named = [c for c in sheet.connectors if c["name"].upper() == cavity[0]]
            shown = [c for c in named if cavity[1] in c["pins"]] or named
            label = ".".join(self._names[cavity])
            if shown and all(c["gone"] for c in shown):
                raise ValueError(f"{label}: the call removes this connector")
            new_name = _new_name(sheet.connectors, cavity[0])
            if not named and new_name is not None:
                raise ValueError(f"{label}: the call renames this connector to {new_name}: "
                                 "use that name")
        there = [(*n["at"], n["name"]) for n in sheet.no_connects if not n["gone"]]
        for x, y, name, _ in self._placed:
            if (self._new + there).count((x, y, name)) > 1:
                raise ValueError(
                    f"no-connect {name}: more than one of that name at {x}, {y}; its length "
                    "cannot be given to one of them"
                )

    def crimp_parameters(self, connector: str, pin: str) -> dict[str, str]:
        """Parameters for the crimp's own record (the script then keeps no
        older value in the cavity)."""
        values = self._cavities.get((connector.upper(), pin), {})
        return {PARAMETERS[k]: text for k, text in values.items() if text}

    def _cavity_records(self, crimped: bool) -> list[tuple[Any, ...]]:
        """Records of the cavities a crimp goes into, or of the others."""
        records = []
        for cavity, values in self._cavities.items():
            if (cavity in self._crimped) == crimped:
                records += [(RECORD, "CAVITY", *self._names[cavity], PARAMETERS[k], text)
                            for k, text in values.items() if not (crimped and text)]
        return records

    def records_before(self) -> list[tuple[Any, ...]]:
        """Removals that go before the crimps: a new crimp takes over what the
        cavity had."""
        return self._cavity_records(crimped=True)

    def records_after(self) -> list[tuple[Any, ...]]:
        """The rest, once every part and no-connect is placed."""
        records = self._cavity_records(crimped=False)
        for x, y, name, values in self._placed:
            records += [(RECORD, "NCAT", x, y, name, PARAMETERS[k], text)
                        for k, text in values.items() if text]
        for uid, (_, values) in self._no_connects.items():
            records += [(RECORD, "NCUID", uid, PARAMETERS[k], text) for k, text in values.items()]
        return records

    def asked(self) -> bool:
        return bool(any(self._cavities.values()) or self._placed or self._no_connects)

    def check(self, sheet: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
        """(lengths read from the saved sheet, "strip_length:P1.1" per value that
        is not as asked, warnings)."""
        read: dict[str, Any] = {}
        wrong: list[str] = []
        warnings: list[str] = []

        def compare(label: str, values: Values, holders: list[dict[str, Any]]) -> None:
            for name, text in values.items():
                got = [h.get(name) for h in holders]
                want = int(text) if text else None
                ok = bool(got) and all((g["raw"] if g else None) == want for g in got)
                read.setdefault(label, {})[name] = next((g for g in got if g), None)
                if not ok:
                    wrong.append(f"{name}:{label}")

        for cavity, values in self._cavities.items():
            if not values:
                continue
            label = ".".join(self._names[cavity])
            pin = next(
                (p for c in sheet.get("connectors", []) if c["designator"].upper() == cavity[0]
                 for p in c["pins"] if p["designator"] == cavity[1]), None)
            parts = pin["cavity_parts"] if pin else []
            holders = [p for p in parts if p["type"] == "crimp"]
            if pin and not holders:
                holders = [pin.get("unused_lengths", {}) if parts else pin]
                if parts and any(values.values()):
                    warnings.append(
                        f"{label} holds no crimp but another part: the length is on "
                        "the pin, where Altium's drawings and tables do not read it"
                    )
            compare(label, values, holders)
        no_connects = sheet.get("no_connects", [])
        for x, y, name, values in self._placed:
            compare(name, values, [
                n for n in no_connects
                if (n["name"], round(n["x"] * 10), round(n["y"] * 10)) == (name, x, y)][-1:])
        for uid, (label, values) in self._no_connects.items():
            compare(label, values, [n for n in no_connects if n["unique_id"] == uid])
        return read, wrong, warnings
