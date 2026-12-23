"""add_harness_wiring: taps, turned and mirrored connectors, the component type of
connectors, the parameters and part of twists, shields and cables, a second object of
one, and the length unit."""

import copy
import json
import unittest
from unittest.mock import patch

import harness_tools
from harness_fixture import ConnectedSheet, write_wirdoc
from harness_parser import parse_wirdoc
from test_wiring_library_sync import DONE, WiringTestCase

from altium_files import read_altium_text

LAY = "Twists per Unit Length"
TAP = {"designator": "T1", "on": [3000, 4000], "branch": "down"}


class Sheet(ConnectedSheet):
    """W1 P3.1 - J3.1 (y 400), W2 from P3.2 to (300, 390), 100 mils below W1, and
    W3 P3.3 - J3.3; NC1 on P3.4; the twist TW1 and the shield SH1 across W1."""

    def __init__(self) -> None:
        super().__init__()
        self.join("W1", "MAIN", 120, 400, 580, 400)
        self.join("W2", "MAIN", 120, 350, 300, 350, 300, 390)
        self.join("W3", "SIG", 120, 300, 580, 300)
        self.no_connect("NC1", 120, 250)
        self.twist = self.area("TW1", 118, 200)
        self.shield = self.area("SH1", 117, 400, Style=1)

    def area(self, name, record, x, **fields):
        idx = self.add(RECORD=record, Location__X=x, Location__Y=390, Corner__X=x + 40, Corner__Y=410,
                       UniqueID=f"{name}UID", ConnectedWiresUniqueIdsCount=1, ConnectedWireUniqueId1="W1UID",
                       **fields)
        self.add(RECORD=34, OwnerIndex=idx, Name="Designator", Text=name)
        self.add(RECORD=41, OwnerIndex=idx, Name=LAY, Text="10", IsHidden="T")
        return idx

    def record(self, uid):
        return next(r for r in self.records if r.get("UniqueID") == uid)

    def turn_p3(self, wires=True, no_connect=True):
        """P3 a quarter turn counter-clockwise about (100, 400): its hot ends
        (120, 400 - 50n) go to (100 + 50n, 420)."""
        self.record("P3UID")["Orientation"] = "1"
        for n in range(4):
            pin = self.record(f"P3PIN{n + 1}")
            pin.update({"Location.X": str(100 + 50 * n), "Location.Y": "400", "PinConglomerate": "1"})
            self.spots[(100 + 50 * n, 420)] = self.spots.pop((120, 400 - 50 * n))
        for n, uid in enumerate(("W1UID", "W2UID", "W3UID") if wires else ()):
            self.record(uid).update(X1=str(100 + 50 * n), Y1="420")
        if no_connect:
            self.record("NC1UID").update({"Location.X": "250", "Location.Y": "420"})


class PlacementTestCase(WiringTestCase):
    def setUp(self):
        super().setUp()
        write_wirdoc(self.doc, Sheet().finish())
        self.bridge.side_effect = lambda *_: copy.deepcopy(DONE)

    def altium_saves(self, sheet):
        """The bridge answers success and leaves this sheet."""
        def run(*_):
            write_wirdoc(self.doc, sheet.finish())
            return copy.deepcopy(DONE)
        self.bridge.side_effect = run

    def before(self, change):
        """The sheet before the call, changed."""
        sheet = Sheet()
        change(sheet)
        write_wirdoc(self.doc, sheet.finish())

    def sent(self):
        return read_altium_text(self.spec).splitlines()[1:]

    async def refused(self, *words, **kwargs):
        res = await self.wire(**kwargs)
        self.assertFalse(res["success"], res)
        for word in words:
            self.assertIn(word, res["error"])
        self.assertFalse(self.spec.exists())
        self.bridge.assert_not_called()


class Taps(PlacementTestCase):
    async def test_a_tap_by_the_point_on_the_wire_and_the_side_of_its_branch(self):
        for branch, on, record in (("down", [3000, 4000], "P11TAP|T1|3000|3900|1"),
                                   ("up", [3500, 4000], "P11TAP|T1|3500|4100|3")):
            await self.wire(taps=[{"designator": "T1", "on": on, "branch": branch}])
            self.assertEqual(self.sent(), [record])
        self.before(lambda s: s.join("W9", "V", 280, 100, 300, 100, 300, 200))
        for branch, record in (("left", "P11TAP|T1|2900|1500|0"), ("Right", "P11TAP|T1|3100|1500|2")):
            await self.wire(taps=[{"designator": "T1", "on": [3000, 1500], "branch": branch}])
            self.assertEqual(self.sent(), [record])

    async def test_a_tap_by_its_branch_end_and_orientation(self):
        for orientation in (1, 90):
            await self.wire(taps=[{"designator": "T1", "x": 3000, "y": 3900, "orientation": orientation}])
            self.assertEqual(self.sent(), ["P11TAP|T1|3000|3900|1"])

    async def test_the_saved_tap_is_read_back(self):
        sheet = Sheet()
        sheet.tap("T1", 300, 390, through="W1")
        self.altium_saves(sheet)
        res = await self.wire(taps=[TAP])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["taps"], [{"designator": "T1", "branch_end_mils": [3000, 3900],
                                        "on_mils": [3000, 4000], "through_wire": "W1", "branch_wires": ["W2"]}])
        self.assertNotIn("warnings", res)

    async def test_a_tap_altium_did_not_join_fails(self):
        sheet = Sheet()
        sheet.tap("T1", 300, 390)
        self.altium_saves(sheet)
        res = await self.wire(taps=[TAP])
        self.assertFalse(res["success"])
        self.assertIn("tap:T1 (through wire None, expected W1)", res["not_found"])

    async def test_a_tap_saved_as_a_splice_or_elsewhere_or_not_at_all_fails(self):
        plain, elsewhere, turned = Sheet(), Sheet(), Sheet()
        plain.splice("T1", 300, 390)
        elsewhere.tap("T1", 310, 390, through="W1")
        turned.tap("T1", 300, 390, through="W1")
        turned.record("T1UID")["Orientation"] = "3"
        for sheet in (plain, elsewhere, turned, Sheet()):
            write_wirdoc(self.doc, Sheet().finish())
            self.altium_saves(sheet)
            res = await self.wire(taps=[TAP])
            self.assertFalse(res["success"], res)
            self.assertIn("tap:T1 (not in the saved sheet as asked)", res["not_found"])

    async def test_a_tap_without_a_branch_warns(self):
        sheet = Sheet()
        sheet.tap("T1", 350, 390, through="W1")
        self.altium_saves(sheet)
        res = await self.wire(taps=[{"designator": "T1", "on": [3500, 4000], "branch": "down"}])
        self.assertTrue(res["success"], res)
        self.assertIn("(3500, 3900)", res["warnings"][0])

    async def test_no_wire_at_the_point(self):
        await self.refused("T1", "(3000, 4100)", "(3000, 4000)", taps=[
            {"designator": "T1", "on": [3000, 4100], "branch": "down"}])
        # one mil beside W1
        await self.refused("(3000, 4001)", taps=[{"designator": "T1", "on": [3000, 4001], "branch": "down"}])
        # past its end
        await self.refused("(5900, 4000)", taps=[{"designator": "T1", "on": [5900, 4000], "branch": "down"}])

    async def test_a_wire_only_ending_or_turning_at_the_point(self):
        await self.refused("W1", "ends or turns", "(1200, 4000)", taps=[
            {"designator": "T1", "on": [1200, 4000], "branch": "down"}])
        await self.refused("W2", "ends or turns", "(3000, 3500)", taps=[
            {"designator": "T1", "on": [3000, 3500], "branch": "right"}])

    async def test_a_tap_on_the_wire_itself(self):
        """Orientation 0 on the wire: Altium gives it a branch but no through wire."""
        await self.refused("W1", "(3000, 4000)", "(3100, 4000)", "branch end", taps=[
            {"designator": "T1", "x": 3000, "y": 4000, "orientation": 0}])

    async def test_a_wire_cannot_branch_off_itself(self):
        self.before(lambda s: s.join("W9", "V", 300, 90, 280, 90, 280, 100, 400, 100))
        await self.refused("W9", "(3000, 1000)", "(3000, 900)", taps=[
            {"designator": "T1", "on": [3000, 1000], "branch": "down"}])

    async def test_two_wires_through_the_point(self):
        self.before(lambda s: s.join("W9", "V", 340, 400, 400, 400))
        await self.refused("W1", "W9", "(3500, 4000)", taps=[
            {"designator": "T1", "on": [3500, 4000], "branch": "down"}])

    async def test_a_name_or_place_already_taken(self):
        self.before(lambda s: s.splice("SP1", 300, 390))
        await self.refused("SP1", "(3000, 3900)", taps=[TAP])
        await self.refused("sp1", "already", taps=[{**TAP, "designator": "sp1", "on": [3500, 4000]}])
        await self.refused("T1", taps=[TAP, {**TAP, "on": [3500, 4000]}])
        res = await self.wire(taps=[TAP], remove_objects=[{"type": "splice", "designator": "SP1"}])
        self.assertNotIn("error", res)

    async def test_wires_as_the_call_leaves_them(self):
        new = {"designator": "W8", "points": [2000, 1000, 4000, 1000]}
        tap = {"designator": "T1", "on": [3000, 1000], "branch": "down"}
        await self.refused("(3000, 1000)", taps=[tap])
        await self.wire(wires=[new], taps=[tap])
        self.assertEqual([r.split("|")[0] for r in self.sent()], ["WIRE", "P11TAP"])
        res = await self.wire(reroutes=[{"designator": "w1", "points": new["points"]}], taps=[tap])
        self.assertNotIn("error", res)
        self.spec.unlink()
        self.bridge.reset_mock()
        await self.refused("(3000, 4000)", reroutes=[{"designator": "W1", "points": new["points"]}], taps=[TAP])
        for gone in ({"type": "wire", "designator": "W1"}, {"unique_id": "W1UID"}):
            await self.refused("(3000, 4000)", remove_objects=[gone], taps=[TAP])
        await self.refused("(3000, 4000)", clear_existing=True, taps=[TAP])
        # a wire that follows its moved connector
        await self.refused("(3000, 4000)", taps=[TAP], connectors=[{"designator": "P3", "x": 1000, "y": 4200}])

    async def test_wires_copied_in_the_call_are_not_known(self):
        copy_objects = [{"source": str(self.doc), "region": [0, 0, 1, 1], "include_wiring": True}]
        await self.refused("copied", taps=[{**TAP, "on": [3000, 1000]}], copy_objects=copy_objects)

    async def test_bad_entries(self):
        for bad in ({"on": [3000, 4000], "branch": "down"}, {"designator": "T1"}, "T1",
                    {"designator": "T1", "on": [3000, 4000]}, {"designator": "T1", "on": [3000], "branch": "down"},
                    {"designator": "T1", "on": [3000, 4000], "branch": "below"},
                    {**TAP, "x": 3000, "y": 3900, "orientation": 1}, {**TAP, "orientation": 1},
                    {"designator": "T1", "x": 3000, "y": 3900}, {"designator": "T1", "y": 3900, "orientation": 1},
                    {"designator": "T1", "x": 3000, "y": 3900, "orientation": 45}):
            with self.subTest(bad=bad):
                await self.refused("tap", taps=[bad])

    async def test_an_unreadable_sheet_is_refused(self):
        self.doc.write_bytes(b"")
        await self.refused("could not be read", taps=[TAP])

    async def test_wires_on_a_sheet_with_taps_are_linked_again(self):
        wire = {"designator": "W8", "points": [2000, 1000, 4000, 1000]}
        await self.wire(wires=[wire])
        self.assertNotIn("RELINK", self.sent())
        self.before(lambda s: s.tap("T1", 300, 390, through="W1"))
        await self.wire(wires=[wire])
        self.assertEqual(self.sent()[-1], "RELINK")
        await self.wire(wires=[wire], relink=True)
        self.assertEqual(self.sent().count("RELINK"), 1)
        await self.wire(labels=[{"x": 1, "y": 2, "text": "A"}])
        self.assertNotIn("RELINK", self.sent())

    async def test_copied_wiring_with_taps_is_linked_again(self):
        source = self.doc.with_name("source.WirDoc")
        write_wirdoc(source, Sheet().finish())
        copied = {"source": str(source), "region": [0, 0, 9000, 9000], "include_wiring": True}

        async def relinked(**changes):
            await self.wire(copy_objects=[{**copied, **changes}])
            return "RELINK" in self.sent()

        self.assertFalse(await relinked())  # no tap on either sheet
        with_tap = Sheet()
        with_tap.tap("T1", 300, 390, through="W1")
        write_wirdoc(source, with_tap.finish())
        self.assertTrue(await relinked())
        self.assertTrue(await relinked(types=["splice"]))
        self.assertTrue(await relinked(types=["frame", "wire"]))
        self.assertFalse(await relinked(include_wiring=False))
        self.assertFalse(await relinked(types=["frame", "twist"]))
        source.write_bytes(b"")  # not known: linked again to be safe
        self.assertTrue(await relinked())
        write_wirdoc(source, Sheet().finish())
        self.before(lambda s: s.tap("T1", 300, 390, through="W1"))
        self.assertTrue(await relinked())


