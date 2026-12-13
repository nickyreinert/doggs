"""Read-only index search and the stdio MCP server, against a fixture index (never the real archive)."""
import csv
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import index_search as ix
import mcp_index

FIELDS = ["id", "original_name", "stored_path", "location", "date", "year", "category", "summary", "tokens", "removed_tags", "tags", "is_duplicate"]
ROWS = [
    dict(id="a", stored_path="2025/2025-03-01_allianz-hausrat.pdf", location="archive", date="2025-03-01", year="2025", category="versicherung", summary="Beitragsanpassung der Hausratversicherung", tokens="insurance household-insurance", tags="wichtig"),
    dict(id="b", stored_path="2026/2026-01-05_stadtwerke.pdf", location="archive", date="2026-01-05", year="2026", category="utility-statement", summary="Jahresabrechnung Strom Müller", tokens="utilities deutsch", removed_tags="deutsch"),
    dict(id="c", stored_path="2024/2024-02-02_kopie.pdf", location="archive", date="2024-02-02", year="2024", category="rechnung", summary="Rechnung", tokens="invoice", is_duplicate="1"),
    dict(id="d", stored_path="2025/dup.pdf", location="duplicates", date="2025-01-01", year="2025", category="rechnung", summary="Rechnung"),
]


class IndexSearch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.csv = Path(self.tmp.name) / "index.csv"
        with self.csv.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS); w.writeheader(); w.writerows({k: r.get(k, "") for k in FIELDS} for r in ROWS)
        self.rows = ix.load_rows(self.csv)

    def test_only_archive_originals(self):
        self.assertEqual(["a", "b"], [r["id"] for r in self.rows])

    def test_text_search_over_summary_filename_tags_category(self):
        ids = lambda **kw: [d["id"] for d in ix.search(self.rows, **kw)["documents"]]
        self.assertEqual(["a"], ids(query="hausratversicherung"))
        self.assertEqual(["a"], ids(query="ALLIANZ"))            # filename, case-insensitive
        self.assertEqual(["b"], ids(query="mueller strom"))      # umlaut folding, all words must match
        self.assertEqual(["a"], ids(query="household-insurance"))  # tag
        self.assertEqual(["b"], ids(query="utility-statement"))  # category
        self.assertEqual([], ids(query="nichtvorhanden"))
        self.assertEqual(["b", "a"], ids())                       # newest first

    def test_filters(self):
        ids = lambda **kw: [d["id"] for d in ix.search(self.rows, **kw)["documents"]]
        self.assertEqual(["b"], ids(years=["2026"])); self.assertEqual(["b", "a"], ids(years="2025,2026".split(",")))
        self.assertEqual(["a"], ids(category="versicherung")); self.assertEqual(["a"], ids(tag="wichtig")); self.assertEqual([], ids(tag="deutsch"))  # removed tag
        self.assertEqual(1, ix.search(self.rows, limit=1)["returned"]); self.assertEqual(2, ix.search(self.rows, limit=1)["total"])

    def test_metadata_has_path_filename_category_tags_summary(self):
        doc = ix.get_document(self.rows, "a", "/archive")
        self.assertEqual({"id", "filename", "stored_path", "path", "date", "year", "category", "tags", "summary"}, set(doc))
        self.assertEqual("/archive/2025/2025-03-01_allianz-hausrat.pdf", doc["path"]); self.assertEqual("2025-03-01_allianz-hausrat.pdf", doc["filename"])
        self.assertEqual(["insurance", "household-insurance", "wichtig"], doc["tags"])
        self.assertIsNone(ix.get_document(self.rows, "zzz"))

    def test_locations_prefers_environment(self):
        self.assertEqual((Path("/x/index.csv"), Path("/a")), ix.locations({"CSV_PATH": "/x/index.csv", "ARCHIVE_DIR": "/a"}, env_file=Path("/nonexistent")))
        self.assertEqual(Path("/d/index.csv"), ix.locations({"DATA_DIR": "/d"}, env_file=Path("/nonexistent"))[0])


class McpServer(unittest.TestCase):
    def setUp(self):
        self.rows = [r for r in ROWS if r["location"] == "archive" and not r.get("is_duplicate")]
        self.load = lambda: (self.rows, Path("/archive"))

    def call(self, method, params=None): return mcp_index.handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, self.load)

    def test_tools_are_read_only_search_tools(self):
        tools = self.call("tools/list")["result"]["tools"]
        self.assertEqual({"search_index", "get_document_meta", "list_index_catalog"}, {t["name"] for t in tools})
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
        for forbidden in ("delete", "rename", "classify", "update", "write"): self.assertFalse(any(forbidden in t["name"] for t in tools))

    def test_call_and_errors(self):
        out = json.loads(self.call("tools/call", {"name": "search_index", "arguments": {"query": "hausrat", "year": "2025"}})["result"]["content"][0]["text"])
        self.assertEqual(["a"], [d["id"] for d in out["documents"]])
        self.assertTrue(self.call("tools/call", {"name": "get_document_meta", "arguments": {"id": "nope"}})["result"]["isError"])
        self.assertIn("error", self.call("tools/call", {"name": "delete_document", "arguments": {}}))
        self.assertIn("error", self.call("nonsense"))
        self.assertIsNone(mcp_index.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, self.load))
        self.assertEqual("doggs-index", self.call("initialize")["result"]["serverInfo"]["name"])

    def test_index_file_is_not_modified(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "index.csv"; path.write_text("id,location\na,archive\n"); before = hashlib.sha256(path.read_bytes()).hexdigest()
            ix.search(ix.load_rows(path), "a"); self.assertEqual(before, hashlib.sha256(path.read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
