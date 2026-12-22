"""altium_script_names.py: names registered in a script engine DLL (synthetic bytes, no Altium)."""

import importlib.util
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # conftest.py

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / ".agents/skills/altium-release-review/scripts/altium_script_names.py"
)
_spec = importlib.util.spec_from_file_location("altium_script_names", SCRIPT)
assert _spec and _spec.loader
sn = importlib.util.module_from_spec(_spec)
sys.modules["altium_script_names"] = sn
_spec.loader.exec_module(sn)

BASE = 0x400000
TEXT_RVA, TEXT_RAW = 0x1000, 0x400
DATA_RVA = 0x20000


def short(text: str) -> bytes:
    return bytes([len(text)]) + text.encode("latin-1")


class Builder:
    """A small 64-bit PE with .text and .data, laid out like Delphi's registration code."""

    def __init__(self) -> None:
        self.text = bytearray(16)
        self.data = bytearray(16)
        self.texts: dict[str, int] = {}

    def put(self, raw: bytes) -> int:
        """Append to .text; returns the address."""
        self.text += bytes(-len(self.text) % 8)
        at = BASE + TEXT_RVA + len(self.text)
        self.text += raw
        return at

    def literal(self, text: str) -> int:
        if text not in self.texts:
            head = b"\xb0\x04\x02\x00\xff\xff\xff\xff" + struct.pack("<I", len(text))
            self.texts[text] = self.put(head + text.encode("utf-16le") + b"\0\0") + len(head)
        return self.texts[text]

    def cell(self, address: int) -> int:
        return self.put(struct.pack("<Q", address))

    def interface(self, name: str, guid: bytes, parent: int = 0) -> int:
        raw = b"\x0f" + short(name) + struct.pack("<Q", parent and self.cell(parent))
        return self.put(raw + b"\x01" + guid + short("RT_Widget") + bytes(8))

    def method_type(self, params: list[tuple[int, str, str]], result: str = "") -> int:
        raw = b"\x08" + short("_T1") + bytes([bool(result), len(params)])
        raw += b"".join(bytes([flags]) + short(n) + short(t) for flags, n, t in params)
        return self.cell(self.put(raw + short(result) + bytes(16)))

    def code(self, *steps: tuple[bytes, int]) -> None:
        """Instructions with a RIP-relative operand, then a call."""
        self.put(b"")
        for op, target in steps:
            after = BASE + TEXT_RVA + len(self.text) + 7
            self.text += op + struct.pack("<i", target - after)
        self.text += b"\xe8\0\0\0\0" + b"\x90" * 8

    def method(self, guid: bytes, name: str, signature: int) -> None:
        self.code((b"\x48\x8d\x0d", self.put(guid)), (b"\x48\x8d\x15", self.literal(name)),
                  (b"\x4c\x8b\x05", signature))

    def dll(self) -> bytes:
        text = bytes(self.text)
        raw_data = TEXT_RAW + len(text)
        head = bytearray(TEXT_RAW)
        head[:2] = b"MZ"
        struct.pack_into("<I", head, 0x3C, 0x80)
        head[0x80:0x84] = b"PE\0\0"
        struct.pack_into("<HH12xH", head, 0x84, 0x8664, 2, 0xF0)
        struct.pack_into("<H", head, 0x98, 0x20B)
        struct.pack_into("<Q", head, 0x98 + 24, BASE)
        for i, (name, rva, raw, size) in enumerate(
            ((b".text", TEXT_RVA, TEXT_RAW, len(text)), (b".data", DATA_RVA, raw_data, len(self.data)))
        ):
            at = 0x98 + 0xF0 + 40 * i
            head[at : at + len(name)] = name
            struct.pack_into("<4I", head, at + 8, size, rva, size, raw)
        version = struct.pack("<4I", 0xFEEF04BD, 0x10000, 27 << 16 | 1, 2 << 16 | 3)
        return bytes(head) + text + bytes(self.data) + version


