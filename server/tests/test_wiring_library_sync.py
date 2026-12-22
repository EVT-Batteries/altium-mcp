"""add_harness_wiring / sync_harness_library: strip and pull-off lengths of
crimps, libraries with mapped fields, and what a failed save reports."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import harness_tools
import main
from altium_files import read_altium_text
from csv_dblib import load_dblib
from harness_wire_side import wire_sides_for
from test_csv_dblib import LINKS, field_map

DONE = {"success": True, "result": {"success": True, "saved": True}}


class WiringTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.spec = self.dir / "spec.txt"
        self.bridge = AsyncMock(return_value=DONE)
        for patcher in (
            patch("main.altium_bridge._execute_command_locked", self.bridge),
            patch("harness_tools.HARNESS_SPEC_FILE", self.spec),
            patch("main.BRIDGE_LOCK_FILE", self.dir / "bridge.lock"),
            patch.object(main.altium_bridge, "ensure_paths", AsyncMock(return_value=None)),
            patch("main.sandbox.altium_hung", return_value=False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.doc = self.dir / "h.WirDoc"
        self.doc.write_bytes(b"")

    def lines(self, kind):
        return [r for r in read_altium_text(self.spec).splitlines() if r.startswith(kind + "|")]

    async def wire(self, **kwargs):
        return json.loads(await harness_tools.add_harness_wiring(
            None, document_path=str(self.doc), **kwargs))

    def library(self, *maps, **tables):
        text = LINKS
        for n, (name, rows) in enumerate(tables.items(), 1):
            (self.dir / f"{name}.csv").write_text(rows, encoding="utf-8")
            text += f"[Table{n}]\nTableName={name}.csv\nEnabled=True\n"
        for n, options in enumerate(maps, 1):
            text += f"[FieldMap{n}]\nOptions={options}\n"
        (self.dir / "my.DbLib").write_text(text, encoding="utf-8")

    async def sync(self, sheet, **kwargs):
        with patch("harness_tools.parse_wirdoc", return_value=sheet):
            return json.loads(await harness_tools.sync_harness_library(
                None, document_path=str(self.doc), dblib_path=str(self.dir / "my.DbLib"), **kwargs))


def crimped(part_number, **parameters):
    return {"connectors": [{"designator": "P1", "parameters": {}, "pins": [{
        "designator": "1",
        "cavity_parts": [{"type": "crimp", "part_number": part_number, "parameters": parameters}],
    }]}]}


class CrimpLengths(WiringTestCase):
    async def test_given_lengths_are_internal_unit_integers(self):
        for value in (1968504, "1968504", 1968504.0):
            await self.wire(cavity_crimps=[{
                "connector": "P1", "pin": "1", "terminal": "T-1", "parameters": {"StripLength": value}}])
            self.assertEqual(self.lines("CAVITYPART"), ["CAVITYPART|P1|1|0|T-1||||StripLength|1968504"])

    async def test_text_length_is_refused_before_altium(self):
        for name, value in (("StripLength", "4mm"), ("pullofflength", "0.2 in"),
                            ("PullOffLength", 1.5), ("StripLength", -1), ("StripLength", 2**31)):
            with self.subTest(value=value):
                res = await self.wire(cavity_parts=[{
                    "connector": "P1", "pin": "1", "part_number": "T-1", "parameters": {name: value}}])
                self.assertFalse(res["success"])
                self.assertIn("P1.1", res["error"])
                self.assertIn("10000", res["error"])
        self.bridge.assert_not_called()

    async def test_only_crimps_are_checked(self):
        await self.wire(cavity_parts=[{"connector": "P1", "pin": "1", "type": "seal",
                                       "part_number": "S-1", "parameters": {"StripLength": "4mm"}}])
        self.assertEqual(self.lines("CAVITYPART"), ["CAVITYPART|P1|1|1|S-1||||StripLength|4mm"])

    async def test_sync_leaves_the_lengths_of_the_placed_crimp_to_altium(self):
        """The script carries them over from the crimp in memory (an unsaved
        change included): the saved file's values are not sent as if supplied."""
        self.library(parts="PartNumber,Maker\nT-1,Acme\nT-2,Acme\n")
        sheet = crimped("T-1", StripLength="1968504", PullOffLength="bad", Finish="Tin")
        await self.sync(sheet)
        self.assertEqual(self.lines("CAVITYPART"), [
            "CAVITYPART|P1|1|0|T-1|my.DbLib|parts.csv||PartNumber|T-1|Maker|Acme|Finish|Tin"])

    async def test_lengths_are_never_stale(self):
        self.library(parts="PartNumber,Maker\nT-1,Acme\n")
        for delete in (None, True, ["StripLength", "PullOffLength"]):
            with self.subTest(delete=delete):
                res = await self.sync(crimped("T-1", StripLength="1968504", PullOffLength="7", Old="x"),
                                      delete_stale_parameters=delete)
                named = {**res["stale_parameters"], **res["stale_parameters_deleted"]}
                self.assertEqual(list(named), ["Old"])

    async def test_library_length_column(self):
        self.library(parts="PartNumber,StripLength,PullOffLength\nT-1,4 mm,787402\n")
        res = await self.sync(crimped("T-1"))
        self.assertTrue(res["success"])
        self.assertEqual(self.lines("CAVITYPART"), [
            "CAVITYPART|P1|1|0|T-1|my.DbLib|parts.csv||PartNumber|T-1|PullOffLength|787402"])
        self.assertTrue(any("StripLength" in w and "4 mm" in w for w in res["warnings"]))


