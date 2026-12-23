"""Creating and editing Altium .OutJob files.

An OutJob is INI text. Outputs are numbered n and containers ("output media")
numbered m inside [OutputGroup1]; OutputEnabled{n}_OutputMedium{m} is the
output's position in the container (0: not in it). Each container's folder and
file settings are the keys ending in m in [PublishSettings] and
[GeneratedFilesSettings]. Removing an output or container renumbers the ones
after it.

The file is edited line by line, so everything not changed stays exactly as
Altium wrote it (configparser would lowercase keys and reorder lines). Altium
reads and writes a file without a byte order mark in the system's ANSI code page
(IniFileReader: StreamReader with EncodingACP), and so does this module; one
with a mark stays UTF-8. UTF-8 bytes in a file without a mark are ANSI text to
Altium, so they are read as that and written back unchanged. An
output's configuration is board specific and long, so it is never written from
nothing here: an output is copied from another OutJob, or Altium creates it
(create_output, outjob_create) and its keys are copied from the file Altium saved.
"""
import codecs
import copy
import os
import re
from pathlib import Path
from typing import List, Optional, Tuple

import outjob_create

GROUP, PUBLISH, GENERATED = "OutputGroup1", "PublishSettings", "GeneratedFilesSettings"

# The keys of one output: OutputType3, OutputEnabled3_OutputMedium2, Configuration3_Item1, ...
_OUTPUT_KEY = re.compile(r"^(OutputType|OutputName|OutputCategory|OutputDocumentPath|OutputVariantName"
                         r"|OutputDefault|PageOptions|PcbPrintPreferences|OutputEnabled|Configuration)"
                         r"(\d+)(_.*)?$")
_MEDIUM_KEY = re.compile(r"^OutputMedium(\d+)(_.*)?$")
_ENABLED_IN = re.compile(r"^OutputEnabled(\d+)_OutputMedium(\d+)$")
_NUMBERED = re.compile(r"^(\D+)(\d+)$")

CONTAINER_TYPES = {"generated_files": "GeneratedFiles", "pdf": "Publish"}

# The key values, as Altium's exporter writes them (TOutputJobVariantScope,
# TPublishMethod, CPDFAComplianceStrings, OutputFolderSelectorToStr,
# BomReportMode, ActiveBomViewMode)
VARIANT_SCOPES = {"0": "per_output", "1": "whole_file", "2": "from_configuration"}
NO_VARIANT = "[No Variations]"
PDF_A = {"off": "Disabled", **{v: f"PDF/A-{v}" for v in ("1b", "1a", "2b", "2u", "2a", "3b", "3u", "3a")}}
SUBFOLDERS = {"none": "", "output_name": "[Output Name]", "output_type": "[Output Type]"}
BOM_FORMATS = ("csv", "tab_text", "excel", "html", "xml", "excel_automation", "pdf")  # BatchMode
BOM_VIEWS = ("base", "flat", "consolidated")  # ViewType
BOM_OUTPUTS = ("BOM_PartType", "BOM_ReportManufacturing", "BOM_ReportCompare")
# Altium's own column names (its default column lists); a design's parameters
# are only known from the column lists already in a file
BOM_STANDARD_COLUMNS = ("Comment", "Component Kind", "Description", "DesignItemId", "Designator",
                        "Footprint", "ItemType", "LibRef", "Quantity")
_BOM_DEFAULT_COLUMNS = "Comment=120|Description=120|Designator=120|Footprint=120|LibRef=120|Quantity=120"
# GeneralConfiguration.Defaults; IncludeVaultData as Altium sets it for an
# output that has no General item
_BOM_GENERAL = (
    "OpenExported=False|AddToProject=False|ReportBOMViolationsInMessages=False|ForceFit=False|NotFitted=False|"
    "Database=False|DatabasePriority=False|IncludePcbData=False|IncludeVaultData=True|IncludeCloudData=False|"
    "IncludeDocumentData=True|IncludeAlternatives=False|ShowExportOptions=True|TemplateFilename=|"
    "TemplateVaultGuid=|TemplateItemGuid=|TemplateRevisionGuid=|BatchMode=5|FormWidth=1200|FormHeight=710|"
    "SupplierProdQty=1|SupplierAutoQty=False|SupplierUseCachedPricing=False|SupplierCurrency=USD|"
    "SolutionsPerItem=1|SuppliersPerSolution=1|ViewType=0|BomSetName=")

# The keys saying where a container writes and what it calls its files. A new
# container copies the other settings of one of its type, but not these: two
# PDF containers with the same base path and file name write one file.
_LOCATION_KEYS = ("OutputFilePath", "OutputBasePath", "OutputPathMedia", "OutputPathMediaValue",
                  "OutputPathOutputer", "OutputPathOutputerPrefix", "OutputPathOutputerValue",
                  "OutputFileName", "OutputFileNameMulti", "OutputFileNameSpecial", "RelativeOutputPath")

# Settings of a new container when the file has none of its type to copy,
# as Altium writes them (from OutJobs saved by AD25)
_DEFAULTS = {
    "GeneratedFiles": (
        [("OutputFilePath", ""), ("ReleaseManaged", "0"), ("OutputBasePath", ".\\"), ("OutputPathMedia", ""),
         ("OutputPathMediaValue", ""), ("OutputPathOutputer", "[Output Custom]"), ("OutputPathOutputerPrefix", ""),
         ("OutputPathOutputerValue", ""), ("OutputFileName", ""), ("OutputFileNameMulti", ""),
         ("UseOutputNameForMulti", "1"), ("OutputFileNameSpecial", ""), ("OpenOutput", "1")],
        [("RelativeOutputPath", ""), ("OpenOutputs", "1"), ("AddToProject", "1"), ("TimestampFolder", "0"),
         ("UseOutputName", "0"), ("OpenODBOutput", "0"), ("OpenGerberOutput", "0"), ("OpenNCDrillOutput", "0"),
         ("OpenIPCOutput", "0"), ("EnableReload", "0")]),
    "Publish": (
        [("OutputFilePath", ""), ("ReleaseManaged", "0"), ("OutputBasePath", ".\\"), ("OutputPathMedia", ""),
         ("OutputPathMediaValue", ""), ("OutputPathOutputer", "[Output Custom]"), ("OutputPathOutputerPrefix", ""),
         ("OutputPathOutputerValue", ""), ("OutputFileName", ""), ("OutputFileNameMulti", ""),
         ("UseOutputNameForMulti", "0"), ("OutputFileNameSpecial", ""), ("OpenOutput", "1"),
         ("PromptOverwrite", "1"), ("PublishMethod", "0"), ("ZoomLevel", "50"), ("FitSCHPrintSizeToDoc", "1"),
         ("FitPCBPrintSizeToDoc", "1"), ("GenerateNetsInfo", "1"), ("MarkPins", "1"), ("MarkNetLabels", "1"),
         ("MarkPortsId", "1"), ("GenerateTOC", "1"), ("ShowComponentParameters", "1"), ("GlobalBookmarks", "0"),
         ("PDFACompliance", "Disabled"), ("PDFVersion", "Default")],
        [("RelativeOutputPath", ""), ("OpenOutputs", "1")]),
}

