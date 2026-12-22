"""Table options and single columns of a placed Draftsman table
(harness_drawing_tables): file edits on synthetic drawings, no Altium."""

import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import drawing_fixture as fx

import harness_drawing as hd
from harness_drawing_info import table_settings


class _Drawing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def drawing(self, items, **kw):
        return hd.HarnessDrawing(fx.write(self.tmp.name, fx.document(items, **kw)))

    def apply(self, doc, **op):
        return hd.apply_operations(doc, [op])[0]

    def options(self, doc, item_id=11, **kw):
        return self.apply(doc, op="set_table_options", item_id=item_id, **kw)

    def columns(self, doc, item_id=11, **kw):
        return self.apply(doc, op="set_table_columns", item_id=item_id, **kw)

    def refused(self, doc, pattern, **op):
        before = doc.xml
        with self.assertRaisesRegex(hd.DrawingEditError, pattern):
            hd.apply_operations(doc, [op])
        self.assertEqual(doc.xml, before)

    def settings(self, doc, item_id=11):
        item = doc.item(item_id)
        return table_settings(item.element, item.type)

    def fragment(self, doc, item_id=11):
        item = doc.item(item_id)
        return doc.xml[item.start : item.end]


class TableOptionTests(_Drawing):
    def test_display_mode_changes_nothing_else(self):
        doc = self.drawing([fx.connection_table(11), fx.connection_table(12, y=300)])
        before = doc.xml
        r = self.options(doc, display_mode="all_cavities")
        self.assertEqual(
            r["changes"],
            [{"item_id": "11", "option": "display_mode", "was": "wires", "now": "all_cavities"}],
        )
        self.assertEqual(fx.only_change(before, doc.xml), ("0", "2"))
        self.assertEqual(self.settings(doc, 12)["display_mode"], "wires")

    def test_units_turn_the_document_units_off_and_on(self):
        doc = self.drawing([fx.connection_table(11)])
        self.options(doc, units="in", precision=1)
        text = self.fragment(doc)
        self.assertIn("<Units>2</Units><UseDocumentUnits>false</UseDocumentUnits>", text)
        self.assertIn("<ValuePrecision>1</ValuePrecision>", text)
        self.options(doc, units="document", precision="document")
        s = self.settings(doc)
        self.assertEqual((s["units"], s["precision"]), ("document", "document"))

    def test_missing_keys_go_where_the_serializer_reads_them(self):
        # a member out of order is dropped on load without an error
        doc = self.drawing([fx.connection_table(11, options=False)])
        self.options(doc, display_mode="no_connect", units="mil", precision=0)
        tags = re.findall(r"<(\w+)", self.fragment(doc).split("</Columns>")[1])
        order = ["Component", "DisplayMode", "HorizontalAlignment", "Location", "X", "Y",
                 "Size", "Height", "Width", "Units", "UseDocumentUnits", "ValuePrecision",
                 "VerticalAlignment"]
        self.assertEqual(tags, order)
        s = self.settings(doc)
        self.assertEqual((s["display_mode"], s["units"], s["precision"]), ("no_connect", "mil", 0))

    def test_wiring_list_page_split(self):
        doc = self.drawing([fx.wiring_list(11)])
        r = self.options(doc, limit_page_height=True, max_page_height_mm=127, current_page=2,
                         show_empty_lines=True)
        self.assertEqual({c["option"] for c in r["changes"]},
                         {"limit_page_height", "max_page_height_mm", "current_page", "show_empty_lines"})
        height = re.search(r"<MaxPageHeight>(.*?)<", self.fragment(doc)).group(1)
        self.assertAlmostEqual(float(height), 480)
        self.assertEqual(self.settings(doc)["max_page_height_mm"], 127.0)

    def test_wiring_list_of_an_older_file(self):
        keys = "CurrentPage|LimitPageHeight|MaxPageHeight|ShowEmptyLines|Units|UseDocumentUnits|ValuePrecision"
        old = re.sub(rf"<({keys})>[^<]*</\1>", "", fx.wiring_list(11))
        self.assertNotIn("Units", old)
        doc = self.drawing([old])
        self.options(doc, units="cm")
        self.refused(doc, "max_page_height_mm", op="set_table_options", item_id=11, limit_page_height=True)
        self.options(doc, limit_page_height=True, max_page_height_mm=254)
        self.assertRegex(self.fragment(doc), "</Columns><LimitPageHeight>true</LimitPageHeight><Location>.*"
                         "</Location><MaxPageHeight>960[.0-9]*</MaxPageHeight><Size>.*</Size><Units>3</Units>")

    def test_page_split_options_need_the_limit(self):
        doc = self.drawing([fx.wiring_list(11), fx.bom_table(12)])
        for item in (11, 12):
            self.refused(doc, "limit_page_height", op="set_table_options", item_id=item, current_page=2)

    def test_bom_page_height_is_whole_millimetres(self):
        # Altium: MmToPx(view.MaxPageHeight), an int
        doc = self.drawing([fx.bom_table(11)])
        self.assertEqual(self.settings(doc)["max_page_height_mm"], 200)
        r = self.options(doc, limit_page_height=True, max_page_height_mm=149.6)
        self.assertIn("<MaxPageHeight>150</MaxPageHeight>", self.fragment(doc))
        self.assertIn(150, [c["now"] for c in r["changes"]])

    def test_bom_writes_both_generations_of_a_key(self):
        doc = self.drawing([fx.bom_table(11, v2=False)])
        self.options(doc, units="cm", not_fitted="not_fitted")
        text = self.fragment(doc)
        self.assertIn("<Units>Metric</Units><UnitsV2>3</UnitsV2>"
                      "<UseDocumentUnits>false</UseDocumentUnits>", text)
        self.assertIn("<ShowNotFitted>true</ShowNotFitted><ShowNotFittedV2>2</ShowNotFittedV2>"
                      "<ShowedColumns>", text)
        self.options(doc, not_fitted="fitted", units="in")
        text = self.fragment(doc)
        self.assertIn("<ShowNotFitted>false</ShowNotFitted><ShowNotFittedV2>0<", text)
        self.assertIn("<Units>Inches</Units><UnitsV2>2</UnitsV2>", text)

    def test_bom_without_stored_rows_needs_an_import(self):
        doc = self.drawing([fx.bom_table(11)])
        self.assertNotIn("needs_import", self.options(doc, view_mode="consolidated"))
        r = self.options(doc, view_mode="flat")
        self.assertTrue(r["needs_import"])
        self.assertIn("import_harness_changes", " ".join(r["notes"]))

    def test_bom_rows_of_older_and_empty_files(self):
        def without_v2(doc):
            doc.xml = doc.xml.replace("<SelectionTypeV2>0</SelectionTypeV2>", "")

        def by_variant(doc):
            doc.xml = doc.xml.replace("<SelectionType>AllVariants</SelectionType><SelectionTypeV2>0"
                                      "</SelectionTypeV2><Variant>Document",
                                      "<SelectionType>ByVariant</SelectionType><Variant>V1")

        def older(doc):  # Altium makes the base rows from the component lists
            doc.xml = re.sub("<BomData2>.*</BomData2>", "<ProjectComponents/>", doc.xml)

        def null(doc):
            doc.xml = re.sub("<BomData2>.*</BomData2>", '<BomData2 i:nil="true"/><ProjectComponents/>', doc.xml)

        for name, change, sets, base, flat in (
            ("BomData2 null", null, None, False, True),
            ("old selection key", without_v2, None, False, True),
            ("old selection key, a variant", by_variant, None, True, True),
            ("no set", None, [], True, True),
            ("no BomData2", older, None, False, True),
        ):
            with self.subTest(name):
                doc = self.drawing([fx.bom_table(11, mode="Consolidated")], bom_sets=sets)
                if change:
                    change(doc)
                self.assertEqual("needs_import" in self.options(doc, view_mode="base"), base)
                self.assertEqual("needs_import" in self.options(doc, view_mode="flat"), flat)

    def test_numbers_fit_their_member(self):
        doc = self.drawing([fx.bom_table(11, limit="true"), fx.wiring_list(12)])
        top = 2**31 - 1
        self.options(doc, page_group_id=top, current_page=top)
        for item, option in ((11, {"page_group_id": top + 1}), (11, {"current_page": top + 1}),
                             (11, {"page_group_id": -1}), (11, {"page_group_id": True}),
                             (12, {"limit_page_height": True, "current_page": top + 1}),
                             (12, {"precision": "--2"}), (12, {"precision": "\u00b2"})):
            with self.subTest(option=option):
                self.refused(doc, "whole number", op="set_table_options", item_id=item, **option)

    def test_a_copied_page_group_gets_a_number_that_fits(self):
        other = fx.write(self.tmp.name, fx.document([fx.bom_table(11, group=1)]), "Other.HarDwf")
        doc = self.drawing([fx.bom_table(11, group=2**31 - 1), fx.bom_table(12, group=1, y=300)])
        r = self.apply(doc, op="copy_item", item_id=11, from_document=str(other))
        self.assertEqual(self.settings(doc, r["new_item_id"])["page_group_id"], 2)

    def test_bom_page_zero_would_drop_the_page_keys(self):
        # Altium reads the page keys only when CurrentPage is not 0
        doc = self.drawing([fx.bom_table(11, page=0)])
        self.options(doc, limit_page_height=True)
        self.assertIn("<CurrentPage>1</CurrentPage>", self.fragment(doc))

    def test_page_group_shares_its_options(self):
        doc = self.drawing([fx.bom_table(11, group=3, limit="true"),
                            fx.bom_table(12, group=3, limit="true", page=2, y=300),
                            fx.bom_table(13, limit="true", y=500)])
        r = self.options(doc, max_page_height_mm=90, current_page=1)
        self.assertEqual(r["item_ids"], ["11", "12"])
        self.assertEqual([self.settings(doc, i)["max_page_height_mm"] for i in (11, 12, 13)], [90, 90, 200])
        self.assertEqual(self.settings(doc, 12)["current_page"], 2)  # each table its own page

    def test_joining_a_page_group_needs_equal_options(self):
        doc = self.drawing([fx.bom_table(11, group=3, limit="true"),
                            fx.bom_table(12, limit="true", height=90, page=2, y=300)])
        self.refused(doc, "MaxPageHeight", op="set_table_options", item_id=12, page_group_id=3)
        self.options(doc, 12, page_group_id=3, max_page_height_mm=200)
        self.assertEqual(self.settings(doc, 12)["page_group_id"], 3)

    def test_refusals(self):
        doc = self.drawing([fx.connection_table(11), fx.wiring_list(12), fx.bom_table(13),
                            fx.text_item(14, "x"), fx.bom_table(15, mode="Consolidated", y=300),
                            fx.connection_table(16, y=700).replace("Template>false", "Template>true")])
        for item, option, pattern in (
            (99, {"units": "mm"}, "no item with id 99"),
            (14, {"units": "mm"}, "Text"),
            (16, {"units": "mm"}, "sheet template"),
            (11, {}, "at least one option"),
            (11, {"unit": "mm"}, "unit"),
            (11, {"units": None}, "units"),
            (11, {"units": "yard"}, "units must be"),
            (11, {"precision": 9}, "precision"),
            (11, {"precision": True}, "precision"),
            (11, {"display_mode": "everything"}, "display_mode must be"),
            (11, {"limit_page_height": True}, "no page height"),
            (12, {"display_mode": "wires"}, "connection table"),
            (12, {"page_group_id": 1}, "BOM table"),
            (12, {"limit_page_height": True, "max_page_height_mm": 0}, "max_page_height_mm"),
            (12, {"limit_page_height": True, "current_page": 0}, "current_page"),
            (13, {"data_source": "board"}, "project"),
            (13, {"view_mode": "tree"}, "view_mode must be"),
            (15, {"not_fitted": "all"}, "consolidated"),
        ):
            with self.subTest(option=option):
                self.refused(doc, pattern, op="set_table_options", item_id=item, **option)
        self.refused(doc, "item_id or item_ids", op="set_table_options", units="mm")
        self.refused(doc, "display_mode", op="set_table_options", item_ids=[11, 12], display_mode="wires")

    def test_several_tables(self):
        doc = self.drawing([fx.connection_table(11), fx.connection_table(12, y=300), fx.wiring_list(13)])
        r = self.apply(doc, op="set_table_options", item_ids=[12, 11, 13], units="mil")
        self.assertEqual(r["item_ids"], ["11", "12", "13"])
        self.assertEqual([self.settings(doc, i)["units"] for i in (11, 12, 13)], ["mil"] * 3)


