"""Compare this server's reading of a multi-board schematic with Altium's.

Altium's loader is asked through the bridge (multiboard_document, action
"loaded"); the reading of the file is multiboard.parse_mbsdoc. Altium keeps the
three kinds of blocks apart as the file does (logical.json: modules,
virtualModules, placeableComponents), so each is compared with its own.
"""

from collections import defaultdict
from typing import Any

# Block kind of parse_mbsdoc -> list in Altium's reply
ALTIUM_KINDS: dict[str, str] = {
    "module": "modules",
    "custom_part": "custom_parts",
    "custom_connection": "custom_connections",
}


def _by_designator(blocks: list[tuple[str, int]]) -> dict[str, list[int]]:
    found: dict[str, list[int]] = defaultdict(list)
    for designator, entries in blocks:
        found[designator].append(entries)
    return {d: sorted(counts) for d, counts in found.items()}


def altium_counts(reply: dict[str, Any]) -> dict[str, int]:
    """Blocks of each kind and connections in Altium's reply."""
    counts = {key: len(reply[key]) for key in ALTIUM_KINDS.values()}
    return counts | {"connections": reply["connections"]}


def differences(model: dict[str, Any], reply: dict[str, Any]) -> list[str]:
    """One line per difference between parse_mbsdoc's model and Altium's reply.
    Raises ValueError when the reply does not hold what is compared."""
    try:
        theirs = {
            kind: _by_designator(
                [(str(b["designator"]), int(b["entries"])) for b in reply[key]]
            )
            for kind, key in ALTIUM_KINDS.items()
        }
        connections = int(reply["connections"])
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"unexpected Altium reply: {reply!r:.200}") from e
    found: list[str] = []
    for kind in ALTIUM_KINDS:
        ours = _by_designator(
            [
                (b["designator"], len(b["entries"]))
                for b in model["blocks"]
                if b["kind"] == kind
            ]
        )
        for designator in sorted(ours.keys() | theirs[kind].keys()):
            a, b = ours.get(designator), theirs[kind].get(designator)
            where = f"{kind} {designator}"
            if b is None:
                found.append(f"{where}: in the file reading, not in Altium")
            elif a is None:
                found.append(f"{where}: in Altium, not in the file reading")
            elif len(a) != len(b):
                found.append(
                    f"{where}: {len(a)} blocks in the file reading, {len(b)} in Altium"
                )
            elif a != b:
                mine, altium = (", ".join(map(str, x)) for x in (a, b))
                found.append(
                    f"{where}: entries: {mine} in the file reading, {altium} in Altium"
                )
    if len(model["connections"]) != connections:
        found.append(
            f"connections: {len(model['connections'])} in the file reading, "
            f"{connections} in Altium"
        )
    return found
