"""draftsman_live (the drawing as Altium holds it against the saved file) and
edit_harness_drawing's altium route. Synthetic data; the bridge is mocked."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import draftsman_live as dl  # noqa: E402
import harness_drawing as hd  # noqa: E402
from tests.test_harness_drawing import EMPTY_P1_TOP, _document  # noqa: E402


def _review():
    return {"pages": [
        {"page": 1, "template_items": 2, "items": [
            {"id": "11", "type": "Text", "text": "TODO", "x_mm": 10.0, "y_mm": 20.0,
             "width_mm": 50.0, "height_mm": 5.0},
            {"id": "12", "type": "Callout", "text": "Pin 1"},
        ]},
        {"page": 2, "template_items": 0, "items": [
            {"id": "20", "type": "HarnessComponentViewData", "title": "View", "designator": "P1",
             "view_side": "Back", "x_mm": 100.0, "y_mm": 200.0, "width_mm": 0.0, "height_mm": 0.0},
            {"id": "30", "type": "ConnectionTableData", "component": "P1", "x_mm": 5.0,
             "y_mm": 6.0, "width_mm": 70.0, "height_mm": 15.0},
        ]},
    ]}


def _altium(**changes):
    items = {
        "11": {"page": 1, "id": "11", "type": 21, "x": 10.0, "y": 20.0, "width": 0, "height": 0,
               "title": "", "text": "TODO"},
        "12": {"page": 1, "id": "12", "type": 2, "x": 0, "y": 0, "width": 0, "height": 0, "title": ""},
        "20": {"page": 2, "id": "20", "type": 41, "x": 100.004, "y": 200.0, "width": 0, "height": 0,
               "title": "View", "designator": "P1", "view_side": 5, "rotation": 0},
        "30": {"page": 2, "id": "30", "type": 40, "x": 5.0, "y": 6.0, "width": 70.0, "height": 15.0,
               "title": "", "component": "P1"},
    }
    for item_id, fields in changes.items():
        if fields is None:
            items.pop(item_id)
        else:
            items[item_id] = {**items[item_id], **fields}
    return {"open": True, "modified": False, "item_count": 6, "items": list(items.values())}


class CompareTests(unittest.TestCase):
    def test_same_drawing_matches(self):
        check = dl.compare_items(_review(), _altium())
        self.assertTrue(check["matches"], check)
        self.assertEqual(check["items_compared"], 4)
        self.assertEqual(dl.own_item_ids(_review()), ["11", "12", "20", "30"])

    def test_differences_are_named(self):
        altium = _altium(**{"11": {"x": 15.0, "text": "DONE"}, "20": {"view_side": 0},
                            "30": {"component": "P2", "width": 80.0}, "12": None})
        altium["item_count"] = 5
        altium["modified"] = True
        check = dl.compare_items(_review(), altium)
        self.assertFalse(check["matches"])
        got = {(d["id"], d["field"]) for d in check["differences"]}
        self.assertEqual(got, {("11", "x_mm"), ("11", "text"), ("20", "view_side"),
                               ("30", "component"), ("30", "width_mm")})
        side = next(d for d in check["differences"] if d["field"] == "view_side")
        self.assertEqual((side["file"], side["altium"]), ("Back", "Top"))
        self.assertEqual(check["not_in_altium"], ["12"])
        self.assertEqual(check["item_count"], {"file": 6, "altium": 5})
        self.assertIn("unsaved changes", check["note"])

    def test_closed_drawing_is_not_checked(self):
        check = dl.compare_items(_review(), {"open": False})
        self.assertFalse(check["checked"])

    def test_unit_and_records(self):
        self.assertTrue(dl.drawing_in_mm("<a><MeasurementSystemV2>0</MeasurementSystemV2></a>"))
        self.assertFalse(dl.drawing_in_mm("<MeasurementSystemV2>1</MeasurementSystemV2>"))
        self.assertTrue(dl.drawing_in_mm("<MeasurementSystem>Metric</MeasurementSystem>"))
        self.assertFalse(dl.drawing_in_mm("<Document/>"))
        recs = dl.edit_records([{"op": "move_item", "item_id": "4", "x_mm": 1.5, "y_mm": 2},
                                {"op": "set_text", "item_id": "5", "text": "a|b"}])
        self.assertEqual(recs, [["MOVE", "4", "1.5000", "2.0000"], ["TEXT", "5", "a|b"]])
        with self.assertRaises(ValueError):
            dl.edit_records([{"op": "delete_item", "item_id": "4"}])


class AltiumRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        template = tmp / "Sheet.DwsDot"
        template.write_text("t", encoding="utf-8")
        self.path = tmp / "H.HarDwf"
        xml = _document(str(template), str(tmp / "Old.DwsDot"), EMPTY_P1_TOP)
        xml = xml.replace("<ArrowStyles/>", "<ArrowStyles/><MeasurementSystemV2>0</MeasurementSystemV2>")
        self.path.write_bytes(hd.encode_stream(xml.encode("utf-8")))
        self.original = self.path.read_bytes()
        self.commands = []

        async def bridge(command, params):
            self.commands.append((command, params))
            if command == "multiboard_document":
                return {"success": True, "result": {"success": True, "modified": False,
                                                    "open": params["action"] != "close"}}
            if command == "drawing_edit":
                return {"success": True, "result": {"success": True, "applied": 1, "saved": True}}
            if command == "drawing_items":
                # Altium holds the saved file as it is
                review = hd.review_drawing(self.path)
                items = [{"page": pg["page"], "id": it["id"], "x": it.get("x_mm", 0),
                          "y": it.get("y_mm", 0), "width": 0, "height": 0, "title": "",
                          "type": 21 if it["type"] == "Text" else 41,
                          "text": it.get("text"), "designator": it.get("designator"),
                          "view_side": 0}
                         for pg in review["pages"] for it in pg["items"]]
                return {"success": True, "result": {"open": True, "modified": False,
                                                    "item_count": dl.file_item_count(review),
                                                    "items": items}}
            raise AssertionError(command)

        self.bridge = patch("main.altium_bridge.execute_command", new=AsyncMock(side_effect=bridge))
        self.bridge.start()
        self.exchange_tool = patch("harness_drawing_tools.EXCHANGE_DIR", tmp)
        self.exchange_tool.start()

    async def asyncTearDown(self):
        self.exchange_tool.stop()
        self.bridge.stop()
        self.tmp.cleanup()

    async def call(self, operations, **kw):
        import harness_drawing_tools

        return json.loads(await harness_drawing_tools.edit_harness_drawing(
            None, document_path=str(self.path), operations=operations, **kw))

    async def test_open_drawing_is_edited_by_altium(self):
        result = await self.call([{"op": "set_text", "item_id": 11, "text": "done | ok"}])
        self.assertEqual(result["route"], "altium", result)
        names = [c for c, _ in self.commands]
        self.assertEqual(names, ["multiboard_document", "drawing_edit", "drawing_items"])
        self.assertNotIn("close", [p.get("action") for c, p in self.commands if c == "multiboard_document"])
        edit = dict(self.commands)["drawing_edit"]
        self.assertEqual(edit["edits"], ["TEXT|11|done %7C ok"])
        # the file is Altium's to write: the tool left it alone (the mock saves nothing)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertTrue(Path(result["backup"]).exists())

    async def test_file_route_for_other_ops_or_on_request(self):
        result = await self.call([{"op": "set_component_view", "item_id": 20, "view_side": "Back"}])
        self.assertEqual(result["route"], "file")
        self.commands.clear()
        result = await self.call([{"op": "set_text", "item_id": 11, "text": "x"}], route="file")
        self.assertEqual(result["route"], "file")
        self.assertNotIn("drawing_edit", [c for c, _ in self.commands])
        result = await self.call([{"op": "set_component_view", "item_id": 20, "view_side": "Back"}],
                                 route="altium")
        self.assertFalse(result["success"])
        self.assertIn("altium route", result["error"])


class RefreshTemplateTests(AltiumRouteTests):
    async def test_refresh_template_goes_to_altium_only(self):
        result = await self.call([{"op": "refresh_template", "pages": [1]}])
        self.assertEqual(result["route"], "altium", result)
        edit = dict(self.commands)["drawing_edit"]
        self.assertEqual(len(edit["edits"]), 1)
        self.assertTrue(edit["edits"][0].startswith("TEMPLATE|1|"))
        self.commands.clear()
        result = await self.call([{"op": "refresh_template", "pages": [1]}], route="file")
        self.assertFalse(result["success"])
        self.assertIn("only Altium", result["error"])
        self.assertNotIn("drawing_edit", [c for c, _ in self.commands])

    async def test_refresh_template_needs_the_file(self):
        # page 2's template file does not exist
        result = await self.call([{"op": "refresh_template", "pages": [2]}])
        self.assertFalse(result["success"])
        self.assertIn("template file not found", result["error"])
        result = await self.call([{"op": "refresh_template", "pages": [3]}])
        self.assertIn("2 pages", result["error"])
