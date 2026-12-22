"""The script side of the termination lengths and layout styles, read as text: it
runs in Altium only, where an unknown name or a wrong field stops or spoils an edit."""

import re
import unittest
from pathlib import Path

from harness_layout import COVERING_STYLE

SCRIPTS = Path(__file__).resolve().parents[1] / "AltiumScript"

# Members the new code uses, each registered in Altium 26.12 for the interface it is
# used on (altium_script_names.py check "<Altium>" Interface.Member)
REGISTERED = {
    # ISch_BasicContainer, ISch_Iterator
    "SchIterator_Create", "SchIterator_Destroy", "AddFilter_ObjectSet", "FirstSchObject",
    "NextSchObject",
    # ISch_GraphicalObject, ISch_Pin, the harness pin, ISch_HarnessNoConnect
    "ObjectId", "Location", "X", "Y", "GraphicallyInvalidate", "I_ObjectAddress", "Designator",
    "GetCount", "GetItem", "Text",
    # ISch_HarnessLayoutCovering, ISch_HarnessLayoutLabel
    "SetState_AreaColor", "SetState_Color", "SetState_BorderSize", "SetState_Transparent",
    "SetState_ComponentKind",
    # ISch_Document, ISch_HarnessDocument, the server
    "SetState_LengthUnit", "SetState_UseCustomSheet", "SheetStyle", "RobotManager", "SendMessage",
    "Add",  # TStringList
}
WORDS = set("""and begin break do downto else end exit false for function if nil not or procedure
    repeat result then to true until var while integer string boolean""".split())
KNOWN = {"mkset", "epin", "strtoint", "coordtomils", "pinonpart", "schserver", "c_broadcast",
         "c_noeventdata", "schm_beginmodify", "schm_endmodify", "isch_basiccontainer",
         "isch_graphicalobject", "isch_iterator", "isch_document"}


def code(unit):
    """The unit without comments, its strings kept."""
    text = (SCRIPTS / unit).read_bytes().decode("latin-1").replace("\r\n", "\n")
    return re.sub(r"('[^'\n]*')|//[^\n]*", lambda m: m[1] or "", text)


def flat(text):
    return re.sub(r"\s+", " ", text).strip()


WIRING, LAYOUT = code("harness_wiring.pas"), code("harness_layout.pas")


def routine(text, name):
    start = re.search(rf"^(?:function|procedure) {name}\b", text, re.M).start()
    return text[start:text.index("\nend;", start) + 5]


def branch(text, kind):
    """The begin ... end block of a record kind."""
    start = text.index("begin", text.index(f"(Kind = '{kind}')"))
    depth = 0
    for m in re.finditer(r"'[^'\n]*'|\b(begin|end)\b", text[start:]):
        depth += {"begin": 1, "end": -1}.get(m[1], 0)
        if depth == 0 and m[1]:
            return text[start:start + m.end()]
    raise AssertionError(f"{kind}: no end")


ROUTINES = {n: routine(WIRING, n) for n in ("P11SetLength", "P11SetCavityLength", "P11FindNoConnectAt")}
BRANCHES = {"P11LENGTH": (WIRING, "ExecuteAddHarnessWiring"),
            **{k: (LAYOUT, "ExecuteEditHarnessLayout") for k in ("P11COVSTYLE", "P11LABELKIND", "P11DOC")}}
BLOCKS = ROUTINES | {k: branch(t, k) for k, (t, _) in BRANCHES.items()}


class Names(unittest.TestCase):
    def test_members_are_registered_ones(self):
        for name, text in BLOCKS.items():
            used = set(re.findall(r"\.(\w+)", re.sub(r"'[^'\n]*'", "", text)))
            self.assertEqual(used - REGISTERED, set(), name)

    def test_every_name_is_declared(self):
        for name, text in BLOCKS.items():
            unit, main = BRANCHES.get(name, (WIRING, name))
            head = routine(unit, main)
            head = head[:re.search(r"^begin", head, re.M).start()]
            declared = {w.lower() for w in re.findall(r"\w+", head)}
            defined = {w.lower() for w in re.findall(r"^(?:function|procedure) (\w+)", unit + WIRING, re.M)}
            bare = re.sub(r"'[^'\n]*'", "", text)
            used = {w.lower() for w in re.findall(r"(?<![\w.])[A-Za-z_]\w*", bare)}
            self.assertEqual(used - declared - defined - WORDS - KNOWN, set(), name)

    def test_blocks_are_closed(self):
        for name, text in ROUTINES.items():
            bare = re.sub(r"'[^'\n]*'", "", text)
            count = [len(re.findall(rf"\b{w}\b", bare)) for w in ("begin", "end")]
            self.assertEqual(count[0], count[1], name)
        for unit in (WIRING, LAYOUT):  # a missing end elsewhere shows in the whole unit
            bare = re.sub(r"'[^'\n]*'", "", unit)
            opened = len(re.findall(r"\b(?:begin|try|case)\b", bare))
            self.assertEqual(opened, len(re.findall(r"\bend\b(?!\.)", bare)))
            self.assertEqual(bare.count("("), bare.count(")"))


