"""Sheets of a drawing: add, remove, move. Synthetic drawings of several sheets."""

import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import drawing_fixture as fx
from test_drawing_write_tools import _Tools

import harness_drawing as hd

LINES = (
    "<LineStyles><LineStyleData><Id>1</Id><Thickness>0.7559055118110238</Thickness>"
    "</LineStyleData><LineStyleData><Id>2</Id><Thickness>2</Thickness></LineStyleData>"
    "</LineStyles>"
)


def line(item_id, style=1, template=True, x=5):
    return (
        f'<Item i:type="Line"><Id>{item_id}</Id><Anchor>Top Left</Anchor>'
        f"<OriginatedFromTemplate>{str(template).lower()}</OriginatedFromTemplate>"
        f"<LineStyleId>{style}</LineStyleId><X>{x}</X></Item>"
    )


def sheet(ident, items, template="C:\\t\\A.DwsDot", width=2112, mode="FromTemplate"):
    """A Page with the members Altium writes, in its order."""
    return (
        f"<Page><Id>{ident}</Id><HorizontalZoneCount>6</HorizontalZoneCount>"
        f"<Items>{''.join(items)}</Items><Margin><Bottom>19</Bottom><Left>19</Left>"
        f"<Right>19</Right><Top>19</Top></Margin><SheetSizingMode>{mode}</SheetSizingMode>"
        f"<ShowZones>true</ShowZones><Size><Height>1632</Height><Width>{width}</Width></Size>"
        f"<StandardSizeName>A4</StandardSizeName><TemplateFileName>{template}"
        "</TemplateFileName><VerticalZoneCount>4</VerticalZoneCount></Page>"
    )


def drawing(sheets, lines=LINES, **kw):
    xml = fx.document([], **kw)
    xml = re.sub(r"<Pages>.*</Pages>", lambda m: f"<Pages>{''.join(sheets)}</Pages>", xml)
    return xml.replace("<MeasurementSystem>", f"{lines}<MeasurementSystem>", 1)


def note_callout(item_id, ref, view=0):
    return (
        f'<Item i:type="Callout"><Id>{item_id}</Id>{fx.HEAD}<TargetAnchors><Anchors>'
        f"<DimensionAnchor><SnapTargetItemId>{view}</SnapTargetItemId></DimensionAnchor>"
        "</Anchors><Sources><CalloutSourceData><NoteElementId>"
        f"{ref}</NoteElementId><SourceTypeV2>1</SourceTypeV2></CalloutSourceData></Sources>"
        "</TargetAnchors></Item>"
    )


def bom_callout(item_id):
    return (
        f'<Item i:type="Callout"><Id>{item_id}</Id>{fx.HEAD}<TargetAnchors><Anchors/>'
        "<Sources><CalloutSourceData><SourceTypeV2>2</SourceTypeV2></CalloutSourceData>"
        "</Sources></TargetAnchors></Item>"
    )


class _Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def doc(self, sheets, name="H.HarDwf", **kw):
        return hd.HarnessDrawing(fx.write(self.dir, drawing(sheets, **kw), name))

    def run_op(self, doc, **op):
        """The operation's result; the drawing must read back from a file."""
        result = hd.apply_operations(doc, [op])[0]
        doc.save(self.dir / "out.HarDwf")
        self.assertEqual(hd.HarnessDrawing(self.dir / "out.HarDwf").xml, doc.xml)
        return result

    def refused(self, doc, text, **op):
        before = doc.xml
        with self.assertRaisesRegex(hd.DrawingEditError, text):
            hd.apply_operations(doc, [op])
        self.assertEqual(doc.xml, before)

    def order(self, doc):
        return [p["id"] for p in doc.pages()]


def three():
    return [
        sheet(1, [line(10), fx.text_item(11, "=SheetNumber", template=True), fx.connection_table(12)]),
        sheet(2, [line(20, x=6), fx.text_item(21, "own")], template="C:\\t\\B.DwsDot", width=1000),
        sheet(3, [line(30)]),
    ]


