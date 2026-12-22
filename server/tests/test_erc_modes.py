"""Unit tests for checks_off of get_erc_violations: the checks a project has
set to No Report (no Altium needed: the bridge is faked).

Run from server/:  python -m unittest tests.test_erc_modes -v
"""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import erc_modes
import harness_fixture
import main


# [ERC Connection Matrix] of a project that Altium has just made
NEW_PROJECT_MATRIX = [
    "NNNNNNNNNNNWNNNWW", "NNWNNNNWWWNWNWNWN", "NWEENEEEENEWNEEWN", "NNENNNWEENNWNENWN",
    "NNNNNNNNNNNNNNNNN", "NNENNNNEENNWNENWN", "NNEWNNWEENNWNENWN", "NWEENEENEEENNEENN",
    "NWEENEEEENEWNEEWW", "NWNNNNNENNEWNNEWN", "NNENNNNEEENWNENWN", "WWWWNWWNWWWNWWWNN",
    "NNNNNNNNNNNWNNNWW", "NWEENEEEENEWNEEWW", "NNENNNNEEENWNENWW", "WWWWNWWNWWWNWWWNW",
    "WNNNNNNNWNNNWWWWN"]


def matrix(*off: tuple[int, int]) -> list[str]:
    """The new project's matrix with the pairs (counted from 1) set to No
    Report on both sides of the diagonal, as Altium's dialog does."""
    rows = [list(row) for row in NEW_PROJECT_MATRIX]
    for i, j in off:
        rows[i - 1][j - 1] = rows[j - 1][i - 1] = "N"
    return ["".join(row) for row in rows]


def project_text(modes: dict[str, int | str] | None = None, extra: str = "",
                 rows: list[str] | None = NEW_PROJECT_MATRIX) -> str:
    """A project file as Altium writes it, with Type<n> keys in the sections
    around the one that counts."""
    lines = ["[Design]", "Version=1.0", "",
             "[Modification Levels]", "Type128=0", "Type129=0",
             "[Difference Levels]", "Type128=0", "Type2=0"]
    if modes is not None:
        lines += ["[Electrical Rules Check]", *(f"{k}={v}" for k, v in modes.items())]
    if rows is not None:
        lines += ["[ERC Connection Matrix]", *(f"L{n}={row}" for n, row in enumerate(rows, 1))]
    return "\r\n".join([*lines, extra, ""])


def names(checks: list[dict]) -> list[str]:
    return [c["check"] for c in checks]


OFF_BY_DEFAULT = [
    "Same parameter containing different values",
    "Port with no matching ports",
    "Functional Block has no implementation",
    "Functional Block key components have no implementation",
    "Functional Block key components are not properly implemented",
    "Interface is not properly implemented",
    "I2C Interface has no implementation",
    "I2C Interface implementation has wrong connectivity",
    "I2C Interface implementation contains no pull-up resistors",
]


