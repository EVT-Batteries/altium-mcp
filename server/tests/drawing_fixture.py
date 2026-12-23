"""Synthetic Draftsman drawing for the tests of the table, document, note and
callout operations: element names and order are those of Altium's
DataSerialization.V1 contracts, the contents are made up.
"""

from pathlib import Path

import harness_drawing as hd

NS = (
    'xmlns="http://schemas.datacontract.org/2004/07/Altium.Designer.PcbDrawing.'
    'DataSerialization.V1" xmlns:i="http://www.w3.org/2001/XMLSchema-instance"'
)
HEAD = "<Anchor>Top Left</Anchor><OriginatedFromTemplate>false</OriginatedFromTemplate>"
PLACE = "<Location><X>{x}</X><Y>{y}</Y></Location>"
SIZE = "<Size><Height>50</Height><Width>90</Width></Size>"


def column(number, name, order, visible=True, caption=None, sort=0, width=0):
    return (
        f"<DataTableColumnData><Caption>{caption or name}</Caption>"
        f"<ColumnType>{number}</ColumnType><HorizontalAlignment>1</HorizontalAlignment>"
        f"<Name>{name}</Name><Order>{order}</Order><SortIndex>{sort}</SortIndex>"
        f"<Visible>{str(visible).lower()}</Visible><Width>{width}</Width>"
        "</DataTableColumnData>"
    )


CONNECTION_COLUMNS = (
    column(0, "Pin", 0, sort=1)
    + column(3, "Color", 1)
    + column(5, "Length", 2)
    + column(7, "Crimp", 3, visible=False)
    + column(4, "Finish", 4, visible=False)
)


def connection_table(item_id, columns=CONNECTION_COLUMNS, options=True, x=100, y=100):
    """options False: an older file, without the keys Altium added later."""
    mode = "<DisplayMode>0</DisplayMode>" if options else ""
    units = "<Units>0</Units><UseDocumentUnits>true</UseDocumentUnits><ValuePrecision>-1</ValuePrecision>"
    return (
        f'<Item i:type="ConnectionTableData"><Id>{item_id}</Id>{HEAD}<ElementItems/>'
        "<BoardSourceName>C:\\h\\H.LdrDoc</BoardSourceName>"
        "<CaptionUseDocumentFont>true</CaptionUseDocumentFont>"
        f"<Columns><Items>{columns}</Items></Columns><Component>P1</Component>{mode}"
        f"<HorizontalAlignment>0</HorizontalAlignment>{PLACE.format(x=x, y=y)}{SIZE}"
        f"{units if options else ''}<VerticalAlignment>0</VerticalAlignment></Item>"
    )


def wiring_list(item_id, x=300, y=100, limit="false"):
    columns = column(0, "Designator", 0) + column(1, "From", 1) + column(2, "To", 2)
    return (
        f'<Item i:type="WiringListData"><Id>{item_id}</Id>{HEAD}<ElementItems/>'
        "<BoardSourceName>C:\\h\\H.LdrDoc</BoardSourceName>"
        f"<Columns><Items>{columns}</Items></Columns><CurrentPage>1</CurrentPage>"
        f"<LimitPageHeight>{limit}</LimitPageHeight>{PLACE.format(x=x, y=y)}"
        "<MaxPageHeight>960</MaxPageHeight><ShowEmptyLines>false</ShowEmptyLines>"
        f"{SIZE}<Units>0</Units><UseDocumentUnits>true</UseDocumentUnits>"
        "<ValuePrecision>-1</ValuePrecision></Item>"
    )


def bom_column(index, name, order=None, width=96):
    sort = '<Order i:nil="true"/>' if order is None else f"<Order>{order}</Order>"
    return (
        f"<BomColumnInfo><Align>Center</Align><DataType>0</DataType><Id>{index}</Id>"
        f"<Name>{name}</Name>{sort}<SourcePattern>{{{name}}}</SourcePattern>"
        f"<Width>{width}</Width></BomColumnInfo>"
    )


