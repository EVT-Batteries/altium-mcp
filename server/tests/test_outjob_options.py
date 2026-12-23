"""Output job options: BOM columns and export, PDF and folder settings, output
order, variants. Synthetic files, key names as Altium's exporter writes them."""
import pytest

import outjob_edit as oe
import output_check
from outjob_parser import _container_summary, parse_outjob

GENERAL = ("OpenExported=False|AddToProject=False|NotFitted=False|TemplateFilename=|TemplateVaultGuid=|"
           "BatchMode=5|SupplierProdQty=1|ViewType=0|BomSetName=")

JOB = "\r\n".join(f"""[OutputJobFile]
Version=1.0

[OutputGroup1]
Name=Docs.OutJob
VariantName=[No Variations]
VariantScope=1
OutputMedium1=Docs
OutputMedium1_Type=Publish
OutputMedium2=Files
OutputMedium2_Type=GeneratedFiles
OutputType1=BOM_PartType
OutputName1=BOM
OutputDocumentPath1=
OutputVariantName1=Stale
OutputEnabled1=1
OutputEnabled1_OutputMedium1=1
OutputEnabled1_OutputMedium2=1
Configuration1_Name1=ColumnNameFormat
Configuration1_Item1=CaptionAsName
Configuration1_Name2=General
Configuration1_Item2={GENERAL}
Configuration1_Name3=GroupOrder
Configuration1_Item3=Comment=True
Configuration1_Name4=SortOrder
Configuration1_Item4=Designator=Up
Configuration1_Name5=VisibleOrder
Configuration1_Item5=Comment=120|Designator=90|Part Code=50
Configuration1_Name6=VisibleOrder_Base
Configuration1_Item6=Comment=120|Designator=90|Part Code=50
Configuration1_Name7=VisibleOrder_Flat
Configuration1_Item7=Designator=70
OutputType2=Schematic Print
OutputName2=Sheets
OutputDocumentPath2=
OutputVariantName2=
OutputEnabled2=1
OutputEnabled2_OutputMedium1=2
OutputEnabled2_OutputMedium2=0
OutputType3=BOM_PartType
OutputName3=Bare BOM
OutputDocumentPath3=
OutputVariantName3=
OutputEnabled3=1
OutputEnabled3_OutputMedium1=3
OutputEnabled3_OutputMedium2=0
Configuration3_Name1=ColumnNameFormat
Configuration3_Item1=CaptionAsName

[PublishSettings]
ReleaseManaged1=1
OutputBasePath1=
OutputPathOutputer1=[Output Type]
PublishMethod1=0
UseOutputNameForMulti1=0
PDFACompliance1=Disabled
ReleaseManaged2=1
OutputBasePath2=
OutputPathOutputer2=[Output Type]

[GeneratedFilesSettings]
TimestampFolder2=0
UseOutputName2=0

""".split("\n"))


def job():
    return oe.OutJob(JOB)


def run(j, *ops, **kwargs):
    done, errors = oe.apply(j, list(ops), **kwargs)
    assert not errors, errors
    return done


def refused(op, *words, **kwargs):
    j = job()
    done, errors = oe.apply(j, [op], **kwargs)
    assert errors and not done, done
    for word in words:
        assert word in errors[0]
    assert j.text() == JOB


def changed_lines(j):
    before, after = JOB.split("\r\n"), j.text().split("\r\n")
    return sorted(set(after) - set(before)), sorted(set(before) - set(after))


def test_columns_are_added_removed_and_ordered_in_the_view_in_use():
    j = job()
    run(j, {"op": "set_bom_columns", "output": "BOM", "add": ["quantity"], "remove": ["comment"]})
    wanted = "Designator=90|Part Code=50|Quantity=100"
    assert j.item(1, "VisibleOrder") == j.item(1, "VisibleOrder_Base") == wanted
    assert j.item(1, "VisibleOrder_Flat") == "Designator=70"
    assert len(changed_lines(j)[0]) == 2
    run(j, {"op": "set_bom_columns", "output": "BOM", "columns": ["Part Code", "Designator"]})
    assert j.item(1, "VisibleOrder_Base") == "Part Code=50|Designator=90"


