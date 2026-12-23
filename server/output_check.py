"""What run_output_jobs writes: refuse a locked target before the run (Altium's
error dialog would block the bridge), then compare each container's target
folder before and after it.

Read from the saved OutJob and project files; no Altium needed. The folder
rules are those of Altium's OutputMediumSettings.GetOutputPath. Where the
folder or a name cannot be known, nothing is claimed.
"""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

import outjob_edit

GRACE_S = 10.0  # wait for a first file after the command returned
SETTLE_S = 60.0  # and for the files to stop changing
POLL_S = 1.0
MAX_FILES = 20000
MAX_LISTED = 100

# What Altium or its projects change besides outputs
_SKIP_DIRS = {"history", "__previews", ".git"}
_SKIP_SUFFIXES = {".schdoc", ".pcbdoc", ".schlib", ".pcblib", ".wirdoc", ".ldrdoc", ".hardwf",
                  ".mbsdoc", ".mbadoc", ".bomdoc", ".outjob", ".dblib", ".tmp", ".log"}
# Altium's own log of every generated files run, not an output
_SKIP_NAMES = {"status report.txt"}
# Files of an output folder that another program may hold open
_REPORT_SUFFIXES = {".pdf", ".xlsx", ".xlsm", ".xls", ".csv", ".htm", ".html", ".docx"}


@dataclass
class Target:
    name: str
    kind: str  # "GeneratedFiles" or "Publish"
    folder: Path | None = None
    pdf: Path | None = None  # the PDF, when the OutJob names it
    own: bool = False  # a custom subfolder no other container writes to
    copies: bool = False  # only archive or copy outputs: they may write nothing new
    reason: str = ""  # why the folder is unknown


def _read_text(path: Path) -> str:
    try:
        return outjob_edit.decode(path.read_bytes())[0]
    except OSError:
        return ""


def _absolute(folder: Path, value: str) -> Path:
    return Path(os.path.normpath(folder / value.replace("/", "\\")))


def _project(outjob: Path) -> tuple[Path, dict[str, str]] | None:
    """(project file, its [Design] keys) of the project that lists the OutJob,
    when the projects that do agree."""
    found = []
    wanted = os.path.normcase(str(outjob))
    for folder in [outjob.parent, *list(outjob.parent.parents)[:2]]:
        for project in sorted(folder.glob("*.Prj*")):
            if project.suffix.lower().endswith("structure"):
                continue
            listed, design, section = False, {}, ""
            for line in _read_text(project).splitlines():
                key, eq, value = line.partition("=")
                if line.startswith("["):
                    section = line.strip().lower()
                elif eq and key == "DocumentPath":
                    listed |= os.path.normcase(str(_absolute(folder, value))) == wanted
                elif eq and section == "[design]":
                    design[key] = value
            if listed:
                found.append((project, design))
        if found:
            break
    if len({(str(p.parent).lower(), d.get("OutputPath", "").lower(),
             d.get("TimestampOutput", "0")) for p, d in found}) != 1:
        return None
    return found[0]


def _pdf_name(job: outjob_edit.OutJob, m: int) -> str:
    """The PDF's file name, or '' when Altium decides it (the rules of
    PublishTargetFile in other_utils.pas)."""
    def get(key: str, default: str = "") -> str:
        return job.get(outjob_edit.PUBLISH, f"{key}{m}", default)

    method = get("PublishMethod", "0")
    if method == "0":
        name = (get("OutputFileNameSpecial") or get("OutputFileName")
                or get("OutputFilePath").replace("/", "\\").rsplit("\\", 1)[-1])
    elif method == "1" and get("UseOutputNameForMulti", "0") == "0":
        name = get("OutputFileNameMulti")
    else:
        return ""
    if not name or name.startswith("="):
        return ""
    return name if Path(name).suffix else name + ".PDF"


