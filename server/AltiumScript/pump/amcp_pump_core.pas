// amcp_pump_core.pas - the resident bridge ("pump"): everything but the form.
//
// Design after salitronic/eda-agent (Apache-2.0): a script stays resident in
// Altium behind a small form, and the server wakes it per request by posting
// WM_COMMAND (BN_CLICKED) for an off-screen button on that form. Our own code;
// nothing copied. How it is started and used: server/bridge_transport.py.
//
// NOT a unit of Altium_API.PrjScr: the server generates a small script project
// [bridge bundle, this unit, AmcpPumpForm.pas + .dfm] in the exchange folder
// and starts it once per Altium session. The launched bundle must never
// contain the pump (it would reference a form a file run does not have).
//
// What a wake does (AmcpPumpServeRequest):
//   * no request.json: a spurious wake, counted, nothing else;
//   * "pump_ping" / "pump_stop": answered here, through the bridge's own
//     WriteResponse (same response.json, same request_id echo);
//   * "pump_crash": a deliberate run-time error, for recovery tests only;
//   * anything else: the bridge's own Run (Altium_API.pas), unchanged: it
//     reads request.json, deletes it (the server's "picked up" signal),
//     writes progress.txt and response.json exactly as a launched bundle does.
//
// Rules (bundle rules, see script_bundle.py):
//   * every routine and global is prefixed Amcp (unique across all units);
//   * routines start at column 0 and end with a column-0 "end;";
//   * no TTimer (each timer event leaks script heap, measured by eda-agent);
//   * no ShowMessage or other modal UI (the server has no hands);
//   * no loop that waits: every call returns to Altium between requests.
//
// This unit comes AFTER the bridge bundle (it calls Run, WriteResponse,
// InitializeFilePaths, JSONLineValue, BuildJSONObject ...) and BEFORE the
// form unit that owns the wake handler.

const
    AMCP_PUMP_VERSION        = '1.0';
    AMCP_PUMP_CONFIG_NAME    = 'pump_config.txt';
    AMCP_PUMP_READY_NAME     = 'pump_ready.json';
    AMCP_PUMP_FORM_CAPTION   = 'altium_mcp_pump';
    AMCP_PUMP_BUTTON_CAPTION = 'altium_mcp_wake';

var
    // From pump_config.txt (written by the server before the start)
    AmcpPumpPlacement    : String;   // shown | offscreen
    AmcpPumpBundleHash   : String;
    AmcpPumpToken        : String;   // makes the window caption unique per start
    // State
    AmcpPumpStartedText  : String;
    AmcpPumpStartTick    : Integer;
    AmcpPumpBusy         : Boolean;
    AmcpPumpWakeMissed   : Boolean;
    AmcpPumpStopped      : Boolean;
    AmcpPumpWakes        : Integer;
    AmcpPumpServed       : Integer;
    AmcpPumpSpurious     : Integer;
    AmcpPumpMissed       : Integer;
    AmcpPumpLastCommand  : String;

// The caption the server looks for: fixed prefix plus this start's token, so a
// hidden copy of the form (Altium creates copies of script-project forms) or a
// form left over from an earlier start is never taken for the live one.
function AmcpPumpCaption(Dummy: Integer): String;
begin
    Result := AMCP_PUMP_FORM_CAPTION;
    if AmcpPumpToken <> '' then
        Result := Result + ' ' + AmcpPumpToken;
end;

// pump_config.txt: key=value lines, parsed by hand (TStringList.Values is one
// of the TStringList members DelphiScript is unreliable with).
procedure AmcpPumpReadConfig(Dummy: Integer);
var
    L       : TStringList;
    I, P    : Integer;
    Key     : String;
    Value   : String;
