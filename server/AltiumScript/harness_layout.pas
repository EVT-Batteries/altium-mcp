// Harness layout drawing (.LdrDoc) commands: edit_harness_layout
// (ExecuteEditHarnessLayout: connectors, physical views, connection points,
// bundles, coverings, labels; reads harness_layout_spec.txt with SpecField
// from harness_wiring.pas) and the check before import_harness_changes
// (ExecuteImportHarnessChanges and its request reader).
// Python side: server/harness_tools.py.
// Bundled with the other units into one script file (script_bundle.py):
// routine and global names unique across all units, no call cycles, and
// each routine defined above its first caller in this unit (the script
// project, the fallback, does not reorder).

// Text of the designator child (ObjectId 25) of a layout object, or ''.
// Connection points have no Designator property (reading it is a runtime
// error), so all layout objects are read through the child.
function ChildDesignatorText(Obj: ISch_GraphicalObject): String;
var
    ChildIter : ISch_Iterator;
    Prim      : ISch_GraphicalObject;
begin
    Result := '';
    ChildIter := Obj.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(25));
    Prim := ChildIter.FirstSchObject;
    Obj.SchIterator_Destroy(ChildIter);
    if (Prim <> nil) then Result := Prim.Text;
end;

// Layout drawing object - connector (81), layout label (84), connection
// point (85), bundle (86) or covering (104) - from a spec reference: its
// UniqueId, or 'DES:<designator>' for one created earlier in the same run.
function FindLayoutObject(Doc: ISch_Document; Ref: String): ISch_GraphicalObject;
var
    Iter  : ISch_Iterator;
    Obj   : ISch_GraphicalObject;
    ByDes : Boolean;
    Key   : String;
begin
    Result := nil;
    if (Ref = '') then Exit;
    ByDes := (Copy(Ref, 1, 4) = 'DES:');
    if ByDes then
        Key := AnsiUpperCase(Copy(Ref, 5, Length(Ref) - 4))
    else
        Key := Ref;
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(81, 84, 85, 86, 90, 104));
    Obj := Iter.FirstSchObject;
    while (Obj <> nil) do
    begin
        if ByDes then
        begin
            if (Obj.ObjectId <> 81) and (Obj.ObjectId <> 90) and
               (AnsiUpperCase(ChildDesignatorText(Obj)) = Key) then
            begin
                Result := Obj;
                Break;
            end;
        end
        else if (Obj.UniqueId = Key) then
        begin
            Result := Obj;
            Break;
        end;
        Obj := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// Move the designator child of Obj to X, Y mils.
procedure PlaceChildDesignator(Obj: ISch_GraphicalObject; X, Y: Integer);
var
    ChildIter : ISch_Iterator;
    Prim      : ISch_GraphicalObject;
begin
    ChildIter := Obj.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(25));
    Prim := ChildIter.FirstSchObject;
    Obj.SchIterator_Destroy(ChildIter);
    if (Prim = nil) then Exit;
    SchServer.RobotManager.SendMessage(Prim.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    Prim.Location := Point(MilsToCoord(X), MilsToCoord(Y));
    SchServer.RobotManager.SendMessage(Prim.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
end;

// Place the text child of Obj named Name (its designator, comment, a
// bundle's length or any parameter): X, Y mils ('' = keep), Hidden '1' / '0'
// ('' = keep), Just a TTextJustification ('' = keep; the corner or edge the
// location names, which mirroring the owner flips). False when Obj has no
// such text.
function PlaceChildText(Obj: ISch_GraphicalObject; Name, X, Y, Hidden, Just: String): Boolean;
var
    ChildIter : ISch_Iterator;
    Prim      : ISch_GraphicalObject;
    Found     : ISch_GraphicalObject;
begin
    Result := False;
    Found := nil;
    ChildIter := Obj.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(25, eParameter));
    Prim := ChildIter.FirstSchObject;
    while (Prim <> nil) and (Found = nil) do
    begin
        if (UpperCase(Prim.Name) = UpperCase(Name)) then
            Found := Prim;
        Prim := ChildIter.NextSchObject;
    end;
    Obj.SchIterator_Destroy(ChildIter);
    if (Found = nil) then Exit;
    SchServer.RobotManager.SendMessage(Found.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
    if (X <> '') then
        Found.Location := Point(MilsToCoord(StrToInt(X)), MilsToCoord(StrToInt(Y)));
    if (Hidden <> '') then
        Found.IsHidden := (Hidden = '1');
    if (Just <> '') then
        Found.Justification := StrToInt(Just);
    SchServer.RobotManager.SendMessage(Found.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
    Obj.GraphicallyInvalidate;
    Result := True;
end;

// Vertices of a bundle from the x|y pairs of Rec from field FirstField on.
procedure SetBundleVertices(Obj: ISch_GraphicalObject; Rec: String; FirstField: Integer);
var
    n, k : Integer;
begin
    n := 0;
    while (SpecField(Rec, FirstField + 2 * n) <> '') do
        n := n + 1;
    if (n < 2) then Exit;
    Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, FirstField))),
                          MilsToCoord(StrToInt(SpecField(Rec, FirstField + 1))));
    Obj.VerticesCount := n;
    for k := 1 to n do
        Obj.Vertex[k] := Point(MilsToCoord(StrToInt(SpecField(Rec, FirstField + 2 * (k - 1)))),
                               MilsToCoord(StrToInt(SpecField(Rec, FirstField + 2 * (k - 1) + 1))));
end;

// Full path of the open project holding DocPath, or ''.
function ProjectPathOfDocument(DocPath: String): String;
var
    Project : IProject;
begin
    Result := '';
    Project := FindProjectOfDocument(DocPath);
    if (Project <> nil) then
        Result := Project.DM_ProjectFullPath;
end;

// File names of the documents of project PrjPath (and its child subprojects
// when PrjPath is a .PrjMbd) with unsaved changes, comma separated ('' when none).
function UnsavedProjectDocuments(PrjPath: String): String;
var
    p, i    : Integer;
    Project : IProject;
    Doc     : IDocument;
    SD      : IServerDocument;
    Want    : String;
begin
    Result := '';
    EnsureMultiboardSubprojectsOpen;
    Want := NormalizedPath(PrjPath);
    if (Want = '') then Exit;
    for p := 0 to GetWorkspace.DM_ProjectCount - 1 do
    begin
        Project := GetWorkspace.DM_Projects(p);
        if (Project = nil) then Continue;
        if (NormalizedPath(Project.DM_ProjectFullPath) = Want) or
           (NormalizedPath(ParentMultiboardProject(Project.DM_ProjectFullPath)) = Want) then
            for i := 0 to Project.DM_LogicalDocumentCount - 1 do
            begin
                Doc := Project.DM_LogicalDocuments(i);
                if (Doc = nil) or IsChildProjectEntry(Doc.DM_DocumentKind, Doc.DM_FullPath) then
                    Continue;
                SD := FindOpenDocument(Doc.DM_FullPath);
                if DocumentModified(SD) then
                begin
                    if (Result <> '') then Result := Result + ', ';
                    Result := Result + ExtractFileName(Doc.DM_FullPath);
                end;
            end;
    end;
end;

// Names of the project files with unsaved changes of their own among those a
// reload of project PrjPath closes (itself, or its parent .PrjMbd and all the
// child projects of that), comma separated ('' when none).
function P7UnsavedProjectFiles(PrjPath: String): String;
var
    p       : Integer;
    Project : IProject;
    ProjDoc : IServerDocument;
    FileName : String;
    Want    : String;
begin
    Result := '';
    Want := ParentMultiboardProject(PrjPath);
    if (Want = '') then Want := PrjPath;
    Want := NormalizedPath(Want);
    for p := 0 to GetWorkspace.DM_ProjectCount - 1 do
    begin
        Project := GetWorkspace.DM_Projects(p);
        if (Project = nil) then Continue;
        FileName := Project.DM_ProjectFullPath;
        if (NormalizedPath(FileName) = Want) or
           (NormalizedPath(ParentMultiboardProject(FileName)) = Want) then
        begin
            ProjDoc := Client.GetDocumentByPath(FileName);
            if DocumentModified(ProjDoc) then
            begin
                if (Result <> '') then Result := Result + ', ';
                Result := Result + ExtractFileName(FileName);
            end;
        end;
    end;
end;

// Names of everything with unsaved changes that a reload of project PrjPath
// closes: documents and project files, comma separated ('' when none).
// Altium asks about either at the close, also with PromptToSave False, and
// the script then waits for the user.
function P7UnsavedInReload(PrjPath: String): String;
var
    Closed   : String;
    PrjFiles : String;
begin
    Closed := ParentMultiboardProject(PrjPath);
    if (Closed = '') then Closed := PrjPath;
    Result := UnsavedProjectDocuments(Closed);
    PrjFiles := P7UnsavedProjectFiles(PrjPath);
    if (Result <> '') and (PrjFiles <> '') then Result := Result + ', ';
    Result := Result + PrjFiles;
