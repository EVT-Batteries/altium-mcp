"""Note elements, and callouts that show a BOM item, a note item or a
component parameter (harness_drawing_notes, add_callout): file edits on
synthetic drawings, no Altium."""

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import drawing_fixture as fx
from test_drawing_tables import _Drawing

A, B, C = "a" * 32, "b" * 32, "c" * 32


class NoteTests(_Drawing):
    def setUp(self):
        super().setUp()
        self.doc = self.drawing([
            fx.note(11, [fx.note_element(A, "one"), fx.note_element(B, "two", 2), fx.note_element(C, "three")]),
            fx.component_view(12), fx.note(13, [fx.note_element("d" * 32, "alone")], y=900),
            fx.text_item(14, "x"),
        ])

    def edit(self, **kw):
        return self.apply(self.doc, op="edit_note_element", item_id=11, **kw)

    def elements(self):
        return re.findall(r"<Id>(\w{32})</Id><Postfix>.</Postfix><Text>([^<]*)<", self.fragment(self.doc))

    def test_add_takes_the_look_of_its_neighbour(self):
        r = self.edit(action="add", text="a < b\r\nc", at=2)
        found = self.elements()
        self.assertEqual([t for _, t in found], ["one", "a &lt; b\nc", "two", "three"])
        self.assertEqual(len({i for i, _ in found}), 4)
        self.assertIn(f"<FirstLineIndent>3</FirstLineIndent><Id>{found[1][0]}</Id><Postfix>)</Postfix>",
                      self.doc.xml)
        self.assertEqual(r["index"], 2)
        self.assertEqual(r["texts"], ["one", "a < b\nc", "two", "three"])
        self.edit(action="add", text="last", border="hexagon")
        self.assertEqual(self.fragment(self.doc).count("<BorderStyle>None</BorderStyle><BorderStyleV2>9<"), 1)
        self.assertEqual(self.elements()[-1][1], "last")

    def test_move_and_remove_keep_ids_and_tell_renumbered_callouts(self):
        r = self.apply(self.doc, op="add_callout", item_id=12, point_mm=[1, 1],
                       sources=[{"type": "note_item", "note_item_id": 11, "index": 3}])
        callout = r["new_item_id"]
        r = self.edit(action="move", index=3, to=1)
        self.assertEqual([i for i, _ in self.elements()], [C, A, B])
        # note 13 stands above: Altium counts on through all notes
        self.assertEqual(r["renumbered_callouts"], [{"item_id": callout, "was": 4, "now": 2}])
        self.refused(self.doc, f"callout {callout}", op="edit_note_element", item_id=11, action="remove", index=1)
        self.edit(action="remove", index=2)
        self.assertEqual([i for i, _ in self.elements()], [C, B])

    def callout_to(self, note, index):
        return self.apply(self.doc, op="add_callout", item_id=12, point_mm=[1, 1],
                          sources=[{"type": "note_item", "note_item_id": note, "index": index}])["new_item_id"]

    def numbers(self):
        return {e["text"]: e["number"] for e in self.doc.note_elements().values()}

    def test_numbers_run_through_all_notes(self):
        self.assertEqual(self.numbers(), {"alone": 1, "one": 2, "two": 3, "three": 4})
        self.assertEqual(self.doc.item(11).summary(self.doc.note_elements())["first_number"], 2)
        # over, then down: the left note first, then the higher one, then the lower id
        self.doc = self.drawing([
            fx.note(15, [fx.note_element(A, "right")], x=800, y=900),
            fx.note(14, [fx.note_element(B, "twin")], x=700, y=600),
            fx.note(9, [fx.note_element(C, "low id")], x=700, y=600),
            fx.note(13, [fx.note_element("d" * 32, "lower")], x=700, y=500),
        ])
        self.assertEqual(self.numbers(), {"low id": 1, "twin": 2, "lower": 3, "right": 4})
        self.doc.xml = self.doc.xml.replace("<RemoveLeadingZeros>", "<NotesOrder>1</NotesOrder><RemoveLeadingZeros>")
        self.assertEqual(self.numbers(), {"right": 1, "low id": 2, "twin": 3, "lower": 4})

    def test_a_note_tells_its_top_left_corner(self):
        s = self.doc.item(13).summary(self.doc.note_elements())
        self.assertEqual((s["x_mm"], s["y_mm"], s["position"]), (185.208, 238.125, "top_left"))
        self.assertNotIn("width_mm", s)

    def test_a_move_writes_the_corner_altium_reads(self):
        self.apply(self.doc, op="move_item", item_id=13, x_mm=25.4, y_mm=50.8)
        self.assertIn("<StartPoint><X>96", self.fragment(self.doc, 13))
        s = self.doc.item(13).summary()
        self.assertEqual((s["x_mm"], s["y_mm"]), (25.4, 50.8))
        self.refused(self.doc, "top-left corner", op="move_item", item_id=13, x_mm=1, y_mm=1, clear=True)

    def test_an_unknown_position_gives_no_number(self):
        lost = fx.note(15, [fx.note_element(A, "lost")], x=None)
        self.doc = self.drawing([lost])
        self.assertEqual(self.numbers(), {"lost": 1})  # alone on its page: nothing to order
        self.doc = self.drawing([lost, fx.note(11, [fx.note_element(B, "one"), fx.note_element(C, "two")]),
                                 fx.component_view(12)])
        second = ("</Page><Page><Id>2</Id><Items>" + fx.note(16, [fx.note_element("e" * 32, "next")])
                  + "</Items><TemplateFileName></TemplateFileName></Page></Pages>")
        self.doc.xml = self.doc.xml.replace("</Page></Pages>", second)
        self.assertEqual(self.numbers(), {"lost": None, "one": None, "two": None, "next": 4})
        s = self.doc.item(15).summary(self.doc.note_elements())
        self.assertIsNone(s["first_number"])
        self.assertNotIn("x_mm", s)
        callout = self.callout_to(11, 2)
        source = self.doc.item(callout).summary(self.doc.note_elements())["sources"][0]
        self.assertEqual((source["note"]["index"], source["note"]["number"]), (2, None))

    def test_numbers_go_on_over_the_pages(self):
        second = ("</Page><Page><Id>2</Id><Items>"
                  + fx.note(15, [fx.note_element("e" * 32, "next page")], x=1, y=1600)
                  + "</Items><TemplateFileName></TemplateFileName></Page></Pages>")
        self.doc.xml = self.doc.xml.replace("</Page></Pages>", second)
        self.assertEqual(self.numbers()["next page"], 5)

    def test_an_edit_renumbers_the_callouts_of_other_notes(self):
        first, last = self.callout_to(13, 1), self.callout_to(11, 3)
        r = self.apply(self.doc, op="edit_note_element", item_id=13, action="add", text="new")
        self.assertEqual(r["renumbered_callouts"], [{"item_id": last, "was": 4, "now": 5}])
        r = self.apply(self.doc, op="edit_note_element", item_id=13, action="set", index=2, text="x")
        self.assertNotIn("renumbered_callouts", r)
        r = self.apply(self.doc, op="edit_note_element", item_id=13, action="move", index=1, to=2)
        self.assertEqual(r["renumbered_callouts"], [{"item_id": first, "was": 1, "now": 2}])

    def test_moving_copying_and_deleting_a_note_renumbers(self):
        first, last = self.callout_to(13, 1), self.callout_to(11, 3)
        r = self.apply(self.doc, op="move_item", item_id=13, x_mm=190, y_mm=250)  # right of note 11
        self.assertEqual(r["renumbered_callouts"], [
            {"item_id": first, "was": 1, "now": 4}, {"item_id": last, "was": 4, "now": 3}])
        r = self.apply(self.doc, op="copy_item", item_id=13, x_mm=10, y_mm=50)
        self.assertEqual(r["renumbered_callouts"], [
            {"item_id": first, "was": 4, "now": 5}, {"item_id": last, "was": 3, "now": 4}])
        r = self.apply(self.doc, op="delete_item", item_id=r["new_item_id"])
        self.assertEqual([c["now"] for c in r["renumbered_callouts"]], [4, 3])
        r = self.apply(self.doc, op="move_item", item_id=14, x_mm=10, y_mm=50)  # a text
        self.assertNotIn("renumbered_callouts", r)

    def test_set_writes_both_border_keys_only(self):
        before = self.doc.xml
        r = self.edit(action="set", index=1, border="box")
        self.assertEqual(fx.only_change(before, self.doc.xml),
                         ("None</BorderStyle><BorderStyleV2>0", "Box</BorderStyle><BorderStyleV2>5"))
        self.assertEqual(r["changes"], [{"index": 1, "option": "border", "was": "none", "now": "box"}])
        r = self.edit(action="set", index=1, text="new")
        self.assertEqual(r["changes"], [{"index": 1, "option": "text", "was": "one", "now": "new"}])

    def test_refusals(self):
        for item, kw, pattern in (
            (14, {"action": "add", "text": "x"}, "Text"),
            (13, {"action": "remove", "index": 1}, "only element"),
            (11, {"action": "remove", "index": 4}, "index"),
            (11, {"action": "drop", "index": 1}, "action must be"),
            (11, {"action": "add"}, "text"),
            (11, {"action": "add", "text": " "}, "text"),
            (11, {"action": "add", "text": "x", "at": 9}, "at"),
            (11, {"action": "add", "text": "x", "index": 1}, "index"),
            (11, {"action": "set", "index": 1}, "text and / or border"),
            (11, {"action": "set", "index": 1, "border": "star"}, "border must be"),
            (11, {"action": "move", "index": 1}, "to"),
        ):
            with self.subTest(kw=kw):
                self.refused(self.doc, pattern, op="edit_note_element", item_id=item, **kw)


