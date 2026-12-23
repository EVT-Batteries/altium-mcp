"""Unit tests for edit_project_settings: report modes of the ERC checks, project
and document parameters (no Altium needed: a fake bridge writes the file as
Altium does, or fails to).

Run from server/:  python -m pytest tests/test_project_settings.py -q
"""

import asyncio
import json
import os
import re
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import erc_modes
import harness_tools
import main
import parameter_sections
import project_settings
import script_bundle
from harness_fixture import main_sheet, make_fixture_project, write_wirdoc
from harness_parser import extract_ole_records, parse_wirdoc

SCRIPTS = Path(main.__file__).parent / "AltiumScript"
MODES = "[Electrical Rules Check]\r\nType128=2\r\nType129=2\r\nType130=0\r\nType148=2\r\n"
UNTERMINATED = "Unterminated wire"


def file_parameters(path: Path) -> list[tuple[str, str]]:
    return erc_modes.project_parameters(erc_modes.project_text(path))


def erase(records: list[list[str]], memory: list[tuple[str, str]], path: Path) -> str:
    """The script's P10EraseSurplus: why it erases nothing, or ""."""
    if not (span := [r for r in records if r[0] == "ERASE"]):
        return ""
    names = [name.lower() for name, _ in memory]
    first, last = int(span[0][1]), int(span[0][2])
    if any(names.count(r[1].lower()) != 1 for r in records if r[0] == "HAS") or len(names) != first - 1:
        return "Altium has other parameters"
    for n in range(last, first - 1, -1):
        parameter_sections.erase_section(path, f"Parameter{n}")
    return ""


def save_project(path: Path, memory: list[tuple[str, str]], modes: dict[str, str]) -> None:
    """As Altium: the parameters sorted by name into [Parameter1..n] of the file
    there is. A section beyond n stays as it was."""
    text = path.read_bytes().decode("utf-8")
    for key, level in modes.items():
        text = re.sub(rf"^{key}=.*\n", "", text, flags=re.M)
        text = re.sub(r"(\[Electrical Rules Check\]\r?\n)", rf"\g<1>{key}={level}\r\n", text)
    for n, (name, value) in enumerate(sorted(memory), start=1):
        section = f"[Parameter{n}]\r\nName={name}\r\nValue={value}\r\n\r\n"
        text, found = re.subn(rf"^\[Parameter{n}\]\r?\n(?:(?!\[).*(?:\n|\Z))*", lambda _: section, text,
                              flags=re.M)
        text += "" if found else section
    path.write_bytes(text.encode("utf-8"))


def document_records(records: list[str], path: Path, skip: str = "") -> None:
    sheet = extract_ole_records(path)
    for record in records:
        kind, name, *rest = harness_tools._spec_fields(record)
        if kind == skip:
            continue
        sheet = [r for r in sheet if "OwnerIndex" in r or r.get("Name", "").lower() != name.lower()]
        if kind == "PARAM":
            # Altium stores a '|' of a value as byte 0x8E (cp1252: \u017d)
            sheet.append({"RECORD": "41", "Name": name, "Text": rest[0].replace("|", "\u017d"),
                          "IsHidden": "T"})
    write_wirdoc(path, sheet)


