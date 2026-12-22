"""Unit tests for the layout description refresh run_output_jobs does before a
harness project's BOM / Manufacturing Data (Altium drops the Description
parameter of coverings and layout labels whenever it loads a layout drawing).
Synthetic project, OutJob and library; the layout parser and the layout edit
are mocked, nothing reaches Altium.

Run from server/:  python -m unittest tests.test_layout_descriptions -v
"""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import harness_tools
import main
from harness_fixture import write_wirdoc


class _Table:
    name = "mechanicals.csv"

    def __init__(self, rows):
        self.rows = rows

    def parameters(self, row):
        return dict(self.rows[row])


class _Library:
    def __init__(self, rows):
        self.table = _Table(rows)

    def find(self, pn):
        return (self.table, pn) if pn in self.table.rows else None


LIBRARY = _Library(
    {
        "SLEEVE-6": {"Description": "Braided sleeve, 6 mm", "Color": "Black"},
        "LABEL-A": {"Description": "Heat shrink label"},
    }
)


def _layout():
    return {
        "coverings": [
            {"designator": "COV1", "unique_id": "UCOV1", "part_number": "SLEEVE-6",
             "parameters": {"Color": "Black"}},
            # not in the library: keeps the Description the saved file holds
            {"designator": "COV2", "unique_id": "UCOV2", "part_number": "OTHER",
             "parameters": {"description": "Tape, 19 mm"}},
            # nothing to write
            {"designator": "COV3", "unique_id": "UCOV3", "part_number": "",
             "parameters": {}},
        ],
        "layout_labels": [
            {"designator": "L1", "unique_id": "UL1", "part_number": "LABEL-A",
             "parameters": {}},
        ],
    }


OUTJOB = """[OutputGroup1]
Name=Job
OutputMedium1=Drawings
OutputMedium1_Type=Publish
OutputMedium2=Manufacturing Data
OutputMedium2_Type=GeneratedFiles
OutputType1=PCBDrawing
OutputName1=Draftsman
OutputEnabled1_OutputMedium1=1
OutputType2=BOM_ReportManufacturing
OutputName2=Manufacturing Data
OutputEnabled2_OutputMedium2=1
"""


def _project(tmp: Path, outjob_listed: bool = True) -> Path:
    docs = ["H.WirDoc", "H.LdrDoc", "H.HarDwf"] + (["H.OutJob"] if outjob_listed else [])
    lines = ["[Design]", "Version=1.0", ""]
    for n, d in enumerate(docs, start=1):
        lines += [f"[Document{n}]", f"DocumentPath={d}", ""]
        (tmp / d).write_bytes(b"")
    (tmp / "H.PrjHar").write_text("\r\n".join(lines), encoding="utf-8")
    (tmp / "H.OutJob").write_text(OUTJOB, encoding="utf-8")
    return tmp / "H.OutJob"


class TestDescriptionUpdates(unittest.TestCase):
    def test_from_library_else_saved_file(self):
        covs, lbls, without = harness_tools._layout_description_updates(_layout(), LIBRARY)
        self.assertEqual(
            covs,
            [
                {"unique_id": "UCOV1", "parameters": {"Description": "Braided sleeve, 6 mm"}},
                {"unique_id": "UCOV2", "parameters": {"Description": "Tape, 19 mm"}},
            ],
        )
        self.assertEqual(
            lbls, [{"unique_id": "UL1", "parameters": {"Description": "Heat shrink label"}}]
        )
        self.assertEqual(without, ["COV3"])

    def test_without_library_the_saved_file_only(self):
        covs, lbls, without = harness_tools._layout_description_updates(_layout(), None)
        self.assertEqual([c["unique_id"] for c in covs], ["UCOV2"])
        self.assertEqual(lbls, [])
        self.assertEqual(without, ["COV1", "COV3", "L1"])


