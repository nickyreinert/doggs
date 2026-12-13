"""One-time migration of archive categories from the English ids to the German ids.

Usage:
    python3 scripts/migrate_categories.py INDEX_CSV [--archive-dir DIR] [--duplicate-dir DIR] [--apply]

Default is a DRY RUN: it prints what would change and writes nothing. With --apply it
(1) copies index.csv to index.csv.bak-<timestamp> next to it, (2) moves files whose
stored_path has a folder named after an old id, (3) rewrites the category column and
stored_path in index.csv. If a planned move has a missing source or an existing
destination, nothing is changed at all.

Only folder segments of stored_path are renamed; file names are never changed. Rows
whose category is not in MAPPING (for example "personal") are left as they are.
"""
import argparse
import csv
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

MAPPING = {
    "invoice": "rechnung",
    "insurance": "versicherung",
    "banking": "bank",
    "tax-office": "finanzamt",
    "financial-document": "finanzdokument",
    "incoming": "eingang",
    "outgoing": "ausgang",
    "misc": "sonstiges",
    "contract": "vertrag",
}


def new_stored_path(stored):
    """Rename only folder segments that are old category ids; the file name stays as it is."""
    parts = str(stored or "").split("/")
    return "/".join([MAPPING.get(part, part) for part in parts[:-1]] + parts[-1:])


def plan(rows, archive_dir, duplicate_dir):
    """Return (changes, moves, problems). A move is (source, destination, row index)."""
    changes = {"rows": 0, "categories": {}, "paths": 0}
    moves, problems = [], []
    for index, row in enumerate(rows):
        old_category = row.get("category", "")
        if old_category in MAPPING:
            changes["rows"] += 1
            changes["categories"][f"{old_category} -> {MAPPING[old_category]}"] = changes["categories"].get(f"{old_category} -> {MAPPING[old_category]}", 0) + 1
        old_path = row.get("stored_path", "")
        new_path = new_stored_path(old_path)
        if new_path == old_path: continue
        changes["paths"] += 1
        base = duplicate_dir if row.get("location") == "duplicates" else archive_dir
        if base is None:
            problems.append(f"{old_path}: needs --duplicate-dir to move the file")
            continue
        source, destination = base / old_path, base / new_path
        if not source.is_file(): problems.append(f"{old_path}: source file missing")
        elif destination.exists(): problems.append(f"{new_path}: destination already exists")
        else: moves.append((source, destination, index))
    return changes, moves, problems


def read_index(path):
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def write_index(path, fieldnames, rows):
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, path)


def apply_changes(index_path, fieldnames, rows, moves):
    """Backup, move files, rewrite the index (rows already carry the new values). Moves are undone if one fails."""
    backup = index_path.with_name(f"{index_path.name}.bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(index_path, backup)
    done = []
    try:
        for source, destination, _ in moves:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(destination))
            done.append((source, destination))
    except OSError:
        for source, destination in reversed(done): shutil.move(str(destination), str(source))
        raise
    write_index(index_path, fieldnames, rows)
    return backup


def main(argv=None):
    parser = argparse.ArgumentParser(description="Migrate DOGGS categories to German ids (dry run by default).")
    parser.add_argument("index_csv", type=Path, help="path to index.csv")
    parser.add_argument("--archive-dir", type=Path, help="archive root that stored_path is relative to (default: two levels above index.csv)")
    parser.add_argument("--duplicate-dir", type=Path, help="duplicates root for rows with location 'duplicates'")
    parser.add_argument("--apply", action="store_true", help="write changes (default is a dry run)")
    args = parser.parse_args(argv)

    index_path = args.index_csv.resolve()
    if not index_path.is_file(): print(f"Not found: {index_path}", file=sys.stderr); return 2
    archive_dir = (args.archive_dir or index_path.parent.parent).resolve()
    duplicate_dir = args.duplicate_dir.resolve() if args.duplicate_dir else None
    fieldnames, rows = read_index(index_path)
    changes, moves, problems = plan(rows, archive_dir, duplicate_dir)

    print(f"Index: {index_path}")
    print(f"Archive dir: {archive_dir}")
    print(f"Rows: {len(rows)}")
    print(f"Rows whose category changes: {changes['rows']}")
    for key, count in sorted(changes["categories"].items()): print(f"  {key}: {count}")
    print(f"stored_path values that change: {changes['paths']}")
    print(f"Planned file moves: {len(moves)}")
    for source, destination, _ in moves: print(f"  {source} -> {destination}")
    for problem in problems: print(f"PROBLEM: {problem}")

    if problems:
        print("Nothing written: fix the problems above first." if args.apply else "Dry run: problems found, --apply would stop without writing.")
        return 1
    if not args.apply:
        print("Dry run: nothing written. Run again with --apply to migrate.")
        return 0
    if not changes["rows"] and not changes["paths"]:
        print("Nothing to migrate.")
        return 0

    for row in rows:
        row["category"] = MAPPING.get(row.get("category", ""), row.get("category", ""))
        row["stored_path"] = new_stored_path(row.get("stored_path", ""))
    backup = apply_changes(index_path, fieldnames, rows, moves)
    print(f"Backup written: {backup}")
    print(f"Applied: {changes['rows']} category changes, {changes['paths']} stored_path changes, {len(moves)} files moved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
