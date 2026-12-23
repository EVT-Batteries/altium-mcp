"""Parameters and shields of a layout drawing's connection points (edit_harness_layout).

A connection point (RECORD 110) owns its parameters (RECORD 41) as a covering does. A
shield with connection (RECORD 121, Style 1) sits on a point like a splice: the point's
list of held objects names the shield record's own UniqueID, without pins, and the
shield's drain wire is routed from there; on no point, that wire only follows a route
all the shield's wires share. Altium's import never puts one on a point.
"""

from __future__ import annotations

from typing import Any

SHIELD_WITH_CONNECTION = 1

# Altium attaches a parameter of these names only to the objects that have such a field
# (SchDataParameter.UpdateOwner); of a connection point it drops them when it loads the
# drawing
DROPPED_NAMES = {
    "comment", "description", "defaultnet", "hiddennetname", "pinselectionmemory",
    "pinuniqueid",
}


def connected_shields(shields: list[dict[str, Any]]) -> dict[str, str]:
    """{UniqueID: name} of the shields with connection; the name is the designator, or
    the UniqueID when there is none or several share it."""
    mine = [s for s in shields if s.get("style") == SHIELD_WITH_CONNECTION]
    names = [s.get("designator") or "" for s in mine]
    return {
        s["unique_id"]: name if name and names.count(name) == 1 else s["unique_id"]
        for s, name in zip(mine, names)
    }


def link_views(point: dict[str, Any]) -> None:
    """Name the associated part each physical view of a point shows (None: it is gone)."""
    parts = {p["_uid"]: p["part_number"] for p in point["associated_parts"]}
    for view in point["views"]:
        view["associated_part"] = parts.get(view.pop("_part_uid"))
    for part in point["associated_parts"]:
        part.pop("_uid")


def lost_with(point: dict[str, Any]) -> str:
    """What deleting the point takes along: its parameters and associated parts, or ''."""
    what = [f"parameter {n} = {v!r}" for n, v in (point.get("parameters") or {}).items()]
    what += [f"part {p['part_number']}" for p in point.get("associated_parts") or []]
    return ", ".join(what)


