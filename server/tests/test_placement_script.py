"""The script side of taps, turned connectors, component types, twists, shields and
cables, and the length unit, read as text: it runs in Altium only (see test_termination_style_script)."""

import re
import unittest

import script_bundle
from test_termination_style_script import KNOWN, REGISTERED, SCRIPTS, WIRING, WORDS, branch, flat, routine

# Registered in Altium 26.12 for the interface each is used on (altium_script_names.py)
PLACEMENT = {
    # ISch_HarnessSplice, ISch_Label
    "SetState_Style", "Orientation", "RegisterSchObjectInContainer", "SchObjectFactory",
    # ISch_Component
    "IsMirrored", "Mirror", "ComponentKind", "MoveByXY",
    # ISch_LibraryComponent, which a twist, a shield and a cable are
    "DesignItemId", "SourceLibraryName",
    # ISch_HarnessShield, ISch_HarnessCable (not ISch_HarnessTwist)
    "SetState_ComponentKind",
    "Comment",  # ISch_HarnessCable (not ISch_HarnessShield, ISch_HarnessTwist)
    "Corner",  # ISch_Rectangle, which the three are
    "Style",  # ISch_HarnessShield
    "Count", "Free",  # TList
}
NAMES = {"ecreate_default", "lowercase", "point", "milstocoord", "schm_primitiveregistration", "isch_component", "ansiuppercase"}

ROUTINES = {n: routine(WIRING, n)
            for n in ("P11FindConnector", "P11PlaceTap", "P11TurnConnector", "P11SetConnectorKind", "P11SetAreaData",
                      "P11FindArea")}
BRANCHES = {k: branch(WIRING, k) for k in ("P11TAP", "P11TURN", "P11CONNKIND", "P11AREA", "P11PICK", "P11COMMENT",
                                           "P11DOC", "CABLE")}
BEGIN = "SchServer.RobotManager.SendMessage({0}.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);"
END = BEGIN.replace("SCHM_BeginModify", "SCHM_EndModify")


class Names(unittest.TestCase):
    def test_members_are_registered_ones(self):
        for name, text in {**ROUTINES, **BRANCHES}.items():
            used = set(re.findall(r"\.(\w+)", re.sub(r"'[^'\n]*'", "", text)))
            self.assertEqual(used - REGISTERED - PLACEMENT, set(), name)

    def test_every_name_is_declared(self):
        defined = {w.lower() for w in re.findall(r"^(?:function|procedure) (\w+)", WIRING, re.M)}
        for name, text in {**ROUTINES, **BRANCHES}.items():
            head = routine(WIRING, name if name in ROUTINES else "ExecuteAddHarnessWiring")
            head = head[:re.search(r"^begin", head, re.M).start()]
            declared = {w.lower() for w in re.findall(r"\w+", head)}
            used = {w.lower() for w in re.findall(r"(?<![\w.])[A-Za-z_]\w*", re.sub(r"'[^'\n]*'", "", text))}
            self.assertEqual(used - declared - defined - WORDS - KNOWN - NAMES, set(), name)

    def test_routines_stand_above_their_callers(self):
        for name in ROUTINES:
            self.assertLess(WIRING.index(f" {name}("), WIRING.index("function ExecuteAddHarnessWiring"))

    def test_the_bundle_builds(self):
        text = script_bundle.bundle_text(script_bundle.project_units(SCRIPTS / "Altium_API.PrjScr"))
        for name in ROUTINES:
            self.assertEqual(len(re.findall(rf"^(?:function|procedure) {name}\b", text, re.M)), 1)


