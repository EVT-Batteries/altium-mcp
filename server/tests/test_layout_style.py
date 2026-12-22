"""edit_harness_layout: how a covering is drawn, the BOM kind of coverings and
layout labels, the document's length unit and its sheet size."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import harness_tools
from altium_files import read_altium_text
from harness_fixture import _Sheet, write_wirdoc
from harness_flat_layout import FlatLayoutError
from harness_layout import parse_ldrdoc

UNIT_PAS = Path(__file__).resolve().parents[1] / "AltiumScript" / "harness_layout.pas"


def drawing(cov=None, label=None, head=None, extra=(), bundle=None, thickness=None, segment_view=False):
    """Bundle B1 between CP1 and CP2 with covering COV1, and layout label L1."""
    s = _Sheet()
    s.add(RECORD=105, UniqueID="HEAD", **(head or {}))
    for des, x in (("CP1", 100), ("CP2", 300)):
        i = s.add(RECORD=110, Location__X=x, Location__Y=100, UniqueID=f"U{des}")
        s.add(RECORD=34, OwnerIndex=i, Name="Designator", Text=des)
    i = s.add(RECORD=111, **{
        "LocationCount": 2, "X1": 100, "Y1": 100, "X2": 300, "Y2": 100, "UniqueID": "UB1",
        "EndVertex1ConnectedObjectUniqueID": "UCP1", "EndVertex2ConnectedObjectUniqueID": "UCP2",
        **(bundle or {})})
    if segment_view:
        s.add(RECORD=145, OwnerIndex=i, Location__X=200, Location__Y=50, Zoom=1)
    if thickness is not None:
        w = s.add(RECORD=115, UniqueID="UW1", Name="W1")
        s.add(RECORD=41, OwnerIndex=w, Name="Thickness", Text=thickness, IsHidden="T")
    s.add(RECORD=34, OwnerIndex=i, Name="Designator", Text="B1")
    for des in ("COV1", *extra):
        i = s.add(RECORD=128, UniqueID=f"U{des}", CoveredItemsCount=1, CoveredItemId0="UB1",
                  **(cov or {}))
        s.add(RECORD=34, OwnerIndex=i, Name="Designator", Text=des)
    i = s.add(RECORD=109, UniqueID="UL1", Text="LABEL", Location__X=50, Location__Y=50,
              **(label or {}))
    s.add(RECORD=34, OwnerIndex=i, Name="Designator", Text="L1")
    return s.records


class StyleTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.doc = self.dir / "Test.LdrDoc"
        self.spec = self.dir / "spec.txt"
        write_wirdoc(self.doc, drawing())
        self.bridge = AsyncMock()
        self.altium_saves()
        for patcher in (
            patch("main.altium_bridge._execute_command_locked", self.bridge),
            patch("harness_tools.HARNESS_LAYOUT_SPEC_FILE", self.spec),
            patch("main.BRIDGE_LOCK_FILE", self.dir / "bridge.lock"),
            patch("harness_tools._altium_bundle_check", AsyncMock(return_value={"checked": False})),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def altium_saves(self, **state):
        def run(*_):
            write_wirdoc(self.doc, drawing(**state))
            return {"success": True, "result": {"success": True, "saved": True, "not_found": []}}
        self.bridge.side_effect = run

    async def edit(self, **kwargs):
        return json.loads(await harness_tools.edit_harness_layout(
            None, document_path=str(self.doc), **kwargs))

    def sent(self):
        return read_altium_text(self.spec).splitlines()[1:]


class Reading(StyleTestCase):
    def read(self, **state):
        return parse_ldrdoc(write_wirdoc(self.doc, drawing(**state)))

    def test_a_covering_and_a_label(self):
        out = self.read(cov={"HarnessLayoutCoveringType": 5, "AreaColor": 192, "Color": 255,
                             "BorderWidth": 2, "Transparent": "T", "ComponentKind": 5},
                        label={"ComponentKind": 5})
        cov = out["coverings"][0]
        self.assertEqual(
            {k: cov[k] for k in ("fill_color", "border_color", "border", "transparent", "component_kind")},
            {"fill_color": 192, "border_color": 255, "border": "medium", "transparent": True,
             "component_kind": "standard_no_bom"})
        self.assertEqual(out["layout_labels"][0]["component_kind"], "standard_no_bom")

    def test_fields_altium_leaves_out(self):
        out = self.read(cov={"HarnessLayoutCoveringType": 1})
        cov = out["coverings"][0]
        self.assertEqual(
            [cov[k] for k in ("fill_color", "border_color", "border", "transparent", "component_kind")],
            [0, 0, "smallest", False, "standard"])
        self.assertEqual(out["layout_labels"][0]["component_kind"], "standard")

    def test_fill_of_a_file_saved_before_covering_types(self):
        """Altium replaces the colour of a brushed covering when it loads one."""
        for brush, color in ((None, 7), (0, 7), (1, 0x222222), (2, 217 + 182 * 256 + 72 * 65536),
                             (3, 192), (4, 0xFFFFFF)):
            fields = {"AreaColor": 7} | ({} if brush is None else {"HarnessLayoutBraidBrush": brush})
            self.assertEqual(self.read(cov=fields)["coverings"][0]["fill_color"], color, brush)
        typed = {"AreaColor": 7, "HarnessLayoutBraidBrush": 1, "HarnessLayoutCoveringType": 5}
        self.assertEqual(self.read(cov=typed)["coverings"][0]["fill_color"], 7)

    def test_document(self):
        out = self.read()
        self.assertEqual((out["length_unit"], out["sheet_style"]), ("mm", "A4"))
        out = self.read(head={"HarnessLengthUnit": 3, "SheetStyle": 8})
        self.assertEqual((out["length_unit"], out["sheet_style"]), ("in", "D"))
        out = self.read(head={"SheetStyle": 8, "UseCustomSheet": "T", "CustomX": 900, "CustomY": 500})
        self.assertEqual(out["sheet_style"], "custom")


STYLE = {"fill_color": 192, "border_color": 255, "border": "medium", "transparent": True,
         "component_kind": "standard_no_bom"}
SAVED = {"HarnessLayoutCoveringType": 1, "AreaColor": 192, "Color": 255, "BorderWidth": 2,
         "Transparent": "T", "ComponentKind": 5}


class Coverings(StyleTestCase):
    async def test_an_existing_one(self):
        self.altium_saves(cov=SAVED)
        res = await self.edit(coverings=[{"designator": "COV1", **STYLE}])
        self.assertEqual(self.sent()[-1], "P11COVSTYLE|UCOV1|192|255|2|1|5")
        self.assertTrue(res["success"], res)

    async def test_only_what_is_given(self):
        self.altium_saves(cov={"HarnessLayoutCoveringType": 1})
        res = await self.edit(coverings=[
            {"designator": "COV1", "fill_color": 0, "border": "smallest", "transparent": False}])
        self.assertEqual(self.sent()[-1], "P11COVSTYLE|UCOV1|0||0|0|")
        self.assertTrue(res["success"], res)

    async def test_a_new_one(self):
        self.altium_saves(cov=SAVED, extra=("COV2",))
        res = await self.edit(coverings=[
            {"designator": "COV2", "bundles": ["B1"], "covering_type": "braiding", "fill_color": 192}])
        kinds = [r.split("|")[0] for r in self.sent()]
        self.assertLess(kinds.index("COVERING"), kinds.index("P11COVSTYLE"))
        self.assertEqual(self.sent()[-1], "P11COVSTYLE|DES:COV2|192||||")
        self.assertEqual([p for p in res["problems"] if "fill_color" in p], [])

    async def test_what_the_saved_drawing_lacks_is_a_problem(self):
        self.altium_saves(cov={"HarnessLayoutCoveringType": 1})
        res = await self.edit(coverings=[{"designator": "COV1", **STYLE}],
                              layout_labels=[{"designator": "L1", "component_kind": "standard_no_bom"}])
        self.assertFalse(res["success"])
        for field in STYLE:
            self.assertTrue(any(p.startswith(f"covering COV1: {field} is") for p in res["problems"]), field)
        self.assertTrue(any(p.startswith("layout label L1: component_kind is") for p in res["problems"]))

    async def test_values_altium_does_not_offer(self):
        for bad in ({"fill_color": -1}, {"fill_color": 0x1000000}, {"border_color": "red"},
                    {"fill_color": True}, {"border": "thick"}, {"transparent": "yes"}, {"transparent": 1},
                    {"component_kind": "mechanical"}, {"component_kind": 9}):
            with self.subTest(bad):
                res = await self.edit(coverings=[{"designator": "COV1", **bad}])
                self.assertFalse(res["success"])
                self.assertIn(next(iter(bad)), res["errors"][0])
        self.bridge.assert_not_called()


class Labels(StyleTestCase):
    async def test_kind(self):
        self.altium_saves(label={"ComponentKind": 5})
        res = await self.edit(layout_labels=[{"designator": "L1", "component_kind": "standard_no_bom"}])
        self.assertEqual(self.sent()[-1], "P11LABELKIND|UL1|5")
        self.assertTrue(res["success"], res)
        res = await self.edit(layout_labels=[{"designator": "L1", "component_kind": "graphical"}])
        self.assertIn("component_kind", res["errors"][0])


class Document(StyleTestCase):
    async def test_length_unit_and_sheet(self):
        self.altium_saves(head={"HarnessLengthUnit": 3, "SheetStyle": 1})
        res = await self.edit(length_unit="IN", sheet_style="a3")
        self.assertEqual(self.sent(), ["P11DOC|3|1|"])
        self.assertTrue(res["success"], res)

    async def test_one_of_them(self):
        self.altium_saves(head={"HarnessLengthUnit": 0})
        res = await self.edit(length_unit="mm")
        self.assertEqual(self.sent(), ["P11DOC|0||"])
        self.assertTrue(res["success"], res)

    async def test_a_custom_sheet_becomes_a_standard_one(self):
        custom = {"UseCustomSheet": "T", "CustomX": 900, "CustomY": 500}
        write_wirdoc(self.doc, drawing(head=custom))
        self.altium_saves(head={"SheetStyle": 1})
        res = await self.edit(sheet_style="A3")
        self.assertEqual(self.sent(), ["P11DOC||1|1"])
        self.assertTrue(res["success"], res)
        write_wirdoc(self.doc, drawing(head=custom))
        self.altium_saves(head={"SheetStyle": 1, **custom})
        res = await self.edit(sheet_style="A3")
        self.assertFalse(res["success"])
        self.assertIn("sheet_style is custom", res["problems"][0])

    async def test_not_saved_as_asked(self):
        res = await self.edit(length_unit="in", sheet_style="A3")
        self.assertFalse(res["success"])
        self.assertIn("length_unit is mm in the saved drawing, not in", res["problems"])
        self.assertIn("sheet_style is A4 in the saved drawing, not A3", res["problems"])

    async def test_a_template_keeps_its_graphics(self):
        self.altium_saves(head={"SheetStyle": 1, "TemplateFileName": "C:\\t\\a4.SchDot"})
        res = await self.edit(sheet_style="A3")
        self.assertTrue(res["success"], res)
        self.assertTrue(any("a4.SchDot" in w for w in res["warnings"]))

    async def test_unknown_values(self):
        for bad in ({"length_unit": "mil"}, {"length_unit": 0}, {"sheet_style": "A9"},
                    {"sheet_style": "custom"}):
            with self.subTest(bad):
                res = await self.edit(**bad)
                self.assertIn(next(iter(bad)), res["errors"][0])
        self.bridge.assert_not_called()


class LengthUnitRisks(StyleTestCase):
    """Altium compares a bundle's typed with its drawn length to 0.001 of the
    document's unit; closer ones lose the typed length. B1 is drawn 2000 mils."""

    DRAWN = 20_000_000

    def bundle(self, off, unit=0, manual=True, **more):
        fields = {"LengthLong": self.DRAWN + off, "DrawnLength": self.DRAWN, **more}
        if manual:
            fields["IsLengthSetManually"] = "T"
        return {"bundle": fields, "head": {"HarnessLengthUnit": unit}}

    async def change(self, before, unit, after=None, **kwargs):
        write_wirdoc(self.doc, drawing(**before))
        self.bridge.reset_mock()
        names = ["mm", "cm", "m", "in", "ft"]
        self.altium_saves(**(after or {**before, "head": {"HarnessLengthUnit": names.index(unit)}}))
        return await self.edit(length_unit=unit, **kwargs)

    async def test_a_typed_length_within_the_new_tolerance_is_refused(self):
        # internal units per 0.001 of the unit: mm 394, cm 3937, m 393701, in 10000, ft 120000
        for unit, tolerance in (("cm", 3937), ("m", 393700), ("in", 10000), ("ft", 120000)):
            with self.subTest(unit):
                for off in (tolerance - 1, 1 - tolerance):
                    res = await self.change(self.bundle(off), unit)
                    self.assertFalse(res["success"])
                    self.assertIn("B1", res["errors"][0])
                    self.assertIn("length_unit", res["errors"][0])
                    self.bridge.assert_not_called()
                res = await self.change(self.bundle(tolerance + 1), unit)
                self.assertTrue(res["success"], res)

    async def test_the_drawn_length_comes_from_the_points(self):
        """DrawnLength in the file may be older than the drawing."""
        res = await self.change(self.bundle(5000, DrawnLength=1), "m")
        self.assertIn("B1", res["errors"][0])

    async def test_changes_of_the_same_call_count(self):
        far = self.bundle(9_000_000)
        near = [{"designator": "B1", "length_mm": 50.9}]  # drawn: 50.8 mm
        res = await self.change(far, "m", bundles=near)
        self.assertIn("B1", res["errors"][0])
        moved = [{"designator": "CP2", "x": 3901, "y": 1000}]  # drawn 1 mil longer than typed
        res = await self.change(far, "m", connection_points=moved)
        self.assertIn("B1", res["errors"][0])
        res = await self.change(self.bundle(5000), "m", bundles=[{"designator": "B1", "length_mm": 80}])
        self.assertNotIn("errors", res)

    async def test_a_unit_that_changes_nothing_for_the_bundle(self):
        self.assertTrue((await self.change(self.bundle(0, manual=False), "m"))["success"])
        res = await self.change(self.bundle(5000, unit=2), "mm")  # finer: no new risk
        self.assertTrue(res["success"], res)
        # within the tolerance of both units: the risk is not new, so a warning
        res = await self.change(self.bundle(100), "in")
        self.assertTrue(res["success"], res)
        self.assertTrue(any("B1" in w for w in res["warnings"]), res)

    async def test_a_bundle_without_points_is_a_warning(self):
        before = self.bundle(5000, LocationCount=0)
        res = await self.change(before, "m")
        self.assertNotIn("errors", res)
        self.assertTrue(any("B1" in w and "drawn length" in w for w in res["warnings"]), res)

    async def test_lengths_after_the_save(self):
        head = {"HarnessLengthUnit": 3}
        before = self.bundle(9_000_000)
        lost = {**self.bundle(0, manual=False), "head": head}
        res = await self.change(before, "in", after=lost)
        self.assertFalse(res["success"])
        self.assertTrue(any("B1" in p and "set by hand" in p for p in res["problems"]), res)
        res = await self.change(before, "in", after={**self.bundle(8_000_000), "head": head})
        self.assertTrue(any("B1" in p and "length" in p for p in res["problems"]), res)
        # a length the drawing gave
        res = await self.change(self.bundle(0, manual=False), "in", after={
            **self.bundle(4000, manual=False), "head": head})
        self.assertTrue(any("B1" in p for p in res["problems"]), res)
        # asked for in the same call
        res = await self.change(before, "in", bundles=[{"designator": "B1", "length_mm": 76.2}],
                                after={**self.bundle(10_000_000), "head": head})
        self.assertTrue(res["success"], res)

    async def test_no_comparison_without_a_unit(self):
        write_wirdoc(self.doc, drawing(**self.bundle(9_000_000)))
        self.altium_saves(**self.bundle(0, manual=False))
        res = await self.edit(layout_labels=[{"designator": "L1", "text": "LABEL"}])
        self.assertTrue(res["success"], res)

    async def test_a_wire_thickness_without_a_unit(self):
        """It is read in the document's unit, for the segment views only."""
        for text, shown, outcome in (("1.5", True, "errors"), ("1.5", False, "warnings"),
                                     ("1.5 mm", True, None), ("0", True, None), ("*", True, None)):
            with self.subTest(text=text, shown=shown):
                before = {**self.bundle(9_000_000), "thickness": text, "segment_view": shown}
                res = await self.change(before, "in")
                self.assertEqual(res["success"], outcome != "errors", res)
                for key in ("errors", "warnings"):
                    self.assertEqual(any("W1" in t for t in res.get(key, [])), key == outcome, res)
        view = {**self.bundle(9_000_000), "thickness": "1.5"}
        res = await self.change({**view, "segment_view": True}, "mm")  # the unit it has
        self.assertTrue(res["success"], res)
        res = await self.change({**view, "segment_view": True}, "in",
                                after={**view, "head": {"HarnessLengthUnit": 3}},
                                bundles=[{"designator": "B1", "segment_view": False}])
        self.assertNotIn("errors", res)
        res = await self.change(view, "in", bundles=[{"designator": "B1", "segment_view": True}])
        self.assertIn("W1", res["errors"][0])