def widget_dll(extra: str = "") -> bytes:
    b = Builder()
    base_guid, wire_guid = bytes(range(1, 17)), bytes(range(101, 117))
    parent = b.interface("IWidget", base_guid)
    b.interface("IWidgetWire", wire_guid, parent)
    b.method(base_guid, "GetState_Name", b.method_type([], "WideString"))
    b.method(wire_guid, "SetState_Size", b.method_type([(0, "AValue", "Integer"), (1, "ADone", "Boolean")]))
    if extra:
        b.method(wire_guid, extra, b.method_type([]))
    b.code(  # property: name, getter, setter, type
        (b"\x48\x8d\x0d", b.put(wire_guid)),
        (b"\x48\x8d\x15", b.literal("Color")),
        (b"\x4c\x8d\x05", b.literal("GetState_Color")),
        (b"\x4c\x8d\x0d", b.literal("SetState_Color")),
        (b"\x48\x8d\x05", b.literal("TColor")),
    )
    b.code(  # indexed property: name, number of indexes, getter, type
        (b"\x48\x8d\x0d", b.put(wire_guid)),
        (b"\x48\x8d\x15", b.literal("Pins")),
        (b"\x41\xc7\xc0", BASE + TEXT_RVA),
        (b"\x48\x8d\x05", b.literal("GetState_Pin")),
        (b"\x48\x8d\x05", b.literal("IWidgetPin")),
    )
    vmt = b.put(bytes(0x90)) + 0x88  # class reference: the name is at -0x88
    offset = vmt - 0x88 - BASE - TEXT_RVA
    struct.pack_into("<Q", b.text, offset, b.put(short("TWidgetList")))
    b.code((b"\x48\x8b\x0d", b.cell(vmt)), (b"\x48\x8d\x15", b.literal("AddWidget")),
           (b"\x4c\x8b\x05", b.method_type([(0, "S", "string")], "Integer")))
    b.literal("OnlyAMessage")
    kind = b.cell(b.put(b"\x01" + short("Integer")))
    b.put(struct.pack("<QQ", kind, 4) + b"\x02" + short("vx") + b"\x02\0")
    b.put(struct.pack("<QQQQiiH", kind, 1, 1, 1, -(2**31), 0, 3) + short("FilterIndex"))
    b.data += struct.pack("<QQ", b.literal("WidgetServer"), b.literal("eWidgetRed"))
    return b.dll()


@pytest.fixture
def dump() -> dict:
    return sn.scan(widget_dll())


@pytest.fixture
def names(dump: dict) -> object:
    return sn.Names(dump)


def test_member_owner_and_signature(dump):
    found = {(e["owner"], e["name"], e["kind"], e["type"]) for e in dump["members"]}
    assert found == {
        ("IWidget", "GetState_Name", "method", "(): WideString"),
        ("IWidgetWire", "SetState_Size", "method", "(AValue: Integer; var ADone: Boolean)"),
        ("IWidgetWire", "Color", "property", "TColor"),
        ("IWidgetWire", "GetState_Color", "accessor", "TColor"),
        ("IWidgetWire", "SetState_Color", "accessor", "TColor"),
        ("IWidgetWire", "Pins", "property", "[] IWidgetPin"),
        ("IWidgetWire", "GetState_Pin", "accessor", "[] IWidgetPin"),
        ("TWidgetList", "AddWidget", "method", "(S: string): Integer"),
    }
    assert list(dump["globals"]) == ["WidgetServer", "eWidgetRed"]
    assert dump["parents"] == {"IWidgetWire": "IWidget"}
    assert dump["version"] == "27.1.2.3"


def test_offset_points_at_the_name(dump):
    data = widget_dll()
    at = next(e["at"] for e in dump["members"] if e["name"] == "SetState_Size")
    assert data[at:].startswith("SetState_Size".encode("utf-16le"))