class Altium:
    """The bridge: keeps the requests; answers as told."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.answer: dict = {"success": True, "result": {"success": True, "saved": True}}
        self.skip = ""
        self.memory: list[tuple[str, str]] | None = None      # None: as the file has them
        self.save_fails = False

    def project(self, records: list[str], path: Path) -> dict:
        """Change the parameters and modes in memory, erase, save. skip: a
        record kind it silently leaves out."""
        fields = [harness_tools._spec_fields(r) for r in records]
        memory = file_parameters(path) if self.memory is None else self.memory
        modes = {}
        for kind, name, *rest in fields:
            if kind == self.skip:
                continue
            if kind == "MODE":
                modes[erc_modes.file_key(int(name))] = rest[0]
            if kind in ("PARAM", "REMOVE"):
                memory = [p for p in memory if p[0].lower() != name.lower()]
            if kind == "PARAM":
                memory = [*memory, (name, rest[0])]
        self.memory = memory
        reason = erase(fields, memory, path)
        if self.save_fails:
            return {"success": False, "error": "Altium did not save the project"}
        save_project(path, memory, modes)
        return {"success": True, "result": {"success": True, "saved": True, "not_erased": reason}}

    async def execute_command(self, command: str, params: dict, **_) -> dict:
        self.calls.append((command, params))
        if self.answer["success"]:
            path = Path(params["file_path"])
            if path.suffix == ".PrjHar":
                return self.project(params["records"], path)
            document_records(params["records"], path, self.skip)
        return self.answer


@pytest.fixture
def altium(monkeypatch: pytest.MonkeyPatch) -> Altium:
    fake = Altium()
    monkeypatch.setattr(main.altium_bridge, "execute_command", fake.execute_command)
    return fake


@pytest.fixture
def project(tmp_path: Path) -> Path:
    path = make_fixture_project(tmp_path).prjhar
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("[Parameter1]", MODES.replace("\r\n", "\n") + "\n[Parameter1]"),
                    encoding="utf-8")
    return path


def edit(path: Path | str, **kwargs) -> dict:
    return json.loads(asyncio.run(project_settings.edit_project_settings(None, str(path), **kwargs)))


# --- report modes ------------------------------------------------------------


def test_a_check_is_switched_off_by_name(project: Path, altium: Altium) -> None:
    out = edit(project, check_modes={UNTERMINATED: "no_report"})
    assert altium.calls == [("edit_project_settings", {
        "file_path": str(project), "records": ["MODE|128|0"]})]
    assert out["success"] is True
    assert out["check_modes"] == {UNTERMINATED: {"from": "error", "to": "no_report"}}
    # the check that was off before is named too
    assert sorted(out["checks_off"]) == [
        "Electrical mismatch - wire terminated at a wrong pin", UNTERMINATED]
    assert any(UNTERMINATED in w and "No Report" in w for w in out["warnings"])


def test_switching_on_has_no_warning(project: Path, altium: Altium) -> None:
    name = "Electrical mismatch - wire terminated at a wrong pin"
    out = edit(project, check_modes={name.upper(): "fatal"})
    assert altium.calls[0][1]["records"] == ["MODE|129|3"]
    assert out["check_modes"] == {name: {"from": "no_report", "to": "fatal"}}
    assert out["checks_off"] == [] and "warnings" not in out


def test_a_mode_missing_in_the_file_starts_from_the_default(project: Path, altium: Altium) -> None:
    out = edit(project, check_modes={"Unnecessary Splice": "error"})
    assert out["check_modes"]["Unnecessary Splice"]["from"] == "warning"


@pytest.mark.parametrize(("modes", "said"), [
    ({"Unterminated wires": "error"}, "'Unterminated wire'"),            # a close match
    ({"Nets with only one pin": "error"}, "harness project"),            # another group
    ({UNTERMINATED: "off"}, "no_report"),
    ({UNTERMINATED: 0}, "no_report"),
    ({UNTERMINATED: "error", UNTERMINATED.upper(): "fatal"}, "twice"),
    ({UNTERMINATED: "no_report", "No such check": "error"}, "No such check"),
    ([UNTERMINATED], "check_modes"),
])
def test_refused_modes_send_nothing(project: Path, altium: Altium, modes, said: str) -> None:
    before = project.read_bytes()
    out = edit(project, check_modes=modes, parameters={"A": "1"})
    assert out["success"] is False and said in json.dumps(out["errors"])
    assert altium.calls == [] and project.read_bytes() == before


def test_checks_a_board_cannot_set() -> None:
    def said(name: str) -> str:
        found, errors = erc_modes.find_modes({name: "error"}, harness=False)
        assert found == {} and len(errors) == 1
        return errors[0]
    assert erc_modes.find_modes({"Nets with only one pin": "error"}, harness=False) == ({58: 2}, [])
    assert "connection matrix" in said("Unconnected objects in net").lower()
    assert "withdrawn" in said("Duplicate sheet numbers")
    assert "withdrawn" in said("Missing model editor")
    assert "Wiring Diagram" in said(UNTERMINATED)


def test_the_type_of_a_violation_works_as_the_name() -> None:
    # Altium's texts of a violation that are not the ones of the options page
    for text, kind in (("Multiple harness types on a harness", 89),
                       ("Direct connection to Reuse Block''s object", 163),
                       ("Direct connection to Reuse Block's object", 163),
                       ("Global power-object scope changes", 16)):
        assert erc_modes.find_modes({text: "error"}, harness=False) == ({kind: 2}, []), text
    _, errors = erc_modes.find_modes({"Multiple harness types on a harness": "error",
                                      "Multiple Harness Types on Harness": "error"}, harness=False)
    assert "twice" in errors[0]


def test_every_mode_offered_exists_once() -> None:
    names = [name.lower() for name, _, _ in erc_modes.KINDS]
    assert len(names) == len(set(names))


def test_checks_of_a_newer_altium_are_refused_on_an_older_one(
        project: Path, altium: Altium, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harness_tools.altium_install, "exe_version", lambda path: (26, 7, 1))
    out = edit(project, check_modes={"Unused pins in dynamic symbol": "error"})
    assert out["success"] is False and "26.12" in json.dumps(out["errors"])
    monkeypatch.setattr(harness_tools.altium_install, "exe_version", lambda path: ())
    for check in ("Unused pins in dynamic symbol",
                  "Generic Component Not Replaced With Library Component"):
        out = edit(project, check_modes={check: "error"})
        assert out["success"] is False and "version" in json.dumps(out["errors"])
    assert altium.calls == []
    assert edit(project, check_modes={UNTERMINATED: "error"})["success"] is True
    monkeypatch.setattr(harness_tools.altium_install, "exe_version", lambda path: (26, 12, 2))
    assert edit(project, check_modes={"Unused pins in dynamic symbol": "error"})["success"] is True


def test_the_version_gate_is_in_the_shared_table() -> None:
    assert harness_tools.MIN_ALTIUM["ERC_NEW_CHECKS"][0] == (26, 12)


def also(altium: Altium, monkeypatch: pytest.MonkeyPatch, change) -> None:
    """Let the save change more of the file than was asked."""
    async def execute_command(command: str, params: dict, **_) -> dict:
        answer = await Altium.execute_command(altium, command, params)
        change(Path(params["file_path"]))
        return answer
    monkeypatch.setattr(main.altium_bridge, "execute_command", execute_command)


def test_what_else_the_save_changed_in_a_project_is_said(
        project: Path, altium: Altium, monkeypatch: pytest.MonkeyPatch) -> None:
    def change(path: Path) -> None:
        text = path.read_text(encoding="utf-8")
        text = text.replace("Type128=2", "Type128=1\nType166=2\nType167=2").replace(
            "Value=Fixture Harness", "Value=Other")
        path.write_text(text, encoding="utf-8")
    also(altium, monkeypatch, change)
    out = edit(project, parameters={"PROJECT_REVISION": "C"})
    assert out["success"] is True
    assert out["warnings"] == [
        "the save changed more than was asked: parameter PROJECT_TITLE: Fixture Harness -> Other; "
        "check Unwired connection: error -> warning"]


def test_checks_altium_has_withdrawn_are_no_other_change(
        project: Path, altium: Altium, monkeypatch: pytest.MonkeyPatch) -> None:
    project.write_text(project.read_text(encoding="utf-8").replace("Type128=2", "Type128=2\nType7=1"),
                       encoding="utf-8")
    also(altium, monkeypatch, lambda path: path.write_text(
        path.read_text(encoding="utf-8").replace("Type7=1", "Type7=0"), encoding="utf-8"))
    assert "warnings" not in edit(project, parameters={"PROJECT_REVISION": "C"})


# --- project parameters ------------------------------------------------------


def test_project_parameters(project: Path, altium: Altium) -> None:
    out = edit(project, parameters={
        "PROJECT_REVISION": "C", "Note": "a = b | 100 %", "PROJECT_TITLE": None, "Count": 3})
    assert altium.calls[0][1]["records"] == [
        "PARAM|PROJECT_REVISION|C", "PARAM|Note|a = b %7C 100 %25", "REMOVE|PROJECT_TITLE",
        "PARAM|Count|3"]                    # more parameters than before: nothing to erase
    assert out["success"] is True and "not_written" not in out
    assert out["parameters"] == {
        "PROJECT_REVISION": {"from": "B", "to": "C"},
        "Note": {"from": None, "to": "a = b | 100 %"},
        "PROJECT_TITLE": {"from": "Fixture Harness", "to": None},
        "Count": {"from": None, "to": "3"}}
    assert "checks_off" not in out          # no mode was touched


def test_a_parameter_left_twice_is_not_a_success(project: Path, altium: Altium) -> None:
    with project.open("a", encoding="utf-8") as f:
        f.write("[Parameter3]\nName=project_revision\nValue=C\n")
    altium.skip = "PARAM"
    out = edit(project, parameters={"PROJECT_REVISION": "C"})
    assert out["success"] is False
    assert sorted(out["not_written"][0]) == sorted("parameter PROJECT_REVISION: B, C in the saved file")


def test_what_is_not_in_the_saved_file_is_a_failure(project: Path, altium: Altium) -> None:
    altium.skip = "MODE"
    out = edit(project, check_modes={UNTERMINATED: "no_report"}, parameters={"A": "1"})
    assert out["success"] is False
    assert len(out["not_written"]) == 1 and UNTERMINATED in out["not_written"][0]
    altium.skip = "REMOVE"
    out = edit(project, parameters={"PROJECT_TITLE": None})
    assert out["success"] is False and "PROJECT_TITLE" in out["not_written"][0]


# Altium writes its n parameters into [Parameter1..n] and leaves the sections
# beyond n that the file had before


def with_parameters(path: Path, *pairs: tuple[str, str]) -> bytes:
    """The fixture project as Altium saves one (byte order mark, CRLF, sections
    after the parameters), with these parameters in this order."""
    head = path.read_text(encoding="utf-8").split("[Parameter1]")[0]
    text = head + "".join(f"[Parameter{n}]\nName={name}\nValue={value}\n\n"
                          for n, (name, value) in enumerate(pairs, start=1))
    text += "[Configuration1]\nName=Größe – 中 \x81\n\n"
    path.write_bytes(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode("utf-8"))
    return path.read_bytes()


A, P, V = ("A_Ünï", "é – 中"), ("P10Test", "1"), ("PROJECT_VERSION", "1.0")
Z = ("ZZ_P10", "A")


@pytest.mark.parametrize(("there", "name", "left"), [
    ((A, P, V), "P10Test", [A, V]),             # what follows moves up one section
    ((A, V, Z), "zz_p10", [A, V]),              # the last one: its own section stays
    ((A,), "A_Ünï", []),
])
def test_a_removed_project_parameter_leaves_no_section(
        project: Path, altium: Altium, there, name: str, left) -> None:
    with_parameters(project, *there)
    out = edit(project, parameters={name: None})
    assert out["success"] is True and "warnings" not in out, out
    assert file_parameters(project) == left
    assert altium.calls[0][1]["records"] == [
        f"REMOVE|{name}", *(f"HAS|{n}" for n, _ in left), f"ERASE|{len(there)}|{len(there)}"]
    data = project.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf[") and "Name=Größe – 中 \x81\r\n".encode() in data


def test_only_a_removal_erases(project: Path, altium: Altium) -> None:
    with_parameters(project, A, P, V)
    edit(project, parameters={"P10Test": "2"})
    edit(project, check_modes={UNTERMINATED: "error"})
    # one goes, one comes: Altium writes every section again
    out = edit(project, parameters={"P10Test": None, "New": "1"})
    assert out["success"] is True
    assert not any(r.startswith(("ERASE", "HAS")) for _, p in altium.calls for r in p["records"])


@pytest.mark.parametrize("in_memory", [[A, P, V], [A, P, V, V]])
def test_what_an_earlier_removal_left_goes_too(project: Path, altium: Altium, in_memory) -> None:
    # the project open since then has it once, one opened again has it twice
    with_parameters(project, A, P, V, V)
    altium.memory = in_memory
    out = edit(project, parameters={"P10Test": None})
    assert out["success"] is True and file_parameters(project) == [A, V]
    assert altium.calls[0][1]["records"] == [
        "REMOVE|P10Test", "PARAM|PROJECT_VERSION|1.0", "HAS|A_Ünï", "HAS|PROJECT_VERSION", "ERASE|3|4"]
    assert out["warnings"] == ["PROJECT_VERSION was in the file more than once with one value: "
                               "one is left"]


def test_a_section_only_the_file_has_can_be_removed(project: Path, altium: Altium) -> None:
    with_parameters(project, A, V, Z)
    altium.memory = [A, V]
    out = edit(project, parameters={"ZZ_P10": None})
    assert out["success"] is True and file_parameters(project) == [A, V]


@pytest.mark.parametrize("in_memory", [
    [A, P, V],                                  # one the file has is not there
    [A, P, V, Z, ("Unwritten", "")],            # one the file does not have
    [A, P, V, ("Other", "x")],                  # as many, but another
])
def test_nothing_is_erased_when_altium_has_other_parameters(
        project: Path, altium: Altium, in_memory) -> None:
    with_parameters(project, A, P, V, Z)
    altium.memory = in_memory
    out = edit(project, parameters={"P10Test": None})
    assert len(file_parameters(project)) == 4
    assert any("4 parameters instead of 3" in w and "Altium has other parameters" in w
               for w in out["warnings"]), out


def test_two_values_of_one_name_are_not_decided_here(project: Path, altium: Altium) -> None:
    with_parameters(project, A, P, V, ("project_version", "2.0"))
    out = edit(project, parameters={"P10Test": None})
    assert altium.calls[0][1]["records"] == ["REMOVE|P10Test"]
    assert any("PROJECT_VERSION" in w and "different values" in w for w in out["warnings"])
    altium.memory = None
    out = edit(project, parameters={"PROJECT_VERSION": "2.0", "None": None})
    assert out["success"] is True and file_parameters(project) == [A, ("PROJECT_VERSION", "2.0")]


def test_sections_that_are_not_numbered_through_are_left_alone(project: Path, altium: Altium) -> None:
    data = with_parameters(project, A, P, V)
    project.write_bytes(data.replace(b"[Parameter3]", b"[Parameter7]"))
    out = edit(project, parameters={"P10Test": None})
    assert altium.calls[0][1]["records"] == ["REMOVE|P10Test"]
    assert any("not numbered" in w for w in out["warnings"])


def test_nothing_is_erased_when_windows_would_change_other_text(
        project: Path, altium: Altium, monkeypatch: pytest.MonkeyPatch) -> None:
    # e.g. a file in ANSI where the code page is a multi-byte one
    data = with_parameters(project, A, P, V)
    real = parameter_sections.erase_section

    def damages(path: Path, section: str) -> None:
        real(path, section)
        path.write_bytes(path.read_bytes().replace("ö".encode(), b"?"))
    monkeypatch.setattr(parameter_sections, "erase_section", damages)
    out = edit(project, parameters={"P10Test": None})
    assert altium.calls[0][1]["records"] == ["REMOVE|P10Test"]
    assert any("other text" in w for w in out["warnings"])
    assert "ö".encode() in project.read_bytes() and data.count("ö".encode()) == 1


def test_a_failed_save_puts_the_erased_sections_back(project: Path, altium: Altium) -> None:
    before = with_parameters(project, A, P, V, V)
    altium.save_fails = True
    out = edit(project, parameters={"P10Test": None})
    assert out["success"] is False and project.read_bytes() == before
    assert "Altium did not save the project" in out["error"] and "put back" in out["error"]


def test_a_file_changed_otherwise_is_not_put_back(
        project: Path, altium: Altium, monkeypatch: pytest.MonkeyPatch) -> None:
    before = with_parameters(project, A, P, V)
    altium.save_fails = True
    also(altium, monkeypatch,
         lambda path: path.write_bytes(path.read_bytes().replace(b"Type128=2", b"Type128=1")))
    out = edit(project, parameters={"P10Test": None})
    assert out["success"] is False and "not put back" in out["error"]
    assert b"Type128=1" in project.read_bytes() and project.read_bytes() != before


def test_a_refusal_before_the_erase_says_nothing_of_it(project: Path, altium: Altium) -> None:
    before = with_parameters(project, A, P, V)
    altium.answer = {"success": False, "error": "unsaved changes"}
    out = edit(project, parameters={"P10Test": None})
    assert out["error"] == "unsaved changes" and project.read_bytes() == before


@pytest.mark.parametrize("parameters", [
    {"": "1"}, {" A": "1"}, {"A\nB": "1"}, {"A": "1\n2"}, {"A": "1 "}, {"A": True}, {"A": ["1"]},
    {"A": "1", "a": "2"}, ["A"], {3: "1"},
])
def test_refused_parameters_send_nothing(project: Path, altium: Altium, parameters) -> None:
    out = edit(project, parameters=parameters, check_modes={UNTERMINATED: "error"})
    assert out["success"] is False and out["errors"]
    assert altium.calls == []


def test_a_refusal_of_altium_is_passed_on(project: Path, altium: Altium) -> None:
    before = project.read_bytes()
    altium.answer = {"success": False, "error": "the project has unsaved changes in Altium"}
    out = edit(project, parameters={"A": "1"})
    assert out == {"success": False, "file_path": str(project),
                   "error": "the project has unsaved changes in Altium"}
    assert project.read_bytes() == before


def test_files_it_does_not_edit(project: Path, tmp_path: Path, altium: Altium) -> None:
    system = tmp_path / "S.PrjMbd"
    system.write_text("[Design]\n", encoding="utf-8")
    empty = tmp_path / "E.PrjHar"
    empty.write_text("", encoding="utf-8")
    for path in (system, empty, tmp_path / "Missing.PrjHar", tmp_path / "Missing.WirDoc"):
        assert edit(path, parameters={"A": "1"})["success"] is False, path.name
    assert edit(project)["success"] is False                    # nothing to change
    assert edit(project, parameters={}, check_modes={})["success"] is False
    os.chmod(project, stat.S_IREAD)
    try:
        assert "read-only" in json.dumps(edit(project, parameters={"A": "1"}))
    finally:
        os.chmod(project, stat.S_IWRITE)
    assert altium.calls == []


# --- document parameters -----------------------------------------------------


@pytest.fixture
def sheet(project: Path) -> Path:
    return write_wirdoc(project.with_name("Fixture_Main.WirDoc"), [
        *main_sheet(), {"RECORD": "41", "Name": "Revision", "Text": "A", "IsHidden": "T"},
        {"RECORD": "41", "Name": "Title", "Text": "*", "IsHidden": "T"}])


def test_document_parameters(sheet: Path, altium: Altium) -> None:
    out = edit(sheet, parameters={"revision": "B", "Title": "Main | é", "Revision2": None})
    assert altium.calls == [("edit_project_settings", {"file_path": str(sheet), "records": [
        "PARAM|revision|B|1", "PARAM|Title|Main %7C é|1", "REMOVE|Revision2||0"]})]
    assert out["success"] is True, out
    assert out["parameters"]["revision"] == {"from": "A", "to": "B"}
    assert out["parameters"]["Title"] == {"from": None, "to": "Main | é"}
    assert parse_wirdoc(sheet)["document_parameters"] == {"revision": "B", "Title": "Main | é"}


def test_a_document_parameter_not_saved_is_a_failure(sheet: Path, altium: Altium) -> None:
    altium.skip = "PARAM"
    out = edit(sheet, parameters={"Revision": "B"})
    assert out["success"] is False and "Revision" in out["not_written"][0]


def test_a_second_document_parameter_of_the_name_is_a_failure(sheet: Path, altium: Altium) -> None:
    async def appends(command: str, params: dict, **_) -> dict:
        write_wirdoc(sheet, [*extract_ole_records(sheet),
                             {"RECORD": "41", "Name": "Revision", "Text": "B"}])
        return altium.answer
    altium_call, main.altium_bridge.execute_command = main.altium_bridge.execute_command, appends
    try:
        out = edit(sheet, parameters={"Revision": "B"})
    finally:
        main.altium_bridge.execute_command = altium_call
    assert out["success"] is False
    assert out["not_written"] == ["parameter Revision: A, B in the saved file"]


def test_what_else_the_save_changed_in_a_document_is_said(
        sheet: Path, altium: Altium, monkeypatch: pytest.MonkeyPatch) -> None:
    def change(path: Path) -> None:
        records = [{**r, "Text": "X"} if r.get("Name") == "Revision" else r
                   for r in extract_ole_records(path)]
        write_wirdoc(path, [*records, {"RECORD": "41", "Name": "DrawnBy", "Text": "*"}])
    also(altium, monkeypatch, change)
    out = edit(sheet, parameters={"Title": "T"})
    assert out["success"] is True
    assert out["warnings"] == [
        "the save changed more than was asked: parameter Revision: A -> X"]


def test_the_script_is_told_how_many_the_file_has(sheet: Path, altium: Altium) -> None:
    write_wirdoc(sheet, [*extract_ole_records(sheet), {"RECORD": "41", "Name": "REVISION", "Text": "Z"}])
    out = edit(sheet, parameters={"Revision": "B"})
    assert altium.calls[0][1]["records"] == ["PARAM|Revision|B|2"]
    assert out["success"] is True and out["parameters"] == {"Revision": {"from": "A", "to": "B"}}


def test_a_document_parameter_can_be_emptied(sheet: Path, altium: Altium) -> None:
    out = edit(sheet, parameters={"Revision": "", "Title": None})
    assert out["success"] is True and out["parameters"] == {
        "Revision": {"from": "A", "to": None}, "Title": {"from": None, "to": None}}


def test_a_document_has_no_check_modes(sheet: Path, altium: Altium) -> None:
    out = edit(sheet, parameters={"A": "1"}, check_modes={UNTERMINATED: "error"})
    assert out["success"] is False and "project" in json.dumps(out["errors"])
    assert altium.calls == []


def test_a_sheet_that_a_save_would_damage_is_refused(sheet: Path, altium: Altium) -> None:
    write_wirdoc(sheet, [*main_sheet(), {"RECORD": "152", "UniqueID": "GEN1"}])
    out = edit(sheet, parameters={"A": "1"})
    assert out["success"] is False and "generic_component" in json.dumps(out)
    assert altium.calls == []


# --- the script ----------------------------------------------------------------


def body(name: str, unit: str = "other_utils.pas") -> str:
    source = (SCRIPTS / unit).read_text(encoding="utf-8")
    found = re.search(rf"^(?:function|procedure) {name}\(.*?^end;", source, re.M | re.S)
    assert found, name
    return found[0]


def in_order(text: str, *parts: str) -> None:
    at = -1
    for part in parts:
        at = text.find(part, at + 1)
        assert at >= 0, f"missing or out of order: {part}"


def test_the_script_looks_at_the_project_before_it_changes_it() -> None:
    in_order(body("P10EditProject"),
             "FindOpenProjectByPath(ProjectPath)",
             "DM_IsViewOnly",
             "if DocumentModified(ProjectDoc) then", "Exit;",
             # before the first change: a refusal after it must leave the project
             # marked, or the next call would save what it left
             "Project.DM_SetModified;",
             "Project.DM_SetErrorLevels(StrToInt(SpecField(Records[I], 1)), "
             "StrToInt(SpecField(Records[I], 2)))",
             "P10RemoveProjectParameter(Project, SpecField(Records[I], 1))",
             "Project.DM_AddParameter(SpecField(Records[I], 1), SpecField(Records[I], 2))",
             "if Stuck <> '' then", "Exit;",
             # Altium then writes the file itself: it sees no change from outside
             "NotErased := P10EraseSurplus(Project, Records);",
             "P10SaveProject(ProjectDoc)", '"not_erased": "\' + JSONEscapeString(NotErased)')
    # HAS and ERASE are no parameters to remove
    in_order(body("P10EditProject"), "else if (Kind = 'PARAM') or (Kind = 'REMOVE') then",
             "P10RemoveProjectParameter(")
    # one project file, and no document of it, is saved
    assert "OpenProject" not in body("P10EditProject").replace("FindOpenProjectByPath", "")
    in_order(body("P10SaveProject"), "Late.DoFileSave('')", "= 'True'",
             "not DocumentModified(ProjectDoc)")


def test_the_script_erases_only_what_altium_does_not_write_again() -> None:
    text = body("P10EraseSurplus")
    in_order(text, "First := 0;", "Last := 0;",
             "if Kind = 'HAS' then",
             "if P10ProjectParameterCount(Project, SpecField(Records[I], 1)) <> 1 then",
             "else if Kind = 'ERASE' then",
             "First := StrToInt(SpecField(Records[I], 1));", "Last := StrToInt(SpecField(Records[I], 2));",
             "if Last = 0 then", "Result := '';",
             "Exit;",
             "if (Result = '') and (Project.DM_ParameterCount <> First - 1) then",
             "if Result <> '' then", "Exit;",
             "IniFile := TIniFile.Create(Project.DM_ProjectFullPath);",
             "for I := Last downto First do", "IniFile.EraseSection('Parameter' + IntToStr(I));",
             "except", "Result :=", "IniFile.Free;")


def test_every_parameter_of_a_name_is_removed_in_a_bounded_loop() -> None:
    text = body("P10RemoveProjectParameter")
    in_order(text, ":= P10ProjectParameterCount(Project, PName) downto 1 do",
             "Project.DM_RemoveParameterByName(PName);",
             "Result := P10ProjectParameterCount(Project, PName) = 0;")
    assert "while" not in text and "repeat" not in text
    in_order(body("P10ProjectParameterCount"), "DM_ParameterCount - 1",
             "SameText(Project.DM_Parameters(I).DM_Name, PName)")


def test_the_script_looks_at_the_document_before_it_changes_it() -> None:
    text = body("P10EditDocument")
    in_order(text, "ServerDoc := FindOpenDocument(DocPath);",
             "if DocumentModified(ServerDoc) then", "Exit;",
             "FindProjectOfDocument(DocPath)", "DM_IsViewOnly",
             "Client.OpenDocument(SchDocumentKind(DocPath), DocPath)",
             "SchServer.GetSchDocumentByPath(DocPath)",
             "if Doc.ObjectId <> Expected then", "Exit;",
             "P10MissedParameter(Doc, Records)", "if Wrong <> '' then", "Exit;",
             "SchServer.ProcessControl.PreProcess(Doc, '');",
             "SchServer.ProcessControl.PostProcess(Doc, '');",
             "P10WrongParameter(Doc, Records)", "if Wrong <> '' then",
             "ServerDoc.Modified := True;", "unsaved change", "Exit;",
             "P1SaveDocument(ServerDoc)")
    assert "Expected := 79" in text and "Expected := 80" in text


def test_the_script_checks_the_parameters_before_and_after_the_change() -> None:
    # fewer than the file has: the search misses some, and adding would double them
    in_order(body("P10MissedParameter"), "for I := 0 to Records.Count - 1 do", "Found.Clear;",
             "P10DocumentParameters(Doc, SpecField(Records[I], 1), Found);",
             "if Found.Count < StrToInt(SpecField(Records[I], 3)) then",
             "Result := SpecField(Records[I], 1);")
    in_order(body("P10WrongParameter"), "for I := 0 to Records.Count - 1 do", "Found.Clear;",
             "P10DocumentParameters(Doc, SpecField(Records[I], 1), Found);",
             "Good := False;",
             "if SpecField(Records[I], 0) = 'REMOVE' then", "Good := Found.Count = 0",
             "else if Found.Count = 1 then", "Param := Found[0];", "PVal := SpecField(Records[I], 2);",
             "Good := (Param.Text = PVal) or ((PVal = '') and (Param.Text = '*'));",
             "if not Good then", "Result := SpecField(Records[I], 1);")


def test_only_parameters_of_the_document_itself_are_touched() -> None:
    in_order(body("P10DocumentParameters"),
             "SetState_IterationDepth(eIterateFirstLevel)", "MkSet(eParameter)",
             "Owner := Param.Container;", "Owner.ObjectId = Doc.ObjectId", "Found.Add(Param)",
             "SchIterator_Destroy")
    text = body("P10SetDocumentParameter")
    in_order(text, "P10DocumentParameters(Doc, PName, Found);", "SCHM_BeginModify",
             "Param.Text := PVal;", "SCHM_EndModify", "for I := 1 to Found.Count - 1 do",
             "RemoveSheetObject(Doc, Extra);")
    in_order(text, "SchObjectFactory(eParameter, eCreate_Default)", "Param.Name := PName;",
             "Param.Text := PVal;", "Param.IsHidden := True;", "Doc.AddSchObject(Param);",
             "SCHM_PrimitiveRegistration")
    in_order(body("P10RemoveDocumentParameter"), "P10DocumentParameters(Doc, PName, Found);",
             "RemoveSheetObject(Doc, Param);")


def test_the_command_is_wired_up() -> None:
    api = (SCRIPTS / "Altium_API.pas").read_text(encoding="utf-8")
    assert re.search(r"'edit_project_settings':\s+Result := P10EditSettingsCommand\(RequestData\);", api)
    assert "(CommandName = 'edit_project_settings')" in body("EnsureDocumentFocused")
    assert main._is_mutating("edit_project_settings")
    in_order(body("P10EditSettingsCommand"), "'\"file_path\"'", "'\"records\"'",
             "ReadJSONStringArray(RequestData, i, Records)")


def test_the_bundle_builds_and_the_units_stay_crlf() -> None:
    text = script_bundle.bundle_text(script_bundle.project_units(str(SCRIPTS / "Altium_API.PrjScr")))
    assert text.index("function P10EditSettingsCommand(") < text.index("procedure Run;")
    for unit in ("other_utils.pas", "Altium_API.pas"):
        data = (SCRIPTS / unit).read_bytes()
        assert data.count(b"\n") == data.count(b"\r\n"), unit