class CalloutTests(_Drawing):
    def setUp(self):
        super().setUp()
        self.doc = self.drawing([
            fx.component_view(11), fx.component_view(12, "X9", x=500),
            fx.note(13, [fx.note_element(A, "one"), fx.note_element(B, "two")]),
            fx.wiring_list(14, x=1200),
        ])

    def add(self, item_id=11, **kw):
        return self.apply(self.doc, op="add_callout", item_id=item_id, point_mm=[1, 2], **kw)

    def callout(self, r):
        item = self.doc.item(r["new_item_id"])
        return item.summary(self.doc.note_elements()), self.fragment(self.doc, r["new_item_id"])

    def test_bom_item(self):
        s, text = self.callout(self.add(sources=[{"type": "bom_item"}], border="circle"))
        self.assertEqual((s["callout_type"], s["target"]), ("bom_item", "P1"))
        self.assertIn("<SourceType>BomItem</SourceType><SourceTypeV2>2</SourceTypeV2>", text)
        self.assertIn("<BorderStyle>Circle</BorderStyle><BorderStyleV2>2</BorderStyleV2>", text)
        self.assertIn("<GroupId>GI</GroupId>", text)
        self.assertNotIn("text", s)

    def test_a_bom_item_without_a_line_number_is_refused(self):
        def drawing(lines):
            return self.drawing([fx.component_view(11)], bom_sets=[fx.bom_set(lines=lines)])

        line = [{"type": "component_parameter", "parameter": "Line #"}]
        for sources in ([{"type": "bom_item"}], [{"type": "bom_item"}, {"type": "custom", "text": "A"}], line):
            with self.subTest(sources=sources):
                self.refused(drawing(("", "7")), "Set line numbers", op="add_callout", item_id=11,
                             point_mm=[1, 2], sources=sources)
        self.doc = drawing(("12", ""))
        self.assertEqual(self.add(sources=[{"type": "bom_item"}])["bom_line"], "12")
        self.add(sources=line)

    def test_rows_without_the_column_are_counted(self):
        # as without a BOM document in the project: P1 is the second row
        self.doc = self.drawing([fx.component_view(11)], bom_sets=[fx.bom_set(designators=("W1", "P1"))])
        self.assertEqual(self.add(sources=[{"type": "bom_item"}])["bom_line"], "2")

    def test_note_item(self):
        s, text = self.callout(self.add(sources=[{"type": "note_item", "note_item_id": 13, "index": 2}]))
        self.assertEqual(s["sources"], [
            {"type": "note_item", "note": {"item_id": "13", "index": 2, "number": 2, "text": "two"}}])
        self.assertIn(f"<NoteElementId>{B}</NoteElementId><SourceType>NoteItem</SourceType>", text)

    def test_component_parameter(self):
        s, text = self.callout(self.add(sources=[{"type": "component_parameter", "parameter": "part number"}]))
        self.assertEqual(s["sources"], [{"type": "component_parameter", "parameter": "Part Number"}])
        self.assertIn("<BomColumnType>Parameters</BomColumnType><BomColumnTypeV2>31</BomColumnTypeV2>", text)
        _, text = self.callout(self.add(sources=[{"type": "component_parameter", "parameter": "Library Ref"}]))
        self.assertIn("<BomColumnType>SourceLibReference</BomColumnType><BomColumnTypeV2>18<", text)

    def test_a_parameter_this_component_has_no_value_for(self):
        source = [{"type": "component_parameter", "parameter": "Part Number"}]
        value = "<m_Item2>PN-1</m_Item2>"
        for stored in ("<m_Item2></m_Item2>", "<m_Item2> </m_Item2>", '<m_Item2 i:nil="true"/>'):
            with self.subTest(stored=stored):  # the first row is P1's, W1 keeps its value
                doc = self.drawing([fx.component_view(11)])
                doc.xml = doc.xml.replace(value, stored, 1)
                self.refused(doc, "P1 has no value", op="add_callout", item_id=11, point_mm=[1, 2], sources=source)
        doc = self.drawing([fx.component_view(11)])
        doc.xml = doc.xml.replace("Part Number", "Old Number", 1)
        self.refused(doc, "P1 has no value", op="add_callout", item_id=11, point_mm=[1, 2], sources=source)
        # one of Altium's own columns, in no row at all
        self.refused(doc, "P1 has no value", op="add_callout", item_id=11, point_mm=[1, 2],
                     sources=[{"type": "component_parameter", "parameter": "Height"}])
        # the line number is counted when the row stores none
        self.apply(doc, op="add_callout", item_id=11, point_mm=[1, 2],
                   sources=[{"type": "component_parameter", "parameter": "Line #"}])

    def test_several_sources_have_one_anchor_each(self):
        r = self.add(sources=[{"type": "bom_item"}, {"type": "custom", "text": "A & B", "point_mm": [3, 4]}])
        s, text = self.callout(r)
        self.assertEqual([x["type"] for x in s["sources"]], ["bom_item", "custom"])
        self.assertEqual([t["target"] for t in s["targets"]], ["P1", "P1"])
        anchors, sources = text.split("<TargetAnchors>")[1].split("</Anchors>")
        self.assertEqual((anchors.count("<DimensionAnchor>"), sources.count("<CalloutSource>")), (2, 2))
        # the older members hold the first source and anchor only
        old = text.split("<TargetAnchors>")[0]
        self.assertEqual((old.count("<CalloutSource>"), old.count("<TargetAnchor>")), (1, 1))
        self.assertEqual(len(set(re.findall(r"<SnapIdV2>([^<]*)<", anchors))), 2)

    def test_the_text_form_still_works(self):
        r = self.add(text="Pin 1")
        self.assertEqual(r["text"], "Pin 1")
        self.assertEqual(self.callout(r)[0]["text"], "Pin 1")

    def test_a_table_without_stored_rows_is_told(self):
        self.doc = self.drawing([fx.component_view(11)], bom_sets=[])
        r = self.add(sources=[{"type": "bom_item"}])
        self.assertIn("import_harness_changes", " ".join(r["notes"]))
        self.assertIn("Set line numbers", " ".join(r["notes"]))
        self.assertNotIn("bom_line", r)

    def test_the_first_bom_table_gives_the_rows(self):
        sets = [fx.bom_set(designators=("X9",)), fx.bom_set("Consolidated", designators=("P1",))]
        self.doc = self.drawing([fx.component_view(11), fx.bom_table(12, mode="Consolidated")], bom_sets=sets)
        self.add(sources=[{"type": "bom_item"}])
        self.doc = self.drawing([fx.component_view(11), fx.bom_table(12)], bom_sets=sets)
        self.refused(self.doc, r"\[N/A\]", op="add_callout", item_id=11, point_mm=[1, 2],
                     sources=[{"type": "bom_item"}])

    def test_refusals(self):
        for item, kw, pattern in (
            (14, {"text": "x"}, "component view"),
            (11, {}, "text"),
            (11, {"text": "x", "sources": [{"type": "bom_item"}]}, "text or sources"),
            (11, {"sources": []}, "sources"),
            (11, {"sources": [{"type": "via_structure"}]}, "type must be"),
            (11, {"sources": [{"type": "custom"}]}, "text"),
            (11, {"sources": [{"type": "bom_item", "text": "4"}]}, "text"),
            (11, {"sources": [{"type": "note_item", "note_item_id": 13, "index": 3}]}, "index"),
            (11, {"sources": [{"type": "note_item", "note_item_id": 14, "index": 1}]}, "not a note"),
            (11, {"sources": [{"type": "note_item", "note_item_id": 13, "index": 1}], "border": "box"}, "note"),
            (11, {"sources": [{"type": "component_parameter", "parameter": "Colour"}]}, "Part Number"),
            (11, {"sources": [{"type": "component_parameter"}]}, "parameter"),
            (11, {"text": "x", "border": "star"}, "border must be"),
            (11, {"sources": [{"type": "bom_item"}, {"type": "custom", "text": "x"}], "border": "circle"}, "first"),
        ):
            with self.subTest(kw=kw):
                self.refused(self.doc, pattern, op="add_callout", item_id=item, point_mm=[1, 2], **kw)
        self.refused(self.doc, "no projection|BOM", op="add_callout", item_id=12, point_mm=[1, 2],
                     sources=[{"type": "bom_item"}])


if __name__ == "__main__":
    unittest.main()
