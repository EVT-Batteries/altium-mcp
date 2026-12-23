// Harness wiring diagram (.WirDoc) commands: add_harness_wiring
// (ExecuteAddHarnessWiring and the helpers that read and apply its records),
// convert_netlabels_to_text and get_sheet_style, each with the request reader
// Altium_API.pas dispatches to. add_harness_wiring reads
// harness_wiring_spec.txt: one '|'-separated, percent-encoded record per
// line, decoded with SpecField. harness_layout.pas uses SpecField, the
// parameter helpers, CopyHarnessObjects and the sheet object helpers.
// Python side: server/harness_tools.py.
// Bundled with the other units into one script file (script_bundle.py):
// routine and global names unique across all units, no call cycles, and
// each routine defined above its first caller in this unit (the script
// project, the fallback, does not reorder).

function HarnessColorToTColor(ColorName: String): Integer;
var
    C: String;
begin
    C := AnsiUpperCase(ColorName);
    if C = 'BLACK' then Result := 0
    else if C = 'BROWN' then Result := 2763429
    else if C = 'RED' then Result := 255
    else if C = 'ORANGE' then Result := 42495
    else if C = 'YELLOW' then Result := 65535
    else if C = 'GREEN' then Result := 32768
    else if C = 'BLUE' then Result := 16711680
    else if C = 'VIOLET' then Result := 15631086
    else if C = 'GRAY' then Result := 8421504
    else if C = 'WHITE' then Result := 16777215
    else Result := 8388608;
end;

// Field Index of a spec line, percent-decoded: the server encodes '%', '|'
// and line breaks so values may contain them without breaking the format.
function SpecField(Rec: String; Index: Integer): String;
begin
    Result := GetFieldFromPipeString(Rec, Index);
    if (Pos('%', Result) = 0) then Exit;
    Result := StringReplace(Result, '%7C', '|', REPLACEALL);
    Result := StringReplace(Result, '%0D', #13, REPLACEALL);
    Result := StringReplace(Result, '%0A', #10, REPLACEALL);
    Result := StringReplace(Result, '%25', '%', REPLACEALL);
end;

// Set parameter PName on Owner: update the first match, delete any further
// parameters with the same name (repeated runs used to stack duplicates with
// conflicting values), or create a hidden one. Returns True if it existed.
function UpsertSchParameter(Owner: ISch_BasicContainer; PName: String; PVal: String): Boolean;
var
    ChildIter : ISch_Iterator;
    Prim      : ISch_GraphicalObject;
    Param     : ISch_Parameter;
    Dups      : TList;
    k         : Integer;
begin
    Result := False;
    Param := nil;
    Dups := TList.Create;
    try
        ChildIter := Owner.SchIterator_Create;
        ChildIter.AddFilter_ObjectSet(MkSet(eParameter));
        Prim := ChildIter.FirstSchObject;
        while (Prim <> nil) do
        begin
            if (AnsiUpperCase(Prim.Name) = AnsiUpperCase(PName)) then
            begin
                if (Param = nil) then
                    Param := Prim
                else
                    Dups.Add(Prim);
            end;
            Prim := ChildIter.NextSchObject;
        end;
        Owner.SchIterator_Destroy(ChildIter);

        for k := 0 to Dups.Count - 1 do
        begin
            Prim := Dups[k];
            Owner.RemoveSchObject(Prim);
            SchServer.RobotManager.SendMessage(Owner.I_ObjectAddress, c_BroadCast,
                SCHM_PrimitiveRegistration, Prim.I_ObjectAddress);
        end;

        if (Param <> nil) then
        begin
            Param.Text := PVal;
            Result := True;
        end
        else
        begin
            Param := SchServer.SchObjectFactory(eParameter, eCreate_Default);
            if (Param <> nil) then
            begin
                Param.Name := PName;
                Param.Text := PVal;
                Param.ParamType := eParameterType_String;
                Param.ReadOnlyState := eReadOnly_None;
                Param.IsHidden := True;
                Owner.AddSchObject(Param);
                SchServer.RobotManager.SendMessage(Owner.I_ObjectAddress, c_BroadCast,
                    SCHM_PrimitiveRegistration, Param.I_ObjectAddress);
            end;
        end;
    finally
        Dups.Free;
    end;
end;

// Show or hide a placed component's Comment or Designator text (as the
// Properties panel's eye does). False when the component has no such text.
function SetComponentTextHidden(Comp: ISch_Component; TextName: String; Hide: Boolean): Boolean;
var
    Txt : ISch_Parameter;
begin
    Result := False;
    Txt := nil;
    if (AnsiUpperCase(TextName) = 'COMMENT') then
        Txt := Comp.Comment
    else if (AnsiUpperCase(TextName) = 'DESIGNATOR') then
        Txt := Comp.Designator;
    if (Txt = nil) then
        Exit;
    SchServer.RobotManager.SendMessage(Txt.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    Txt.IsHidden := Hide;
    SchServer.RobotManager.SendMessage(Txt.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
    Comp.GraphicallyInvalidate;
    Result := True;
end;

// Delete every parameter named PName from Owner. Returns how many were removed.
function RemoveSchParameter(Owner: ISch_BasicContainer; PName: String): Integer;
var
    ChildIter : ISch_Iterator;
    Prim      : ISch_GraphicalObject;
    Found     : TList;
    k         : Integer;
begin
    Result := 0;
    Found := TList.Create;
    try
        ChildIter := Owner.SchIterator_Create;
        ChildIter.AddFilter_ObjectSet(MkSet(eParameter));
        Prim := ChildIter.FirstSchObject;
        while (Prim <> nil) do
        begin
            if (AnsiUpperCase(Prim.Name) = AnsiUpperCase(PName)) then
                Found.Add(Prim);
            Prim := ChildIter.NextSchObject;
        end;
        Owner.SchIterator_Destroy(ChildIter);

        for k := 0 to Found.Count - 1 do
        begin
            Prim := Found[k];
            Owner.RemoveSchObject(Prim);
            SchServer.RobotManager.SendMessage(Owner.I_ObjectAddress, c_BroadCast,
                SCHM_PrimitiveRegistration, Prim.I_ObjectAddress);
        end;
        Result := Found.Count;
    finally
        Found.Free;
    end;
end;

// Show or hide every parameter named PName of Owner (e.g. a harness wire's
// 'Net'). Returns how many were found.
function SetSchParameterHidden(Owner: ISch_BasicContainer; PName: String; Hidden: Boolean): Integer;
var
    ChildIter : ISch_Iterator;
    Prim      : ISch_GraphicalObject;
begin
    Result := 0;
    ChildIter := Owner.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(eParameter));
    Prim := ChildIter.FirstSchObject;
    while (Prim <> nil) do
    begin
        if (AnsiUpperCase(Prim.Name) = AnsiUpperCase(PName)) then
        begin
            SchServer.RobotManager.SendMessage(Prim.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
            Prim.IsHidden := Hidden;
            SchServer.RobotManager.SendMessage(Prim.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
            Result := Result + 1;
        end;
        Prim := ChildIter.NextSchObject;
    end;
    Owner.SchIterator_Destroy(ChildIter);
end;

// Mirror the parameters that have a native harness wire property onto it.
// Altium's own wire properties (the parameters a wire placed in the GUI gets)
// are marked name-read-only, as Altium does, so wires placed by script and in
// the GUI carry the same parameters.
procedure ApplyHarnessWireProperty(Wire: ISch_GraphicalObject; PName: String; PVal: String);
var
    U         : String;
    ChildIter : ISch_Iterator;
    Prim      : ISch_GraphicalObject;
begin
    U := AnsiUpperCase(PName);
    if (U = 'COLOR') or (U = 'GAUGE') or (U = 'MIN. BENDING RADIUS') or
       (U = 'THICKNESS') or (U = 'INCLUDE CUT') then
    begin
        ChildIter := Wire.SchIterator_Create;
        ChildIter.AddFilter_ObjectSet(MkSet(eParameter));
        Prim := ChildIter.FirstSchObject;
        while (Prim <> nil) do
        begin
            if (AnsiUpperCase(Prim.Name) = U) then
                Prim.ReadOnlyState := 1; // eReadOnly_Name
            Prim := ChildIter.NextSchObject;
        end;
        Wire.SchIterator_Destroy(ChildIter);
    end;
    if (U = 'COMMENT') and (Wire.Comment <> nil) then
        Wire.Comment.Text := PVal
    else if (U = 'COLOR') then
        Wire.Color := HarnessColorToTColor(PVal)
    else if (U = 'DESIGN ITEM ID') or (U = 'PARTNUMBER') or (U = 'DESIGNITEMID') then
        Wire.DesignItemId := PVal
    else if (U = 'SOURCE LIBRARY') or (U = 'SOURCELIBRARYNAME') then
        Wire.SourceLibraryName := PVal;
end;

// Designator of a placed component, from its designator object or, failing
// that, from a 'Designator' parameter.
function PlacedDesignator(Obj: ISch_GraphicalObject): String;
var
    ChildIter : ISch_Iterator;
    Param     : ISch_Parameter;
begin
    Result := '';
    if (Obj.Designator <> nil) then
        Result := Obj.Designator.Text;
    if (Result <> '') then Exit;
    ChildIter := Obj.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(eParameter));
    Param := ChildIter.FirstSchObject;
    while (Param <> nil) do
    begin
        if (AnsiUpperCase(Param.Name) = 'DESIGNATOR') and (Param.Text <> '') then
        begin
            Result := Param.Text;
            Break;
        end;
        Param := ChildIter.NextSchObject;
    end;
    Obj.SchIterator_Destroy(ChildIter);
end;

// First top-level harness connector (81) or component on Doc with the given
// designator, or nil.
function FindPlacedComponent(Doc: ISch_Document; Des: String): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(81, eSchComponent));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (AnsiUpperCase(PlacedDesignator(Obj)) = AnsiUpperCase(Des)) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// True if Pin is drawn on this part object of Conn. Every part of a
// multi-part component (e.g. a fuse holder whose sockets 1-10 and 11-20 are
// parts A and B) is its own placed object carrying ALL pins; only those whose
// OwnerPartId is the object's CurrentPartID (or 0, shared) are visible there.
function PinOnPart(Conn, Pin: ISch_GraphicalObject): Boolean;
begin
    Result := (Pin.OwnerPartId <= 0) or (Pin.OwnerPartId = Conn.CurrentPartID);
end;

// The placed part of connector Des on which pin PinDes is visible, or nil.
function FindComponentWithPin(Doc: ISch_Document; Des, PinDes: String): ISch_GraphicalObject;
var
    Iter      : ISch_Iterator;
    ChildIter : ISch_Iterator;
    Obj       : ISch_GraphicalObject;
    Pin       : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(81, eSchComponent));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) and (Result = nil) do
    begin
        if (AnsiUpperCase(PlacedDesignator(Obj)) = AnsiUpperCase(Des)) then
        begin
            ChildIter := Obj.SchIterator_Create;
            ChildIter.AddFilter_ObjectSet(MkSet(88, ePin));
            Pin := ChildIter.FirstSchObject;
            while (Pin <> nil) do
            begin
                if (Pin.Designator = PinDes) and PinOnPart(Obj, Pin) then
                begin
                    Result := Obj;
                    Break;
                end;
                Pin := ChildIter.NextSchObject;
            end;
            Obj.SchIterator_Destroy(ChildIter);
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// The other placed parts of the multi-part component Obj belongs to: top-level
// connectors with designator Des, the same library reference and another
// part id. Caller frees the list.
function SiblingParts(Doc: ISch_Document; Obj: ISch_GraphicalObject; Des: String): TList;
var
    Iter  : ISch_Iterator;
    Other : ISch_GraphicalObject;
begin
    Result := TList.Create;
    if (Obj.ObjectId <> 81) then Exit;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(81));
    Other := Iter.FirstSchObject;
    while (Other <> nil) do
    begin
        if (Other.UniqueId <> Obj.UniqueId) and
           (AnsiUpperCase(PlacedDesignator(Other)) = AnsiUpperCase(Des)) and
           (Other.LibReference = Obj.LibReference) and
           (Other.CurrentPartID <> Obj.CurrentPartID) then
            Result.Add(Other);
        Other := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// Empty every cavity slot (and the 'Crimp' parameter) of the pins that are
// not drawn on their part of connector Des. They hold parts only when a tool
// once addressed the wrong part of a multi-part connector; Altium never shows
// them, but they are still in the document. Returns how many pins had parts.
function ClearHiddenCavityParts(Doc: ISch_Document; Des: String): Integer;
var
    Iter      : ISch_Iterator;
    ChildIter : ISch_Iterator;
    Obj       : ISch_GraphicalObject;
    Pin       : ISch_GraphicalObject;
    Pins      : TList;
    k, t, n   : Integer;
begin
    Result := 0;
    Pins := TList.Create;
    try
        Iter := Doc.SchIterator_Create;
        Iter.AddFilter_ObjectSet(MkSet(81));
        Obj := Iter.FirstSchObject;
        while (Obj <> nil) do
        begin
            if (AnsiUpperCase(PlacedDesignator(Obj)) = AnsiUpperCase(Des)) then
            begin
                ChildIter := Obj.SchIterator_Create;
                ChildIter.AddFilter_ObjectSet(MkSet(88));
                Pin := ChildIter.FirstSchObject;
                while (Pin <> nil) do
                begin
                    if not PinOnPart(Obj, Pin) then
                        Pins.Add(Pin);
                    Pin := ChildIter.NextSchObject;
                end;
                Obj.SchIterator_Destroy(ChildIter);
            end;
            Obj := Iter.NextSchObject;
        end;
        Doc.SchIterator_Destroy(Iter);

        for k := 0 to Pins.Count - 1 do
        begin
            Pin := Pins[k];
            n := 0;
            for t := 0 to 3 do
            begin
                n := n + Pin.GetCount(t);
                Pin.RemoveAllOfType(t);
            end;
            if (n > 0) then
                Result := Result + 1;
            RemoveSchParameter(Pin, 'Crimp');
        end;
    finally
        Pins.Free;
    end;
end;

// First harness wire (82) on Doc with the given designator, or nil.
function FindHarnessWire(Doc: ISch_Document; Des: String): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(82));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (Obj.Designator <> nil) and (AnsiUpperCase(Obj.Designator.Text) = AnsiUpperCase(Des)) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// Harness connector (81), wire (82), splice (83), no-connect (94) or cable (98)
// on Doc with the given UniqueId, or nil.
function FindHarnessObjectByUid(Doc: ISch_Document; Uid: String): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(81, 82, 83, 94, 98));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (Obj.UniqueId = Uid) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// First harness splice (83) on Doc with the given designator, or nil.
function FindHarnessSplice(Doc: ISch_Document; Des: String): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(83));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (Obj.Designator <> nil) and (AnsiUpperCase(Obj.Designator.Text) = AnsiUpperCase(Des)) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// First harness no-connect (94) on Doc with the given name, or nil.
function FindHarnessNoConnect(Doc: ISch_Document; NcName: String): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(94));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (AnsiUpperCase(Obj.Text) = AnsiUpperCase(NcName)) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

function MinInt(A, B: Integer): Integer;
begin
    if (A < B) then Result := A else Result := B;
end;

function MaxInt(A, B: Integer): Integer;
begin
    if (A > B) then Result := A else Result := B;
end;

// First object of ObjId (twist 93, shield 92, cable 98) whose rectangle is
// X1..X2 x Y1..Y2 (mils, normalised), or nil. Altium normalises the corners
// only when it saves, so both corner orders match.
function FindHarnessRect(Doc: ISch_Document; ObjId: Integer; X1, Y1, X2, Y2: Integer): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(ObjId));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (CoordToMils(MinInt(Obj.Location.X, Obj.Corner.X)) = X1) and
           (CoordToMils(MinInt(Obj.Location.Y, Obj.Corner.Y)) = Y1) and
           (CoordToMils(MaxInt(Obj.Location.X, Obj.Corner.X)) = X2) and
           (CoordToMils(MaxInt(Obj.Location.Y, Obj.Corner.Y)) = Y2) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// First harness cable (98) on Doc with the given designator, or nil.
// Cables have a designator object; twists and shields do not (reading it
// is a runtime error).
function FindHarnessCable(Doc: ISch_Document; Des: String): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(98));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (AnsiUpperCase(Obj.Designator.Text) = AnsiUpperCase(Des)) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// First wire break (cross-sheet connector, 106) at X, Y mils, or nil.
function FindWireBreakAt(Doc: ISch_Document; X, Y: Integer): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(106));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (CoordToMils(Obj.Location.X) = X) and (CoordToMils(Obj.Location.Y) = Y) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// Set the designator of a twist or shield: they hold it as a child
// designator object (ObjectId 25) but, unlike cables, expose no Designator
// property (reading Obj.Designator is a runtime error). False if none.
function SetChildDesignator(Obj: ISch_GraphicalObject; Des: String): Boolean;
var
    ChildIter : ISch_Iterator;
    Prim      : ISch_GraphicalObject;
