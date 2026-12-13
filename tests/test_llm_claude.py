import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import llm_claude as lc

VOCAB = lc.load_vocabulary()
CFG = {"bin": "claude", "model": "haiku", "timeout": 5, "budget": 6000, "top_fraction": 0.5, "vocab_path": lc.DEFAULT_VOCAB_PATH}
GOOD = {"date": "2024-03-05", "filename": "Allianz Hausrat/Beitragsanpassung.pdf", "category": "versicherung",
        "tags": ["Versicherung", " kfz-versicherung ", "rechnung", "steuer", "steuererklaerung", "mietvertrag", "vertrag", "medizin"],
        "summary": "Allianz teilt eine Beitragsanpassung mit."}


def fake_cli(stdout="", returncode=0, stderr=""):
    return mock.patch("llm_claude.subprocess.run", return_value=subprocess.CompletedProcess([], returncode, stdout, stderr))


class VocabularyFile(unittest.TestCase):
    def test_shipped_vocabulary_is_valid(self):
        self.assertNotIn("sonstiges", VOCAB["categories"])
        for name in ("karriere", "persoenlich", "familie"): self.assertIn(name, VOCAB["categories"])
        self.assertIn("deutsch", VOCAB["tags"]); self.assertIn("kita", VOCAB["tags"])
        self.assertFalse(set(VOCAB["tags"]) & {"invoice", "insurance", "contract", "medical", "tax", "childcare"})  # tags are German labels only
        self.assertEqual({}, VOCAB["candidates"])
        for name in ("solar", "pet", "schaltjahr"): self.assertNotIn(name, VOCAB["tags"])
        self.assertLessEqual(len(VOCAB["tags"]), 80)
        self.assertTrue(set(VOCAB["aliases"].values()) <= set(VOCAB["tags"]) | set(VOCAB["candidates"]))
        self.assertLessEqual(VOCAB["max_tags"], 6)