class Turns(PlacementTestCase):
    async def test_turned_in_place_with_its_wires(self):
        sheet = Sheet()
        sheet.turn_p3()
        self.altium_saves(sheet)
        res = await self.wire(connectors=[{"designator": "p3", "orientation": 90}])
        sent = self.sent()
        self.assertEqual(sent[0], "P11TURN|P3UID|1|||")
        self.assertFalse([r for r in sent if r.startswith("CONNECTOR")])  # no move to 0, 0
        ends = {r.split("|")[1]: r.split("|")[7:9] for r in sent if r.startswith("REROUTE")}
        self.assertEqual(ends, {"W1": ["1000", "4200"], "W2": ["1500", "4200"], "W3": ["2000", "4200"]})
        self.assertIn("MOVEOBJ|NC1UID|1300|1700", sent)
        self.assertTrue(res["success"], res)
        self.assertEqual(res["wires_dragged"], ["W1", "W2", "W3"])
        self.assertNotIn("off_pins", res)
        self.assertEqual(res["connectors_turned"], {"P3": {
            "orientation": 1, "mirrored": False,
            "pins_mils": {"1": [1000, 4200], "2": [1500, 4200], "3": [2000, 4200], "4": [2500, 4200]}}})

    async def test_moved_and_mirrored_at_once(self):
        await self.wire(connectors=[{"designator": "P3", "x": 2000, "y": 4000, "mirror": True}])
        sent = self.sent()
        self.assertEqual(sent[0], "P11TURN|P3UID||1|2000|4000")
        self.assertFalse([r for r in sent if r.startswith("CONNECTOR")])  # found by name
        # hot end 200 mils right of the connector: now 200 left of its new place
        self.assertEqual([r.split("|")[7:9] for r in sent if r.startswith("REROUTE|W1|")], [["1800", "4000"]])

    async def test_from_a_turned_and_mirrored_state(self):
        def turned(sheet):
            sheet.turn_p3()
            sheet.record("P3UID")["IsMirrored"] = "T"
        self.before(turned)
        # mirrored, orientation 1, pin 2 at (500, 200) from it; unmirrored at orientation 0:
        # flip (-500, 200), then a quarter turn back (200, 500)
        await self.wire(connectors=[{"designator": "P3", "orientation": 0, "mirror": False}])
        self.assertEqual([r.split("|")[7:9] for r in self.sent() if r.startswith("REROUTE|W2|")], [["1200", "4500"]])
        # still mirrored: (-200, 500)
        await self.wire(connectors=[{"designator": "P3", "orientation": 0}])
        self.assertEqual(self.lines("P11TURN"), ["P11TURN|P3UID|0|||"])
        self.assertEqual([r.split("|")[7:9] for r in self.sent() if r.startswith("REROUTE|W2|")], [["800", "4500"]])

    async def test_wires_told_to_stay_are_named(self):
        sheet = Sheet()
        sheet.turn_p3(wires=False, no_connect=False)
        self.altium_saves(sheet)
        res = await self.wire(connectors=[{"designator": "P3", "orientation": 1, "drag_wires": False}])
        self.assertEqual(self.sent(), ["P11TURN|P3UID|1|||"])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["off_pins"], ["W1 (P3.1)", "W2 (P3.2)", "W3 (P3.3)", "NC1 (P3.4)"])
        self.assertIn("off_pins", res["warnings"][-1])

    async def test_a_wire_that_did_not_follow_fails_the_call(self):
        sheet = Sheet()
        sheet.turn_p3()
        sheet.loose.add("W2UID")  # at the pin, but Altium did not attach it
        sheet.record("W3UID").update(X1="120", Y1="300")
        self.altium_saves(sheet)
        res = await self.wire(connectors=[{"designator": "P3", "orientation": 1}])
        self.assertFalse(res["success"])
        self.assertEqual(res["not_found"], ["off_pin:W2 (P3.2)", "off_pin:W3 (P3.3)"])

    async def test_a_wire_the_call_reroutes_may_leave_the_pin(self):
        sheet = Sheet()
        sheet.turn_p3()
        sheet.record("W3UID").update(X1="130", Y1="300")
        self.altium_saves(sheet)
        res = await self.wire(connectors=[{"designator": "P3", "orientation": 1}],
                              reroutes=[{"designator": "W3", "points": [1300, 3000, 5800, 3000]}])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["off_pins"], ["W3 (P3.3)"])

    async def test_a_wire_not_linked_before_needs_only_its_place(self):
        self.before(lambda s: s.loose.add("W2UID"))
        sheet = Sheet()
        sheet.turn_p3()
        sheet.loose.add("W2UID")
        self.altium_saves(sheet)
        res = await self.wire(connectors=[{"designator": "P3", "orientation": 1}])
        self.assertTrue(res["success"], res)
        self.assertNotIn("off_pins", res)
        self.before(lambda s: s.loose.add("W2UID"))
        sheet = Sheet()
        sheet.turn_p3()
        sheet.loose.add("W2UID")
        sheet.record("W2UID").update(Y1="430")
        self.altium_saves(sheet)
        res = await self.wire(connectors=[{"designator": "P3", "orientation": 1}])
        self.assertEqual(res["not_found"], ["off_pin:W2 (P3.2)"])

    async def test_wire_names_ignore_case(self):
        sheet = Sheet()
        sheet.turn_p3()
        sheet.record("W3UID").update(X1="130", Y1="300")
        self.altium_saves(sheet)
        res = await self.wire(connectors=[{"designator": "P3", "orientation": 1}],
                              reroutes=[{"designator": "w3", "points": [1300, 3000, 5800, 3000]}])
        self.assertEqual([r.split("|")[1] for r in self.lines("REROUTE")], ["w3", "W1", "W2"])
        self.assertTrue(res["success"], res)

    async def test_a_turn_altium_did_not_make_fails(self):
        self.altium_saves(Sheet())
        res = await self.wire(connectors=[{"designator": "P3", "orientation": 1, "mirror": True}])
        self.assertFalse(res["success"])
        self.assertIn("connector_turn:P3 (orientation 0, asked 1)", res["not_found"])
        self.assertIn("connector_turn:P3 (mirrored False, asked True)", res["not_found"])

    async def test_renewed_pin_ids_fail(self):
        sheet = Sheet()
        sheet.turn_p3()
        sheet.record("P3PIN4")["UniqueID"] = "NEW"
        self.altium_saves(sheet)
        res = await self.wire(connectors=[{"designator": "P3", "orientation": 1}])
        self.assertFalse(res["success"])
        self.assertIn("connector_turn:P3 (its pins have new unique ids)", res["not_found"])

    async def test_a_part_of_a_connector(self):
        s = ConnectedSheet()
        s.split("P3")
        s.join("W2", "A", 120, 350, 400, 350)
        write_wirdoc(self.doc, s.finish())
        await self.refused("P3", "A, B", "part", connectors=[{"designator": "P3", "orientation": 1}])
        await self.refused("P3", "'C'", connectors=[{"designator": "P3", "part": "C", "orientation": 1}])
        await self.wire(connectors=[{"designator": "P3", "part": "B", "mirror": True}])
        self.assertEqual(self.lines("P11TURN"), ["P11TURN|P3BUID||1||"])
        self.assertEqual([r.split("|")[7:9] for r in self.lines("REROUTE")], [["800", "3500"]])

    async def test_the_only_part_named(self):
        await self.wire(connectors=[{"designator": "P3", "part": "A", "orientation": 1}])
        self.assertEqual(self.lines("P11TURN"), ["P11TURN|P3UID|1|||"])

    async def test_refusals(self):
        turn = {"designator": "P3", "orientation": 1}
        for words, entry, more in (
            (("P9",), {"designator": "P9", "orientation": 1}, {}),
            (("P3", "orientation"), {"designator": "P3", "orientation": 45}, {}),
            (("P3", "orientation"), {"designator": "P3", "orientation": True}, {}),
            (("P3", "mirror"), {"designator": "P3", "mirror": "yes"}, {}),
            (("P3", "x and y"), {**turn, "x": 100}, {}),
            (("P3", "rename"), turn, {"designator_updates": [{"unique_id": "P3UID", "designator": "P5"}]}),
        ):
            with self.subTest(entry=entry):
                await self.refused(*words, connectors=[entry], **more)
        await self.refused("P3", "twice", connectors=[turn, {"designator": "P3", "x": 1, "y": 2}])
        for part in ("A", "a", 1, "1"):
            with self.subTest(part=part):
                await self.refused("P3", "twice", connectors=[turn, {"designator": "p3", "part": part, "x": 1, "y": 2}])

    async def test_a_part_listed_twice_however_it_is_written(self):
        s = ConnectedSheet()
        s.split("P3")
        write_wirdoc(self.doc, s.finish())
        await self.refused("P3", "twice", connectors=[
            {"designator": "P3", "part": "B", "orientation": 1}, {"designator": "P3", "part": 2, "x": 1, "y": 2}])
        # without part: the first one
        await self.refused("P3", "twice", connectors=[
            {"designator": "P3", "part": "A", "orientation": 1}, {"designator": "P3", "x": 1, "y": 2}])
        res = await self.wire(connectors=[
            {"designator": "P3", "part": "B", "orientation": 1}, {"designator": "P3", "x": 1, "y": 2}])
        self.assertNotIn("error", res)

    async def test_no_part_of_it_is_renamed(self):
        s = ConnectedSheet()
        s.split("P3")
        write_wirdoc(self.doc, s.finish())
        for uid in ("P3UID", "P3BUID"):
            for more in ({}, {"part_only": True}):
                await self.refused("P3", "rename", connectors=[{"designator": "P3", "part": "B", "orientation": 1}],
                                   designator_updates=[{"unique_id": uid, "designator": "P5", **more}])
        res = await self.wire(connectors=[{"designator": "P3", "part": "B", "orientation": 1}],
                              designator_updates=[{"unique_id": "J3UID", "designator": "J5"}])
        self.assertNotIn("error", res)

    async def test_a_plain_move_is_sent_as_before(self):
        await self.wire(connectors=[{"designator": "P3", "x": 1100, "y": 4000, "drag_wires": False}])
        self.assertEqual(self.sent(), ["CONNECTOR|P3|1100|4000"])


