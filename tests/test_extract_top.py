"""Top-of-document extraction with small generated fixtures; nothing outside a temp dir is read and no CLI is called."""
import datetime
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import extract_top as et
import llm_claude as lc


class TopInput(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); self.dir = Path(self.tmp.name)

    def test_unknown_format_falls_back(self):
        self.assertIsNone(et.top_input(self.dir / "a.pages")); self.assertIsNone(et.top_input(self.dir / "a.doc")); self.assertIsNone(et.top_input(self.dir / "a.jpg"))

    def test_docx_header_body_and_page_break(self):
        from docx import Document
        from docx.enum.text import WD_BREAK
        doc = Document(); doc.sections[0].header.paragraphs[0].text = "Muster GmbH Briefkopf"
        doc.add_paragraph("Rechnung Nr. 4711"); doc.add_paragraph("Datum: 05.03.2024")
        doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        doc.add_paragraph("SEITE ZWEI GEHEIM")
        path = self.dir / "a.docx"; doc.save(path)
        pages, clipped = et.top_input(path)
        self.assertFalse(clipped)  # build_input still takes the top half of page 1
        self.assertIn("Muster GmbH Briefkopf", pages[0]); self.assertIn("Rechnung Nr. 4711", pages[0]); self.assertNotIn("SEITE ZWEI", pages[0])

    def test_docx_long_text_is_capped_to_one_page_then_halved_by_budget(self):
        from docx import Document
        doc = Document()
        for i in range(400): doc.add_paragraph(f"Zeile {i} " + "x" * 40)
        path = self.dir / "long.docx"; doc.save(path)
        pages, clipped = et.top_input(path)
        self.assertLessEqual(len(pages[0]), et.PAGE_CHARS)
        built = lc.build_input(pages, 6000, 0.5, clipped)
        self.assertLessEqual(len(built), et.PAGE_CHARS // 2 + 60); self.assertNotIn("Zeile 399", built)

    def test_pptx_first_slide_only_plus_titles(self):
        from pptx import Presentation
        prs = Presentation()
        first = prs.slides.add_slide(prs.slide_layouts[0]); first.shapes.title.text = "Angebot Photovoltaik"; first.placeholders[1].text = "Stand 12.01.2025"
        second = prs.slides.add_slide(prs.slide_layouts[1]); second.shapes.title.text = "Preise"; second.placeholders[1].text = "NUR AUF FOLIE ZWEI"
        path = self.dir / "a.pptx"; prs.save(path)
        pages, clipped = et.top_input(path)
        self.assertTrue(clipped); self.assertIn("Angebot Photovoltaik", pages[0]); self.assertIn("12.01.2025", pages[0]); self.assertNotIn("FOLIE ZWEI", pages[0])
        self.assertNotIn("FOLIE ZWEI", "\n".join(pages))

    def test_xlsx_first_two_rows_and_late_header(self):
        from openpyxl import Workbook
        wb = Workbook(); ws = wb.active
        ws.append(["Kontoauszug Girokonto"]); ws.append(["Stand", datetime.datetime(2025, 3, 1)]); ws.append([]); ws.append(["Datum", "Betrag", "Text"])
        for i in range(30): ws.append([f"2025-01-{i % 28 + 1:02d}", 10 + i, f"Buchung {i}"])
        path = self.dir / "a.xlsx"; wb.save(path)
        pages, clipped = et.top_input(path)
        self.assertTrue(clipped)
        text = pages[0]
        self.assertIn("Kontoauszug Girokonto", text); self.assertIn("2025-03-01", text); self.assertIn("Datum | Betrag | Text", text)
        self.assertNotIn("Buchung 5", text); self.assertNotIn("Buchung 0", text)

    def test_xlsx_header_in_first_row_is_not_duplicated(self):
        from openpyxl import Workbook
        wb = Workbook(); ws = wb.active; ws.append(["Datum", "Betrag"]); ws.append(["2025-01-02", 5]); ws.append(["2025-01-03", 6])
        path = self.dir / "b.xlsx"; wb.save(path)
        text = et.top_input(path)[0][0]
        self.assertEqual(["Datum | Betrag", "2025-01-02 | 5"], text.splitlines())

    def test_csv_first_two_lines_plus_late_header(self):
        path = self.dir / "a.csv"
        path.write_text("Kontoinhaber;Muster\nStand;01.03.2025\n\nDatum;Betrag;Text\n" + "".join(f"01.01.2025;{i};Buchung {i}\n" for i in range(20)), encoding="utf-8")
        text = et.top_input(path)[0][0]
        self.assertIn("Kontoinhaber | Muster", text); self.assertIn("01.03.2025", text); self.assertIn("Datum | Betrag | Text", text); self.assertNotIn("Buchung 3", text)

    def test_csv_latin1_and_empty(self):
        path = self.dir / "l.csv"; path.write_bytes("Name;Größe\nA;1\nB;2\n".encode("cp1252"))
        self.assertIn("Größe", et.top_input(path)[0][0])
        (self.dir / "e.csv").write_text("")
        self.assertIsNone(et.top_input(self.dir / "e.csv"))

    def test_app_uses_top_input_for_office_files(self):
        import os
        for key in ("INCOMING_DIR", "ARCHIVE_DIR", "DATA_DIR", "ERROR_DIR", "DUPLICATE_DIR", "TRASH_DIR"): os.environ.setdefault(key, str(self.dir / key.lower()))
        os.environ.setdefault("CSV_PATH", str(self.dir / "index.csv")); os.environ.setdefault("AI_MODE", "heuristic")
        import app
        from docx import Document
        doc = Document(); doc.add_paragraph("Allianz Hausrat Beitragsanpassung " * 4); path = self.dir / "x.docx"; doc.save(path)
        seen = {}
        def runner(prompt, cfg): seen["prompt"] = prompt; return '{"filename":"allianz-hausrat","category":"versicherung","tags":["insurance","deutsch","household-insurance"],"summary":"Allianz."}'
        import unittest.mock as mock
        with mock.patch.object(app.llm_claude, "run_cli", runner), mock.patch.object(app, "CLAUDE_BUDGET_PATH", self.dir / "budget.json"), mock.patch.object(app, "CLAUDE_USAGE_PATH", self.dir / "usage.jsonl"):
            out = app.claude_extract("fallback text that must not be used " * 3, path)
        self.assertEqual("versicherung", out["category"]); self.assertIn("Allianz Hausrat", seen["prompt"]); self.assertNotIn("must not be used", seen["prompt"])


if __name__ == "__main__":
    unittest.main()
