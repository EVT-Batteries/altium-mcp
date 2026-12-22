"""Reader and reviewer for Altium multi-board schematics (.MbsDoc).

A multi-board schematic is a ZIP of JSON files (Altium 26.7):
  logical.json   the connectivity: modules (child PCB / harness projects),
                 virtualModules (Custom Parts), connections. Harness and cable
                 connections have components, entries and pin maps; direct,
                 wire and wire group connections only one entriesConnection
                 between two block entries
  Pages/*.json   the drawing (rectangles, connection points, lines)
Object references are integer ids unique in the document. Altium omits
default values: an entry without entryType is male (1 = female), a missing
flag is false.

Custom Parts link library components (one entry per linked component). Each
component pin carries its symbol pin name as ExternalNetName. A harness
connection's entries mate with module entries (entriesConnections), or with an
entry of another harness through an inline connector pair
(interConnectedEntriesConnections, with pin-to-pin pairs). Altium only creates
such a pair by placing an entry on a harness line, which splits it in two;
two existing harnesses cannot be joined. A harness connection names its
harness project in "source" once linked.

The review matches each harness connection to a harness project of the
multi-board project (the project parameter HarnessDesignator, else connector
part numbers against the library's Mating Part) and each of its entries to a
connector of that project. It traces nets pin by pin from device pin to device
pin: through the matched harness wiring and the inline connectors, through the
pin pairs of direct, wire, wire group and cable connections, and across a PCB
module (pins of one board on the same net). A PCB module links no library part:
an entry's part there is the comment of the component that owns its pins.
"""

from __future__ import annotations

import configparser
import json
import re
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from csv_dblib import DbLib, find_dblib, load_dblib
from harness_connections import connector_parts, distinct_names
from harness_parser import parse_harness_sheets

CONNECTION_KINDS = {
    "__logicalHarnessConnection": "harness",
    "__logicalCableConnection": "cable",
    "__logicalDirectConnection": "direct",
    "__logicalWireConnection": "wire",
    "__logicalWireGroupConnection": "wire_group",
}
# Kinds with no entries of their own: they mate two block entries directly
SIMPLE_KINDS = ("direct", "wire", "wire_group")
BLOCK_KEYS = (
    ("module", "modules"),
    ("custom_part", "virtualModules"),
    # Altium's "Custom Connection": a placed component, same shape as a module
    ("custom_connection", "placeableComponents"),
)
# Entry parameter holding the termination type; Altium does not fill the
# entry's terminationType field, which stays as a fallback
TERMINATION_PARAMETER = "SystemDesign_ComponentTerminationType"
TERMINATIONS = ("Connector", "CrimpFerrule", "WireTermination")
# Device pin names that should carry no harness wire
UNUSED_PIN_NAMES = re.compile(r"^(NC|N/?C|RSVD|RESERVED|UNUSED)\d*$", re.IGNORECASE)


def read_mbsdoc_parts(path: Path | str) -> dict[str, Any]:
    """The JSON members of a .MbsDoc, keyed by their name with '/' separators."""
    parts: dict[str, Any] = {}
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            if info.filename.lower().endswith(".json"):
                text = archive.read(info).decode("utf-8-sig")
                parts[info.filename.replace("\\", "/")] = json.loads(text)
    return parts


def _read_project(path: Path) -> configparser.ConfigParser:
    config = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        config.read(path, encoding="utf-8-sig")
    except UnicodeDecodeError:
        config.read(path, encoding="latin-1")
    return config


def _harness_designator(project: Path) -> str | None:
    """The project parameter HarnessDesignator: the system schematic's harness
    connection this harness project was made for (Altium's Import Changes)."""
    try:
        config = _read_project(project)
    except (OSError, configparser.Error):
        return None
    for section in config.sections():
        if (
            section.lower().startswith("parameter")
            and config.get(section, "Name", fallback="").casefold()
            == "harnessdesignator"
        ):
            return config.get(section, "Value", fallback="").strip() or None
    return None


def parse_prjmbd(path: Path | str) -> dict[str, Any]:
    """Documents and child projects of a multi-board project (.PrjMbd)."""
    path = Path(path)
    config = _read_project(path)
    documents: list[str] = []
    for section in config.sections():
        if section.lower().startswith("document"):
            doc = config.get(section, "DocumentPath", fallback="")
            if doc:
                documents.append(doc.replace("\\", "/"))
    # A nested multi-board project is listed, not followed
    kinds = {".prjhar": "harness", ".prjpcb": "pcb", ".prjmbd": "multiboard"}
    children = [
        {
            "path": str((path.parent / d).resolve()),
            "name": Path(d).stem,
            "kind": kinds[Path(d).suffix.lower()],
        }
        for d in documents
        if Path(d).suffix.lower() in kinds
    ]
    for child in children:
        if child["kind"] == "harness":
            designator = _harness_designator(Path(child["path"]))
            if designator:
                child["harness_designator"] = designator
    return {
        "path": str(path.resolve()),
        "documents": documents,
        "child_projects": children,
    }


def find_workspace_prjmbd(start: Path | str | None = None) -> Path | None:
    """The first .PrjMbd in start (default: the working folder), a folder below it
    or a parent."""
    start = Path(start or Path.cwd()).resolve()
    for folder in [start, *start.parents][:4]:
        found = sorted(folder.glob("*.PrjMbd")) + sorted(folder.glob("*/*.PrjMbd"))
        if found:
            return found[0]
    return None


def find_prjmbd(mbsdoc: Path | str) -> Path | None:
    """The .PrjMbd next to (or above) a .MbsDoc that lists it."""
    mbsdoc = Path(mbsdoc).resolve()
    for folder in [mbsdoc.parent, *mbsdoc.parent.parents][:3]:
        for prj in sorted(folder.glob("*.PrjMbd")):
            for doc in parse_prjmbd(prj)["documents"]:
                if (prj.parent / doc).resolve() == mbsdoc:
                    return prj
    return None


def _params(obj: dict[str, Any]) -> dict[str, str]:
    return {p["name"]: p.get("value", "") for p in obj.get("parameters", [])}


