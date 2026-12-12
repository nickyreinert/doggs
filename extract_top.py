"""Top-of-document text for non-PDF formats, read-only.

`top_input(path)` returns `(pages, clipped)` in the shape `llm_claude.classify` expects, or None when the format is not
handled here (the caller keeps its existing text path). `clipped=True` means page 1 is already the part worth reading;
`clipped=False` means `llm_claude.build_input` should still take its top fraction of page 1.

    .docx/.docm  letterhead (first section header) and the text up to the first page break or PAGE_CHARS; the top half is used
    .pptx/.pptm  all text of the first slide; later slides only contribute headings
    .xlsx/.xlsm/.xls, .csv/.tsv  the first two rows of the first sheet plus the header row when it is further down
"""
import csv
import datetime
import re
from pathlib import Path

PAGE_CHARS = 3000      # about one printed page of text
ROW_SCAN = 15          # rows searched for a header row
CELL_CHARS = 120
MAX_LATER_SLIDES = 30
DOCX = {".docx", ".docm", ".dotx"}
PPTX = {".pptx", ".pptm", ".potx"}
SHEETS = {".xlsx", ".xlsm", ".xls"}
DELIMITED = {".csv", ".tsv"}
HANDLED = DOCX | PPTX | SHEETS | DELIMITED


def top_input(path):
    suffix = Path(path).suffix.lower()
    if suffix in DOCX: return docx_top(path)
    if suffix in PPTX: return pptx_top(path)
    if suffix in SHEETS: return sheet_top(path)
    if suffix in DELIMITED: return delimited_top(path)
    return None


def _clean(value):
    if value is None: return ""
    if isinstance(value, datetime.datetime): value = value.date() if not (value.hour or value.minute or value.second) else value.replace(microsecond=0)
    return " ".join(str(value).split())[:CELL_CHARS]


# --- Word -----------------------------------------------------------------------------

def docx_top(path):
    from docx import Document
    from docx.oxml.ns import qn
    doc = Document(str(path))
    lines, used = [], 0
    for section in doc.sections[:1]:  # sender and letterhead often live in the header
        lines += [p.text.strip() for p in section.header.paragraphs if p.text.strip()]
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            paragraph_text = "".join(node.text or "" for node in child.iter(qn("w:t"))).strip()
            if paragraph_text: lines.append(paragraph_text); used += len(paragraph_text) + 1
            page_break = any(br.get(qn("w:type")) == "page" for br in child.iter(qn("w:br"))) or any(True for _ in child.iter(qn("w:lastRenderedPageBreak")))
            if page_break and used: break
        elif child.tag == qn("w:tbl"):
            for row in child.iter(qn("w:tr")):
                cells = ["".join(node.text or "" for node in cell.iter(qn("w:t"))).strip() for cell in row.iter(qn("w:tc"))]
                cells = [c for c in cells if c]
                if cells: lines.append(" | ".join(cells)); used += len(lines[-1]) + 1
        if used >= PAGE_CHARS: break
    text = "\n".join(lines)[:PAGE_CHARS]
    return ([text], False) if text.strip() else None


# --- PowerPoint -----------------------------------------------------------------------

def _shape_texts(shapes):
    for shape in shapes:
        if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip(): yield shape.text_frame.text.strip()
        if getattr(shape, "has_table", False) and shape.has_table:
            for row in shape.table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells: yield " | ".join(cells)
        if getattr(shape, "shapes", None) is not None and shape.shape_type == 6:  # group
            yield from _shape_texts(shape.shapes)


def pptx_top(path):
    from pptx import Presentation
    slides = list(Presentation(str(path)).slides)
    if not slides: return None
    first = "\n".join(_shape_texts(slides[0].shapes))
    if not first.strip(): return None
    later = []
    for slide in slides[1:1 + MAX_LATER_SLIDES]:
        title = slide.shapes.title.text_frame.text.strip() if slide.shapes.title is not None and slide.shapes.title.has_text_frame else ""
        if title: later.append(title.upper() if len(title) >= 4 else title)  # headings are recognised by shape, not by case; keep them short lines
    return [first[:PAGE_CHARS]] + (["\n".join(later)] if later else []), True


# --- spreadsheets and delimited text --------------------------------------------------

_DATA_CELL = re.compile(r"[\d\s.,:/\-+%€$]+")


def _is_header(cells, minimum=2):
    """At least `minimum` filled cells and none that is only numbers, dates or amounts."""
    filled = [c for c in cells if c != ""]
    return len(filled) >= minimum and not any(_DATA_CELL.fullmatch(c) for c in filled)


def pick_rows(rows):
    """Rows 1 and 2, plus the first header-like row when it comes later. `rows` are lists of cleaned cell strings."""
    rows = [r for r in rows[:ROW_SCAN]]
    kept = list(range(min(2, len(rows))))
    if not any(_is_header(rows[i], 3) for i in kept):  # a real header has 3+ columns; two cells may be a title and a date
        header = next((i for i in range(2, len(rows)) if _is_header(rows[i], 3)), None)
        if header is not None: kept.append(header)
    return [rows[i] for i in kept if any(rows[i])]


def _format_rows(rows):
    text = "\n".join(" | ".join(c for c in row) for row in rows)
    return text.strip()


def sheet_top(path):
    suffix = Path(path).suffix.lower()
    if suffix == ".xls":
        import xlrd
        book = xlrd.open_workbook(str(path), on_demand=True)
        try:
            sheet = book.sheet_by_index(0)
            raw = [[_clean(sheet.cell_value(r, c)) for c in range(sheet.ncols)] for r in range(min(sheet.nrows, ROW_SCAN))]
        finally: book.release_resources()
    else:
        from openpyxl import load_workbook
        book = load_workbook(str(path), read_only=True, data_only=True)
        try:
            raw = []
            for row in book.worksheets[0].iter_rows(max_row=ROW_SCAN, values_only=True):
                raw.append([_clean(c) for c in row])
        finally: book.close()
    text = _format_rows(pick_rows(raw))
    return ([text], True) if text else None


def delimited_top(path):
    data = Path(path).read_bytes()[:200_000]
    for encoding in ("utf-8-sig", "cp1252"):
        try: text = data.decode(encoding); break
        except UnicodeDecodeError: continue
    lines = [line for line in text.splitlines()[:ROW_SCAN * 4] if line.strip()][:ROW_SCAN]
    if not lines: return None
    delimiter = "\t" if Path(path).suffix.lower() == ".tsv" else (";" if lines[0].count(";") > lines[0].count(",") else ",")
    rows = [[_clean(c) for c in next(csv.reader([line], delimiter=delimiter), [])] for line in lines]
    text = _format_rows(pick_rows(rows))
    return ([text], True) if text else None
