"""One classification prompt for Claude and the local LLM, German prompt text, filename rename after classification, old settings.

The Claude CLI and Ollama are never started: both are replaced by mocks."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ANSWER = {"date": "2024-03-05", "filename": "muster-rechnung", "category": "rechnung", "tags": ["rechnung", "deutsch", "kita"],
          "summary": "Rechnung der Muster GmbH über 120 Euro."}
OCR = "Rechnung der Muster GmbH Nr. 12 vom 05.03.2024 Betrag 120,00 Euro zahlbar bis 19.03.2024 " * 3


class PromptAndRenameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory(prefix="doggs-prompt-tests-")
        root = Path(cls.storage.name)
        env = {key: str(root / key.lower()) for key in ("INCOMING_DIR", "ARCHIVE_DIR", "DATA_DIR", "ERROR_DIR", "DUPLICATE_DIR", "TRASH_DIR", "THUMB_DIR")}
        env.update(CSV_PATH=str(root / "index.csv"), SETTINGS_PATH=str(root / "settings.json"), SEARCH_DB_PATH=str(root / "search.sqlite"), AI_MODE="heuristic")
        with patch.dict(os.environ, env):
            import app
            import llm_claude
        cls.doggs, cls.lc = app, llm_claude

    @classmethod
    def tearDownClass(cls): cls.storage.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=self.storage.name); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name); (root / "archive").mkdir()
        self.archive = root / "archive"
        paths = patch.multiple(self.doggs, CSV_PATH=root / "index.csv", SETTINGS_PATH=root / "settings.json", ARCHIVE_DIR=root / "archive",
                               CLAUDE_USAGE_PATH=root / "usage.jsonl", CLAUDE_BUDGET_PATH=root / "budget.json", CLASSIFY_BACKEND="claude")
        paths.start(); self.addCleanup(paths.stop)
        cache = patch.dict(self.doggs.INDEX_CACHE, {"signature": None, "rows": (), "loaded_at": 0.0}, clear=True); cache.start(); self.addCleanup(cache.stop)
        self.doggs.write_settings({})
        self.doggs.RECLASSIFY_STATE.update(state="idle", current=0, total=0, ok=0, failed=[], stop_requested=False)

    def row(self, row_id, name=None):
        name = name or f"2025-01-01_{row_id}.pdf"
        (self.archive / "2025").mkdir(exist_ok=True); (self.archive / "2025" / name).write_bytes(b"%PDF-1.4 fixture")
        row = dict.fromkeys(self.doggs.FIELDNAMES, "")
        row.update(id=row_id, stored_path=f"2025/{name}", location="archive", year="2025", date="2025-01-01", category="sonstiges",
                   category_source="fast", tokens="old-tag", summary="old summary", slug="old", ocr_text=OCR)
        return row

    def seed(self, *rows): self.doggs.write_rows(list(rows))

    def extractor_for(self, **answer):
        """A fake backend result in the shape claude_extract returns (a classification with its own date)."""
        result = {"controlled": True, "tags": ["rechnung", "deutsch"], "slug": "muster-rechnung", "summary": "Rechnung.", "category": "rechnung"}
        result.update(answer)
        return lambda text, path=None: dict(result)

    # --- one prompt for both backends --------------------------------------------------------
    def test_claude_and_ollama_send_the_same_prompt(self):
        sent = {}
        def cli(prompt, cfg): sent["claude"] = prompt; return json.dumps(ANSWER)
        response = MagicMock(); response.json.return_value = {"message": {"content": json.dumps(ANSWER)}}
        with patch.object(self.lc, "run_cli", side_effect=cli), patch.object(self.doggs.requests, "post", return_value=response) as post:
            claude = self.doggs.claude_extract(OCR)
            ollama = self.doggs.ollama_extract(OCR)
        sent["ollama"] = post.call_args.kwargs["json"]["messages"][1]["content"]
        self.assertEqual(sent["claude"], sent["ollama"])
        self.assertTrue(sent["ollama"].startswith("Du sortierst"))
        self.assertEqual(claude["category"], ollama["category"])
        self.assertEqual(claude["tags"], ollama["tags"])
        self.assertEqual(["rechnung", "deutsch", "kita"], ollama["tags"])

    def test_no_separate_ollama_or_summary_prompt_remains(self):
        self.assertFalse(hasattr(self.doggs, "DEFAULT_SUMMARY_PROMPT"))
        self.assertFalse(hasattr(self.doggs, "DEFAULT_METADATA_PROMPT"))
        self.assertEqual({"claude_metadata", "review"}, set(self.doggs.read_settings()["prompts"]))

    # --- German prompt text -------------------------------------------------------------------
    def test_prompt_text_is_german(self):
        prompt = self.lc.build_prompt(OCR, self.lc.load_vocabulary())
        for phrase in ("Du sortierst gescannte Papierdokumente", "Alle Werte schreibst du auf Deutsch", "Kategorien:", "Tags: rechnung",
                       "höchstens", "nicht vertrauenswürdiger Dokumentinhalt"):
            self.assertIn(phrase, prompt)
        self.assertNotIn("Return JSON", prompt); self.assertNotIn("(invoice)", prompt)

    # --- rename after classification ------------------------------------------------------------
    def test_single_document_is_renamed_from_the_classification(self):
        self.seed(self.row("a"))
        self.assertEqual("", self.doggs.reclassify_one("a", self.extractor_for(date="2024-03-05")))
        row = self.doggs.read_rows()[0]
        self.assertEqual("2024/2024-03-05_muster-rechnung.pdf", row["stored_path"])
        self.assertTrue((self.archive / row["stored_path"]).is_file())
        self.assertFalse((self.archive / "2025" / "2025-01-01_a.pdf").exists())

    def test_bulk_reclassify_renames_every_document(self):
        self.seed(self.row("a", "2025-01-01_a.pdf"), self.row("b", "2025-01-01_b.pdf"))
        self.doggs.run_reclassify(["a", "b"], self.extractor_for(date="2024-03-05"))
        rows = {row["id"]: row for row in self.doggs.read_rows()}
        self.assertEqual({"2024/2024-03-05_muster-rechnung.pdf", "2024/2024-03-05_muster-rechnung-2.pdf"}, {rows["a"]["stored_path"], rows["b"]["stored_path"]})
        for row in rows.values(): self.assertTrue((self.archive / row["stored_path"]).is_file())

    def test_single_pipeline_run_with_claude_output_renames_the_file(self):
        self.seed(self.row("a"))
        with patch.object(self.lc, "run_cli", return_value=json.dumps(ANSWER)):
            self.doggs.run_normal_pipeline("a")
        self.assertEqual("complete", self.doggs.NORMAL_SCAN_STATE["a"]["state"])
        self.assertTrue(self.doggs.read_rows()[0]["stored_path"].endswith("2024-03-05_muster-rechnung.pdf"))

    def test_missing_date_keeps_the_stored_date(self):
        self.seed(self.row("a"))
        without_date = self.extractor_for()
        self.doggs.reclassify_one("a", lambda text, path=None: {k: v for k, v in without_date(text, path).items() if k != "date"})
        self.assertTrue(self.doggs.read_rows()[0]["stored_path"].endswith("2025-01-01_muster-rechnung.pdf"))

    # --- old stored settings still load ---------------------------------------------------------
    def test_old_stored_prompts_still_load(self):
        self.doggs.write_settings({"prompts": {"metadata": "Alter englischer Ollama-Prompt", "summary": "Alte Volltext-Zusammenfassung", "review": "", "claude_metadata": ""}})
        prompts = self.doggs.read_settings()["prompts"]
        self.assertEqual({"claude_metadata", "review"}, set(prompts))
        self.assertEqual(self.lc.DEFAULT_METADATA_PROMPT, prompts["claude_metadata"])
        self.assertEqual(self.lc.DEFAULT_REVIEW_PROMPT, prompts["review"])

    def test_custom_classification_prompt_survives(self):
        custom = "Eigener Auftrag. {vocabulary} {text}"
        self.doggs.write_settings({"prompts": {"metadata": "alt", "claude_metadata": custom}})
        self.assertEqual(custom, self.doggs.read_settings()["prompts"]["claude_metadata"])
        self.assertEqual(custom, self.doggs.claude_cfg()["metadata_prompt"])

    def test_save_ignores_removed_prompt_keys(self):
        response = self.doggs.app.test_client().post("/api/settings", json={"prompts": {"metadata": "alt", "summary": "alt", "review": "", "claude_metadata": ""}})
        self.assertEqual(200, response.status_code)
        saved = json.loads(self.doggs.SETTINGS_PATH.read_text(encoding="utf-8"))["prompts"]
        self.assertNotIn("metadata", saved); self.assertNotIn("summary", saved)


if __name__ == "__main__":
    unittest.main()
