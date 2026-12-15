"""OCR caching and mode, Claude-only classification, night window, queueing and the local daily budget.

No Claude CLI, OCR engine or Ollama is started: `llm_claude.run_cli` and the OCR functions are replaced, time is injected.
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_budget as cb

BERLIN = cb.TIMEZONE
NIGHT, DAY = datetime(2026, 12, 12, 3, 0, tzinfo=BERLIN), datetime(2026, 12, 12, 14, 0, tzinfo=BERLIN)
ANSWER = json.dumps({"date": "2024-03-05", "filename": "allianz-hausrat-beitrag", "category": "versicherung", "tags": ["versicherung", "deutsch", "hausrat"], "summary": "Allianz Beitragsanpassung."})
LONG_TEXT = "Allianz Hausratversicherung Beitragsanpassung zum Jahreswechsel Versicherungsnummer 12345 " * 3


class WindowAndBudget(unittest.TestCase):
    def test_window_inside_outside_and_edges(self):
        at = lambda h, m: datetime(2026, 12, 12, h, m, tzinfo=BERLIN)
        self.assertTrue(cb.in_night_window(at(1, 0))); self.assertTrue(cb.in_night_window(at(5, 59)))
        self.assertFalse(cb.in_night_window(at(0, 59))); self.assertFalse(cb.in_night_window(at(6, 0))); self.assertFalse(cb.in_night_window(at(14, 0)))

    def test_window_wraps_midnight_and_uses_berlin_time(self):
        self.assertTrue(cb.in_night_window(datetime(2026, 12, 12, 23, 30), "22:00", "02:00"))
        self.assertTrue(cb.in_night_window(datetime(2026, 12, 12, 1, 0), "22:00", "02:00"))
        self.assertFalse(cb.in_night_window(datetime(2026, 12, 12, 12, 0), "22:00", "02:00"))
        from datetime import timezone
        self.assertTrue(cb.in_night_window(datetime(2026, 12, 12, 2, 0, tzinfo=timezone.utc)))  # 03:00 in Berlin (winter time)
        self.assertFalse(cb.in_night_window(datetime(2026, 12, 12, 5, 30, tzinfo=timezone.utc)))  # 06:30 in Berlin
        self.assertFalse(cb.in_night_window(NIGHT, "03:00", "03:00"))

    def test_window_env_defaults(self):
        self.assertEqual(("01:00", "06:00"), cb.window_from_env({}))
        self.assertEqual(("02:00", "04:00"), cb.window_from_env({"CLAUDE_NIGHT_START": "02:00", "CLAUDE_NIGHT_END": "04:00"}))
        self.assertEqual(1.0, cb.budget_from_env({}))
        self.assertEqual(0.5, cb.budget_from_env({"CLAUDE_DAILY_BUDGET_EUR": "0.5"}))

    def test_budget_file_counts_calls_and_resets_each_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            budget = cb.DailyBudget(Path(tmp) / "b.json")
            self.assertEqual(0, budget.spent(NIGHT))
            state = budget.record(10_000, 200, NIGHT, env={})
            self.assertEqual(1, state["calls"]); self.assertGreater(state["cost_eur"], 0); self.assertTrue(state["last_call"]["estimated"])
            budget.record(10_000, 200, NIGHT, env={})
            self.assertEqual(2, budget.state(NIGHT)["calls"])
            self.assertEqual({"date", "calls", "cost_eur", "last_call"}, set(json.loads((Path(tmp) / "b.json").read_text())))
            self.assertEqual(0, budget.state(datetime(2026, 12, 13, 3, 0, tzinfo=BERLIN))["calls"])
            self.assertTrue(budget.exhausted(0.0001, NIGHT)); self.assertFalse(budget.exhausted(5, NIGHT))

    def test_cost_uses_price_variables(self):
        env = {"CLAUDE_PRICE_IN_PER_MTOK": "1.0", "CLAUDE_PRICE_OUT_PER_MTOK": "5.0", "CLAUDE_USD_TO_EUR": "1.0"}
        self.assertAlmostEqual(1.0 + 5.0, cb.call_cost_eur(1_000_000, 1_000_000, env))


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory(prefix="doggs-claude-tests-")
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
        self.root, self.archive = root, root / "archive"
        paths = patch.multiple(self.doggs, CSV_PATH=root / "index.csv", SETTINGS_PATH=root / "settings.json", ARCHIVE_DIR=root / "archive",
                               DUPLICATE_DIR=root / "duplicates", INCOMING_DIR=root / "incoming", CLAUDE_BUDGET_PATH=root / "budget.json", CLAUDE_USAGE_PATH=root / "usage.jsonl")
        paths.start(); self.addCleanup(paths.stop)
        cache = patch.dict(self.doggs.INDEX_CACHE, {"signature": None, "rows": (), "loaded_at": 0.0}, clear=True)
        cache.start(); self.addCleanup(cache.stop)
        environment = patch.dict(os.environ, {"TAG_PROPOSALS_PATH": str(root / "proposals.json")}); environment.start(); self.addCleanup(environment.stop)
        self.doggs.write_settings({}); self.doggs.write_rows([])
        self.doggs.PIPELINE_STATE["paused"] = False
        self.doggs.MANUAL_QUEUE.clear(); self.doggs.RECLASSIFY_WORKER = None
        self.client = self.doggs.app.test_client()
        self.calls = []
        def fake_cli(prompt, cfg):
            self.calls.append(cfg["model"]); return ANSWER
        cli = patch.object(self.doggs.llm_claude, "run_cli", side_effect=fake_cli); cli.start(); self.addCleanup(cli.stop)
        # An Ollama request in the pipeline would be a bug: fail loudly.
        ollama = patch.object(self.doggs.requests, "post", side_effect=AssertionError("Ollama must not be called")); ollama.start(); self.addCleanup(ollama.stop)

    def at(self, moment):
        patcher = patch.object(self.doggs, "current_time", return_value=moment); patcher.start(); self.addCleanup(patcher.stop)

    def text_pdf(self, name="doc.pdf", text=LONG_TEXT, folder=None):
        path = (folder or self.root / "incoming") / name
        with fitz.open() as document:
            document.new_page().insert_text((72, 100), text[:200]); document.save(path)
        return path

    def blank_pdf(self, name="scan.pdf"):
        path = self.root / "incoming" / name
        with fitz.open() as document:
            document.new_page(); document.save(path)
        return path

    def rows(self): return self.doggs.read_rows()

    # --- classification: Claude only -------------------------------------------------------
    def test_no_ollama_function_or_call_in_pipeline(self):
        for name in ("ai_extract", "ai_summary", "automatic_ai_extract", "run_llm_rerun"): self.assertFalse(hasattr(self.doggs, name), name)
        self.assertFalse(hasattr(self.doggs, "CLASSIFIER")); self.assertFalse(hasattr(self.doggs, "LLM_BACKEND"))
        self.at(NIGHT)
        self.doggs.process_file(self.text_pdf())  # requests.post would raise AssertionError
        self.assertEqual(["claude-haiku-4-5"], self.calls)
        row = self.rows()[0]
        self.assertEqual(("versicherung", "llm", ""), (row["category"], row["category_source"], row["llm_status"]))
        self.assertIn("allianz-hausrat-beitrag", row["stored_path"])

    def test_model_is_configurable(self):
        self.at(NIGHT)
        with patch.dict(os.environ, {"CLAUDE_MODEL": "claude-haiku-5-5"}): self.doggs.process_file(self.text_pdf())
        self.assertEqual(["claude-haiku-5-5"], self.calls)

    # --- night window and queueing ---------------------------------------------------------
    def test_outside_window_documents_are_queued_without_a_call(self):
        self.at(DAY)
        self.doggs.process_file(self.text_pdf())
        self.assertEqual([], self.calls)
        row = self.rows()[0]
        self.assertEqual("pending_llm", row["llm_status"]); self.assertNotEqual("llm", row["category_source"])
        self.assertTrue((self.archive / row["stored_path"]).is_file())  # archived with heuristic metadata right away

    def test_queue_runs_only_inside_the_window_and_uses_cached_text(self):
        self.at(DAY); self.doggs.process_file(self.text_pdf())
        self.assertEqual(0, self.doggs.process_llm_queue(DAY)); self.assertEqual([], self.calls)
        self.assertEqual(1, self.doggs.process_llm_queue(NIGHT))
        row = self.rows()[0]
        self.assertEqual(("", "llm", "versicherung"), (row["llm_status"], row["category_source"], row["category"]))
        self.assertEqual(0, self.doggs.process_llm_queue(NIGHT))  # nothing left; no second call
        self.assertEqual(1, len(self.calls))

    def test_processing_list_shows_current_queued_document_first_without_duplicate(self):
        self.at(DAY)
        self.doggs.process_file(self.text_pdf("a.pdf")); self.doggs.process_file(self.text_pdf("b.pdf", text=LONG_TEXT + " zweites Dokument"))
        expected = [str(self.doggs.file_path_for_row(row)) for row in self.rows() if row["llm_status"] == "pending_llm"]
        self.assertEqual(2, len(expected))
        snapshots = []
        client = self.doggs.app.test_client()
        def capture(prompt, cfg):
            snapshots.append(client.get("/api/status").get_json()["pipeline"]["backlog"]); return ANSWER
        with patch.object(self.doggs.llm_claude, "run_cli", side_effect=capture):
            self.assertEqual(2, self.doggs.process_llm_queue(NIGHT))  # snapshot taken during the first call; both documents then run
        backlog = snapshots[0]
        paths = [item["path"] for item in backlog]
        self.assertEqual(len(paths), len(set(paths)))  # no document listed twice
        self.assertEqual(expected, paths)  # current item first, then the rest of the queue in order
        self.assertEqual(("wird klassifiziert", "wartet auf Klassifizierung"), (backlog[0]["stage"], backlog[1]["stage"]))  # was "wartet auf Klassifikation"
        self.assertEqual(("", ""), (self.doggs.PIPELINE_STATE["processing_path"], self.doggs.PIPELINE_STATE["processing"]))  # cleared after the call

    def test_incoming_file_waits_for_ocr_then_for_classification(self):
        self.at(DAY)
        scan = self.blank_pdf("scan.pdf")
        self.doggs.STATUS_CACHE["payload"] = None
        with patch.object(self.doggs, "OCR_AUTO", False):
            backlog = self.client.get("/api/status").get_json()["pipeline"]["backlog"]
        self.assertEqual([("scan.pdf", "wartet auf OCR", "automatic")], [(i["name"], i["stage"], i["list"]) for i in backlog])
        # OCR delivers text: the document is archived and waits for the night run
        with patch.object(self.doggs, "OCR_AUTO", True), patch.object(self.doggs, "ocr_top_region", return_value=LONG_TEXT):
            self.doggs.process_file(scan)
        self.doggs.STATUS_CACHE["payload"] = None
        backlog = self.client.get("/api/status").get_json()["pipeline"]["backlog"]
        self.assertEqual([("wartet auf Klassifizierung", "automatic")], [(i["stage"], i["list"]) for i in backlog])
        self.assertEqual([], self.calls)  # no Claude call outside the window

    def test_backlog_lists_manual_before_automatic_with_stages(self):
        self.at(DAY)
        with patch.object(self.doggs, "OCR_AUTO", False), patch.object(self.doggs, "ocr_top_region", side_effect=AssertionError("no OCR")), \
             patch.object(self.doggs, "ocr_text", side_effect=AssertionError("no OCR")):
            self.doggs.process_file(self.blank_pdf("scan-manual.pdf"))  # archived without text: needs OCR
        self.doggs.process_file(self.text_pdf("manual-text.pdf", text="Allianz Hausrat manuell " * 6))  # pending, has text
        self.doggs.process_file(self.text_pdf("auto.pdf", text="Allianz Hausrat automatisch " * 6))  # pending, automatic list
        scan_row, text_row, auto_row = self.rows()  # archived in processing order
        self.assertEqual(("no_text", "pending_llm", "pending_llm"), (scan_row["llm_status"], text_row["llm_status"], auto_row["llm_status"]))
        self.doggs.enqueue_manual([scan_row["id"], text_row["id"]], {row["id"]: row for row in self.rows()}, start=False)
        self.doggs.STATUS_CACHE["payload"] = None
        backlog = self.client.get("/api/status").get_json()["pipeline"]["backlog"]
        self.assertEqual(["manual", "manual", "automatic"], [item["list"] for item in backlog])
        self.assertEqual(["wartet auf OCR", "wartet auf Klassifizierung", "wartet auf Klassifizierung"], [item["stage"] for item in backlog])
        self.assertEqual([scan_row["id"], text_row["id"]], [item["id"] for item in self.doggs.MANUAL_QUEUE])  # request order
        self.assertEqual(3, len({item["path"] for item in backlog}))  # the manual-text document is listed once, in the manual list
        self.doggs.MANUAL_QUEUE.clear()

    def test_footer_table_shows_backlog_unsupported_and_finished_documents_with_ids(self):
        self.at(DAY)
        self.doggs.PIPELINE_HISTORY.clear(); self.addCleanup(self.doggs.PIPELINE_HISTORY.clear)
        self.doggs.process_file(self.text_pdf("auto.pdf", text="Allianz Hausrat automatisch " * 6))  # archived, waits for the night run
        self.doggs.process_file(self.text_pdf("done.pdf", text="Allianz Hausrat erledigt " * 6))
        auto_row, done_row = (next(row for row in self.rows() if name in row["stored_path"]) for name in ("auto", "done"))
        self.doggs.mutate_row(done_row["id"], lambda item: item.update(llm_status=""))  # not pending: only the manual request classifies it
        (self.root / "incoming" / "notes.xyz").write_text("not a document")
        with patch.object(self.doggs.shutil, "which", return_value="/usr/bin/claude"):
            self.doggs.run_reclassify([done_row["id"]])  # finished: leaves the manual queue, stays in the table as history
        self.assertEqual([], self.doggs.MANUAL_QUEUE)
        self.doggs.STATUS_CACHE["payload"] = None
        table = self.client.get("/api/status").get_json()["pipeline"]["table"]
        self.assertEqual(("automatisch", auto_row["id"]), next((item["status"], item["id"]) for item in table if item["id"] == auto_row["id"]))
        self.assertEqual(("erledigt", done_row["id"]), next((item["status"], item["id"]) for item in table if item["id"] == done_row["id"]))
        self.assertEqual(1, sum(1 for item in table if item["id"] == done_row["id"]))  # one row per document
        self.assertEqual(("notes.xyz", "nicht unterstützt", ""), next((item["name"], item["status"], item["id"]) for item in table if item["name"] == "notes.xyz"))
        self.assertEqual(["automatisch", "nicht unterstützt", "erledigt"], [item["status"] for item in table])  # backlog, unsupported files, then history

    def test_manual_request_during_automatic_run_is_queued_and_starts_without_window(self):
        self.at(DAY)  # 14:00: outside the night window the whole time
        self.doggs.process_file(self.text_pdf("auto.pdf", text="Allianz Hausrat automatisch " * 6))  # pending: for the night run
        self.doggs.process_file(self.text_pdf("manual.pdf", text="Allianz Hausrat manuell " * 6))
        manual_row = next(row for row in self.rows() if "manual" in Path(row["stored_path"]).name)
        self.doggs.mutate_row(manual_row["id"], lambda item: item.update(llm_status=""))  # not pending: only the manual request classifies it
        self.assertFalse(self.doggs.claude_status(DAY)["automatic_allowed"])
        seen = {}
        def cli_during_automatic_run(prompt, cfg):
            if "started" not in seen:  # the automatic run is active now: a manual request arrives
                response = self.doggs.app.test_client().post("/api/reclassify", json={"ids": [manual_row["id"]], "confirm": True, "expected_count": 1})
                seen.update(started=response.get_json(), worker=self.doggs.RECLASSIFY_WORKER)
            self.calls.append(cfg["model"]); return ANSWER
        with patch.object(self.doggs.llm_claude, "run_cli", side_effect=cli_during_automatic_run), patch.object(self.doggs.shutil, "which", return_value="/usr/bin/claude"):
            classified = self.doggs.process_llm_queue(NIGHT)  # the automatic run, inside the window
            seen["worker"].join(10)
        self.assertTrue(seen["started"]["started"]); self.assertFalse(seen["started"]["queued"])  # no manual run was active: it starts right away
        self.assertEqual(1, classified)  # the automatic run classified its own document only
        self.assertEqual(2, len(self.calls))
        manual_after = next(row for row in self.rows() if row["id"] == manual_row["id"])
        self.assertEqual(("", "versicherung"), (manual_after["llm_status"], manual_after["category"]))
        self.assertEqual([], self.doggs.MANUAL_QUEUE)

    def test_cli_failure_marks_llm_failed_and_is_not_retried(self):
        self.at(NIGHT)
        with patch.object(self.doggs.llm_claude, "run_cli", side_effect=self.doggs.llm_claude.ClaudeError("boom")):
            self.doggs.process_file(self.text_pdf())
        row = self.rows()[0]
        self.assertEqual("llm_failed", row["llm_status"]); self.assertTrue(row["slug"])  # heuristic file name remains
        self.assertEqual(0, self.doggs.process_llm_queue(NIGHT)); self.assertEqual([], self.calls)

    # --- budget ----------------------------------------------------------------------------
    def test_budget_reached_stops_automatic_calls(self):
        self.at(NIGHT)
        with patch.dict(os.environ, {"CLAUDE_DAILY_BUDGET_EUR": "0.0001"}):
            self.doggs.process_file(self.text_pdf("a.pdf"))   # first call fits (nothing spent yet) and is recorded
            self.assertEqual(1, len(self.calls)); self.assertTrue(self.doggs.claude_status(NIGHT)["budget_exhausted"])
            self.doggs.process_file(self.text_pdf("b.pdf", text=LONG_TEXT.replace("Allianz", "Telekom")))
        self.assertEqual(1, len(self.calls))
        self.assertEqual(["", "pending_llm"], sorted(r["llm_status"] for r in self.rows()))
        with patch.dict(os.environ, {"CLAUDE_DAILY_BUDGET_EUR": "0.0001"}): self.assertEqual(0, self.doggs.process_llm_queue(NIGHT))
        self.assertEqual(1, self.doggs.process_llm_queue(NIGHT))  # default budget of 1 EUR: the queue continues
        self.assertEqual(2, self.doggs.claude_status(NIGHT)["calls_today"])

    def test_budget_file_records_calls(self):
        self.at(NIGHT); self.doggs.process_file(self.text_pdf())
        data = json.loads((self.root / "budget.json").read_text())
        self.assertEqual((1, "2026-12-12"), (data["calls"], data["date"])); self.assertGreater(data["cost_eur"], 0)

    def test_manual_runs_ignore_window_and_exhausted_budget(self):
        self.at(DAY); self.doggs.process_file(self.text_pdf())
        row_id = self.rows()[0]["id"]
        with patch.dict(os.environ, {"CLAUDE_DAILY_BUDGET_EUR": "0"}):
            self.assertFalse(self.doggs.claude_status(DAY)["automatic_allowed"])
            self.assertEqual("", self.doggs.reclassify_one(row_id, allow_ocr=True))
        self.assertEqual(1, len(self.calls)); self.assertEqual("", self.rows()[0]["llm_status"])

    def test_rerun_endpoint_needs_confirmation_and_reports_budget(self):
        self.at(DAY); self.doggs.process_file(self.text_pdf()); row_id = self.rows()[0]["id"]
        client = self.doggs.app.test_client()
        denied = client.post(f"/api/file/{row_id}/rerun-pipeline", json={})
        self.assertEqual(400, denied.status_code); self.assertIn("remaining_eur", denied.get_json()["budget"])
        self.assertEqual(1.0, client.get("/api/claude/budget").get_json()["daily_budget_eur"])
        self.assertTrue(client.get("/api/claude/budget").get_json()["estimate_only"])
        self.assertEqual([], self.calls)

    # --- OCR: always cached, OCR_AUTO ------------------------------------------------------
    def test_ocr_result_is_cached_in_the_index(self):
        self.at(DAY)
        with patch.object(self.doggs, "OCR_AUTO", True), patch.object(self.doggs, "ocr_top_region", return_value=LONG_TEXT) as ocr:
            self.doggs.process_file(self.blank_pdf())
        self.assertEqual(1, ocr.call_count)
        row = self.rows()[0]
        self.assertIn("Allianz", row["ocr_text"]); self.assertEqual("ocr", row["source"]); self.assertEqual("pending_llm", row["llm_status"])

    def test_ocr_auto_off_runs_no_ocr_for_new_documents(self):
        self.at(NIGHT)
        with patch.object(self.doggs, "OCR_AUTO", False), patch.object(self.doggs, "ocr_top_region", side_effect=AssertionError("no OCR")), \
             patch.object(self.doggs, "ocr_text", side_effect=AssertionError("no OCR")):
            self.doggs.process_file(self.blank_pdf())
        row = self.rows()[0]
        self.assertEqual(("", "no_text"), (row["ocr_text"], row["llm_status"])); self.assertEqual([], self.calls)

    def test_ocr_auto_default_and_env(self):
        self.assertTrue(self.doggs.OCR_AUTO)  # default on for new documents
        self.assertNotIn("OCR_AUTO", os.environ)

    def test_images_are_not_ocrd_when_auto_is_off(self):
        image = self.root / "incoming" / "scan.png"
        from PIL import Image
        Image.new("RGB", (40, 40), "white").save(image)
        with patch.object(self.doggs.pytesseract, "image_to_string", side_effect=AssertionError("no OCR")):
            self.assertEqual(("", "ocr-skipped"), self.doggs.read_document_text(image, ocr=False))
        with patch.object(self.doggs.pytesseract, "image_to_string", return_value=LONG_TEXT):
            self.assertEqual("ocr", self.doggs.document_content_ex(image, ocr=True)[1])
            self.assertIn("Allianz", self.doggs.document_content_ex(image, ocr=True)[4])

    def test_manual_ocr_is_cached_and_unblocks_queue(self):
        self.at(DAY)
        with patch.object(self.doggs, "OCR_AUTO", False): self.doggs.process_file(self.blank_pdf())
        row_id = self.rows()[0]["id"]
        with patch.object(self.doggs, "ocr_text", return_value=LONG_TEXT) as ocr:
            self.doggs.run_ocr(row_id, False)
        self.assertEqual(1, ocr.call_count)
        row = self.rows()[0]
        self.assertEqual((LONG_TEXT, "pending_llm"), (row["ocr_text"], row["llm_status"]))
        self.doggs.process_llm_queue(NIGHT); self.assertEqual("", self.rows()[0]["llm_status"])

    def test_reextract_and_reclassify_use_cached_ocr_and_start_no_ocr(self):
        self.at(DAY)
        with patch.object(self.doggs, "OCR_AUTO", True), patch.object(self.doggs, "ocr_top_region", return_value=LONG_TEXT):
            self.doggs.process_file(self.blank_pdf())
        row_id = self.rows()[0]["id"]
        with patch.object(self.doggs, "ocr_text", side_effect=AssertionError("no OCR")), patch.object(self.doggs, "ocr_top_region", side_effect=AssertionError("no OCR")):
            self.assertEqual("", self.doggs.reclassify_one(row_id))
            self.doggs.run_normal_pipeline(row_id)
        self.assertEqual("complete", self.doggs.NORMAL_SCAN_STATE[row_id]["state"]); self.assertEqual("", self.doggs.NORMAL_SCAN_STATE[row_id]["note"])
        self.assertEqual(2, len(self.calls))

    def test_no_text_at_all_automatic_never_ocrs_manual_says_so(self):
        self.at(NIGHT)
        with patch.object(self.doggs, "OCR_AUTO", False): self.doggs.process_file(self.blank_pdf())
        row_id = self.rows()[0]["id"]
        with patch.object(self.doggs, "ocr_text", side_effect=AssertionError("no OCR")):
            self.assertIn("no text", self.doggs.reclassify_one(row_id))  # Haiku-free refusal without OCR
        self.assertEqual([], self.calls)
        with patch.object(self.doggs, "ocr_text", return_value=LONG_TEXT) as ocr:
            self.doggs.run_normal_pipeline(row_id)
        state = self.doggs.NORMAL_SCAN_STATE[row_id]
        self.assertEqual(("complete", 1), (state["state"], ocr.call_count)); self.assertIn("OCR ran once", state["note"])
        self.assertIn("Allianz", self.rows()[0]["ocr_text"]); self.assertEqual(1, len(self.calls))

    def test_search_index_never_starts_ocr(self):
        self.at(DAY)
        with patch.object(self.doggs, "OCR_AUTO", False): self.doggs.process_file(self.blank_pdf())
        with patch.object(self.doggs.pytesseract, "image_to_string", side_effect=AssertionError("no OCR")):
            self.doggs.full_text_for_row(self.rows()[0])

    def test_first_page_of_cached_ocr_is_the_claude_input(self):
        seen = []
        def runner(prompt, cfg): seen.append(prompt); return ANSWER
        pages = "Allianz Beitrag Versicherungsschein " * 6 + "\fSEITE ZWEI GEHEIMTEXT " * 4
        self.doggs.claude_extract(pages, None, runner=runner)
        self.assertIn("Allianz", seen[0]); self.assertNotIn("GEHEIMTEXT", seen[0].split("<document>")[1].split("[Headings")[0])


if __name__ == "__main__":
    unittest.main()