end;

// Update a harness connector from its library, the way changing its part
// does: Altium then renders its physical views from the footprint's 3D
// model. False (part number kept) if the library has no such part.
function RefreshFromLibrary(Obj: ISch_GraphicalObject): Boolean;
var
    PN : String;
begin
    PN := Obj.DesignItemId;
    // PostProcess_Import_FromUser updates from the library only when the
    // part number changed since PreProcess_Import_FromUser
    Obj.DesignItemId := 'MCP_TMP_REFRESH';
    Obj.PreProcess_Import_FromUser;
    Obj.DesignItemId := PN;
    Obj.PostProcess_Import_FromUser;
    Result := (Obj.DesignItemId = PN);
    // A failed update leaves the placeholder part number behind
    if not Result then
        Obj.DesignItemId := PN;
end;

// UniqueIds of the pins (ObjectId 88) of a harness connector, into Ids.
procedure ConnectorPinIds(Conn: ISch_GraphicalObject; Ids: TStringList);
var
    ChildIter : ISch_Iterator;
    Pin       : ISch_GraphicalObject;
begin
    Ids.Clear;
    ChildIter := Conn.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(88));
    Pin := ChildIter.FirstSchObject;
    while (Pin <> nil) do
    begin
        Ids.Add(Pin.UniqueId);
        Pin := ChildIter.NextSchObject;
    end;
    Conn.SchIterator_Destroy(ChildIter);
end;

// Save the document and say whether it was saved: DoFileSave returned True
// and the modified mark is gone. A view-only project refuses the save and
// ignores Modified := True, so the mark alone reads as saved. DoFileSave is
// read late bound through BoolToStr, as a Boolean read directly can be wrong.
function P2SaveDocument(Doc: IServerDocument): Boolean;
var
    Late  : IDispatch;
    Wrote : String;
begin
    Result := False;
    if (Doc = nil) then Exit;
    Doc.Modified := True;
    Wrote := '';
    try
        Late := Doc;
        Wrote := BoolToStr(Late.DoFileSave(''), True);
    except
    end;
    Result := (Wrote = 'True') and (not DocumentModified(Doc));
end;

// True when Altium holds the project of DocPath in view-only mode (no valid
// licence or subscription): nothing in it can be saved.
function P2ViewOnly(DocPath: String): Boolean;
var
    Project : IProject;
begin
    Result := False;
    Project := FindProjectOfDocument(DocPath);
    if (Project <> nil) then
        Result := (BoolToStr(Project.DM_IsViewOnly, True) = 'True');
end;

// The entry of connector ConnUid in connection point CP, or nil.
function P2PointEntry(CP: ISch_GraphicalObject; ConnUid: String): ISch_GraphicalObject;
var
    i     : Integer;
    Entry : ISch_GraphicalObject;
begin
    Result := nil;
    for i := 0 to CP.GetState_ConnectorsCount - 1 do
    begin
        Entry := CP.GetState_Connector(i);
        if (Entry.GetState_UniqueId = ConnUid) then
        begin
            Result := Entry;
            Exit;
        end;
    end;
end;

// UniqueIds of the pins of Conn a CPPIN or PINMEM record names, into Ids:
// part (field 3), display mode (4), designator (5) and, when field 6 is '='
// and a name, the name. What Altium's own import tells pins apart by.
procedure P2MatchingPins(Conn: ISch_GraphicalObject; Rec: String; Ids: TStringList);
var
    ChildIter : ISch_Iterator;
    Pin       : ISch_GraphicalObject;
    PartId    : Integer;
    Mode      : Integer;
    Des, Nam  : String;
begin
    Ids.Clear;
    PartId := StrToInt(SpecField(Rec, 3));
    Mode := StrToInt(SpecField(Rec, 4));
    Des := SpecField(Rec, 5);
    Nam := SpecField(Rec, 6);
    ChildIter := Conn.SchIterator_Create;
    ChildIter.AddFilter_ObjectSet(MkSet(88));
    Pin := ChildIter.FirstSchObject;
    while (Pin <> nil) do
    begin
        if (Pin.Designator = Des) and (Pin.OwnerPartId = PartId) and
           (Pin.OwnerPartDisplayMode = Mode) then
            if (Nam = '') or (Nam = '=' + Pin.Name) then
                Ids.Add(Pin.UniqueId);
        Pin := ChildIter.NextSchObject;
    end;
    Conn.SchIterator_Destroy(ChildIter);
end;

// CPPIN|connection point|connector|<pin>: add the pin to the point, which
// must hold the connector already. False when one of them is missing.
function P2AssignPin(Doc: ISch_Document; Rec: String): Boolean;
var
    CP, Conn : ISch_GraphicalObject;
    Entry    : ISch_GraphicalObject;
    Ids      : TStringList;
    k        : Integer;