@pytest.mark.parametrize("op, word", [
    ({"add": ["Nonsense"]}, "Nonsense"),
    ({"remove": ["Quantity"]}, "Quantity"),
    ({"add": ["Comment"]}, "shown already"),
    ({"columns": ["Comment", "comment"]}, "twice"),
    ({"columns": []}, "at least one"),
    ({"columns": ["a|b"], "allow_unknown": True}, "a|b"),
    ({}, "either"),
])
def test_bad_columns_are_refused(op, word):
    refused({"op": "set_bom_columns", "output": "BOM", **op}, word)


def test_an_unknown_column_needs_to_be_allowed_and_bom_ops_need_a_bom():
    j = job()
    run(j, {"op": "set_bom_columns", "output": "BOM", "add": ["My Param"], "allow_unknown": True})
    assert j.item(1, "VisibleOrder").endswith("|My Param=100")
    refused({"op": "set_bom_grouping", "output": "Sheets", "columns": []}, "not a BOM")
    refused({"op": "set_bom_grouping", "output": "Nope", "columns": []}, "Nope")


def test_grouping_and_sorting():
    j = job()
    run(j, {"op": "set_bom_grouping", "output": "BOM", "columns": ["part code", "Comment"]},
        {"op": "set_bom_sorting", "output": "BOM",
         "columns": ["Comment", {"column": "Designator", "descending": True}]})
    assert j.item(1, "GroupOrder") == "Part Code=True|Comment=True"
    assert j.item(1, "SortOrder") == "Comment=Up|Designator=Down"
    run(j, {"op": "set_bom_grouping", "output": "BOM", "columns": []})
    assert j.item(1, "GroupOrder") == ""


def test_export_options_change_only_their_keys():
    j = job()
    run(j, {"op": "set_bom_options", "output": "BOM", "format": "csv", "not_fitted": True,
            "quantity": 25, "template": "Templates\\bom.xlsx"})
    general = j.item(1, "General")
    assert general == (GENERAL.replace("NotFitted=False", "NotFitted=True")
                       .replace("BatchMode=5", "BatchMode=0").replace("Qty=1", "Qty=25")
                       .replace("TemplateFilename=", "TemplateFilename=Templates\\bom.xlsx"))
    assert len(changed_lines(j)[0]) == 1
    run(j, {"op": "set_bom_options", "output": "BOM", "view": "consolidated"})
    assert j.item(1, "VisibleOrder_Consolidated") == "Comment=120|Designator=90|Part Code=50"


@pytest.mark.parametrize("op, word", [
    ({"format": "docx"}, "format"),
    ({"quantity": 0}, "quantity"),
    ({"not_fitted": "yes"}, "true or false"),
    ({"title": "x"}, "output's name"),
    ({}, "give format"),
])
def test_bad_export_options_are_refused(op, word):
    refused({"op": "set_bom_options", "output": "BOM", **op}, word)


def test_an_output_without_general_gets_it_so_the_columns_count():
    j = job()
    done = run(j, {"op": "set_bom_columns", "output": "Bare BOM", "columns": ["Designator", "Quantity"]})
    assert "General item" in done[0]
    assert "IncludeVaultData=True" in j.item(3, "General")
    assert j.item(3, "VisibleOrder") == "Designator=120|Quantity=120"
    lines = j.text().split("\r\n")
    at = lines.index("Configuration3_Item1=CaptionAsName")
    assert lines[at + 1] == "Configuration3_Name2=General"
    assert lines[at + 3] == "Configuration3_Name3=VisibleOrder"