begin
    AmcpPumpPlacement := 'shown';
    AmcpPumpBundleHash := '';
    AmcpPumpToken := '';
    if not FileExists(ROOT_DIR + AMCP_PUMP_CONFIG_NAME) then Exit;
    L := TStringList.Create;
    try
        L.LoadFromFile(ROOT_DIR + AMCP_PUMP_CONFIG_NAME);
        for I := 0 to L.Count - 1 do
        begin
            P := Pos('=', L[I]);
            if P > 1 then
            begin
                Key := LowerCase(Trim(Copy(L[I], 1, P - 1)));
                Value := Trim(Copy(L[I], P + 1, Length(L[I]) - P));
                if Key = 'placement' then AmcpPumpPlacement := LowerCase(Value)
                else if Key = 'bundle_hash' then AmcpPumpBundleHash := Value
                else if Key = 'token' then AmcpPumpToken := Value;
            end;
        end;
    finally
        L.Free;
    end;
end;

// Reset everything a start owns. Script globals outlive a stopped script
// (eda-agent measured it), so a Busy flag left True by a request that halted
// in the debugger must not survive into the next start.
procedure AmcpPumpInit(Dummy: Integer);
begin
    InitializeFilePaths();
    AmcpPumpReadConfig(0);
    AmcpPumpStartedText := FormatDateTime('yyyy-mm-dd hh:nn:ss', Now);
    AmcpPumpStartTick := GetTickCount;
    AmcpPumpBusy := False;
    AmcpPumpWakeMissed := False;
    AmcpPumpStopped := False;
    AmcpPumpWakes := 0;
    AmcpPumpServed := 0;
    AmcpPumpSpurious := 0;
    AmcpPumpMissed := 0;
    AmcpPumpLastCommand := '';
end;

// The pump's state as one JSON object (ready file and pump_ping answer).
function AmcpPumpStatusJson(Dummy: Integer): String;
var
    Props : TStringList;
begin
    Props := TStringList.Create;
    try
        AddJSONProperty(Props, 'pump', 'altium-mcp');
        AddJSONProperty(Props, 'version', AMCP_PUMP_VERSION);
        AddJSONProperty(Props, 'placement', AmcpPumpPlacement);
        AddJSONProperty(Props, 'bundle_hash', AmcpPumpBundleHash);
        AddJSONProperty(Props, 'token', AmcpPumpToken);
        AddJSONProperty(Props, 'form_caption', AmcpPumpCaption(0));
        AddJSONProperty(Props, 'button_caption', AMCP_PUMP_BUTTON_CAPTION);
        AddJSONProperty(Props, 'started', AmcpPumpStartedText);
        AddJSONInteger(Props, 'uptime_ms', GetTickCount - AmcpPumpStartTick);
        AddJSONInteger(Props, 'wakes', AmcpPumpWakes);
        AddJSONInteger(Props, 'served', AmcpPumpServed);
        AddJSONInteger(Props, 'spurious', AmcpPumpSpurious);
        AddJSONInteger(Props, 'missed', AmcpPumpMissed);
        AddJSONProperty(Props, 'last_command', AmcpPumpLastCommand);
        AddJSONBoolean(Props, 'stopped', AmcpPumpStopped);
        Result := BuildJSONObject(Props);
    finally
        Props.Free;
    end;
end;

// pump_ready.json: the server's proof that a pump of this token is up.
procedure AmcpPumpWriteReady(Dummy: Integer);
var
    L : TStringList;
begin
    L := TStringList.Create;
    try
        L.Text := AmcpPumpStatusJson(0);
        L.SaveToFile(ROOT_DIR + AMCP_PUMP_READY_NAME);
    finally
        L.Free;
    end;
end;

procedure AmcpPumpDeleteReady(Dummy: Integer);
begin
    if FileExists(ROOT_DIR + AMCP_PUMP_READY_NAME) then
        DeleteFile(ROOT_DIR + AMCP_PUMP_READY_NAME);
end;

// The value of "key": on its own line of request.json (the server writes it
// with indent=2, one key per line, as Run expects), JSON-decoded.
function AmcpPumpRequestValue(Lines: TStringList; Key: String): String;
var
    I : Integer;
