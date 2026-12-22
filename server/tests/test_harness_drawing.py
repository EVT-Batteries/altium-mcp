"""Unit tests for harness_drawing (Draftsman .HarDwf: LZ4Stream codec, review,
offline edits) and the get_harness_drawing_data / edit_harness_drawing tools.
Synthetic documents only; the Altium bridge is mocked, nothing reaches Altium.

Run from server/:  python -m unittest tests.test_harness_drawing -v
"""

import json
import os
import random
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import harness_drawing as hd

NS = (
    'xmlns="http://schemas.datacontract.org/2004/07/Altium.Designer.PcbDrawing.'
    'DataSerialization.V1" xmlns:i="http://www.w3.org/2001/XMLSchema-instance"'
)


def _text(item_id, text, template=False, x=100.0, y=100.0):
    return (
        f'<Item i:type="Text"><Id>{item_id}</Id><Anchor>Top Left</Anchor>'
        f"<OriginatedFromTemplate>{'true' if template else 'false'}"
        "</OriginatedFromTemplate><Rect><Height>20</Height><Width>200</Width>"
        f"<X>{x}</X><Y>{y}</Y></Rect><Text>{text}</Text></Item>"
    )


def _view(item_id, designator="P1", side=0, x=500.0, y=500.0):
    return (
        f'<Item i:type="HarnessComponentViewData"><Id>{item_id}</Id>'
        "<Anchor>Top Left</Anchor><OriginatedFromTemplate>false"
        "</OriginatedFromTemplate><ElementItems><ElementItemData "
        'i:type="LinkedTextDrawingItemData"><Name>Title</Name><ManualOffset><X>0</X>'
        "<Y>0</Y></ManualOffset><ManualPositioning>false</ManualPositioning>"
        "<Title>Component View"
        "</Title></ElementItemData></ElementItems><BoardSourceName>C:\\h\\H.LdrDoc"
        "</BoardSourceName><CustomScale>1</CustomScale><Location>"
        f"<X>{x}</X><Y>{y}</Y></Location><Scale><Denominator>1</Denominator>"
        "<Numenator>1</Numenator></Scale><Size><Height>0</Height><Width>0</Width>"
        "</Size><Title>Component View</Title><UseCustomScale>false</UseCustomScale>"
        f"<Designator>{designator}</Designator><ViewSide>{side}</ViewSide></Item>"
    )


def _page(page_id, items, template):
    return (
        f"<Page><Id>{page_id}</Id><Items>{''.join(items)}</Items>"
        "<Size><Height>1632</Height><Width>2112</Width></Size>"
        f"<TemplateFileName>{template}</TemplateFileName></Page>"
    )


def _document(template_ok, template_missing, projections=""):
    pages = [
        _page(
            1,
            [_text(10, "frame", template=True), _text(11, "TODO: notes")],
            template_ok,
        ),
        _page(
            2,
            [
                _view(20),
                _text(21, "label", x=520, y=520),
                _text(23, "other", x=600, y=510),
            ],
            template_missing,
        ),
    ]
    return (
        f"<Document {NS}><Id>0</Id><ArrowStyles/><FontStyles><FontStyleData>"
        "<Decorations>None</Decorations><DecorationsV2>0</DecorationsV2><FamilyName>Arial"
        "</FamilyName><Id>1</Id><Size>12</Size></FontStyleData></FontStyles>"
        "<BoardProjectionInformation><BoardOrigin><X>0</X>"
        "<Y>0</Y></BoardOrigin><ComponentProjections>"
        f"{projections}</ComponentProjections><LastUpdate>x</LastUpdate>"
        "</BoardProjectionInformation>"
        f"<Pages>{''.join(pages)}</Pages></Document>"
    )


EMPTY_P1_TOP = (
    "<ComponentProjectionData><Bound "
    'xmlns:a="http://schemas.datacontract.org/2004/07/System.Windows">'
    "<a:_height>0</a:_height><a:_width>0</a:_width><a:_x>0</a:_x><a:_y>0</a:_y>"
    "</Bound><Designator>P1</Designator><DistanceToBoardEdge>0"
    "</DistanceToBoardEdge><DrawingLines/><ViewSide>Top</ViewSide>"
    "</ComponentProjectionData>"
)
SQUARE = [[0, 0, 10, 0], [10, 0, 10, 20], [10, 20, 0, 20], [0, 20, 0, 0]]


