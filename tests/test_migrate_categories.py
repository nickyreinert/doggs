"""Category migration script: dry run changes nothing; apply moves files, rewrites rows and keeps a backup. Temp fixtures only."""
import contextlib
import csv
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import migrate_categories as mig

FIELDS = ["id", "original_name", "stored_path", "location", "date", "year", "category", "category_source"]
ROWS = [
    {"id": "a", "original_name": "muster.pdf", "stored_path": "invoice/2024-01-05_muster.pdf", "location": "archive", "date": "2024-01-05", "year": "2024", "category": "invoice", "category_source": "llm"},
    {"id": "b", "original_name": "export.csv", "stored_path": "2024/2024-02-02_export.csv", "location": "archive", "date": "2024-02-02", "year": "2024", "category": "misc", "category_source": "fast"},
    {"id": "c", "original_name": "zeugnis.pdf", "stored_path": "2024/2024-03-03_zeugnis.pdf", "location": "archive", "date": "2024-03-03", "year": "2024", "category": "karriere", "category_source": "llm"},
    {"id": "d", "original_name": "strom.pdf", "stored_path": "outgoing/2025/2025-04-04_strom.pdf", "location": "archive", "date": "2025-04-04", "year": "2025", "category": "outgoing", "category_source": "llm"},
    {"id": "e", "original_name": "alt.pdf", "stored_path": "2025/2025-05-05_alt.pdf", "location": "archive", "date": "2025-05-05", "year": "2025", "category": "personal", "category_source": "llm"},
]


class MigrateCategories(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="doggs-migrate-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "_All"
        self.meta = self.root / "_Metadata"
        self.meta.mkdir(parents=True)
        self.index = self.meta / "index.csv"
        with self.index.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS); writer.writeheader(); writer.writerows(ROWS)
        for row in ROWS:
            path = self.root / row["stored_path"]; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(row["id"], encoding="utf-8")
        self.original_bytes = self.index.read_bytes()

    def run_main(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = mig.main([str(self.index), *extra])
        return code, out.getvalue()

    def read(self):
        with self.index.open(newline="", encoding="utf-8") as handle:
            return {row["id"]: row for row in csv.DictReader(handle)}

    def test_mapping_is_the_agreed_one(self):
        self.assertEqual({"invoice": "rechnung", "insurance": "versicherung", "banking": "bank", "tax-office": "finanzamt",
                          "financial-document": "finanzdokument", "incoming": "eingang", "outgoing": "ausgang", "misc": "sonstiges",
                          "contract": "vertrag"}, mig.MAPPING)

    def test_dry_run_reports_and_writes_nothing(self):
        code, out = self.run_main()
        self.assertEqual(0, code)
        self.assertIn("Rows whose category changes: 3", out)  # invoice, misc, outgoing; karriere and personal stay
        self.assertIn("stored_path values that change: 2", out)
        self.assertIn("Planned file moves: 2", out)
        self.assertIn("Dry run: nothing written", out)
        self.assertEqual(self.original_bytes, self.index.read_bytes())
        self.assertTrue((self.root / "invoice" / "2024-01-05_muster.pdf").is_file())
        self.assertTrue((self.root / "outgoing" / "2025" / "2025-04-04_strom.pdf").is_file())
        self.assertEqual([self.index], sorted(self.meta.iterdir()))  # no backup in dry run

    def test_apply_moves_files_rewrites_rows_and_keeps_backup(self):
        code, _ = self.run_main("--apply")
        self.assertEqual(0, code)
        rows = self.read()
        self.assertEqual(("rechnung", "rechnung/2024-01-05_muster.pdf"), (rows["a"]["category"], rows["a"]["stored_path"]))
        self.assertEqual(("sonstiges", "2024/2024-02-02_export.csv"), (rows["b"]["category"], rows["b"]["stored_path"]))
        self.assertEqual(("karriere", "2024/2024-03-03_zeugnis.pdf"), (rows["c"]["category"], rows["c"]["stored_path"]))
        self.assertEqual(("ausgang", "ausgang/2025/2025-04-04_strom.pdf"), (rows["d"]["category"], rows["d"]["stored_path"]))
        self.assertEqual(("personal", "2025/2025-05-05_alt.pdf"), (rows["e"]["category"], rows["e"]["stored_path"]))  # not in the mapping: untouched
        self.assertEqual("llm", rows["a"]["category_source"])
        self.assertEqual("a", (self.root / "rechnung" / "2024-01-05_muster.pdf").read_text(encoding="utf-8"))
        self.assertEqual([], list((self.root / "invoice").iterdir()))  # emptied source folder is left in place, never deleted
        self.assertEqual("d", (self.root / "ausgang" / "2025" / "2025-04-04_strom.pdf").read_text(encoding="utf-8"))
        backups = [p for p in self.meta.iterdir() if p.name.startswith("index.csv.bak-")]
        self.assertEqual(1, len(backups))
        self.assertEqual(self.original_bytes, backups[0].read_bytes())
        with self.index.open(newline="", encoding="utf-8") as handle:
            self.assertEqual(FIELDS, next(csv.reader(handle)))

    def test_second_apply_changes_nothing(self):
        self.run_main("--apply")
        before = self.index.read_bytes()
        code, out = self.run_main("--apply")
        self.assertEqual(0, code)
        self.assertIn("Rows whose category changes: 0", out)
        self.assertEqual(before, self.index.read_bytes())

    def test_destination_conflict_stops_without_writing(self):
        (self.root / "rechnung").mkdir()
        (self.root / "rechnung" / "2024-01-05_muster.pdf").write_text("other", encoding="utf-8")
        code, out = self.run_main("--apply")
        self.assertEqual(1, code)
        self.assertIn("PROBLEM", out)
        self.assertEqual(self.original_bytes, self.index.read_bytes())
        self.assertTrue((self.root / "invoice" / "2024-01-05_muster.pdf").is_file())
        self.assertEqual([self.index], sorted(self.meta.iterdir()))


if __name__ == "__main__":
    unittest.main()
