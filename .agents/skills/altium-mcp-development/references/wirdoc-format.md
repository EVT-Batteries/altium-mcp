# Altium harness document format notes (.WirDoc / .LdrDoc)

Facts established by reading files Altium Designer 26 wrote, and by round-tripping values through
the API. Read this before treating something odd in a file as a bug.

## Container and records

- OLE compound file; the `FileHeader` stream holds records of `[uint32 length][payload]\0`.
- Each payload is `|KEY=VALUE|KEY=VALUE|...`. Record 0 is the stream header; `OwnerIndex` values
  count from record 1 (index 0 = first record after the header).
- Use `harness_parser.extract_ole_records` (it decodes each field correctly, see below).

| RECORD | API ObjectId | What |
|---|---|---|
| 4 | 22 (eLabel) | text string; with `OwnerIndex` it belongs to a component (e.g. a connector title) |
| 14 | 4 (eRectangle) | rectangle (user graphics, connector frames) |
| 30 | 11 (eImage) | picture |
| 209 | 2 | note (yellow sticky note) |
| 25 | 25 (eNetLabel) | net label - invalid in harness sheets |
| 34 / 41 | eParameter | designator / other parameter; `Name`, `Text`, `OwnerIndex` |
| 106 | 81 | harness connector **or** a cavity component (see ownership) |
| 107 | 82 | harness wire: `LocationCount`, `X1..Xn`/`Y1..Yn`, `EndVertex1/2ConnectedObjectUniqueID`, `DesignItemId`, `SourceLibraryName`, `Color` |
| 108 | 83 | harness splice; `Style=1` = a tap: `Location` is the branch end, the through wire passes 100 mils away along `Orientation`, not at its end or a corner, and is linked only on load |
| 113 | 88 | connector pin: `Location`, `PinLength`, `PinConglomerate & 3` = orientation |
| 117 | 92 | harness shield (rectangle) |
| 118 | 93 | harness twist (rectangle) |
| 119 | 94 | harness no-connect (`Style=1` thick cross) |
| 123 | 98 | harness cable (rectangle) |
| 104 | 79 | the wiring diagram itself (105 / 80: layout drawing); `HarnessLengthUnit` 0 mm (not stored), 1 cm, 2 m, 3 in, 4 ft: display only here, stored lengths are internal units |
| 125 | 101 | associated-parts container owned by a connector, splice or pin |
| 130 | 106 | wire break (cross-sheet connector) |
| 131 | 107 | cavity container owned by a pin (`AssociatedObjectType` = slot) |

## Ownership

- A top-level `106` (no `OwnerIndex`) is a placed connector.
- `106 -> 131 -> 113`: a `106` owned by a `131` is a cavity component (crimp terminal, seal, plug,
  other), the `131` is owned by the pin. `106 -> 125 -> 106/108`: an associated part of a
  connector or splice. These are *not* connectors - counting every `106` as a connector was a bug.
- Each cavity component is written **twice with the same UniqueID**; the second copy carries its
  parameters, each name appearing twice. This is serialization, not duplication: a correct upsert
  keeps it at exactly two.

## Coordinates

- Integer fields are DXP units (1 unit = 10 mils). Each may have a `<key>_Frac` companion in
  1/100000 units: value = `int(key) + int(key_Frac) / 100000`. Either part is omitted when zero.
- The API works in internal coords: `MilsToCoord(10 * dxp)`.

## Text encoding

- Plain fields are written in the ANSI code page (cp1252). A `|` inside a value is written as byte
  `0x8E`.
- Values with non-ASCII characters also get a `%UTF8%<key>` field holding the UTF-8 form; there a
  `|` is written as `U+00A6` (`¦`). Prefer the `%UTF8%` value.
- Decoding a whole record as UTF-8 (falling back to Latin-1) mangles one of the two and makes
  correct values look like mojibake (`200Â°C`). Decode field by field.
- Real mojibake does occur: values that entered Altium through the DbLib ODBC "Access Text
  Driver" are read as ANSI unless the CSV folder's `schema.ini` says `CharacterSet=65001`. In the
  file, such a value shows `Â°` in the *decoded* `%UTF8%` field (UTF-8 bytes `C3 82 C2 B0`).

## Wires and attachments

- Wires registered through the API attach to pins/splices automatically when an end lands exactly
  on the hot end / splice point (`EndVertex*ConnectedObjectUniqueID` set).