class Kinds(PlacementTestCase):
    UPDATE = [{"designator": "P3", "component_kind": "standard_no_bom"}]

    async def test_set_and_read_back(self):
        sheet = Sheet()
        sheet.record("P3UID").update(ComponentKind="0", ComponentKindVersion2="5")
        self.altium_saves(sheet)
        res = await self.wire(component_updates=self.UPDATE)
        self.assertEqual(self.sent(), ["P11CONNKIND|P3UID|5"])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["component_kinds"], {"P3": "standard_no_bom"})

    async def test_not_saved(self):
        self.altium_saves(Sheet())
        res = await self.wire(component_updates=self.UPDATE)
        self.assertFalse(res["success"])
        self.assertIn("component_kind:P3 (standard, asked standard_no_bom)", res["not_found"])

    async def test_every_part_counts(self):
        s = ConnectedSheet()
        s.split("P3")
        next(r for r in s.records if r.get("UniqueID") == "P3UID")["ComponentKindVersion2"] = "5"
        write_wirdoc(self.doc, s.finish())
        res = await self.wire(component_updates=self.UPDATE)
        self.assertEqual(self.sent(), ["P11CONNKIND|P3UID|5", "P11CONNKIND|P3BUID|5"])
        self.assertFalse(res["success"])

    async def test_two_connectors_of_one_name(self):
        self.before(lambda s: s.connector("P3", "OTHER", "OTHER", 100, 900, "P3XUID"))
        await self.refused("P3", "several", component_updates=self.UPDATE)

    async def test_a_connector_the_call_copies_is_found_by_name(self):
        """It has no unique id yet."""
        copied = [{"source": str(self.doc), "region": [0, 0, 1, 1], "designators": {"P3": "P7"}}]
        await self.wire(component_updates=[{**self.UPDATE[0], "designator": "P7"}], copy_objects=copied)
        self.assertEqual(self.lines("P11CONNKIND"), ["P11CONNKIND||5|P7"])

    async def test_refusals(self):
        await self.refused("P3", "bus", component_updates=[{"designator": "P3", "component_kind": "bus"}])
        await self.refused("P9", component_updates=[{"designator": "P9", "component_kind": "standard"}])
        await self.refused("two different", component_updates=[*self.UPDATE, {"designator": "p3", "component_kind": 0}])

    async def test_under_its_new_name(self):
        rename = [{"unique_id": "P3UID", "designator": "P5"}]
        await self.refused("P3", component_updates=self.UPDATE, designator_updates=rename)
        await self.wire(component_updates=[{**self.UPDATE[0], "designator": "P5"}], designator_updates=rename)
        self.assertEqual(self.lines("P11CONNKIND"), ["P11CONNKIND|P3UID|5"])


