"""The keys an entry of each edit_harness_layout list may have. A key the tool does not
read would do nothing while the call reports success, so it is refused."""

from __future__ import annotations

from typing import Any

_NAMED = ("designator", "unique_id")
_PARAMETERS = ("parameters", "blank_parameters", "delete_parameters")
_CORNERS = ("x1", "y1", "x2", "y2")
_NOTE_STYLE = (
    "area_color", "text_color", "font", "show_border", "solid", "alignment", "word_wrap",
)

# list -> the keys build_layout_spec and sheet_spec read (a test compares both)
ENTRY_KEYS: dict[str, tuple[str, ...]] = {
    "connectors": (
        *_NAMED, "x", "y", "orientation", "mirrored", "view", "view_rotation",
        "connection_point", "texts",
    ),
    "connection_points": (
        *_NAMED, "new_designator", "x", "y", "style", "show_name", "orientation",
        "designator_pos", "objects", "release", "pins", "shields", *_PARAMETERS,
        "associated_parts", "texts",
    ),
    "bundles": (
        *_NAMED, "new_designator", "from", "to", "via", "points", "length_mm", "comment",
        "show_break_symbol", "line_width", "segment_view", "texts",
    ),
    "coverings": (
        *_NAMED, "new_designator", "bundles", "part_number", "source_library", "thickness",
        "start_offset_mm", "end_offset_mm", "covering_type", "closure_type", "fill_color",
        "border_color", "border", "transparent", "component_kind", "comment", *_PARAMETERS,
        "texts",
    ),
    "layout_labels": (
        *_NAMED, "new_designator", "text", "x", "y", "orientation", "alignment",
        "show_only_first_line", "part_number", "source_library", "component_kind", "comment",
        *_PARAMETERS, "texts",
    ),
    "wires": (*_NAMED, "length_mm"),
    "notes": (*_CORNERS, "text", "style_from", *_NOTE_STYLE),
    "note_updates": ("unique_id", *_CORNERS, "text", *_NOTE_STYLE),
    "move_objects": ("unique_id", "offset", "dx", "dy", "rect", "points"),
    "copy_region": ("region", "offset", "types", "exclude", "replace_text"),
    "merge_bundles": ("connection_point", "bundles"),
}


def unknown_keys(lists: dict[str, list[Any] | None]) -> list[str]:
    """An error for each entry with keys its list does not take; lists: {list name:
    its entries as the caller gave them}."""
    errors = []
    for kind, entries in lists.items():
        accepted = ENTRY_KEYS[kind]
        for n, entry in enumerate(entries or [], 1):
            if not isinstance(entry, dict):
                errors.append(f"{kind} entry {n}: must be an object with keys, not {entry!r}")
                continue
            bad = [k for k in entry if k not in accepted]
            if not bad:
                continue
            name = str(entry.get("designator") or entry.get("unique_id") or "").strip()
            where = f"{kind} entry {n}" + (f" ('{name}')" if name else "")
            hint = ""
            if "delete" in bad:
                hint = (
                    f"; {kind} are never deleted from a layout drawing"
                    if kind in ("connectors", "wires")
                    else "; to delete an object name it in the tool's own list, "
                    f'delete=["{name or "<designator or unique_id>"}"]'
                )
            errors.append(
                f"{where}: unknown key{'s' if len(bad) > 1 else ''} "
                f"{', '.join(map(repr, bad))}{hint}; accepted: {', '.join(accepted)}"
            )
    return errors
