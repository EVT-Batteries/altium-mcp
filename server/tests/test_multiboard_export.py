"""export_multiboard_schematic and the check against Altium's own loader
(synthetic data, bridge mocked).

Run from server/:  python -m pytest tests/test_multiboard_export.py -q
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import multiboard as mb
import multiboard_check as mc
from PIL import Image
from test_multiboard_edit import _write


def _loaded(path):
    """What Altium's loader answers when it reads path as this server does."""
    model = mb.parse_mbsdoc(path)
    reply = {"success": True, "open": False, "modified": False}
    for kind, key in mc.ALTIUM_KINDS.items():
        reply[key] = [
            {"designator": b["designator"], "entries": len(b["entries"])}
            for b in model["blocks"]
            if b["kind"] == kind
        ]
    reply["connections"] = len(model["connections"])
    return reply


def _pdf(*rects, size=(200, 100)):
    """A PDF of one page of size points per rect (x, y, w, h, y up), filled black."""
    pages = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(rects)))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{pages}] /Count {len(rects)} >>",
    ]
    for i, rect in enumerate(rects):
        content = "0 0 0 rg {} {} {} {} re f".format(*rect)
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {size[0]} {size[1]}] "
            f"/Contents {4 + 2 * i} 0 R >>"
        )
        objects.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")
    data, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(data)
    data += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    data += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    data += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode()
    return data + f"startxref\n{xref}\n%%EOF\n".encode()


# sheet 1 black in its bottom-left quarter, sheet 2 in its top-right quarter
ONE_SHEET = _pdf((0, 0, 100, 50))
TWO_SHEETS = _pdf((0, 0, 100, 50), (100, 50, 100, 50))
BLACK, WHITE = (0, 0, 0), (255, 255, 255)


def _picture(path):
    with Image.open(path) as image:
        assert image.format == "PNG"
        return image.convert("RGB")