class Areas(PlacementTestCase):
    async def test_a_new_twist_with_parameters(self):
        twist = {"x1": 2500, "y1": 2900, "x2": 2900, "y2": 3100, "designator": "TW2",
                 "parameters": {LAY: 33, "Note|A": "x", "Blank": ""}}
        sheet = Sheet()
        idx = sheet.area("TW2", 118, 250)
        sheet.records[idx].update({"Location.Y": "290", "Corner.Y": "310"})
        sheet.records[idx + 2]["Text"] = "33"
        self.altium_saves(sheet)
        res = await self.wire(twists=[twist])
        self.assertEqual(self.sent(), ["TWIST|2500|2900|2900|3100||TW2", f"P11AREA|||||{LAY}|33|Note%7CA|x"])
        self.assertFalse(res["success"])  # the second one is not there
        self.assertEqual(res["not_found"], ["twist:TW2 (Note|A None, asked 'x')"])
        self.assertEqual(res["twist_data"]["TW2"]["parameters"], {LAY: "33", "Note|A": None})

    async def test_an_existing_twist_named_only(self):
        sheet = Sheet()
        sheet.records[sheet.twist + 2]["Text"] = "33"
        self.altium_saves(sheet)
        res = await self.wire(twists=[{"designator": "tw1", "parameters": {LAY.lower(): "33"}}])
        self.assertEqual(self.sent(), [f"P11AREA|TW1UID||||{LAY.lower()}|33"])
        self.assertTrue(res["success"], res)

    async def test_an_old_value_left_in_the_file_fails(self):
        self.altium_saves(Sheet())
        res = await self.wire(twists=[{"designator": "TW1", "parameters": {LAY: "33"}}])
        self.assertFalse(res["success"])
        self.assertIn(f"twist:TW1 ({LAY} '10', asked '33')", res["not_found"])

    async def test_a_shield_as_a_library_part(self):
        shield = {"designator": "SH1", "part_number": "BRAID-6", "source_library": "my.DbLib",
                  "component_kind": "standard_no_bom", "parameters": {"Maker": "Acme"}}
        sheet = Sheet()
        sheet.records[sheet.shield].update(DesignItemId="BRAID-6", SourceLibraryName="my.DbLib", ComponentKind="5")
        sheet.add(RECORD=41, OwnerIndex=sheet.shield, Name="Maker", Text="Acme")
        self.altium_saves(sheet)
        res = await self.wire(shields=[shield])
        self.assertEqual(self.sent(), ["P11AREA|SH1UID|5|BRAID-6|my.DbLib|Maker|Acme"])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["shield_data"], {"SH1": {
            "parameters": {"Maker": "Acme"}, "part_number": "BRAID-6", "source_library": "my.DbLib",
            "component_kind": "standard_no_bom"}})
        self.altium_saves(Sheet())
        res = await self.wire(shields=[shield])
        self.assertFalse(res["success"])
        self.assertEqual(len(res["not_found"]), 4)

    async def test_the_part_of_a_twist(self):
        sheet = Sheet()
        sheet.records[sheet.twist].update(DesignItemId="TW-A", SourceLibraryName="my.DbLib")
        self.altium_saves(sheet)
        res = await self.wire(twists=[{"designator": "TW1", "part_number": "TW-A", "source_library": "my.DbLib"}])
        self.assertEqual(self.lines("P11AREA"), ["P11AREA|TW1UID||TW-A|my.DbLib"])
        self.assertTrue(res["success"], res)

    async def test_the_lock_still_goes_to_the_same_object(self):
        """KEEPASPECT and P11AREA without a unique id both go to the rectangle before them."""
        at = {"x1": 2000, "y1": 3900, "x2": 2400, "y2": 4100}
        with patch("altium_install.exe_version", return_value=(26, 12, 2, 9)):
            await self.wire(
                twists=[{"designator": "TW1", **at, "keep_aspect": True, "parameters": {LAY: "33"}},
                        {"designator": "TW2", **at, "x2": 2500, "keep_aspect": False, "parameters": {LAY: "40"}}],
                shields=[{"designator": "SH1", "part_number": "BRAID-6"},
                         {"designator": "SH2", **at, "keep_aspect": False, "part_number": "BRAID-7"}])
        self.assertEqual(self.sent(), [
            "P11PICK|UID|TW1UID", "TWIST|2000|3900|2400|4100||TW1", "KEEPASPECT|1", f"P11AREA|||||{LAY}|33",
            "TWIST|2000|3900|2500|4100||TW2", "KEEPASPECT|0", f"P11AREA|||||{LAY}|40",
            "SHIELD|2000|3900|2400|4100||0|SH2", "KEEPASPECT|0", "P11AREA|||BRAID-7|",
            "P11AREA|SH1UID||BRAID-6|"])

    async def test_data_alone_leaves_the_place(self):
        """Off the grid the corners cannot be sent back as they are."""
        def off_grid(sheet):
            sheet.records[sheet.twist].update({"Location.X_Frac": "53000", "Corner.X_Frac": "53000"})
        self.before(off_grid)
        sheet = Sheet()
        off_grid(sheet)
        sheet.records[sheet.twist + 2]["Text"] = "33"
        self.altium_saves(sheet)
        res = await self.wire(twists=[{"designator": "TW1", "parameters": {LAY: "33"}}])
        self.assertEqual(self.sent(), [f"P11AREA|TW1UID||||{LAY}|33"])
        self.assertTrue(res["success"], res)
        self.assertNotIn("links", res)

    async def test_marks_without_corners_and_data_are_refused(self):
        """They went to 0, 0 with no size, off their wires."""
        for kind, name in (("twists", "TW1"), ("shields", "SH1")):
            for entry in ({"designator": name}, {"designator": name, "rotation": 1}, {"designator": name, "x1": 5},
                          {"designator": "NEW"}):
                with self.subTest(entry=entry):
                    await self.refused(entry["designator"], "x1", **{kind: [entry]})

    async def test_two_of_one_name(self):
        self.before(second("TW1", 118))
        data = {"designator": "TW1", "parameters": {LAY: "33"}}
        await self.refused("TW1", "TW1UID", "OTHERUID", "unique_id", twists=[data])
        await self.refused("TW1", "unique_id", twists=[{**data, "x1": 1, "y1": 2, "x2": 3, "y2": 4}])
        sheet = Sheet()
        second("TW1", 118)(sheet)
        sheet.records[sheet.twist + 2]["Text"] = "33"  # not the one asked for
        self.altium_saves(sheet)
        res = await self.wire(twists=[{**data, "unique_id": "OTHERUID"}])
        self.assertEqual(self.sent(), [f"P11AREA|OTHERUID||||{LAY}|33"])
        self.assertFalse(res["success"])
        self.assertEqual(res["not_found"], [f"twist:TW1 (OTHERUID) ({LAY} '10', asked '33')"])

    async def test_one_without_a_unique_id(self):
        """An empty one would mean the record before."""
        self.before(lambda s: s.records[s.twist].pop("UniqueID"))
        await self.refused("TW1", "no unique id", twists=[{"designator": "TW1", "parameters": {LAY: "33"}}])

    async def test_named_by_its_unique_id_only(self):
        await self.wire(shields=[{"unique_id": "SH1UID", "part_number": "BRAID-6"}])
        self.assertEqual(self.sent(), ["P11AREA|SH1UID||BRAID-6|"])

    async def test_refusals(self):
        data = {"parameters": {LAY: "33"}}
        for words, entry in (
            (("TW9", "x1"), {"designator": "TW9", **data}),
            (("x1",), data),
            (("TW1", "x1"), {"designator": "TW1", "x1": 5, **data}),
            (("TW1", "component_kind"), {"designator": "TW1", "component_kind": "standard"}),
            (("TW1", "parameters"), {"designator": "TW1", "parameters": [LAY]}),
            (("TW1", "Comment"), {"designator": "TW1", "parameters": {"comment": "a"}}),
            (("TW1", "Designator"), {"designator": "TW1", "parameters": {"Designator": "a"}}),
            (("TW1", "twice"), {"designator": "TW1", "parameters": {"A": "1", "a": "2"}}),
            (("TW1", "without a name"), {"designator": "TW1", "parameters": {" ": "1"}}),
            (("TW1", "nothing"), {"designator": "TW1", "parameters": {}}),
            (("TW1", "rotation", "x1"), {"designator": "TW1", "rotation": 1, **data}),
            (("TW1", "keep_aspect", "x1"), {"designator": "TW1", "keep_aspect": True, **data}),
            (("SH1UID", "x1"), {"unique_id": "SH1UID", **data}),
            (("SH1UID", "x1"), {"unique_id": "SH1UID", "designator": "TW1", **data}),
        ):
            with self.subTest(entry=entry):
                await self.refused(*words, twists=[entry])
        await self.refused("SH1", "bus", shields=[{"designator": "SH1", "component_kind": "bus"}])
        await self.refused("SH1", "style", shields=[{"designator": "SH1", "style": 0, "part_number": "A"}])
        await self.refused("TW1", "removes", twists=[{"designator": "TW1", **data}],
                           remove_objects=[{"unique_id": "TW1UID"}])

    async def test_without_data_as_before(self):
        await self.wire(twists=[{"designator": "TW1", "x1": 1, "y1": 2, "x2": 3, "y2": 4}],
                        shields=[{"designator": "SH1", "x1": 1, "y1": 2, "x2": 3, "y2": 4}])
        self.assertEqual(self.sent(), [
            "P11PICK|UID|TW1UID", "TWIST|1|2|3|4||TW1", "P11PICK|UID|SH1UID", "SHIELD|1|2|3|4|||SH1"])

    async def test_a_twist_or_shield_has_no_comment(self):
        """Altium's script cannot set it; a twist read back without one raised KeyError."""
        at = {"x1": 1, "y1": 2, "x2": 3, "y2": 4}
        for kind, name in (("twists", "TW1"), ("shields", "SH1")):
            for entry in ({"designator": name, "comment": "A"}, {"designator": name, **at, "comment": "A"},
                          {"designator": "NEW", **at, "comment": "A"}):
                with self.subTest(entry=entry):
                    await self.refused(entry["designator"], "comment", **{kind: [entry]})
        await self.wire(twists=[{"designator": "TW1", **at, "comment": " "}])
        self.assertEqual(self.sent(), ["P11PICK|UID|TW1UID", "TWIST|1|2|3|4||TW1"])

    async def test_moved_by_unique_id(self):
        self.before(second("SH1", 117))
        await self.wire(shields=[{"unique_id": "OTHERUID", "x1": 1, "y1": 2, "x2": 3, "y2": 4, "part_number": "B"}])
        self.assertEqual(self.sent(), ["P11PICK|UID|OTHERUID", "SHIELD|1|2|3|4|||SH1", "P11AREA|||B|"])


