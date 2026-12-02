// AmcpPumpForm.pas - the resident bridge ("pump"): the form unit.
//
// Design after salitronic/eda-agent (Apache-2.0, scripts/altium/StatusForm.pas
// + .dfm: an off-screen TButton whose OnClick runs the dispatcher, woken by
// WM_COMMAND/BN_CLICKED). Our own code.
//
// The form (AmcpPumpForm.dfm) holds a 1x1 button outside its client area.
// The server writes request.json and posts WM_COMMAND (BN_CLICKED, lParam =
// the button's window) to the form; VCL turns that into the button's OnClick,
// AmcpWakeButtonClick, which serves the request and returns to Altium.
//
// The click handler MUST be defined in this unit, the unit that owns the
// .dfm: Altium binds a form's event handlers only within the form's own unit,
// and a handler elsewhere never fires, silently (eda-agent, measured).
// Everything else it calls lives in earlier units (amcp_pump_core.pas, the
// bridge bundle).
//
// Start (one launch per Altium session, by the server):
//   X2.EXE -RScriptingSystem:RunScript(ProjectName=<pump project>|
//       ProcName=AmcpPumpForm.pas>AmcpPumpStart)
// The procedure shows the form, writes pump_ready.json and RETURNS: the form
// keeps the script alive, nothing loops (a resident loop hung Altium on exit,
// eda-agent). The server then hides the window (ShowWindow SW_HIDE, behind
// VCL's back): a form that is never shown has no window to post to.

// Where the form goes: shown (small tool window at the bottom right of the
// screen) or offscreen (shown, far outside every monitor).
procedure AmcpPumpPlaceForm(Dummy: Integer);
var
    L, T : Integer;
begin
    if AmcpPumpPlacement = 'offscreen' then
    begin
        AmcpPumpForm.Left := -20000;
        AmcpPumpForm.Top := -20000;
    end
    else
    begin
        // Screen.Width/Height only: a member DelphiScript lacks stops the
        // start (try/except does not catch it).
        L := Screen.Width - AmcpPumpForm.Width - 24;
        T := Screen.Height - AmcpPumpForm.Height - 72;
        if L < 0 then L := 0;
        if T < 0 then T := 0;
        AmcpPumpForm.Left := L;
        AmcpPumpForm.Top := T;
    end;
end;

procedure AmcpPumpShowState(Dummy: Integer);
begin
    AmcpPumpLabel.Caption := 'altium-mcp pump: ' + IntToStr(AmcpPumpServed) + ' served';
end;

// Stop: no more requests, no ready file, form hidden. The form is NOT freed:
// it is the project's auto-created form (freeing it from inside its own
// button's click would also free the code that is running). A later start
// shows it again.
procedure AmcpPumpStopForm(Dummy: Integer);
begin
    AmcpPumpStopped := True;
    AmcpPumpDeleteReady(0);
    AmcpPumpForm.Hide;
end;

// The wake. Bound by name in AmcpPumpForm.dfm (OnClick = AmcpWakeButtonClick).
procedure AmcpWakeButtonClick(Sender: TObject);
begin
    if AmcpPumpHandleWake(0) = 2 then
        AmcpPumpStopForm(0)
    else
        AmcpPumpShowState(0);
end;

// The user closed the pump window (its X button): treat it as a stop, so the
// server finds no ready file instead of posting to a closed form.
procedure AmcpPumpFormClose(Sender: TObject; var Action: TCloseAction);
begin
    AmcpPumpStopped := True;
    AmcpPumpDeleteReady(0);
end;

// Entry point (parameterless: it is what RunScript names).
procedure AmcpPumpStart;
begin
    AmcpPumpInit(0);
    AmcpPumpForm.Caption := AmcpPumpCaption(0);
    AmcpWakeButton.Caption := AMCP_PUMP_BUTTON_CAPTION;
    AmcpPumpPlaceForm(0);
    if not AmcpPumpForm.Visible then
        AmcpPumpForm.Show;
    AmcpPumpShowState(0);
    AmcpPumpWriteReady(0);
end;

// Manual stop from Altium's Run Script dialog (File > Run Script).
procedure AmcpPumpStop;
begin
    AmcpPumpStopForm(0);
end;