class CentredOnTheNewSheet(StyleTestCase):
    async def test_flat_layout_centres_on_the_size_asked_for(self):
        for head, style, size in (({}, "A3", (1550, 1110)), ({"WorkspaceOrientation": 1}, "A3", (1110, 1550)),
                                  ({"UseCustomSheet": "T", "CustomX": 900, "CustomY": 500,
                                    "CustomMarginWidth": 50}, "C", (2000, 1500))):
            write_wirdoc(self.doc, drawing(head=head))
            with patch("harness_tools.plan_flat_layout", side_effect=FlatLayoutError("stop")) as plan:
                await self.edit(sheet_style=style, flat_layout={"center": True})
            sheet = plan.call_args.args[0]["sheet"]
            self.assertEqual((sheet["width"], sheet["height"], sheet["margin"]), (*size, 20))
        with patch("harness_tools.plan_flat_layout", side_effect=FlatLayoutError("stop")) as plan:
            await self.edit(flat_layout={"center": True})
        self.assertEqual(plan.call_args.args[0]["sheet"]["width"], 900)


class WithoutStyle(StyleTestCase):
    async def test_the_request_is_the_one_sent_before(self):
        await self.edit(
            coverings=[{"designator": "COV1", "thickness": 3, "covering_type": "tape", "comment": "c"}],
            layout_labels=[{"designator": "L1", "text": "NEW"}],
            connection_points=[{"designator": "CP1", "x": 1000, "y": 1100}],
        )
        self.assertEqual(self.sent(), [
            "CPOINT|UCP1||1000|1100||||0|100", "BUNDLE|UB1||||||1000|1100|3000|1000",
            "COVERING|UCOV1||||3||", "COVTYPE|UCOV1|4|",
            "LABEL|UL1||NEW|||||||", "OBJPARAM|UCOV1|Comment|c"])

    async def test_nothing_to_change(self):
        self.assertEqual((await self.edit())["error"], "nothing to change")

    def test_the_script_runs_its_old_lines(self):
        code = UNIT_PAS.read_bytes().decode("latin-1")
        self.assertNotIn("\n", code.replace("\r\n", ""))
        main = code[code.index("function ExecuteEditHarnessLayout"):]
        kinds = re.findall(r"if \(Kind = '(\w+)'\)", main[:main.index("SyncConnectionPointPins(Doc")])
        self.assertEqual(kinds[-4:], ["TEXT", "P11COVSTYLE", "P11LABELKIND", "P11DOC"])
        self.assertNotIn("P11", main[:main.index("(Kind = 'P11COVSTYLE')")])
        self.assertNotIn("P11", main[main.index("SyncConnectionPointPins(Doc"):])


if __name__ == "__main__":
    unittest.main()