begin
    Result := False;
    CP := FindLayoutObject(Doc, SpecField(Rec, 1));
    Conn := FindLayoutObject(Doc, SpecField(Rec, 2));
    if (CP = nil) or (Conn = nil) then Exit;
    if (CP.ObjectId <> 85) or (Conn.ObjectId <> 81) then Exit;
    Entry := P2PointEntry(CP, SpecField(Rec, 2));
    if (Entry = nil) then Exit;
    Ids := TStringList.Create;
    try
        P2MatchingPins(Conn, Rec, Ids);
        SchServer.RobotManager.SendMessage(CP.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
        for k := 0 to Ids.Count - 1 do
            Entry.AddPin(Ids[k]);
        SchServer.RobotManager.SendMessage(CP.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
        Result := (Ids.Count > 0);
    finally
        Ids.Free;
    end;
end;

// Take every pin of connector ConnUid off all connection points (they keep
// the connector): before the CPPIN records that assign its pins anew.
procedure P2ClearPins(Doc: ISch_Document; ConnUid: String);
var
    Iter  : ISch_Iterator;
    CP    : ISch_GraphicalObject;
    Entry : ISch_GraphicalObject;
    j     : Integer;
begin
    Iter := Doc.SchIterator_Create;
    Iter.AddFilter_ObjectSet(MkSet(85));
    CP := Iter.FirstSchObject;
    while (CP <> nil) do
    begin
        Entry := P2PointEntry(CP, ConnUid);
        if (Entry <> nil) then
        begin
            SchServer.RobotManager.SendMessage(CP.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
            for j := Entry.GetState_PinsCount - 1 downto 0 do
                Entry.RemovePin(Entry.GetState_PinId(j));
            SchServer.RobotManager.SendMessage(CP.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
        end;
        CP := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

// Give the pins that PINMEM records of Memory name back to their connection
// points, for the connectors in Lost (UniqueIds). Only pins not in LivePins
// (held by a point now) are given, so a point changed in Altium since the
// file was saved keeps its pins. Returns the number of entries changed.
function P2RestorePins(Doc: ISch_Document; Memory, Lost, LivePins: TStringList): Integer;
var
    i, k     : Integer;
    Uid, Ref : String;
    LastUid  : String;
    LastRef  : String;
    CP, Conn : ISch_GraphicalObject;
    Entry    : ISch_GraphicalObject;
    Ids      : TStringList;
    Done     : TStringList;
begin
    Result := 0;
    LastUid := '';
    LastRef := '';
    CP := nil;
    Conn := nil;
    Ids := TStringList.Create;
    Done := TStringList.Create;
    try
        for i := 0 to Memory.Count - 1 do
        begin
            Ref := SpecField(Memory[i], 1);
            Uid := SpecField(Memory[i], 2);
            if (Lost.IndexOf(Uid) < 0) then Continue;
            if (Uid <> LastUid) then
                Conn := FindLayoutObject(Doc, Uid);
            LastUid := Uid;
            if (Ref <> LastRef) then
                CP := FindLayoutObject(Doc, Ref);
            LastRef := Ref;
            if (CP = nil) or (Conn = nil) then Continue;
            if (CP.ObjectId <> 85) or (Conn.ObjectId <> 81) then Continue;
            Entry := P2PointEntry(CP, Uid);
            if (Entry = nil) then Continue;
            P2MatchingPins(Conn, Memory[i], Ids);
            for k := 0 to Ids.Count - 1 do
                if (LivePins.IndexOf(Ids[k]) < 0) then
                begin
                    SchServer.RobotManager.SendMessage(CP.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    Entry.AddPin(Ids[k]);
                    SchServer.RobotManager.SendMessage(CP.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    if (Done.IndexOf(Ref + ' ' + Uid) < 0) then
                    begin
                        Done.Add(Ref + ' ' + Uid);
                        Result := Result + 1;
                    end;
                end;
        end;
    finally
        Done.Free;
        Ids.Free;
    end;
end;

// A connection point names the pins of each connector it holds by UniqueId,
// and Altium routes a wire through the bundles only from a pin some
// connection point names. An update from the library (and Altium's own
// import) gives pins new UniqueIds and leaves the old ones behind, so no
// wire gets routed. Drop the ids of pins that no longer exist; a connector
// entry left without pins, whose connector has no pin held anywhere, gets
// all its pins. Connectors whose UniqueId is in Release lose all their pins
// instead (none of their wires routed). A connector on several connection
// points never gets all its pins on one: PINMEM records in Memory say which
// point held which pin (by part, display mode, designator), and without one
// its pins stay unassigned. Returns the number of entries changed.
function SyncConnectionPointPins(Doc: ISch_Document; Release, Memory: TStringList): Integer;
var
    Iter    : ISch_Iterator;
    CP      : ISch_GraphicalObject;
    Conn    : ISch_GraphicalObject;
    Entry   : ISch_GraphicalObject;
    Ids     : TStringList;
    Held    : TStringList;
    Seen    : TStringList;
    Several : TStringList;
    Lost    : TStringList;
    LivePins : TStringList;
    Uid     : String;
    Pass    : Integer;
    i, j    : Integer;
    Changed : Boolean;
begin
    Result := 0;
    Ids := TStringList.Create;
    Held := TStringList.Create;
    Seen := TStringList.Create;
    Several := TStringList.Create;
    Lost := TStringList.Create;
    LivePins := TStringList.Create;
    try
        for Pass := 1 to 2 do
        begin
            if (Pass = 2) then
            begin
                // Lost their pins: some ids were dead, or no point holds any
                for i := 0 to Seen.Count - 1 do
                    if (Held.IndexOf(Seen[i]) < 0) and (Release.IndexOf(Seen[i]) < 0) then
                        Lost.Add(Seen[i]);
                Result := Result + P2RestorePins(Doc, Memory, Lost, LivePins);
                // What the records name is settled: no point gets all pins
                for i := 0 to Memory.Count - 1 do
                    Several.Add(SpecField(Memory[i], 2));
            end;
            Iter := Doc.SchIterator_Create;
            Iter.AddFilter_ObjectSet(MkSet(85));
            CP := Iter.FirstSchObject;
            while (CP <> nil) do
            begin
                for i := 0 to CP.GetState_ConnectorsCount - 1 do
                begin
                    Entry := CP.GetState_Connector(i);
                    Uid := Entry.GetState_UniqueId;
                    Conn := FindLayoutObject(Doc, Uid);
                    // Splices hold no pins
                    if (Conn <> nil) and (Conn.ObjectId = 81) then
                    begin
                        ConnectorPinIds(Conn, Ids);
                        Changed := False;
                        SchServer.RobotManager.SendMessage(CP.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                        if (Pass = 1) then
                        begin
                            if (Seen.IndexOf(Uid) >= 0) then
                                Several.Add(Uid)
                            else
                                Seen.Add(Uid);
                            for j := Entry.GetState_PinsCount - 1 downto 0 do
                                if (Release.IndexOf(Uid) >= 0) or (Ids.IndexOf(Entry.GetState_PinId(j)) < 0) then
                                begin
                                    Entry.RemovePin(Entry.GetState_PinId(j));
                                    Changed := True;
                                end;
                            if Changed and (Release.IndexOf(Uid) < 0) then
                                Lost.Add(Uid);
                            for j := 0 to Entry.GetState_PinsCount - 1 do
                                LivePins.Add(Entry.GetState_PinId(j));
                            if (Entry.GetState_PinsCount > 0) then
                                Held.Add(Uid);
                        end
                        else if (Entry.GetState_PinsCount = 0) and (Held.IndexOf(Uid) < 0) and
                                (Several.IndexOf(Uid) < 0) and (Release.IndexOf(Uid) < 0) then
                        begin
                            for j := 0 to Ids.Count - 1 do
                                Entry.AddPin(Ids[j]);
                            Held.Add(Uid);
                            Changed := True;
                        end;
                        SchServer.RobotManager.SendMessage(CP.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                        if Changed then
                            Result := Result + 1;
                    end;
                end;
                CP := Iter.NextSchObject;
            end;
            Doc.SchIterator_Destroy(Iter);
        end;
    finally
        LivePins.Free;
        Lost.Free;
        Several.Free;
        Seen.Free;
        Ids.Free;
        Held.Free;
    end;
end;

// Create, edit, move and delete harness layout drawing (.LdrDoc) objects:
// connectors, connection points, bundles, coverings and layout labels.
// Spec records (built by harness_layout.build_layout_spec; mils, lengths in
// internal coords, '' = keep; references are UniqueIds or 'DES:<designator>'):
//   DOCUMENT|path
//   DELETE|uid
//   CONNECTOR|uid|x|y|orientation 0-3|mirrored 1/0
//   CPOINT|uid or ''|designator|x|y|style|show_name|orientation|des_x|des_y
//   CPASSIGN|cp ref|object uid       CPUNASSIGN|cp uid|object uid
//                                     (connector, splice, no-connect or shield
//                                      with connection: its record's UniqueId)
//   CPPINCLEAR|connector uid          (take its pins off every connection point)
//   CPPIN|cp ref|connector uid|part|display mode|designator|'' or =name
//                                     (this pin on that point, which holds it)
//   PINMEM|...                        (as CPPIN: where a split connector's pin
//                                      was, used only once its UniqueId is lost)
//   BUNDLE|uid or ''|designator|comment|length or AUTO|break|line_width|x1|y1|...
//   COVERING|uid or ''|designator|part|library|thickness|start|end|item ref|...
//   LABEL|uid or ''|designator|text|x|y|orientation|alignment|first_line|part|library
//   OBJPARAM|owner ref|name|value     OBJDELPARAM|owner ref|name
//                                     (connection point, covering or label)
//   CPASSOC|cp ref|part|library|table|description[|name|value...]
//   VIEW|connector uid|physical or symbol|render 1/0
//   VIEWANGLE|connector uid|degrees   (free rotation of its views, Altium 26.12+)
//   SEGVIEW|bundle ref|show 1/0|x|y|zoom (its segment view, Altium 26.12+;
//                                      x, y mils and zoom '' = keep)
//   COVTYPE|covering ref|type|closure (TCoveringType / TCoveringClosureType,
//                                      '' = keep; Altium 26.12+)
//   WIRELEN|wire data uid|length (0 = calculated from the bundles)
//   TEXT|owner ref|text name|x|y|hidden 1/0  (designator, comment, length, ...)
//   RELOADPROJECT                     (alone: close + reopen the project)
//   RENDER|connector uid              (render its views from the library, hidden)
//   SHOWVIEW|connector uid            (show its views: after RENDER, once the
//                                      saved file shows each picture holds the part)
// Altium connects bundle ends to connection points by position when it loads
// a drawing, so after geometry changes the saved drawing is closed, opened
// again and saved. A connector shows its symbol when its views are hidden.
// A new physical view is an image parameter that becomes the main model only
// when the project is loaded from disk and is rendered by a library update:
// the caller then runs RELOADPROJECT (refused while a document or project
// file it closes has unsaved changes) and RENDER for the connectors listed
// in render_pending, each in a script run of its own.
function ExecuteEditHarnessLayout(SpecPath: String): String;
var
    Spec         : TStringList;
    Misses       : TStringList;
    Cleared      : TStringList;
    Rec, Kind, F : String;
    DocPath      : String;
    DocName      : String;
    i, fld       : Integer;
    ServerDoc    : IServerDocument;
    Doc          : ISch_Document;
    Obj, Item    : ISch_GraphicalObject;
    Prim         : ISch_GraphicalObject;
    IsNew        : Boolean;
    Saved        : Boolean;
    Reloaded     : Boolean;
    GeoChanged   : Boolean;
    Deleted      : Integer;
    ConnMoved    : Integer;
    CpCreated    : Integer;
    CpUpdated    : Integer;
    Assigned     : Integer;
    BunCreated   : Integer;
    BunUpdated   : Integer;
    CovCreated   : Integer;
    CovUpdated   : Integer;
    LblCreated   : Integer;
    LblUpdated   : Integer;
    ParamsSet    : Integer;
    ParamsDeleted : Integer;
    AssocPartsSet : Integer;
    ViewsChanged : Integer;
    WireLengths  : Integer;
    TextsPlaced  : Integer;
    PinsSynced   : Integer;
    Rendered     : Integer;
    RenderPending : String;
    ReloadProject : Boolean;
    HasRender    : Boolean;
    ViewUids     : TStringList;
    Physical     : Boolean;
    n            : Integer;
    ChildIter    : ISch_Iterator;
    PrjPath      : String;
    ParentMbd    : String;
    Unsaved      : String;
    j            : Integer;
    InfoStr      : String;
    NotesChanged : Integer;
    GraphicsMoved : Integer;
    GraphicsCopied : Integer;
    CopyNone     : TStringList;
    CopyTxtOld   : TStringList;
    CopyTxtNew   : TStringList;
    PinMemory    : TStringList;
begin
    Result := '{"success": false, "error": "layout edit did not run"}';
    if not FileExists(SpecPath) then
    begin
        Result := '{"success": false, "error": "spec file not found: ' + JSONEscapeString(SpecPath) + '"}';
        Exit;
    end;

    Spec := TStringList.Create;
    Misses := TStringList.Create;
    Cleared := TStringList.Create;
    ViewUids := TStringList.Create;
    CopyNone := TStringList.Create;
    CopyTxtOld := TStringList.Create;
    CopyTxtNew := TStringList.Create;
    PinMemory := TStringList.Create;
    try
        Spec.LoadFromFile(SpecPath);
        DocPath := '';
        ReloadProject := False;
        for i := 0 to Spec.Count - 1 do
        begin
            if (SpecField(Spec[i], 0) = 'DOCUMENT') then
                DocPath := StringReplace(SpecField(Spec[i], 1), '/', '\', REPLACEALL);
            if (SpecField(Spec[i], 0) = 'RELOADPROJECT') then
                ReloadProject := True;
            if (SpecField(Spec[i], 0) = 'PINMEM') then
                PinMemory.Add(Spec[i]);
        end;
        if (DocPath = '') then
        begin
            Result := '{"success": false, "error": "no DOCUMENT given; document_path is required"}';
            Exit;
        end;

        // FindOpenDocument first: Client.OpenDocument on an open document
        // reloads it from disk and discards unsaved changes.
        ServerDoc := FindOpenDocument(DocPath);
        if (ServerDoc = nil) then
            ServerDoc := Client.OpenDocument('HarnessLayoutDrawing', DocPath);
        Doc := nil;
        if (ServerDoc <> nil) then
        begin
            Client.ShowDocument(ServerDoc);
            Doc := SchServer.GetSchDocumentByPath(DocPath);
        end;
        if (Doc = nil) or (NormalizedPath(Doc.DocumentName) <> NormalizedPath(DocPath)) then
        begin
            Result := '{"success": false, "error": "could not open requested document: ' + JSONEscapeString(DocPath) + '"}';
            Exit;
        end;

        // RELOADPROJECT: close the drawing's project and open it again (a
        // load from disk makes new views the main ones), nothing else. When
        // the project is a child subproject of an open .PrjMbd, Altium's
        // CloseObject closes the parent .PrjMbd and all its child projects,
        // so unsaved changes are checked across the parent .PrjMbd and the
        // parent .PrjMbd is reopened to keep child projects nested under it.
        if ReloadProject then
        begin
            PrjPath := ProjectPathOfDocument(DocPath);
            ParentMbd := '';
            Unsaved := '';
            if (PrjPath <> '') then
            begin
                ParentMbd := ParentMultiboardProject(PrjPath);
                Unsaved := P7UnsavedInReload(PrjPath);
            end;
            if (PrjPath = '') then
            begin
                Result := '{"success": false, "error": "project not reloaded: no open project holds the drawing"}';
                Exit;
            end;
            if (Unsaved <> '') then
            begin
                Result := '{"success": false, "error": "project not reloaded: unsaved changes in ' +
                          JSONEscapeString(Unsaved) + '", "unsaved": "' +
                          JSONEscapeString(Unsaved) + '"}';
                Exit;
            end;
            // Hold nothing of the project while Altium frees it
            Doc := nil;
            ServerDoc := nil;
            ResetParameters;
            AddStringParameter('Action', 'Close');
            AddStringParameter('ObjectKind', 'Project');
            AddStringParameter('FileName', PrjPath);
            AddStringParameter('PromptToSave', 'False');
            RunProcess('WorkspaceManager:CloseObject');
            if (ParentMbd <> '') and (FindOpenProjectByPath(ParentMbd) = nil) then
            begin
                ResetParameters;
                AddStringParameter('ObjectKind', 'Project');
                AddStringParameter('FileName', ParentMbd);
                RunProcess('WorkspaceManager:OpenObject');
            end;
            EnsureMultiboardSubprojectsOpen;
            if (FindOpenProjectByPath(PrjPath) = nil) then
            begin
                ResetParameters;
                AddStringParameter('ObjectKind', 'Project');
                AddStringParameter('FileName', PrjPath);
                RunProcess('WorkspaceManager:OpenObject');
            end;
            ServerDoc := Client.OpenDocument('HarnessLayoutDrawing', DocPath);
            if (ServerDoc <> nil) then
                Client.ShowDocument(ServerDoc);
            if (ServerDoc <> nil) and (SchServer.GetSchDocumentByPath(DocPath) <> nil) then
                Result := '{"success": true, "project_reloaded": true}'
            else
                Result := '{"success": false, "error": "drawing not open after the project reload"}';
            Exit;
        end;

        Deleted := 0;
        ConnMoved := 0;
        CpCreated := 0;
        CpUpdated := 0;
        Assigned := 0;
        BunCreated := 0;
        BunUpdated := 0;
        CovCreated := 0;
        CovUpdated := 0;
        LblCreated := 0;
        LblUpdated := 0;
        ParamsSet := 0;
        ParamsDeleted := 0;
        AssocPartsSet := 0;
        ViewsChanged := 0;
        WireLengths := 0;
        TextsPlaced := 0;
        PinsSynced := 0;
        Rendered := 0;
        RenderPending := '';
        HasRender := False;
        Unsaved := '';
        GeoChanged := False;
        Reloaded := False;
        NotesChanged := 0;
        GraphicsMoved := 0;
        GraphicsCopied := 0;

        SchServer.ProcessControl.PreProcess(Doc, '');
        for i := 0 to Spec.Count - 1 do
        begin
            Rec := Spec[i];
            Kind := SpecField(Rec, 0);
            if (Kind = 'DELETE') then
            begin
                // Layout objects, or a note, frame, picture, text frame or
                // text the sheet owns; never a connector or wire
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) then
                begin
                    Obj := FindSheetObjectByUid(Doc, SpecField(Rec, 1));
                    if (Obj <> nil) then
                        if (Obj.ObjectId <> 2) and (Obj.ObjectId <> 4) and (Obj.ObjectId <> 11) and
                           (Obj.ObjectId <> 13) and (Obj.ObjectId <> 22) then
                            Obj := nil;
                end;
                if (Obj = nil) then
                    Misses.Add('delete:' + SpecField(Rec, 1))
                else if (Obj.ObjectId = 81) or (Obj.ObjectId = 90) then
                    Misses.Add('delete:' + SpecField(Rec, 1))
                else
                begin
                    Obj.GraphicallyInvalidate;
                    Doc.RemoveSchObject(Obj);
                    SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
                        SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    Deleted := Deleted + 1;
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'CONNECTOR') then
            begin
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 81) then
                    Misses.Add('connector:' + SpecField(Rec, 1))
                else
                begin
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    F := SpecField(Rec, 5);
                    if (F <> '') and ((F = '1') <> Obj.IsMirrored) then
                        Obj.Mirror(Obj.Location);
                    // MoveToXY: the connector's views and texts travel with it
                    Obj.MoveToXY(MilsToCoord(StrToInt(SpecField(Rec, 2))), MilsToCoord(StrToInt(SpecField(Rec, 3))));
                    if (SpecField(Rec, 4) <> '') then
                        Obj.Orientation := StrToInt(SpecField(Rec, 4));
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    Obj.GraphicallyInvalidate;
                    ConnMoved := ConnMoved + 1;
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'CPOINT') then
            begin
                IsNew := (SpecField(Rec, 1) = '');
                if IsNew then
                begin
                    Obj := SchServer.SchObjectFactory(85, eCreate_Default);
                    if (Obj <> nil) then
                    begin
                        Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 3))), MilsToCoord(StrToInt(SpecField(Rec, 4))));
                        Doc.RegisterSchObjectInContainer(Obj);
                        SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
                            SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    end;
                end
                else
                    Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 85) then
                    Misses.Add('connection_point:' + SpecField(Rec, 1) + SpecField(Rec, 2))
                else
                begin
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    // MoveToXY, not Location: the designator travels with it
                    if (not IsNew) and (SpecField(Rec, 3) <> '') then
                    begin
                        Obj.MoveToXY(MilsToCoord(StrToInt(SpecField(Rec, 3))), MilsToCoord(StrToInt(SpecField(Rec, 4))));
                        GeoChanged := True;
                    end;
                    if (SpecField(Rec, 5) <> '') then
                        Obj.SetState_Style(StrToInt(SpecField(Rec, 5)));
                    if (SpecField(Rec, 6) <> '') then
                        Obj.SetState_ShowName(SpecField(Rec, 6) = '1');
                    if (SpecField(Rec, 7) <> '') then
                        Obj.SetState_Orientation(StrToInt(SpecField(Rec, 7)));
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    if (SpecField(Rec, 2) <> '') then
                        if not SetChildDesignator(Obj, SpecField(Rec, 2)) then
                            Misses.Add('connection_point_designator:' + SpecField(Rec, 2));
                    if (SpecField(Rec, 8) <> '') then
                        PlaceChildDesignator(Obj, StrToInt(SpecField(Rec, 8)), StrToInt(SpecField(Rec, 9)));
                    // Altium draws the name by its text's IsHidden; ShowName
                    // is only read when it imports an old drawing
                    if (SpecField(Rec, 6) = '1') then
                        PlaceChildText(Obj, 'Designator', '', '', '0', '')
                    else if (SpecField(Rec, 6) = '0') then
                        PlaceChildText(Obj, 'Designator', '', '', '1', '');
                    Obj.GraphicallyInvalidate;
                    if IsNew then
                    begin
                        CpCreated := CpCreated + 1;
                        GeoChanged := True;
                    end
                    else
                        CpUpdated := CpUpdated + 1;
                end;
            end
            else if (Kind = 'CPASSIGN') or (Kind = 'CPUNASSIGN') then
            begin
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 85) then
                    Misses.Add(LowerCase(Kind) + ':' + SpecField(Rec, 1))
                else
                begin
                    if (Kind = 'CPASSIGN') then
                        Obj.AddConnector(SpecField(Rec, 2))
                    else
                        Obj.RemoveConnector(SpecField(Rec, 2));
                    Assigned := Assigned + 1;
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'CPPINCLEAR') then
            begin
                P2ClearPins(Doc, SpecField(Rec, 1));
                GeoChanged := True;
            end
            else if (Kind = 'CPPIN') then
            begin
                if P2AssignPin(Doc, Rec) then
                    Assigned := Assigned + 1
                else
                    Misses.Add('connection_point_pin:' + SpecField(Rec, 1) + '.' + SpecField(Rec, 5));
                GeoChanged := True;
            end
            else if (Kind = 'BUNDLE') then
            begin
                IsNew := (SpecField(Rec, 1) = '');
                if IsNew then
                begin
                    Obj := SchServer.SchObjectFactory(86, eCreate_Default);
                    if (Obj <> nil) then
                    begin
                        SetBundleVertices(Obj, Rec, 7);
                        Doc.RegisterSchObjectInContainer(Obj);
                        SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
                            SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    end;
                end
                else
                    Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 86) then
                    Misses.Add('bundle:' + SpecField(Rec, 1) + SpecField(Rec, 2))
                else
                begin
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    if (not IsNew) and (SpecField(Rec, 7) <> '') then
                        SetBundleVertices(Obj, Rec, 7);
                    F := SpecField(Rec, 4);
                    if (F = 'AUTO') then
                        Obj.SetState_IsLengthSetManually(False)
                    else if (F <> '') then
                    begin
                        Obj.SetState_IsLengthSetManually(True);
                        Obj.SetState_Length(StrToInt(F));
                    end;
                    if (SpecField(Rec, 5) <> '') then
                        Obj.SetState_ShowBreakSymbol(SpecField(Rec, 5) = '1');
                    if (SpecField(Rec, 6) <> '') then
                        Obj.LineWidth := StrToInt(SpecField(Rec, 6));
                    if (SpecField(Rec, 3) <> '') and (Obj.Comment <> nil) then
                        Obj.Comment.Text := SpecField(Rec, 3);
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    // Designator after registering: set before, the bundle
                    // has been saved unconnected
                    if (SpecField(Rec, 2) <> '') then
                        if not SetChildDesignator(Obj, SpecField(Rec, 2)) then
                            Misses.Add('bundle_designator:' + SpecField(Rec, 2));
                    Obj.GraphicallyInvalidate;
                    if IsNew then
                        BunCreated := BunCreated + 1
                    else
                        BunUpdated := BunUpdated + 1;
                    if IsNew or (SpecField(Rec, 7) <> '') or (F <> '') then
                        GeoChanged := True;
                end;
            end
            else if (Kind = 'COVERING') then
            begin
                IsNew := (SpecField(Rec, 1) = '');
                if IsNew then
                    Obj := SchServer.SchObjectFactory(104, eCreate_Default)
                else
                    Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or ((not IsNew) and (Obj.ObjectId <> 104)) then
                    Misses.Add('covering:' + SpecField(Rec, 1) + SpecField(Rec, 2))
                else
                begin
                    if (SpecField(Rec, 8) <> '') then
                    begin
                        if not IsNew then
                            Obj.RemoveAllItems;
                        fld := 8;
                        while (SpecField(Rec, fld) <> '') do
                        begin
                            Item := FindLayoutObject(Doc, SpecField(Rec, fld));
                            if (Item = nil) then
                                Misses.Add('covering_item:' + SpecField(Rec, fld))
                            else if (Item.ObjectId = 86) then
                                Obj.AddBundleItem(Item)
                            else if (Item.ObjectId = 85) then
                                Obj.AddConnectionPointItem(Item)
                            else
                                Misses.Add('covering_item:' + SpecField(Rec, fld));
                            fld := fld + 1;
                        end;
                    end;
                    if IsNew then
                    begin
                        Doc.RegisterSchObjectInContainer(Obj);
                        SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
                            SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    end;
                    // A new covering (or new items) has length 0 until an
                    // EndUpdate computes it, and that first EndUpdate resets
                    // the start / end offsets: let it run before setting them
                    if IsNew or (SpecField(Rec, 8) <> '') then
                    begin
                        Obj.BeginUpdate;
                        Obj.EndUpdate;
                    end;
                    Obj.BeginUpdate;
                    if (SpecField(Rec, 6) <> '') then
                        Obj.SetState_PhysicalStartPointDistance(StrToInt(SpecField(Rec, 6)));
                    if (SpecField(Rec, 7) <> '') then
                        Obj.SetState_PhysicalEndPointDistance(StrToInt(SpecField(Rec, 7)));
                    if (SpecField(Rec, 5) <> '') then
                        Obj.SetState_Thickness(StrToInt(SpecField(Rec, 5)));
                    Obj.EndUpdate;
                    if (SpecField(Rec, 3) <> '') then
                        Obj.DesignItemId := SpecField(Rec, 3);
                    if (SpecField(Rec, 4) <> '') then
                        Obj.SourceLibraryName := SpecField(Rec, 4);
                    if (SpecField(Rec, 2) <> '') then
                        if not SetChildDesignator(Obj, SpecField(Rec, 2)) then
                            Misses.Add('covering_designator:' + SpecField(Rec, 2));
                    Obj.GraphicallyInvalidate;
                    if IsNew then
                        CovCreated := CovCreated + 1
                    else
                        CovUpdated := CovUpdated + 1;
                end;
            end
            else if (Kind = 'COVTYPE') then
            begin
                // What the Properties panel's Covering Type / Closure Type set;
                // Altium keeps the covering's brush in step with the type
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 104) then
                    Misses.Add('covering_type:' + SpecField(Rec, 1))
                else
                begin
                    if (SpecField(Rec, 2) <> '') then
                        Obj.SetState_CoveringType(StrToInt(SpecField(Rec, 2)));
                    if (SpecField(Rec, 3) <> '') then
                        Obj.SetState_CoveringClosureType(StrToInt(SpecField(Rec, 3)));
                    Obj.GraphicallyInvalidate;
                end;
            end
            else if (Kind = 'LABEL') then
            begin
                IsNew := (SpecField(Rec, 1) = '');
                if IsNew then
                begin
                    Obj := SchServer.SchObjectFactory(84, eCreate_Default);
                    if (Obj <> nil) then
                    begin
                        Obj.Location := Point(MilsToCoord(StrToInt(SpecField(Rec, 4))), MilsToCoord(StrToInt(SpecField(Rec, 5))));
                        Obj.Text := SpecField(Rec, 3);
                        Doc.RegisterSchObjectInContainer(Obj);
                        SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
                            SCHM_PrimitiveRegistration, Obj.I_ObjectAddress);
                    end;
                end
                else
                    Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 84) then
                    Misses.Add('layout_label:' + SpecField(Rec, 1) + SpecField(Rec, 2))
                else
                begin
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    if (not IsNew) then
                    begin
                        if (SpecField(Rec, 4) <> '') then
                            Obj.MoveToXY(MilsToCoord(StrToInt(SpecField(Rec, 4))), MilsToCoord(StrToInt(SpecField(Rec, 5))));
                        if (SpecField(Rec, 3) <> '') then
                            Obj.Text := SpecField(Rec, 3);
                    end;
                    if (SpecField(Rec, 6) <> '') then
                        Obj.SetState_Orientation(StrToInt(SpecField(Rec, 6)));
                    if (SpecField(Rec, 7) <> '') then
                        Obj.SetState_Alignment(StrToInt(SpecField(Rec, 7)));
                    if (SpecField(Rec, 8) <> '') then
                        Obj.SetState_ShowOnlyFirstLine(SpecField(Rec, 8) = '1');
                    if (SpecField(Rec, 9) <> '') then
                        Obj.DesignItemId := SpecField(Rec, 9);
                    if (SpecField(Rec, 10) <> '') then
                        Obj.SourceLibraryName := SpecField(Rec, 10);
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    if (SpecField(Rec, 2) <> '') then
                        if not SetChildDesignator(Obj, SpecField(Rec, 2)) then
                            Misses.Add('layout_label_designator:' + SpecField(Rec, 2));
                    Obj.GraphicallyInvalidate;
                    if IsNew then
                        LblCreated := LblCreated + 1
                    else
                        LblUpdated := LblUpdated + 1;
                end;
            end
            else if (Kind = 'VIEW') then
            begin
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 81) then
                    Misses.Add('connector_view:' + SpecField(Rec, 1))
                else
                begin
                    // As the Properties panel does: the symbol view hides
                    // the image parameters (views), the physical view shows
                    // them again. Never remove one: the connector caches its
                    // main view and only Altium's own removal resets that
                    // cache; a stale one raises a .NET error later.
                    Physical := (SpecField(Rec, 2) = 'physical');
                    n := 0;
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    ChildIter := Obj.SchIterator_Create;
                    ChildIter.AddFilter_ObjectSet(MkSet(100));
                    Item := ChildIter.FirstSchObject;
                    while (Item <> nil) do
                    begin
                        // A view without a picture stays hidden until RENDER:
                        // a shown main view without one makes Altium's
                        // SchHarnessComponent.GetState_OwnBoundingRectangle
                        // raise a .NET error (also when the file is opened)
                        Item.IsHidden := (not Physical) or (SpecField(Rec, 3) = '1');
                        n := n + 1;
                        Item := ChildIter.NextSchObject;
                    end;
                    Obj.SchIterator_Destroy(ChildIter);
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    // Field 3 = 1: no rendered view yet, Altium renders it
                    if Physical and (n > 0) and (SpecField(Rec, 3) = '1') then
                        ViewUids.Add(SpecField(Rec, 1))
                    else if Physical and (n = 0) then
                    begin
                        // An image parameter (100) that the reload makes the
                        // main model and the library update renders (below)
                        Item := SchServer.SchObjectFactory(100, eCreate_Default);
                        if (Item = nil) then
                            Misses.Add('connector_view:' + SpecField(Rec, 1))
                        else
                        begin
                            Item.Name := 'LayoutDrawingSymbolModel1';
                            Item.IsHidden := True;
                            Obj.AddSchObject(Item);
                            SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast,
                                SCHM_PrimitiveRegistration, Item.I_ObjectAddress);
                            ViewUids.Add(SpecField(Rec, 1));
                        end;
                    end;
                    Obj.GraphicallyInvalidate;
                    ViewsChanged := ViewsChanged + 1;
                end;
            end
            else if (Kind = 'SEGVIEW') then
            begin
                // A bundle's segment view: Altium places a new one at the
                // bundle's middle; it is a child of the bundle
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 86) then
                    Misses.Add('segment_view:' + SpecField(Rec, 1))
                else
                begin
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    if (SpecField(Rec, 2) = '0') then
                        Obj.SetState_ShowSegmentView(False)
                    else
                    begin
                        Item := Obj.GetState_SegmentView;
                        if (Item = nil) then
                        begin
                            Obj.SetState_ShowSegmentView(True);
                            Item := Obj.GetState_SegmentView;
                        end;
                        if (Item = nil) then
                            Misses.Add('segment_view:' + SpecField(Rec, 1))
                        else
                        begin
                            if (SpecField(Rec, 3) <> '') then
                                Item.MoveToXY(MilsToCoord(StrToInt(SpecField(Rec, 3))), MilsToCoord(StrToInt(SpecField(Rec, 4))));
                            if (SpecField(Rec, 5) <> '') then
                                Item.SetState_Zoom(SafeStrToFloat(SpecField(Rec, 5)));
                            Item.GraphicallyInvalidate;
                        end;
                    end;
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    Obj.GraphicallyInvalidate;
                    ViewsChanged := ViewsChanged + 1;
                end;
            end
            else if (Kind = 'VIEWANGLE') then
            begin
                // The Properties panel's Model Rotation: every view (image
                // parameter) of the connector, its picture turned in place
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 81) then
                    Misses.Add('connector_view_rotation:' + SpecField(Rec, 1))
                else
                begin
                    n := 0;
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    ChildIter := Obj.SchIterator_Create;
                    ChildIter.AddFilter_ObjectSet(MkSet(100));
                    Item := ChildIter.FirstSchObject;
                    while (Item <> nil) do
                    begin
                        Item.SetState_RotationAngle(StrToFloat(SpecField(Rec, 2)));
                        n := n + 1;
                        Item := ChildIter.NextSchObject;
                    end;
                    Obj.SchIterator_Destroy(ChildIter);
                    SchServer.RobotManager.SendMessage(Obj.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    if (n = 0) then
                        Misses.Add('connector_view_rotation:' + SpecField(Rec, 1))
                    else
                    begin
                        Obj.GraphicallyInvalidate;
                        ViewsChanged := ViewsChanged + 1;
                    end;
                end;
            end
            else if (Kind = 'RENDER') then
            begin
                // After RELOADPROJECT: render the connector's views from the
                // library with every view hidden, and leave them hidden. A shown
                // main view without its picture makes Altium's
                // SchHarnessComponent.GetState_OwnBoundingRectangle raise a .NET
                // error, and a library whose footprint Altium cannot resolve
                // (no 3D model, a stale library in memory) renders no picture:
                // the caller checks the saved pictures and shows them (SHOWVIEW)
                HasRender := True;
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 81) then
                    Misses.Add('physical_view_not_rendered:' + SpecField(Rec, 1))
                else
                begin
                    ChildIter := Obj.SchIterator_Create;
                    ChildIter.AddFilter_ObjectSet(MkSet(100));
                    Item := ChildIter.FirstSchObject;
                    while (Item <> nil) do
                    begin
                        Item.IsHidden := True;
                        Item := ChildIter.NextSchObject;
                    end;
                    Obj.SchIterator_Destroy(ChildIter);
                    if not RefreshFromLibrary(Obj) then
                        Misses.Add('physical_view_not_rendered:' + Obj.DesignItemId + ' not found in its library')
                    else
                    begin
                        Obj.GraphicallyInvalidate;
                        Rendered := Rendered + 1;
                    end;
                end;
            end
            else if (Kind = 'SHOWVIEW') then
            begin
                // After RENDER, for a connector whose saved picture holds its part
                HasRender := True;
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 81) then
                    Misses.Add('physical_view_not_shown:' + SpecField(Rec, 1))
                else
                begin
                    ChildIter := Obj.SchIterator_Create;
                    ChildIter.AddFilter_ObjectSet(MkSet(100));
                    Item := ChildIter.FirstSchObject;
                    while (Item <> nil) do
                    begin
                        Item.IsHidden := False;
                        Item := ChildIter.NextSchObject;
                    end;
                    Obj.SchIterator_Destroy(ChildIter);
                    Obj.GraphicallyInvalidate;
                    ViewsChanged := ViewsChanged + 1;
                end;
            end
            else if (Kind = 'WIRELEN') then
            begin
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 90) then
                    Misses.Add('wire:' + SpecField(Rec, 1))
                else
                begin
                    // A length fixes the wire's total length (length type
                    // "MCAD CoDesigner"); 0 returns it to the routed length
                    Obj.SetState_Length(StrToInt(SpecField(Rec, 2)));
                    WireLengths := WireLengths + 1;
                end;
            end
            else if (Kind = 'NOTE') then
            begin
                if PlaceSheetNote(Doc, Rec, Misses) then
                    NotesChanged := NotesChanged + 1;
            end
            else if (Kind = 'NOTEUPD') then
            begin
                if UpdateSheetNote(Doc, Rec, Misses) then
                    NotesChanged := NotesChanged + 1;
            end
            else if (Kind = 'MOVEOBJ') then
            begin
                if MoveSheetObject(Doc, Rec, Misses) then
                    GraphicsMoved := GraphicsMoved + 1;
            end
            else if (Kind = 'SETVERTS') then
            begin
                if SetSheetVertices(Doc, Rec, Misses) then
                    GraphicsMoved := GraphicsMoved + 1;
            end
            else if (Kind = 'COPYREGION') then
            begin
                // COPYREGION|x1|y1|x2|y2|dx|dy|<ObjectIds>|<excluded UniqueIds>: copy the
                // notes, pictures, frames and texts of the drawing inside the region
                // (mils), moved by dx, dy; COPYTEXT records before it replace text
                n := CopyHarnessObjects(Doc, DocPath,
                    StrToInt(SpecField(Rec, 1)), StrToInt(SpecField(Rec, 2)),
                    StrToInt(SpecField(Rec, 3)), StrToInt(SpecField(Rec, 4)),
                    StrToInt(SpecField(Rec, 5)), StrToInt(SpecField(Rec, 6)),
                    '', SpecField(Rec, 7), SpecField(Rec, 8),
                    CopyNone, CopyNone, CopyTxtOld, CopyTxtNew, Misses);
                if (n = 0) then
                    Misses.Add('copy_region:' + SpecField(Rec, 1) + ',' + SpecField(Rec, 2) + ',' +
                               SpecField(Rec, 3) + ',' + SpecField(Rec, 4));
                GraphicsCopied := GraphicsCopied + n;
                CopyTxtOld.Clear;
                CopyTxtNew.Clear;
            end
            else if (Kind = 'COPYTEXT') then
            begin
                CopyTxtOld.Add(SpecField(Rec, 1));
                CopyTxtNew.Add(SpecField(Rec, 2));
            end
            else if (Kind = 'OBJPARAM') then
            begin
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) then
                    Misses.Add('param_owner:' + SpecField(Rec, 1))
                else
                begin
                    // No reload for a parameter: it changes no link, and a
                    // load drops a Description parameter Altium keeps only
                    // on description owners (coverings, layout labels lose it)
                    UpsertSchParameter(Obj, SpecField(Rec, 2), SpecField(Rec, 3));
                    ParamsSet := ParamsSet + 1;
                end;
            end
            else if (Kind = 'OBJDELPARAM') then
            begin
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) then
                    Misses.Add('param_owner:' + SpecField(Rec, 1))
                else
                begin
                    ParamsDeleted := ParamsDeleted + RemoveSchParameter(Obj, SpecField(Rec, 2));
                end;
            end
            else if (Kind = 'CPASSOC') then
            begin
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) or (Obj.ObjectId <> 85) then
                    Misses.Add('cp_assoc_owner:' + SpecField(Rec, 1))
                else
                begin
                    F := 'CPASSOC:' + AnsiUpperCase(Obj.UniqueId);
                    if (Cleared.IndexOf(F) < 0) then
                    begin
                        Obj.RemoveAllAssociatedParts;
                        Cleared.Add(F);
                    end;
                    if (SpecField(Rec, 2) <> '') then
                    begin
                        Prim := NewHarnessPart(SpecField(Rec, 2), SpecField(Rec, 3), SpecField(Rec, 4), SpecField(Rec, 5));
                        if (Prim <> nil) then
                        begin
                            ApplySpecParameters(Prim, Rec, 6);
                            Obj.AddAssociatedPart(Prim);
                            AssocPartsSet := AssocPartsSet + 1;
                        end;
                    end;
                    GeoChanged := True;
                end;
            end
            else if (Kind = 'TEXT') then
            begin
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj = nil) then
                    Misses.Add('text_owner:' + SpecField(Rec, 1))
                else if not PlaceChildText(Obj, SpecField(Rec, 2), SpecField(Rec, 3),
                                           SpecField(Rec, 4), SpecField(Rec, 5),
                                           SpecField(Rec, 6)) then
                    Misses.Add('text:' + SpecField(Rec, 1) + '.' + SpecField(Rec, 2))
                else
                    TextsPlaced := TextsPlaced + 1;
            end
            else if (Kind = 'P11COVSTYLE') then
            begin
                // P11COVSTYLE|<ref>|<fill colour>|<border colour>|<border TSize>|
                // <transparent 0/1>|<component kind>; empty = unchanged
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj <> nil) then
                    if (Obj.ObjectId <> 104) then
                        Obj := nil;
                if (Obj = nil) then
                    Misses.Add('covering_style:' + SpecField(Rec, 1))
                else
                begin
                    if (SpecField(Rec, 2) <> '') then
                        Obj.SetState_AreaColor(StrToInt(SpecField(Rec, 2)));
                    if (SpecField(Rec, 3) <> '') then
                        Obj.SetState_Color(StrToInt(SpecField(Rec, 3)));
                    if (SpecField(Rec, 4) <> '') then
                        Obj.SetState_BorderSize(StrToInt(SpecField(Rec, 4)));
                    if (SpecField(Rec, 5) = '1') then
                        Obj.SetState_Transparent(True);
                    if (SpecField(Rec, 5) = '0') then
                        Obj.SetState_Transparent(False);
                    if (SpecField(Rec, 6) <> '') then
                        Obj.SetState_ComponentKind(StrToInt(SpecField(Rec, 6)));
                    Obj.GraphicallyInvalidate;
                end;
            end
            else if (Kind = 'P11LABELKIND') then
            begin
                // P11LABELKIND|<ref>|<component kind>
                Obj := FindLayoutObject(Doc, SpecField(Rec, 1));
                if (Obj <> nil) then
                    if (Obj.ObjectId <> 84) then
                        Obj := nil;
                if (Obj = nil) then
                    Misses.Add('layout_label_kind:' + SpecField(Rec, 1))
                else
                    Obj.SetState_ComponentKind(StrToInt(SpecField(Rec, 2)));
            end
            else if (Kind = 'P11DOC') then
            begin
                // P11DOC|<THarnessLengthUnit>|<TSheetStyle>|<1: leave the custom
                // sheet size>; empty = unchanged
                SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                if (SpecField(Rec, 1) <> '') then
                    Doc.SetState_LengthUnit(StrToInt(SpecField(Rec, 1)));
                if (SpecField(Rec, 3) = '1') then
                    Doc.SetState_UseCustomSheet(False);
                if (SpecField(Rec, 2) <> '') then
                    Doc.SheetStyle := StrToInt(SpecField(Rec, 2));
                SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
            end;
        end;
        // Connectors getting a new view lose their pins until it is
        // rendered (rendering one with routed wires raised a .NET error);
        // the caller repairs them in a run of their own after RENDER
        if not HasRender then
            PinsSynced := SyncConnectionPointPins(Doc, ViewUids, PinMemory);
        if (PinsSynced > 0) then
            GeoChanged := True;
        SchServer.ProcessControl.PostProcess(Doc, '');
        Doc.GraphicallyInvalidate;

        Saved := P2SaveDocument(ServerDoc);
        DocName := Doc.DocumentName;

        // New physical views render only after the project is loaded from
        // disk. Altium raised a .NET error when the project was closed and
        // the views rendered in the same script run as the edits, so the
        // caller does that in two more runs (RELOADPROJECT, then RENDER).
        if Saved and (ViewUids.Count > 0) then
        begin
            PrjPath := ProjectPathOfDocument(DocPath);
            if (PrjPath <> '') then
                Unsaved := P7UnsavedInReload(PrjPath);
            if (PrjPath = '') then
                Misses.Add('physical_view_not_rendered:document is in no open project')
            else if (Unsaved <> '') then
                Misses.Add('physical_view_not_rendered:save or close first: ' + Unsaved)
            else
            begin
                for j := 0 to ViewUids.Count - 1 do
                begin
                    if (j > 0) then RenderPending := RenderPending + ', ';
                    RenderPending := RenderPending + '"' + ViewUids[j] + '"';
                end;
                // The project reload links the bundles too
                GeoChanged := False;
            end;
        end;

        // Bundle ends connect to the connection points under them only when
        // Altium loads the drawing: close it, open it again, save the links.
        // Client.CloseDocument closes only the document tab (never the owning
        // project or parent .PrjMbd, which WorkspaceManager:CloseObject closed).
        if Saved and GeoChanged then
        begin
            Doc := nil;
            Client.CloseDocument(ServerDoc);
            ServerDoc := Client.OpenDocument('HarnessLayoutDrawing', DocPath);
            if (ServerDoc <> nil) then
            begin
                Client.ShowDocument(ServerDoc);
                Reloaded := P2SaveDocument(ServerDoc);
            end;
            Saved := Reloaded;
        end;

        InfoStr := '';
        for i := 0 to Misses.Count - 1 do
        begin
            if (i > 0) then InfoStr := InfoStr + ', ';
            InfoStr := InfoStr + '"' + JSONEscapeString(Misses[i]) + '"';
        end;
        if (Misses.Count = 0) and Saved then
            Result := '{"success": true'
        else
            Result := '{"success": false';
        if Saved then
            Result := Result + ', "saved": true'
        else if P2ViewOnly(DocPath) then
            Result := Result + ', "saved": false, "view_only": true, "error": "document was not ' +
                      'saved: its project is view-only in Altium (no valid licence or subscription)"'
        else
            Result := Result + ', "saved": false, "error": "document was not saved"';
        Result := Result + ', "document": "' + JSONEscapeString(DocName) +
                  '", "deleted": ' + IntToStr(Deleted) +
                  ', "connectors_moved": ' + IntToStr(ConnMoved) +
                  ', "connection_points_created": ' + IntToStr(CpCreated) +
                  ', "connection_points_updated": ' + IntToStr(CpUpdated) +
                  ', "assignments": ' + IntToStr(Assigned) +
                  ', "bundles_created": ' + IntToStr(BunCreated) +
                  ', "bundles_updated": ' + IntToStr(BunUpdated) +
                  ', "coverings_created": ' + IntToStr(CovCreated) +
                  ', "coverings_updated": ' + IntToStr(CovUpdated) +
                  ', "layout_labels_created": ' + IntToStr(LblCreated) +
                  ', "layout_labels_updated": ' + IntToStr(LblUpdated) +
                  ', "parameters_set": ' + IntToStr(ParamsSet) +
                  ', "parameters_deleted": ' + IntToStr(ParamsDeleted) +
                  ', "associated_parts_set": ' + IntToStr(AssocPartsSet) +
                  ', "views_changed": ' + IntToStr(ViewsChanged) +
                  ', "wire_lengths_set": ' + IntToStr(WireLengths) +
                  ', "texts_placed": ' + IntToStr(TextsPlaced) +
                  ', "connection_point_pins_synced": ' + IntToStr(PinsSynced) +
                  ', "views_rendered": ' + IntToStr(Rendered) +
                  ', "render_pending": [' + RenderPending + ']' +
                  ', "reloaded": ' + LowerCase(BoolToStr(Reloaded, True)) +
                  ', "notes_changed": ' + IntToStr(NotesChanged) +
                  ', "graphics_moved": ' + IntToStr(GraphicsMoved) +
                  ', "graphics_copied": ' + IntToStr(GraphicsCopied) +
                  ', "not_found": [' + InfoStr + ']}';
    finally
        PinMemory.Free;
        CopyTxtNew.Free;
        CopyTxtOld.Free;
        CopyNone.Free;
        ViewUids.Free;
        Cleared.Free;
        Misses.Free;
        Spec.Free;
    end;