EMPTY_OUTJOB = """[OutputJobFile]
Version=1.0
Caption=
Description=
VaultGUID=
ItemGUID=
ItemHRID=
RevisionGUID=
RevisionId=
VaultHRID=
AutoItemHRID=
NextRevId=
FolderGUID=
LifeCycleDefinitionGUID=
RevisionNamingSchemeGUID=

[OutputGroup1]
Name={name}
Description=
TargetOutputMedium=Print Job
VariantName=[No Variations]
VariantScope=1
CurrentConfigurationName=
TargetPrinter=Microsoft Print to PDF
PrinterOptions=Record=PrinterOptions|Copies=1|Duplex=1|TrueTypeOptions=3|Collate=1|PrintJobKind=1|PrintWhat=0
OutputMedium1=Print Job
OutputMedium1_Type=Printer
OutputMedium1_Printer=
OutputMedium1_PrinterOptions=Record=PrinterOptions|Copies=1|Duplex=1|TrueTypeOptions=3|Collate=1|PrintJobKind=1|PrintWhat=1

[PublishSettings]

[GeneratedFilesSettings]
"""


class OutJobError(ValueError):
    pass


try:
    ANSI = codecs.lookup("mbcs").name       # Windows: the system's ANSI code page
except LookupError:
    ANSI = "cp1252"


def _code_page(encoding: str) -> str:
    if encoding != "mbcs":
        return encoding
    import _winapi

    return f"cp{_winapi.GetACP()}"


def _encodes(text: str, encoding: str) -> bool:
    try:
        text.encode(encoding)
    except UnicodeEncodeError:
        return False
    return True


def decode_outjob(raw: bytes, errors: str = "strict") -> Tuple[str, str]:
    """An OutJob's text and the encoding to write it back in. errors "strict"
    (to edit) refuses bytes that would not be written back as they are;
    "replace" is for reading only."""
    encoding = "utf-8-sig" if raw.startswith(codecs.BOM_UTF8) else ANSI
    try:
        text = raw.decode(encoding, errors)
        if errors != "strict" or text.encode(encoding) == raw:
            return text, encoding
    except UnicodeError:
        pass
    raise OutJobError(f"the file holds bytes that are not text in {_code_page(encoding)}: "
                      "they could not be written back unchanged")


def decode(raw: bytes) -> Tuple[str, str]:
    """The text of a project file, and its encoding."""
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if encoding == "utf-8-sig" and not raw.startswith(b"\xef\xbb\xbf"):
            encoding = "utf-8"
        return text, encoding
    return raw.decode("latin-1"), "latin-1"