- Moving a wire's vertices in place (same endpoints, same order) keeps the attachments and the
  UniqueID; deleting and recreating a wire changes the UniqueID and breaks `.LdrDoc` links.
- A new harness wire comes with Altium's own default parameters; adding a parameter by name
  without looking for an existing one creates a duplicate with possibly conflicting value.

## Placing a connector from a DbLib (verified on Altium 26.7, 2026-12-01)

- `SchObjectFactory(81, eCreate_Default)` (an empty harness component), set `SourceLibraryName`
  (the `.DbLib` name), `DatabaseTableName` and `DesignItemId := 'MCP_TMP_REFRESH'`, register it
  on the sheet, then `PreProcess_Import_FromUser`, `DesignItemId := <part number>`,
  `PostProcess_Import_FromUser`: Altium loads the symbol, harness pins (88), every DB parameter
  and the models, and sets `LibraryIdentifier` (`<db>/<table>`) and `LibIdentifierKind` 2
  (`PlaceNewHarnessConnector`, `add_harness_wiring(new_connectors=...)`). Pins get new UniqueIds.
- Then set `Designator.Text`, `Comment.Text := '=<key column>'` (what Place > Part gives a DbLib
  part; the import leaves the LibRef), `CurrentPartID` for part n of a multi-part connector,
  orientation / `Mirror`, `MoveByXY`.
- **A part number the table lacks opens a modal "Could not find component in available
  libraries." box** in a bridge run, which waits until the 120 s watchdog; check part numbers
  against the DbLib before the import. (The import then leaves `MCP_TMP_REFRESH`.)
- Dead ends: `SchServer.LoadComponentFromLibrary(PN, <.DbLib path>)` returns nil (with a
  `.SchLib` path it returns a plain component 26); `CopyTo` of that into an 81 converts the pins
  to 88 but carries no library link; `LibraryIdentifier`, `LibIdentifierKind`, `UseDBTableName`
  cannot be assigned from a script (runtime error); `CreateAndLoadHarnessComponent` exists only
  on the `SCHInterfaces` side (not callable).

## Copying objects between sheets (verified on Altium 26.7, 2026-10-27)

- A placed harness connector can be copied: `Replicate` → `RegisterSchObjectInContainer` →
  `SCHM_PrimitiveRegistration` (`CopyHarnessObjects`, used by
  `add_harness_wiring(copy_objects=...)`).