class AddSheetTests(_Case):
    def test_after_a_sheet_with_its_size_and_template_items_only(self):
        doc = self.doc(three())
        r = self.run_op(doc, op="add_sheet", after=1)
        self.assertEqual(self.order(doc), ["1", "31", "2", "3"])
        self.assertEqual(
            {k: r[k] for k in ("page", "page_id", "template", "template_items", "pages")},
            {"page": 2, "page_id": "31", "template": "C:\\t\\A.DwsDot", "template_items": 2, "pages": 4},
        )
        page = doc.pages()[1]
        self.assertEqual(
            doc.xml[page["start"] : page["end"]],
            sheet(31, [line(32), fx.text_item(33, "=SheetNumber", template=True)]),
        )

    def test_only_the_new_page_is_added(self):
        doc = self.doc(three())
        before = doc.xml
        self.run_op(doc, op="add_sheet", after=1)
        page = doc.pages()[1]
        self.assertEqual(doc.xml[: page["start"]] + doc.xml[page["end"] :], before)

    def test_default_is_after_the_last(self):
        doc = self.doc(three())
        self.assertEqual(self.run_op(doc, op="add_sheet")["page"], 4)
        self.assertEqual(self.order(doc), ["1", "2", "3", "31"])

    def test_from_page_gives_size_and_template(self):
        doc = self.doc(three())
        r = self.run_op(doc, op="add_sheet", after=3, from_page=2)
        self.assertEqual((r["template"], doc.pages()[3]["width"]), ("C:\\t\\B.DwsDot", 1000))
        self.assertEqual(r["like_page"], 2)

    def test_a_template_already_used_is_taken_from_its_sheet(self):
        doc = self.doc(three())
        r = self.run_op(doc, op="add_sheet", after=1, template="c:/t/b.dwsdot")
        self.assertEqual((r["like_page"], r["template"]), (2, "C:\\t\\B.DwsDot"))

    def test_an_empty_template_sheet(self):
        doc = self.doc([sheet(1, [])])
        r = self.run_op(doc, op="add_sheet")
        self.assertEqual((r["template_items"], len(doc.pages())), (0, 2))

    def test_later_operations_use_the_new_numbers(self):
        doc = self.doc(three())
        hd.apply_operations(
            doc, [{"op": "add_sheet", "after": 1}, {"op": "remove_sheet", "page": 2}]
        )
        self.assertEqual(self.order(doc), ["1", "2", "3"])

    def test_refusals(self):
        doc = self.doc(three())
        self.refused(doc, "after is a whole number, 1 to 3", op="add_sheet", after=4)
        self.refused(doc, "after is a whole number", op="add_sheet", after=0)
        self.refused(doc, "from_page is a whole number", op="add_sheet", from_page=9)
        self.refused(doc, "unknown", op="add_sheet", page=1)
        self.refused(doc, "not both", op="add_sheet", template="C:\\t\\B.DwsDot", from_page=1)
        self.refused(doc, "template file not found", op="add_sheet", template="C:\\t\\none.DwsDot")
        doc = self.doc([sheet(1, [fx.note(5, []).replace(">false<", ">true<", 1)])])
        self.refused(doc, "Note", op="add_sheet")

    def test_links_between_template_items_follow(self):
        view = '<Item i:type="Picture"><Id>10</Id><OriginatedFromTemplate>true</OriginatedFromTemplate></Item>'
        dim = (
            '<Item i:type="LinearDimension"><Id>11</Id><OriginatedFromTemplate>true'
            "</OriginatedFromTemplate><SnapTargetItemId>10</SnapTargetItemId></Item>"
        )
        doc = self.doc([sheet(1, [view, dim])])
        self.run_op(doc, op="add_sheet")
        self.assertIn("<SnapTargetItemId>13</SnapTargetItemId>", doc.xml)


