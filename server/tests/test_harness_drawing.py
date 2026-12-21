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
