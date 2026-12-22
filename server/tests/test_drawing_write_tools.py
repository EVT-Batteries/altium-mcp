"""The drawing tools around the new operations: dry run, the written file read
back, and multi-board drawings (.MbDwf), which are read only. The bridge is
mocked, nothing reaches Altium."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import drawing_fixture as fx

import harness_drawing as hd

MODE = {"op": "set_table_options", "item_id": 11, "display_mode": "all_cavities"}


class _Tools(unittest.IsolatedAsyncioTestCase):
    name = "H.HarDwf"
    items = (fx.connection_table(11),)

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = fx.write(tmp.name, fx.document(self.items), self.name)
        self.original = self.path.read_bytes()
        self.bridge = AsyncMock(side_effect=self.answer)
        for p in (
            patch("main.altium_bridge.execute_command", new=self.bridge),
            patch("main.EXCHANGE_DIR", Path(tmp.name)),
            patch("harness_drawing_tools.EXCHANGE_DIR", Path(tmp.name)),
        ):
            p.start()
            self.addCleanup(p.stop)

    async def answer(self, command, params):
        is_open = params["action"] != "close"
        return {"success": True, "result": {"success": True, "open": is_open, "modified": False}}

    async def edit(self, operations, **kw):
        from harness_drawing_tools import edit_harness_drawing

        return json.loads(await edit_harness_drawing(None, str(self.path), operations, **kw))

    async def read(self, **kw):
        from harness_drawing_tools import get_harness_drawing_data

        return json.loads(await get_harness_drawing_data(None, str(self.path), **kw))


class EditTests(_Tools):
    async def test_dry_run_lists_the_changes(self):
        r = await self.edit([MODE], dry_run=True)
        self.assertEqual(r["results"][0]["changes"][0]["now"], "all_cavities")
        self.assertEqual(self.path.read_bytes(), self.original)
        self.bridge.assert_not_awaited()

    async def test_written_and_read_back(self):
        r = await self.edit([MODE], route="auto")
        self.assertTrue(r["success"], r)
        self.assertEqual((r["route"], r["read_back"]), ("file", True))
        item = (await self.read())["pages"][0]["items"][0]
        self.assertEqual(item["display_mode"], "all_cavities")

    async def test_a_file_that_reads_back_wrong_is_restored(self):
        def cut(doc, path=None):
            doc.path.write_bytes(hd.encode_stream(doc.xml[:-20].encode("utf-8")))

        with patch.object(hd.HarnessDrawing, "save", cut):
            r = await self.edit([MODE])
        self.assertEqual((r["success"], r["saved"], r["restored"]), (False, False, True))
        self.assertIn("read back", r["error"])
        self.assertEqual(self.path.read_bytes(), self.original)
        # the document was open: it must not stay closed
        self.assertEqual(self.bridge.await_args.args[1]["action"], "open")
        self.assertTrue(r["reopened"])

    async def test_a_failed_write_is_restored_and_reopened(self):
        def half(doc, path=None):
            doc.path.write_bytes(b"\x01\x05")
            raise OSError("disk full")

        def locked(doc, path=None):
            raise PermissionError("in use")

        for save, text in ((half, "disk full"), (locked, "in use")):
            with self.subTest(text), patch.object(hd.HarnessDrawing, "save", save):
                r = await self.edit([MODE])
                self.assertEqual((r["success"], r["saved"], r["restored"]), (False, False, True))
                self.assertIn("write failed", r["error"])
                self.assertIn(text, r["error"])
                self.assertEqual(self.path.read_bytes(), self.original)
                self.assertEqual(self.bridge.await_args.args[1]["action"], "open")
                self.assertTrue(r["reopened"])

    async def test_without_a_backup_nothing_is_closed(self):
        with patch("shutil.copy2", side_effect=OSError("disk full")):
            r = await self.edit([MODE])
        self.assertEqual((r["success"], r["saved"]), (False, False))
        self.assertIn("backup", r["error"])
        self.assertEqual([c.args[1]["action"] for c in self.bridge.await_args_list], ["status"])
        self.assertEqual(self.path.read_bytes(), self.original)

    async def test_a_failed_restore_names_the_backup(self):
        import shutil

        copy = shutil.copy2

        def cut(doc, path=None):
            doc.path.write_bytes(b"\x01\x05")

        def only_out(source, target):
            if Path(target) == self.path:
                raise PermissionError("in use")
            return copy(source, target)

        with patch.object(hd.HarnessDrawing, "save", cut), patch("shutil.copy2", only_out):
            r = await self.edit([MODE])
        self.assertEqual((r["success"], r["restored"]), (False, False))
        self.assertIn(r["backup"], r["error"])
        self.assertEqual(Path(r["backup"]).read_bytes(), self.original)


class CorruptFileTests(_Tools):
    """One clear error naming the file, whatever is wrong with it."""

    async def test_error_names_the_file(self):
        xml = hd.decode_stream(self.original)
        cases = {
            "empty": b"", "one byte": b"\x01", "other file": b"hello world, not a drawing" * 4,
            "half": self.original[: len(self.original) // 2], "cut xml": hd.encode_stream(xml[: len(xml) // 2]),
            "wrong end tag": hd.encode_stream(xml.replace(b"</Size>", b"</Sise>", 1)),
            "not utf-8": hd.encode_stream(xml.replace(b"P1", b"\xff\xfe", 1)),
            "no pages": hd.encode_stream(b"<Document></Document>"),
            "another document": hd.encode_stream(b"<Library><Pages></Pages></Library>"),
        }
        for name in ("C.HarDwf", "C.MbDwf"):
            self.path = self.path.with_name(name)
            for case, data in cases.items():
                with self.subTest(case, name=name):
                    self.path.write_bytes(data)
                    r = await self.read()
                    self.assertFalse(r["success"])
                    self.assertIn(f"{name} is not a readable Draftsman drawing", r["error"])
                    if name == "C.HarDwf":
                        r = await self.edit([MODE])
                        self.assertFalse(r["success"])
                        self.assertIn(f"{name} is not a readable", r["error"])
        self.bridge.assert_not_awaited()


MBA_VIEW = (
    f'<Item i:type="MbaViewData"><Id>11</Id>{fx.HEAD}<ElementItems/>'
    "<BoardSourceName>C:\\h\\Assembly.MbaDoc</BoardSourceName><CustomScale>1</CustomScale>"
    "<Location><X>96</X><Y>96</Y></Location><RotationV2>1</RotationV2>"
    "<Scale><Denominator>2</Denominator><Numenator>1</Numenator></Scale><ShowTitle>true</ShowTitle>"
    "<Size><Height>0</Height><Width>0</Width></Size><Title>Front</Title>"
    "<UseCustomScale>false</UseCustomScale><BoardShapeLineStyleId>1</BoardShapeLineStyleId>"
    '<PartNames xmlns:a="http://schemas.microsoft.com/2003/10/Serialization/Arrays">'
    "<a:string>Board A</a:string><a:string>Board B</a:string></PartNames>"
    "<ProjectionParams><PartIds/><ViewSide>4</ViewSide></ProjectionParams></Item>"
)
MBA_SECTION = (
    f'<Item i:type="MbaSectionViewData"><Id>12</Id>{fx.HEAD}<ElementItems/>'
    "<Location><X>300</X><Y>96</Y></Location>"
    "<Label>A</Label><SourceAssemblyViewId>11</SourceAssemblyViewId></Item>"
)


class MultiboardDrawingTests(_Tools):
    name = "S.MbDwf"
    items = (MBA_VIEW, MBA_SECTION)

    async def test_reads_the_views(self):
        r = await self.read()
        self.assertTrue(r["success"], r)
        self.assertEqual(r["drawing_kind"], "multi-board")
        self.assertIn("not checked", r["unverified"])
        view, section = r["pages"][0]["items"]
        self.assertEqual((view["kind"], view["parts"], view["view_side"], view["scale"], view["rotation"]),
                         ("Multi-board Assembly View", ["Board A", "Board B"], "Front", 0.5, 90))
        self.assertEqual((section["label"], section["source_view"]), ("A", "11"))
        self.assertFalse(r["out_of_date"]["compared"])
        self.assertIn("multi-board", r["out_of_date"]["reason"])
        self.assertIn("unverified", await self.read(issues_only=True))

    async def test_no_live_check(self):
        r = await self.read(live=True)
        self.assertFalse(r["altium_check"]["checked"])
        self.bridge.assert_not_awaited()

    async def test_no_edit_and_no_render(self):
        from harness_drawing_tools import render_harness_drawing

        for dry_run in (True, False):
            r = await self.edit([{"op": "delete_item", "item_id": 11}], dry_run=dry_run)
            self.assertFalse(r["success"])
            self.assertIn("multi-board", r["error"])
        r = json.loads(await render_harness_drawing(None, str(self.path)))
        self.assertIn("multi-board", r["error"])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.bridge.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
