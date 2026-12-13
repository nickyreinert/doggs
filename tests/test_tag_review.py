import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import llm_claude as lc


class ParseReview(unittest.TestCase):
    def test_parses_keep_and_drop(self):
        raw = "rechnung | KEEP | document type\n2025 | DROP | a year\n- berlin | drop | place\n`allianz` | KEEP | company"
        out = lc.parse_review(raw)
        self.assertEqual([(e["tag"], e["verdict"]) for e in out], [("rechnung", "KEEP"), ("2025", "DROP"), ("berlin", "DROP"), ("allianz", "KEEP")])
        self.assertEqual(out[1]["reason"], "a year")

    def test_malformed_answers_are_ignored(self):
        for raw in (None, "", "no pipes here", "a | MAYBE | x", " | KEEP | x", "||", "{\"a\": 1}", 42):
            self.assertEqual(lc.parse_review(raw), [], raw)
        self.assertEqual([e["tag"] for e in lc.parse_review("junk\nvertrag | KEEP\n???\n")], ["vertrag"])

    def test_unknown_and_repeated_tags_ignored(self):
        out = lc.parse_review("a | KEEP | x\na | DROP | y\nzzz | DROP | z", allowed={"a"})
        self.assertEqual([(e["tag"], e["verdict"]) for e in out], [("a", "KEEP")])

    def test_batches(self):
        calls = []
        def runner(prompt, cfg): calls.append(prompt); return "\n".join(f"{l.split(' (')[0]} | KEEP | ok" for l in prompt.splitlines() if l.endswith(")") and " (" in l and l.split(" (")[1][:-1].isdigit())
        counts = {f"t{i}": i + 1 for i in range(250)}
        out = lc.review_tags(counts, {}, runner=runner, batch_size=100)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(out), 250)


class BulkControlsWiring(unittest.TestCase):
    """The grouping runs in static/js/tagreview.js (no Node in the test environment); check the ids and strings it relies on."""
    ROOT = Path(__file__).resolve().parents[1]

    def test_template_has_bulk_controls_used_by_script(self):
        html = (self.ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        js = (self.ROOT / "static" / "js" / "tagreview.js").read_text(encoding="utf-8")
        for element_id in ("tagReviewBulk", "tagReviewSelectAll", "tagReviewSelectNone", "tagReviewList"):
            self.assertIn(f'id="{element_id}"', html)
            self.assertIn(element_id, js)

    def test_group_strings_exist(self):
        i18n = (self.ROOT / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
        for key in ("trGroupSelect", "trGroupClear", "trApply"):
            self.assertIn(f"{key}:", i18n)


if __name__ == "__main__":
    unittest.main()