class TemplateFileTests(_Case):
    def template(self, items, lines=LINES, **kw):
        path = fx.write(
            self.dir, drawing([sheet(1, items, "", 800, "StandardSize")], lines, **kw), "N.DwsDot"
        )
        return path

    def test_first_sheet_of_the_file(self):
        thick = LINES.replace("<Thickness>2<", "<Thickness>7<")
        path = self.template([line(3, 1, False), line(4, 2, False)], thick)
        doc = self.doc(three())
        r = self.run_op(doc, op="add_sheet", template=str(path))
        page = doc.pages()[3]
        self.assertEqual((page["width"], Path(page["template"])), (800, path.resolve()))
        self.assertIn(
            "<SheetSizingMode>FromTemplate</SheetSizingMode>", doc.xml[page["start"] : page["end"]]
        )
        items = [i for i in doc.items() if i.page == 4]
        self.assertTrue(all(i.from_template for i in items))
        styles = [hd._child_text(i.element, "LineStyleId") for i in items]
        self.assertEqual((r["template_items"], styles), (2, ["1", "3"]))
        self.assertIn("<Id>3</Id><Thickness>7</Thickness>", doc.xml)

    def test_a_last_digit_does_not_make_another_style(self):
        path = self.template([line(3, 1, False)], LINES.replace("0238<", "0237<"))
        doc = self.doc(three())
        self.run_op(doc, op="add_sheet", template=str(path))
        self.assertEqual(doc.xml.count("<LineStyleData>"), 2)

    def test_parameters_of_the_template_the_drawing_lacks(self):
        path = self.template(
            [],
            parameters=fx.parameter("Checked", "T") + fx.parameter("Class", "T")
            + fx.parameter("SheetTotal", "9") + fx.parameter("Customer", "T"),
        )
        doc = self.doc(three(), parameters=fx.parameter("Checked", "D"))
        r = self.run_op(doc, op="add_sheet", template=str(path))
        self.assertEqual(r["added_parameters"], ["Class"])
        self.assertIn("<Name>Checked</Name><Value>D</Value>", doc.xml)


class RemoveSheetTests(_Case):
    def test_an_empty_sheet(self):
        doc = self.doc(three())
        r = self.run_op(doc, op="remove_sheet", page=3)
        self.assertEqual((self.order(doc), r["pages"]), (["1", "2"], 2))
        self.assertNotIn("removed_items", r)

    def test_own_items_need_the_callers_word(self):
        doc = self.doc(three())
        self.refused(doc, "12 .ConnectionTableData.*delete_items", op="remove_sheet", page=1)
        r = self.run_op(doc, op="remove_sheet", page=1, delete_items=True)
        self.assertEqual(r["removed_items"], [{"id": "12", "type": "ConnectionTableData"}])
        self.assertEqual(self.order(doc), ["2", "3"])

    def test_the_last_one_stays(self):
        doc = self.doc([sheet(1, [])])
        self.refused(doc, "only sheet", op="remove_sheet", page=1)

    def test_refusals(self):
        doc = self.doc(three())
        self.refused(doc, "page is a whole number", op="remove_sheet")
        self.refused(doc, "page is a whole number", op="remove_sheet", page=4)
        self.refused(doc, "unknown", op="remove_sheet", page=3, to=1)
        self.refused(doc, "delete_items", op="remove_sheet", page=1, delete_items="maybe")

    def test_items_elsewhere_that_need_one_of_its(self):
        note = fx.note(40, [fx.note_element("e1", "A")])
        doc = self.doc([sheet(1, [note]), sheet(2, [note_callout(50, "e1")])])
        self.refused(doc, "50 .Callout.*page 2.*40", op="remove_sheet", page=1, delete_items=True)
        doc = self.doc([sheet(1, [note, note_callout(50, "e1")]), sheet(2, [])])
        self.run_op(doc, op="remove_sheet", page=1, delete_items=True)
        detail = (
            '<Item i:type="BoardDetailViewData"><Id>60</Id><SourceViewId>41</SourceViewId></Item>'
        )
        doc = self.doc([sheet(1, [fx.component_view(41)]), sheet(2, [detail])])
        self.refused(doc, "60 .BoardDetailViewData", op="remove_sheet", page=1, delete_items=True)

    def test_a_part_of_a_table_over_sheets(self):
        doc = self.doc(
            [sheet(1, [fx.bom_table(5, 2, 1, limit="true")]), sheet(2, [fx.bom_table(6, 2, 2, limit="true")])]
        )
        r = self.run_op(doc, op="remove_sheet", page=2, delete_items=True)
        self.assertIn("part 2", " ".join(r["warnings"]))
        self.assertIn("5", " ".join(r["warnings"]))

    def test_note_numbers_after_it(self):
        doc = self.doc(
            [
                sheet(1, [fx.note(40, [fx.note_element("e1", "A")])]),
                sheet(2, [fx.note(41, [fx.note_element("e2", "B")]), note_callout(50, "e2")]),
            ]
        )
        r = self.run_op(doc, op="remove_sheet", page=1, delete_items=True)
        self.assertEqual(r["renumbered_callouts"], [{"item_id": "50", "was": 2, "now": 1}])