class OutJob:
    """An OutJob's lines, grouped by section, with numbered keys renumbered
    when an output or container is removed."""

    def __init__(self, text: str, encoding: Optional[str] = None):
        self.encoding = encoding or ANSI
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.sections: List[Tuple[Optional[str], list]] = [(None, [])]
        for line in text.replace("\r\n", "\n").split("\n"):
            if line.startswith("[") and line.rstrip().endswith("]"):
                self.sections.append((line.strip()[1:-1], []))
            elif "=" in line and not line.startswith(";"):
                k, v = line.split("=", 1)
                self.sections[-1][1].append([k, v])
            else:
                self.sections[-1][1].append([None, line])
        if self.entries(GROUP) is None:
            raise OutJobError("not an OutJob: it has no [OutputGroup1] section")

    def text(self) -> str:
        lines = []
        for name, entries in self.sections:
            if name is not None:
                lines.append(f"[{name}]")
            lines.extend(v if k is None else f"{k}={v}" for k, v in entries)
        return self.newline.join(lines)

    # --- plain access ---------------------------------------------------------

    def entries(self, section: str) -> Optional[list]:
        return next((e for n, e in self.sections if n == section), None)

    def _section(self, section: str) -> list:
        e = self.entries(section)
        if e is None:
            if self.sections[-1][1] and self.sections[-1][1][-1] != [None, ""]:
                self.sections[-1][1].append([None, ""])
            self.sections.append((section, []))
            e = self.sections[-1][1]
        return e

    def get(self, section: str, key: str, default=None):
        return next((v for k, v in (self.entries(section) or []) if k == key), default)

    def _check_text(self, value: str) -> None:
        """Refuse text the file cannot hold, instead of writing '?' or bytes
        Altium reads as other characters."""
        if not _encodes(value, self.encoding):
            lacking = next(c for c in value if not _encodes(c, self.encoding))
            raise OutJobError(f"{value!r}: the character {lacking!r} is not in the code page of this "
                              f"OutJob ({_code_page(self.encoding)}), which has no byte order mark")

    def set(self, section: str, key: str, value: str, after: Optional[str] = None) -> None:
        self._check_text(value)
        entries = self._section(section)
        for e in entries:
            if e[0] == key:
                e[1] = value
                return
        at = len(entries)
        # keep blank lines that end the section after the new key
        while at > 0 and entries[at - 1][0] is None and entries[at - 1][1] == "":
            at -= 1
        if after is not None:
            idx = [i for i, e in enumerate(entries) if e[0] is not None and re.match(after, e[0])]
            if idx:
                at = idx[-1] + 1
        entries.insert(at, [key, value])

    def delete_where(self, section: str, match) -> None:
        entries = self.entries(section)
        if entries is not None:
            entries[:] = [e for e in entries if e[0] is None or not match(e[0])]

    def rename_where(self, section: str, rename) -> None:
        for e in self.entries(section) or []:
            if e[0] is not None:
                e[0] = rename(e[0])

    # --- the model ------------------------------------------------------------

    def containers(self) -> List[dict]:
        out, m = [], 1
        while self.get(GROUP, f"OutputMedium{m}") is not None:
            out.append({"index": m, "name": self.get(GROUP, f"OutputMedium{m}"),
                        "type": self.get(GROUP, f"OutputMedium{m}_Type", "")})
            m += 1
        return out

    def outputs(self) -> List[dict]:
        out, n = [], 1
        while self.get(GROUP, f"OutputType{n}") is not None:
            out.append({"index": n, "type": self.get(GROUP, f"OutputType{n}"),
                        "name": self.get(GROUP, f"OutputName{n}", ""),
                        "enabled": self.get(GROUP, f"OutputEnabled{n}") == "1",
                        "containers": [c["name"] for c in self.containers()
                                       if self.get(GROUP, f"OutputEnabled{n}_OutputMedium{c['index']}", "0")
                                       not in ("0", "")]})
            n += 1
        return out

    def container(self, name: str) -> dict:
        found = [c for c in self.containers() if c["name"].lower() == str(name).lower()]
        if not found:
            raise OutJobError(f"no container named {name!r}; there are: "
                              f"{', '.join(c['name'] for c in self.containers())}")
        return found[0]

    def output(self, name) -> dict:
        outs = self.outputs()
        if isinstance(name, int) and not isinstance(name, bool):
            if 1 <= name <= len(outs):
                return outs[name - 1]
            raise OutJobError(f"no output number {name}; there are {len(outs)}")
        found = [o for o in outs if o["name"].lower() == str(name).lower()]
        if not found:
            raise OutJobError(f"no output named {name!r}; there are: {', '.join(o['name'] for o in outs)}")
        if len(found) > 1:
            raise OutJobError(f"{len(found)} outputs are named {name!r}; give its number "
                              f"({', '.join(str(o['index']) for o in found)}) instead")
        return found[0]

    def output_keys(self, n: int) -> List[Tuple[str, str]]:
        """The keys of output n, as (key with n replaced by '{n}', value)."""
        out = []
        for k, v in self.entries(GROUP):
            m = k is not None and _OUTPUT_KEY.match(k)
            if m and int(m.group(2)) == n:
                out.append((m.group(1) + "{n}" + (m.group(3) or ""), v))
        return out

    def _next_position(self, m: int) -> int:
        used = [int(v) for k, v in self.entries(GROUP)
                if k is not None and (x := _ENABLED_IN.match(k)) and int(x.group(2)) == m and v.isdigit()]
        return max(used, default=0) + 1

    def place(self, n: int, m: int, inside: bool) -> None:
        key = f"OutputEnabled{n}_OutputMedium{m}"
        current = int(self.get(GROUP, key, "0") or 0)
        if inside and not current:
            self.set(GROUP, key, str(self._next_position(m)), after=rf"OutputEnabled{n}(_|$)")
        elif not inside and current:
            self.set(GROUP, key, "0")
            self._close_gap(m, current)

    def _close_gap(self, m: int, position: int) -> None:
        for e in self.entries(GROUP):
            x = e[0] is not None and _ENABLED_IN.match(e[0])
            if x and int(x.group(2)) == m and e[1].isdigit() and int(e[1]) > position:
                e[1] = str(int(e[1]) - 1)

    # --- operations -----------------------------------------------------------

    def add_container(self, name: str, kind: str, folder: str = "", file_name: str = "",
                      open_outputs: Optional[bool] = None,
                      one_file_per_output: Optional[bool] = None) -> int:
        if any(c["name"].lower() == name.lower() for c in self.containers()):
            raise OutJobError(f"there is already a container named {name!r}")
        if kind not in CONTAINER_TYPES:
            raise OutJobError(f"container type is one of {', '.join(CONTAINER_TYPES)}")
        type_ = CONTAINER_TYPES[kind]
        others = [c["name"] for c in self.containers() if c["type"] == type_ == "Publish"]
        if others and not (folder or file_name):
            # PDFs are named by the container: without its own folder or file
            # name it writes the same file as the other PDF container
            raise OutJobError(f"give a folder or file_name: without one the new PDF container writes "
                              f"the same file as {others[0]!r}")
        m = len(self.containers()) + 1
        self.set(GROUP, f"OutputMedium{m}", name, after=r"OutputMedium\d+")
        self.set(GROUP, f"OutputMedium{m}_Type", type_, after=r"OutputMedium\d+")
        for o in self.outputs():
            self.set(GROUP, f"OutputEnabled{o['index']}_OutputMedium{m}", "0",
                     after=rf"OutputEnabled{o['index']}(_|$)")
        # settings: those of a container of the same type here, else Altium's
        like = next((c["index"] for c in self.containers() if c["type"] == type_ and c["index"] != m), None)
        for section, defaults in zip((PUBLISH, GENERATED), _DEFAULTS[type_]):
            if like is not None:
                keys = [(x.group(1), v) for k, v in self.entries(section) or []
                        if k is not None and (x := _NUMBERED.match(k)) and int(x.group(2)) == like]
            else:
                keys = defaults
            if like is not None:
                # not where the copied container writes, nor its file name
                fresh = dict(defaults)
                keys = [(k, fresh[k] if k in _LOCATION_KEYS and k in fresh else v) for k, v in keys]
            for key, value in keys:
                self.set(section, f"{key}{m}", value)
        # before the file name: one PDF per output takes none
        if one_file_per_output is not None:
            self.set_container_options(name, one_file_per_output=one_file_per_output)
        # A new container does not open what it writes unless asked: a BOM
        # opening in Excel after every run is in the way
        self.set_container(name, folder=folder, file_name=file_name,
                           open_outputs=bool(open_outputs), _fresh=True)
        return m

    def set_container(self, name: str, new_name: str = "", folder: Optional[str] = None,
                      file_name: Optional[str] = None, open_outputs: Optional[bool] = None,
                      _fresh: bool = False, prompt_overwrite: Optional[bool] = None) -> None:
        c = self.container(name)
        m = c["index"]
        if folder is not None:
            _line("folder", folder)
        if c["type"] == "Printer" and (folder or file_name):
            raise OutJobError(f"{c['name']!r} prints on paper: it has no folder or file name")
        if new_name:
            if new_name.lower() != c["name"].lower() and any(
                    x["name"].lower() == new_name.lower() for x in self.containers()):
                raise OutJobError(f"there is already a container named {new_name!r}")
            self.set(GROUP, f"OutputMedium{m}", new_name)
        if folder is not None and (folder or _fresh):
            # a folder of the container's own, relative to the project. Altium
            # writes generated files to base path + custom folder, but a PDF
            # to its base path alone (checked by running both)
            folder = folder.strip("\\/").replace("/", "\\")
            # the last run's paths, cached; an OutJob copied from another
            # project keeps that project's, which tools then read as the target
            self.set(PUBLISH, f"OutputFilePath{m}", "")
            self.set(GENERATED, f"RelativeOutputPath{m}", "")
            self.set(PUBLISH, f"OutputPathMedia{m}", "")
            self.set(PUBLISH, f"OutputPathMediaValue{m}", "")
            self.set(PUBLISH, f"OutputPathOutputer{m}", "[Output Custom]")
            self.set(PUBLISH, f"OutputPathOutputerPrefix{m}", "")
            if c["type"] == "Publish":
                # a release managed container ignores its base path
                if folder and self.get(PUBLISH, f"ReleaseManaged{m}") == "1":
                    self.set(PUBLISH, f"ReleaseManaged{m}", "0")
                self.set(PUBLISH, f"OutputBasePath{m}", f".\\{folder}\\" if folder else ".\\")
                self.set(PUBLISH, f"OutputPathOutputerValue{m}", "")
            else:
                self.set(PUBLISH, f"OutputBasePath{m}", ".\\")
                self.set(PUBLISH, f"OutputPathOutputerValue{m}", folder)
        if file_name:
            if c["type"] != "Publish":
                raise OutJobError("file_name is for PDF containers; generated files are named by their output")
            if self.get(PUBLISH, f"PublishMethod{m}") == "1":
                raise OutJobError(f"{c['name']!r} writes one PDF per output, named by the outputs: "
                                  "set one_file_per_output to false to give a file_name")
            if not file_name.lower().endswith(".pdf"):
                file_name += ".PDF"
            self.set(PUBLISH, f"OutputFileName{m}", file_name)
            self.set(PUBLISH, f"OutputFileNameSpecial{m}", "")
        if prompt_overwrite is not None:
            if c["type"] != "Publish":
                raise OutJobError("prompt_overwrite is for PDF containers")
            # Altium asks in a modal box before replacing an existing PDF;
            # no script answers it, so unattended runs wait on it
            self.set(PUBLISH, f"PromptOverwrite{m}", "1" if prompt_overwrite else "0")
        if open_outputs is not None:
            self.set(PUBLISH, f"OpenOutput{m}", "1" if open_outputs else "0")
            self.set(GENERATED, f"OpenOutputs{m}", "1" if open_outputs else "0")

    def set_container_options(self, name: str, one_file_per_output=None, pdf_a=None, timestamp_folder=None,
                              name_files_by_output=None, subfolder=None, release_managed=None) -> None:
        """The PDF and folder settings that are not about where the folder is."""
        c = self.container(name)
        m = c["index"]
        pdf, files = c["type"] == "Publish", c["type"] == "GeneratedFiles"

        def only(option, value, fits, kind):
            if value is not None and not fits:
                raise OutJobError(f"{option} is for {kind} containers; {c['name']!r} is not one")

        only("one_file_per_output", one_file_per_output, pdf, "PDF")
        only("pdf_a", pdf_a, pdf, "PDF")
        only("timestamp_folder", timestamp_folder, files, "folder (generated files)")
        only("name_files_by_output", name_files_by_output, files, "folder (generated files)")
        only("subfolder", subfolder, pdf or files, "folder and PDF")
        only("release_managed", release_managed, pdf or files, "folder and PDF")
        if one_file_per_output is not None:
            single = not _bool("one_file_per_output", one_file_per_output)
            self.set(PUBLISH, f"PublishMethod{m}", "0" if single else "1")
            if not single:
                self.set(PUBLISH, f"UseOutputNameForMulti{m}", "1")
                self.set(PUBLISH, f"OutputFilePath{m}", "")    # the last single file
        if pdf_a is not None:
            self.set(PUBLISH, f"PDFACompliance{m}", PDF_A[_choice("pdf_a", pdf_a, PDF_A)])
        if timestamp_folder is not None:
            self.set(GENERATED, f"TimestampFolder{m}", "1" if _bool("timestamp_folder", timestamp_folder) else "0")
        if name_files_by_output is not None:
            by_output = _bool("name_files_by_output", name_files_by_output)
            self.set(GENERATED, f"UseOutputName{m}", "1" if by_output else "0")
            # Altium takes a custom file name first, while this flag is off
            if by_output and self.get(PUBLISH, f"OutputFileNameMulti{m}", ""):
                self.set(PUBLISH, f"UseOutputNameForMulti{m}", "1")
        if subfolder is not None:
            value = SUBFOLDERS[_choice("subfolder", subfolder, SUBFOLDERS)]
            if pdf and self.get(PUBLISH, f"PublishMethod{m}") != "1":
                raise OutJobError("subfolder of a PDF container needs one_file_per_output")
            self.set(PUBLISH, f"OutputPathOutputer{m}", value)
            self.set(PUBLISH, f"OutputPathOutputerPrefix{m}", "")
            self.set(PUBLISH, f"OutputPathOutputerValue{m}", "")
            self.set(PUBLISH, f"OutputFilePath{m}", "")
            self.set(GENERATED, f"RelativeOutputPath{m}", "")
        was_managed = self.get(PUBLISH, f"ReleaseManaged{m}", "0") == "1"
        if release_managed is not None:
            managed = _bool("release_managed", release_managed)
            base = self.get(PUBLISH, f"OutputBasePath{m}", "")
            if managed and os.path.isabs(base):
                raise OutJobError(f"{c['name']!r} writes to an absolute path: it cannot be release managed")
            self.set(PUBLISH, f"ReleaseManaged{m}", "1" if managed else "0")
        if timestamp_folder and os.path.isabs(self.get(PUBLISH, f"OutputBasePath{m}", "")):
            raise OutJobError(f"{c['name']!r} writes to an absolute path: Altium gives that no time stamp")
        if files and (timestamp_folder or (release_managed and not was_managed)) \
                and self.get(GENERATED, f"TimestampFolder{m}", "0") == "1" \
                and self.get(PUBLISH, f"ReleaseManaged{m}", "0") == "1":
            raise OutJobError(f"{c['name']!r} is release managed: Altium then ignores timestamp_folder. Give "
                              "timestamp_folder true with release_managed false, or timestamp_folder false")

    def container_order(self, m: int) -> List[dict]:
        """The outputs in container m, in the order they run (the page order)."""
        inside = []
        for o in self.outputs():
            position = self.get(GROUP, f"OutputEnabled{o['index']}_OutputMedium{m}", "0")
            if position.isdigit() and int(position):
                inside.append((int(position), o["index"], o))
        return [o for _, _, o in sorted(inside, key=lambda x: x[:2])]

    def set_output_order(self, container: str, outputs) -> List[str]:
        """The named outputs first, in that order; the others follow as they were."""
        m = self.container(container)["index"]
        if not isinstance(outputs, list) or not outputs:
            raise OutJobError("outputs is a list of output names or numbers, first page first")
        current = [o["index"] for o in self.container_order(m)]
        first = []
        for name in outputs:
            o = self.output(name)
            if o["index"] not in current:
                raise OutJobError(f"output {o['name']!r} is not in container {container!r}")
            if o["index"] in first:
                raise OutJobError(f"output {o['name']!r} is named twice")
            first.append(o["index"])
        order = first + [n for n in current if n not in first]
        for position, n in enumerate(order, 1):
            self.set(GROUP, f"OutputEnabled{n}_OutputMedium{m}", str(position))
        return [self.get(GROUP, f"OutputName{n}", "") for n in order]

    # --- variants ---------------------------------------------------------------

    def set_variant(self, variant: str, output=None, known=None) -> str:
        """variant for the whole file, or for one output ("": no variant).
        known: the project's variant names, or None when there is no project."""
        _line("variant", variant)
        scope = self.get(GROUP, "VariantScope", "0")
        if scope == "2":
            raise OutJobError("this OutJob takes its variants from the project configuration: VariantName is "
                              "not what its outputs use, so set the variant scope in Altium first")
        if variant and variant != NO_VARIANT:
            if known is not None:
                found = [v for v in known if v.lower() == variant.lower()]
                if not found:
                    raise OutJobError(f"no variant named {variant!r}; the project has: "
                                      f"{', '.join(known) or 'none'}")
                variant = found[0]
        else:
            variant = NO_VARIANT
        unchecked = "" if known is not None or variant == NO_VARIANT else \
            " (not checked: no project file beside the OutJob lists it)"
        if output is None:
            self.set(GROUP, "VariantName", variant)
            self.set(GROUP, "VariantScope", "1")
            note = "; VariantScope 0 -> 1, the variants set per output no longer apply" if scope == "0" else ""
            return f"variant of the whole file: {variant}{note}{unchecked}"
        o = self.output(output)
        note = ""
        if scope != "0":
            # the other outputs keep the variant they had from the whole file
            whole = self.get(GROUP, "VariantName", NO_VARIANT) or NO_VARIANT
            for other in self.outputs():
                key = f"OutputVariantName{other['index']}"
                own = self.get(GROUP, key, "")
                if whole != NO_VARIANT:
                    self.set(GROUP, key, whole, after=rf"Output(Type|Name|Category|DocumentPath){other['index']}$")
                elif own not in ("", NO_VARIANT):
                    self.set(GROUP, key, "")
            self.set(GROUP, "VariantScope", "0")
            note = f"; variants are now set per output, the others keep {whole}"
        self.set(GROUP, f"OutputVariantName{o['index']}", variant,
                 after=rf"Output(Type|Name|Category|DocumentPath){o['index']}$")
        return f"variant of {o['name']!r}: {variant}{note}{unchecked}"

    # --- BOM outputs ------------------------------------------------------------

    def items(self, n: int) -> dict:
        """{lower case name: (name, key of its value)} of output n's configuration."""
        out, m = {}, 1
        while (name := self.get(GROUP, f"Configuration{n}_Name{m}")) is not None:
            out[name.lower()] = (name, f"Configuration{n}_Item{m}")
            m += 1
        return out

    def item(self, n: int, name: str, default=None):
        found = self.items(n).get(name.lower())
        return default if found is None else self.get(GROUP, found[1], default)

    def set_item(self, n: int, name: str, value: str) -> None:
        found = self.items(n).get(name.lower())
        if found:
            self.set(GROUP, found[1], value)
            return
        m = len(self.items(n)) + 1
        while self.get(GROUP, f"Configuration{n}_Name{m}") is not None:
            m += 1
        last = rf"Configuration{n}_(Name|Item)\d+$"
        if not any(re.match(last, k or "") for k, _ in self.entries(GROUP)):
            last = rf"(OutputEnabled|OutputDefault|PageOptions){n}(_|$)"
        self.set(GROUP, f"Configuration{n}_Name{m}", name, after=last)
        self.set(GROUP, f"Configuration{n}_Item{m}", value, after=rf"Configuration{n}_Name{m}$")

    def bom_output(self, output) -> dict:
        o = self.output(output)
        if o["type"] not in BOM_OUTPUTS:
            raise OutJobError(f"output {o['name']!r} is a {o['type']!r} output, not a BOM report")
        return o

    def bom_general(self, n: int) -> dict:
        return dict(p.split("=", 1) for p in self.item(n, "General", "").split("|") if "=" in p)

    def from_bom_document(self, n: int) -> bool:
        """True when Altium takes columns, grouping, sorting, filter, not
        fitted and quantity from the BOM document: an ActiveBOM source and no
        General item (BomOutputGenerator.ImportGeneralParameters)."""
        source = self.get(GROUP, f"OutputDocumentPath{n}", "").lower()
        return ((source == "[activebom document]" or source.endswith(".bomdoc"))
                and self.item(n, "General") is None)

    def _view(self, n: int) -> str:
        value = self.bom_general(n).get("ViewType", "0")
        return BOM_VIEWS[int(value)] if value in ("0", "1", "2") else "base"

    def bom_columns(self, n: int) -> List[Tuple[str, str]]:
        """(name, width) of the columns shown, in order: those of the view the
        output uses (VisibleOrder_<view>), else VisibleOrder."""
        value = self.item(n, f"VisibleOrder_{self._view(n)}")
        if value is None:
            value = self.item(n, "VisibleOrder") or _BOM_DEFAULT_COLUMNS
        return _pairs(value)

    def bom_known_columns(self) -> List[str]:
        names = {name.lower(): name for name in BOM_STANDARD_COLUMNS}
        for o in self.outputs():
            if o["type"] in BOM_OUTPUTS:
                for low, (_, key) in self.items(o["index"]).items():
                    if low.startswith(("visibleorder", "grouporder", "sortorder")):
                        for name, _ in _pairs(self.get(GROUP, key, "")):
                            names.setdefault(name.lower(), name)
        return sorted(names.values(), key=str.lower)

    def _column(self, name, allow_unknown: bool) -> str:
        """name as the file spells it."""
        if not isinstance(name, str) or not name.strip():
            raise OutJobError("a column is a name")
        _line("column", name)
        if "|" in name or "=" in name:
            raise OutJobError(f"column {name!r}: a name has no '|' or '='")
        known = self.bom_known_columns()
        found = next((k for k in known if k.lower() == name.lower()), None)
        if found is None and not allow_unknown:
            raise OutJobError(f"unknown column {name!r}; this file knows: {', '.join(known)}. "
                              "For a parameter of the design that no list here has, add allow_unknown")
        return found or name

    def _column_list(self, names, allow_unknown: bool) -> List[str]:
        if not isinstance(names, list):
            raise OutJobError("give a list of column names")
        out = [self._column(name, allow_unknown) for name in names]
        twice = {a for a in out if out.count(a) > 1}
        if twice:
            raise OutJobError(f"named twice: {', '.join(sorted(twice))}")
        return out

    def _check_bom_source(self, o: dict, opted_in) -> bool:
        """Refuse to take an output off its BOM document unless asked to."""
        opted_in = _bool("replace_bom_document_settings", opted_in)
        from_document = self.from_bom_document(o["index"])
        if from_document and not opted_in:
            raise OutJobError(
                f"output {o['name']!r} takes its columns, grouping, sorting, filter, not fitted and quantity "
                "from the BOM document. Any change here makes the OutJob's own settings apply instead of all "
                "of those: give replace_bom_document_settings true for that")
        return from_document

    def _ensure_general(self, n: int) -> str:
        """Without a General item an ActiveBOM output ignores the OutJob's lists."""
        if self.item(n, "General") is not None:
            return ""
        self.set_item(n, "General", _BOM_GENERAL)
        return "; added a General item with Altium's default export settings"

    def _now_applies(self, n: int) -> str:
        """What the report uses now that it no longer reads the BOM document."""
        general = self.bom_general(n)
        group = [a for a, v in _pairs(self.item(n, "GroupOrder", "")) if v == "True"]
        sort = [a + ("" if v == "Up" else " (descending)") for a, v in _pairs(self.item(n, "SortOrder", ""))]
        filtered = any(low.startswith("filter") and self.get(GROUP, key, "")
                       for low, (_, key) in self.items(n).items())
        own_order = "Altium's own order"
        return ("; instead of the BOM document's settings now apply: "
                f"columns {', '.join(a for a, _ in self.bom_columns(n))}; "
                f"grouped by {', '.join(group) or 'nothing'}; "
                f"sorted by {', '.join(sort) or own_order}; "
                f"filter {'as the OutJob has it' if filtered else 'none'}; "
                f"not fitted {'included' if general.get('NotFitted') == 'True' else 'left out'}; "
                f"quantity {general.get('SupplierProdQty', '1')}; view {self._view(n)}; "
                f"currency {general.get('SupplierCurrency', 'USD')}")

    def set_bom_columns(self, output, columns=None, add=None, remove=None, allow_unknown: bool = False,
                        replace_bom_document_settings: bool = False) -> str:
        o = self.bom_output(output)
        n = o["index"]
        if (columns is None) == (add is None and remove is None):
            raise OutJobError("give either columns (all of them, in order) or add / remove")
        from_document = self._check_bom_source(o, replace_bom_document_settings)
        if from_document and columns is None:
            raise OutJobError(f"the columns of {o['name']!r} are in its BOM document, not here: "
                              "give columns (all of them) instead of add / remove")
        current = self.bom_columns(n)
        widths = {name.lower(): width for name, width in current}
        if columns is not None:
            names = self._column_list(columns, allow_unknown)
            if not names:
                raise OutJobError("a BOM needs at least one column")
        else:
            names = [name for name, _ in current]
            for name in remove or []:
                hit = next((x for x in names if x.lower() == str(name).lower()), None)
                if hit is None:
                    raise OutJobError(f"column {name!r} is not shown; shown: {', '.join(names)}")
                names.remove(hit)
            for name in self._column_list(add or [], allow_unknown):
                if name.lower() in (x.lower() for x in names):
                    raise OutJobError(f"column {name!r} is shown already")
                names.append(name)
            if not names:
                raise OutJobError("a BOM needs at least one column")
        value = "|".join(f"{name}={widths.get(name.lower(), '100')}" for name in names)
        note = self._ensure_general(n)
        self.set_item(n, "VisibleOrder", value)
        if any(k.startswith("visibleorder_") for k in self.items(n)):
            view = f"VisibleOrder_{self._view(n).capitalize()}"
            self.set_item(n, view, value)
            note = f"; also written to {view}, the view in use{note}"
        if from_document:
            note += self._now_applies(n)
        return f"{o['name']!r}: columns {', '.join(names)}{note}"

    def set_bom_grouping(self, output, columns, allow_unknown: bool = False,
                         replace_bom_document_settings: bool = False) -> str:
        o = self.bom_output(output)
        from_document = self._check_bom_source(o, replace_bom_document_settings)
        names = self._column_list(columns, allow_unknown)
        note = self._ensure_general(o["index"])
        self.set_item(o["index"], "GroupOrder", "|".join(f"{name}=True" for name in names))
        if from_document:
            note += self._now_applies(o["index"])
        return f"{o['name']!r}: grouped by {', '.join(names) or 'nothing'}{note}"

    def set_bom_sorting(self, output, columns, allow_unknown: bool = False,
                        replace_bom_document_settings: bool = False) -> str:
        """columns: names (ascending) or {"column": name, "descending": true}."""
        o = self.bom_output(output)
        from_document = self._check_bom_source(o, replace_bom_document_settings)
        if not isinstance(columns, list):
            raise OutJobError("give a list of column names")
        names, down = [], []
        for entry in columns:
            descending = False
            if isinstance(entry, dict):
                if set(entry) - {"column", "descending"}:
                    raise OutJobError("a sort column is a name or {column, descending}")
                descending = _bool("descending", entry.get("descending", False))
                entry = entry["column"]
            names.append(entry)
            down.append(descending)
        names = self._column_list(names, allow_unknown)
        note = self._ensure_general(o["index"])
        self.set_item(o["index"], "SortOrder",
                      "|".join(f"{a}={'Down' if d else 'Up'}" for a, d in zip(names, down)))
        text = ", ".join(a + (" (descending)" if d else "") for a, d in zip(names, down))
        if from_document:
            note += self._now_applies(o["index"])
        return f"{o['name']!r}: sorted by {text or 'Altium automatic order'}{note}"

    def set_bom_options(self, output, format=None, template=None, not_fitted=None, quantity=None,
                        view=None, replace_bom_document_settings: bool = False) -> str:
        o = self.bom_output(output)
        n = o["index"]
        from_document = self._check_bom_source(o, replace_bom_document_settings)
        also = ""
        changes = {}
        if format is not None:
            changes["BatchMode"] = str(BOM_FORMATS.index(_choice("format", format, BOM_FORMATS)))
        if template is not None:
            _line("template", template)
            if "|" in template:
                raise OutJobError("template: a file name has no '|'")
            if os.path.isabs(template) and not os.path.isfile(template):
                raise OutJobError(f"no template file {template!r}")
            changes["TemplateFilename"] = template
            # a Workspace template would take over from the file name
            for key in ("TemplateVaultGuid", "TemplateItemGuid", "TemplateRevisionGuid"):
                if self.bom_general(n).get(key):
                    changes[key] = ""
                    also = "; cleared the Workspace template link (TemplateVaultGuid / Item / Revision)"
        if not_fitted is not None:
            changes["NotFitted"] = "True" if _bool("not_fitted", not_fitted) else "False"
        if quantity is not None:
            if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
                raise OutJobError("quantity is a whole number of at least 1")
            changes["SupplierProdQty"] = str(quantity)
        columns = None
        if view is not None:
            changes["ViewType"] = str(BOM_VIEWS.index(_choice("view", view, BOM_VIEWS)))
            columns = "|".join(f"{a}={w}" for a, w in self.bom_columns(n))
        if not changes:
            raise OutJobError("give format, template, not_fitted, quantity or view")
        note = self._ensure_general(n)
        parts = self.item(n, "General").split("|")
        for key, value in changes.items():
            at = next((i for i, p in enumerate(parts) if p.split("=", 1)[0] == key), None)
            if at is None:
                parts.append(f"{key}={value}")
            else:
                parts[at] = f"{key}={value}"
        self.set_item(n, "General", "|".join(parts))
        if columns and any(k.startswith("visibleorder_") for k in self.items(n)) \
                and self.item(n, f"VisibleOrder_{view}") is None:
            self.set_item(n, f"VisibleOrder_{view.capitalize()}", columns)
            also += f"; added VisibleOrder_{view.capitalize()} with the columns shown so far"
        if from_document:
            note += self._now_applies(n)
        asked = ", ".join(f"{k}={v}" for k, v in changes.items() if not k.endswith("Guid"))
        return f"{o['name']!r}: {asked}{also}{note}"

    def remove_container(self, name: str) -> None:
        c = self.container(name)
        m = c["index"]
        if c["type"] == "Printer":
            raise OutJobError("the Print Job container cannot be removed")
        last = len(self.containers())

        def mine(k):
            x = _MEDIUM_KEY.match(k) or _ENABLED_IN.match(k)
            return bool(x) and int(x.group(1) if _MEDIUM_KEY.match(k) else x.group(2)) == m

        def renumber(k):
            x = _MEDIUM_KEY.match(k)
            if x and int(x.group(1)) > m:
                return f"OutputMedium{int(x.group(1)) - 1}{x.group(2) or ''}"
            x = _ENABLED_IN.match(k)
            if x and int(x.group(2)) > m:
                return f"OutputEnabled{x.group(1)}_OutputMedium{int(x.group(2)) - 1}"
            return k

        self.delete_where(GROUP, mine)
        self.rename_where(GROUP, renumber)
        for section in (PUBLISH, GENERATED):
            self.delete_where(section, lambda k: bool(x := _NUMBERED.match(k)) and int(x.group(2)) == m)
            self.rename_where(section, lambda k: f"{x.group(1)}{int(x.group(2)) - 1}"
                              if (x := _NUMBERED.match(k)) and m < int(x.group(2)) <= last else k)
        if self.get(GROUP, "TargetOutputMedium") == c["name"]:
            self.set(GROUP, "TargetOutputMedium", self.containers()[0]["name"])

    def copy_output(self, source: "OutJob", output, new_name: str = "", containers=()) -> int:
        src = source.output(output)
        n = len(self.outputs()) + 1
        for key, value in source.output_keys(src["index"]):
            if _ENABLED_IN.match(key.replace("{n}", "0")):
                continue    # the source's containers mean nothing here
            self.set(GROUP, key.replace("{n}", str(n)), value)
        if new_name:
            self.set(GROUP, f"OutputName{n}", new_name)
        for c in self.containers():
            self.set(GROUP, f"OutputEnabled{n}_OutputMedium{c['index']}", "0", after=rf"OutputEnabled{n}(_|$)")
        for name in _names(containers):
            self.place(n, self.container(name)["index"], True)
        return n

    def create_output(self, type_: str, name: str, category: str = "", document_path: str = "",
                      containers=(), position: Optional[int] = None, create=None) -> int:
        """Add a new output. create(type, category, name) returns an OutJob
        whose only output is the new one (default: its bare keys, to check the
        operations before Altium is asked). position: its place in the run
        order of each of the containers, 1 first; last if left out."""
        for option, value in (("type", type_), ("name", name), ("category", category),
                              ("document_path", document_path)):
            _line(option, value)
        if not type_.strip() or not name.strip():
            raise OutJobError("type and name must not be empty")
        if any(o["name"].lower() == name.lower() for o in self.outputs()):
            raise OutJobError(f"there is already an output named {name!r}")
        try:
            type_, category = outjob_create.resolve(type_, category)
        except ValueError as e:
            raise OutJobError(str(e)) from None
        inside = [self.container(c)["index"] for c in _names(containers)]
        if position is not None:
            if not inside:
                raise OutJobError("position is a place in containers: give containers too")
            for m in inside:
                last = len(self.container_order(m)) + 1
                if isinstance(position, bool) or not isinstance(position, int) or not 1 <= position <= last:
                    raise OutJobError(f"position is 1 to {last} in that container")
        n = self.copy_output((create or placeholder)(type_, category, name), 1, name, containers)
        if document_path:
            self.set(GROUP, f"OutputDocumentPath{n}", document_path)
        if position is not None:
            for m in inside:
                order = [o["index"] for o in self.container_order(m) if o["index"] != n]
                order.insert(position - 1, n)
                for place, index in enumerate(order, 1):
                    self.set(GROUP, f"OutputEnabled{index}_OutputMedium{m}", str(place))
        return n

    def remove_output(self, output) -> None:
        o = self.output(output)
        n = o["index"]
        for c in self.containers():
            self.place(n, c["index"], False)

        def renumber(k):
            x = _OUTPUT_KEY.match(k)
            if x and int(x.group(2)) > n:
                return f"{x.group(1)}{int(x.group(2)) - 1}{x.group(3) or ''}"
            return k

        self.delete_where(GROUP, lambda k: bool(x := _OUTPUT_KEY.match(k)) and int(x.group(2)) == n)
        self.rename_where(GROUP, renumber)

    def set_output(self, output, new_name: str = "", enabled: Optional[bool] = None,
                   document_path: Optional[str] = None, containers=None) -> None:
        """containers: {name: true/false} to put the output in or take it out
        of each, or a list of names to put it in (as copy_output takes it)."""
        if containers is None or isinstance(containers, dict):
            placing = containers or {}
            if not all(isinstance(k, str) for k in placing):
                raise OutJobError("containers: the container names must be text")
        else:
            placing = {name: True for name in _names(containers)}
        o = self.output(output)
        n = o["index"]
        if new_name:
            self.set(GROUP, f"OutputName{n}", new_name)
        if enabled is not None:
            self.set(GROUP, f"OutputEnabled{n}", "1" if enabled else "0")
        if document_path is not None:
            self.set(GROUP, f"OutputDocumentPath{n}", document_path)
        for name, inside in placing.items():
            self.place(n, self.container(name)["index"], bool(inside))

    def set_output_setting(self, output, key: str, value: str) -> str:
        """Set Key=value inside the output's configuration; the key must exist."""
        o = self.output(output)
        n = o["index"]
        hits = []
        for e in self.entries(GROUP):
            if e[0] is not None and re.fullmatch(rf"Configuration{n}_Item\d+", e[0]):
                parts = e[1].split("|")
                for i, part in enumerate(parts):
                    if part.split("=", 1)[0] == key:
                        hits.append((e, parts, i))
        if not hits:
            raise OutJobError(f"output {o['name']!r} has no setting {key!r}")
        old = hits[0][1][hits[0][2]].split("=", 1)[1]
        self._check_text(value)
        for e, parts, i in hits:
            parts[i] = f"{key}={value}"
            e[1] = "|".join(parts)
        return old