class Parsing(unittest.TestCase):
    def test_strict_json(self):
        self.assertEqual({"a": 1}, lc.parse_response('{"a": 1}'))
        self.assertEqual({"a": 1}, lc.parse_response('```json\n{"a": 1}\n```'))

    def test_rejects_non_json_and_non_objects(self):
        for bad in ("", "Sure! {\"a\": 1}", "[1]", "{'a': 1}", '{"a": 1} trailing'):
            with self.assertRaises(lc.ClaudeError): lc.parse_response(bad)

    def test_cli_envelope(self):
        with fake_cli(json.dumps({"result": '{"a": 1}', "is_error": False})):
            self.assertEqual('{"a": 1}', lc.run_cli("p", CFG))

    def test_normalise_result_schema(self):
        r = lc.normalise_result(GOOD, VOCAB)
        self.assertEqual("2024-03-05_allianz-hausrat-beitragsanpassung", r["filename"])
        self.assertEqual("versicherung", r["category"])
        self.assertLessEqual(len(r["summary"]), 300)

    def test_invalid_category_is_blank(self):
        self.assertEqual("", lc.normalise_result({**GOOD, "category": "stuff", "tags": ["deutsch", "medizin", "bericht"]}, VOCAB)["category"])
        self.assertEqual("", lc.normalise_result({**GOOD, "category": "sonstiges", "tags": ["deutsch", "bericht"]}, VOCAB)["category"])

    def test_nearest_category_only_from_the_listed_ids(self):
        self.assertEqual("", lc.normalise_result({**GOOD, "category": "stuff", "tags": ["deutsch", "bericht"]}, VOCAB)["category"])
        self.assertEqual("", lc.nearest_category("Krankenkasse", [], VOCAB))
        self.assertEqual("health-insurance", lc.nearest_category("health-insurance", [], VOCAB))
        self.assertEqual("", lc.nearest_category("", [], VOCAB))

    def test_prompt_forbids_places_names_and_unlisted_categories(self):
        prompt = lc.build_prompt("Text " * 10, VOCAB)
        for phrase in ("Ortsnamen", "Adressen", "Namen der Person", "Sammelkategorie"):
            self.assertIn(phrase, prompt)
        self.assertNotIn("sonstiges", prompt)
        for name in ("karriere", "persoenlich", "familie"): self.assertIn(f"- {name}:", prompt)

    def test_prompt_lists_german_tag_labels_only(self):
        prompt = lc.build_prompt("Text " * 10, VOCAB)
        self.assertIn("Tags: rechnung, quittung", prompt)
        self.assertNotIn("(invoice)", prompt)
        self.assertNotIn("englische", prompt)
        self.assertEqual(lc.normalise_tag("rechnung", VOCAB), "rechnung")
        self.assertNotIn("invoice", VOCAB["tags"])

    def test_prompt_is_german(self):
        for phrase in ("Du sortierst", "antworte NUR mit einem JSON-Objekt", "Alle Werte schreibst du auf Deutsch", "Erlaubte Werte", "Harte Regeln", "Übernimm die Tags genau so"):
            self.assertIn(phrase, lc.DEFAULT_METADATA_PROMPT)
        self.assertNotIn("Return", lc.DEFAULT_METADATA_PROMPT)
        for phrase in ("BEHALTEN", "ENTFERNEN", "Kein anderer Text"):
            self.assertIn(phrase, lc.DEFAULT_REVIEW_PROMPT)
        self.assertNotIn("KEEP", lc.DEFAULT_REVIEW_PROMPT)

    def test_prompt_separates_sender_from_recipient(self):
        prompt = lc.DEFAULT_METADATA_PROMPT
        for phrase in ("Absender und Empfänger", "Briefkopf", "IBAN", "USt-IdNr.", "EMPFÄNGER", "Anschrift oben links", "Der Empfänger ist nie der Absender"):
            self.assertIn(phrase, prompt)
        self.assertIn("Nenne zuerst den Absender", prompt)
        self.assertLess(prompt.index("Absender und Empfänger"), prompt.index("Harte Regeln"))
        self.assertEqual(lc.build_prompt("Text " * 10, VOCAB).count("Absender und Empfänger"), 1)

    def test_hotel_letterhead_survives_the_top_half_cut(self):
        page = "VML\nVölklingerstr. 33\n40221 Düsseldorf\nRECHNUNGSKOPIE\nRechnungs Nr. SCHS18798\n" \
               "ScanHotels Stadthafen, Am Strande 6, D-18055 Rostock\nOstseesparkasse Rostock | IBAN: DE64 1305 0000 0201 1632 33\n" \
               "VAT: DE308742970 | HRB 20393\n" + "Beschreibung Betrag Position " * 40
        text = lc.build_input([page], 6000, 0.5)
        self.assertIn("ScanHotels Stadthafen", text); self.assertIn("DE308742970", text); self.assertIn("Ostseesparkasse", text)

    def test_review_accepts_german_and_legacy_verdicts(self):
        out = lc.parse_review("rechnung | BEHALTEN | Dokumenttyp\n2025 | ENTFERNEN | Jahr\nvertrag | KEEP | ok")
        self.assertEqual([("rechnung", "KEEP"), ("2025", "DROP"), ("vertrag", "KEEP")], [(e["tag"], e["verdict"]) for e in out])

    def test_cost_estimate(self):
        est = lc.estimate_cost(100, CFG, VOCAB, 1.0, 5.0)
        self.assertEqual(100, est["documents"]); self.assertGreater(est["usd"], 0)
        self.assertEqual(0, lc.estimate_cost(0, CFG, VOCAB)["usd"])
        self.assertAlmostEqual(est["usd"] * 2, lc.estimate_cost(200, CFG, VOCAB, 1.0, 5.0)["usd"], places=3)

    def test_empty_response_fails(self):
        with self.assertRaises(lc.ClaudeError): lc.normalise_result({"date": "2024-01-01"}, VOCAB)


