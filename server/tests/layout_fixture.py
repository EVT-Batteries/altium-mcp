"""A small harness as a wiring diagram and as the layout drawing imported from it,
both written by hand (record numbers and field names as Altium's exporters use them):

J1.1 --W1-- J2.1    (twist TW1 and cable C1 hold W1 and W2)
J1.2 --W2-- SP1 --W3-- NC1
"""

from __future__ import annotations

import harness_sync
from harness_fixture import _Sheet
from harness_sync import layout_snapshot, wiring_snapshot

# Record numbers in a wiring diagram and in a layout drawing
WIRING = {"wire": 107, "splice": 108, "nc": 119, "shield": 117, "twist": 118, "cable": 123}
LAYOUT = {"wire": 115, "splice": 116, "nc": 120, "shield": 121, "twist": 122, "cable": 124}


class Doc(_Sheet):
    """One document: an object's UniqueID is its name in the wiring diagram and
    'L' + name in the layout, which stores the name as its origin."""

    def __init__(self, layout: bool = False) -> None:
        super().__init__()
        self.layout = layout

    def uid(self, name: str) -> str:
        return f"L{name}" if self.layout else name

    def obj(self, name: str, record: int, **fields: object) -> int:
        origin = {"WiringDiagramOriginUniqueId": name} if self.layout else {}
        return self.add(RECORD=record, UniqueID=self.uid(name), **origin, **fields)

    def ids(self, count: str, item: str, names: list[str]) -> dict[str, object]:
        return {count: len(names), **{f"{item}{i}": self.uid(n) for i, n in enumerate(names, 1)}}

    def own_text(self, owner: int, name: str, text: str) -> None:
        self.add(RECORD=41, OwnerIndex=owner, IndexInSheet=-1, Name=name, Text=text)

    def param(self, owner: int, name: str, text: str) -> None:
        self.add(RECORD=41, OwnerIndex=owner, Name=name, Text=text)

    def comp(self, name: str, des: str, part: str = "PART", **more: object) -> int:
        i = self.obj(name, 106, DesignItemId=part, SourceLibraryName="lib", LibReference=part, **more)
        self.add(RECORD=34, OwnerIndex=i, IndexInSheet=-1, Name="Designator", Text=des)
        return i

    def term(self, owner: int, name: str, des: str, wires: list[str], **more: object) -> int:
        return self.obj(
            name, 113, OwnerIndex=owner, Designator=des,
            **self.ids("ConnectedWiresUniqueIdsCount", "ConnectedWireUniqueId", wires), **more,
        )

    def owned_part(self, owner: int, container: int, name: str, part: str) -> None:
        box = self.add(RECORD=container, OwnerIndex=owner)
        for copy_no in (1, 2):  # the parameters below the second copy
            i = self.obj(name, 106, OwnerIndex=box, DesignItemId=part, SourceLibraryName="lib")
            if copy_no == 2:
                self.param(i, "Plating", "Tin")

    def conductor(self, name: str, ends: tuple[str, str], part: str = "WIRE", colour: int = 255,
                  groups: bool = True, comment: str = "SIG", designator: str = "") -> int:
        links: dict[str, object] = {}
        if groups:
            links = {
                **self.ids("ConnectedTwistsUniqueIdsCount", "ConnectedTwistUniqueId", ["TW1"]),
                **self.ids("ConnectedCablesUniqueIdsCount", "ConnectedCableUniqueId", ["C1"]),
            }
        own = {"Name": designator or name, "Comment": comment, "Description": "Copper"}
        i = self.obj(
            name, (LAYOUT if self.layout else WIRING)["wire"], DesignItemId=part,
            SourceLibraryName="lib", Color=colour,
            EndVertex1ConnectedObjectUniqueID=self.uid(ends[0]) if ends[0] else "",
            EndVertex2ConnectedObjectUniqueID=self.uid(ends[1]) if ends[1] else "",
            **links, **(own if self.layout else {}),
        )
        if not self.layout:
            self.own_text(i, "Designator", own["Name"])
            self.own_text(i, "Comment", own["Comment"])
            self.own_text(i, "Description", own["Description"])
        self.param(i, "Gauge", "22")
        return i

    def group(self, kind: str, name: str, wires: list[str], **more: object) -> int:
        named = {"Text" if not self.layout else "Designator": name}
        return self.obj(
            name, (LAYOUT if self.layout else WIRING)[kind], **named, **more,
            **self.ids("ConnectedWiresUniqueIdsCount", "ConnectedWireUniqueId", wires),
        )

    def snapshot(self) -> harness_sync.Snapshot:
        records = [{}, *self.records]
        return layout_snapshot(records) if self.layout else wiring_snapshot([records])

    def find(self, name: str) -> dict[str, str]:
        return next(r for r in self.records if r.get("UniqueID") == self.uid(name))

    def child(self, name: str, text_name: str) -> dict[str, str]:
        owner = str(self.records.index(self.find(name)))
        return next(
            r for r in self.records if r.get("OwnerIndex") == owner and r.get("Name") == text_name
        )

    def remove(self, *names: str) -> None:
        """Objects and all they own; the indexes of the others are kept."""
        gone = {self.records.index(self.find(n)) for n in names}
        for i, r in enumerate(self.records):
            if int(r.get("OwnerIndex", -1)) in gone:
                gone.add(i)
        for i in gone:
            self.records[i] = {"RECORD": "0"}


def harness(layout: bool = False) -> Doc:
    d = Doc(layout)
    j1 = d.comp("J1", "J1")
    d.param(j1, "Series", "A")
    p1 = d.term(j1, "J1a", "1", ["W1"])
    d.param(p1, "Crimp", "TERM")
    d.owned_part(p1, 131, "CAV1", "TERM")
    d.term(j1, "J1b", "2", ["W2"])
    d.owned_part(j1, 125, "BOOT1", "BOOT")
    j2 = d.comp("J2", "J2")
    d.term(j2, "J2a", "1", ["W1"])
    d.conductor("W1", ("J1a", "J2a"))
    d.conductor("W2", ("J1b", "SP1"))
    d.conductor("W3", ("SP1", "NC1"), groups=False)
    d.group("splice", "SP1", ["W2", "W3"])
    d.group("nc", "NC1", ["W3"])
    d.group("twist", "TW1", ["W1", "W2"])
    cable = d.group("cable", "C1", ["W1", "W2"], DesignItemId="CABLE")
    d.param(cable, "Jacket", "PVC")
    return d
