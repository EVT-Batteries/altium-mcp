"""harness_sync: a layout drawing compared with its wiring diagrams by the rules of
Altium's import (documents: layout_fixture)."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness_sync
import harness_tools
from harness_fixture import write_prjhar, write_wirdoc
from harness_sync import compare_snapshots
from layout_fixture import Doc, harness


def changes(wiring: Doc, layout: Doc | None = None) -> list[tuple]:
    rows = compare_snapshots((layout or harness(layout=True)).snapshot(), wiring.snapshot())
    return [(r["kind"], r["designator"], r["change"], *r.get("differences", [])) for r in rows]


class TestCompare(unittest.TestCase):
    def test_a_layout_just_imported_reports_nothing(self):
        layout, wiring = harness(layout=True).snapshot(), harness().snapshot()
        self.assertEqual(compare_snapshots(layout, wiring), [])
        # and not because nothing was read
        self.assertEqual(
            {k: len(v) for k, v in layout.items()},
            {"connectors": 2, "wires": 3, "splices": 1, "no_connects": 1, "shields": 0,
             "twists": 1, "cables": 1},
        )

    def test_changes_altium_imports(self):
        def set_field(name, **fields):
            return lambda d: d.find(name).update({k: str(v) for k, v in fields.items()})

        def set_text(name, text_name, text):
            return lambda d: d.child(name, text_name).update(Text=text)

        def crimp(d):
            for r in d.records:
                if r.get("UniqueID") == "CAV1":
                    r["DesignItemId"] = "TERM-B"

        def crimp_parameter(d):
            next(r for r in d.records if r.get("Name") == "Plating")["Text"] = "Gold"

        def boot(d):
            for r in d.records:
                if r.get("UniqueID") == "BOOT1":
                    r["DesignItemId"] = "BOOT-B"

        cases = {
            "connector renamed": (
                set_text("J1", "Designator", "J9"),
                ("connectors", "J9", "updated", "designator: J1 -> J9"),
            ),
            "connector part": (
                set_field("J2", DesignItemId="OTHER"),
                ("connectors", "J2", "updated", "part: PART -> OTHER"),
            ),
            "connector parameter": (
                set_text("J1", "Series", "B"),
                ("connectors", "J1", "updated", "parameter Series: A -> B"),
            ),
            "cavity part": (
                crimp, ("connectors", "J1", "updated", "pin 1 crimp part: TERM -> TERM-B"),
            ),
            "cavity part's parameter": (
                crimp_parameter,
                ("connectors", "J1", "updated", "pin 1 crimp part parameter Plating: Tin -> Gold"),
            ),
            "associated part": (
                boot, ("connectors", "J1", "updated", "associated part: BOOT -> BOOT-B"),
            ),
            "wire part": (
                set_field("W1", DesignItemId="WIRE-B"),
                ("wires", "W1", "updated", "part: WIRE -> WIRE-B"),
            ),
            "wire signal": (
                set_text("W1", "Comment", "PWR"),
                ("wires", "W1", "updated", "comment: SIG -> PWR"),
            ),
            "wire colour": (
                set_field("W1", Color=0), ("wires", "W1", "updated", "colour: 255 -> 0"),
            ),
            "wire end": (
                set_field("W3", EndVertex2ConnectedObjectUniqueID="J1b"),
                ("wires", "W3", "updated", "ends: SP1 - NC1 -> SP1 - J1.2"),
            ),
            "wire parameter": (
                set_text("W3", "Gauge", "20"),
                ("wires", "W3", "updated", "parameter Gauge: 22 -> 20"),
            ),
            "splice kind": (
                set_field("SP1", Style=1), ("splices", "SP1", "updated", "style: 0 -> 1"),
            ),
            "no-connect name": (
                set_field("NC1", Text="NC7"),
                ("no_connects", "NC7", "updated", "designator: NC1 -> NC7"),
            ),
            "cable part": (
                set_field("C1", DesignItemId="CABLE-B"),
                ("cables", "C1", "updated", "part: CABLE -> CABLE-B"),
            ),
            "twist wires": (
                set_field("TW1", ConnectedWiresUniqueIdsCount=1),
                ("twists", "TW1", "updated", "wires: W1, W2 -> W1"),
            ),
        }
        for what, (change, row) in cases.items():
            with self.subTest(what):
                wiring = harness()
                change(wiring)
                self.assertEqual(changes(wiring), [row])

    def test_changes_altium_ignores(self):
        def fields(name, **values):
            return lambda d: d.find(name).update({k: str(v) for k, v in values.items()})

        def add_param(owner, name, text):
            return lambda d: d.param(d.records.index(d.find(owner)), name, text)

        cases = {
            "connector description": fields("J1", ComponentDescription="New"),
            "connector comment": add_param("J1", "Comment", "New"),
            "pin name": fields("J1a", Name="VCC"),
            "wire's second colour": fields("W1", SecondaryColor=255),
            "position": fields("J1", **{"Location.X": 900}),
            "library name's case": fields("W1", SourceLibraryName="LIB"),
            "splice parameter": add_param("SP1", "Note", "New"),
            "Altium's own pin parameter": add_param("J1b", "PinUniqueId", "X"),
            "wire connected at one end only": lambda d: (
                d.conductor("W8", ("J1b", ""), groups=False),
                d.find("J1b").update(ConnectedWiresUniqueIdsCount="2", ConnectedWireUniqueId2="W8"),
            ),
            "sheet text": lambda d: d.add(RECORD=4, Text="note"),
        }
        for what, change in cases.items():
            with self.subTest(what):
                wiring = harness()
                change(wiring)
                self.assertEqual(changes(wiring), [])

    def test_associated_part_designators_ignore_case(self):
        def named(layout: bool, text: str) -> Doc:
            d = harness(layout)
            i = next(i for i, r in enumerate(d.records) if r.get("UniqueID") == d.uid("BOOT1"))
            d.add(RECORD=34, OwnerIndex=i, IndexInSheet=-1, Name="Designator", Text=text)
            return d
        self.assertEqual(changes(named(False, "a1"), named(True, "A1")), [])
        self.assertEqual(
            changes(named(False, "a2"), named(True, "A1")),
            [("connectors", "J1", "updated", "associated part designator: A1 -> a2")],
        )

    def test_value_not_set_equals_an_empty_one(self):
        wiring, layout = harness(), harness(layout=True)
        wiring.child("J1", "Series")["Text"] = "*"
        layout.child("J1", "Series")["Text"] = ""
        self.assertEqual(changes(wiring, layout), [])

    def test_wire_added_is_named_once(self):
        wiring = harness()
        wiring.conductor("W4", ("J2a", "J1b"), groups=False)
        for pin in ("J2a", "J1b"):
            wiring.find(pin).update(ConnectedWiresUniqueIdsCount="2", ConnectedWireUniqueId2="W4")
        # its connectors' pins changed with it: not repeated
        self.assertEqual(changes(wiring), [("wires", "W4", "added")])

    def test_objects_removed(self):
        wiring = harness()
        wiring.remove("J2", "W1")
        self.assertEqual(
            changes(wiring), [("connectors", "J2", "removed"), ("wires", "W1", "removed")]
        )

    def test_layout_object_without_origin_reads_as_removed(self):
        layout = harness(layout=True)
        del layout.find("SP1")["WiringDiagramOriginUniqueId"]
        self.assertEqual(
            [r[:3] for r in changes(harness(), layout) if r[0] == "splices"],
            [("splices", "SP1", "removed"), ("splices", "SP1", "added")],
        )

    def test_shield_with_connection(self):
        def shielded(layout: bool) -> Doc:
            d = harness(layout)
            count, item = "ConnectedPinWiresUniqueIdsCount", "ConnectedPinWireUniqueId"
            d.group("shield", "SH1", ["W1"], Style=1, Comment="Foil", **d.ids(count, item, ["W3"]))
            return d
        self.assertEqual(changes(shielded(False), shielded(True)), [])
        wiring = shielded(False)
        wiring.find("SH1").update(ConnectedPinWireUniqueId1="W2", Comment="Braid")
        self.assertEqual(
            changes(wiring, shielded(True)),
            [("shields", "SH1", "updated", "comment: Foil -> Braid", "drain wires: W3 -> W2")],
        )


class TestJoinedObjects(unittest.TestCase):
    """Wires over wire breaks and connectors in several parts are one object."""

    def broken(self, second_name: str = "W5", second_comment: str = "SIG 2") -> Doc:
        d = Doc()
        j = d.comp("J1", "J1")
        d.term(j, "J1a", "1", ["Wa"])
        d.term(j, "J1b", "2", ["Wb"])
        d.conductor("Wa", ("J1a", "BR1"), groups=False, designator="W5", comment="SIG 10")
        d.conductor("Wb", ("BR2", "J1b"), groups=False, designator=second_name,
                    comment=second_comment)
        for name, wire in (("BR1", "Wa"), ("BR2", "Wb")):
            d.add(RECORD=130, UniqueID=name, ConnectedObjectUniqueId=wire)
        return d

    def joined_layout(self, comment: str = "SIG 2") -> Doc:
        d = Doc(layout=True)
        j = d.comp("J1", "J1")
        d.term(j, "J1a", "1", ["Wb#Wa"])
        d.term(j, "J1b", "2", ["Wb#Wa"])
        d.conductor("Wb#Wa", ("J1b", "J1a"), groups=False, designator="W5", comment=comment)
        return d

    def test_wire_over_breaks_is_one_wire(self):
        # the lower text in natural order counts (2 < 10), the ends have no order
        self.assertEqual(changes(self.broken(), self.joined_layout()), [])
        self.assertEqual(
            changes(self.broken(), self.joined_layout("SIG 10")),
            [("wires", "W5", "updated", "comment: SIG 10 -> SIG 2")],
        )

    def test_part_renamed_splits_the_wire(self):
        self.assertEqual(
            [r[:3] for r in changes(self.broken("W6"), self.joined_layout()) if r[0] == "wires"],
            [("wires", "W5", "removed"), ("wires", "W5", "added"), ("wires", "W6", "added")],
        )

    def two_parts(self) -> Doc:
        d = Doc()
        for n in (1, 2):
            c = d.comp(f"X{n}", "FH1", PartCount=3, CurrentPartId=n)
            # each placed part stores the pins of all of them
            d.term(c, f"X{n}p1", "1", ["W1"] if n == 1 else [], OwnerPartId=1)
            d.term(c, f"X{n}p2", "2", ["W1"] if n == 2 else [], OwnerPartId=2)
            d.term(c, f"X{n}p0", "3", [], OwnerPartId=0)
        d.conductor("W1", ("X1p1", "X2p2"), groups=False)
        return d

    def test_connector_in_two_parts_is_one_connector(self):
        layout = Doc(layout=True)
        c = layout.comp("X1#X2", "FH1", PartCount=3)
        layout.term(c, "X1p1", "1", ["W1"])
        layout.term(c, "X2p2", "2", ["W1"])
        layout.term(c, "X1p0", "3", [])
        layout.conductor("W1", ("X1p1", "X2p2"), groups=False)
        self.assertEqual(changes(self.two_parts(), layout), [])

    def test_pins_of_a_part_not_placed_are_there(self):
        wiring = self.two_parts()
        wiring.remove("X2")
        (connector,) = wiring.snapshot()["connectors"].values()
        self.assertEqual(sorted(p.designator for p in connector.pins.values()), ["1", "2", "3"])

    def test_hidden_pins_and_other_display_modes_are_left_out(self):
        wiring = harness()
        j = wiring.records.index(wiring.find("J1"))
        wiring.term(j, "J1h", "9", [], PinConglomerate=4)
        self.assertEqual(changes(wiring), [])
        wiring.find("J1")["ShowHiddenPins"] = "T"
        self.assertEqual(changes(wiring), [("connectors", "J1", "updated", "pin 9: added")])
        wiring.find("J1").update(DisplayModeCount="2")
        wiring.find("J1h")["OwnerPartDisplayMode"] = "1"
        self.assertEqual(changes(wiring), [])


class TestRenewedPins(unittest.TestCase):
    """A physical view rendered in the drawing replaces the connector's pins."""

    def rendered(self) -> Doc:
        layout = harness(layout=True)
        del layout.find("J1a")["WiringDiagramOriginUniqueId"]
        layout.child("J1a", "Crimp").update(RECORD="0")
        return layout

    def test_lost_ids_and_parameters_are_no_content(self):
        self.assertEqual(
            changes(harness(), self.rendered()), [("connectors", "J1", "pins_renewed")]
        )
        summary = harness_sync.summarize(
            compare_snapshots(self.rendered().snapshot(), harness().snapshot())
        )
        self.assertEqual(summary, {"connectors_with_renewed_pins": ["J1"]})

    def summary(self, wiring: Doc, layout: Doc) -> dict:
        return harness_sync.summarize(compare_snapshots(layout.snapshot(), wiring.snapshot()))

    @staticmethod
    def pin(d: Doc, name: str) -> int:
        return d.records.index(d.find(name))

    def test_a_real_difference_beside_them_counts(self):
        wiring = harness()
        for r in wiring.records:  # both copies of the crimp, and the text naming it
            if r.get("UniqueID") == "CAV1":
                r["DesignItemId"] = "TERM-B"
        wiring.child("J1a", "Crimp")["Text"] = "TERM-B"
        self.assertEqual(
            changes(wiring, self.rendered()),
            [("connectors", "J1", "updated", "pin 1 crimp part: TERM -> TERM-B")],
        )
        # updated, and still named as a connector whose pins were renewed
        summary = self.summary(wiring, self.rendered())
        self.assertEqual(summary["counts"], {"connectors": {"updated": 1}})
        self.assertEqual(summary["connectors_with_renewed_pins"], ["J1"])

    def test_first_parameter_of_a_connectors_pins_counts(self):
        wiring = harness()
        wiring.param(self.pin(wiring, "J2a"), "StripLength", "1968504")
        self.assertEqual(
            changes(wiring), [("connectors", "J2", "updated", "pin 1 parameter StripLength: added")]
        )
        self.assertNotIn("connectors_with_renewed_pins", self.summary(wiring, harness(layout=True)))

    def test_parameter_added_to_a_renewed_pin_counts(self):
        wiring = harness()
        wiring.param(self.pin(wiring, "J1a"), "StripLength", "1968504")
        self.assertEqual(
            changes(wiring, self.rendered()),
            [("connectors", "J1", "updated", "pin 1 parameter StripLength: added")],
        )

    def test_crimp_text_that_does_not_name_the_crimp_counts(self):
        wiring = harness()
        wiring.child("J1a", "Crimp")["Text"] = "TERM-B"  # the cavity still holds TERM
        self.assertEqual(
            changes(wiring, self.rendered()),
            [("connectors", "J1", "updated", "pin 1 parameter Crimp: added")],
        )

    def test_only_the_part_of_the_named_type_is_repeated(self):
        wiring = harness()
        wiring.param(self.pin(wiring, "J1a"), "Seal", "TERM")  # a crimp's id, no seal there
        self.assertEqual(
            changes(wiring, self.rendered()),
            [("connectors", "J1", "updated", "pin 1 parameter Seal: added")],
        )

    def test_parameter_moved_from_one_pin_to_another_counts_twice(self):
        wiring = harness()
        wiring.child("J1a", "Crimp").update(RECORD="0")
        wiring.param(self.pin(wiring, "J1b"), "Crimp", "TERM")
        self.assertEqual(
            changes(wiring),
            [("connectors", "J1", "updated", "pin 1 parameter Crimp: removed",
              "pin 2 parameter Crimp: added")],
        )

    def test_parameters_are_compared_beside_another_difference(self):
        wiring = harness()
        wiring.child("J2", "Designator")["Text"] = "J9"
        wiring.param(self.pin(wiring, "J2a"), "StripLength", "1968504")
        self.assertEqual(
            changes(wiring),
            [("connectors", "J9", "updated", "designator: J2 -> J9",
              "pin 1 parameter StripLength: added")],
        )