class Tags(unittest.TestCase):
    def test_cap_is_six(self):
        tags, _, _ = lc.filter_tags(["rechnung", "quittung", "mahnung", "gehaltsabrechnung", "rente", "kredit", "steuer", "medizin"], VOCAB)
        self.assertEqual(6, len(tags))

    def test_normalisation_and_duplicates(self):
        tags, _, _ = lc.filter_tags(["  Rechnung ", "RECHNUNG", "Krankenversicherung", "Energie", "Energie!", "Krankenkasse"], VOCAB)
        self.assertEqual(["rechnung", "krankenversicherung", "energie"], tags)  # Krankenkasse is a German synonym, not a translation

    def test_unknown_tags_dropped_and_reported(self):
        tags, hits, rejected = lc.filter_tags(["rechnung", "firma-xyz", "berlin", "solar", "invoice"], VOCAB)
        self.assertEqual(["rechnung"], tags)  # English keys are not accepted, only German labels
        self.assertEqual([], hits)
        self.assertEqual(["firma-xyz", "berlin", "solar", "invoice"], rejected)

    def test_candidates_still_work_when_the_owner_adds_them(self):
        vocab = {**VOCAB, "candidates": {"solar": "pending"}}
        tags, hits, _ = lc.filter_tags(["rechnung", "solar"], vocab)
        self.assertEqual((["rechnung", "solar"], ["solar"]), (tags, hits))

    def test_garbage_input(self):
        self.assertEqual(([], [], []), lc.filter_tags(None, VOCAB))
        self.assertEqual(["rechnung"], lc.filter_tags("rechnung, nonsense", VOCAB)[0])
        self.assertEqual(["rechnung"], lc.filter_tags([1, None, "rechnung"], VOCAB)[0])

    def test_proposals_are_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "p.json"
            lc.record_proposals(path, [f"t{i}" for i in range(lc.PROPOSAL_LIMIT + 50)])
            lc.record_proposals(path, ["t0", "brand-new"])
            data = json.loads(path.read_text())
            self.assertEqual(lc.PROPOSAL_LIMIT, len(data)); self.assertEqual(2, data["t0"]); self.assertNotIn("brand-new", data)


class Filenames(unittest.TestCase):
    def test_sanitising(self):
        self.assertEqual("2024-03-05_stadtwerke-muenchen-jahresabrechnung", lc.sanitise_filename("../Stadtwerke München: Jahresabrechnung!.pdf", "2024-03-05"))
        self.assertEqual("strasse", lc.sanitise_filename("Straße", ""))
        self.assertEqual("document", lc.sanitise_filename("///", "nope"))
        self.assertEqual("a-b", lc.sanitise_filename("2020-01-01_a b", "2023-13-45"))

    def test_length_limit(self):
        self.assertLessEqual(len(lc.sanitise_slug("x" * 300)), lc.SLUG_MAX)

    def test_summary_cap(self):
        self.assertLessEqual(len(lc.clean_summary("Satz. " * 200)), 300)


class InputBudget(unittest.TestCase):
    def test_top_half_of_first_page_only(self):
        page = "TOP " * 50 + "BOT " * 50
        text = lc.build_input([page], 6000, 0.5)
        self.assertIn("TOP", text); self.assertNotIn("BOT", text)

    def test_clipped_page_is_used_whole(self):
        self.assertIn("BOTTOM", lc.build_input(["TOP BOTTOM"], 6000, 0.5, first_page_clipped=True))

    def test_budget_and_later_pages(self):
        pages = ["Absender " * 2000, "1. Einleitung\nfliesstext fliesstext.\n", "ANHANG A VERZEICHNIS"]
        text = lc.build_input(pages, 500, 0.5)
        self.assertLessEqual(len(text), 500)
        self.assertNotIn("fliesstext", text)
        text = lc.build_input(["Kopf " * 20, "1. Einleitung\nfliesstext fliesstext.\n", "ANHANG A VERZEICHNIS"], 6000, 0.5)
        self.assertIn("1. Einleitung", text); self.assertIn("ANHANG A VERZEICHNIS", text); self.assertNotIn("fliesstext", text)

    def test_headings_dropped_when_budget_is_full(self):
        text = lc.build_input(["x " * 3000, "KAPITEL EINS"], 200, 1.0)
        self.assertNotIn("KAPITEL", text)


class Classify(unittest.TestCase):
    def run_with(self, stdout, returncode=0):
        with fake_cli(stdout, returncode):
            return lc.classify(["Allianz Versicherung Hausrat Beitrag " * 5], CFG, VOCAB)

    def test_success(self):
        out = self.run_with(json.dumps({"result": json.dumps(GOOD), "is_error": False}))
        self.assertEqual(["versicherung"], [out["category"]]); self.assertLessEqual(len(out["tags"]), 6)
        self.assertIn("versicherung", out["tags"])

    def test_prompt_goes_to_stdin_with_haiku(self):
        with fake_cli(json.dumps({"result": json.dumps(GOOD)})) as run:
            lc.classify(["Allianz Versicherung Hausrat Beitrag " * 5], CFG, VOCAB)
        args, kwargs = run.call_args
        self.assertIn("haiku", args[0]); self.assertIn("-p", args[0]); self.assertIn("Allianz", kwargs["input"])

    def test_failures_raise(self):
        for stdout, code in (("", 1), ("not json", 0), (json.dumps({"result": "no json here"}), 0), (json.dumps({"is_error": True, "result": "x"}), 0)):
            with self.assertRaises(lc.ClaudeError): self.run_with(stdout, code)

    def test_timeout_and_missing_binary(self):
        for error in (subprocess.TimeoutExpired("claude", 5), FileNotFoundError("claude")):
            with mock.patch("llm_claude.subprocess.run", side_effect=error), self.assertRaises(lc.ClaudeError):
                lc.classify(["Allianz Versicherung Hausrat Beitrag " * 5], CFG, VOCAB)

    def test_too_little_text(self):
        with self.assertRaises(lc.ClaudeError): lc.classify(["hi"], CFG, VOCAB, runner=lambda *a: self.fail("must not call CLI"))


