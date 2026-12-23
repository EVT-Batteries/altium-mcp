"""edit_outjob's create_output (no Altium: the bridge is faked, and answers
create_output by writing what Altium writes for CreateOutputer and a save)."""
import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import main  # noqa: E402
import outjob_create  # noqa: E402
import outjob_edit  # noqa: E402

G = outjob_edit.GROUP


def altium_creates(path, category, type_, name):
    """The keys a saved file gains for a new output, as Altium writes them."""
    job = outjob_edit.read(path)
    n = len(job.outputs()) + 1
    for key, value in [(f"OutputType{n}", type_), (f"OutputName{n}", name),
                       (f"OutputCategory{n}", category), (f"OutputDocumentPath{n}", ""),
                       (f"OutputVariantName{n}", ""), (f"OutputEnabled{n}", "0")]:
        job.set(G, key, value)
    for c in job.containers():
        job.set(G, f"OutputEnabled{n}_OutputMedium{c['index']}", "0")
    job.set(G, f"OutputDefault{n}", "0")
    job.set(G, f"PageOptions{n}", "Record=PageOptions|CenterHorizontal=True")
    outjob_edit.write(path, job)


class CreateOutputTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "t.OutJob")
        job = outjob_edit.new("t.OutJob")
        job.add_container("Docs", "pdf", folder="Docs")
        outjob_edit.write(self.path, job)
        with open(self.path, "rb") as f:
            self.before = f.read()
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def bytes_now(self):
        with open(self.path, "rb") as f:
            return f.read()

    def run_tool(self, operations, running=True, reply="create", dry_run=False, was_open=True):
        async def fake(command, params, timeout=None):
            self.calls.append((command, dict(params)))
            if command == "release_outjob":
                return {"success": True, "result": {"success": True, "was_open": was_open}}
            if command == "create_output":
                if reply == "timeout":
                    return {"success": False, "error": "No response from Altium after 120 s, ..."}
                if reply == "upper":
                    altium_creates(params["document_path"], params["category"].upper(),
                                   params["output_type"].upper(), params["output_name"])
                if reply == "refused":
                    return {"success": False, "error": "Altium created no output"}
                if reply == "create":
                    altium_creates(params["document_path"], params["category"],
                                   params["output_type"], params["output_name"])
            return {"success": True, "result": {"success": True}}

        with mock.patch.object(main.altium_bridge, "execute_command", fake), \
                mock.patch.object(main.altium_bridge, "_altium_running", lambda: running):
            return json.loads(asyncio.run(main.edit_outjob(None, self.path, operations, dry_run)))

    def commands(self):
        return [c for c, _ in self.calls]

    def test_creates_with_the_category_of_the_type(self):
        out = self.run_tool([{"op": "create_output", "type": "bom_parttype", "name": "Parts",
                              "containers": ["Docs"]}])
        self.assertTrue(out["success"], out)
        self.assertTrue(out["written"])
        self.assertEqual(self.commands(), ["create_output", "release_outjob", "reopen_outjob"])
        sent = self.calls[0][1]
        self.assertEqual((sent["category"], sent["output_type"]), ("Report", "BOM_PartType"))
        # Altium works on a scratch file, never on the OutJob, and it is removed
        self.assertNotEqual(os.path.normcase(sent["document_path"]), os.path.normcase(self.path))
        self.assertFalse(os.path.exists(sent["document_path"]))
        job = outjob_edit.read(self.path)
        self.assertEqual(job.outputs(), [{"index": 1, "type": "BOM_PartType", "name": "Parts",
                                          "enabled": False, "containers": ["Docs"]}])
        self.assertEqual(job.get(G, "OutputCategory1"), "Report")
        self.assertIn("CenterHorizontal", job.get(G, "PageOptions1"))

    def test_nothing_else_in_the_file_changes(self):
        self.run_tool([{"op": "create_output", "type": "Gerber", "name": "Gerbers"}])
        old = self.before.decode().split("\r\n")
        new = self.bytes_now().decode().split("\r\n")
        self.assertEqual([line for line in old if line not in new], [])
        self.assertTrue(all(line.startswith(("Output", "PageOptions1="))
                            for line in new if line not in old))

    def test_later_operations_edit_the_new_output(self):
        out = self.run_tool([
            {"op": "create_output", "type": "BOM_PartType", "name": "Parts",
             "document_path": "Board.PcbDoc"},
            {"op": "set_bom_columns", "output": "Parts", "columns": ["Designator", "Quantity"]},
            {"op": "set_output", "output": "Parts", "enabled": True},
        ])
        self.assertTrue(out["success"], out)
        job = outjob_edit.read(self.path)
        self.assertEqual(job.get(G, "OutputDocumentPath1"), "Board.PcbDoc")
        self.assertEqual([c for c, _ in job.bom_columns(1)], ["Designator", "Quantity"])
        self.assertEqual(job.get(G, "OutputEnabled1"), "1")

    def test_position_in_the_container(self):
        out = self.run_tool([
            {"op": "create_output", "type": "Schematic Print", "name": "A", "containers": ["Docs"]},
            {"op": "create_output", "type": "PCB Print", "name": "B", "containers": ["Docs"]},
            {"op": "create_output", "type": "Composite", "name": "C", "containers": ["Docs"],
             "position": 2},
        ])
        self.assertTrue(out["success"], out)
        job = outjob_edit.read(self.path)
        docs = job.container("Docs")["index"]
        self.assertEqual([o["name"] for o in job.container_order(docs)], ["A", "C", "B"])

    def test_position_is_checked(self):
        for extra, word in (({"position": 1}, "containers"),
                            ({"position": 3, "containers": ["Docs"]}, "1 to 1"),
                            ({"position": 0, "containers": ["Docs"]}, "1 to 1")):
            out = self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G", **extra}])
            self.assertFalse(out["success"])
            self.assertIn(word, out["errors"][0])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.bytes_now(), self.before)

    def test_unknown_type_is_refused_before_altium(self):
        out = self.run_tool([{"op": "create_output", "type": "Gerbers", "name": "G"}])
        self.assertFalse(out["success"])
        self.assertIn("Gerber", out["errors"][0])
        self.assertIn("category", out["errors"][0])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.bytes_now(), self.before)

    def test_unknown_type_with_a_category_goes_to_altium(self):
        out = self.run_tool([{"op": "create_output", "type": "New Print", "name": "N",
                              "category": "documentation"}])
        self.assertTrue(out["success"], out)
        self.assertEqual(self.calls[0][1]["category"], "Documentation")
        self.assertEqual(self.calls[0][1]["output_type"], "New Print")

    def test_wrong_category_is_refused(self):
        for type_, category, word in (("Gerber", "Report", "Fabrication"),
                                      ("New Print", "Prints", "Documentation")):
            out = self.run_tool([{"op": "create_output", "type": type_, "name": "G",
                                  "category": category}])
            self.assertFalse(out["success"])
            self.assertIn(word, out["errors"][0])
        self.assertEqual(self.calls, [])

    def test_used_name_is_refused(self):
        self.run_tool([{"op": "create_output", "type": "Gerber", "name": "Gerbers"}])
        self.calls, before = [], self.bytes_now()
        out = self.run_tool([{"op": "create_output", "type": "NC Drill", "name": "GERBERS"}])
        self.assertFalse(out["success"])
        self.assertIn("already", out["errors"][0])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.bytes_now(), before)

    def test_a_failing_operation_reaches_no_altium(self):
        out = self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G"},
                             {"op": "remove_output", "output": "Nope"}])
        self.assertFalse(out["success"])
        self.assertFalse(out["written"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.bytes_now(), self.before)

    def test_dry_run_reaches_no_altium(self):
        out = self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G"}],
                            running=False, dry_run=True)
        self.assertTrue(out["success"], out)
        self.assertEqual([o["name"] for o in out["outputs"]], ["G"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.bytes_now(), self.before)

    def test_needs_a_running_altium(self):
        out = self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G"}], running=False)
        self.assertFalse(out["success"])
        self.assertFalse(out["written"])
        self.assertIn("running", out["error"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.bytes_now(), self.before)

    def test_altium_refusing_leaves_the_file_alone(self):
        out = self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G"}], reply="refused")
        self.assertFalse(out["success"])
        self.assertFalse(out["written"])
        self.assertIn("created no output", out["error"])
        self.assertEqual(self.commands(), ["create_output"])
        self.assertEqual(self.bytes_now(), self.before)

    def test_success_without_the_output_in_the_saved_file_is_a_failure(self):
        out = self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G"}], reply="silent")
        self.assertFalse(out["success"])
        self.assertFalse(out["written"])
        self.assertIn("saved file", out["error"])
        self.assertEqual(self.bytes_now(), self.before)

    def test_the_name_does_not_go_through_altium(self):
        # "category" is also a request key; the other is not ASCII
        for name in ("category", "board_path", "St\u00fcckliste \u00b1"):
            self.calls = []
            out = self.run_tool([{"op": "create_output", "type": "Gerber", "name": name}])
            self.assertTrue(out["success"], out)
            sent = self.calls[0][1]["output_name"]
            self.assertTrue(sent.isascii() and sent.isalnum(), sent)
            self.assertNotEqual(sent.lower(), name.lower())
            self.assertEqual(outjob_edit.read(self.path).outputs()[-1]["name"], name)

    def test_the_saved_type_may_be_spelled_differently(self):
        out = self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G"}], reply="upper")
        self.assertTrue(out["success"], out)

    def test_a_timeout_keeps_the_scratch_file_and_names_it(self):
        out = self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G"}], reply="timeout")
        scratch = self.calls[0][1]["document_path"]
        self.addCleanup(shutil.rmtree, os.path.dirname(scratch), True)
        self.assertFalse(out["success"])
        self.assertTrue(os.path.exists(scratch))
        self.assertIn(scratch, out["error"])
        self.assertIn("close", out["error"])
        self.assertEqual(self.bytes_now(), self.before)

    def test_a_refusal_removes_the_scratch_folder(self):
        self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G"}], reply="refused")
        self.assertFalse(os.path.exists(os.path.dirname(self.calls[0][1]["document_path"])))

    def test_a_scratch_file_that_cannot_be_written_is_reported(self):
        with mock.patch.object(outjob_edit, "write", side_effect=OSError("disk full")):
            out = self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G"}])
        self.assertFalse(out["success"])
        self.assertIn("disk full", out["error"])
        self.assertEqual(self.calls, [])

    def test_a_timeout_is_not_reported_as_a_changed_design(self):
        self.assertFalse(main._is_mutating("create_output", {}))

    def test_the_script_takes_what_the_server_sends(self):
        self.run_tool([{"op": "create_output", "type": "Gerber", "name": "G"}])
        scripts = os.path.join(os.path.dirname(__file__), "..", "AltiumScript")

        def source(name):
            with open(os.path.join(scripts, name), encoding="latin-1") as f:
                return f.read()

        case = re.search(r"'create_output':\s*Result := (\w+)\((.*?)\);\s*\n", source("Altium_API.pas"),
                         re.S)
        self.assertIsNotNone(case)
        keys = re.findall(r"RequestText\(RequestData, '(\w+)'", case.group(2))
        self.assertEqual(sorted(keys), sorted(self.calls[0][1]))
        utils = source("other_utils.pas")
        routine = re.search(rf"^function {case.group(1)}\((.*?)\): String;", utils, re.M)
        self.assertIsNotNone(routine)
        self.assertEqual(routine.group(1).count("String"), len(keys))
        # it opens its own document: no board or sheet is focused for it
        skipped = utils.split("skip focusing", 1)[1].split("then", 1)[0]
        self.assertIn("(CommandName = 'create_output')", skipped)


class OutputTypeTableTest(unittest.TestCase):
    def test_agrees_with_the_outjob_altium_wrote_as_the_script_project(self):
        """Altium_API.PrjScr lists every output type under '<category> Outputs'."""
        path = os.path.join(os.path.dirname(__file__), "..", "AltiumScript", "Altium_API.PrjScr")
        category, found = None, {}
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f.read().splitlines():
                if line.startswith("Name=") and line.endswith(" Outputs"):
                    category = line[len("Name="):-len(" Outputs")]
                elif line.startswith("OutputType") and category:
                    found[line.split("=", 1)[1]] = category
        self.assertGreater(len(found), 60)
        self.assertEqual({t: c for t, c in found.items() if outjob_create.TYPES.get(t) != c}, {})
        self.assertLessEqual(set(outjob_create.TYPES.values()), set(outjob_create.CATEGORIES))


if __name__ == "__main__":
    unittest.main()