def _source(src: dict[str, Any] | None) -> dict[str, str] | None:
    if not src or not src.get("sourceProject"):
        return None
    return {
        k: src[k]
        for k in ("sourceProject", "projectName", "boardFileName", "revisionName")
        if src.get(k)
    }


def _component(comp: dict[str, Any]) -> dict[str, Any]:
    params = _params(comp)
    return {
        "id": comp["id"],
        "designator": comp.get("designator", ""),
        "comment": comp.get("comment", ""),
        "part_number": params.get("DesignItemId", ""),
        "library": params.get("SourceLibraryName", ""),
        "table": params.get("DatabaseTableName", ""),
        "pins": [
            {
                "id": p["id"],
                "number": p.get("number") or p.get("pinId", ""),
                "name": p.get("name", ""),
                "net": _params(p).get("ExternalNetName") or None,
            }
            for p in comp.get("pins", [])
        ],
    }


def _entry_name(entry: dict[str, Any]) -> str:
    return entry.get("definedDesignator") or entry.get("calculatedDesignator", "")


def _parameters(obj: dict[str, Any]) -> dict[str, Any]:
    """{"parameters": {...}} of a stored object, or nothing to add."""
    params = _params(obj)
    params.pop(TERMINATION_PARAMETER, None)
    return {"parameters": params} if params else {}


def _gender(entry: dict[str, Any]) -> str:
    return "female" if entry.get("entryType") == 1 else "male"


def _termination(entry: dict[str, Any]) -> str:
    value = _params(entry).get(TERMINATION_PARAMETER)
    if value:
        return value
    index = entry.get("terminationType") or 0
    return TERMINATIONS[index] if index in range(len(TERMINATIONS)) else str(index)


def _comment_part(comp: dict[str, Any], params: dict[str, str]) -> str | None:
    """A component's comment as its part number; "=Name" is that parameter."""
    comment = comp["comment"].strip()
    if comment.startswith("="):
        comment = params.get(comment[1:].strip(), "").strip()
    return comment or None