class Reading(PlacementTestCase):
    async def test_connector_orientation_and_twist_part(self):
        def change(sheet):
            sheet.turn_p3()
            sheet.record("P3UID")["IsMirrored"] = "T"
            sheet.records[sheet.twist].update(DesignItemId="TW-A", SourceLibraryName="my.DbLib")
        self.before(change)
        parsed = parse_wirdoc(self.doc)
        self.assertEqual({c["designator"]: (c["orientation"], c["mirrored"]) for c in parsed["connectors"]},
                         {"P3": (1, True), "J3": (0, False)})
        self.assertEqual([(t["part_number"], t["source_library"]) for t in parsed["twists"]], [("TW-A", "my.DbLib")])

    async def test_a_sheet_not_saved_is_not_read_back(self):
        self.bridge.side_effect = lambda *_: {"success": True, "result": {"success": False, "saved": False}}
        res = await self.wire(taps=[TAP])
        self.assertFalse(res["success"])
        self.assertNotIn("taps", res)


AT = {"x1": 2000, "y1": 3900, "x2": 2400, "y2": 4100}  # across W1, on nothing else


def second(name, record, x=350):
    """A second object of name, OTHERUID."""
    def change(sheet):
        sheet.records[sheet.area(name, record, x)]["UniqueID"] = "OTHERUID"
    return change


class CableSheet(PlacementTestCase):
    """With the cable C1 across W1, at 3000, 3900 to 3400, 4100."""

    PART = {"DesignItemId": "P-1", "SourceLibraryName": "my.DbLib"}

    def cable_sheet(self, *changes, **fields):
        sheet = Sheet()
        sheet.cable = sheet.area("C1", 123, 300, **{**self.PART, **fields})
        for change in changes:
            change(sheet)
        return sheet

    def setUp(self):
        super().setUp()
        self.saved()

    def saved(self, *changes, **fields):
        write_wirdoc(self.doc, self.cable_sheet(*changes, **fields).finish())


