"""Compare the record types and field names of two saves of one Altium document.

    python record_fields_diff.py before.LdrDoc after.LdrDoc

For schematic-family compound files (.WirDoc, .LdrDoc, .SchDoc): the FileHeader
stream's header (HEADER, MinorVersion) and, per RECORD type, the count and the
field names added or gone. Save a renamed scratch copy once in a new Altium
build and compare it with the copy saved by the old build to see what the new
build writes (references/altium-upgrade.md); values are not compared (use
wirdoc_diff.py for content).
"""

import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "server"))

import harness_parser  # noqa: E402


def fields(path: str) -> tuple[dict[str, set[str]], dict[str, int], dict[str, str]]:
    by_type: dict[str, set[str]] = defaultdict(set)
    count: dict[str, int] = defaultdict(int)
    header: dict[str, str] = {}
    for rec in harness_parser.extract_ole_records(path):
        kind = rec.get("RECORD", "HEADER" if "HEADER" in rec else "?")
        if kind == "HEADER":
            header = {k: v for k, v in rec.items() if k in ("HEADER", "MinorVersion")}
        by_type[kind] |= set(rec)
        count[kind] += 1
    return by_type, count, header


def main(before: str, after: str) -> None:
    a, ca, ha = fields(before)
    b, cb, hb = fields(after)
    print("header before:", ha)
    print("header after: ", hb)
    for kind in sorted(set(a) | set(b), key=lambda s: (len(s), s)):
        added, gone = sorted(b.get(kind, set()) - a.get(kind, set())), sorted(a.get(kind, set()) - b.get(kind, set()))
        if added or gone or ca.get(kind) != cb.get(kind):
            print(f"RECORD {kind}: count {ca.get(kind, 0)} -> {cb.get(kind, 0)}; "
                  f"fields added {added}; fields gone {gone}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
