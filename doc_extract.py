"""
Extracts text and common structured fields (name, age, gender, diagnosis,
medications, allergies, history) from an uploaded medical document.

Entirely local, no cloud OCR/vision API, matching this project's zero-cost
design:
  - PDF: PyMuPDF (fitz) pulls the text layer directly; a page with no text
    layer (a scanned page) is rasterized and OCR'd instead.
  - DOCX: python-docx reads paragraph text. Old binary .doc is not
    supported by that library -- it's accepted at upload time but yields
    no extracted text.
  - JPG/PNG: OCR'd directly via EasyOCR.

EasyOCR's model weights (~65MB) download once on first use and are cached
under the user profile -- the first OCR call on a fresh machine takes
significantly longer than later ones.
"""

import io
import re

FIELD_LABELS = {
    "name": [r"patient\s*name", r"^name"],
    "age": [r"\bage\b"],
    "gender": [r"\bsex\b", r"\bgender\b"],
    "diagnosis": [r"diagnos(?:is|ed)", r"impression"],
    "medications": [r"medications?", r"prescri(?:bed|ption)", r"\brx\b"],
    "allergies": [r"allerg"],
    "history": [r"(?:medical\s*)?history"],
    "blood_group": [r"blood\s*group"],
}

_ocr_reader = None


def _get_ocr_reader():
    global _ocr_reader
    if _ocr_reader is None:
        import easyocr
        _ocr_reader = easyocr.Reader(["en"], verbose=False)
    return _ocr_reader


def _ocr_image(image_bytes: bytes) -> str:
    """Group detected text boxes into lines by vertical position rather than
    EasyOCR's own paragraph=True grouping, which merges nearby lines into
    one blob and destroys the label/value line structure a medical record
    typically has (e.g. 'Age: 45' on its own line)."""
    try:
        reader = _get_ocr_reader()
        boxes = reader.readtext(image_bytes, detail=1, paragraph=False)
    except Exception:
        return ""
    if not boxes:
        return ""
    rows = []  # list of (y_center, x_left, text)
    for bbox, txt, _conf in boxes:
        ys = [p[1] for p in bbox]
        xs = [p[0] for p in bbox]
        rows.append((sum(ys) / len(ys), min(xs), txt))
    rows.sort(key=lambda r: r[0])

    lines, current, current_y = [], [], None
    line_height_threshold = 15
    for y, x, txt in rows:
        if current_y is None or abs(y - current_y) <= line_height_threshold:
            current.append((x, txt))
            current_y = y if current_y is None else current_y
        else:
            lines.append(" ".join(t for _, t in sorted(current)))
            current, current_y = [(x, txt)], y
    if current:
        lines.append(" ".join(t for _, t in sorted(current)))
    return "\n".join(lines)


def _extract_pdf_text(file_bytes: bytes) -> str:
    try:
        import fitz  # PyMuPDF
    except Exception:
        return ""
    try:
        parts = []
        with fitz.open(stream=file_bytes, filetype="pdf") as doc:
            for page in doc:
                text = page.get_text().strip()
                if text:
                    parts.append(text)
                else:
                    # No text layer -- likely a scanned page; OCR it.
                    pix = page.get_pixmap(dpi=200)
                    parts.append(_ocr_image(pix.tobytes("png")))
        return "\n".join(p for p in parts if p)
    except Exception:
        return ""


def _extract_docx_text(file_bytes: bytes) -> str:
    try:
        import docx
        document = docx.Document(io.BytesIO(file_bytes))
        return "\n".join(p.text for p in document.paragraphs if p.text.strip())
    except Exception:
        return ""  # old binary .doc, or an unparsable file


def extract_text(file_bytes: bytes, ext: str) -> str:
    ext = (ext or "").lower()
    if ext == ".pdf":
        return _extract_pdf_text(file_bytes)
    if ext in (".doc", ".docx"):
        return _extract_docx_text(file_bytes)
    if ext in (".jpg", ".jpeg", ".png"):
        return _ocr_image(file_bytes)
    return ""


_LABEL_LINE = re.compile(r"^([A-Za-z][A-Za-z /]{1,30})\s*[:\-]\s*(.+)$")


def extract_fields(text: str) -> dict:
    """Pull out clearly labeled fields (e.g. 'Age: 45', 'Diagnosis: ...').
    Free-form paragraphs with no label are not summarized -- there's no
    LLM here, just pattern matching on structured record layouts."""
    fields = {}
    for line in (l.strip() for l in (text or "").splitlines()):
        m = _LABEL_LINE.match(line)
        if not m:
            continue
        label, value = m.group(1).strip().lower(), m.group(2).strip()
        if not value:
            continue
        for field, patterns in FIELD_LABELS.items():
            if field in fields:
                continue
            if any(re.search(p, label) for p in patterns):
                fields[field] = value
                break
    if "age" not in fields:
        m = re.search(r"\bage\s*[:\-]?\s*(\d{1,3})\b", text or "", re.IGNORECASE)
        if m:
            fields["age"] = m.group(1)
    return fields
