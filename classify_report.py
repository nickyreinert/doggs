#!/usr/bin/env python3
"""Dry-run report: propose Claude metadata for archived documents without changing anything.

Reads the index CSV and the archived files read-only and writes the proposals to a JSON file.
Nothing is renamed, moved, or written back to the index.

    .venv/bin/python classify_report.py --limit 5 --out /tmp/report.json
    .venv/bin/python classify_report.py --files a.pdf b.pdf --out report.json
"""
import argparse
import csv
import json
import os
import random
import sys
from pathlib import Path

import extract_top
import llm_claude

csv.field_size_limit(sys.maxsize)


def read_env_file(path):
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1); values[key.strip()] = value.strip().strip("\"'")
    return values


def pages_for(path, row, cfg):
    """(pages, first_page_clipped, source). Native PDF text first; the index's OCR text otherwise."""
    if path and path.suffix.lower() == ".pdf":
        try:
            pages = llm_claude.pdf_input_pages(path, cfg["top_fraction"])
            if pages and len(pages[0].strip()) >= 20: return pages, True, "pdf-text"
        except Exception: pass
    if path and path.suffix.lower() in extract_top.HANDLED:
        try:
            top = extract_top.top_input(path)
            if top: return top[0], top[1], "top-" + path.suffix.lower().lstrip(".")
        except Exception: pass
    return [(row or {}).get("ocr_text", "")], False, "index-ocr"


def propose(path, row, cfg, vocab, runner=llm_claude.run_cli):
    pages, clipped, source = pages_for(path, row, cfg)
    entry = {"file": path.name if path else row.get("stored_path", ""), "current": {k: (row or {}).get(k, "") for k in ("slug", "category", "tokens", "summary")} if row else {}, "text_source": source}
    try: entry["proposed"] = llm_claude.classify(pages, cfg, vocab, (row or {}).get("date", ""), runner, clipped)
    except llm_claude.ClaudeError as error: entry["error"] = str(error)
    return entry


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="JSON report to write")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--files", nargs="*", help="specific files instead of an index sample")
    ap.add_argument("--csv"); ap.add_argument("--archive")
    args = ap.parse_args(argv)
    env = {**read_env_file(Path(__file__).resolve().parent / ".env"), **os.environ}
    cfg = llm_claude.settings_from_env(env); vocab = llm_claude.load_vocabulary(cfg["vocab_path"])
    results = []
    if args.files:
        results = [propose(Path(f), None, cfg, vocab) for f in args.files]
    else:
        archive, index = Path(args.archive or env["ARCHIVE_DIR"]), Path(args.csv or env.get("CSV_PATH") or Path(env["DATA_DIR"]) / "index.csv")
        with index.open(newline="", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r.get("location") == "archive" and (r.get("ocr_text") or r.get("stored_path", "").lower().endswith(".pdf"))]
        for row in random.Random(args.seed).sample(rows, min(args.limit, len(rows))):
            results.append(propose(archive / row["stored_path"], row, cfg, vocab))
    report = {"model": cfg["model"], "top_fraction": cfg["top_fraction"], "input_chars": cfg["budget"], "results": results}
    Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {len(results)} proposals to {args.out}; no document or index was changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