def bom_table(item_id, group=0, page=1, height=200, limit="false", x=500, y=100, v2=True, mode="Base"):
    twin = "<ShowNotFittedV2>0</ShowNotFittedV2>" if v2 else ""
    return (
        f'<Item i:type="BillOfMaterialsView"><Id>{item_id}</Id>{HEAD}<ElementItems/>'
        "<BoardSourceName>C:\\h\\H.LdrDoc</BoardSourceName>"
        f"<CurrentPage>{page}</CurrentPage><CurrentVariation><SelectionType>AllVariants"
        "</SelectionType><SelectionTypeV2>0</SelectionTypeV2><Variant>Document</Variant>"
        "</CurrentVariation><DataSourceKind>Project</DataSourceKind>"
        "<DataSourceKindV2>1</DataSourceKindV2>"
        f"<LimitPageHeight>{limit}</LimitPageHeight>{PLACE.format(x=x, y=y)}"
        f"<MaxPageHeight>{height}</MaxPageHeight><PageGroupId>{group}</PageGroupId>"
        f"<ShowEmptyLines>false</ShowEmptyLines><ShowNotFitted>false</ShowNotFitted>{twin}"
        f"<ShowedColumns>{bom_column(0, 'Line #')}{bom_column(1, 'Designator')}"
        f"</ShowedColumns>{SIZE}<Units>Metric</Units><UnitsV2>0</UnitsV2>"
        "<UseDocumentUnits>true</UseDocumentUnits><ValuePrecision>-1</ValuePrecision>"
        f"<ViewMode>{mode}</ViewMode></Item>"
    )


def component_view(item_id, designator="P1", x=100, y=600):
    return (
        f'<Item i:type="HarnessComponentViewData"><Id>{item_id}</Id>{HEAD}<ElementItems/>'
        "<BoardSourceName>C:\\h\\H.LdrDoc</BoardSourceName><CustomScale>1</CustomScale>"
        f"{PLACE.format(x=x, y=y)}<Scale><Denominator>1</Denominator><Numenator>1"
        "</Numenator></Scale><Size><Height>0</Height><Width>0</Width></Size>"
        "<Title>V</Title><UseCustomScale>false</UseCustomScale>"
        f"<Designator>{designator}</Designator><ViewSide>0</ViewSide></Item>"
    )


def note_element(ident, text, border=0):
    name = ("None", "Square", "Circle", "Triangle", "Underline", "Box", "Oblong")[border]
    return (
        f"<NoteElement><BorderStyle>{name}</BorderStyle><BorderStyleV2>{border}"
        f"</BorderStyleV2><FirstLineIndent>3</FirstLineIndent><Id>{ident}</Id>"
        f"<Postfix>)</Postfix><Text>{text}</Text></NoteElement>"
    )


def note(item_id, elements, x=700, y=600):
    """As Altium stores a note: its top-left corner in StartPoint, no Location and
    no height (x None: without its position)."""
    place = "" if x is None else f"<StartPoint><X>{x}</X><Y>{y}</Y></StartPoint>"
    return (
        f'<Item i:type="Note"><Id>{item_id}</Id>{HEAD}<ElementItems/><Elements>{"".join(elements)}'
        f"</Elements><HorizontalSpacing>3</HorizontalSpacing>{place}<Title>NOTES</Title>"
        "<VerticalSpacing>3</VerticalSpacing><Width>300</Width></Item>"
    )


def text_item(item_id, text, template=False, x=1000, y=900):
    return (
        f'<Item i:type="Text"><Id>{item_id}</Id><Anchor>Top Left</Anchor>'
        f"<OriginatedFromTemplate>{str(template).lower()}</OriginatedFromTemplate>"
        f"<Rect><Height>20</Height><Width>50</Width><X>{x}</X><Y>{y}</Y></Rect>"
        f"<Text>{text}</Text></Item>"
    )


def _bom_value(kind, number, value, parameter=""):
    return (
        f"<Pair><m_Item1><BomColumnType>{kind}</BomColumnType><BomColumnTypeV2>{number}"
        f"</BomColumnTypeV2><DataType>0</DataType><SchematicParameter>{parameter}"
        f"</SchematicParameter></m_Item1><m_Item2>{value}</m_Item2></Pair>"
    )


