"""Unit tests for the import_harness_changes tool (Altium's "Import Changes
From ..." on layout and Draftsman drawings). Synthetic parser / review output,
a mocked bridge (open step, close) and mocked standalone scripts (import,
save); nothing reaches Altium.

Run from server/:  python -m unittest tests.test_harness_import -v
"""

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
from harness_fixture import write_wirdoc
from layout_fixture import harness


def _layout(part="", unassigned=(), unrouted=()):
    return {
        "wires": [
            {
                "designator": "W1",
                "part_number": part,
                "description": part or "*",
                "end1": "J1.1",
                "end2": "SP1",
            },
            {
                "designator": "W2",
                "part_number": "5876 BR005",
                "description": "Brown",
                "end1": "J1.2",
                "end2": "SP1",
            },
        ],
        "connectors": [{"designator": "J1", "unassigned_pins": list(unassigned)}],
        "unrouted_wires": list(unrouted),
    }


def _review(lines=901, width=176.26):
    return {
        "pages": [
            {
                "items": [
                    {"id": "2493", "x_mm": 365.0, "y_mm": 245.4, "width_mm": width},
                    {"id": "3583", "x_mm": 140.0, "y_mm": 300.0, "width_mm": 0.0},
                ]
            }
        ],
        "projections": [{"designator": "J1", "view_side": "Front", "lines": lines}],
        "issues": [],
    }


def _opened(was_open=True, **extra):
    """Bridge reply of the check before the import."""
    result = {
        "success": True,
        "was_open": was_open,
        "process": "Sch:Import",
    }
    return {"success": True, "result": {**result, **extra}}


CLOSED = {"success": True, "result": {"success": True, "open": False}}


def _script(text):
    """run_altium_script reply whose ResultText is text."""
    return json.dumps({"success": True, "result": text, "steps": []})


RELOADED = {"success": True, "result": {"success": True, "project_reloaded": True}}
IMPORTED = _script("imported")
SAVED = _script("saved 1")


