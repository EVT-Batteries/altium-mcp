"""Callouts on a layout view: what they snap to in the stored layout picture."""

import base64
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import drawing_fixture as fx
from PIL import Image

import harness_drawing as hd

MM = 25.4 / 96  # a page unit


def op_data(kind, body="", designation=0, pen=-1, pattern=False):
    fill = "<FillPattern>AAAA</FillPattern>" if pattern else '<FillPattern i:nil="true"/>'
    return (
        f'<GeometryOperationData i:type="GeometryOperation{kind}Data"><FillId>-1</FillId>{fill}'
        f"<PenId>{pen}</PenId><SnapDesignation>{designation}</SnapDesignation>{body}"
        "</GeometryOperationData>"
    )


def group(name, *content):
    named = f"<Designator>{name}</Designator>" if name else '<Designator i:nil="true"/>'
    return op_data("BeginGroup", named) + "".join(content) + op_data("EndGroup")


def points(*xy):
    return "".join(f"<PointData><X>{x}</X><Y>{y}</Y></PointData>" for x, y in xy)


def line(*xy):
    return op_data("Line", f"<Points>{points(*xy)}</Points>", 11, 3)


def polygon(*xy, **kw):
    return op_data(
        "Polygons", f"<Points><ArrayOfPointData>{points(*xy)}</ArrayOfPointData></Points>", **kw
    )


def rect(tag, x, y, w, h):
    return f"<{tag}><Height>{h}</Height><Width>{w}</Width><X>{x}</X><Y>{y}</Y></{tag}>"


def image(x, y, w, h):
    """A bitmap of 10 x 10 pixels, drawn in 2..7 only."""
    png = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    png.paste((9, 9, 9, 255), (2, 2, 8, 8))
    data = io.BytesIO()
    png.save(data, "PNG")
    text = base64.b64encode(data.getvalue()).decode()
    return op_data("Image", f"<Bitmap>{text}</Bitmap>{rect('Dest', x, y, w, h)}", 11)


def string(x, y):
    return op_data("String", f"<Location><X>{x}</X><Y>{y}</Y></Location><Text>T</Text>")


ARRAY = 'xmlns:a="http://schemas.microsoft.com/2003/10/Serialization/Arrays"'


def parts(ids):
    if not ids:
        return f'<AssociatedParts i:nil="true" {ARRAY}/>'
    return f"<AssociatedParts {ARRAY}>{''.join(f'<a:string>{i}</a:string>' for i in ids)}</AssociatedParts>"


def connection_point(ident, x, y, ids=()):
    return (
        f"<ConnectionPointInfoData>{parts(ids)}<Id>{ident}</Id>"
        f"<Location><X>{x}</X><Y>{y}</Y></Location></ConnectionPointInfoData>"
    )


def component(name, ids=(), cavity=()):
    held = "".join(f"<CavityPartData><PartId>{i}</PartId></CavityPartData>" for i in cavity)
    return (
        f"<HarnessComponentData>{parts(ids)}<CavityParts>{held}</CavityParts>"
        f"<Designator>{name}</Designator></HarnessComponentData>"
    )


# content: x 100 to 500, y 200 to 300 (down)
GEOMETRY = (
    group("P1", group("", group("", image(100, 200, 100, 100))), group("TXP1", string(150, 260))),
    group("BNDLAAAA", line((200, 250), (400, 250)), group("TXTBBBBB", string(300, 240))),
    group("COV1", polygon((220, 240), (380, 240), (380, 260), (220, 260), pen=6),
          polygon((221, 241), (222, 241), (222, 242), pattern=True)),
    group("CPNTAAAA", line((400, 250), (500, 250))),
    group("SPLCAAAA", op_data("RoundedRectangle", rect("Rect", 440, 290, 10, 10))),
    op_data("PushClip", rect("Rect", 0, 0, 999, 999)),
)


def picture(geometry=GEOMETRY, cp=(400, 250), cp_parts=(), components=None):
    inner = group("DocumentMainGroup", group("SHEETAAA", group("DocumentItemsGroup", *geometry)))
    return (
        "<LayoutDrawingData><Bounds><Height>1440</Height><Width>1920</Width><X>0</X><Y>0</Y></Bounds>"
        f"<Bundles/><Components>{components or component('P1')}</Components><ConnectionPoints>"
        f"{connection_point('CPNTAAAA', *cp, cp_parts)}</ConnectionPoints>"
        f"<GeometryOperations>{group('', group('', inner))}</GeometryOperations></LayoutDrawingData>"
    )


