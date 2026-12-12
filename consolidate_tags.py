#!/usr/bin/env python3
"""Tag consolidation report (dry run only). Reads the index CSV read-only and proposes:

  * map     - synonyms, plurals and near-duplicates folded into one canonical tag
  * drop    - tags used on at most --rare documents that are not in the vocabulary
  * review  - frequent tags that are not in the vocabulary (owner decides: approve or map)

It never renames, re-tags or writes to the index or any document. Approved decisions are applied
by the owner by editing config/tags.json (the report includes a ready-to-paste "aliases" block).

    .venv/bin/python consolidate_tags.py --out tag_report.json [--rare 2] [--similarity 0.86]
"""
import argparse
import csv
import difflib
import json
import os
import sys
from collections import Counter
from pathlib import Path

import llm_claude as lc
from classify_report import read_env_file

csv.field_size_limit(sys.maxsize)


def row_tags(row):
    """Inferred (tokens) plus custom (tags) tags of one row, minus the ones the owner removed."""
    removed = set((row.get("removed_tags") or "").split())
    return {t for t in f"{row.get('tokens', '')} {row.get('tags', '')}".split() if t and t not in removed}


def similar(a, b, threshold):
    if a.replace("-", "") == b.replace("-", ""): return True
    short, long = sorted((a, b), key=len)
    if len(short) >= 5 and long.startswith(short) and len(long) - len(short) <= 2: return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= threshold


def consolidate(counts, vocab, rare=2, similarity=0.86):
    """Pure function: Counter of tag -> document count in, report dict out."""
    known = set(vocab["tags"]) | set(vocab["candidates"])
    mapping, canonicals, dropped, review = {}, [], [], []
    # Vocabulary tags are canonical; everything else is processed by descending frequency.
    for tag in sorted(vocab["tags"]): canonicals.append(tag)
    for tag, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        if tag in known: continue
        target = lc.normalise_tag(tag, vocab)
        if target == tag or target not in known:
            target = next((c for c in canonicals if similar(tag, c, similarity)), "")
        if target and target != tag: mapping[tag] = target; continue
        if n <= rare: dropped.append(tag); continue
        canonicals.append(tag); review.append(tag)
    merged = Counter()
    for tag, n in counts.items(): merged[mapping.get(tag, tag)] += n
    return {
        "documents_counted_tags": sum(counts.values()), "distinct_tags_before": len(counts),
        "distinct_tags_after": len([t for t in merged if t in known or t in review]),
        "map": {t: {"to": mapping[t], "documents": counts[t]} for t in sorted(mapping, key=lambda t: -counts[t])},
        "drop": [{"tag": t, "documents": counts[t]} for t in dropped],
        "review": [{"tag": t, "documents": merged[t], "note": "frequent but not in vocabulary: add to 'tags'/'candidates' or map to an existing tag"} for t in sorted(review, key=lambda t: -merged[t])],
        "proposed_aliases": {t: m["to"] for t, m in ((t, {"to": mapping[t]}) for t in mapping) if t not in vocab["aliases"]},
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True); ap.add_argument("--csv")
    ap.add_argument("--rare", type=int, default=2, help="drop tags used on at most this many documents")
    ap.add_argument("--similarity", type=float, default=0.86)
    args = ap.parse_args(argv)
    env = {**read_env_file(Path(__file__).resolve().parent / ".env"), **os.environ}
    vocab = lc.load_vocabulary(lc.settings_from_env(env)["vocab_path"])
    index = Path(args.csv or env.get("CSV_PATH") or Path(env["DATA_DIR"]) / "index.csv")
    with index.open(newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("location") != "duplicates"]
    counts = Counter(tag for row in rows for tag in row_tags(row))
    report = {"dry_run": True, "documents": len(rows), "rare_threshold": args.rare, **consolidate(counts, vocab, args.rare, args.similarity)}
    Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{len(rows)} documents; tags {report['distinct_tags_before']} -> {report['distinct_tags_after']}; "
          f"{len(report['map'])} mapped, {len(report['drop'])} rare, {len(report['review'])} to review. Report: {args.out}. Nothing was changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
