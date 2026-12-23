const
    DEFAULT = 'Blank';
    SCRIPT_ERROR_LOG = 'C:\Users\Public\altium_mcp\script_errors.log';
    PROGRESS_FILE = 'C:\Users\Public\altium_mcp\progress.txt';
    // The board the PCB tools last ran on, see FocusBoardForCommand
    LAST_BOARD_FILE = 'C:\Users\Public\altium_mcp\last_board.txt';
    // The last focused design project, see FocusedDesignProject
    LAST_PROJECT_FILE = 'C:\Users\Public\altium_mcp\last_project.txt';

var
    // Why the last EnsureDocumentFocused call failed; reported to the server.
    FocusFailure : String;
    // When ReportProgress last wrote PROGRESS_FILE
    LastProgress : Double;
    // The last message passed to LogScriptError during this run. A command
    // that gives up with an empty result has logged why; Run replies with it.
    LastScriptError : String;

// Tell the server a long command is still working. The server waits as long
// as this file keeps changing, instead of stopping the command after a fixed
// time. Writes at most once a second, so it is cheap to call on every item
// of a batch.
procedure ReportProgress;
var
    L : TStringList;
begin
    if Now - LastProgress < 1 / 86400 then Exit;
    LastProgress := Now;
    L := TStringList.Create;
    try
        L.Text := FormatDateTime('yyyy-mm-dd hh:nn:ss', Now);
        L.SaveToFile(PROGRESS_FILE);
    except
    end;
    L.Free;
end;

// Errors must never be modal. The server is driven by an agent with no hands:
// a ShowMessage box blocks this script before it writes its response, every
// later request then times out, and Altium reports "another instance is
// busy" until a human clicks OK. Log instead; the caller returns the error.
procedure LogScriptError(Msg: String);
var
    L : TStringList;
begin
    LastScriptError := Msg;
    L := TStringList.Create;
    try
        if FileExists(SCRIPT_ERROR_LOG) then L.LoadFromFile(SCRIPT_ERROR_LOG);
        L.Add(FormatDateTime('yyyy-mm-dd hh:nn:ss', Now) + '  ' + Msg);
        while L.Count > 500 do L.Delete(0);
        L.SaveToFile(SCRIPT_ERROR_LOG);
    except
    end;
end;