class MoveSheetTests(_Case):
    def test_the_order_and_nothing_else(self):
        for page, to, order in ((1, 3, "231"), (3, 1, "312"), (2, 3, "132"), (2, 1, "213")):
            with self.subTest(page=page, to=to):
                doc = self.doc(three())
                before = {p["id"]: doc.xml[p["start"] : p["end"]] for p in doc.pages()}
                size = len(doc.xml)
                r = self.run_op(doc, op="move_sheet", page=page, to=to)
                self.assertEqual("".join(self.order(doc)), order)
                self.assertEqual(r["order"], [int(c) for c in order])
                self.assertEqual(
                    {p["id"]: doc.xml[p["start"] : p["end"]] for p in doc.pages()}, before
                )
                self.assertEqual(len(doc.xml), size)

    def test_refusals(self):
        doc = self.doc(three())
        self.refused(doc, "to is a whole number, 1 to 3", op="move_sheet", page=1, to=4)
        self.refused(doc, "page is a whole number", op="move_sheet", to=1)
        self.refused(doc, "already", op="move_sheet", page=2, to=2)
        self.refused(doc, "unknown", op="move_sheet", page=1, to=2, after=1)

    def test_templates_stay_with_their_sheets(self):
        doc = self.doc(three())
        r = self.run_op(doc, op="move_sheet", page=2, to=1)
        self.assertIn("template", " ".join(r["notes"]))
        doc = self.doc([sheet(1, []), sheet(2, [])])
        self.assertNotIn("notes", self.run_op(doc, op="move_sheet", page=2, to=1))

    def test_parts_of_a_table_out_of_order(self):
        for a, b in (
            (fx.bom_table(5, 2, 1, limit="true"), fx.bom_table(6, 2, 2, limit="true")),
            (fx.wiring_list(5, limit="true"), fx.wiring_list(6, limit="true").replace(
                "<CurrentPage>1<", "<CurrentPage>2<")),
        ):
            doc = self.doc([sheet(1, [a]), sheet(2, [b]), sheet(3, [])])
            self.assertNotIn("warnings", self.run_op(doc, op="move_sheet", page=3, to=1))
            r = self.run_op(doc, op="move_sheet", page=2, to=3)
            self.assertIn("part 2 (item 6, page 2), part 1 (item 5, page 3)", r["warnings"][0])

    def test_the_bom_the_callouts_read(self):
        doc = self.doc(
            [
                sheet(1, [fx.bom_table(5), bom_callout(9)]),
                sheet(2, [fx.bom_table(6, mode="Consolidated")]),
            ],
            bom_sets=[fx.bom_set(), fx.bom_set("Consolidated", designators=("W1",))],
        )
        r = self.run_op(doc, op="move_sheet", page=2, to=1)
        self.assertIn("BOM table 6", r["warnings"][0])

    def test_note_numbers(self):
        doc = self.doc(
            [
                sheet(1, [fx.note(40, [fx.note_element("e1", "A")]), note_callout(50, "e1")]),
                sheet(2, [fx.note(41, [fx.note_element("e2", "B")])]),
            ]
        )
        r = self.run_op(doc, op="move_sheet", page=1, to=2)
        self.assertEqual(r["renumbered_callouts"], [{"item_id": "50", "was": 1, "now": 2}])


class ToolTests(_Tools):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.path = fx.write(self.path.parent, drawing(three()), "S.HarDwf")
        self.original = self.path.read_bytes()

    async def test_the_saved_file_holds_the_new_order(self):
        r = await self.edit(
            [{"op": "add_sheet", "after": 1}, {"op": "move_sheet", "page": 2, "to": 4},
             {"op": "remove_sheet", "page": 3}]
        )
        self.assertEqual((r["success"], r["route"], r["read_back"]), (True, "file", True))
        review = await self.read()
        self.assertEqual([p["id"] for p in review["pages"]], ["1", "2", "31"])
        self.assertEqual([p["template_items"] for p in review["pages"]], [2, 1, 2])

    async def test_a_refusal_writes_nothing(self):
        r = await self.edit([{"op": "add_sheet"}, {"op": "remove_sheet", "page": 1}])
        self.assertIn("operation 2 (remove_sheet)", r["error"])
        self.assertEqual(self.path.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
