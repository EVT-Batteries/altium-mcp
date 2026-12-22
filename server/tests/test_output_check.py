"""run_output_jobs checks what each container wrote, and refuses a locked target
before the command is sent (server/output_check.py)."""

import asyncio
import ctypes
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import main
import outjob_edit
import output_check


@contextmanager
def held_open(path):
    """Keep path open without sharing, as a program that locks its file does."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    handle = kernel32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    assert handle != wintypes.HANDLE(-1).value
    try:
        yield
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(handle))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.outjob = self.root / "J.OutJob"
        (self.root / "P.PrjHar").write_text(
            "[Design]\nOutputPath=Out\n\n[Document1]\nDocumentPath=J.OutJob\n", encoding="utf-8")
        for name, value in (("GRACE_S", 0.05), ("POLL_S", 0.01), ("SETTLE_S", 1.0)):
            p = patch.object(output_check, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.commands = []

    def job(self, *containers):
        job = outjob_edit.new("J.OutJob")
        for name, kind, folder, file_name in containers:
            job.add_container(name, kind, folder=folder, file_name=file_name)
        outjob_edit.write(self.outjob, job)
        return job

    def set_publish(self, container, key, value):
        job = outjob_edit.read(self.outjob)
        m = job.container(container)["index"]
        job.set("PublishSettings", f"{key}{m}", value)
        outjob_edit.write(self.outjob, job)

    def set_key(self, section, key, value, container="Reports"):
        """value None removes the key."""
        job = outjob_edit.read(self.outjob)
        full = f"{key}{job.container(container)['index']}"
        if value is None:
            job.delete_where(section, lambda k: k == full)
        else:
            job.set(section, full, value)
        outjob_edit.write(self.outjob, job)

    def connect(self, container, *outputs):
        """outputs: (OutputType, OutputCategory) enabled for the container."""
        job = outjob_edit.read(self.outjob)
        m = job.container(container)["index"]
        for n, (kind, category) in enumerate(outputs, 1):
            job.set("OutputGroup1", f"OutputType{n}", kind)
            job.set("OutputGroup1", f"OutputName{n}", kind)
            job.set("OutputGroup1", f"OutputCategory{n}", category)
            job.set("OutputGroup1", f"OutputEnabled{n}_OutputMedium{m}", "1")
        outjob_edit.write(self.outjob, job)

    def project(self, design):
        (self.root / "P.PrjHar").write_text(
            f"[Design]\n{design}\n\n[Document1]\nDocumentPath=J.OutJob\n", encoding="utf-8")

    def reports(self, names=("Reports",), **kwargs):
        return self.run_jobs(list(names), **kwargs)["container_results"][0]

    def assert_not_verified(self, result):
        self.assertTrue(result["success"], result)
        self.assertFalse(result["output_verified"])
        self.assertIn("note", result)

    def run_jobs(self, names, writes=(), results=None, outjob_path=None, during=None):
        """writes: files the fake Altium writes; results: its per-container dicts."""
        results = results or [{"container_name": n, "success": True, "output_verified": False}
                              for n in names]

        async def bridge(command, params):
            self.commands.append(command)
            if command == "get_output_job_containers":
                return {"success": True, "result": {"outjob_path": str(self.outjob)}}
            for f in writes:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("new content", encoding="utf-8")
            if during:
                during()
            done = sum(r["success"] for r in results)
            return {"success": True, "result": json.dumps({
                "outjob_path": str(self.outjob), "success": done > 0,
                "total_containers": len(names), "successful_containers": done,
                "container_results": results})}

        path = str(self.outjob) if outjob_path is None else outjob_path
        with patch.object(main.altium_bridge, "execute_command", side_effect=bridge), \
                patch.object(main, "PRE_OUTPUT_JOB_HOOKS", []):
            return json.loads(asyncio.run(main.run_output_jobs(None, names, path)))


class TestFolderContainers(Base):
    def test_nothing_written_is_not_a_success(self):
        self.job(("Reports", "generated_files", "Rep", ""))
        old = self.root / "Rep" / "old.xlsx"
        old.parent.mkdir()
        old.write_text("old", encoding="utf-8")
        out = self.run_jobs(["Reports"])
        result = out["container_results"][0]
        self.assertFalse(result["success"])
        self.assertIn("No file was written", result["error"])
        self.assertEqual(result["output_folder"], str(self.root / "Rep"))
        self.assertFalse(out["success"])
        self.assertEqual(out["successful_containers"], 0)

    def test_new_and_changed_files_are_reported(self):
        self.job(("Reports", "generated_files", "Rep", ""))
        old, new = self.root / "Rep" / "old.xlsx", self.root / "Rep" / "BOM" / "new.csv"
        old.parent.mkdir()
        old.write_text("old", encoding="utf-8")
        os.utime(old, (1_000_000_000, 1_000_000_000))
        out = self.run_jobs(["Reports"], writes=[old, new])
        result = out["container_results"][0]
        self.assertTrue(result["success"] and result["output_verified"])
        self.assertEqual(sorted(result["files_written"]), sorted([str(old), str(new)]))
        self.assertEqual(result["files_written_count"], 2)
        self.assertTrue(out["success"])

    def test_project_folder_ignores_documents_and_history(self):
        self.job(("Reports", "generated_files", "", ""))
        out = self.run_jobs(["Reports"], writes=[
            self.root / "History" / "a.csv", self.root / "a.SchDoc",
            self.root / "P.PrjHarStructure"])
        self.assertFalse(out["container_results"][0]["success"])

    def test_release_managed_uses_the_project_output_path(self):
        self.job(("Reports", "generated_files", "", ""))
        self.set_publish("Reports", "ReleaseManaged", "1")
        written = self.root / "Out" / "BOM" / "b.xlsx"
        result = self.run_jobs(["Reports"], writes=[written])["container_results"][0]
        self.assertEqual(result["output_folder"], str(self.root / "Out"))
        self.assertEqual(result["files_written"], [str(written)])

    def test_placeholder_folder_checks_the_parent(self):
        self.job(("Reports", "generated_files", "Rep\\=Item", ""))
        written = self.root / "Rep" / "A-1" / "b.xlsx"
        result = self.run_jobs(["Reports"], writes=[written])["container_results"][0]
        self.assertEqual(result["output_folder"], str(self.root))
        self.assertTrue(result["output_verified"])

    def test_an_expression_as_the_first_folder_is_not_verified(self):
        self.job(("Reports", "generated_files", "Rep", ""))
        self.set_publish("Reports", "OutputBasePath", "Rev=A\\")
        out = self.run_jobs(["Reports"], writes=[self.root / "Rev=A" / "bom.xlsx"])
        self.assertTrue(out["container_results"][0]["success"])
        self.assertFalse(out["container_results"][0]["output_verified"])

    def test_unknown_folder_claims_nothing(self):
        self.job(("Reports", "generated_files", "Rep", ""))
        (self.root / "P.PrjHar").unlink()
        result = self.run_jobs(["Reports"])["container_results"][0]
        self.assertTrue(result["success"])
        self.assertFalse(result["output_verified"])
        self.assertIn("cannot be determined", result["note"])

    def test_shared_folder_is_not_attributed(self):
        self.job(("A", "generated_files", "Rep", ""), ("B", "generated_files", "Rep", ""))
        out = self.run_jobs(["A", "B"], writes=[self.root / "Rep" / "x.csv"])
        for result in out["container_results"]:
            self.assertTrue(result["success"])
            self.assertFalse(result["output_verified"])
            self.assertIn("shared", result["note"])

    def test_known_pdf_of_another_container_does_not_count(self):
        self.job(("A", "generated_files", "Rep", ""), ("Docs", "pdf", "Rep", "d.PDF"))
        out = self.run_jobs(["A", "Docs"], writes=[self.root / "Rep" / "d.PDF"])
        self.assertFalse(out["container_results"][0]["success"])
        self.assertTrue(out["container_results"][1]["success"])
        self.assertEqual(out["successful_containers"], 1)

    def test_a_failure_from_altium_is_left_alone(self):
        self.job(("A", "generated_files", "Rep", ""))
        out = self.run_jobs(["A", "B"], results=[
            {"container_name": "A", "success": True},
            {"container_name": "B", "success": False, "error": "Container not found: B"}])
        self.assertEqual(out["container_results"][1]["error"], "Container not found: B")

    def test_empty_outjob_path_is_resolved_first(self):
        self.job(("Reports", "generated_files", "Rep", ""))
        out = self.run_jobs(["Reports"], outjob_path="")
        self.assertEqual(self.commands, ["get_output_job_containers", "run_output_jobs"])
        self.assertFalse(out["container_results"][0]["success"])


class TestAltiumFolderRules(Base):
    def setUp(self):
        super().setUp()
        self.job(("Reports", "generated_files", "Rep", ""))

    def test_the_status_report_is_not_an_output(self):
        result = self.reports(writes=[self.root / "Rep" / "status report.TXT"])
        self.assertFalse(result["success"])

    def test_timestamp_folder_is_not_verified(self):
        self.set_key("GeneratedFilesSettings", "TimestampFolder", "1")
        self.assert_not_verified(self.reports())

    def test_timestamp_folder_defaults_to_the_project(self):
        self.set_key("GeneratedFilesSettings", "TimestampFolder", None)
        self.project("TimestampOutput=1")
        self.assert_not_verified(self.reports())

    def test_no_release_managed_key_is_not_verified(self):
        self.set_key("PublishSettings", "ReleaseManaged", None)
        self.assert_not_verified(self.reports())

    def test_configuration_name_is_stripped_from_the_output_path(self):
        self.set_key("PublishSettings", "ReleaseManaged", "1")
        self.project("OutputPath=Out\\$(CONFNAME)")
        written = self.root / "Out" / "Rep" / "b.xlsx"
        result = self.reports(writes=[written])
        self.assertEqual(result["files_written"], [str(written)])

    def test_no_subfolder_per_output_means_no_custom_folder(self):
        self.set_key("GeneratedFilesSettings", "SeparateFolderForEachOutput", "0")
        result = self.reports(writes=[self.root / "b.xlsx"])
        self.assertEqual(result["output_folder"], str(self.root))

    def test_a_copy_keeping_time_and_size_is_seen(self):
        target = self.root / "Rep" / "a.csv"
        target.parent.mkdir()
        target.write_text("new content", encoding="utf-8")
        os.utime(target, (1_000_000_000, 1_000_000_000))

        def copy():
            target.write_text("new content", encoding="utf-8")
            os.utime(target, (1_000_000_000, 1_000_000_000))

        time.sleep(0.05)
        result = self.reports(during=copy)
        self.assertTrue(result["success"])
        self.assertEqual(result["files_written"], [str(target)])

    def test_without_a_change_time_an_old_file_proves_nothing(self):
        old = self.root / "Rep" / "a.csv"
        old.parent.mkdir()
        old.write_text("x", encoding="utf-8")
        with patch.object(output_check, "change_time", return_value=None):
            self.assert_not_verified(self.reports())

    def test_archive_and_copy_only_containers_are_not_verified(self):
        for output in (("CopyFiles", "PostProcess"), ("Project Archive", "Export")):
            self.connect("Reports", output)
            self.assert_not_verified(self.reports())

    def test_an_archive_among_reports_can_still_fail(self):
        self.connect("Reports", ("CopyFiles", "PostProcess"), ("BOM_PartType", "Report"))
        self.assertFalse(self.reports()["success"])


class TestUnresolvedOutJob(Base):
    def test_a_failed_lookup_sends_nothing(self):
        async def bridge(command, params):
            self.commands.append(command)
            return {"success": False, "error": "no open OutJob"}

        with patch.object(main.altium_bridge, "execute_command", side_effect=bridge), \
                patch.object(main, "PRE_OUTPUT_JOB_HOOKS", []):
            out = json.loads(asyncio.run(main.run_output_jobs(None, ["X"])))
        self.assertEqual(self.commands, ["get_output_job_containers"])
        self.assertFalse(out["success"])
        self.assertIn("no open OutJob", out["error"])


class TestUnnamedPdf(Base):
    def test_new_pdf_is_listed(self):
        self.job(("Docs", "pdf", "Rep", ""))
        written = self.root / "Rep" / "sheet.PDF"
        result = self.run_jobs(["Docs"], writes=[written])["container_results"][0]
        self.assertEqual(result["files_written"], [str(written)])
        self.assertTrue(result["output_verified"])


class TestLockedTargets(Base):
    def assert_refused(self, out, target):
        self.assertFalse(out["success"])
        self.assertEqual(out["locked_files"], [str(target)])
        self.assertIn(str(target), out["error"])
        self.assertEqual(self.commands, [])

    def pdf_target(self):
        self.job(("Docs", "pdf", "Rep", "d.PDF"))
        target = self.root / "Rep" / "d.PDF"
        target.parent.mkdir()
        target.write_text("old", encoding="utf-8")
        return target

    def test_read_only_pdf(self):
        target = self.pdf_target()
        target.chmod(stat.S_IREAD)
        self.addCleanup(target.chmod, stat.S_IWRITE | stat.S_IREAD)
        self.assert_refused(self.run_jobs(["Docs"]), target)

    def test_locked_report_in_the_container_folder(self):
        self.job(("Reports", "generated_files", "Rep", ""))
        target = self.root / "Rep" / "bom.xlsx"
        target.parent.mkdir()
        target.write_text("old", encoding="utf-8")
        with held_open(target):
            self.assert_refused(self.run_jobs(["Reports"]), target)

    def test_checking_does_not_change_the_file(self):
        target = self.pdf_target()
        os.utime(target, (1_000_000_000, 1_000_000_000))
        self.assertEqual(output_check.locked_files([target]), [])
        self.assertEqual(target.stat().st_mtime, 1_000_000_000)
        self.assertEqual(target.read_text(encoding="utf-8"), "old")

    def test_locked_file_in_the_project_folder_is_not_guessed(self):
        self.job(("Reports", "generated_files", "", ""))
        other = self.root / "notes.xlsx"
        other.write_text("x", encoding="utf-8")
        with held_open(other):
            self.run_jobs(["Reports"])
        self.assertEqual(self.commands, ["run_output_jobs"])

    def locked_report(self, folder="Rep", relative="bom.xlsx"):
        target = self.root / folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("old", encoding="utf-8")
        return target

    def assert_runs(self, path, names=("Reports",)):
        with held_open(path):
            self.run_jobs(list(names))
        self.assertEqual(self.commands, ["run_output_jobs"])

    def test_managed_project_output_tree_is_not_guessed(self):
        self.job(("Reports", "generated_files", "", ""))
        self.set_publish("Reports", "ReleaseManaged", "1")
        self.assert_runs(self.locked_report("Out"))

    def test_folder_shared_with_another_container_is_not_guessed(self):
        self.job(("Reports", "generated_files", "Rep", ""), ("B", "generated_files", "Rep", ""))
        self.assert_runs(self.locked_report())

    def test_file_in_a_subfolder_is_not_guessed(self):
        self.job(("Reports", "generated_files", "Rep", ""))
        self.assert_runs(self.locked_report(relative="archive/old.xlsx"))

    def test_read_only_archived_report_does_not_refuse(self):
        self.job(("Reports", "generated_files", "Rep", ""))
        target = self.locked_report()
        target.chmod(stat.S_IREAD)
        self.addCleanup(target.chmod, stat.S_IWRITE | stat.S_IREAD)
        self.run_jobs(["Reports"])
        self.assertEqual(self.commands, ["run_output_jobs"])

    def test_pdf_in_a_media_folder_has_no_known_target(self):
        target = self.pdf_target()
        self.set_publish("Docs", "OutputPathMedia", "[Media Name]")
        self.assert_runs(target, ("Docs",))

    def test_container_not_asked_for_is_not_checked(self):
        target = self.pdf_target()
        job = outjob_edit.read(self.outjob)
        job.add_container("Reports", "generated_files", folder="Other")
        outjob_edit.write(self.outjob, job)
        with held_open(target):
            self.run_jobs(["Reports"])
        self.assertEqual(self.commands, ["run_output_jobs"])


if __name__ == "__main__":
    unittest.main()