class AppFallback(unittest.TestCase):
    """The pipeline must keep working when the CLI fails: claude_extract returns {} so the caller falls back to heuristics for the file name."""

    @classmethod
    def setUpClass(cls):
        import tempfile, os
        cls.tmp = tempfile.TemporaryDirectory()
        for key in ("INCOMING_DIR", "ARCHIVE_DIR", "DATA_DIR", "ERROR_DIR", "DUPLICATE_DIR", "TRASH_DIR"):
            os.environ[key] = str(Path(cls.tmp.name) / key.lower())
        os.environ["CSV_PATH"] = str(Path(cls.tmp.name) / "data" / "index.csv"); os.environ["AI_MODE"] = "heuristic"
        import app as doggs_app
        cls.app = doggs_app

    @classmethod
    def tearDownClass(cls): cls.tmp.cleanup()

    def setUp(self):
        patcher = mock.patch.multiple(self.app, CLAUDE_BUDGET_PATH=Path(self.tmp.name) / "budget.json", CLAUDE_USAGE_PATH=Path(self.tmp.name) / "usage.jsonl"); patcher.start(); self.addCleanup(patcher.stop)

    def test_default_model_is_haiku_4_5(self):
        self.assertEqual("claude-haiku-4-5", lc.settings_from_env({})["model"])
        self.assertEqual("claude-haiku-5-5", lc.settings_from_env({"CLAUDE_MODEL": "claude-haiku-5-5"})["model"])
        self.assertEqual("claude-haiku-4-5", lc.settings_from_env({"CLAUDE_MODEL": " "})["model"])

    def test_cli_failure_falls_back_without_raising(self):
        with fake_cli("", 1, "boom"):
            self.assertEqual({}, self.app.claude_extract("Rechnung Nr. 12 der Firma Muster GmbH " * 3))

    def test_bad_json_falls_back(self):
        with fake_cli(json.dumps({"result": "oops"})):
            self.assertEqual({}, self.app.claude_extract("Rechnung Nr. 12 der Firma Muster GmbH " * 3))

    def test_success_is_controlled(self):
        with fake_cli(json.dumps({"result": json.dumps({**GOOD, "tags": GOOD["tags"] + ["firma-xyz"]})})), \
             mock.patch.dict("os.environ", {"TAG_PROPOSALS_PATH": str(Path(self.tmp.name) / "p.json")}):
            out = self.app.claude_extract("Allianz Hausrat Beitragsanpassung " * 5)
        self.assertTrue(out["controlled"]); self.assertEqual("versicherung", out["category"]); self.assertEqual("2024-03-05", out["date"])
        self.assertEqual(out["tags"], self.app.combined_tags({"tags": ["noise"]}, out, ""))
        self.assertIn("firma-xyz", json.loads((Path(self.tmp.name) / "p.json").read_text()))