class CodecTests(unittest.TestCase):
    def test_round_trip_compresses_text(self):
        data = ("<Item><Id>1</Id><Text>hello</Text></Item>" * 5000).encode()
        packed = hd.encode_stream(data)
        self.assertLess(len(packed), len(data) // 10)
        self.assertEqual(hd.decode_stream(packed), data)

    def test_round_trip_random_and_multi_chunk(self):
        rnd = random.Random(1)
        data = bytes(rnd.getrandbits(8) for _ in range(3000)) + b"ab" * (
            hd.CHUNK_SIZE // 2 + 100
        )
        self.assertEqual(hd.decode_stream(hd.encode_stream(data)), data)

    def test_plain_xml_is_read_as_is(self):
        self.assertEqual(hd.decode_stream(b"<Document/>"), b"<Document/>")

    def test_overlapping_match(self):
        # token: 1 literal, match length 4+3=7 at offset 1 (run of 'a')
        self.assertEqual(
            hd.lz4_block_decompress(bytes([0x13]) + b"a\x01\x00" + b"\x10b", 9),
            b"a" * 8 + b"b",
        )


class DrawingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.template = tmp / "Sheet.DwsDot"
        self.template.write_text("t", encoding="utf-8")
        self.missing = str(tmp / "Old.DwsDot")
        self.path = tmp / "H.HarDwf"
        xml = _document(str(self.template), self.missing, EMPTY_P1_TOP)
        self.path.write_bytes(hd.encode_stream(xml.encode("utf-8")))

    def tearDown(self):
        self.tmp.cleanup()

    def test_review_reports_issues(self):
        r = hd.review_drawing(self.path)
        kinds = sorted(i["kind"] for i in r["issues"])
        self.assertEqual(
            kinds,
            ["empty_component_view", "missing_template", "overlap", "todo_text"],
        )
        self.assertEqual([len(p["items"]) for p in r["pages"]], [1, 3])
        missing = [i for i in r["issues"] if i["kind"] == "missing_template"]
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0]["template"], self.missing)
        self.assertEqual(missing[0]["pages"], [missing[0]["page"]])
        self.assertEqual(r["component_views"][0]["view_side"], "Top")
        self.assertEqual(r["component_views"][0]["projection_lines"], 0)
        self.assertEqual(r["source"], "C:\\h\\H.LdrDoc")

    def test_projection_replaces_and_flips_y(self):
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(
            doc,
            [
                {
                    "op": "set_component_view",
                    "item_id": 20,
                    "view_side": "Back",
                    "scale": 4,
                },
                {
                    "op": "set_component_projection",
                    "designator": "P1",
                    "view_side": "Back",
                    "lines_mm": SQUARE,
                },
                {
                    "op": "remove_component_projection",
                    "designator": "P1",
                    "view_side": "Top",
                },
            ],
        )
        self.assertEqual(res[0]["scale"], "4:1")
        doc.save()
        r = hd.review_drawing(self.path)
        self.assertEqual(r["component_views"][0]["view_side"], "Back")
        self.assertEqual(r["component_views"][0]["projection_lines"], 4)
        self.assertEqual([p["view_side"] for p in r["projections"]], ["Back"])
        self.assertAlmostEqual(r["projections"][0]["height_mm"], 20.0, places=3)
        self.assertNotIn("empty_component_view", [i["kind"] for i in r["issues"]])
        xml = hd.read_drawing_xml(self.path).decode()
        self.assertIn("<ViewSide>5</ViewSide>", xml)
        self.assertIn("<Numenator>4</Numenator>", xml)
        # stored y is negated: the top edge (20 mm) is at -75.59 units
        self.assertIn(f"<Y>{hd._fmt(-20 * hd.UNITS_PER_MM)}</Y>", xml)

    def test_lines_file_by_side(self):
        f = Path(self.tmp.name) / "lines.json"
        f.write_text(json.dumps({"Front": SQUARE}), encoding="utf-8")
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(
            doc,
            [
                {
                    "op": "set_component_projection",
                    "designator": "P1",
                    "view_side": "front",
                    "lines_file": str(f),
                }
            ],
        )
        self.assertEqual(res[0]["lines"], 4)
        with self.assertRaises(hd.DrawingEditError):
            hd.apply_operations(
                doc,
                [
                    {
                        "op": "set_component_projection",
                        "designator": "P1",
                        "view_side": "Back",
                        "lines_file": str(f),
                    }
                ],
            )

    def test_copy_move_text_template(self):
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(
            doc,
            [
                {
                    "op": "copy_item",
                    "item_id": 20,
                    "x_mm": 50,
                    "y_mm": 60,
                    "view_side": "Front",
                },
                {"op": "move_item", "item_id": 21, "x_mm": 10, "y_mm": 20},
                {"op": "set_text", "item_id": 11, "text": "Notes & <done>"},
                {"op": "set_template", "from": self.missing, "to": str(self.template)},
            ],
        )
        self.assertEqual(res[0]["new_item_id"], "24")
        self.assertEqual(res[3]["pages"], [2])
        doc.save()
        r = hd.review_drawing(self.path)
        views = r["component_views"]
        self.assertEqual(
            [(v["id"], v["view_side"]) for v in views], [("20", "Top"), ("24", "Front")]
        )
        self.assertAlmostEqual(views[1]["x_mm"], 50.0, places=3)
        self.assertAlmostEqual(views[1]["y_mm"], 60.0, places=3)
        label = next(i for i in r["pages"][1]["items"] if i["id"] == "21")
        self.assertAlmostEqual(label["y_mm"], 20.0, places=3)
        self.assertEqual(r["pages"][0]["items"][0]["text"], "Notes & <done>")
        self.assertTrue(all(p["template_exists"] for p in r["pages"]))

    def test_copy_connection_table_for_another_component(self):
        table = (
            '<Item i:type="ConnectionTableData"><Id>30</Id><Anchor>Top Left</Anchor>'
            "<OriginatedFromTemplate>false</OriginatedFromTemplate>"
            "<Columns/><Component>X1</Component><Location><X>100</X><Y>200</Y>"
            "</Location><Size><Height>40</Height><Width>600</Width></Size></Item>"
        )
        xml = (
            hd.read_drawing_xml(self.path)
            .decode()
            .replace("<Items>", "<Items>" + table, 1)
        )
        self.path.write_bytes(hd.encode_stream(xml.encode("utf-8")))
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(
            doc,
            [{"op": "copy_item", "item_id": 30, "component": "X9", "y_mm": 10}],
        )
        self.assertEqual(res[0]["component"], "X9")
        doc.save()
        items = hd.review_drawing(self.path)["pages"][0]["items"]
        tables = [(i["id"], i["component"]) for i in items if "component" in i]
        self.assertEqual(tables, [("30", "X1"), (res[0]["new_item_id"], "X9")])
        with self.assertRaises(hd.DrawingEditError):
            hd.apply_operations(
                hd.HarnessDrawing(self.path),
                [{"op": "copy_item", "item_id": 20, "component": "X9"}],
            )

    def test_view_scale(self):
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(
            doc, [{"op": "set_view_scale", "item_id": 20, "scale": 0.75}]
        )
        self.assertEqual(res[0]["scale"], 0.75)
        item = doc.item(20)
        text = doc.xml[item.start : item.end]
        self.assertIn("<UseCustomScale>true</UseCustomScale>", text)
        self.assertIn("<CustomScale>0.75</CustomScale>", text)
        res = hd.apply_operations(
            doc, [{"op": "set_view_scale", "item_id": 20, "scale": 0.5}]
        )
        self.assertEqual(res[0]["scale"], "1:2")
        with self.assertRaises(hd.DrawingEditError):  # a text is no view
            hd.apply_operations(
                doc, [{"op": "set_view_scale", "item_id": 21, "scale": 2}]
            )

    def test_view_title(self):
        doc = hd.HarnessDrawing(self.path)
        hd.apply_operations(
            doc,
            [
                {
                    "op": "set_view_title",
                    "item_id": 20,
                    "title": "P1 Rear",
                    "title_position": [-5, 10],
                },
            ],
        )
        xml = doc.xml
        self.assertEqual(xml.count("<Title>P1 Rear</Title>"), 2)  # item + linked text
        self.assertIn("<ManualPositioning>true</ManualPositioning>", xml)
        self.assertIn(f"<X>{hd._fmt(-5 * hd.UNITS_PER_MM)}</X>", xml)
        hd.apply_operations(
            doc, [{"op": "set_view_title", "item_id": 20, "title_position": "auto"}]
        )
        self.assertIn("<ManualPositioning>false</ManualPositioning>", doc.xml)
        with self.assertRaises(hd.DrawingEditError):
            hd.apply_operations(
                doc, [{"op": "set_view_title", "item_id": 21, "title": "x"}]
            )

    def test_callout_snaps_to_projection_point(self):
        doc = hd.HarnessDrawing(self.path)
        hd.apply_operations(
            doc,
            [
                {
                    "op": "set_component_view",
                    "item_id": 20,
                    "view_side": "Back",
                    "scale": 2,
                },
                {
                    "op": "set_component_projection",
                    "designator": "P1",
                    "view_side": "Back",
                    "lines_mm": SQUARE,
                },
            ],
        )
        res = hd.apply_operations(
            doc,
            [
                {
                    "op": "add_callout",
                    "item_id": 20,
                    "text": "Pin 1",
                    "point_mm": [10, 20],
                    "leader_mm": [-5, 3],
                }
            ],
        )[0]
        # view at (500, 500) units; point (10, 20) mm of a 10 x 20 mm projection
        # is its top-right corner: 20 mm right, 40 mm up at 2:1
        self.assertAlmostEqual(res["x_mm"], hd._mm(500) + 20, places=2)
        self.assertAlmostEqual(res["y_mm"], hd._mm(500) + 40, places=2)
        callout = doc.item(res["new_item_id"])
        self.assertEqual(callout.type, "Callout")
        self.assertEqual(callout.page, 2)
        s = callout.summary()
        self.assertEqual(
            (s["text"], s["target"], s["target_item"]), ("Pin 1", "P1", "20")
        )
        self.assertIn("<ElbowPosition>Left</ElbowPosition>", doc.xml)
        # the document had no arrow style: the default one was added, once
        self.assertEqual(doc.xml.count("<ArrowStyleData>"), 1)
        with self.assertRaises(hd.DrawingEditError):  # no projection for P1 Top
            hd.apply_operations(
                doc,
                [
                    {"op": "copy_item", "item_id": 20, "view_side": "Top"},
                    {
                        "op": "add_callout",
                        "item_id": 24,
                        "text": "x",
                        "point_mm": [0, 0],
                    },
                ],
            )

    def test_add_text_on_page_and_on_projection_point(self):
        doc = hd.HarnessDrawing(self.path)
        hd.apply_operations(
            doc,
            [
                {"op": "set_component_view", "item_id": 20, "view_side": "Back", "scale": 2},
                {"op": "set_component_projection", "designator": "P1",
                 "view_side": "Back", "lines_mm": SQUARE},
            ],
        )
        res = hd.apply_operations(
            doc,
            [
                {"op": "add_text", "page": 1, "x_mm": 30, "y_mm": 40, "text": "NOTE A",
                 "font": {"family": "Arial", "size": 12}, "color": [255, 0, 0]},
                {"op": "add_text", "item_id": 20, "point_mm": [10, 20], "text": "12",
                 "font": {"family": "Arial", "size": 6, "bold": True}, "rotation": 270},
            ],
        )
        on_page, on_view = res
        # Arial 12 exists (style 1); Arial 6 bold is added as style 2
        self.assertEqual((on_page["font_style_id"], on_view["font_style_id"]), ("1", "2"))
        self.assertIn("<Decorations>Bold</Decorations><DecorationsV2>2</DecorationsV2>"
                      "<FamilyName>Arial</FamilyName><Id>2</Id><Size>6</Size>", doc.xml)
        text = doc.item(on_page["new_item_id"])
        self.assertEqual((text.type, text.page), ("Text", 1))
        self.assertAlmostEqual(on_page["x_mm"], 30, places=2)
        self.assertIn("<R>255</R>", doc.xml[text.start : text.end])
        # Centred on the projection's top-right corner (20 / 40 mm from the
        # view's origin at 2:1), on the view's page, turned
        view_text = doc.item(on_view["new_item_id"])
        self.assertEqual(view_text.page, 2)
        cx = on_view["x_mm"] + on_view["width_mm"] / 2
        cy = on_view["y_mm"] + on_view["height_mm"] / 2
        self.assertAlmostEqual(cx, hd._mm(500) + 20, places=1)
        self.assertAlmostEqual(cy, hd._mm(500) + 40, places=1)
        self.assertIn("<Rotation>Ccw270</Rotation><Rotation2>270</Rotation2>",
                      doc.xml[view_text.start : view_text.end])
        self.assertGreater(on_view["height_mm"], on_view["width_mm"])  # turned box
        for bad in (
            {"op": "add_text", "page": 1, "x_mm": 1, "y_mm": 1, "text": " "},
            {"op": "add_text", "page": 9, "x_mm": 1, "y_mm": 1, "text": "x"},
            {"op": "add_text", "page": 1, "x_mm": 1, "y_mm": 1, "text": "x", "rotation": 45},
            {"op": "add_text", "item_id": 11, "point_mm": [0, 0], "text": "x"},
            {"op": "add_text", "page": 1, "text": "x"},
        ):
            with self.assertRaises(hd.DrawingEditError):
                hd.apply_operations(doc, [bad])

    def test_review_lists_layout_connectors_without_table(self):
        layout = {"connectors": [
            {"designator": "P1", "part_number": "CONN-4P", "pin_count": 4},
            {"designator": "X1", "part_number": "LUG", "pin_count": 1},
        ]}
        table = (
            '<Item i:type="ConnectionTableData"><Id>30</Id><Anchor>Top Left</Anchor>'
            "<OriginatedFromTemplate>false</OriginatedFromTemplate><Component>P1"
            "</Component></Item>"
        )
        xml = hd.read_drawing_xml(self.path).decode("utf-8").replace(
            "<Items><Item i:type=\"HarnessComponentViewData\"",
            f"<Items>{table}<Item i:type=\"HarnessComponentViewData\"",
        )
        self.path.write_bytes(hd.encode_stream(xml.encode("utf-8")))
        with patch("harness_layout.parse_ldrdoc", return_value=layout), \
             patch.object(Path, "exists", return_value=True):
            review = hd.review_drawing(self.path)
        missing = [i for i in review["issues"] if i["kind"] == "connector_without_table"]
        self.assertEqual([(i["designator"], i["pin_count"]) for i in missing], [("X1", 1)])

    def test_no_connect_and_all_connector_tables(self):
        layout = {"connectors": [{"designator": "P1"}, {"designator": "X1"}]}

        def missing(*tables):
            items = "".join(
                f'<Item i:type="ConnectionTableData"><Id>{30 + n}</Id>'
                "<OriginatedFromTemplate>false</OriginatedFromTemplate>"
                f"<Component>{component}</Component><DisplayMode>{mode}</DisplayMode></Item>"
                for n, (component, mode) in enumerate(tables)
            )
            xml = _with_items(_document("", "", ""), items).replace(
                "<Items>", "<Items>" + _view(29), 1)
            self.path.write_bytes(hd.encode_stream(xml.encode("utf-8")))
            with patch("harness_layout.parse_ldrdoc", return_value=layout), \
                 patch.object(Path, "exists", return_value=True):
                review = hd.review_drawing(self.path)
            return [i["designator"] for i in review["issues"]
                    if i["kind"] == "connector_without_table"]

        self.assertEqual(missing(("", 0)), [])
        self.assertEqual(missing(("", 1), ("P1", 3)), [])
        # a No Connect table lists only the unused cavities
        self.assertEqual(missing(("P1", 3), ("X1", 2)), ["P1"])
        self.assertEqual(missing(("", 3)), ["P1", "X1"])

    def test_copy_table_format(self):
        def table(item_id, component, part_visible):
            return (
                f'<Item i:type="ConnectionTableData"><Id>{item_id}</Id>'
                "<OriginatedFromTemplate>false</OriginatedFromTemplate><Columns><Items>"
                "<DataTableColumnData><Name>Pin</Name><Visible>true</Visible>"
                "</DataTableColumnData><DataTableColumnData><Name>Part</Name>"
                f"<Visible>{part_visible}</Visible></DataTableColumnData></Items>"
                f"</Columns><Component>{component}</Component><Location><X>0</X>"
                "<Y>0</Y></Location></Item>"
            )

        xml = hd.read_drawing_xml(self.path).decode()
        doc = hd.HarnessDrawing(self.path)
        end = xml.index("</Items>", xml.index("<Id>2</Id>"))
        # targets whose columns differ in length: later items must not be
        # edited at stale offsets
        doc.xml = (
            xml[:end]
            + table(30, "P1", "false")
            + table(31, "P5", "true")
            + table(32, "P6", "true-and-long")
            + xml[end:]
        )
        res = hd.apply_operations(
            doc, [{"op": "copy_table_format", "from_item_id": 30}]
        )[0]
        self.assertEqual(res["changed"], ["31", "32"])
        ET.fromstring(doc.xml.encode())
        for item_id, component in (("31", "P5"), ("32", "P6")):
            t = doc.item(item_id)
            self.assertIn(
                f"<Component>{component}</Component>", doc.xml[t.start : t.end]
            )
            self.assertIn(
                "<Visible>false</Visible></DataTableColumnData></Items>",
                doc.xml[t.start : t.end],
            )
        with self.assertRaises(hd.DrawingEditError):  # not a table
            hd.apply_operations(doc, [{"op": "copy_table_format", "from_item_id": 20}])

    def test_refusals(self):
        doc = hd.HarnessDrawing(self.path)
        for op in (
            {"op": "delete_item", "item_id": 10},  # template item
            {
                "op": "set_component_view",
                "item_id": 21,
                "view_side": "Top",
            },  # not a view
            {"op": "set_component_view", "item_id": 20, "view_side": "Diagonal"},
            {"op": "set_template", "pages": [1], "to": self.missing},  # no such file
            {"op": "move_item", "item_id": 999, "x_mm": 0, "y_mm": 0},
            {"op": "nope"},
        ):
            with self.assertRaises(hd.DrawingEditError, msg=op):
                hd.apply_operations(doc, [op])


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        template = tmp / "Sheet.DwsDot"
        template.write_text("t", encoding="utf-8")
        self.path = tmp / "H.HarDwf"
        xml = _document(str(template), str(tmp / "Old.DwsDot"), EMPTY_P1_TOP)
        self.path.write_bytes(hd.encode_stream(xml.encode("utf-8")))
        self.original = self.path.read_bytes()
        self.actions = []
        self.modified = False

        async def bridge(command, params):
            self.assertEqual(command, "multiboard_document")
            self.actions.append(params["action"])
            return {
                "success": True,
                "result": {
                    "success": True,
                    "open": params["action"] != "close",
                    "modified": self.modified,
                },
            }

        self.bridge = patch(
            "main.altium_bridge.execute_command", new=AsyncMock(side_effect=bridge)
        )
        self.bridge.start()
        self.exchange = patch("main.EXCHANGE_DIR", tmp)
        self.exchange_tool = patch("harness_drawing_tools.EXCHANGE_DIR", tmp)
        self.exchange.start()
        self.exchange_tool.start()

    async def asyncTearDown(self):
        self.exchange_tool.stop()
        self.exchange.stop()
        self.bridge.stop()
        self.tmp.cleanup()

    async def call(self, operations, **kw):
        import harness_drawing_tools

        return json.loads(
            await harness_drawing_tools.edit_harness_drawing(
                None, document_path=str(self.path), operations=operations, **kw
            )
        )

    async def test_closes_writes_reopens(self):
        result = await self.call(
            [{"op": "set_component_view", "item_id": 20, "view_side": "Back"}]
        )
        self.assertTrue(result["saved"], result)
        self.assertEqual(self.actions, ["status", "close", "open"])
        self.assertTrue(result["reopened"])
        self.assertEqual(Path(result["backup"]).read_bytes(), self.original)
        self.assertIn("<ViewSide>5</ViewSide>", hd.read_drawing_xml(self.path).decode())

    async def test_refuses_unsaved_altium_changes(self):
        self.modified = True
        result = await self.call(
            [{"op": "set_component_view", "item_id": 20, "view_side": "Back"}]
        )
        self.assertFalse(result["success"])
        self.assertEqual(self.actions, ["status"])
        self.assertEqual(self.path.read_bytes(), self.original)

    async def test_dry_run_and_failure_write_nothing(self):
        result = await self.call(
            [{"op": "set_component_view", "item_id": 20, "view_side": "Back"}],
            dry_run=True,
        )
        self.assertTrue(result["dry_run"])
        result = await self.call(
            [{"op": "move_item", "item_id": 999, "x_mm": 0, "y_mm": 0}]
        )
        self.assertFalse(result["success"])
        self.assertEqual(self.actions, [])
        self.assertEqual(self.path.read_bytes(), self.original)

    async def test_review_tool(self):
        import harness_drawing_tools

        r = json.loads(await harness_drawing_tools.get_harness_drawing_data(None, str(self.path)))
        self.assertTrue(r["success"])
        self.assertEqual(len(r["pages"]), 2)
        bad = json.loads(
            await harness_drawing_tools.get_harness_drawing_data(None, str(self.path.with_suffix(".x")))
        )
        self.assertFalse(bad["success"])