def parse_mbsdoc(path: Path | str) -> dict[str, Any]:
    """Blocks (modules, Custom Parts), connections and their links, by label.

    Entries are labelled "<block>.<entry>" (MOD_1.J2) and "<connection>.<entry>"
    (H_1.Entry_3). Pins keep their document ids so links can be followed.
    """
    parts = read_mbsdoc_parts(path)
    logical = parts.get("logical.json", {})
    labels: dict[int, str] = {}
    # pin id -> where it sits, to follow the stored pin pairs
    pins_by_id: dict[int, dict[str, Any]] = {}
    blocks: list[dict[str, Any]] = []
    for kind, key in BLOCK_KEYS:
        for b in logical.get(key, []):
            comps = {c["id"]: _component(c) for c in b.get("components", [])}
            comp_params = {c["id"]: _params(c) for c in b.get("components", [])}
            pin_entry = {
                m["key"]: m["value"] for m in b.get("entryPinMap", {}).get("map", [])
            }
            designator = b.get("designator", "")
            entries = []
            for e in b.get("entries", []):
                comp = comps.get(e.get("linkedComponent"))
                owners = [
                    c
                    for c in comps.values()
                    if any(pin_entry.get(p["id"]) == e["id"] for p in c["pins"])
                ]
                pins = [
                    p
                    for c in owners
                    for p in c["pins"]
                    if pin_entry.get(p["id"]) == e["id"]
                ]
                entry = {
                    "id": e["id"],
                    "designator": _entry_name(e),
                    "label": f"{designator}.{_entry_name(e)}",
                    "part_number": comp["part_number"] if comp else None,
                    "library": comp["library"] if comp else None,
                    "connection_id": e.get("logicalConnection"),
                    "system": bool(e.get("isSystem")),
                    "gender": _gender(e),
                    "pins": pins,
                    **_parameters(e),
                }
                # A PCB module links no library part
                if not comp and kind == "module" and len(owners) == 1:
                    part = _comment_part(owners[0], comp_params[owners[0]["id"]])
                    if part:
                        entry["part_number"] = part
                        entry["part_source"] = "comment"
                if len(owners) > 1:
                    entry["merged"] = True
                    entry["components"] = [
                        {k: c[k] for k in ("designator", "part_number", "comment")}
                        for c in owners
                    ]
                # Pin numbers repeat in a merged entry: name those by component too
                numbers = [p["number"] for p in pins]
                nets_of: dict[str, list[str | None]] = defaultdict(list)
                for c in owners:
                    for p in c["pins"]:
                        if pin_entry.get(p["id"]) != e["id"]:
                            continue
                        number = p["number"]
                        key = (
                            f"{c['designator']}-{number}"
                            if len(owners) > 1 and numbers.count(number) > 1
                            else number
                        )
                        seen = nets_of[key]
                        if p["net"] not in seen:
                            seen.append(p["net"])
                        if seen.index(p["net"]):
                            key = f"{key}#{seen.index(p['net']) + 1}"
                        pins_by_id[p["id"]] = {
                            "entry": entry["label"],
                            "key": key,
                            "name": p["name"],
                            "net": p["net"],
                            "kind": kind,
                        }
                labels[e["id"]] = entry["label"]
                entries.append(entry)
            labels[b["id"]] = designator
            names = {e["id"]: e["designator"] for e in entries}
            blocks.append(
                {
                    "id": b["id"],
                    "kind": kind,
                    "designator": designator,
                    "title": b.get("title", ""),
                    "source": _source(b.get("source")),
                    "entries": entries,
                    # A component's symbol may give it several entries
                    "components": [
                        {
                            k: c[k]
                            for k in ("designator", "comment", "part_number", "library", "table")
                        }
                        | {
                            "entries": sorted(
                                {names[i] for p in c["pins"] if (i := pin_entry.get(p["id"])) in names}
                                | {
                                    names[e["id"]]
                                    for e in b.get("entries", [])
                                    if e.get("linkedComponent") == c["id"]
                                }
                            )
                        }
                        for c in comps.values()
                    ],
                    **_parameters(b),
                }
            )

    connections: list[dict[str, Any]] = []
    pin_owner: dict[int, tuple[str, dict[str, Any]]] = {}
    for c in logical.get("connections", []):
        designator = c.get("designator", "")
        comps = [_component(x) for x in c.get("components", [])]
        pin_entry = {
            m["key"]: m["value"] for m in c.get("entryPinMap", {}).get("map", [])
        }
        entries = []
        for e in c.get("entries", []):
            own = [
                comp
                for comp in comps
                if any(pin_entry.get(p["id"]) == e["id"] for p in comp["pins"])
            ]
            entry = {
                "id": e["id"],
                "designator": _entry_name(e),
                "label": f"{designator}.{_entry_name(e)}",
                "gender": _gender(e),
                "termination": _termination(e),
                "inline": bool(e.get("isInterConnection")),
                "system": bool(e.get("isSystem")),
                # Components whose pins the entry carries: the inline connector,
                # or the harness connector assigned to a harness end
                "inline_part_numbers": [comp["part_number"] for comp in own],
                "component_designators": [comp["designator"] for comp in own],
                "mates": [],
                **_parameters(e),
            }
            labels[e["id"]] = entry["label"]
            entries.append(entry)
        kind = CONNECTION_KINDS.get(c.get("$type", ""), c.get("$type", ""))
        labels[c["id"]] = designator
        for comp in comps:
            for p in comp["pins"]:
                label = labels.get(pin_entry.get(p["id"]))
                pins_by_id[p["id"]] = {
                    "entry": label,
                    "key": p["number"],
                    "name": p["name"],
                    "net": p["net"],
                    "kind": kind,
                    "connection": designator,
                }
                pin_owner[p["id"]] = (
                    designator,
                    {**p, "part_number": comp["part_number"]},
                )
        connections.append(
            {
                "id": c["id"],
                "kind": kind,
                "designator": designator,
                "source": _source(c.get("source")),
                "inline_components": [
                    {"part_number": x["part_number"], "pins": len(x["pins"])}
                    for x in comps
                ],
                "entries": entries,
                "_mates": c.get("entriesConnections", []),
                "_inter": c.get("interConnectedEntriesConnections", []),
                "_simple": c.get("entriesConnection"),
                "_internal": c.get("connectionEntriesConnections", []),
                "branches": len(c.get("connectionEntriesConnections", [])),
                **_parameters(c),
            }
        )

    entry_index = {e["id"]: e for c in connections for e in c["entries"]}
    block_entry_index = {e["id"]: e for b in blocks for e in b["entries"]}
    inline_links: list[dict[str, Any]] = []
    # Pin pairs that carry a net outside the harness projects
    pin_links: list[tuple[int, int]] = []

    def pairs_of(links: list[dict[str, Any]]) -> list[tuple[int, int]]:
        # Either pin may be missing, or -1000 (Altium's "no pin")
        found = []
        for link in links:
            for pc in link.get("physicalConnections", []):
                pair = pc.get("pinPair") or {}
                ids = (pair.get("pin1"), pair.get("pin2"))
                if all(i in pins_by_id for i in ids):
                    found.append(ids)
        return found

    for c in connections:
        simple = c.pop("_simple")
        internal = c.pop("_internal")
        if c["kind"] in SIMPLE_KINDS:
            ids = [simple["entry1"], simple["entry2"]] if simple else []
            c["ends"] = [labels.get(i, f"#{i}") for i in ids]
            pairs = pairs_of([simple] if simple else [])
            c["traced"] = bool(pairs)
            pin_links += pairs
            for own, other in zip(ids, reversed(c["ends"]), strict=True):
                if own in block_entry_index:
                    block_entry_index[own]["mated_to"] = other
        elif c["kind"] == "cable":
            # A cable has no project: its pin pairs are all there is
            outer, inner = pairs_of(c["_mates"]), pairs_of(internal)
            c["traced"] = bool(outer and inner)
            pin_links += outer + inner
        for link in c.pop("_mates"):
            for own, other in (
                (link["entry2"], link["entry1"]),
                (link["entry1"], link["entry2"]),
            ):
                if own in entry_index and entry_index[own]["label"].startswith(
                    c["designator"] + "."
                ):
                    entry_index[own]["mates"].append(labels.get(other, f"#{other}"))
                    if other in block_entry_index:
                        block_entry_index[other]["mated_to"] = entry_index[own]["label"]
                    break
        for link in c.pop("_inter"):
            a, b = link["entry1"], link["entry2"]
            for own, other in ((a, b), (b, a)):
                label = labels.get(other, f"#{other}")
                if own in entry_index and label not in entry_index[own]["mates"]:
                    entry_index[own]["mates"].append(label)
            pairs = []
            for pc in link.get("physicalConnections", []):
                pair = pc.get("pinPair", {})
                p1, p2 = (
                    pin_owner.get(pair.get("pin1")),
                    pin_owner.get(pair.get("pin2")),
                )
                if p1 and p2:
                    pairs.append(
                        {
                            "a": f"{p1[0]}:{p1[1]['part_number']}.{p1[1]['number']}",
                            "b": f"{p2[0]}:{p2[1]['part_number']}.{p2[1]['number']}",
                            "_a": p1,
                            "_b": p2,
                        }
                    )
            inline_links.append(
                {
                    "entries": [labels.get(a, f"#{a}"), labels.get(b, f"#{b}")],
                    "pin_pairs": pairs,
                }
            )

    def name_of(i: int) -> str:
        pin = pins_by_id.get(i)
        if pin:
            return f"{pin['entry'] or pin.get('connection')}.{pin['key']}"
        return labels.get(i, f"#{i}")

    conflicts = []
    for stored in logical.get("conflicts", []):
        pin = pins_by_id.get(stored.get("object"))
        conflict = {
            "where": f"{pin['entry']}.{pin['key']}" if pin else f"#{stored.get('object')}",
            # A false flag is left out of the file
            "resolved": bool(stored.get("isResolved")),
            "old_net": stored.get("oldValue"),
            "net": pin["net"] if pin else None,
        }
        related = [name_of(i) for i in stored.get("relatedObjects", [])]
        if related:
            conflict["related"] = related
        conflicts.append(conflict)

    pages = [k for k in parts if k.lower().startswith("pages/")]
    return {
        "file_path": str(Path(path).resolve()),
        "page_count": len(pages),
        "parameters": _params(logical),
        "blocks": blocks,
        "connections": connections,
        "inline_links": inline_links,
        "conflicts": conflicts,
        "_pins": pins_by_id,
        "_links": pin_links,
    }


