"""Selector "Klassifizierung": Claude Haiku (default), local LLM (Ollama) or heuristics. No CLI, Ollama or OCR is started."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_budget as cb

BERLIN = cb.TIMEZONE
NIGHT, DAY = datetime(2026, 12, 12, 3, 0, tzinfo=BERLIN), datetime(2026, 12, 12, 14, 0, tzinfo=BERLIN)
CLAUDE_ANSWER = json.dumps({"date": "2024-03-05", "filename": "allianz-hausrat-beitrag", "category": "insurance", "tags": ["insurance", "deutsch", "household-insurance"], "summary": "Claude summary."})
OLLAMA_ANSWER = {"message": {"content": json.dumps({"category": "insurance", "slug": "ollama-lokal", "summary": "Lokale Zusammenfassung.", "tags": ["insurance", "hausrat"]})}}
LONG_TEXT = "Allianz Hausratversicherung Beitragsanpassung zum Jahreswechsel Versicherungsnummer 12345 " * 3


class ClassifyBackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory(prefix="doggs-backend-tests-")
        root = Path(cls.storage.name)
        env = {key: str(root / key.lower()) for key in ("INCOMING_DIR", "ARCHIVE_DIR", "DATA_DIR", "ERROR_DIR", "DUPLICATE_DIR", "TRASH_DIR", "THUMB_DIR")}
        env.update(CSV_PATH=str(root / "index.csv"), SETTINGS_PATH=str(root / "settings.json"), SEARCH_DB_PATH=str(root / "search.sqlite"), AI_MODE="heuristic")
        with patch.dict(os.environ, env):
            import app
        cls.doggs = app

    @classmethod
    def tearDownClass(cls): cls.storage.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=self.storage.name); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for name in ("archive", "incoming", "duplicates"): (root / name).mkdir()
        self.root = root
        paths = patch.multiple(self.doggs, CSV_PATH=root / "index.csv", SETTINGS_PATH=root / "settings.json", ARCHIVE_DIR=root / "archive", DUPLICATE_DIR=root / "duplicates",
                               CLAUDE_BUDGET_PATH=root / "budget.json", CLAUDE_USAGE_PATH=root / "usage.jsonl")
        paths.start(); self.addCleanup(paths.stop)
        cache = patch.dict(self.doggs.INDEX_CACHE, {"signature": None, "rows": (), "loaded_at": 0.0}, clear=True); cache.start(); self.addCleanup(cache.stop)
        environment = patch.dict(os.environ, {"TAG_PROPOSALS_PATH": str(root / "proposals.json")}); environment.start(); self.addCleanup(environment.stop)
        self.doggs.write_settings({}); self.doggs.write_rows([]); self.doggs.PIPELINE_STATE["paused"] = False
        self.cli = patch.object(self.doggs.llm_claude, "run_cli", return_value=CLAUDE_ANSWER); self.cli_mock = self.cli.start(); self.addCleanup(self.cli.stop)
        response = MagicMock(); response.json.return_value = OLLAMA_ANSWER
        post = patch.object(self.doggs.requests, "post", return_value=response); self.post = post.start(); self.addCleanup(post.stop)
        self.at(NIGHT)

    def at(self, moment):
        patcher = patch.object(self.doggs, "current_time", return_value=moment); patcher.start(); self.addCleanup(patcher.stop)

    def backend(self, value):
        patcher = patch.object(self.doggs, "CLASSIFY_BACKEND", value); patcher.start(); self.addCleanup(patcher.stop)

    def pdf(self, name="doc.pdf"):
        path = self.root / "incoming" / name
        with fitz.open() as document:
            document.new_page().insert_text((72, 100), LONG_TEXT[:200]); document.save(path)
        return path

    def row(self): return self.doggs.read_rows()[0]

    def test_default_is_claude(self):
        self.assertEqual("claude", self.doggs.CLASSIFY_BACKEND)
        self.assertEqual("claude", self.doggs.read_settings()["general"]["classify_backend"])
        self.doggs.process_file(self.pdf())
        self.assertEqual(1, self.cli_mock.call_count); self.post.assert_not_called()
        self.assertEqual("Claude summary.", self.row()["summary"]); self.assertEqual(1, self.doggs.claude_status(NIGHT)["calls_today"])
        self.assertTrue((self.root / "usage.jsonl").is_file())
        self.assertEqual(self.doggs.current_extraction_method(), self.row()["extraction_method"]); self.assertTrue(self.row()["extracted_at"])

    def test_ollama_selected_uses_local_llm_without_claude_budget_or_usage_log(self):
        self.backend("ollama"); self.at(DAY)  # no night window for the local model
        self.doggs.process_file(self.pdf())
        self.cli_mock.assert_not_called(); self.assertEqual(1, self.post.call_count)
        self.assertIn("/api/chat", self.post.call_args.args[0])
        row = self.row()
        self.assertEqual(("insurance", "llm", ""), (row["category"], row["category_source"], row["llm_status"])); self.assertEqual("Lokale Zusammenfassung.", row["summary"]); self.assertEqual("ollama", row["extraction_method"])
        self.assertEqual(0, self.doggs.claude_status(DAY)["calls_today"]); self.assertFalse((self.root / "usage.jsonl").exists()); self.assertFalse((self.root / "budget.json").exists())

    def test_ollama_failure_marks_llm_failed(self):
        self.backend("ollama"); self.post.side_effect = self.doggs.requests.RequestException("down")
        self.doggs.process_file(self.pdf())
        self.assertEqual("llm_failed", self.row()["llm_status"]); self.cli_mock.assert_not_called()
        self.assertEqual("heuristic", self.row()["extraction_method"])  # the backend failed, so the heuristics named the file

    def test_heuristic_selected_calls_nothing(self):
        self.backend("heuristic")
        self.doggs.process_file(self.pdf())
        self.cli_mock.assert_not_called(); self.post.assert_not_called()
        self.assertEqual("", self.row()["llm_status"]); self.assertNotEqual("llm", self.row()["category_source"]); self.assertEqual("heuristic", self.row()["extraction_method"])
        self.assertEqual(0, self.doggs.process_llm_queue(NIGHT))
        self.assertEqual("classification is set to heuristics only (Settings)", self.doggs.reclassify_one(self.row()["id"]))
        self.cli_mock.assert_not_called(); self.post.assert_not_called()

    def test_queue_and_manual_reclassify_follow_the_selector(self):
        self.at(DAY); self.doggs.process_file(self.pdf())  # claude, outside the window: queued
        self.assertEqual("pending_llm", self.row()["llm_status"]); self.cli_mock.assert_not_called()
        self.backend("ollama")
        self.assertEqual(1, self.doggs.process_llm_queue(DAY))  # the local LLM works any time and ignores the Claude budget
        self.cli_mock.assert_not_called(); self.assertEqual("", self.row()["llm_status"]); self.assertEqual("Lokale Zusammenfassung.", self.row()["summary"])
        self.backend("claude")
        self.assertEqual("", self.doggs.reclassify_one(self.row()["id"], allow_ocr=True))
        self.assertEqual(1, self.cli_mock.call_count); self.assertEqual("Claude summary.", self.row()["summary"])

    def test_selector_setting_applies_and_env_locks_it(self):
        general = self.doggs.read_settings()["general"]
        with patch.object(self.doggs, "CLASSIFY_BACKEND", "claude"):
            self.doggs.apply_general_settings({**general, "classify_backend": "ollama"}); self.assertEqual("ollama", self.doggs.CLASSIFY_BACKEND)
            self.doggs.apply_general_settings({**general, "classify_backend": "bogus"}); self.assertEqual("ollama", self.doggs.CLASSIFY_BACKEND)
            self.doggs.apply_general_settings({**general, "classify_backend": "heuristic"}); self.assertEqual("heuristic", self.doggs.CLASSIFY_BACKEND)
            self.assertNotIn("classify_backend", self.doggs.general_locked_fields())
            with patch.dict(os.environ, {"CLASSIFY_BACKEND": "claude"}):
                self.assertTrue(self.doggs.general_locked_fields()["classify_backend"])
                self.doggs.apply_general_settings({**general, "classify_backend": "ollama"}); self.assertEqual("heuristic", self.doggs.CLASSIFY_BACKEND)  # locked: unchanged

    def test_status_reports_the_backend(self):
        self.backend("heuristic")
        self.doggs.STATUS_CACHE["payload"] = None
        with patch.object(self.doggs.requests, "get", side_effect=self.doggs.requests.RequestException("x")):
            data = self.doggs.app.test_client().get("/api/status").get_json()
        self.assertEqual("heuristic", data["classify_backend"])

    def test_status_label_names_the_classifier_not_ollama(self):
        labels = {"claude": "Claude Haiku", "ollama": "Local LLM (Ollama)", "heuristic": "Heuristics only"}
        for backend, label in labels.items():
            for cached in (False, True):  # the 15 s cache must not freeze the label
                self.backend(backend)
                if not cached: self.doggs.STATUS_CACHE["payload"] = None
                with patch.object(self.doggs.requests, "get", side_effect=self.doggs.requests.RequestException("x")):
                    data = self.doggs.app.test_client().get("/api/status").get_json()
                self.assertEqual(label, data["classify_backend_label"])
                self.assertEqual(backend, data["classify_backend"])
        with patch.object(self.doggs, "AI_MODE", "heuristic"):
            self.backend("claude")
            self.assertFalse(self.doggs.app.test_client().get("/api/status").get_json()["embeddings_enabled"])

    def test_footer_markup_and_script_use_the_backend_label(self):
        client = self.doggs.app.test_client()
        html = client.get("/").get_data(as_text=True)
        self.assertIn('id="modelStatus"', html); self.assertIn('id="ollamaItem" tabindex="0" hidden', html)  # hidden until the status says Ollama is used
        js = client.get("/static/js/app.js").get_data(as_text=True)
        self.assertNotIn("'Ollama connected'", js)
        self.assertIn("classify_backend_label", js); self.assertIn("ollamaRoleSearch: 'search'", client.get("/static/js/i18n.js").get_data(as_text=True))

    def test_ollama_footer_item_rule(self):
        """Ollama is shown only for the local classifier (classify_backend ollama) or enabled search embeddings; Claude + embeddings off hides it."""
        import re
        client = self.doggs.app.test_client()
        js = client.get("/static/js/app.js").get_data(as_text=True)
        fn = js[js.index("function ollamaFooterRole(s)"):]; fn = fn[:fn.index("\n}\n")]
        self.assertIn("(s.classify_backend || 'claude') === 'ollama'", fn)
        self.assertIn("return s.embeddings_enabled ? uiText('ollamaRoleSearch') : ''", fn)
        self.assertNotIn("$('ollamaItem').hidden = false", js)
        self.assertIn("$('ollamaItem').hidden = !ollamaRole", js)
        # Server side of the rule: claude + embeddings off reports exactly the inputs that make the item absent.
        with patch.object(self.doggs, "AI_MODE", "heuristic"):
            self.backend("claude")
            self.doggs.STATUS_CACHE["payload"] = None
            with patch.object(self.doggs.requests, "get", side_effect=self.doggs.requests.RequestException("x")):
                data = client.get("/api/status").get_json()
            self.assertEqual("claude", data["classify_backend"]); self.assertFalse(data["embeddings_enabled"])
            self.assertEqual("", self.ollama_role(data))
        for backend, mode, role in (("claude", "ollama", "search"), ("ollama", "heuristic", "local LLM"), ("heuristic", "ollama", "search"), ("heuristic", "heuristic", "")):
            with patch.object(self.doggs, "AI_MODE", mode):
                self.backend(backend); self.doggs.STATUS_CACHE["payload"] = None
                with patch.object(self.doggs.requests, "get", side_effect=self.doggs.requests.RequestException("x")):
                    self.assertEqual(role, self.ollama_role(client.get("/api/status").get_json()), (backend, mode))

    @staticmethod
    def ollama_role(status):
        """Python mirror of ollamaFooterRole() in app.js (the JS test above pins its text)."""
        if (status.get("classify_backend") or "claude") == "ollama": return "local LLM"
        return "search" if status.get("embeddings_enabled") else ""

    def test_ui_is_english_only(self):
        """Labels, tooltips and dialogs are English; German stays in document data only."""
        root = Path(__file__).resolve().parents[1]
        german = __import__("re").compile(r"[äöüÄÖÜß]|\b(Dokumente?n?|Neu klassifizieren|Schließen|Abbrechen|Strg|Datei|Duplikate?|Einstellungen|Kompakt|Spalten|ausführen|neu einlesen)\b")
        for rel in ("templates/index.html", "static/js/app.js", "static/js/i18n.js", "static/js/reclassify.js", "static/js/tooltip.js"):
            for number, line in enumerate((root / rel).read_text(encoding="utf-8").splitlines(), 1):
                if __import__("re").search(r"Tag-Prüfung|Volltext|PromptHint|promptResetButton|reviewPrompt|claudeMetadataPrompt", line): continue  # German Haiku prompt settings, by request
                self.assertIsNone(german.search(line), f"German UI text in {rel}:{number}: {line[:100]}")


if __name__ == "__main__":
    unittest.main()