class TestImportHarnessChanges(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.layout = tmp / "Test.LdrDoc"
        self.drawing = tmp / "Test.HarDwf"
        for doc in (self.layout, self.drawing, tmp / "Test.WirDoc", tmp / "Test.BomDoc"):
            doc.write_bytes(b"")
        self.project = tmp / "Test.PrjHar"
        self.project.write_text(
            "[Document1]\nDocumentPath=Test.WirDoc\n\n"
            "[Document2]\nDocumentPath=Test.HarDwf\n\n"
            "[Document3]\nDocumentPath=Test.LdrDoc\n\n"
            "[Document4]\nDocumentPath=Test.BomDoc\n",
            encoding="utf-8",
        )
        self.spec_file = tmp / "harness_layout_spec.txt"
        self.patches = [
            patch("main.BRIDGE_LOCK_FILE", tmp / "bridge.lock"),
            patch("harness_tools.HARNESS_IMPORT_WAITS", (0, 0)),
            patch("harness_tools.HARNESS_LAYOUT_SPEC_FILE", self.spec_file),
            # the check against Altium's bundle content has tests of its own
            patch("harness_tools._altium_bundle_check",
                  AsyncMock(return_value={"checked": False})),
        ]
        bridge = patch(
            "main.altium_bridge._execute_command_locked", new_callable=AsyncMock
        )
        # Open scripts get open_reply, the in-memory connector listing the next
        # of connector_replies (default: none listed); import, save and discard
        # scripts go to mock_script
        self.mock_script = AsyncMock()
        self.open_scripts = []
        self.open_reply = _script("opened")
        self.connector_replies = []

        async def fake_script(ctx, script, timeout_seconds=120):
            if "ResultText := 'opened'" in script:
                self.open_scripts.append(script)
                return self.open_reply
            if "'LAYOUT_CONNECTORS'" in script:
                if self.connector_replies:
                    return self.connector_replies.pop(0)
                return _script("LAYOUT_CONNECTORS")
            return await self.mock_script(ctx, script, timeout_seconds)

        script = patch("harness_tools.run_altium_script", fake_script)
        gaps = patch("harness_tools._layout_sync_gaps", return_value=[])
        self.patches += [bridge, script, gaps]
        for p in self.patches[:4]:
            p.start()
        self.mock_bridge = bridge.start()
        script.start()
        self.mock_gaps = gaps.start()
        self.gaps = gaps

    async def asyncTearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def commands(self):
        """(command, action) of every bridge run."""
        return [
            (c.args[0], c.args[1].get("action"))
            for c in self.mock_bridge.await_args_list
        ]

    def reload_record(self):
        """The record that asked for the last project reload."""
        return self.spec_file.read_text(encoding="utf-8-sig").splitlines()[1]

    def scripts(self):
        """'import' / 'discard' / 'save' for every standalone script run."""
        return [
            "import"
            if "RunProcess" in c.args[1]
            else "discard"
            if "SetModified(False)" in c.args[1]
            else "save"
            for c in self.mock_script.await_args_list
        ]

    def test_project_targets_layouts_before_drawings(self):
        targets = harness_tools._harness_import_targets(self.project)
        self.assertEqual([t.name for t in targets], ["Test.LdrDoc", "Test.HarDwf"])
        self.assertEqual(harness_tools._harness_import_targets(self.drawing), [self.drawing])
        mbd = self.project.parent / "System.PrjMbd"
        mbd.write_text(
            "[Document1]\nDocumentPath=System.MbsDoc\n\n"
            "[Document2]\nDocumentPath=Test.PrjHar\n\n"
            "[Document3]\nDocumentPath=Board.PrjPcb\n",
            encoding="utf-8",
        )
        self.assertEqual(
            [t.name for t in harness_tools._harness_import_targets(mbd)],
            ["Test.LdrDoc", "Test.HarDwf"],
        )

    async def test_rejects_other_documents(self):
        data = json.loads(
            await harness_tools.import_harness_changes(
                None, str(self.project.with_suffix(".WirDoc"))
            )
        )
        self.assertFalse(data["success"])
        self.mock_bridge.assert_not_awaited()

    def _project_without_bom(self):
        self.project.write_text(
            "[Document1]\nDocumentPath=Test.WirDoc\n\n"
            "[Document2]\nDocumentPath=Test.HarDwf\n\n"
            "[Document3]\nDocumentPath=Test.LdrDoc\n",
            encoding="utf-8",
        )

    async def test_drawing_without_bom_stops_when_adding_one_fails(self):
        self._project_without_bom()
        self.assertEqual(harness_tools._drawing_without_bom(self.drawing), self.project)
        self.assertIsNone(harness_tools._drawing_without_bom(self.layout))
        self.mock_bridge.return_value = {
            "success": True,
            "result": "ERROR: The project has unsaved changes in Altium; save it first",
        }
        data = json.loads(
            await harness_tools.import_harness_changes(None, str(self.drawing))
        )
        self.assertFalse(data["success"])
        error = data["documents"][0]["error"]
        self.assertIn("no BOM document", error)
        self.assertIn("unsaved changes", error)
        # only the BOM command went to Altium: no import was started
        self.assertEqual(
            [c.args[0] for c in self.mock_bridge.await_args_list], ["new_bom_document"]
        )
        params = self.mock_bridge.await_args.args[1]
        self.assertEqual(Path(params["bom_path"]), self.project.with_suffix(".BomDoc"))
        self.assertEqual(params["name"], "Test")
        self.mock_script.assert_not_awaited()

    async def test_add_bom_document_checks_the_saved_project(self):
        self._project_without_bom()
        ok = {"success": True, "result": {"success": True, "created": True}}

        async def add(command, params, timeout=None):
            with self.project.open("a", encoding="utf-8") as f:
                f.write("\n[Document4]\nDocumentPath=Test.BomDoc\n")
            return ok

        self.mock_bridge.side_effect = add
        out = await harness_tools._add_bom_document(self.project)
        self.assertTrue(out["success"])
        self.assertTrue(out["created"])
        self.assertEqual(Path(out["bom_document"]), self.project.with_suffix(".BomDoc"))
        self.assertIsNone(harness_tools._drawing_without_bom(self.drawing))
        # Altium says yes but the project file does not list it
        self._project_without_bom()
        self.mock_bridge.side_effect = None
        self.mock_bridge.return_value = ok
        out = await harness_tools._add_bom_document(self.project)
        self.assertFalse(out["success"])
        self.assertIn("lists no .BomDoc", out["error"])

    async def test_drawing_with_bom_passes_the_check(self):
        self.assertIsNone(harness_tools._drawing_without_bom(self.drawing))

    async def test_scripts_quote_the_path_and_name_the_process(self):
        self.mock_script.side_effect = [IMPORTED]
        out = await harness_tools._harness_import_script(
            harness_tools._IMPORT_SCRIPT,
            Path("C:/it's/A.LdrDoc"),
            "Sch:ImportChangesFromWiringDiagram",
        )
        self.assertEqual(out, {"success": True, "text": "imported"})
        script = self.mock_script.await_args.args[1]
        self.assertIn(
            f"S1 := '{Path('C:/it' + chr(39) * 2 + 's/A.LdrDoc')!s}';", script
        )
        self.assertIn("RunProcess('Sch:ImportChangesFromWiringDiagram');", script)
        self.assertIn("DoFileSave", harness_tools._SAVE_SCRIPT)

    async def test_layout_import_reports_parts_and_closes(self):
        self.mock_bridge.side_effect = [_opened(was_open=False), CLOSED]
        self.mock_script.side_effect = [IMPORTED, SAVED]
        # before, the sync check after the save, the report
        imported = _layout("5876 BR005")
        with patch("harness_tools.parse_ldrdoc", side_effect=[_layout(), imported, imported]):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        self.assertTrue(data["success"], data)
        doc = data["documents"][0]
        self.assertEqual(
            doc["wires_updated"],
            [
                {
                    "designator": "W1",
                    "part_before": "",
                    "part_after": "5876 BR005",
                    "description": "5876 BR005",
                }
            ],
        )
        self.assertEqual(doc["wires_without_part"], [])
        self.assertTrue(doc["saved"])
        self.assertTrue(doc["changed"])
        self.assertFalse(doc["was_open"])
        self.assertTrue(doc["closed"])
        self.assertNotIn("pin_repair", doc)
        self.assertEqual(
            self.commands(),
            [("import_harness_changes", None), ("multiboard_document", "close")],
        )
        self.assertEqual(self.scripts(), ["import", "save"])
        self.assertEqual(
            self.mock_bridge.await_args_list[0].args[1]["document_path"],
            str(self.layout.resolve()),
        )
        self.assertIn(str(self.layout.resolve()), self.mock_script.await_args.args[1])

    async def import_over_files(self, *saves, reload=RELOADED, discarded="discarded", opened=None, **kwargs):
        """Import with real files: the wiring diagram has another cable part, no J2 and no W1;
        Altium's saves write the layout drawings saves, one each (a string: its answer instead).
        reload: its answer to the project reload (an exception: raised). self.repair is
        edit_harness_layout, self.bundles Altium's bundle check."""
        wiring = harness()
        wiring.find("C1")["DesignItemId"] = "CABLE-B"
        wiring.remove("J2", "W1")
        write_wirdoc(self.layout.parent / "Test.WirDoc", wiring.records)
        write_wirdoc(self.layout, harness(layout=True).records)
        self.mock_bridge.side_effect = [_opened(**(opened or {})), reload, CLOSED]
        left = list(saves)

        async def script(ctx, text, timeout_seconds):
            if "RunProcess" in text:
                return IMPORTED
            if "SetModified(False)" in text:
                return _script(discarded)
            if isinstance(left[0], str):
                return left.pop(0)
            was = self.layout.read_bytes()
            write_wirdoc(self.layout, left.pop(0).records)
            return SAVED if self.layout.read_bytes() != was else _script("saved 0")

        self.mock_script.side_effect = script
        self.repair = AsyncMock(return_value=json.dumps({"success": True, "saved": True}))
        self.bundles = AsyncMock(return_value={"checked": True})
        with (patch("harness_tools.edit_harness_layout", self.repair),
              patch("harness_tools._altium_bundle_check", self.bundles)):
            data = json.loads(
                await harness_tools.import_harness_changes(None, str(self.layout), **kwargs))
        self.assertEqual(data["success"], data["documents"][0]["success"])
        return data["documents"][0]

    async def test_no_drawing_is_imported_when_one_would_lose_closed_beta_objects(self):
        second = self.layout.with_name("Second.LdrDoc")
        write_wirdoc(self.layout, harness(layout=True).records)
        write_wirdoc(second, [*harness(layout=True).records, {"RECORD": 150, "UniqueID": "DYN"}])
        with self.project.open("a", encoding="utf-8") as f:
            f.write("\n[Document5]\nDocumentPath=Second.LdrDoc\n")
        data = json.loads(await harness_tools.import_harness_changes(None, str(self.project)))
        self.assertFalse(data["success"])
        self.assertIn("1 dynamic_symbol", data["error"])
        self.assertIn("allow_closed_beta_loss", data["error"])
        self.assertEqual([Path(d["document"]).name for d in data["documents"]], ["Second.LdrDoc"])
        self.mock_bridge.assert_not_awaited()
        self.assertEqual((self.open_scripts, self.scripts()), ([], []))

        self.mock_bridge.return_value = {"success": False, "error": "asked Altium"}
        data = json.loads(await harness_tools.import_harness_changes(
            None, str(self.project), allow_closed_beta_loss=True))
        self.assertEqual([d["error"] for d in data["documents"][:2]], ["asked Altium"] * 2)

    async def test_dropped_3d_models_are_a_warning_when_the_import_ends_in_an_error(self):
        """Saved, but the layout still differs from the wiring diagrams."""
        before = {**_layout(), "embedded_3d_models": {"count": 2, "of": []}}
        self.mock_bridge.side_effect = [_opened(), RELOADED]
        self.mock_script.side_effect = [IMPORTED, SAVED] * 2
        self.mock_gaps.return_value = ["W1"]

        def saved_file(_path):
            return _layout() if "save" in self.scripts() else before

        with patch("harness_tools.parse_ldrdoc", side_effect=saved_file):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        (doc,) = data["documents"]
        self.assertFalse(doc["success"])
        self.assertIn("still differs", doc["error"])
        self.assertIn("dropped 2 of 2", " ".join(doc.get("warnings", [])))

    async def test_import_names_every_change_and_ends_up_to_date(self):
        saved = harness(layout=True)
        saved.find("C1")["DesignItemId"] = "CABLE-B"
        saved.remove("J2", "W1")
        doc = await self.import_over_files(saved)
        self.assertEqual(
            doc["changes"]["counts"], {"connectors": {"removed": 1}, "wires": {"removed": 1}, "cables": {"updated": 1}},
        )
        self.assertEqual(
            doc["out_of_date"], {"up_to_date": True, "project": "Test.PrjHar"}
        )
        self.assertTrue(doc["success"], doc)
        # in sync at once: no reload, no second import
        self.assertEqual(doc["attempts"], 1)
        self.assertNotIn("project_reloaded", doc)
        self.assertEqual(self.commands(), [("import_harness_changes", None)])

    @staticmethod
    def imported(cable="CABLE-B"):
        """The layout after an import, with the cable part it took."""
        saved = harness(layout=True)
        saved.find("C1")["DesignItemId"] = cable
        saved.remove("J2", "W1")
        return saved

    async def test_an_import_that_brings_nothing_is_repeated_after_a_reload(self):
        """Altium imported from a stale model: the save changed nothing."""
        doc = await self.import_over_files(harness(layout=True), self.imported())
        self.assertTrue(doc["success"], doc)
        self.assertEqual((doc["attempts"], doc["project_reloaded"], doc["changed"]), (2, True, True))
        self.assertTrue(doc["out_of_date"]["up_to_date"])
        self.assertEqual(doc["changes"]["counts"]["cables"], {"updated": 1})
        self.assertEqual(
            self.commands(), [("import_harness_changes", None), ("edit_harness_layout", None)])
        self.assertEqual(self.scripts(), ["import", "save"] * 2)

    async def test_what_a_second_import_left_out_fails_and_is_named(self):
        doc = await self.import_over_files(self.imported("CABLE"), self.imported("CABLE"))
        self.assertFalse(doc["success"])
        self.assertTrue(doc["saved"])
        self.assertIn("cable C1 part: CABLE -> CABLE-B", doc["error"])
        self.assertIn("reloaded from disk", doc["error"])
        self.assertEqual(doc["out_of_date"]["counts"], {"cables": {"updated": 1}})
        # what the import did bring is still told
        self.assertEqual(doc["changes"]["counts"], {"connectors": {"removed": 1}, "wires": {"removed": 1}})

    async def test_a_reload_that_is_not_safe_fails_with_the_reason(self):
        refused = {"success": True, "result": {
            "success": False, "error": "project not reloaded: Other.WirDoc", "unsaved": "Other.WirDoc"}}
        doc = await self.import_over_files(self.imported("CABLE"), reload=refused)
        self.assertFalse(doc["success"])
        self.assertTrue(doc["saved"])
        self.assertIn("(cable C1 part: CABLE -> CABLE-B)", doc["error"])
        self.assertIn(": project not reloaded: unsaved changes in Other.WirDoc. ", doc["error"])
        self.assertIn("Save them in Altium", doc["error"])
        self.assertNotIn("reload_failed", doc)
        self.assertNotIn("project_reloaded", doc)
        self.assertEqual(self.scripts(), ["import", "save"])
        self.assertEqual(doc["changes"]["counts"]["wires"], {"removed": 1})
        # Altium only refused: the pins are repaired and the bundles checked
        self.repair.assert_awaited_once()
        self.bundles.assert_awaited_once()

    async def test_a_reload_that_fails_otherwise_ends_every_call_to_altium(self):
        """Altium may hang or be stuck: the saved file is reported, nothing more is asked."""
        def failed(**fields):
            return {"success": True, "result": {"success": False, **fields}}

        for name, reply, says in (
            ("timeout", TimeoutError("another command is running"), "another command is running"),
            ("not open", failed(error="drawing not open after the project reload"), "not open after"),
            ("no project", failed(error="project not reloaded: "), "not reloaded"),
            ("wedged", {"success": False, "error": "not executed", "executor_wedged": True}, "not executed"),
        ):
            with self.subTest(name):
                self.mock_bridge.reset_mock()
                self.mock_script.reset_mock()
                doc = await self.import_over_files(
                    self.imported("CABLE"), reload=reply, opened={"was_open": False})
                self.assertFalse(doc["success"])
                self.assertTrue(doc["saved"])
                self.assertIn(says, doc["error"])
                self.assertNotIn("Save them", doc["error"])
                self.assertEqual(bool(doc.get("executor_wedged")), name == "wedged")
                self.repair.assert_not_awaited()
                self.bundles.assert_not_awaited()
                self.assertEqual(self.scripts(), ["import", "save"])
                self.assertNotIn(("multiboard_document", "close"), self.commands())
                self.assertFalse(doc["closed"])
                # what the first import saved is told from the files
                self.assertEqual(doc["changes"]["counts"]["wires"], {"removed": 1})
                self.assertIn("newly_unrouted_wires", doc)
                self.assertEqual(doc["unassigned_pins"], {"J1": ["1", "2"]})
                self.assertIn("not repaired", doc["pin_repair"]["error"])
                self.assertFalse(doc["bundle_check"]["checked"])

    async def test_no_other_drawing_is_imported_once_altium_stopped_answering(self):
        self.mock_bridge.side_effect = [_opened()]
        self.mock_script.side_effect = [json.dumps(
            {"success": False, "error": "stuck", "executor_wedged": True})]
        with patch("harness_tools.parse_ldrdoc", return_value=_layout()):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.project)))
        self.assertEqual([d["success"] for d in data["documents"]], [False, False])
        self.assertIn("Test.LdrDoc", data["documents"][1]["error"])
        self.assertEqual(self.commands(), [("import_harness_changes", None)])

    async def test_unsaved_changes_of_a_project_file_stop_every_reload(self):
        """Altium asks about them at the close, whatever the script passes, and hangs."""
        refused = {"success": True, "result": {
            "success": False, "error": "project not reloaded: Test.PrjHar", "unsaved": "Test.PrjHar"}}
        doc = await self.import_over_files(self.imported("CABLE"), reload=refused)
        self.assertFalse(doc["success"])
        self.assertIn("unsaved changes in Test.PrjHar", doc["error"])
        self.assertIn("Save them in Altium (or discard them), then import again", doc["error"])
        self.assertEqual(self.reload_record(), "RELOADPROJECT")
        self.repair.assert_awaited_once()
        self.bundles.assert_awaited_once()
        # asked for by the caller: refused the same way, before any import
        self.mock_script.reset_mock()
        doc = await self.import_over_files(reload=refused, reload_project=True)
        self.assertFalse(doc["success"])
        self.assertEqual(
            doc["error"],
            "project not reloaded: unsaved changes in Test.PrjHar. "
            "Save them in Altium (or discard them), then import again",
        )
        self.assertNotIn("project_reloaded", doc)
        self.assertEqual(self.scripts(), [])
        self.assertEqual(self.reload_record(), "RELOADPROJECT")

    def test_the_bridge_gives_what_the_reload_rules_read(self):
        pas = (Path(harness_tools.__file__).parent / "AltiumScript" / "harness_layout.pas").read_text(
            encoding="utf-8", errors="replace")
        self.assertEqual(pas.count('"unsaved": "'), 1)
        self.assertNotIn("KEEPPROJECT", pas)
        # the reload, and the edit that adds new physical views before it
        self.assertEqual(pas.count("Unsaved := P7UnsavedInReload(PrjPath);"), 2)
        reload = pas[pas.index("if ReloadProject then"):]
        self.assertLess(reload.index("P7UnsavedInReload("), reload.index("WorkspaceManager:CloseObject"))

    async def test_the_project_is_reloaded_once_at_most(self):
        doc = await self.import_over_files(
            self.imported("CABLE"), self.imported("CABLE"), reload_project=True)
        self.assertFalse(doc["success"])
        self.assertEqual(doc["attempts"], 2)
        self.assertEqual(self.commands().count(("edit_harness_layout", None)), 1)

    async def test_no_second_reload_when_the_second_import_replaces_connectors(self):
        self.mock_gaps.return_value = ["W1"]
        kept, replaced = "LAYOUT_CONNECTORS\nL1=J1\nL2=J2", "LAYOUT_CONNECTORS\nL1=J1\nL9=J2"
        data = await self._import_with_replacement(
            [kept, replaced],
            [IMPORTED, SAVED, IMPORTED, _script("discarded")],
            [_opened(project=str(self.project)), RELOADED],
            reload_project=True,
        )
        (doc,) = data["documents"]
        self.assertFalse(doc["success"])
        self.assertEqual((doc["attempts"], doc["connectors_replaced"], doc["saved"]), (2, ["J2"], True))
        self.assertIn("did so after the project was reloaded", doc["error"])
        self.assertEqual(len(self.open_scripts), 3)  # start, reload, and shown again after the discard
        self.assertEqual(self.commands().count(("edit_harness_layout", None)), 1)
        self.assertEqual(self.scripts().count("import"), 2)

    async def test_a_replacement_that_cannot_be_discarded_ends_every_call(self):
        """The import stays in Altium, marked unmodified: no drawing may be built from it."""
        wedged = json.dumps({"success": False, "error": "stuck", "executor_wedged": True})
        for name, answer in (("wedged", wedged), ("still open", _script("error: still open"))):
            for attempt in (1, 2):
                with self.subTest(name, attempt=attempt):
                    self.mock_bridge.reset_mock()
                    self.mock_script.reset_mock()
                    self.mock_gaps.return_value = ["W1"]
                    kept, replaced = "LAYOUT_CONNECTORS\nL1=J1\nL2=J2", "LAYOUT_CONNECTORS\nL1=J1\nL9=J2"
                    first = [IMPORTED, SAVED] if attempt == 2 else []
                    data = await self._import_with_replacement(
                        [kept, replaced] if attempt == 2 else [replaced],
                        [*first, IMPORTED, answer],
                        [_opened(was_open=False, project=str(self.project)), RELOADED],
                        document=self.project,
                    )
                    layout, drawing = data["documents"]
                    self.assertFalse(layout["success"] or drawing["success"])
                    self.assertEqual(bool(layout.get("executor_wedged")), name == "wedged")
                    self.assertIn("without saving", layout["error"])
                    self.assertIn("Test.LdrDoc", drawing["error"])
                    self.assertFalse(layout["closed"])
                    self.assertEqual(self.scripts()[-2:], ["import", "discard"])
                    self.assertNotIn(("multiboard_document", "close"), self.commands())

    async def test_a_first_import_that_cannot_be_finished_is_discarded(self):
        failed = _script("error: the document was not saved")
        run_error = json.dumps({"success": False, "error": "run-time error", "executor_wedged": False,
                                "steps": ["sandbox start", "Sch:Import"]})
        wedged = json.dumps({"success": False, "error": "stuck", "executor_wedged": True})
        for name, listed, scripts, ran, says in (
            ("not listed", "error: no layout", [IMPORTED, _script("discarded")],
             ["import", "discard"], "was discarded"),
            ("not saved", "LAYOUT_CONNECTORS", [IMPORTED, failed, _script("discarded")],
             ["import", "save", "discard"], "was discarded"),
            ("import script failed", "", [run_error, _script("discarded")], ["import", "discard"], "was discarded"),
            ("not discarded", "LAYOUT_CONNECTORS", [IMPORTED, failed, _script("error: still open")],
             ["import", "save", "discard"], "may still be unsaved in Altium"),
            ("save wedged", "LAYOUT_CONNECTORS", [IMPORTED, wedged], ["import", "save"],
             "may still be unsaved in Altium"),
        ):
            with self.subTest(name):
                self.mock_script.reset_mock()
                self.connector_replies = [_script(listed)] if listed else []
                self.mock_bridge.side_effect = [_opened()]
                self.mock_script.side_effect = scripts
                with patch("harness_tools.parse_ldrdoc", return_value=_layout()):
                    data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
                (doc,) = data["documents"]
                self.assertFalse(doc["success"])
                self.assertIn(says, doc["error"])
                self.assertEqual(self.scripts(), ran)
                self.assertNotIn("import_held", doc)

    async def test_only_an_import_that_ran_is_discarded(self):
        """A discard drops what the user edited since the check: never without an import."""
        may, no = "may still be unsaved in Altium", None
        for name, reply, says in (
            ("refused", {"error": "refused before execution", "problems": ["x"], "executor_wedged": False}, no),
            ("dialog open", {"error": "not run: a dialog is open", "executor_wedged": False}, no),
            ("not compiled", {"error": "compile error", "steps": [], "executor_wedged": False}, no),
            ("failed before it", {"error": "script error", "steps": ["sandbox start", "EXCEPTION: x"],
                                  "executor_wedged": False}, no),
            ("exited before it", {"error": "exited", "steps": ["sandbox start"], "executor_wedged": False,
                                  "altium_exited": True}, no),
            ("failed in it", {"error": "script error", "steps": ["sandbox start", "Sch:Import", "EXCEPTION: x"],
                              "executor_wedged": False}, "was discarded"),
            # the launch may still be queued in Altium, or the script be running
            ("no steps", {"error": "no result after 180 s", "steps": []}, may),
            ("still running", {"error": "no result", "steps": ["sandbox start"], "executor_wedged": True}, may),
        ):
            with self.subTest(name):
                self.mock_script.reset_mock()
                self.mock_bridge.reset_mock()
                self.mock_bridge.side_effect = [_opened(was_open=False), CLOSED]
                self.mock_script.side_effect = [json.dumps({"success": False, **reply}), _script("discarded")]
                with patch("harness_tools.parse_ldrdoc", return_value=_layout()):
                    data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
                (doc,) = data["documents"]
                self.assertFalse(doc["success"])
                if says is None:
                    self.assertEqual(doc["error"], reply["error"])
                else:
                    self.assertIn(says, doc["error"])
                self.assertEqual(self.scripts(), ["import", "discard"] if says == "was discarded" else ["import"])
                self.assertEqual(doc["closed"], says != may and name != "exited before it")
                self.assertFalse({"import_held", "no_answer"} & set(doc))

    async def test_a_second_import_that_fails_reports_what_the_first_saved(self):
        self.connector_replies = [_script("LAYOUT_CONNECTORS\nLJ1=J1"), _script("error: no layout")]
        doc = await self.import_over_files(self.imported("CABLE"))
        self.assertFalse(doc["success"])
        self.assertTrue(doc["saved"] and doc["changed"] and doc["project_reloaded"])
        self.assertIn("no layout", doc["error"])
        self.assertNotIn("Save them", doc["error"])
        self.assertEqual(doc["changes"]["counts"], {"connectors": {"removed": 1}, "wires": {"removed": 1}})
        # the second import is dropped before the repair saves the drawing
        self.assertEqual(self.scripts(), ["import", "save", "import", "discard"])
        self.repair.assert_awaited_once()
        self.bundles.assert_awaited_once()

    async def test_a_second_import_altium_still_holds_is_not_saved_by_the_repair(self):
        stuck = json.dumps({"success": False, "error": "stuck", "executor_wedged": True})
        exited = json.dumps({"success": False, "error": "gone", "executor_wedged": False, "altium_exited": True})
        for name, second, discarded, scripts in (
            ("not discarded", _script("error: the document was not saved"), "error: still open",
             ["import", "save", "import", "save", "discard"]),
            ("wedged", stuck, "discarded", ["import", "save", "import", "save"]),
            ("exited", exited, "discarded", ["import", "save", "import", "save"]),
        ):
            with self.subTest(name):
                self.mock_script.reset_mock()
                doc = await self.import_over_files(
                    self.imported("CABLE"), second, discarded=discarded)
                self.assertFalse(doc["success"])
                self.assertEqual(self.scripts(), scripts)
                self.repair.assert_not_awaited()
                self.bundles.assert_not_awaited()
                self.assertEqual(doc["changes"]["counts"]["wires"], {"removed": 1})
                self.assertEqual(bool(doc.get("executor_wedged")), name == "wedged")

    async def test_nothing_to_import_for_altium_is_told_but_is_no_success(self):
        """The same signature as an import that Altium missed: the caller has to look."""
        doc = await self.import_over_files(self.imported("CABLE"), _script("saved 0"))
        self.assertFalse(doc["success"])
        self.assertTrue(doc["nothing_to_import"])
        self.assertIn("found nothing", doc["error"])
        other = self.imported("CABLE")
        other.find("C1")["Comment"] = "SECOND"
        doc = await self.import_over_files(self.imported("CABLE"), other)
        self.assertFalse(doc["success"])
        self.assertNotIn("nothing_to_import", doc)

    async def test_what_no_import_settles_is_no_reason_to_fail(self):
        saved = self.imported()
        saved.group("splice", "SP7", [])
        del saved.find("SP7")["WiringDiagramOriginUniqueId"]
        doc = await self.import_over_files(saved)
        self.assertTrue(doc["success"], doc)
        self.assertEqual(doc["attempts"], 1)
        self.assertTrue(doc["out_of_date"]["up_to_date"])
        self.assertEqual([r["designator"] for r in doc["out_of_date"]["not_imported"]], ["SP7"])

    def test_connection_points_an_import_removed_are_named(self):
        def layout(*points):
            return {**_layout(), "connection_points": [
                {"designator": name, "unique_id": uid} for name, uid in points
            ]}
        report = harness_tools._layout_import_report(
            layout(("CP1", "A"), ("CP2", "B"), ("", "C")), layout(("CP9", "A"))
        )
        self.assertEqual(report["connection_points_removed"], ["C", "CP2"])

    async def test_layout_import_repairs_unassigned_pins(self):
        self.mock_bridge.side_effect = [_opened()]
        self.mock_script.side_effect = [IMPORTED, SAVED]
        repair = AsyncMock(
            return_value=json.dumps(
                {"success": True, "saved": True, "connection_point_pins_synced": 2}
            )
        )
        layouts = [
            _layout(),
            _layout("5876 BR005", unassigned=["1"]),
            _layout("5876 BR005", unassigned=["1"]),
            _layout("5876 BR005"),
        ]
        with (
            patch("harness_tools.parse_ldrdoc", side_effect=layouts),
            patch("harness_tools.edit_harness_layout", repair),
        ):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        self.assertTrue(data["success"], data)
        doc = data["documents"][0]
        self.assertEqual(doc["pin_repair"]["connection_point_pins_synced"], 2)
        self.assertEqual(doc["unassigned_pins"], {})
        repair.assert_awaited_once_with(
            None, str(self.layout.resolve()), allow_closed_beta_loss=True
        )
        self.assertNotIn("closed", doc)

    async def test_repair_names_the_pins_of_a_split_connector(self):
        """the drawing before the import tells which point held them"""

        def split(ids, held, unassigned=()):
            layout = _layout("5876 BR005", unassigned=unassigned)
            layout["connectors"][0].update(unique_id="UJ1", _pins=[
                {"uid": uid, "designator": d, "name": "", "part": 1, "mode": 0, "id": d,
                 "points": [cp for cp, pins in held.items() if uid in pins]}
                for uid, d in ids
            ])
            layout["connection_points"] = [
                {"designator": f"CP{cp[-1]}", "unique_id": cp, "_connectors": {"UJ1": 0}}
                for cp in held
            ]
            return layout

        before = split([("A1", "1"), ("A2", "2")], {"UCP1": ["A1"], "UCP2": ["A2"]})
        after = split([("B1", "1"), ("B2", "2")], {"UCP1": [], "UCP2": []}, ["1", "2"])
        self.mock_bridge.side_effect = [_opened()]
        self.mock_script.side_effect = [IMPORTED, SAVED]
        repair = AsyncMock(return_value=json.dumps(
            {"success": False, "errors": ["pin J1.1 is refused"]}))
        listed = _script("LAYOUT_CONNECTORS\nUJ1=J1")
        self.connector_replies = [listed]
        with (
            patch("harness_tools.parse_ldrdoc", side_effect=[before, after, after, after]),
            patch("harness_tools.edit_harness_layout", repair),
        ):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        # a refusal answers with "errors": the reason reaches the caller
        self.assertEqual(data["documents"][0]["pin_repair"]["errors"], ["pin J1.1 is refused"])
        self.assertFalse(data["success"])
        repair.assert_awaited_once_with(
            None,
            str(self.layout.resolve()),
            allow_closed_beta_loss=True,
            connection_points=[
                {"unique_id": "UCP1", "pins": {"UJ1": ["1"]}},
                {"unique_id": "UCP2", "pins": {"UJ1": ["2"]}},
            ],
        )

    async def test_a_view_only_project_fails_the_import(self):
        self.mock_bridge.side_effect = [_opened()]
        self.mock_script.side_effect = [
            IMPORTED,
            _script("error: the document was not saved: its project is view-only in Altium"),
            _script("discarded"),
        ]
        with patch("harness_tools.parse_ldrdoc", return_value=_layout()):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        doc = data["documents"][0]
        self.assertFalse(doc["success"])
        self.assertTrue(doc["view_only"])
        self.assertIn("view-only", doc["error"])
        self.assertNotIn("changed", doc)

    async def test_unassigned_pins_without_wires_are_not_repaired(self):
        self.mock_bridge.side_effect = [_opened()]
        self.mock_script.side_effect = [IMPORTED, SAVED]
        repair = AsyncMock()
        unwired = _layout("5876 BR005", unassigned=["3", "4"])
        with (
            patch("harness_tools.parse_ldrdoc", side_effect=[_layout(), unwired, unwired]),
            patch("harness_tools.edit_harness_layout", repair),
        ):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        self.assertTrue(data["success"], data)
        doc = data["documents"][0]
        repair.assert_not_awaited()
        self.assertNotIn("pin_repair", doc)
        self.assertEqual(doc["unassigned_pins"], {"J1": ["3", "4"]})

    async def test_newly_unrouted_wires_fail(self):
        self.mock_bridge.side_effect = [_opened()]
        self.mock_script.side_effect = [IMPORTED, SAVED]
        with patch(
            "harness_tools.parse_ldrdoc",
            side_effect=[_layout(), *[_layout("5876 BR005", unrouted=["W1"])] * 2],
        ):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        self.assertFalse(data["success"])
        self.assertEqual(data["documents"][0]["newly_unrouted_wires"], ["W1"])

    async def test_layout_out_of_sync_is_imported_again_then_fails(self):
        """The files cannot be compared in full: missing wires and wire parts decide."""
        self.mock_bridge.side_effect = [_opened(project="P.PrjHar"), RELOADED]
        self.mock_script.side_effect = [IMPORTED, SAVED] * 2
        self.mock_gaps.return_value = ["W1: part (none), wiring diagram 5876 BR005"]
        with patch("harness_tools.parse_ldrdoc", return_value=_layout()):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        self.assertFalse(data["success"])
        doc = data["documents"][0]
        self.assertEqual(doc["attempts"], 2)
        self.assertEqual(doc["sync_gaps"], self.mock_gaps.return_value)
        self.assertIn("still differs", doc["error"])
        self.assertEqual(self.scripts(), ["import", "save"] * 2)
        self.assertEqual(self.mock_gaps.call_args.args[1], Path("P.PrjHar"))

    async def test_layout_in_sync_on_the_second_attempt(self):
        self.mock_bridge.side_effect = [_opened(), RELOADED]
        self.mock_script.side_effect = [IMPORTED, SAVED, IMPORTED, _script("saved 0")]
        self.mock_gaps.side_effect = [["W1: not in the layout"], []]
        imported = _layout("5876 BR005")
        with patch(
            "harness_tools.parse_ldrdoc", side_effect=[_layout(), _layout(), imported, imported]
        ):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        self.assertTrue(data["success"], data)
        doc = data["documents"][0]
        self.assertEqual(doc["attempts"], 2)
        self.assertTrue(doc["changed"])
        self.assertNotIn("sync_gaps", doc)
        self.assertEqual(len(doc["wires_updated"]), 1)

    def test_sync_gaps_compare_parts_and_presence(self):
        wires = [
            {"unique_id": "U1", "designator": "W1", "design_item_id": "5876 BR005"},
            {"unique_id": "U2", "designator": "W2", "design_item_id": "5876 BR005"},
            {"unique_id": "U3", "designator": "W3", "design_item_id": "5876 BR005"},
        ]
        layout = {
            "wires": [
                {"designator": "W1", "origin_uid": "U1", "part_number": ""},
                {"designator": "W2", "origin_uid": "U2", "part_number": "5876 BR005"},
            ]
        }
        self.gaps.stop()
        try:
            with (
                patch("harness_tools.get_harness_wiring_docs", return_value=[Path("a.WirDoc")]),
                patch("harness_tools.parse_wirdoc", return_value={"wires": wires}),
            ):
                gaps = harness_tools._layout_sync_gaps(layout, self.project)
        finally:
            self.mock_gaps = self.gaps.start()
        self.assertEqual(
            gaps,
            ["W3: not in the layout", "W1: part (none), wiring diagram 5876 BR005"],
        )

    async def test_drawing_import_reports_resized_tables(self):
        self.mock_bridge.side_effect = [_opened()]
        self.mock_script.side_effect = [IMPORTED, SAVED]
        with patch(
            "harness_drawing.review_drawing",
            side_effect=[_review(), _review(width=180.78)],
        ):
            data = json.loads(
                await harness_tools.import_harness_changes(None, str(self.drawing))
            )
        self.assertTrue(data["success"], data)
        doc = data["documents"][0]
        self.assertEqual(doc["items_resized"], ["2493"])
        self.assertEqual(doc["items_moved"], [])
        self.assertEqual(doc["projections_emptied"], [])
        self.mock_gaps.assert_not_called()

    def test_a_table_growing_downwards_is_resized_not_moved(self):
        def bom(y, height, x=44.029):
            item = {"id": "472", "x_mm": x, "y_mm": y, "width_mm": 377.4}
            item["height_mm"] = height
            return {"pages": [{"items": [item]}], "projections": [], "issues": []}

        grown = harness_tools._drawing_import_report(bom(305.754, 85.579), bom(283.847, 107.486))
        self.assertEqual(grown["items_moved"], [])
        self.assertEqual(grown["items_resized"], ["472"])
        shifted = harness_tools._drawing_import_report(
            bom(305.754, 85.579), bom(305.754, 85.579, 50)
        )
        self.assertEqual(shifted["items_moved"], ["472"])
        self.assertEqual(shifted["items_resized"], [])

    async def test_drawing_import_that_empties_a_projection_fails(self):
        self.mock_bridge.side_effect = [_opened()]
        self.mock_script.side_effect = [IMPORTED, SAVED]
        with patch(
            "harness_drawing.review_drawing", side_effect=[_review(), _review(lines=0)]
        ):
            data = json.loads(
                await harness_tools.import_harness_changes(None, str(self.drawing))
            )
        self.assertFalse(data["success"])
        self.assertEqual(data["documents"][0]["projections_emptied"], ["J1 Front"])

    async def test_project_imports_layout_then_drawing(self):
        self.mock_bridge.side_effect = [_opened(), _opened()]
        self.mock_script.side_effect = [IMPORTED, _script("saved 0")] * 2
        with (
            patch("harness_tools.parse_ldrdoc", return_value=_layout()),
            patch("harness_drawing.review_drawing", return_value=_review()),
        ):
            data = json.loads(
                await harness_tools.import_harness_changes(None, str(self.project))
            )
        self.assertTrue(data["success"], data)
        self.assertEqual(
            [Path(d["document"]).name for d in data["documents"]],
            ["Test.LdrDoc", "Test.HarDwf"],
        )
        self.assertFalse(data["documents"][0]["changed"])
        self.assertEqual(self.scripts(), ["import", "save"] * 2)

    async def test_refused_open_runs_no_script(self):
        self.mock_bridge.side_effect = [
            {
                "success": True,
                "result": {
                    "success": False,
                    "error": "unsaved changes in Altium (A.WirDoc)",
                    "modified": True,
                },
            }
        ]
        with patch("harness_tools.parse_ldrdoc", return_value=_layout()):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        self.assertFalse(data["success"])
        self.assertIn("unsaved", data["documents"][0]["error"])
        self.assertEqual(self.commands(), [("import_harness_changes", None)])
        self.mock_script.assert_not_awaited()

    async def test_open_focuses_through_the_project_and_a_failed_open_stops(self):
        self.mock_bridge.side_effect = [_opened(was_open=False), CLOSED]
        self.open_reply = _script("error: could not open the document")
        with patch("harness_tools.parse_ldrdoc", return_value=_layout()):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        self.assertFalse(data["success"])
        self.assertIn("could not open", data["documents"][0]["error"])
        self.assertIn("DM_OpenAndFocusDocument", self.open_scripts[0])
        self.mock_script.assert_not_awaited()

    async def test_unfocused_document_is_not_saved_but_closed(self):
        self.mock_bridge.side_effect = [_opened(was_open=False), CLOSED]
        self.mock_script.side_effect = [
            _script("error: Altium did not focus the document; nothing was imported")
        ]
        with patch("harness_tools.parse_ldrdoc", return_value=_layout()):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        self.assertFalse(data["success"])
        self.assertIn("did not focus", data["documents"][0]["error"])
        self.assertEqual(self.scripts(), ["import"])
        self.assertEqual(self.commands()[-1], ("multiboard_document", "close"))

    async def test_script_error_is_reported(self):
        self.mock_bridge.side_effect = [_opened()]
        self.mock_script.side_effect = [
            json.dumps(
                {
                    "success": False,
                    "error": "run-time error",
                    "altium_message": "Undeclared identifier",
                    "executor_wedged": True,
                }
            )
        ]
        with patch("harness_tools.parse_ldrdoc", return_value=_layout()):
            data = json.loads(await harness_tools.import_harness_changes(None, str(self.layout)))
        doc = data["documents"][0]
        self.assertFalse(data["success"])
        self.assertTrue(doc["error"].startswith("Undeclared identifier. "), doc["error"])
        self.assertTrue(doc["executor_wedged"])

    # --- connectors an import replaces although their original is unchanged ---

    @staticmethod
    def _placed(**connectors):
        """Saved layout whose connectors are designator=(layout uid, origin uid)."""
        layout = _layout("5876 BR005")
        layout["connectors"] = [
            {"designator": d, "unique_id": u, "origin_uid": o, "unassigned_pins": []}
            for d, (u, o) in connectors.items()
        ]
        return layout

    def test_replaced_connectors_need_an_unchanged_original(self):
        before = self._placed(
            J1=("L1", "W1"),  # kept
            J2=("L2", "W2"),  # gone, original still there: replaced by mistake
            J3=("L3", "W3"),  # gone, original deleted or swapped: real change
            FH1=("L4", "W4#W5"),  # multi-part, both parts still there
            J5=("L5", ""),  # no origin: never listed
        )
        in_memory = [("L1", "J1"), ("L9", "J2"), ("L8", "J3")]
        wiring = {"W1", "W2", "W4", "W5"}
        self.assertEqual(
            harness_tools._replaced_connectors(before, in_memory, wiring), ["FH1", "J2"]
        )
        self.assertEqual(
            harness_tools._parse_layout_connectors("LAYOUT_CONNECTORS\r\nL1=J1\r\nL9=J2"),
            [("L1", "J1"), ("L9", "J2")],
        )
        self.assertEqual(harness_tools._parse_layout_connectors("LAYOUT_CONNECTORS"), [])
        self.assertIsNone(harness_tools._parse_layout_connectors("opened"))

    async def _import_with_replacement(
        self, replies, script_replies, bridge_replies, document=None, **kwargs
    ):
        before = self._placed(J1=("L1", "W1"), J2=("L2", "W2"))
        self.connector_replies = [_script(r) for r in replies]
        self.mock_bridge.side_effect = bridge_replies
        self.mock_script.side_effect = script_replies
        with (
            patch("harness_tools.parse_ldrdoc", return_value=before),
            patch("harness_tools._wiring_component_uids", return_value={"W1", "W2"}),
            patch("harness_drawing.review_drawing", return_value=_review()),
        ):
            return json.loads(
                await harness_tools.import_harness_changes(None, str(document or self.layout), **kwargs)
            )

    async def test_spurious_replacement_is_discarded_then_imported_after_a_reload(self):
        reloaded = {"success": True, "result": {"success": True, "project_reloaded": True}}
        data = await self._import_with_replacement(
            ["LAYOUT_CONNECTORS\nL1=J1\nL9=J2", "LAYOUT_CONNECTORS\nL1=J1\nL2=J2"],
            [IMPORTED, _script("discarded"), IMPORTED, SAVED],
            [_opened(project=str(self.project)), reloaded],
        )
        self.assertTrue(data["success"], data)
        doc = data["documents"][0]
        self.assertTrue(doc["project_reloaded"])
        self.assertNotIn("connectors_replaced", doc)
        self.assertEqual(self.scripts(), ["import", "discard", "import", "save"])
        self.assertEqual(
            self.commands(),
            [("import_harness_changes", None), ("edit_harness_layout", None)],
        )
        spec = self.spec_file.read_text(encoding="utf-8-sig").split("\n")
        self.assertTrue(spec[0].startswith("DOCUMENT|"))
        self.assertEqual(spec[1], "RELOADPROJECT")
        # Focused again after the reload, before the second import
        self.assertEqual(len(self.open_scripts), 2)

    async def test_replaced_again_after_the_reload_saves_nothing(self):
        reloaded = {"success": True, "result": {"success": True, "project_reloaded": True}}
        data = await self._import_with_replacement(
            ["LAYOUT_CONNECTORS\nL1=J1\nL9=J2", "LAYOUT_CONNECTORS\nL1=J1\nL8=J2"],
            [IMPORTED, _script("discarded"), IMPORTED, _script("discarded")],
            [_opened(project=str(self.project)), reloaded],
        )
        self.assertFalse(data["success"])
        doc = data["documents"][0]
        self.assertEqual(doc["connectors_replaced"], ["J2"])
        self.assertFalse(doc["saved"])
        self.assertTrue(doc["project_reloaded"])
        self.assertIn("Restart Altium", doc["error"])
        self.assertIn("again", doc["error"])
        self.assertNotIn("save", self.scripts())

    async def test_failed_reload_saves_nothing(self):
        refused = {
            "success": True,
            "result": {"success": False, "error": "project not reloaded: A.PrjHar", "unsaved": "A.PrjHar"},
        }
        data = await self._import_with_replacement(
            ["LAYOUT_CONNECTORS\nL1=J1\nL9=J2"],
            [IMPORTED, _script("discarded")],
            [_opened(project=str(self.project)), refused],
        )
        self.assertFalse(data["success"])
        doc = data["documents"][0]
        self.assertEqual(doc["connectors_replaced"], ["J2"])
        self.assertIn("not reloaded: unsaved changes in A.PrjHar. Save them", doc["error"])
        self.assertEqual(self.scripts(), ["import", "discard"])

    async def test_reload_project_runs_before_the_first_import(self):
        reloaded = {"success": True, "result": {"success": True, "project_reloaded": True}}
        data = await self._import_with_replacement(
            ["LAYOUT_CONNECTORS\nL1=J1\nL2=J2"],
            [IMPORTED, SAVED],
            [_opened(project=str(self.project)), reloaded],
            reload_project=True,
        )
        self.assertTrue(data["success"], data)
        self.assertTrue(data["documents"][0]["project_reloaded"])
        self.assertEqual(self.commands()[1], ("edit_harness_layout", None))
        self.assertEqual(self.scripts(), ["import", "save"])

    async def test_drawing_import_lists_no_connectors(self):
        self.mock_bridge.side_effect = [_opened()]
        self.mock_script.side_effect = [IMPORTED, SAVED]
        self.connector_replies = [_script("not expected")]
        with patch("harness_drawing.review_drawing", return_value=_review()):
            data = json.loads(
                await harness_tools.import_harness_changes(None, str(self.drawing))
            )
        self.assertTrue(data["success"], data)
        self.assertEqual(len(self.connector_replies), 1)