class TestOutJobTrigger(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_only_containers_running_a_bom_output(self):
        outjob = _project(self.tmp)
        self.assertTrue(
            harness_tools._outjob_reads_layout_descriptions(outjob, ["Manufacturing Data"])
        )
        self.assertTrue(
            harness_tools._outjob_reads_layout_descriptions(outjob, ["drawings", "MANUFACTURING DATA"])
        )
        self.assertFalse(harness_tools._outjob_reads_layout_descriptions(outjob, ["Drawings"]))

    def test_harness_project_found_by_its_document_list(self):
        outjob = _project(self.tmp)
        self.assertEqual(
            harness_tools._outjob_harness_project(outjob.resolve()).resolve(),
            (self.tmp / "H.PrjHar").resolve(),
        )
        other = Path(tempfile.mkdtemp())
        outjob = _project(other, outjob_listed=False)
        self.assertIsNone(harness_tools._outjob_harness_project(outjob.resolve()))


class TestHook(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.outjob = _project(self.tmp)
        self.edit = AsyncMock(return_value=json.dumps({"success": True}))
        self.patches = [
            patch("harness_tools.parse_ldrdoc", return_value=_layout()),
            patch("harness_tools.edit_harness_layout", self.edit),
            patch("harness_tools.find_dblib", return_value=self.tmp / "my.DbLib"),
            patch("harness_tools.load_dblib", return_value=LIBRARY),
        ]
        (self.tmp / "my.DbLib").write_text("", encoding="utf-8")
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def run_hook(self, containers, outjob=None):
        return asyncio.run(
            harness_tools._refresh_descriptions_before_outputs(
                None, str(outjob or self.outjob), containers
            )
        )

    def test_registered_with_run_output_jobs(self):
        self.assertIn(
            harness_tools._refresh_descriptions_before_outputs, main.PRE_OUTPUT_JOB_HOOKS
        )

    def test_writes_the_layouts_before_a_manufacturing_data_run(self):
        key, report = self.run_hook(["Manufacturing Data"])
        self.assertEqual(key, "layout_descriptions_refreshed")
        self.assertTrue(report["success"])
        (doc,) = report["documents"]
        self.assertEqual(Path(doc["document"]), (self.tmp / "H.LdrDoc").resolve())
        self.assertEqual(doc["refreshed"], 3)
        self.assertEqual(doc["without_description"], ["COV3"])
        kwargs = self.edit.await_args.kwargs
        self.assertEqual(kwargs["document_path"], str((self.tmp / "H.LdrDoc").resolve()))
        self.assertEqual(len(kwargs["coverings"]), 2)
        self.assertEqual(len(kwargs["layout_labels"]), 1)

    def test_nothing_for_other_outputs_or_an_unnamed_outjob(self):
        self.assertIsNone(self.run_hook(["Drawings"]))
        self.assertIsNone(
            asyncio.run(
                harness_tools._refresh_descriptions_before_outputs(None, "", ["Manufacturing Data"])
            )
        )
        self.edit.assert_not_awaited()

    def test_a_drawing_with_closed_beta_objects_is_left_alone(self):
        write_wirdoc(self.tmp / "H.LdrDoc", [{"RECORD": 150, "UniqueID": "DYN"}])
        _, report = self.run_hook(["Manufacturing Data"])
        self.assertFalse(report["success"])
        (doc,) = report["documents"]
        self.assertFalse(doc["success"])
        self.assertIn("1 dynamic_symbol", doc["error"])
        # what the reports lack, and the tool that has the argument
        self.assertIn("Description of 3 coverings / layout labels", doc["error"])
        self.assertIn("sync_harness_library(allow_closed_beta_loss=True)", doc["error"])
        self.assertEqual(doc["refreshed"], 0)
        self.edit.assert_not_awaited()

    def test_dropped_3d_models_are_a_warning(self):
        def saved_file(_path):
            left = 0 if self.edit.await_count else 2
            return {**_layout(), "embedded_3d_models": {"count": left, "of": []}}

        # the last two: a first run saved the drawing, a later one failed
        for reply in (
            {"success": True, "saved": True},
            {"success": False, "saved": False, "error": "not saved"},
            {"success": False, "error": "no answer"},
        ):
            with self.subTest(reply):
                self.edit.reset_mock()
                self.edit.return_value = json.dumps(reply)
                with patch("harness_tools.parse_ldrdoc", side_effect=saved_file):
                    _, report = self.run_hook(["Manufacturing Data"])
                self.assertEqual(report["success"], reply["success"])
                (doc,) = report["documents"]
                self.assertIn("dropped 2 of 2", " ".join(doc.get("warnings", [])))

    def test_a_failed_write_is_reported(self):
        self.edit.return_value = json.dumps({"success": False, "error": "no document"})
        _, report = self.run_hook(["Manufacturing Data"])
        self.assertFalse(report["success"])
        self.assertEqual(report["documents"][0]["error"], "no document")


class TestRunOutputJobs(unittest.TestCase):
    def test_hook_runs_first_and_its_report_is_returned(self):
        calls = []

        async def hook(ctx, outjob, containers):
            calls.append("hook")
            return "prepared", {"success": True}

        async def run(command, params):
            calls.append(command)
            return {"success": True, "result": json.dumps({"success": True})}

        with (
            patch.object(main, "PRE_OUTPUT_JOB_HOOKS", [hook]),
            patch.object(main.altium_bridge, "execute_command", side_effect=run),
        ):
            out = json.loads(asyncio.run(main.run_output_jobs(None, ["X"], "a.OutJob")))
        self.assertEqual(calls, ["hook", "run_output_jobs"])
        self.assertEqual(out, {"success": True, "prepared": {"success": True}})

    def test_a_failing_hook_does_not_stop_the_outputs(self):
        async def hook(ctx, outjob, containers):
            raise RuntimeError("boom")

        run = AsyncMock(return_value={"success": True, "result": {"success": True}})
        with (
            patch.object(main, "PRE_OUTPUT_JOB_HOOKS", [hook]),
            patch.object(main.altium_bridge, "execute_command", run),
        ):
            out = json.loads(asyncio.run(main.run_output_jobs(None, ["X"], "a.OutJob")))
        self.assertTrue(out["success"])
        self.assertEqual(out["hook"], {"success": False, "error": "boom"})


if __name__ == "__main__":
    unittest.main()
