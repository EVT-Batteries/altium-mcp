# /// script
# requires-python = ">=3.10"
# dependencies = ["build123d"]
# ///
"""Visible edges of a STEP model seen from one of Draftsman's view sides, as 2D
lines in mm (the frame set_component_projection stores: view x right, y up).

Run in its own environment (build123d is heavy and stays out of the server's):
    uv run --script step_projection.py <model.step> <side> <out.json>
writes [[x1, y1, x2, y2], ...]; curves are split into short straight lines.
The model is used as it lies in the footprint (the frame Draftsman's own
projection uses): view direction / up per side as below.
"""

from __future__ import annotations

import json
import math
import sys
from itertools import pairwise
from pathlib import Path

# Draftsman's view frame per side: (direction the viewer stands in, up)
SIDES = {
    "top": ((0, 0, 1), (0, 1, 0)),
    "bottom": ((0, 0, -1), (0, 1, 0)),
    "front": ((0, -1, 0), (0, 0, 1)),
    "back": ((0, 1, 0), (0, 0, 1)),
    "left": ((-1, 0, 0), (0, 0, 1)),
    "right": ((1, 0, 0), (0, 0, 1)),
}
SEGMENT_MM = 0.25  # chord length of curve segments


def project(step: Path, side: str) -> list[list[float]]:
    from build123d import import_step

    if side.lower() not in SIDES:
        raise ValueError(f"side must be one of {sorted(SIDES)}")
    direction, up = SIDES[side.lower()]
    shape = import_step(str(step))
    visible, _hidden = shape.project_to_viewport(
        tuple(1000 * c for c in direction), up, (0, 0, 0)
    )
    lines: list[list[float]] = []
    for edge in visible.edges() if hasattr(visible, "edges") else visible:
        if edge.geom_type in ("LINE", "Line") or getattr(edge.geom_type, "name", "") == "LINE":
            points = [edge @ 0, edge @ 1]
        else:
            n = max(2, math.ceil(edge.length / SEGMENT_MM))
            points = [edge @ (i / n) for i in range(n + 1)]
        for a, b in pairwise(points):
            if (a - b).length > 1e-6:
                lines.append([round(a.X, 4), round(a.Y, 4), round(b.X, 4), round(b.Y, 4)])
    return lines


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    lines = project(Path(argv[1]), argv[2])
    Path(argv[3]).write_text(json.dumps(lines), encoding="utf-8")
    print(len(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