@pytest.mark.parametrize(
    ("name", "state", "text"),
    [
        ("setstate_size", "registered", "IWidgetWire.SetState_Size(AValue"),
        ("IWidgetWire.GetState_Name", "registered", "IWidget.GetState_Name"),  # inherited
        ("IWidget.SetState_Size", "ABSENT", "registered for IWidgetWire"),
        ("INothing.SetState_Size", "ABSENT", "unknown owner"),
        ("WidgetServer", "registered", "name table"),
        ("IWidgetWire", "interface", "IWidgetWire > IWidget; 6 own members: Color, GetState_Color"),
        ("vx", "type information", "record field"),
        ("FilterIndex", "type information", "published property"),
        ("OnlyAMessage", "ABSENT", "only a text"),
        ("SetState_Missing", "ABSENT", "no such name"),
    ],
)
def test_check(names, name, state, text):
    found, lines = names.check(name)
    assert found == state
    assert text in "\n".join(lines)


PASCAL = """\
unit Demo;
{ Wire.InAComment } (* Wire.InAnother *)
const LIMIT = 3;
var Wire: IWidgetWire;
procedure Paint(Item: IWidgetWire);
begin
    // Wire.InALineComment
    Wire.SetState_Size(1.5, Ok);
    Wire.Text := 'Wire.InAString';
    Seg.vx := LIMIT + $FF;
    WidgetServer.GetState_Name.Other;
    Mystery(Wire);
end;
end.
"""


def test_used_lists_unregistered_members(names, tmp_path):
    (tmp_path / "demo.pas").write_text(PASCAL, encoding="utf-8")
    count, missing, typed, unplaced = sn.used(names, tmp_path)
    assert count == 5
    assert missing == {"text": "Text  demo.pas:9", "other": "Other  demo.pas:11"}
    assert typed == {"vx": "vx  demo.pas:10"}
    assert {"mystery", "seg", "ok"} <= set(unplaced)
    assert not {"limit", "wire", "paint", "item", "widgetserver", "ff"} & set(unplaced)


def test_used_exit_code_and_ignore(tmp_path, capsys):
    dll = tmp_path / "engine.dll"
    dll.write_bytes(widget_dll())
    source = tmp_path / "demo.pas"
    source.write_text(PASCAL, encoding="utf-8")
    assert sn.main(["used", str(dll), str(source)]) == 1
    assert "NOT REGISTERED  Text  demo.pas:9" in capsys.readouterr().out
    assert sn.main(["used", str(dll), str(source), "--ignore", "TEXT", "--ignore", "Other"]) == 0


def test_dump_and_diff(tmp_path, capsys):
    install = tmp_path / "install"
    (install / "System").mkdir(parents=True)
    (install / "System/ScriptingSystem.dll").write_bytes(widget_dll("SetState_New"))
    old = tmp_path / "old.dll"
    old.write_bytes(widget_dll())
    out = tmp_path / "old.json"
    assert sn.main(["dump", str(old), str(out)]) == 0
    assert sn.load(out) == sn.load(old)
    capsys.readouterr()
    assert sn.main(["diff", str(out), str(install)]) == 0
    assert capsys.readouterr().out.splitlines()[1:] == ["+ IWidgetWire.SetState_New ()"]
    assert sn.main(["diff", str(out), str(old)]) == 0
    assert "no difference" in capsys.readouterr().out


def test_check_exit_codes_and_bad_sources(tmp_path, capsys):
    dll = tmp_path / "engine.dll"
    dll.write_bytes(widget_dll())
    assert sn.main(["check", str(dll), "Color", "IWidget"]) == 0
    assert sn.main(["check", str(dll), "Color", "Nope"]) == 1
    dll.write_bytes(b"MZ" + bytes(100))
    assert sn.main(["check", str(dll), "Color"]) == 2
    assert sn.main(["check", str(tmp_path / "none"), "Color"]) == 2
    dll.write_bytes(Builder().dll())  # nothing registered: a changed format, not "all absent"
    assert sn.main(["check", str(dll), "Color"]) == 2
    assert "storage format" in capsys.readouterr().err