def _target(job: outjob_edit.OutJob, outjob: Path, name: str, kind: str, m: int) -> Target:
    def get(key: str, default: str = "", section: str = outjob_edit.PUBLISH) -> str:
        return job.get(section, f"{key}{m}", default)

    def generated(key: str, default: str = "") -> str:
        return get(key, default, outjob_edit.GENERATED)

    target = Target(name, kind)
    managed = get("ReleaseManaged", None)
    if managed is None:
        target.reason = "the OutJob does not say whether the container is release managed"
        return target
    managed = managed != "0"
    project = _project(outjob)
    path, design = project or (None, {})
    base = "" if managed else get("OutputBasePath").replace("$(CONFNAME)", "")
    if "=" in base:
        # an expression or a plain name: the folder above it holds either
        base = base.split("=", 1)[0].rpartition("\\")[0]
        if not base:
            target.reason = "the base path starts with an expression"
            return target
    # an empty base path is the project's output path
    if not base:
        if project is None:
            target.reason = "no single project file beside the OutJob lists it"
            return target
        base = (design.get("OutputPath", "").replace("$(CONFNAME)", "")
                or f"Project Outputs for {path.stem}")
    if managed and job.get(outjob_edit.GROUP, "CurrentConfigurationName"):
        target.reason = "the OutJob releases a configuration"
        return target
    if not Path(base).is_absolute():
        if project is None:
            target.reason = "no single project file beside the OutJob lists it"
            return target
        stamped = generated("TimestampFolder", design.get("TimestampOutput", "0"))
        if not managed and kind == "GeneratedFiles" and stamped != "0":
            target.reason = "Altium writes to a new folder with a time stamp"
            return target
    folder = _absolute(path.parent if project else outjob.parent, base)
    media = get("OutputPathMedia")
    # Generated files go to base path + custom folder; one PDF to the base
    # path, but one PDF per output as generated files do
    multi = kind == "Publish" and get("PublishMethod") == "1"
    custom = get("OutputPathOutputerValue")
    if ((kind == "GeneratedFiles" or multi) and not media
            and get("OutputPathOutputer") == "[Output Custom]"
            and generated("SeparateFolderForEachOutput", "1") != "0"
            # Altium makes one file name of the value, and '=' is an expression
            and custom not in ("", ".", "..") and not custom.startswith("=")
            and not any(c in custom for c in '\\/:*?"<>|[')):
        folder = folder / custom
        target.own = True
    # PDFs named by their outputs, in a folder of the container's own
    # (the OutJob's own base path: an empty one is the project's shared folder)
    target.own |= multi and not managed and not media and get("OutputBasePath").strip(".\\/") != ""
    target.folder = folder
    if kind == "Publish" and not media and (file_name := _pdf_name(job, m)):
        target.pdf = folder / file_name
    return target


def _copies_only(job: outjob_edit.OutJob, m: int) -> bool:
    """True when the container's outputs are all archive or copy outputs."""
    found, n = [], 1
    while (kind := job.get(outjob_edit.GROUP, f"OutputType{n}")) is not None:
        if job.get(outjob_edit.GROUP, f"OutputEnabled{n}_OutputMedium{m}", "0") != "0":
            category = job.get(outjob_edit.GROUP, f"OutputCategory{n}", "")
            found.append(category == "PostProcess"
                         or any(w in kind.lower() for w in ("copy", "archiv", "package")))
        n += 1
    return bool(found) and all(found)


def targets(outjob_path: str, container_names: list) -> list[Target]:
    """The requested folder and PDF containers of a saved OutJob."""
    outjob = Path(outjob_path).resolve() if outjob_path else None
    if outjob is None or not outjob.is_file():
        return []
    try:
        job = outjob_edit.read(outjob, "replace")
    except (OSError, outjob_edit.OutJobError):
        return []
    every = []
    for c in job.containers():
        if c["type"] in ("GeneratedFiles", "Publish"):
            every.append(_target(job, outjob, c["name"], c["type"], c["index"]))
            every[-1].copies = _copies_only(job, c["index"])
    for t in every:
        t.own = t.own and not any(o is not t and o.folder and _overlaps(t.folder, o.folder)
                                  for o in every)
    return [t for t in every if t.name in container_names]


def change_time(path: str) -> int | None:
    """NTFS change time: it moves on every write, also by a copy that keeps the
    source's size and time. None where it cannot be read."""
    class Basic(ctypes.Structure):
        _fields_ = [(n, ctypes.c_longlong) for n in ("created", "read", "written", "changed")]
        _fields_.append(("attributes", wintypes.DWORD))

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError):
        return None
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    # attributes only (no sharing conflict), shared with everyone
    handle = kernel32.CreateFileW(path, 0x80, 7, None, 3, 0x02000000, None)
    if handle is None or handle == wintypes.HANDLE(-1).value:
        return None
    info = Basic()
    try:
        ok = kernel32.GetFileInformationByHandleEx(handle, 0, ctypes.byref(info), ctypes.sizeof(info))
    finally:
        kernel32.CloseHandle(handle)
    return info.changed if ok and info.changed else None


def snapshot(folder: Path) -> dict[str, tuple] | None:
    """{path: (size, time, change time)} of the output files under folder; None
    when there are too many to compare."""
    files: dict[str, tuple] = {}
    stack = [str(folder)]
    while stack:
        try:
            with os.scandir(stack.pop()) as scan:
                entries = list(scan)
        except OSError:
            continue
        for entry in entries:
            name = entry.name.lower()
            try:
                if entry.is_dir(follow_symlinks=False):
                    if name not in _SKIP_DIRS and not name.startswith("project logs for"):
                        stack.append(entry.path)
                    continue
                suffix = os.path.splitext(name)[1]
                if (suffix in _SKIP_SUFFIXES or suffix.startswith(".prj")
                        or name.startswith("~$") or name in _SKIP_NAMES):
                    continue
                info = entry.stat()
            except OSError:
                continue
            files[entry.path] = (info.st_size, info.st_mtime_ns, change_time(entry.path))
            if len(files) > MAX_FILES:
                return None
    return files