def test_pdf_settings():
    j = job()
    run(j, {"op": "set_container", "name": "Docs", "one_file_per_output": True, "pdf_a": "2b"})
    assert j.get(oe.PUBLISH, "PublishMethod1") == "1"
    assert j.get(oe.PUBLISH, "UseOutputNameForMulti1") == "1"
    assert j.get(oe.PUBLISH, "PDFACompliance1") == "PDF/A-2b"
    refused({"op": "set_container", "name": "Files", "pdf_a": "1b"}, "PDF containers")
    refused({"op": "set_container", "name": "Docs", "pdf_a": "4"}, "pdf_a")
    refused({"op": "set_container", "name": "Docs", "pdfa": "1b"}, "'pdfa'")
    refused({"op": "set_container", "name": "Docs", "subfolder": "output_name"}, "one_file_per_output")
    with pytest.raises(oe.OutJobError):
        j.set_container("Docs", file_name="x")


def test_a_folder_of_a_release_managed_pdf_container_counts():
    j = job()
    run(j, {"op": "set_container", "name": "Docs", "folder": "Out"})
    assert j.get(oe.PUBLISH, "ReleaseManaged1") == "0"
    refused({"op": "set_container", "name": "Docs", "folder": "Out", "release_managed": True}, "ignores")


def test_folder_settings():
    j = job()
    run(j, {"op": "set_container", "name": "Files", "timestamp_folder": True,
            "name_files_by_output": True, "subfolder": "output_name", "release_managed": False})
    assert j.get(oe.GENERATED, "TimestampFolder2") == "1"
    assert j.get(oe.GENERATED, "UseOutputName2") == "1"
    assert j.get(oe.PUBLISH, "OutputPathOutputer2") == "[Output Name]"
    assert j.get(oe.PUBLISH, "ReleaseManaged2") == "0"
    refused({"op": "set_container", "name": "Docs", "timestamp_folder": True}, "folder (generated")
    refused({"op": "set_container", "name": "Files", "folder": "a", "subfolder": "none"}, "one setting")


def test_a_time_stamp_folder_of_a_release_managed_container_is_refused():
    # Altium writes no stamped folder there, whatever the file says
    j = job()
    j.set(oe.PUBLISH, "ReleaseManaged2", "1")
    for extra in ({}, {"release_managed": True}):
        _, errors = oe.apply(j, [{"op": "set_container", "name": "Files", "timestamp_folder": True, **extra}])
        assert len(errors) == 1 and "release managed" in errors[0], errors
    run(j, {"op": "set_container", "name": "Files", "timestamp_folder": False})
    run(j, {"op": "set_container", "name": "Files", "timestamp_folder": True, "release_managed": False})
    assert j.get(oe.GENERATED, "TimestampFolder2") == "1"
    # and the other way round, but only when this call turns it on
    _, errors = oe.apply(j, [{"op": "set_container", "name": "Files", "release_managed": True}])
    assert len(errors) == 1 and "timestamp_folder" in errors[0], errors
    j.set(oe.PUBLISH, "ReleaseManaged2", "1")
    run(j, {"op": "set_container", "name": "Files", "release_managed": True})
    run(j, {"op": "add_container", "name": "Copied", "release_managed": True})


def test_a_time_stamp_folder_on_an_absolute_path_is_refused():
    j = job()
    j.set(oe.PUBLISH, "ReleaseManaged2", "0")
    j.set(oe.PUBLISH, "OutputBasePath2", "C:\\Fab")
    _, errors = oe.apply(j, [{"op": "set_container", "name": "Files", "timestamp_folder": True}])
    assert len(errors) == 1 and "absolute" in errors[0], errors
    run(j, {"op": "set_container", "name": "Files", "timestamp_folder": False})