class TestImportScriptsPassTheSandboxChecks(unittest.TestCase):
    """The open / import / save scripts go through run_altium_script, whose
    pre-run checks (declarations, routines, undeclared names, crash lint)
    refuse a script before Altium sees it."""

    def test_scripts_pass(self):
        import sandbox

        for name in (
            "_OPEN_SCRIPT",
            "_IMPORT_SCRIPT",
            "_SAVE_SCRIPT",
            "_LAYOUT_CONNECTORS_SCRIPT",
            "_DISCARD_SCRIPT",
        ):
            script = getattr(harness_tools, name).format(
                path=r"C:\Designs\H1.LdrDoc", process="WorkspaceManager:Import"
            )
            split = sandbox.split_var_block(script)
            names = sandbox.declared_names(split.decls) + [
                r.name for r in sandbox.routines(split)
            ]
            problems = (
                sandbox.check_declarations(split, reserved_words=True)
                + sandbox.check_routines(split)
                + sandbox.check_script(split.body, names, split.body_offset)
                + sandbox.lint_script(
                    split.routines + split.body,
                    split.routines_offset,
                    split.decls,
                    sandbox.routines(split),
                )
            )
            self.assertEqual(problems, [], name)
            # Nothing that reaches outside Altium (files, programs, other
            # scripts): run_altium_script refuses that unless the user set
            # ALTIUM_MCP_SCRIPT_HOST_ACCESS, and the import must work without
            self.assertEqual(sandbox.host_access_problems(script), [], name)
            # No design document of a snapshotted kind is named: nothing is
            # copied aside for a rollback
            self.assertEqual(sandbox.doc_paths(script), [], name)


if __name__ == "__main__":
    unittest.main()
