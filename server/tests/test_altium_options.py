"""altium_options.py: inventory of Altium's option gates (synthetic sources, no Altium)."""

import copy
import importlib.util
import re
import sys
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / ".agents/skills/altium-release-review/scripts/altium_options.py"
)
_spec = importlib.util.spec_from_file_location("altium_options", SCRIPT)
assert _spec and _spec.loader
ao = importlib.util.module_from_spec(_spec)
sys.modules["altium_options"] = ao
_spec.loader.exec_module(ao)

DEFINITIONS = """\
\tpublic override void DefineFeatures()
\t{
\t\tbase.ServerName = "WidgetServer";
\t\tDefineFeature("Widget.Public", TStateOfFeature.fsPublic, true, "Shown, \\"quoted\\".", string.Empty);
\t\tDefineFeature("Widget.Beta", TStateOfFeature.fsClosedBeta, false, true, "Hidden (a, b).", "");
\t\tDefineFeature("Widget.Count", TStateOfFeature.fsOpenBeta, 3, "How many.", string.Empty);
\t\tDefineFeature("Widget.Path", TStateOfFeature.fsPublic, string.Empty, "Where.", string.Empty);
\t\tif (flag)
\t\t{
\t\t\tDefineFeature("Widget.Maybe", TStateOfFeature.fsInDev, false, "Sometimes.", string.Empty);
\t\t}
\t}
"""
READER = """\
\tprivate void Command_GetState_PlaceWidget(IServerDocumentView view, ref bool enabled, ref bool visible)
\t{
\t\tvisible = (enabled = Helper.IsWidgetOn());
\t}

\tpublic bool IsWidgetOn()
\t{
\t\treturn options.OptionExists("Widget.Beta") && options.ReadBoolean("Widget.Beta", false)
\t\t\t|| options.OptionExists("Widget.Forgotten")
\t\t\t|| client.IsTechnologySetSupported("Widget_Licence") || features.WidgetPlus();
\t}
"""
RCS = """\
// PL Commented Command='Srv:No' Caption='No' End
PL PlaceWidget Command='Srv:PlaceWidget' Caption='&Widget' Params='Kind=1' End
PL PlaceOther
    Command = 'Srv:PlaceOther'
    Caption = 'Other'
End
Tree MNMenu Caption='&Place' TopLevel=True
    Tree MNParts Caption='Parts'
        Link A PLID='PlaceWidget' End
        Separator B End
    End
    Link C PLID='PlaceOther' End
End
"""


def test_split_args_ignores_commas_in_strings_and_calls():
    assert ao.split_args('"a, b", f(1, 2), description: "c)") + g(3)') == ['"a, b"', "f(1, 2)", '"c)"']


@pytest.mark.parametrize(
    ("source", "value"),
    [("true", True), ('"a\\"b"', 'a"b'), ("string.Empty", ""), ("3", 3), ("0.5", 0.5), ("X.Y", "X.Y")],
)
def test_literal(source, value):
    assert ao.literal(source) == value