class Lengths(unittest.TestCase):
    def test_an_empty_value_removes_and_any_other_is_set(self):
        self.assertIn("if (PVal = '') then RemoveSchParameter(Owner, PName) "
                      "else UpsertSchParameter(Owner, PName, PVal);", flat(ROUTINES["P11SetLength"]))

    def test_a_pin_keeps_no_length_beside_a_crimp(self):
        text = flat(ROUTINES["P11SetCavityLength"])
        self.assertIn(
            "PinVal := PVal; for k := 0 to Pin.GetCount(0) - 1 do begin Crimp := Pin.GetItem(0, k); "
            "if (Crimp <> nil) then begin P11SetLength(Crimp, PName, PVal); PinVal := ''; end; end; "
            "P11SetLength(Pin, PName, PinVal); end;", text)
        self.assertIn("if (Pin.Designator = PinDes) and PinOnPart(Conn, Pin) then Break;", text)
        self.assertIn("if (Pin = nil) then Exit; Result := True;", text)

    def test_the_new_no_connect_is_found_by_place_and_name(self):
        text = flat(ROUTINES["P11FindNoConnectAt"])
        self.assertIn("MkSet(94)", text)
        self.assertIn("if (CoordToMils(Obj.Location.X) = X) and (CoordToMils(Obj.Location.Y) = Y) then "
                      "if (Obj.Text = NcName) then Result := Obj;", text)

    def test_fields_of_each_record_form(self):
        """As harness_termination writes them: value last, parameter before it."""
        cavity, uid, placed = re.split(r"else if \(SpecField\(Rec, 1\) = 'NCUID'\) then|\belse begin RX1",
                                       flat(BLOCKS["P11LENGTH"]))
        self.assertIn("if (SpecField(Rec, 1) = 'CAVITY') then begin ConnDes := SpecField(Rec, 2); "
                      "PName := SpecField(Rec, 3); Obj := FindComponentWithPin(TargetDoc, ConnDes, PName); "
                      "if (Obj = nil) then Misses.Add(", cavity)
        self.assertIn("else if not P11SetCavityLength(Obj, PName, SpecField(Rec, 4), SpecField(Rec, 5)) "
                      "then Misses.Add(", cavity)
        self.assertIn("Obj := FindHarnessObjectByUid(TargetDoc, SpecField(Rec, 2)); if (Obj <> nil) then "
                      "if (Obj.ObjectId <> 94) then Obj := nil; if (Obj = nil) then Misses.Add(", uid)
        self.assertIn("else P11SetLength(Obj, SpecField(Rec, 3), SpecField(Rec, 4));", uid)
        self.assertIn(" := StrToInt(SpecField(Rec, 2)); RY1 := StrToInt(SpecField(Rec, 3)); "
                      "PName := SpecField(Rec, 4); Obj := P11FindNoConnectAt(TargetDoc, RX1, RY1, PName); "
                      "if (Obj = nil) then Misses.Add(", placed)
        self.assertIn("else P11SetLength(Obj, SpecField(Rec, 5), SpecField(Rec, 6));", placed)


class Styles(unittest.TestCase):
    MEMBERS = {"fill_color": "AreaColor", "border_color": "Color", "border": "BorderSize",
               "transparent": "Transparent", "component_kind": "ComponentKind"}

    def test_fields_of_a_covering(self):
        """In the order COVERING_STYLE writes them, from field 2 on."""
        text = flat(BLOCKS["P11COVSTYLE"])
        for field, name in enumerate(COVERING_STYLE, start=2):
            member = self.MEMBERS[name]
            if name == "transparent":
                lines = [f"if (SpecField(Rec, {field}) = '{v}') then Obj.SetState_{member}({b});"
                         for v, b in (("1", "True"), ("0", "False"))]
            else:
                lines = [f"if (SpecField(Rec, {field}) <> '') then "
                         f"Obj.SetState_{member}(StrToInt(SpecField(Rec, {field})));"]
            for line in lines:
                self.assertIn(line, text)
        self.assertEqual(text.count("SetState_"), len(COVERING_STYLE) + 1)

    def test_type_checks(self):
        for kind, object_id in (("P11COVSTYLE", 104), ("P11LABELKIND", 84)):
            self.assertIn(
                "Obj := FindLayoutObject(Doc, SpecField(Rec, 1)); if (Obj <> nil) then "
                f"if (Obj.ObjectId <> {object_id}) then Obj := nil; if (Obj = nil) then Misses.Add(",
                flat(BLOCKS[kind]))

    def test_label_and_document_fields(self):
        self.assertIn("else Obj.SetState_ComponentKind(StrToInt(SpecField(Rec, 2)));",
                      flat(BLOCKS["P11LABELKIND"]))
        self.assertIn(
            "SCHM_BeginModify, c_NoEventData); "
            "if (SpecField(Rec, 1) <> '') then Doc.SetState_LengthUnit(StrToInt(SpecField(Rec, 1))); "
            "if (SpecField(Rec, 3) = '1') then Doc.SetState_UseCustomSheet(False); "
            "if (SpecField(Rec, 2) <> '') then Doc.SheetStyle := StrToInt(SpecField(Rec, 2)); "
            "SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast, SCHM_EndModify, ",
            flat(BLOCKS["P11DOC"]))


if __name__ == "__main__":
    unittest.main()