begin
    Result := '';
    for I := 0 to Lines.Count - 1 do
    begin
        if Pos('"' + Key + '":', Lines[I]) > 0 then
        begin
            Result := JSONLineValue(Lines[I]);
            Break;
        end;
    end;
end;

// Answer a pump_* request through the bridge's own WriteResponse, so the
// response file, its encoding and the request_id echo are the bridge's.
procedure AmcpPumpAnswer(Lines: TStringList; Data: String);
begin
    RequestId := AmcpPumpRequestValue(Lines, 'request_id');
    WriteResponse(True, Data, '');
end;

// One wake. Returns 0 when there was nothing to do, 1 when a request was
// served, 2 when the pump was asked to stop (the form unit then stops it).
function AmcpPumpServeRequest(Dummy: Integer): Integer;
var
    L        : TStringList;
    Cmd      : String;
    Handled  : Boolean;
    Crash    : String;
begin
    Result := 0;
    Handled := False;
    InitializeFilePaths();
    if not FileExists(REQUEST_FILE) then
    begin
        AmcpPumpSpurious := AmcpPumpSpurious + 1;
        Exit;
    end;
    L := TStringList.Create;
    try
        L.LoadFromFile(REQUEST_FILE);
        Cmd := AmcpPumpRequestValue(L, 'command');
        AmcpPumpLastCommand := Cmd;
        if Cmd = 'pump_ping' then
        begin
            DeleteFile(REQUEST_FILE);
            AmcpPumpServed := AmcpPumpServed + 1;
            AmcpPumpAnswer(L, AmcpPumpStatusJson(0));
            Handled := True;
            Result := 1;
        end
        else if Cmd = 'pump_stop' then
        begin
            DeleteFile(REQUEST_FILE);
            AmcpPumpServed := AmcpPumpServed + 1;
            AmcpPumpAnswer(L, AmcpPumpStatusJson(0));
            Handled := True;
            Result := 2;
        end
        else if Cmd = 'pump_crash' then
        begin
            // Recovery tests only: an unknown member is "Undeclared
            // identifier" at run time, which try/except does not catch; the
            // script pauses in Altium's debugger.
            DeleteFile(REQUEST_FILE);
            Crash := Client.AmcpPumpNoSuchMember;
            Handled := True;
            Result := 1;
        end;
    finally
        L.Free;
    end;
    if not Handled then
    begin
        // A bridge command: exactly what the launched bundle runs. A request
        // the server withdrew meanwhile is not there for Run: it exits.
        Run;
        AmcpPumpServed := AmcpPumpServed + 1;
        Result := 1;
    end;
end;

// The whole wake, for the form unit's click handler: re-entrancy guard, one
// extra pass for a wake that came in while a request was running, and the
// stop result. A request that halts in the debugger leaves AmcpPumpBusy True
// (finally does not run then); the next start clears it (AmcpPumpInit).
function AmcpPumpHandleWake(Dummy: Integer): Integer;
var
    R : Integer;
begin
    Result := 0;
    if AmcpPumpStopped then Exit;
    AmcpPumpWakes := AmcpPumpWakes + 1;
    if AmcpPumpBusy then
    begin
        // Altium pumped messages inside a running request (opening a document
        // does) and a second wake arrived: serve it after the current one.
        AmcpPumpMissed := AmcpPumpMissed + 1;
        AmcpPumpWakeMissed := True;
        Exit;
    end;
    AmcpPumpBusy := True;
    try
        AmcpPumpWakeMissed := False;
        R := AmcpPumpServeRequest(0);
        if (R <> 2) and AmcpPumpWakeMissed then
        begin
            AmcpPumpWakeMissed := False;
            R := AmcpPumpServeRequest(0);
        end;
        Result := R;
    finally
        AmcpPumpBusy := False;
    end;
end;
