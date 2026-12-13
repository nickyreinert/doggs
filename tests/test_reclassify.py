"""Selective re-classification: filters, selection, confirmation and failure handling. The Claude CLI is never started."""
import csv
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class FakeWorker:
    """Stands in for the run thread: start() does nothing, is_alive() reports whether a run is still going."""
    def __init__(self, alive=False): self.alive = alive
    def start(self): self.alive = True
    def is_alive(self): return self.alive


class ReclassifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory(prefix="doggs-tests-")
        root = Path(cls.storage.name)
        env = {key: str(root / key.lower()) for key in ("INCOMING_DIR", "ARCHIVE_DIR", "DATA_DIR", "ERROR_DIR", "DUPLICATE_DIR", "TRASH_DIR", "THUMB_DIR")}
        env.update(CSV_PATH=str(root / "index.csv"), SETTINGS_PATH=str(root / "settings.json"), SEARCH_DB_PATH=str(root / "search.sqlite"), AI_MODE="heuristic")
        with patch.dict(os.environ, env):
            import app
        cls.doggs = app

    @classmethod
    def tearDownClass(cls): cls.storage.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=self.storage.name)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name); (root / "archive").mkdir()
        paths = patch.multiple(self.doggs, CSV_PATH=root / "index.csv", SETTINGS_PATH=root / "settings.json", ARCHIVE_DIR=root / "archive", CLAUDE_USAGE_PATH=root / "usage.jsonl", CLAUDE_BUDGET_PATH=root / "budget.json")
        paths.start(); self.addCleanup(paths.stop)
        cache = patch.dict(self.doggs.INDEX_CACHE, {"signature": None, "rows": (), "loaded_at": 0.0}, clear=True)
        cache.start(); self.addCleanup(cache.stop)
        self.archive = root / "archive"
        self.client = self.doggs.app.test_client()
        self.doggs.RECLASSIFY_STATE.update(state="idle", current=0, total=0, ok=0, failed=[], stop_requested=False)
        self.doggs.MANUAL_QUEUE.clear(); self.addCleanup(setattr, self.doggs, "RECLASSIFY_WORKER", None)
        self.doggs.RECLASSIFY_WORKER = None
        self.doggs.write_settings({})

    def row(self, row_id, year="2025", name=None, **values):
        name = name or f"{year}-01-01_{row_id}.pdf"
        (self.archive / year).mkdir(exist_ok=True); (self.archive / year / name).write_bytes(b"%PDF-1.4 fixture")
        row = dict.fromkeys(self.doggs.FIELDNAMES, "")
        row.update(id=row_id, stored_path=f"{year}/{name}", location="archive", year=year, date=f"{year}-01-01", category="sonstiges",
                   category_source="fast", tokens="old-tag", summary="old summary", slug="old", ocr_text="Rechnung der Muster GmbH Nr. 12 " * 3)
        row.update(values); return row

    def seed(self, *rows): self.doggs.write_rows(list(rows))

    def good(self, **over):
        return {"controlled": True, "tags": ["invoice", "deutsch", "utilities"], "slug": "muster-rechnung", "summary": "Rechnung der Muster GmbH.", "category": "rechnung", **over}

    # --- filters and selection -------------------------------------------------------------
    # --- re-scan scope (no OCR, no CLI: the worker thread is replaced) ------------------------
    def start_rescan(self, **kwargs):
        self.doggs.RESCAN_STATE.update(state="idle", stop_requested=False)
        with patch.object(self.doggs.threading, "Thread") as thread:
            response = self.client.post("/api/rescan", **kwargs)
        return response, thread

    def test_rescan_with_ids_only_covers_the_selection(self):
        self.seed(self.row("a"), self.row("b"), self.row("c"))
        response, thread = self.start_rescan(json={"ids": ["a", "c", "missing"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(thread.call_args.kwargs["args"], (["a", "c"],))
        self.assertEqual(self.doggs.RESCAN_STATE["total"], 2)

    def test_rescan_without_ids_covers_the_whole_archive(self):
        self.seed(self.row("a"), self.row("b"), self.row("c"))
        response, thread = self.start_rescan()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(thread.call_args.kwargs["args"], (["a", "b", "c"],))
        self.assertEqual(self.doggs.RESCAN_STATE["total"], 3)

    def test_rescan_rejects_empty_or_unknown_selection(self):
        self.seed(self.row("a"))
        self.assertEqual(self.start_rescan(json={"ids": []})[0].status_code, 400)
        response, thread = self.start_rescan(json={"ids": ["nope"]})
        self.assertEqual(response.status_code, 404)
        thread.assert_not_called()

    def test_status_reports_document_count(self):
        self.seed(self.row("a"), self.row("b"))
        self.assertEqual(self.client.get("/api/status").get_json()["document_count"], 2)

    def test_parse_years(self):
        self.assertEqual(["2025", "2026"], self.doggs.parse_years("2025, 2026"))
        self.assertEqual(["2025"], self.doggs.parse_years("2025 2025 abc 99"))
        self.assertEqual([], self.doggs.parse_years(""))

    def test_year_filter_and_exclusions(self):
        self.seed(self.row("a", "2025"), self.row("b", "2026"), self.row("c", "2024"),
                  self.row("d", "2025", name="dup.pdf", is_duplicate="1", duplicate_of="a"), self.row("e", "2025", name="x.pdf", location="duplicates"))
        settings = self.doggs.read_settings(); rows = self.doggs.read_rows()
        ids = lambda **kw: [r["id"] for r in self.doggs.reclassify_candidates(rows, settings, **kw)]
        self.assertEqual(["b", "a"], ids(years=["2025", "2026"]))
        self.assertEqual(["a"], ids(years=["2025"]))
        self.assertEqual(["b", "a", "c"], ids())
        self.assertEqual([], ids(years=["1999"]))

    def test_category_and_text_filters_combine_with_year(self):
        self.seed(self.row("a", "2025", category="rechnung"), self.row("b", "2025", category="bank", summary="Kontoauszug"), self.row("c", "2026", category="rechnung"))
        settings = self.doggs.read_settings(); rows = self.doggs.read_rows()
        ids = lambda **kw: [r["id"] for r in self.doggs.reclassify_candidates(rows, settings, **kw)]
        self.assertEqual(["a"], ids(years=["2025"], categories=["rechnung"]))
        self.assertEqual(["b"], ids(query="kontoauszug"))

    def test_resolve_ids_drops_unknown_duplicates_and_repeats(self):
        self.seed(self.row("a"), self.row("b", name="b.pdf", is_duplicate="1"), self.row("c", name="c.pdf"))
        self.assertEqual(["c", "a"], self.doggs.resolve_reclassify_ids(self.doggs.read_rows(), ["c", "zzz", "b", "a", "c", "", None]))

    def test_candidates_endpoint_returns_all_ids_and_estimate(self):
        self.seed(self.row("a", "2025"), self.row("b", "2026"), self.row("c", "2024"))
        data = self.client.get("/api/reclassify/candidates?years=2025,2026").get_json()
        self.assertEqual(2, data["total"]); self.assertEqual(["b", "a"], data["ids"]); self.assertEqual(2, data["estimate"]["documents"])
        self.assertGreater(data["estimate"]["usd"], 0)
        est = self.client.post("/api/reclassify/estimate", json={"ids": ["a", "nope"]}).get_json()
        self.assertEqual(1, est["count"])

    # --- confirmation gate -----------------------------------------------------------------
    def test_start_requires_confirmation_and_matching_count(self):
        self.seed(self.row("a"), self.row("b", name="b.pdf"))
        started = []
        with patch.object(self.doggs.threading, "Thread", side_effect=lambda **kw: started.append(kw) or FakeWorker()), \
             patch.object(self.doggs.shutil, "which", return_value="/usr/bin/claude"):
            post = lambda **body: self.client.post("/api/reclassify", json=body)
            self.assertEqual(400, post(ids=["a"]).status_code)
            self.assertEqual(400, post(ids=["a"], confirm="yes", expected_count=1).status_code)
            self.assertEqual(400, post(ids=[], confirm=True, expected_count=0).status_code)
            self.assertEqual(409, post(ids=["a", "b"], confirm=True, expected_count=1).status_code)
            self.assertEqual([], started)
            ok = post(ids=["a", "b", "ghost"], confirm=True, expected_count=2)
            self.assertEqual(200, ok.status_code); self.assertEqual(2, ok.get_json()["count"]); self.assertEqual(1, len(started))
            # A request while a worker runs is queued, not refused: it joins the queue and no second thread starts.
            queued = post(ids=["a"], confirm=True, expected_count=1)
            self.assertEqual(200, queued.status_code); self.assertTrue(queued.get_json()["queued"]); self.assertEqual(1, len(started))
            self.assertEqual(["a", "b"], [item["id"] for item in self.doggs.MANUAL_QUEUE if item["state"] == "waiting"])  # "a" is still waiting: not queued twice

    def test_missing_cli_is_reported_without_starting(self):
        self.seed(self.row("a"))
        with patch.object(self.doggs.shutil, "which", return_value=None):
            self.assertEqual(503, self.client.post("/api/reclassify", json={"ids": ["a"], "confirm": True, "expected_count": 1}).status_code)
        self.assertEqual("idle", self.doggs.RECLASSIFY_STATE["state"])

    def test_stale_running_state_without_a_live_worker_does_not_block_a_new_run(self):
        self.seed(self.row("a"))
        self.addCleanup(setattr, self.doggs, "RECLASSIFY_WORKER", None)
        self.doggs.RECLASSIFY_STATE.update(state="running", current=1, total=3)  # the run ended without resetting its state
        self.doggs.RECLASSIFY_WORKER = None
        self.doggs.STATUS_CACHE["payload"] = None
        self.assertEqual("idle", self.client.get("/api/status").get_json()["reclassify"]["state"])
        worker = FakeWorker()
        with patch.object(self.doggs.threading, "Thread", return_value=worker) as thread, patch.object(self.doggs.shutil, "which", return_value="/usr/bin/claude"):
            response = self.client.post("/api/reclassify", json={"ids": ["a"], "confirm": True, "expected_count": 1})
        self.assertEqual(200, response.status_code); self.assertTrue(response.get_json()["started"])
        thread.assert_called_once(); self.assertIs(worker, self.doggs.RECLASSIFY_WORKER)
        self.assertEqual("running", self.doggs.RECLASSIFY_STATE["state"])

    def test_live_worker_appends_a_second_request_instead_of_refusing(self):  # was: test_live_worker_blocks_a_second_run (409 "already in progress")
        self.seed(self.row("a"), self.row("b", name="b.pdf"))
        self.doggs.RECLASSIFY_STATE.update(state="running")
        self.doggs.RECLASSIFY_WORKER = FakeWorker(alive=True)
        self.doggs.MANUAL_QUEUE.append({"id": "a", "name": "a.pdf", "path": "", "state": "running"})
        with patch.object(self.doggs.threading, "Thread") as thread, patch.object(self.doggs.shutil, "which", return_value="/usr/bin/claude"):
            response = self.client.post("/api/reclassify", json={"ids": ["b"], "confirm": True, "expected_count": 1})
        self.assertEqual(200, response.status_code); self.assertTrue(response.get_json()["queued"])
        thread.assert_not_called()  # the running worker takes the new document
        self.assertEqual([("a", "running"), ("b", "waiting")], [(i["id"], i["state"]) for i in self.doggs.MANUAL_QUEUE])

    def test_worker_exit_without_final_state_resets_running(self):
        self.seed(self.row("a"))
        with patch.object(self.doggs, "reclassify_one", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt): self.doggs.run_reclassify(["a"])
        self.assertEqual("error", self.doggs.RECLASSIFY_STATE["state"]); self.assertFalse(self.doggs.reclassify_running())

    # --- writing results -------------------------------------------------------------------
    def test_second_manual_request_while_worker_runs_is_appended_and_both_run(self):
        self.seed(self.row("a"), self.row("b", name="b.pdf"))
        import threading as real_threading
        first_started, gate, done = real_threading.Event(), real_threading.Event(), []
        def slow_reclassify(row_id, extractor=None, allow_ocr=False, notes=None, automatic=False):
            first_started.set(); gate.wait(5); done.append(row_id); return ""
        with patch.object(self.doggs, "reclassify_one", side_effect=slow_reclassify), patch.object(self.doggs.shutil, "which", return_value="/usr/bin/claude"):
            first = self.client.post("/api/reclassify", json={"ids": ["a"], "confirm": True, "expected_count": 1})
            self.assertTrue(first_started.wait(5))  # the worker is busy with "a"
            second = self.client.post("/api/reclassify", json={"ids": ["b"], "confirm": True, "expected_count": 1})
            self.assertEqual(200, second.status_code); self.assertTrue(second.get_json()["queued"])
            gate.set(); self.doggs.RECLASSIFY_WORKER.join(5)
        self.assertEqual(["a", "b"], done)
        self.assertEqual("complete", self.doggs.RECLASSIFY_STATE["state"]); self.assertEqual(2, self.doggs.RECLASSIFY_STATE["ok"])
        self.assertEqual([], self.doggs.MANUAL_QUEUE)

    def test_success_goes_through_pipeline_and_keeps_file(self):
        self.seed(self.row("a", tokens="old-tag", tags="mine"))
        self.assertEqual("", self.doggs.reclassify_one("a", lambda text, path: self.good()))
        row = self.doggs.read_rows()[0]
        self.assertEqual(("rechnung", "llm"), (row["category"], row["category_source"]))
        self.assertEqual("invoice deutsch utilities", row["tokens"]); self.assertEqual("mine", row["tags"])
        self.assertTrue(row["stored_path"].endswith("muster-rechnung.pdf"))
        self.assertTrue((self.archive / row["stored_path"]).is_file())
        self.assertEqual(1, len(list(self.archive.rglob("*.pdf"))))  # moved, never duplicated or deleted

    def test_failure_keeps_old_results(self):
        self.seed(self.row("a"))
        before = self.doggs.read_rows()[0]
        self.assertTrue(self.doggs.reclassify_one("a", lambda text, path: {}))
        self.assertEqual(before, self.doggs.read_rows()[0])
        self.assertTrue((self.archive / before["stored_path"]).is_file())

    def test_run_continues_after_a_failure_and_reports_it(self):
        self.seed(self.row("a"), self.row("b", name="b.pdf"), self.row("c", name="c.pdf"))
        def extractor(text, path):
            if path.name == "b.pdf": return {}
            if path.name == "c.pdf": raise RuntimeError("boom")
            return self.good()
        self.doggs.run_reclassify(["a", "b", "c"], extractor)
        state = self.doggs.RECLASSIFY_STATE
        self.assertEqual(("complete", 3, 1), (state["state"], state["current"], state["ok"]))
        self.assertEqual({"b", "c"}, {f["id"] for f in state["failed"]})
        by_id = {r["id"]: r for r in self.doggs.read_rows()}
        self.assertEqual("rechnung", by_id["a"]["category"]); self.assertEqual("sonstiges", by_id["b"]["category"]); self.assertEqual("sonstiges", by_id["c"]["category"])

    def test_stop_request_cancels(self):
        self.seed(self.row("a"))
        def extractor(text, path): self.doggs.RECLASSIFY_STATE["stop_requested"] = True; return self.good()
        self.seed(self.row("a"), self.row("b", name="b.pdf"))
        self.doggs.run_reclassify(["a", "b"], extractor)
        self.assertEqual("cancelled", self.doggs.RECLASSIFY_STATE["state"]); self.assertEqual(1, self.doggs.RECLASSIFY_STATE["ok"])

    def test_manual_category_survives(self):
        self.seed(self.row("a", category="persoenlich", category_source="manual"))
        self.doggs.reclassify_one("a", lambda text, path: self.good())
        self.assertEqual(("persoenlich", "manual"), tuple(self.doggs.read_rows()[0][k] for k in ("category", "category_source")))

    # --- unclassified state ----------------------------------------------------------------
    def test_no_catch_all_unclassified_is_flagged(self):
        self.assertEqual(("unclassified", "unclassified"), self.doggs.choose_category({"controlled": True, "category": ""}, "document", "text"))
        self.assertEqual(("unclassified", "unclassified"), self.doggs.choose_category({"controlled": True, "category": "sonstiges"}, "document", "text"))
        self.assertEqual(("karriere", "llm"), self.doggs.choose_category({"controlled": True, "category": "karriere"}, "document", "text"))
        self.assertEqual(("familie", "llm"), self.doggs.choose_category({"controlled": True, "category": "familie"}, "document", "text"))

    def test_unclassified_appears_in_category_facet(self):
        self.seed(self.row("a", category="unclassified", category_source="unclassified"))
        values = [c["value"] for c in self.client.get("/api/index").get_json()["categories"]]
        self.assertIn("unclassified", values)

    # --- extraction marker: every write path that extracts metadata sets extraction_method / extracted_at ---
    def test_reclassify_one_marks_current_method(self):
        self.seed(self.row("a"))
        self.assertEqual("", self.doggs.reclassify_one("a", extractor=lambda text, path=None: self.good()))
        row = self.doggs.read_rows()[0]
        self.assertEqual(row["extraction_method"], self.doggs.current_extraction_method())
        self.assertRegex(row["extracted_at"], r"^\d{4}-\d\d-\d\dT[\d:]+[+-]\d\d:\d\d$")

    def test_classified_date_replaces_old_prefix_and_year_folder(self):
        self.seed(self.row("a", year="2024", name="2024-11-27_rechnung-frankfurt.pdf", date="2024-11-27"))
        fake = {"controlled": True, "tags": ["invoice", "deutsch"], "slug": "vml-gehaltsabrechnung", "summary": "Gehaltsabrechnung.",
                "category": "rechnung", "date": "2025-01-28"}
        self.assertEqual("", self.doggs.reclassify_one("a", lambda text, path=None: dict(fake)))
        row = self.doggs.read_rows()[0]
        self.assertEqual(("2025-01-28", "2025"), (row["date"], row["year"]))
        self.assertEqual("2025/2025-01-28_vml-gehaltsabrechnung.pdf", row["stored_path"])
        self.assertTrue((self.archive / row["stored_path"]).is_file())
        self.assertFalse((self.archive / "2024" / "2024-11-27_rechnung-frankfurt.pdf").exists())

    def test_reclassify_updates_automatic_display_title_to_new_date(self):
        self.seed(self.row("a", year="2024", name="2024-11-27_rechnung-frankfurt.pdf", date="2024-11-27", display_title="2024-11"))
        fake = {"controlled": True, "tags": ["invoice", "deutsch"], "slug": "vml-gehaltsabrechnung", "summary": "Gehaltsabrechnung.",
                "category": "rechnung", "date": "2025-01-28"}
        self.assertEqual("", self.doggs.reclassify_one("a", lambda text, path=None: dict(fake)))
        row = self.doggs.read_rows()[0]
        self.assertEqual("2025/2025-01-28_vml-gehaltsabrechnung.pdf", row["stored_path"])
        self.assertEqual("Vml gehaltsabrechnung 2025-01-28", row["display_title"])
        self.assertEqual("auto", row["title_source"])

    def test_automatic_title_and_filename_use_description_and_date(self):
        self.seed(self.row("a", year="2024", name="2024-11-27_rechnung-frankfurt.pdf", date="2024-11-27"))
        fake = {"controlled": True, "tags": ["kontoauszug"], "slug": "kontoauszug", "summary": "Kontoauszug.", "category": "bank", "date": "2009-03-30"}
        self.assertEqual("", self.doggs.reclassify_one("a", lambda text, path=None: dict(fake)))
        row = self.doggs.read_rows()[0]
        self.assertEqual("2009/2009-03-30_kontoauszug.pdf", row["stored_path"])
        self.assertEqual(("Kontoauszug 2009-03-30", "auto", "bank"), (row["display_title"], row["title_source"], row["category"]))

    def test_reclassify_keeps_manual_display_title(self):
        self.seed(self.row("a", year="2024", name="2024-11-27_rechnung-frankfurt.pdf", date="2024-11-27"))
        self.assertEqual(200, self.client.post("/api/file/a", json={"display_title": "Meine Gehaltsabrechnung"}).status_code)
        fake = {"controlled": True, "tags": ["invoice", "deutsch"], "slug": "vml-gehaltsabrechnung", "summary": "Gehaltsabrechnung.",
                "category": "rechnung", "date": "2025-01-28"}
        self.assertEqual("", self.doggs.reclassify_one("a", lambda text, path=None: dict(fake)))
        row = self.doggs.read_rows()[0]
        self.assertEqual("2025-01-28_vml-gehaltsabrechnung.pdf", Path(row["stored_path"]).name)
        self.assertEqual("Meine Gehaltsabrechnung", row["display_title"])
        self.assertEqual("manual", row["title_source"])

    def test_failed_reclassify_keeps_old_marker(self):
        self.seed(self.row("a"))
        self.doggs.reclassify_one("a", extractor=lambda text, path=None: {})
        self.assertEqual(self.doggs.read_rows()[0]["extraction_method"], "")

    def test_rescan_marks_heuristic(self):
        self.seed(self.row("a"))
        with patch.object(self.doggs, "document_content", return_value=("Rechnung Nr. 5 der Muster GmbH vom 01.02.2025", "text", {}, None)), \
             patch.object(self.doggs, "ocr_text", return_value="Rechnung Nr. 5 der Muster GmbH vom 01.02.2025"), \
             patch.object(self.doggs, "extract_pdf_metadata", return_value={}), patch.object(self.doggs.fitz, "open"):
            self.doggs.run_bulk_rescan(["a"])
        self.assertEqual(self.doggs.read_rows()[0]["extraction_method"], "heuristic")


if __name__ == "__main__":
    unittest.main()
