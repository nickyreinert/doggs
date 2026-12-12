"""Read-only search over the DOGGS index CSV (summary, filename, tags, category, year).

Pure functions, no Flask and no writes; used by the stdio MCP server `mcp_index.py` and by tests with a fixture index.
"""
import csv
import os
import sys
from collections import Counter
from pathlib import Path

csv.field_size_limit(sys.maxsize)
APP_DIR = Path(__file__).resolve().parent
MAX_LIMIT = 50


def _fold(text):
    return str(text or "").lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))


def read_env_file(path):
    values = {}
    if Path(path).is_file():
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1); values[key.strip()] = value.strip().strip("\"'")
    return values


def locations(env=None, env_file=APP_DIR / ".env"):
    """(index csv path, archive dir) from the environment, falling back to the repo's .env. Only these keys are used."""
    merged = {**read_env_file(env_file), **(os.environ if env is None else env)}
    data_dir = merged.get("DATA_DIR", "")
    csv_path = merged.get("CSV_PATH") or (str(Path(data_dir) / "index.csv") if data_dir else "")
    return Path(csv_path) if csv_path else None, Path(merged["ARCHIVE_DIR"]) if merged.get("ARCHIVE_DIR") else None


def load_rows(csv_path):
    with open(csv_path, newline="", encoding="utf-8") as handle:
        return [row for row in csv.DictReader(handle) if row.get("location") == "archive" and not row.get("is_duplicate")]


def row_tags(row):
    removed = set(str(row.get("removed_tags", "")).split())
    return [t for t in dict.fromkeys(str(row.get("tokens", "")).split() + str(row.get("tags", "")).split()) if t not in removed]


def summarise(row, archive_dir=None):
    stored = row.get("stored_path", "")
    return {"id": row.get("id", ""), "filename": Path(stored).name, "stored_path": stored,
            "path": str(Path(archive_dir) / stored) if archive_dir and stored else "",
            "date": row.get("date", ""), "year": row.get("year", ""), "category": row.get("category", ""),
            "tags": row_tags(row), "summary": row.get("summary", "")}


def search(rows, query="", years=(), category="", tag="", limit=10, archive_dir=None):
    """Documents whose summary, filename, tags or category contain every word of `query` (case and umlaut folded).

    `years`, `category` and `tag` are exact filters. Newest first, at most `limit` (1..MAX_LIMIT).
    """
    if isinstance(years, (str, int)): years = [years]
    years = {str(y).strip() for y in years if str(y).strip()}
    terms = _fold(query).split()
    category, tag = _fold(category).strip(), _fold(tag).strip()
    limit = max(1, min(MAX_LIMIT, int(limit or 10)))
    hits = []
    for row in rows:
        if years and row.get("year") not in years: continue
        if category and _fold(row.get("category")) != category: continue
        tags = row_tags(row)
        if tag and tag not in {_fold(t) for t in tags}: continue
        haystack = _fold(" ".join([row.get("summary", ""), Path(row.get("stored_path", "")).name, row.get("original_name", ""), row.get("category", ""), " ".join(tags)]))
        if all(term in haystack for term in terms): hits.append(row)
    hits.sort(key=lambda r: (r.get("date", ""), r.get("stored_path", "")), reverse=True)
    return {"total": len(hits), "returned": min(limit, len(hits)), "documents": [summarise(r, archive_dir) for r in hits[:limit]]}


def get_document(rows, row_id, archive_dir=None):
    row = next((r for r in rows if r.get("id") == str(row_id).strip()), None)
    return summarise(row, archive_dir) if row else None


def catalog(rows):
    return {"documents": len(rows), "years": dict(sorted(Counter(r.get("year") for r in rows if r.get("year")).items(), reverse=True)),
            "categories": dict(Counter(r.get("category") for r in rows if r.get("category")).most_common())}