class Steps(unittest.TestCase):
    def test_a_tap_is_made_as_it_was_proven(self):
        text = flat(ROUTINES["P11PlaceTap"])
        steps = [
            "Obj := SchServer.SchObjectFactory(83, 1);",
            "X := StrToInt(SpecField(Rec, 2)); Y := StrToInt(SpecField(Rec, 3));",
            "Obj.SetState_Style(1);",
            "Obj.Orientation := StrToInt(SpecField(Rec, 4));",
            "Obj.Location := Point(MilsToCoord(X), MilsToCoord(Y));",
            "Obj.Designator.Text := SpecField(Rec, 1);",
            "Doc.RegisterSchObjectInContainer(Obj);",
            "SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast, "
            "SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);",
            "Result := True;",
        ]
        self.assertEqual(sorted(steps, key=text.index), steps)

    def test_a_tap_always_reloads_the_sheet(self):
        self.assertIn("if P11PlaceTap(TargetDoc, Rec) then begin GeoChanged := True; ForceReload := True; end "
                      "else Misses.Add(", flat(BRANCHES["P11TAP"]))
        main = flat(routine(WIRING, "ExecuteAddHarnessWiring"))
        self.assertIn("if Saved and GeoChanged and", main)
        self.assertIn("if (Obj <> nil) or ForceReload then begin TargetDoc := nil; "
                      "Client.CloseDocument(ServerDoc);", main)

    def test_a_connector_is_turned_then_flipped_only_when_it_is_not_so_yet(self):
        text = flat(ROUTINES["P11TurnConnector"])
        self.assertIn(
            BEGIN.format("Conn") + " if (Orient <> '') then Conn.Orientation := StrToInt(Orient); "
            "if (Flip <> '') then if ((Flip = '1') <> Conn.IsMirrored) then Conn.Mirror(Conn.Location); "
            + END.format("Conn"), text)
        self.assertNotIn("IsMirrored :=", text)  # only the flag, not the pins

    def test_only_a_harness_connector_is_found(self):
        """Never a schematic part of the same name; by unique id when there is one."""
        text = flat(ROUTINES["P11FindConnector"])
        self.assertIn("if (Uid <> '') then begin Obj := FindHarnessObjectByUid(Doc, Uid); if (Obj <> nil) then "
                      "if (Obj.ObjectId = 81) then Result := Obj; Exit; end; if (Des = '') then Exit;", text)
        self.assertIn("Iter.AddFilter_ObjectSet(MkSet(81));", text)
        for kind in ("P11TURN", "P11CONNKIND"):
            self.assertNotIn("FindPlaced", BRANCHES[kind])

    def test_the_connector_is_moved_and_turned_by_its_unique_id(self):
        text = flat(BRANCHES["P11TURN"])
        steps = [
            "Obj := P11FindConnector(TargetDoc, SpecField(Rec, 1), '');",
            "if (Obj = nil) then Misses.Add(",
            "if (SpecField(Rec, 4) <> '') then begin",
            "Obj.MoveByXY(MilsToCoord(StrToInt(SpecField(Rec, 4))) - Obj.Location.X, "
            "MilsToCoord(StrToInt(SpecField(Rec, 5))) - Obj.Location.Y);",
            "MovedCount := MovedCount + 1;",
            "P11TurnConnector(Obj, SpecField(Rec, 2), SpecField(Rec, 3)); GeoChanged := True;",
        ]
        self.assertEqual(sorted(steps, key=text.index), steps)

    def test_every_part_gets_the_component_type(self):
        self.assertIn(BEGIN.format("Conn") + " Conn.ComponentKind := KindId; " + END.format("Conn"),
                      flat(ROUTINES["P11SetConnectorKind"]))
        text = flat(BRANCHES["P11CONNKIND"])
        self.assertIn("Obj := P11FindConnector(TargetDoc, SpecField(Rec, 1), ConnDes); "
                      "if (Obj = nil) then Misses.Add(", text)
        self.assertIn("P11SetConnectorKind(Obj, StrToInt(SpecField(Rec, 2))); if (ConnDes <> '') then begin "
                      "Sibs := SiblingParts(TargetDoc, Obj, ConnDes); for j := 0 to Sibs.Count - 1 do begin "
                      "Prim := Sibs[j]; P11SetConnectorKind(Prim, StrToInt(SpecField(Rec, 2))); end; Sibs.Free; end;", text)

    def test_twist_and_shield_data(self):
        self.assertIn(
            BEGIN.format("Area") + " if (SpecField(Rec, 2) <> '') then "
            "Area.SetState_ComponentKind(StrToInt(SpecField(Rec, 2))); "
            "if (SpecField(Rec, 3) <> '') then Area.DesignItemId := SpecField(Rec, 3); "
            "if (SpecField(Rec, 4) <> '') then Area.SourceLibraryName := SpecField(Rec, 4); "
            + END.format("Area") + " ApplySpecParameters(Area, Rec, 5);", flat(ROUTINES["P11SetAreaData"]))
        text = flat(BRANCHES["P11AREA"])
        self.assertIn("Obj := LastRectObj; if (SpecField(Rec, 1) <> '') then "
                      "Obj := FindSheetObjectByUid(TargetDoc, SpecField(Rec, 1)); if (Obj <> nil) then "
                      "if (Obj.ObjectId <> 92) and (Obj.ObjectId <> 93) and (Obj.ObjectId <> 98) then Obj := nil; "
                      "if (Obj <> nil) then "
                      "P11SetAreaData(Obj, Rec) else Misses.Add(", text)
        self.assertNotIn("LastRectObj :=", text)  # still the one a KEEPASPECT after it means
        self.assertNotIn("GeoChanged", text)
        self.assertIn("UpsertSchParameter(Owner,", routine(WIRING, "ApplySpecParameters"))  # never a second one
        for member in ("Location", "Corner", "Orientation", "Designator"):
            self.assertNotIn(member, ROUTINES["P11SetAreaData"])

    def test_which_object_a_rectangle_goes_to(self):
        self.assertIn("PickMode := SpecField(Rec, 1); PickUid := SpecField(Rec, 2);", flat(BRANCHES["P11PICK"]))
        text = flat(BRANCHES["CABLE"])
        steps = [
            "Obj := nil; LastRectObj := nil; if (PickMode = 'UID') then Obj := P11FindArea(TargetDoc, j, PickUid) "
            "else if (PickMode = '') then begin",
            "Obj := FindHarnessRect(TargetDoc, j, RX1, RY1, RX2, RY2); end; FoundOnSheet := (Obj <> nil);",
            "else if (PickMode = 'UID') then Misses.Add(LowerCase(Kind) + ':' + PickUid) "
            "else Obj := SchServer.SchObjectFactory(j, eCreate_Default); PickMode := ''; if (Obj <> nil) then begin",
            "LastRectObj := Obj;",
        ]
        self.assertEqual(sorted(steps, key=text.index), steps)
        self.assertIn("Obj := FindSheetObjectByUid(Doc, Uid); if (Obj <> nil) then if (Obj.ObjectId <> ObjId) then "
                      "Obj := nil; Result := Obj;", flat(ROUTINES["P11FindArea"]))

    def test_the_comment_of_a_cable(self):
        self.assertIn("Obj := P11FindArea(TargetDoc, 98, SpecField(Rec, 1)); if (Obj = nil) then Misses.Add(",
                      flat(BRANCHES["P11COMMENT"]))
        self.assertIn(BEGIN.format("Obj") + " Obj.Comment.Text := SpecField(Rec, 2); " + END.format("Obj"),
                      flat(BRANCHES["P11COMMENT"]))

    def test_the_length_unit(self):
        self.assertIn(BEGIN.format("TargetDoc") + " TargetDoc.SetState_LengthUnit(StrToInt(SpecField(Rec, 1))); "
                      + END.format("TargetDoc"), flat(BRANCHES["P11DOC"]))

    def test_a_cable_is_renamed_by_its_designator_property(self):
        """Twists and shields have none: reading it stops the script."""
        self.assertIn("MkSet(81, 82, 83, 94, 98)", routine(WIRING, "FindHarnessObjectByUid"))


if __name__ == "__main__":
    unittest.main()