begin
    Result := False;
    ChildIter := Obj.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(25));
    Prim := ChildIter.FirstSchObject;
    Obj.SchIterator_Destroy(ChildIter);
    if (Prim = nil) then Exit;
    SchServer.RobotManager.SendMessage(Prim.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    Prim.Text := Des;
    SchServer.RobotManager.SendMessage(Prim.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
    Result := True;
end;

// First twist (93) or shield (92) on Doc whose child designator is Des, or nil.
function FindHarnessByChildDesignator(Doc: ISch_Document; ObjId: Integer; Des: String): ISch_GraphicalObject;
var
    Iter      : ISch_Iterator;
    ChildIter : ISch_Iterator;
    Obj       : ISch_GraphicalObject;
    Prim      : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(ObjId));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        ChildIter := Obj.SchIterator_Create;
        ChildIter.AddFilter_ObjectSet(MkSet(25));
        Prim := ChildIter.FirstSchObject;
        Obj.SchIterator_Destroy(ChildIter);
        if (Prim <> nil) and (AnsiUpperCase(Prim.Text) = AnsiUpperCase(Des)) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// First sheet text (eLabel) at X, Y mils whose text is OldText (any text
// when OldText is empty), or nil.
function FindLabelAt(Doc: ISch_Document; X, Y: Integer; OldText: String): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(eLabel));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (CoordToMils(Obj.Location.X) = X) and (CoordToMils(Obj.Location.Y) = Y) and
           ((OldText = '') or (Obj.Text = OldText)) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// Upsert the Name|Value pairs of Rec from field FirstField on.
procedure ApplySpecParameters(Owner: ISch_BasicContainer; Rec: String; FirstField: Integer);
var
    fld : Integer;
begin
    fld := FirstField;
    while (SpecField(Rec, fld) <> '') do
    begin
        UpsertSchParameter(Owner, SpecField(Rec, fld), SpecField(Rec, fld + 1));
        fld := fld + 2;
    end;
end;

// A harness part (81) as held by a cavity or as an associated part. Its
// Comment is the part number (Altium's cavity table shows the Comment). The
// description goes into the component description: Altium drops a
// 'Description' parameter on these parts whenever it saves.
function NewHarnessPart(PN, SrcLib, DbTbl, Desc: String): ISch_GraphicalObject;
begin
    Result := SchServer.SchObjectFactory(81, eCreate_Default);
    if (Result = nil) then Exit;
    Result.DesignItemId := PN;
    UpsertSchParameter(Result, 'Comment', PN);
    if (Result.Comment <> nil) then
        Result.Comment.Text := PN;
    if (SrcLib <> '') then
        Result.SourceLibraryName := SrcLib;
    if (DbTbl <> '') then
        Result.DatabaseTableName := DbTbl;
    if (Desc <> '') then
        Result.ComponentDescription := Desc;
end;

// Text of Owner's own parameter Name ('' if it has none)
function OwnParameterText(Owner: ISch_GraphicalObject; Name: String): String;
var
    ChildIter : ISch_Iterator;
    Param     : ISch_GraphicalObject;
begin
    Result := '';
    ChildIter := Owner.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(eParameter));
    Param := ChildIter.FirstSchObject;
    while (Param <> nil) do
    begin
        if (AnsiUpperCase(Param.Name) = AnsiUpperCase(Name)) then
        begin
            Result := Param.Text;
            Break;
        end;
        Param := ChildIter.NextSchObject;
    end;
    Owner.SchIterator_Destroy(ChildIter);
end;

// A crimp length of a cavity: parameter PName (StripLength or PullOffLength,
// integer text in internal units) of the crimp in Pin, else of Pin itself,
// where Altium keeps it while the cavity is empty. '' when neither has one
// ('*' is a parameter without a value).
function P1CavityLength(Pin: ISch_GraphicalObject; PName: String): String;
var
    Crimp : ISch_GraphicalObject;
    k     : Integer;
begin
    Result := '';
    for k := 0 to Pin.GetCount(0) - 1 do
    begin
        Crimp := Pin.GetItem(0, k);
        if (Crimp <> nil) then
            Result := Trim(OwnParameterText(Crimp, PName));
        if (Result = '*') then Result := '';
        if (Result <> '') then Exit;
    end;
    Result := Trim(OwnParameterText(Pin, PName));
    if (Result = '*') then Result := '';
end;

// Give Owner (a new crimp, or the pin of an emptied cavity) the length PVal the
// cavity had, unless Rec supplies it (Name|Value pairs from field ParamField
// on; 0 = no pairs) or Owner has it already. Returns 1 when it was set, else 0.
function P1KeepCavityLength(Owner: ISch_GraphicalObject; PName, PVal, Rec: String;
    ParamField: Integer): Integer;
var
    fld : Integer;
begin
    Result := 0;
    if (PVal = '') then Exit;
    if (ParamField > 0) then
    begin
        fld := ParamField;
        while (SpecField(Rec, fld) <> '') do
        begin
            if (AnsiUpperCase(SpecField(Rec, fld)) = AnsiUpperCase(PName)) then Exit;
            fld := fld + 2;
        end;
    end;
    if (OwnParameterText(Owner, PName) = PVal) then Exit;
    UpsertSchParameter(Owner, PName, PVal);
    Result := 1;
end;

// Put part PN into slot CavType (0 crimp, 1 seal, 2 plug, 3 other) of pin
// PinDes on connector Conn; parameters are the Name|Value pairs of Rec from
// field ParamField on. The first record for a slot in a run empties it, so
// repeated runs never stack parts while one run can still put several
// "other" parts into a cavity. An empty PN only empties the slot.
// The strip and pull-off length of the cavity stay: a new crimp takes them over
// from the old one or the pin, as Altium's own replacement does, and an
// emptied cavity keeps them on the pin (Altium drops them there). Kept counts
// the values carried over. Returns False if the pin does not exist.
function AddCavityPart(Conn: ISch_GraphicalObject; ConnDes, PinDes: String; CavType: Integer;
    PN, SrcLib, DbTbl, Desc, Rec: String; ParamField: Integer; Cleared: TStringList;
    var Kept: Integer): Boolean;
var
    ChildIter : ISch_Iterator;
    Pin       : ISch_GraphicalObject;
    Part      : ISch_GraphicalObject;
    Key       : String;
    Strip     : String;
    PullOff   : String;
begin
    Result := False;
    ChildIter := Conn.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(88, ePin));
    Pin := ChildIter.FirstSchObject;
    while (Pin <> nil) do
    begin
        // Designator only: a pin NAME can equal another pin's number. Only
        // a pin drawn on this part (a hidden one is another part's pin).
        if (Pin.Designator = PinDes) and PinOnPart(Conn, Pin) then Break;
        Pin := ChildIter.NextSchObject;
    end;
    Conn.SchIterator_Destroy(ChildIter);
    if (Pin = nil) then Exit;
    Result := True;

    Strip := '';
    PullOff := '';
    if (CavType = 0) then
    begin
        Strip := P1CavityLength(Pin, 'StripLength');
        PullOff := P1CavityLength(Pin, 'PullOffLength');
    end;

    Key := AnsiUpperCase(ConnDes + '.' + PinDes + '.' + IntToStr(CavType));
    if (Cleared.IndexOf(Key) < 0) then
    begin
        Pin.RemoveAllOfType(CavType);
        Cleared.Add(Key);
    end;
    Part := nil;
    if (PN <> '') then
    begin
        if (CavType = 0) then
            UpsertSchParameter(Pin, 'Crimp', PN);
        Part := NewHarnessPart(PN, SrcLib, DbTbl, Desc);
    end;
    if (Part = nil) then
    begin
        // A crimp an earlier record of this run put here still holds them
        if (CavType = 0) and (Pin.GetCount(0) = 0) then
        begin
            Kept := Kept + P1KeepCavityLength(Pin, 'StripLength', Strip, '', 0);
            Kept := Kept + P1KeepCavityLength(Pin, 'PullOffLength', PullOff, '', 0);
        end;
        Exit;
    end;
    ApplySpecParameters(Part, Rec, ParamField);
    if (CavType = 0) then
    begin
        Kept := Kept + P1KeepCavityLength(Part, 'StripLength', Strip, Rec, ParamField);
        Kept := Kept + P1KeepCavityLength(Part, 'PullOffLength', PullOff, Rec, ParamField);
        RemoveSchParameter(Pin, 'StripLength');
        RemoveSchParameter(Pin, 'PullOffLength');
    end;
    Pin.AddItem(CavType, Part);
end;

// Give Owner (a crimp, a pin or a no-connect) the length PVal in parameter
// PName; '' removes the parameter.
procedure P11SetLength(Owner: ISch_BasicContainer; PName, PVal: String);
begin
    if (PVal = '') then
        RemoveSchParameter(Owner, PName)
    else
        UpsertSchParameter(Owner, PName, PVal);
end;

// The same for the cavity PinDes of connector Conn: on every crimp in it, else
// on its pin, which keeps none beside a crimp. False if the pin does not exist.
function P11SetCavityLength(Conn: ISch_GraphicalObject; PinDes, PName, PVal: String): Boolean;
var
    ChildIter : ISch_Iterator;
    Pin       : ISch_GraphicalObject;
    Crimp     : ISch_GraphicalObject;
    PinVal    : String;
    k         : Integer;
begin
    Result := False;
    ChildIter := Conn.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(88, ePin));
    Pin := ChildIter.FirstSchObject;
    while (Pin <> nil) do
    begin
        if (Pin.Designator = PinDes) and PinOnPart(Conn, Pin) then Break;
        Pin := ChildIter.NextSchObject;
    end;
    Conn.SchIterator_Destroy(ChildIter);
    if (Pin = nil) then Exit;
    Result := True;
    PinVal := PVal;
    for k := 0 to Pin.GetCount(0) - 1 do
    begin
        Crimp := Pin.GetItem(0, k);
        if (Crimp <> nil) then
        begin
            P11SetLength(Crimp, PName, PVal);
            PinVal := '';
        end;
    end;
    P11SetLength(Pin, PName, PinVal);
end;

// The no-connect (94) named NcName at X, Y mils, the last one found, or nil.
function P11FindNoConnectAt(Doc: ISch_Document; X, Y: Integer; NcName: String): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(94));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (CoordToMils(Obj.Location.X) = X) and (CoordToMils(Obj.Location.Y) = Y) then
            if (Obj.Text = NcName) then
                Result := Obj;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// Place the tap of P11TAP|<Designator>|<x>|<y>|<orientation 0-3>: a splice (83)
// of style 1 whose location is the end of its branch; the wire through it passes
// 100 mils from there in the direction of the orientation (0 +X, 1 +Y, 2 -X,
// 3 -Y). Altium links that wire only when it loads the document.
function P11PlaceTap(Doc: ISch_Document; Rec: String): Boolean;
var
    Obj  : ISch_GraphicalObject;
    X, Y : Integer;
begin
    Result := False;
    Obj := SchServer.SchObjectFactory(83, 1);
    if (Obj = nil) then Exit;
    X := StrToInt(SpecField(Rec, 2));
    Y := StrToInt(SpecField(Rec, 3));
    Obj.SetState_Style(1);
    Obj.Orientation := StrToInt(SpecField(Rec, 4));
    Obj.Location := Point(MilsToCoord(X), MilsToCoord(Y));
    if (Obj.Designator <> nil) then
    begin
        Obj.Designator.Text := SpecField(Rec, 1);
        Obj.Designator.Location := Point(MilsToCoord(X + 20), MilsToCoord(Y + 20));
    end;
    Doc.RegisterSchObjectInContainer(Obj);
    SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
    Result := True;
end;

// The harness connector (81, never a schematic part of the same name) with
// UniqueId Uid, or for Uid '' the first one with designator Des; nil if none.
function P11FindConnector(Doc: ISch_Document; Uid, Des: String): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    Result := nil;
    if (Uid <> '') then
    begin
        Obj := FindHarnessObjectByUid(Doc, Uid);
        if (Obj <> nil) then
            if (Obj.ObjectId = 81) then
                Result := Obj;
        Exit;
    end;
    if (Des = '') then Exit;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(81));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (AnsiUpperCase(PlacedDesignator(Obj)) = AnsiUpperCase(Des)) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// Turn Conn about its location to Orient (0-3) and mirror it or not (Flip '1' /