def _wiring_view(item_id, source, font_style=1):
    return (
        f'<Item i:type="WiringDiagramViewData"><Id>{item_id}</Id>'
        "<Anchor>Top Left</Anchor><OriginatedFromTemplate>false</OriginatedFromTemplate>"
        "<Location><X>100</X><Y>100</Y></Location><Size><Height>100</Height>"
        f"<Width>100</Width></Size><TitleFontStyleId>{font_style}</TitleFontStyleId>"
        f"<SourceDocumentName>{source}</SourceDocumentName></Item>"
    )


def _source(kind, text="", note_id="n0", parameter="", column=2, v2=True):
    """A CalloutSource; kind 0 custom, 1 note, 2 BOM item, 3 parameter."""
    name = ("CustomText", "NoteItem", "BomItem", "ComponentParameter")[kind]
    return (
        "<CalloutSource><ComponentParameter><BomColumnType>Designator</BomColumnType>"
        f"<BomColumnTypeV2>{column}</BomColumnTypeV2><SchematicParameter>{parameter}"
        "</SchematicParameter></ComponentParameter>"
        f"<CustomText>{text}</CustomText><NoteElementId>{note_id}</NoteElementId>"
        f"<SourceType>{name}</SourceType>"
        + (f"<SourceTypeV2>{kind}</SourceTypeV2>" if v2 else "")
        + "</CalloutSource>"
    )


