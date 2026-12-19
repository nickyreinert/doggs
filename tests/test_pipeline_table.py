"""Processing table: the 'hinzugefügt am' value of each row, and the static hooks of the sorting and the status filter."""
import os
import re
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch


class PipelineTableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory(prefix="doggs-pipeline-tests-")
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
        cls.root = root

    @classmethod
    def tearDownClass(cls):
        cls.storage.cleanup()

    def setUp(self):
        self.doggs.PIPELINE_HISTORY.clear(); self.addCleanup(self.doggs.PIPELINE_HISTORY.clear)
        self.doggs.STATUS_CACHE["payload"] = None
        self.incoming = Path(self.doggs.INCOMING_DIR); self.incoming.mkdir(parents=True, exist_ok=True)

    def inbox_file(self, name, when):
        path = self.incoming / name
        path.write_text("x")
        stamp = when.timestamp()
        os.utime(path, (stamp, stamp))
        return path

    def test_archived_row_uses_its_created_at(self):
        row = {"id": "abc", "location": "archive", "stored_path": "2026/x.pdf", "created_at": "2026-12-01T08:00:00+00:00"}
        item = {"id": "abc", "name": "x.pdf", "path": str(self.doggs.ARCHIVE_DIR / "2026" / "x.pdf"), "stage": "", "list": "automatic", "status": "automatisch"}
        table = self.doggs.pipeline_table([item], [], [row])
        self.assertEqual("2026-12-01T08:00:00+00:00", table[0]["added_at"])

    def test_inbox_file_without_stored_time_uses_its_mtime_in_utc(self):
        path = self.inbox_file("neu.pdf", datetime(2026, 12, 10, 9, 30, tzinfo=UTC))
        item = {"id": "", "name": "neu.pdf", "path": str(path), "stage": "wartet auf OCR", "list": "automatic", "status": "automatisch"}
        self.assertEqual("2026-12-10T09:30:00+00:00", self.doggs.pipeline_table([item], [])[0]["added_at"])

    def test_unsupported_file_uses_its_mtime(self):
        path = self.inbox_file("notes.xyz", datetime(2026, 12, 11, 7, 0, tzinfo=UTC))
        table = self.doggs.pipeline_table([], [f"{path}\tno reader"])
        self.assertEqual("2026-12-11T07:00:00+00:00", table[0]["added_at"])

    def test_history_entry_whose_file_moved_uses_the_time_it_was_recorded(self):
        self.doggs.record_history("gone.pdf", self.incoming / "gone.pdf", "Fehler", stage="boom")
        table = self.doggs.pipeline_table([], [], [])
        self.assertEqual(1, len(table))
        self.assertEqual(self.doggs.PIPELINE_HISTORY[-1]["recorded_at"], table[0]["added_at"])
        self.assertIsNotNone(datetime.fromisoformat(table[0]["added_at"]).tzinfo)

    def test_history_entry_of_archived_document_uses_the_row_created_at(self):
        row = {"id": "done1", "location": "archive", "stored_path": "2026/done.pdf", "created_at": "2026-12-02T10:00:00+00:00"}
        self.doggs.record_history("done.pdf", self.incoming / "done.pdf", "erledigt", "done1")
        self.assertEqual("2026-12-02T10:00:00+00:00", self.doggs.pipeline_table([], [], [row])[0]["added_at"])

    def test_status_payload_rows_carry_added_at(self):
        self.inbox_file("payload.pdf", datetime(2026, 12, 12, 6, 0, tzinfo=UTC))
        rows = self.doggs.app.test_client().get("/api/status").get_json()["pipeline"]["table"]
        match = next(row for row in rows if row["name"] == "payload.pdf")
        self.assertEqual("2026-12-12T06:00:00+00:00", match["added_at"])
        for row in rows:
            self.assertIn("added_at", row)  # every row has the key; "" only when nothing is known

    def test_front_end_has_sortable_headers_status_filter_and_quick_bar(self):
        html = Path(self.doggs.__file__).resolve().parent.joinpath("templates", "index.html").read_text(encoding="utf-8")
        quick, table = html.index('id="pipelineQuick"'), html.index('id="pipelineTable"')
        self.assertLess(quick, table)  # the quick filter sits above the table, not in the header
        head = html[table:html.index("</thead>", table)]
        for key in ("name", "path", "status", "added"):
            self.assertIn(f'data-sort="{key}"', head)
        self.assertIn(">hinzugefügt am<", head)
        self.assertIn('id="pipelineStatusFilter"', head[head.index('data-sort="status"'):head.index('data-sort="added"')])
        js = (Path(self.doggs.__file__).resolve().parent / "static" / "js" / "app.js").read_text(encoding="utf-8")
        for name in ("function visiblePipelineRows", "function renderPipelineQuick", "function openPipelineMenu", "function formatPipelineTime"):
            self.assertIn(name, js)
        i18n = (Path(self.doggs.__file__).resolve().parent / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
        for key in ("pipelineAll", "pipelineMenuAll", "pipelineNoMatch"):
            self.assertRegex(i18n, rf"\b{key}:")
        self.assertIsNotNone(re.search(r"cell\.colSpan = 4", js))  # empty and no-match rows span all four columns


if __name__ == "__main__":
    unittest.main()