def test_files_named_by_output_go_before_a_custom_file_name():
    # A custom name wins over the output's name in Altium while it is switched on
    j = job()
    j.set(oe.PUBLISH, "OutputFileNameMulti2", "=ProjectName+_BOM")
    j.set(oe.PUBLISH, "UseOutputNameForMulti2", "0")
    done = run(j, {"op": "set_container", "name": "Files", "name_files_by_output": True})
    assert j.get(oe.PUBLISH, "UseOutputNameForMulti2") == "1"
    assert j.get(oe.GENERATED, "UseOutputName2") == "1"
    assert "UseOutputNameForMulti" in str(done)
    # false must not wake a custom name that was switched off
    run(j, {"op": "set_container", "name": "Files", "name_files_by_output": False})
    assert j.get(oe.PUBLISH, "UseOutputNameForMulti2") == "1"
    assert j.get(oe.PUBLISH, "OutputFileNameMulti2") == "=ProjectName+_BOM"


def test_the_reader_says_when_a_custom_name_goes_before_the_outputs_name():
    j = job()
    j.set(oe.GENERATED, "UseOutputName2", "1")
    assert _container_summary(j, 2, "GeneratedFiles")["name_files_by_output"] is True
    j.set(oe.PUBLISH, "OutputFileNameMulti2", "=ProjectName")
    j.set(oe.PUBLISH, "UseOutputNameForMulti2", "0")
    assert _container_summary(j, 2, "GeneratedFiles")["name_files_by_output"] is False


def test_output_order():
    j = job()
    run(j, {"op": "set_output_order", "container": "Docs", "outputs": ["Bare BOM", "BOM"]})
    assert [o["name"] for o in j.container_order(1)] == ["Bare BOM", "BOM", "Sheets"]
    assert j.get(oe.GROUP, "OutputEnabled1_OutputMedium2") == "1"
    refused({"op": "set_output_order", "container": "Files", "outputs": ["Sheets"]}, "Sheets", "not in")
    refused({"op": "set_output_order", "container": "Docs", "outputs": ["BOM", "BOM"]}, "twice")
    refused({"op": "set_output_order", "container": "Nope", "outputs": ["BOM"]}, "Nope")


def test_variant_of_the_whole_file_and_of_one_output():
    j = job()
    run(j, {"op": "set_variant", "variant": "lite"}, variants=["Lite", "Full"])
    assert j.get(oe.GROUP, "VariantName") == "Lite"
    run(j, {"op": "set_variant", "variant": "Full", "output": "BOM"}, variants=["Lite", "Full"])
    assert j.get(oe.GROUP, "VariantScope") == "0"
    assert [j.get(oe.GROUP, f"OutputVariantName{n}") for n in (1, 2, 3)] == ["Full", "Lite", "Lite"]
    refused({"op": "set_variant", "variant": "Other"}, "Other", "Lite", variants=["Lite"])


def test_a_stale_variant_does_not_come_back_with_the_scope():
    j = job()
    run(j, {"op": "set_variant", "variant": "", "output": "Sheets"})
    assert j.get(oe.GROUP, "OutputVariantName1") == ""
    assert j.get(oe.GROUP, "OutputVariantName2") == "[No Variations]"


def test_project_variants(tmp_path):
    (tmp_path / "P.PrjPcb").write_text(
        "[Document1]\nDocumentPath=Docs.OutJob\n[ProjectVariant1]\nUniqueID=A\nDescription=Lite\n"
        "[Parameter1]\nName=x\n", encoding="utf-8")
    assert oe.project_variants(tmp_path / "Docs.OutJob") == ["Lite"]
    assert oe.project_variants(tmp_path / "Other.OutJob") is None


def test_bytes_and_line_ends_are_kept(tmp_path):
    path = tmp_path / "Docs.OutJob"
    raw = b"\xef\xbb\xbf" + JOB.replace("Part Code", "Pärt").encode("utf-8")
    path.write_bytes(raw)
    j = oe.read(path)
    run(j, {"op": "set_output_order", "container": "Docs", "outputs": ["BOM"]})
    oe.write(path, j)
    assert path.read_bytes() == raw