def _anchor(view_id, ref="P1", tag="TargetAnchor"):
    return (
        f"<{tag}><PointOnPage><X>10</X><Y>10</Y></PointOnPage><Snap><ItemId>{ref}"
        f"</ItemId></Snap><SnapTargetItemId>{view_id}</SnapTargetItemId></{tag}>"
    )


def _callout(item_id, sources, anchors, styles=""):
    """sources and (view id, designator) anchors, stored as Draftsman does: the
    first of each at the item, all of them under TargetAnchors."""
    return (
        f'<Item i:type="Callout"><Id>{item_id}</Id><Anchor>Top Left</Anchor>'
        f"<OriginatedFromTemplate>false</OriginatedFromTemplate>{styles}"
        f"<Sources>{sources[0]}</Sources>{_anchor(*anchors[0])}<TargetAnchors><Anchors>"
        + "".join(_anchor(*a, tag="DimensionAnchor") for a in anchors)
        + f"</Anchors><Sources>{''.join(sources)}</Sources></TargetAnchors></Item>"
    )


def _note(item_id, *elements):
    return (
        f'<Item i:type="Note"><Id>{item_id}</Id><Anchor>Top Left</Anchor>'
        "<OriginatedFromTemplate>false</OriginatedFromTemplate><Elements>"
        + "".join(
            f"<NoteElement><Id>{i}</Id><Text>{text}</Text></NoteElement>"
            for i, text in elements
        )
        + "</Elements></Item>"
    )