class CableData(CableSheet):
    async def test_a_cable_without_corners_keeps_its_place(self):
        self.altium_saves(self.cable_sheet(DesignItemId="P-2"))
        res = await self.wire(cables=[{"designator": "c1", "part_number": "P-2", "source_library": "my.DbLib"}])
        self.assertEqual(self.sent(), ["P11AREA|C1UID||P-2|my.DbLib"])
        self.assertTrue(res["success"], res)
        self.assertNotIn("links", res)
        self.assertEqual(res["cable_data"], {"C1": {
            "parameters": {}, "part_number": "P-2", "source_library": "my.DbLib"}})

    async def test_comment_description_and_parameters(self):
        def texts(sheet):
            for name, text in (("Comment", "NEW"), ("Description", "Jacket"), ("Maker", "Acme")):
                sheet.add(RECORD=41, OwnerIndex=sheet.cable, Name=name, Text=text)
        entry = {"designator": "C1", "comment": "NEW", "description": "Jacket", "parameters": {"Maker": "Acme"}}
        self.altium_saves(self.cable_sheet(texts))
        res = await self.wire(cables=[entry])
        self.assertEqual(self.sent(), ["P11AREA|C1UID||||Maker|Acme|Description|Jacket", "P11COMMENT|C1UID|NEW"])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["cable_data"]["C1"]["comment"], "NEW")
        self.saved()
        self.altium_saves(self.cable_sheet())
        res = await self.wire(cables=[entry])
        self.assertFalse(res["success"])
        self.assertEqual(len(res["not_found"]), 3, res)

    async def test_the_comment_alone_by_unique_id(self):
        await self.wire(cables=[{"unique_id": "C1UID", "comment": "NEW"}])
        self.assertEqual(self.sent(), ["P11COMMENT|C1UID|NEW"])

    async def test_a_comment_among_the_parameters_is_the_comment(self):
        await self.wire(cables=[{"designator": "C1", "parameters": {"comment": "NEW"}}])
        self.assertEqual(self.sent(), ["P11COMMENT|C1UID|NEW"])

    async def test_corners_still_move_it(self):
        await self.wire(cables=[{"designator": "C1", **AT}])
        self.assertEqual(self.sent(), ["P11PICK|UID|C1UID", "CABLE|2000|3900|2400|4100||C1|||"])

    async def test_a_move_and_data_of_one_cable_in_one_call(self):
        """The entry without corners sent the old ones and undid the move."""
        data = {"designator": "C1", "part_number": "P-2"}
        for cables in ([{"designator": "C1", **AT}, data], [data, {"designator": "C1", **AT}]):
            await self.wire(cables=cables)
            self.assertEqual(self.sent(), [
                "P11PICK|UID|C1UID", "CABLE|2000|3900|2400|4100||C1|||", "P11AREA|C1UID||P-2|"])

    async def test_an_unnamed_cable_off_the_grid(self):
        """Corners found nothing: a second cable was placed."""
        def unnamed(sheet):
            sheet.records[sheet.cable].update({"Location.X_Frac": "37000", "Corner.X_Frac": "37000"})
            sheet.records[sheet.cable + 1]["Text"] = ""
        self.saved(unnamed)
        await self.wire(cables=[{"unique_id": "C1UID", "part_number": "P-2"}])
        self.assertEqual(self.sent(), ["P11AREA|C1UID||P-2|"])
        await self.wire(cables=[{"unique_id": "C1UID", **AT}])
        self.assertEqual(self.sent(), ["P11PICK|UID|C1UID", "CABLE|2000|3900|2400|4100|||||"])

    async def test_none_is_not_given(self):
        """None raised a TypeError as a corner and was written as text elsewhere."""
        nothing = dict.fromkeys(("x1", "y1", "x2", "y2", "comment", "source_library", "rotation", "another"))
        await self.wire(cables=[{**nothing, "designator": "C1", "part_number": "P-2"}])
        self.assertEqual(self.sent(), ["P11AREA|C1UID||P-2|"])
        await self.wire(cables=[{**AT, "designator": None, "comment": None, "part_number": None}])
        self.assertEqual(self.sent(), ["CABLE|2000|3900|2400|4100|||||"])
        await self.wire(twists=[{**AT, "designator": None}], shields=[{**AT, "style": None, "designator": None}])
        self.assertEqual(self.sent(), [
            "P11PICK|UID|TW1UID", "TWIST|2000|3900|2400|4100||TW1", "SHIELD|2000|3900|2400|4100||0|"])
        for corner in (None, "left", float("inf"), float("nan"), "-inf"):
            await self.refused("C1", "x1", cables=[{"designator": "C1", **AT, "x1": corner}])

    async def refused(self, *words, **kwargs):
        self.spec.unlink(missing_ok=True)
        self.bridge.reset_mock()
        await super().refused(*words, **kwargs)

    async def test_refusals(self):
        for words, entry in (
            (("C9", "x1"), {"designator": "C9", "part_number": "P-2"}),
            (("x1",), {"part_number": "P-2"}),
            (("C1", "x1"), {"designator": "C1", "x1": 5, "part_number": "P-2"}),
            (("C1", "nothing"), {"designator": "C1"}),
            (("C1", "rotation", "x1"), {"designator": "C1", "rotation": 1}),
            (("C1", "keep_aspect", "x1"), {"designator": "C1", "keep_aspect": True}),
            (("C2", "C1UID"), {"designator": "C2", "unique_id": "C1UID", "part_number": "P-2"}),
            (("NOUID",), {"unique_id": "NOUID", **AT}),
            (("C1", "Designator"), {"designator": "C1", "parameters": {"designator": "C2"}}),
        ):
            with self.subTest(entry=entry):
                await self.refused(*words, cables=[entry])
        for entry in ({"part_number": "P-2"}, {"unique_id": "C1UID", **AT}):
            await self.refused("C1", "removes", cables=[{"designator": "C1", **entry}],
                               remove_objects=[{"unique_id": "C1UID"}])

    async def test_two_of_one_name(self):
        """By name the first one was changed or moved, whichever was meant."""
        self.saved(second("C1", 123))
        for entry in ({"part_number": "P-2"}, AT):
            await self.refused("C1", "C1UID", "OTHERUID", "unique_id", "another", cables=[{"designator": "C1", **entry}])
        await self.wire(cables=[{"unique_id": "OTHERUID", "part_number": "P-2"}])
        self.assertEqual(self.sent(), ["P11AREA|OTHERUID||P-2|"])
        await self.wire(cables=[{"unique_id": "OTHERUID", **AT}])
        self.assertEqual(self.sent(), ["P11PICK|UID|OTHERUID", "CABLE|2000|3900|2400|4100||C1|||"])

    async def test_two_of_one_name_that_end_up_different_warn(self):
        self.saved(second("C1", 123))
        sheet = self.cable_sheet(second("C1", 123))
        sheet.record("OTHERUID")["DesignItemId"] = "P-2"
        self.altium_saves(sheet)
        res = await self.wire(cables=[{"unique_id": "OTHERUID", "part_number": "P-2"}])
        self.assertTrue(res["success"], res)
        self.assertIn("part_number", res["warnings"][0])
        self.assertIn("BOM", res["warnings"][0])

    async def test_each_of_two_is_reported(self):
        self.saved(second("C1", 123))
        res = await self.wire(cables=[{"unique_id": u, "part_number": "P-1"} for u in ("C1UID", "OTHERUID")])
        self.assertEqual(list(res["cable_data"]), ["C1 (C1UID)", "C1 (OTHERUID)"])

    async def test_listed_twice_with_corners(self):
        """The second entry moved the first one's cable again."""
        for name in ("C1", "C5"):
            await self.refused(name, "twice", "another", cables=[
                {"designator": name, **AT}, {"designator": name, **AT, "x1": 2100}])

    async def test_under_its_new_name(self):
        rename = {"designator_updates": [{"unique_id": "OTHERUID", "designator": "C2"}]}
        self.saved(second("C1", 123))
        await self.wire(cables=[{"designator": "C2", "part_number": "P-2"}, {"designator": "C1", **AT}], **rename)
        self.assertEqual(self.sent()[1:], [
            "P11PICK|UID|C1UID", "CABLE|2000|3900|2400|4100||C1|||", "P11AREA|OTHERUID||P-2|"])

    async def test_a_removed_one_does_not_count(self):
        self.saved(second("C1", 123))
        await self.wire(cables=[{"designator": "C1", **AT}], remove_objects=[{"unique_id": "C1UID"}])
        self.assertEqual(self.sent()[1:], ["P11PICK|UID|OTHERUID", "CABLE|2000|3900|2400|4100||C1|||"])

    async def test_component_kind(self):
        self.altium_saves(self.cable_sheet(ComponentKind="5"))
        res = await self.wire(cables=[{"designator": "C1", "component_kind": "standard_no_bom"}])
        self.assertEqual(self.sent(), ["P11AREA|C1UID|5||"])
        self.assertTrue(res["success"], res)


