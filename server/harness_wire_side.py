"""Wire side of layout connectors: does each connector's wire side face its bundle?

A harness layout drawing (.LdrDoc) shows a connector as its physical view: a picture of
its footprint's 3D model seen from the top. The connector's wires leave one face of the
part (its wire side, rear, terminal-insertion side), and on a layout that face belongs
at the connector's connection point, facing its bundle. Nothing in the layout records
which face that is, and a connector a quarter turn off still has its body beyond its
connection point, so geometry alone cannot catch it.

The wire side comes from the part: the direction it points in the picture at
orientation 0 ("+X", "-X", "+Y", "-Y"), from a database library column (default
"Layout Wire Side") or given by the caller per designator or part number.

How Altium draws the picture (Altium 26.12): it regenerates the bitmap from the 3D model
unmirrored (SchPhysicalModelsOwnerImplementation.GeneratePhysicalView never mirrors it) and
turns it counter-clockwise by the connector's orientation plus the view's own rotation; a
mirrored connector turns it clockwise instead (a plug at 270 deg mirrored drew its wire
side where 90 deg unmirrored would). So the picture's angle is s * (orientation + view
rotation) with s = -1 for a mirrored connector.

Pure geometry on parse_ldrdoc's result: no Altium, no file access.
"""
from __future__ import annotations

import math
from typing import Any

DEFAULT_COLUMN = "Layout Wire Side"
DIRECTIONS: dict[str, tuple[int, int]] = {"+X": (1, 0), "-X": (-1, 0), "+Y": (0, 1), "-Y": (0, -1)}
_ALIASES = {"X+": "+X", "X-": "-X", "Y+": "+Y", "Y-": "-Y", "X": "+X", "Y": "+Y"}
# a wire side within 45 degrees of its bundle's direction faces it
_FACING_COS = math.cos(math.radians(45)) - 1e-9


def parse_wire_side(text: Any) -> str | None:
    """'+X' / '-X' / '+Y' / '-Y' (also 'X+', 'x-', ...), else None."""
    t = str(text or "").strip().upper().replace(" ", "")
    t = _ALIASES.get(t, t)
    return t if t in DIRECTIONS else None


def _turn(v: tuple[float, float], degrees: float) -> tuple[float, float]:
    """v turned counter-clockwise; exact for quarter turns."""
    q = degrees / 90.0
    if abs(q - round(q)) < 1e-9:
        x, y = v
        for _ in range(int(round(q)) % 4):
            x, y = -y, x
        return float(x), float(y)
    a = math.radians(degrees)
    return v[0] * math.cos(a) - v[1] * math.sin(a), v[0] * math.sin(a) + v[1] * math.cos(a)


def _name(v: tuple[float, float]) -> str:
    """the axis direction nearest v ('+X' ...)."""
    return max(DIRECTIONS, key=lambda k: DIRECTIONS[k][0] * v[0] + DIRECTIONS[k][1] * v[1])


def _main_view(conn: dict[str, Any]) -> dict[str, Any] | None:
    views = [v for v in conn.get("views") or [] if v.get("type") == "ePhysicalView"]
    return next((v for v in views if v.get("main")), views[0] if views else None)


def picture_angle(conn: dict[str, Any], orientation: float | None = None, mirrored: bool | None = None) -> float:
    """Counter-clockwise angle (degrees, 0 <= a < 360) the connector's physical view
    picture is drawn at: s * (orientation + the view's own rotation), s = -1 when
    mirrored. orientation / mirrored override the connector's own."""
    ori = float(conn.get("orientation") or 0) if orientation is None else float(orientation)
    mir = bool(conn.get("mirrored")) if mirrored is None else bool(mirrored)
    view = _main_view(conn) or {}
    angle = ori + float(view.get("rotation_angle") or 0.0)
    return round((-angle if mir else angle) % 360.0, 6)


def wire_side_faces(wire_side: str, conn: dict[str, Any], orientation: float | None = None,
                    mirrored: bool | None = None) -> tuple[float, float]:
    """the sheet direction the wire side points in as the connector is drawn"""
    return _turn(DIRECTIONS[wire_side], picture_angle(conn, orientation, mirrored))


def orientation_facing(wire_side: str, conn: dict[str, Any], want: tuple[float, float],
                       mirrored: bool | None = None) -> int:
    """the orientation (0, 90, 180, 270) that turns the wire side towards want, keeping
    the connector's mirroring and its view's own rotation"""
    def score(o: int) -> tuple[float, int]:
        f = wire_side_faces(wire_side, conn, o, mirrored)
        return (f[0] * want[0] + f[1] * want[1], -o)
    return max((0, 90, 180, 270), key=score)