def _with_items(xml, *items):
    """The document with items added to its first page."""
    return xml.replace("</Items>", "".join(items) + "</Items>", 1)


class CalloutReadingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "H.HarDwf"

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, *items):
        xml = _with_items(_document("", ""), *items)
        self.path.write_bytes(hd.encode_stream(xml.encode("utf-8")))
        found = hd.review_drawing(self.path)["pages"][0]["items"]
        return {i["id"]: i for i in found}

    def test_custom_callout_keeps_text_and_targets(self):
        c = self.read(_callout(40, [_source(0, "Pin 1")], [(20, "P1")]))["40"]
        self.assertEqual(c["callout_type"], "custom")
        self.assertEqual(c["text"], "Pin 1")
        self.assertEqual((c["target_item"], c["target"]), ("20", "P1"))
        self.assertEqual(c["sources"], [{"type": "custom", "text": "Pin 1"}])

    def test_stored_custom_text_is_not_reported_for_other_types(self):
        c = self.read(_callout(40, [_source(2, "stale")], [(20, "P1")]))["40"]
        self.assertEqual(c["callout_type"], "bom_item")
        self.assertNotIn("text", c)
        self.assertNotIn("stale", json.dumps(c))

    def test_note_and_parameter_callouts_say_what_they_point_at(self):
        items = self.read(
            _note(41, ("a", "first"), ("b", "second")),
            _callout(40, [_source(1, "stale", note_id="b")], [(20, "P1")]),
            _callout(42, [_source(3, "stale", parameter="Value", column=31)], [(20, "P1")]),
            _callout(43, [_source(3, "stale")], [(20, "P1")]),
        )
        self.assertEqual(
            items["40"]["sources"],
            [{"type": "note_item", "note": {"item_id": "41", "index": 2, "number": 2, "text": "second"}}],
        )
        self.assertEqual(items["42"]["sources"][0]["parameter"], "Value")
        self.assertEqual(items["43"]["sources"][0]["parameter"], "Designator")

    def test_type_falls_back_to_the_old_key(self):
        c = self.read(_callout(40, [_source(2, "stale", v2=False)], [(20, "P1")]))["40"]
        self.assertEqual(c["callout_type"], "bom_item")
        self.assertNotIn("text", c)

    def test_every_source_and_anchor_is_read(self):
        c = self.read(
            _callout(40, [_source(2, "stale"), _source(0, "B")], [(20, "P1"), (20, "P2")])
        )["40"]
        self.assertEqual([s["type"] for s in c["sources"]], ["bom_item", "custom"])
        self.assertEqual(c["sources"][1]["text"], "B")
        self.assertEqual(
            c["targets"],
            [{"item_id": "20", "target": "P1"}, {"item_id": "20", "target": "P2"}],
        )

    def test_placement_ignores_stale_text(self):
        widths = []
        for text in ("x", "a much longer stale custom text"):
            self.read(_callout(40, [_source(2, text)], [(20, "P1")]))
            r = hd.item_rects(hd.HarnessDrawing(self.path))["40"]["rects"][0]
            widths.append(r[2] - r[0])
        self.assertEqual(widths[0], widths[1])