def layout_view(item_id=8, x=50, y=60, scale=2, rotation=0, auto=True, source="C:\\h\\H.LdrDoc"):
    return (
        f'<Item i:type="LayoutDrawingViewData"><Id>{item_id}</Id>{fx.HEAD}<ElementItems/>'
        f"<BoardSourceName>{source}</BoardSourceName><CustomScale>{scale}</CustomScale>"
        f"{fx.PLACE.format(x=x, y=y)}<RotationV2>{rotation // 90}</RotationV2>"
        "<Scale><Denominator>1</Denominator><Numenator>1</Numenator></Scale>"
        "<Size><Height>200</Height><Width>800</Width></Size><Title>L</Title>"
        f"<UseCustomScale>true</UseCustomScale><AutoSize>{str(auto).lower()}</AutoSize></Item>"
    )


def bom(designators=("P1", "W1"), ids=()):
    """The stored BOM, its components with an Id."""
    text = fx.bom_set(designators=designators)
    for name, ident in zip(designators, ids, strict=False):
        text = text.replace(
            f"<BoardComponent><Designator>{name}<",
            f"<BoardComponent><Id>{ident}</Id><Designator>{name}<",
        )
    return text


def drawing(items=None, stored=None, bom_sets=None):
    xml = fx.document(items or [layout_view()], bom_sets=bom_sets)
    styles = (
        "<FillStyles><FillStyle><Id>1</Id></FillStyle></FillStyles>"
        "<FontStyles><FontStyleData><Id>1</Id></FontStyleData></FontStyles>"
        f"{picture() if stored is None else stored}"
        "<LineStyles><LineStyleData><Id>2</Id></LineStyleData></LineStyles>"
    )
    return xml.replace("<MeasurementSystem>", f"{styles}<MeasurementSystem>", 1)


class _Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def doc(self, items=None, stored=None, bom_sets=None, name="H.HarDwf"):
        return hd.HarnessDrawing(fx.write(self.dir, drawing(items, stored, bom_sets), name))

    def add(self, doc, **op):
        op = {"op": "add_callout", "item_id": 8, **({} if "sources" in op else {"text": "T"}), **op}
        return hd.apply_operations(doc, [op])[0]

    def refused(self, doc, said, **op):
        before = doc.xml
        with self.assertRaisesRegex(hd.DrawingEditError, said):
            self.add(doc, **op)
        self.assertEqual(doc.xml, before)

    def anchor(self, doc, result):
        """(item, point, designation, view, point on the page) of the callout's snap."""
        a = hd._children(doc.item(result["new_item_id"]).element, "TargetAnchors", "Anchors")[0]
        t = lambda *p: hd._child_text(a, *p)  # noqa: E731
        return (
            t("Snap", "ItemId"),
            (float(t("Snap", "Points", "PointData", "X")), float(t("Snap", "Points", "PointData", "Y"))),
            t("Snap", "SnapDesignation"),
            t("SnapTargetItemId"),
            (float(t("PointOnPage", "X")), float(t("PointOnPage", "Y"))),
        )


