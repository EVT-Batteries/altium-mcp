// Altium's hold on the documents the server edits on disk (multi-board
// schematics .MbsDoc, Draftsman harness drawings .HarDwf): the bridge
// command multiboard_document (status / close / open) and its request
// reader. Python side: _multiboard_document in server/multiboard_tools.py.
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

// multiboard_document: "action" (status | close | open), "document_path"
function ExecuteMultiboardDocumentCommand(RequestData: TStringList): String;
var
    i: Integer;
    DocPath, Action: String;
begin
    DocPath := '';
    Action := 'status';
    if (RequestData <> nil) then
    begin
        for i := 0 to RequestData.Count - 1 do
        begin
            if (Pos('"document_path"', RequestData[i]) > 0) then
                DocPath := JSONLineValue(RequestData[i])
            else if (Pos('"action"', RequestData[i]) > 0) then
                Action := JSONLineValue(RequestData[i]);
        end;
    end;
    Result := ExecuteMultiboardDocument(Action, DocPath);
end;
