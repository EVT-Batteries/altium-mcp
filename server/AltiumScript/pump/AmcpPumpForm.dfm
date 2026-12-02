object AmcpPumpForm: TAmcpPumpForm
  Left = 0
  Top = 0
  BorderIcons = [biSystemMenu]
  BorderStyle = bsToolWindow
  Caption = 'altium_mcp_pump_idle'
  ClientHeight = 22
  ClientWidth = 200
  Color = clBtnFace
  Font.Charset = DEFAULT_CHARSET
  Font.Color = clWindowText
  Font.Height = -11
  Font.Name = 'Segoe UI'
  Font.Style = []
  OldCreateOrder = False
  Position = poDesigned
  PixelsPerInch = 96
  TextHeight = 13
  OnClose = AmcpPumpFormClose
  object AmcpPumpLabel: TLabel
    Left = 6
    Top = 4
    Width = 188
    Height = 13
    AutoSize = False
    Caption = 'altium-mcp pump'
  end
  object AmcpWakeButton: TButton
    Left = -100
    Top = -100
    Width = 1
    Height = 1
    Caption = 'altium_mcp_wake'
    TabOrder = 0
    TabStop = False
    OnClick = AmcpWakeButtonClick
  end
end
