"""add_harness_wiring: strip and pull-off lengths given by name and unit, on a
crimp, on an empty cavity and on a no-connect."""

import copy
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_fixture import ConnectedSheet, write_wirdoc
from test_wiring_library_sync import DONE, WiringTestCase

UNIT_PAS = Path(__file__).resolve().parents[1] / "AltiumScript" / "harness_wiring.pas"

STRIP, PULL = "StripLength", "PullOffLength"


def sheet_records(**lengths):
    """P3.1 with a crimp, P3.2 empty, P3.3 with a seal, no-connects NC1, NC2 and
    two named NC3. lengths: crimp / pin / seal / nc1 = {parameter: text}."""
    s = ConnectedSheet()
    s.cavity(s.pins["P3.1"], "TERM-A", "CAV1")
    s.cavity(s.pins["P3.3"], "SEAL-A", "CAV3")
    container = next(r for r in s.records
                     if r["RECORD"] == "131" and r["OwnerIndex"] == str(s.pins["P3.3"]))
    container["AssociatedObjectType"] = "1"
    owners = {
        "crimp": max(i for i, r in enumerate(s.records) if r.get("UniqueID") == "CAV1"),
        "pin": s.pins["P3.2"],
        "seal": s.pins["P3.3"],
        "nc1": s.no_connect("NC1", 300, 200),
    }
    s.no_connect("NC2", 300, 150)
    for x in (340, 360):
        s.records[s.no_connect("NC3", x, 200)]["UniqueID"] = f"NC3AT{x}"
    for owner, values in lengths.items():
        for name, text in values.items():
            s.add(RECORD=41, OwnerIndex=owners[owner], Name=name, Text=text, IsHidden="T")
    return s.finish()


class LengthTestCase(WiringTestCase):
    def setUp(self):
        super().setUp()
        write_wirdoc(self.doc, sheet_records())
        self.bridge.side_effect = lambda *_: copy.deepcopy(DONE)  # the tool adds to it

    def altium_saves(self, **lengths):
        """The bridge answers and leaves a file with these lengths."""
        def run(*_):
            write_wirdoc(self.doc, sheet_records(**lengths))
            return {"success": True, "result": dict(DONE["result"])}
        self.bridge.side_effect = run

    def sent(self):
        return self.lines("P11LENGTH")

    async def refused(self, *words, **kwargs):
        res = await self.wire(**kwargs)
        self.assertFalse(res["success"], res)
        for word in words:
            self.assertIn(word, res["error"])
        self.bridge.assert_not_called()


class Units(LengthTestCase):
    async def test_each_unit_is_exact(self):
        cases = {
            4: "1574803", 5: "1968504", "5 mm": "1968504", "5mm": "1968504", 0.5: "196850",
            "200 mil": "2000000", "0.2 in": "2000000", "0.2 IN": "2000000", 25.4: "10000000",
            0: "0", "7": "2755906",
        }
        for value, raw in cases.items():
            with self.subTest(value=value):
                await self.wire(cavity_crimps=[
                    {"connector": "P3", "pin": "1", "terminal": "T-1", "strip_length": value}])
                self.assertEqual(self.lines("CAVITYPART"),
                                 [f"CAVITYPART|P3|1|0|T-1||||StripLength|{raw}"])

    async def test_no_length(self):
        for value in ("4 cm", "4 ft", "abc", "", "mm", -1, "-1 mm", True, float("nan"),
                      float("inf"), "1e3 mm", 6000, [4]):
            with self.subTest(value=value):
                await self.refused("P3.1", "strip_length", "mil", cavity_crimps=[
                    {"connector": "P3", "pin": "1", "terminal": "T-1", "strip_length": value}])