end;

// import_harness_changes: read-only check before Altium's "Import Changes
// From ..." on a document of an open harness project: a layout drawing
// (.LdrDoc) takes the wiring diagrams' changes (Design menu, process
// Sch:ImportChangesFromWiringDiagram, no ECO dialog), a Draftsman drawing
// (.HarDwf) re-reads its layout drawing (Tools menu, PcbDrawing:UpdateBoard).
// Refused while a document of the project has unsaved changes, so only the
// import is saved. The server opens, imports and saves afterwards as
// standalone scripts (sandbox) that focus the document through its project,
// written so when the bridge ran as a script project, whose save wrote the
// layout without the import Altium held in memory (2026-10-29). Since the
// bridge runs a script file, its save keeps the import (2026-11-04).
function ExecuteImportHarnessChanges(DocPath: String): String;
var
    PrjPath   : String;
    Kind      : String;
    Process   : String;
    Unsaved   : String;
    WasOpen   : Boolean;
begin
    Result := '';
    DocPath := StringReplace(DocPath, '/', '\', REPLACEALL);
    Kind := SchDocumentKind(DocPath);
    if (Kind = 'HarnessLayoutDrawing') then
        Process := 'Sch:ImportChangesFromWiringDiagram'
    else if (Kind = 'HarnessDrawing') then
        Process := 'PcbDrawing:UpdateBoard'
    else
    begin
        Result := '{"success": false, "error": "document_path must be a .LdrDoc or .HarDwf: ' +
                  JSONEscapeString(DocPath) + '"}';
        Exit;
    end;
    PrjPath := ProjectPathOfDocument(DocPath);
    if (PrjPath = '') then
    begin
        Result := '{"success": false, "error": "no open harness project holds ' +
                  JSONEscapeString(ExtractFileName(DocPath)) + '; open its project in Altium first"}';
        Exit;
    end;
    // The import reads the documents in memory and the result is checked
    // against the saved wiring diagrams, so everything must be saved
    Unsaved := UnsavedProjectDocuments(PrjPath);
    if (Unsaved <> '') then
    begin
        Result := '{"success": false, "error": "unsaved changes in Altium (' +
                  JSONEscapeString(Unsaved) + '); save or discard them first", "modified": true}';
        Exit;
    end;
    WasOpen := (FindOpenDocument(DocPath) <> nil);
    Result := '{"success": true, "document": "' + JSONEscapeString(DocPath) +
              '", "project": "' + JSONEscapeString(PrjPath) +
              '", "process": "' + Process +
              '", "was_open": ' + LowerCase(BoolToStr(WasOpen, True)) + '}';
end;

// layout_bundle_content: "document_path" (.LdrDoc). Read-only: the wires and
// cables Altium itself routes through every bundle (GetBundleContent), to check
// a reader's routes against, and each routed wire's length as Altium computes it
// for its length type (GetState_TotalLength; routed = the route length, both in
// internal units; a wire in several bundles is listed once per bundle). Opens the
// drawing when it is closed and closes it again afterwards (never saved).
function ExecuteLayoutBundleContentCommand(RequestData: TStringList): String;
var
    i, k, m     : Integer;
    BcPath      : String;
    BcServerDoc : IServerDocument;
    BcDoc       : ISch_Document;
    BcIter      : ISch_Iterator;
    BcBundle    : ISch_GraphicalObject;
    BcContent   : IDispatch;
    BcLine      : IDispatch;
    BcWasOpen   : Boolean;
    BcModified  : Boolean;
    BcJson      : String;
    BcLines     : String;
    BcWires     : String;
    BcWire      : IDispatch;
    BcLengths   : String;
begin
    BcPath := '';
    if (RequestData <> nil) then
        for i := 0 to RequestData.Count - 1 do
            if (Pos('"document_path"', RequestData[i]) > 0) then
                BcPath := JSONLineValue(RequestData[i]);
    BcPath := StringReplace(BcPath, '/', '\', REPLACEALL);
    if (SchDocumentKind(BcPath) <> 'HarnessLayoutDrawing') then
    begin
        Result := '{"success": false, "error": "document_path must be a .LdrDoc: ' +
                  JSONEscapeString(BcPath) + '"}';
        Exit;
    end;
    BcServerDoc := FindOpenDocument(BcPath);
    BcWasOpen := (BcServerDoc <> nil);
    if not BcWasOpen then
        BcServerDoc := Client.OpenDocument('HarnessLayoutDrawing', BcPath);
    BcDoc := SchServer.GetSchDocumentByPath(BcPath);
    if (BcServerDoc = nil) or (BcDoc = nil) then
    begin
        Result := '{"success": false, "error": "Altium could not open ' +
                  JSONEscapeString(BcPath) + '; open its harness project first"}';
        Exit;
    end;
    BcModified := DocumentModified(BcServerDoc);
    BcJson := '';
    BcLengths := '';
    BcIter := BcDoc.SchIterator_Create;
    BcIter.AddFilter_ObjectSet(MkSet(86));
    BcBundle := BcIter.FirstSchObject;
    while (BcBundle <> nil) do
    begin
        BcContent := BcDoc.GetBundleContent(BcBundle);
        BcLines := '';
        if (BcContent <> nil) then
            for k := 0 to BcContent.GetSubLinesContentCount - 1 do
            begin
                BcLine := BcContent.GetSubLineContent(k);
                BcWires := '';
                for m := 0 to BcLine.GetSubWiresDataCount - 1 do
                begin
                    BcWire := BcLine.GetSubWireData(m);
                    if (BcWires <> '') then BcWires := BcWires + ', ';
                    BcWires := BcWires + '"' + JSONEscapeString(BcWire.GetState_Name) + '"';
                    if (BcLengths <> '') then BcLengths := BcLengths + ', ';
                    BcLengths := BcLengths + '{"wire": "' + JSONEscapeString(BcWire.GetState_Name) +
                                 '", "total": ' + IntToStr(BcWire.GetState_TotalLength) +
                                 ', "routed": ' + IntToStr(BcWire.GetState_AutogeneratedLength) + '}';
                end;
                if (BcLines <> '') then BcLines := BcLines + ', ';
                BcLines := BcLines + '{"name": "' + JSONEscapeString(BcLine.GetName) +
                           '", "wires": [' + BcWires + ']}';
            end;
        if (BcJson <> '') then BcJson := BcJson + ', ';
        BcJson := BcJson + '{"unique_id": "' + JSONEscapeString(BcBundle.UniqueId) +
                  '", "lines": [' + BcLines + ']}';
        BcBundle := BcIter.NextSchObject;
    end;
    BcDoc.SchIterator_Destroy(BcIter);
    if (not BcWasOpen) and (not BcModified) then
        Client.CloseDocument(BcServerDoc);
    Result := '{"success": true, "document": "' + JSONEscapeString(BcPath) +
              '", "was_open": ' + LowerCase(BoolToStr(BcWasOpen, True)) +
              ', "modified": ' + LowerCase(BoolToStr(BcModified, True)) +
              ', "bundles": [' + BcJson + '], "wire_lengths": [' + BcLengths + ']}';
end;

// import_harness_changes: "document_path" (.LdrDoc or .HarDwf)
function ExecuteImportHarnessChangesCommand(RequestData: TStringList): String;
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
    Result := ExecuteImportHarnessChanges(DocPath);
end;