class TargetTests(_Case):
    def test_the_visible_part_of_a_connector_picture(self):
        doc = self.doc()
        r = self.add(doc, target="P1", leader_mm=[-10, 0])
        self.assertEqual(self.anchor(doc, r), ("P1", (120, 245), "11", "8", (90, 170)))
        self.assertEqual((r["target"], r["target_kind"]), ("P1", "object"))
        self.assertEqual((r["x_mm"], r["y_mm"]), (round(90 * MM, 3), round(170 * MM, 3)))
        for leader, point in (([10, 0], (170, 245)), ([0, 10], (145, 220)), ([0, -9], (145, 270))):
            self.assertEqual(self.anchor(doc, self.add(doc, target="P1", leader_mm=leader))[1], point)

    def test_a_connection_point(self):
        doc = self.doc()
        r = self.add(doc, target="CPNTAAAA")
        self.assertEqual(self.anchor(doc, r), ("CPNTAAAA", (400, 250), "10", "8", (650, 160)))
        self.assertEqual(r["target_kind"], "connection_point")
        self.assertIn("<SnapId>GI|CPNTAAAA|Point: 400, 250</SnapId>", doc.xml)
        self.assertIn("<SnapDesignationDataV2>10</SnapDesignationDataV2>", doc.xml)

    def test_a_bundle_and_a_covering(self):
        doc = self.doc()
        self.assertEqual(self.anchor(doc, self.add(doc, target="BNDLAAAA"))[1:3], ((300, 250), "11"))
        r = self.add(doc, target="COV1", leader_mm=[0, 10])
        self.assertEqual(self.anchor(doc, r)[1:3], ((300, 240), "0"))

    def test_point_mm_takes_the_nearest_snap(self):
        # on the sheet from its bottom left: the bundle's left end
        r = self.add(doc := self.doc(), target="BNDLAAAA", point_mm=[205 * MM, (1440 - 252) * MM])
        self.assertEqual(self.anchor(doc, r)[1], (200, 250))

    def test_a_free_point(self):
        r = self.add(doc := self.doc(), point_mm=[300 * MM, (1440 - 280) * MM])
        name, point, designation, _, page = self.anchor(doc, r)
        self.assertEqual((name, designation, r["target_kind"]), ("ContentPoint", "0", "point"))
        for got, want in zip((*point, *page), (300, 280, 450, 100), strict=True):
            self.assertAlmostEqual(got, want)
        self.assertIn("does not follow", " ".join(r["notes"]))

    def test_the_view_turned_and_the_whole_sheet(self):
        # centre of the 800 x 200 view at (450, 160); a quarter turn left
        doc = self.doc([layout_view(rotation=90)])
        r = self.add(doc, target="CPNTAAAA")
        self.assertEqual(self.anchor(doc, r)[4], (450, 360))
        # up on the page is right on the layout
        self.assertEqual(
            self.anchor(doc, self.add(doc, target="P1", leader_mm=[0, 10]))[1], (170, 245)
        )
        doc = self.doc([layout_view(auto=False, scale=1)])
        self.assertEqual(self.anchor(doc, self.add(doc, target="CPNTAAAA"))[4], (450, 1250))

    def test_designators_from_the_layout_file(self):
        source = self.dir / "H.LdrDoc"
        source.write_bytes(b"x")
        layout = {
            "connection_points": [{"designator": "CP1", "unique_id": "CPNTAAAA"}],
            "bundles": [{"designator": "B1", "unique_id": "BNDLAAAA"},
                        {"designator": "B2", "unique_id": "GONEAAAA"}],
            "splices": [{"designator": "X", "unique_id": "CPNTAAAA"},
                        {"designator": "X", "unique_id": "BNDLAAAA"}],
        }
        doc = self.doc([layout_view(source=str(source))])
        with patch("harness_drawing.read_layout", return_value=layout):
            r = self.add(doc, target="CP1")
            self.assertEqual((r["target"], r["designator"]), ("CPNTAAAA", "CP1"))
            self.assertEqual(self.add(doc, target="B1")["target"], "BNDLAAAA")
            self.refused(doc, "B2.*import_harness_changes", target="B2")
            self.refused(doc, "2 objects", target="X")
            self.refused(doc, "no object Q9", target="Q9")
        self.refused(doc, "no object CP1.*unique id", target="CP1")

    def test_refusals(self):
        doc = self.doc()
        self.refused(doc, "give target", text="T")
        self.refused(doc, "is one point", target="CPNTAAAA", point_mm=[1, 1])
        self.refused(doc, "outside the layout sheet", point_mm=[-1, 1])
        self.refused(doc, "outside the layout sheet", point_mm=[1, 9999])
        self.refused(doc, r"point_mm is \[x, y\]", point_mm=[1])
        self.refused(doc, r"point_mm is \[x, y\]", point_mm=["a", 1])
        self.refused(doc, "no line, outline or picture", target="SPLCAAAA")
        self.refused(doc, "one point", target="P1", sources=[
            {"type": "custom", "text": "A", "point_mm": [1, 1]}])
        self.refused(self.doc(stored=""), "stores no layout picture", target="P1")
        both = self.doc([layout_view(), fx.component_view(9)])
        self.refused(both, "target .*layout view", item_id=9, target="P1", point_mm=[0, 0])