// '0'); an empty text keeps what it has. Mirror is the editor's X key and moves
// the pins; IsMirrored alone only changes the flag.
procedure P11TurnConnector(Conn: ISch_Component; Orient, Flip: String);
begin
    SchServer.RobotManager.SendMessage(Conn.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    if (Orient <> '') then
        Conn.Orientation := StrToInt(Orient);
    if (Flip <> '') then
        if ((Flip = '1') <> Conn.IsMirrored) then
            Conn.Mirror(Conn.Location);
    SchServer.RobotManager.SendMessage(Conn.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
    Conn.GraphicallyInvalidate;
end;

// Component type (TComponentKind) of a placed connector part.
procedure P11SetConnectorKind(Conn: ISch_Component; KindId: Integer);
begin
    SchServer.RobotManager.SendMessage(Conn.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    Conn.ComponentKind := KindId;
    SchServer.RobotManager.SendMessage(Conn.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
    Conn.GraphicallyInvalidate;
end;

// Component type (not of a twist), library part and parameters of a twist, shield or
// cable, from P11AREA|<unique id>|<type>|<part number>|<library>[|Name|Value...]
// ('' keeps). Its place is not touched.
procedure P11SetAreaData(Area: ISch_GraphicalObject; Rec: String);
begin
    SchServer.RobotManager.SendMessage(Area.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    if (SpecField(Rec, 2) <> '') then
        Area.SetState_ComponentKind(StrToInt(SpecField(Rec, 2)));
    if (SpecField(Rec, 3) <> '') then
        Area.DesignItemId := SpecField(Rec, 3);
    if (SpecField(Rec, 4) <> '') then
        Area.SourceLibraryName := SpecField(Rec, 4);
    SchServer.RobotManager.SendMessage(Area.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
    ApplySpecParameters(Area, Rec, 5);
    Area.GraphicallyInvalidate;
end;

// A fresh UniqueId in the 8-letter form Altium gives new objects.
function NewSchUniqueId: String;
var
    k : Integer;
begin
    Result := '';
    for k := 1 to 8 do
        Result := Result + Chr(Ord('A') + Random(26));
end;

// Gives Obj and every object it holds (pins, parameters, texts) fresh
// UniqueIds. Replicate keeps the originals, so a copy would share its pins'
// ids with the source sheet (wires and layout drawings link pins by them).
// Cavity and associated parts are not reached: see CopyOwnedHarnessParts.
procedure RenewUniqueIds(Obj: ISch_BasicContainer);
var
    Queue : TList;
    Cur   : ISch_BasicContainer;
    Child : ISch_BasicContainer;
    Iter  : ISch_Iterator;
begin
    Queue := TList.Create;
    try
        Queue.Add(Obj);
        while (Queue.Count > 0) do
        begin
            Cur := Queue[0];
            Queue.Delete(0);
            Cur.SetState_UniqueId(NewSchUniqueId);
            Iter := Cur.SchIterator_Create;
            Child := Iter.FirstSchObject;
            while (Child <> nil) do
            begin
                if (Queue.IndexOf(Child) < 0) then
                    Queue.Add(Child);
                Child := Iter.NextSchObject;
            end;
            Cur.SchIterator_Destroy(Iter);
        end;
    finally
        Queue.Free;
    end;
end;

// Pins (88) of a connector, in iteration order.
procedure ListConnectorPins(Conn: ISch_BasicContainer; Pins: TList);
var
    Iter : ISch_Iterator;
    Pin  : ISch_BasicContainer;
begin
    Iter := Conn.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(88));
    Pin := Iter.FirstSchObject;
    while (Pin <> nil) do
    begin
        Pins.Add(Pin);
        Pin := Iter.NextSchObject;
    end;
    Conn.SchIterator_Destroy(Iter);
end;

// Gives Rep, a Replicate of the connector (81) or splice (83) Src, its own
// cavity parts (crimp, seal, plug, other, on its pins) and associated parts
// (boot, backshell, ...). Replicate hands the copy the source's part objects
// themselves, which then belong to the copy: a sheet holding both saves the
// parts on the copy only, and the source loses its crimps and boots (found
// on a copy within one sheet). Each part is replaced on Rep by a replica;
// SetItem / SetAssociatedPart give it a fresh UniqueId. Returns False when
// the pins of Src and Rep do not pair up (nothing changed on the pins then).
function CopyOwnedHarnessParts(Src, Rep: ISch_BasicContainer): Boolean;
var
    SrcPins, RepPins : TList;
    SrcPin, RepPin   : ISch_BasicContainer;
    Part, NewPart    : ISch_BasicContainer;
    i, t, k          : Integer;
begin
    Result := True;
    for k := 0 to Rep.GetAssociatedPartsCount - 1 do
    begin
        Part := Src.GetAssociatedPart(k);
        if (Part <> nil) then
        begin
            NewPart := Part.Replicate;
            RenewUniqueIds(NewPart);
            Rep.SetAssociatedPart(k, NewPart);
        end;
    end;
    if (Rep.ObjectId <> 81) then Exit;

    SrcPins := TList.Create;
    RepPins := TList.Create;
    try
        ListConnectorPins(Src, SrcPins);
        ListConnectorPins(Rep, RepPins);
        if (SrcPins.Count <> RepPins.Count) then
        begin
            Result := False;
            Exit;
        end;
        for i := 0 to RepPins.Count - 1 do
        begin
            SrcPin := SrcPins[i];
            RepPin := RepPins[i];
            for t := 0 to 3 do
                for k := 0 to RepPin.GetCount(t) - 1 do
                begin
                    Part := SrcPin.GetItem(t, k);
                    if (Part <> nil) then
                    begin
                        NewPart := Part.Replicate;
                        RenewUniqueIds(NewPart);
                        RepPin.SetItem(t, k, NewPart);
                    end;
                end;
        end;
    finally
        SrcPins.Free;
        RepPins.Free;
    end;
end;

// Copies onto Doc every object the sheet SrcPath owns whose bounding box lies
// inside X1, Y1 - X2, Y2 (mils), moved by DX, DY (mils), as copy / paste in
// Altium would. Exclude lists ObjectIds to leave out (',82,83,'). Copied
// connectors, wires and splices named in DesOld get the DesNew name at the
// same index; texts and notes get TxtOld -> TxtNew replaced. The source must
// be a wiring diagram of an open harness project (alone it opens empty).
// Include lists the only ObjectIds to copy ('2,4'; '' = all) and ExUids
// UniqueIds of objects to leave out (comma-separated).
// Returns the number of objects copied.
function CopyHarnessObjects(Doc: ISch_Document; SrcPath: String;
    X1, Y1, X2, Y2, DX, DY: Integer; Exclude, Include, ExUids: String;
    DesOld, DesNew, TxtOld, TxtNew, Misses: TStringList): Integer;
var
    SrcServer : IServerDocument;
    Src       : ISch_Document;
    Iter      : ISch_Iterator;
    Obj       : ISch_GraphicalObject;
    Rep       : ISch_GraphicalObject;
    Owner     : ISch_BasicContainer;
    Objs      : TList;
    R         : TCoordRect;
    j, k      : Integer;
    OwnerId   : Integer;
    T         : String;
begin
    Result := 0;
    Src := nil;
    SrcServer := FindOpenDocument(SrcPath);
    if (SrcServer = nil) then
        SrcServer := Client.OpenDocument('HarnessWiringDiagram', SrcPath);
    if (SrcServer <> nil) then
        Src := SchServer.GetSchDocumentByPath(SrcPath);
    if (Src = nil) or (NormalizedPath(Src.DocumentName) <> NormalizedPath(SrcPath)) then
    begin
        Misses.Add('copy_source:' + SrcPath);
        Exit;
    end;

    Randomize;
    Objs := TList.Create;
    try
        // Collect first: the source may be Doc itself
        Iter := Src.SchIterator_Create;
        Obj := Iter.FirstSchObject;
        while (Obj <> nil) do
        begin
            Owner := Obj.Container;
            OwnerId := -1;
            if (Owner <> nil) then OwnerId := Owner.ObjectId;
            // Only what the sheet itself owns (the iterator recurses into
            // components); never its template (42) or document parameters (27)
            if (OwnerId = Src.ObjectId) and (Obj.ObjectId <> 42) and (Obj.ObjectId <> 27) and
               (Pos(',' + IntToStr(Obj.ObjectId) + ',', ',' + Exclude + ',') = 0) and
               ((Include = '') or (Pos(',' + IntToStr(Obj.ObjectId) + ',', ',' + Include + ',') > 0)) and
               ((ExUids = '') or (Pos(',' + Obj.UniqueId + ',', ',' + ExUids + ',') = 0)) then
            begin
                R := Obj.BoundingRectangle;
                if (R.Left >= MilsToCoord(X1)) and (R.Bottom >= MilsToCoord(Y1)) and
                   (R.Right <= MilsToCoord(X2)) and (R.Top <= MilsToCoord(Y2)) then
                    Objs.Add(Obj);
            end;
            Obj := Iter.NextSchObject;
        end;
        Src.SchIterator_Destroy(Iter);

        for j := 0 to Objs.Count - 1 do
        begin
            Obj := Objs[j];
            Rep := Obj.Replicate;
            if (Rep = nil) then
                Misses.Add('copy:' + Obj.UniqueId)
            else
            begin
                if (Rep.ObjectId = 81) or (Rep.ObjectId = 83) then
                    if not CopyOwnedHarnessParts(Obj, Rep) then
                        Misses.Add('copy_parts:' + Obj.UniqueId);
                RenewUniqueIds(Rep);
                Rep.MoveByXY(MilsToCoord(DX), MilsToCoord(DY));
                if (Rep.ObjectId = 81) or (Rep.ObjectId = 82) or (Rep.ObjectId = 83) then
                begin
                    if (Rep.Designator <> nil) then
                    begin
                        k := DesOld.IndexOf(Rep.Designator.Text);
                        if (k >= 0) then
                            Rep.Designator.Text := DesNew[k];
                    end;
                end
                else if (Rep.ObjectId = 22) or (Rep.ObjectId = 2) or (Rep.ObjectId = 13) then
                begin
                    T := Rep.Text;
                    for k := 0 to TxtOld.Count - 1 do
                        T := StringReplace(T, TxtOld[k], TxtNew[k], REPLACEALL);
                    if (T <> Rep.Text) then
                        Rep.Text := T;
                end;
                Doc.RegisterSchObjectInContainer(Rep);
                SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
                    SCHM_PrimitiveRegistration, Rep.I_ObjectAddress);
                Rep.GraphicallyInvalidate;
                Result := Result + 1;
            end;
        end;
    finally
        Objs.Free;
    end;
end;

// Object the sheet itself owns (its Container is Doc: notes, texts, frames,
// pictures, harness objects; never the sheet template or document
// parameters) with UniqueId Uid, or nil.
function FindSheetObjectByUid(Doc: ISch_Document; Uid: String): ISch_GraphicalObject;
var
    Iter    : ISch_Iterator;
    Obj     : ISch_GraphicalObject;
    Owner   : ISch_BasicContainer;
    OwnerId : Integer;
begin
    Result := nil;
    if (Uid = '') then Exit;
    Iter := Doc.SchIterator_Create;
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (Obj.UniqueId = Uid) then
        begin
            Owner := Obj.Container;
            OwnerId := -1;
            if (Owner <> nil) then OwnerId := Owner.ObjectId;
            if (OwnerId = Doc.ObjectId) and (Obj.ObjectId <> 42) and (Obj.ObjectId <> 27) then
            begin
                Result := Obj;
                Break;
            end;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// The twist (93), shield (92) or cable (98) of the sheet with UniqueId Uid, or nil.
function P11FindArea(Doc: ISch_Document; ObjId: Integer; Uid: String): ISch_GraphicalObject;
var
    Obj : ISch_GraphicalObject;
begin
    Obj := FindSheetObjectByUid(Doc, Uid);
    if (Obj <> nil) then
        if (Obj.ObjectId <> ObjId) then
            Obj := nil;
    Result := Obj;
end;

// ':<part letter>' of a part id field ('2' -> ':B'), '' when none given.
function PartSuffix(PartField: String): String;
begin
    Result := '';
    if (PartField <> '') then
        if (StrToInt(PartField) > 0) then
            Result := ':' + Chr(Ord('A') + StrToInt(PartField) - 1);
end;

// The part PartId (CurrentPartID, 1 = A) of the placed connector or component
// Des, or nil. PartId 0: the first part found (FindPlacedComponent).
function FindPlacedPart(Doc: ISch_Document; Des: String; PartId: Integer): ISch_GraphicalObject;
var
    Iter : ISch_Iterator;
    Obj  : ISch_GraphicalObject;
begin
    if (PartId <= 0) then
    begin
        Result := FindPlacedComponent(Doc, Des);
        Exit;
    end;
    Result := nil;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(81, eSchComponent));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if (AnsiUpperCase(PlacedDesignator(Obj)) = AnsiUpperCase(Des)) and
           (Obj.CurrentPartID = PartId) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// Style fields of a NOTE / NOTEUPD record from field F on ('' = keep):
// area colour, text colour, font id, show border 1/0, solid 1/0,
// alignment (0 centre, 1 left, 2 right), word wrap 1/0.
procedure ApplyNoteStyle(Obj: ISch_GraphicalObject; Rec: String; F: Integer);
begin
    if (SpecField(Rec, F) <> '') then Obj.AreaColor := StrToInt(SpecField(Rec, F));
    if (SpecField(Rec, F + 1) <> '') then Obj.TextColor := StrToInt(SpecField(Rec, F + 1));
    // Font '<name>:<size>': ids in a saved file are its own table's
    if (SpecField(Rec, F + 2) <> '') then
        if (FontIDFromSpec(SpecField(Rec, F + 2)) > 0) then
            Obj.FontID := FontIDFromSpec(SpecField(Rec, F + 2));
    if (SpecField(Rec, F + 3) <> '') then Obj.ShowBorder := (SpecField(Rec, F + 3) = '1');
    if (SpecField(Rec, F + 4) <> '') then Obj.IsSolid := (SpecField(Rec, F + 4) = '1');
    if (SpecField(Rec, F + 5) <> '') then Obj.Alignment := StrToInt(SpecField(Rec, F + 5));
    if (SpecField(Rec, F + 6) <> '') then Obj.WordWrap := (SpecField(Rec, F + 6) = '1');
end;

// NOTE|x1|y1|x2|y2|<style from: unique id of a note, ''>|text|<style fields>
// A sheet note (eNote, 2) with corners in mils. Given a note to take the
// style from, the new one is its replica (colours, font, border, author)
// with a fresh UniqueId. Returns False (Misses names why) when the style
// note is not found.
function PlaceSheetNote(Doc: ISch_Document; Rec: String; Misses: TStringList): Boolean;
var
    Src : ISch_GraphicalObject;
    Obj : ISch_GraphicalObject;
begin
    Result := False;
    Src := nil;
    if (SpecField(Rec, 5) <> '') then
    begin
        Src := FindSheetObjectByUid(Doc, SpecField(Rec, 5));
        if (Src = nil) then
        begin
            Misses.Add('note_style_from:' + SpecField(Rec, 5));
            Exit;
        end;
        if (Src.ObjectId <> 2) then
        begin
            Misses.Add('note_style_from (not a note):' + SpecField(Rec, 5));
            Exit;
        end;
        Obj := Src.Replicate;
        RenewUniqueIds(Obj);
    end
    else
        Obj := SchServer.SchObjectFactory(2, eCreate_Default);
    if (Obj = nil) then
    begin
        Misses.Add('note:' + SpecField(Rec, 6));
        Exit;
    end;
    Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 1))), MilsToCoord(StrToInt(SpecField(Rec, 2))));
    Obj.Corner := Point(MilsToCoord(StrToInt(SpecField(Rec, 3))), MilsToCoord(StrToInt(SpecField(Rec, 4))));
    Obj.Text := SpecField(Rec, 6);
    ApplyNoteStyle(Obj, Rec, 7);
    Doc.RegisterSchObjectInContainer(Obj);
    SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
    Obj.GraphicallyInvalidate;
    Result := True;
end;

// NOTEUPD|uid|<set text 1/0>|text|x1|y1|x2|y2|<style fields>: change a sheet
// note's text (its size, colours and font stay), corners ('' = keep) and
// style. False (Misses names it) when there is no such note.
function UpdateSheetNote(Doc: ISch_Document; Rec: String; Misses: TStringList): Boolean;
var
    Obj : ISch_GraphicalObject;
begin
    Result := False;
    Obj := FindSheetObjectByUid(Doc, SpecField(Rec, 1));
    if (Obj = nil) then
    begin
        Misses.Add('note:' + SpecField(Rec, 1));
        Exit;
    end;
    if (Obj.ObjectId <> 2) and (Obj.ObjectId <> 13) then
    begin
        Misses.Add('note (not a note or text frame):' + SpecField(Rec, 1));
        Exit;
    end;
    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    if (SpecField(Rec, 2) = '1') then
        Obj.Text := SpecField(Rec, 3);
    if (SpecField(Rec, 4) <> '') then
    begin
        Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 4))), MilsToCoord(StrToInt(SpecField(Rec, 5))));
        Obj.Corner := Point(MilsToCoord(StrToInt(SpecField(Rec, 6))), MilsToCoord(StrToInt(SpecField(Rec, 7))));
    end;
    ApplyNoteStyle(Obj, Rec, 8);
    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
    Obj.GraphicallyInvalidate;
    Result := True;
end;

// MOVEOBJ|uid|dx|dy[|x1|y1|x2|y2]: move a note (2), frame (4), picture (11),
// text frame (13), text (22), line, polyline or harness no-connect (94: the
// server moves those on a moved connector's pins) the sheet owns by dx, dy
// mils; with corners (not for a text, line, polyline or no-connect), place it
// there instead (moved and resized). False (Misses names it) for anything
// else: connectors move with CONNECTOR, wires with REROUTE.
function MoveSheetObject(Doc: ISch_Document; Rec: String; Misses: TStringList): Boolean;
var
    Obj : ISch_GraphicalObject;
    Id  : Integer;
begin
    Result := False;
    Obj := FindSheetObjectByUid(Doc, SpecField(Rec, 1));
    Id := -1;
    if (Obj <> nil) then Id := Obj.ObjectId;
    if (Id <> 2) and (Id <> 4) and (Id <> 11) and (Id <> 13) and (Id <> 22)
        and (Id <> ePolyline) and (Id <> eLine) and (Id <> 94) then
    begin
        Misses.Add('move:' + SpecField(Rec, 1));
        Exit;
    end;
    if (SpecField(Rec, 4) <> '') and ((Id = 22) or (Id = ePolyline) or (Id = eLine) or (Id = 94)) then
    begin
        Misses.Add('resize (no corners; a line takes points):' + SpecField(Rec, 1));
        Exit;
    end;
    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    if (SpecField(Rec, 4) <> '') then
    begin
        Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 4))), MilsToCoord(StrToInt(SpecField(Rec, 5))));
        Obj.Corner := Point(MilsToCoord(StrToInt(SpecField(Rec, 6))), MilsToCoord(StrToInt(SpecField(Rec, 7))));
    end
    else
        Obj.MoveByXY(MilsToCoord(StrToInt(SpecField(Rec, 2))), MilsToCoord(StrToInt(SpecField(Rec, 3))));
    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
    Obj.GraphicallyInvalidate;
    Result := True;
end;

// SETVERTS|uid|n|x1|y1|...|xn|yn: give a polyline the sheet owns these n
// vertices (mils), or a line its two ends (n = 2), e.g. to re-point an arrow.
function SetSheetVertices(Doc: ISch_Document; Rec: String; Misses: TStringList): Boolean;
var
    Obj  : ISch_GraphicalObject;
    Id   : Integer;
    n, v : Integer;
begin
    Result := False;
    Obj := FindSheetObjectByUid(Doc, SpecField(Rec, 1));
    Id := -1;
    if (Obj <> nil) then Id := Obj.ObjectId;
    if (Id <> ePolyline) and (Id <> eLine) then
    begin
        Misses.Add('points (not a line or polyline):' + SpecField(Rec, 1));
        Exit;
    end;
    n := StrToInt(SpecField(Rec, 2));
    if (n < 2) or ((Id = eLine) and (n <> 2)) then
    begin
        Misses.Add('points (count):' + SpecField(Rec, 1));
        Exit;
    end;
    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    if (Id = ePolyline) then
    begin
        Obj.VerticesCount := n;
        for v := 1 to n do
            Obj.Vertex[v] := Point(MilsToCoord(StrToInt(SpecField(Rec, 1 + 2 * v))),
                                   MilsToCoord(StrToInt(SpecField(Rec, 2 + 2 * v))));
    end
    else
    begin
        Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 3))), MilsToCoord(StrToInt(SpecField(Rec, 4))));
        Obj.Corner := Point(MilsToCoord(StrToInt(SpecField(Rec, 5))), MilsToCoord(StrToInt(SpecField(Rec, 6))));
    end;
    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
    Obj.GraphicallyInvalidate;
    Result := True;
