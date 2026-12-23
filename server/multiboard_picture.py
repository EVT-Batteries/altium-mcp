"""The PNG of a multi-board schematic, drawn from Altium's PDF export of it.

Altium's own bitmap export draws only the sheet frame and the grid, so Altium
is asked for a PDF and one of its pages is rendered here, with the renderer
render_harness_drawing uses (drawing_render.render_pages).
"""

from pathlib import Path

from drawing_render import render_pages

# Largest side a caller may ask for
MAX_PIXELS = 20000
# Longest side when the caller gives no limit
DEFAULT_PIXELS = 4000
# Largest picture: the renderer holds it uncompressed, 3 to 4 bytes a pixel
MAX_TOTAL_PIXELS = 50_000_000


def page_to_png(
    pdf: Path, png: Path, page: int, max_width: int = 0, max_height: int = 0
) -> list[int]:
    """Write page (1-based) of pdf as png, as large as fits into max_width x
    max_height (0 = no limit on that side; both 0 = longest side
    DEFAULT_PIXELS). Returns [width, height] in pixels."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf))
    try:
        if not 1 <= page <= len(doc):
            raise ValueError(f"page {page}: Altium's PDF has {len(doc)} pages")
        width, height = doc[page - 1].get_size()  # points
    finally:
        doc.close()
    if not (max_width or max_height):
        max_width = max_height = DEFAULT_PIXELS
    # The renderer rounds each side up: aim a hair below the limit, not above it
    scale = min(
        limit * (1 - 1e-9) / points
        for limit, points in ((max_width, width), (max_height, height))
        if limit
    )
    pixels = (width * scale) * (height * scale)
    if pixels > MAX_TOTAL_PIXELS:
        raise ValueError(
            f"the picture would have {pixels / 1e6:.0f} million pixels, more than "
            f"{MAX_TOTAL_PIXELS // 1_000_000} million: pass a smaller max_width or "
            "max_height"
        )
    info, images = render_pages(pdf, pages=[page], dpi=scale * 72)
    png.write_bytes(images[0])
    return info[0]["px"]
