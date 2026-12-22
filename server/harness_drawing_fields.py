"""Writing single members of a Draftsman item's saved XML.

Altium reads the file with a DataContractSerializer: the members of a class
come in a fixed order (those of the base classes first, then its own in
ordinal order), and one that stands elsewhere is skipped without an error. A
member an older file lacks is therefore put at its own place, never appended.
"""

from __future__ import annotations

import re

from harness_drawing import INT32_MAX, DrawingEditError, _child_span, _element_end, _escape

# members of a page item's base classes: they come before its own
BASE_MEMBERS = ("Id", "Anchor", "OriginatedFromTemplate", "ElementItems", "BoardSourceName")
_CHILD = re.compile(r"<(/?)([A-Za-z_][\w.:-]*)")
# what XML 1.0 cannot hold: the file would not load any more
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def clean_text(value: object, what: str) -> str:
    """A text to store, its line ends as XML reads them."""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    if _NOT_XML.search(text):
        raise DrawingEditError(f"{what} holds a control character")
    return text


def whole_number(value: object, key: str, low: int, high: int = INT32_MAX) -> int:
    text = str(value).strip()
    number = int(text) if re.fullmatch(r"-?[0-9]{1,20}", text) else low - 1
    if not low <= number <= high:
        raise DrawingEditError(f"{key} is a whole number, {low} to {high}: {value!r}")
    return number


def choice(value: object, key: str, names: tuple[str, ...]) -> str:
    name = str(value).strip().lower()
    if name not in names:
        raise DrawingEditError(f"{key} must be one of {', '.join(names)}: {value!r}")
    return name


def members(fragment: str) -> list[tuple[str, int, int]]:
    """(name, start, end) of the direct children of an element's XML."""
    out: list[tuple[str, int, int]] = []
    start = fragment.index(">") + 1
    if fragment[start - 2] == "/":
        return out
    while True:
        m = _CHILD.search(fragment, start)
        if not m or m.group(1):
            return out
        end = _element_end(fragment, m.start(), m.group(2))
        out.append((m.group(2), m.start(), end))
        start = end


def entries(fragment: str | None, tag: str) -> list[str]:
    """The XML of every direct child named tag."""
    if not fragment:
        return []
    return [fragment[start:end] for name, start, end in members(fragment) if name == tag]


def member(fragment: str, tag: str) -> str | None:
    """The XML of a direct child, None when the element has none."""
    span = _child_span(fragment, 0, len(fragment), tag)
    return None if span is None else fragment[span[0] : span[1]]


def put_member(fragment: str, tag: str, xml: str) -> str:
    """fragment with xml as its direct child tag: in place of the present
    one, else where the serializer reads it."""
    children = members(fragment)
    for name, start, end in children:
        if name == tag:
            return fragment[:start] + xml + fragment[end:]
    after = [start for name, start, _ in children if name not in BASE_MEMBERS and name > tag]
    if after:
        return fragment[: after[0]] + xml + fragment[after[0] :]
    if children:
        end = children[-1][2]
        return fragment[:end] + xml + fragment[end:]
    first = _CHILD.match(fragment)
    if first is None:
        raise DrawingEditError(f"no element to put {tag} in")
    opening = fragment[: fragment.index(">")].removesuffix("/")
    return f"{opening}>{xml}</{first.group(2)}>"


def set_member(fragment: str, tag: str, value: str | int | float | bool) -> str:
    if isinstance(value, bool):
        value = "true" if value else "false"
    return put_member(fragment, tag, f"<{tag}>{_escape(str(value))}</{tag}>")