{..............................................................................}
{ Get path of this script project.                                             }
{ Get prj path from Jeff Collins and William Kitchen's stripped down version   }
{..............................................................................}
function ScriptProjectPath(Workspace: IWorkspace) : String;
var
  Project   : IProject;
  scriptsPath : TDynamicString;
  candidatePath : TDynamicString;
  rootDir : TDynamicString;
  projectCount : Integer;
  i      : Integer;
begin
  if (Workspace = nil) then begin result:=''; exit; end;
  { Get a count of the number of currently opened projects.  The script project
    from which this script runs must be one of these. }
  projectCount := Workspace.DM_ProjectCount();
  { Loop over all the open projects.  We're looking for constScriptProjectName
    (of which we are a part).  Once we find this, we want to record the
    path to the script project directory.
    If multiple projects match (e.g. stale copies cached by Altium), prefer
    the one whose ROOT_DIR contains request.json — since the MCP server
    writes request.json before launching, only the active copy will have it. }
  scriptsPath:='';
  for i:=0 to projectCount-1 do
  begin
    { Get reference to project # i. }
    Project := Workspace.DM_Projects(i);
    { See if we found our script project. }
    if (AnsiPos(constScriptProjectName, Project.DM_ProjectFullPath) > 0) then
    begin
      { Strip off project name to give us just the path. }
      candidatePath := StringReplace(Project.DM_ProjectFullPath, '\' +
      constScriptProjectName + '.PrjScr','', MkSet(rfReplaceAll,rfIgnoreCase));

      { Check if request.json exists at this candidate's ROOT_DIR }
      rootDir := ExtractFilePath(ExtractFilePath(candidatePath));
      if FileExists(rootDir + 'request.json') then
      begin
        { Found the active copy — use it immediately }
        result := candidatePath;
        exit;
      end;

      { Keep as fallback in case no candidate has request.json }
      if scriptsPath = '' then
        scriptsPath := candidatePath;
    end;
  end;
  result := scriptsPath;
end;

// Find the first open OutJob document
function GetOpenOutputJob(): String;
var
    Project     : IProject;
    ProjectIdx, I  : Integer;
    Doc: IDocument;
    DocKind: String;
begin
    result := '';
    EnsureMultiboardSubprojectsOpen;
    for ProjectIdx := 0 to GetWorkspace.DM_ProjectCount - 1 do
    begin
        Project := GetWorkspace.DM_Projects(ProjectIdx);
        if Project = Nil then Exit;

        // Iterate all documents in the project
        for I := 0 to Project.DM_LogicalDocumentCount - 1 do
        begin
            Doc := Project.DM_LogicalDocuments(I);
            DocKind := Doc.DM_DocumentKind;
            if DocKind = 'OUTPUTJOB' then
            begin
                result := Doc.DM_FullPath;
                Exit;
            end;
        end;
    end;
end;

// The file name of a path written with '\' or '/': ExtractFileName splits
// only at '\' and ':', so 'C:/dir/lib.SchLib' (a form Altium holds some
// documents under) gave '/dir/lib.SchLib'
function FileNameOf(Path: String): String;
begin
    Result := ExtractFileName(StringReplace(Path, '/', '\', REPLACEALL));
end;

// A path in the form Altium reports it (DM_FullPath): backslashes, no '..'
function NormalizePath(Path: String): String;
begin
    result := ExpandFileName(StringReplace(Path, '/', '\', REPLACEALL));
end;

function IsAbsolutePath(Path: String): Boolean;
var
    P: String;
begin
    P := StringReplace(Path, '/', '\', REPLACEALL);
    Result := (Copy(P, 2, 2) = ':\') or (Copy(P, 1, 2) = '\\');
end;

// A requested path is used only when it is a full path to an existing
// .OutJob. A relative path would resolve against Altium's working folder,
// and any other file type would be opened as an OutJob.
function IsUsableOutJobPath(RequestedPath: String): Boolean;
begin
    Result := IsAbsolutePath(RequestedPath) and
              (LowerCase(ExtractFileExt(RequestedPath)) = '.outjob') and
              FileExists(RequestedPath);
end;

// The OutJob a request names, or the first open one when it names none.
// Returns '' when the named path is not usable, or nothing is open.
function ResolveOutJobPath(RequestedPath: String): String;
begin
    if RequestedPath <> '' then
    begin
        if IsUsableOutJobPath(RequestedPath) then
            result := NormalizePath(RequestedPath)
        else
            result := '';
    end
    else
        result := GetOpenOutputJob();
end;

// Error text for an OutJob that ResolveOutJobPath could not resolve
function OutJobNotFoundError(RequestedPath: String): String;
begin
    if RequestedPath = '' then
        result := 'No open OutJob document found'
    else if not IsAbsolutePath(RequestedPath) then
        result := 'outjob_path must be a full path: ' + RequestedPath
    else if LowerCase(ExtractFileExt(RequestedPath)) <> '.outjob' then
        result := 'Not an .OutJob file: ' + RequestedPath
    else
        result := 'OutJob file not found: ' + RequestedPath;
end;

// Return the Index-th (0-based) field of a pipe-delimited string,
// e.g. GetFieldFromPipeString('R1|100|200', 1) = '100'.
// Returns '' if the field does not exist.
function GetFieldFromPipeString(S: String; Index: Integer): String;
var
    i, FieldStart, FieldIndex: Integer;
begin
    Result := '';
    FieldIndex := 0;
    FieldStart := 1;
    for i := 1 to Length(S) do
    begin
        if S[i] = '|' then
        begin
            if FieldIndex = Index then
            begin
                Result := Copy(S, FieldStart, i - FieldStart);
                Exit;
            end;
            FieldIndex := FieldIndex + 1;
            FieldStart := i + 1;
        end;
    end;
    if FieldIndex = Index then
        Result := Copy(S, FieldStart, Length(S) - FieldStart + 1);
end;

// A file path in one canonical spelling for comparisons: lower case,
// backslashes, and doubled separators collapsed (a leading \\ of a UNC path
// is kept)
function NormalizedPath(Path: String): String;
var
    Lead : String;
begin
    Result := LowerCase(StringReplace(Trim(Path), '/', '\', REPLACEALL));
    Lead := '';
    if (Copy(Result, 1, 2) = '\\') then
    begin
        Lead := '\\';
        Result := Copy(Result, 3, Length(Result));
    end;
    while (Pos('\\', Result) > 0) do
        Result := StringReplace(Result, '\\', '\', REPLACEALL);
    Result := Lead + Result;
end;

// The Client.OpenDocument kind for a schematic-editor document: harness
// wiring diagrams and layout drawings do not open as 'SCH'
function SchDocumentKind(Path: String): String;
begin
    if (AnsiUpperCase(ExtractFileExt(Path)) = '.WIRDOC') then
        Result := 'HarnessWiringDiagram'
    else if (AnsiUpperCase(ExtractFileExt(Path)) = '.LDRDOC') then
        Result := 'HarnessLayoutDrawing'
    else if (AnsiUpperCase(ExtractFileExt(Path)) = '.MBSDOC') then
        Result := 'SdDoc'
    else if (AnsiUpperCase(ExtractFileExt(Path)) = '.HARDWF') or
            (AnsiUpperCase(ExtractFileExt(Path)) = '.HARDOT') then
        Result := 'HarnessDrawing'
    else
        Result := 'SCH';
end;

// True for a schematic-editor document kind other than a plain schematic
function IsHarnessDocumentKind(Kind: String): Boolean;
begin
    Result := (AnsiUpperCase(Kind) = 'HARNESSWIRINGDIAGRAM') or
              (AnsiUpperCase(Kind) = 'HARNESSLAYOUTDRAWING');
end;

// True when Project is nil, a script project (.PrjScr), or Altium's
// synthetic "Free Documents" container rather than a real design project.
function IsNonDesignProject(Project: IProject): Boolean;
var
    PrjPath : String;
begin
    Result := True;
    if (Project = nil) then Exit;
    PrjPath := Trim(Project.DM_ProjectFullPath);
    Result := (PrjPath = '') or
              (UpperCase(PrjPath) = 'FREE DOCUMENTS') or
              (UpperCase(ExtractFileExt(PrjPath)) = '.PRJSCR');
end;

// True when a logical document entry of a multi-board project (.PrjMbd) is a
// child subproject (.PrjHar or .PrjPcb) rather than a document tab.
function IsChildProjectEntry(Kind: String; Path: String): Boolean;
var
    Ext : String;
begin
    Ext := UpperCase(ExtractFileExt(Path));
    Result := SameText(Kind, 'HarnessDesign') or
              SameText(Kind, 'PcbProject') or
              (Ext = '.PRJHAR') or
              (Ext = '.PRJPCB');
end;

// The open project in GetWorkspace.DM_Projects at PrjPath, or nil.
function FindOpenProjectByPath(PrjPath: String): IProject;
var
    P       : Integer;
    Project : IProject;
    Want    : String;
begin
    Result := nil;
    Want := NormalizedPath(PrjPath);
    if (Want = '') or (GetWorkspace = nil) then Exit;
    for P := 0 to GetWorkspace.DM_ProjectCount - 1 do
    begin
        Project := GetWorkspace.DM_Projects(P);
        if (Project <> nil) and (NormalizedPath(Project.DM_ProjectFullPath) = Want) then
        begin
            Result := Project;
            Exit;
        end;
    end;
end;

// Ensure every child subproject (.PrjHar, .PrjPcb) listed by an open
// multi-board project (.PrjMbd) is also loaded in GetWorkspace.DM_Projects.
procedure EnsureMultiboardSubprojectsOpen;
var
    P, I    : Integer;
    Project : IProject;
    Doc     : IDocument;
    Missing : TStringList;
begin
    if (GetWorkspace = nil) then Exit;
    Missing := TStringList.Create;
    try
        for P := 0 to GetWorkspace.DM_ProjectCount - 1 do
        begin
            Project := GetWorkspace.DM_Projects(P);
            if (Project = nil) or
               (UpperCase(ExtractFileExt(Project.DM_ProjectFullPath)) <> '.PRJMBD') then
                Continue;
            for I := 0 to Project.DM_LogicalDocumentCount - 1 do
            begin
                Doc := Project.DM_LogicalDocuments(I);
                if (Doc <> nil) and
                   IsChildProjectEntry(Doc.DM_DocumentKind, Doc.DM_FullPath) and
                   (FindOpenProjectByPath(Doc.DM_FullPath) = nil) and
                   FileExists(Doc.DM_FullPath) then
                    Missing.Add(Doc.DM_FullPath);
            end;
        end;
        for I := 0 to Missing.Count - 1 do
            if (FindOpenProjectByPath(Missing[I]) = nil) then
            begin
                ResetParameters;
                AddStringParameter('ObjectKind', 'Project');
                AddStringParameter('FileName', Missing[I]);
                RunProcess('WorkspaceManager:OpenObject');
            end;
    finally
        Missing.Free;
    end;
end;

// Full path of the open multi-board project (.PrjMbd) that owns ChildPrjPath
// as a subproject, or '' when ChildPrjPath is a top-level project.
function ParentMultiboardProject(ChildPrjPath: String): String;
var
    P, I    : Integer;
    Project : IProject;
    Doc     : IDocument;
    Want    : String;
begin
    Result := '';
    Want := NormalizedPath(ChildPrjPath);
    if (Want = '') or (GetWorkspace = nil) then Exit;
    for P := 0 to GetWorkspace.DM_ProjectCount - 1 do
    begin
        Project := GetWorkspace.DM_Projects(P);
        if (Project = nil) or
           (UpperCase(ExtractFileExt(Project.DM_ProjectFullPath)) <> '.PRJMBD') then
            Continue;
        for I := 0 to Project.DM_LogicalDocumentCount - 1 do
        begin
            Doc := Project.DM_LogicalDocuments(I);
            if (Doc <> nil) and (NormalizedPath(Doc.DM_FullPath) = Want) then
            begin
                Result := Project.DM_ProjectFullPath;
                Exit;
            end;
        end;
    end;
end;

// The open project in GetWorkspace.DM_Projects that holds DocPath as a
// document, or nil. Ensures multi-board child subprojects are open first.
function FindProjectOfDocument(DocPath: String): IProject;
var
    P, I    : Integer;
    Project : IProject;
    Doc     : IDocument;
    Want    : String;
begin
    Result := nil;
    Want := NormalizedPath(DocPath);
    if (Want = '') or (GetWorkspace = nil) then Exit;
    EnsureMultiboardSubprojectsOpen;
    for P := 0 to GetWorkspace.DM_ProjectCount - 1 do
    begin
        Project := GetWorkspace.DM_Projects(P);
        if (Project = nil) or IsNonDesignProject(Project) then Continue;
        for I := 0 to Project.DM_LogicalDocumentCount - 1 do
        begin
            Doc := Project.DM_LogicalDocuments(I);
            if (Doc <> nil) and
               not IsChildProjectEntry(Doc.DM_DocumentKind, Doc.DM_FullPath) and
               (NormalizedPath(Doc.DM_FullPath) = Want) then
            begin
                Result := Project;
                Exit;
            end;
        end;
    end;
end;

// The focused design project: GetWorkspace.DM_FocusedProject when it is a
// real design project (neither .PrjScr nor "Free Documents"), else the
// project of the active editor document, else the last remembered design
// project in LAST_PROJECT_FILE, else the first open design project.
function FocusedDesignProject(Dummy: Integer): IProject;
var
    Project  : IProject;
    Store    : TStringList;
    LastPath : String;
    P        : Integer;
begin
    Result := nil;
    if (GetWorkspace = nil) then Exit;
    EnsureMultiboardSubprojectsOpen;
    Project := GetWorkspace.DM_FocusedProject;
    if not IsNonDesignProject(Project) then
    begin
        Result := Project;
        Exit;
    end;
    if (Client <> nil) and (Client.CurrentView <> nil) and
       (Client.CurrentView.OwnerDocument <> nil) then
    begin
        Result := FindProjectOfDocument(Client.CurrentView.OwnerDocument.FileName);
        if (Result <> nil) then Exit;
    end;
    LastPath := '';
    if FileExists(LAST_PROJECT_FILE) then
    begin
        Store := TStringList.Create;
        try
            try
                Store.LoadFromFile(LAST_PROJECT_FILE);
                if (Store.Count > 0) then LastPath := Trim(Store[0]);
            except
            end;
        finally
            Store.Free;
        end;
    end;
    if (LastPath <> '') then
    begin
        Project := FindOpenProjectByPath(LastPath);
        if not IsNonDesignProject(Project) then
        begin
            Result := Project;
            Exit;
        end;
    end;
    for P := 0 to GetWorkspace.DM_ProjectCount - 1 do
    begin
        Project := GetWorkspace.DM_Projects(P);
        if not IsNonDesignProject(Project) then
        begin
            Result := Project;
            Exit;
        end;
    end;
end;

// The open document for a file, or nil. Paths are compared case-
// insensitively with separators normalised: Client.IsDocumentOpen misses a
// path spelled differently, and the file would be opened a second time.
function FindOpenDocument(Path: String): IServerDocument;
var
    i, j   : Integer;
    Module : IServerModule;
    Want   : String;
begin
    Result := nil;
    Want := NormalizedPath(Path);
    for i := 0 to Client.Count - 1 do
    begin
        Module := Client.ServerModule[i];
        if (Module <> nil) then
            for j := 0 to Module.DocumentCount - 1 do
                if (NormalizedPath(Module.Documents[j].FileName) = Want) or
                   (ExtractFileName(NormalizedPath(Module.Documents[j].FileName)) = Want) then
                begin
                    Result := Module.Documents[j];
                    Exit;
                end;
    end;
end;

// Whether an open document has unsaved changes. Read through BoolToStr:
// in the bridge, IServerDocument.Modified read directly in a condition or an
// assignment is always False, while passed as an argument it is right (a
// sheet with a real unsaved edit read False one way and True the other).
function DocumentModified(Doc: IServerDocument): Boolean;
begin
    Result := False;
    if Doc = nil then Exit;
    Result := BoolToStr(Doc.Modified, True) = 'True';
end;

// The focused PCB document when it is a board. A focused PCB library also
// has a board, which the PCB server reports as current; it does not count.
function FocusedBoard(Dummy: Integer): IPCB_Board;
var
    Board : IPCB_Board;
begin
    Result := nil;
    Board := GetBoardSafe(0);
    if (Board <> nil) and (UpperCase(ExtractFileExt(Board.FileName)) = '.PCBDOC') then
        Result := Board;
end;

procedure RememberBoard(Path: String);
var
    Store : TStringList;
begin
    Store := TStringList.Create;
    try
        Store.Text := Path;
        try
            Store.SaveToFile(LAST_BOARD_FILE);
        except
        end;
    finally
        Store.Free;
    end;
end;

function RememberedBoard(Dummy: Integer): String;
var
    Store : TStringList;
begin
    Result := '';
    if not FileExists(LAST_BOARD_FILE) then Exit;
    Store := TStringList.Create;
    try
        try
            Store.LoadFromFile(LAST_BOARD_FILE);
            if Store.Count > 0 then Result := Trim(Store[0]);
        except
        end;
    finally
        Store.Free;
    end;
end;

// The net named Name on Board (not case-sensitive), or nil
function FindBoardNet(Board: IPCB_Board; Name: String): IPCB_Net;
var
    Iterator : IPCB_BoardIterator;
    Net      : IPCB_Net;
begin
    Result := nil;
    Iterator := Board.BoardIterator_Create;
    Iterator.AddFilter_ObjectSet(MkSet(eNetObject));
    Iterator.AddFilter_LayerSet(AllLayers);
    Iterator.AddFilter_Method(eProcessAll);
    Net := Iterator.FirstPCBObject;
    while (Net <> nil) and (Result = nil) do
    begin
        if UpperCase(Net.Name) = UpperCase(Name) then Result := Net;
        Net := Iterator.NextPCBObject;
    end;
    Board.BoardIterator_Destroy(Iterator);
end;

// The copper layer of Board called Name: its name in the layer stack
// ("Inner 1") or Altium's layer name ("Mid Layer 1"), not case-sensitive.
// eNoLayer when the board has no such copper layer. Not String2Layer alone:
// it accepts layers the board does not have ("Mid Layer 30" on a four-layer
// board) and does not know names given in the stack.
function ResolveBoardLayer(Board: IPCB_Board; Name: String): Integer;
var
    Iterator : IPCB_LayerObjectIterator;
    Layer    : IPCB_LayerObject;
begin
    Result := eNoLayer;
    Name := UpperCase(Trim(Name));
    Iterator := Board.ElectricalLayerIterator;
    while (Result = eNoLayer) and Iterator.Next do
    begin
        Layer := Iterator.LayerObject;
        if (UpperCase(Layer.Name) = Name) or (UpperCase(Layer2String(Layer.LayerID)) = Name) then
            Result := Layer.LayerID;
    end;
end;

// Bring a board to the front for a PCB command when none is focused: the
// board the PCB tools last ran on while it is still open, else the only
// board in the focused project (or, when that has none, in all open
// projects). With several to choose from it does not guess: a project often
// holds a panel or assembly drawing besides the board, and a command run on
// the wrong one returns empty or wrong data (#33).
function FocusBoardForCommand(CommandName: String): Boolean;
var
    P, I, Pass   : Integer;
    Project      : IProject;
    FocusPrj     : IProject;
    InFocusScope : Boolean;
    Doc          : IDocument;
    Only         : IDocument;
    Last         : String;
    Names        : String;
    Count        : Integer;
    Shown        : IServerDocument;
begin
    Result := False;
    Last := RememberedBoard(0);
    if Last <> '' then
    begin
        // The path as Altium reported it, so an exact lookup finds it. Not
        // FindOpenDocument: it is defined further down this unit, and a
        // routine can only call those defined above it.
        Shown := Client.GetDocumentByPath(Last);
        if Shown <> nil then
        begin
            Client.ShowDocument(Shown);
            if FocusedBoard(0) <> nil then
            begin
                Result := True;
                Exit;
            end;
        end;
    end;

    EnsureMultiboardSubprojectsOpen;
    FocusPrj := FocusedDesignProject(0);
    Count := 0;
    Names := '';
    Only := nil;
    // Pass 1: the focused project (and its child subprojects when it is a
    // .PrjMbd); Pass 2 (only if Pass 1 found none): all other open projects
    for Pass := 1 to 2 do
    begin
        if (Pass = 2) and (Count > 0) then Break;
        for P := 0 to GetWorkspace.DM_ProjectCount - 1 do
        begin
            Project := GetWorkspace.DM_Projects(P);
            if Project = nil then Continue;
            InFocusScope := (FocusPrj <> nil) and
                ((Project = FocusPrj) or
                 (NormalizedPath(ParentMultiboardProject(Project.DM_ProjectFullPath)) =
                  NormalizedPath(FocusPrj.DM_ProjectFullPath)));
            if (Pass = 1) and not InFocusScope then Continue;
            if (Pass = 2) and InFocusScope then Continue;
            for I := 0 to Project.DM_LogicalDocumentCount - 1 do
            begin
                Doc := Project.DM_LogicalDocuments(I);
                if Doc.DM_DocumentKind = 'PCB' then
                begin
                    Count := Count + 1;
                    Only := Doc;
                    if Count <= 6 then
                        Names := Names + ', ' + ExtractFileName(Doc.DM_FullPath);
                end;
            end;
        end;
    end;

    if Count = 1 then
    begin
        Only.DM_OpenAndFocusDocument;
        Sleep(500);
        if FocusedBoard(0) <> nil then
        begin
            RememberBoard(FocusedBoard(0).FileName);
            Result := True;
            Exit;
        end;
        FocusFailure := 'Found a PCB document but could not focus it';
    end
    else if Count = 0 then
        FocusFailure := 'No PCB document found in any open project'
    else
    begin
        if Count > 6 then Names := Names + ', ...';
        FocusFailure := 'The focused document is not a PCB, and ' + IntToStr(Count) +
            ' PCB documents could be meant (' + Copy(Names, 3, Length(Names)) + '). ' +
            'Not guessing: click the board''s tab in Altium (or ask the user to), then retry; ' +
            'the PCB tools then keep using that board.';
    end;
    LogScriptError('EnsureDocumentFocused(' + CommandName + '): ' + FocusFailure);
end;

// Bring the board at Path to the front, opening it when it is not open, for a
// command whose request names its board (board_path) instead of acting on
// whichever board has focus. That is what keeps an edit meant for one board,
// say a copy being tested, off another. '' when it worked, else why not.
function FocusBoardByPath(Path: String): String;
var
    Doc   : IServerDocument;
    Board : IPCB_Board;
begin
    Result := '';
    Doc := Client.GetDocumentByPath(Path);
    if Doc = nil then
    begin
        if not FileExists(Path) then
        begin
            Result := 'Board not found: ' + Path;
            Exit;
        end;
        Doc := Client.OpenDocument('PCB', Path);
    end;
    if Doc = nil then
    begin
        Result := 'Could not open the board ' + Path;
        Exit;
    end;
    Client.ShowDocument(Doc);
    Board := FocusedBoard(0);
    // Remembered like a board focused any other way, so a later command
    // that names no board uses this one
    if (Board = nil) or
       (UpperCase(ExpandFileName(Board.FileName)) <> UpperCase(ExpandFileName(Path))) then
        Result := 'Could not bring the board ' + Path + ' to the front'
    else
        RememberBoard(Board.FileName);
end;

// True when the user works in a harness project: its focused design project
// is a .PrjHar or the active editor shows a harness document. A PCB command
// then must not go looking for a board in some other open project (the
// remembered board or the only one open): it would answer, or even change,
// an unrelated design; failing lets the server answer from the harness.
function HarnessProjectFocused(Dummy: Integer): Boolean;
var
    Prj     : IProject;
    PrjPath : String;
begin
    Result := False;
    if (Client <> nil) and (Client.CurrentView <> nil) and
       (Client.CurrentView.OwnerDocument <> nil) then
        if IsHarnessDocumentKind(Client.CurrentView.OwnerDocument.Kind) then
        begin
            Result := True;
            Exit;
        end;
    Prj := FocusedDesignProject(0);
    if Prj = nil then Exit;
    PrjPath := Prj.DM_ProjectFullPath;
    Result := UpperCase(ExtractFileExt(PrjPath)) = '.PRJHAR';
end;

// Modify the EnsureDocumentFocused function to handle all document types
// and return more detailed information.
// ViewTypeHint is only consulted by commands that can target more than one
// document kind (currently take_view_screenshot); pass '' otherwise.
function EnsureDocumentFocused(CommandName: String; ViewTypeHint: String): Boolean;
var
    I           : Integer;
    P           : Integer;
    Project     : IProject;
    Doc         : IDocument;
    DocFound    : Boolean;
    CurrentDoc  : IServerDocument;
    Module      : IServerModule;
    DocumentKind: String;
    LogMessage  : String;
    OutJobPath  : String;
    J           : Integer;
begin
    Result := False;
    DocFound := False;
    DocumentKind := 'PCB'; // Default

    // Commands that handle their own document management - skip focusing
    if (CommandName = 'search_library_symbol') or
       (CommandName = 'release_outjob') or
       (CommandName = 'reopen_outjob') or
       (CommandName = 'create_output') or
       (CommandName = 'add_to_project') or
       (CommandName = 'new_bom_document') or
       (CommandName = 'build_circuit') or
       (CommandName = 'add_harness_wiring') or
       (CommandName = 'edit_harness_layout') or
       (CommandName = 'get_active_document') or
       (CommandName = 'convert_netlabels_to_text') or
       (CommandName = 'get_sheet_style') or
       (CommandName = 'multiboard_document') or
       (CommandName = 'import_harness_changes') or
       (CommandName = 'layout_bundle_content') or
       (CommandName = 'harness_wire_pins') or
       (CommandName = 'edit_schematic') or
       (CommandName = 'get_schematic_pins') or
       (CommandName = 'get_symbol_primitives') or
       (CommandName = 'create_symbols_batch') or
       (CommandName = 'get_footprint_primitives') or
       (CommandName = 'create_footprints_batch') or
       (CommandName = 'create_pcb_footprint') or
       (CommandName = 'get_project_info') or
       (CommandName = 'get_project_components') or
       (CommandName = 'get_erc_violations') or
       (CommandName = 'edit_project_settings') or
       (CommandName = 'focus_document') or
       (CommandName = 'drawing_edit') or
       (CommandName = 'drawing_items') or
       (CommandName = 'export_drawing_bitmap') or
       (CommandName = 'get_eco_source') or
       (CommandName = 'get_eco_target') or
       (CommandName = 'list_open_documents') or
       (CommandName = 'reload_document') then
    begin
        Result := True;
        Exit;
    end;

    // For PCB-related commands, ensure PCB is available first
    if (CommandName = 'create_net_class')                    or
       (CommandName = 'geometry')                            or
       (CommandName = 'get_all_component_data')              or
       (CommandName = 'get_all_components')                  or
       (CommandName = 'get_all_nets')                        or
       (CommandName = 'get_component_pins')                  or
       (CommandName = 'get_pcb_layers')                      or
       (CommandName = 'get_pcb_rules')                       or
       (CommandName = 'run_drc')                             or
       (CommandName = 'get_selected_components_coordinates') or
       (CommandName = 'layout_duplicator')                   or
       (CommandName = 'layout_duplicator_apply')             or
       (CommandName = 'move_components')                     or
       (CommandName = 'place_components')                    or
       (CommandName = 'check_placement')                     or
       (CommandName = 'get_net_connections')                 or
       (CommandName = 'export_silkscreen_data')              or
       (CommandName = 'place_designators')                   or
       (CommandName = 'edit_silk_graphics')                  or
       (CommandName = 'check_silkscreen')                    or
       (CommandName = 'auto_place_silkscreen')               or
       (CommandName = 'set_component_position')              or
       (CommandName = 'create_vias')                         or
       (CommandName = 'set_pcb_layer_visibility')            or
       (CommandName = 'get_pcb_layer_stackup')               or
       (CommandName = 'create_pcb_rule')                     or
       (CommandName = 'get_board_summary')                   or
       (CommandName = 'create_polygon_pour')                 or
       (CommandName = 'create_cutout')                       or
       (CommandName = 'get_component_primitives')            then
    begin
        DocumentKind := 'PCB';
    end
    // Screenshots can target either domain - follow the caller's view_type
    // instead of always demanding a PCB.
    else if (CommandName = 'take_view_screenshot') then
    begin
        if LowerCase(ViewTypeHint) = 'sch' then
            DocumentKind := 'SCH'
        else
            DocumentKind := 'PCB';
    end
    else if (CommandName = 'create_schematic_symbol')        or
            (CommandName = 'get_library_symbol_reference')   then
    begin
        DocumentKind := 'SCHLIB';
    end
    else if (CommandName = 'create_pcb_footprint') then
    begin
        DocumentKind := 'PCBLIB';
    end
    else if (CommandName = 'get_schematic_data')             then
    begin
        DocumentKind := 'SCH';
    end
    else if (CommandName = 'get_output_job_containers')       or
            (CommandName = 'run_output_jobs')                then
    begin
        DocumentKind := 'OUTJOB';
    end;
    // Default to user argument if command not recognized

    LogMessage := 'Attempting to focus ' + DocumentKind + ' document';
    
    // Log the current focused document first
    if DocumentKind = 'PCB' then
    begin
        if PCBServer <> nil then
            LogMessage := LogMessage + '. Current PCB: ' + BoolToStr(GetBoardSafe(0) <> nil, True);
    end
    else if DocumentKind = 'SCH' then
    begin
        if SchServer <> nil then
            LogMessage := LogMessage + '. Current SCH: ' + BoolToStr(SchServer.GetCurrentSchDocument <> nil, True);
    end
    else if DocumentKind = 'SCHLIB' then
    begin
        if SchServer <> nil then
        begin
            CurrentDoc := SchServer.GetCurrentSchDocument;
            LogMessage := LogMessage + '. Current SCHLIB: ' + BoolToStr((CurrentDoc <> nil) and (CurrentDoc.ObjectID = eSchLib), True);
        end;
    end;
    
    // ShowMessage(LogMessage); // For debugging
    
    FocusFailure := '';

    // Check if the correct document type is already focused first
    if (DocumentKind = 'PCB') and (PCBServer <> Nil) then
    begin
        if FocusedBoard(0) <> Nil then
        begin
            RememberBoard(FocusedBoard(0).FileName);
            Result := True;
        end
        else if HarnessProjectFocused(0) then
        begin
            FocusFailure := 'The focused project is a harness project, which has no PCB; '
                + 'no board of another open project is used.';
            Result := False;
        end
        else
            Result := FocusBoardForCommand(CommandName);
        Exit;
    end
    else if (DocumentKind = 'SCH') then
    begin
        if (Client.CurrentView <> Nil) and (Client.CurrentView.OwnerDocument <> Nil) then
        begin
            if (Client.CurrentView.OwnerDocument.Kind = 'SCH') or 
               IsHarnessDocumentKind(Client.CurrentView.OwnerDocument.Kind) or
               (SchDocumentKind(Client.CurrentView.OwnerDocument.FileName) <> 'SCH') then
            begin
                Result := True;
                Exit;
            end;
        end;
        if (SchServer <> Nil) and (SchServer.GetCurrentSchDocument <> Nil) then
        begin
            Result := True;
            Exit;
        end;
    end
    else if (DocumentKind = 'SCHLIB') and (SchServer <> Nil) then
    begin
        CurrentDoc := SchServer.GetCurrentSchDocument;
        if (CurrentDoc <> Nil) and (CurrentDoc.ObjectId = eSchLib) then
        begin
            Result := True;
            Exit;
        end;
    end
    else if (DocumentKind = 'PCBLIB') and (PCBServer <> Nil) then
    begin
        if GetPcbLibSafe(0) <> Nil then
        begin
            Result := True;
            Exit;
        end;
    end
    else if (DocumentKind = 'OUTJOB') then
    begin
        OutJobPath := GetOpenOutputJob();
        if OutJobPath <> '' then
        begin
            Result := True;
            Exit;
        end;
    end;

    // Retrieve the current project if needed for searching
    EnsureMultiboardSubprojectsOpen;
    Project := FocusedDesignProject(0);

    // Try to find and focus the required document type. The focused project
    // is searched first, then every other open project: after a script run
    // the focused project is often the script project itself, which has no
    // design documents at all.
    For P := -1 to GetWorkspace.DM_ProjectCount - 1 Do
    Begin
      if P < 0 then
        Project := FocusedDesignProject(0)
      else
      begin
        Project := GetWorkspace.DM_Projects(P);
        if (Project = Nil) or (Project = FocusedDesignProject(0)) then Continue;
      end;
      if (Project = Nil) then Continue;
      For I := 0 to Project.DM_LogicalDocumentCount - 1 Do
      Begin
        Doc := Project.DM_LogicalDocuments(I);
        If (Doc.DM_DocumentKind = DocumentKind) or 
           ((DocumentKind = 'SCH') and (IsHarnessDocumentKind(Doc.DM_DocumentKind) or 
                                        (SchDocumentKind(Doc.DM_FullPath) <> 'SCH'))) Then
        Begin
            DocFound := True;
            if SchDocumentKind(Doc.DM_FullPath) <> 'SCH' then
            begin
                // FindOpenDocument first: re-opening reloads it from disk
                CurrentDoc := FindOpenDocument(Doc.DM_FullPath);
                if (CurrentDoc = nil) then
                    CurrentDoc := Client.OpenDocument(SchDocumentKind(Doc.DM_FullPath), Doc.DM_FullPath);
            end
            else
                CurrentDoc := Client.OpenDocument(Doc.DM_DocumentKind, Doc.DM_FullPath);
            if CurrentDoc <> nil then Client.ShowDocument(CurrentDoc)
            else Doc.DM_OpenAndFocusDocument;
            Sleep(500);

            // Verify that the document is now focused
            if DocumentKind = 'PCB' then
            begin
                if GetBoardSafe(0) <> Nil then
                begin
                    Result := True;
                    // ShowMessage('Successfully focused PCB document');
                    Exit;
                end;
            end
            else if DocumentKind = 'SCH' then
            begin
                CurrentDoc := SchServer.GetCurrentSchDocument;
                if (CurrentDoc <> Nil) then
                begin
                    Result := True;
                    // ShowMessage('Successfully focused SCH document');
                    Exit;
                end;
            end
            else if DocumentKind = 'SCHLIB' then
            begin
                CurrentDoc := SchServer.GetCurrentSchDocument;
                if (CurrentDoc <> Nil) and (CurrentDoc.ObjectID = eSchLib) then
                begin
                    Result := True;
                    // ShowMessage('Successfully focused SCHLIB document');
                    Exit;
                end;
            end
            else if DocumentKind = 'PCBLIB' then
            begin
                if GetPcbLibSafe(0) <> Nil then
                begin
                    Result := True;
                    Exit;
                end;
            end
            else if DocumentKind = 'OUTJOB' then
            begin
                CurrentDoc := SchServer.GetCurrentSchDocument;
                if (CurrentDoc <> Nil) then
                begin
                    Result := True;
                    Exit;
                end;
            end;
        End;
      End;
    End;

    if not DocFound then
    begin
        for I := 0 to Client.Count - 1 do
        begin
            Module := Client.ServerModule[I];
            if Module <> nil then
            begin
                for J := 0 to Module.DocumentCount - 1 do
                begin
                    CurrentDoc := Module.Documents[J];
                    if CurrentDoc <> nil then
                    begin
                        // Exact extensions: '.SCH' as a substring also
                        // matched .SchLib, '.PCB' matched .PcbLib.
                        if (DocumentKind = 'SCH') and ((AnsiUpperCase(ExtractFileExt(CurrentDoc.FileName)) = '.SCHDOC') or
                                                       (SchDocumentKind(CurrentDoc.FileName) <> 'SCH')) then
                        begin
                            DocFound := True;
                            Client.ShowDocument(CurrentDoc);
                            Sleep(500);
                            Result := True;
                            Exit;
                        end;
                        if (DocumentKind = 'PCB') and (AnsiUpperCase(ExtractFileExt(CurrentDoc.FileName)) = '.PCBDOC') then
                        begin
                            DocFound := True;
                            Client.ShowDocument(CurrentDoc);
                            Sleep(500);
                            Result := True;
                            Exit;
                        end;
                    end;
                end;
            end;
        end;
    end;

    // No matching document found or couldn't be focused
    if not DocFound then
        FocusFailure := 'No ' + DocumentKind + ' document found in any open project'
    else
        FocusFailure := 'Found a ' + DocumentKind + ' document but could not focus it';
    LogScriptError('EnsureDocumentFocused(' + CommandName + '): ' + FocusFailure);
    
    Result := False;
end;

// Zoom the current PCB view to the union bounding box of the given
// components (plus a margin) so a following screenshot shows them clearly.
// Returns the number of components found.
function ZoomToComponents(DesignatorsList: TStringList): Integer;
var
    Board      : IPCB_Board;
    Component  : IPCB_Component;
    Rect       : TCoordRect;
    i          : Integer;
    HaveBounds : Boolean;
    MinX, MinY, MaxX, MaxY : TCoord;
    Margin     : TCoord;
begin
    Result := 0;
    HaveBounds := False;

    Board := GetBoardSafe(0);
    if (Board = nil) then Exit;

    for i := 0 to DesignatorsList.Count - 1 do
    begin
        Component := Board.GetPcbComponentByRefDes(Trim(DesignatorsList[i]));
        if (Component <> nil) then
        begin
            Rect := Component.BoundingRectangleNoNameComment;
            if not HaveBounds then
            begin
                MinX := Rect.Left;
                MaxX := Rect.Right;
                MinY := Rect.Bottom;
                MaxY := Rect.Top;
                HaveBounds := True;
            end
            else
            begin
                if Rect.Left < MinX then MinX := Rect.Left;
                if Rect.Right > MaxX then MaxX := Rect.Right;
                if Rect.Bottom < MinY then MinY := Rect.Bottom;
                if Rect.Top > MaxY then MaxY := Rect.Top;
            end;
            Result := Result + 1;
        end;
    end;

    if HaveBounds then
    begin
        // 10% margin on the larger span, at least 100 mils
        Margin := (MaxX - MinX);
        if (MaxY - MinY) > Margin then Margin := (MaxY - MinY);
        Margin := Margin div 10;
        if Margin < MilsToCoord(100) then Margin := MilsToCoord(100);

        Board.GraphicalView_ZoomOnRect(MinX - Margin, MinY - Margin, MaxX + Margin, MaxY + Margin);
        Board.GraphicalView_ZoomRedraw;
    end;
end;

// Fit the focused board's outline in the view, with a 2% margin
function ZoomToBoard(Dummy: Integer): Boolean;
var
    Board  : IPCB_Board;
    Rect   : TCoordRect;
    Margin : TCoord;
begin
    Result := False;
    Board := GetBoardSafe(0);
    if Board = nil then Exit;
    if Board.BoardOutline = nil then Exit;
    Rect := Board.BoardOutline.BoundingRectangle;
    Margin := Rect.Right - Rect.Left;
    if (Rect.Top - Rect.Bottom) > Margin then Margin := Rect.Top - Rect.Bottom;
    Margin := Margin div 50;
    Board.GraphicalView_ZoomOnRect(Rect.Left - Margin, Rect.Bottom - Margin, Rect.Right + Margin, Rect.Top + Margin);
    Board.GraphicalView_ZoomRedraw;
    Result := True;
end;

// Add a screenshot function that supports both PCB and SCH views.
// Zoom the shown schematic or harness sheet onto the objects the sheet owns
// that lie inside X1..X2 x Y1..Y2 (mils): they are selected, Altium zooms to
// the selection (Sch:Zoom has no area action a script can drive), and the
// selection is put back as it was. Returns how many objects it zoomed to (0:
// nothing inside, view unchanged). Selection is read through BoolToStr: a
// Boolean property read directly in a condition has read False in scripts.
function ZoomSchToArea(Doc: ISch_Document; X1, Y1, X2, Y2: Integer): Integer;
var
    Iter    : ISch_Iterator;
    Obj     : ISch_GraphicalObject;
    Owner   : ISch_BasicContainer;
    OwnerId : Integer;
    R       : TCoordRect;
    Picked  : TList;
    Before  : TList;
    k       : Integer;
    Sel     : IDispatch;
begin
    Result := 0;
    Picked := TList.Create;
    Before := TList.Create;
    try
        Iter := Doc.SchIterator_Create;
        Obj := Iter.FirstSchObject;
        while (Obj <> nil) do
        begin
            Owner := Obj.Container;
            OwnerId := -1;
            if (Owner <> nil) then OwnerId := Owner.ObjectId;
            // Only objects the sheet owns: the iterator also reaches internal
            // objects that have no Selection (a late-bound read then stops the
            // script). BoundingRectangle is read typed (late-bound it has
            // crashed Altium). A layout drawing's sheet also owns harness data
            // records (ObjectId 90 wire data, 91, 95, 97, ...) that have neither
            // Selection nor BoundingRectangle: reading either stops the script.
            // On a layout drawing (ObjectId 80) only the graphics verified to
            // have both are read: 2, 11, 18, 81, 85, 86, 104 (covering).
            if (OwnerId = Doc.ObjectId) and (Obj.ObjectId <> 42) and (Obj.ObjectId <> 27) and
               (Obj.ObjectId <> 90) and (Obj.ObjectId <> 91) and (Obj.ObjectId <> 95) and
               (Obj.ObjectId <> 97) and
               ((Doc.ObjectId <> 80) or (Obj.ObjectId = 2) or (Obj.ObjectId = 11) or
                (Obj.ObjectId = 18) or (Obj.ObjectId = 81) or (Obj.ObjectId = 85) or
                (Obj.ObjectId = 86) or (Obj.ObjectId = 104)) then
            begin
                Sel := Obj;
                if (BoolToStr(Sel.Selection, True) = 'True') then
                    Before.Add(Obj);
                R := Obj.BoundingRectangle;
                if (R.Left >= MilsToCoord(X1)) and (R.Bottom >= MilsToCoord(Y1)) and
                   (R.Right <= MilsToCoord(X2)) and (R.Top <= MilsToCoord(Y2)) then
                    Picked.Add(Obj);
            end;
            Obj := Iter.NextSchObject;
        end;
        Doc.SchIterator_Destroy(Iter);
        Result := Picked.Count;
        if (Result = 0) then Exit;
        for k := 0 to Before.Count - 1 do
        begin
            Sel := Before[k];
            Sel.Selection := False;
        end;
        for k := 0 to Picked.Count - 1 do
        begin
            Sel := Picked[k];
            Sel.Selection := True;
        end;
        // Zoom to selection is Object=Selected (advsch.rcs PLSch:ZoomSelected);
        // Action=Selected does nothing
        ResetParameters;
        AddStringParameter('Object', 'Selected');
        RunProcess('Sch:Zoom');
        for k := 0 to Picked.Count - 1 do
        begin
            Sel := Picked[k];
            Sel.Selection := False;
        end;
        for k := 0 to Before.Count - 1 do
        begin
            Sel := Before[k];
            Sel.Selection := True;
        end;
        Doc.GraphicallyInvalidate;
    finally
        Picked.Free;
        Before.Free;
    end;
end;

// Screen rectangle 'left,top,right,bottom' (physical pixels) of the area
// X1..X2 x Y1..Y2 (mm from the page's bottom-left corner, y up) of a page of
// the Draftsman view. Pages are stacked top to bottom in the view; a page
// scrolled out of sight still reports where it would be.
function DwfScreenRect(View: IDraftsman_DocumentView; PageIdx: Integer; X1, Y1, X2, Y2: Double): String;
var
    AX, AY, BX, BY, T: Double;
begin
    AX := X1; AY := Y1;
    View.PointToScreen(PageIdx, AX, AY);
    BX := X2; BY := Y2;
    View.PointToScreen(PageIdx, BX, BY);
    if (BX < AX) then begin T := AX; AX := BX; BX := T; end;
    if (BY < AY) then begin T := AY; AY := BY; BY := T; end;
    Result := IntToStr(Round(AX)) + ',' + IntToStr(Round(AY)) + ',' + IntToStr(Round(BX)) + ',' + IntToStr(Round(BY));
end;

// Draftsman view step for get_screenshot (Draftsman has no zoom-to-area or
// page command a script can drive; the server scrolls the view between
// steps). Action: 'locate' (no change), 'fit' (PcbDrawing:FitSheet: fits the
// page that holds the view centre), 'zoom' (Zoom In Steps times, x2 around
// the view centre each), 'document' (ViewFit, every page). Rect: page
// rectangle and optional area, in thousandths of mm, comma separated (4 or 8
// numbers). Returns 'pages=<n>;page=<l,t,r,b>;area=<l,t,r,b>' (screen pixels).
function DraftsmanViewStep(Action: String; PageIdx, Steps: Integer; RectSpec: String): String;
var
    Srv    : IDraftsman_ServerInterface;
    Data   : IDraftsman_DocumentData;
    View   : IDraftsman_DocumentView;
    Fn     : String;
    Parts  : TStringList;
    k, N   : Integer;
begin
    Result := 'error=no Draftsman view';
    if (Client.CurrentView = nil) then Exit;
    if (Client.CurrentView.OwnerDocument = nil) then Exit;
    Fn := Client.CurrentView.OwnerDocument.FileName;
    Srv := DraftsmanServer;
    if (Srv = nil) then Exit;
    Data := Srv.GetState_DocumentData(Fn);
    View := Srv.GetState_DocumentView(Fn);
    if (Data = nil) or (View = nil) then Exit;
    N := Data.GetState_PageCount;
    if (PageIdx < 0) or (PageIdx >= N) then
    begin
        Result := 'error=page out of range;pages=' + IntToStr(N);
        Exit;
    end;
    if (Action = 'fit') then
    begin
        ResetParameters;
        RunProcess('PcbDrawing:FitSheet');
    end
    else if (Action = 'document') then
    begin
        ResetParameters;
        RunProcess('PcbDrawing:ViewFit');
    end
    else if (Action = 'zoom') then
    begin
        for k := 1 to Steps do
        begin
            ResetParameters;
            AddStringParameter('Action', 'In');
            RunProcess('PcbDrawing:Zoom');
        end;
    end;
    Result := 'pages=' + IntToStr(N);
    Parts := TStringList.Create;
    try
        Parts.CommaText := RectSpec;
        if (Parts.Count >= 4) then
        begin
            Result := Result + ';page=' + DwfScreenRect(View, PageIdx,
                StrToInt(Parts[0]) / 1000.0, StrToInt(Parts[1]) / 1000.0,
                StrToInt(Parts[2]) / 1000.0, StrToInt(Parts[3]) / 1000.0);
            if (Parts.Count >= 8) then
                Result := Result + ';area=' + DwfScreenRect(View, PageIdx,
                    StrToInt(Parts[4]) / 1000.0, StrToInt(Parts[5]) / 1000.0,
                    StrToInt(Parts[6]) / 1000.0, StrToInt(Parts[7]) / 1000.0);
        end;
    finally
        Parts.Free;
    end;
end;

// If DesignatorsList is non-empty (PCB view only), the view is zoomed to
// those components before the server captures the window. SchZoom (sch view):
// 'document' fits the whole sheet, 'x1,y1,x2,y2' (mils) the objects inside
// that area; '' keeps the zoom. DwfView (dwf view): 'action;page index;
// steps;rect' for DraftsmanViewStep, reported as 'dwf_view'.
function TakeViewScreenshot(ViewType: String; DesignatorsList: TStringList; SchZoom: String; DwfView: String): String;
var
    Board          : IPCB_Board;
    SchDoc         : ISch_Document;
    ResultProps    : TStringList;
    OutputLines    : TStringList;
    ClassName      : String;
    DocType        : String;
    WindowFound    : Boolean;
    ZoomedCount    : Integer;
    FocusedKind    : String;
    FocusedName    : String;
    i, j           : Integer;
    Module         : IServerModule;
    AllDocs        : String;

    // For screenshot thread
    ThreadStarted  : Boolean;
    ScreenshotResult : String;
    ZoomParts      : TStringList;
    SchZoomed      : Integer;
    DwfState       : String;
    DwfRest        : String;
    DwfAction      : String;
    DwfPage        : String;
    DwfSteps       : String;
begin
    SchZoomed := -1;
    DwfState := '';
    // Default result
    Result := '{"success": false, "error": "Failed to initialize screenshot capture"}';

    // Determine what type of document we need to focus
    if LowerCase(ViewType) = 'pcb' then
    begin
        DocType := 'PCB';
        ClassName := 'View_Graphical';
    end
    else if LowerCase(ViewType) = 'sch' then
    begin
        DocType := 'SCH';
        ClassName := 'SchView';
    end
    else if LowerCase(ViewType) = 'mbs' then
    begin
        DocType := 'MBS';
        ClassName := '';
    end
    else if LowerCase(ViewType) = 'dwf' then
    begin
        DocType := 'DWF';
        ClassName := '';
    end
    else
    begin
        Result := '{"success": false, "error": "Invalid view type: ' + ViewType + '. Must be ''pcb'', ''sch'', ''mbs'' or ''dwf''"}';
        Exit;
    end;

    // Optionally zoom to the requested components before capture
    ZoomedCount := 0;
    if (DocType = 'PCB') and (DesignatorsList <> nil) and (DesignatorsList.Count > 0) then
        ZoomedCount := ZoomToComponents(DesignatorsList);

    if (DocType = 'SCH') and (Client <> nil) and (Client.CurrentView <> nil) and (Client.CurrentView.OwnerDocument <> nil) then
    begin
        if (SchDocumentKind(Client.CurrentView.OwnerDocument.FileName) = 'SCH') and
           not IsHarnessDocumentKind(Client.CurrentView.OwnerDocument.Kind) then
        begin
            try
                ResetParameters;
                AddStringParameter('Action', 'Document');
                RunProcess('Sch:Zoom');
            except
            end;
        end;
    end;

    // Requested zoom on a schematic, wiring diagram or layout drawing
    if (DocType = 'SCH') and (SchZoom <> '') and (Client.CurrentView <> nil) then
        if (Client.CurrentView.OwnerDocument <> nil) then
        begin
            SchDoc := SchServer.GetSchDocumentByPath(Client.CurrentView.OwnerDocument.FileName);
            if (SchDoc <> nil) then
            begin
                if (LowerCase(SchZoom) = 'document') then
                begin
                    ResetParameters;
                    AddStringParameter('Action', 'Document');
                    RunProcess('Sch:Zoom');
                    SchZoomed := 0;
                end
                else
                begin
                    ZoomParts := TStringList.Create;
                    try
                        ZoomParts.CommaText := SchZoom;
                        if (ZoomParts.Count = 4) then
                            SchZoomed := ZoomSchToArea(SchDoc, StrToInt(ZoomParts[0]), StrToInt(ZoomParts[1]),
                                                       StrToInt(ZoomParts[2]), StrToInt(ZoomParts[3]));
                    finally
                        ZoomParts.Free;
                    end;
                end;
            end;
        end;

    // Draftsman view step (page / area navigation, driven by the server)
    if (DocType = 'DWF') and (DwfView <> '') then
    begin
        DwfRest := DwfView + ';;;';
        DwfAction := Copy(DwfRest, 1, Pos(';', DwfRest) - 1);
        DwfRest := Copy(DwfRest, Pos(';', DwfRest) + 1, Length(DwfRest));
        DwfPage := Copy(DwfRest, 1, Pos(';', DwfRest) - 1);
        DwfRest := Copy(DwfRest, Pos(';', DwfRest) + 1, Length(DwfRest));
        DwfSteps := Copy(DwfRest, 1, Pos(';', DwfRest) - 1);
        DwfRest := Copy(DwfRest, Pos(';', DwfRest) + 1, Length(DwfRest));
        DwfRest := Copy(DwfRest, 1, Pos(';', DwfRest) - 1);
        if (DwfPage = '') then DwfPage := '0';
        if (DwfSteps = '') then DwfSteps := '0';
        DwfState := DraftsmanViewStep(DwfAction, StrToInt(DwfPage), StrToInt(DwfSteps), DwfRest);
    end;

    // Report what is ACTUALLY focused now that EnsureDocumentFocused has run.
    // The server compares this against the requested view: if no document of
    // the requested kind is open, the focus stays where it was and the
    // capture would otherwise silently show the wrong editor.
    FocusedKind := '';
    FocusedName := '';
    try
        if (Client <> nil) and (Client.CurrentView <> nil) and (Client.CurrentView.OwnerDocument <> nil) then
        begin
            FocusedKind := Client.CurrentView.OwnerDocument.Kind;
            FocusedName := ExtractFileName(Client.CurrentView.OwnerDocument.FileName);
        end;
    except
    end;

    AllDocs := '';
    for i := 0 to Client.Count - 1 do
    begin
        Module := Client.ServerModule[i];
        if (Module <> nil) then
            for j := 0 to Module.DocumentCount - 1 do
                AllDocs := AllDocs + ExtractFileName(Module.Documents[j].FileName) + '; ';
    end;

    // Create result JSON
    ResultProps := TStringList.Create;
    try
        // Add successful result properties
        AddJSONBoolean(ResultProps, 'success', True);
        AddJSONProperty(ResultProps, 'view_type', ViewType);
        AddJSONProperty(ResultProps, 'focused_kind', FocusedKind);
        AddJSONProperty(ResultProps, 'focused_document', FocusedName);
        AddJSONProperty(ResultProps, 'open_client_docs', AllDocs);
        AddJSONProperty(ResultProps, 'class_filter', ClassName);
        AddJSONBoolean(ResultProps, 'window_found', WindowFound);
        AddJSONInteger(ResultProps, 'zoomed_component_count', ZoomedCount);
        // -1: no sch zoom asked; 0 after 'document'; else objects zoomed to
        AddJSONInteger(ResultProps, 'sch_zoomed_objects', SchZoomed);
        AddJSONProperty(ResultProps, 'dwf_view', DwfState);

        // Add signal to the server that it can now capture the screenshot
        AddJSONBoolean(ResultProps, 'ready_for_capture', True);

        // Build final JSON
        OutputLines := TStringList.Create;
        try
            OutputLines.Text := BuildJSONObject(ResultProps);
            Result := OutputLines.Text;
        finally
            OutputLines.Free;
        end;
    finally
        ResultProps.Free;
    end;
end;

// Get all available output job containers from RequestedPath, or from the
// first open OutJob when RequestedPath is empty
function GetOutputJobContainers(RequestedPath: String, ROOT_DIR: String): String;
var
    OutJobPath: String;
    IniFile: TIniFile;
    ContainerName, ContainerAction: String;
    G, J: Integer;
    S: String;
    ResultProps: TStringList;
    ContainersArray: TStringList;
    ContainerProps: TStringList;
    OutputLines: TStringList;
begin
    OutJobPath := ResolveOutJobPath(RequestedPath);

    // Exit if no OutJob was found
    if OutJobPath = '' then
    begin
        ResultProps := TStringList.Create;
        try
            AddJSONBoolean(ResultProps, 'success', False);
            AddJSONProperty(ResultProps, 'error', OutJobNotFoundError(RequestedPath));
            Result := BuildJSONObject(ResultProps);
        finally
            ResultProps.Free;
        end;
        Exit;
    end;

    // Create output containers array
    ResultProps := TStringList.Create;
    ContainersArray := TStringList.Create;

    try
        // Add the OutJob path to the result
        AddJSONProperty(ResultProps, 'outjob_path', OutJobPath);

        // Open the OutJob file (it's just an INI file)
        IniFile := TIniFile.Create(OutJobPath);
        try
            G := 1; // Group Number
            J := 1; // Job/Container Number
            ContainerName := '';

            // Iterate each Output Group
            While (G = 1) Or (ContainerName <> DEFAULT) Do
            Begin
                S := 'OutputGroup'+IntToStr(G); // Section (aka OutputGroup)

                // Reset J for each group
                J := 1;
                ContainerName := '';
                ContainerAction := '';

                // Iterate each Output Container
                While (J = 1) Or (ContainerName <> DEFAULT) Do
                Begin
                    ContainerName := IniFile.ReadString(S, 'OutputMedium' + IntToStr(J), DEFAULT);
                    ContainerAction := IniFile.ReadString(S, 'OutputMedium' + IntToStr(J) + '_Type', DEFAULT);

                    // Add valid containers to the list
                    if (ContainerName <> DEFAULT) then
                    begin
                        ContainerProps := TStringList.Create;
                        try
                            // Add container properties
                            AddJSONProperty(ContainerProps, 'container_name', ContainerName);
                            AddJSONProperty(ContainerProps, 'container_type', ContainerAction);
                            //AddJSONProperty(ContainerProps, 'group', IntToStr(G));
                            //AddJSONProperty(ContainerProps, 'container_id', IntToStr(J));

                            // Add to containers array
                            ContainersArray.Add(BuildJSONObject(ContainerProps, 1));
                        finally
                            ContainerProps.Free;
                        end;
                    end;

                    Inc(J);
                    // Exit if we've reached the default value
                    if ContainerName = DEFAULT then
                        break;
                End;

                Inc(G);
                // Exit if we've reached the default value after first group
                if (G > 1) and (ContainerName = DEFAULT) then
                    break;
            End;
        finally
            IniFile.Free;
        end;

        // Add success status and containers array to result
        AddJSONBoolean(ResultProps, 'success', True);
        ResultProps.Add(BuildJSONArray(ContainersArray, 'containers'));

        // Build final JSON
        OutputLines := TStringList.Create;
        try
            OutputLines.Text := BuildJSONObject(ResultProps);
            Result := WriteJSONToFile(OutputLines, ROOT_DIR);
        finally
            OutputLines.Free;
        end;
    finally
        ResultProps.Free;
        ContainersArray.Free;
    end;
end;

// The open project that holds OutJobPath, or Nil when none does. A Publish
// container prints [Project Physical Documents], so it needs this project.
function OutJobProject(OutJobPath: String): IProject;
var
    P, I: Integer;
    Project: IProject;
begin
    Result := Nil;
    for P := 0 to GetWorkspace.DM_ProjectCount - 1 do
    begin
        Project := GetWorkspace.DM_Projects(P);
        if Project = Nil then Continue;
        for I := 0 to Project.DM_LogicalDocumentCount - 1 do
        begin
            if SameText(NormalizePath(Project.DM_LogicalDocuments(I).DM_FullPath),
                        NormalizePath(OutJobPath)) then
            begin
                Result := Project;
                Exit;
            end;
        end;
    end;
end;

// Full path of the PDF that Publish container J writes, from its keys in
// [PublishSettings], or '' when that is not known in advance. As Altium
// 26.10 publishes from a script:
// - Folder: a release-managed container (ReleaseManagedJ other than 0)
//   writes to the project's output folder and ignores OutputBasePathJ.
//   Otherwise OutputBasePathJ is the folder, relative to the project folder.
// - Name: PublishMethodJ 0 writes one file, OutputFileNameJ. PublishMethodJ
//   1 writes every output to OutputFileNameMultiJ, unless
//   UseOutputNameForMultiJ names each file after its output. A name that
//   starts with '=' is an expression Altium evaluates.
// OutputFilePathJ is only a cached full path from the last publish. It goes
// stale when the project is copied or the name is changed, so only its file
// name is used, and only when OutputFileNameJ is empty.
// Without the project the OutJob's folder stands in for the project folder;
// the file is then never written and the caller reports why.
function PublishTargetFile(IniFile: TIniFile; J: Integer; Project: IProject;
                           OutJobPath: String; RelativePath: String): String;
var
    FileName, BaseDir, ProjectDir, Method: String;
begin
    Result := '';
    // A media folder ([Media Name], ...) adds a subfolder: not known here
    if IniFile.ReadString('PublishSettings', 'OutputPathMedia' + IntToStr(J), '') <> '' then Exit;
    Method := IniFile.ReadString('PublishSettings', 'PublishMethod' + IntToStr(J), '0');
    if Method = '0' then
    begin
        FileName := IniFile.ReadString('PublishSettings', 'OutputFileNameSpecial' + IntToStr(J), '');
        if FileName = '' then
            FileName := IniFile.ReadString('PublishSettings', 'OutputFileName' + IntToStr(J), '');
        if FileName = '' then
            FileName := ExtractFileName(StringReplace(
                IniFile.ReadString('PublishSettings', 'OutputFilePath' + IntToStr(J), ''),
                '/', '\', REPLACEALL));
    end
    else if (Method = '1') and
            (IniFile.ReadString('PublishSettings', 'UseOutputNameForMulti' + IntToStr(J), '0') = '0') then
        FileName := IniFile.ReadString('PublishSettings', 'OutputFileNameMulti' + IntToStr(J), '')
    else
        Exit;
    if (FileName = '') or (Copy(FileName, 1, 1) = '=') then Exit;
    if ExtractFileExt(FileName) = '' then
        FileName := FileName + '.PDF';

    if Project <> Nil then
        ProjectDir := ExtractFilePath(Project.DM_ProjectFullPath)
    else
        ProjectDir := ExtractFilePath(OutJobPath);

    if IniFile.ReadString('PublishSettings', 'ReleaseManaged' + IntToStr(J), '1') <> '0' then
    begin
        BaseDir := '';
        if Project <> Nil then
            BaseDir := Project.DM_GetOutputPath;
        if not IsAbsolutePath(BaseDir) then
            BaseDir := ProjectDir + BaseDir;
    end
    else if RelativePath = '' then
        Exit
    else if IsAbsolutePath(RelativePath) then
        BaseDir := RelativePath
    else
        BaseDir := ProjectDir + RelativePath;
    if Copy(BaseDir, Length(BaseDir), 1) <> '\' then
        BaseDir := BaseDir + '\';
    Result := BaseDir + FileName;
end;

// True once TargetFile exists with a time stamp at or after StartTime,
// polling for up to TimeoutSec. FileAge has 2 s resolution, hence the margin.
// FileAge is -1 while the file is missing (e.g. mid-replace); that is not a
// valid file date, so it is checked before conversion.
function WaitForFileWritten(TargetFile: String; StartTime: TDateTime; TimeoutSec: Integer): Boolean;
var
    Deadline: TDateTime;
    Age, Polls: Integer;
begin
    Result := False;
    Deadline := Now + TimeoutSec / 86400;
    Polls := 0;
    repeat
        Age := FileAge(TargetFile);
        if Age <> -1 then
            if FileDateToDateTime(Age) >= StartTime - 2 / 86400 then
            begin
                Result := True;
                Exit;
            end;
        Sleep(250);
        // A long wait is progress, not a hang: keeps the server's
        // no-progress timeout from stopping the command
        Polls := Polls + 1;
        if Polls mod 20 = 0 then
            ReportProgress;
    until Now > Deadline;
end;

// Whether any output of the OutJob is enabled for container number Medium
// of the output group in Section
function ContainerHasOutputs(IniFile: TIniFile; Section: String; Medium: Integer): Boolean;
var
    N : Integer;
begin
    Result := False;
    N := 1;
    while IniFile.ReadString(Section, 'OutputType' + IntToStr(N), DEFAULT) <> DEFAULT do
    begin
        if IniFile.ReadString(Section, 'OutputEnabled' + IntToStr(N) + '_OutputMedium' + IntToStr(Medium), '0') <> '0' then
        begin
            Result := True;
            Exit;
        end;
        N := N + 1;
    end;
end;

// Run selected output job containers with simplified logic, from
// RequestedPath or, when that is empty, the first open OutJob
function RunOutputJobs(ContainerNames: TStringList, RequestedPath: String, ROOT_DIR: String): String;
var
    OutJobPath: String;
    IniFile: TIniFile;
    ContainerName, ContainerAction, RelativePath: String;
    G, J: Integer;
    S: String;
    ResultProps: TStringList;
    ContainerResults: TStringList;
    ContainerResultProps: TStringList;
    I: Integer;
    ContainerFound: Boolean;
    SuccessCount: Integer;
    OutJobDoc: IServerDocument;
    OutputLines: TStringList;
    Project: IProject;
    TargetFile: String;
    StartTime: TDateTime;
begin
    OutJobPath := ResolveOutJobPath(RequestedPath);

    // Exit if no OutJob was found
    if OutJobPath = '' then
    begin
        ResultProps := TStringList.Create;
        try
            AddJSONBoolean(ResultProps, 'success', False);
            AddJSONProperty(ResultProps, 'error', OutJobNotFoundError(RequestedPath));
            Result := BuildJSONObject(ResultProps);
        finally
            ResultProps.Free;
        end;
        Exit;
    end;

    // Create results
    ResultProps := TStringList.Create;
    ContainerResults := TStringList.Create;
    SuccessCount := 0;

    try
        // Add the OutJob path to the result
        AddJSONProperty(ResultProps, 'outjob_path', OutJobPath);

        // Open the OutJob document through its project when an open project
        // holds it (Client.OpenDocument opens an OutJob under Free Documents,
        // where [Project Physical Documents] finds no project files to print).
        Project := OutJobProject(OutJobPath);
        OutJobDoc := FindOpenDocument(OutJobPath);
        if (OutJobDoc <> Nil) and (Project <> Nil) then
        begin
            // If the OutJob was previously opened under Free Documents before
            // its project was opened, close and re-open it through the project.
            if (FindProjectOfDocument(OutJobPath) = Nil) then
            begin
                Client.CloseDocument(OutJobDoc);
                OutJobDoc := Nil;
            end;
        end;
        if (OutJobDoc = Nil) then
        begin
            if (Project <> Nil) then
                for I := 0 to Project.DM_LogicalDocumentCount - 1 do
                    if SameText(NormalizePath(Project.DM_LogicalDocuments(I).DM_FullPath),
                                NormalizePath(OutJobPath)) then
                    begin
                        Project.DM_LogicalDocuments(I).DM_OpenAndFocusDocument;
                        Break;
                    end;
            OutJobDoc := FindOpenDocument(OutJobPath);
            if (OutJobDoc = Nil) then
                OutJobDoc := Client.OpenDocument('OUTPUTJOB', OutJobPath);
        end;

        // Exit if we can't open the OutJob document
        if OutJobDoc = Nil then
        begin
            AddJSONBoolean(ResultProps, 'success', False);
            AddJSONProperty(ResultProps, 'error', 'Could not open OutJob document: ' + OutJobPath);
            Result := BuildJSONObject(ResultProps);
            Exit;
        end;

        // Open the OutJob file (it's just an INI file)
        IniFile := TIniFile.Create(OutJobPath);
        try
            // Process each requested container
            for I := 0 to ContainerNames.Count - 1 do
            begin
                ContainerFound := False;
                ContainerResultProps := TStringList.Create;

                try
                    // Add container name to results
                    AddJSONProperty(ContainerResultProps, 'container_name', ContainerNames[I]);

                    // Iterate through groups and containers to find the matching one
                    G := 1;
                    while True do
                    begin
                        S := 'OutputGroup'+IntToStr(G);

                        J := 1;
                        while True do
                        begin
                            ContainerName := IniFile.ReadString(S, 'OutputMedium' + IntToStr(J), DEFAULT);

                            // Exit inner loop if we've reached the default value
                            if ContainerName = DEFAULT then
                                break;

                            // Check if this is one of the containers we want to run
                            if ContainerName = ContainerNames[I] then
                            begin
                                ContainerFound := True;
                                ContainerAction := IniFile.ReadString(S, 'OutputMedium' + IntToStr(J) + '_Type', DEFAULT);
                                RelativePath := IniFile.ReadString('PublishSettings', 'OutputBasePath' + IntToStr(J), '');

                                // Show the OutJob, not just focus it: with
                                // only Focus() the Print process wrote no
                                // file. Done for every container, since a
                                // previous one may have changed the view.
                                // Before ResetParameters, so showing the
                                // document cannot touch the parameters.
                                Client.ShowDocument(OutJobDoc);

                                // Run the container based on its type
                                if ContainerAction = 'GeneratedFiles' then
                                begin
                                    // Run GenerateFiles
                                    ResetParameters;
                                    AddStringParameter('Action', 'Run');
                                    AddStringParameter('OutputMedium', ContainerName);
                                    AddStringParameter('ObjectKind', 'OutputBatch');
                                    AddStringParameter('OutputBasePath', RelativePath);
                                    RunProcess('WorkspaceManager:GenerateReport');

                                    // The generated file names are not known
                                    // here, so the output is not checked.
                                    // output_verified tells the caller.
                                    AddJSONBoolean(ContainerResultProps, 'success', True);
                                    AddJSONBoolean(ContainerResultProps, 'output_verified', False);
                                    SuccessCount := SuccessCount + 1;
                                end
                                else if ContainerAction = 'Publish' then
                                begin
                                    // Only report success once the file the
                                    // OutJob names has been written.
                                    // An empty OutputBasePath is not passed.
                                    Project := OutJobProject(OutJobPath);
                                    TargetFile := PublishTargetFile(IniFile, J, Project, OutJobPath, RelativePath);

                                    ResetParameters;
                                    AddStringParameter('Action', 'PublishToPDF');
                                    AddStringParameter('OutputMedium', ContainerName);
                                    AddStringParameter('ObjectKind', 'OutputBatch');
                                    // No OutputFilePath: with OutputBatch Altium
                                    // treats it as a folder and appends the
                                    // OutJob's file name. The OutJob names the file.
                                    if RelativePath <> '' then
                                        AddStringParameter('OutputBasePath', RelativePath);
                                    AddStringParameter('DisableDialog', 'True');
                                    StartTime := Now;
                                    RunProcess('WorkspaceManager:Print');

                                    AddJSONProperty(ContainerResultProps, 'output_file', TargetFile);
                                    if TargetFile = '' then
                                    begin
                                        // Altium decides the name (a default,
                                        // an expression or the output names)
                                        // or the folder, so it cannot be checked.
                                        AddJSONBoolean(ContainerResultProps, 'success', True);
                                        AddJSONBoolean(ContainerResultProps, 'output_verified', False);
                                        AddJSONProperty(ContainerResultProps, 'note',
                                            'Altium decides the PDF name or folder for this container, so the PDF was not checked');
                                        SuccessCount := SuccessCount + 1;
                                    end
                                    // A large schematic PDF can take well over
                                    // 15 s after the Print process returns. The
                                    // long wait is only for a run that can write
                                    // a file: with no output in the container, or
                                    // without the project, the answer is known.
                                    else if not ContainerHasOutputs(IniFile, S, J) then
                                    begin
                                        AddJSONBoolean(ContainerResultProps, 'success', False);
                                        AddJSONProperty(ContainerResultProps, 'error',
                                            'No PDF written: no output of the OutJob is enabled for this container');
                                    end
                                    else if ((Project <> Nil) and WaitForFileWritten(TargetFile, StartTime, 300)) or
                                            ((Project = Nil) and WaitForFileWritten(TargetFile, StartTime, 15)) then
                                    begin
                                        AddJSONBoolean(ContainerResultProps, 'success', True);
                                        AddJSONBoolean(ContainerResultProps, 'output_verified', True);
                                        SuccessCount := SuccessCount + 1;
                                    end
                                    else
                                    begin
                                        AddJSONBoolean(ContainerResultProps, 'success', False);
                                        if Project = Nil then
                                            AddJSONProperty(ContainerResultProps, 'error',
                                                'No PDF written. The OutJob''s project is not open in Altium, so there are no project documents to print.')
                                        else
                                            AddJSONProperty(ContainerResultProps, 'error',
                                                'No PDF written to the output file within 300 s');
                                    end;
                                end
                                else
                                begin
                                    // Unknown action type
                                    AddJSONBoolean(ContainerResultProps, 'success', False);
                                    AddJSONProperty(ContainerResultProps, 'error', 'Unknown container action type: ' + ContainerAction);
                                end;

                                // Add output path info
                                AddJSONProperty(ContainerResultProps, 'relative_path', RelativePath);

                                // Break out after processing the container
                                break;
                            end;

                            Inc(J);
                        end;

                        // If we already found and processed the container, break out
                        if ContainerFound then
                            break;

                        // Exit outer loop if we've processed all groups
                        if ContainerName = DEFAULT then
                            break;

                        Inc(G);
                    end;

                    // Handle container not found
                    if not ContainerFound then
                    begin
                        AddJSONBoolean(ContainerResultProps, 'success', False);
                        AddJSONProperty(ContainerResultProps, 'error', 'Container not found: ' + ContainerNames[I]);
                    end;

                    // Add this container result to the results array
                    ContainerResults.Add(BuildJSONObject(ContainerResultProps, 1));
                finally
                    ContainerResultProps.Free;
                end;
            end;
        finally
            IniFile.Free;
        end;

        // Add summary results
        AddJSONBoolean(ResultProps, 'success', SuccessCount > 0);
        AddJSONInteger(ResultProps, 'total_containers', ContainerNames.Count);
        AddJSONInteger(ResultProps, 'successful_containers', SuccessCount);
        ResultProps.Add(BuildJSONArray(ContainerResults, 'container_results'));

        // Build and return the final JSON result
        OutputLines := TStringList.Create;
        try
            OutputLines.Text := BuildJSONObject(ResultProps);
            Result := WriteJSONToFile(OutputLines, ROOT_DIR);
        finally
            OutputLines.Free;
        end;
    finally
        ResultProps.Free;
        ContainerResults.Free;
    end;
end;

// Helper function to check if a document is open
function IsOpenDoc(Path: String): Boolean;
var
    Project     : IProject;
    ProjectIdx, I  : Integer;
    Doc: IDocument;
begin
    result := False;

    for ProjectIdx := 0 to GetWorkspace.DM_ProjectCount - 1 do
    begin
        Project := GetWorkspace.DM_Projects(ProjectIdx);
        if Project = Nil then Exit;

        if Path = Project.DM_ProjectFullPath then
        begin
            result := True;
            Exit;
        end;

        // Iterate documents
        for I := 0 to Project.DM_LogicalDocumentCount - 1 do
        begin
            Doc := Project.DM_LogicalDocuments(I);
            if Path = Doc.DM_FullPath then
            begin
                result := True;
                Exit;
            end;
        end;
    end;
end;

// Focus a library document ('SchLib' or 'PcbLib'), opening it only when it
// is not open yet: re-opening an open document reloads it from disk and
// silently discards unsaved changes. Returns nil when it cannot be opened.
function OpenLibraryDocument(Kind: String; Path: String): IServerDocument;
begin
    Result := FindOpenDocument(Path);
    if (Result = nil) then
        Result := Client.OpenDocument(Kind, Path);
    if (Result <> nil) then
    begin
        Client.ShowDocument(Result);
        Sleep(500);
    end;
end;

// Mark an open document as changed, so its tab shows it unsaved and Altium
// asks before closing it. Objects a script adds to a library through
// PreProcess/PostProcess do not reliably set the flag (a PCB library never
// does); the user reviews and saves.
procedure MarkDocumentModified(Path: String);
var
    Doc : IServerDocument;
begin
    Doc := FindOpenDocument(Path);
    if (Doc <> nil) then
        Doc.Modified := True;
end;

// OutJob and project file edits (create_outjob, edit_outjob). Below
// DocumentModified, which they call.

// Before the server edits an OutJob file: close it in Altium if it is open,
// so Altium does not keep (and later save) the old one. Refused when it has
// unsaved changes there, which the edit would lose.
function ReleaseOutJob(Path: String): String;
var
    Doc : IServerDocument;
begin
    // FindOpenDocument also finds it under another spelling of the path
    Doc := FindOpenDocument(Path);
    if Doc = nil then
    begin
        Result := '{"success": true, "was_open": false}';
        Exit;
    end;
    if DocumentModified(Doc) then
    begin
        Result := 'ERROR: The OutJob has unsaved changes in Altium; save or close it there first';
        Exit;
    end;
    // Altium's own spelling of the path, to open it again under that name
    Result := '{"success": true, "was_open": true, "name": "' + JSONEscapeString(Doc.FileName) + '"}';
    Client.CloseDocument(Doc);
end;

// After the edit: open the OutJob again if it was open before, with its tab
// shown (OpenDocument alone loads it without a tab)
function ReopenOutJob(Path: String): String;
var
    Doc : IServerDocument;
begin
    Doc := Client.OpenDocument('OUTPUTJOB', Path);
    if Doc = nil then
        Result := 'ERROR: Altium could not open the edited OutJob: ' + Path
    else
    begin
        Client.ShowDocument(Doc);
        Result := '{"success": true}';
    end;
end;

// Add DocPath to the project ProjectPath (opened if needed) and save the
// project. Refused when the project has unsaved changes in Altium, which the
// save would write too.
function AddDocumentToProject(ProjectPath: String; DocPath: String): String;
var
    Project : IProject;
    ProjDoc : IServerDocument;
    I       : Integer;
begin
    Project := GetWorkspace.DM_OpenProject(ProjectPath, True);
    if Project = nil then
    begin
        Result := 'ERROR: Altium could not open the project ' + ProjectPath;
        Exit;
    end;
    for I := 0 to Project.DM_LogicalDocumentCount - 1 do
        if SameText(NormalizePath(Project.DM_LogicalDocuments(I).DM_FullPath), NormalizePath(DocPath)) then
        begin
            Result := '{"success": true, "added": false, "project": "' + JSONEscapeString(Project.DM_ProjectFullPath) + '"}';
            Exit;
        end;
    ProjDoc := Client.GetDocumentByPath(Project.DM_ProjectFullPath);
    // DocumentModified: Modified read directly in a condition is always
    // False in the bridge, and the save below would write those changes
    if DocumentModified(ProjDoc) then
    begin
        Result := 'ERROR: The project has unsaved changes in Altium; save it first, or add the OutJob there';
        Exit;
    end;
    Project.DM_AddSourceDocument(DocPath);
    ProjDoc := Client.GetDocumentByPath(Project.DM_ProjectFullPath);
    if ProjDoc <> nil then ProjDoc.DoFileSave('');
    Result := '{"success": true, "added": true, "project": "' + JSONEscapeString(Project.DM_ProjectFullPath) + '"}';
end;

// Create a BOM document (ActiveBOM, .BomDoc) at DocPath with Altium's
// default settings, as File > New > ActiveBOM does, and add it to the project
// ProjectPath (AddDocumentToProject). DocName is its name without the
// extension. A file already at DocPath is added as it is. Refused when the
// project has unsaved changes in Altium.
function CreateBomDocument(ProjectPath: String; DocPath: String; DocName: String): String;
var
    Project : IProject;
    ProjDoc : IServerDocument;
    BomDoc  : IServerDocument;
    Saved   : Boolean;
    Created : String;
    Added   : String;
begin
    Project := GetWorkspace.DM_OpenProject(ProjectPath, True);
    if Project = nil then
    begin
        Result := 'ERROR: Altium could not open the project ' + ProjectPath;
        Exit;
    end;
    ProjDoc := Client.GetDocumentByPath(Project.DM_ProjectFullPath);
    if DocumentModified(ProjDoc) then
    begin
        Result := 'ERROR: The project has unsaved changes in Altium; save it first';
        Exit;
    end;
    Created := 'false';
    if not FileExists(DocPath) then
    begin
        // A new document is free (in no project) and named DocName until saved
        BomDoc := Client.OpenNewDocument('BOM', DocPath, DocName, False);
        if BomDoc = nil then
        begin
            Result := 'ERROR: Altium could not create a BOM document';
            Exit;
        end;
        BomDoc.SetFileName(DocPath);
        Saved := BomDoc.DoFileSave('');
        Client.CloseDocument(BomDoc);
        if not FileExists(DocPath) then
        begin
            Result := 'ERROR: Altium did not save the new BOM document to ' + DocPath;
            Exit;
        end;
        Created := 'true';
    end;
    Added := AddDocumentToProject(ProjectPath, DocPath);
    if Copy(Added, 1, 6) = 'ERROR:' then
        Result := Added
    else
        Result := '{"success": true, "created": ' + Created + ', "bom_document": "' +
                  JSONEscapeString(DocPath) + '", "project_update": ' + Added + '}';
end;

// ---------------------------------------------------------------------------
// Project-level read-only queries (get_project_info, get_erc_violations).
// Both work on the focused project and never save or modify documents.
// ---------------------------------------------------------------------------

// Error level of an IViolation as text (TErrorLevel).
function ErrorLevelName(Level: Integer): String;
begin
    case Level of
        0: Result := 'no_report';
        1: Result := 'warning';
        2: Result := 'error';
        3: Result := 'fatal';
    else
        Result := 'level_' + IntToStr(Level);
    end;
end;

// Kind of an IComponentVariation as text (TVariationKind).
function VariationKindName(Kind: Integer): String;
begin
    case Kind of
        0: Result := 'none';
        1: Result := 'not_fitted';
        2: Result := 'alternate';
    else
        Result := 'kind_' + IntToStr(Kind);
    end;
end;

// Focused project: parameters, documents (with unsaved-changes flag),
// child subprojects (when the focused project is a .PrjMbd), parent_project_path
// (when the focused project is a subproject of an open .PrjMbd) and variants
function GetProjectInfo(ROOT_DIR: String): String;
var
    Project         : IProject;
    ChildPrj        : IProject;
    Doc, ChildDoc   : IDocument;
    ServerDoc       : IServerDocument;
    ProjVariant     : IProjectVariant;
    Variation       : IComponentVariation;
    I, J            : Integer;
    SchCount        : Integer;
    ModifiedCount   : Integer;
    ChildModified   : Integer;
    ResultProps     : TStringList;
    ParamsArray     : TStringList;
    DocsArray       : TStringList;
    SubprojectsArr  : TStringList;
    SubProps        : TStringList;
    SubDocsArray    : TStringList;
    SubDocProps     : TStringList;
    VariantsArray   : TStringList;
    VariationsArr   : TStringList;
    ItemProps       : TStringList;
    OutputLines     : TStringList;
    OpenState       : String;
    ChildDocState   : String;
    ParentPath      : String;
begin
    Project := FocusedDesignProject(0);
    if Project = Nil then
    begin
        Result := 'ERROR: No focused project';
        Exit;
    end;

    ResultProps := TStringList.Create;
    ParamsArray := TStringList.Create;
    DocsArray := TStringList.Create;
    SubprojectsArr := TStringList.Create;
    VariantsArray := TStringList.Create;
    try
        AddJSONProperty(ResultProps, 'project_path', Project.DM_ProjectFullPath);
        ParentPath := ParentMultiboardProject(Project.DM_ProjectFullPath);
        if (ParentPath <> '') then
            AddJSONProperty(ResultProps, 'parent_project_path', ParentPath);

        for I := 0 to Project.DM_ParameterCount - 1 do
        begin
            ItemProps := TStringList.Create;
            try
                AddJSONProperty(ItemProps, 'name', Project.DM_Parameters(I).DM_Name);
                AddJSONProperty(ItemProps, 'value', Project.DM_Parameters(I).DM_Value);
                ParamsArray.Add(BuildJSONObject(ItemProps, 1));
            finally
                ItemProps.Free;
            end;
        end;

        SchCount := 0;
        ModifiedCount := 0;
        for I := 0 to Project.DM_LogicalDocumentCount - 1 do
        begin
            Doc := Project.DM_LogicalDocuments(I);
            if IsChildProjectEntry(Doc.DM_DocumentKind, Doc.DM_FullPath) then
            begin
                ChildPrj := FindOpenProjectByPath(Doc.DM_FullPath);
                ChildModified := 0;
                SubProps := TStringList.Create;
                SubDocsArray := TStringList.Create;
                try
                    if (ChildPrj = Nil) then
                        OpenState := 'closed'
                    else
                    begin
                        for J := 0 to ChildPrj.DM_LogicalDocumentCount - 1 do
                        begin
                            ChildDoc := ChildPrj.DM_LogicalDocuments(J);
                            if (ChildDoc.DM_DocumentKind = 'SCH') then Inc(SchCount);
                            ServerDoc := FindOpenDocument(ChildDoc.DM_FullPath);
                            if (ServerDoc = Nil) then
                                ChildDocState := 'closed'
                            else if DocumentModified(ServerDoc) then
                            begin
                                ChildDocState := 'modified';
                                Inc(ChildModified);
                                Inc(ModifiedCount);
                            end
                            else
                                ChildDocState := 'open';
                            SubDocProps := TStringList.Create;
                            try
                                AddJSONProperty(SubDocProps, 'path', ChildDoc.DM_FullPath);
                                AddJSONProperty(SubDocProps, 'kind', ChildDoc.DM_DocumentKind);
                                AddJSONProperty(SubDocProps, 'state', ChildDocState);
                                SubDocsArray.Add(BuildJSONObject(SubDocProps, 2));
                            finally
                                SubDocProps.Free;
                            end;
                        end;
                        if (ChildModified > 0) then
                            OpenState := 'modified'
                        else
                            OpenState := 'open';
                    end;
                    AddJSONProperty(SubProps, 'project_path', Doc.DM_FullPath);
                    AddJSONProperty(SubProps, 'kind', Doc.DM_DocumentKind);
                    AddJSONProperty(SubProps, 'state', OpenState);
                    AddJSONInteger(SubProps, 'modified_document_count', ChildModified);
                    SubProps.Add(BuildJSONArray(SubDocsArray, 'documents', 1));
                    SubprojectsArr.Add(BuildJSONObject(SubProps, 1));
                finally
                    SubDocsArray.Free;
                    SubProps.Free;
                end;
            end
            else
            begin
                if Doc.DM_DocumentKind = 'SCH' then Inc(SchCount);
                ServerDoc := FindOpenDocument(Doc.DM_FullPath);
                if ServerDoc = Nil then
                    OpenState := 'closed'
                else if DocumentModified(ServerDoc) then
                begin
                    OpenState := 'modified';
                    Inc(ModifiedCount);
                end
                else
                    OpenState := 'open';
            end;
            ItemProps := TStringList.Create;
            try
                AddJSONProperty(ItemProps, 'path', Doc.DM_FullPath);
                AddJSONProperty(ItemProps, 'kind', Doc.DM_DocumentKind);
                AddJSONProperty(ItemProps, 'state', OpenState);
                DocsArray.Add(BuildJSONObject(ItemProps, 1));
            finally
                ItemProps.Free;
            end;
        end;

        for I := 0 to Project.DM_ProjectVariantCount - 1 do
        begin
            ProjVariant := Project.DM_ProjectVariants(I);
            VariationsArr := TStringList.Create;
            ItemProps := TStringList.Create;
            try
                for J := 0 to ProjVariant.DM_VariationCount - 1 do
                begin
                    Variation := ProjVariant.DM_Variations(J);
                    VariationsArr.Add('{"designator": "' + JSONEscapeString(Variation.DM_PhysicalDesignator) +
                        '", "kind": "' + VariationKindName(Variation.DM_VariationKind) + '"}');
                end;
                AddJSONProperty(ItemProps, 'name', ProjVariant.DM_Description);
                ItemProps.Add(BuildJSONArray(VariationsArr, 'variations', 1));
                VariantsArray.Add(BuildJSONObject(ItemProps, 1));
            finally
                ItemProps.Free;
                VariationsArr.Free;
            end;
        end;

        ResultProps.Add(BuildJSONArray(ParamsArray, 'parameters'));
        AddJSONInteger(ResultProps, 'schematic_sheet_count', SchCount);
        AddJSONInteger(ResultProps, 'modified_document_count', ModifiedCount);
        ResultProps.Add(BuildJSONArray(DocsArray, 'documents'));
        if (SubprojectsArr.Count > 0) or
           (UpperCase(ExtractFileExt(Project.DM_ProjectFullPath)) = '.PRJMBD') then
            ResultProps.Add(BuildJSONArray(SubprojectsArr, 'subprojects'));
        ResultProps.Add(BuildJSONArray(VariantsArray, 'variants'));

        OutputLines := TStringList.Create;
        try
            OutputLines.Text := BuildJSONObject(ResultProps);
            Result := WriteJSONToFile(OutputLines, ROOT_DIR + 'temp_project_info.json');
        finally
            OutputLines.Free;
        end;
    finally
        ResultProps.Free;
        ParamsArray.Free;
        DocsArray.Free;
        SubprojectsArr.Free;
        VariantsArray.Free;
    end;
end;

// Compile the focused project (in memory, nothing is saved) and list the
// compiler/ERC violations. Violations live on the project object; the
// per-document DM_ViolationCount does not exist in recent Altium versions.
// The project a compile command works on: ProjectPath when given (found
// among the open projects, else opened), otherwise the focused project.
// 'Free Documents' is not a project: compiling it gave results for nothing
// the caller meant, so it is refused and the caller asked for a path.
function TargetProject(ProjectPath: String; var Err: String): IProject;
var
    P : Integer;
    Project : IProject;
begin
    Result := nil;
    Err := '';
    if ProjectPath <> '' then
    begin
        for P := 0 to GetWorkspace.DM_ProjectCount - 1 do
        begin
            Project := GetWorkspace.DM_Projects(P);
            if (Project <> nil) and SameText(NormalizePath(Project.DM_ProjectFullPath), NormalizePath(ProjectPath)) then
            begin
                Result := Project;
                Exit;
            end;
        end;
        if not FileExists(ProjectPath) then
        begin
            Err := 'Project not found: ' + ProjectPath;
            Exit;
        end;
        Result := GetWorkspace.DM_OpenProject(ProjectPath, True);
        if Result = nil then Err := 'Altium could not open the project ' + ProjectPath;
        Exit;
    end;
    // FocusedDesignProject skips Free Documents and script projects, falling
    // back to the project of the shown document (a harness or multi-board
    // sub-project focused through its parent) or the last project used.
    // Free Documents' full path is just 'Free Documents': a project in a
    // folder of that name is still a project
    Result := FocusedDesignProject(0);
    if (Result = nil) or SameText(Result.DM_ProjectFullPath, 'Free Documents') then
    begin
        Result := nil;
        Err := 'No project is focused (Free Documents has focus); give project_path';
    end;
end;

// What a compile of Project reads: a sheet with unsaved changes in Altium is
// compiled from Altium's copy, not the file; one listed but missing on disk
// is left out. Both are added to Props, so a result says what it rests on.
procedure AddProjectSheetStatus(Project: IProject; Props: TStringList);
var
    I : Integer;
    Doc : IDocument;
    SheetPath : String;
    SheetDoc : IServerDocument;
    Unsaved, Missing : TStringList;
begin
    Unsaved := TStringList.Create;
    Missing := TStringList.Create;
    try
        for I := 0 to Project.DM_LogicalDocumentCount - 1 do
        begin
            Doc := Project.DM_LogicalDocuments(I);
            if Doc.DM_DocumentKind = 'SCH' then
            begin
                SheetPath := Doc.DM_FullPath;
                if not FileExists(SheetPath) then
                    Missing.Add('"' + JSONEscapeString(SheetPath) + '"')
                else
                begin
                    SheetDoc := Client.GetDocumentByPath(SheetPath);
                    if DocumentModified(SheetDoc) then
                        Unsaved.Add('"' + JSONEscapeString(SheetPath) + '"');
                end;
            end;
        end;
        if Unsaved.Count > 0 then Props.Add(BuildJSONArray(Unsaved, 'unsaved_in_altium'))
        else Props.Add('"unsaved_in_altium": []');
        if Missing.Count > 0 then Props.Add(BuildJSONArray(Missing, 'missing_on_disk'))
        else Props.Add('"missing_on_disk": []');
    finally
        Unsaved.Free;
        Missing.Free;
    end;
end;

// The objects a violation is about, as the JSON array "objects": the kind, the
// file name of the sheet, the handle (document id, '\', UniqueId) and the
// cross probe text, which holds the name (PrimaryId). A harness object has no
// coordinates here (Altium answers -9999), so none are read: the server takes
// them from the saved sheet (erc_locations.py). At most 10 objects.
function P10ViolationObjects(Violation: IViolation): String;
var
    Related  : IDMObject;
    I        : Integer;
    Objects  : TStringList;
    ObjProps : TStringList;
begin
    Objects := TStringList.Create;
    try
        for I := 0 to Violation.DM_RelatedObjectCount - 1 do
        begin
            if I >= 10 then Break;
            Related := Violation.DM_RelatedObjects(I);
            if Related = nil then Continue;
            ObjProps := TStringList.Create;
            try
                AddJSONProperty(ObjProps, 'kind', Related.DM_ObjectKindString);
                AddJSONProperty(ObjProps, 'sheet', Related.DM_OwnerDocumentName);
                AddJSONProperty(ObjProps, 'handle', Related.DM_SchHandle);
                AddJSONProperty(ObjProps, 'probe', Related.DM_FullCrossProbeString);
                Objects.Add(BuildJSONObject(ObjProps, 3));
            finally
                ObjProps.Free;
            end;
        end;
        if Objects.Count > 0 then
            Result := BuildJSONArray(Objects, 'objects', 2)
        else
            Result := '"objects": []';
    finally
        Objects.Free;
    end;
end;

// The project's compiler violations. The compiled project keeps the ones a
// No ERC directive suppresses too (Altium's Messages panel leaves them out):
// they are counted in "suppressed" and listed only when asked for, marked.
function GetERCViolations(ROOT_DIR: String; DoCompile: Boolean; ProjectPath: String; IncludeSuppressed: Boolean): String;
var
    Project     : IProject;
    ProjectDoc  : IServerDocument;
    ProjectUnsaved : String;
    Violation   : IViolation;
    I, Level    : Integer;
    NFatal, NError, NWarning, NSuppressed : Integer;
    Suppressed  : Boolean;
    ResultProps : TStringList;
    ViolArray   : TStringList;
    ItemProps   : TStringList;
    OutputLines : TStringList;
    Err         : String;
begin
    Project := TargetProject(ProjectPath, Err);
    if Project = Nil then
    begin
        Result := 'ERROR: ' + Err;
        Exit;
    end;

    // Altium's multi-board checks do not run in a compile, which would find
    // nothing. The server knows this text (erc_modes.BRIDGE_REFUSAL)
    if UpperCase(ExtractFileExt(Project.DM_ProjectFullPath)) = '.PRJMBD' then
    begin
        Result := 'ERROR: Multi-board project: ' + Project.DM_ProjectFullPath;
        Exit;
    end;

    // Before the compile, which can mark the project as changed. The server
    // reads the report modes from the project file
    ProjectUnsaved := 'null';
    ProjectDoc := Client.GetDocumentByPath(Project.DM_ProjectFullPath);
    if ProjectDoc <> nil then
    begin
        ProjectUnsaved := 'false';
        if DocumentModified(ProjectDoc) then ProjectUnsaved := 'true';
    end;

    if DoCompile then
        Project.DM_Compile;

    NFatal := 0; NError := 0; NWarning := 0; NSuppressed := 0;

    ResultProps := TStringList.Create;
    ViolArray := TStringList.Create;
    try
        for I := 0 to Project.DM_ViolationCount - 1 do
        begin
            Violation := Project.DM_Violations(I);
            Level := Violation.DM_ErrorLevel;
            Suppressed := Violation.DM_IsSuppressed;
            if Suppressed then
            begin
                Inc(NSuppressed);
                if not IncludeSuppressed then Continue;
            end
            else
            begin
                if Level = 3 then Inc(NFatal);
                if Level = 2 then Inc(NError);
                if Level = 1 then Inc(NWarning);
            end;
            ItemProps := TStringList.Create;
            try
                AddJSONProperty(ItemProps, 'level', ErrorLevelName(Level));
                AddJSONProperty(ItemProps, 'type', Violation.DM_DescriptorString);
                AddJSONProperty(ItemProps, 'detail', Violation.DM_DetailString);
                if Suppressed then AddJSONBoolean(ItemProps, 'suppressed', True);
                AddJSONInteger(ItemProps, 'object_count', Violation.DM_RelatedObjectCount);
                ItemProps.Add(P10ViolationObjects(Violation));
                ViolArray.Add(BuildJSONObject(ItemProps, 1));
            finally
                ItemProps.Free;
            end;
        end;

        AddJSONProperty(ResultProps, 'project_path', Project.DM_ProjectFullPath);
        AddJSONBoolean(ResultProps, 'compiled', DoCompile);
        AddJSONProperty(ResultProps, 'project_unsaved', ProjectUnsaved, False);
        AddProjectSheetStatus(Project, ResultProps);
        AddJSONInteger(ResultProps, 'total', NFatal + NError + NWarning);
        AddJSONInteger(ResultProps, 'suppressed', NSuppressed);
        AddJSONInteger(ResultProps, 'fatal', NFatal);
        AddJSONInteger(ResultProps, 'errors', NError);
        AddJSONInteger(ResultProps, 'warnings', NWarning);
        ResultProps.Add(BuildJSONArray(ViolArray, 'violations'));

        OutputLines := TStringList.Create;
        try
            OutputLines.Text := BuildJSONObject(ResultProps);
            Result := WriteJSONToFile(OutputLines, ROOT_DIR + 'temp_erc.json');
        finally
            OutputLines.Free;
        end;
    finally
        ResultProps.Free;
        ViolArray.Free;
    end;
end;

// ---------------------------------------------------------------------------
// edit_project_settings: report modes of the ERC checks and parameters of a
// project, or parameters of a wiring diagram or layout drawing. One file per
// call, and only that file is saved. Python side: project_settings.py, which
// checks the values first and reads the saved file afterwards.
// Records (fields as SpecField reads them): MODE|<TErrorKind>|<TErrorLevel>,
// PARAM|<name>|<value>, REMOVE|<name>; for a document PARAM|<name>|<value>|<n>
// and REMOVE|<name>||<n>, n = how many of that name the saved file has.
// For a project that loses a parameter also HAS|<name>, each parameter Altium
// should have afterwards, and ERASE|<first>|<last> (P10EraseSurplus).
// ---------------------------------------------------------------------------

function P10Refused(Msg: String): String;
begin
    Result := '{"success": false, "error": "' + JSONEscapeString(Msg) + '"}';
end;

// How many parameters of the project have this name (in any case)
function P10ProjectParameterCount(Project: IProject; PName: String): Integer;
var
    I : Integer;
begin
    Result := 0;
    for I := 0 to Project.DM_ParameterCount - 1 do
        if SameText(Project.DM_Parameters(I).DM_Name, PName) then
            Result := Result + 1;
end;

// Remove every parameter of this name: DM_RemoveParameterByName removes one
// per call, and DM_AddParameter adds a second one of a name that is there.
// False when some are left.
function P10RemoveProjectParameter(Project: IProject; PName: String): Boolean;
var
    I : Integer;
begin
    for I := P10ProjectParameterCount(Project, PName) downto 1 do
        Project.DM_RemoveParameterByName(PName);
    Result := P10ProjectParameterCount(Project, PName) = 0;
end;

// Save the project file. True when DoFileSave says so and no unsaved change
// is left (read late bound, as in P1SaveDocument).
function P10SaveProject(ProjectDoc: IServerDocument): Boolean;
var
    Late : IDispatch;
    Done : String;
begin
    Late := ProjectDoc;
    Done := BoolToStr(Late.DoFileSave(''), True);
    Result := (Done = 'True') and not DocumentModified(ProjectDoc);
end;

// Erase the sections [Parameter<first>] to [Parameter<last>] of the project
// file. Altium writes its n parameters into the sections 1 to n of the file and
// leaves those beyond n, so a removed parameter would stay or another would be
// there twice. Only when Altium has exactly the parameters of the HAS records,
// first - 1 of them: else it may write other sections than expected.
// Returns why nothing was erased, '' when done or nothing is to be erased.
function P10EraseSurplus(Project: IProject; Records: TStringList): String;
var
    IniFile : TIniFile;
    I       : Integer;
    First   : Integer;
    Last    : Integer;
    Kind    : String;
begin
    Result := '';
    First := 0;
    Last := 0;
    for I := 0 to Records.Count - 1 do
    begin
        Kind := SpecField(Records[I], 0);
        if Kind = 'HAS' then
        begin
            if P10ProjectParameterCount(Project, SpecField(Records[I], 1)) <> 1 then
                Result := 'Altium does not have the parameter ' + SpecField(Records[I], 1) + ' once';
        end
        else if Kind = 'ERASE' then
        begin
            First := StrToInt(SpecField(Records[I], 1));
            Last := StrToInt(SpecField(Records[I], 2));
        end;
    end;
    if Last = 0 then
    begin
        Result := '';
        Exit;
    end;
    if (Result = '') and (Project.DM_ParameterCount <> First - 1) then
        Result := 'Altium has ' + IntToStr(Project.DM_ParameterCount) + ' parameters';
    if Result <> '' then Exit;

    IniFile := TIniFile.Create(Project.DM_ProjectFullPath);
    try
        try
            for I := Last downto First do
                IniFile.EraseSection('Parameter' + IntToStr(I));
        except
            Result := 'the file could not be written';
        end;
    finally
        IniFile.Free;
    end;
end;

function P10EditProject(ProjectPath: String; Records: TStringList): String;
var
    NotErased  : String;
    Project    : IProject;
    ProjectDoc : IServerDocument;
    I          : Integer;
    Kind       : String;
    Stuck      : String;
begin
    // Not opened here: a child of a multi-board project has to be opened
    // through its parent, which open_project does
    Project := FindOpenProjectByPath(ProjectPath);
    if Project = nil then
    begin
        Result := P10Refused('nothing changed: the project is not open in Altium (open_project opens it)');
        Exit;
    end;
    if BoolToStr(Project.DM_IsViewOnly, True) = 'True' then
    begin
        Result := P10Refused('nothing changed: the project is open in view-only mode, Altium saves nothing in it');
        Exit;
    end;
    ProjectDoc := Client.GetDocumentByPath(Project.DM_ProjectFullPath);
    if ProjectDoc = nil then
    begin
        Result := P10Refused('nothing changed: Altium has the project open but gives no document to save');
        Exit;
    end;
    // A save writes the user's own changes of the project too
    if DocumentModified(ProjectDoc) then
    begin
        Result := P10Refused('nothing changed: the project has unsaved changes in Altium, which this would save too. ' +
                             'Save the project in Altium first (a compile can mark it as changed as well)');
        Exit;
    end;

    // Before the first change: whatever stops this later leaves the project
    // marked, so the next call refuses it instead of saving what is left
    Project.DM_SetModified;
    Stuck := '';
    for I := 0 to Records.Count - 1 do
    begin
        Kind := SpecField(Records[I], 0);
        if Kind = 'MODE' then
            Project.DM_SetErrorLevels(StrToInt(SpecField(Records[I], 1)), StrToInt(SpecField(Records[I], 2)))
        else if (Kind = 'PARAM') or (Kind = 'REMOVE') then
        begin
            if not P10RemoveProjectParameter(Project, SpecField(Records[I], 1)) then
                Stuck := SpecField(Records[I], 1)
            else if Kind = 'PARAM' then
                Project.DM_AddParameter(SpecField(Records[I], 1), SpecField(Records[I], 2));
        end;
    end;
    if Stuck <> '' then
    begin
        Result := P10Refused('not saved: Altium did not remove the parameter ' + Stuck +
                             '. The project in Altium holds the other changes, unsaved: close it without saving');
        Exit;
    end;

    // Right before the save: Altium then writes the file itself afterwards and
    // sees no change from outside
    NotErased := P10EraseSurplus(Project, Records);
    if P10SaveProject(ProjectDoc) then
        Result := '{"success": true, "saved": true, "not_erased": "' + JSONEscapeString(NotErased) + '"}'
    else
        Result := P10Refused('Altium did not save the project. It holds the changes, unsaved');
end;

// The parameters of the document itself (title block) with this name, into
// Found. Parts, wires and pins have parameters too: only the first level is
// searched, and only what the document owns is taken.
procedure P10DocumentParameters(Doc: ISch_Document; PName: String; Found: TList);
var
    Iter  : ISch_Iterator;
    Param : ISch_GraphicalObject;
    Owner : ISch_BasicContainer;
begin
    Iter := Doc.SchIterator_Create;
    Iter.SetState_IterationDepth(eIterateFirstLevel);
    Iter.AddFilter_ObjectSet(MkSet(eParameter));
    Param := Iter.FirstSchObject;
    while (Param <> nil) do
    begin
        Owner := Param.Container;
        if (Owner <> nil) then
            if (Owner.ObjectId = Doc.ObjectId) and (AnsiUpperCase(Param.Name) = AnsiUpperCase(PName)) then
                Found.Add(Param);
        Param := Iter.NextSchObject;
    end;
    Doc.SchIterator_Destroy(Iter);
end;

procedure P10RemoveDocumentParameter(Doc: ISch_Document; PName: String);
var
    Found : TList;
    Param : ISch_GraphicalObject;
    I     : Integer;
begin
    Found := TList.Create;
    try
        P10DocumentParameters(Doc, PName, Found);
        for I := 0 to Found.Count - 1 do
        begin
            Param := Found[I];
            RemoveSheetObject(Doc, Param);
        end;
    finally
        Found.Free;
    end;
end;

// Set the first parameter of the name and remove any further ones, or add a
// hidden one.
procedure P10SetDocumentParameter(Doc: ISch_Document; PName, PVal: String);
var
    Found : TList;
    Param : ISch_Parameter;
    Extra : ISch_GraphicalObject;
    I     : Integer;
begin
    Found := TList.Create;
    try
        P10DocumentParameters(Doc, PName, Found);
        if Found.Count > 0 then
        begin
            Param := Found[0];
            SchServer.RobotManager.SendMessage(Param.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
            Param.Text := PVal;
            SchServer.RobotManager.SendMessage(Param.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
            for I := 1 to Found.Count - 1 do
            begin
                Extra := Found[I];
                RemoveSheetObject(Doc, Extra);
            end;
        end
        else
        begin
            Param := SchServer.SchObjectFactory(eParameter, eCreate_Default);
            Param.Name := PName;
            Param.Text := PVal;
            Param.IsHidden := True;
            Doc.AddSchObject(Param);
            SchServer.RobotManager.SendMessage(Doc.I_ObjectAddress, c_BroadCast,
                SCHM_PrimitiveRegistration, Param.I_ObjectAddress);
        end;
    finally
        Found.Free;
    end;
end;

// The first name of which the document shows fewer parameters than its saved
// file has ('' when none). The search then misses some, and setting the
// parameter would add a second one.
function P10MissedParameter(Doc: ISch_Document; Records: TStringList): String;
var
    Found : TList;
    I     : Integer;
begin
    Result := '';
    Found := TList.Create;
    try
        for I := 0 to Records.Count - 1 do
        begin
            Found.Clear;
            P10DocumentParameters(Doc, SpecField(Records[I], 1), Found);
            if Found.Count < StrToInt(SpecField(Records[I], 3)) then
            begin
                Result := SpecField(Records[I], 1);
                Break;
            end;
        end;
    finally
        Found.Free;
    end;
end;

// The first name that is not as asked after the change ('' when all are):
// once and with its value, or not there at all when removed.
function P10WrongParameter(Doc: ISch_Document; Records: TStringList): String;
var
    Found : TList;
    Param : ISch_Parameter;
    PVal  : String;
    Good  : Boolean;
    I     : Integer;
begin
    Result := '';
    Found := TList.Create;
    try
        for I := 0 to Records.Count - 1 do
        begin
            Found.Clear;
            P10DocumentParameters(Doc, SpecField(Records[I], 1), Found);
            Good := False;
            if SpecField(Records[I], 0) = 'REMOVE' then
                Good := Found.Count = 0
            else if Found.Count = 1 then
            begin
                Param := Found[0];
                PVal := SpecField(Records[I], 2);
                // '*' is Altium's text for a parameter that is not set
                Good := (Param.Text = PVal) or ((PVal = '') and (Param.Text = '*'));
            end;
            if not Good then
            begin
                Result := SpecField(Records[I], 1);
                Break;
            end;
        end;
    finally
        Found.Free;
    end;
end;

function P10EditDocument(DocPath: String; Records: TStringList): String;
var
    Wrong     : String;
    Project   : IProject;
    ServerDoc : IServerDocument;
    Doc       : ISch_Document;
    Expected  : Integer;
    I         : Integer;
begin
    ServerDoc := FindOpenDocument(DocPath);
    if DocumentModified(ServerDoc) then
    begin
        Result := P10Refused('nothing changed: the document has unsaved changes in Altium, which this would save too. ' +
                             'Save it in Altium first, or close it without saving');
        Exit;
    end;
    // Outside its project a harness document loads as an empty schematic,
    // and a save would write that
    Project := FindProjectOfDocument(DocPath);
    if Project = nil then
    begin
        Result := P10Refused('nothing changed: no project open in Altium holds this document (open_project opens one)');
        Exit;
    end;
    if BoolToStr(Project.DM_IsViewOnly, True) = 'True' then
    begin
        Result := P10Refused('nothing changed: the project is open in view-only mode, Altium saves nothing in it');
        Exit;
    end;
    if ServerDoc = nil then
        ServerDoc := Client.OpenDocument(SchDocumentKind(DocPath), DocPath);
    Doc := nil;
    if ServerDoc <> nil then
    begin
        Client.ShowDocument(ServerDoc);
        Doc := SchServer.GetSchDocumentByPath(DocPath);
    end;
    if Doc = nil then
    begin
        Result := P10Refused('nothing changed: Altium could not open the document');
        Exit;
    end;
    if NormalizedPath(Doc.DocumentName) <> NormalizedPath(DocPath) then
    begin
        Result := P10Refused('nothing changed: Altium gave another document: ' + Doc.DocumentName);
        Exit;
    end;
    // eHarnessWiringDiagram, eHarnessLayoutDrawing
    Expected := 79;
    if AnsiUpperCase(ExtractFileExt(DocPath)) = '.LDRDOC' then Expected := 80;
    if Doc.ObjectId <> Expected then
    begin
        Result := P10Refused('nothing changed: Altium did not load the document as a harness document. ' +
                             'Close it there without saving and open its project');
        Exit;
    end;

    Wrong := P10MissedParameter(Doc, Records);
    if Wrong <> '' then
    begin
        Result := P10Refused('nothing changed: Altium shows fewer parameters named ' + Wrong +
                             ' than the saved file has');
        Exit;
    end;

    SchServer.ProcessControl.PreProcess(Doc, '');
    for I := 0 to Records.Count - 1 do
    begin
        if SpecField(Records[I], 0) = 'PARAM' then
            P10SetDocumentParameter(Doc, SpecField(Records[I], 1), SpecField(Records[I], 2))
        else if SpecField(Records[I], 0) = 'REMOVE' then
            P10RemoveDocumentParameter(Doc, SpecField(Records[I], 1));
    end;
    SchServer.ProcessControl.PostProcess(Doc, '');
    Doc.GraphicallyInvalidate;

    // Not undone here: an undo from a script is not proven, and what went
    // wrong is unknown. Marked as changed, so that the next call refuses it
    Wrong := P10WrongParameter(Doc, Records);
    if Wrong <> '' then
    begin
        ServerDoc.Modified := True;
        Result := P10Refused('not saved: the parameter ' + Wrong + ' is not as asked after the change. ' +
                             'The open document holds an unsaved change: close it in Altium without saving');
        Exit;
    end;

    if P1SaveDocument(ServerDoc) then
        Result := '{"success": true, "saved": true}'
    else
        Result := P10Refused('Altium did not save the document. It holds the changes, unsaved');
end;

// edit_project_settings: "file_path" and the string array "records"
function P10EditSettingsCommand(RequestData: TStringList): String;
var
    i        : Integer;
    FilePath : String;
    Records  : TStringList;
begin
    FilePath := '';
    Records := TStringList.Create;
    try
        for i := 0 to RequestData.Count - 1 do
        begin
            if Pos('"file_path"', RequestData[i]) > 0 then
                FilePath := JSONLineValue(RequestData[i])
            else if Pos('"records"', RequestData[i]) > 0 then
            begin
                i := ReadJSONStringArray(RequestData, i, Records);
                Break;
            end;
        end;
        if (FilePath = '') or (Records.Count = 0) then
            Result := P10Refused('nothing changed: file_path and records are required')
        else if (AnsiUpperCase(ExtractFileExt(FilePath)) = '.PRJHAR') or
                (AnsiUpperCase(ExtractFileExt(FilePath)) = '.PRJPCB') then
            Result := P10EditProject(FilePath, Records)
        else
            Result := P10EditDocument(FilePath, Records);
    finally
        Records.Free;
    end;
end;

// Every component of the compiled (flattened) project with its comment,
// footprint, library reference, sheet and parameters. Compiles first.
function GetProjectComponents(ROOT_DIR: String; IncludeParameters: Boolean; ProjectPath: String): String;
var
    Project     : IProject;
    Flat        : IDocument;
    Comp        : IComponent;
    I, J        : Integer;
    CompArray   : TStringList;
    CompProps   : TStringList;
    ParamArray  : TStringList;
    ResultProps : TStringList;
    OutputLines : TStringList;
    Err         : String;
begin
    Project := TargetProject(ProjectPath, Err);
    if Project = Nil then
    begin
        Result := 'ERROR: ' + Err;
        Exit;
    end;
    Project.DM_Compile;
    Flat := Project.DM_DocumentFlattened;
    if Flat = Nil then
    begin
        Result := 'ERROR: Project could not be compiled (no flattened document)';
        Exit;
    end;

    CompArray := TStringList.Create;
    ResultProps := TStringList.Create;
    try
        for I := 0 to Flat.DM_ComponentCount - 1 do
        begin
            Comp := Flat.DM_Components(I);
            CompProps := TStringList.Create;
            ParamArray := TStringList.Create;
            try
                if IncludeParameters then
                    for J := 0 to Comp.DM_ParameterCount - 1 do
                        ParamArray.Add('{"name": "' + JSONEscapeString(Comp.DM_Parameters(J).DM_Name) +
                            '", "value": "' + JSONEscapeString(Comp.DM_Parameters(J).DM_Value) + '"}');
                AddJSONProperty(CompProps, 'designator', Comp.DM_PhysicalDesignator);
                AddJSONProperty(CompProps, 'comment', Comp.DM_Comment);
                AddJSONProperty(CompProps, 'footprint', Comp.DM_Footprint);
                AddJSONProperty(CompProps, 'library_reference', Comp.DM_LibraryReference);
                AddJSONProperty(CompProps, 'sheet', ExtractFileName(Comp.DM_OwnerDocumentFullPath));
                if IncludeParameters then
                    CompProps.Add(BuildJSONArray(ParamArray, 'parameters', 1));
                CompArray.Add(BuildJSONObject(CompProps, 1));
            finally
                CompProps.Free;
                ParamArray.Free;
            end;
        end;

        AddJSONProperty(ResultProps, 'project_path', Project.DM_ProjectFullPath);
        AddJSONInteger(ResultProps, 'component_count', CompArray.Count);
        ResultProps.Add(BuildJSONArray(CompArray, 'components'));
        OutputLines := TStringList.Create;
        try
            OutputLines.Text := BuildJSONObject(ResultProps);
            Result := WriteJSONToFile(OutputLines, ROOT_DIR + 'temp_project_components.json');
        finally
            OutputLines.Free;
        end;
    finally
        CompArray.Free;
        ResultProps.Free;
    end;
end;

// Focused document and the project that contains it, without changing focus.
// The focused PROJECT alone is unreliable: after a script run it is often the
// script project itself, so the project is looked up from the document (or
// FocusedDesignProject when no editor tab is open).
function GetActiveDocument(ROOT_DIR: String): String;
var
    ResultProps : TStringList;
    OutputLines : TStringList;
    Project     : IProject;
    DocPath     : String;
    DocKind     : String;
    PrjPath     : String;
    ParentPath  : String;
    IsModified  : Boolean;
begin
    EnsureMultiboardSubprojectsOpen;
    DocPath := '';
    DocKind := '';
    PrjPath := '';
    ParentPath := '';
    IsModified := False;
    if (Client.CurrentView <> nil) and (Client.CurrentView.OwnerDocument <> nil) then
    begin
        DocPath := Client.CurrentView.OwnerDocument.FileName;
        DocKind := Client.CurrentView.OwnerDocument.Kind;
        IsModified := DocumentModified(Client.CurrentView.OwnerDocument);
    end;

    if (DocPath <> '') then
    begin
        Project := FindProjectOfDocument(DocPath);
        if (Project <> nil) then
            PrjPath := Project.DM_ProjectFullPath;
    end;
    if (PrjPath = '') then
    begin
        Project := FocusedDesignProject(0);
        if (Project <> nil) then
            PrjPath := Project.DM_ProjectFullPath;
    end;
    if (PrjPath <> '') then
        ParentPath := ParentMultiboardProject(PrjPath);

    ResultProps := TStringList.Create;
    OutputLines := TStringList.Create;
    try
        AddJSONProperty(ResultProps, 'document_path', DocPath);
        AddJSONProperty(ResultProps, 'document_kind', DocKind);
        AddJSONBoolean(ResultProps, 'document_modified', IsModified);
        AddJSONProperty(ResultProps, 'project_path', PrjPath);
        if (ParentPath <> '') then
            AddJSONProperty(ResultProps, 'parent_project_path', ParentPath);
        OutputLines.Text := BuildJSONObject(ResultProps);
        Result := WriteJSONToFile(OutputLines, ROOT_DIR + 'temp_active_document.json');
    finally
        OutputLines.Free;
        ResultProps.Free;
    end;
end;

// ---------------------------------------------------------------- ECO preview
//
// What Design > Update PCB would compare, read without running it: the
// compiled project on one side, the board on the other. Each item is one
// '|'-separated string; the server compares them (eco_preview.py).

function EcoQuote(S: String): String;
begin
    Result := '"' + JSONEscapeString(S) + '"';
end;

// Schematic side: components (unique id|designator|footprint|comment), their
// pins (designator|pin|net), the pin maps of their footprint models
// (designator|map), component classes (name|sheet|members joined by ','),
// rooms (name|descriptor) and net classes (name|nets).
function GetEcoSource(ProjectPath: String): String;
var
    Project : IProject;
    Flat    : IDocument;
    Comp    : IComponent;
    Impl    : IComponentImplementation;
    I, J    : Integer;
    Id, Err, Members : String;
    Comps, Pins, Classes, Rooms, NetClasses, Props, PinMaps : TStringList;
begin
    Project := TargetProject(ProjectPath, Err);
    if Project = nil then
    begin
        Result := 'ERROR: ' + Err;
        Exit;
    end;
    Project.DM_Compile;
    Flat := Project.DM_DocumentFlattened;
    if Flat = nil then
    begin
        Result := 'ERROR: the project did not compile';
        Exit;
    end;
    Comps := TStringList.Create;
    Pins := TStringList.Create;
    Classes := TStringList.Create;
    Rooms := TStringList.Create;
    NetClasses := TStringList.Create;
    Props := TStringList.Create;
    PinMaps := TStringList.Create;
    try
        // An alternate part is listed a second time, under its original's
        // id with '@<variant>' added; it is sent under that id (the board
        // keeps it so when its footprint differs) and eco_preview decides
        // how it matches. Its pins are the original's, so they are not sent
        // twice
        for I := 0 to Flat.DM_ComponentCount - 1 do
        begin
            Comp := Flat.DM_Components(I);
            Id := Comp.DM_UniqueId;
            Comps.Add(EcoQuote(Id + '|' + Comp.DM_PhysicalDesignator + '|' + Comp.DM_Footprint + '|' +
                               Comp.DM_Comment));
            if Pos('@', Id) > 0 then Continue;
            for J := 0 to Comp.DM_PinCount - 1 do
                Pins.Add(EcoQuote(Comp.DM_PhysicalDesignator + '|' + Comp.DM_Pins(J).DM_PinNumber + '|' +
                                  Comp.DM_Pins(J).DM_FlattenedNetName));
            // Which pads each pin goes to, '(1:2),(G:3, 4)': the pin map of
            // the current footprint model (the PCBLIB one, not a sim model)
            Impl := Comp.DM_CurrentImplementation('PCBLIB');
            if Impl <> nil then
                if Impl.DM_PortMap <> '' then
                    PinMaps.Add(EcoQuote(Comp.DM_PhysicalDesignator + '|' + Impl.DM_PortMap));
        end;
        for I := 0 to Flat.DM_ComponentClassCount - 1 do
        begin
            Members := '';
            for J := 0 to Flat.DM_ComponentClasses(I).DM_MemberCount - 1 do
            begin
                if J > 0 then Members := Members + ',';
                Members := Members + Flat.DM_ComponentClasses(I).DM_Members(J);
            end;
            Classes.Add(EcoQuote(Flat.DM_ComponentClasses(I).DM_Name + '|' +
                                 Flat.DM_ComponentClasses(I).DM_OwnerDocumentName + '|' + Members));
        end;
        for I := 0 to Flat.DM_RoomCount - 1 do
            Rooms.Add(EcoQuote(Flat.DM_Rooms(I).DM_RoomName + '|' + Flat.DM_Rooms(I).DM_LongDescriptorString));
        for I := 0 to Flat.DM_NetClassCount - 1 do
        begin
            Members := '';
            for J := 0 to Flat.DM_NetClasses(I).DM_MemberCount - 1 do
            begin
                if J > 0 then Members := Members + ',';
                Members := Members + Flat.DM_NetClasses(I).DM_Members(J);
            end;
            NetClasses.Add(EcoQuote(Flat.DM_NetClasses(I).DM_Name + '|' + Members));
        end;
        AddJSONProperty(Props, 'project_path', Project.DM_ProjectFullPath);
        if Project.DM_PrimaryImplementationDocument <> nil then
            AddJSONProperty(Props, 'pcb_path', Project.DM_PrimaryImplementationDocument.DM_FullPath)
        else
            AddJSONProperty(Props, 'pcb_path', '');
        AddProjectSheetStatus(Project, Props);
        Props.Add(BuildJSONArray(Comps, 'components'));
        Props.Add(BuildJSONArray(Pins, 'pins'));
        Props.Add(BuildJSONArray(Classes, 'component_classes'));
        Props.Add(BuildJSONArray(Rooms, 'rooms'));
        Props.Add(BuildJSONArray(NetClasses, 'net_classes'));
        Props.Add(BuildJSONArray(PinMaps, 'pin_maps'));
        Result := BuildJSONObject(Props);
    finally
        Comps.Free;
        Pins.Free;
        Classes.Free;
        Rooms.Free;
        NetClasses.Free;
        Props.Free;
        PinMaps.Free;
    end;
end;

// Board side, read without bringing the board to the front: components
// (source unique id|designator|footprint|comment), pads (designator|pad|net),
// component and net classes (name|members joined by ','; the built-in
// classes such as All Components are left out) and rooms (name|scope).
function GetEcoTarget(BoardPath: String): String;
var
    Board   : IPCB_Board;
    It      : IPCB_BoardIterator;
    Obj     : IPCB_Primitive;
    Comp    : IPCB_Component;
    Pad     : IPCB_Pad;
    Cls     : IPCB_ObjectClass;
    Rule    : IPCB_Rule;
    I       : Integer;
    NetName, Members : String;
    Opened  : IServerDocument;
    BoardDoc : IServerDocument;
    AllComps, AllNets : TInterfaceList;
    Comps, Pads, CompClasses, NetClasses, Rooms, Props : TStringList;
begin
    // A board this opened is closed again at the end, so a preview leaves
    // the workspace as it found it. An open board is found by its path
    // compared normalised (case, separators, '..'), as FindOpenDocument
    // does, and is never closed: an exact lookup could miss a board whose
    // path is written differently, and the user's board would be closed
    Opened := nil;
    Board := nil;
    BoardDoc := FindOpenDocument(NormalizePath(BoardPath));
    if BoardDoc = nil then
    begin
        if not FileExists(BoardPath) then
        begin
            Result := 'ERROR: Board not found: ' + BoardPath;
            Exit;
        end;
        Opened := Client.OpenDocument('PCB', NormalizePath(BoardPath));
        BoardDoc := Opened;
    end;
    // PCBServer is nil until a board has been opened this session
    if (BoardDoc <> nil) and (PCBServer <> nil) then
        Board := PCBServer.GetPCBBoardByPath(BoardDoc.FileName);
    if Board = nil then
    begin
        if Opened <> nil then
        begin
            Client.CloseDocument(Opened);
            Result := 'ERROR: Could not open the board ' + BoardPath;
        end
        else if BoardDoc <> nil then
            Result := 'ERROR: The board ' + BoardPath + ' is open but could not be read; bring it to the front once'
        else
            Result := 'ERROR: Could not open the board ' + BoardPath;
        Exit;
    end;
    AllComps := TInterfaceList.Create;
    AllNets := TInterfaceList.Create;
    Comps := TStringList.Create;
    Pads := TStringList.Create;
    CompClasses := TStringList.Create;
    NetClasses := TStringList.Create;
    Rooms := TStringList.Create;
    Props := TStringList.Create;
    try
        It := Board.BoardIterator_Create;
        It.AddFilter_ObjectSet(MkSet(eComponentObject, ePadObject, eNetObject, eClassObject, eRuleObject));
        It.AddFilter_LayerSet(AllLayers);
        It.AddFilter_Method(eProcessAll);
        Obj := It.FirstPCBObject;
        while Obj <> nil do
        begin
            if Obj.ObjectId = eComponentObject then
            begin
                Comp := Obj;
                AllComps.Add(Comp);
                Comps.Add(EcoQuote(Comp.SourceUniqueId + '|' + Comp.Name.Text + '|' + Comp.Pattern + '|' +
                                   Comp.Comment.Text));
            end
            else if Obj.ObjectId = eNetObject then
                AllNets.Add(Obj)
            else if Obj.ObjectId = ePadObject then
            begin
                Pad := Obj;
                if Pad.Component <> nil then
                begin
                    NetName := '';
                    if Pad.Net <> nil then NetName := Pad.Net.Name;
                    Pads.Add(EcoQuote(Pad.Component.Name.Text + '|' + Pad.Name + '|' + NetName));
                end;
            end
            else if Obj.ObjectId = eRuleObject then
            begin
                Rule := Obj;
                if Rule.RuleKind = eRule_ConfinementConstraint then
                    Rooms.Add(EcoQuote(Rule.Name + '|' + Rule.Scope1Expression));
            end;
            Obj := It.NextPCBObject;
        end;
        Board.BoardIterator_Destroy(It);

        It := Board.BoardIterator_Create;
        It.AddFilter_ObjectSet(MkSet(eClassObject));
        It.AddFilter_LayerSet(AllLayers);
        It.AddFilter_Method(eProcessAll);
        Cls := It.FirstPCBObject;
        while Cls <> nil do
        begin
            if not Cls.SuperClass then
            begin
                Members := '';
                if Cls.MemberKind = eClassMemberKind_Component then
                begin
                    for I := 0 to AllComps.Count - 1 do
                        if Cls.IsMember(AllComps[I]) then
                        begin
                            if Members <> '' then Members := Members + ',';
                            Comp := AllComps[I];
                            Members := Members + Comp.Name.Text;
                        end;
                    CompClasses.Add(EcoQuote(Cls.Name + '|' + Members));
                end
                else if Cls.MemberKind = eClassMemberKind_Net then
                begin
                    for I := 0 to AllNets.Count - 1 do
                        if Cls.IsMember(AllNets[I]) then
                        begin
                            if Members <> '' then Members := Members + ',';
                            Obj := AllNets[I];
                            Members := Members + Obj.Name;
                        end;
                    NetClasses.Add(EcoQuote(Cls.Name + '|' + Members));
                end;
            end;
            Cls := It.NextPCBObject;
        end;
        Board.BoardIterator_Destroy(It);

        AddJSONProperty(Props, 'board_path', Board.FileName);
        Props.Add(BuildJSONArray(Comps, 'components'));
        Props.Add(BuildJSONArray(Pads, 'pads'));
        Props.Add(BuildJSONArray(CompClasses, 'component_classes'));
        Props.Add(BuildJSONArray(NetClasses, 'net_classes'));
        Props.Add(BuildJSONArray(Rooms, 'rooms'));
        Result := BuildJSONObject(Props);
    finally
        // Only the document this call opened; a board that was open stays
        if Opened <> nil then
            Client.CloseDocument(Opened);
        AllComps.Free;
        AllNets.Free;
        Comps.Free;
        Pads.Free;
        CompClasses.Free;
        NetClasses.Free;
        Rooms.Free;
        Props.Free;
    end;
end;

// create_output (edit_outjob): add an output Altium makes with its default
// settings to the OutJob at Path, a scratch file of the server's, save and
// close it. Category and OutputType are the OutputCategory / OutputType of an
// OutJob file; CreateOutputer returns nil for a pair it does not know.
function P15CreateOutput(Path: String; Category: String; OutputType: String; OutputName: String): String;
var
    Doc   : IServerDocument;
    Job   : IWSM_OutputJobDocument;
    Outp  : IOutputer;
begin
    if FindOpenDocument(Path) <> nil then
    begin
        Result := 'ERROR: The scratch OutJob is open already: ' + Path;
        Exit;
    end;
    Doc := Client.OpenDocument('OUTPUTJOB', Path);
    if Doc = nil then
    begin
        Result := 'ERROR: Altium could not open the OutJob ' + Path;
        Exit;
    end;
    try
        Outp := nil;
        Job := GetWorkspace.DM_GetOutputJobDocumentByPath(Path);
        if Job <> nil then
            Outp := Job.CreateOutputer(Category, OutputType, OutputName);
        if Job = nil then
            Result := 'ERROR: Altium gives no OutJob document for ' + Path
        else if Outp = nil then
            Result := 'ERROR: Altium has no output "' + OutputType + '" in category "' + Category + '" here'
        else if not P1SaveDocument(Doc) then
            Result := 'ERROR: Altium could not save the OutJob ' + Path
        else
            Result := '{"success": true}';
    finally
        Client.CloseDocument(Doc);
    end;
end;