class ChecksOffTest(unittest.TestCase):
    def test_harness_check_switched_off_is_named(self) -> None:
        off = erc_modes.checks_off(
            project_text({"Type128": 0, "Type129": 1, "Type130": 2, "Type150": 3, "Type151": 0}), True)
        self.assertEqual(off, [
            {"check": "Unwired connection", "group": "Wiring Diagram", "key": "Type128",
             "default": "error"},
            {"check": "Duplicate Designator (LD)", "group": "Layout Drawing", "key": "Type151",
             "default": "error"}])

    def test_other_sections_do_not_count(self) -> None:
        self.assertEqual(erc_modes.checks_off(project_text({"Type128": 2}), True), [])
        self.assertEqual(erc_modes.checks_off(project_text(None), True), [])

    def test_missing_and_invalid_keys_keep_the_default(self) -> None:
        self.assertEqual(names(erc_modes.checks_off(project_text(None), False)), OFF_BY_DEFAULT)
        text = project_text({"Type1": "", "Type2": -1, "Type3": "x", "Type41": -1})
        self.assertEqual(names(erc_modes.checks_off(text, False)), OFF_BY_DEFAULT)
        on = {"Type41": 1, **{f"Type{n}": 2 for n in range(154, 162)}}
        self.assertEqual(erc_modes.checks_off(project_text(on), False), [])

    def test_each_project_type_lists_its_own_checks(self) -> None:
        # 59 single-pin nets, 83 signal harnesses, 114 multi-board, 128 wiring, 102 state machines
        text = project_text({"Type59": 0, "Type83": 0, "Type102": 0, "Type114": 0, "Type128": 0})
        self.assertEqual(names(erc_modes.checks_off(text, True)), ["Unwired connection"])
        self.assertEqual(names(erc_modes.checks_off(text, False)),
                         ["Nets with only one pin", "Conflicting Harness Definition", *OFF_BY_DEFAULT])

    def test_kinds_stored_under_a_name(self) -> None:
        text = project_text({"MultiChannelAlternate": 0, "AlternateItemFail": 0, "Type122": 2})
        self.assertEqual(names(erc_modes.checks_off(text, False)),
                         ["Fail to add alternate item", *OFF_BY_DEFAULT])
        # Type121 is not a key Altium reads
        self.assertEqual(names(erc_modes.checks_off(project_text({"Type121": 0}), False)),
                         OFF_BY_DEFAULT)

    def test_withdrawn_kinds_are_not_reported(self) -> None:
        # What Altium writes as 0 into every project it saves
        zero = [7, 20, 21, 22, 23, 26, 33, 44, 45, 46, 47, 48, 49, 51, 52, 60, 61, 62, 63, 64, 69,
                98, 101]
        off = erc_modes.checks_off(project_text({f"Type{n}": 0 for n in zero}), False)
        self.assertEqual(names(off), OFF_BY_DEFAULT)

    def test_kind_of_a_newer_altium_is_not_passed_over(self) -> None:
        text = project_text({"Type167": 1, "Type168": 0, "Type169": 2})
        self.assertEqual([c["key"] for c in erc_modes.checks_off(text, True)], ["Type168"])

    def test_first_of_two_equal_keys_counts(self) -> None:
        text = project_text({"Type128": 0}, "[Electrical Rules Check]\r\nType128=2\r\nType129=0")
        self.assertEqual([c["key"] for c in erc_modes.checks_off(text, True)], ["Type128", "Type129"])

    def test_custom_checks_of_a_board(self) -> None:
        text = project_text(None, '[Custom Electrical Rules Check]\r\nID-1="Rule A"|0\r\nID-2=Rule_B|2\r\nID-3=Rule_C')
        custom = [c for c in erc_modes.checks_off(text, False) if c["group"] == "Custom Checks"]
        self.assertEqual([(c["check"], c["key"]) for c in custom], [("Rule A", "ID-1")])
        self.assertEqual(erc_modes.checks_off(text, True), [])


class ConnectionMatrixTest(unittest.TestCase):
    """Three kinds take their level from the matrix, not from their Type key."""

    def off(self, rows: list[str] | None, modes: dict | None = None) -> tuple[list[str], list[str]]:
        text = project_text(modes, rows=rows)
        return (names(erc_modes.checks_off(text, False))[:-len(OFF_BY_DEFAULT)],
                erc_modes.connections_off(text))

    def test_their_type_keys_do_not_count(self) -> None:
        self.assertEqual(self.off(matrix(), {"Type9": 0, "Type12": 0, "Type13": 0}), ([], []))

    def test_no_matrix_is_altiums_default(self) -> None:
        self.assertEqual(self.off(None), ([], []))
        self.assertEqual(self.off(["", "NN", "?" * 17]), ([], []))

    def test_single_pairs(self) -> None:
        self.assertEqual(self.off(matrix((1, 17), (3, 3), (2, 8))), ([], [
            "Input Pin / Unconnected", "IO Pin / Power Pin", "Output Pin / Output Pin"]))
        # N by default: nothing was switched off there
        self.assertEqual(self.off(matrix((5, 5), (1, 2), (8, 8))), ([], []))

    def test_only_the_half_that_altium_reads(self) -> None:
        rows = matrix()
        rows[16] = "N" * 17          # row Unconnected: the check asks for column 17
        self.assertEqual(self.off(rows), ([], []))

    def test_a_kind_without_any_pair_left_is_off(self) -> None:
        self.assertEqual(self.off(matrix(*((n, 17) for n in range(1, 17))), {"Type9": 1}),
                         (["Unconnected objects in net"], []))
        self.assertEqual(self.off(matrix(*((n, n) for n in range(1, 17)))),
                         (["Nets containing multiple similar objects"], []))
        pairs = [(i, j) for i in range(1, 17) for j in range(i + 1, 17)]
        self.assertEqual(self.off(matrix(*pairs)), (["Nets with possible connection problems"], []))

    def test_a_pair_switched_on_keeps_the_kind(self) -> None:
        rows = matrix(*((n, n) for n in range(1, 17)))
        rows[4] = rows[4][:4] + "W" + rows[4][5:]
        kinds, pairs = self.off(rows)
        self.assertEqual(kinds, [])
        self.assertEqual(pairs, ["Output Pin / Output Pin", "Open Emitter Pin / Open Emitter Pin",
                                 "Input Port / Input Port", "Output Sheet Entry / Output Sheet Entry"])

    def test_not_for_a_harness(self) -> None:
        text = project_text({}, rows=["N" * 17] * 17)
        self.assertEqual(erc_modes.checks_off(text, True), [])


class ErcToolTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.board = self.folder / "Board.PrjPcb"
        self.calls: list[str] = []

    def write(self, path: Path, modes: dict | None, encoding: str = "utf-8-sig") -> None:
        path.write_text(project_text(modes), encoding=encoding, newline="")

    def erc(self, reply: dict | str, altium: bool = True, **kwargs) -> dict:
        async def bridge(command, params, **_):
            self.calls.append(command)
            return {"success": True, "result": reply}
        with mock.patch.object(main.altium_bridge, "execute_command", bridge), \
                mock.patch.object(main.win_processes, "pids_by_name",
                                  return_value=[1] if altium else []):
            return json.loads(asyncio.run(main.get_erc_violations(None, **kwargs)))

    def board_reply(self, total: int = 0, **more) -> dict:
        return {"project_path": str(self.board), "compiled": True, "total": total,
                "violations": [{"level": "error", "type": "T", "detail": "D"}] * total, **more}

    def test_clean_board_with_a_check_off(self) -> None:
        self.write(self.board, {"Type59": 0})
        out = self.erc(self.board_reply(), project_path=str(self.board))
        self.assertEqual(out["checks_off"][0]["check"], "Nets with only one pin")
        self.assertIn("1 of the checks", out["checks_off_note"])
        self.assertNotIn("connections_off", out)
        self.assertNotIn("unsaved", out["checks_off_note"])
        self.assertEqual((out["total"], out["violations"], out["compiled"]), (0, [], True))

    def test_checks_off_by_default_need_no_note(self) -> None:
        self.write(self.board, {"Type59": 2})
        out = self.erc(self.board_reply(), project_path=str(self.board))
        self.assertEqual(names(out["checks_off"]), OFF_BY_DEFAULT)
        self.assertNotIn("checks_off_note", out)

    def test_connection_pairs_off(self) -> None:
        self.board.write_text(project_text({"Type59": 2}, rows=matrix((3, 3))), encoding="utf-8-sig")
        out = self.erc(self.board_reply(), project_path=str(self.board))
        self.assertEqual(out["connections_off"], ["Output Pin / Output Pin"])
        self.assertIn("1 pair of the connection matrix", out["checks_off_note"])

    def test_project_without_the_sections_shows_the_defaults(self) -> None:
        for text in ("[Design]\r\nVersion=1.0\r\n",
                     "[Design]\r\n[Electrical Rules Check]\r\n[ERC Connection Matrix]\r\n"):
            self.board.write_text(text, encoding="utf-8-sig", newline="")
            out = self.erc(self.board_reply(), project_path=str(self.board))
            self.assertEqual(names(out["checks_off"]), OFF_BY_DEFAULT)
            self.assertIn("Altium's defaults", out["checks_off_note"])
            self.assertIn("[Electrical Rules Check]", out["checks_off_note"])
            self.assertIn("[ERC Connection Matrix]", out["checks_off_note"])

    def test_what_is_no_project_file_is_unknown(self) -> None:
        text = project_text({"Type59": 0})
        for data in (b"", b"\xd0\xcf\x11\xe0" + bytes(range(256)) * 4, text.encode("utf-16-le"),
                     b"[Other]\r\nA=1\r\n", b"[Desi"):
            self.board.write_bytes(data)
            out = self.erc(self.board_reply(), project_path=str(self.board))
            self.assertIsNone(out["checks_off"], data[:12])
            self.assertIn("may be switched off", out["checks_off_note"])

    def test_utf16_with_a_mark_is_read_as_altium_does(self) -> None:
        for encoding, mark in (("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff")):
            self.board.write_bytes(mark + project_text({"Type59": 0}).encode(encoding))
            out = self.erc(self.board_reply(), project_path=str(self.board))
            self.assertEqual(out["checks_off"][0]["check"], "Nets with only one pin")

    def test_unknown_unsaved_state_stays_null(self) -> None:
        self.write(self.board, {"Type59": 2})
        out = self.erc(self.board_reply(project_unsaved=None), project_path=str(self.board))
        self.assertIsNone(out["project_unsaved"])
        self.assertNotIn("checks_off_note", out)

    def test_focused_board_is_read_by_the_path_altium_names(self) -> None:
        self.write(self.board, {"Type59": 0}, encoding="cp1252")
        out = self.erc(json.dumps(self.board_reply(total=1)))
        self.assertEqual(out["checks_off"][0]["check"], "Nets with only one pin")
        self.assertNotIn("checks_off_note", out)
        self.assertEqual(len(out["violations"]), 1)

    def test_unsaved_options_are_said(self) -> None:
        self.write(self.board, {"Type41": 1, **{f"Type{n}": 1 for n in range(154, 162)}})
        out = self.erc(self.board_reply(project_unsaved=True), project_path=str(self.board))
        self.assertEqual(out["checks_off"], [])
        self.assertIn("unsaved changes", out["checks_off_note"])
        out = self.erc(self.board_reply(project_unsaved=False), project_path=str(self.board))
        self.assertNotIn("checks_off_note", out)

    def test_unreadable_modes_do_not_look_clean(self) -> None:
        out = self.erc(self.board_reply())       # no such file
        self.assertIsNone(out["checks_off"])
        self.assertIn("may be switched off", out["checks_off_note"])
        self.assertEqual(out["total"], 0)

    def test_reply_that_is_not_json_is_passed_on(self) -> None:
        async def bridge(command, params, **_):
            return {"success": True, "result": "plain text"}
        with mock.patch.object(main.altium_bridge, "execute_command", bridge):
            self.assertEqual(asyncio.run(main.get_erc_violations(None)), "plain text")

    def test_focused_multiboard_project_is_not_called_clean(self) -> None:
        path = str(self.folder / "System.PrjMbd")
        out = self.erc({"project_path": path, "compiled": True, "total": 0, "violations": []})
        self.assertFalse(out["success"])
        self.assertEqual(out["project_path"], path)
        self.assertEqual(out["error"], erc_modes.MULTIBOARD_REFUSAL)
        self.assertNotIn("total", out)

    def test_every_way_of_asking_for_a_multiboard_project_gets_one_answer(self) -> None:
        by_path = self.erc({}, project_path="X.PrjMbd")
        self.assertEqual(self.calls, [])
        self.assertEqual(by_path["error"], erc_modes.MULTIBOARD_REFUSAL)

        async def refused(command, params, **_):
            self.calls.append(command)
            return {"success": False, "error": "Multi-board project: C:\\p\\X.PRJMBD"}
        with mock.patch.object(main.altium_bridge, "execute_command", refused):
            focused = json.loads(asyncio.run(main.get_erc_violations(None)))
        self.assertEqual(focused["error"], erc_modes.MULTIBOARD_REFUSAL)
        self.assertEqual(focused["project_path"], "C:\\p\\X.PRJMBD")
        self.assertEqual(self.calls, ["get_erc_violations"])     # no look for a harness

    def test_the_script_looks_before_it_compiles(self) -> None:
        source = (Path(main.__file__).parent / "AltiumScript" / "other_utils.pas").read_text(
            encoding="utf-8")
        body = source.split("function GetERCViolations(", 1)[1].split("\nend;", 1)[0]
        compile_at = body.index("Project.DM_Compile")
        self.assertLess(body.index("ERROR: Multi-board project: "), compile_at)
        self.assertLess(body.index("GetDocumentByPath"), compile_at)   # a compile can mark it changed

    def harness(self, modes: dict | None) -> str:
        prjhar = harness_fixture.make_fixture_project(self.folder).prjhar
        with open(prjhar, "a", encoding="utf-8") as f:
            f.write("\n" + project_text(modes))
        return str(prjhar)

    def test_harness_lists_altiums_checks_that_are_off(self) -> None:
        path = self.harness({"Type130": 0})
        reply = {"project_path": path, "compiled": True, "total": 0, "violations": [],
                 "project_unsaved": True}
        out = self.erc(reply, project_path=path)
        self.assertEqual(names(out["checks_off"]),
                         ["Electrical mismatch - wire terminated at a wrong pin"])
        self.assertIn("1 of the checks", out["checks_off_note"])
        self.assertIn("own checks", out["checks_off_note"])
        self.assertIn("unsaved changes", out["checks_off_note"])
        self.assertTrue(out["altium_erc"]["project_unsaved"])
        self.assertGreater(out["total"], 0)      # the server's own checks still run

    def test_harness_without_altium(self) -> None:
        out = self.erc({}, altium=False, project_path=self.harness({"Type130": 0}))
        self.assertEqual(self.calls, [])
        self.assertEqual(len(out["checks_off"]), 1)
        self.assertNotIn("found no violations", out["checks_off_note"])
        self.assertNotIn("altium_erc", out)

    def test_harness_with_every_check_on(self) -> None:
        path = self.harness({erc_modes.file_key(kind): 1 for kind in range(167)})
        out = self.erc({"project_path": path, "total": 0, "violations": []}, project_path=path)
        self.assertEqual(out["checks_off"], [])
        self.assertNotIn("checks_off_note", out)


if __name__ == "__main__":
    unittest.main()