def test_parse_definitions():
    options = ao.parse_definitions(DEFINITIONS, "Options.cs")
    assert {k: (o["state"], o["default"], o["beta_default"]) for k, o in options.items()} == {
        "Widget.Public": ("fsPublic", True, True),
        "Widget.Beta": ("fsClosedBeta", False, True),
        "Widget.Count": ("fsOpenBeta", 3, 3),
        "Widget.Path": ("fsPublic", "", ""),
        "Widget.Maybe": ("fsInDev", False, False),
    }
    assert options["Widget.Public"]["description"] == 'Shown, "quoted".'
    assert options["Widget.Beta"]["description"] == "Hidden (a, b)."
    assert options["Widget.Path"]["description"] == "Where."
    assert options["Widget.Beta"]["defined"] == "Options.cs:5"
    assert options["Widget.Beta"]["server"] == "WidgetServer"
    assert [k for k, o in options.items() if o["conditional"]] == ["Widget.Maybe"]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    files = {
        "Sample.Options/Options.cs": DEFINITIONS,
        "Sample.Editor/Reader.cs": READER,
        "Sample.Editor/RT_ProductFeatureInterfaces/ISampleFeatures.cs":
            "public interface ISampleFeatures\n{\n\tbool WidgetPlus();\n}\n",
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def test_scan_tree_finds_readers_licences_and_features(tree: Path):
    found = ao.scan_tree(tree)
    reader = "Sample.Editor/Reader.cs"
    assert found["options"]["Widget.Beta"]["read"] == [f"{reader}:8", f"{reader}:8"]
    assert found["options"]["Widget.Public"]["read"] == []
    assert list(found["undeclared"]) == ["Widget.Forgotten"]
    assert found["licences"]["Widget_Licence"]["read"] == [f"{reader}:10"]
    assert found["features"]["ISampleFeatures.WidgetPlus"]["callers"] == [f"{reader}:10"]
    assert found["states"]["placewidget"] == [
        {"at": f"{reader}:1", "visible": ["visible = (enabled = Helper.IsWidgetOn());"]}
    ]


def test_scan_native_known_names_and_option_like_strings():
    wide = "Widget.Beta".encode("utf-16-le")
    data = b"\0\0\0\0" + wide + b"\0\0\0\0" + "Widget.New".encode("utf-16-le") + b"\0\0\0\0"
    data += "Gadget.New".encode("utf-16-le") + b"\0\0\0\0Widget.Beta\0"
    found = ao.scan_native(data, {"Widget.Beta"}, {"Widget"})
    assert found == {
        "Widget.Beta": ["utf16 0x4", f"ansi {data.rindex(b'Widget.Beta'):#x}"],
        "Widget.New": [f"utf16 {4 + len(wide) + 4:#x}"],
    }


def test_parse_rcs_launchers_and_menu_paths():
    launchers, links = ao.parse_rcs(RCS, "sample.rcs")
    assert set(launchers) == {"placewidget", "placeother"}
    assert launchers["placewidget"] == {
        "id": "PlaceWidget", "command": "Srv:PlaceWidget", "caption": "Widget",
        "params": "Kind=1", "at": "sample.rcs:2",
    }
    assert launchers["placeother"]["command"] == "Srv:PlaceOther"
    assert links == [
        {"plid": "placewidget", "menu": "Place > Parts", "at": "sample.rcs:9"},
        {"plid": "placeother", "menu": "Place", "at": "sample.rcs:12"},
    ]


def test_commands_keep_the_matching_menus(tmp_path: Path):
    (tmp_path / "sample.rcs").write_text(RCS, encoding="cp1252")
    (tmp_path / "widget.rcs").write_text(
        "Tree MNX Caption='Edit'\nLink D PLID='PlaceOther' End\nEnd\n", encoding="cp1252"
    )
    found = ao.commands(tmp_path, re.compile("widget", re.I), {"placewidget": [{"at": "x", "visible": ["v"]}]})
    # a name match keeps every menu when none matches; a match by menu keeps that menu only
    assert found["PlaceWidget"]["menus"] == ["Place > Parts (sample.rcs:9)"]
    assert found["PlaceWidget"]["state"] == [{"at": "x", "visible": ["v"]}]
    assert found["PlaceOther"]["menus"] == ["Edit (widget.rcs:2)"]


def test_document_kinds_use_the_name_of_the_kind_not_of_its_bars(tmp_path: Path):
    (tmp_path / "sample.ins").write_text(
        "ClientInsFile 1.0\nServer\n    EditorName = 'Sample'\n"
        "    EditorWindowKind\n        Name = 'WidgetDoc'\n        NewWindowExtention = 'Wid'\n"
        "        WindowKindDescription = 'Widget Document'\n"
        "        EditorBar\n            Name = 'MNWidgetPopup'\n        End\n    End\nEnd\n",
        encoding="cp1252",
    )
    assert ao.document_kinds(tmp_path) == {
        "WidgetDoc": {"extension": "Wid", "description": "Widget Document", "ins": "sample.ins"}
    }


def inventory() -> dict:
    options = ao.parse_definitions(DEFINITIONS, "Options.cs")
    command = {
        "id": "PlaceWidget", "command": "Srv:PlaceWidget", "caption": "Widget", "params": "",
        "at": "sample.rcs:2", "menus": ["Place (sample.rcs:9)"],
        "state": [{"at": "Reader.cs:1", "visible": ["visible = false;"]}],
    }
    return {
        "version": "1.0", "filter": "widget", "assemblies": ["A"], "binaries": [], "options": options,
        "undeclared": {}, "features": {}, "licences": {}, "kinds": {}, "commands": {"PlaceWidget": command},
    }


def test_diff_reports_a_new_gate_and_ignores_moved_code():
    old, new = inventory(), inventory()
    beta = new["options"]["Widget.Beta"]
    beta.update(state="fsPublic", defined="Options.cs:99", read=["Reader.cs:77"])
    new["options"]["Widget.New"] = copy.deepcopy(beta)
    del new["options"]["Widget.Count"]
    command = new["commands"]["PlaceWidget"]
    command.update(at="sample.rcs:50", menus=["Place (sample.rcs:90)"])
    command["state"] = [{"at": "Reader.cs:5", "visible": ["visible = true;"]}]
    lines = ao.diff(old, new).splitlines()
    assert "ADDED    Widget.New  fsPublic" in lines
    assert "REMOVED  Widget.Count" in lines
    assert "CHANGED  Widget.Beta  state: 'fsClosedBeta' -> 'fsPublic'" in lines
    assert "CHANGED  PlaceWidget  visible: [['visible = false;']] -> [['visible = true;']]" in lines
    assert not any(line.startswith("WARNING") for line in lines)


def test_diff_of_equal_inventories_is_empty_and_warns_on_other_scope():
    assert ao.diff(inventory(), inventory()) == "1.0 -> 1.0\n"
    other = {**inventory(), "filter": ".", "assemblies": ["A", "B"]}
    assert ao.diff(inventory(), other).count("WARNING") == 2


def test_report_names_the_gate():
    text = ao.as_text(inventory())
    assert "Widget.Beta  [fsClosedBeta]  default False, in the beta programme True" in text
    assert "beta programme only: hidden, stored value ignored" in text