def _pairs(value: str) -> List[Tuple[str, str]]:
    return [tuple(p.split("=", 1)) for p in value.split("|") if "=" in p]


def _bool(option: str, value) -> bool:
    if not isinstance(value, bool):
        raise OutJobError(f"{option} is true or false")
    return value


def _choice(option: str, value, choices) -> str:
    found = next((c for c in choices if isinstance(value, str) and c == value.lower()), None)
    if found is None:
        raise OutJobError(f"{option} is one of {', '.join(choices)}")
    return found


def _line(option: str, value) -> None:
    if not isinstance(value, str) or "\r" in value or "\n" in value:
        raise OutJobError(f"{option} is one line of text")


def project_variants(outjob_path) -> Optional[List[str]]:
    """The variant names of the projects beside (or up to two folders above)
    the OutJob that list it; None when none does."""
    outjob = Path(outjob_path).resolve()
    wanted = os.path.normcase(str(outjob))
    for folder in [outjob.parent, *list(outjob.parent.parents)[:2]]:
        names, listed_by_one = [], False
        for project in sorted(folder.glob("*.Prj*")):
            try:
                lines = decode(project.read_bytes())[0].splitlines()
            except OSError:
                continue
            listed, found, section = False, [], ""
            for line in lines:
                key, eq, value = line.partition("=")
                if line.startswith("["):
                    section = line.strip().lower()
                elif eq and key == "DocumentPath":
                    path = os.path.normpath(folder / value.replace("/", "\\"))
                    listed |= os.path.normcase(path) == wanted
                elif eq and key == "Description" and section.startswith("[projectvariant"):
                    found.append(value)
            if listed:
                listed_by_one = True
                names += [v for v in found if v not in names]
        if listed_by_one:
            return names
    return None