def drawing_geometry(path: Path | str) -> dict[str, Any]:
    """Drawn shape of every connection: its entry points, junctions and line
    segments, in the document's coordinates (y up, grid in grid_size).

    Segments run between connect positions (an entry point connects one grid
    step along its direction), so they are horizontal or vertical; a new
    branch may land on any of them or on a junction.
    """
    parts = read_mbsdoc_parts(path)
    grid = float(parts.get("options.json", {}).get("gridSize", 9.6))
    logical = parts.get("logical.json", {})
    names = {c["id"]: c.get("designator", "") for c in logical.get("connections", [])}
    entry_names = {
        e["id"]: f"{c.get('designator', '')}.{_entry_name(e)}"
        for c in logical.get("connections", [])
        for e in c.get("entries", [])
    }
    out: dict[str, Any] = {"grid_size": grid, "connections": {}}
    for page_name, page in sorted(parts.items()):
        if not page_name.lower().startswith("pages/"):
            continue
        items = {i["id"]: i for i in page.get("items", [])}
        groups = {
            i["id"]: names.get(i.get("logicalConnectionId"), f"#{i['id']}")
            for i in items.values()
            if i["$type"] == "__drawingConnectionGroup"
        }

        def connect(p: dict[str, Any]) -> list[float]:
            x, y = (
                p.get("position", {}).get("x", 0.0),
                p.get("position", {}).get("y", 0.0),
            )
            d = p.get("direction", {})
            if p.get("connectionItemType") == 1 or not d:
                return [round(x, 4), round(y, 4)]
            return [
                round(x + d.get("x", 0.0) * grid, 4),
                round(y + d.get("y", 0.0) * grid, 4),
            ]

        def group_of(
            item: dict[str, Any], items: dict = items, groups: dict = groups
        ) -> int | None:
            while item and item.get("parentId") not in groups:
                item = items.get(item.get("parentId"))
            return item.get("parentId") if item else None

        for item in items.values():
            gid = group_of(item)
            if gid is None:
                continue
            geo = out["connections"].setdefault(
                groups[gid],
                {"page": page_name, "entries": [], "junctions": [], "segments": []},
            )
            if item["$type"] == "__drawingConnectionPoint" and not item.get(
                "connectionItemType"
            ):
                pos = [
                    round(item.get("position", {}).get(k, 0.0), 4) for k in ("x", "y")
                ]
                if "logicalObjectId" in item:
                    geo["entries"].append(
                        {
                            "entry": entry_names.get(item["logicalObjectId"], ""),
                            "position": pos,
                            "connects_at": connect(item),
                            "direction": [
                                item["direction"].get("x", 0.0),
                                item["direction"].get("y", 0.0),
                            ],
                            "mated": "matedConnectionPointId" in item,
                        }
                    )
                elif "pinId" not in item:
                    geo["junctions"].append(pos)
            elif (
                item["$type"] == "__drawingConnection"
                and item.get("connectionItemType") == 1
            ):
                a, b = items.get(item["endItemId1"]), items.get(item["endItemId2"])
                if a and b:
                    geo["segments"].append([connect(a), connect(b)])
    return out


def _issues(model: dict[str, Any], db: DbLib | None) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []

    def add(severity: str, kind: str, where: str, detail: str) -> None:
        issues.append(
            {"severity": severity, "type": kind, "where": where, "detail": detail}
        )

    titles: dict[str, list[str]] = defaultdict(list)
    for b in model["blocks"]:
        if b["title"]:
            titles[b["title"]].append(b["designator"])
        if b["kind"] == "custom_part" and not b["entries"]:
            add(
                "warning",
                "custom_part_without_entries",
                b["designator"],
                "no linked component",
            )
        for e in b["entries"]:
            if b["kind"] == "custom_part" and not e["part_number"]:
                add(
                    "warning",
                    "entry_without_component",
                    e["label"],
                    "entry links no library component",
                )
            elif (
                e["part_number"]
                and e.get("part_source") != "comment"
                and db
                and not db.find(e["part_number"])
            ):
                add(
                    "warning",
                    "component_not_in_library",
                    e["label"],
                    f"{e['part_number']} is not in {db.name}",
                )
            if not (e.get("mated_to") or e["system"]) and e["connection_id"] is None:
                add("warning", "unconnected_entry", e["label"], "no connection")
    for conflict in model["conflicts"]:
        if not conflict["resolved"]:
            add(
                "warning",
                "net_conflict",
                conflict["where"],
                f"unresolved net name conflict stored by Altium: was "
                f"'{conflict['old_net']}', now '{conflict['net']}'",
            )
    for title, designators in titles.items():
        if len(designators) > 1:
            add(
                "info",
                "duplicate_title",
                ", ".join(designators),
                f"same title '{title}'",
            )
    for c in model["connections"]:
        if c["kind"] == "harness" and not c["source"]:
            add(
                "info",
                "harness_not_linked",
                c["designator"],
                "no harness project linked (normal: Altium stores this link only with "
                "its beta harness source option; harness_review matches by part numbers)",
            )
        for e in c["entries"]:
            if not (e["mates"] or e["system"]):
                add(
                    "error",
                    "dangling_entry",
                    e["label"],
                    "mates no module entry and no other harness; to join two harnesses, "
                    "make them one harness and place an entry on its line (Altium splits it "
                    "with an inline connector pair)",
                )
    for link in model["inline_links"]:
        if not link["pin_pairs"]:
            add(
                "warning",
                "inline_without_pins",
                " / ".join(link["entries"]),
                "inline connector maps no pins",
            )
    return issues


