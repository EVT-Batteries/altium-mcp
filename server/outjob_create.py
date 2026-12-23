"""The output types an OutJob can hold, for creating one from scratch.

Altium's CreateOutputer takes the category and the type as an OutJob file has
them (OutputCategory{n}, OutputType{n}) and makes nothing for a pair it does
not know.
"""
import difflib
from typing import Tuple

# TOutputCategory, as Altium writes it
CATEGORIES = ("Netlist", "Simulator", "Documentation", "Assembly", "Fabrication", "Report", "Other",
              "Validation", "Export", "PostProcess")

# As Altium_API.PrjScr lists them (an OutJob part Altium wrote);
# BOM_ReportManufacturing from the OutJobs that hold one
_BY_CATEGORY = {
    "Netlist": (
        "CadnetixNetlist", "CalayNetlist", "EDIF", "EESofNetlist", "IntergraphNetlist",
        "MentorBoardStationNetlist", "MultiWire", "OrCadPCB2Netlist", "PADSNetlist", "Pcad",
        "PCADNetlist", "PCADnltNetlist", "Protel2Netlist", "ProtelNetlist", "RacalNetlist",
        "RINFNetlist", "SciCardsNetlist", "TangoNetlist", "TelesisNetlist", "WireListNetlist",
        "XSpiceNetlist",
    ),
    "Simulator": (
        "AdvSimNetlist",
    ),
    "Documentation": (
        "Composite", "Harness Layout Drawing Print", "Harness Wiring Diagram Print", "PCB 3D Print",
        "PCB 3D Video", "PCB Print", "PCBDrawing", "PCBLIB Print", "PDF3D", "PDF3D MBA",
        "Report Print", "Schematic Print", "SimView Print",
    ),
    "Assembly": (
        "Assembly", "Pick Place", "Test Points For Assembly",
    ),
    "Fabrication": (
        "Board Stack Report", "CompositeDrill", "Drill", "Final", "Gerber", "Gerber X2", "IPC2581",
        "Mask", "NC Drill", "ODB", "Plane", "Test Points",
    ),
    "Report": (
        "BOM_PartType", "BOM_ReportCompare", "BOM_ReportManufacturing", "ComponentCrossReference",
        "Export Comments", "Project History", "ReportHierarchy", "Script", "SimpleBOM",
        "SinglePinNetReporter",
    ),
    "Other": (
        "Text Print",
    ),
    "Validation": (
        "BOM_Violations", "Component states check", "Configuration compliance", "Design Rules Check",
        "Differences Report", "Electrical Rules Check", "Footprint Comparison Report",
    ),
    "Export": (
        "AutoCAD dwg/dxf PCB", "AutoCAD dwg/dxf Schematic", "ExportIDF", "ExportPARASOLID",
        "ExportSTEP", "ExportVRML", "MBAExportPARASOLID", "MBAExportSTEP", "Save As/Export PCB",
        "Save As/Export Schematic", "Specctra Design PCB", "Web ReviewOutputName",
    ),
    "PostProcess": (
        "Copy Files",
    ),
}
TYPES = {type_: category for category, types in _BY_CATEGORY.items() for type_ in types}


def resolve(type_: str, category: str = "") -> Tuple[str, str]:
    """(type, category) spelled as Altium does. A type not in the table needs
    its category; ValueError otherwise, with the closest names."""
    known = next((t for t in TYPES if t.lower() == type_.lower()), None)
    if category:
        found = next((c for c in CATEGORIES if c.lower() == category.lower()), None)
        if found is None:
            raise ValueError(f"unknown category {category!r}; there are: {', '.join(CATEGORIES)}")
        if known and TYPES[known] != found:
            raise ValueError(f"{known!r} is a {TYPES[known]} output, not {found}")
        return known or type_, found
    if known is None:
        lower = {t.lower(): t for t in TYPES}
        close = [lower[m] for m in difflib.get_close_matches(type_.lower(), lower, n=4, cutoff=0.5)]
        hint = f"close: {', '.join(close)}" if close else f"known: {', '.join(sorted(TYPES))}"
        raise ValueError(f"unknown output type {type_!r} ({hint}); for one Altium has that is not "
                         "listed here, give its category too")
    return known, TYPES[known]