def _names(containers) -> List[str]:
    """Container names given as a list (or one name as text)."""
    if isinstance(containers, str):
        return [containers]
    if not isinstance(containers, (list, tuple)) or not all(isinstance(c, str) for c in containers):
        raise OutJobError("containers is a list of container names")
    return list(containers)


def placeholder(type_: str, category: str, name: str) -> OutJob:
    """An OutJob holding one output with only the keys every output has."""
    job = new("placeholder.OutJob")
    # not name: create_output renames the copy, in the target file's encoding
    for key, value in (("OutputType1", type_), ("OutputName1", "NewOutput"), ("OutputCategory1", category),
                       ("OutputDocumentPath1", ""), ("OutputVariantName1", ""), ("OutputEnabled1", "0"),
                       ("OutputDefault1", "0")):
        job.set(GROUP, key, value)
    return job


def apply(job: OutJob, operations: list, load=None, variants=None, create=None) -> Tuple[List[str], List[str]]:
    """Run operations in order; return what was done and the errors.
    load(path) returns the OutJob an operation copies from; variants are the
    project's variant names (None: unknown); create as OutJob.create_output
    takes it.

    Each operation runs on a copy of the job, taken over only when it
    succeeds, so a failed one leaves no half-done edit behind. The caller
    writes nothing when there are errors."""
    done, errors = [], []
    for i, op in enumerate(operations or [], 1):
        trial = copy.deepcopy(job)
        try:
            done.append(_run(trial, op, load, variants, create))
            job.sections = trial.sections
        except KeyError as e:
            errors.append(f"operation {i}: missing {e.args[0]!r}")
        except (OutJobError, OSError) as e:
            errors.append(f"operation {i}: {e}")
        except (TypeError, ValueError, AttributeError) as e:
            errors.append(f"operation {i}: invalid argument ({e})")
    return done, errors


