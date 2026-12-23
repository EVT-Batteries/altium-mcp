"""The encoding of OutJob files: Altium reads and writes one without a BOM in
the system's ANSI code page (IniFileReader: StreamReader with EncodingACP).
The code page is patched, so the machine's does not matter."""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import main  # noqa: E402
import outjob_edit  # noqa: E402
from outjob_parser import parse_outjob  # noqa: E402

G = outjob_edit.GROUP
BOM = b"\xef\xbb\xbf"


class EncodingTest(unittest.TestCase):
    def setUp(self):
        self.code_page("cp1252")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "t.OutJob")
        self.calls = []

    def code_page(self, name):
        patcher = mock.patch.object(outjob_edit, "ANSI", name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def put(self, names=(b"A",), bom=b""):
        """An OutJob with a PDF container and outputs of these name bytes."""
        job = outjob_edit.new("t.OutJob")
        job.add_container("Docs", "pdf", folder="Docs")
        for n in range(1, len(names) + 1):
            for key, value in ((f"OutputType{n}", "Gerber"), (f"OutputName{n}", f"@{n}@"),
                               (f"Configuration{n}_Name1", "C"), (f"Configuration{n}_Item1", "Unit=mm")):
                job.set(G, key, value)
        raw = job.text().encode("ascii")
        for n, name in enumerate(names, 1):
            raw = raw.replace(f"@{n}@".encode(), name)
        with open(self.path, "wb") as f:
            f.write(bom + raw)

    def get(self):
        with open(self.path, "rb") as f:
            return f.read()

    def edit(self, *operations, dry_run=False):
        async def fake(command, params, timeout=None):
            self.calls.append(command)
            if command == "create_output":
                scratch = outjob_edit.read(params["document_path"])
                for key, value in (("OutputType1", params["output_type"]),
                                   ("OutputName1", params["output_name"]),
                                   ("OutputCategory1", params["category"]),
                                   ("PageOptions1", "Record=PageOptions|Printer=B\u00fcro")):
                    scratch.set(G, key, value)
                outjob_edit.write(params["document_path"], scratch)
            return {"success": True, "result": {"success": True}}

        with mock.patch.object(main.altium_bridge, "execute_command", fake), \
                mock.patch.object(main.altium_bridge, "_altium_running", lambda: True):
            return json.loads(asyncio.run(main.edit_outjob(None, self.path, list(operations), dry_run)))

    def rename(self, name):
        return self.edit({"op": "set_output", "output": 1, "new_name": name})

    def test_without_a_bom_new_text_is_ansi(self):
        self.put()
        self.assertTrue(self.rename("Pr\u00fcf\u00e9")["success"])
        self.assertIn(b"OutputName1=Pr\xfcf\xe9\r\n", self.get())
        self.assertFalse(self.get().startswith(BOM))
        self.assertEqual(parse_outjob(self.path)["outputs"][0]["name"], "Pr\u00fcf\u00e9")

    def test_it_is_the_systems_code_page(self):
        self.code_page("cp1251")
        self.put()
        self.assertTrue(self.rename("\u0416")["success"])
        self.assertIn(b"OutputName1=\xc6\r\n", self.get())
        self.assertEqual(parse_outjob(self.path)["outputs"][0]["name"], "\u0416")

    def test_with_a_bom_it_stays_utf8(self):
        self.put([b"\xc3\xbc"], bom=BOM)
        self.assertTrue(self.rename("\u00fc \u03a9")["success"])
        self.assertTrue(self.get().startswith(BOM + b"[OutputJobFile]"))
        self.assertIn(b"OutputName1=\xc3\xbc \xce\xa9\r\n", self.get())
        self.assertEqual(parse_outjob(self.path)["outputs"][0]["name"], "\u00fc \u03a9")

    def test_a_character_the_code_page_lacks_is_refused(self):
        self.put()
        before = self.get()
        for operation in ({"op": "set_output", "output": 1, "new_name": "R \u03a9"},
                          {"op": "set_output_setting", "output": 1, "key": "Unit", "value": "R \u03a9"},
                          {"op": "set_container", "name": "Docs", "folder": "R \u03a9"}):
            for dry_run in (True, False):
                out = self.edit(operation, dry_run=dry_run)
                self.assertFalse(out["success"], operation)
                for part in ("'\u03a9'", "R \u03a9", "cp1252"):
                    self.assertIn(part, out["errors"][0])
                self.assertEqual(self.get(), before)

    def test_utf8_bytes_without_a_bom_are_kept(self):
        # as an earlier version wrote them; Altium reads them as ANSI
        self.put([b"A", b"Pr\xc3\xbcf"])
        self.assertEqual(parse_outjob(self.path)["outputs"][1]["name"], "Pr\u00c3\u00bcf")
        self.assertTrue(self.rename("\u00e9")["success"])
        self.assertIn(b"OutputName1=\xe9\r\n", self.get())
        self.assertIn(b"OutputName2=Pr\xc3\xbcf\r\n", self.get())

    def test_bytes_the_code_page_cannot_give_back_are_not_edited(self):
        self.put([b"\x81"])     # not a character of cp1252
        before = self.get()
        out = self.rename("B")
        self.assertFalse(out["success"])
        self.assertIn("cp1252", out["error"])
        self.assertEqual(self.get(), before)

    def test_create_output_writes_ansi(self):
        self.put()
        out = self.edit({"op": "create_output", "type": "Gerber", "name": "Pr\u00fcf"})
        self.assertTrue(out["success"], out)
        self.assertIn(b"OutputName2=Pr\xfcf\r\n", self.get())
        self.assertIn(b"Printer=B\xfcro", self.get())   # what Altium saved in the scratch file

    def test_create_output_checks_the_name_before_altium(self):
        self.put()
        before = self.get()
        out = self.edit({"op": "create_output", "type": "Gerber", "name": "\u03a9"})
        self.assertFalse(out["success"])
        self.assertIn("cp1252", out["errors"][0])
        self.assertEqual((self.calls, self.get()), ([], before))

    def test_create_output_in_a_utf8_file_takes_any_name(self):
        self.put(bom=BOM)
        out = self.edit({"op": "create_output", "type": "Gerber", "name": "\u03a9"})
        self.assertTrue(out["success"], out)
        self.assertIn(b"OutputName2=\xce\xa9\r\n", self.get())

    def test_create_outjob_with_a_name_the_code_page_lacks(self):
        path = os.path.join(self.tmp.name, "\u03a9.OutJob")
        out = json.loads(asyncio.run(main.create_outjob(None, path)))
        self.assertFalse(out["success"])
        self.assertIn("cp1252", out["error"])
        self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