class OnCrimpsBeingPlaced(LengthTestCase):
    async def test_a_crimp_of_cavity_parts_takes_both(self):
        self.altium_saves(crimp={STRIP: "1574803", PULL: "2000000"})
        res = await self.wire(cavity_parts=[{
            "connector": "P3", "pin": "1", "part_number": "TERM-A", "strip_length": 4,
            "pull_off_length": "0.2 in", "parameters": {"Finish": "Tin"}}])
        self.assertEqual(self.lines("CAVITYPART"), [
            "CAVITYPART|P3|1|0|TERM-A||||Finish|Tin|StripLength|1574803|PullOffLength|2000000"])
        self.assertEqual(self.sent(), [])  # the way that already works
        self.assertTrue(res["success"], res)
        self.assertEqual(res["termination_lengths"], {"P3.1": {
            "strip_length": {"raw": 1574803, "mm": 4.0},
            "pull_off_length": {"raw": 2000000, "mm": 5.08}}})

    async def test_null_drops_the_length_the_cavity_had(self):
        self.altium_saves()
        res = await self.wire(cavity_parts=[
            {"connector": "P3", "pin": "1", "part_number": "TERM-A", "strip_length": None}])
        self.assertTrue(res["success"], res)
        # before the crimp is replaced: the script would carry the old one over
        kinds = [r for r in self.spec.read_text(encoding="utf-8-sig").splitlines()
                 if r.startswith(("P11LENGTH", "CAVITYPART"))]
        self.assertEqual(kinds, ["P11LENGTH|CAVITY|P3|1|StripLength|", "CAVITYPART|P3|1|0|TERM-A|||"])
        self.assertEqual(res["termination_lengths"], {"P3.1": {"strip_length": None}})

    async def test_two_crimps_in_one_cavity_share_it(self):
        await self.wire(cavity_crimps=[
            {"connector": "P3", "pin": "1", "terminal": "A"},
            {"connector": "p3", "pin": "1", "terminal": "B", "strip_length": 4}])
        self.assertEqual(self.lines("CAVITYPART"), [
            "CAVITYPART|P3|1|0|A||||StripLength|1574803",
            "CAVITYPART|p3|1|0|B||||StripLength|1574803"])

    async def test_raw_and_named_together(self):
        crimp = {"connector": "P3", "pin": "1", "terminal": "A"}
        raw = {**crimp, "parameters": {"striplength": 1574803}}
        for named in (4, None):
            await self.refused("P3.1", "StripLength", cavity_crimps=[{**raw, "strip_length": named}])
            await self.refused("P3.1", "StripLength", cavity_crimps=[raw], termination_lengths=[
                {"connector": "P3", "pin": "1", "strip_length": named}])
        # the other length is a different value
        res = await self.wire(cavity_crimps=[{**raw, "pull_off_length": 4}])
        self.assertNotIn("error", res)

    async def test_two_values_for_one_cavity(self):
        await self.refused("P3.1", "strip_length", cavity_crimps=[
            {"connector": "P3", "pin": "1", "terminal": "A", "strip_length": 4},
            {"connector": "P3", "pin": "1", "terminal": "B", "strip_length": 5}])

    async def test_only_a_crimp_has_lengths(self):
        await self.refused("P3.3", "crimp", cavity_parts=[{
            "connector": "P3", "pin": "3", "type": "seal", "part_number": "S", "strip_length": 4}])
        for entry in ({"cavity_crimps": [{"connector": "P3", "pin": "1", "strip_length": 4}]},
                      {"cavity_parts": [{"connector": "P3", "pin": "1", "part_number": "",
                                         "strip_length": 4}]}):
            await self.refused("P3.1", "termination_lengths", **entry)