def bom_set(mode="Base", not_fitted=0, designators=("P1", "W1"), lines=None):
    """One stored BOM: the rows a table with these options prints. lines: the
    rows' line numbers, as with a BOM document in the project ("" before they
    are set); None: rows without the column."""
    rows = "".join(
        f"<BomGroup><Components><BoardComponent><Designator>{d}</Designator>"
        "</BoardComponent></Components><NamedParameters><DisplayValues>"
        + _bom_value("Designator", 2, d)
        + _bom_value("Parameters", 31, "PN-1", "Part Number")
        + _bom_value("SourceLibReference", 18, "LIB-1")
        + ("" if lines is None else _bom_value("Index", 0, lines[i]))
        + "</DisplayValues></NamedParameters></BomGroup>"
        for i, d in enumerate(designators)
    )
    return (
        "<BomDataSet><ColumnsAliases/><CustomColumns/><Options><DataSource>Project"
        "</DataSource><DataSourceV2>1</DataSourceV2><ShowNotFitted>false</ShowNotFitted>"
        f"<ShowNotFittedV2>{not_fitted}</ShowNotFittedV2><Variant/><VariantV2/>"
        f"<ViewMode>{mode}</ViewMode></Options><Rows>{rows}</Rows></BomDataSet>"
    )


PROJECTION = (
    "<ComponentProjectionData><Bound "
    'xmlns:a="http://schemas.datacontract.org/2004/07/System.Windows">'
    "<a:_height>100</a:_height><a:_width>100</a:_width><a:_x>0</a:_x><a:_y>-100</a:_y>"
    "</Bound><Designator>P1</Designator><DrawingLines><L/></DrawingLines>"
    "<ViewSide>Top</ViewSide></ComponentProjectionData>"
)


def parameter(name, value=None, typed=True):
    text = '<Value i:nil="true"/>' if value is None else f"<Value>{value}</Value>"
    version = '<Version i:nil="true"/>' if typed else ""
    return (
        f"<DrawingDocumentParameterData><Name>{name}</Name>{text}{version}"
        "</DrawingDocumentParameterData>"
    )


def document(items, bom_sets=None, parameters="", v2_units=True, older_options=False):
    """A one-page drawing. items: the page's Item elements."""
    wires = (
        "<WireInfo><Designator>W1</Designator><Parameters><P><Name>Finish</Name>"
        "<Value>Tin</Value></P><P><Name>Spool</Name><Value>7</Value></P></Parameters></WireInfo>"
    )
    sets = "".join(bom_sets if bom_sets is not None else [bom_set(), bom_set("Consolidated")])
    twin = "<MeasurementSystemV2>0</MeasurementSystemV2>" if v2_units else ""
    precision = "" if older_options else "<PrimaryNominalPrecision>2</PrimaryNominalPrecision>"
    return (
        f"<Document {NS}><Id>0</Id><ArrowStyles/>"
        f"<BillOfMaterialsInformation><BomData2>{sets}</BomData2></BillOfMaterialsInformation>"
        f"<BoardProjectionInformation><ComponentProjections>{PROJECTION}"
        "</ComponentProjections></BoardProjectionInformation>"
        "<DocumentOptions><AssemblyVariantV2>[No Variations]</AssemblyVariantV2>"
        f"<DecimalSeparator>.</DecimalSeparator>{precision}"
        "<RemoveLeadingZeros>false</RemoveLeadingZeros></DocumentOptions>"
        f"<MeasurementSystem>Metric</MeasurementSystem>{twin}"
        "<Pages><Page><Id>1</Id><Items>" + "".join(items) + "</Items>"
        "<Size><Height>1632</Height><Width>2112</Width></Size>"
        "<TemplateFileName></TemplateFileName></Page></Pages>"
        f"<Parameters>{parameters}</Parameters><ParametersData>"
        f"<PCBParameters>{parameter('DrawnBy', 'A', typed=False)}</PCBParameters>"
        f"<ProjectParameters>{parameter('Customer', 'B', typed=False)}</ProjectParameters>"
        "</ParametersData><SourceDocumentName>C:\\h\\H.LdrDoc</SourceDocumentName>"
        f"<WiringListInformationData><Wires>{wires}</Wires></WiringListInformationData>"
        "</Document>"
    )


def write(folder, xml, name="H.HarDwf"):
    path = Path(folder) / name
    path.write_bytes(hd.encode_stream(xml.encode("utf-8")))
    return path


def only_change(before, after):
    """(removed, inserted): the one stretch in which two texts differ."""
    start = 0
    while start < min(len(before), len(after)) and before[start] == after[start]:
        start += 1
    end = 0
    while (
        end < min(len(before), len(after)) - start
        and before[len(before) - 1 - end] == after[len(after) - 1 - end]
    ):
        end += 1
    return before[start : len(before) - end], after[start : len(after) - end]