class TableColumnTests(_Drawing):
    def shown(self, doc, item_id=11):
        return [c["name"] for c in self.settings(doc, item_id)["columns"]]

    def test_hide_show_rename_resize(self):
        doc = self.drawing([fx.connection_table(11)])
        r = self.columns(doc, columns=[
            {"name": "Color", "visible": False},
            {"name": "crimp", "visible": True, "caption": "Contact & seal"},
            {"name": "Length", "width_mm": 25.4, "align": "right", "sort": -2},
        ])
        self.assertEqual(self.shown(doc), ["Pin", "Length", "Crimp"])
        text = self.fragment(doc)
        # Altium finds a column by type and Name: only the caption is renamed
        self.assertIn("<Caption>Contact &amp; seal</Caption><ColumnType>7</ColumnType>"
                      "<HorizontalAlignment>1</HorizontalAlignment><Name>Crimp</Name>", text)
        self.assertIn("<HorizontalAlignment>2</HorizontalAlignment><Name>Length</Name>"
                      "<Order>2</Order><SortIndex>-2</SortIndex><Visible>true</Visible>"
                      "<Width>96</Width>", text)
        self.assertIn({"item_id": "11", "column": "Color", "option": "visible", "was": True, "now": False},
                      r["changes"])
        self.assertEqual(self.settings(doc)["columns"][1]["sort"], -2)

    def test_order(self):
        doc = self.drawing([fx.connection_table(11)])
        self.columns(doc, order=["Length", "Pin", "Color"])
        self.assertEqual(self.shown(doc), ["Length", "Pin", "Color"])
        orders = re.findall(r"<Order>(\d+)</Order>", self.fragment(doc))
        self.assertEqual(sorted(orders), list("01234"))

    def test_order_with_doubled_numbers(self):
        columns = fx.column(0, "Pin", 0) + fx.column(3, "Color", 0) + fx.column(5, "Length", 0)
        doc = self.drawing([fx.connection_table(11, columns)])
        self.columns(doc, order=["Length", "Color", "Pin"])
        self.assertEqual(self.shown(doc), ["Length", "Color", "Pin"])

    def test_adds_a_column_the_file_does_not_have(self):
        doc = self.drawing([fx.connection_table(11)])
        self.columns(doc, columns=[{"name": "Seal"}, {"name": "Spool"}])
        self.assertEqual(self.shown(doc), ["Pin", "Color", "Length", "Seal", "Spool"])
        self.assertIn("<ColumnType>11</ColumnType>", self.fragment(doc))
        self.assertIn("<ColumnType>4</ColumnType><HorizontalAlignment>1</HorizontalAlignment>"
                      "<Name>Spool</Name><Order>6</Order>", self.fragment(doc))

    def test_a_column_type_names_one_column_only(self):
        doc = self.drawing([fx.connection_table(11)])
        # "Finish" is the first wire parameter column: its type is no name
        self.refused(doc, "no column 'parameter'", op="set_table_columns", item_id=11,
                     columns=[{"name": "parameter", "visible": False}])
        self.columns(doc, columns=[{"name": "WireColor", "caption": "Colour"}])
        self.assertIn("<Caption>Colour</Caption><ColumnType>3</ColumnType>", self.fragment(doc))
        twice = fx.column(0, "Pin", 0) + fx.column(3, "Color", 1) + fx.column(3, "Color", 2)
        doc = self.drawing([fx.connection_table(11, twice)])
        for name in ("WireColor", "Color"):
            self.refused(doc, "2 columns", op="set_table_columns", item_id=11,
                         columns=[{"name": name, "visible": False}])

    def test_a_wire_parameter_called_like_another_column(self):
        columns = (fx.column(4, "Gauge", 0) + fx.column(4, "gauge", 1)
                   + fx.column(4, "Pin", 2) + fx.column(0, "Pin", 3))
        doc = self.drawing([fx.connection_table(11, columns)])
        self.columns(doc, columns=[{"name": "gauge", "caption": "small"}, {"name": "Pin", "caption": "own"}])
        text = self.fragment(doc)
        self.assertRegex(text, "<Caption>small</Caption><ColumnType>4</ColumnType><[^/]*/HorizontalAlignment><Name>gauge<")
        self.assertIn("<Caption>own</Caption><ColumnType>0</ColumnType>", text)
        self.refused(doc, "2 columns", op="set_table_columns", item_id=11, columns=[{"name": "GAUGE", "visible": False}])

    def test_bom_columns(self):
        doc = self.drawing([fx.bom_table(11, group=2), fx.bom_table(12, group=2, page=2, y=300)])
        r = self.columns(doc, columns=[
            {"name": "Line #", "visible": False},
            {"name": "Part Number", "width_mm": 50.8, "align": "left", "sort": 1},
        ], order=["Part Number", "Designator"])
        self.assertEqual(r["item_ids"], ["11", "12"])
        for item in (11, 12):
            self.assertEqual(self.shown(doc, item), ["Part Number", "Designator"])
        self.assertIn(
            "<ShowedColumns><BomColumnInfo><Align>Left</Align><DataType>0</DataType><Id>0</Id>"
            "<Name>Part Number</Name><Order>true</Order><SourcePattern>{Part Number}</SourcePattern>"
            "<Width>192</Width></BomColumnInfo><BomColumnInfo><Align>Center</Align><DataType>0"
            "</DataType><Id>1</Id><Name>Designator</Name>", self.fragment(doc))

    def test_bom_column_without_data(self):
        doc = self.drawing([fx.bom_table(11)])
        self.refused(doc, "Part Number", op="set_table_columns", item_id=11,
                     columns=[{"name": "Prt Number"}])
        r = self.columns(doc, columns=[{"name": "Remark", "allow_unknown": True}])
        self.assertIn("Remark", " ".join(r["notes"]))
        self.assertEqual(self.shown(doc), ["Line #", "Designator", "Remark"])
        self.columns(doc, columns=[{"name": "quantity"}])  # Altium's own columns are known
        self.assertEqual(self.shown(doc)[-1], "Quantity")
        self.assertIn("<DataType>2</DataType><Id>3</Id><Name>Quantity</Name>", self.fragment(doc))

    def test_refusals(self):
        odd = fx.column(0, "Pin", 0) + fx.column(3, "Colour", 1) + fx.column(5, "Length", 2)
        doc = self.drawing([fx.connection_table(11), fx.connection_table(12, odd, y=300),
                            fx.bom_table(13), fx.connection_table(14, "", y=500)])
        one = [{"name": "Pin", "width_mm": 5}]
        for item, columns, order, pattern in (
            (11, None, None, "columns and / or order"),
            (11, [{"name": "Nope"}], None, "Nope"),
            (11, [{"width_mm": 5}], None, "name"),
            (11, [{"name": "Pin", "size": 5}], None, "size"),
            (11, [{"name": "Pin", "width_mm": -1}], None, "width_mm"),
            (11, [{"name": "Pin", "align": "middle"}], None, "align"),
            (11, [{"name": "Pin", "caption": "a\x01"}], None, "control character"),
            (11, one + one, None, "twice"),
            (11, [{"name": n, "visible": False} for n in ("Pin", "Color", "Length")], None, "last"),
            (11, None, ["Pin", "Color"], "Length"),
            (11, None, ["Pin", "Color", "Length", "Crimp"], "Crimp"),
            (11, [{"name": "Color", "sort": 1}], None, "sort"),
            (12, one, None, "Colour"),
            (13, [{"name": "Designator", "caption": "Ref"}], None, "BOM document"),
            (13, [{"name": "Designator", "sort": 2}], None, "sort"),
            (13, [{"name": "Quantity", "visible": False}], None, "not shown"),
            (14, one, None, "copy_table_format"),
        ):
            with self.subTest(columns=columns, order=order):
                op = {"op": "set_table_columns", "item_id": item}
                if columns is not None:
                    op["columns"] = columns
                if order is not None:
                    op["order"] = order
                self.refused(doc, pattern, **op)


if __name__ == "__main__":
    unittest.main()