- `Replicate` keeps every UniqueId, pins and parameters included; the copy must get new ones
  (`SetState_UniqueId`, 8 random capitals like Altium's own). Check with the UniqueIds of both
  saved files: a correct copy shares none with its source.
- Sheet-owned objects: `Container.ObjectId` = 79 (the wiring diagram). Skip the template (42)
  and document parameters (27); connector pins, cavity parts and parameters travel with their
  connector.
- Copying a whole `.WirDoc` on disk keeps every UniqueId: two such sheets in one project share
  pin ids (wires and layout links get confused). Copy objects instead.

## Harness objects beyond wires (verified on Altium 26.7, 2026-10-21)

ObjectIds come from `SCH.TObjectId` in `System/Altium.SDK.Interfaces.dll` (readable with
`System.Reflection.Metadata`; no decompiler needed). Interfaces and parameter names come from the
same assembly (`SCH.ISch_Harness*`). All of the below was exercised live on scratch copies.

| Feature | ObjectId | File RECORD | How to create from DelphiScript |
|---|---|---|---|
| Cavity seal / plug / other | 81 (part) in a 107 container | 106 in a 131 with `AssociatedObjectType=1/2/3` (crimp = 0, field omitted) | `Pin.AddItem(type, Part)` with `Part := SchObjectFactory(81, 0)`, `Part.DesignItemId := PN`; `Pin.GetCount(type)`, `Pin.GetItem(type, i)` / `GetFirst(type)`, `Pin.SetItem(type, i, Part)` (gives the part a fresh UniqueId), `Pin.RemoveAllOfType(type)`. `Replicate` of a connector shares its cavity and associated part objects with the source: replace them on the copy (`CopyOwnedHarnessParts`). One crimp/seal/plug per pin, any number of "other". Set a `Comment` parameter to the PN (Altium leaves `*`); `ComponentDescription`, `SourceLibraryName`, `DatabaseTableName` persist. |
| Associated part (boot, backshell, wedgelock, heatshrink...) | 81 | 106 in a 125 container owned by the connector (106) or splice (108); pins carry empty 125s | `Owner.AddAssociatedPart(Part)`, `GetAssociatedPartsCount`, `RemoveAllAssociatedParts`, `RemoveAssociatedPart(i)` |
| Twist | 93 | 118 | factory(93), set `Location`/`Corner` to a rectangle crossing the wires, register. Every wire the rectangle crosses **or touches** is linked (`ConnectedWiresUniqueIdsCount/ConnectedWireUniqueId<n>` on the 118; a wire lists its shields under `ConnectedShieldsUniqueIdsCount/ConnectedShieldUniqueId<n>`) - but only on load, see below |
| Shield | 92 | 117 | same as twist; `Style := 1` = "Shield with Connection" (stored `Style=1`). Its pin: middle of the bottom edge `((x1+x2)/2, min y)`; `Orientation := 1/2/3` (stored `Rotation=1/2/3`) moves it to the right/top/left edge. A drain wire ending there is listed under `ConnectedPinWiresUniqueIdsCount/ConnectedPinWireUniqueId<n>` and its `EndVertex<n>ConnectedObjectUniqueID` is the shield's UID |
| Cable | 98 | 123 | same as twist; `Designator.Text`, `Comment.Text`, `DesignItemId`, `SourceLibraryName`, parameters (MPN, ...); it has a default `Description` parameter, which persists. **No** `DatabaseTableName` / `ComponentDescription` (runtime error) |
| Wire break | 106 | 130 (`Text` = wire designator, `IsCrossSheetConnector=T`, `ConnectedObjectUniqueId`) | factory(106), `Location` exactly on a free wire end, register; it takes the wire's designator (on load). Wires with the same designator on different sheets of one project become one connection (compiler checks them: "Mismatched parameters in connected wire segments") |

Other TObjectId values: 84 layout label, 85 layout connection point, 86 bundle, 87 logical signal
(RECORD 112 in multiboard-imported sheets), 89 wire label, 101 associated parts, 104 covering,
107 associated objects (cavity container).

## Layout drawings (.LdrDoc) (verified on Altium 26.7, 2026-10-21)

Read with `harness_layout.parse_ldrdoc`; written by `edit_harness_layout`
(`ExecuteEditHarnessLayout` in `harness_layout.pas`). Open kind `HarnessLayoutDrawing`; open the
harness project first so the drawing has its wiring diagram. Document ObjectId 80.

The layout's copies of the wiring-diagram objects (connectors, pins, wire data, splices,
no-connects, each with `WiringDiagramOriginUniqueId`) carry what they had at the last import:
a wire synced to the library after the import keeps `DesignItemId` empty and `Description` `*`
in the layout (and so in the Draftsman BOM / wiring list) until the next import. Altium's
import (Design > Import Changes From, process `Sch:ImportChangesFromWiringDiagram`,
`WiringLayoutSynchronizer`, 2026-10-29) updates them in place (same UniqueIDs, geometry
untouched); `import_harness_changes` runs it and saves through standalone scripts.