def locked_files(paths) -> list[str]:
    """Those of the existing files that cannot be opened for writing. Opening
    changes neither their content nor their time."""
    locked = []
    for path in paths:
        try:
            with open(path, "r+b"):
                pass
        except FileNotFoundError:
            continue
        except OSError:
            locked.append(str(path))
    return locked


def _own_reports(folder: Path) -> list[Path]:
    """The reports directly in folder, without the read-only ones: those are
    archived, not the next run's."""
    try:
        return [p for p in folder.iterdir() if p.suffix.lower() in _REPORT_SUFFIXES
                and not p.name.startswith("~$") and p.is_file() and os.access(p, os.W_OK)]
    except OSError:
        return []


def blocked_targets(found: list[Target]) -> list[str]:
    """Locked files the run would overwrite: the PDFs the OutJob names (read-only
    ones too), and the reports in a folder that is one container's alone."""
    paths: set[Path] = {t.pdf for t in found if t.pdf}
    for t in found:
        if t.own:
            paths.update(p for p in _own_reports(t.folder)
                         if t.kind == "GeneratedFiles" or p.suffix.lower() == ".pdf")
    return locked_files(sorted(paths))


def before_run(found: list[Target]) -> dict[str, dict | None]:
    return {t.name: snapshot(t.folder) if t.folder else None for t in found}


def _wait_for_files(watched: list[Target], before: dict) -> tuple[dict, bool]:
    """The changed files per container (None: too many to compare), once they
    stop changing; True when they still changed at the time limit."""
    start = time.monotonic()
    last = None
    while True:
        changed, state = {}, {}
        for t in watched:
            after = snapshot(t.folder)
            files = None if after is None else sorted(
                f for f, value in after.items() if before[t.name].get(f) != value
                and (t.kind != "Publish" or f.lower().endswith(".pdf")))
            changed[t.name] = files
            state[t.name] = files and [(f, after[f]) for f in files]
        waited = time.monotonic() - start
        missing = any(c == [] for c in changed.values())
        if state == last and (not missing or waited >= GRACE_S):
            return changed, False
        if waited >= SETTLE_S:
            return changed, True
        last = state
        time.sleep(POLL_S)


def _overlaps(a: Path, b: Path) -> bool:
    x, y = (os.path.normcase(str(p)).rstrip("\\") + "\\" for p in (a, b))
    return x.startswith(y) or y.startswith(x)


def check_results(result: dict, found: list[Target], before: dict) -> None:
    """Add to Altium's per-container results what each container wrote, and
    fail a folder container that wrote nothing."""
    rows = {r.get("container_name"): r for r in result.get("container_results", [])
            if isinstance(r, dict) and r.get("success")}
    ran = [t for t in found if t.name in rows]
    for t in ran:
        if t.kind == "GeneratedFiles" and before.get(t.name) is None:
            reason = t.reason or f"more than {MAX_FILES} files in {t.folder}"
            rows[t.name]["output_verified"] = False
            rows[t.name]["note"] = ("The target folder cannot be determined or compared "
                                    f"({reason}), so the output was not checked")
    # A PDF container Altium names itself is looked at too, but never failed:
    # Altium may still be writing it
    watched = [t for t in ran if before.get(t.name) is not None
               and (t.kind == "GeneratedFiles" or not rows[t.name].get("output_verified"))]
    if not watched:
        return
    changed, unsettled = _wait_for_files(watched, before)
    pdfs = {os.path.normcase(str(t.pdf)) for t in found if t.pdf}
    for t in watched:
        row, files = rows[t.name], changed[t.name]
        if files is None:
            continue
        files = [f for f in files if os.path.normcase(f) not in pdfs]
        row["output_folder"] = str(t.folder)
        if not files:
            blind = any(state[2] is None for state in before[t.name].values())
            if t.kind == "GeneratedFiles" and (t.copies or blind):
                row["output_verified"] = False
                row["note"] = ("No new or changed file was seen; " + (
                    "an archive or copy output may leave the files as they were" if t.copies
                    else "the change time of the files cannot be read"))
            elif t.kind == "GeneratedFiles":
                row["success"] = False
                row["output_verified"] = False
                row["error"] = (f"No file was written or changed in {t.folder}; check that an output "
                                "is enabled for this container and Altium's Messages panel")
            continue
        row["files_written"] = files[:MAX_LISTED]
        row["files_written_count"] = len(files)
        others = [o.name for o in ran if o is not t and o.folder and not o.pdf
                  and _overlaps(t.folder, o.folder)]
        row["output_verified"] = not (others or unsettled)
        if others:
            row["note"] = (f"The folder is shared with {', '.join(others)}, so the files listed "
                           "may be from any of them")
        elif unsettled:
            row["note"] = "Files were still changing when the check ended"
    count = sum(bool(r.get("success")) for r in result.get("container_results", []))
    result["successful_containers"] = count
    result["success"] = count > 0
