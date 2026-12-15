"""Look at a Draftsman drawing without the screen: find the OutJob container
that publishes it to PDF, find the PDF the run wrote, and render its pages
(or an area of one) to PNG; or, without such a container, cut the pages
PcbDrawing:ExportToBitmap wrote to the same shape.

Pure Python apart from the publish / export itself, which
render_harness_drawing runs through the bridge (run_output_jobs,
export_drawing_bitmap). PDF pages are rendered with pypdfium2.
"""

from __future__ import annotations

import configparser
import io
import re
import time
from pathlib import Path

from outjob_parser import parse_outjob

# Draftsman's output type in an OutJob
DRAWING_OUTPUT_TYPES = {"pcbdrawing"}
MAX_WIDTH_PX = 1600  # default width of a rendered page or area
MAX_DPI = 600.0
# Widest page PcbDrawing:ExportToBitmap is asked for (an A0 page at 600 dpi
# would be ~28000 px; an area render beyond this is upscaled less)
MAX_EXPORT_PX = 12000


class RenderError(ValueError):
    pass


def _project_outjobs(drawing: Path) -> list[Path]:
    """OutJobs a project in the drawing's folder lists (the project holding
    the drawing first), then any other OutJob in that folder."""
    folder = drawing.parent
    listed: list[Path] = []
    projects = sorted(folder.glob("*.PrjHar")) + sorted(folder.glob("*.PrjPcb"))
    projects.sort(key=lambda p: drawing.name.lower() not in _read(p).lower())
    for prj in projects:
        for line in _read(prj).splitlines():
            if line.lower().startswith("documentpath=") and line.lower().endswith(
                ".outjob"
            ):
                p = Path(line.split("=", 1)[1].strip())
                p = p if p.is_absolute() else folder / p
                if p.exists() and p not in listed:
                    listed.append(p)
    for p in sorted(folder.glob("*.OutJob")):
        if p not in listed:
            listed.append(p)
    return listed


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def find_publish_container(
    drawing: Path, outjob_path: str = "", container: str = ""
) -> dict:
    """The OutJob and Publish container that print the drawing: {outjob,
    container, output_dir}. A container given by name is used as is;
    otherwise the first Publish container connected to a Draftsman output
    whose document is the drawing or unset (all drawings of the project)."""
    outjobs = [Path(outjob_path)] if outjob_path else _project_outjobs(drawing)
    if not outjobs:
        raise RenderError(
            f"no OutJob found for {drawing.name}: add one to its project with a "
            "Publish (PDF) container connected to a Draftsman output"
        )
    tried = []
    for oj in outjobs:
        try:
            parsed = parse_outjob(oj, include_raw=False)
        except (OSError, ValueError, KeyError, configparser.Error) as e:
            # an unreadable OutJob: try the next one
            tried.append(f"{oj.name}: {e}")
            continue
        containers = {c["name"]: c for c in parsed.get("containers", [])}
        names: list[str] = []
        if container:
            if container in containers:
                names = [container]
        else:
            for out in parsed.get("outputs", []):
                if (out.get("type") or "").lower() not in DRAWING_OUTPUT_TYPES:
                    continue
                doc = out.get("document_path") or ""
                if doc and Path(doc).name.lower() != drawing.name.lower():
                    continue
                for name in out.get("connected_containers") or []:
                    c = containers.get(name)
                    if (
                        c
                        and (c.get("type") or "").lower() == "publish"
                        and name not in names
                    ):
                        names.append(name)
        if names:
            c = containers[names[0]]
            out_dir = _output_dir(c, oj)
            found = {
                "outjob": str(oj),
                "container": names[0],
                "output_dir": str(out_dir),
            }
            if c.get("file_name"):
                found["output_file"] = str(out_dir / c["file_name"])
            return found
        tried.append(f"{oj.name}: no Publish container prints Draftsman drawings")
    raise RenderError(
        "no OutJob container publishes this drawing to PDF ("
        + "; ".join(tried)
        + "): add a Publish container connected to a Draftsman output, or name one"
    )


def _output_dir(container: dict, outjob: Path) -> Path:
    """Where Altium writes the container's PDF: its base path, relative to the
    OutJob's project folder (Altium writes a PDF to the base path alone).
    OutputFilePath only caches the last run's file, and an OutJob copied from
    another project keeps that project's, so it is the fallback only."""
    base = container.get("base_path")
    if base:
        return outjob.parent / base.replace("\\", "/").removeprefix("./")
    for key in ("output_path", "relative_output_path"):
        p = container.get(key)
        if p:
            p = Path(p)
            return p.parent if p.suffix.lower() == ".pdf" else p
    return outjob.parent