def test_the_parser_reports_the_settings(tmp_path):
    path = tmp_path / "Docs.OutJob"
    path.write_bytes(JOB.encode("utf-8"))
    out = parse_outjob(path, include_raw=False)
    assert out["variant_scope"] == "whole_file"
    docs, files = out["containers"]
    assert docs["output_order"] == ["BOM", "Sheets", "Bare BOM"]
    assert docs["one_file_per_output"] is False and docs["pdf_a"] == "off"
    assert docs["subfolder"] == "output_type"
    assert files["timestamp_folder"] is False and files["name_files_by_output"] is False
    bom = out["outputs"][0]["bom"]
    assert bom == {"columns": ["Comment", "Designator", "Part Code"], "grouping": ["Comment"],
                   "sorting": [{"column": "Designator", "descending": False}],
                   "format": "excel_automation", "template": "", "not_fitted": False, "quantity": 1,
                   "view": "base"}
    assert out["outputs"][2]["bom"]["grouping"] is None
    assert "bom" not in out["outputs"][1]


def test_output_check_looks_where_one_pdf_per_output_goes(tmp_path):
    j = job()
    run(j, {"op": "set_container", "name": "Docs", "folder": "Pdf", "one_file_per_output": True})
    j.set(oe.PUBLISH, "OutputPathOutputer1", "[Output Custom]")
    j.set(oe.PUBLISH, "OutputPathOutputerValue1", "Each")
    path = tmp_path / "Docs.OutJob"
    oe.write(path, j)
    (tmp_path / "P.PrjPcb").write_text("[Design]\n[Document1]\nDocumentPath=Docs.OutJob\n", encoding="utf-8")
    target, = output_check.targets(str(path), ["Docs"])
    assert target.folder == tmp_path / "Pdf" / "Each" and target.own
    (target.folder).mkdir(parents=True)
    (target.folder / "BOM.pdf").write_bytes(b"x")
    (target.folder / "notes.csv").write_bytes(b"x")
    seen = []
    original = output_check.locked_files
    output_check.locked_files = lambda paths: seen.extend(paths) or []
    try:
        output_check.blocked_targets([target])
    finally:
        output_check.locked_files = original
    assert seen == [target.folder / "BOM.pdf"]


def from_bom_document(j):
    """The output without a General item, sourced from a BOM document."""
    j.set(oe.GROUP, "OutputDocumentPath3", "[ActiveBOM Document]")
    return j


@pytest.mark.parametrize("op", [
    {"op": "set_bom_options", "format": "csv"},
    {"op": "set_bom_columns", "columns": ["Designator"]},
    {"op": "set_bom_grouping", "columns": []},
    {"op": "set_bom_sorting", "columns": []},
])
def test_an_edit_that_would_drop_the_bom_documents_settings_is_refused(op):
    j = from_bom_document(job())
    before = j.text()
    done, errors = oe.apply(j, [{**op, "output": "Bare BOM"}])
    assert not done and "replace_bom_document_settings" in errors[0]
    assert j.text() == before


def test_opting_in_lists_what_applies_instead_of_the_bom_document():
    j = from_bom_document(job())
    done = run(j, {"op": "set_bom_options", "output": "Bare BOM", "format": "csv",
                   "replace_bom_document_settings": True})
    for words in ("columns Comment, Description, Designator, Footprint, LibRef, Quantity",
                  "grouped by nothing", "sorted by Altium's own order", "filter none",
                  "not fitted left out", "quantity 1"):
        assert words in done[0]


def test_add_does_not_start_from_the_defaults_on_a_bom_document_source():
    j = from_bom_document(job())
    done, errors = oe.apply(j, [{"op": "set_bom_columns", "output": "Bare BOM", "add": ["Quantity"],
                                 "replace_bom_document_settings": True}])
    assert not done and "give columns" in errors[0]