_CONTAINER_OPTIONS = ("one_file_per_output", "pdf_a", "timestamp_folder", "name_files_by_output",
                      "subfolder", "release_managed")
_OP_KEYS = {
    "add_container": ("name", "type", "folder", "file_name", "open_outputs") + _CONTAINER_OPTIONS,
    "set_container": ("name", "new_name", "folder", "file_name", "open_outputs",
                      "prompt_overwrite") + _CONTAINER_OPTIONS,
    "remove_container": ("name",),
    "copy_output": ("output", "from_outjob", "new_name", "containers"),
    "create_output": ("type", "name", "category", "document_path", "containers", "position"),
    "remove_output": ("output",),
    "set_output": ("output", "new_name", "enabled", "document_path", "containers"),
    "set_output_setting": ("output", "key", "value"),
    "set_output_order": ("container", "outputs"),
    "set_variant": ("variant", "output"),
    "set_bom_columns": ("output", "columns", "add", "remove", "allow_unknown", "replace_bom_document_settings"),
    "set_bom_grouping": ("output", "columns", "allow_unknown", "replace_bom_document_settings"),
    "set_bom_sorting": ("output", "columns", "allow_unknown", "replace_bom_document_settings"),
    "set_bom_options": ("output", "format", "template", "not_fitted", "quantity", "view",
                        "replace_bom_document_settings"),
}


