"""Crop Mercado Libre inbound product labels out of the seller-center PDF.

The ``/api/shipping/inbounds/{id}/labeling/inventories`` endpoint returns an
A4 PDF in which every requested ``inventory_id`` gets one 6x4" label drawn
inside a filled black border.  We locate that border and crop each label into
a standalone PNG (600 dpi), mirroring the standalone ``pdf_labels_to_word.py``
tooling already used for these labels.
"""
import base64
import io
import re
import zipfile


def _find_label_rects(page, fitz):
    """Return the black-filled border rectangles that wrap each label."""
    rects = []
    for drawing in page.get_drawings():
        fill = drawing.get("fill")
        if drawing.get("type") in ("f", "fs") and fill and all(c < 0.2 for c in fill):
            rect = fitz.Rect(drawing["rect"])
            # Drop tiny decorative blocks that are clearly not a label border.
            if rect.width > 50 and rect.height > 30:
                rects.append(rect)
    return rects


def _crop_label_images(pdf_bytes):
    """Return ``[{png, text, width_mm, height_mm}, ...]`` in reading order.

    ``png`` holds the raw PNG bytes of one cropped label and ``text`` the
    plain text printed inside it (its first line is the ML inventory code).
    """
    # Loading the Odoo registry (including token sync) must not require PDF tools.
    try:
        import pymupdf as fitz
    except ModuleNotFoundError as exc:
        if exc.name != 'pymupdf':
            raise
        import fitz  # Older PyMuPDF releases.

    source = fitz.open(stream=pdf_bytes, filetype="pdf")
    labels = []
    try:
        for page in source:
            rects = _find_label_rects(page, fitz)
            rects.sort(key=lambda r: (round(r.y0, 1), r.x0))
            for rect in rects:
                labels.append({
                    "png": page.get_pixmap(dpi=600, clip=rect).tobytes("png"),
                    "text": page.get_text(clip=rect),
                    "width_mm": round(rect.width / 72 * 25.4, 2),
                    "height_mm": round(rect.height / 72 * 25.4, 2),
                })
    finally:
        source.close()
    return labels


def _label_code(text):
    """Return the first non-empty line of a label text (the ML code row)."""
    for line in (text or '').splitlines():
        line = line.strip()
        if line:
            return line
    return ''


def _dedupe_labels(labels):
    """Keep only the first label per ML code.

    The seller-center PDF emits one label *per unit* in the inbound (e.g. four
    identical labels for a 4-unit item).  The user's quantity already controls
    how many copies to print, so collapse repeats to a single label per code.
    """
    seen = set()
    unique = []
    for label in labels:
        code = _label_code(label["text"])
        if code in seen:
            continue
        seen.add(code)
        unique.append(label)
    return unique


def crop_labels_from_pdf(pdf_bytes):
    """Crop every label out of ``pdf_bytes``.

    Returns a list of dicts in reading order::

        {"inventory_id": "HAZE81928", "png_b64": "...", "width_mm": 60.2,
         "height_mm": 40.0}

    ``inventory_id`` is the ML code read from the label text itself, so it
    stays correct even when the PDF order differs from the request order.
    ``png_b64`` is a base64-encoded PNG ready to embed in an ``<img>``.
    """
    return [{
        "inventory_id": _label_code(label["text"]),
        "png_b64": base64.b64encode(label["png"]).decode("ascii"),
        "width_mm": label["width_mm"],
        "height_mm": label["height_mm"],
    } for label in _dedupe_labels(_crop_label_images(pdf_bytes))]


def _fix_settings_zoom_bytes(docx_bytes):
    """Fix the python-docx default ``<w:zoom/>`` (missing percent) in memory."""
    source = io.BytesIO(docx_bytes)
    target = io.BytesIO()
    with zipfile.ZipFile(source) as zin, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/settings.xml":
                data = re.sub(rb"<w:zoom[^>]*/>", b'<w:zoom w:percent="100"/>', data)
            zout.writestr(item, data)
    return target.getvalue()


def build_labels_docx(pdf_bytes, quantities=None):
    """Crop labels and lay them out into an A4 Word document (3 columns).

    ``quantities`` maps each ML inventory code to its print quantity.  Every
    label is matched by the code printed inside it, so a shuffled label order
    in the source PDF can never misplace quantities (defaults to one copy).
    Returns .docx bytes.
    """
    from docx import Document
    from docx.shared import Cm, Mm

    labels = _dedupe_labels(_crop_label_images(pdf_bytes))
    quantities = dict(quantities or {})
    expanded = []
    for label in labels:
        try:
            quantity = int(quantities.get(_label_code(label["text"]), 1))
        except (TypeError, ValueError):
            quantity = 1
        quantity = quantity if quantity > 0 else 1
        expanded.extend([label] * quantity)

    if not expanded:
        raise ValueError('未识别到标签黑框，请检查 PDF')

    doc = Document()
    section = doc.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.left_margin = Cm(1.0)
    section.right_margin = Cm(1.0)
    section.top_margin = Cm(1.0)
    section.bottom_margin = Cm(1.0)

    columns = 3
    for row_start in range(0, len(expanded), columns):
        row = expanded[row_start:row_start + columns]
        paragraph = doc.add_paragraph()
        fmt = paragraph.paragraph_format
        fmt.space_before = Cm(0)
        fmt.space_after = Cm(0.5)
        fmt.line_spacing = 1.0
        for index, label in enumerate(row):
            if index > 0:
                paragraph.add_run(" ")
            paragraph.add_run().add_picture(
                io.BytesIO(label["png"]),
                width=Mm(label["width_mm"]),
                height=Mm(label["height_mm"]),
            )

    buffer = io.BytesIO()
    doc.save(buffer)
    return _fix_settings_zoom_bytes(buffer.getvalue())