class SourceTests(_Case):
    def test_bom_line_and_parameter_of_a_connector(self):
        doc = self.doc()
        r = self.add(doc, target="P1", sources=[
            {"type": "bom_item"}, {"type": "component_parameter", "parameter": "Part Number"}])
        self.assertEqual(r["sources"], ["bom_item", "component_parameter"])
        anchors = hd._children(doc.item(r["new_item_id"]).element, "TargetAnchors", "Anchors")
        self.assertEqual(len(anchors), 2)

    def test_the_parts_printed_with_it(self):
        stored = picture(components=component("P1", ["idw"], ["idc"]))
        rows = [bom(("P1", "W1", "C1"), ("idp", "idw", "idc"))]
        doc = self.doc(stored=stored, bom_sets=rows)
        r = self.add(doc, target="P1", sources=[{"type": "bom_item"}])
        self.assertIn("2 more line numbers", " ".join(r["notes"]))
        r = self.add(doc, target="P1", border="circle", sources=[{"type": "bom_item"}])
        self.assertNotIn("notes", r)

    def test_a_connection_point_prints_its_parts_only(self):
        rows = [bom(("P1", "W1"), ("idp", "idw"))]
        doc = self.doc(stored=picture(cp_parts=["idw"]), bom_sets=rows)
        self.assertEqual(self.add(doc, target="CPNTAAAA", sources=[{"type": "bom_item"}])["sources"], ["bom_item"])
        self.refused(doc, "connection point has no parameters", target="CPNTAAAA",
                     sources=[{"type": "component_parameter", "parameter": "Part Number"}])
        self.refused(self.doc(), "no associated part", target="CPNTAAAA", sources=[{"type": "bom_item"}])

    def test_what_has_no_bom_row(self):
        doc = self.doc()
        self.refused(doc, "no row of the BOM", target="BNDLAAAA", sources=[{"type": "bom_item"}])
        self.refused(doc, "free point", point_mm=[1, 1], sources=[{"type": "bom_item"}])
        note = self.doc([layout_view(), fx.note(7, [fx.note_element("e1", "A")])])
        r = self.add(note, target="BNDLAAAA",
                     sources=[{"type": "note_item", "note_item_id": 7, "index": 1}])
        self.assertEqual(r["sources"], ["note_item"])


class FollowTests(_Case):
    def test_the_callout_follows_a_moved_view(self):
        doc = self.doc()
        made = self.add(doc, target="CPNTAAAA")["new_item_id"]
        was = hd.item_rects(doc)[made]
        self.assertEqual(was["target"], "8")
        hd.apply_operations(doc, [{"op": "move_item", "item_id": 8, "x_mm": 150 * MM, "y_mm": 60 * MM}])
        now = hd.item_rects(doc)[made]["rects"][0]
        self.assertAlmostEqual(now[0] - was["rects"][0][0], 100, places=2)
        self.assertAlmostEqual(now[1], was["rects"][0][1], places=2)

    def test_a_copy_to_another_drawing(self):
        other = self.doc(name="O.HarDwf")
        made = self.add(other, target="CPNTAAAA")["new_item_id"]
        other.save()
        copy = {"op": "copy_item", "item_id": made, "from_document": str(other.path), "page": 1}
        doc = self.doc([layout_view(80)])
        r = hd.apply_operations(doc, [copy])[0]
        self.assertEqual(r["remapped_items"], {"8": "80"})
        self.assertEqual(self.anchor(doc, r)[3], "80")
        for stored, text in ((picture(cp=(410, 250)), "elsewhere"),
                             (picture().replace("CPNTAAAA", "NEWPAAAA"), "does not have")):
            doc = self.doc([layout_view(80)], stored)
            with self.assertRaisesRegex(hd.DrawingEditError, text):
                hd.apply_operations(doc, [copy])


    def copied(self, name, point, stored, source=None):
        """copy_item of a callout at a point the reader does not take as a snap."""
        other = self.doc(name="O.HarDwf", stored=source)
        made = self.add(other, target="CPNTAAAA")["new_item_id"]
        item = other.item(made)
        text = other.xml[item.start : item.end].replace("CPNTAAAA", name)
        for was, now in zip((400, 250), point, strict=True):
            text = text.replace(f">{was}<", f">{now}<")
        other._replace(item.start, item.end, text)
        other.save()
        doc = self.doc([layout_view(80)], stored)
        copy = {"op": "copy_item", "item_id": made, "from_document": str(other.path), "page": 1}
        return hd.apply_operations(doc, [copy])[0]

    def test_a_copy_at_a_snap_the_reader_does_not_know(self):
        # the left side's middle of a rounded rectangle; a line of a connection point's mark
        for name, point in (("SPLCAAAA", (440, 295)), ("CPNTAAAA", (450, 250))):
            with self.subTest(name=name):
                self.assertEqual(self.copied(name, point, picture())["remapped_items"], {"8": "80"})
        moved = picture().replace("<X>440</X>", "<X>445</X>")
        with self.assertRaisesRegex(hd.DrawingEditError, "elsewhere"):
            self.copied("SPLCAAAA", (440, 295), moved)

    def test_a_copy_at_what_belongs_to_the_sheet(self):
        for name in ("ContentPoint", "ContentArc", "Harness:", "DocumentItemsGroup",
                     "DocumentMainGroup", "SHEETAAA"):
            with self.subTest(name=name):
                self.assertIn("new_item_id", self.copied(name, (5, 6), picture(cp=(410, 250))))


