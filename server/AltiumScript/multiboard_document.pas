// Altium's hold on the documents the server edits on disk (multi-board
// schematics .MbsDoc, Draftsman harness drawings .HarDwf): the bridge
// command multiboard_document (status / close / open, and for a .MbsDoc
// export / loaded) and its request reader. Python side: _multiboard_document
// in server/multiboard_tools.py.
// Bundled with the other units into one script file (script_bundle.py):
// routine and global names unique across all units, no call cycles, and
// each routine defined above its first caller in this unit (the script
// project, the fallback, does not reorder).

// multiboard_document: whether Altium holds a document the server edits on
// disk (multi-board schematic .MbsDoc, kind SdDoc; Draftsman harness drawing
// .HarDwf, kind HarnessDrawing) and has unsaved edits in it, so the server can edit the saved
// file while Altium does not hold it. Action "close" closes the document
// only when it has no unsaved edits (never its project); "open" opens it, or
// shows it when it is open already (no reload); "status" changes nothing.
function ExecuteMultiboardDocument(Action: String; DocPath: String): String;
var
    ServerDoc : IServerDocument;
    IsOpen    : String;
    Modified  : String;
begin
    Result := '';
    try
        DocPath := StringReplace(DocPath, '/', '\', REPLACEALL);
        if (DocPath = '') then
        begin
            Result := '{"success": false, "error": "document_path is required"}';
            Exit;
        end;
        if IsChildProjectEntry('', DocPath) or
           (UpperCase(ExtractFileExt(DocPath)) = '.PRJMBD') then
        begin
            if (Action = 'open') and (FindOpenProjectByPath(DocPath) = nil) then
            begin
                ResetParameters;
                AddStringParameter('ObjectKind', 'Project');
                AddStringParameter('FileName', DocPath);
                RunProcess('WorkspaceManager:OpenObject');
            end;
            EnsureMultiboardSubprojectsOpen;
            IsOpen := 'false';
            if (FindOpenProjectByPath(DocPath) <> nil) then
                IsOpen := 'true';
            Result := '{"success": true, "action": "' + Action + '", "open": ' + IsOpen +
                      ', "modified": false}';
            Exit;
        end;
        ServerDoc := FindOpenDocument(DocPath);
        if (Action = 'close') and (ServerDoc <> nil) then
        begin
            if DocumentModified(ServerDoc) then
            begin
                Result := '{"success": false, "error": "the document has unsaved changes in Altium", "open": true, "modified": true}';
                Exit;
            end;
            Client.CloseDocument(ServerDoc);
            ServerDoc := FindOpenDocument(DocPath);
        end
        else if (Action = 'open') then
        begin
            if (ServerDoc = nil) then
                ServerDoc := Client.OpenDocument(SchDocumentKind(DocPath), DocPath);
            if (ServerDoc <> nil) then
                Client.ShowDocument(ServerDoc);
        end;
        IsOpen := 'false';
        Modified := 'false';
        if (ServerDoc <> nil) then
        begin
            IsOpen := 'true';
            if DocumentModified(ServerDoc) then
                Modified := 'true';
        end;
        Result := '{"success": true, "action": "' + Action + '", "open": ' + IsOpen +
                  ', "modified": ' + Modified + '}';
    except
        Result := '{"success": false, "error": "Exception in multiboard_document"}';
        LogScriptError('Error in ExecuteMultiboardDocument');
    end;
end;

// Close a document this command opened itself, unless it has been edited since
procedure P14CloseOwnDocument(ServerDoc: IServerDocument);
begin
    if (ServerDoc <> nil) and (not DocumentModified(ServerDoc)) then
        Client.CloseDocument(ServerDoc);
end;

// Path of the document in the current view, '' when there is none
function P14FrontDocument(Dummy: Integer): String;
begin
    Result := '';
    if (Client.CurrentView <> nil) and (Client.CurrentView.OwnerDocument <> nil) then
        Result := Client.CurrentView.OwnerDocument.FileName;
end;

// Show the document that had the focus before this command showed another
procedure P14ShowAgain(PrevPath: String; ShownPath: String);
var
    Prev : IServerDocument;
begin
    if (PrevPath = '') or (NormalizedPath(PrevPath) = NormalizedPath(ShownPath)) then
        Exit;
    Prev := FindOpenDocument(PrevPath);
    if (Prev <> nil) then
        Client.ShowDocument(Prev);
end;

// 'true' when a document this command opened is still open
function P14LeftOpen(Opened: Boolean; DocPath: String): String;
begin
    Result := 'false';
    if Opened and (FindOpenDocument(DocPath) <> nil) then
        Result := 'true';
end;

// multiboard_document "export": the schematic as pdf or svg, through the
// editor's own export processes. They act on the current view, so the document
// is shown first (opened if needed), then the document that had the focus is
// shown again. A document opened here stays open after its export: Altium has
// crashed at Client.CloseDocument right after exports.
// No bitmap: Altium's bitmap export draws only frame and grid, not the blocks.
function P14Export(DocPath: String; Kind: String; OutPath: String): String;
var
    ServerDoc   : IServerDocument;
    Opened      : Boolean;
    Sent        : Boolean;
    ProcessName : String;
    Params      : String;
    Modified    : String;
    Shown       : String;
    PrevPath    : String;
begin
    Result := '';
    Opened := False;
    Sent := False;
    ServerDoc := nil;
    PrevPath := '';
    try
        ProcessName := 'SystemDesigner:ExportToPdf';
        if (Kind = 'svg') then
            ProcessName := 'SystemDesigner:ExportToSvg';
        PrevPath := P14FrontDocument(0);
        ServerDoc := FindOpenDocument(DocPath);
        if (ServerDoc = nil) then
        begin
            ServerDoc := Client.OpenDocument('SdDoc', DocPath);
            Opened := ServerDoc <> nil;
        end;
        if (ServerDoc = nil) then
        begin
            Result := '{"success": false, "error": "Altium could not open the document", "left_open": false}';
            Exit;
        end;
        Client.ShowDocument(ServerDoc);
        Shown := P14FrontDocument(0);
        if (NormalizedPath(Shown) <> NormalizedPath(DocPath)) then
        begin
            if Opened then P14CloseOwnDocument(ServerDoc);
            P14ShowAgain(PrevPath, DocPath);
            Result := '{"success": false, "error": "Altium did not bring the document to the front; nothing exported", "left_open": ' + P14LeftOpen(Opened, DocPath) + '}';
            Exit;
        end;
        Modified := 'false';
        if DocumentModified(ServerDoc) then
            Modified := 'true';
        Params := 'Path=' + OutPath;
        Sent := True;
        Client.SendMessage(ProcessName, Params, Length(Params) + 255, Client.CurrentView);
        P14ShowAgain(PrevPath, DocPath);
        Result := '{"success": true, "action": "export", "modified": ' + Modified +
                  ', "left_open": ' + P14LeftOpen(Opened, DocPath) + '}';
    except
        if Opened and (not Sent) then P14CloseOwnDocument(ServerDoc);
        P14ShowAgain(PrevPath, DocPath);
        LogScriptError('Error in P14Export');
        Result := '{"success": false, "error": "Exception in multiboard_document export", "left_open": ' + P14LeftOpen(Opened, DocPath) + '}';
    end;
end;

// One block of the loaded document: designator and number of entries
function P14Block(Block: IDispatch): String;
begin
    Result := '{"designator": "' + JSONEscapeString(Block.GetDesignator) +
              '", "entries": ' + IntToStr(Block.GetEntryCount) + '}';
end;

// multiboard_document "loaded": what Altium's own loader finds in the document
// (the live data of one it holds, else the saved file). The loader's server
// only exists once a multi-board document has been opened in this session: the
// first time, the document is opened, shown and closed again.
function P14Loaded(DocPath: String): String;
var
    ServerDoc  : IServerDocument;
    Opened     : Boolean;
    Data       : IDispatch;
    i          : Integer;
    Modules    : String;
    Parts      : String;
    Placed     : String;
    IsOpen     : String;
    Modified   : String;
    PrevPath   : String;
    LoadPath   : String;
    Params     : String;
begin
    Result := '';
    Opened := False;
    ServerDoc := nil;
    PrevPath := '';
    try
        PrevPath := P14FrontDocument(0);
        ServerDoc := FindOpenDocument(DocPath);
        if (SystemDesignServer = nil) then
        begin
            if (ServerDoc = nil) then
            begin
                ServerDoc := Client.OpenDocument('SdDoc', DocPath);
                Opened := ServerDoc <> nil;
            end;
            if (ServerDoc <> nil) then
                Client.ShowDocument(ServerDoc);
        end;
        if (SystemDesignServer = nil) then
        begin
            if Opened then P14CloseOwnDocument(ServerDoc);
            P14ShowAgain(PrevPath, DocPath);
            Result := '{"success": false, "error": "SystemDesignServer is not available although the document was opened", "left_open": ' + P14LeftOpen(Opened, DocPath) + '}';
            Exit;
        end;
        LoadPath := DocPath;
        if (ServerDoc <> nil) then
            LoadPath := ServerDoc.FileName;
        Data := SystemDesignServer.GetDocumentDataByPath(LoadPath);
        if (Data = nil) then
        begin
            if Opened then P14CloseOwnDocument(ServerDoc);
            P14ShowAgain(PrevPath, DocPath);
            Result := '{"success": false, "error": "Altium could not load the document", "left_open": ' + P14LeftOpen(Opened, DocPath) + '}';
            Exit;
        end;
        Modules := '';
        for i := 0 to Data.GetModuleCount - 1 do
        begin
            if (Modules <> '') then Modules := Modules + ', ';
            Modules := Modules + P14Block(Data.GetModule(i));
        end;
        Parts := '';
        for i := 0 to Data.GetVirtualModuleCount - 1 do
        begin
            if (Parts <> '') then Parts := Parts + ', ';
            Parts := Parts + P14Block(Data.GetVirtualModule(i));
        end;
        Placed := '';
        for i := 0 to Data.GetPlaceableComponentCount - 1 do
        begin
            if (Placed <> '') then Placed := Placed + ', ';
            Placed := Placed + P14Block(Data.GetPlaceableComponent(i));
        end;
        IsOpen := 'false';
        Modified := 'false';
        if (ServerDoc <> nil) and (not Opened) then
        begin
            IsOpen := 'true';
            if DocumentModified(ServerDoc) then
                Modified := 'true';
        end;
        Params := '"success": true, "action": "loaded", "open": ' + IsOpen +
                  ', "modified": ' + Modified +
                  ', "modules": [' + Modules + '], "custom_parts": [' + Parts +
                  '], "custom_connections": [' + Placed +
                  '], "connections": ' + IntToStr(Data.GetConnectionCount);
        if Opened then P14CloseOwnDocument(ServerDoc);
        P14ShowAgain(PrevPath, DocPath);
        Result := '{' + Params + ', "left_open": ' + P14LeftOpen(Opened, DocPath) + '}';
    except
        if Opened then P14CloseOwnDocument(ServerDoc);
        P14ShowAgain(PrevPath, DocPath);
        LogScriptError('Error in P14Loaded');
        Result := '{"success": false, "error": "Exception in multiboard_document loaded", "left_open": ' + P14LeftOpen(Opened, DocPath) + '}';
    end;
end;

// multiboard_document: "action" (status | close | open | export | loaded),
// "document_path"; for export also "output_path" and "export_format" (pdf |
// svg)
function ExecuteMultiboardDocumentCommand(RequestData: TStringList): String;
var
    i: Integer;
    DocPath, Action: String;
    OutPath, Kind: String;
begin
    DocPath := '';
    Action := 'status';
    OutPath := '';
    Kind := '';
    if (RequestData <> nil) then
    begin
        for i := 0 to RequestData.Count - 1 do
        begin
            if (Pos('"document_path"', RequestData[i]) > 0) then
                DocPath := JSONLineValue(RequestData[i])
            else if (Pos('"action"', RequestData[i]) > 0) then
                Action := JSONLineValue(RequestData[i])
            else if (Pos('"output_path"', RequestData[i]) > 0) then
                OutPath := JSONLineValue(RequestData[i])
            else if (Pos('"export_format"', RequestData[i]) > 0) then
                Kind := JSONLineValue(RequestData[i]);
        end;
    end;
    DocPath := StringReplace(DocPath, '/', '\', REPLACEALL);
    OutPath := StringReplace(OutPath, '/', '\', REPLACEALL);
    if (Action = 'export') then
        Result := P14Export(DocPath, Kind, OutPath)
    else if (Action = 'loaded') then
        Result := P14Loaded(DocPath)
    else
        Result := ExecuteMultiboardDocument(Action, DocPath);
end;