class PromptSettings(unittest.TestCase):
    """Stored Haiku prompt texts: empty falls back to the German default, custom text is used, placeholders are filled."""

    def test_empty_stored_prompt_falls_back_to_german_default(self):
        for empty in (None, "", "   "):
            self.assertEqual(lc.DEFAULT_METADATA_PROMPT, lc.metadata_template(empty))
            self.assertEqual(lc.DEFAULT_REVIEW_PROMPT, lc.review_template(empty))
            self.assertEqual(lc.build_prompt("Text " * 10, VOCAB), lc.build_prompt("Text " * 10, VOCAB, template=empty))
            self.assertEqual(lc.build_review_prompt([("rechnung", 2)]), lc.build_review_prompt([("rechnung", 2)], empty))
        self.assertIn("Du sortierst", lc.DEFAULT_METADATA_PROMPT)
        self.assertIn("Du prüfst", lc.DEFAULT_REVIEW_PROMPT)

    def test_custom_stored_prompt_is_used(self):
        custom = "Eigener Auftrag. Felder: {vocabulary}. Text: {text}"
        self.assertEqual(custom.strip(), lc.metadata_template(f"  {custom}  "))
        prompt = lc.build_prompt("Rechnung Allianz", VOCAB, template=custom)
        self.assertTrue(prompt.startswith("Eigener Auftrag."))
        self.assertNotIn("Du sortierst", prompt)
        review = lc.build_review_prompt([("allianz", 4)], "Eigene Prüfung:\n{tags}")
        self.assertEqual("Eigene Prüfung:\nallianz (4)", review)

    def test_placeholders_are_filled(self):
        prompt = lc.build_prompt("Rechnung von Allianz", VOCAB)
        self.assertNotIn("{vocabulary}", prompt); self.assertNotIn("{text}", prompt)
        self.assertNotIn("{min_tags}", prompt); self.assertNotIn("{max_tags}", prompt); self.assertNotIn("{summary_max}", prompt)
        self.assertIn(f"{VOCAB['min_tags']} bis {VOCAB['max_tags']} Tags", prompt)
        self.assertIn(f"höchstens {lc.SUMMARY_MAX} Zeichen", prompt)
        self.assertIn("Tags: rechnung, quittung", prompt)
        self.assertIn("Rechnung von Allianz", prompt)

    def test_document_text_with_placeholder_syntax_is_not_expanded(self):
        prompt = lc.build_prompt("Inhalt {vocabulary} {min_tags}", VOCAB, template="Liste: {vocabulary}\n<document>\n{text}\n</document>")
        self.assertIn("<document>\nInhalt {vocabulary} {min_tags}\n</document>", prompt)

    def test_missing_placeholder_is_appended(self):
        prompt = lc.build_prompt("Dokumenttext", VOCAB, template="Nur Anweisung ohne Platzhalter.")
        self.assertTrue(prompt.startswith("Nur Anweisung ohne Platzhalter."))
        self.assertIn("Dokumenttext", prompt)
        self.assertIn("Tags: rechnung, quittung", prompt)

    def test_classify_uses_stored_prompt_from_cfg(self):
        seen = {}
        def runner(prompt, cfg): seen["prompt"] = prompt; return json.dumps(GOOD)
        cfg = {**CFG, "metadata_prompt": "Anweisung {text}"}
        lc.classify(["Allianz Versicherung Hausrat Beitrag " * 5], cfg, VOCAB, runner=runner)
        self.assertTrue(seen["prompt"].startswith("Anweisung "))
        self.assertIn("Allianz Versicherung", seen["prompt"])

    def test_review_uses_stored_prompt_from_cfg(self):
        seen = []
        def runner(prompt, cfg): seen.append(prompt); return "rechnung | KEEP | ok"
        lc.review_tags({"rechnung": 3}, {"review_prompt": "Prüfe: {tags}"}, runner=runner)
        self.assertEqual("Prüfe: rechnung (3)", seen[0])


class Consolidation(unittest.TestCase):
    def test_report(self):
        import consolidate_tags as ct
        from collections import Counter
        counts = Counter({"rechnung": 50, "rechnungen": 20, "rechnunge": 1, "krankenkasse": 9, "versicherungsbeitraege": 1, "elternzeit": 6, "elternzeiten": 3,
                          "einmalig": 1, "zufall": 2, "firma-muster": 2})
        report = ct.consolidate(counts, VOCAB, rare=2)
        self.assertEqual("rechnung", report["map"]["rechnungen"]["to"])
        self.assertEqual("krankenversicherung", report["map"]["krankenkasse"]["to"])
        self.assertEqual("elternzeit", report["map"]["elternzeiten"]["to"])
        self.assertEqual({"einmalig", "zufall", "firma-muster", "versicherungsbeitraege"} & {d["tag"] for d in report["drop"]}, {"einmalig", "zufall", "firma-muster", "versicherungsbeitraege"})
        self.assertEqual(["elternzeit"], [r["tag"] for r in report["review"]])
        self.assertEqual(9, report["review"][0]["documents"])  # elternzeit 6 + mapped elternzeiten 3
        self.assertNotIn("rechnung", report["proposed_aliases"])  # already a tag of the vocabulary

    def test_row_tags_respects_removed(self):
        import consolidate_tags as ct
        self.assertEqual({"a", "c"}, ct.row_tags({"tokens": "a b", "tags": "c", "removed_tags": "b"}))


if __name__ == "__main__":
    unittest.main()