| RECORD | ObjectId | Object | Key fields |
|---|---|---|---|
| 106 (top-level) | 81 | connector | `Location`, `Orientation` (0-3), `IsMirrored`, `WiringDiagramOriginUniqueId`; child 41 `LayoutDrawingSymbolModel<n>` (`IsImageParameter=T`, `Text` = `ViewName=..\|ViewType=ePhysicalView\|ViewSide\|Rotation\|Zoom\|MainModel=True..`) + child 30 image |
| 113 | - | pin | `WiringDiagramOriginUniqueId`, `ConnectedWireUniqueId<n>` |
| 110 | 85 | connection point | `Location`, `Orientation`, `Style` (0 circle, 1 square, 2 insulator), `ShowName` (only read when Altium imports an old drawing; the name shows by the designator's `IsHidden`), `ConnectedBundleUniqueId<n>`; designator = child 34 |
| 111 | 86 | bundle | `LocationCount`, `X<i>`/`Y<i>`, `LineWidth`, `LengthLong`, `DrawnLength`, `IsLengthSetManually`, `ShowBreakSymbol`, `EndVertex1/2ConnectedObjectUniqueID` (CP uids); children 34 designator, 41 Comment, 41 `LengthParameter` (the length text, "58.42mm" on the sheet; `Text` = length in coords; script name `Length`), 41 Description (hidden) |
| 128 | 104 | covering | `Thickness`, `PhysicalStartDistance`, `PhysicalEndDistance`, `PhysicalLength`, `CoveredItemsCount`, `CoveredItemId<i>` (0-based), `DesignItemId`, `SourceLibraryName`; child 34 |
| 109 | 84 | layout label | `Location`, `Text`, `Alignment`, `Orientation`, `ShowOnlyFirstLine`, `DesignItemId`; child 34 |
| 41 + `IsImageParameter=T` | 100 | connector view (image parameter) | child of the connector, `IsHidden=T` when hidden; child 30 = the rendered picture (bitmap in `Storage`); no model path stored (found from the connector's PCBLIB implementation at render time) |
| 115 | 90 | wire data (no geometry) | `Name`, `Comment`, `EndVertex1/2ConnectedObjectUniqueID` (layout pin / splice uids); when not default `LengthType` (0 calculated = routed + `LengthOffset`, 1 user = `UserLength`, 2 MCAD = `LengthLong`), `BundleToGoThroughUniqueId<n>` (manual path) |
| 41 under 110 | - | parameter of a connection point | its own `UniqueID`; an image parameter `LayoutDrawingSymbolModel<n>` with `AssociatedPartUniqueId` is the point's physical model. Altium drops Comment, Description, DefaultNet, HiddenNetName, PinSelectionMemory and PinUniqueId of a point when it loads the drawing |
| 121 | 96 | shield data | `Designator`, `Style` (1 = with connection), `ConnectedWireUniqueId<n>`, `ConnectedPinWireUniqueId<n>` (drain wires); held by a connection point under its own id with 0 pins (`AddConnector`), never assigned by an import |
| 116 / 120 / 122 | - | splice / no-connect / twist | `Designator`, `WiringDiagramOriginUniqueId`, `ConnectedWireUniqueId<n>` (no location) |

Lengths (`LengthLong`, `Physical*`) are internal coords: mm = coord / 10000 x 0.0254. Which objects
a connection point holds is in the zlib-compressed `HarnessConnectionPointConnector` stream
(`read_connection_point_streams`). A wire runs through the bundles between the connection
points of its two ends as Altium's `HarnessBundlesContentCollector` decides (`harness_routing.py`
ports it: a connector's pin is held by the points listing that pin; routes are every simple path
plus one bundle alone for both ends in one point; cables first, then fewest routes, then name;
splice neighbours and twist / shield partners constrain each other; shortest, then document
order). `check_harness_bundles` compares the result with Altium's own bundle content.

Script interfaces are `Rt_Schematic.ISch_Harness*` in `System/Altium.Edp.Interfaces.dll`.
What works: connection point factory(85) + `Location`, `MoveToXY`, `SetState_Style`,
`SetState_ShowName`, `SetState_Orientation`, `AddConnector(uid)` / `RemoveConnector(uid)`
(connector or splice uid, persisted in the stream); bundle factory(86), `VerticesCount`,
`Vertex[i]` (1-based), `SetState_Length(coord)`, `SetState_IsLengthSetManually`,
`SetState_ShowBreakSymbol`, `LineWidth`, `Comment.Text`; covering factory(104),
`AddBundleItem` / `AddConnectionPointItem` / `RemoveAllItems`, then inside `BeginUpdate` /
`EndUpdate` `SetState_PhysicalStartPointDistance` / `...EndPointDistance` / `SetState_Thickness`,
`DesignItemId`, `SourceLibraryName`; label factory(84), `Text`, `SetState_Orientation`,
`SetState_Alignment`, `SetState_ShowOnlyFirstLine`; connector `MoveToXY`, `Orientation`,
`Mirror(Location)`; `RemoveSchObject` for deletes. Designators of all of them via the child
designator (ObjectId 25).

Texts (verified 2026-10-22): an object's texts are its children of ObjectId 25 (designator,
`Name` = `Designator`) and `eParameter` (27: Comment, a bundle's `Length`, a connector's
database parameters, mostly hidden), found by `Name`. `Location :=` (bottom-left corner of the
text) and `IsHidden` inside `SCHM_BeginModify` / `SCHM_EndModify` persist through save and a
close + reopen. An unnamed bundle shows `*` as designator and comment; its length text sits on
its first vertex, so after a fresh draw the lengths pile up on the connection points. A
connector's designator and comment can come in far outside the sheet (J1 at -1694, 2354 after
the import). Sheet font 1 (Times New Roman 10) is about 5 DXP units wide per character and 7
tall.

