"""Native table previews for .xlsx/.xlsm/.csv/.tsv: escaping, sheet names, row and column cut-off, unreadable files."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook


class TablePreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory(prefix="doggs-tests-")
        root = Path(cls.storage.name)
        env = {key: str(root / key.lower()) for key in (
            "INCOMING_DIR", "ARCHIVE_DIR", "DATA_DIR", "ERROR_DIR",
            "DUPLICATE_DIR", "TRASH_DIR", "THUMB_DIR",
        )}
        env.update(CSV_PATH=str(root / "index.csv"), SETTINGS_PATH=str(root / "settings.json"),
                   SEARCH_DB_PATH=str(root / "search.sqlite"), AI_MODE="heuristic")
        with patch.dict(os.environ, env):
            import app
        cls.doggs = app

    @classmethod
    def tearDownClass(cls):
        cls.storage.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="doggs-table-tests-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def make_xlsx(self, name, sheets):
        workbook = Workbook()
        workbook.remove(workbook.active)
        for title, rows in sheets:
            sheet = workbook.create_sheet(title)
            for row in rows:
                sheet.append(row)
        path = self.root / name
        workbook.save(path)
        return path

    def test_xlsx_two_sheets_with_names_and_escaped_values(self):
        path = self.make_xlsx("book.xlsx", [
            ("Income <2024>", [["Item", "Amount"], ["<script>alert(1)</script>", 42]]),
            ("Q&A", [["Question"], ["A & B"]]),
        ])
        out = self.doggs.render_table_preview(path)
        self.assertIsNotNone(out)
        self.assertIn("<h2>Income &lt;2024&gt;</h2>", out)
        self.assertIn("<h2>Q&amp;A</h2>", out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", out)
        self.assertIn("A &amp; B", out)
        self.assertNotIn("<script>", out)
        self.assertNotIn("showing first", out)

    def test_xlsm_is_supported(self):
        path = self.make_xlsx("book.xlsm", [("Sheet", [["x"]])])
        self.assertIn("<td>x</td>", self.doggs.render_table_preview(path))

    def test_only_first_five_sheets_are_shown(self):
        path = self.make_xlsx("many.xlsx", [(f"S{i}", [[i]]) for i in range(1, 8)])
        out = self.doggs.render_table_preview(path)
        self.assertEqual(out.count("<h2>"), 5)
        self.assertNotIn("<h2>S6</h2>", out)

    def test_rows_are_cut_at_300_with_note(self):
        path = self.make_xlsx("long.xlsx", [("Long", [[n] for n in range(305)])])
        out = self.doggs.render_table_preview(path)
        self.assertEqual(out.count("<tr>"), 300)
        self.assertIn("showing first 300 of 305 rows", out)

    def test_columns_are_cut_at_40(self):
        path = self.make_xlsx("wide.xlsx", [("Wide", [list(range(45))])])
        out = self.doggs.render_table_preview(path)
        self.assertEqual(out.count("<td>"), 40)
        self.assertIn("showing first 40 of 45 columns", out)

    def test_csv_sniffed_delimiter_and_escaping(self):
        path = self.root / "data.csv"
        path.write_text("name;city\n<b>Anna</b>;Berlin\n", encoding="utf-8")
        out = self.doggs.render_table_preview(path)
        self.assertIn("&lt;b&gt;Anna&lt;/b&gt;", out)
        self.assertIn("<td>Berlin</td>", out)
        self.assertIn("<h2>data.csv</h2>", out)

    def test_csv_cp1252_fallback(self):
        path = self.root / "legacy.csv"
        path.write_bytes("Name,Stadt\nMüller,Köln\n".encode("cp1252"))
        out = self.doggs.render_table_preview(path)
        self.assertIn("<td>Müller</td>", out)
        self.assertIn("<td>Köln</td>", out)

    def test_tsv_uses_tab_and_cuts_rows(self):
        path = self.root / "data.tsv"
        path.write_text("a\tb\n1\t2\n", encoding="utf-8")
        out = self.doggs.render_table_preview(path)
        self.assertEqual(out.count("<tr>"), 2)
        self.assertIn("<td>b</td>", out)

    def test_markdown_and_other_formats_return_none(self):
        path = self.root / "note.md"
        path.write_text("# Title\n", encoding="utf-8")
        self.assertIsNone(self.doggs.render_table_preview(path))
        self.assertIsNone(self.doggs.render_table_preview(self.root / "missing.csv"))

    def test_missing_or_broken_files_return_none(self):
        self.assertIsNone(self.doggs.render_table_preview(self.root / "missing.xlsx"))
        broken = self.root / "broken.xlsx"
        broken.write_bytes(b"not a zip archive")
        self.assertIsNone(self.doggs.render_table_preview(broken))
        binary = self.root / "binary.csv"
        binary.write_bytes(b"\x81\x8d\x8f\x90\x9d")
        self.assertIsNone(self.doggs.render_table_preview(binary))


if __name__ == "__main__":
    unittest.main()