def _mating(db: DbLib | None, part_number: str | None) -> tuple[set[str], str | None]:
    """Mating part numbers of a library part, and its manufacturer part number."""
    if not db or not part_number:
        return set(), None
    found = db.find(part_number)
    if not found:
        return set(), None
    row = found[1]
    mates = {m.strip() for m in row.get("Mating Part", "").split(",") if m.strip()}
    return mates, row.get("Manufacturer Part Number 1") or part_number


def _harness_connectors(project: Path) -> list[dict[str, Any]]:
    """The connectors of a harness project; the parts of a multi-part one, each an
    object of its own in Altium, together."""
    out = []
    sheets = [(doc.name, data) for doc, data in parse_harness_sheets(project)]
    for sheet, parts in connector_parts(sheets):
        first = parts[0]
        # A pin is in a net only when a wire lands on it: no-connect pins keep
        # their callout text as net name
        pins: dict[str, str | None] = {}
        # What the wiring really joins, whatever the net is called
        connections: dict[str, list[str]] = {}
        for p in (p for c in parts for p in c["pins"]):
            net = p.get("net") if p.get("connected_wire") else None
            pins[p["designator"]] = pins.get(p["designator"]) or net
            if p.get("connection"):
                connections.setdefault(p["designator"], []).append(p["connection"])
        part_number = next(
            (n for c in parts if (n := c.get("parameters", {}).get("PartNumber"))), None
        )
        out.append(
            {
                "designator": first["designator"],
                "part_number": part_number or first.get("comment", ""),
                "sheet": sheet,
                "unique_id": first["unique_id"],
                "pins": pins,
                "connections": connections,
            }
        )
    return out


def _repeated_designators(harness: list[dict[str, Any]]) -> list[str]:
    """Designators that several connectors of a harness have (an annotation error)."""
    counts = Counter(k["designator"] for k in harness)
    return sorted(d for d, n in counts.items() if n > 1)


def _fits(db: DbLib | None, device_pn: str, harness_pn: str) -> bool:
    """Whether a harness connector mates a device connector (either row's Mating Part)."""
    mates, mpn = _mating(db, device_pn)
    if harness_pn in mates or harness_pn == device_pn:
        return True
    h_mates, _ = _mating(db, harness_pn)
    return bool(mpn and mpn in h_mates) or device_pn in h_mates


