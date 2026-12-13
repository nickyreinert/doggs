"""External API and MCP document links: download_url and preview_url, using temporary storage and no background workers."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class ExternalLinkTests(unittest.TestCase):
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
        self.tmp = tempfile.TemporaryDirectory(dir=self.storage.name)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        paths = patch.multiple(self.doggs, CSV_PATH=root / "index.csv", SETTINGS_PATH=root / "settings.json",
                               ARCHIVE_DIR=root / "archive")
        paths.start()
        self.addCleanup(paths.stop)
        self.archive = root / "archive"
        (self.archive / "2025").mkdir(parents=True)
        self.doggs.write_settings({"external_api": {"smb_share_url": ""}})

    def row(self, row_id="a", **values):
        row = dict.fromkeys(self.doggs.FIELDNAMES, "")
        row.update(id=row_id, stored_path="2025/2025-01-01_lebenslauf.pdf", location="archive", year="2025",
                   date="2025-01-01", category="bewerbung", tokens="", ocr_text="Lebenslauf")
        row.update(values)
        return row

    def test_external_document_has_absolute_links_to_existing_routes(self):
        with self.doggs.app.test_request_context("/", base_url="http://doggs.example:8383"):
            document = self.doggs.external_document(self.row("doc-1"))
        self.assertEqual(document["download_url"], "http://doggs.example:8383/file?id=doc-1")
        self.assertEqual(document["preview_url"], "http://doggs.example:8383/preview?id=doc-1")
        self.assertEqual(document["smb_url"], "")

    def test_link_ids_are_url_encoded(self):
        with self.doggs.app.test_request_context("/", base_url="http://doggs.example:8383"):
            document = self.doggs.external_document(self.row("a b&c"))
        self.assertEqual(document["download_url"], "http://doggs.example:8383/file?id=a%20b%26c")
        self.assertEqual(document["preview_url"], "http://doggs.example:8383/preview?id=a%20b%26c")

    def test_mcp_list_documents_includes_links_and_download_serves_file(self):
        target = self.archive / "2025" / "2025-01-01_lebenslauf.pdf"
        target.write_bytes(b"%PDF-1.4 test lebenslauf")
        rows = [self.row("doc-1")]
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_documents", "arguments": {}}}
        with patch.object(self.doggs, "read_rows", return_value=rows):
            with self.doggs.app.test_request_context("/api/external/v1/mcp", base_url="http://doggs.example:8383", method="POST"):
                response = self.doggs.mcp_handle(message)
                document = response["result"]["structuredContent"]["documents"][0]
                self.assertTrue(document["download_url"].startswith("http://doggs.example:8383/file?id="))
                self.assertTrue(document["preview_url"].startswith("http://doggs.example:8383/preview?id="))
                self.assertIn("download_url", json.loads(response["result"]["content"][0]["text"])["documents"][0])
                path = document["download_url"].removeprefix("http://doggs.example:8383")
                download = self.doggs.app.test_client().get(path)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.data, b"%PDF-1.4 test lebenslauf")
        download.close()

    def test_mcp_tool_descriptions_mention_links(self):
        described = {tool["name"]: tool["description"] for tool in self.doggs.MCP_TOOLS}
        for name in ("search_documents", "list_documents", "get_document"):
            self.assertIn("download_url", described[name], name)


if __name__ == "__main__":
    unittest.main()