def known_texts(point: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """The texts of an existing point an edit can place: its own, those of its
    parameters and of the parameters the same entry sets."""
    given = item.get("parameters")
    names = [
        *(given if isinstance(given, dict) else ()),
        *(item.get("blank_parameters") or ()),
    ]
    old = {**point.get("texts", {}), **point.get("_parameter_texts", {})}
    seen = {n.lower() for n in old}
    return {**old, **{str(n): None for n in names if str(n).lower() not in seen}}


def parameter_edits(
    item: dict[str, Any], ref: str, point: dict[str, Any] | None, where: str
) -> tuple[list[list[Any]], dict[str, Any], list[str], list[str]]:
    """(records, expected, errors, warnings) of an entry's parameters,
    blank_parameters and delete_parameters. expected: {"set": {name: value}, "gone":
    [names]} for check_points; empty when the entry names none."""
    errors: list[str] = []
    warnings: list[str] = []
    given = item.get("parameters") or {}
    lists = {k: item.get(k) or [] for k in ("blank_parameters", "delete_parameters")}
    if not isinstance(given, dict):
        errors.append(f"{where}: parameters must be {{name: value}}")
    errors += [
        f"{where}: {key} must be a list of names"
        for key, names in lists.items()
        if not isinstance(names, (list, tuple))
    ]
    if errors:
        return [], {}, errors, warnings
    values: list[tuple[str, str]] = []
    for name, value in given.items():
        name = str(name).strip()
        if value is None or not str(value).strip():
            warnings.append(
                f"{where}: parameter '{name}' without a value is not written; "
                "blank_parameters empties one"
            )
        else:
            values.append((name, str(value)))
    values += [(str(n).strip(), "") for n in lists["blank_parameters"]]
    gone = [str(n).strip() for n in lists["delete_parameters"]]
    seen: set[str] = set()
    for name in [n for n, _ in values] + gone:
        low = name.lower()
        if not name:
            errors.append(f"{where}: a parameter needs a name")
        elif low == "designator":
            errors.append(f"{where}: the designator is no parameter; use new_designator")
        elif low in DROPPED_NAMES:
            errors.append(
                f"{where}: Altium drops a connection point's '{name}' parameter when it "
                "loads the drawing; give it another name"
            )
        elif low in seen:
            errors.append(f"{where}: parameter '{name}' is named more than once")
        seen.add(low)
    if errors:
        return [], {}, errors, warnings
    has = {n.lower() for n in (point or {}).get("parameters") or {}}
    warnings += [f"{where}: no parameter '{n}' to delete" for n in gone if n.lower() not in has]
    records = [["OBJPARAM", ref, n, v] for n, v in values]
    records += [["OBJDELPARAM", ref, n] for n in gone]
    return records, {"set": dict(values), "gone": gone} if records else {}, errors, warnings


def merge_expected(first: dict[str, Any], later: dict[str, Any]) -> dict[str, Any]:
    """What two entries for one point expect together: the later one counts for a name
    both give (names compare without case)."""
    named = {n.lower() for n in [*later["set"], *later["gone"]]}
    return {
        "set": {
            **{n: v for n, v in first["set"].items() if n.lower() not in named},
            **later["set"],
        },
        "gone": [n for n in first["gone"] if n.lower() not in named] + later["gone"],
    }


class ShieldPlan:
    """Which connection points hold each shield with connection, and what an edit makes
    of it. Points are UniqueIDs, or DES:<designator> for new ones."""

    def __init__(self, layout: dict[str, Any]) -> None:
        self.shields = {s["unique_id"]: s for s in layout.get("shields", [])}
        self.names = connected_shields(layout.get("shields", []))
        self.points: dict[str, list[str]] = {u: [] for u in self.shields}
        for cp in layout.get("connection_points", []):
            for uid in cp.get("_shields", []):
                self.points[uid].append(cp["unique_id"])
        self.before = {u: list(p) for u, p in self.points.items()}
        self.claimed: dict[str, str] = {}  # shield -> the point an entry gives it to

    def find(self, name: Any) -> tuple[str | None, str]:
        """(UniqueID, '') of the shield with connection of this designator or UniqueID,
        or (None, why)."""
        name = str(name).strip()
        same = [u for u, s in self.shields.items() if name in (u, s.get("designator"))]
        hits = [u for u in same if u in self.names]
        if len(hits) == 1:
            return hits[0], ""
        if hits:
            return None, f"several shields are named '{name}'; give the one meant by its unique_id"
        if same:
            return None, (
                f"'{name}' is a shield without connection: only a shield with connection "
                "(style 1) sits on a connection point"
            )
        return None, f"no shield '{name}'"

    def on(self, point: str) -> list[str]:
        """Names of the shields with connection a point holds."""
        return [self.names[u] for u, refs in self.points.items() if point in refs and u in self.names]

    def assign(self, name: Any, point: str) -> str:
        """The shield to this point, off every other one. Returns an error or ''."""
        uid, why = self.find(name)
        if uid is None:
            return why
        other = self.claimed.setdefault(uid, point)
        if other != point:
            return f"shield '{name}' is given to both {other.removeprefix('DES:')} and this point"
        self.points[uid] = [point]
        return ""

    def release(self, name: Any, point: str) -> bool:
        """Take a shield (with connection or not) off the point; False when the point
        holds none of this name. One an earlier entry already took from the point is
        released."""
        name = str(name).strip()
        for uid, refs in self.points.items():
            if point in refs and name in (uid, self.shields[uid].get("designator")):
                refs.remove(point)
                return True
        uid = self.find(name)[0]
        return uid is not None and point in self.before[uid]

    def _changed(self) -> list[str]:
        return [u for u, refs in self.points.items() if refs != self.before[u]]

    def records(self) -> list[list[Any]]:
        out = []
        for uid in self._changed():
            old, new = self.before[uid], self.points[uid]
            out += [["CPUNASSIGN", ref, uid] for ref in old if ref not in new]
            out += [["CPASSIGN", ref, uid] for ref in new if ref not in old]
        return out

    def expected(self) -> dict[str, list[str]]:
        """{shield: points} of the shields the edit moves."""
        return {u: list(self.points[u]) for u in self._changed()}


def check_points(
    layout: dict[str, Any], parameters: dict[str, dict[str, Any]], shields: dict[str, list[str]]
) -> list[str]:
    """Differences between a re-read drawing and what an edit asked of its connection
    points: parameters {point: parameter_edits' expected}, shields ShieldPlan.expected()."""
    problems: list[str] = []
    cps = layout.get("connection_points", [])
    by_ref = {f"DES:{cp['designator']}": cp for cp in cps}
    by_ref.update({cp["unique_id"]: cp for cp in cps})
    for ref, wanted in parameters.items():
        cp = by_ref.get(ref)
        if cp is None:
            problems.append(
                f"connection point {ref.removeprefix('DES:')}: not in the saved drawing"
            )
            continue
        where = f"connection point {cp['designator'] or ref}"
        saved = {n.lower(): v for n, v in (cp.get("parameters") or {}).items()}
        for name, value in wanted["set"].items():
            if name.lower() not in saved:
                problems.append(f"{where}: no parameter '{name}' in the saved drawing")
            elif saved[name.lower()] != value:
                problems.append(
                    f"{where}: parameter '{name}' is {saved[name.lower()]!r} in the saved "
                    f"drawing, not {value!r}"
                )
        problems += [
            f"{where}: parameter '{name}' is still in the saved drawing"
            for name in wanted["gone"]
            if name.lower() in saved
        ]
    saved_shields = {s["unique_id"]: s for s in layout.get("shields", [])}

    def names(refs: list[str]) -> str:
        found = [(by_ref.get(r) or {}).get("designator") or r.removeprefix("DES:") for r in refs]
        return ", ".join(sorted(found)) or "no connection point"

    for uid, refs in shields.items():
        now = names([cp["unique_id"] for cp in cps if uid in cp.get("_shields", [])])
        if uid not in saved_shields:
            problems.append(f"shield {uid}: not in the saved drawing")
        elif now != names(refs):
            problems.append(
                f"shield {saved_shields[uid].get('designator') or uid}: held by {now} in the "
                f"saved drawing, not {names(refs)}"
            )
    return problems