def review_multiboard(
    path: Path | str,
    harness_map: dict[str, str] | None = None,
    entry_map: dict[str, dict[str, str]] | None = None,
    dblib_path: Path | str | None = None,
    include_pins: bool = True,
) -> dict[str, Any]:
    """Parse a .MbsDoc (or the .MbsDoc of a .PrjMbd) and review it.

    harness_map: {"H_1": "<harness project name or path>"} overrides the match by
    part numbers; entry_map: {"H_3": {"Entry_5": "P5"}} assigns entries to
    harness connectors where several identical connectors make it ambiguous.
    """
    path = Path(path)
    prj = None
    if path.suffix.lower() == ".prjmbd":
        prj = path
        docs = [
            d for d in parse_prjmbd(path)["documents"] if d.lower().endswith(".mbsdoc")
        ]
        if not docs:
            raise FileNotFoundError(f"{path.name} lists no .MbsDoc")
        path = (prj.parent / docs[0]).resolve()
    else:
        prj = find_prjmbd(path)
    model = parse_mbsdoc(path)
    db = None
    dbp = Path(dblib_path) if dblib_path else find_dblib(path.parent)
    if dbp:
        try:
            db = load_dblib(dbp)
        except (OSError, ValueError, configparser.Error):
            db = None
    project = parse_prjmbd(prj) if prj else {"path": None, "child_projects": []}
    model["project"] = project["path"]
    model["child_projects"] = project["child_projects"]
    model["library"] = str(dbp) if db else None
    issues = _issues(model, db)

    harness_projects = {
        c["name"]: Path(c["path"])
        for c in project["child_projects"]
        if c["kind"] == "harness"
    }
    designators = {
        c["name"]: c["harness_designator"].casefold()
        for c in project["child_projects"]
        if c.get("harness_designator")
    }
    connectors_cache: dict[str, list[dict[str, Any]]] = {}

    def connectors_of(name: str) -> list[dict[str, Any]]:
        if name not in connectors_cache:
            p = harness_projects.get(name)
            connectors_cache[name] = _harness_connectors(p) if p and p.exists() else []
        return connectors_cache[name]

    block_entries = {e["label"]: e for b in model["blocks"] for e in b["entries"]}
    harness_review: list[dict[str, Any]] = []
    # (connection, entry label) -> (project name, harness connector designator)
    assigned: dict[str, tuple[str, str]] = {}
    for c in model["connections"]:
        if c["kind"] != "harness":
            continue
        # Which part numbers each entry needs on the harness side
        needs: dict[str, tuple[str, str]] = {}
        for e in c["entries"]:
            if e["inline"] and e["inline_part_numbers"]:
                needs[e["designator"]] = ("inline", e["inline_part_numbers"][0])
            else:
                dev = next(
                    (block_entries[m] for m in e["mates"] if m in block_entries), None
                )
                if dev and dev["part_number"]:
                    needs[e["designator"]] = ("device", dev["part_number"])

        def fits(kind: str, pn: str, connector: dict[str, Any]) -> bool:
            return (
                connector["part_number"] == pn
                if kind == "inline"
                else _fits(db, pn, connector["part_number"])
            )

        def score(name: str) -> int:
            return sum(
                any(fits(kind, pn, k) for k in connectors_of(name))
                for kind, pn in needs.values()
            )

        wanted = (harness_map or {}).get(c["designator"])
        claimants = [
            n for n, d in designators.items() if d == c["designator"].casefold()
        ]
        matched_by = None
        if wanted:
            match = next(
                (
                    n
                    for n, p in harness_projects.items()
                    if wanted in (n, str(p)) or Path(wanted).stem == n
                ),
                None,
            )
            scores = {match: -1} if match else {}
            matched_by = "harness_map" if match else None
            if not match:
                issues.append(
                    _issue(
                        "error",
                        "harness_map_unknown",
                        c["designator"],
                        f"{wanted} is no harness project of the multi-board project",
                    )
                )
        elif len(claimants) == 1:
            match, matched_by = claimants[0], "harness_designator"
            scores = {name: score(name) for name in harness_projects}
            better = sorted(n for n, v in scores.items() if v > scores[match])
            if better:
                issues.append(
                    _issue(
                        "warning",
                        "harness_designator_mismatch",
                        c["designator"],
                        f"{match} names it in HarnessDesignator and is used, but the "
                        f"connector part numbers fit {', '.join(better)} better",
                    )
                )
        else:
            if claimants:
                issues.append(
                    _issue(
                        "warning",
                        "harness_designator_clash",
                        c["designator"],
                        f"{', '.join(sorted(claimants))} all name it in "
                        "HarnessDesignator; matched by part numbers among them",
                    )
                )
            scores = {name: score(name) for name in claimants or harness_projects}
            best = max(scores.values(), default=0)
            scores = {n: v for n, v in scores.items() if v == best and best > 0}
            match = next(iter(scores)) if len(scores) == 1 else None
            matched_by = "part_numbers" if match else None
        review: dict[str, Any] = {
            "connection": c["designator"],
            "linked_project": c["source"]["sourceProject"] if c["source"] else None,
            "matched_project": match,
            "matched_by": matched_by,
            "candidates": sorted(scores) if not match else [],
            "entries": [],
        }
        if not match:
            harness_review.append(review)
            continue
        harness = connectors_of(match)
        repeats = _repeated_designators(harness)
        for repeated in repeats:
            found = sum(k["designator"] == repeated for k in harness)
            issues.append(
                _issue(
                    "error",
                    "duplicate_harness_connector",
                    f"{c['designator']}.{repeated}",
                    f"{found} different connectors of {match} are called {repeated}: "
                    "annotate them; none is traced to a device",
                )
            )
        # No entry is matched to one of these. One that they fit, or that names
        # them, may be theirs: nothing else is guessed for it either
        doubtful = [k for k in harness if k["designator"] in repeats]
        harness = [k for k in harness if k["designator"] not in repeats]
        part_of = {k["designator"]: k["part_number"] for k in harness}
        forced = dict((entry_map or {}).get(c["designator"], {}))
        in_doubt = {e: [d] for e, d in forced.items() if d in repeats}
        forced = {e: d for e, d in forced.items() if e not in in_doubt}
        # An entry carrying a component designated after a harness connector
        # (assign_entry_parts) is assigned to that connector
        for e in c["entries"]:
            named = [
                d
                for d in e["component_designators"]
                if d in part_of and not d.endswith("?")
            ]
            if e["designator"] in forced or e["designator"] in in_doubt:
                continue
            need = needs.get(e["designator"])
            if named:
                forced[e["designator"]] = named[0]
            elif found := [d for d in e["component_designators"] if d in repeats] or [
                k["designator"] for k in doubtful if need and fits(*need, k)
            ]:
                in_doubt[e["designator"]] = found
        taken = set(forced.values())
        pending = []
        for e in c["entries"]:
            need = needs.get(e["designator"])
            row = {
                "entry": e["label"],
                "mates": e["mates"],
                "needs": need[1] if need else None,
            }
            if e["designator"] in forced:
                row["connector"] = forced[e["designator"]]
            elif e["designator"] in in_doubt:
                names = ", ".join(sorted(set(in_doubt[e["designator"]])))
                issues.append(
                    _issue(
                        "warning",
                        "ambiguous_harness_connector",
                        e["label"],
                        f"not matched: {names} may belong here, but several connectors "
                        f"of {match} are called so; annotate them first",
                    )
                )
                row["in_doubt"] = names
            elif need:
                row["candidates"] = [
                    k["designator"] for k in harness if fits(need[0], need[1], k)
                ]
                pending.append(row)
            review["entries"].append(row)
        # Assign unique candidates, repeating as assignments free others
        progress = True
        while progress:
            progress = False
            for row in pending:
                if "connector" in row:
                    continue
                free = [d for d in row["candidates"] if d not in taken]
                if len(free) == 1:
                    row["connector"] = free[0]
                    taken.add(free[0])
                    progress = True
        entry_by_label = {e["label"]: e for e in c["entries"]}
        termination = {e["label"]: e["termination"] for e in c["entries"]}
        for row in review["entries"]:
            if "connector" in row:
                row.pop("candidates", None)
                row["connector_part"] = part_of.get(row["connector"], "")
                assigned[row["entry"]] = (match, row["connector"])
                carried = entry_by_label[row["entry"]]["inline_part_numbers"]
                if not carried and row["needs"]:
                    issues.append(
                        {
                            "severity": "info",
                            "type": "harness_entry_without_part",
                            "where": row["entry"],
                            "detail": f"no component; the harness has "
                            f"{row['connector']} ({row['connector_part']}) here "
                            "(edit_multiboard_schematic assign_harness_parts)",
                        }
                    )
                elif carried and row["connector_part"] not in carried:
                    issues.append(
                        {
                            "severity": "error",
                            "type": "entry_part_mismatch",
                            "where": row["entry"],
                            "detail": f"entry carries {', '.join(carried)}, harness "
                            f"connector {row['connector']} is {row['connector_part']}",
                        }
                    )
            elif row.get("candidates"):
                issues.append(
                    {
                        "severity": "warning",
                        "type": "ambiguous_harness_connector",
                        "where": row["entry"],
                        "detail": f"{len(row['candidates'])} connectors of {match} fit "
                        f"({', '.join(row['candidates'])}); pass entry_map",
                    }
                )
            elif row["needs"] and "in_doubt" not in row:
                detail = f"no connector of {match} mates {row['needs']}"
                severity = "error"
                # A lug or ferrule end has no connector to find
                if termination[row["entry"]] != "Connector":
                    severity = "info"
                    detail += f" (termination type {termination[row['entry']]})"
                issues.append(
                    _issue(severity, "no_harness_connector", row["entry"], detail)
                )
        harness_review.append(review)
    model["harness_review"] = harness_review

    if include_pins:
        matched = {
            r["connection"]: r["matched_project"]
            for r in harness_review
            if r["matched_project"]
        }
        model["pin_review"], model["system_nets"], pin_issues = _trace(
            model, assigned, matched, connectors_of
        )
        issues.extend(pin_issues)
    del model["_pins"], model["_links"]
    for c in model["connections"]:
        c.pop("id", None)
    for link in model["inline_links"]:
        for pair in link["pin_pairs"]:
            pair.pop("_a", None)
            pair.pop("_b", None)
    if not include_pins:
        for b in model["blocks"]:
            for e in b["entries"]:
                e["pin_count"] = len(e.pop("pins"))
    model["issues"] = issues
    model["summary"] = {
        "blocks": len(model["blocks"]),
        "connections": len(model["connections"]),
        "errors": sum(i["severity"] == "error" for i in issues),
        "warnings": sum(i["severity"] == "warning" for i in issues),
        "infos": sum(i["severity"] == "info" for i in issues),
    }
    return model


