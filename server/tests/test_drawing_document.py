"""Units, precision, decimal separator and title block parameters of a
Draftsman drawing (harness_drawing_document), and the shared XML member
writer: file edits on synthetic drawings, no Altium."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import drawing_fixture as fx
from test_drawing_tables import _Drawing

from harness_drawing_fields import put_member, set_member
from harness_drawing_info import document_info


class MemberTests(unittest.TestCase):
    def test_place_of_a_new_member(self):
        self.assertEqual(set_member("<A/>", "B", 1), "<A><B>1</B></A>")
        self.assertEqual(set_member('<A x="1"></A>', "B", True), '<A x="1"><B>true</B></A>')
        # base members first, then ordinal order: capitals before small letters
        self.assertEqual(
            set_member("<A><Id>1</Id><BoardSourceName/><Zed/></A>", "Alpha", "x&y"),
            "<A><Id>1</Id><BoardSourceName/><Alpha>x&amp;y</Alpha><Zed/></A>",
        )
        self.assertEqual(set_member("<A><Id>1</Id></A>", "B", 2), "<A><Id>1</Id><B>2</B></A>")

    def test_a_nested_member_of_the_same_name_is_left(self):
        self.assertEqual(
            put_member("<A><B><C>1</C></B><C>2</C></A>", "C", "<C>3</C>"),
            "<A><B><C>1</C></B><C>3</C></A>",
        )


class DocumentOptionTests(_Drawing):
    def test_units_precision_separator(self):
        own = fx.connection_table(12, y=300).replace(
            "<UseDocumentUnits>true", "<UseDocumentUnits>false"
        )
        doc = self.drawing([fx.connection_table(11), own, fx.bom_table(13)])
        r = self.apply(doc, op="set_document_options", units="in", precision=3, decimal_separator=",")
        info = document_info(doc.xml)
        self.assertEqual((info["units"], info["precision"], info["decimal_separator"]), ("in", 3, ","))
        self.assertIn("<MeasurementSystem>Inches</MeasurementSystem>"
                      "<MeasurementSystemV2>2</MeasurementSystemV2>", doc.xml)
        self.assertEqual(r["changes"], [
            {"option": "units", "was": "mm", "now": "in"},
            {"option": "precision", "was": 2, "now": 3},
            {"option": "decimal_separator", "was": ".", "now": ","},
        ])
        self.assertEqual(r["tables_with_own_units"], ["12"])

    def test_older_file_gets_the_newer_keys_in_place(self):
        doc = self.drawing([fx.connection_table(11)], v2_units=False, older_options=True)
        self.apply(doc, op="set_document_options", units="cm", precision=0)
        self.assertIn("<MeasurementSystem>Metric</MeasurementSystem>"
                      "<MeasurementSystemV2>3</MeasurementSystemV2><Pages>", doc.xml)
        self.assertIn("</DecimalSeparator><PrimaryNominalPrecision>0</PrimaryNominalPrecision>"
                      "<RemoveLeadingZeros>", doc.xml)

    def test_only_what_was_asked_changes(self):
        doc = self.drawing([fx.connection_table(11)])
        before = doc.xml
        r = self.apply(doc, op="set_document_options", precision=4)
        self.assertEqual(fx.only_change(before, doc.xml), ("2", "4"))
        self.assertEqual(len(r["changes"]), 1)
        before = doc.xml
        r = self.apply(doc, op="set_document_options", decimal_separator=",")
        self.assertEqual(fx.only_change(before, doc.xml), (".", ","))
        self.assertEqual(r["changes"], [{"option": "decimal_separator", "was": ".", "now": ","}])

    def test_refusals(self):
        doc = self.drawing([fx.connection_table(11)])
        for option, pattern in (({}, "units"), ({"units": "document"}, "units must be"),
                                ({"precision": 6}, "precision"), ({"decimal_separator": ";"}, "decimal_separator"),
                                ({"scale": 2}, "scale"), ({"units": None}, "units")):
            with self.subTest(option=option):
                self.refused(doc, pattern, op="set_document_options", **option)


class ParameterTests(_Drawing):
    def drawing_with(self, parameters="", text="=Title 1"):
        return self.drawing([fx.text_item(11, text)], parameters=parameters)

    def set(self, doc, values, **kw):
        return self.apply(doc, op="set_parameters", parameters=values, **kw)

    def test_type_and_clear(self):
        doc = self.drawing_with(fx.parameter("CheckedBy") + fx.parameter("Drawing No"))
        before = doc.xml
        r = self.set(doc, {"CheckedBy": "R & D"})
        self.assertEqual(r["changes"], [{"parameter": "CheckedBy", "was": None, "now": "R & D"}])
        self.assertEqual(document_info(doc.xml)["parameters"]["values"], {"CheckedBy": "R & D"})
        self.set(doc, {"CheckedBy": None})
        self.assertEqual(doc.xml, before)

    def test_a_name_an_item_shows_is_added(self):
        doc = self.drawing_with()
        self.set(doc, {"Title 1": "Cover"})
        self.assertIn('<Parameters><DrawingDocumentParameterData><Name>Title 1</Name><Value>Cover</Value>'
                      '<Version i:nil="true"/></DrawingDocumentParameterData></Parameters>', doc.xml)
        self.refused(doc, "add", op="set_parameters", parameters={"Title 2": "x"})
        self.set(doc, {"Title 2": "x"}, add=True)
        self.assertEqual(document_info(doc.xml)["parameters"]["values"], {"Title 1": "Cover", "Title 2": "x"})

    def test_a_value_of_the_project_or_layout_is_not_hidden_silently(self):
        doc = self.drawing_with()
        self.refused(doc, "'B'.*project", op="set_parameters", parameters={"Customer": "C"})
        self.refused(doc, "'A'.*layout", op="set_parameters", parameters={"DrawnBy": "C"})
        r = self.set(doc, {"Customer": "C"}, override=True)
        self.assertEqual(r["changes"][0]["hides"], {"source": "project", "value": "B"})
        r = self.set(doc, {"Customer": None})  # the project's value shows again
        self.assertEqual(r["changes"][0]["shows"], {"source": "project", "value": "B"})

    def test_names_altium_works_out_itself(self):
        doc = self.drawing_with()
        for name in ("VariantName", "BoardArea", "BoardDensity", "BoardHeight", "BoardWidth",
                     "ComponentsArea", "Hole_Size_Min", "Total_Thickness", "ViewScale", "HoleName"):
            with self.subTest(name=name):
                self.refused(doc, "works out", op="set_parameters", parameters={name: "x"},
                             add=True, override=True)

    def test_a_star_is_no_value(self):
        doc = self.drawing_with()
        for old, new in ((">A<", ">*<"), (">B<", ">*<")):
            doc.xml = doc.xml.replace(old, new)
        r = self.set(doc, {"DrawnBy": "C", "Customer": "D"})
        self.assertEqual([c["now"] for c in r["changes"]], ["C", "D"])

    def test_refusals(self):
        doc = self.drawing_with(fx.parameter("CheckedBy"))
        for values, pattern in (
            ({}, "parameters"), (["x"], "parameters"),
            ({"SheetNumber": "3"}, "works out"), ({"Revision": "B"}, "project"),
            ({"checkedby": "x"}, "CheckedBy"), ({"customer": "x"}, "Customer"),
            ({"CheckedBy": ""}, "null"), ({"CheckedBy": 3 + 0j}, "text"),
            ({"Drawing No": None}, "not typed"), ({"CheckedBy": "a\x02"}, "control character"),
        ):
            with self.subTest(values=values):
                self.refused(doc, pattern, op="set_parameters", parameters=values)

    def test_a_drawing_without_the_list(self):
        doc = self.drawing_with()
        doc.xml = doc.xml.replace("<Parameters></Parameters>", "")
        self.set(doc, {"Title 1": "Cover"})
        self.assertIn("</Pages><Parameters><DrawingDocumentParameterData>", doc.xml)


class ViewScaleTests(_Drawing):
    def test_a_detail_view_takes_a_scale(self):
        view = (
            f'<Item i:type="BoardDetailViewData"><Id>11</Id>{fx.HEAD}<ElementItems/>'
            "<CustomScale>1</CustomScale><Scale><Denominator>1</Denominator><Numenator>1"
            "</Numenator></Scale><UseCustomScale>false</UseCustomScale></Item>"
        )
        doc = self.drawing([view, fx.connection_table(12)])
        self.assertEqual(self.apply(doc, op="set_view_scale", item_id=11, scale=4)["scale"], "4:1")
        self.assertIn("<Numenator>4</Numenator>", doc.xml)
        self.refused(doc, "not a view", op="set_view_scale", item_id=12, scale=2)

    def test_scale_must_be_a_number(self):
        doc = self.drawing([fx.component_view(11)])
        for scale in ("big", 0, 1e-320, 1e-12, 10000):
            with self.subTest(scale=scale):
                self.refused(doc, "scale", op="set_view_scale", item_id=11, scale=scale)


if __name__ == "__main__":
    unittest.main()