def _unit(dx: float, dy: float) -> tuple[float, float] | None:
    n = math.hypot(dx, dy)
    return (dx / n, dy / n) if n > 1e-9 else None


def bundle_direction(layout: dict[str, Any], conn: dict[str, Any]) -> tuple[float, float] | None:
    """the direction the connector's bundle leaves its connection point in (the first
    segment of the first bundle ending there); without a bundle, the direction from the
    connector to its connection point. None: no connection point, or no direction."""
    cps = {c["designator"]: c for c in layout.get("connection_points", [])}
    cp = cps.get(conn.get("connection_point") or "")
    if not cp:
        return None
    px, py = float(cp["location"]["x"]), float(cp["location"]["y"])
    for b in layout.get("bundles", []):
        pts = b.get("points") or []
        if len(pts) < 4:
            continue
        xy = list(zip(pts[0::2], pts[1::2]))
        ends = (
            (b.get("end1_connection_point"), xy[0], xy[1:]),
            (b.get("end2_connection_point"), xy[-1], list(reversed(xy[:-1]))),
        )
        for name, end, rest in ends:
            if name != cp["designator"]:
                continue
            for q in rest:  # the first point off the connection point
                d = _unit(float(q[0]) - float(end[0]), float(q[1]) - float(end[1]))
                if d:
                    return d
    loc = conn.get("location") or {}
    return _unit(px - float(loc.get("x", px)), py - float(loc.get("y", py)))


def wire_sides_for(layout: dict[str, Any], library: Any = None, column: str = DEFAULT_COLUMN,
                   overrides: dict[str, str] | None = None) -> dict[str, dict[str, str]]:
    """{designator: {"wire_side": "+X", "source": ...}} for the layout's connectors: an
    override by designator, then by part number, then the part's library row (column,
    any case). Connectors with none are left out; a value that is no direction is
    reported with "invalid"."""
    over = {str(k): v for k, v in (overrides or {}).items()}
    out: dict[str, dict[str, str]] = {}
    for c in layout.get("connectors", []):
        d, pn = c.get("designator", ""), c.get("part_number") or ""
        raw, source = None, ""
        if d in over:
            raw, source = over[d], "wire_sides (designator)"
        elif pn and pn in over:
            raw, source = over[pn], "wire_sides (part number)"
        elif library is not None and pn:
            found = library.find(pn)
            if found:
                table, row = found
                key = next((k for k in row if k.lower() == column.lower()), None)
                if key and str(row[key]).strip():
                    raw, source = row[key], f"{table.name} '{key}'"
        if raw is None:
            continue
        side = parse_wire_side(raw)
        out[d] = {"wire_side": side, "source": source} if side else {"invalid": str(raw), "source": source}
    return out


def check_wire_sides(layout: dict[str, Any], sides: dict[str, dict[str, str]]) -> dict[str, Any]:
    """Each connector shown in its physical view: does its wire side face its bundle?

    Returns connectors (designator, part_number, wire_side, orientation, mirrored,
    picture_angle, faces, bundle_direction, ok, and fix_orientation when not ok),
    problems (one line per connector whose wire side does not face its bundle or whose
    value is invalid) and unknown (connectors without a wire side)."""
    rows: list[dict[str, Any]] = []
    problems: list[str] = []
    unknown: list[str] = []
    for c in layout.get("connectors", []):
        d = c.get("designator", "")
        view = _main_view(c)
        if not view or view.get("hidden"):
            continue  # shown as its symbol: no picture to orient
        info = sides.get(d)
        if not info:
            unknown.append(d)
            continue
        if "invalid" in info:
            problems.append(f"{d}: wire side {info['invalid']!r} ({info['source']}) is not +X, -X, +Y or -Y")
            continue
        want = bundle_direction(layout, c)
        if not want:
            continue
        side = info["wire_side"]
        faces = wire_side_faces(side, c)
        ok = faces[0] * want[0] + faces[1] * want[1] > _FACING_COS
        row: dict[str, Any] = {
            "designator": d,
            "part_number": c.get("part_number") or "",
            "wire_side": side,
            "source": info["source"],
            "orientation": int(c.get("orientation") or 0),
            "mirrored": bool(c.get("mirrored")),
            "picture_angle": picture_angle(c),
            "faces": _name(faces),
            "bundle_direction": _name(want),
            "ok": ok,
        }
        if not ok:
            fix = orientation_facing(side, c, want)
            row["fix_orientation"] = fix
            problems.append(
                f"{d}: wire side faces {row['faces']}, its bundle leaves towards "
                f"{row['bundle_direction']}; orientation {fix} faces it"
                + (" (connector mirrored)" if row["mirrored"] else "")
            )
        rows.append(row)
    return {"connectors": rows, "problems": problems, "unknown": unknown}