class ReviewTests(_Case):
    def test_what_belongs_to_the_sheet_is_not_missing(self):
        for name in ("ContentArc", "Harness:", "DocumentItemsGroup", "DocumentMainGroup", "SHEETAAA"):
            with self.subTest(name=name):
                doc = self.doc()
                made = self.add(doc, point_mm=[50, 60])["new_item_id"]
                doc.xml = doc.xml.replace("<ItemId>ContentPoint<", f"<ItemId>{name}<")
                items, issues = self.review(doc)
                self.assertEqual(issues, [])
                self.assertEqual(items[made]["targets"][0]["target_kind"], "point")

    def review(self, doc):
        doc.save()
        r = hd.review_drawing(doc.path)
        items = {i["id"]: i for p in r["pages"] for i in p["items"]}
        return items, [i for i in r["issues"] if i["kind"] == "callout_target_missing"]

    def test_what_a_callout_points_at(self):
        doc = self.doc()
        a, b, c = (self.add(doc, **k)["new_item_id"] for k in (
            {"target": "P1", "leader_mm": [-10, 0]}, {"target": "CPNTAAAA"}, {"point_mm": [50, 60]}))
        items, issues = self.review(doc)
        self.assertEqual(issues, [])
        self.assertEqual(
            items[a]["targets"],
            [{"item_id": "8", "target": "P1", "target_kind": "object",
              "point_mm": [round(120 * MM, 3), round((1440 - 245) * MM, 3)]}],
        )
        self.assertEqual(items[b]["targets"][0]["target_kind"], "connection_point")
        self.assertEqual(items[c]["targets"][0]["target_kind"], "point")
        self.assertEqual(items[c]["targets"][0]["point_mm"], [50, 60])

    def test_a_target_the_layout_has_no_more(self):
        doc = self.doc()
        made = self.add(doc, target="CPNTAAAA")["new_item_id"]
        doc.xml = doc.xml.replace("<Id>CPNTAAAA</Id>", "<Id>NEWPAAAA</Id>").replace(
            "<Designator>CPNTAAAA<", "<Designator>NEWPAAAA<")
        _, issues = self.review(doc)
        self.assertEqual((issues[0]["item"], issues[0]["target"]), (made, "CPNTAAAA"))

    def test_a_drawing_without_the_picture(self):
        doc = self.doc()
        self.add(doc, target="CPNTAAAA")
        start = doc.xml.index("<LayoutDrawingData>")
        doc.xml = doc.xml[:start] + doc.xml[doc.xml.index("</LayoutDrawingData>") + 20 :]
        items, issues = self.review(doc)
        self.assertEqual(issues, [])


if __name__ == "__main__":
    unittest.main()