class WhichObject(CableSheet):
    """The object an entry goes to does not depend on the order of the entries."""

    HERE = {"x1": 3000, "y1": 3900, "x2": 3400, "y2": 4100}  # C1's rectangle
    MOVED = ["P11PICK|UID|C1UID", "CABLE|2000|3900|2400|4100||C1|||"]

    async def either_way(self, entries, kind="cables", **kwargs):
        """The records of a call and of the same with its entries the other way round,
        each a pick with what follows it, sorted."""
        sent = []
        for items in (entries, entries[::-1]):
            self.assertNotIn("error", await self.wire(**{kind: items}, **kwargs))
            groups: list[list[str]] = []
            for line in self.sent():
                if not groups or line.startswith("P11PICK") or not groups[-1][-1].startswith("P11PICK"):
                    groups.append([])
                groups[-1].append(line)
            sent.append(sorted(groups))
        self.assertEqual(*sent)
        return sent[0]

    async def test_a_new_one_at_the_place_of_one_that_moves_away(self):
        """The new one overwrote it: its name and part went to C1, and no C2 was placed."""
        new = {"designator": "C2", **self.HERE, "part_number": "P-2", "parameters": {"Maker": "Other"}}
        self.assertEqual(await self.either_way([new, {"designator": "C1", **AT}]), sorted([
            self.MOVED, ["P11PICK|NEW", "CABLE|3000|3900|3400|4100||C2||P-2||Maker|Other"]]))
        for off in (0, 0.7, -1):  # a mark off the grid
            entry = {**self.HERE, "x1": 3000 + off}
            self.assertIn(["P11PICK|NEW", f"CABLE|{round(3000 + off)}|3900|3400|4100|||||"],
                          await self.either_way([entry, {"unique_id": "C1UID", **AT}]))

    async def test_a_new_one_at_the_place_of_one_that_gets_data(self):
        got = await self.either_way([{"designator": "C2", **self.HERE}, {"designator": "C1", "part_number": "P-3"}])
        self.assertEqual(got, sorted([["P11PICK|NEW", "CABLE|3000|3900|3400|4100||C2|||"], ["P11AREA|C1UID||P-3|"]]))

    async def test_a_new_one_at_the_place_of_the_first_of_another(self):
        got = await self.either_way([{"designator": "C2", **self.HERE}, {"designator": "C1", **AT, "another": True}])
        self.assertIn(["P11PICK|NEW", "CABLE|3000|3900|3400|4100||C2|||"], got)

    async def test_a_new_one_at_the_place_of_one_renamed_in_the_call(self):
        await self.wire(cables=[{"designator": "C2", **self.HERE}],
                        designator_updates=[{"unique_id": "C1UID", "designator": "C7"}])
        self.assertEqual(self.sent()[1:], ["P11PICK|NEW", "CABLE|3000|3900|3400|4100||C2|||"])

    async def test_twists_and_shields(self):
        for kind, record, name, new, moved in (
            ("twists", "TWIST", "TW1", "|N", "|TW1"), ("shields", "SHIELD", "SH1", "|0|N", "||SH1")):
            x = {"TW1": 2000, "SH1": 4000}[name]
            with self.subTest(kind=kind):
                got = await self.either_way([{"designator": "N", **AT, "x1": x, "x2": x + 400},
                                             {"designator": name, **AT, "x1": 2500, "x2": 2900}], kind)
                self.assertEqual(got, sorted([
                    ["P11PICK|NEW", f"{record}|{x}|3900|{x + 400}|4100|{new}"],
                    [f"P11PICK|UID|{name}UID", f"{record}|2500|3900|2900|4100|{moved}"]]))

    async def test_the_one_at_the_place_is_renamed_when_nothing_else_means_it(self):
        for off in (0, 0.7):
            await self.wire(cables=[{"designator": "C2", **self.HERE, "x1": 3000 + off}])
            self.assertEqual(self.sent(), [
                "P11PICK|UID|C1UID", f"CABLE|{round(3000 + off)}|3900|3400|4100||C2|||"])
        await self.wire(cables=[self.HERE])
        self.assertEqual(self.sent(), ["P11PICK|UID|C1UID", "CABLE|3000|3900|3400|4100||C1|||"])

    async def test_two_new_ones_at_one_place(self):
        """The second overwrote the first."""
        got = await self.either_way([{"designator": "C2", **AT}, {"designator": "C3", **AT}])
        self.assertEqual(got, [["P11PICK|NEW", f"CABLE|2000|3900|2400|4100||{n}|||"] for n in ("C2", "C3")])
        got = await self.either_way([{"designator": "C2", **AT}, {"designator": "C1", **AT}])
        self.assertEqual(got, sorted([self.MOVED, ["P11PICK|NEW", "CABLE|2000|3900|2400|4100||C2|||"]]))

    async def test_two_that_could_mean_the_one_at_their_place(self):
        self.spec.unlink(missing_ok=True)
        await self.refused("C2", "C3", "C1UID", cables=[
            {"designator": "C2", **self.HERE}, {"designator": "C3", **self.HERE}])

    async def refused_either_way(self, *words, cables, **kwargs):
        for items in (cables, cables[::-1]):
            with self.subTest(cables=items):
                self.spec.unlink(missing_ok=True)
                self.bridge.reset_mock()
                await self.refused(*words, cables=items, **kwargs)

    async def test_a_new_name_given_twice(self):
        """The first renamed C1, the second moved it: another was forgotten."""
        await self.refused_either_way("C4", "twice", "another", cables=[
            {"designator": "C4", **self.HERE}, {"designator": "C4", **AT}])
        self.saved(second("C1", 123, 200))  # each at its own place
        got = await self.either_way([{"designator": "C1", **self.HERE}, {"designator": "C1", **AT}])
        self.assertEqual([g[0] for g in got], ["P11PICK|UID|C1UID", "P11PICK|UID|OTHERUID"])

    async def test_a_locked_one_of_another_height_is_not_the_one_at_the_place(self):
        """keep_aspect ignored the height: C1 was renamed and resized."""
        tall = {"designator": "C2", **self.HERE, "y2": 4700, "keep_aspect": True}
        with patch("altium_install.exe_version", return_value=(26, 12, 2, 9)):
            await self.wire(cables=[tall])
            self.assertEqual(self.sent(), ["CABLE|3000|3900|3400|4700||C2|||", "KEEPASPECT|1"])
            # C3 has the rectangle C2 may get when Altium locks it
            await self.either_way([{**tall, **AT, "y2": 4200}, {"designator": "C3", **AT}])
            self.assertEqual(self.lines("P11PICK"), ["P11PICK|NEW"] * 2)
            # an unnamed one Altium made higher is still the same one
            self.saved(lambda s: s.records[s.cable].update({"Corner.Y": "470"}),
                       lambda s: s.records[s.cable + 1].update(Text=""))
            await self.wire(cables=[{**self.HERE, "keep_aspect": True}])
            self.assertEqual(self.sent()[0], "P11PICK|UID|C1UID")

    async def test_the_nearest_height_of_two_of_one_name(self):
        def two(sheet):
            second("C1", 123, 300)(sheet)
            sheet.record("C1UID")["Corner.Y"] = "470"
        self.saved(two)
        with patch("altium_install.exe_version", return_value=(26, 12, 2, 9)):
            for more in ({}, {"another": True}):
                await self.wire(cables=[{"designator": "C1", **self.HERE, "keep_aspect": True, **more}])
                self.assertEqual(self.sent()[0], "P11PICK|UID|OTHERUID")

    async def test_with_marks_copied_in_the_same_call(self):
        """C7 may be one of them: C1 was renamed C7 beside it, or a second C7 placed."""
        source = self.doc.with_name("source.WirDoc")
        write_wirdoc(source, Sheet().finish())
        copy_of = {"source": str(source), "region": [0, 0, 9000, 9000], "include_wiring": True}
        new, moved = {"designator": "C7", **self.HERE}, {"designator": "C1", **AT}
        for cables in ([new], [new, moved], [{"designator": "C7", **AT}, moved], [self.HERE, moved]):
            await self.refused_either_way("copy_objects", "second call", cables=cables, copy_objects=[copy_of])
        await self.wire(cables=[{"designator": "C7", **AT}], copy_objects=[copy_of])
        self.assertEqual(self.sent()[-1], "CABLE|2000|3900|2400|4100||C7|||")
        await self.wire(cables=[new], copy_objects=[{**copy_of, "types": ["wire", "twist"]}])
        self.assertEqual(self.lines("P11PICK"), ["P11PICK|UID|C1UID"])  # no cable among them

    async def test_an_unnamed_one_needs_a_place_of_its_own(self):
        """Two marks were stacked."""
        await self.refused_either_way("twice", cables=[AT, {**AT, "x1": 2001}])
        await self.refused_either_way("C2", "designator", cables=[AT, {"designator": "C2", **AT}])
        await self.refused_either_way("C1", "designator", cables=[self.HERE, {"designator": "C1", "part_number": "P-2"}])

    async def test_not_on_the_saved_sheet(self):
        """The script looks for it: it may be copied in the same call."""
        await self.wire(cables=[{"designator": "C2", **AT}])
        self.assertEqual(self.sent(), ["CABLE|2000|3900|2400|4100||C2|||"])

    async def test_an_unnamed_one_with_a_named_one_at_its_place(self):
        def two(sheet):
            sheet.records[sheet.area("", 123, 300)]["UniqueID"] = "NONAMEUID"
        self.saved(two)
        got = await self.either_way([self.HERE, {"designator": "C1", **self.HERE}])
        self.assertEqual([g[0] for g in got], ["P11PICK|UID|C1UID", "P11PICK|UID|NONAMEUID"])