def _trace(
    model: dict[str, Any],
    assigned: dict[str, tuple[str, str]],
    matched: dict[str, str],
    connectors_of: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, str]]]:
    """Per-pin table of each device entry, and nets traced device to device.

    Nodes: ("d", device entry, pin), ("h", connection, harness connector, pin),
    ("net", connection, harness net), ("wiring", connection, wires that are joined)
    and ("c", pin id) for a cable's own pins. Each harness connection is one instance
    of its project, so two harnesses built from the same project stay apart. Net names
    join pins only inside one harness or one PCB module; wires without a name are
    labelled each its own.
    """
    parent: dict[Any, Any] = {}

    def find(x: Any) -> Any:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: Any, b: Any) -> None:
        parent[find(a)] = find(b)

    issues: list[dict[str, str]] = []
    pin_review: list[dict[str, Any]] = []
    device_name: dict[Any, str] = {}
    # Device pins a connection leads away from
    external: set[Any] = set()
    pins = model["_pins"]
    # Harness connectors whose board entry could not be traced pin by pin
    skipped: set[tuple[str, str]] = set()
    block_entries = {e["label"]: e for b in model["blocks"] for e in b["entries"]}

    for c in model["connections"]:
        project = matched.get(c["designator"])
        if not project:
            continue
        connectors = connectors_of(project)
        repeated = _repeated_designators(connectors)
        harness = {k["designator"]: k for k in connectors if k["designator"] not in repeated}
        own_names = distinct_names(
            (k["designator"], k.get("unique_id") or k["part_number"], k["sheet"])
            for k in connectors
        )
        for k, own_name in zip(connectors, own_names):
            name = own_name if k["designator"] in repeated else k["designator"]
            for pin, net in k["pins"].items():
                if net:
                    union(
                        ("h", c["designator"], name, pin),
                        ("net", c["designator"], net),
                    )
            for pin, connections in k.get("connections", {}).items():
                for joined in connections:
                    union(
                        ("h", c["designator"], name, pin),
                        ("wiring", c["designator"], joined),
                    )
        for e in c["entries"]:
            k = harness.get(assigned.get(e["label"], ("", ""))[1])
            dev = next(
                (block_entries[m] for m in e["mates"] if m in block_entries), None
            )
            if not k or not dev:
                continue
            conn = k["designator"]
            if dev.get("merged") and len({p["number"] for p in dev["pins"]}) < len(
                dev["pins"]
            ):
                issues.append(
                    _issue(
                        "info",
                        "merged_entry_not_traced",
                        dev["label"],
                        f"pin numbers repeat in this merged entry; {project} "
                        f"{conn} is not traced pin by pin",
                    )
                )
                skipped.add((c["designator"], conn))
                continue
            rows = []
            dev_pins = {p["number"]: p for p in dev["pins"]}
            keys: dict[str, dict[str, str]] = defaultdict(dict)
            for p in dev["pins"]:
                keys[p["number"]][pins[p["id"]]["key"]] = p["name"]
            for number in sorted(set(dev_pins) | set(k["pins"]), key=_pin_sort):
                dp = dev_pins.get(number)
                net = k["pins"].get(number)
                where = f"{dev['label']}.{number}"
                for key, name in keys.get(number, {}).items():
                    device_name[("d", dev["label"], key)] = name
                rows.append(
                    {
                        "pin": number,
                        "device": dp["name"] if dp else None,
                        "harness": f"{conn}.{number}" if number in k["pins"] else None,
                        "net": net,
                    }
                )
                if dp is None:
                    issues.append(
                        _issue(
                            "error",
                            "pin_missing_on_device",
                            where,
                            f"{project} {conn}.{number} has no device pin",
                        )
                    )
                elif number not in k["pins"]:
                    issues.append(
                        _issue(
                            "error",
                            "pin_missing_on_harness",
                            where,
                            f"{project} {conn} has no pin {number}",
                        )
                    )
                else:
                    for key in keys[number]:
                        union(
                            ("d", dev["label"], key),
                            ("h", c["designator"], conn, number),
                        )
                        external.add(("d", dev["label"], key))
                    if net and UNUSED_PIN_NAMES.match(dp["name"] or ""):
                        issues.append(
                            _issue(
                                "warning",
                                "wired_to_unused_pin",
                                where,
                                f"device pin '{dp['name']}' carries harness net {net}",
                            )
                        )
            pin_review.append(
                {
                    "entry": dev["label"],
                    "part_number": dev["part_number"],
                    "harness": f"{c['designator']}:{project}.{conn}",
                    "pins": rows,
                }
            )

    def node(pid: int, leaves_board: bool = True) -> Any:
        """Node of a stored pin that is not a harness connection's."""
        pin = pins[pid]
        if "connection" in pin:
            return ("c", pid)
        found = ("d", pin["entry"], pin["key"])
        device_name[found] = pin["name"]
        if leaves_board:
            external.add(found)
        return found

    # Inline connector pairs join two harness instances pin by pin
    inline_entry = {
        c["designator"]: e["label"]
        for c in model["connections"]
        for e in c["entries"]
        if e["inline"]
    }
    for link in model["inline_links"]:
        for pair in link["pin_pairs"]:
            nodes = []
            for conn_desig, pin in (pair["_a"], pair["_b"]):
                if pins[pin["id"]]["kind"] != "harness":
                    nodes.append(node(pin["id"]))
                    continue
                label = next(
                    (
                        lbl
                        for lbl in link["entries"]
                        if lbl.startswith(conn_desig + ".")
                    ),
                    inline_entry.get(conn_desig),
                )
                if label in assigned:
                    nodes.append(("h", conn_desig, assigned[label][1], pin["number"]))
            if len(nodes) == 2:
                union(*nodes)

    # Direct, wire, wire group and cable connections: the stored pin pairs
    for a, b in model["_links"]:
        union(node(a), node(b))

    mapped = {(lbl.split(".")[0], conn) for lbl, (_, conn) in assigned.items()}
    mapped -= skipped
    # Harness connectors at a System Entry end: their nets leave this schematic
    system_ends = {
        (c["designator"], assigned[e["label"]][1]): e["label"]
        for c in model["connections"]
        for e in c["entries"]
        if e["system"] and e["label"] in assigned
    }
    # Board entries whose connection this trace cannot follow
    by_id = {c["id"]: c for c in model["connections"]}
    not_followed: dict[str, str] = {}
    for label, e in block_entries.items():
        c = by_id.get(e["connection_id"])
        if c and not (
            e.get("mated_to") in assigned if c["kind"] == "harness" else c.get("traced")
        ):
            not_followed[label] = c["designator"]
    untraced = {c["designator"] for c in model["connections"] if not c.get("traced")}

    def judge() -> list[dict[str, Any]]:
        """What each group of joined nodes that holds a device pin amounts to."""
        groups: dict[Any, list[Any]] = defaultdict(list)
        for x in set(parent) | set(device_name):
            groups[find(x)].append(x)
        found = []
        for members in groups.values():
            devices = sorted(
                f"{n[1]}.{n[2]} ({device_name[n]})" for n in members if n[0] == "d"
            )
            if not devices:
                continue
            # Harness pins on connectors no entry is mapped to: the net goes on there
            open_ends = sorted(
                f"{n[1]}:{n[2]}.{n[3]}"
                for n in members
                if n[0] == "h" and (n[1], n[2]) not in mapped
            )
            leaves = {
                system_ends[(n[1], n[2])]
                for n in members
                if n[0] == "h" and (n[1], n[2]) in system_ends
            } | {
                n[1]
                for n in members
                if n[0] == "d"
                and block_entries[n[1]]["system"]
                and not block_entries[n[1]].get("mated_to")
            }
            lost = {
                not_followed[n[1]]
                for n in members
                if n[0] == "d" and n[1] in not_followed
            } | {
                pins[n[1]]["connection"]
                for n in members
                if n[0] == "c" and pins[n[1]]["connection"] in untraced
            }
            found.append(
                {
                    "devices": devices,
                    "nets": sorted(f"{n[1]}:{n[2]}" for n in members if n[0] == "net"),
                    "reached": sorted(
                        f"{n[1]}.{n[2]} ({device_name[n]})"
                        for n in members
                        if n in external
                    ),
                    # Pads sharing a number (keys "SH", "SH#2") are one place to mate
                    "reached_places": len(
                        {
                            (n[1], re.sub(r"#\d+$", "", n[2]))
                            for n in members
                            if n in external
                        }
                    ),
                    "open_ends": open_ends,
                    "leaves": sorted(leaves),
                    "lost": sorted(lost),
                }
            )
        return found

    # Judged before the board joins, which would hide a wire that ends nowhere
    unwired: list[str] = []
    for g in judge():
        unwired.extend(d for d in g["devices"] if d not in g["reached"])
        if not g["nets"] and len(g["reached"]) < 2:
            unwired.extend(g["reached"])
        elif (
            g["reached_places"] == 1
            and g["nets"]
            and not (g["open_ends"] or g["leaves"] or g["lost"])
        ):
            issues.append(
                _issue(
                    "warning",
                    "single_device_net",
                    g["reached"][0],
                    f"{', '.join(g['nets'])} reaches no other device pin",
                )
            )

    # Inside one PCB module a net name is one net, whatever connector it is on. A
    # module whose child is a multi-board project holds several boards: not those.
    for block in model["blocks"]:
        source = (block["source"] or {}).get("sourceProject", "")
        if block["kind"] != "module" or source.lower().endswith(".prjmbd"):
            continue
        by_net: dict[str, list[int]] = defaultdict(list)
        for e in block["entries"]:
            for p in e["pins"]:
                if p["net"]:
                    by_net[p["net"]].append(p["id"])
        for same in by_net.values():
            for other in same[1:]:
                union(node(same[0], False), node(other, False))

    system_nets = []
    for g in judge():
        if not g["nets"] and len(g["reached"]) < 2:
            continue
        net = {"harness_nets": g["nets"], "devices": g["devices"]}
        for key, value in (
            ("unmapped_harness_pins", g["open_ends"]),
            ("system_entries", g["leaves"]),
            ("not_followed", g["lost"]),
        ):
            if value:
                net[key] = value
        system_nets.append(net)
    system_nets.sort(key=lambda s: (s["harness_nets"][:1], s["devices"]))
    for entry in pin_review:
        entry["unwired_pins"] = [
            d.split(" ")[0].rsplit(".", 1)[1]
            for d in sorted(set(unwired))
            if d.startswith(entry["entry"] + ".")
        ]
    return pin_review, system_nets, issues


def _issue(severity: str, kind: str, where: str, detail: str) -> dict[str, str]:
    return {"severity": severity, "type": kind, "where": where, "detail": detail}


def _pin_sort(number: str) -> tuple[int, str]:
    return (int(number), "") if number.isdigit() else (10**6, number)