def test_the_parser_claims_no_columns_for_a_bom_document_source(tmp_path):
    path = tmp_path / "Docs.OutJob"
    oe.write(path, from_bom_document(job()))
    bom = parse_outjob(path, include_raw=False)["outputs"][2]["bom"]
    assert bom["source"] == "from the BOM document"
    assert bom["columns"] is None and bom["grouping"] is None and bom["sorting"] is None


def test_a_new_pdf_container_with_only_a_file_name_stays_release_managed():
    j = job()
    run(j, {"op": "add_container", "name": "More", "type": "pdf", "file_name": "more"})
    assert j.get(oe.PUBLISH, "ReleaseManaged3") == "1"
    done = run(j, {"op": "add_container", "name": "Third", "type": "pdf", "folder": "Third"})
    assert j.get(oe.PUBLISH, "ReleaseManaged4") == "0"
    assert "release managed turned off" in done[0]


def test_a_folder_that_changes_more_says_so():
    done = run(job(), {"op": "set_container", "name": "Docs", "folder": "Out"})
    assert "release managed turned off" in done[0]
    assert "OutputPathOutputer '[Output Type]' -> '[Output Custom]'" in done[0]


def test_one_file_again_takes_a_file_name_in_the_same_operation():
    j = job()
    run(j, {"op": "set_container", "name": "Docs", "one_file_per_output": True})
    run(j, {"op": "add_container", "name": "Copy", "type": "pdf", "folder": "c",
            "one_file_per_output": False, "file_name": "c"})
    assert j.get(oe.PUBLISH, "OutputFileName3") == "c.PDF"
    run(j, {"op": "set_container", "name": "Docs", "one_file_per_output": False, "file_name": "all"})
    assert j.get(oe.PUBLISH, "OutputFileName1") == "all.PDF"
    done, errors = oe.apply(j, [{"op": "set_container", "name": "Docs", "one_file_per_output": True,
                                 "file_name": "all"}])
    assert not done and "one PDF per output" in errors[0]


def test_variants_from_a_configuration_are_not_touched():
    j = job()
    j.set(oe.GROUP, "VariantScope", "2")
    before = j.text()
    for op in ({"variant": "Lite", "output": "BOM"}, {"variant": "Lite"}):
        done, errors = oe.apply(j, [{"op": "set_variant", **op}])
        assert not done and "configuration" in errors[0]
    assert j.text() == before


def test_other_changes_are_named():
    j = job()
    j.set_item(1, "General", j.item(1, "General").replace("TemplateVaultGuid=", "TemplateVaultGuid=G"))
    done = run(j, {"op": "set_bom_options", "output": "BOM", "template": "t.xlsx"})
    assert "TemplateVaultGuid" in done[0]
    j = job()
    done = run(j, {"op": "set_bom_columns", "output": "BOM", "columns": ["Designator"]})
    assert "VisibleOrder_Base" in done[0]
    j = job()
    j.set(oe.GROUP, "VariantScope", "0")
    assert "no longer" in run(j, {"op": "set_variant", "variant": ""})[0]
    j = job()
    j.set(oe.GROUP, "TargetOutputMedium", "Files")
    assert "TargetOutputMedium" in run(j, {"op": "remove_container", "name": "Files"})[0]


@pytest.mark.parametrize("managed, base", [("1", ""), ("0", "")])
def test_the_shared_output_folder_is_not_the_containers_own(tmp_path, managed, base):
    j = job()
    j.set(oe.PUBLISH, "PublishMethod1", "1")
    j.set(oe.PUBLISH, "ReleaseManaged1", managed)
    j.set(oe.PUBLISH, "OutputBasePath1", base)
    path = tmp_path / "Docs.OutJob"
    oe.write(path, j)
    (tmp_path / "P.PrjPcb").write_text("[Design]\n[Document1]\nDocumentPath=Docs.OutJob\n", encoding="utf-8")
    target, = output_check.targets(str(path), ["Docs"])
    assert target.folder and not target.own