def _styles(font_size=12, lines=(), arrows=()):
    """The four style lists; lines / arrows: (id, thickness or length)."""
    return (
        "<ArrowStyles>"
        + "".join(
            f"<ArrowStyleData><FullLength>{v}</FullLength><Id>{i}</Id></ArrowStyleData>"
            for i, v in arrows
        )
        + "</ArrowStyles><FillStyles/><LineStyles>"
        + "".join(
            f"<LineStyleData><Id>{i}</Id><Thickness>{v}</Thickness></LineStyleData>"
            for i, v in lines
        )
        + "</LineStyles><FontStyles><FontStyleData><Id>1</Id>"
        f"<Size>{font_size}</Size></FontStyleData></FontStyles>"
    )


def _styled_document(items, font_size=12, lines=(), arrows=(), fills=()):
    lists = _styles(font_size, lines, arrows)
    if fills:
        lists = lists.replace(
            "<FillStyles/>",
            "<FillStyles>"
            + "".join(
                f"<FillStyle><Id>{i}</Id><Rotation>{v}</Rotation></FillStyle>"
                for i, v in fills
            )
            + "</FillStyles>",
        )
    return (
        f"<Document {NS}><Id>0</Id>{lists}<Pages>"
        f"{_page(1, items, '')}</Pages></Document>"
    )


def _rect(item_id, line=1, fill=1):
    return (
        f'<Item i:type="Rectangle"><Id>{item_id}</Id><Anchor>Top Left</Anchor>'
        "<OriginatedFromTemplate>false</OriginatedFromTemplate>"
        f"<LineStyleId>{line}</LineStyleId><FillStyleId>{fill}</FillStyleId>"
        "<ArrowStyleId>-1</ArrowStyleId></Item>"
    )


class CopyBetweenDrawingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "H.HarDwf"
        self.source = Path(self.tmp.name) / "S.HarDwf"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, path, xml):
        path.write_bytes(hd.encode_stream(xml.encode("utf-8")))

    def copy(self, item_id, **op):
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(
            doc,
            [{"op": "copy_item", "item_id": item_id,
              "from_document": str(self.source), **op}],
        )
        return doc, res[0]

    def refused(self, item_id):
        doc = hd.HarnessDrawing(self.path)
        before = doc.xml
        with self.assertRaises(hd.DrawingEditError) as e:
            hd.apply_operations(
                doc,
                [{"op": "copy_item", "item_id": item_id,
                  "from_document": str(self.source)}],
            )
        self.assertEqual(doc.xml, before)
        return str(e.exception)

    def used(self, doc, new_id, tag):
        return hd._child_text(doc.item(new_id).element, tag)

    def definition(self, doc, data_tag, style_id):
        root = ET.fromstring(doc.xml)
        for el in root.iter():
            if el.tag.endswith("}" + data_tag):
                values = {c.tag.split("}")[1]: c.text for c in el}
                if values.pop("Id") == style_id:
                    return values

    def test_styles_keep_their_meaning(self):
        self.write(self.source, _styled_document(
            [_rect(10, line=2, fill=1)], lines=[(2, 5)], fills=[(1, 45)]))
        # id 2 is another line style here; the wanted one is id 3
        self.write(self.path, _styled_document(
            [_rect(10)], lines=[(1, 1), (2, 9), (3, 5)], fills=[(1, 90)]))
        doc, res = self.copy(10)
        new = res["new_item_id"]
        self.assertEqual(self.used(doc, new, "LineStyleId"), "3")
        fill = self.used(doc, new, "FillStyleId")
        self.assertNotEqual(fill, "1")
        self.assertEqual(self.definition(doc, "FillStyle", fill), {"Rotation": "45"})
        self.assertEqual(self.definition(doc, "FillStyle", "1"), {"Rotation": "90"})
        self.assertEqual(self.used(doc, new, "ArrowStyleId"), "-1")
        # the target's own item is untouched
        self.assertEqual(self.used(doc, "10", "LineStyleId"), "1")

    def test_equal_styles_are_left_alone_and_empty_lists_are_filled(self):
        self.write(self.source, _styled_document(
            [_callout(40, [_source(0, "a")], [(0, "P1")],
                      "<ArrowStyleId>1</ArrowStyleId><FontStyleId>1</FontStyleId>")],
            arrows=[(1, 24)]))
        self.write(self.path, _styled_document([]))
        doc, res = self.copy(40)
        new = res["new_item_id"]
        self.assertEqual(self.used(doc, new, "FontStyleId"), "1")
        arrow = self.used(doc, new, "ArrowStyleId")
        self.assertEqual(
            self.definition(doc, "ArrowStyleData", arrow), {"FullLength": "24"})
        self.assertEqual(doc.xml.count("<FontStyleData>"), 1)

    def test_a_style_its_own_drawing_lacks_is_refused(self):
        self.write(self.source, _styled_document([_rect(10, line=7)], fills=[(1, 0)]))
        self.write(self.path, _styled_document([], lines=[(7, 1)], fills=[(1, 0)]))
        self.assertIn("line style(s) 7", self.refused(10))

    def view_and_callout(self, view_id, designator="P1", source="<BoardSourceName>", **kw):
        view = _view(view_id, designator, **kw).replace("<BoardSourceName>", source)
        return view, _callout(40, [_source(0, "a")], [(view_id, designator)])

    def test_callout_follows_the_matching_view(self):
        self.write(self.source, _document("", "").replace(
            _view(20), "".join(self.view_and_callout(20))))
        self.write(self.path, _document("", "").replace(_view(20), _view(55)))
        doc, res = self.copy(40, page=2)
        el = doc.item(res["new_item_id"]).element
        refs = [e.text for e in el.iter() if e.tag.endswith("SnapTargetItemId")]
        self.assertEqual(refs, ["55", "55"])

    def test_callout_without_a_matching_view_is_refused(self):
        self.write(self.source, _document("", "").replace(
            _view(20), "".join(self.view_and_callout(20))))
        for target in (
            _view(55, "P2"),
            _view(55, side=1),
            _view(55).replace("H.LdrDoc", "Other.LdrDoc"),
            _view(55) + _view(56),
            # the number of the source's view names a text here
            _text(20, "x"),
        ):
            with self.subTest(target=target[:60]):
                self.write(self.path, _document("", "").replace(_view(20), target))
                self.assertIn("view", self.refused_on_page(40, 2))

    def refused_on_page(self, item_id, page):
        doc = hd.HarnessDrawing(self.path)
        before = doc.xml
        with self.assertRaises(hd.DrawingEditError) as e:
            hd.apply_operations(
                doc,
                [{"op": "copy_item", "item_id": item_id, "page": page,
                  "from_document": str(self.source)}],
            )
        self.assertEqual(doc.xml, before)
        return str(e.exception)

    def test_callout_refused_when_the_projections_differ(self):
        def bound(width):
            return EMPTY_P1_TOP.replace("<a:_width>0<", f"<a:_width>{width}<")

        self.write(self.source, _document("", "", bound(10)).replace(
            _view(20), "".join(self.view_and_callout(20))))
        self.write(self.path, _document("", "", bound(30)))
        self.assertIn("projection", self.refused_on_page(40, 2))

    def test_note_callout_needs_the_same_note(self):
        callout = _callout(40, [_source(1, note_id="b")], [(0, "P1")])
        self.write(self.source, _styled_document([_note(41, ("b", "text")), callout]))
        self.write(self.path, _styled_document([_note(50, ("b", "text"))]))
        self.copy(40)
        for target in ([], [_note(50, ("b", "other"))]):
            self.write(self.path, _styled_document(target))
            self.assertIn("note", self.refused(40))

    def test_table_styles_keep_their_meaning(self):
        def table(item_id, tag, line, inner, caption, rows):
            return (
                f'<Item i:type="{tag}"><Id>{item_id}</Id><Anchor>Top Left</Anchor>'
                "<OriginatedFromTemplate>false</OriginatedFromTemplate>"
                f"<CaptionFontStyle>{caption}</CaptionFontStyle><Columns/>"
                f"<InnerLineStyle>{inner}</InnerLineStyle><LineStyle>{line}</LineStyle>"
                f"<RowsFontStyle>{rows}</RowsFontStyle></Item>"
            )

        def document(items, lines, fonts):
            xml = _styled_document(items, lines=lines)
            start = xml.index("<FontStyles>")
            end = xml.index("</FontStyles>")
            return (
                xml[:start]
                + "<FontStyles>"
                + "".join(
                    f"<FontStyleData><Id>{i}</Id><Size>{v}</Size></FontStyleData>"
                    for i, v in fonts
                )
                + xml[end:]
            )

        for tag in ("ConnectionTableData", "WiringListData"):
            with self.subTest(tag=tag):
                self.write(self.source, document(
                    [table(10, tag, 1, 2, 1, 2)], [(1, 5), (2, 6)], [(1, 20), (2, 30)]))
                self.write(self.path, document(
                    [], [(1, 6), (2, 5)], [(1, 30), (2, 20)]))
                doc, res = self.copy(10)
                new = res["new_item_id"]
                self.assertEqual(
                    [self.used(doc, new, name) for name in (
                        "LineStyle", "InnerLineStyle", "CaptionFontStyle",
                        "RowsFontStyle")],
                    ["2", "1", "2", "1"],
                )

    def test_designator_font_and_region_fills(self):
        element = (
            '<Item i:type="ComponentViewData"><Id>10</Id><OriginatedFromTemplate>false'
            "</OriginatedFromTemplate><ElementItems><ElementItemData>"
            "<FontStyle>1</FontStyle></ElementItemData></ElementItems></Item>"
        )
        region = (
            '<Item i:type="BoardRegionViewData"><Id>11</Id><OriginatedFromTemplate>'
            "false</OriginatedFromTemplate><RegionFillStyleIds><KeyValue><Key>a</Key>"
            "<Value>1</Value></KeyValue></RegionFillStyleIds></Item>"
        )
        self.write(self.source, _styled_document([element, region], font_size=20))
        self.write(self.path, _styled_document([], font_size=30))
        doc, res = self.copy(10)
        font = next(
            e.text for e in doc.item(res["new_item_id"]).element.iter()
            if e.tag.split("}")[-1] == "FontStyle")
        self.assertEqual(self.definition(doc, "FontStyleData", font), {"Size": "20"})
        self.assertIn("region", self.refused(11))

    def test_a_table_page_group_does_not_join_another(self):
        def bom(item_id, group):
            return (
                f'<Item i:type="BillOfMaterialsView"><Id>{item_id}</Id>'
                "<OriginatedFromTemplate>false</OriginatedFromTemplate>"
                f"<PageGroupId>{group}</PageGroupId></Item>"
            )

        self.write(self.source, _styled_document([bom(10, 1), bom(11, 0)]))
        self.write(self.path, _styled_document([bom(20, 1)]))
        doc, res = self.copy(10)
        self.assertEqual(self.used(doc, res["new_item_id"], "PageGroupId"), "2")
        doc, res = self.copy(11)
        self.assertEqual(self.used(doc, res["new_item_id"], "PageGroupId"), "0")

    def two_pages(self, first, second):
        return (
            f"<Document {NS}><Id>0</Id>{_styles()}<Pages>"
            f"{_page(1, first, '')}{_page(2, second, '')}</Pages></Document>"
        )

    def test_copy_to_another_page_of_the_same_drawing_moves_the_link(self):
        callout = _callout(40, [_source(0, "a")], [(20, "P1")])
        detail = (
            '<Item i:type="BoardDetailViewData"><Id>41</Id><OriginatedFromTemplate>'
            "false</OriginatedFromTemplate><SourceViewId>20</SourceViewId></Item>"
        )
        self.write(self.path, self.two_pages([_view(20), callout, detail], [_view(55)]))
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(doc, [{"op": "copy_item", "item_id": 40, "page": 2}])
        new = doc.item(res[0]["new_item_id"])
        refs = [e.text for e in new.element.iter() if e.tag.endswith("SnapTargetItemId")]
        self.assertEqual((new.page, refs), (2, ["55", "55"]))
        self.assertEqual(res[0]["remapped_items"], {"20": "55"})
        for item_id, page_two in ((40, []), (41, [])):
            self.write(self.path, self.two_pages([_view(20), callout, detail], page_two))
            doc = hd.HarnessDrawing(self.path)
            before = doc.xml
            with self.assertRaises(hd.DrawingEditError):
                hd.apply_operations(
                    doc, [{"op": "copy_item", "item_id": item_id, "page": 2}])
            self.assertEqual(doc.xml, before)

    def test_copied_notes_get_fresh_element_ids(self):
        self.write(self.path, _styled_document([_note(41, ("a", "one"), ("b", "two"))]))
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(doc, [{"op": "copy_item", "item_id": 41}])
        ids = [
            [e.text for e in doc.item(i).element.iter() if e.tag.split("}")[-1] == "Id"][1:]
            for i in ("41", res[0]["new_item_id"])
        ]
        self.assertEqual(ids[0], ["a", "b"])
        self.assertEqual(len({*ids[0], *ids[1]}), 4)
        texts = [e["text"] for e in doc.note_elements().values()]
        self.assertEqual(sorted(texts), ["one", "one", "two", "two"])

    def test_copy_within_a_drawing_keeps_the_link(self):
        self.write(self.path, _document("", "").replace(
            _view(20), _view(20) + _view(57) + _callout(40, [_source(0, "a")], [(20, "P1")])))
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(doc, [{"op": "copy_item", "item_id": 40}])
        new = doc.item(res[0]["new_item_id"]).element
        self.assertEqual(hd._child_text(new, "TargetAnchor", "SnapTargetItemId"), "20")


