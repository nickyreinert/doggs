"""Claude token usage log (cache/claude_usage.jsonl): JSONL writing, null handling, run grouping, day totals, the route.

The Claude CLI is never started: `llm_claude.run_cli` is replaced; the usage file lives in a temp directory.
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
import claude_usage as cu
import llm_claude

ORIGINAL_RUN_CLI = llm_claude.run_cli  # the unpatched function, for the envelope parsing test

BERLIN = cb.TIMEZONE
NIGHT, DAY = datetime(2026, 12, 12, 3, 0, tzinfo=BERLIN), datetime(2026, 12, 12, 14, 0, tzinfo=BERLIN)
ENV = {"CLAUDE_PRICE_IN_PER_MTOK": "1.0", "CLAUDE_PRICE_OUT_PER_MTOK": "5.0", "CLAUDE_USD_TO_EUR": "0.5"}
USAGE = {"input_tokens": 1000, "output_tokens": 200, "cache_tokens": 500}
ANSWER = json.dumps({"date": "2024-03-05", "filename": "allianz-hausrat-beitrag", "category": "insurance", "tags": ["insurance", "deutsch", "household-insurance"], "summary": "Allianz Beitragsanpassung."})
LONG_TEXT = "Allianz Hausratversicherung Beitragsanpassung zum Jahreswechsel Versicherungsnummer 12345 " * 3


def lines(path): return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


class UsageModule(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "sub" / "usage.jsonl"

    def test_call_line_has_all_fields_and_estimated_cost(self):
        with cu.run(self.path, "auto", "abcd1234", now=NIGHT), cu.document("doc1", "scan.pdf"):
            cu.record_call(self.path, "claude-haiku-4-5", USAGE, None, NIGHT, ENV)
        call, summary = lines(self.path)
        self.assertEqual({"type", "ts", "doc_id", "file", "trigger", "run_id", "model", "input_tokens", "output_tokens", "cache_tokens", "cost_usd", "cost_eur", "ok", "error", "usage_missing"}, set(call))
        self.assertEqual(("call", "doc1", "scan.pdf", "auto", "abcd1234", "claude-haiku-4-5"), tuple(call[k] for k in ("type", "doc_id", "file", "trigger", "run_id", "model")))
        self.assertEqual((1000, 200, 500, True, None, 0), tuple(call[k] for k in ("input_tokens", "output_tokens", "cache_tokens", "ok", "error", "usage_missing")))
        self.assertAlmostEqual((1500 * 1.0 + 200 * 5.0) / 1e6, call["cost_usd"]); self.assertAlmostEqual(call["cost_usd"] / 2, call["cost_eur"])
        self.assertTrue(call["ts"].endswith("+01:00"))  # ISO with timezone
        self.assertEqual("run_summary", summary["type"])

    def test_missing_usage_is_null_and_counted_not_invented(self):
        with cu.run(self.path, "queue", now=NIGHT), cu.document("d", "f.pdf"):
            cu.record_call(self.path, "m", None, None, NIGHT, ENV)
            cu.record_call(self.path, "m", None, "timeout", NIGHT, ENV)
        call, failed, summary = lines(self.path)
        for record in (call, failed):
            self.assertEqual((None, None, None, None, None, 1), tuple(record[k] for k in ("input_tokens", "output_tokens", "cache_tokens", "cost_usd", "cost_eur", "usage_missing")))
        self.assertEqual((True, None, False, "timeout"), (call["ok"], call["error"], failed["ok"], failed["error"]))
        self.assertEqual((2, 0, 0, 0.0, 1, 2), (summary["calls"], summary["input_tokens"], summary["output_tokens"], summary["cost_eur"], summary["failures"], summary["usage_missing"]))

    def test_cache_tokens_null_when_not_reported(self):
        with cu.run(self.path, "auto", now=NIGHT): cu.record_call(self.path, "m", {"input_tokens": 10, "output_tokens": 5, "cache_tokens": None}, None, NIGHT, ENV)
        self.assertIsNone(lines(self.path)[0]["cache_tokens"])

    def test_run_summary_groups_calls_and_is_skipped_without_calls(self):
        with cu.run(self.path, "auto", now=NIGHT): pass
        self.assertFalse(self.path.exists())
        with cu.run(self.path, "manual_reclassify", "run00001", now=NIGHT):
            for doc in ("a", "b", "a"):
                with cu.document(doc, doc + ".pdf"): cu.record_call(self.path, "m", USAGE, None, NIGHT, ENV)
        with cu.run(self.path, "manual_reextract", "run00002", now=NIGHT), cu.document("c", "c.pdf"): cu.record_call(self.path, "m", USAGE, "cli_exit", NIGHT, ENV)
        records = lines(self.path)
        summaries = [r for r in records if r["type"] == "run_summary"]
        self.assertEqual(["run00001", "run00002"], [s["run_id"] for s in summaries])
        first = summaries[0]
        self.assertEqual((2, 3, 3000, 600, 1500, 0), (first["documents"], first["calls"], first["input_tokens"], first["output_tokens"], first["cache_tokens"], first["failures"]))
        self.assertEqual(1, summaries[1]["failures"])
        self.assertEqual({"run00001"}, {r["run_id"] for r in records[:3]})

    def test_run_id_is_short_and_unique(self):
        ids = {cu.new_run_id() for _ in range(50)}
        self.assertEqual(50, len(ids)); self.assertTrue(all(len(i) == 8 for i in ids))

    def test_day_totals_use_berlin_days_and_skip_garbage(self):
        stamps = ["2026-12-12T12:00:00+01:00", "2026-12-12T22:30:00+00:00", "2026-12-13T09:00:00+01:00"]  # 2nd is 23:30 Berlin, still the 12th
        self.path.parent.mkdir(parents=True)
        records = [{"type": "call", "ts": ts, "doc_id": f"d{n}", "file": "f", "trigger": "auto", "run_id": "r", "model": "m", "input_tokens": 100, "output_tokens": 10, "cache_tokens": None,
                    "cost_usd": 0.001, "cost_eur": 0.0005, "ok": True, "error": None, "usage_missing": 0} for n, ts in enumerate(stamps)]
        records.append({**records[0], "ts": "2026-12-12T23:59:00+01:00", "input_tokens": None, "output_tokens": None, "cost_usd": None, "cost_eur": None, "usage_missing": 1, "ok": False, "error": "timeout"})
        self.path.write_text("\n".join(json.dumps(r) for r in records) + "\nnot json\n{\"type\":\"run_summary\"}\n", encoding="utf-8")
        report = cu.usage_report(self.path, "2026-12-12")
        total = report["totals"]
        self.assertEqual((3, 1, 2, 200, 20, 1), (total["calls"], total["failed"], total["ok"], total["input_tokens"], total["output_tokens"], total["usage_missing"]))
        self.assertAlmostEqual(0.002, total["cost_usd"]); self.assertEqual(1, cu.usage_report(self.path, "2026-12-13")["totals"]["calls"])
        self.assertEqual(4, cu.usage_report(self.path, None)["totals"]["calls"])
        self.assertEqual({"auto"}, set(report["by_trigger"]))

    def test_recent_calls_capped_newest_first(self):
        with cu.run(self.path, "auto", now=NIGHT):
            for n in range(60):
                with cu.document(f"d{n}", "f"): cu.record_call(self.path, "m", USAGE, None, NIGHT, ENV)
        report = cu.usage_report(self.path, "2026-12-12")
        self.assertEqual((50, 60), (len(report["recent_calls"]), report["totals"]["calls"])); self.assertEqual("d59", report["recent_calls"][0]["doc_id"])
        self.assertEqual(50, len(report["by_document"]))

    def test_unwritable_location_does_not_raise(self):
        with cu.run("/proc/doggs/none/usage.jsonl", "auto", now=NIGHT): cu.record_call("/proc/doggs/none/usage.jsonl", "m", USAGE, None, NIGHT, ENV)


class UsageInApp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory(prefix="doggs-usage-tests-")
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
        for name in ("archive", "incoming", "duplicates", "errors"): (root / name).mkdir()
        self.root, self.usage = root, root / "usage.jsonl"
        paths = patch.multiple(self.doggs, CSV_PATH=root / "index.csv", SETTINGS_PATH=root / "settings.json", ARCHIVE_DIR=root / "archive", INCOMING_DIR=root / "incoming",
                               ERROR_DIR=root / "errors", DUPLICATE_DIR=root / "duplicates", CLAUDE_BUDGET_PATH=root / "budget.json", CLAUDE_USAGE_PATH=self.usage)
        paths.start(); self.addCleanup(paths.stop)
        cache = patch.dict(self.doggs.INDEX_CACHE, {"signature": None, "rows": (), "loaded_at": 0.0}, clear=True); cache.start(); self.addCleanup(cache.stop)
        environment = patch.dict(os.environ, {"TAG_PROPOSALS_PATH": str(root / "proposals.json"), **ENV}); environment.start(); self.addCleanup(environment.stop)
        self.doggs.write_settings({}); self.doggs.write_rows([]); self.doggs.PIPELINE_STATE["paused"] = False
        self.report_usage, self.fail_with = True, None
        def fake_cli(prompt, cfg):
            llm = self.doggs.llm_claude; llm.USAGE.last = llm.USAGE.detail = None
            if self.fail_with: raise llm.ClaudeError("boom", self.fail_with)
            if self.report_usage: llm.USAGE.last, llm.USAGE.detail = (1500, 200), dict(USAGE)
            return ANSWER
        cli = patch.object(self.doggs.llm_claude, "run_cli", side_effect=fake_cli); cli.start(); self.addCleanup(cli.stop)
        stable = patch.object(self.doggs, "is_stable", return_value=True); stable.start(); self.addCleanup(stable.stop)
        self.at(NIGHT)

    def at(self, moment):
        patcher = patch.object(self.doggs, "current_time", return_value=moment); patcher.start(); self.addCleanup(patcher.stop)

    def text_pdf(self, name="doc.pdf", text=LONG_TEXT):
        path = self.root / "incoming" / name
        with fitz.open() as document:
            document.new_page().insert_text((72, 100), text[:200]); document.save(path)
        return path

    def test_scan_logs_auto_calls_and_queue_under_one_run_id(self):
        self.at(DAY); self.doggs.process_file(self.text_pdf("old.pdf"))  # queued outside the window, no call
        self.assertFalse(self.usage.exists())
        self.at(NIGHT); self.text_pdf("new.pdf", LONG_TEXT.replace("Allianz", "Telekom"))
        self.doggs.scan_incoming()
        calls = [r for r in lines(self.usage) if r["type"] == "call"]
        self.assertEqual(["auto", "queue"], [c["trigger"] for c in calls]); self.assertEqual(1, len({c["run_id"] for c in calls}))
        rows = {r["id"]: r for r in self.doggs.read_rows()}
        self.assertEqual(set(rows), {c["doc_id"] for c in calls})
        self.assertEqual("new.pdf", calls[0]["file"]); self.assertTrue(calls[1]["file"].endswith(".pdf"))
        self.assertEqual({"auto", "queue"}, {r["trigger"] for r in lines(self.usage) if r["type"] == "run_summary"})
        self.assertEqual((1000, 200, 500, 0), (calls[0]["input_tokens"], calls[0]["output_tokens"], calls[0]["cache_tokens"], calls[0]["usage_missing"]))

    def test_log_holds_no_document_content(self):
        self.doggs.process_file(self.text_pdf())
        raw = self.usage.read_text(encoding="utf-8")
        for secret in ("Versicherungsnummer", "Beitragsanpassung zum", "Allianz Beitragsanpassung"): self.assertNotIn(secret, raw)

    def test_manual_actions_have_their_own_run_and_trigger(self):
        self.doggs.process_file(self.text_pdf()); row_id = self.doggs.read_rows()[0]["id"]; self.usage.unlink()
        self.doggs.run_normal_pipeline(row_id)
        self.doggs.run_reclassify([row_id, row_id])
        calls = [r for r in lines(self.usage) if r["type"] == "call"]
        self.assertEqual(["manual_reextract", "manual_reclassify", "manual_reclassify"], [c["trigger"] for c in calls])
        self.assertEqual(calls[1]["run_id"], calls[2]["run_id"]); self.assertNotEqual(calls[0]["run_id"], calls[1]["run_id"])
        self.assertEqual({row_id}, {c["doc_id"] for c in calls})
        summary = [r for r in lines(self.usage) if r["type"] == "run_summary" and r["trigger"] == "manual_reclassify"][0]
        self.assertEqual((1, 2, 2000), (summary["documents"], summary["calls"], summary["input_tokens"]))

    def test_cli_without_usage_report_logs_nulls(self):
        self.report_usage = False
        self.doggs.process_file(self.text_pdf())
        call = lines(self.usage)[0]
        self.assertEqual((None, None, None, None, 1, True), (call["input_tokens"], call["output_tokens"], call["cost_eur"], call["cache_tokens"], call["usage_missing"], call["ok"]))
        self.assertEqual(1, self.doggs.claude_status(NIGHT)["calls_today"])  # the budget still estimates from text length

    def test_cli_failure_logs_error_code(self):
        self.fail_with = "timeout"
        self.doggs.process_file(self.text_pdf())
        (call,) = lines(self.usage)  # no run around a direct process_file call, so no summary line
        self.assertEqual((False, "timeout", None, 1, "unknown"), (call["ok"], call["error"], call["input_tokens"], call["usage_missing"], call["trigger"]))

    def test_run_cli_reports_usage_detail_from_envelope(self):
        import subprocess
        llm = self.doggs.llm_claude
        envelope = json.dumps({"result": "{}", "usage": {"input_tokens": 12, "output_tokens": 3, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 50}})
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, envelope, "")):
            ORIGINAL_RUN_CLI("p", {"bin": "claude", "model": "m", "timeout": 5})
        self.assertEqual((162, 3), llm.USAGE.last); self.assertEqual({"input_tokens": 12, "output_tokens": 3, "cache_tokens": 150}, llm.USAGE.detail)
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps({"result": "{}"}), "")):
            ORIGINAL_RUN_CLI("p", {"bin": "claude", "model": "m", "timeout": 5})
        self.assertIsNone(llm.USAGE.last); self.assertIsNone(llm.USAGE.detail)
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 3, "", "bad")), self.assertRaises(llm.ClaudeError) as caught:
            ORIGINAL_RUN_CLI("p", {"bin": "claude", "model": "m", "timeout": 5})
        self.assertEqual("cli_exit", caught.exception.code)

    def test_route_reports_totals_trigger_run_and_recent_calls(self):
        client = self.doggs.app.test_client()
        self.assertEqual(0, client.get("/api/claude/usage").get_json()["totals"]["calls"])  # no file yet
        self.text_pdf(); self.doggs.scan_incoming(); row_id = self.doggs.read_rows()[0]["id"]
        self.doggs.run_reclassify([row_id])
        data = client.get("/api/claude/usage").get_json()
        self.assertEqual("2026-12-12", data["day"])
        self.assertEqual((2, 2, 1, 2000, 400, 1000), (data["totals"]["calls"], data["totals"]["ok"], data["totals"]["documents"], data["totals"]["input_tokens"], data["totals"]["output_tokens"], data["totals"]["cache_tokens"]))
        self.assertEqual({"auto", "manual_reclassify"}, set(data["by_trigger"])); self.assertEqual(2, len(data["by_run"])); self.assertEqual(2, len(data["recent_calls"]))
        self.assertEqual("manual_reclassify", data["recent_calls"][0]["trigger"])
        self.assertEqual(row_id, data["by_document"][0]["doc_id"])
        run = data["by_run"][0]
        one = client.get(f"/api/claude/usage?run_id={run['run_id']}").get_json()
        self.assertEqual((1, [run["triggers"][0]]), (one["totals"]["calls"], one["by_run"][0]["triggers"])); self.assertEqual(1, len(one["recent_calls"]))
        self.assertEqual(0, client.get("/api/claude/usage?day=2026-12-11").get_json()["totals"]["calls"])
        self.assertEqual(400, client.get("/api/claude/usage?day=yesterday").status_code)
        self.assertEqual(0, client.get("/api/claude/usage?run_id=nope").get_json()["totals"]["calls"])

    def test_budget_route_is_unchanged(self):
        data = self.doggs.app.test_client().get("/api/claude/budget").get_json()
        self.assertEqual({"model", "night_start", "night_end", "in_window", "daily_budget_eur", "spent_eur", "remaining_eur", "calls_today", "budget_exhausted", "automatic_allowed", "estimate_only", "note"}, set(data))


if __name__ == "__main__":
    unittest.main()