end;

// Remove an object from Doc as the GUI's delete does (with what it holds).
procedure RemoveSheetObject(Doc: ISch_Document; Obj: ISch_GraphicalObject);
begin
    Obj.GraphicallyInvalidate;
    Doc.RemoveSchObject(Obj);
    SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
end;

// Place harness connector PN from table DbTbl of database library SrcLib on
// Doc, as Place > Part does. A script cannot place a library part on a
// wiring diagram directly, but an empty harness component (81) registered on
// the sheet takes the part's symbol, harness pins (88), parameters and models
// from the library when its part number changes between
// PreProcess_Import_FromUser and PostProcess_Import_FromUser (as in
// RefreshFromLibrary). PartId > 0 shows that part of a multi-part connector.
// Comment: the given one (the caller passes '=<key column>' for a database
// part, as Place > Part sets it), else the library's Comment. Returns nil
// with Msg set when it fails; a part that did not load is removed again.
function PlaceNewHarnessConnector(Doc: ISch_Document; Des, PN, SrcLib, DbTbl, Comment: String;
    X, Y, Orient, PartId: Integer; Mirrored: Boolean; var Msg: String): ISch_GraphicalObject;
var
    Obj, Pin  : ISch_GraphicalObject;
    ChildIter : ISch_Iterator;
    PinCount  : Integer;
    Com       : String;
begin
    Result := nil;
    Msg := '';
    if (PartId > 0) then
        Obj := FindPlacedPart(Doc, Des, PartId)
    else
        Obj := FindPlacedComponent(Doc, Des);
    if (Obj <> nil) then
    begin
        Msg := 'designator already placed';
        Exit;
    end;
    Obj := SchServer.SchObjectFactory(81, eCreate_Default);
    if (Obj = nil) then
    begin
        Msg := 'could not create a harness component';
        Exit;
    end;
    Obj.SourceLibraryName := SrcLib;
    Obj.DatabaseTableName := DbTbl;
    Obj.DesignItemId := 'MCP_TMP_REFRESH';
    Doc.RegisterSchObjectInContainer(Obj);
    SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
    Obj.PreProcess_Import_FromUser;
    Obj.DesignItemId := PN;
    Obj.PostProcess_Import_FromUser;

    PinCount := 0;
    ChildIter := Obj.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(88));
    Pin := ChildIter.FirstSchObject;
    while (Pin <> nil) do
    begin
        PinCount := PinCount + 1;
        Pin := ChildIter.NextSchObject;
    end;
    Obj.SchIterator_Destroy(ChildIter);
    if (Obj.DesignItemId <> PN) then
        Msg := 'not in ' + SrcLib + ' / ' + DbTbl
    else if (PinCount = 0) then
        Msg := 'library part has no pins';
    if (Msg <> '') then
    begin
        RemoveSheetObject(Doc, Obj);
        Exit;
    end;

    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    if (PartId > 0) then
        Obj.CurrentPartID := PartId;
    if (Obj.Designator <> nil) then
        Obj.Designator.Text := Des;
    Com := Comment;
    if (Com = '') then
        Com := OwnParameterText(Obj, 'Comment');
    if (Com <> '') and (Obj.Comment <> nil) then
        Obj.Comment.Text := Com;
    if (Orient >= 0) then
        Obj.Orientation := Orient;
    // Mirror is the editor's X key; IsMirrored alone only changes the flag
    if Mirrored then
        Obj.Mirror(Obj.Location);
    // MoveByXY, not Location, so the part's texts travel with it
    Obj.MoveByXY(MilsToCoord(X) - Obj.Location.X, MilsToCoord(Y) - Obj.Location.Y);
    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
    Obj.GraphicallyInvalidate;
    Result := Obj;
end;

// Save Doc. True only when DoFileSave says so (False e.g. for a project in
// view-only mode, which also ignores the modified flag set here) and the
// document has no unsaved changes left. Read late bound, as it was verified.
function P1SaveDocument(Doc: IServerDocument): Boolean;
var
    Late : IDispatch;
    Done : String;
begin
    Result := False;
    if (Doc = nil) then Exit;
    Doc.Modified := True;
    Late := Doc;
    Done := BoolToStr(Late.DoFileSave(''), True);
    Result := (Done = 'True') and not DocumentModified(Doc);
end;

// The JSON fields of a result whose document DocPath was not saved: saved,
// error and, when its project is open in view-only mode, view_only.
function P1NotSavedFields(DocPath: String): String;
var
    Project : IProject;
begin
    Result := '"saved": false, "error": "document was not saved"';
    Project := FindProjectOfDocument(DocPath);
    if (Project = nil) then Exit;
    if (BoolToStr(Project.DM_IsViewOnly, True) = 'True') then
        Result := '"saved": false, "view_only": true, "error": "document was not saved: ' +
                  'its project is open in view-only mode"';
end;

// Add wires, splices, no-connect directives, and net labels to the current wiring diagram or schematic
function ExecuteAddHarnessWiring(ROOT_DIR: String; SpecPath: String): String;
var
    Spec          : TStringList;
    TargetDoc     : ISch_Document;
    Rec           : String;
    Kind          : String;
    WireDes       : String;
    NetName       : String;
    i, j, fld, vtx : Integer;
    P, DocIdx     : Integer;
    Project       : IProject;
    Doc           : IDocument;
    ServerDoc     : IServerDocument;
    Obj           : ISch_GraphicalObject;
    LastWire      : ISch_GraphicalObject;
    LastRectObj   : ISch_GraphicalObject;
    WireCount     : Integer;
    SpliceCount   : Integer;
    NcCount       : Integer;
    NetCount      : Integer;
    TargetDocPath : String;
    Param         : ISch_Parameter;
    PName, PVal   : String;
    des_x, des_y  : Integer;
    com_x, com_y  : Integer;
    start_fld     : Integer;
    mid_x, mid_y  : Integer;
    ClearExisting : Boolean;
    Iter          : ISch_Iterator;
    ChildIter     : ISch_Iterator;
    ConnDes       : String;
    FoundDes      : String;
    ConnX, ConnY  : Integer;
    DelObj        : ISch_GraphicalObject;
    OldObj        : ISch_GraphicalObject;
    ObjList       : TList;
    LibDoc        : ISch_Document;
    FoundComp     : ISch_Component;
    ReplicaComp   : ISch_Component;
    LastComp      : ISch_Component;
    Prim          : ISch_GraphicalObject;
    Impl          : ISch_Implementation;
    PartDes       : String;
    PartLib       : String;
    PartSym       : String;
    PartX, PartY  : Integer;
    PartOri       : Integer;
    PartCom       : String;
    SrcLib, DbTbl : String;
    CachedWireDes : String;
    CachedWireObj : ISch_GraphicalObject;
    PartDesc      : String;
    PartFoot      : String;
    PartMir       : String;
    FoundOnSheet  : Boolean;
    RectCount     : Integer;
    PartCount     : Integer;
    InfoStr       : String;
    Misses        : TStringList;
    Saved         : Boolean;
    WiresUpdated  : Integer;
    CrimpCount    : Integer;
    CompsUpdated  : Integer;
    CachedCompDes : String;
    CachedCompObj : ISch_GraphicalObject;
    MovedCount    : Integer;
    NewConnCount  : Integer;
    NewConnMsg    : String;
    ParamCount    : Integer;
    ParamDelCount : Integer;
    TextVisCount  : Integer;
    Cleared       : TStringList;
    CavType       : Integer;
    CavPartCount  : Integer;
    AssocCount    : Integer;
    TwistCount    : Integer;
    ShieldCount   : Integer;
    CableCount    : Integer;
    BreakCount    : Integer;
    UnchangedCount: Integer;
    LabelsUpdated : Integer;
    DesUpdated    : Integer;
    RemovedCount  : Integer;
    RX1, RY1      : Integer;
    RX2, RY2      : Integer;
    GeoChanged    : Boolean;
    Relinked      : Boolean;
    DocName       : String;
    Sibs          : TList;
    HiddenCleared : Integer;
    BreaksUpdated : Integer;
    KindCount     : Integer;
    ForceReload   : Boolean;
    CopyCount     : Integer;
    CopyDesOld    : TStringList;
    CopyDesNew    : TStringList;
    CopyTxtOld    : TStringList;
    CopyTxtNew    : TStringList;
    NotesPlaced   : Integer;
    NotesUpdated  : Integer;
    ObjectsMoved  : Integer;
    LengthsKept   : Integer;
    PickMode      : String;
    PickUid       : String;