class OnWhatIsThere(LengthTestCase):
    async def test_crimp_pin_and_no_connect(self):
        self.altium_saves(crimp={STRIP: "1574803"}, pin={PULL: "2000000"}, nc1={STRIP: "1968504"})
        res = await self.wire(termination_lengths=[
            {"connector": "P3", "pin": "1", "strip_length": 4},
            {"connector": "P3", "pin": 2, "pull_off_length": "200 mil"},
            {"no_connect": "NC1", "strip_length": "5 mm"}])
        self.assertEqual(self.sent(), [
            "P11LENGTH|CAVITY|P3|1|StripLength|1574803",
            "P11LENGTH|CAVITY|P3|2|PullOffLength|2000000",
            "P11LENGTH|NCUID|NC1UID|StripLength|1968504"])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["termination_lengths"], {
            "P3.1": {"strip_length": {"raw": 1574803, "mm": 4.0}},
            "P3.2": {"pull_off_length": {"raw": 2000000, "mm": 5.08}},
            "NC1": {"strip_length": {"raw": 1968504, "mm": 5.0}}})
        self.assertNotIn("warnings", res)

    async def test_null_removes(self):
        write_wirdoc(self.doc, sheet_records(nc1={STRIP: "1"}))
        self.altium_saves()
        res = await self.wire(termination_lengths=[{"no_connect": "nc1", "strip_length": None}])
        self.assertEqual(self.sent(), ["P11LENGTH|NCUID|NC1UID|StripLength|"])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["termination_lengths"], {"nc1": {"strip_length": None}})

    async def test_a_value_not_in_the_saved_file_is_a_failure(self):
        cases = (
            ({"connector": "P3", "pin": "1", "strip_length": 4}, {"crimp": {STRIP: "1574804"}}),
            ({"connector": "P3", "pin": "1", "strip_length": 4}, {"crimp": {PULL: "1574803"}}),
            ({"connector": "P3", "pin": "2", "strip_length": None}, {"pin": {STRIP: "5"}}),
            ({"no_connect": "NC1", "strip_length": 4}, {}),
        )
        for entry, saved in cases:
            with self.subTest(entry=entry, saved=saved):
                write_wirdoc(self.doc, sheet_records())
                self.altium_saves(**saved)
                res = await self.wire(termination_lengths=[entry])
                self.assertFalse(res["success"])
                where = entry.get("no_connect") or f"P3.{entry['pin']}"
                self.assertEqual(res["not_found"], [f"strip_length:{where}"])

    async def test_nothing_is_claimed_when_the_document_was_not_saved(self):
        self.bridge.side_effect = None
        self.bridge.return_value = {"success": True, "result": {"success": False, "saved": False}}
        res = await self.wire(termination_lengths=[{"no_connect": "NC1", "strip_length": 4}])
        self.assertNotIn("termination_lengths", res)

    async def test_an_unreadable_saved_file_is_a_failure(self):
        def run(*_):
            self.doc.write_bytes(b"")
            return {"success": True, "result": dict(DONE["result"])}
        self.bridge.side_effect = run
        res = await self.wire(termination_lengths=[{"no_connect": "NC1", "strip_length": 4}])
        self.assertFalse(res["success"])

    async def test_a_cavity_with_a_seal_only(self):
        self.altium_saves(seal={STRIP: "1574803"})
        res = await self.wire(termination_lengths=[{"connector": "P3", "pin": "3", "strip_length": 4}])
        self.assertTrue(res["success"], res)
        self.assertIn("P3.3", res["warnings"][0])
        self.assertIn("no crimp", res["warnings"][0])

    async def test_no_connect_by_name_must_be_the_only_one(self):
        await self.refused("NC3", "NC3AT340", "NC3AT360", termination_lengths=[
            {"no_connect": "NC3", "strip_length": 4}])
        await self.refused("NC9", termination_lengths=[{"no_connect": "NC9", "strip_length": 4}])
        await self.refused("NOSUCH", termination_lengths=[{"unique_id": "NOSUCH", "strip_length": 4}])
        await self.wire(termination_lengths=[{"unique_id": "NC3AT360", "strip_length": 4}])
        self.assertEqual(self.sent(), ["P11LENGTH|NCUID|NC3AT360|StripLength|1574803"])

    async def test_entries_that_say_nothing_clear(self):
        for entry in (
            {"strip_length": 4},
            {"connector": "P3", "strip_length": 4},
            {"connector": "P3", "pin": "1", "no_connect": "NC1", "strip_length": 4},
            {"no_connect": "NC1", "unique_id": "NC1UID", "strip_length": 4},
            {"connector": "P3", "pin": "1"},
            {"no_connect": "NC1", "strip_lenght": 4, "pull_off_length": 4},
            "NC1",
        ):
            with self.subTest(entry=entry):
                await self.refused("termination_lengths", termination_lengths=[entry])