class TestFiles(unittest.TestCase):
    """out_of_date and the tools on files."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.folder = Path(self.tmp.name)
        self.sheet = self.folder / "Main.WirDoc"
        self.drawing = self.folder / "Main.LdrDoc"
        write_wirdoc(self.sheet, harness().records)
        write_wirdoc(self.drawing, harness(layout=True).records)
        self.project = write_prjhar(
            self.folder / "Main.PrjHar", ["Main.WirDoc", "Main.LdrDoc"], {}
        )

    def tearDown(self):
        self.tmp.cleanup()

    def change_sheet(self):
        wiring = harness()
        wiring.find("W1")["DesignItemId"] = "WIRE-B"
        wiring.find("C1")["DesignItemId"] = "CABLE-B"
        wiring.remove("J2")
        write_wirdoc(self.sheet, wiring.records)

    def read(self, **args) -> dict:
        return json.loads(asyncio.run(harness_tools.get_harness_data(None, str(self.drawing), **args)))

    def test_up_to_date(self):
        self.assertEqual(
            harness_sync.out_of_date(self.drawing), {"up_to_date": True, "project": "Main.PrjHar"}
        )

    def test_get_harness_data_reports_the_differences_whatever_fields_asks_for(self):
        self.assertNotIn("out_of_date", self.read(fields=["bundles"]))
        self.change_sheet()
        found = self.read(fields=["bundles"])["out_of_date"]
        self.assertFalse(found["up_to_date"])
        self.assertEqual(
            found["counts"],
            {"connectors": {"removed": 1}, "wires": {"updated": 1}, "cables": {"updated": 1}},
        )
        self.assertIn(
            {"kind": "cables", "designator": "C1", "change": "updated",
             "differences": ["part: CABLE -> CABLE-B"]},
            found["first"],
        )

    def test_renewed_pins_are_kept_whatever_fields_asks_for(self):
        layout = harness(layout=True)
        layout.child("J1a", "Crimp").update(RECORD="0")
        write_wirdoc(self.drawing, layout.records)
        self.assertEqual(
            self.read(fields=["bundles"])["out_of_date"],
            {"up_to_date": True, "project": "Main.PrjHar", "connectors_with_renewed_pins": ["J1"]},
        )

    def test_what_cannot_be_told_is_not_called_up_to_date(self):
        self.sheet.unlink()
        found = harness_sync.out_of_date(self.drawing)
        self.assertIsNone(found["up_to_date"])
        self.assertIn("Main.WirDoc", found["reason"])
        self.sheet.write_bytes(b"not a compound document")
        self.assertIsNone(harness_sync.out_of_date(self.drawing)["up_to_date"])
        self.project.unlink()
        self.assertIn("PrjHar", harness_sync.out_of_date(self.drawing)["reason"])

    def test_what_no_import_settles_does_not_count(self):
        def shielded(layout, **fields):
            d = harness(layout)
            drain = d.ids("ConnectedPinWiresUniqueIdsCount", "ConnectedPinWireUniqueId", ["W3"])
            d.group("shield", "SH1", ["W1"], Comment="Foil", **(drain if layout else {}), **fields)
            return d

        drawn = shielded(True, Style=1)
        drawn.group("splice", "SP7", [])
        del drawn.find("SP7")["WiringDiagramOriginUniqueId"]
        write_wirdoc(self.sheet, shielded(False).records)
        write_wirdoc(self.drawing, drawn.records)
        found = harness_sync.out_of_date(self.drawing)
        self.assertTrue(found["up_to_date"])
        self.assertNotIn("counts", found)
        self.assertEqual(
            [(r["kind"], r["designator"], r["change"]) for r in found["not_imported"]],
            [("splices", "SP7", "removed"), ("shields", "SH1", "updated")],
        )
        self.assertTrue(all(r["reason"] for r in found["not_imported"]))
        self.assertIn("not_imported", self.read(fields=["bundles"])["out_of_date"])
        # Altium takes the plain shield once anything else of it differs
        braid = shielded(False)
        braid.find("SH1")["Comment"] = "Braid"
        write_wirdoc(self.sheet, braid.records)
        found = harness_sync.out_of_date(self.drawing)
        self.assertEqual(found["counts"], {"shields": {"updated": 1}})
        self.assertEqual([r["designator"] for r in found["not_imported"]], ["SP7"])

    def test_a_removed_object_beside_an_orphan_of_its_name_counts(self):
        drawn = harness(layout=True)
        for uid in ("SP7", "SP8"):
            drawn.group("splice", uid, [])
            drawn.find(uid)["Designator"] = "SP7"
        del drawn.find("SP8")["WiringDiagramOriginUniqueId"]
        write_wirdoc(self.drawing, drawn.records)
        found = harness_sync.out_of_date(self.drawing)
        self.assertEqual(found["counts"], {"splices": {"removed": 1}})
        self.assertEqual(len(found["not_imported"]), 1)

    def test_differences_as_texts(self):
        self.change_sheet()
        self.assertEqual(
            harness_sync.difference_texts(harness_sync.out_of_date(self.drawing)),
            ["connector J2 not removed", "wire W1 part: WIRE -> WIRE-B",
             "cable C1 part: CABLE -> CABLE-B"],
        )

    def test_long_lists_are_cut(self):
        rows = [{"kind": "wires", "designator": f"W{i}", "change": "updated",
                 "differences": [str(n) for n in range(30)]} for i in range(40)]
        summary = harness_sync.summarize(rows)
        self.assertEqual(summary["counts"], {"wires": {"updated": 40}})
        self.assertEqual(len(summary["first"]), harness_sync.MAX_LISTED)
        self.assertEqual(summary["first"][0]["differences"][-1], "... and 20 more")

    def test_points_removed_with_their_connector(self):
        layout = {
            "connectors": [{"designator": "J1", "pin_count": 2}, {"designator": "J2", "pin_count": 2}],
            "connection_points": [
                {"designator": "CP1", "objects": ["J1"], "pins": {"J1": ["1", "2"]}},
                {"designator": "CP2", "objects": ["J2"], "pins": {"J2": ["1"]}},  # not all pins
                {"designator": "CP3", "objects": ["J1", "SP1"], "pins": {"J1": ["1", "2"]}},
            ],
        }
        self.assertEqual(harness_sync.points_to_remove(layout, ["J1", "J2"]), ["CP1"])
        self.assertEqual(harness_sync.points_to_remove(layout, []), [])

    def test_import_report_names_every_kind_of_change(self):
        before = harness_sync.read_layout(self.drawing)
        after = harness(layout=True)
        after.find("C1")["DesignItemId"] = "CABLE-B"
        write_wirdoc(self.drawing, after.records)
        entry: dict = {}
        harness_tools._report_layout_changes(self.drawing, before, entry)
        self.assertEqual(entry["changes"]["counts"], {"cables": {"updated": 1}})
        # the drawing is saved: a failing comparison must not lose the answer
        for step in ("compare_snapshots", "summarize"):
            entry = {}
            with patch(f"harness_sync.{step}", side_effect=KeyError("odd record")):
                harness_tools._report_layout_changes(self.drawing, before, entry)
            self.assertIn("odd record", entry["changes"]["error"])
        # a drawing that could not be read before the import: no claim
        entry = {}
        harness_tools._report_layout_changes(self.drawing, None, entry)
        self.assertEqual(entry, {})


if __name__ == "__main__":
    unittest.main()
