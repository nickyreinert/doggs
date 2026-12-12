"""Append-only log of Claude CLI token usage: cache/claude_usage.jsonl, one JSON object per line.

Two line types: "call" (one per Claude CLI call) and "run_summary" (one per finished scan or manual action that made at
least one call). Only ids, file names, counts and numbers are written, never document content or prompts.
Token numbers come from the CLI's own usage report; when it reports none they are null and `usage_missing` is 1.
The file is never rotated or deleted by DOGGS; the owner can archive it (see README).
"""
import json
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import claude_budget

TRIGGERS = ("auto", "queue", "manual_reextract", "manual_reclassify")
RECENT_LIMIT = 50
_LOCK = threading.Lock()
_LOCAL = threading.local()


def new_run_id(): return uuid.uuid4().hex[:8]


def _append(path, record):
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    try:
        path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK, path.open("a", encoding="utf-8") as handle: handle.write(line)
    except OSError: pass  # a read-only cache directory must not break classification


def _add(total, key, value):
    if value is not None: total[key] = total.get(key, 0) + value


class Run:
    def __init__(self, path, trigger, run_id=None):
        self.path, self.trigger, self.run_id = path, trigger, run_id or new_run_id()
        self.calls = []


@contextmanager
def run(path, trigger, run_id=None, now=None):
    """Group the calls made inside the block under one run id and write a summary line at the end (only if calls happened)."""
    current, previous = Run(path, trigger, run_id), getattr(_LOCAL, "run", None)
    _LOCAL.run = current
    try: yield current
    finally:
        _LOCAL.run = previous
        if current.calls:
            summary = totals(current.calls)
            _append(path, {"type": "run_summary", "ts": (now or claude_budget.now_berlin()).isoformat(timespec="seconds"),
                           "run_id": current.run_id, "trigger": trigger, "documents": summary["documents"], "calls": summary["calls"],
                           "input_tokens": summary["input_tokens"], "output_tokens": summary["output_tokens"], "cache_tokens": summary["cache_tokens"],
                           "cost_usd": summary["cost_usd"], "cost_eur": summary["cost_eur"], "failures": summary["failed"], "usage_missing": summary["usage_missing"]})


@contextmanager
def document(doc_id, file_name):
    previous = getattr(_LOCAL, "doc", None)
    _LOCAL.doc = (str(doc_id or ""), str(file_name or ""))
    try: yield
    finally: _LOCAL.doc = previous


def record_call(path, model, usage=None, error=None, now=None, env=None):
    """Append one call line. `usage` is {"input_tokens", "output_tokens", "cache_tokens"} or None when the CLI reported none."""
    run_ctx, (doc_id, file_name) = getattr(_LOCAL, "run", None), getattr(_LOCAL, "doc", None) or ("", "")
    usage = usage or None
    cost_usd = cost_eur = None
    if usage:
        tokens_in, tokens_out = (usage.get("input_tokens") or 0) + (usage.get("cache_tokens") or 0), usage.get("output_tokens") or 0
        cost_usd = round(claude_budget.call_cost_usd(tokens_in, tokens_out, env), 6)
        cost_eur = round(claude_budget.call_cost_eur(tokens_in, tokens_out, env), 6)
    record = {"type": "call", "ts": (now or claude_budget.now_berlin()).isoformat(timespec="seconds"), "doc_id": doc_id, "file": file_name,
              "trigger": run_ctx.trigger if run_ctx else "unknown", "run_id": run_ctx.run_id if run_ctx else "", "model": model,
              "input_tokens": usage["input_tokens"] if usage else None, "output_tokens": usage["output_tokens"] if usage else None,
              "cache_tokens": usage.get("cache_tokens") if usage else None, "cost_usd": cost_usd, "cost_eur": cost_eur,
              "ok": error is None, "error": error, "usage_missing": 0 if usage else 1}
    if run_ctx: run_ctx.calls.append(record)
    _append(run_ctx.path if run_ctx else path, record)
    return record


# --- reading ----------------------------------------------------------------------------------------------------

def read_calls(path):
    """All "call" lines; unreadable lines are skipped."""
    calls = []
    try:
        with Path(path).open(encoding="utf-8") as handle:
            for line in handle:
                try: record = json.loads(line)
                except ValueError: continue
                if isinstance(record, dict) and record.get("type") == "call": calls.append(record)
    except OSError: pass
    return calls


def call_day(record):
    try:
        stamp = datetime.fromisoformat(record["ts"])
        return (stamp.astimezone(claude_budget.TIMEZONE) if stamp.tzinfo else stamp).date().isoformat()
    except (KeyError, TypeError, ValueError): return ""


def totals(calls):
    """Sums over non-null values; null token fields only raise `usage_missing`."""
    out = {"calls": len(calls), "ok": sum(1 for c in calls if c.get("ok")), "failed": sum(1 for c in calls if not c.get("ok")),
           "documents": len({c.get("doc_id") for c in calls if c.get("doc_id")}), "usage_missing": sum(int(c.get("usage_missing") or 0) for c in calls)}
    sums = {}
    for call in calls:
        for key in ("input_tokens", "output_tokens", "cache_tokens", "cost_usd", "cost_eur"): _add(sums, key, call.get(key))
    for key in ("input_tokens", "output_tokens", "cache_tokens"): out[key] = int(sums.get(key, 0))
    for key in ("cost_usd", "cost_eur"): out[key] = round(sums.get(key, 0.0), 6)
    return out


def usage_report(path, day, run_id=None):
    """Totals per day, trigger, run and document, plus the last RECENT_LIMIT calls. `day` None means all days."""
    calls = [c for c in read_calls(path) if (not day or call_day(c) == day) and (not run_id or c.get("run_id") == run_id)]
    def grouped(key):
        groups = {}
        for call in calls: groups.setdefault(call.get(key) or "", []).append(call)
        return groups
    runs = []
    for rid, items in grouped("run_id").items():
        runs.append({"run_id": rid, "triggers": sorted({c.get("trigger") for c in items}), "first_ts": min(c["ts"] for c in items), "last_ts": max(c["ts"] for c in items), **totals(items)})
    documents = [{"doc_id": did, "file": items[-1].get("file", ""), **totals(items)} for did, items in grouped("doc_id").items()]
    documents.sort(key=lambda item: item["cost_eur"], reverse=True)
    return {"day": day, "run_id": run_id, "totals": totals(calls), "by_trigger": {key: totals(items) for key, items in sorted(grouped("trigger").items())},
            "by_run": sorted(runs, key=lambda item: item["first_ts"]), "by_document": documents[:RECENT_LIMIT], "recent_calls": calls[-RECENT_LIMIT:][::-1]}