class Another(CableSheet):
    """A second object of one cable, twist or shield (Altium 24.2+)."""

    MORE = {"designator": "C1", **AT, "another": True}
    NEW = "CABLE|2000|3900|2400|4100||C1||P-1|my.DbLib|" + LAY + "|10"

    async def test_placed_with_the_data_of_the_first(self):
        """Altium prints one BOM line for a designator, with the part of one object."""
        self.altium_saves(self.cable_sheet(second("C1", 123, 200)))
        res = await self.wire(cables=[self.MORE])
        self.assertEqual(self.sent(), ["P11PICK|NEW", self.NEW])
        self.assertFalse(res["success"])  # the second one has no part here

        def equal(sheet):
            second("C1", 123, 200)(sheet)
            sheet.record("OTHERUID").update(self.PART)
        self.saved()
        self.altium_saves(self.cable_sheet(equal))
        res = await self.wire(cables=[self.MORE])
        self.assertTrue(res["success"], res)
        self.assertNotIn("warnings", res)
        self.assertEqual(res["links"]["cables"], [{
            "rect_mils": [2000, 3900, 2400, 4100], "wires": ["W1"], "designator": "C1", "unique_id": "OTHERUID"}])

    async def test_the_same_call_again_updates_it(self):
        self.saved(second("C1", 123, 200))
        await self.wire(cables=[self.MORE])
        self.assertEqual(self.sent(), ["P11PICK|UID|OTHERUID", "CABLE|2000|3900|2400|4100||C1|||"])
        # locked, Altium made it twice as high as wide
        def snapped(sheet):
            second("C1", 123, 200)(sheet)
            sheet.record("OTHERUID")["Corner.Y"] = "470"
        self.saved(snapped)
        with patch("altium_install.exe_version", return_value=(26, 12, 2, 9)):
            await self.wire(cables=[{**self.MORE, "keep_aspect": True}])
        self.assertEqual(self.sent()[0], "P11PICK|UID|OTHERUID")

    async def test_not_saved(self):
        self.altium_saves(self.cable_sheet())
        res = await self.wire(cables=[self.MORE])
        self.assertFalse(res["success"])
        self.assertIn("cable@2000,3900,2400,4100 (links no wire)", res["not_found"])

    async def test_two_objects_of_a_new_cable(self):
        first = {"designator": "C5", **AT, "x1": 1500, "x2": 1900, "part_number": "9", "comment": "NINE"}
        for cables in ([first, {**self.MORE, "designator": "C5"}], [{**self.MORE, "designator": "C5"}, first]):
            await self.wire(cables=cables)
            self.assertEqual(self.sent(), [
                "CABLE|1500|3900|1900|4100||C5|NINE|9|", "P11PICK|NEW", "CABLE|2000|3900|2400|4100||C5|NINE|9|"])

    async def test_the_call_that_placed_two_again(self):
        """It was refused: two have that designator."""
        def placed(sheet):
            for uid, x in (("AUID", 150), ("BUID", 200)):
                sheet.records[sheet.area("C5", 123, x, DesignItemId="9")]["UniqueID"] = uid
        first = {"designator": "C5", **AT, "x1": 1500, "x2": 1900, "part_number": "9"}
        more = {**self.MORE, "designator": "C5"}
        self.saved(placed)
        for cables in ([first, more], [more, first]):
            await self.wire(cables=cables)
            self.assertEqual(self.sent(), ["P11PICK|UID|AUID", "CABLE|1500|3900|1900|4100||C5||9|",
                                           "P11PICK|UID|BUID", "CABLE|2000|3900|2400|4100||C5|||"])
        self.spec.unlink()
        self.bridge.reset_mock()
        await self.refused("C5", "AUID", "BUID", cables=[{**first, "x1": 1600}])  # at neither

    async def test_one_off_the_grid_again(self):
        """Sent back with the corners get_harness_data gives, it was placed once more."""
        def off_grid(sheet):
            second("C1", 123, 200)(sheet)
            sheet.record("OTHERUID").update({"Location.X_Frac": "37000", "Corner.X_Frac": "37000"})
        self.saved(off_grid)
        read = next(c for c in parse_wirdoc(self.doc)["cables"] if c["unique_id"] == "OTHERUID")
        corners = {k: read[k] * 10 for k in ("x1", "y1", "x2", "y2")}
        self.assertNotEqual(corners["x1"], int(corners["x1"]))
        for entry in ({"another": True}, {}):
            res = await self.wire(cables=[{"designator": "C1", **corners, **entry}])
            self.assertEqual(self.lines("P11PICK"), ["P11PICK|UID|OTHERUID"])
            self.assertEqual(res["links"]["cables"][0]["wires"], ["W1"])

    async def test_the_first_one_moved_away_from_there(self):
        here = {"x1": 3000, "y1": 3900, "x2": 3400, "y2": 4100}
        await self.wire(cables=[{"designator": "C1", **AT}, {**self.MORE, **here}])
        self.assertEqual([r.split("|")[:2] for r in self.sent()],
                         [["P11PICK", "UID"], ["CABLE", "2000"], ["P11PICK", "NEW"], ["CABLE", "3000"]])

    async def test_another_part_is_refused(self):
        await self.refused("C1", "P-1", "BOM", cables=[{**self.MORE, "part_number": "P-2"}])
        await self.wire(cables=[{**self.MORE, "part_number": "P-2"}, {"designator": "C1", "part_number": "P-2"}])
        self.assertEqual(self.sent(), ["P11PICK|NEW", self.NEW.replace("P-1", "P-2"), "P11AREA|C1UID||P-2|"])

    async def test_refusals(self):
        for words, entry in (
            (("C1", "another", "x1"), {"designator": "C1", "another": True, "part_number": "P-1"}),
            (("another", "designator"), {**AT, "another": True}),
            (("C1", "another", "unique_id"), {**self.MORE, "unique_id": "C1UID"}),
            (("C1", "another", "true or false"), {**self.MORE, "another": "yes"}),
        ):
            with self.subTest(entry=entry):
                await self.refused(*words, cables=[entry])
        await self.refused("C1", "twice", cables=[self.MORE, self.MORE])

    async def test_twists_and_shields(self):
        self.before(lambda s: s.records[s.shield].update(
            DesignItemId="BRAID-6", SourceLibraryName="my.DbLib", ComponentKind="5"))
        await self.wire(twists=[{"designator": "TW1", **AT, "x1": 2900, "x2": 3300, "another": True}],
                        shields=[{"designator": "SH1", **AT, "another": True, "style": "with_connection"}])
        self.assertEqual(self.sent(), [
            "P11PICK|NEW", "TWIST|2900|3900|3300|4100||TW1", f"P11AREA|||||{LAY}|10",
            "P11PICK|NEW", "SHIELD|2000|3900|2400|4100||1|SH1", f"P11AREA||5|BRAID-6|my.DbLib|{LAY}|10"])
        self.before(second("SH1", 117, 200))
        self.altium_saves(Sheet())
        await self.wire(shields=[{"designator": "SH1", **AT, "another": True}])
        self.assertEqual(self.sent(), ["P11PICK|UID|OTHERUID", "SHIELD|2000|3900|2400|4100|||SH1"])


class LengthUnit(PlacementTestCase):
    def sheet(self, **fields):
        sheet = Sheet()
        sheet.add(RECORD=104, **fields)
        return sheet

    async def test_set_and_read_back(self):
        self.altium_saves(self.sheet(HarnessLengthUnit=1))
        res = await self.wire(length_unit=" CM ")
        self.assertEqual(self.sent(), ["P11DOC|1"])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["length_unit"], "cm")

    async def test_not_saved(self):
        self.altium_saves(self.sheet())
        res = await self.wire(length_unit="in")
        self.assertFalse(res["success"])
        self.assertIn("length_unit (mm, asked in)", res["not_found"])

    async def test_read(self):
        for unit, name in ((None, "mm"), (0, "mm"), (1, "cm"), (2, "m"), (3, "in"), (4, "ft")):
            write_wirdoc(self.doc, self.sheet(**({} if unit is None else {"HarnessLengthUnit": unit})).finish())
            self.assertEqual(parse_wirdoc(self.doc)["length_unit"], name)
            read = json.loads(await harness_tools.get_harness_data(None, str(self.doc)))
            self.assertEqual(read["length_unit"], name)

    async def test_a_schematic_has_none(self):
        doc = self.doc.with_suffix(".SchDoc")
        write_wirdoc(doc, self.sheet().finish())
        self.assertNotIn("length_unit", parse_wirdoc(doc))

    async def test_refusals(self):
        await self.refused("length_unit", "mm", "yard", length_unit="yard")
        self.doc = self.doc.with_suffix(".SchDoc")
        self.doc.write_bytes(b"")
        await self.refused("length_unit", ".WirDoc", length_unit="mm")


class LibrarySync(CableSheet):
    """sync_harness_library sent rounded corners by name."""

    async def sync_cables(self):
        self.library(cables="PartNumber,Maker,Comment,Designator\nP-1,Acme,FOUR CORE,C?\n")
        return json.loads(await harness_tools.sync_harness_library(
            None, document_path=str(self.doc), dblib_path=str(self.dir / "my.DbLib"),
            wires=False, cavities=False, connectors=False))

    def with_texts(self, *uids):
        def change(sheet):
            for uid in uids:
                idx = sheet.records.index(sheet.record(uid))
                for name, text in (("PartNumber", "P-1"), ("Maker", "Acme"), ("Comment", "FOUR CORE")):
                    sheet.add(RECORD=41, OwnerIndex=idx, Name=name, Text=text)
        return change

    async def test_each_cable_by_its_own_id_in_its_place(self):
        def cables(sheet):
            second("C1", 123)(sheet)
            sheet.record("OTHERUID").update(self.PART)
            idx = sheet.area("", 123, 250, **self.PART)
            sheet.records[idx].update({"UniqueID": "NONAMEUID", "Location.X_Frac": "37000"})
        self.saved(cables)
        uids = ("NONAMEUID", "C1UID", "OTHERUID")
        self.altium_saves(self.cable_sheet(cables, self.with_texts(*uids)))
        res = await self.sync_cables()
        self.assertEqual(self.sent(), [
            line for uid in uids for line in (
                f"P11AREA|{uid}||P-1|my.DbLib|PartNumber|P-1|Maker|Acme", f"P11COMMENT|{uid}|FOUR CORE")
        ] + ["RELINK"])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["cables_synced_count"], 3)

    async def test_one_without_a_unique_id_is_named(self):
        self.saved(lambda s: s.records[s.cable].pop("UniqueID"))
        res = await self.sync_cables()
        self.assertFalse(res["success"])
        self.assertIn("unique id", res["unresolved"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