class WiringViewAndCopyTests(unittest.TestCase):
    """set_view_source, the wiring_view_source review issue, copy_item from
    another drawing, set_component_projection from a STEP file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.wirdoc = self.dir / "H.WirDoc"
        self.wirdoc.write_text("w", encoding="utf-8")
        self.path = self.dir / "H.HarDwf"
        xml = _document("", "", EMPTY_P1_TOP).replace(
            _text(23, "other", x=600, y=510),
            _text(23, "other", x=600, y=510) + _wiring_view(30, r"C:\other\Old.WirDoc"),
        )
        self.path.write_bytes(hd.encode_stream(xml.encode("utf-8")))

    def tearDown(self):
        self.tmp.cleanup()

    def test_stale_wiring_view_is_reported_and_repointed(self):
        kinds = [i["kind"] for i in hd.review_drawing(self.path)["issues"]]
        self.assertIn("wiring_view_source", kinds)
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(
            doc, [{"op": "set_view_source", "item_id": 30, "document": str(self.wirdoc)}]
        )
        self.assertEqual(res[0]["was"], r"C:\other\Old.WirDoc")
        doc.save()
        kinds = [i["kind"] for i in hd.review_drawing(self.path)["issues"]]
        self.assertNotIn("wiring_view_source", kinds)

    def test_set_layout_source_repoints_every_item_and_keeps_namespaces(self):
        ldr = self.dir / "Moved" / "H.LdrDoc"
        ldr.parent.mkdir()
        ldr.write_text("l", encoding="utf-8")
        doc = hd.HarnessDrawing(self.path)
        # Draftsman writes the element with a namespace on some items
        doc.xml = doc.xml.replace(
            "<BoardSourceName>", '<BoardSourceName xmlns="urn:x">', 1
        )
        before = doc.xml.count(r"C:\h\H.LdrDoc")
        self.assertGreater(before, 0)
        res = hd.apply_operations(doc, [{"op": "set_layout_source", "document": str(ldr)}])
        self.assertEqual(res[0]["replaced"], before)
        self.assertEqual(res[0]["was"], {r"C:\h\H.LdrDoc": before})
        self.assertIn(f'<BoardSourceName xmlns="urn:x">{ldr}</BoardSourceName>', doc.xml)
        doc.save()
        self.assertEqual(hd.review_drawing(self.path)["source"], str(ldr))
        # nothing left to replace; "from" limits it to one stored path
        doc = hd.HarnessDrawing(self.path)
        res = hd.apply_operations(doc, [{"op": "set_layout_source", "document": str(ldr)}])
        self.assertEqual(res[0]["replaced"], 0)
        res = hd.apply_operations(
            doc, [{"op": "set_layout_source", "document": str(ldr), "from": r"C:\nowhere.LdrDoc"}]
        )
        self.assertEqual(res[0]["replaced"], 0)
        for op in (
            {"op": "set_layout_source", "document": str(self.dir / "No.LdrDoc")},
            {"op": "set_layout_source", "document": str(self.wirdoc)},
        ):
            with self.assertRaises(hd.DrawingEditError):
                hd.apply_operations(doc, [op])

    def test_set_view_source_refuses_other_items_and_files(self):
        doc = hd.HarnessDrawing(self.path)
        for op in (
            {"op": "set_view_source", "item_id": 20, "document": str(self.wirdoc)},
            {"op": "set_view_source", "item_id": 30, "document": str(self.dir / "No.WirDoc")},
            {"op": "set_view_source", "item_id": 30, "document": str(self.path)},
        ):
            with self.assertRaises(hd.DrawingEditError):
                hd.apply_operations(doc, [op])

    def test_copy_item_from_another_drawing(self):
        source = self.dir / "Backup.HarDwf"
        source.write_bytes(self.path.read_bytes())
        doc = hd.HarnessDrawing(self.path)
        hd.apply_operations(doc, [{"op": "delete_item", "item_id": 20}])
        res = hd.apply_operations(
            doc,
            [{"op": "copy_item", "item_id": 20, "from_document": str(source), "page": 1}],
        )
        new = doc.item(res[0]["new_item_id"])
        self.assertEqual(new.type, "HarnessComponentViewData")
        self.assertEqual(new.page, 1)
        self.assertEqual(res[0]["new_item_id"], "31")

    def test_copy_item_refuses_unknown_font_styles(self):
        source = self.dir / "Other.HarDwf"
        xml = _document("", "").replace(
            _text(23, "other", x=600, y=510), _wiring_view(40, "x", font_style=7)
        )
        source.write_bytes(hd.encode_stream(xml.encode("utf-8")))
        doc = hd.HarnessDrawing(self.path)
        with self.assertRaises(hd.DrawingEditError) as e:
            hd.apply_operations(
                doc, [{"op": "copy_item", "item_id": 40, "from_document": str(source)}]
            )
        self.assertIn("font style(s) 7", str(e.exception))

    def test_projection_from_step_file(self):
        doc = hd.HarnessDrawing(self.path)
        with patch("harness_drawing._step_projection", return_value=SQUARE) as proj:
            res = hd.apply_operations(
                doc,
                [
                    {
                        "op": "set_component_projection",
                        "designator": "P1",
                        "view_side": "Back",
                        "step_file": "model.step",
                    }
                ],
            )
        proj.assert_called_once_with("model.step", "Back")
        self.assertEqual(res[0]["lines"], 4)
        with self.assertRaises(hd.DrawingEditError):
            hd._step_projection(str(self.dir / "missing.step"), "Back")


if __name__ == "__main__":
    unittest.main()