`Location` is the corner or edge named by the text's `Justification` (0 bottom-left ... 8
top-right, written only when not 0). Mirroring an object flips its texts' `IsMirrored` and
their justification left <-> right (`SchLabel.Mirror`), so a text placed while its owner (or a
mirrored lug on a bundle's connection point) was mirrored can be bottom-right: its location is
then its right end. `IsMirrored` alone does not mirror the glyphs. `edit_harness_layout` sets a
placed text bottom-left unless told otherwise (session 14).

Gotchas found:
- **Bundle ends connect to connection points by position, and only when Altium loads the
  drawing.** A bundle registered by script, or one whose connection point moved, keeps (or lacks)
  its link until the document is reopened; then an end that is not exactly on a connection point
  is disconnected. Moving a connection point does not move bundle vertices. So the tool moves the
  bundle ends itself, saves, closes, reopens and saves (`reloaded`), and reads the links back.
- Set a bundle's designator after registering it: set before, a bundle has been saved
  unconnected with length 0.
- Covering offsets: `PhysicalLength = covered length + start + end`, so a negative offset insets
  the covering from that end and a positive one extends it past the end.
- Moving a connector moves its views and texts but puts its connection point somewhere
  unrelated (joined by a dashed line); the tool places the connection point explicitly (same
  offset, turned with the connector). `Location :=` on a connection point leaves its designator
  behind; `MoveToXY` moves it along. A new connection point's designator starts near the sheet
  origin.
- Splices are held by no connection point after an import: their wires stay unrouted until one
  is assigned.
- `Doc.GetBundleContent(Bundle)` with a typed bundle works (D18, `layout_bundle_content`).
  Covering `SetState_StartPointDistance`, `SetStartPoint`, `VerticesCount`, and
  `CP.Designator` are not usable (no `Rt_` member, 26.7 and 26.12). Schematic objects stored
  with `TStringList.AddObject` cannot be read back (`Objects[i]` pauses the script on 26.7,
  returns nil on 26.12); a `TList` keeps them.
- Not reachable from scripts: wire `LengthOffset`, user lengths and manual paths (wire data has
  only `SetState_Length`), connector view settings (side, zoom, rotation, line view: data fields,
  the parameter `Text` is rewritten from them at every save), and every `SCHInterfaces` method
  (`GetMainPhysicalModel`, `UpdatePhysicalModel`, `AddImageParameter`, `RemovePhysicalModel`:
  runtime error; only `Rt_Schematic.ISch_*` members are callable).

Connector views (2026-10-21, from decompiling `Altium.Sch.DataModel` and
`InteractiveProperties.Providers.Harness.*` with ILSpy, then live):
- A connector draws its main image parameter (`IsMainModel`) unless that is hidden, else its
  symbol. The Properties panel's Symbol / Physical switch only sets `IsHidden` on all of them;
  `edit_harness_layout` does the same (`Item.IsHidden := ...` on the ObjectId 100 children).
- **Never remove an image parameter by script** (`RemoveSchObject`): the connector caches its
  main view (`SchDataHarnessComponent.GetMainPhysicalModel`) and only Altium's own
  `RemovePhysicalModel` or a load from disk resets the cache. The stale cache raised a .NET
  "Object reference not set to an instance of an object" dialog, which also blocks the script
  bridge until the user closes it.
- New physical view: factory(100) + `Name := 'LayoutDrawingSymbolModel1'`, **`IsHidden :=
  True`**, `Conn.AddSchObject`, save. It becomes the main model only when the **project** is
  loaded from disk (`SchDataImporterDocumentV5.UpdatePhysicalModelsAfterImport` promotes the
  first image parameter, hidden or not; closing and reopening just the document does not
  re-import). Then render it with a library update: `DesignItemId := '<other>';
  PreProcess_Import_FromUser; DesignItemId := PN; PostProcess_Import_FromUser` (ends in
  `FootprintRetriever.UpdateModels`, which renders hidden views too), then `IsHidden := False`.
  Side effects as a GUI update from library: the connector's layout pins get new UniqueIDs
  (the connection points keep the old ones, see below), DB parameters refresh.
- **A shown main view without its picture crashes Altium**: `SchHarnessComponent.
  GetState_OwnBoundingRectangle` dereferences the picture when the main view is not hidden
  (.NET "Object reference not set to an instance of an object", in `Altium.Sch.DataModel.dll`,
  also on opening the file once saved that way). It is asked for as soon as the connector's
  pins are held by a connection point with routed wires. The address in the dialog maps to a
  method: offset = address - base address, then the R2R runtime-function table of the DLL (the
  assemblies are ReadyToRun; a ~100-line Python mapper with `pefile` + `dnfile` did it).
- In one script run, edits + project close/reopen + library update raised that error; the tool
  runs the edits, the project reload (`RELOADPROJECT`), the render (`RENDER|uid`) and a final pin
  repair each in a run of its own, and the connector to render holds no pins until then.
- A library update can succeed and still store **no picture**: the part's footprint has no 3D
  model, or Altium still holds an older copy of a library changed on disk (a footprint added
  after Altium loaded the `.PcbLib`; a restart or library refresh fixes it). Showing that view
  raised the error above, and the failed run skipped the pin repair, leaving every wire of the
  connector unrouted. So `RENDER` hides the connector's views before the update and leaves
  them hidden; Python reads the saved file and sends `SHOWVIEW|uid` only for views whose
  picture holds the part (`image.empty` False), then always runs the pin repair. A shown view
  with no picture at all counts as an empty physical view, and `view: "symbol"` hides it.

Connection point pins (2026-10-22): the `HarnessConnectionPointConnector` stream lists, per
connector held, the UniqueIDs of its pins, and Altium maps a wire end (its layout pin UniqueID)
to a connection point only through that list (`HarnessBundlesContentCollector`: connectors by
pin ids, splices by their own uid). An update from the library, and Altium 26.7's own import
from the wiring diagram, leave ids of pins that no longer exist: then no wire is routed, every
bundle shows no content, wire lengths are 0 and the fabrication drawing has no lengths. Script
access: `CP.GetState_Connector(i)` -> `GetState_UniqueId`, `GetState_PinsCount`,
`GetState_PinId(i)`, `AddPin(uid)`, `RemovePin(uid)`; harness pins are ObjectId 88 children of
the connector. `edit_harness_layout` repairs the lists on every run (`SyncConnectionPointPins`).
`Doc.GetBundleContent(Bundle).GetSubLinesContentCount` works once wires are routed, and wire
data `GetState_AutogeneratedLength` / `GetState_TotalLength` are filled after it was asked.

Fabrication drawing (Draftsman `.HarDwf`, `Altium.Designer.PcbDrawing.dll` in the Draftsman
extension): the wiring list's length is the BOM "Length" parameter of the wire, which Altium
makes from the routed total (`HarnessComponentBridgeToLine`: sum of the route's bundle
lengths + offset, or the fixed length) and which ignores a "Length" parameter on the wire.
Fallback when the BOM has no row: `GetState_TotalLength`. So set branch lengths on bundles.

### Altium 26.12 additions (decompiled `FileFormatV5` + a scratch layout saved by 26.12.2, 2026-12-14)

The notes above still hold; 26.12 only adds. Header `MinorVersion`: wiring diagram 12 (was 11),
layout drawing 17 (was 15).

| Record | Field(s) | Meaning |
|---|---|---|
| 115 wire data | `BundlesToGoThroughUniqueIdsCount`, `BundleToGoThroughUniqueId<n>` (1-based) | bundles assigned by hand (Assign Objects to Bundle, 26.9+); also on cable data. Only routes holding all of them are allowed; a wire without its own list takes its cable's (files before minor version 9: non-bundle ids dropped on load) |
| 115 wire data | `SecondaryColor`, `TertiaryColor`, `BorderColor` | wire stripe colours, copied from the wiring diagram on import |
| 128 covering | `HarnessLayoutCoveringType` (0 brush, 1 tubing, 2 corrugated tubing, 3 spiral wrap, 4 tape, 5 braiding), `HarnessLayoutCoveringClosureType` (0 standard, 1 slit, 2 shrinkable), `HarnessLayoutBraidBrush` (0 none, 1-3 black / yellow / red weave) | bytes, 0 not stored. Without a type Altium loads tubing, or braiding for a weave brush; braiding writes a weave brush |
| 41 image parameter (`LayoutDrawingSymbolModel*`) | `Text` keys `RotationAngle` (degrees, any angle), `CavityViewType`, `IsDefinedView` | `RotationAngle` replaces the quarter-turn `Rotation` key (still written; older files fall back to it). The picture is drawn at `RotationAngle` + the connector's orientation |
| 30 image (the rendered picture) | `RotationAngle` | the picture's own turn |
| 109 layout label | `CoveredItemId`, `RotationAngle`, `CoveredBundleDistanceToBundleStart` | the bundle a snapped label follows (26.10+) |
| 117 / 118 / 123 shield / twist / cable (wiring diagram; 124 is the cable of a layout drawing) | `KeepAspect` | stored **inverted**: `T` = free width / height, absent = fixed ratio |
| 145 / 146 (new) | `Location`, `Radius`, `Zoom`; items: `HarnessSegmentItem*`, colours | bundle segment view (child of the bundle) and its wire items |
| 139-144, 147-152 (new) | | cavity library objects, connection table, reference symbols, dynamic symbols, generic components |

Script setters (26.12, verified live): `Covering.SetState_CoveringType(n)`,
`SetState_CoveringClosureType(n)`; view (image parameter, ObjectId 100)
`SetState_RotationAngle(degrees)` turns the stored picture in place, no re-render.

### Draftsman drawings (.HarDwf) (verified on Altium 26.7, 2026-10-29)

- **Update from the layout**: Draftsman stores the BOM, wiring list and connection table data
  it last read (a drawing whose layout wires had no part contains no "5876" at all).
  Tools > Import Changes From <layout> = process `PcbDrawing:UpdateBoard`
  (`DrawingDocumentActions.UpdateBoard` -> `BoardDataRetrievalService.UpdateBoardInformation`:
  clones the old data, clears it, re-reads every board data item; a self-closing progress
  form, no prompt). Stored component projections survive (the failed library lookup keeps
  them); tables keep their top-left corner and grow down / right. `import_harness_changes`
  runs it.

- **Container**: DataContract XML of `DataSerialization.V1.DrawingDocumentData` written through
  K4os `LZ4Stream` (legacy lz4net framing): chunks of `varint flags` (1 compressed, 2 HC),
  `varint raw length`, `varint packed length` (compressed only), LZ4 block; 1 MiB raw per chunk.
  `DataSerializationService.LoadDocument` also loads plain XML (it decompresses only when the
  file does not start with `<Doc`). `harness_drawing.py` reads and writes both; edits splice the
  XML text so the serializer's formatting and namespace prefixes stay. ~18 MB of XML for a
  2 MB file, 17 MB of it the cached BOM (`BillOfMaterialsInformation`), refreshed by Update.
- **Geometry**: 1/96 inch (`MmsToPoints = mm / 25.4 * 96`), origin at the sheet's bottom-left
  corner, y up; a view's `Location` is its bottom-left corner. Items carry `Location` + `Size`
  (views, tables) or `Rect` (texts). Item ids are document-wide; `GetMaxItemId` takes the max of
  page and item ids on load and new items get max + 1, so a copy with max + 1 is safe.
- **Harness component views** (`HarnessComponentViewData`: `Designator`, `ViewSide` int
  Top 0 Bottom 1 Left 2 Right 3 Front 4 Back 5, `Scale` Numenator / Denominator or
  `UseCustomScale` + `CustomScale`) draw `BoardProjectionInformation/ComponentProjections`
  entries (designator, side by name, `DrawingLines` of `DrawingLineData` End/EndZ/Start/StartZ,
  `Bound` as `System.Windows.Rect`). `RetrieveBoardInformationForHarnessComponentView` computes
  one **only when none is stored** for that designator and side:
  `HarnessDataRetrievalService.GetComponentShape` resolves the PCB library with
  `ISCH_HarnessDocumentInterface.GetLocalComponentPCBLibraryPath(SourceLibraryName (the BOM
  parameter), "" (no table name), DesignItemId)` -> `ComponentService.GetComponentDetail` ->
  `LibraryDataReader.GetComponentByDesignItemID` (native) -> first PCBLIB model's `FilePath`;
  the file must exist; then `GetComponentByName(Pattern)` and `SaveModelToFile(.brep)`. On
  failure it keeps the old stored lines (`context.OldData`), so a first failure stores an empty
  entry that blocks every later attempt. With a CSV DbLib whose footprints are found by
  search path (no `Footprint Path` field), every drawing tested had an empty entry. Why,
  isolated live on 26.12 (2026-12-14, `GetLocalComponentPCBLibraryPath` called from DelphiScript
  on the open harness document's server document, `Client.GetDocumentByPath`): with the empty
  table name Draftsman passes, a multi-table CSV DbLib returns '' for every part; with the
  table name the same call returns Altium's extracted footprint (`%TEMP%\~*.pcbcf`). The
  lookup needs the table and Draftsman never gives it, so a `Footprint Path` field cannot help
  and the stored projections stay (untested: a DbLib with one table). The layout
  drawing's physical views do not use this lookup (they store `LibraryPath=*` + `ModelName`).
- **Projection frame** (`ProjectionByOCC.CalculateProjectionParams`, orthographic, visible
  edges only, lines only): dir / up = Top (0,0,1)/(0,1,0), Bottom (0,0,-1)/(0,1,0), Front
  (0,-1,0)/(0,0,1), Back (0,1,0)/(0,0,1), Left (-1,0,0)/(0,0,1), Right (1,0,0)/(0,0,1); view x =
  up x dir, y = up, at the origin - the same frame as build123d
  `project_to_viewport(dir * 1000, up, (0, 0, 0))`. **The view draws stored y downwards**: lines
  stored y-up showed a DTM06-6S Back view upside down, so `set_component_projection` stores -y.
- **Sheets**: a new page takes the highest page or item id + 1, then its template items follow; sheet numbers
  are not stored (Altium prints them from the page order), parts of a table over several sheets store their
  part number. `PcbDrawing:AddSheet` (parameters empty, the drawing shown) writes the same page after the
  current one, without a dialog (live 2026-12-23); `RemoveCurrentSheet` refuses the last one.
- **Callout on a layout view**: layout picture 96 units per 1000 mil, y down; the snap is
  `GI|<name>|Point: x, y`, designation 10 (connection point), 11 (line, picture side), 0 (outline, free
  point). Altium deletes the callout at Import Changes when its object is gone.
- Draftsman document kind `HarnessDrawing`; process commands `PcbDrawing:ViewFit`,
  `FitSheet`, `UpdateBoard` (no page navigation command; `ViewFit` shows all sheets stacked,
  `FitSheet` fits the one under the view centre; `DraftsmanServer` locates pages on screen).
- Fixed wire length: `SetState_Length(coord)` on the wire data object (ObjectId 90, iterable
  from the document) sets length type MCAD; `SetState_Length(0)` returns it to calculated.
  `GetState_AutogeneratedLength` reads 0 from a script, so routed lengths are computed in Python.

Gotchas found:
- **Links to twists/shields/cables/wire breaks are computed only when Altium loads the
  document** (2026-10-21). Objects registered by script - and wires added under existing ones -
  show 0 links in memory and in the saved file, whatever the order of registration, until the
  document is closed and opened again (no API call found that recomputes them; moving the object
  does not). `add_harness_wiring` therefore saves, closes (`WorkspaceManager:CloseObject`),
  reopens and saves again after such a change (`relinked` in its result), also for sheets of an
  open project. There are no setters for the links.
- `Internal_GetState_*` methods and the `ShieldPinLocation` property are not callable from
  DelphiScript (runtime error); use the property form (`Style`, `Orientation`) or `GetState_*`
  methods (`GetState_ShieldPinLocation()` is an `Rt_` member; `harness_parser.shield_pin`
  computes the same point as Altium's `GetShieldPinLocation`).
- Twists and shields have no `Designator` property in DelphiScript (reading `Obj.Designator`
  crashes); their designator is a child object (ObjectId 25, RECORD 34) found with
  `Obj.SchIterator_Create` + `AddFilter_ObjectSet(MkSet(25))`, and setting its `Text` persists.
  Cables do have the property.
- One cable, twist or shield can be drawn as several objects of the same designator (24.2+,
  `another`; only these three kinds may share one, `DuplicateDesignatorCheck`). Altium joins them by
  that name: one BOM line, with part, comment and component type of one object (of a shield the lowest
  UniqueID) and the parameters of all, one value each. Nothing checks that they agree. A script finds
  one by its UniqueID.
- Twists and shields have no `Comment` property either, twists no component type.
- Twists copied/pasted in the GUI keep the copied twist's links (`ConnectedWireUniqueId<n>` of the
  source) until the sheet is reloaded - another reason to relink after edits.
- A cavity part replaced by a script loses the parameters the database does not supply; the sync
  carries non-empty ones over to the new part. `StripLength` and `PullOffLength` (integers in
  internal units, 1 mil = 10000; empty as `*`) sit on the crimp, or on the pin (113) while the
  cavity has none, where Draftsman reads them only then. `AddCavityPart` moves them between the
  two; Altium itself drops them when a crimp is removed.
- Altium normalises a rectangle's corners (Location = min, Corner = max) when it saves.
- The sandbox's provided `List1` breaks scripts here; create your own `TStringList` (and use
  `.Strings[i]`; `GetFieldFromPipeString` and other production helpers are not in the sandbox).
- **Altium drops a `Description` parameter on cavity parts at every save** (plain open + save
  removes them). Store the text in the part's component description instead of a parameter.
