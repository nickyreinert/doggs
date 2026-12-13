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


if __name__ == "__main__":
    unittest.main()