def newest_pdf(folder: Path, since: float) -> Path | None:
    """The newest PDF in the folder written at or after `since` (epoch s)."""
    best = None
    if not folder.exists():
        return None
    for p in folder.glob("*.[pP][dD][fF]"):
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if m >= since - 1 and (best is None or m > best[0]):
            best = (m, p)
    return best[1] if best else None


def wait_for_pdf(folder: Path, since: float, timeout: float = 90.0) -> Path | None:
    """Wait until a PDF written since `since` exists and its size holds still."""
    end = time.time() + timeout
    last = None
    while time.time() < end:
        p = newest_pdf(folder, since)
        if p is not None:
            size = p.stat().st_size
            if last == (p, size) and size > 0:
                return p
            last = (p, size)
        time.sleep(0.5)
    return None


def bitmap_export_width(
    page_sizes_mm: list[tuple[float, float]],
    pages: list[int] | None = None,
    area: dict | None = None,
    dpi: float | None = None,
    max_width_px: int = MAX_WIDTH_PX,
) -> int:
    """The MaxWidth to ask PcbDrawing:ExportToBitmap for, so that the pages
    (or the area) asked for get the resolution render_pages would give them:
    max_width_px wide, or dpi; at most MAX_DPI, and never above
    MAX_EXPORT_PX (Altium draws the whole page at that width). Altium
    scales the page (up too) to fit MaxWidth x MaxHeight
    (BitmapExportingService.SaveToBitmap), at 96 dpi when neither is given."""
    if area:
        n = int(area.get("page", 1))
        box = area.get("area") or []
        if not 1 <= n <= len(page_sizes_mm) or len(box) != 4:
            raise RenderError('area needs {"page": n, "area": [x1, y1, x2, y2]} (mm)')
        w_mm = page_sizes_mm[n - 1][0]
        d = dpi or min(MAX_DPI, max_width_px / max(abs(box[2] - box[0]) / 25.4, 1e-3))
        width = w_mm / 25.4 * d
    else:
        wanted = pages or range(1, len(page_sizes_mm) + 1)
        widths = [page_sizes_mm[p - 1][0] for p in wanted if 1 <= p <= len(page_sizes_mm)]
        if not widths:
            raise RenderError(f"pages {list(wanted)}: the drawing has {len(page_sizes_mm)} pages")
        width = max(w / 25.4 * dpi for w in widths) if dpi else max_width_px
    return int(min(max(width, 200), MAX_EXPORT_PX))