begin
    Result := '{"success": false, "error": "wiring did not run"}';
    PickMode := '';
    PickUid := '';
    LengthsKept := 0;

    if not FileExists(SpecPath) then
    begin
        Result := '{"success": false, "error": "spec file not found: ' + JSONEscapeString(SpecPath) + '"}';
        Exit;
    end;

    Spec := TStringList.Create;
    Misses := TStringList.Create;
    Cleared := TStringList.Create;
    CopyDesOld := TStringList.Create;
    CopyDesNew := TStringList.Create;
    CopyTxtOld := TStringList.Create;
    CopyTxtNew := TStringList.Create;
    try
        Spec.LoadFromFile(SpecPath);
        TargetDoc := nil;
        ServerDoc := nil;
        TargetDocPath := '';
        ClearExisting := False;
        CopyCount := 0;

        for i := 0 to Spec.Count - 1 do
        begin
            if (SpecField(Spec[i], 0) = 'DOCUMENT') then
                TargetDocPath := StringReplace(SpecField(Spec[i], 1), '/', '\', REPLACEALL)
            else if (SpecField(Spec[i], 0) = 'CLEAR_EXISTING') then
                ClearExisting := True;
        end;

        // Writes always name their document: falling back to whatever is
        // focused (or the first sheet of some project) has edited the wrong
        // document before.
        if (TargetDocPath = '') then
        begin
            Result := '{"success": false, "error": "no DOCUMENT given; document_path is required"}';
            Exit;
        end;

        // FindOpenDocument first: Client.OpenDocument on an open document
        // reloads it from disk and discards unsaved changes.
        ServerDoc := FindOpenDocument(TargetDocPath);
        if (ServerDoc = nil) then
        begin
            if (AnsiUpperCase(ExtractFileExt(TargetDocPath)) = '.WIRDOC') then
                ServerDoc := Client.OpenDocument('HarnessWiringDiagram', TargetDocPath)
            else
                ServerDoc := Client.OpenDocument('SCH', TargetDocPath);
        end;
        if (ServerDoc <> nil) then
        begin
            Client.ShowDocument(ServerDoc);
            TargetDoc := SchServer.GetSchDocumentByPath(TargetDocPath);
        end;
        if (TargetDoc = nil) or (NormalizedPath(TargetDoc.DocumentName) <> NormalizedPath(TargetDocPath)) then
        begin
            Result := '{"success": false, "error": "could not open requested document: ' + JSONEscapeString(TargetDocPath) + '"}';
            Exit;
        end;

        SchServer.ProcessControl.PreProcess(TargetDoc, '');

        // Only the harness connectivity primitives this tool recreates: wires
        // (82), splices (83) and harness no-connects (94). User text,
        // rectangles and other graphics are never touched.
        if ClearExisting then
        begin
            ObjList := TList.Create;
            try
                Iter := TargetDoc.SchIterator_Create;
                Iter.AddFilter_ObjectSet(MkSet(82, 83, 94));
                Obj := Iter.FirstSchObject;
                while (Obj <> nil) do
                begin
                    ObjList.Add(Obj);
                    Obj := Iter.NextSchObject;
                end;
                TargetDoc.SchIterator_Destroy(Iter);

                for j := 0 to ObjList.Count - 1 do
                begin
                    DelObj := ObjList[j];
                    DelObj.GraphicallyInvalidate;
                    TargetDoc.RemoveSchObject(DelObj);
                    SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                        SCHM_PrimitiveRegistration, DelObj.I_ObjectAddress);
                end;
            finally
                ObjList.Free;
            end;
        end;

        WiresUpdated := 0;
        CrimpCount := 0;
        CompsUpdated := 0;
        CachedCompDes := '';
        CachedCompObj := nil;
        MovedCount := 0;
        NewConnCount := 0;
        ParamCount := 0;
        ParamDelCount := 0;
        TextVisCount := 0;
        WireCount := 0;
        SpliceCount := 0;
        NcCount := 0;
        NetCount := 0;
        RectCount := 0;
        PartCount := 0;
        LastWire := nil;
        LastRectObj := nil;
        LastComp := nil;
        CachedWireDes := '';
        CachedWireObj := nil;
        CavPartCount := 0;
        AssocCount := 0;
        TwistCount := 0;
        ShieldCount := 0;
        CableCount := 0;
        BreakCount := 0;
        UnchangedCount := 0;
        LabelsUpdated := 0;
        DesUpdated := 0;
        RemovedCount := 0;
        HiddenCleared := 0;
        BreaksUpdated := 0;
        KindCount := 0;
        NotesPlaced := 0;
        NotesUpdated := 0;
        ObjectsMoved := 0;
        ForceReload := False;
        // Wire geometry changed: twists, shields, cables and wire breaks
        // must then be linked again (see the reopen below)
        GeoChanged := False;
        Relinked := False;

        for i := 0 to Spec.Count - 1 do
        begin
            Rec := Spec[i];
            Kind := SpecField(Rec, 0);
            if (Kind = 'SHEET_STYLE') then
            begin
                // SHEET_STYLE|<TSheetStyle ordinal>; only sent when asked for
                SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                TargetDoc.SheetStyle := StrToInt(SpecField(Rec, 1));
                SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                TargetDoc.GraphicallyInvalidate;
            end
            else if (Kind = 'SHEET_TEMPLATE') then
            begin
                // SHEET_TEMPLATE|<.WirDot / .SchDot path>: Design > Sheet Templates on
                // the focused target document. Silent=True applies it without the
                // confirmation dialogs; the server checks the saved file afterwards.
                Client.ShowDocument(ServerDoc);
                ResetParameters;
                AddStringParameter('FileName', SpecField(Rec, 1));
                AddStringParameter('Silent', 'True');
                RunProcess('Sch:ChangeCurrentTemplate');
                TargetDoc := SchServer.GetSchDocumentByPath(TargetDocPath);
            end
            else if (Kind = 'COPYDES') then
            begin
                // COPYDES|<old designator>|<new designator> - for the next COPYFROM
                CopyDesOld.Add(SpecField(Rec, 1));
                CopyDesNew.Add(SpecField(Rec, 2));
            end
            else if (Kind = 'COPYTEXT') then
            begin
                // COPYTEXT|<old text>|<new text> - for the next COPYFROM
                CopyTxtOld.Add(SpecField(Rec, 1));
                CopyTxtNew.Add(SpecField(Rec, 2));
            end
            else if (Kind = 'COPYFROM') then
            begin
                // COPYFROM|<source path>|x1|y1|x2|y2|dx|dy|<excluded ObjectIds>|
                // <only these ObjectIds, '' = all>|<excluded UniqueIds> (comma-separated)
                j := CopyHarnessObjects(TargetDoc,
                    StringReplace(SpecField(Rec, 1), '/', '\', REPLACEALL),
                    StrToInt(SpecField(Rec, 2)), StrToInt(SpecField(Rec, 3)),
                    StrToInt(SpecField(Rec, 4)), StrToInt(SpecField(Rec, 5)),
                    StrToInt(SpecField(Rec, 6)), StrToInt(SpecField(Rec, 7)),
                    SpecField(Rec, 8), SpecField(Rec, 9), SpecField(Rec, 10),
                    CopyDesOld, CopyDesNew, CopyTxtOld, CopyTxtNew, Misses);
                if (j = 0) then
                    Misses.Add('copy_region:' + SpecField(Rec, 1))
                else
                    GeoChanged := True;
                CopyCount := CopyCount + j;
                CopyDesOld.Clear;
                CopyDesNew.Clear;
                CopyTxtOld.Clear;
                CopyTxtNew.Clear;
            end
            else if (Kind = 'NEWCONNECTOR') then
            begin
                // NEWCONNECTOR|<Designator>|<part number>|<db library>|<table>|
                // <x_mils>|<y_mils>|<orientation, -1 keep>|<mirror 1/0>|<part id, 0 = first>|<comment>
                Obj := PlaceNewHarnessConnector(TargetDoc, SpecField(Rec, 1), SpecField(Rec, 2),
                    SpecField(Rec, 3), SpecField(Rec, 4), SpecField(Rec, 10),
                    StrToInt(SpecField(Rec, 5)), StrToInt(SpecField(Rec, 6)),
                    StrToInt(SpecField(Rec, 7)), StrToInt(SpecField(Rec, 9)),
                    SpecField(Rec, 8) = '1', NewConnMsg);
                if (Obj = nil) then
                    Misses.Add('new_connector:' + SpecField(Rec, 1) + ' ' + SpecField(Rec, 2) +
                               ' (' + NewConnMsg + ')')
                else
                begin
                    NewConnCount := NewConnCount + 1;
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'CONNECTOR') then
            begin
                // CONNECTOR|<Designator>|<x_mils>|<y_mils>[|<part id, 1 = A>]
                ConnDes := SpecField(Rec, 1);
                ConnX := MilsToCoord(StrToInt(SpecField(Rec, 2)));
                ConnY := MilsToCoord(StrToInt(SpecField(Rec, 3)));
                if (SpecField(Rec, 4) <> '') then
                    Obj := FindPlacedPart(TargetDoc, ConnDes, StrToInt(SpecField(Rec, 4)))
                else
                    Obj := FindPlacedComponent(TargetDoc, ConnDes);
                if (Obj = nil) then
                    Misses.Add('connector:' + ConnDes + PartSuffix(SpecField(Rec, 4)))
                else
                begin
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    Obj.MoveByXY(ConnX - Obj.Location.X, ConnY - Obj.Location.Y);
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    Obj.GraphicallyInvalidate;
                    MovedCount := MovedCount + 1;
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'WIRE') then
            begin
                // WIRE|<Designator>|<NetName>|x1|y1|... OR
                // WIRE|<Designator>|<NetName>|AT|<des_x>|<des_y>|<com_x>|<com_y>|x1|y1|...
                WireDes := SpecField(Rec, 1);
                NetName := SpecField(Rec, 2);

                if (SpecField(Rec, 3) = 'AT') then
                begin
                    des_x := StrToInt(SpecField(Rec, 4));
                    des_y := StrToInt(SpecField(Rec, 5));
                    com_x := StrToInt(SpecField(Rec, 6));
                    com_y := StrToInt(SpecField(Rec, 7));
                    fld := 8;
                end
                else
                begin
                    des_x := 0;
                    des_y := 0;
                    com_x := 0;
                    com_y := 0;
                    fld := 3;
                end;

                Obj := SchServer.SchObjectFactory(82, 1); // eHarnessWire
                if (Obj = nil) then
                    Obj := SchServer.SchObjectFactory(eWire, eCreate_GlobalCopy);

                if (Obj <> nil) then
                begin
                    start_fld := fld;
                    Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, start_fld))),
                                          MilsToCoord(StrToInt(SpecField(Rec, start_fld + 1))));
                    vtx := 0;
                    while (SpecField(Rec, fld) <> '') do
                    begin
                        vtx := vtx + 1;
                        fld := fld + 2;
                    end;

                    try
                        Obj.VerticesCount := vtx;
                        fld := start_fld;
                        for vtx := 1 to Obj.VerticesCount do
                        begin
                            Obj.Vertex[vtx] := Point(MilsToCoord(StrToInt(SpecField(Rec, fld))),
                                                     MilsToCoord(StrToInt(SpecField(Rec, fld + 1))));
                            fld := fld + 2;
                        end;
                    except
                    end;

                    if (des_x = 0) and (des_y = 0) and (Obj.VerticesCount >= 2) then
                    begin
                        mid_x := CoordToMils((Obj.Vertex[1].X + Obj.Vertex[2].X) div 2);
                        mid_y := CoordToMils(Obj.Vertex[1].Y);
                        des_x := mid_x - 200;
                        des_y := mid_y + 15;
                        com_x := mid_x + 200;
                        com_y := mid_y + 15;
                    end;

                    try
                        if (WireDes <> '') and (Obj.Designator <> nil) then
                        begin
                            Obj.Designator.Text := WireDes;
                            if (des_x <> 0) or (des_y <> 0) then
                                Obj.Designator.Location := Point(MilsToCoord(des_x), MilsToCoord(des_y));
                        end;
                    except
                    end;

                    try
                        if (NetName <> '') and (Obj.Comment <> nil) then
                        begin
                            Obj.Comment.Text := NetName;
                            if (com_x <> 0) or (com_y <> 0) then
                                Obj.Comment.Location := Point(MilsToCoord(com_x), MilsToCoord(com_y));
                        end;
                    except
                    end;

                    TargetDoc.RegisterSchObjectInContainer(Obj);
                    SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    WireCount := WireCount + 1;
                    LastWire := Obj;
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'WIREPARAM') and (LastWire <> nil) then
            begin
                // WIREPARAM|<ParamName>|<ParamValue>
                PName := SpecField(Rec, 1);
                PVal  := SpecField(Rec, 2);
                if (AnsiUpperCase(PName) <> 'COMMENT') then
                    UpsertSchParameter(LastWire, PName, PVal);
                ApplyHarnessWireProperty(LastWire, PName, PVal);
                ParamCount := ParamCount + 1;
            end
            else if (Kind = 'SPLICE') then
            begin
                // SPLICE|<Designator>|<x>|<y>
                Obj := SchServer.SchObjectFactory(83, 1); // eHarnessSplice
                if (Obj = nil) then
                    Obj := SchServer.SchObjectFactory(eJunction, eCreate_GlobalCopy);

                if (Obj <> nil) then
                begin
                    Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 2))),
                                          MilsToCoord(StrToInt(SpecField(Rec, 3))));
                    try
                        if (Obj.Designator <> nil) then
                        begin
                            Obj.Designator.Text := SpecField(Rec, 1);
                            Obj.Designator.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 2)) + 20),
                                                             MilsToCoord(StrToInt(SpecField(Rec, 3)) + 20));
                        end;
                    except
                    end;

                    TargetDoc.RegisterSchObjectInContainer(Obj);
                    SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    SpliceCount := SpliceCount + 1;
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'NOCONNECT') then
            begin
                // NOCONNECT|x|y
                Obj := SchServer.SchObjectFactory(94, 1); // eHarnessNoConnect
                if (Obj = nil) then
                    Obj := SchServer.SchObjectFactory(2, eCreate_GlobalCopy); // eNoConnect

                if (Obj <> nil) then
                begin
                    Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 1))),
                                          MilsToCoord(StrToInt(SpecField(Rec, 2))));
                    try
                        Obj.Style := 1; // Thick Cross
                    except
                    end;
                    try
                        if (SpecField(Rec, 3) <> '') then
                            Obj.Text := SpecField(Rec, 3)
                        else
                            Obj.Text := 'NC' + IntToStr(NcCount + 1);
                    except
                    end;
                    try
                        if (SpecField(Rec, 4) = '1') or (SpecField(Rec, 4) = 'True') then
                            Obj.ShowName := True
                        else
                            Obj.ShowName := False;
                    except
                    end;

                    TargetDoc.RegisterSchObjectInContainer(Obj);
                    SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    NcCount := NcCount + 1;
                end;
            end
            else if (Kind = 'NETLABEL') or (Kind = 'LABEL') or (Kind = 'TEXT') then
            begin
                // LABEL|x|y|orientation|Text[|<font from: unique id of a text>|<font name:size>|
                // colour|justification 0-8] ('' = default, or the font-from text's)
                // A font-from text gives its font, colour, justification and,
                // unless one is given, its orientation.
                Prim := nil;
                if (SpecField(Rec, 5) <> '') then
                begin
                    Prim := FindSheetObjectByUid(TargetDoc, SpecField(Rec, 5));
                    if (Prim <> nil) then
                        if (Prim.ObjectId <> eLabel) then
                            Prim := nil;
                    if (Prim = nil) then
                        Misses.Add('font_from:' + SpecField(Rec, 5));
                end;
                Obj := SchServer.SchObjectFactory(eLabel, eCreate_GlobalCopy);
                if (Obj <> nil) then
                begin
                    Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 1))),
                                          MilsToCoord(StrToInt(SpecField(Rec, 2))));
                    Obj.Color := 8388608;
                    if (Prim <> nil) then
                    begin
                        Obj.FontID := Prim.FontID;
                        Obj.Color := Prim.Color;
                        Obj.Justification := Prim.Justification;
                        Obj.Orientation := Prim.Orientation;
                    end;
                    if (SpecField(Rec, 3) <> '') then
                        Obj.Orientation := StrToInt(SpecField(Rec, 3));
                    if (SpecField(Rec, 6) <> '') then
                    begin
                        j := FontIDFromSpec(SpecField(Rec, 6));
                        if (j > 0) then
                            Obj.FontID := j
                        else
                            Misses.Add('font:' + SpecField(Rec, 6));
                    end;
                    if (SpecField(Rec, 7) <> '') then
                        Obj.Color := StrToInt(SpecField(Rec, 7));
                    if (SpecField(Rec, 8) <> '') then
                        Obj.Justification := StrToInt(SpecField(Rec, 8));
                    Obj.Text := SpecField(Rec, 4);

                    TargetDoc.RegisterSchObjectInContainer(Obj);
                    SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    NetCount := NetCount + 1;
                end;
            end
            else if (Kind = 'RECTANGLE') then
            begin
                // RECTANGLE|x1|y1|x2|y2|linewidth|color|areacolor
                Obj := SchServer.SchObjectFactory(eRectangle, eCreate_Default);
                if (Obj <> nil) then
                begin
                    Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 1))),
                                          MilsToCoord(StrToInt(SpecField(Rec, 2))));
                    Obj.Corner   := Point(MilsToCoord(StrToInt(SpecField(Rec, 3))),
                                          MilsToCoord(StrToInt(SpecField(Rec, 4))));
                    if (SpecField(Rec, 5) <> '') then
                        Obj.LineWidth := StrToInt(SpecField(Rec, 5))
                    else
                        Obj.LineWidth := 2;
                    if (SpecField(Rec, 6) <> '') then
                        Obj.Color := StrToInt(SpecField(Rec, 6))
                    else
                        Obj.Color := 16711935;
                    if (SpecField(Rec, 7) <> '') then
                        Obj.AreaColor := StrToInt(SpecField(Rec, 7))
                    else
                        Obj.AreaColor := 11599871;
                    Obj.IsSolid := False;

                    TargetDoc.RegisterSchObjectInContainer(Obj);
                    SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    RectCount := RectCount + 1;
                end;
            end
            else if (Kind = 'PART') then
            begin
                // PART|Designator|LibPath|LibRef|x_mils|y_mils|orientation|mirror|comment|description|footprint
                PartDes := SpecField(Rec, 1);
                PartLib := SpecField(Rec, 2);
                PartSym := SpecField(Rec, 3);
                PartX   := StrToInt(SpecField(Rec, 4));
                PartY   := StrToInt(SpecField(Rec, 5));
                if (SpecField(Rec, 6) <> '') then
                    PartOri := StrToInt(SpecField(Rec, 6))
                else
                    PartOri := 0;
                PartMir  := SpecField(Rec, 7);
                PartCom  := SpecField(Rec, 8);
                PartDesc := SpecField(Rec, 9);
                PartFoot := SpecField(Rec, 10);

                FoundOnSheet := False;
                Iter := TargetDoc.SchIterator_Create;
                Iter.AddFilter_ObjectSet(MkSet(81, eSchComponent));
                Obj := Iter.FirstSchObject;
                while (Obj <> nil) do
                begin
                    if (Obj.Designator <> nil) and 
                       ((AnsiUpperCase(Obj.Designator.Text) = AnsiUpperCase(PartDes)) or
                        ((Obj.Designator.Text = 'P?') and (Obj.Comment <> nil) and (PartCom <> '') and (Obj.Comment.Text = PartCom))) then
                    begin
                        FoundOnSheet := True;
                        if (PartDes <> '') and (Obj.Designator <> nil) then
                            Obj.Designator.Text := PartDes;
                        if (PartCom <> '') and (Obj.Comment <> nil) then
                            Obj.Comment.Text := PartCom;
                        if (PartDesc <> '') then
                            Obj.ComponentDescription := PartDesc;
                        Obj.MoveByXY(MilsToCoord(PartX) - Obj.Location.X, MilsToCoord(PartY) - Obj.Location.Y);
                        Obj.GraphicallyInvalidate;
                        LastComp := Obj;
                        Break;
                    end;
                    Obj := Iter.NextSchObject;
                end;
                TargetDoc.SchIterator_Destroy(Iter);

                if (not FoundOnSheet) and ((PartLib = '') or (PartSym = '')) then
                    Misses.Add('part:' + PartDes);

                if (not FoundOnSheet) and (PartLib <> '') and (PartSym <> '') then
                begin
                    OpenLibraryDocument('SchLib', PartLib);
                    Sleep(500);
                    LibDoc := SchServer.GetCurrentSchDocument;
                    FoundComp := nil;
                    if (LibDoc <> nil) then
                    begin
                        Iter := LibDoc.SchLibIterator_Create;
                        Iter.AddFilter_ObjectSet(MkSet(eSchComponent));
                        Prim := Iter.FirstSchObject;
                        while (Prim <> nil) do
                        begin
                            if (Prim.LibReference = PartSym) then FoundComp := Prim;
                            Prim := Iter.NextSchObject;
                        end;
                        LibDoc.SchIterator_Destroy(Iter);
                    end;

                    // Opening the library moved focus; go back to the target
                    // by path, never to "whatever is current now".
                    Client.ShowDocument(ServerDoc);
                    TargetDoc := SchServer.GetSchDocumentByPath(TargetDocPath);
                    if (FoundComp = nil) then
                        Misses.Add('symbol:' + PartLib + '/' + PartSym);

                    if (FoundComp <> nil) and (TargetDoc <> nil) then
                    begin
                        ReplicaComp := ReplicateLibSymbol(FoundComp);
                        if (ReplicaComp <> nil) then
                        begin
                            if (ReplicaComp.Designator <> nil) then
                                ReplicaComp.Designator.Text := PartDes;
                            ReplicaComp.Orientation := PartOri;
                            if (PartCom <> '') and (ReplicaComp.Comment <> nil) then
                                ReplicaComp.Comment.Text := PartCom;
                            if (PartDesc <> '') then
                                ReplicaComp.ComponentDescription := PartDesc;

                            TargetDoc.RegisterSchObjectInContainer(ReplicaComp);
                            SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                                SCHM_PrimitiveRegistration, ReplicaComp.I_ObjectAddress);

                            if (PartMir = '1') then
                                ReplicaComp.Mirror(ReplicaComp.Location);

                            ReplicaComp.MoveByXY(
                                MilsToCoord(PartX) - ReplicaComp.Location.X,
                                MilsToCoord(PartY) - ReplicaComp.Location.Y);

                            if (PartFoot <> '') then
                            begin
                                Impl := ReplicaComp.AddSchImplementation;
                                Impl.ModelName := PartFoot;
                                Impl.ModelType := 'PCBLIB';
                                Impl.IsCurrent := True;
                                Impl.UseComponentLibrary := True;
                            end;

                            LastComp := ReplicaComp;
                            PartCount := PartCount + 1;
                        end;
                    end;
                end;
            end
            else if (Kind = 'PARTPARAM') and (LastComp <> nil) then
            begin
                // PARTPARAM|Name|Value
                PName := SpecField(Rec, 1);
                PVal  := SpecField(Rec, 2);
                UpsertSchParameter(LastComp, PName, PVal);
                ParamCount := ParamCount + 1;
            end
            else if (Kind = 'UPDATE_COMPPARAM') then
            begin
                // UPDATE_COMPPARAM|<ComponentDesignator>|<ParamName>|<ParamValue>
                // Upserts a parameter on an already placed connector/component.
                ConnDes := SpecField(Rec, 1);
                PName   := SpecField(Rec, 2);
                PVal    := SpecField(Rec, 3);
                if (CachedCompObj <> nil) and (AnsiUpperCase(CachedCompDes) = AnsiUpperCase(ConnDes)) then
                    Obj := CachedCompObj
                else
                begin
                    Obj := FindPlacedComponent(TargetDoc, ConnDes);
                    if (Obj <> nil) then
                    begin
                        CachedCompDes := ConnDes;
                        CachedCompObj := Obj;
                        CompsUpdated := CompsUpdated + 1;
                    end
                    else if (Misses.IndexOf('connector:' + ConnDes) < 0) then
                        Misses.Add('connector:' + ConnDes);
                end;
                if (Obj <> nil) then
                begin
                    UpsertSchParameter(Obj, PName, PVal);
                    // every part of a multi-part connector
                    Sibs := SiblingParts(TargetDoc, Obj, ConnDes);
                    for j := 0 to Sibs.Count - 1 do
                    begin
                        Prim := Sibs[j];
                        UpsertSchParameter(Prim, PName, PVal);
                    end;
                    Sibs.Free;
                    ParamCount := ParamCount + 1;
                end;
            end
            else if (Kind = 'COMP_TEXTVIS') then
            begin
                // COMP_TEXTVIS|<ComponentDesignator>|Comment or Designator|1 hide, 0 show
                ConnDes := SpecField(Rec, 1);
                if (CachedCompObj <> nil) and (AnsiUpperCase(CachedCompDes) = AnsiUpperCase(ConnDes)) then
                    Obj := CachedCompObj
                else
                begin
                    Obj := FindPlacedComponent(TargetDoc, ConnDes);
                    if (Obj <> nil) then
                    begin
                        CachedCompDes := ConnDes;
                        CachedCompObj := Obj;
                        CompsUpdated := CompsUpdated + 1;
                    end
                    else if (Misses.IndexOf('connector:' + ConnDes) < 0) then
                        Misses.Add('connector:' + ConnDes);
                end;
                if (Obj <> nil) then
                begin
                    if SetComponentTextHidden(Obj, SpecField(Rec, 2), SpecField(Rec, 3) = '1') then
                        TextVisCount := TextVisCount + 1
                    else
                        Misses.Add('connector_text:' + ConnDes + '.' + SpecField(Rec, 2));
                    Sibs := SiblingParts(TargetDoc, Obj, ConnDes);
                    for j := 0 to Sibs.Count - 1 do
                    begin
                        Prim := Sibs[j];
                        SetComponentTextHidden(Prim, SpecField(Rec, 2), SpecField(Rec, 3) = '1');
                    end;
                    Sibs.Free;
                end;
            end
            else if (Kind = 'DELETE_COMPPARAM') then
            begin
                // DELETE_COMPPARAM|<ComponentDesignator>|<ParamName>
                ConnDes := SpecField(Rec, 1);
                PName   := SpecField(Rec, 2);
                if (CachedCompObj <> nil) and (AnsiUpperCase(CachedCompDes) = AnsiUpperCase(ConnDes)) then
                    Obj := CachedCompObj
                else
                begin
                    Obj := FindPlacedComponent(TargetDoc, ConnDes);
                    if (Obj <> nil) then
                    begin
                        CachedCompDes := ConnDes;
                        CachedCompObj := Obj;
                        CompsUpdated := CompsUpdated + 1;
                    end
                    else if (Misses.IndexOf('connector:' + ConnDes) < 0) then
                        Misses.Add('connector:' + ConnDes);
                end;
                if (Obj <> nil) then
                begin
                    ParamDelCount := ParamDelCount + RemoveSchParameter(Obj, PName);
                    Sibs := SiblingParts(TargetDoc, Obj, ConnDes);
                    for j := 0 to Sibs.Count - 1 do
                    begin
                        Prim := Sibs[j];
                        RemoveSchParameter(Prim, PName);
                    end;
                    Sibs.Free;
                end;
            end
            else if (Kind = 'DELETE_WIREPARAM') then
            begin
                // DELETE_WIREPARAM|<WireDesignator>|<ParamName>
                WireDes := SpecField(Rec, 1);
                PName   := SpecField(Rec, 2);
                Obj := nil;
                if (CachedWireObj <> nil) and (AnsiUpperCase(CachedWireDes) = AnsiUpperCase(WireDes)) then
                    Obj := CachedWireObj
                else
                begin
                    Obj := FindHarnessWire(TargetDoc, WireDes);
                    if (Obj <> nil) then
                    begin
                        CachedWireDes := WireDes;
                        CachedWireObj := Obj;
                        WiresUpdated := WiresUpdated + 1;
                    end
                    else if (Misses.IndexOf('wire:' + WireDes) < 0) then
                        Misses.Add('wire:' + WireDes);
                end;
                if (Obj <> nil) then
                    ParamDelCount := ParamDelCount + RemoveSchParameter(Obj, PName);
            end
            else if (Kind = 'UPDATE_WIREPARAM') then
            begin
                // UPDATE_WIREPARAM|<WireDesignator>|<ParamName>|<ParamValue>
                WireDes := SpecField(Rec, 1);
                PName   := SpecField(Rec, 2);
                PVal    := SpecField(Rec, 3);

                Obj := nil;
                if (CachedWireObj <> nil) and (AnsiUpperCase(CachedWireDes) = AnsiUpperCase(WireDes)) then
                    Obj := CachedWireObj
                else
                begin
                    Obj := FindHarnessWire(TargetDoc, WireDes);
                    if (Obj <> nil) then
                    begin
                        CachedWireDes := WireDes;
                        CachedWireObj := Obj;
                        WiresUpdated := WiresUpdated + 1;
                    end
                    else if (Misses.IndexOf('wire:' + WireDes) < 0) then
                        Misses.Add('wire:' + WireDes);
                end;

                if (Obj <> nil) then
                begin
                    if (AnsiUpperCase(PName) <> 'COMMENT') then
                        UpsertSchParameter(Obj, PName, PVal);
                    ApplyHarnessWireProperty(Obj, PName, PVal);
                    ParamCount := ParamCount + 1;
                end;
            end
            else if (Kind = 'REROUTE') then
            begin
                // REROUTE|<WireDesignator>|AT|<des_x>|<des_y>|<com_x>|<com_y>|x1|y1|...
                // Moves an existing wire in place: UniqueID, parameters,
                // colour and library link survive (layout drawings keep
                // their links), unlike delete + recreate.
                WireDes := SpecField(Rec, 1);
                Obj := FindHarnessWire(TargetDoc, WireDes);
                if (Obj = nil) then
                    Misses.Add('wire:' + WireDes)
                else
                begin
                    des_x := StrToInt(SpecField(Rec, 3));
                    des_y := StrToInt(SpecField(Rec, 4));
                    com_x := StrToInt(SpecField(Rec, 5));
                    com_y := StrToInt(SpecField(Rec, 6));
                    start_fld := 7;
                    fld := start_fld;
                    vtx := 0;
                    while (SpecField(Rec, fld) <> '') do
                    begin
                        vtx := vtx + 1;
                        fld := fld + 2;
                    end;
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    Obj.VerticesCount := vtx;
                    fld := start_fld;
                    for j := 1 to vtx do
                    begin
                        Obj.Vertex[j] := Point(MilsToCoord(StrToInt(SpecField(Rec, fld))),
                                               MilsToCoord(StrToInt(SpecField(Rec, fld + 1))));
                        fld := fld + 2;
                    end;
                    if (Obj.Designator <> nil) then
                        Obj.Designator.Location := Point(MilsToCoord(des_x), MilsToCoord(des_y));
                    if (Obj.Comment <> nil) then
                        Obj.Comment.Location := Point(MilsToCoord(com_x), MilsToCoord(com_y));
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    Obj.GraphicallyInvalidate;
                    WiresUpdated := WiresUpdated + 1;
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'WIRECOLOR') then
            begin
                // WIRECOLOR|<WireDesignator>|<TColor>[|<secondary TColor>|<tertiary TColor>];
                // empty designator = last wire placed; an empty colour is left as it is
                WireDes := SpecField(Rec, 1);
                if (WireDes = '') then
                    Obj := LastWire
                else if (CachedWireObj <> nil) and (AnsiUpperCase(CachedWireDes) = AnsiUpperCase(WireDes)) then
                    Obj := CachedWireObj
                else
                begin
                    Obj := FindHarnessWire(TargetDoc, WireDes);
                    if (Obj <> nil) then
                    begin
                        CachedWireDes := WireDes;
                        CachedWireObj := Obj;
                    end;
                end;
                if (Obj = nil) then
                begin
                    if (Misses.IndexOf('wire:' + WireDes) < 0) then
                        Misses.Add('wire:' + WireDes);
                end
                else
                begin
                    if (SpecField(Rec, 2) <> '') then
                        Obj.Color := StrToInt(SpecField(Rec, 2));
                    // stripe colours (setters since 26.7); Altium draws them while the
                    // wire carries a 'Secondary Color' / 'Tertiary Color' parameter
                    if (SpecField(Rec, 3) <> '') then
                        Obj.SetState_SecondaryColor(StrToInt(SpecField(Rec, 3)));
                    if (SpecField(Rec, 4) <> '') then
                        Obj.SetState_TertiaryColor(StrToInt(SpecField(Rec, 4)));
                    Obj.GraphicallyInvalidate;
                end;
            end
            else if (Kind = 'WIREKIND') or (Kind = 'WIREPARAMVIS') then
            begin
                // WIREKIND|<WireDesignator>|<TComponentKind: 0 standard ... 5 standard no BOM>
                // WIREPARAMVIS|<WireDesignator>|<ParamName>|<1 hidden, 0 shown>
                // empty designator = last wire placed
                WireDes := SpecField(Rec, 1);
                if (WireDes = '') then
                    Obj := LastWire
                else if (CachedWireObj <> nil) and (AnsiUpperCase(CachedWireDes) = AnsiUpperCase(WireDes)) then
                    Obj := CachedWireObj
                else
                begin
                    Obj := FindHarnessWire(TargetDoc, WireDes);
                    if (Obj <> nil) then
                    begin
                        CachedWireDes := WireDes;
                        CachedWireObj := Obj;
                    end;
                end;
                if (Obj = nil) then
                begin
                    if (Misses.IndexOf('wire:' + WireDes) < 0) then
                        Misses.Add('wire:' + WireDes);
                end
                else if (Kind = 'WIREKIND') then
                begin
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    // no ComponentKind property in DelphiScript: the setter
                    Obj.SetState_ComponentKind(StrToInt(SpecField(Rec, 2)));
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    KindCount := KindCount + 1;
                end
                else if (SetSchParameterHidden(Obj, SpecField(Rec, 2), SpecField(Rec, 3) = '1') = 0) then
                    Misses.Add('parameter:' + WireDes + '.' + SpecField(Rec, 2))
                else
                    ParamCount := ParamCount + 1;
            end
            else if (Kind = 'CLEARHIDDEN') then
                // CLEARHIDDEN|<ConnDes> - empty the cavities of pins hidden
                // on their part of a multi-part connector
                HiddenCleared := HiddenCleared + ClearHiddenCavityParts(TargetDoc, SpecField(Rec, 1))
            else if (Kind = 'CAVITYCRIMP') or (Kind = 'CAVITYPART') then
            begin
                // CAVITYPART|<ConnDes>|<PinDes>|<Type 0-3>|<PartNumber>|<SourceLibraryName>|<DatabaseTableName>|<Description>[|Name|Value...]
                //   type 0 crimp, 1 seal, 2 plug, 3 other; empty PartNumber = empty the slot
                // CAVITYCRIMP|<ConnDes>|<PinDes>|<PartNumber>[|<SourceLibraryName>[|<DatabaseTableName>[|Name|Value...]]]
                //   older form of a type 0 part
                ConnDes := SpecField(Rec, 1);
                PName   := SpecField(Rec, 2);
                if (Kind = 'CAVITYPART') then
                begin
                    CavType  := StrToInt(SpecField(Rec, 3));
                    PVal     := SpecField(Rec, 4);
                    SrcLib   := SpecField(Rec, 5);
                    DbTbl    := SpecField(Rec, 6);
                    PartDesc := SpecField(Rec, 7);
                    fld := 8;
                end
                else
                begin
                    CavType  := 0;
                    PVal     := SpecField(Rec, 3);
                    SrcLib   := SpecField(Rec, 4);
                    DbTbl    := SpecField(Rec, 5);
                    PartDesc := '';
                    fld := 6;
                end;
                // The part (of a multi-part connector) that shows the pin
                Obj := FindComponentWithPin(TargetDoc, ConnDes, PName);
                if (Obj = nil) then
                    Obj := FindPlacedComponent(TargetDoc, ConnDes);
                if (Obj = nil) then
                begin
                    if (Misses.IndexOf('connector:' + ConnDes) < 0) then
                        Misses.Add('connector:' + ConnDes);
                end
                else if not AddCavityPart(Obj, ConnDes, PName, CavType, PVal, SrcLib, DbTbl,
                                          PartDesc, Rec, fld, Cleared, LengthsKept) then
                    Misses.Add('pin:' + ConnDes + '.' + PName)
                else if (PVal <> '') then
                begin
                    CavPartCount := CavPartCount + 1;
                    if (CavType = 0) then
                        CrimpCount := CrimpCount + 1;
                end;
            end
            else if (Kind = 'ASSOCPART') or (Kind = 'ASSOCPARTP') then
            begin
                // ASSOCPART|<Connector or splice designator>|<PartNumber>|<SourceLibraryName>|<DatabaseTableName>|<Description>[|Name|Value...]
                // ASSOCPARTP|<Connector designator>|<part id, 1 = A>|<PartNumber>|... (the
                // part of a multi-part connector; ASSOCPART takes the first part found)
                // Boots, backshells, heat shrink... The first record for an
                // owner in a run replaces its associated parts; an empty
                // PartNumber only removes them.
                fld := 0;
                if (Kind = 'ASSOCPARTP') then fld := 1;
                ConnDes := SpecField(Rec, 1);
                PVal    := SpecField(Rec, 2 + fld);
                PName   := '';
                if (fld = 1) then
                begin
                    PName := PartSuffix(SpecField(Rec, 2));
                    Obj := FindPlacedPart(TargetDoc, ConnDes, StrToInt(SpecField(Rec, 2)));
                end
                else
                    Obj := FindPlacedComponent(TargetDoc, ConnDes);
                if (Obj = nil) and (fld = 0) then
                    Obj := FindHarnessSplice(TargetDoc, ConnDes);
                if (Obj = nil) then
                begin
                    if (Misses.IndexOf('owner:' + ConnDes + PName) < 0) then
                        Misses.Add('owner:' + ConnDes + PName);
                end
                else
                begin
                    if (Cleared.IndexOf('ASSOC:' + AnsiUpperCase(ConnDes + PName)) < 0) then
                    begin
                        Obj.RemoveAllAssociatedParts;
                        Cleared.Add('ASSOC:' + AnsiUpperCase(ConnDes + PName));
                    end;
                    if (PVal <> '') then
                    begin
                        Prim := NewHarnessPart(PVal, SpecField(Rec, 3 + fld), SpecField(Rec, 4 + fld), SpecField(Rec, 5 + fld));
                        if (Prim <> nil) then
                        begin
                            ApplySpecParameters(Prim, Rec, 6 + fld);
                            Obj.AddAssociatedPart(Prim);
                            AssocCount := AssocCount + 1;
                        end;
                    end;
                end;
            end
            else if (Kind = 'TWIST') or (Kind = 'SHIELD') or (Kind = 'CABLE') then
            begin
                // TWIST|x1|y1|x2|y2|<rotation 0-3>[|<Designator>]
                // SHIELD|x1|y1|x2|y2|<rotation 0-3>|<style: 0 shield, 1 shield with connection>[|<Designator>]
                // CABLE|x1|y1|x2|y2|<rotation 0-3>|<Designator>|<Comment>|<PartNumber>|<SourceLibraryName>[|Name|Value...]
                // A rectangle across the wires; Altium links every wire it
                // touches. The records after it go to this object, to none if it
                // failed. Without a P11PICK before it, an identical rectangle or
                // the same designator is updated (moved / resized) instead of
                // placed again.
                RX1 := MinInt(StrToInt(SpecField(Rec, 1)), StrToInt(SpecField(Rec, 3)));
                RY1 := MinInt(StrToInt(SpecField(Rec, 2)), StrToInt(SpecField(Rec, 4)));
                RX2 := MaxInt(StrToInt(SpecField(Rec, 1)), StrToInt(SpecField(Rec, 3)));
                RY2 := MaxInt(StrToInt(SpecField(Rec, 2)), StrToInt(SpecField(Rec, 4)));
                if (Kind = 'TWIST') then j := 93
                else if (Kind = 'SHIELD') then j := 92
                else j := 98;
                Obj := nil;
                LastRectObj := nil;
                if (PickMode = 'UID') then
                    Obj := P11FindArea(TargetDoc, j, PickUid)
                else if (PickMode = '') then
                begin
                    if (j = 98) and (SpecField(Rec, 6) <> '') then
                        Obj := FindHarnessCable(TargetDoc, SpecField(Rec, 6));
                    if (j = 93) and (SpecField(Rec, 6) <> '') then
                        Obj := FindHarnessByChildDesignator(TargetDoc, j, SpecField(Rec, 6));
                    if (j = 92) and (SpecField(Rec, 7) <> '') then
                        Obj := FindHarnessByChildDesignator(TargetDoc, j, SpecField(Rec, 7));
                    if (Obj = nil) then
                        Obj := FindHarnessRect(TargetDoc, j, RX1, RY1, RX2, RY2);
                end;
                FoundOnSheet := (Obj <> nil);
                if FoundOnSheet then
                begin
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    UnchangedCount := UnchangedCount + 1;
                end
                else if (PickMode = 'UID') then
                    Misses.Add(LowerCase(Kind) + ':' + PickUid)
                else
                    Obj := SchServer.SchObjectFactory(j, eCreate_Default);
                PickMode := '';
                if (Obj <> nil) then
                begin
                    // Only a new object or a changed rectangle, rotation or
                    // shield style needs the links recomputed
                    if not FoundOnSheet then
                        GeoChanged := True
                    else if (CoordToMils(MinInt(Obj.Location.X, Obj.Corner.X)) <> RX1) or
                            (CoordToMils(MinInt(Obj.Location.Y, Obj.Corner.Y)) <> RY1) or
                            (CoordToMils(MaxInt(Obj.Location.X, Obj.Corner.X)) <> RX2) or
                            (CoordToMils(MaxInt(Obj.Location.Y, Obj.Corner.Y)) <> RY2) then
                        GeoChanged := True
                    else if (SpecField(Rec, 5) <> '') and (Obj.Orientation <> StrToInt(SpecField(Rec, 5))) then
                        GeoChanged := True
                    else if (j = 92) and (SpecField(Rec, 6) <> '') and (Obj.Style <> StrToInt(SpecField(Rec, 6))) then
                        GeoChanged := True;
                    Obj.Location := Point(MilsToCoord(RX1), MilsToCoord(RY1));
                    Obj.Corner   := Point(MilsToCoord(RX2), MilsToCoord(RY2));
                    if (SpecField(Rec, 5) <> '') then
                        Obj.Orientation := StrToInt(SpecField(Rec, 5));
                    if (j = 92) and (SpecField(Rec, 6) <> '') then
                        Obj.Style := StrToInt(SpecField(Rec, 6));
                    if (j = 98) then
                    begin
                        if (SpecField(Rec, 6) <> '') then
                            Obj.Designator.Text := SpecField(Rec, 6);
                        if (SpecField(Rec, 7) <> '') then
                            Obj.Comment.Text := SpecField(Rec, 7);
                        if (SpecField(Rec, 8) <> '') then
                            Obj.DesignItemId := SpecField(Rec, 8);
                        if (SpecField(Rec, 9) <> '') then
                            Obj.SourceLibraryName := SpecField(Rec, 9);
                    end;
                    if FoundOnSheet then
                    begin
                        SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                        Obj.GraphicallyInvalidate;
                    end
                    else
                    begin
                        TargetDoc.RegisterSchObjectInContainer(Obj);
                        SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                            SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    end;
                    // Cable parameters (MPN, Description...); cables, unlike
                    // cavity parts, keep a Description parameter
                    if (j = 98) then
                        ApplySpecParameters(Obj, Rec, 10);
                    // Twist / shield designator (after registration: the
                    // designator object exists once the object is placed)
                    if (j = 93) then PName := SpecField(Rec, 6)
                    else if (j = 92) then PName := SpecField(Rec, 7)
                    else PName := '';
                    if (PName <> '') and not SetChildDesignator(Obj, PName) then
                        Misses.Add('designator:' + PName);
                    LastRectObj := Obj;
                    if (j = 93) then TwistCount := TwistCount + 1
                    else if (j = 92) then ShieldCount := ShieldCount + 1
                    else CableCount := CableCount + 1;
                end;
            end
            else if (Kind = 'KEEPASPECT') then
            begin
                // KEEPASPECT|<1 locked, 0 free>: the aspect-ratio lock of the twist,
                // shield or cable of the record before (26.12+). Locking snaps the
                // rectangle to the ratio; unlocked, a resize in Altium stays free
                if (LastRectObj <> nil) then
                begin
                    LastRectObj.SetState_KeepAspect(SpecField(Rec, 1) = '1');
                    LastRectObj.GraphicallyInvalidate;
                    GeoChanged := True;
                end
                else
                    Misses.Add('keep_aspect: no twist, shield or cable before it');
            end
            else if (Kind = 'RELINK') then
                // RELINK - reload the sheet: recomputes twist/shield/cable/
                // wire break links even without a geometry change (objects
                // copied in the GUI keep their source's links until then),
                // and the project compiler only sees changed wire parameters
                // and cavity parts after a reload
                begin
                    GeoChanged := True;
                    ForceReload := True;
                end
            else if (Kind = 'LABELTEXT') then
            begin
                // LABELTEXT|x|y|<old text, empty = any>|<new text>
                Obj := FindLabelAt(TargetDoc, StrToInt(SpecField(Rec, 1)), StrToInt(SpecField(Rec, 2)), SpecField(Rec, 3));
                if (Obj = nil) then
                    Misses.Add('label@' + SpecField(Rec, 1) + ',' + SpecField(Rec, 2) + ':' + SpecField(Rec, 3))
                else
                begin
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    Obj.Text := SpecField(Rec, 4);
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    Obj.GraphicallyInvalidate;
                    LabelsUpdated := LabelsUpdated + 1;
                end;
            end
            else if (Kind = 'DESIGNATOR') then
            begin
                // DESIGNATOR|<UniqueId>|<new designator>|<show name: '', 0 or 1>|<part only: '', 1>
                // Renames a connector, wire, splice or cable (its Designator) or a
                // no-connect (its name) in place, found by UniqueId. The
                // other parts of a multi-part connector are renamed with it
                // (they are one component) unless part only is 1.
                Obj := FindHarnessObjectByUid(TargetDoc, SpecField(Rec, 1));
                if (Obj = nil) then
                    Misses.Add('unique_id:' + SpecField(Rec, 1))
                else
                begin
                    if (Obj.ObjectId = 81) and (SpecField(Rec, 4) <> '1') then
                    begin
                        Sibs := SiblingParts(TargetDoc, Obj, PlacedDesignator(Obj));
                        for j := 0 to Sibs.Count - 1 do
                        begin
                            Prim := Sibs[j];
                            SchServer.RobotManager.SendMessage(Prim.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                            if (Prim.Designator <> nil) then
                                Prim.Designator.Text := SpecField(Rec, 2);
                            SchServer.RobotManager.SendMessage(Prim.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                            Prim.GraphicallyInvalidate;
                            DesUpdated := DesUpdated + 1;
                        end;
                        Sibs.Free;
                    end;
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    if (Obj.ObjectId = 94) then
                    begin
                        Obj.Text := SpecField(Rec, 2);
                        if (SpecField(Rec, 3) = '1') then
                            Obj.ShowName := True
                        else if (SpecField(Rec, 3) = '0') then
                            Obj.ShowName := False;
                    end
                    else if (Obj.Designator <> nil) then
                        Obj.Designator.Text := SpecField(Rec, 2);
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    Obj.GraphicallyInvalidate;
                    DesUpdated := DesUpdated + 1;
                end;
            end
            else if (Kind = 'REMOVE') then
            begin
                // REMOVE|UID|<UniqueId>, REMOVE|WIRE / SPLICE / NOCONNECT|<designator
                // or no-connect name>, REMOVE|TEXT|x|y|<text> or
                // REMOVE|CONNECTOR|<UniqueId of a connector part> - deletes one
                // harness wire, splice, no-connect, sheet text, note, frame,
                // picture (UID: never a connector) or connector part (only
                // CONNECTOR, which the server sends for connectors no wire
                // touches; its pins, cavity parts and associated parts go with it)
                PName := SpecField(Rec, 1);
                PVal := SpecField(Rec, 2);
                Obj := nil;
                if (PName = 'TEXT') then
                begin
                    Obj := FindLabelAt(TargetDoc, StrToInt(SpecField(Rec, 2)), StrToInt(SpecField(Rec, 3)), SpecField(Rec, 4));
                    PVal := SpecField(Rec, 2) + ',' + SpecField(Rec, 3) + ':' + SpecField(Rec, 4);
                end
                else if (PName = 'UID') then
                begin
                    Obj := FindHarnessObjectByUid(TargetDoc, PVal);
                    if (Obj = nil) then
                        Obj := FindSheetObjectByUid(TargetDoc, PVal);
                    if (Obj <> nil) then
                        if (Obj.ObjectId = 81) then
                            Obj := nil;
                end
                else if (PName = 'CONNECTOR') then
                begin
                    Obj := FindHarnessObjectByUid(TargetDoc, PVal);
                    if (Obj <> nil) then
                        if (Obj.ObjectId <> 81) then
                            Obj := nil;
                end
                else if (PName = 'WIRE') then
                    Obj := FindHarnessWire(TargetDoc, PVal)
                else if (PName = 'SPLICE') then
                    Obj := FindHarnessSplice(TargetDoc, PVal)
                else if (PName = 'NOCONNECT') then
                    Obj := FindHarnessNoConnect(TargetDoc, PVal);
                if (Obj = nil) then
                    Misses.Add('remove:' + LowerCase(PName) + ':' + PVal)
                else
                begin
                    if (CachedWireObj = Obj) then
                    begin
                        CachedWireObj := nil;
                        CachedWireDes := '';
                    end;
                    if (LastWire = Obj) then
                        LastWire := nil;
                    Obj.GraphicallyInvalidate;
                    TargetDoc.RemoveSchObject(Obj);
                    SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    RemovedCount := RemovedCount + 1;
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'NOTE') then
            begin
                if PlaceSheetNote(TargetDoc, Rec, Misses) then
                    NotesPlaced := NotesPlaced + 1;
            end
            else if (Kind = 'NOTEUPD') then
            begin
                if UpdateSheetNote(TargetDoc, Rec, Misses) then
                    NotesUpdated := NotesUpdated + 1;
            end
            else if (Kind = 'MOVEOBJ') then
            begin
                if MoveSheetObject(TargetDoc, Rec, Misses) then
                    ObjectsMoved := ObjectsMoved + 1;
            end
            else if (Kind = 'SETVERTS') then
            begin
                if SetSheetVertices(TargetDoc, Rec, Misses) then
                    ObjectsMoved := ObjectsMoved + 1;
            end
            else if (Kind = 'WIREBREAK') then
            begin
                // WIREBREAK|x|y[|<style 0 left, 1 right>|<orientation 0-3>] - on a
                // free wire end; it takes the wire's designator, and wires
                // with the same designator on other sheets of the project
                // become one connection. A break already at x, y gets the
                // style / orientation given (empty = unchanged).
                RX1 := StrToInt(SpecField(Rec, 1));
                RY1 := StrToInt(SpecField(Rec, 2));
                Obj := FindWireBreakAt(TargetDoc, RX1, RY1);
                if (Obj <> nil) then
                begin
                    if (SpecField(Rec, 3) = '') and (SpecField(Rec, 4) = '') then
                        UnchangedCount := UnchangedCount + 1
                    else
                    begin
                        SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                        if (SpecField(Rec, 3) <> '') then
                            Obj.Style := StrToInt(SpecField(Rec, 3));
                        if (SpecField(Rec, 4) <> '') then
                            Obj.Orientation := StrToInt(SpecField(Rec, 4));
                        SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                        Obj.GraphicallyInvalidate;
                        BreaksUpdated := BreaksUpdated + 1;
                    end;
                end
                else
                begin
                    Obj := SchServer.SchObjectFactory(106, eCreate_Default);
                    if (Obj <> nil) then
                    begin
                        Obj.Location := Point(MilsToCoord(RX1), MilsToCoord(RY1));
                        if (SpecField(Rec, 3) <> '') then
                            Obj.Style := StrToInt(SpecField(Rec, 3));
                        if (SpecField(Rec, 4) <> '') then
                            Obj.Orientation := StrToInt(SpecField(Rec, 4));
                        TargetDoc.RegisterSchObjectInContainer(Obj);
                        SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                            SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                        BreakCount := BreakCount + 1;
                        GeoChanged := True;
                    end;
                end;
            end
            else if (Kind = 'P11LENGTH') then
            begin
                // P11LENGTH|CAVITY|<ConnDes>|<PinDes>|<Name>|<value>
                // P11LENGTH|NCUID|<unique id>|<Name>|<value>
                // P11LENGTH|NCAT|<x>|<y>|<no-connect name>|<Name>|<value>
                // Name StripLength or PullOffLength; value in internal units, '' removes it
                if (SpecField(Rec, 1) = 'CAVITY') then
                begin
                    ConnDes := SpecField(Rec, 2);
                    PName := SpecField(Rec, 3);
                    Obj := FindComponentWithPin(TargetDoc, ConnDes, PName);
                    if (Obj = nil) then
                        Misses.Add('pin:' + ConnDes + '.' + PName)
                    else if not P11SetCavityLength(Obj, PName, SpecField(Rec, 4), SpecField(Rec, 5)) then
                        Misses.Add('pin:' + ConnDes + '.' + PName);
                end
                else if (SpecField(Rec, 1) = 'NCUID') then
                begin
                    Obj := FindHarnessObjectByUid(TargetDoc, SpecField(Rec, 2));
                    if (Obj <> nil) then
                        if (Obj.ObjectId <> 94) then
                            Obj := nil;
                    if (Obj = nil) then
                        Misses.Add('no_connect:' + SpecField(Rec, 2))
                    else
                        P11SetLength(Obj, SpecField(Rec, 3), SpecField(Rec, 4));
                end
                else
                begin
                    RX1 := StrToInt(SpecField(Rec, 2));
                    RY1 := StrToInt(SpecField(Rec, 3));
                    PName := SpecField(Rec, 4);
                    Obj := P11FindNoConnectAt(TargetDoc, RX1, RY1, PName);
                    if (Obj = nil) then
                        Misses.Add('no_connect:' + PName)
                    else
                        P11SetLength(Obj, SpecField(Rec, 5), SpecField(Rec, 6));
                end;
            end
            else if (Kind = 'P11TAP') then
            begin
                // P11TAP|<Designator>|<x>|<y>|<orientation 0-3>; the sheet is always
                // reloaded after it, which links the wire through the tap
                if P11PlaceTap(TargetDoc, Rec) then
                begin
                    GeoChanged := True;
                    ForceReload := True;
                end
                else
                    Misses.Add('tap:' + SpecField(Rec, 1));
            end
            else if (Kind = 'P11TURN') then
            begin
                // P11TURN|<unique id>|<orientation 0-3>|<mirrored 1/0>|<x_mils>|<y_mils>
                // ('' leaves that as it is)
                Obj := P11FindConnector(TargetDoc, SpecField(Rec, 1), '');
                if (Obj = nil) then
                    Misses.Add('connector:' + SpecField(Rec, 1))
                else
                begin
                    if (SpecField(Rec, 4) <> '') then
                    begin
                        SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                        Obj.MoveByXY(MilsToCoord(StrToInt(SpecField(Rec, 4))) - Obj.Location.X, MilsToCoord(StrToInt(SpecField(Rec, 5))) - Obj.Location.Y);
                        SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                        MovedCount := MovedCount + 1;
                    end;
                    P11TurnConnector(Obj, SpecField(Rec, 2), SpecField(Rec, 3));
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'P11CONNKIND') then
            begin
                // P11CONNKIND|<unique id>|<TComponentKind>: that part; or
                // P11CONNKIND||<TComponentKind>|<Designator>: every part of a connector
                // placed or copied by this call
                ConnDes := SpecField(Rec, 3);
                Obj := P11FindConnector(TargetDoc, SpecField(Rec, 1), ConnDes);
                if (Obj = nil) then
                    Misses.Add('connector:' + SpecField(Rec, 1) + ConnDes)
                else
                begin
                    P11SetConnectorKind(Obj, StrToInt(SpecField(Rec, 2)));
                    if (ConnDes <> '') then
                    begin
                        Sibs := SiblingParts(TargetDoc, Obj, ConnDes);
                        for j := 0 to Sibs.Count - 1 do
                        begin
                            Prim := Sibs[j];
                            P11SetConnectorKind(Prim, StrToInt(SpecField(Rec, 2)));
                        end;
                        Sibs.Free;
                    end;
                end;
            end
            else if (Kind = 'P11AREA') then
            begin
                // P11AREA|<unique id>|<TComponentKind>|<part number>|<library>[|Name|Value...]:
                // data of a twist, shield or cable; '' = the one of the record before
                Obj := LastRectObj;
                if (SpecField(Rec, 1) <> '') then
                    Obj := FindSheetObjectByUid(TargetDoc, SpecField(Rec, 1));
                if (Obj <> nil) then
                    if (Obj.ObjectId <> 92) and (Obj.ObjectId <> 93) and (Obj.ObjectId <> 98) then
                        Obj := nil;
                if (Obj <> nil) then
                    P11SetAreaData(Obj, Rec)
                else
                    Misses.Add('area_data:' + SpecField(Rec, 1));
            end
            else if (Kind = 'P11PICK') then
            begin
                // P11PICK|UID|<unique id>: the next TWIST, SHIELD or CABLE changes that
                // object; P11PICK|NEW: it places a new one, whatever is there already
                PickMode := SpecField(Rec, 1);
                PickUid := SpecField(Rec, 2);
            end
            else if (Kind = 'P11COMMENT') then
            begin
                // P11COMMENT|<unique id>|<text>: comment of a cable (a twist or shield
                // has none a script can reach)
                Obj := P11FindArea(TargetDoc, 98, SpecField(Rec, 1));
                if (Obj = nil) then
                    Misses.Add('cable:' + SpecField(Rec, 1))
                else
                begin
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    Obj.Comment.Text := SpecField(Rec, 2);
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    Obj.GraphicallyInvalidate;
                end;
            end
            else if (Kind = 'P11DOC') then
            begin
                // P11DOC|<THarnessLengthUnit>: the unit the wiring diagram shows lengths in
                SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                TargetDoc.SetState_LengthUnit(StrToInt(SpecField(Rec, 1)));
                SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
            end;
        end;

        SchServer.ProcessControl.PostProcess(TargetDoc, '');
        TargetDoc.GraphicallyInvalidate;

        Saved := P1SaveDocument(ServerDoc);
        DocName := TargetDoc.DocumentName;

        // Altium links twists, shields, cables and wire breaks to the wires
        // under them (and drain wires to a shield's pin) only when it loads
        // a wiring diagram; nothing else found recomputes them. So after a
        // geometry change on a sheet that has such objects, close the saved
        // document, open it again and save the recomputed links.
        if Saved and GeoChanged and (AnsiUpperCase(ExtractFileExt(TargetDocPath)) = '.WIRDOC') then
        begin
            Iter := TargetDoc.SchIterator_Create;
            Iter.AddFilter_ObjectSet(MkSet(92, 93, 98, 106));
            Obj := Iter.FirstSchObject;
            TargetDoc.SchIterator_Destroy(Iter);
            if (Obj <> nil) or ForceReload then
            begin
                TargetDoc := nil;
                Client.CloseDocument(ServerDoc);
                ServerDoc := Client.OpenDocument('HarnessWiringDiagram', TargetDocPath);
                if (ServerDoc <> nil) then
                begin
                    Client.ShowDocument(ServerDoc);
                    Relinked := P1SaveDocument(ServerDoc);
                end;
                Saved := Relinked;
            end;
        end;

        InfoStr := '';
        for j := 0 to Misses.Count - 1 do
        begin
            if (j > 0) then InfoStr := InfoStr + ', ';
            InfoStr := InfoStr + '"' + JSONEscapeString(Misses[j]) + '"';
        end;

        if (Misses.Count = 0) and Saved then
            Result := '{"success": true'
        else
            Result := '{"success": false';
        if Saved then
            Result := Result + ', "saved": true'
        else
            Result := Result + ', ' + P1NotSavedFields(TargetDocPath);
        Result := Result + ', "sheet": "' + JSONEscapeString(DocName) +
                  '", "wires": ' + IntToStr(WireCount) +
                  ', "wires_updated": ' + IntToStr(WiresUpdated) +
                  ', "parameters_set": ' + IntToStr(ParamCount) +
                  ', "parameters_deleted": ' + IntToStr(ParamDelCount) +
                  ', "texts_shown_or_hidden": ' + IntToStr(TextVisCount) +
                  ', "crimps": ' + IntToStr(CrimpCount) +
                  ', "cavity_parts": ' + IntToStr(CavPartCount) +
                  ', "crimp_lengths_kept": ' + IntToStr(LengthsKept) +
                  ', "associated_parts": ' + IntToStr(AssocCount) +
                  ', "twists": ' + IntToStr(TwistCount) +
                  ', "shields": ' + IntToStr(ShieldCount) +
                  ', "cables": ' + IntToStr(CableCount) +
                  ', "wire_breaks": ' + IntToStr(BreakCount) +
                  ', "wire_breaks_updated": ' + IntToStr(BreaksUpdated) +
                  ', "wire_kinds_set": ' + IntToStr(KindCount) +
                  ', "hidden_pins_cleared": ' + IntToStr(HiddenCleared) +
                  ', "already_placed": ' + IntToStr(UnchangedCount) +
                  ', "labels_updated": ' + IntToStr(LabelsUpdated) +
                  ', "designators_updated": ' + IntToStr(DesUpdated) +
                  ', "removed": ' + IntToStr(RemovedCount) +
                  ', "relinked": ' + LowerCase(BoolToStr(Relinked, True)) +
                  ', "components_updated": ' + IntToStr(CompsUpdated) +
                  ', "connectors_placed": ' + IntToStr(NewConnCount) +
                  ', "connectors_moved": ' + IntToStr(MovedCount) +
                  ', "splices": ' + IntToStr(SpliceCount) +
                  ', "no_connects": ' + IntToStr(NcCount) +
                  ', "labels": ' + IntToStr(NetCount) +
                  ', "parts": ' + IntToStr(PartCount) +
                  ', "rectangles": ' + IntToStr(RectCount) +
                  ', "copied": ' + IntToStr(CopyCount) +
                  ', "notes": ' + IntToStr(NotesPlaced) +
                  ', "notes_updated": ' + IntToStr(NotesUpdated) +
                  ', "objects_moved": ' + IntToStr(ObjectsMoved) +
                  ', "not_found": [' + InfoStr + ']}';
    finally
        CopyTxtNew.Free;
        CopyTxtOld.Free;
        CopyDesNew.Free;
        CopyDesOld.Free;
        Cleared.Free;
        Misses.Free;
        Spec.Free;
    end;