class OnNewNoConnects(LengthTestCase):
    async def test_after_it_is_placed(self):
        self.altium_saves(nc1={STRIP: "1574803"})
        s = ConnectedSheet()
        write_wirdoc(self.doc, s.finish())  # NC1 is not there yet
        res = await self.wire(no_connects=[
            {"x": 3000, "y": 2000, "name": "NC1", "strip_length": 4, "pull_off_length": None}])
        spec = self.spec.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(spec[1:], ["NOCONNECT|3000|2000|NC1|0",
                                    "P11LENGTH|NCAT|3000|2000|NC1|StripLength|1574803"])
        self.assertTrue(res["success"], res)
        self.assertEqual(res["termination_lengths"], {"NC1": {
            "strip_length": {"raw": 1574803, "mm": 4.0}, "pull_off_length": None}})


class WithOtherChangesOfTheCall(LengthTestCase):
    """Renames come first in the script, then removals, then copies and new parts."""

    NC1 = {"no_connect": "NC1", "strip_length": 4}
    PIN = {"connector": "P3", "pin": "2", "strip_length": 4}

    async def test_a_no_connect_the_call_removes(self):
        for how in ({"clear_existing": True},
                    {"remove_objects": [{"type": "no_connect", "designator": "nc1"}]},
                    {"remove_objects": [{"unique_id": "NC1UID"}]}):
            with self.subTest(how):
                await self.refused("NC1", "removes", termination_lengths=[self.NC1], **how)
                await self.refused("NC1UID", "removes", termination_lengths=[
                    {"unique_id": "NC1UID", "strip_length": None}], **how)

    async def test_the_other_of_two_equal_names_is_left(self):
        res = await self.wire(termination_lengths=[{"no_connect": "NC3", "strip_length": 4}],
                              remove_objects=[{"unique_id": "NC3AT340"}])
        self.assertNotIn("error", res)
        self.assertEqual(self.sent(), ["P11LENGTH|NCUID|NC3AT360|StripLength|1574803"])

    async def test_a_connector_the_call_removes(self):
        gone = {"remove_objects": [{"type": "connector", "designator": "P3"}]}
        await self.refused("P3.2", "removes", termination_lengths=[self.PIN], **gone)
        await self.refused("P3.2", "removes", cavity_crimps=[{**self.PIN, "terminal": "T"}], **gone)
        self.assertNotIn("error", await self.wire(termination_lengths=[
            {**self.PIN, "connector": "J3"}], **gone))

    async def test_a_connector_placed_again_under_that_name(self):
        gone = [{"type": "connector", "designator": "P3"}]
        with patch("harness_tools._new_connector_lines", return_value=["NEWCONNECTOR|P3"]):
            res = await self.wire(termination_lengths=[self.PIN], remove_objects=gone,
                                  new_connectors=[{"designator": "p3", "part_number": "C"}])
        self.assertNotIn("error", res)
        res = await self.wire(termination_lengths=[self.PIN], remove_objects=gone, copy_objects=[
            {"source": "other.WirDoc", "region": [0, 0, 10, 10], "designators": {"X1": "P3"}}])
        self.assertNotIn("error", res)

    async def test_an_emptied_cavity_keeps_the_length_on_its_pin(self):
        empty = {"connector": "P3", "pin": "2", "part_number": ""}
        self.altium_saves(pin={STRIP: "1574803"})
        res = await self.wire(cavity_parts=[empty], termination_lengths=[self.PIN])
        self.assertTrue(res["success"], res)
        kinds = [r.split("|")[0] for r in self.spec.read_text(encoding="utf-8-sig").splitlines()]
        self.assertEqual(kinds[1:], ["CAVITYPART", "P11LENGTH"])

    async def test_targets_take_their_new_names(self):
        renames = [{"unique_id": "P3UID", "designator": "P9"}, {"unique_id": "NC1UID", "designator": "NC8"}]
        await self.wire(designator_updates=renames, termination_lengths=[
            {**self.PIN, "connector": "P9"}, {**self.NC1, "no_connect": "NC8"}])
        self.assertEqual(self.sent(), ["P11LENGTH|CAVITY|P9|2|StripLength|1574803",
                                       "P11LENGTH|NCUID|NC1UID|StripLength|1574803"])

    async def test_an_old_name_is_refused(self):
        renames = [{"unique_id": "P3UID", "designator": "P9"}, {"unique_id": "NC1UID", "designator": "NC8"}]
        await self.refused("P3.2", "P9", designator_updates=renames, termination_lengths=[self.PIN])
        await self.refused("P3.2", "P9", designator_updates=renames,
                           cavity_crimps=[{**self.PIN, "terminal": "T"}])
        await self.refused("NC1", "NC8", designator_updates=renames, termination_lengths=[self.NC1])

    async def test_swapped_names(self):
        await self.wire(designator_updates=[{"unique_id": "NC1UID", "designator": "NC2"},
                                            {"unique_id": "NC2UID", "designator": "NC1"}],
                        termination_lengths=[self.NC1])
        self.assertEqual(self.sent(), ["P11LENGTH|NCUID|NC2UID|StripLength|1574803"])

    async def test_a_showing_or_hiding_update_renames_nothing(self):
        res = await self.wire(designator_updates=[{"unique_id": "NC2UID", "designator": "NC2", "show_name": True}],
                              termination_lengths=[self.NC1])
        self.assertNotIn("error", res)

    async def test_two_new_no_connects_that_cannot_be_told_apart(self):
        new = {"x": 5000, "y": 2000, "name": "NC7"}
        await self.refused("NC7", "5000", no_connects=[{**new, "strip_length": 4}, new])
        await self.refused("NC1", "3000", no_connects=[
            {"x": 3000, "y": 2000, "name": "NC1", "strip_length": 4}])  # one is there already
        res = await self.wire(no_connects=[{**new, "strip_length": 4}, {**new, "x": 5100}])
        self.assertNotIn("error", res)
        res = await self.wire(no_connects=[new, new])  # as before
        self.assertNotIn("error", res)