def _container_options(job: OutJob, name: str, op: dict) -> None:
    options = {k: op[k] for k in _CONTAINER_OPTIONS if op.get(k) is not None}
    if not options:
        return
    if "subfolder" in options and op.get("folder") and job.container(name)["type"] == "GeneratedFiles":
        raise OutJobError("folder and subfolder are one setting of a folder container: give one")
    if options.get("release_managed") is True and op.get("folder") \
            and job.container(name)["type"] == "Publish":
        raise OutJobError("a release managed PDF container ignores its folder: give one of the two")
    job.set_container_options(name, **options)


# The keys an argument of set_container is about; any other that changes is named
_ASKED_KEYS = {
    "folder": ("OutputBasePath", "OutputPathOutputerValue"), "file_name": ("OutputFileName",),
    "open_outputs": ("OpenOutput", "OpenOutputs"), "prompt_overwrite": ("PromptOverwrite",),
    "one_file_per_output": ("PublishMethod",), "pdf_a": ("PDFACompliance",),
    "timestamp_folder": ("TimestampFolder",), "name_files_by_output": ("UseOutputName",),
    "subfolder": ("OutputPathOutputer",), "release_managed": ("ReleaseManaged",),
}


def _settings(job: OutJob, m: int) -> dict:
    return {x.group(1): v for section in (PUBLISH, GENERATED) for k, v in job.entries(section) or []
            if k is not None and (x := _NUMBERED.match(k)) and int(x.group(2)) == m}