class MappedLibrary(WiringTestCase):
    async def test_wire_of_a_library_with_mapped_fields(self):
        self.library(
            field_map("MPN", "Maker Part", key=True, table="wires.csv"),
            field_map("Jacket", "Color", table="wires.csv"),
            field_map("Stripe", "Secondary Color", table="wires.csv"),
            field_map("Size", "Wire Gauge", table="wires.csv"),
            field_map("Buyer", "", table="wires.csv"),
            wires="PartNumber,MPN,Jacket,Stripe,Size,Buyer,Rating\n"
                  "HOUSE-1,WB-22,Black,White,22 AWG,Kim,600V\n",
        )
        sheet = {"wires": [
            {"designator": "W1", "parameters": {"Gauge": "22 AWG", "Color": "Black"}},
            {"designator": "W2", "parameters": {
                "PartNumber": "HOUSE-1", "Maker Part": "WB-22", "Rating": "300V", "Buyer": "Lee"}},
        ]}
        res = await self.sync(sheet, delete_stale_parameters=None)
        self.assertEqual(res["unresolved"], [])
        for des in ("W1", "W2"):
            sent = dict(r.split("|")[2:4] for r in self.lines(f"UPDATE_WIREPARAM|{des}"))
            self.assertEqual(sent, {
                "PartNumber": "HOUSE-1", "Maker Part": "WB-22", "Color": "Black",
                "Secondary Color": "White", "Wire Gauge": "22 AWG", "Rating": "600V",
                "Design Item Id": "WB-22", "Source Table": "wires.csv", "Source Library": "my.DbLib"})
        self.assertEqual(self.lines("WIRECOLOR"), ["WIRECOLOR|W1|0|16777215", "WIRECOLOR|W2|0|16777215"])
        # a parameter of an excluded column's name is reported, never removed
        self.assertEqual(res["stale_parameters"], {"Buyer": ["W2"]})
        self.assertEqual(self.lines("DELETE_WIREPARAM"), [])

    async def test_connector_matched_by_the_key_parameter(self):
        self.library(
            field_map("MPN", "Maker Part", key=True, table="conns.csv"),
            field_map("Temp", "Max Temperature", table="conns.csv"),
            conns="PartNumber,MPN,Temp\nHOUSE-7,CONN-4P,125\n",
        )
        res = await self.sync({"connectors": [{"designator": "P1", "pins": [], "parameters": {
            "PartNumber": "HOUSE-7", "Maker Part": "CONN-4P", "Max Temperature": "105"}}]})
        self.assertEqual(res["unresolved"], [])
        self.assertEqual(self.lines("UPDATE_COMPPARAM"), ["UPDATE_COMPPARAM|P1|Max Temperature|125"])

    async def test_partnumber_wins_over_a_key_of_another_table(self):
        """The part's MPN is the key of an unrelated row in another table."""
        self.library(
            field_map("MPN", "MPN", key=True, table="c.csv"),
            a="PartNumber,MPN,Rating\nH1,X-1,300V\n", c="MPN,Rating\nX-1,OTHER\n",
        )
        placed = {"PartNumber": "H1", "MPN": "X-1", "Rating": "1"}
        await self.sync({
            "wires": [{"designator": "W1", "parameters": {**placed, "Source Table": "a.csv"}}],
            "connectors": [{"designator": "P1", "pins": [], "parameters": placed}],
        })
        self.assertIn("UPDATE_WIREPARAM|W1|Design Item Id|H1", self.lines("UPDATE_WIREPARAM"))
        self.assertIn("UPDATE_WIREPARAM|W1|Source Table|a.csv", self.lines("UPDATE_WIREPARAM"))
        self.assertEqual(self.lines("UPDATE_COMPPARAM"), ["UPDATE_COMPPARAM|P1|Rating|300V"])

    async def test_changed_partnumber_of_an_unmapped_library(self):
        self.library(w="MPN,Rating\nOLD,300V\nNEW,600V\n")
        await self.sync({"wires": [{"designator": "W1", "parameters": {
            "PartNumber": "NEW", "MPN": "OLD"}}]})
        self.assertIn("UPDATE_WIREPARAM|W1|MPN|NEW", self.lines("UPDATE_WIREPARAM"))
        self.assertIn("UPDATE_WIREPARAM|W1|Rating|600V", self.lines("UPDATE_WIREPARAM"))

    async def test_part_change_writes_a_renamed_key_set_to_do_not_update(self):
        self.library(
            field_map("MPN", "Maker Part", key=True, table="w.csv", UpdateMode=1),
            w="PartNumber,MPN,Rating\nH1,OLD,300V\nH2,NEW,600V\n",
        )
        wire = {"PartNumber": "H1", "Maker Part": "OLD", "Design Item Id": "OLD"}
        res = await self.sync({"wires": [{"designator": "W1", "parameters": wire}]},
                              wire_designator_map={"W1": "NEW"})
        self.assertIn("UPDATE_WIREPARAM|W1|Maker Part|NEW", self.lines("UPDATE_WIREPARAM"))
        self.assertEqual(res["held_by_field_options"], {})

    async def test_new_connector_comment_names_the_key_parameter(self):
        conns = "Row,MPN\n1,CONN-4P\n"
        new = [{"designator": "P1", "part_number": "CONN-4P", "x": 1000, "y": 1000}]
        for parameter, comment in (("Maker Part", "=Maker Part"), ("", "CONN-4P")):
            self.library(field_map("MPN", parameter, key=True, table="conns.csv"), conns=conns)
            with patch.dict("os.environ", {"ALTIUM_DBLIB_PATH": str(self.dir / "my.DbLib")}):
                await self.wire(new_connectors=new)
            self.assertEqual(self.lines("NEWCONNECTOR")[0].split("|")[-1], comment)

    async def test_wire_side_of_a_renamed_column(self):
        self.library(field_map("Exit", "Wire Side", table="conns.csv"),
                     conns="PartNumber,Exit\nCONN-4P,+X\n")
        sides = wire_sides_for({"connectors": [{"designator": "P1", "part_number": "CONN-4P"}]},
                               load_dblib(self.dir / "my.DbLib"), "wire side")
        self.assertEqual(sides, {"P1": {"wire_side": "+X", "source": "conns.csv 'wire side'"}})


class FailedSave(WiringTestCase):
    VIEW_ONLY = {"success": False, "saved": False, "view_only": True,
                 "error": "document was not saved: its project is open in view-only mode"}

    async def test_view_only_is_named(self):
        self.bridge.return_value = {"success": True, "result": self.VIEW_ONLY}
        calls = {
            "add_harness_wiring": self.wire(wires=[{"designator": "W1", "points": [0, 0, 100, 0]}]),
            "convert_netlabels_to_text": harness_tools.convert_netlabels_to_text(None, str(self.doc)),
        }
        for tool, call in calls.items():
            with self.subTest(tool):
                res = await call
                res = json.loads(res) if isinstance(res, str) else res
                self.assertEqual((res["success"], res["saved"], res["view_only"]), (False, False, True))
                self.assertIn("view-only", res["error"])

    async def test_other_failures_claim_nothing_about_the_save(self):
        self.bridge.return_value = {"success": False, "error": "no answer"}
        res = await self.wire(wires=[{"designator": "W1", "points": [0, 0, 100, 0]}])
        self.assertEqual(res, {"success": False, "error": "no answer"})


if __name__ == "__main__":
    unittest.main()