class WithoutLengths(LengthTestCase):
    async def test_the_request_is_the_one_sent_before(self):
        await self.wire(
            no_connects=[{"x": 3000, "y": 2000}],
            cavity_crimps=[{"connector": "P3", "pin": "1", "terminal": "T", "parameters": {
                "StripLength": 5, "Finish": "Tin"}}, {"connector": "P3", "pin": "2"}],
            cavity_parts=[{"connector": "P3", "pin": "3", "type": "seal", "part_number": "S"},
                          {"connector": "P3", "pin": "4", "part_number": ""}],
            wire_breaks=[{"x": 1, "y": 2}],
        )
        self.assertEqual(self.spec.read_text(encoding="utf-8-sig").splitlines()[1:], [
            "NOCONNECT|3000|2000|NC1|0",
            "CAVITYPART|P3|1|0|T||||StripLength|5|Finish|Tin",
            "CAVITYPART|P3|3|1|S|||",
            "CAVITYPART|P3|4|0||||",
            "WIREBREAK|1|2",
        ])

    def test_the_script_runs_its_old_lines(self):
        """The new records are the last branches of the chain, and nothing outside
        them calls the new functions, but for the object a P11PICK names."""
        code = UNIT_PAS.read_bytes().decode("latin-1")
        self.assertNotIn("\n", code.replace("\r\n", ""))
        kinds = re.findall(r"if \(Kind = '(\w+)'\)", code)
        self.assertEqual(kinds[-8:], ["P11LENGTH", "P11TAP", "P11TURN", "P11CONNKIND", "P11AREA",
                                      "P11PICK", "P11COMMENT", "P11DOC"])
        self.assertEqual(kinds.count("P11LENGTH"), 1)
        main = code[code.index("function ExecuteAddHarnessWiring"):]
        branch = main.index("(Kind = 'P11LENGTH')")
        picked = """if (PickMode = 'UID') then\r\n                    Obj := P11FindArea("""
        old = re.sub(r"//.*", "", main[:branch])
        self.assertEqual(old.count(picked), 1)
        self.assertNotIn("P11", old.replace(picked, ""))
        self.assertNotIn("P11", main[main.index("PostProcess(TargetDoc"):])


if __name__ == "__main__":
    unittest.main()