def _also_changed(before: dict, after: dict, op: dict) -> str:
    asked = {key for arg, keys in _ASKED_KEYS.items() if op.get(arg) not in (None, "") for key in keys}
    notes = []
    for key, value in after.items():
        old = before.get(key, "")
        if key in asked or value == old:
            continue
        if key == "ReleaseManaged" and value == "0":
            notes.append("release managed turned off (ReleaseManaged '1' -> '0')")
        else:
            notes.append(f"{key} {old!r} -> {value!r}")
    return f"; also changed: {', '.join(notes)}" if notes else ""


def _run(job: OutJob, op, load, variants=None, create=None) -> str:
    """Run one operation on job; return what was done."""
    if not isinstance(op, dict) or "op" not in op:
        raise OutJobError("each operation is a dict with an 'op'")
    kind = op["op"]
    if kind in _OP_KEYS:
        unknown = [k for k in op if k != "op" and k not in _OP_KEYS[kind]]
        if unknown:
            raise OutJobError(f"{kind} has no {', '.join(map(repr, unknown))}; it takes: "
                              f"{', '.join(_OP_KEYS[kind])}"
                              + (" (a BOM's report title is the output's name: set_output new_name)"
                                 if "title" in unknown else ""))
    if kind == "add_container":
        type_ = CONTAINER_TYPES.get(op.get("type", "generated_files"))
        managed = [_settings(job, c["index"]).get("ReleaseManaged")
                   for c in job.containers() if c["type"] == type_]
        m = job.add_container(op["name"], op.get("type", "generated_files"), op.get("folder", ""),
                              op.get("file_name", ""), op.get("open_outputs"), op.get("one_file_per_output"))
        _container_options(job, op["name"], op)
        note = ""
        if managed[:1] == ["1"] and _settings(job, m).get("ReleaseManaged") == "0" \
                and op.get("release_managed") is None:
            note = "; release managed turned off (the copied container had it on)"
        return f"added container {op['name']!r} ({m}){note}"
    if kind == "set_container":
        m = job.container(op["name"])["index"]
        before = _settings(job, m)
        # before the file name: one PDF per output takes none
        if op.get("one_file_per_output") is not None:
            job.set_container_options(op["name"], one_file_per_output=op["one_file_per_output"])
        job.set_container(op["name"], op.get("new_name", ""), op.get("folder"), op.get("file_name"),
                          op.get("open_outputs"), prompt_overwrite=op.get("prompt_overwrite"))
        _container_options(job, op.get("new_name") or op["name"], op)
        return f"changed container {op['name']!r}{_also_changed(before, _settings(job, m), op)}"
    if kind == "remove_container":
        target = job.get(GROUP, "TargetOutputMedium")
        job.remove_container(op["name"])
        now = job.get(GROUP, "TargetOutputMedium")
        note = f"; also changed: TargetOutputMedium {target!r} -> {now!r}" if now != target else ""
        return f"removed container {op['name']!r}{note}"
    if kind == "copy_output":
        source = job if not op.get("from_outjob") else load(op["from_outjob"])
        n = job.copy_output(source, op["output"], op.get("new_name", ""), op.get("containers", []))
        return f"copied output {op['output']!r} as {job.outputs()[n - 1]['name']!r} ({n})"
    if kind == "create_output":
        n = job.create_output(op["type"], op["name"], op.get("category") or "", op.get("document_path") or "",
                              op.get("containers") or [], op.get("position"), create)
        return (f"created output {op['name']!r} ({n}): {job.get(GROUP, f'OutputType{n}')}, "
                f"category {job.get(GROUP, f'OutputCategory{n}')}")
    if kind == "remove_output":
        job.remove_output(op["output"])
        return f"removed output {op['output']!r}"
    if kind == "set_output":
        job.set_output(op["output"], op.get("new_name", ""), op.get("enabled"), op.get("document_path"),
                       op.get("containers"))
        return f"changed output {op['output']!r}"
    if kind == "set_output_setting":
        old = job.set_output_setting(op["output"], op["key"], str(op["value"]))
        return f"{op['output']!r}: {op['key']} {old!r} -> {op['value']!r}"
    if kind == "set_output_order":
        order = job.set_output_order(op["container"], op["outputs"])
        return f"order in {op['container']!r}: {', '.join(order)}"
    if kind == "set_variant":
        return job.set_variant(op["variant"] or "", op.get("output"), variants)
    if kind in ("set_bom_columns", "set_bom_grouping", "set_bom_sorting", "set_bom_options"):
        return getattr(job, kind)(**{k: v for k, v in op.items() if k != "op"})
    raise OutJobError(f"unknown op {kind!r}")


def read(path, errors: str = "strict") -> OutJob:
    """errors as decode_outjob takes it."""
    return OutJob(*decode_outjob(Path(path).read_bytes(), errors))


def write(path, job: OutJob) -> None:
    """Write through a temporary file, so a failed write leaves the old one."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(job.text().encode(job.encoding))
    tmp.replace(path)


def new(name: str) -> OutJob:
    return OutJob(EMPTY_OUTJOB.format(name=name).replace("\n", "\r\n"))