end;

// Convert all eNetLabel (RECORD 25) objects back to standard text strings (eLabel / RECORD 4)
function ExecuteConvertNetlabelsToText(RootDir: String; TargetDocPath: String): String;
var
    TargetDoc: ISch_Document;
    ServerDoc: IServerDocument;
    Iter: ISch_Iterator;
    Obj: ISch_BasicContainer;
    NetLabelList: TList;
    NewLabel: ISch_Label;
    i: Integer;
    ConvCount: Integer;
    Loc: TPoint;
    Txt: String;
    Ori: Integer;
begin
    ConvCount := 0;
    try
        if (TargetDocPath = '') then
        begin
            Result := '{"success": false, "error": "document_path is required"}';
            Exit;
        end;
        TargetDocPath := StringReplace(TargetDocPath, '/', '\', REPLACEALL);
        TargetDoc := nil;
        ServerDoc := FindOpenDocument(TargetDocPath);
        if (ServerDoc = nil) then
            ServerDoc := Client.OpenDocument('HarnessWiringDiagram', TargetDocPath);
        if ServerDoc <> nil then
        begin
            Client.ShowDocument(ServerDoc);
            TargetDoc := SchServer.GetSchDocumentByPath(TargetDocPath);
        end;

        if (TargetDoc = nil) or (NormalizedPath(TargetDoc.DocumentName) <> NormalizedPath(TargetDocPath)) then
        begin
            Result := '{"success": false, "error": "could not open requested document: ' + JSONEscapeString(TargetDocPath) + '"}';
            Exit;
        end;

        SchServer.ProcessControl.PreProcess(TargetDoc, '');
        try
            NetLabelList := TList.Create;
            try
                Iter := TargetDoc.SchIterator_Create;
                Iter.AddFilter_ObjectSet(MkSet(eNetLabel));
                Obj := Iter.FirstSchObject;
                while (Obj <> nil) do
                begin
                    NetLabelList.Add(Obj);
                    Obj := Iter.NextSchObject;
                end;
                TargetDoc.SchIterator_Destroy(Iter);

                for i := 0 to NetLabelList.Count - 1 do
                begin
                    Obj := NetLabelList[i];
                    if (Obj <> nil) then
                    begin
                        Loc := Obj.Location;
                        Txt := Obj.Text;
                        Ori := 0;
                        try
                            Ori := Obj.Orientation;
                        except
                        end;

                        // Remove NetLabel primitive
                        Obj.GraphicallyInvalidate;
                        TargetDoc.RemoveSchObject(Obj);
                        SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                            SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);

                        // Create standard text string (eLabel = ISch_Label = RECORD 4)
                        NewLabel := SchServer.SchObjectFactory(eLabel, eCreate_GlobalCopy);
                        if (NewLabel <> nil) then
                        begin
                            NewLabel.Location := Loc;
                            NewLabel.Text := Txt;
                            try
                                NewLabel.Orientation := Ori;
                            except
                            end;
                            try
                                NewLabel.Color := 8388608;
                            except
                            end;
                            TargetDoc.RegisterSchObjectInContainer(NewLabel);
                            SchServer.RobotManager.SendMessage(TargetDoc.I_ObjectAddress, c_BroadCast,
                                SCHM_PrimitiveRegistration, NewLabel.I_ObjectAddress);
                            ConvCount := ConvCount + 1;
                        end;
                    end;
                end;
            finally
                NetLabelList.Free;
            end;
        finally
            SchServer.ProcessControl.PostProcess(TargetDoc, '');
        end;

        TargetDoc.GraphicallyInvalidate;

        if (ServerDoc = nil) and (TargetDoc <> nil) then
            ServerDoc := FindOpenDocument(TargetDoc.DocumentName);

        if P1SaveDocument(ServerDoc) then
            Result := '{"success": true, "saved": true'
        else
            Result := '{"success": false, ' + P1NotSavedFields(TargetDocPath);
        Result := Result + ', "converted_count": ' + IntToStr(ConvCount) +
                  ', "document": "' + StringReplace(TargetDoc.DocumentName, '\', '\\', REPLACEALL) + '"}';
    except
        Result := '{"success": false, "error": "Exception occurred during netlabel conversion"}';
        LogScriptError('Error in ExecuteConvertNetlabelsToText');
    end;
end;

// get_sheet_style: read-only report of a .WirDoc / .SchDoc sheet size.
// Returns the TSheetStyle ordinal (the server turns it into a name), the
// custom-sheet flag, orientation and the sheet extent in mils. The target is
// found by full path; it is opened only when it is not open yet (re-opening
// an open document reloads it and drops unsaved edits) and is never saved.
function ExecuteGetSheetStyle(TargetDocPath: String): String;
var
    TargetDoc : ISch_Document;
    ServerDoc : IServerDocument;
    OpenKind  : String;
    Opened    : String;
    UseCustom : String;
begin
    Result := '';
    Opened := 'false';
    try
        if (TargetDocPath = '') then
        begin
            Result := '{"success": false, "error": "document_path is required"}';
            Exit;
        end;
        TargetDocPath := StringReplace(TargetDocPath, '/', '\', REPLACEALL);
        if (LowerCase(ExtractFileExt(TargetDocPath)) = '.wirdoc') then
            OpenKind := 'HarnessWiringDiagram'
        else
            OpenKind := 'SCH';

        TargetDoc := nil;
        ServerDoc := FindOpenDocument(TargetDocPath);
        if (ServerDoc = nil) then
        begin
            ServerDoc := Client.OpenDocument(OpenKind, TargetDocPath);
            if (ServerDoc <> nil) then
                Opened := 'true';
        end;
        if (ServerDoc <> nil) then
        begin
            Client.ShowDocument(ServerDoc);
            TargetDoc := SchServer.GetSchDocumentByPath(TargetDocPath);
        end;

        if (TargetDoc = nil) or (NormalizedPath(TargetDoc.DocumentName) <> NormalizedPath(TargetDocPath)) then
        begin
            Result := '{"success": false, "error": "could not open requested document: ' + JSONEscapeString(TargetDocPath) + '"}';
            Exit;
        end;

        if TargetDoc.UseCustomSheet then
            UseCustom := 'true'
        else
            UseCustom := 'false';

        Result := '{"success": true' +
                  ', "document": "' + JSONEscapeString(TargetDoc.DocumentName) + '"' +
                  ', "sheet_style_index": ' + IntToStr(TargetDoc.SheetStyle) +
                  ', "use_custom_sheet": ' + UseCustom +
                  ', "orientation_index": ' + IntToStr(TargetDoc.WorkspaceOrientation) +
                  ', "sheet_size_x_mils": ' + IntToStr(Round(CoordToMils(TargetDoc.SheetSizeX))) +
                  ', "sheet_size_y_mils": ' + IntToStr(Round(CoordToMils(TargetDoc.SheetSizeY))) +
                  ', "opened": ' + Opened + '}';
    except
        Result := '{"success": false, "error": "Exception occurred while reading the sheet style"}';
        LogScriptError('Error in ExecuteGetSheetStyle');
    end;
end;

function ExecuteConvertNetlabelsToTextCommand(RequestData: TStringList): String;
var
    i: Integer;
    DocPath: String;
begin
    DocPath := '';
    if (RequestData <> nil) then
    begin
        for i := 0 to RequestData.Count - 1 do
        begin
            if (Pos('"document_path"', RequestData[i]) > 0) then
            begin
                DocPath := JSONLineValue(RequestData[i]);
                DocPath := StringReplace(DocPath, '/', '\', REPLACEALL);
            end;
        end;
    end;
    Result := ExecuteConvertNetlabelsToText(ROOT_DIR, DocPath);
end;

// get_sheet_style: "document_path" (required, full path to a .WirDoc/.SchDoc)
function ExecuteGetSheetStyleCommand(RequestData: TStringList): String;
var
    i: Integer;
    DocPath: String;
begin
    DocPath := '';
    if (RequestData <> nil) then
    begin
        for i := 0 to RequestData.Count - 1 do
        begin
            if (Pos('"document_path"', RequestData[i]) > 0) then
                DocPath := JSONLineValue(RequestData[i]);
        end;
    end;
    Result := ExecuteGetSheetStyle(DocPath);
end;


// harness_wire_pins: "document_path" (.WirDoc). Read-only: the connector pins
// each wire of the sheet is attached to, as Altium's harness compile sees them
// (IDocument.DM_Nets: one net per wire, named after it; DM_Pins holds only
// component pins, splices / no-connects / wire breaks are left out). Compiles
// the document; its harness project must be open. Nothing is opened or saved.
function ExecuteHarnessWirePinsCommand(RequestData: TStringList): String;
var
    i, k, m     : Integer;
    WpPath      : String;
    WpProject   : IProject;
    WpDoc       : IDocument;
    WpCand      : IDocument;
    WpNet       : IDispatch;
    WpPin       : IDispatch;
    WpServerDoc : IServerDocument;
    WpJson      : String;
    WpPins      : String;
    WpModified  : Boolean;
begin
    WpPath := '';
    if (RequestData <> nil) then
        for i := 0 to RequestData.Count - 1 do
            if (Pos('"document_path"', RequestData[i]) > 0) then
                WpPath := JSONLineValue(RequestData[i]);
    WpPath := StringReplace(WpPath, '/', '\', REPLACEALL);
    WpProject := FindProjectOfDocument(WpPath);
    if (WpProject = nil) then
    begin
        Result := '{"success": false, "error": "no open project holds ' +
                  JSONEscapeString(WpPath) + '; open its harness project first"}';
        Exit;
    end;
    WpDoc := nil;
    for k := 0 to WpProject.DM_LogicalDocumentCount - 1 do
    begin
        WpCand := WpProject.DM_LogicalDocuments(k);
        if (WpCand <> nil) and (NormalizedPath(WpCand.DM_FullPath) = NormalizedPath(WpPath)) then
            WpDoc := WpCand;
    end;
    if (WpDoc = nil) or (WpDoc.DM_DocumentKind <> 'HarnessWiringDiagram') then
    begin
        Result := '{"success": false, "error": "not a harness wiring diagram of ' +
                  JSONEscapeString(WpProject.DM_ProjectFullPath) + ': ' +
                  JSONEscapeString(WpPath) + '"}';
        Exit;
    end;
    // a project compile skips documents once the project is marked compiled
    WpDoc.DM_Compile;
    WpJson := '';
    for k := 0 to WpDoc.DM_NetCount - 1 do
    begin
        WpNet := WpDoc.DM_Nets(k);
        WpPins := '';
        for m := 0 to WpNet.DM_PinCount - 1 do
        begin
            WpPin := WpNet.DM_Pins(m);
            if (WpPins <> '') then WpPins := WpPins + ', ';
            WpPins := WpPins + '["' + JSONEscapeString(WpPin.DM_Part.DM_PhysicalDesignator) +
                      '", "' + JSONEscapeString(WpPin.DM_Id) + '"]';
        end;
        if (WpJson <> '') then WpJson := WpJson + ', ';
        WpJson := WpJson + '{"wire": "' + JSONEscapeString(WpNet.DM_FullNetName) +
                  '", "pins": [' + WpPins + ']}';
    end;
    WpServerDoc := FindOpenDocument(WpPath);
    WpModified := False;
    if (WpServerDoc <> nil) then
        WpModified := DocumentModified(WpServerDoc);
    Result := '{"success": true, "document": "' + JSONEscapeString(WpPath) +
              '", "modified": ' + LowerCase(BoolToStr(WpModified, True)) +
              ', "wires": [' + WpJson + ']}';
end;