def render_bitmaps(
    pngs: list[Path],
    page_sizes_mm: list[tuple[float, float]],
    pages: list[int] | None = None,
    area: dict | None = None,
    dpi: float | None = None,
    max_width_px: int = MAX_WIDTH_PX,
) -> tuple[list[dict], list[bytes]]:
    """render_pages for the per-page PNGs PcbDrawing:ExportToBitmap wrote
    (pngs[i] = page i + 1, the whole page). An area is cropped from its
    page; a page wider than max_width_px (or than dpi gives) is scaled down."""
    from PIL import Image

    n = len(pngs)
    if area:
        box = area.get("area")
        if not box or len(box) != 4:
            raise RenderError('area needs {"page": n, "area": [x1, y1, x2, y2]} (mm)')
        todo = [(int(area.get("page", 1)), [float(v) for v in box])]
    else:
        todo = [(p, None) for p in (pages or range(1, n + 1))]
    info: list[dict] = []
    images: list[bytes] = []
    for page_no, box in todo:
        if not 1 <= page_no <= n:
            raise RenderError(f"page {page_no}: the drawing has {n} pages")
        w_mm, h_mm = page_sizes_mm[page_no - 1]
        with Image.open(pngs[page_no - 1]) as src:
            im = src.convert("RGB")
        px_per_mm = im.width / w_mm
        if box:
            x1, y1, x2, y2 = (min(box[0], box[2]), min(box[1], box[3]),
                              max(box[0], box[2]), max(box[1], box[3]))
            # PNG rows run top-down; the area is given y up
            im = im.crop((
                round(max(x1, 0) * px_per_mm), round(max(h_mm - y2, 0) * px_per_mm),
                round(min(x2, w_mm) * px_per_mm), round(min(h_mm - y1, h_mm) * px_per_mm),
            ))
            target = (x2 - x1) / 25.4 * dpi if dpi else max_width_px
        else:
            target = w_mm / 25.4 * dpi if dpi else max_width_px
        if im.width > target > 0:
            im = im.resize((round(target), max(1, round(im.height * target / im.width))),
                           Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        images.append(buf.getvalue())
        span_mm = (box[2] - box[0]) if box else w_mm
        entry = {
            "page": page_no,
            "page_mm": [round(w_mm, 1), round(h_mm, 1)],
            "dpi": round(im.width / (abs(span_mm) / 25.4), 1),
            "px": list(im.size),
        }
        if box:
            entry["area_mm"] = box
        info.append(entry)
    return info, images


def page_bitmaps(folder: Path, ext: str = "png") -> list[Path]:
    """The '<name> - page<n>.<ext>' files ExportToBitmap (png) or
    ExportToSvg (svg) wrote into a folder of their own, by page number."""
    found = []
    for f in folder.glob(f"*.{ext}"):
        m = re.search(rf"page(\d+)\.{ext}$", f.name, re.IGNORECASE)
        if m:
            found.append((int(m.group(1)), f))
    return [f for _, f in sorted(found)]


def svg_pages_to_png(svgs: list[Path], needed: list[int], width_px: int) -> list[Path]:
    """PNG files beside the SVG pages ExportToSvg wrote, width_px wide, for
    the 1-based pages in needed (the others are listed but not drawn:
    render_bitmaps opens only the pages it is asked for). Drawn with resvg."""
    try:
        import resvg_py
    except ImportError as e:
        raise RenderError(f"the SVG route needs the resvg-py package: {e}") from None
    pngs = [svg.with_suffix(".png") for svg in svgs]
    for page_no in sorted(set(needed)):
        if not 1 <= page_no <= len(svgs):
            raise RenderError(f"page {page_no}: Altium wrote {len(svgs)} SVG pages")
        png = resvg_py.svg_to_bytes(svg_path=str(svgs[page_no - 1]), width=int(width_px))
        pngs[page_no - 1].write_bytes(bytes(png))
    return pngs


def render_pages(
    pdf: Path,
    pages: list[int] | None = None,
    area: dict | None = None,
    dpi: float | None = None,
    max_width_px: int = MAX_WIDTH_PX,
) -> tuple[list[dict], list[bytes]]:
    """PNG images of the requested pages (1-based; default all), or of an
    area {"page": n, "area": [x1, y1, x2, y2]} (mm from the page's bottom-left
    corner, y up). Without dpi a page is fitted to max_width_px wide and an
    area zoomed to max_width_px (at most 600 dpi)."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf))
    try:
        n = len(doc)
        info: list[dict] = []
        images: list[bytes] = []
        if area:
            page_no = int(area.get("page", 1))
            box = area.get("area")
            if not box or len(box) != 4:
                raise RenderError(
                    'area needs {"page": n, "area": [x1, y1, x2, y2]} (mm)'
                )
            todo = [(page_no, [float(v) for v in box])]
        else:
            todo = [(p, None) for p in (pages or range(1, n + 1))]
        for page_no, box in todo:
            if not 1 <= page_no <= n:
                raise RenderError(f"page {page_no}: the PDF has {n} pages")
            page = doc[page_no - 1]
            w_pt, h_pt = page.get_size()
            w_mm, h_mm = w_pt / 72 * 25.4, h_pt / 72 * 25.4
            if box:
                x1, y1, x2, y2 = (
                    min(box[0], box[2]),
                    min(box[1], box[3]),
                    max(box[0], box[2]),
                    max(box[1], box[3]),
                )
                d = dpi or min(MAX_DPI, max_width_px / max((x2 - x1) / 25.4, 1e-3))
                scale = d / 72
                # crop in points: left, bottom, right, top margins
                crop = (
                    max(x1, 0) / 25.4 * 72,
                    max(y1, 0) / 25.4 * 72,
                    max(w_mm - x2, 0) / 25.4 * 72,
                    max(h_mm - y2, 0) / 25.4 * 72,
                )
                bitmap = page.render(scale=scale, crop=crop)
            else:
                d = dpi or max_width_px / (w_mm / 25.4)
                scale = d / 72
                bitmap = page.render(scale=scale)
            im = bitmap.to_pil()
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            images.append(buf.getvalue())
            entry = {
                "page": page_no,
                "page_mm": [round(w_mm, 1), round(h_mm, 1)],
                "dpi": round(d, 1),
                "px": list(im.size),
            }
            if box:
                entry["area_mm"] = box
            info.append(entry)
        return info, images
    finally:
        doc.close()