def _corners(image):
    """Colours in the middle of the bottom-left and the top-right quarter."""
    w, h = image.size
    return image.getpixel((w // 4, 3 * h // 4)), image.getpixel((3 * w // 4, h // 4))


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "T.MbsDoc"
        _write(self.path)
        self.model = mb.parse_mbsdoc(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_reading_in_another_order_has_no_difference(self):
        reply = _loaded(self.path)
        for key in mc.ALTIUM_KINDS.values():
            reply[key].reverse()
        self.assertEqual(mc.differences(self.model, reply), [])

    def test_each_difference_is_reported(self):
        reply = _loaded(self.path)
        kind, key = next((k, v) for k, v in mc.ALTIUM_KINDS.items() if reply[v])
        block = reply[key][0]
        ours = block["entries"]
        block["entries"] = ours + 1
        reply["connections"] += 2
        found = mc.differences(self.model, reply)
        self.assertEqual(len(found), 2, found)
        self.assertIn(f"{kind} {block['designator']}", found[0])
        self.assertIn(f"{ours} in the file reading, {ours + 1} in Altium", found[0])
        self.assertIn("connections", found[1])

    def test_missing_and_unknown_block(self):
        reply = _loaded(self.path)
        key = next(v for v in mc.ALTIUM_KINDS.values() if reply[v])
        gone = reply[key][0]["designator"]
        reply[key][0]["designator"] = "EXTRA"
        found = " ".join(mc.differences(self.model, reply))
        self.assertIn(f"{gone}: in the file reading, not in Altium", found)
        self.assertIn("EXTRA: in Altium, not in the file reading", found)

    def test_block_counted_as_another_kind(self):
        reply = _loaded(self.path)
        source = next(v for v in mc.ALTIUM_KINDS.values() if reply[v])
        target = next(v for v in mc.ALTIUM_KINDS.values() if v != source)
        reply[target].append(reply[source].pop())
        self.assertTrue(mc.differences(self.model, reply))

    def test_reply_without_counts_is_refused(self):
        with self.assertRaises(ValueError):
            mc.differences(self.model, {"success": True, "open": True})


class _Altium:
    """The bridge: records the calls, answers 'loaded' and writes an export."""

    def __init__(self, path):
        self.calls = []
        self.loaded = _loaded(path)
        self.content = ONE_SHEET
        self.modified = False
        self.error = None
        self.left_open = False

    async def __call__(self, command, params):
        assert command == "multiboard_document"
        self.calls.append(dict(params))
        action = params["action"]
        if self.error and action in ("export", "loaded"):
            return {"success": False, "error": self.error}
        if action == "loaded":
            return {"success": True, "result": self.loaded}
        if action == "export" and self.content is not None:
            Path(params["output_path"]).write_bytes(self.content)
        return {
            "success": True,
            "result": {
                "success": True,
                "open": action != "close",
                "modified": self.modified,
                "left_open": self.left_open,
            },
        }

    @property
    def actions(self):
        return [c["action"] for c in self.calls]


class _ToolCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "T.MbsDoc"
        _write(self.path)
        self.altium = _Altium(self.path)
        self.patches = [
            patch(
                "main.altium_bridge.execute_command",
                new=AsyncMock(side_effect=self.altium.__call__),
            ),
            patch("multiboard_tools.EXCHANGE_DIR", self.dir),
            patch("multiboard._harness_connectors", return_value=[]),
            patch("multiboard_tools.find_dblib", return_value=None),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


class ExportTest(_ToolCase):
    async def export(self, output, source=None, **kw):
        import multiboard_tools

        return json.loads(
            await multiboard_tools.export_multiboard_schematic(
                None,
                file_path=str(source or self.path),
                output_path=str(output),
                **kw,
            )
        )

    def files(self):
        return sorted(p.name for p in self.dir.iterdir())

    async def test_writes_each_format(self):
        for suffix, asked in ((".pdf", "pdf"), (".svg", "svg"), (".PNG", "pdf")):
            out = self.dir / f"drawing_{suffix[1:].lower()}{suffix}"
            result = await self.export(out)
            self.assertTrue(result["success"], result)
            call = self.altium.calls[-1]
            self.assertEqual(call["action"], "export")
            self.assertEqual(call["export_format"], asked)
            self.assertTrue(call["output_path"].endswith(f".{asked}"), call)
            self.assertEqual(call["document_path"], str(self.path.resolve()))
            self.assertNotIn("max_width", call)
            self.assertEqual(result["bytes"], out.stat().st_size)
        self.assertEqual(
            (self.dir / "drawing_pdf.pdf").read_bytes(), self.altium.content
        )
        self.assertEqual(
            self.files(),
            ["T.MbsDoc", "drawing_pdf.pdf", "drawing_png.PNG", "drawing_svg.svg"],
        )

    async def test_refusals_do_not_reach_altium(self):
        (self.dir / "old.pdf").write_bytes(b"old")
        (self.dir / "a=b").mkdir()
        (self.dir / "folder.pdf").mkdir()
        (self.dir / "broken.MbsDoc").write_bytes(b"not a zip")
        cases = [
            (None, self.dir / "old.pdf", "overwrite"),
            (None, self.dir / "no" / "x.pdf", "folder"),
            (None, self.dir / "old.pdf" / "x.pdf", "folder"),
            (None, self.dir / "x.jpg", ".pdf"),
            (None, "x.pdf", "full path"),
            (None, "", "output_path"),
            (None, self.dir / "a=b" / "x.pdf", "'='"),
            (None, self.dir / "x|y.pdf", "'|'"),
            (None, self.dir / "folder.pdf", "is a folder"),
            (self.dir / "none.MbsDoc", self.dir / "x.pdf", ".MbsDoc"),
            (self.dir / "broken.MbsDoc", self.dir / "x.pdf", "could not read"),
        ]
        for source, output, message in cases:
            result = await self.export(output, source=source)
            self.assertFalse(result["success"], (output, result))
            self.assertIn(message.lower(), result["error"].lower())
        self.assertEqual(self.altium.calls, [])
        self.assertEqual((self.dir / "old.pdf").read_bytes(), b"old")

    async def test_overwrite_replaces_the_whole_file(self):
        out = self.dir / "old.pdf"
        out.write_bytes(b"a much longer old file" * 10)
        result = await self.export(out, overwrite=True)
        self.assertTrue(result["success"], result)
        self.assertEqual(out.read_bytes(), self.altium.content)

    async def test_no_file_or_empty_file_is_a_failure_and_keeps_the_old_one(self):
        out = self.dir / "old.pdf"
        out.write_bytes(b"old")
        for content in (None, b""):
            self.altium.content = content
            result = await self.export(out, overwrite=True)
            self.assertFalse(result["success"], result)
            self.assertEqual(out.read_bytes(), b"old")
            self.assertEqual(self.files(), ["T.MbsDoc", "old.pdf"])

    async def test_altium_error_is_passed_on(self):
        self.altium.error = "SystemDesigner is not available"
        result = await self.export(self.dir / "x.pdf")
        self.assertFalse(result["success"])
        self.assertIn(self.altium.error, result["error"])

    async def test_unsaved_changes_are_in_the_export(self):
        self.altium.modified = True
        result = await self.export(self.dir / "x.pdf")
        self.assertTrue(result["success"], result)
        self.assertIn("unsaved", " ".join(result["warnings"]))

    def two_sheets(self):
        self.altium.content = TWO_SHEETS
        parts = mb.read_mbsdoc_parts(self.path) | {"Pages/page_2.json": {}}
        return patch("multiboard.read_mbsdoc_parts", return_value=parts)

    async def test_several_sheets(self):
        with self.two_sheets():
            pdf = await self.export(self.dir / "x.pdf")
            self.assertEqual(pdf["sheets"], 2)
            self.assertNotIn("warnings", pdf)
            svg = await self.export(self.dir / "x.svg")
            self.assertIn("overlaid", " ".join(svg["warnings"]))
            first = await self.export(self.dir / "1.png")
            second = await self.export(self.dir / "2.png", page=2)
        for result, page in ((first, 1), (second, 2)):
            self.assertEqual((result["sheets"], result["page"]), (2, page))
            self.assertNotIn("warnings", result)
        self.assertEqual(_corners(_picture(self.dir / "1.png")), (BLACK, WHITE))
        self.assertEqual(_corners(_picture(self.dir / "2.png")), (WHITE, BLACK))

    async def test_page_out_of_range_is_refused_before_altium(self):
        with self.two_sheets():
            for page in (0, 3):
                result = await self.export(self.dir / "x.png", page=page)
                self.assertFalse(result["success"], result)
                self.assertIn("2 sheets", result["error"])
            result = await self.export(self.dir / "x.pdf", page=2)
            self.assertFalse(result["success"], result)
        self.assertEqual(self.altium.calls, [])

    async def test_pdf_with_fewer_pages_than_the_file_leaves_no_file(self):
        with self.two_sheets():
            self.altium.content = ONE_SHEET
            result = await self.export(self.dir / "x.png", page=2)
        self.assertFalse(result["success"], result)
        self.assertEqual(self.files(), ["T.MbsDoc"])

    async def test_a_document_opened_for_the_export_is_said_to_stay_open(self):
        self.altium.left_open = True
        result = await self.export(self.dir / "x.pdf")
        self.assertIs(result["opened_and_left_open"], True)
        self.altium.left_open = False
        result = await self.export(self.dir / "y.pdf")
        self.assertNotIn("opened_and_left_open", result)

    async def test_folder_that_cannot_be_written_is_refused_before_altium(self):
        with patch("pathlib.Path.open", side_effect=PermissionError("denied")):
            result = await self.export(self.dir / "x.pdf")
        self.assertFalse(result["success"])
        self.assertIn("cannot write", result["error"])
        self.assertEqual(self.altium.calls, [])

    async def test_path_too_long_is_refused_before_altium(self):
        result = await self.export(self.dir / ("n" * 260 + ".pdf"))
        self.assertFalse(result["success"])
        self.assertIn("too long", result["error"])
        self.assertEqual(self.altium.calls, [])

    async def test_timeout_names_the_file_altium_may_still_write(self):
        async def late(command, params):
            self.altium.calls.append(dict(params))
            return {"success": False, "error": "No response within 120 s"}

        with patch("main.altium_bridge.execute_command", new=late):
            result = await self.export(self.dir / "x.pdf")
        self.assertFalse(result["success"])
        self.assertIn("No response", result["error"])
        self.assertIn(self.altium.calls[0]["output_path"], result["error"])

    async def test_a_leftover_that_cannot_be_removed_is_named(self):
        unlink = Path.unlink

        def held(path, *args, **kwargs):
            if path.stat().st_size:
                raise PermissionError("in use")
            unlink(path, *args, **kwargs)

        async def failing(command, params):
            self.altium.calls.append(dict(params))
            Path(params["output_path"]).write_bytes(b"half")
            return {"success": False, "error": "script stopped"}

        with (
            patch("main.altium_bridge.execute_command", new=failing),
            patch("pathlib.Path.unlink", autospec=True, side_effect=held),
        ):
            result = await self.export(self.dir / "x.pdf")
        self.assertFalse(result["success"])
        draft = self.altium.calls[0]["output_path"]
        self.assertIn("script stopped", result["error"])
        self.assertIn(f"could not remove {draft}", result["error"])

    async def test_mapped_drive_path_is_not_resolved_away(self):
        with patch("pathlib.Path.resolve", side_effect=AssertionError("resolved")):
            result = await self.export(self.dir / "x.pdf")
        self.assertTrue(result["success"], result)
        self.assertEqual(
            self.altium.calls[0]["document_path"], os.path.abspath(self.path)
        )

    async def test_bitmap_size(self):
        # the page is 200 x 100 points
        for limits, size in (
            ({}, (4000, 2000)),
            ({"max_width": 300}, (300, 150)),
            ({"max_height": 300}, (600, 300)),
            ({"max_width": 1000, "max_height": 100}, (200, 100)),
        ):
            out = self.dir / "x.png"
            result = await self.export(out, overwrite=True, **limits)
            self.assertTrue(result["success"], result)
            self.assertEqual(_picture(out).size, size, limits)
            self.assertEqual(result["px"], list(size))
        for bad in ({"max_width": 20001}, {"max_height": -1}):
            result = await self.export(self.dir / "big.png", **bad)
            self.assertFalse(result["success"], result)
        result = await self.export(self.dir / "z.pdf", max_width=4000)
        self.assertFalse(result["success"])

    async def test_too_many_pixels_are_refused_and_keep_the_old_file(self):
        out = self.dir / "x.png"
        out.write_bytes(b"old")
        result = await self.export(out, overwrite=True, max_width=20000)
        self.assertFalse(result["success"], result)
        self.assertIn("pixels", result["error"])
        self.assertEqual(out.read_bytes(), b"old")
        self.assertEqual(self.files(), ["T.MbsDoc", "x.png"])

    async def test_a_pdf_that_cannot_be_read_keeps_the_old_file(self):
        out = self.dir / "x.png"
        out.write_bytes(b"old")
        self.altium.content = b"not a pdf"
        result = await self.export(out, overwrite=True)
        self.assertFalse(result["success"], result)
        self.assertEqual(out.read_bytes(), b"old")
        self.assertEqual(self.files(), ["T.MbsDoc", "x.png"])


class CheckTest(_ToolCase):
    async def edit(self):
        import multiboard_tools

        return json.loads(
            await multiboard_tools.edit_multiboard_schematic(
                None,
                document_path=str(self.path),
                operations=[{"op": "set_title", "block": "MOD_1", "title": "New"}],
            )
        )

    async def data(self, **kw):
        import multiboard_tools

        return json.loads(
            await multiboard_tools.get_multiboard_data(
                None, file_path=str(self.path), **kw
            )
        )

    async def test_edit_is_checked(self):
        result = await self.edit()
        self.assertEqual(self.altium.actions, ["status", "close", "open", "loaded"])
        check = result["altium_check"]
        self.assertTrue(check["ran"], check)
        self.assertTrue(check["matches"], check)
        self.assertEqual(check["differences"], [])

    async def test_edit_reports_differences_and_stays_successful(self):
        self.altium.loaded["connections"] += 1
        result = await self.edit()
        self.assertTrue(result["success"] and result["saved"])
        self.assertFalse(result["altium_check"]["matches"])
        self.assertEqual(len(result["altium_check"]["differences"]), 1)

    async def test_edit_succeeds_when_the_check_cannot_run(self):
        self.altium.error = "SystemDesignServer is not available"
        result = await self.edit()
        self.assertTrue(result["success"] and result["saved"])
        self.assertFalse(result["altium_check"]["ran"])
        self.assertIn(self.altium.error, result["altium_check"]["reason"])

    async def test_unexpected_reply_is_not_a_match(self):
        self.altium.loaded = {"success": True}
        check = (await self.edit())["altium_check"]
        self.assertFalse(check["ran"])
        self.assertNotIn("matches", check)

    async def test_altium_not_answering_is_asked_once(self):
        calls = []

        async def dead(command, params):
            calls.append(params["action"])
            raise TimeoutError("Altium does not answer")

        with patch("main.altium_bridge.execute_command", new=dead):
            result = await self.edit()
        self.assertTrue(result["saved"])
        self.assertFalse(result["altium_check"]["ran"])
        self.assertEqual(calls, ["status"])

    async def test_file_altium_loads_as_empty(self):
        for key in mc.ALTIUM_KINDS.values():
            self.altium.loaded[key] = []
        self.altium.loaded["connections"] = 0
        check = (await self.edit())["altium_check"]
        self.assertFalse(check["matches"])
        self.assertIn("overwrite", check["warning"])

    async def test_some_difference_is_no_empty_load(self):
        self.altium.loaded["connections"] = 0
        check = (await self.data(check_with_altium=True))["altium_check"]
        self.assertNotIn("warning", check)

    async def test_check_says_when_it_left_the_document_open(self):
        self.altium.loaded["left_open"] = True
        check = (await self.data(check_with_altium=True))["altium_check"]
        self.assertIs(check["opened_and_left_open"], True)

    async def test_on_request_only(self):
        self.assertNotIn("altium_check", await self.data())
        self.assertEqual(self.altium.calls, [])
        check = (await self.data(check_with_altium=True))["altium_check"]
        self.assertTrue(check["matches"], check)
        self.assertEqual(self.altium.actions, ["loaded"])

    async def test_live_data_of_unsaved_document_is_said(self):
        self.altium.loaded |= {"open": True, "modified": True}
        check = (await self.data(check_with_altium=True))["altium_check"]
        self.assertIn("unsaved", check["note"])


if __name__ == "__main__":
    unittest.main()
