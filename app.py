#!/usr/bin/env python3
"""DOGGS: local document intake, metadata extraction, and searchable archive."""
import csv
import functools
import hashlib
import html
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import threading
import time
import zipfile
from collections import Counter
from datetime import UTC, date, datetime
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

import pymupdf as fitz
import pytesseract
import requests
from dateutil import parser as dateparser
from docx import Document

from classifier import FastClassifier
import extract_top
import claude_budget
import claude_usage
import llm_claude
import formats
from search import SearchIndex
from previews import OFFICE_FORMATS, OfficePreviews

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIF_FORMATS = {".heic", ".heif"}
except ImportError:
    HEIF_FORMATS = set()
from flask import Flask, abort, jsonify, redirect, render_template, request, send_file
from openpyxl import load_workbook
from odf import teletype
from odf.opendocument import load as load_odf
from odf.text import H, P
from PIL import Image, ImageOps
from pptx import Presentation
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
# Local configuration is optional. Real process environment values take priority.
load_dotenv(BASE_DIR / ".env")
def configured_path(name, default):
    path = Path(os.getenv(name, str(default)))
    return path if path.is_absolute() else BASE_DIR / path

INCOMING_DIR = configured_path("INCOMING_DIR", BASE_DIR / "incoming")
ARCHIVE_DIR = configured_path("ARCHIVE_DIR", BASE_DIR / "archive")
DATA_DIR = configured_path("DATA_DIR", BASE_DIR / "data")
CSV_PATH = configured_path("CSV_PATH", DATA_DIR / "index.csv")
SETTINGS_PATH = configured_path("SETTINGS_PATH", DATA_DIR / "settings.json")
ERROR_DIR = configured_path("ERROR_DIR", BASE_DIR / "errors")
DUPLICATE_DIR = configured_path("DUPLICATE_DIR", BASE_DIR / "duplicates")
TRASH_DIR = configured_path("TRASH_DIR", BASE_DIR / "trash")
THUMB_DIR = configured_path("THUMB_DIR", BASE_DIR / "cache" / "thumbs")
PREVIEW_DIR = configured_path("PREVIEW_DIR", BASE_DIR / "cache" / "previews")
OFFICE_PREVIEWS = OfficePreviews(PREVIEW_DIR)
THUMB_WIDTH = 360
HOST, PORT = os.getenv("HOST", "0.0.0.0"), int(os.getenv("PORT", "8383"))
EXTERNAL_API_TOKEN = os.getenv("EXTERNAL_API_TOKEN", "").strip()
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "300"))
RECURSIVE_SCAN = os.getenv("RECURSIVE_SCAN", "0") == "1"
OCR_LANG = re.sub(r"[,\s]+", "+", os.getenv("OCR_LANG", "eng").strip()).strip("+") or "eng"
OCR_LANGS = tuple(language for language in OCR_LANG.split("+") if language)
OCR_DPI = int(os.getenv("OCR_DPI", "200"))
TOP_REGION_FRACTION, HEAD_PAGES = float(os.getenv("TOP_REGION_FRACTION", "0.25")), int(os.getenv("HEAD_PAGES", "2"))
OCR_TRIGGER_CHARS, MAX_SOURCE_CHARS = int(os.getenv("OCR_TRIGGER_CHARS", "80")), int(os.getenv("MAX_SOURCE_CHARS", "3000"))
MAX_TEXT_CHARS, MAX_FULL_TEXT_CHARS, AI_TIMEOUT = int(os.getenv("MAX_TEXT_CHARS", "300")), int(os.getenv("MAX_FULL_TEXT_CHARS", "12000")), int(os.getenv("AI_TIMEOUT", "60"))
AI_MODE, OLLAMA_URL = os.getenv("AI_MODE", "ollama"), os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
AI_MODEL = os.getenv("AI_MODEL", "qwen2.5:1.5b")
# Full-text + semantic search index for the external API / MCP server (a local, rebuildable cache).
SEARCH_DB_PATH = configured_path("SEARCH_DB_PATH", BASE_DIR / "cache" / "search.sqlite")
EMBED_MODEL = os.getenv("EMBED_MODEL", "jina/jina-embeddings-v2-base-de").strip()
SEARCH_OCR_PAGES, SEARCH_MAX_PAGES, SEARCH_MAX_CHARS = int(os.getenv("SEARCH_OCR_PAGES", "3")), int(os.getenv("SEARCH_MAX_PAGES", "60")), int(os.getenv("SEARCH_MAX_CHARS", "200000"))
# Every document is classified by Claude (Haiku, llm_claude.py). No local LLM takes part in classification.
# OCR_AUTO: run OCR automatically for NEW incoming documents; otherwise OCR runs only when the owner triggers it in the UI.
OCR_AUTO = os.getenv("OCR_AUTO", "1").strip().lower() not in {"0", "false", "no", "off"}
# CLASSIFY_BACKEND (also a Settings selector unless set in .env): "claude" (default, Haiku through the Claude CLI), "ollama" (optional local LLM) or "heuristic".
CLASSIFY_BACKENDS = ("claude", "ollama", "heuristic")
CLASSIFY_BACKEND = os.getenv("CLASSIFY_BACKEND", "claude").strip().lower() if os.getenv("CLASSIFY_BACKEND", "claude").strip().lower() in CLASSIFY_BACKENDS else "claude"
CLAUDE_BUDGET_PATH = configured_path("CLAUDE_BUDGET_PATH", BASE_DIR / "cache" / "claude_budget.json")
CLAUDE_USAGE_PATH = configured_path("CLAUDE_USAGE_PATH", BASE_DIR / "cache" / "claude_usage.jsonl")
FAST_MIN_CONFIDENCE = float(os.getenv("FAST_MIN_CONFIDENCE", "0.6"))
DATE_DAYFIRST = os.getenv("DATE_DAYFIRST", "1") == "1"
MAX_TOKEN_FACETS = int(os.getenv("MAX_TOKEN_FACETS", "80"))
PLAIN_TEXT_FORMATS = {".txt", ".md", ".log", ".ini", ".yaml", ".yml", ".tex", ".vcf", ".ics"}
ODF_FORMATS = {".odt", ".ods", ".odp", ".odg", ".ott", ".ots", ".otp"}
# Office Open XML variants python-docx/openpyxl/python-pptx refuse (macro-enabled, templates, shows).
OOXML_VARIANTS = {".docm", ".dotx", ".dotm", ".xlsm", ".xltx", ".xltm", ".pptm", ".potx", ".potm", ".ppsx", ".ppsm"}
LEGACY_OFFICE_FORMATS = {".doc": formats.doc_text, ".dot": formats.doc_text, ".xls": formats.xls_text, ".xlt": formats.xls_text,
                         ".ppt": formats.ppt_text, ".pps": formats.ppt_text, ".pot": formats.ppt_text}
IWORK_FORMATS = {".pages", ".key", ".numbers"}
TEXT_FORMATS = {
    ".csv", ".epub", ".htm", ".html", ".json", ".pptx", ".rtf", ".tsv", ".xml", ".docx", ".xlsx",
    ".msg", ".eml", ".xps", ".oxps", *PLAIN_TEXT_FORMATS, *ODF_FORMATS, *OOXML_VARIANTS, *LEGACY_OFFICE_FORMATS, *IWORK_FORMATS,
}
# Scanned pages and photos: read with OCR instead of a text layer.
IMAGE_FORMATS = {".png", ".jpg", ".jpeg", ".jfif", ".tif", ".tiff", ".bmp", ".webp", ".gif", *HEIF_FORMATS}
SUPPORTED_FORMATS = {".pdf", *TEXT_FORMATS, *IMAGE_FORMATS}
# Formats every browser displays inline; everything else gets a generated preview page instead of a download.
BROWSER_VIEWABLE = {".pdf", ".png", ".jpg", ".jpeg", ".jfif", ".gif", ".webp", ".bmp", ".txt", ".json", ".xml"}
THUMBNAIL_FORMATS = {".pdf", ".xps", ".oxps", *IMAGE_FORMATS, *IWORK_FORMATS, *OFFICE_FORMATS}
LLM_SOURCE_LINES = int(os.getenv("LLM_SOURCE_LINES", "80"))
DEFAULT_CATEGORIES = ["finanzdokument", "rechnung", "eingang", "ausgang", "bank", "finanzamt", "versicherung", "vertrag", "persoenlich", "sonstiges"]
FIELDNAMES = ["id", "file_hash", "original_name", "stored_path", "location", "date", "year", "slug", "classification", "category", "category_source", "rule_name", "rule_reason", "summary", "tokens", "removed_tags", "tags", "ocr_text", "is_duplicate", "duplicate_of", "pdf_title", "pdf_author", "pdf_subject", "pdf_keywords", "pdf_creator", "pdf_producer", "source", "created_at", "display_title", "title_source", "llm_status", "extraction_method", "extracted_at", "classification_version"]
STOP_TAGS = {"the", "and", "for", "doc", "document", "pdf", "misc", "unknown", "fpdf", "pdflib", "printer", "linux", "php", "kunde", "page", "pages", "creator", "producer"}
PROMPT_STOP_WORDS = STOP_TAGS | {"a", "an", "are", "as", "at", "be", "by", "from", "in", "is", "it", "of", "on", "or", "that", "this", "to", "with", "der", "die", "das", "den", "dem", "des", "ein", "eine", "einer", "einem", "einen", "und", "oder", "ist", "im", "in", "am", "an", "auf", "von", "für", "mit", "zu", "bei", "als", "auch", "nicht", "wie", "dass"}
CLASSIFICATION_RULES = [("invoice", ["invoice", "rechnung", "billing", "amount due", "zahlung"]), ("bank", ["bank statement", "kontoauszug", "iban", "balance", "transaction"]), ("insurance", ["insurance", "versicherung", "policy", "claim", "premium"]), ("contract", ["contract", "agreement", "vertrag", "terms"]), ("tax", ["tax", "steuer", "finanzamt", "vat"]), ("medical", ["medical", "arzt", "doctor", "patient"]), ("utility", ["electricity", "gas", "water", "internet", "phone"]), ("salary", ["salary", "payroll", "gehalt", "lohn"]), ("official", ["authority", "bescheid", "government", "court"]), ("receipt", ["receipt", "quittung", "purchase"])]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("doggs")
if CSV_PATH.exists() and CSV_PATH.is_dir():
    log.warning("CSV_PATH points to a directory; using %s/index.csv", CSV_PATH)
    CSV_PATH = CSV_PATH / "index.csv"
app, CSV_LOCK, SCAN_LOCK = Flask(__name__), threading.RLock(), threading.Lock()
WORKER_STARTED = False
STATUS_CACHE = {"checked_at": 0.0, "payload": None}
INDEX_CACHE = {"signature": None, "rows": (), "loaded_at": 0.0}
INDEX_CACHE_SECONDS = 5  # Bound staleness on NAS filesystems with coarse timestamps.
PIPELINE_STATE = {"processing": "", "last_scan": "", "last_error": "", "unsupported": [], "processed": 0, "paused": False}
FULL_SCAN_STATE = {}
OCR_SCAN_STATE = {}
NORMAL_SCAN_STATE = {}
RECLASSIFY_STATE = {"state": "idle", "current": 0, "total": 0, "ok": 0, "failed": [], "stop_requested": False, "ocr_ran": 0, "phase": "", "done": []}  # manual queue progress; phase: current document's step; done: "fertig"/"fehlgeschlagen" per finished document
RECLASSIFY_WORKER = None  # the thread working through the manual queue; "running" counts only while this thread is alive
MANUAL_QUEUE = []  # manual requests in order: {"id", "name", "path", "state": waiting|running|failed|unsupported}; classified documents leave it
MANUAL_QUEUE_LOCK = threading.Lock()
PIPELINE_HISTORY = []  # finished, failed and unsupported documents for the footer table, newest last; in memory, cleared on restart
PIPELINE_HISTORY_MAX = 200
HISTORY_LOCK = threading.Lock()  # innermost lock: may be taken while MANUAL_QUEUE_LOCK is held
TEXT_LAYER_CACHE = {}  # (path, size, mtime) -> bool: the file has text without OCR; keeps status polls cheap

def reclassify_running():
    """True only while the state says running AND its worker thread is alive. A stale "running" state blocks nothing."""
    return RECLASSIFY_STATE["state"] == "running" and RECLASSIFY_WORKER is not None and RECLASSIFY_WORKER.is_alive()

def reclassify_snapshot():
    """RECLASSIFY_STATE for the API, reporting "idle" when a "running" state has no live worker."""
    snapshot = dict(RECLASSIFY_STATE)
    if snapshot["state"] == "running" and not reclassify_running(): snapshot["state"] = "idle"
    return snapshot
QUEUE_LOCK = threading.Lock()
RESCAN_STATE = {"state": "idle", "current": 0, "total": 0, "processing": "", "queue": [], "queue_paths": [], "stop_requested": False, "error": ""}
SCHEDULE_STATE = {"last_interval": 0.0, "daily_runs": set()}

def ensure_dirs():
    for path in (INCOMING_DIR, ARCHIVE_DIR, DATA_DIR, ERROR_DIR, DUPLICATE_DIR, TRASH_DIR, CSV_PATH.parent): path.mkdir(parents=True, exist_ok=True)

def ensure_csv():
    global CSV_PATH
    if CSV_PATH.exists() and CSV_PATH.is_dir():
        log.warning("CSV_PATH points to a directory; using %s/index.csv", CSV_PATH)
        CSV_PATH = CSV_PATH / "index.csv"
    if not CSV_PATH.exists():
        with CSV_PATH.open("w", newline="", encoding="utf-8") as f: csv.DictWriter(f, fieldnames=FIELDNAMES).writeheader()
        return
    with CSV_PATH.open(newline="", encoding="utf-8") as f:
        existing_fields = next(csv.reader(f), [])
        if existing_fields == FIELDNAMES: return
        f.seek(0)
        existing = list(csv.DictReader(f))
    if existing_fields != FIELDNAMES:
        save_index(existing)

def save_index(rows):
    """Write the index to a temp file and swap it in, so sync clients and readers never see a half-written CSV."""
    temporary = CSV_PATH.with_name(f".{CSV_PATH.name}.{os.getpid()}.tmp")
    with temporary.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction="ignore"); writer.writeheader(); writer.writerows(rows)
    os.replace(temporary, CSV_PATH)
    INDEX_CACHE.update(signature=None, rows=())

def index_signature():
    stat = CSV_PATH.stat()
    return (str(CSV_PATH), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

def read_rows(refresh=False):
    with CSV_LOCK:
        try: signature = index_signature()
        except FileNotFoundError: signature = None
        if not refresh and signature is not None and signature == INDEX_CACHE["signature"] and time.monotonic() - INDEX_CACHE["loaded_at"] < INDEX_CACHE_SECONDS:
            return [dict(row) for row in INDEX_CACHE["rows"]]
        ensure_dirs(); ensure_csv()
        signature = index_signature()
        with CSV_PATH.open(newline="", encoding="utf-8") as f:
            rows = [{field: row.get(field, "") for field in FIELDNAMES} for row in csv.DictReader(f)]
        content_hash = hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
        INDEX_CACHE.update(signature=signature, rows=rows, loaded_at=time.monotonic(), content_hash=content_hash)
        # Callers mutate their rows before committing; never expose cached dictionaries.
        return [dict(row) for row in rows]

def write_rows(rows):
    with CSV_LOCK:
        ensure_dirs(); ensure_csv()
        save_index(rows)

def index_transaction(function):
    """Hold the index lock for a whole read-modify-write so concurrent pipeline/UI writes cannot overwrite each other."""
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with CSV_LOCK:
            # Transactions start from disk even if an external editor preserved timestamps.
            INDEX_CACHE.update(signature=None, rows=())
            return function(*args, **kwargs)
    return wrapper

def mutate_row(row_id, mutation):
    """Atomically update one indexed row without overwriting newer user edits."""
    with CSV_LOCK:
        rows = read_rows(refresh=True)
        row = next((item for item in rows if item.get("id") == row_id), None)
        if not row: return None
        mutation(row)
        save_index(rows)
        return dict(row)

def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""): digest.update(chunk)
    return digest.hexdigest()

def slugify(value):
    value = str(value or "").strip().lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return re.sub(r"-{2,}", "-", value).strip("-")[:60].strip("-") or "document"

def tag_values(value):
    values = value if isinstance(value, (list, tuple, set)) else re.split(r"[\s,]+", str(value or ""))
    return [slugify(tag) for tag in values if str(tag).strip() and slugify(tag) != "document"]

def compact_prompt_text(text):
    words = re.findall(r"[\wÄÖÜäöüß.-]+", text)
    return " ".join(word for word in words if word.lower().strip(".-") not in PROMPT_STOP_WORDS)[:MAX_TEXT_CHARS]

def parse_classification_version(value, default=1):
    """The classification version is a positive integer kept in settings.json (default 1)."""
    try: return max(1, int(value))
    except (TypeError, ValueError): return default

def claude_cfg():
    """Claude settings from the environment plus the Haiku prompt texts stored in Settings (empty = built-in default)."""
    prompts = read_settings()["prompts"]
    return {**llm_claude.settings_from_env(), "metadata_prompt": prompts["claude_metadata"], "review_prompt": prompts["review"]}

def read_settings():
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, AttributeError):
        data = {}
    prompts, schedule = data.get("prompts", {}), data.get("schedule", {})
    # Old stored keys "metadata" (former Ollama prompt) and "summary" are ignored: one classification prompt serves every backend.
    # An empty stored text means the built-in German default.
    claude_metadata_prompt = llm_claude.metadata_template(prompts.get("claude_metadata"))
    review_prompt = llm_claude.review_template(prompts.get("review"))
    times = [value for value in schedule.get("daily_times", []) if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(value))]
    aliases = {slugify(key): slugify(value) for key, value in (data.get("tag_aliases") or {}).items() if slugify(key) and slugify(value) and slugify(key) != slugify(value)}
    raw_general = data.get("general")
    general = {**current_general_defaults(), **(raw_general or {})}
    categories = list(dict.fromkeys(tag_values(data.get("categories", DEFAULT_CATEGORIES)))) or list(DEFAULT_CATEGORIES)
    categories = list(dict.fromkeys(categories + vocabulary_categories()))  # the model's categories must be selectable by hand too
    rules = [normalize_rule(rule) for rule in data.get("rules", []) if isinstance(rule, dict)]
    external_api = data.get("external_api") if isinstance(data.get("external_api"), dict) else {}
    share_url = str(external_api.get("smb_share_url") or "").strip().rstrip("/")
    favorite_tags = list(dict.fromkeys(canonical_tag(slugify(tag), aliases) for tag in tag_values(data.get("favorite_tags", [])) if slugify(tag) != "document"))
    recent_tags = list(dict.fromkeys(canonical_tag(slugify(tag), aliases) for tag in tag_values(data.get("recent_tags", [])) if slugify(tag) != "document"))[:MAX_RECENT_TAGS]
    return {"ignored_tags": sorted(set(tag_values(data.get("ignored_tags", []))),), "favorite_tags": favorite_tags, "recent_tags": recent_tags, "tag_aliases": aliases, "categories": categories, "rules": rules, "external_api": {"port": PORT, "token_configured": bool(EXTERNAL_API_TOKEN), "smb_share_url": share_url}, "general": general, "general_configured": general_is_configured(raw_general), "general_locked": general_locked_fields(), "classification_version": parse_classification_version(data.get("classification_version")), "prompts": {"claude_metadata": claude_metadata_prompt, "review": review_prompt},"schedule": {"mode": "daily" if schedule.get("mode") == "daily" else "interval", "interval_minutes": max(1, min(10080, int(schedule.get("interval_minutes", max(1, POLL_SECONDS // 60)) or 1))), "daily_times": sorted(set(times))}}

MAX_RECENT_TAGS = 12

def remember_recent_tags(tags):
    settings = read_settings()
    settings["recent_tags"] = list(dict.fromkeys(list(tags) + settings["recent_tags"]))[:MAX_RECENT_TAGS]
    write_settings(settings)

def write_settings(settings):
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")

def normalize_rule(rule):
    """Sanitize one auto-tagging rule; unknown/blank fields fall back to safe defaults."""
    if not isinstance(rule, dict): rule = {}
    conditions = rule.get("conditions") if isinstance(rule.get("conditions"), dict) else {}
    extension = re.sub(r"[^a-z0-9]", "", str(conditions.get("extension") or "").strip().lower())
    category = str(rule.get("category") or "").strip()
    try: content_chars = max(1, min(5000, int(rule.get("content_chars") or 500)))
    except (TypeError, ValueError): content_chars = 500
    return {
        "id": str(rule.get("id") or "").strip() or secrets.token_hex(6),
        "name": str(rule.get("name") or "").strip()[:80],
        "enabled": rule.get("enabled", True) not in (False, "false", "0", 0),
        "conditions": {
            "extension": extension,
            "name_contains": str(conditions.get("name_contains") or "").strip()[:200],
            "content_contains": str(conditions.get("content_contains") or "").strip()[:200],
        },
        "content_chars": content_chars,
        "category": slugify(category) if category else "",
        "tags": tag_values(rule.get("tags", [])),
    }

GENERAL_ENV_MAP = {"incoming_dir": "INCOMING_DIR", "archive_dir": "ARCHIVE_DIR", "error_dir": "ERROR_DIR", "duplicate_dir": "DUPLICATE_DIR", "trash_dir": "TRASH_DIR", "recursive_scan": "RECURSIVE_SCAN", "ocr_lang": "OCR_LANG", "ai_mode": "AI_MODE", "ollama_url": "OLLAMA_URL", "ai_model": "AI_MODEL", "ocr_auto": "OCR_AUTO", "embed_model": "EMBED_MODEL", "classify_backend": "CLASSIFY_BACKEND"}

def general_locked_fields():
    """Fields whose environment variable is explicitly set can't be overridden from the UI."""
    return {key: True for key, env_name in GENERAL_ENV_MAP.items() if env_name in os.environ}

STORAGE_DIR_KEYS = ("incoming_dir", "archive_dir", "error_dir", "duplicate_dir", "trash_dir")

def general_is_configured(raw_general):
    """True once storage folders are set, either saved via the UI or locked via .env."""
    if raw_general is not None: return True
    locked = general_locked_fields()
    return all(locked.get(key) for key in STORAGE_DIR_KEYS)

def current_general_defaults():
    return {"incoming_dir": str(INCOMING_DIR), "archive_dir": str(ARCHIVE_DIR), "error_dir": str(ERROR_DIR), "duplicate_dir": str(DUPLICATE_DIR), "trash_dir": str(TRASH_DIR), "recursive_scan": RECURSIVE_SCAN, "ocr_lang": OCR_LANG, "ai_mode": AI_MODE, "ollama_url": OLLAMA_URL, "ai_model": AI_MODEL, "ocr_auto": OCR_AUTO, "embed_model": EMBED_MODEL, "classify_backend": CLASSIFY_BACKEND}

def apply_general_settings(general):
    """Reassign the live directory/AI globals so a settings change applies without a restart."""
    global INCOMING_DIR, ARCHIVE_DIR, ERROR_DIR, DUPLICATE_DIR, TRASH_DIR, RECURSIVE_SCAN, OCR_LANG, OCR_LANGS, AI_MODE, OLLAMA_URL, AI_MODEL, OCR_AUTO, EMBED_MODEL, CLASSIFY_BACKEND
    locked = general_locked_fields()
    def resolved(key, current_path):
        if locked.get(key): return current_path
        value = str(general.get(key) or "").strip()
        if not value: return current_path
        path = Path(value).expanduser()
        return path if path.is_absolute() else BASE_DIR / path
    INCOMING_DIR = resolved("incoming_dir", INCOMING_DIR)
    ARCHIVE_DIR = resolved("archive_dir", ARCHIVE_DIR)
    ERROR_DIR = resolved("error_dir", ERROR_DIR)
    DUPLICATE_DIR = resolved("duplicate_dir", DUPLICATE_DIR)
    TRASH_DIR = resolved("trash_dir", TRASH_DIR)
    if not locked.get("recursive_scan"): RECURSIVE_SCAN = bool(general.get("recursive_scan"))
    if not locked.get("ocr_lang") and str(general.get("ocr_lang") or "").strip():
        OCR_LANG = re.sub(r"[,\s]+", "+", str(general["ocr_lang"]).strip()).strip("+") or "eng"
        OCR_LANGS = tuple(language for language in OCR_LANG.split("+") if language)
    if not locked.get("ai_mode") and general.get("ai_mode") in {"ollama", "heuristic"}: AI_MODE = general["ai_mode"]
    if not locked.get("ollama_url") and str(general.get("ollama_url") or "").strip(): OLLAMA_URL = str(general["ollama_url"]).strip()
    if not locked.get("ai_model") and str(general.get("ai_model") or "").strip(): AI_MODEL = str(general["ai_model"]).strip()
    if not locked.get("ocr_auto") and "ocr_auto" in general: OCR_AUTO = general["ocr_auto"] is True or str(general["ocr_auto"]).lower() in {"1", "true", "yes", "on"}
    if not locked.get("classify_backend") and general.get("classify_backend") in CLASSIFY_BACKENDS: CLASSIFY_BACKEND = general["classify_backend"]
    if not locked.get("embed_model") and "embed_model" in general: EMBED_MODEL = str(general.get("embed_model") or "").strip()
    ensure_dirs()

def ignored_tags(): return set(read_settings()["ignored_tags"])

def save_ignored_tags(tags):
    settings = read_settings(); settings["ignored_tags"] = sorted(set(tag_values(tags))); write_settings(settings)

def tag_aliases(): return read_settings()["tag_aliases"]

def canonical_tag(tag, aliases=None):
    """Resolve a tag through the rename/merge alias chain to its canonical value."""
    aliases = tag_aliases() if aliases is None else aliases
    seen = set()
    while tag in aliases and tag not in seen:
        seen.add(tag); tag = aliases[tag]
    return tag

def save_tag_alias(tag, canonical):
    tag, canonical = slugify(tag), slugify(canonical)
    if not tag or not canonical or tag == canonical: return
    settings = read_settings(); settings["tag_aliases"][tag] = canonical; write_settings(settings)

def inferred_tags(row, settings=None):
    settings = read_settings() if settings is None else settings
    aliases = settings["tag_aliases"]
    ignored = {canonical_tag(tag, aliases) for tag in settings["ignored_tags"]}
    removed = {canonical_tag(tag, aliases) for tag in tag_values(row.get("removed_tags", ""))}
    base = tag_values(row.get("tokens", "")) or tag_values(row.get("slug", ""))
    tags = (canonical_tag(tag, aliases) for tag in base)
    return list(dict.fromkeys(tag for tag in tags if tag not in STOP_TAGS and tag not in ignored and tag not in removed))

def custom_tags(row, settings=None):
    aliases = (read_settings() if settings is None else settings)["tag_aliases"]
    return list(dict.fromkeys(canonical_tag(tag, aliases) for tag in tag_values(row.get("tags", ""))))
def row_tags(row, settings=None):
    settings = read_settings() if settings is None else settings
    return set(inferred_tags(row, settings) + custom_tags(row, settings))

def document_tags(row, settings=None):
    settings = read_settings() if settings is None else settings
    inferred, custom = inferred_tags(row, settings), custom_tags(row, settings)
    return [{"value": tag, "kind": "inferred"} for tag in inferred if tag not in custom] + [{"value": tag, "kind": "custom"} for tag in custom]

def unique_path(path):
    if not path.exists(): return path
    for number in range(2, 10000):
        candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
        if not candidate.exists(): return candidate
    raise RuntimeError(f"Could not create a unique path for {path}")

def move_to_side_dir(path, directory):
    directory.mkdir(parents=True, exist_ok=True); shutil.move(str(path), unique_path(directory / path.name))

def is_stable(path, checks=3, interval=.35):
    try:
        size = path.stat().st_size
        for _ in range(checks):
            time.sleep(interval)
            if path.stat().st_size != size: return False
        return True
    except OSError: return False

def is_within(base, target):
    try: target.resolve().relative_to(base.resolve()); return True
    except ValueError: return False

def plausible_date(value):
    """Reject dates outside 1900..next year, e.g. reference numbers such as 7519-12-28-18.45 read as a date."""
    return value if value and 1900 <= value.year <= date.today().year + 1 else None

def valid_date(year, month, day):
    try: return plausible_date(date(int(year), int(month), int(day)))
    except ValueError: return None

def parse_any_date(value):
    try: return plausible_date(dateparser.parse(str(value)).date()) if value else None
    except Exception: return None

def parse_pdf_date(doc):
    for raw in (doc.metadata or {}).values():
        match = re.search(r"D:(\d{4})(\d{2})(\d{2})", str(raw or ""))
        if match:
            parsed = valid_date(*match.groups())
            if parsed: return parsed
    return None

def extract_pdf_metadata(doc):
    metadata = doc.metadata or {}
    names = {"pdf_title": "title", "pdf_author": "author", "pdf_subject": "subject", "pdf_keywords": "keywords", "pdf_creator": "creator", "pdf_producer": "producer"}
    return {field: re.sub(r"\s+", " ", str(metadata.get(name) or "")).strip()[:500] for field, name in names.items()}

def ocr_top_region(path, doc=None):
    own_doc = doc is None
    try:
        doc = doc or fitz.open(path)
        if not len(doc): return ""
        pix = doc.load_page(0).get_pixmap(matrix=fitz.Matrix(max(1, OCR_DPI / 72), max(1, OCR_DPI / 72)), alpha=False)
        image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return pytesseract.image_to_string(image.crop((0, 0, image.width, max(1, int(image.height * TOP_REGION_FRACTION)))), lang=OCR_LANG)
    except Exception:
        log.exception("OCR failed for %s", path); return ""
    finally:
        if own_doc and doc: doc.close()

def extract_visible_text(path, ocr=True):
    doc = fitz.open(path)
    try:
        parts = []
        for index in range(min(len(doc), HEAD_PAGES)):
            page = doc.load_page(index); rect = page.rect
            parts.append(page.get_text("text", clip=fitz.Rect(rect.x0, rect.y0, rect.x1, rect.y0 + rect.height * TOP_REGION_FRACTION)))
        text, source = "\n".join(parts).strip(), "pdf-text"
        if ocr and len(text) < OCR_TRIGGER_CHARS:
            ocr_part = ocr_top_region(path, doc)
            if ocr_part.strip(): text, source = f"{text}\n{ocr_part}".strip(), "ocr"
        return re.sub(r"\s+", " ", text).strip()[:MAX_SOURCE_CHARS], source
    finally: doc.close()

def extract_normal_text_ex(path, ocr=True):
    """Complete native text of the first pages. OCR (top region of page 1) runs only when `ocr` is true and the
    PDF has no text layer. Returns (text, source, ocr_part); `ocr_part` is the OCR result to cache in the index."""
    doc = fitz.open(path)
    try:
        text = "\n".join(doc.load_page(index).get_text("text") for index in range(min(len(doc), HEAD_PAGES))).strip()
        source, ocr_part = "pdf-text", ""
        if ocr and len(text) < OCR_TRIGGER_CHARS:
            ocr_part = ocr_top_region(path, doc).strip()
            if ocr_part: text, source = f"{text}\n{ocr_part}".strip(), "ocr"
        return re.sub(r"\s+", " ", text).strip()[:MAX_SOURCE_CHARS], source, re.sub(r"\s+", " ", ocr_part)[:MAX_FULL_TEXT_CHARS]
    finally: doc.close()

def extract_normal_text(path, ocr=True):
    return extract_normal_text_ex(path, ocr)[:2]

def image_pages(path, limit):
    """Yield up to `limit` RGB frames of an image file (multi-page TIFFs have several)."""
    with Image.open(path) as image:
        for index in range(min(getattr(image, "n_frames", 1), limit)):
            image.seek(index)
            yield ImageOps.exif_transpose(image).convert("RGB")

def ocr_image_text(path, limit, separator="\n"):
    return separator.join(pytesseract.image_to_string(frame, lang=OCR_LANG) for frame in image_pages(path, limit))

def read_text_file(path):
    raw = path.read_bytes()
    try: return raw.decode("utf-8-sig")
    except UnicodeDecodeError: return raw.decode("cp1252", errors="replace")

def read_document_text(path, ocr=True):
    """Full readable text of a supported non-PDF document; never alters the file. Images (and iWork files whose only
    content is a preview image) need OCR: with `ocr=False` they give no text instead of starting OCR."""
    suffix = path.suffix.lower()
    if suffix in IMAGE_FORMATS:
        if not ocr: return "", "ocr-skipped"
        return ocr_image_text(path, HEAD_PAGES), "ocr"
    if suffix in LEGACY_OFFICE_FORMATS or suffix in {".msg"}:
        # Old "Word" files are often RTF, HTML, or renamed DOCX; trust the content, not the extension.
        kind = formats.sniff(path)
        if kind == "ole": text = formats.msg_text(path) if suffix == ".msg" else LEGACY_OFFICE_FORMATS[suffix](path)
        elif kind == "zip": text = formats.ooxml_text(path)
        elif kind == "rtf": text = formats.rtf_text(read_text_file(path))
        elif kind == "html": text = formats.strip_markup(read_text_file(path))
        else: text = read_text_file(path)
    elif suffix in IWORK_FORMATS:
        text = formats.iwork_text(path)
        if ocr and not text.strip() and (preview := formats.iwork_preview_image(path)):
            text = pytesseract.image_to_string(Image.open(BytesIO(preview)).convert("RGB"), lang=OCR_LANG)
            return text, "ocr"
    elif suffix in OOXML_VARIANTS:
        text = formats.ooxml_text(path)
    elif suffix == ".eml":
        text = formats.eml_text(path)
    elif suffix in {".xps", ".oxps"}:
        with fitz.open(path) as document:
            text = "\n".join(document.load_page(index).get_text("text") for index in range(min(len(document), HEAD_PAGES)))
    elif suffix in PLAIN_TEXT_FORMATS:
        text = read_text_file(path)
    elif suffix == ".rtf":
        text = formats.rtf_text(read_text_file(path))
    elif suffix in {".csv", ".tsv"}:
        with path.open(newline="", encoding="utf-8-sig", errors="replace") as file:
            dialect = csv.excel_tab if suffix == ".tsv" else csv.excel
            text = "\n".join(" | ".join(cell.strip() for cell in row) for row in csv.reader(file, dialect=dialect))
    elif suffix == ".json":
        try:
            text = json.dumps(json.loads(path.read_text(encoding="utf-8")), ensure_ascii=False, indent=2)
        except json.JSONDecodeError:
            text = path.read_text(encoding="utf-8", errors="replace")
    elif suffix in {".html", ".htm", ".xml"}:
        raw = path.read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"<[^>]+>", " ", raw) if suffix in {".html", ".htm"} else raw
        text = html.unescape(text)
    elif suffix in ODF_FORMATS:
        document = load_odf(path)
        text = "\n".join(teletype.extractText(element) for element in (*document.getElementsByType(H), *document.getElementsByType(P)))
    elif suffix == ".docx":
        document = Document(path)
        text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        text += "\n" + "\n".join(" | ".join(str(cell.text) for cell in row.cells) for table in document.tables for row in table.rows)
    elif suffix == ".xlsx":
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            text = "\n".join(
                f"[{sheet.title}]\n" + "\n".join(" | ".join("" if value is None else str(value) for value in row) for row in sheet.iter_rows(values_only=True))
                for sheet in workbook.worksheets
            )
        finally:
            workbook.close()
    elif suffix == ".pptx":
        presentation = Presentation(path)
        text = "\n".join(
            "\n".join(shape.text for shape in slide.shapes if hasattr(shape, "text") and shape.text.strip())
            for slide in presentation.slides
        )
    elif suffix == ".epub":
        with zipfile.ZipFile(path) as archive:
            text = "\n".join(
                html.unescape(re.sub(r"<[^>]+>", " ", archive.read(name).decode("utf-8", errors="replace")))
                for name in archive.namelist()
                if name.lower().endswith((".html", ".htm", ".xhtml"))
            )
    else:
        raise ValueError(f"Unsupported document format: {suffix}")
    return text, f"{suffix.removeprefix('.')}-text"

def extract_text_document(path, ocr=True):
    """The first lines of a non-PDF document, where sender, subject, and letterhead usually are."""
    text, source = read_document_text(path, ocr)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(lines[:LLM_SOURCE_LINES])[:MAX_FULL_TEXT_CHARS], source

def document_content_ex(path, ocr=True):
    """(text, source, metadata, pdf_date, ocr_part). `ocr_part` is the text OCR produced (empty when no OCR ran);
    callers store it in the index so OCR is never repeated."""
    if path.suffix.lower() == ".pdf":
        with fitz.open(path) as document:
            metadata = extract_pdf_metadata(document)
            pdf_date = parse_pdf_date(document)
        text, source, ocr_part = extract_normal_text_ex(path, ocr)
        return text, source, metadata, pdf_date, ocr_part
    text, source = extract_text_document(path, ocr)
    return text, source, {key: "" for key in ("pdf_title", "pdf_author", "pdf_subject", "pdf_keywords", "pdf_creator", "pdf_producer")}, None, (text[:MAX_FULL_TEXT_CHARS] if source == "ocr" else "")

def document_content(path, ocr=True):
    return document_content_ex(path, ocr)[:4]

def parse_text_date(text):
    for match in re.finditer(r"\b(\d{4})[-./](\d{1,2})[-./](\d{1,2})\b", text):
        if parsed := valid_date(*match.groups()): return parsed
    for match in re.finditer(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", text):
        first, second, year = match.groups(); parsed = valid_date(year, second if DATE_DAYFIRST else first, first if DATE_DAYFIRST else second)
        if parsed: return parsed
    return None

def heuristic_extract(text, filename):
    lower = text.lower(); classification = next((kind for kind, words in CLASSIFICATION_RULES if any(word in lower for word in words)), "document")
    tags = {"invoice": ["rechnung"], "contract": ["vertrag"], "receipt": ["beleg"], "bank": ["konto"], "insurance": ["versicherung"]}.get(classification, [classification])
    company = re.search(r"\b(?:firma|fa\.?)[\s:]+([A-ZÄÖÜ][\wÄÖÜäöüß.& -]{2,60})", text, re.I)
    if company:
        name = re.sub(r"\s+(?:inh\.?|herr|frau)\b.*", "", company.group(1), flags=re.I).strip(" ,.")
        if name: tags.append(f"firma-{name}")
    city = re.search(r"\b(?:D-)?\d{5}\s+([A-ZÄÖÜ][A-Za-zÄÖÜäöüß-]{2,})", text)
    if city: tags.append(city.group(1))
    date_match = re.search(r"\brechnungsdatum\s*:\s*(\d{1,2}[./]\d{1,2}[./]\d{4})", text, re.I)
    if date_match: tags.append("rechnungsdatum")
    tags = list(dict.fromkeys(tag_values(tags)))
    company_label = company.group(1).split(" Inh.")[0].strip() if company else ""
    city_label = city.group(1) if city else ""
    if classification == "invoice":
        details = ", ".join(value for value in (company_label, city_label, f"Rechnungsdatum {date_match.group(1)}" if date_match else "") if value)
        summary = f"Rechnung{(' von ' + details) if details else ''}."
    else: summary = re.sub(r"\s+", " ", text).strip()[:220]
    return {"classification": classification, "slug": "-".join(tags[:3]) or slugify(Path(filename).stem).split("-")[0], "tags": tags, "summary": summary}

def relevant_ai_tags(tags, text):
    words = {slugify(word) for word in re.findall(r"[a-z0-9äöüß]+", text.lower())}
    relevant = []
    for tag in tag_values(tags):
        parts = [part for part in tag.split("-") if part]
        if parts and all(part in words for part in parts): relevant.append(tag)
    return relevant

def combined_tags(heuristic, extracted, text):
    if extracted.get("controlled"): return list(extracted.get("tags", []))  # vocabulary-checked; heuristic tags would add noise
    base = heuristic["tags"]
    extra = relevant_ai_tags(extracted.get("tags", []), text)
    return list(dict.fromkeys(base + extra))

def rule_match_reasons(rule, filename, suffix, text):
    """Return the matched-condition descriptions for one rule, or [] if any condition fails."""
    conditions = rule.get("conditions") or {}
    reasons = []
    extension = conditions.get("extension", "")
    if extension:
        if suffix != extension: return []
        reasons.append(f'extension is "{extension}"')
    name_contains = conditions.get("name_contains", "")
    if name_contains:
        if name_contains.lower() not in filename.lower(): return []
        reasons.append(f'filename contains "{name_contains}"')
    content_contains = conditions.get("content_contains", "")
    if content_contains:
        chars = max(1, int(rule.get("content_chars") or 500))
        if content_contains.lower() not in text[:chars].lower(): return []
        reasons.append(f'first {chars} characters contain "{content_contains}"')
    return reasons

def match_rule(filename, suffix, text):
    """Return the first enabled rule (in priority order) whose conditions all match, plus why."""
    for rule in read_settings().get("rules", []):
        if not rule.get("enabled", True): continue
        reasons = rule_match_reasons(rule, filename, suffix, text)
        if reasons: return rule, reasons
    return None, []

def test_rule_matches(rule_payload, match_limit=50, scan_limit=500):
    """Preview which already-archived documents an unsaved rule would match, and why."""
    rule = normalize_rule(rule_payload)
    conditions = rule.get("conditions", {})
    rows = sorted((row for row in read_rows() if row.get("location") != "duplicates"), key=lambda row: row.get("date", ""), reverse=True)
    matches, truncated = [], len(rows) > scan_limit
    for row in rows[:scan_limit]:
        path = file_path_for_row(row)
        if not path.is_file(): continue
        filename, suffix = path.name, path.suffix.lower().removeprefix(".")
        if conditions.get("extension") and suffix != conditions["extension"]: continue
        if conditions.get("name_contains") and conditions["name_contains"].lower() not in filename.lower(): continue
        text = ""
        if conditions.get("content_contains"):
            try:
                content, _, metadata, _ = document_content(path, ocr=False)
                metadata_text = " ".join(metadata[key] for key in ("pdf_title", "pdf_author", "pdf_subject", "pdf_keywords") if metadata.get(key))
                text = f"{metadata_text} {content}".strip()
            except Exception:
                continue
        reasons = rule_match_reasons(rule, filename, suffix, text)
        if reasons:
            matches.append({"id": row.get("id", ""), "name": filename, "date": row.get("date", ""), "category": row.get("category", ""), "reasons": reasons})
        if len(matches) >= match_limit:
            truncated = True
            break
    return matches, truncated

def resolved_category(extracted, classification, categories):
    """Keep a valid LLM category, otherwise map reliable local classifications."""
    candidate = slugify(extracted.get("category"))
    if candidate in categories: return candidate
    fallback_by_classification = {"invoice": "rechnung", "receipt": "finanzdokument", "bank": "bank", "insurance": "versicherung", "contract": "vertrag", "tax": "finanzamt", "official": "finanzamt", "salary": "finanzdokument", "utility": "ausgang", "medical": "persoenlich"}
    fallback = fallback_by_classification.get(classification, "sonstiges")
    return fallback if fallback in categories else "sonstiges"

UNCLASSIFIED = "unclassified"  # flagged state shown in the UI; the Claude model gave no category from the list

VOCABULARY_CACHE = {"key": None, "categories": []}

def vocabulary_categories():
    """Category slugs of the Claude vocabulary file (empty when it cannot be read); re-read when the file changes."""
    path = llm_claude.settings_from_env()["vocab_path"]
    try: key = (str(path), path.stat().st_mtime_ns)
    except OSError: return []
    if VOCABULARY_CACHE["key"] != key:
        try: VOCABULARY_CACHE.update(key=key, categories=list(llm_claude.load_vocabulary(path)["categories"]))
        except Exception: VOCABULARY_CACHE.update(key=key, categories=[])
    return list(VOCABULARY_CACHE["categories"])

FAST_MODEL_CACHE = {"key": None, "model": None}
TRAINED_CATEGORY_SOURCES = {"manual", "rule"}

def training_text(row):
    return " ".join(row.get(key, "") for key in ("original_name", "pdf_title", "pdf_subject", "summary", "tokens", "tags", "ocr_text"))[:4000]

def fast_classifier():
    """The fast classifier, retrained whenever the index or the category list changes."""
    categories = tuple(read_settings()["categories"])
    try: index_version = CSV_PATH.stat().st_mtime_ns
    except OSError: index_version = 0
    key = (index_version, categories)
    if FAST_MODEL_CACHE["key"] != key:
        examples = [(training_text(row), row["category"]) for row in read_rows() if row.get("category_source") in TRAINED_CATEGORY_SOURCES and row.get("category") and row.get("location") != "duplicates"]
        FAST_MODEL_CACHE.update(key=key, model=FastClassifier(categories, examples))
    return FAST_MODEL_CACHE["model"]

def choose_category(extracted, classification, text, row=None, filename=""):
    """Return (category, source). A category the user picked by hand is never replaced automatically."""
    categories = read_settings()["categories"]
    if row and row.get("category_source") == "manual" and row.get("category"): return row["category"], "manual"
    candidate = slugify(extracted.get("category"))
    if extracted.get("controlled"):
        # The Claude vocabulary has no catch-all: a listed category wins, otherwise the document is flagged for review.
        return (candidate, "llm") if candidate in vocabulary_categories() else (UNCLASSIFIED, UNCLASSIFIED)
    if candidate in categories: return candidate, "llm"
    category, _ = fast_classifier().predict(f"{Path(filename).stem.replace('_', ' ')}\n{text}", FAST_MIN_CONFIDENCE)
    if category: return category, "fast"
    return resolved_category({}, classification, categories), "fallback"

def replace_extracted_result(row, heuristic, extracted, text, filename, keep_existing=False):
    """Replace generated fields only; the user's manual `tags` field is immutable here.

    With `keep_existing`, a run without LLM output keeps the previous summary, tags and slug
    so a fast re-scan does not throw away earlier LLM results.
    """
    keep_generated = keep_existing and not extracted and bool(row.get("summary"))
    tags = tag_values(row.get("tokens", "")) if keep_generated else combined_tags(heuristic, extracted, text)
    if not (keep_generated and heuristic["classification"] == "document"):
        row["classification"] = slugify(heuristic["classification"] if heuristic["classification"] != "document" else extracted.get("classification") or "document")
    if extracted.get("date"):  # the classification's own date drives the archived filename (update_generated_filename)
        row["date"], row["year"] = extracted["date"], extracted["date"][:4]
    categories = read_settings()["categories"]
    category, category_source = choose_category(extracted, row["classification"], text, row, filename)
    suffix = Path(filename).suffix.lower().removeprefix(".")
    rule, reasons = match_rule(filename, suffix, text)
    if rule:
        if rule.get("category") and rule["category"] in categories and category_source != "manual": category, category_source = rule["category"], "rule"
        tags = list(dict.fromkeys(tags + rule.get("tags", [])))
        row["rule_name"], row["rule_reason"] = rule.get("name") or "Unnamed rule", "; ".join(reasons)
    else:
        row["rule_name"], row["rule_reason"] = "", ""
    row["category"], row["category_source"] = category, category_source
    row["tokens"] = " ".join(tags)
    if not keep_generated:
        row["summary"] = (extracted.get("summary") or heuristic["summary"] if extracted.get("controlled") else heuristic["summary"] if heuristic["classification"] == "invoice" else extracted.get("summary") or heuristic["summary"]).strip()[:llm_claude.SUMMARY_MAX]
        row["removed_tags"] = ""
        row["slug"] = slugify(extracted.get("slug") if extracted.get("controlled") and extracted.get("slug") else "-".join(tags[:3]) or heuristic["slug"])
    return row

def update_generated_filename(row):
    """Keep an archived document's filename aligned with regenerated date and slug metadata."""
    if row.get("location") != "archive": return
    document_date = parse_any_date(row.get("date"))
    if not document_date: return
    current_path = file_path_for_row(row)
    suffix = current_path.suffix.lower() or ".pdf"
    destination = ARCHIVE_DIR / str(row.get("year") or document_date.year) / f"{document_date.isoformat()}_{row['slug']}{suffix}"
    if current_path != destination.resolve():
        destination = unique_path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(current_path), destination)
    row["stored_path"] = destination.relative_to(ARCHIVE_DIR).as_posix()

def current_extraction_method():
    """Marker of the method the configured backend uses now: the Claude model, "ollama" or "heuristic"."""
    if CLASSIFY_BACKEND == "claude": return llm_claude.settings_from_env()["model"]
    return "ollama" if CLASSIFY_BACKEND == "ollama" else "heuristic"

def classification_is_stale(row, current_version):
    """True when a document was not classified with the current classification version (rows without a version count as older)."""
    return parse_classification_version(row.get("classification_version"), 0) < current_version

def mark_extraction(row, method=None):
    """Record how and when a document's metadata was (re-)extracted. Old rows without the marker count as "old".
    Heuristic-only passes do not classify, so they leave the document's classification version alone."""
    row["extraction_method"] = method or current_extraction_method()
    if row["extraction_method"] != "heuristic": row["classification_version"] = str(read_settings()["classification_version"])
    row["extracted_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    return row

def extraction_is_current(row):
    return bool(row.get("extraction_method")) and row["extraction_method"] == current_extraction_method()

def replace_extracted_result_and_filename(row, heuristic, extracted, text, filename, keep_existing=False, method=None):
    automatic = title_is_automatic(row)  # judged on the previous date and slug
    replace_extracted_result(row, heuristic, extracted, text, filename, keep_existing)
    mark_extraction(row, method or (current_extraction_method() if extracted else "heuristic"))
    if extracted.get("controlled") and automatic: set_automatic_title(row)
    update_generated_filename(row)
    return row

# --- Claude (Haiku): the only classifier ---------------------------------------------------------------------------

LLM_PENDING, LLM_FAILED, LLM_NO_TEXT = "pending_llm", "llm_failed", "no_text"

def current_time():
    """Europe/Berlin now; tests replace this to inject the time."""
    return claude_budget.now_berlin()

def claude_budget_store(): return claude_budget.DailyBudget(CLAUDE_BUDGET_PATH)

def claude_status(now=None):
    """Window and budget state. The budget is a LOCAL ESTIMATE: the Claude CLI does not report the remaining quota."""
    now = now or current_time()
    start, end = claude_budget.window_from_env()
    limit, store = claude_budget.budget_from_env(), claude_budget_store()
    day = store.state(now)
    in_window = claude_budget.in_night_window(now, start, end)
    exhausted = day["cost_eur"] >= limit
    return {"model": llm_claude.settings_from_env()["model"], "night_start": start, "night_end": end, "in_window": in_window,
            "daily_budget_eur": limit, "spent_eur": round(day["cost_eur"], 4), "remaining_eur": round(max(0.0, limit - day["cost_eur"]), 4),
            "calls_today": day["calls"], "budget_exhausted": exhausted, "automatic_allowed": in_window and not exhausted, "estimate_only": True,
            "note": "Local estimate from token counts; the Claude CLI does not expose the real remaining quota."}

def metered_runner(prompt, cfg):
    """llm_claude.run_cli plus bookkeeping of the estimated cost in cache/claude_budget.json and one line in cache/claude_usage.jsonl."""
    llm_claude.USAGE.last = llm_claude.USAGE.detail = None
    try: result = llm_claude.run_cli(prompt, cfg)
    except Exception as error:
        claude_usage.record_call(CLAUDE_USAGE_PATH, cfg["model"], None, getattr(error, "code", "error"), current_time()); raise
    claude_usage.record_call(CLAUDE_USAGE_PATH, cfg["model"], getattr(llm_claude.USAGE, "detail", None), None, current_time())
    tokens_in, tokens_out = getattr(llm_claude.USAGE, "last", None) or (int(len(prompt) / 3.5), int(len(result) / 3.5))
    claude_budget_store().record(tokens_in, tokens_out, current_time())
    return result

def claude_extract(text, path=None, ocr_clipped=False, runner=None):
    """Metadata from the Claude CLI (Haiku); see extract_with. Claude calls are metered."""
    return extract_with(runner or metered_runner, text, path, ocr_clipped)

def extract_with(runner, text, path=None, ocr_clipped=False):
    """The one classification step for every backend: the same German prompt and parser (llm_claude.classify), only the runner differs.
    Returns {} (caller falls back to heuristics for the file name) on any failure.

    Input: the top half of page 1 from the text layer if present, otherwise the (cached) OCR `text`. `ocr_clipped` says that
    `text` already is only a top region of page 1. Pages of cached OCR text are separated by form feeds.
    """
    cfg = claude_cfg()
    try:
        vocab = llm_claude.load_vocabulary(cfg["vocab_path"])
        pages, clipped = text.split("\f") if "\f" in text else [text], ocr_clipped
        if path is not None and Path(path).suffix.lower() in extract_top.HANDLED:
            try: pages, clipped = extract_top.top_input(path) or (pages, clipped)
            except Exception: log.warning("Could not read the top of %s; using extracted text.", path)
        if path is not None and Path(path).suffix.lower() == ".pdf":
            try:
                pdf = llm_claude.pdf_input_pages(path, cfg["top_fraction"])
                if pdf and len(pdf[0].strip()) >= 20: pages, clipped = pdf, True
            except Exception: log.warning("Could not read page layout of %s; using extracted text.", path)
        result = llm_claude.classify(pages, cfg, vocab, runner=runner, first_page_clipped=clipped)
    except Exception as error:
        log.warning("Claude extraction failed (%s); falling back.", error); return {}
    llm_claude.record_proposals(os.getenv("TAG_PROPOSALS_PATH") or BASE_DIR / "cache" / "tag_proposals.json", result["rejected_tags"])
    extracted = {"controlled": True, "tags": result["tags"], "slug": result["slug"], "summary": result["summary"]}
    extracted["category"] = result["category"]  # "" means no listed category fits; choose_category then flags the document
    if result["date"]: extracted["date"] = result["date"]
    return extracted

def ollama_runner(prompt, cfg):
    """Send the shared classification prompt to the local LLM (Settings: Classification = Local LLM) and return its text. Not metered."""
    system = "Antworte ausschließlich mit einem gültigen JSON-Objekt auf Deutsch. Übernimm Tags nur aus der vorgegebenen Liste. Lasse Unsicheres weg, statt zu raten."
    payload = {"model": AI_MODEL, "stream": False, "format": "json", "options": {"temperature": 0, "num_predict": 400},
               "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    response = requests.post(f"{OLLAMA_URL.rstrip('/')}/api/chat", json=payload, timeout=AI_TIMEOUT)
    return response.json().get("message", {}).get("content", "")

def ollama_extract(text, path=None, ocr_clipped=False):
    """Optional local LLM. Same prompt, parsing and normalisation as Claude (extract_with); returns {} on any failure."""
    if len(text.strip()) < 20: return {}
    return extract_with(ollama_runner, text, path, ocr_clipped)

def classification_extractor(ocr_clipped=False):
    """The extract function for the selected backend, or None for heuristics only: (text, path) -> metadata dict."""
    if CLASSIFY_BACKEND == "ollama": return lambda text, path=None: ollama_extract(text, path, ocr_clipped=ocr_clipped)
    if CLASSIFY_BACKEND == "claude": return lambda text, path=None: claude_extract(text, path, ocr_clipped=ocr_clipped)
    return None

def automatic_claude_extract(text, path=None, ocr_clipped=False, now=None):
    """Unattended classification with the selected backend. Returns (extracted, llm_status): "" done, pending_llm queued (Claude only:
    outside the night window or daily budget reached), no_text (nothing to read; run OCR), llm_failed (the backend failed; heuristics
    name the file). With "heuristic" nothing runs and the status stays empty; the local LLM has no night window and no budget."""
    if CLASSIFY_BACKEND == "heuristic": return {}, ""
    if len(text.strip()) < 20: return {}, LLM_NO_TEXT
    if CLASSIFY_BACKEND == "claude" and not claude_status(now)["automatic_allowed"]: return {}, LLM_PENDING
    extracted = classification_extractor(ocr_clipped)(text, path)
    return (extracted, "") if extracted else ({}, LLM_FAILED)

def collapse_ws(text): return re.sub(r"\s+", " ", text).strip()

def ocr_text(path, all_pages=False):
    """OCR of the first page (or all pages). Pages are separated by a form feed so the first page stays recognisable
    in the cached text. Callers must store the result in the index (ocr_text column); OCR is never repeated needlessly."""
    if path.suffix.lower() in IMAGE_FORMATS:
        frames = ocr_image_text(path, 1000 if all_pages else 1, separator="\f").split("\f")
        return "\f".join(collapse_ws(frame) for frame in frames)[:MAX_FULL_TEXT_CHARS].strip("\f ")
    parts = []
    with fitz.open(path) as doc:
        for index in range(len(doc) if all_pages else min(len(doc), 1)):
            page = doc.load_page(index); zoom = max(1, OCR_DPI / 72); pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            parts.append(collapse_ws(pytesseract.image_to_string(image, lang=OCR_LANG)))
    return "\f".join(parts)[:MAX_FULL_TEXT_CHARS].strip("\f ")

def full_ocr_text(path): return ocr_text(path, all_pages=True)

def file_path_for_row(row):
    base = DUPLICATE_DIR if row.get("location") == "duplicates" else ARCHIVE_DIR
    return (base / row.get("stored_path", "")).resolve()

def status_after_ocr(item, text):
    """A document that waited for text becomes eligible for the night queue once OCR delivered some."""
    if item.get("llm_status") == LLM_NO_TEXT and len(text.strip()) >= 20: item["llm_status"] = LLM_PENDING

def run_full_scan(row_id):
    """Owner-triggered OCR of all pages. The text is cached; the summary is left to Claude (queued as pending_llm)."""
    FULL_SCAN_STATE[row_id] = {"state": "running", "error": ""}
    try:
        rows = read_rows(); row = next((item for item in rows if item.get("id") == row_id), None)
        if not row: raise ValueError("Document no longer exists in the index.")
        text = full_ocr_text(file_path_for_row(row))
        if not text: raise ValueError("OCR returned no text. Check the configured OCR language.")
        def apply(item):
            item.update(ocr_text=text, source="full-ocr")
            if not item.get("summary"): item["summary"] = collapse_ws(text)[:llm_claude.SUMMARY_MAX]
            status_after_ocr(item, text)
        if not mutate_row(row_id, apply): raise ValueError("Document no longer exists in the index.")
        FULL_SCAN_STATE[row_id] = {"state": "complete", "error": ""}
    except Exception as exc:
        log.exception("Full scan failed for %s", row_id)
        FULL_SCAN_STATE[row_id] = {"state": "error", "error": str(exc)}

def run_ocr(row_id, all_pages):
    """Owner-triggered OCR ("Run OCR"). The result is always stored in the index."""
    OCR_SCAN_STATE[row_id] = {"state": "running", "error": ""}
    try:
        rows = read_rows(); row = next((item for item in rows if item.get("id") == row_id), None)
        if not row: raise ValueError("Document no longer exists in the index.")
        text = ocr_text(file_path_for_row(row), all_pages=all_pages)
        if not text: raise ValueError("OCR returned no text. Check the configured OCR language.")
        def apply(item):
            item.update(ocr_text=text, source="ocr-page" if not all_pages else "full-ocr")
            status_after_ocr(item, text)
        if not mutate_row(row_id, apply): raise ValueError("Document no longer exists in the index.")
        OCR_SCAN_STATE[row_id] = {"state": "complete", "error": ""}
    except Exception as exc:
        log.exception("OCR failed for %s", row_id); OCR_SCAN_STATE[row_id] = {"state": "error", "error": str(exc)}

def run_normal_pipeline(row_id):
    """"Re-extract": classify one document with Claude (Haiku) from its cached text. Owner-triggered, any time of day."""
    NORMAL_SCAN_STATE[row_id] = {"state": "running", "error": "", "note": ""}
    try:
        notes = []
        with claude_usage.run(CLAUDE_USAGE_PATH, "manual_reextract", now=current_time()): reason = reclassify_one(row_id, allow_ocr=True, notes=notes)
        if reason: raise ValueError(reason)
        NORMAL_SCAN_STATE[row_id] = {"state": "complete", "error": "", "note": " ".join(notes)}
    except Exception as exc:
        log.exception("Re-extract failed for %s", row_id)
        NORMAL_SCAN_STATE[row_id] = {"state": "error", "error": str(exc), "note": ""}

# --- Selective re-classification with Claude (UI button "Re-classify selected") ----------------------------------

YEAR_PATTERN = re.compile(r"(?:19|20)\d{2}")
RECLASSIFY_LIST_LIMIT = 300  # rows shown in the dialog; the selection itself always covers the whole filtered set

def parse_years(value):
    """Years from a free field such as "2025, 2026" or "2025 2026"; anything that is not a four-digit year is ignored."""
    return list(dict.fromkeys(YEAR_PATTERN.findall(value if isinstance(value, str) else " ".join(map(str, value or [])))))

def reclassify_candidates(rows, settings, query="", years=(), categories=(), types=(), tokens=()):
    """Archive documents matching the same filters as the list view, newest first. Duplicate copies are never included."""
    years, categories, types = set(years), set(categories), {t.lower() for t in types}
    tokens = {canonical_tag(token, settings["tag_aliases"]) for token in tokens}
    matches = []
    for row in search_rows(rows, query):
        if row.get("location") != "archive" or row.get("is_duplicate"): continue
        if years and row.get("year") not in years: continue
        if categories and row.get("category") not in categories: continue
        if types and (Path(row.get("stored_path", "")).suffix.lower().removeprefix(".") or "unknown") not in types: continue
        if tokens and not tokens.issubset(row_tags(row, settings)): continue
        matches.append(row)
    matches.sort(key=lambda row: (row.get("year") or "unknown", row.get("date", ""), row.get("stored_path", "")), reverse=True)
    return matches

def resolve_reclassify_ids(rows, ids):
    """Requested ids that exist as archive documents (no duplicate copies), in the requested order and without repeats."""
    valid = {row["id"] for row in rows if row.get("location") == "archive" and not row.get("is_duplicate")}
    return [row_id for row_id in dict.fromkeys(str(value) for value in ids if value) if row_id in valid]

def reclassify_one(row_id, extractor=None, allow_ocr=False, notes=None, automatic=False):
    """Classify one document with Claude through the normal pipeline step. Returns "" on success, otherwise the reason it was skipped.

    Input is the cached OCR text (or the text layer / native text); OCR is never started here, except with `allow_ocr`
    (an explicit owner action) when the document has no text at all: then OCR runs once, the result is cached and a line
    is appended to `notes`. The row and the file stay untouched unless Claude returned a usable result, so a failed run keeps
    the old metadata (with `automatic`, a failure is only marked as llm_failed so the night queue does not retry it forever).
    """
    row = next((item for item in read_rows() if item.get("id") == row_id), None)
    if not row: return "not in index"
    path = file_path_for_row(row)
    if not path.is_file(): return "file missing"
    filename = Path(row["stored_path"]).name
    def fail(reason, status):
        if automatic: mutate_row(row_id, lambda item: item.update(llm_status=status))
        return reason
    text = row.get("ocr_text", "")
    if not text.strip(): text = document_content(path, ocr=False)[0]
    if len(text.strip()) < 20 and allow_ocr and path.suffix.lower() in IMAGE_FORMATS | {".pdf"}:
        RECLASSIFY_STATE["phase"] = "OCR läuft"
        fresh = ocr_text(path, all_pages=False)
        if fresh:
            text = fresh; STATUS_CACHE["payload"] = None
            mutate_row(row_id, lambda item: item.update(ocr_text=fresh, source="ocr-page"))
            RECLASSIFY_STATE["ocr_ran"] = RECLASSIFY_STATE.get("ocr_ran", 0) + 1
            if notes is not None: notes.append("The document had no stored text, so OCR ran once on its first page and the result was saved.")
            row = {**row, "ocr_text": fresh, "source": "ocr-page"}
    if len(text.strip()) < 20: return fail("no text to classify; run OCR first", LLM_NO_TEXT)
    metadata = " ".join(row.get(key, "") for key in ("pdf_title", "pdf_author", "pdf_subject", "pdf_keywords") if row.get(key))
    analysis = f"{metadata} {text}".strip()
    clipped = path.suffix.lower() == ".pdf" and row.get("source") == "ocr"  # the cache holds only the OCR'd top region of page 1
    extractor = extractor or classification_extractor(clipped)
    if extractor is None: return "classification is set to heuristics only (Settings)"
    RECLASSIFY_STATE["phase"] = "wird klassifiziert"
    with claude_usage.document(row_id, filename): extracted = extractor(analysis, path)
    if not extracted: return fail(f"{'Claude' if CLASSIFY_BACKEND == 'claude' else 'The local LLM'} gave no usable result", LLM_FAILED)
    heuristic = heuristic_extract(analysis, filename)
    def apply(item):
        replace_extracted_result_and_filename(item, heuristic, extracted, analysis, filename)
        item["llm_status"] = ""
    if not mutate_row(row_id, apply): return "not in index"
    return ""

def process_llm_queue(now=None, extractor=None, run_id=None):
    """Classify documents waiting as pending_llm, from cached text. Runs only inside the night window and stops as soon as
    the local daily budget is reached. Returns the number of documents classified."""
    if CLASSIFY_BACKEND == "heuristic" or not QUEUE_LOCK.acquire(blocking=False): return 0
    done = 0
    try:
        with claude_usage.run(CLAUDE_USAGE_PATH, "queue", run_id, now=current_time()):
            for row in [row for row in read_rows() if row.get("llm_status") == LLM_PENDING and row.get("location") == "archive" and not row.get("is_duplicate")]:
                if PIPELINE_STATE["paused"] or (CLASSIFY_BACKEND == "claude" and not claude_status(now)["automatic_allowed"]): break
                # The manual queue classifies its own documents; one that was classified meanwhile is not pending any more.
                fresh = next((item for item in read_rows() if item.get("id") == row["id"]), {})
                if row["id"] in manual_open_ids() or fresh.get("llm_status") != LLM_PENDING: continue
                # Report the document being classified like the inbox pipeline does (Processing list, first row). Only when no
                # other file is being processed, so this never overwrites another worker's state; cleared again below.
                path = str(file_path_for_row(row)); reporting = not PIPELINE_STATE["processing"]
                if reporting:
                    PIPELINE_STATE.update(processing=Path(row.get("stored_path", "")).name, processing_path=path, step="wird klassifiziert")
                    STATUS_CACHE["payload"] = None
                try:
                    if not reclassify_one(row["id"], extractor, automatic=True): done += 1
                except Exception:
                    log.exception("Queued classification failed for %s", row.get("id"))
                    mutate_row(row["id"], lambda item: item.update(llm_status=LLM_FAILED))
                finally:
                    if reporting and PIPELINE_STATE.get("processing_path") == path:
                        PIPELINE_STATE.update(processing="", processing_path="", step=""); STATUS_CACHE["payload"] = None
        if done: STATUS_CACHE["payload"] = None
    finally: QUEUE_LOCK.release()
    return done

def manual_open_ids():
    """Ids of the documents waiting or running in the manual queue. The automatic run leaves them to the manual worker."""
    with MANUAL_QUEUE_LOCK: return {item["id"] for item in MANUAL_QUEUE if item["state"] in {"waiting", "running"}}

def enqueue_manual(row_ids, rows_by_id, extractor=None, start=True):
    """Append documents to the manual queue. Never refused: while a worker runs (and is not stopping) the documents join its
    queue; otherwise a new batch starts and, with `start`, a worker thread runs it. Returns True when they joined a running worker."""
    global RECLASSIFY_WORKER
    with MANUAL_QUEUE_LOCK:
        appending = reclassify_running() and not RECLASSIFY_STATE["stop_requested"]
        if not appending:
            MANUAL_QUEUE.clear()  # finished documents of the previous batch leave the list here
            RECLASSIFY_STATE.update(state="running", current=0, total=0, ok=0, failed=[], stop_requested=False, ocr_ran=0, phase="", done=[])
        open_before = {item["id"] for item in MANUAL_QUEUE if item["state"] in {"waiting", "running"}}
        added = []
        for row_id in row_ids:
            if row_id in open_before: continue  # already waiting or running: one classification is enough
            row = rows_by_id.get(row_id)
            supported = row is not None and Path(row.get("stored_path", "")).suffix.lower() in SUPPORTED_FORMATS
            added.append({"id": row_id, "name": Path(row["stored_path"]).name if row else row_id,
                          "path": str(file_path_for_row(row)) if row else "", "state": "waiting" if supported or row is None else "unsupported"})
        MANUAL_QUEUE.extend(added)
        for item in added:
            if item["state"] == "unsupported": record_history(item["name"], item["path"], "nicht unterstützt", item["id"], "manual")
        RECLASSIFY_STATE["total"] += sum(1 for item in added if item["state"] == "waiting")
        if start and not appending:
            RECLASSIFY_WORKER = threading.Thread(target=process_manual_queue, args=(extractor,), daemon=True)
            RECLASSIFY_WORKER.start()
    return appending

def process_manual_queue(extractor=None):
    """The manual worker: classifies the manual queue in order with Claude, at any time of day. The night window and the daily
    budget apply to the automatic run only. Ends when the queue is empty or a stop was requested. A worker replaced after a stop
    exits without touching the state, so only the owner of RECLASSIFY_WORKER reports progress."""
    global RECLASSIFY_WORKER
    me = threading.current_thread()
    with MANUAL_QUEUE_LOCK:
        if RECLASSIFY_WORKER is not me:
            if RECLASSIFY_WORKER is not None and RECLASSIFY_WORKER.is_alive(): return  # another worker owns the queue
            RECLASSIFY_WORKER = me  # called directly (run_reclassify, tests): this thread takes the queue
    try:
        with claude_usage.run(CLAUDE_USAGE_PATH, "manual_reclassify", now=current_time()):
            while True:
                with MANUAL_QUEUE_LOCK:
                    if RECLASSIFY_WORKER is not me: return
                    if RECLASSIFY_STATE["stop_requested"]:
                        MANUAL_QUEUE[:] = [entry for entry in MANUAL_QUEUE if entry["state"] != "waiting"]
                        RECLASSIFY_STATE["state"] = "cancelled"; return
                    item = next((entry for entry in MANUAL_QUEUE if entry["state"] == "waiting"), None)
                    if item is None:
                        RECLASSIFY_STATE["state"] = "complete"; return
                    item["state"] = "running"; RECLASSIFY_STATE["phase"] = ""
                try: reason = reclassify_one(item["id"], extractor, allow_ocr=True)
                except Exception as exc:
                    log.exception("Re-classification failed for %s", item["id"]); reason = str(exc) or exc.__class__.__name__
                with MANUAL_QUEUE_LOCK:
                    if RECLASSIFY_WORKER is not me: return
                    if reason:
                        item["state"] = "failed"; RECLASSIFY_STATE["failed"].append({"id": item["id"], "reason": reason})
                        record_history(item["name"], item["path"], "Fehler", item["id"], "manual", reason)
                    else:
                        MANUAL_QUEUE[:] = [entry for entry in MANUAL_QUEUE if entry is not item]  # classified: leaves the list
                        RECLASSIFY_STATE["ok"] += 1
                        record_history(item["name"], item["path"], "erledigt", item["id"], "manual")
                    RECLASSIFY_STATE["done"].append("fehlgeschlagen" if reason else "fertig")
                    RECLASSIFY_STATE["current"] += 1; RECLASSIFY_STATE["phase"] = ""
                STATUS_CACHE["payload"] = None
    except Exception as exc:
        log.exception("Re-classification failed")
        with MANUAL_QUEUE_LOCK:
            if RECLASSIFY_WORKER is me: RECLASSIFY_STATE.update(state="error", failed=RECLASSIFY_STATE["failed"] + [{"id": "", "reason": str(exc)}])
    finally:
        with MANUAL_QUEUE_LOCK:
            if RECLASSIFY_WORKER is me:
                # Any exit that did not set a final state (BaseException, early return) must not leave "running" behind.
                if RECLASSIFY_STATE["state"] == "running":
                    RECLASSIFY_STATE.update(state="error", failed=RECLASSIFY_STATE["failed"] + [{"id": "", "reason": "re-classification ended unexpectedly"}])
                MANUAL_QUEUE[:] = [entry for entry in MANUAL_QUEUE if entry["state"] in {"failed", "unsupported"}]
                RECLASSIFY_STATE.update(phase="", stop_requested=False)
                RECLASSIFY_WORKER = None
        STATUS_CACHE["payload"] = None

def run_reclassify(row_ids, extractor=None):
    """Queue documents and work the manual queue on this thread (direct calls and tests; requests start a worker thread instead)."""
    enqueue_manual(row_ids, {row["id"]: row for row in read_rows()}, extractor, start=False)
    process_manual_queue(extractor)

def run_bulk_rescan(row_ids):
    RESCAN_STATE.update(state="running", current=0, total=len(row_ids), processing="", error="")
    try:
        for row_id in row_ids:
            if RESCAN_STATE["stop_requested"]:
                RESCAN_STATE.update(state="cancelled", processing="")
                return
            while PIPELINE_STATE["paused"] and not RESCAN_STATE["stop_requested"]:
                RESCAN_STATE["processing"] = ""
                time.sleep(.2)
            if RESCAN_STATE["stop_requested"]:
                RESCAN_STATE.update(state="cancelled", processing="")
                return
            rows = read_rows(); row = next((item for item in rows if item.get("id") == row_id), None)
            if not row:
                RESCAN_STATE["current"] += 1; continue
            path = file_path_for_row(row)
            RESCAN_STATE["processing"] = path.name
            try:
                if path.suffix.lower() == ".pdf":
                    text = ocr_text(path, all_pages=False)
                    if not text: raise ValueError("OCR returned no text.")
                    with fitz.open(path) as doc: metadata_fields = extract_pdf_metadata(doc)
                    source = "quick-ocr"
                else:
                    text, source, metadata_fields, _ = document_content(path)
                metadata = " ".join(metadata_fields[key] for key in ("pdf_title", "pdf_author", "pdf_subject", "pdf_keywords") if metadata_fields.get(key))
                analysis = f"{metadata} {text}".strip()
                heuristic, extracted = heuristic_extract(analysis, path.name), {}  # Re-Scan runs OCR and heuristics only; Claude runs via "Re-classify selected"
                def apply_extraction(item):
                    replace_extracted_result_and_filename(item, heuristic, extracted, analysis, path.name, keep_existing=True, method="heuristic")
                    item["ocr_text"] = text; item["source"] = source
                    status_after_ocr(item, text)
                if not mutate_row(row_id, apply_extraction): raise ValueError("Document no longer exists in the index.")
            except Exception as exc:
                log.exception("Bulk rescan failed for %s", row_id)
                RESCAN_STATE["error"] = f"{path.name}: {exc}"
            finally:
                RESCAN_STATE["current"] += 1
        RESCAN_STATE.update(state="complete", processing="")
    except Exception as exc:
        log.exception("Bulk rescan failed"); RESCAN_STATE.update(state="error", processing="", error=str(exc))

def find_original(rows, file_hash):
    return next((row for row in rows if row.get("file_hash") == file_hash and row.get("location") != "duplicates"), None)

def store_duplicate(path, file_hash, rows, original):
    """Move an identical copy aside and index it; the caller must hold CSV_LOCK with freshly read rows."""
    destination = unique_path(DUPLICATE_DIR / path.name); shutil.move(str(path), destination)
    rows.append({**original, "id": f"{file_hash[:12]}-{int(time.time() * 1000)}", "original_name": path.name, "stored_path": destination.relative_to(DUPLICATE_DIR).as_posix(), "location": "duplicates", "is_duplicate": "1", "duplicate_of": original.get("id", ""), "created_at": datetime.now(UTC).isoformat(timespec="seconds")})
    write_rows(rows); log.info("Stored duplicate %s", destination)

def plausible_year(value):
    return bool(re.fullmatch(r"\d{4}", str(value))) and 1900 <= int(value) <= date.today().year + 1

def process_file(path, adopt=False):
    """Archive an inbox file. With `adopt`, index an unindexed file already inside a year folder, keeping its place and name."""
    file_hash = sha256_file(path)
    with CSV_LOCK:
        rows = read_rows(); original = find_original(rows, file_hash)
        if original: store_duplicate(path, file_hash, rows, original); return
    now = current_time()
    PIPELINE_STATE["step"] = "OCR läuft" if OCR_AUTO and path.suffix.lower() in IMAGE_FORMATS | {".pdf"} else ""
    text, source, pdf_metadata, pdf_date, ocr_part = document_content_ex(path, ocr=OCR_AUTO)
    metadata_text = " ".join(pdf_metadata[key] for key in ("pdf_title", "pdf_author", "pdf_subject", "pdf_keywords") if pdf_metadata.get(key))
    analysis_text = f"{metadata_text} {text}".strip()
    heuristics = heuristic_extract(analysis_text, path.name)
    PIPELINE_STATE["step"] = "wird klassifiziert"
    with claude_usage.document(file_hash[:16], path.name):
        ai, llm_status = automatic_claude_extract(analysis_text, path, ocr_clipped=path.suffix.lower() == ".pdf" and source == "ocr", now=now)
    final_date = parse_any_date(ai.get("date")) or parse_text_date(analysis_text) or pdf_date or datetime.fromtimestamp(path.stat().st_mtime).date()
    classification = slugify(ai.get("classification") or heuristics["classification"])
    inferred = combined_tags(heuristics, ai, analysis_text)
    categories = read_settings()["categories"]
    category, category_source = choose_category(ai, classification, analysis_text, filename=path.name)
    rule, reasons = match_rule(path.name, path.suffix.lower().removeprefix("."), analysis_text)
    rule_name, rule_reason = "", ""
    if rule:
        if rule.get("category") and rule["category"] in categories: category, category_source = rule["category"], "rule"
        inferred = list(dict.fromkeys(inferred + rule.get("tags", [])))
        rule_name, rule_reason = rule.get("name") or "Unnamed rule", "; ".join(reasons)
    slug = slugify(ai["slug"] if ai.get("controlled") and ai.get("slug") else "-".join(inferred[:3]) or heuristics["slug"] or classification)
    row = {"id": file_hash[:16], "file_hash": file_hash, "original_name": path.name, "location": "archive", "date": final_date.isoformat(), "year": str(final_date.year), "slug": slug, "classification": classification, "category": category, "category_source": category_source, "rule_name": rule_name, "rule_reason": rule_reason, "summary": (ai.get("summary") or heuristics["summary"] or text[:220] if ai.get("controlled") else heuristics["summary"] if heuristics["classification"] == "invoice" else ai.get("summary") or heuristics["summary"] or text[:220]).strip()[:llm_claude.SUMMARY_MAX], "tokens": " ".join(inferred), "removed_tags": "", "tags": "", "is_duplicate": "", "duplicate_of": "", **pdf_metadata, "ocr_text": ocr_part, "llm_status": llm_status, "source": source, "created_at": datetime.now(UTC).isoformat(timespec="seconds")}
    mark_extraction(row, current_extraction_method() if ai else "heuristic")
    # Extraction can take a while; re-read the index under the lock so edits made meanwhile are kept.
    with CSV_LOCK:
        rows = read_rows(); original = find_original(rows, file_hash)
        if original: store_duplicate(path, file_hash, rows, original); return
        if adopt and plausible_year(path.parent.name):
            # The year folder the user chose wins over a date guessed from the content or file time.
            if final_date.year != int(path.parent.name):
                final_date = valid_date(path.parent.name, final_date.month, final_date.day) or date(int(path.parent.name), 1, 1)
                row.update(date=final_date.isoformat(), year=path.parent.name)
            stale_prefix = re.match(r"(\d{4})-\d\d-\d\d_", path.name)
            destination = path if not stale_prefix or plausible_year(stale_prefix.group(1)) else unique_path(path.parent / f"{final_date.isoformat()}_{slug}{path.suffix.lower()}")
        else:
            generated_name = f"{final_date.isoformat()}_{slug}{path.suffix.lower()}"
            destination = unique_path(ARCHIVE_DIR / str(final_date.year) / generated_name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination != path: shutil.move(str(path), destination)
        if ai.get("controlled"): set_automatic_title(row)
        rows.append({**row, "stored_path": destination.relative_to(ARCHIVE_DIR).as_posix()})
        write_rows(rows)
    log.info("%s %s", "Indexed unindexed archive file" if adopt else "Archived", destination)
    return row["id"]

def promote_orphaned_duplicates(rows):
    """Turn the oldest copy of each duplicate group whose original is gone into the new archived original."""
    ids = {row.get("id") for row in rows}; groups = {}
    for row in rows:
        if row.get("is_duplicate") and row.get("duplicate_of") and row.get("duplicate_of") not in ids:
            groups.setdefault(row["duplicate_of"], []).append(row)
    changed = False
    for old_original_id, copies in groups.items():
        promoted = min(copies, key=lambda item: item.get("created_at", ""))
        current_path = file_path_for_row(promoted)
        if not current_path.is_file():
            log.warning("Cannot promote missing duplicate: %s", current_path)
            continue
        year = str(promoted.get("year", "")).strip()
        if not re.fullmatch(r"\d{4}", year):
            parsed_date = parse_any_date(promoted.get("date"))
            year = str(parsed_date.year if parsed_date else datetime.now(UTC).year)
        destination = unique_path(ARCHIVE_DIR / year / current_path.name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(current_path), destination)
        promoted.update(year=year, location="archive", stored_path=destination.relative_to(ARCHIVE_DIR).as_posix(), is_duplicate="", duplicate_of="")
        for item in copies:
            if item is not promoted: item["duplicate_of"] = promoted["id"]
        changed = True
        log.info("Promoted duplicate %s to original (previous original %s no longer indexed)", destination, old_original_id)
    return changed

DUPLICATE_HASH_CACHE = {}
ARCHIVE_HASH_CACHE = {}
ADOPT_FAILED = set()

def unindexed_archive_files(rows):
    """Supported files inside year folders that no index row points to (moved by hand, restored by a sync tool, or lost)."""
    indexed = {row.get("stored_path") for row in rows if row.get("location") != "duplicates"}
    if not ARCHIVE_DIR.is_dir(): return []
    return sorted(path for folder in ARCHIVE_DIR.iterdir() if folder.is_dir() and re.fullmatch(r"\d{4}", folder.name)
                  for path in folder.iterdir()
                  if path.is_file() and not path.name.startswith((".", "~$")) and path.suffix.lower() in SUPPORTED_FORMATS and path.relative_to(ARCHIVE_DIR).as_posix() not in indexed)

def cached_hash(path, cache):
    stat = path.stat(); key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in cache: cache[key] = sha256_file(path)
    return cache[key]

def repair_implausible_date(row):
    """Fix a date such as 7519-12-28 (a misread reference number) using the row's year folder; keep day and month,
    and replace the matching date prefix in the filename. Returns True when the row changed."""
    if not row.get("date") or parse_any_date(row.get("date")) or not plausible_year(row.get("year")): return False
    old = row.get("date") or ""
    row["date"] = (valid_date(row["year"], old[5:7], old[8:10]) or date(int(row["year"]), 1, 1)).isoformat()
    path = file_path_for_row(row)
    stale_prefix = re.match(r"(\d{4})-\d\d-\d\d_", path.name)
    if path.is_file() and stale_prefix and not plausible_year(stale_prefix.group(1)):
        renamed = unique_path(path.parent / (row["date"] + path.name[10:])); shutil.move(str(path), renamed)
        row["stored_path"] = renamed.relative_to(ARCHIVE_DIR).as_posix()
    log.info("Repaired implausible date %s -> %s for %s", old, row["date"], row.get("stored_path"))
    return True

def relink_missing_archive_rows(rows):
    """Point archive rows whose file was moved or renamed by hand at the unindexed archive file with the same hash."""
    missing = [row for row in rows if row.get("location") != "duplicates" and not file_path_for_row(row).is_file()]
    if not missing: return False
    by_hash = {}
    for path in unindexed_archive_files(rows):
        try: by_hash.setdefault(cached_hash(path, ARCHIVE_HASH_CACHE), []).append(path)
        except OSError: continue
    changed = False
    for row in missing:
        candidates = by_hash.get(row.get("file_hash"))
        if not candidates: continue
        path = candidates.pop(0)
        log.info("Relinked moved document %s: %s -> %s", row.get("id"), row.get("stored_path"), path.relative_to(ARCHIVE_DIR))
        row["stored_path"] = path.relative_to(ARCHIVE_DIR).as_posix(); changed = True
        if plausible_year(path.parent.name):
            row["year"] = path.parent.name; repair_implausible_date(row)
    return changed

def remove_empty_implausible_year_folders():
    for folder in ARCHIVE_DIR.iterdir() if ARCHIVE_DIR.is_dir() else []:
        if folder.is_dir() and re.fullmatch(r"\d{4}", folder.name) and not plausible_year(folder.name) and not any(folder.iterdir()):
            try: folder.rmdir(); log.info("Removed empty archive folder %s", folder)
            except OSError: pass

def adopt_unindexed_archive_files():
    for path in unindexed_archive_files(read_rows()):
        if PIPELINE_STATE["paused"]: return
        try: key = (str(path), path.stat().st_size, path.stat().st_mtime_ns)
        except OSError: continue
        if key in ADOPT_FAILED: continue
        PIPELINE_STATE.update(processing=path.name, processing_path=str(path), step="")
        try:
            process_file(path, adopt=True); PIPELINE_STATE["processed"] += 1
        except Exception as exc:
            ADOPT_FAILED.add(key); PIPELINE_STATE["last_error"] = f"{path.name}: {exc}"
            log.exception("Could not index archive file %s", path)
        finally:
            PIPELINE_STATE.update(processing="", processing_path="", step="")

def relink_missing_duplicates(rows):
    """Point duplicate rows whose file was renamed or moved inside DUPLICATE_DIR at the file with the same hash."""
    missing = [row for row in rows if row.get("location") == "duplicates" and not file_path_for_row(row).is_file()]
    if not missing or not DUPLICATE_DIR.is_dir(): return False
    claimed = {row.get("stored_path") for row in rows if row.get("location") == "duplicates"}
    by_hash, share_has_files = {}, False
    for path in sorted(DUPLICATE_DIR.iterdir()):
        if not path.is_file(): continue
        share_has_files = True
        if path.name in claimed: continue
        stat = path.stat(); key = (path.name, stat.st_size, stat.st_mtime_ns)
        if key not in DUPLICATE_HASH_CACHE:
            try: DUPLICATE_HASH_CACHE[key] = sha256_file(path)
            except OSError: continue
        by_hash.setdefault(DUPLICATE_HASH_CACHE[key], []).append(path)
    changed, dead = False, set()
    originals = {row.get("id"): row for row in rows if row.get("location") != "duplicates"}
    for row in missing:
        candidates = by_hash.get(row.get("file_hash"))
        if candidates:
            path = candidates.pop(0)
            log.info("Relinked duplicate %s: %s -> %s", row.get("id"), row.get("stored_path"), path.name)
            row["stored_path"] = path.name; changed = True
            continue
        original = originals.get(row.get("duplicate_of"))
        # Only forget the copy when its identical original is verifiably present, so an unmounted share never drops rows.
        if original and original.get("file_hash") == row.get("file_hash") and file_path_for_row(original).is_file() and share_has_files:
            log.info("Removed index entry of vanished duplicate %s (%s); original %s remains", row.get("id"), row.get("stored_path"), original.get("stored_path"))
            dead.add(id(row))
        else:
            log.warning("Duplicate file is missing: %s", file_path_for_row(row))
    if dead:
        rows[:] = [row for row in rows if id(row) not in dead]; changed = True
    return changed

@index_transaction
def reconcile_archive_locations():
    """Move indexed documents into the year directory recorded in the index."""
    rows = read_rows(); changed = relink_missing_duplicates(rows)
    changed = relink_missing_archive_rows(rows) or changed
    changed = promote_orphaned_duplicates(rows) or changed
    for row in rows:
        if row.get("location") == "duplicates":
            continue
        if not row.get("location"):
            row["location"] = "archive"
            changed = True
        current_path = file_path_for_row(row)
        if not current_path.is_file():
            log.warning("Indexed document is missing: %s", current_path)
            continue
        year = str(row.get("year", "")).strip()
        if not re.fullmatch(r"\d{4}", year):
            parsed_date = parse_any_date(row.get("date"))
            if not parsed_date:
                log.warning("Cannot determine archive year for %s", current_path)
                continue
            year = str(parsed_date.year)
            row["year"] = year
        if repair_implausible_date(row):
            current_path = file_path_for_row(row); changed = True
        destination = ARCHIVE_DIR / year / current_path.name
        if current_path != destination.resolve():
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination = unique_path(destination)
            shutil.move(str(current_path), destination)
            row["stored_path"] = destination.relative_to(ARCHIVE_DIR).as_posix()
            changed = True
            log.info("Reconciled archive location: %s", destination)
    if changed:
        write_rows(rows)
    return changed

IWORK_ENTRIES = {"Index", "index.xml", "index.xml.gz", "index.apxl", "index.apxl.gz", "Index.zip"}

def iwork_bundle_problem(directory):
    """Why an iWork package folder cannot be archived (short English reason), or None when pack_iwork_bundle will accept it."""
    try: files = [item for item in directory.rglob("*") if item.is_file()]
    except OSError: return "package folder could not be read"
    if not files: return "empty iWork package folder"
    tops = {item.relative_to(directory).parts[0] for item in files}
    if not tops & IWORK_ENTRIES: return "unsupported iWork package layout: no Index.zip, Index folder or index.xml"
    if not tops & (IWORK_ENTRIES - {"Index.zip"}) and (reason := formats.iwork_index_problem(directory / "Index.zip")): return f"unsupported iWork package: {reason}"
    return None

def pack_iwork_bundle(directory):
    """Replace a macOS iWork package folder with the equivalent single-file (zip) document Pages/Keynote/Numbers open."""
    if iwork_bundle_problem(directory): return None
    files = [item for item in directory.rglob("*") if item.is_file()]
    temp_path = directory.with_name(f".{directory.name}.{secrets.token_hex(4)}.packing")
    with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in files: archive.write(item, item.relative_to(directory).as_posix())
    with zipfile.ZipFile(temp_path) as archive:
        if archive.testzip() is not None or len(archive.namelist()) != len(files): temp_path.unlink(); raise OSError(f"Could not pack {directory}")
    shutil.rmtree(directory); temp_path.rename(directory)
    log.info("Packed iWork package folder into a single file: %s", directory)
    return directory

def incoming_files(pack=True):
    """(files, unsupported names) in the inbox. iWork package folders count as one document and are never descended into;
    with `pack` they are converted to single files so the pipeline can archive them."""
    files, unsupported = [], []
    if not INCOMING_DIR.is_dir(): return files, unsupported
    managed = [directory.resolve() for directory in (ARCHIVE_DIR, ERROR_DIR, DUPLICATE_DIR, TRASH_DIR)]
    for root, directories, names in os.walk(INCOMING_DIR):
        root_path = Path(root)
        kept = []
        for name in directories:
            path = root_path / name
            if name.startswith(".") or any(is_within(directory, path) for directory in managed): continue
            if path.suffix.lower() in IWORK_FORMATS:
                # Exactly what the scan will do, so the status view never shows a folder as waiting that the scan skips.
                if reason := iwork_bundle_problem(path): unsupported.append(f"{path}\t{reason}")
                elif not pack: files.append(path)
                else:
                    try: packed = pack_iwork_bundle(path)
                    except OSError as exc: log.warning("Could not pack iWork package %s: %s", path, exc); packed = None
                    if packed: files.append(packed)
                    else: unsupported.append(f"{path}\tiWork package folder could not be packed")
                continue
            kept.append(name)
        directories[:] = kept if RECURSIVE_SCAN else []
        for name in names:
            if name.startswith(".") or name.startswith("~$"): continue
            path = root_path / name
            (files if path.suffix.lower() in SUPPORTED_FORMATS else unsupported).append(path if path.suffix.lower() in SUPPORTED_FORMATS else str(path))
    return files, sorted(unsupported)

def has_text_layer(path):
    """Whether the file already has text without OCR. Cached per file size and time, because status polls call this often."""
    try: stat = path.stat()
    except OSError: return False
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in TEXT_LAYER_CACHE:
        if len(TEXT_LAYER_CACHE) > 2000: TEXT_LAYER_CACHE.clear()
        try: text = document_content(path, ocr=False)[0]
        except Exception: text = ""
        TEXT_LAYER_CACHE[key] = len(text.strip()) >= 20
    return TEXT_LAYER_CACHE[key]

def needs_ocr(path, row=None):
    """Images and PDFs without readable text wait for OCR. A stored OCR text (row) counts as text."""
    if path.suffix.lower() not in IMAGE_FORMATS | {".pdf"}: return False
    if row is not None and len(row.get("ocr_text", "").strip()) >= 20: return False
    return not has_text_layer(path)

def record_history(name, path, status, row_id="", list_name="automatic", stage=""):
    """Append a finished, failed or unsupported document to the footer table's history (bounded, newest last)."""
    with HISTORY_LOCK:
        PIPELINE_HISTORY.append({"id": row_id or "", "name": name, "path": str(path), "stage": stage, "list": list_name, "status": status,
                                 "recorded_at": datetime.now(UTC).isoformat(timespec="seconds")})
        del PIPELINE_HISTORY[:-PIPELINE_HISTORY_MAX]

def manual_backlog(rows):
    """Manual list of the Processing view: the running document first, then the waiting ones in request order, then the ones
    that failed or are unsupported."""
    rows_by_id = {row["id"]: row for row in rows}
    with MANUAL_QUEUE_LOCK: items = [dict(item) for item in MANUAL_QUEUE]
    rank = {"running": 0, "waiting": 1, "failed": 2, "unsupported": 3}
    out = []
    for item in sorted(items, key=lambda entry: rank[entry["state"]]):
        row = rows_by_id.get(item["id"])
        ocr = row is not None and needs_ocr(file_path_for_row(row), row)
        if item["state"] == "running": stage = RECLASSIFY_STATE.get("phase") or ("OCR läuft" if ocr else "wird klassifiziert")
        elif item["state"] == "waiting": stage = "wartet auf OCR" if ocr else "wartet auf Klassifizierung"
        else: stage = "fehlgeschlagen" if item["state"] == "failed" else "nicht unterstützt"
        status = {"running": "manuell", "waiting": "manuell", "failed": "Fehler", "unsupported": "nicht unterstützt"}[item["state"]]
        out.append({"id": item["id"], "name": item["name"], "path": item["path"], "stage": stage, "list": "manual", "status": status})
    return out

def automatic_backlog(incoming, rows, seen):
    """Automatic list of the Processing view: the file being processed, incoming files, the re-scan queue and archive documents
    waiting for the night run. `seen` holds the paths the manual list already shows."""
    out, seen = [], set(seen)
    def add(name, path, stage, row_id=""):
        if path in seen: return
        seen.add(path); out.append({"id": row_id, "name": name, "path": path, "stage": stage, "list": "automatic", "status": "automatisch"})
    if PIPELINE_STATE["processing"]:
        add(PIPELINE_STATE["processing"], PIPELINE_STATE.get("processing_path") or PIPELINE_STATE["processing"],
            "OCR läuft" if PIPELINE_STATE.get("step") == "OCR läuft" else "wird klassifiziert")
    for path in sorted(incoming, key=safe_mtime):
        add(path.name, str(path), "wartet auf OCR" if needs_ocr(path) else "wartet auf Klassifizierung")
    scan_queue, scan_paths = RESCAN_STATE.get("queue", []), RESCAN_STATE.get("queue_paths", [])
    if RESCAN_STATE["state"] in {"queued", "running"}:
        ids_by_path = {str(file_path_for_row(row)): row["id"] for row in rows if row.get("stored_path")}  # re-scanned archive documents are clickable
        for i in range(RESCAN_STATE["current"], len(scan_queue)):
            path = scan_paths[i] if i < len(scan_paths) else scan_queue[i]
            add(scan_queue[i], path, "OCR läuft" if i == RESCAN_STATE["current"] and RESCAN_STATE["processing"] else "wartet auf OCR", ids_by_path.get(path, ""))
    for row in rows:
        if row.get("llm_status") == LLM_PENDING and row.get("location") == "archive" and not row.get("is_duplicate"):
            add(Path(row.get("stored_path", "")).name, str(file_path_for_row(row)), "wartet auf Klassifizierung", row["id"])
    return out

def added_at(item, rows_by_id):
    """When the document was added, as UTC ISO time for the "hinzugefügt am" column. An archived document uses its
    stored created_at; an inbox or unsupported file has no stored time yet, so its file time (mtime) is the closest
    proxy; a history entry whose file has moved on (e.g. to the error folder) uses the time it was recorded."""
    row = rows_by_id.get(item.get("id") or "")
    if row and row.get("created_at"): return row["created_at"]
    try: return datetime.fromtimestamp(Path(item["path"]).stat().st_mtime, UTC).isoformat(timespec="seconds")
    except OSError: return item.get("recorded_at", "")

def pipeline_table(backlog, unsupported, rows=()):
    """Rows of the footer table: the backlog (manuell, automatisch), the unsupported files, then the history newest first.
    A path is listed once; the current state wins over the history entry for the same file. Each row carries added_at."""
    rows_by_id = {row["id"]: row for row in rows}
    table = [dict(item) for item in backlog]
    for entry in unsupported:
        path, _, reason = str(entry).partition("\t")
        table.append({"id": "", "name": Path(path).name, "path": path, "stage": reason, "list": "unsupported", "status": "nicht unterstützt"})
    seen = {item["path"] for item in table}
    with HISTORY_LOCK: history = list(PIPELINE_HISTORY)
    for item in reversed(history):
        if item["path"] in seen: continue
        seen.add(item["path"]); table.append(dict(item))
    for item in table: item["added_at"] = added_at(item, rows_by_id)
    return table

def safe_mtime(path):
    try: return path.stat().st_mtime
    except OSError: return 0

def scan_incoming():
    if not SCAN_LOCK.acquire(blocking=False):
        return
    try:
        with claude_usage.run(CLAUDE_USAGE_PATH, "auto", now=current_time()) as scan_run: scan_incoming_locked(scan_run)
    finally:
        SCAN_LOCK.release()

def scan_incoming_locked(scan_run):
    """One scan pass (the caller holds SCAN_LOCK); Claude calls of this pass share the id of `scan_run`."""
    reconcile_archive_locations()
    incoming, skipped = incoming_files()
    candidates = sorted(incoming, key=safe_mtime)
    # Files of other types are left in place; surface them so they don't look like they were silently lost.
    if skipped: log.warning("Skipping %d unsupported file(s) in the incoming folder: %s", len(skipped), ", ".join(skipped[:10]))
    PIPELINE_STATE["unsupported"] = skipped
    for path in candidates:
        if PIPELINE_STATE["paused"]:
            break
        if not path.is_file() or not is_stable(path):
            continue
        PIPELINE_STATE.update(processing=path.name, processing_path=str(path), step="")
        try:
            row_id = process_file(path)
            PIPELINE_STATE["processed"] += 1
            record_history(path.name, path, "erledigt", row_id or "")
        except Exception as exc:
            PIPELINE_STATE["last_error"] = f"{path.name}: {exc}"
            log.exception("Could not process %s", path)
            record_history(path.name, path, "Fehler", stage=str(exc))
            move_to_side_dir(path, ERROR_DIR)
        finally:
            PIPELINE_STATE.update(processing="", processing_path="", step="")
    if not PIPELINE_STATE["paused"]: adopt_unindexed_archive_files(); remove_empty_implausible_year_folders()
    if not PIPELINE_STATE["paused"]: process_llm_queue(run_id=scan_run.run_id)
    PIPELINE_STATE["last_scan"] = datetime.now().isoformat(timespec="seconds")
    STATUS_CACHE["payload"] = None

def due_for_background_scan():
    schedule = read_settings()["schedule"]
    if schedule["mode"] == "daily":
        now = datetime.now(); key = f"{now.date().isoformat()}-{now.strftime('%H:%M')}"
        SCHEDULE_STATE["daily_runs"] = {value for value in SCHEDULE_STATE["daily_runs"] if value.startswith(now.date().isoformat())}
        if now.strftime("%H:%M") in schedule["daily_times"] and key not in SCHEDULE_STATE["daily_runs"]:
            SCHEDULE_STATE["daily_runs"].add(key); return True
        return False
    now = time.monotonic()
    if now - SCHEDULE_STATE["last_interval"] >= schedule["interval_minutes"] * 60:
        SCHEDULE_STATE["last_interval"] = now; return True
    return False

def scan_loop():
    while True:
        try:
            if not PIPELINE_STATE["paused"] and due_for_background_scan(): scan_incoming()
            elif not PIPELINE_STATE["paused"] and time.monotonic() - SCHEDULE_STATE.get("last_queue", 0.0) >= 60:
                SCHEDULE_STATE["last_queue"] = time.monotonic(); process_llm_queue()  # a daily-times schedule must not delay the night queue
        except Exception: log.exception("Scanner failed")
        time.sleep(15)

def start_worker():
    global WORKER_STARTED
    if not WORKER_STARTED:
        WORKER_STARTED = True
        threading.Thread(target=scan_loop, daemon=True).start()
        threading.Thread(target=search_loop, daemon=True).start()

def full_text_for_row(row):
    """Complete readable text of an archived document for the search index (OCRs only scans without a text layer)."""
    path = file_path_for_row(row)
    if not path.is_file(): return row.get("ocr_text", "")
    if path.suffix.lower() == ".pdf":
        with fitz.open(path) as document:
            pages = range(min(len(document), SEARCH_MAX_PAGES))
            text = "\n\n".join(document.load_page(index).get_text("text") for index in pages)
            if len(text.strip()) < OCR_TRIGGER_CHARS * max(1, min(len(pages), SEARCH_OCR_PAGES)):
                saved = row.get("ocr_text", "").replace("\f", "\n\n")  # cached OCR only; the search index never starts OCR itself
                if len(saved.strip()) > len(text.strip()): return saved
    else:
        text = read_document_text(path, ocr=False)[0] or row.get("ocr_text", "").replace("\f", "\n\n")
    return text[:SEARCH_MAX_CHARS]

def search_description(row):
    name = Path(row.get("stored_path", "")).name
    if row.get("display_title"): name = f"{row['display_title']} {name}"
    return name, sorted(row_tags(row))

SEARCH = SearchIndex(SEARCH_DB_PATH, full_text_for_row, OLLAMA_URL, EMBED_MODEL, enabled=AI_MODE != "heuristic" and bool(EMBED_MODEL))

def search_loop():
    """Keep the search index in sync with the archive, at low CPU priority so the UI and pipeline stay responsive."""
    try: os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 15)
    except (AttributeError, OSError): pass
    time.sleep(10)
    while True:
        SEARCH.ollama_url, SEARCH.model, SEARCH.enabled = OLLAMA_URL.rstrip("/"), EMBED_MODEL, AI_MODE != "heuristic" and bool(EMBED_MODEL)
        try:
            SEARCH.state["state"] = "indexing"
            changed = SEARCH.sync([row for row in read_rows() if row.get("location") == "archive"], search_description)
            if changed: log.info("Search index updated for %s document(s)", changed)
            SEARCH.state["state"] = "idle"
        except Exception as error:
            log.exception("Search indexing failed")
            SEARCH.state.update(state="error", error=str(error))
        time.sleep(60)

def search_rows(rows, query):
    terms = query.lower().split()
    if not terms: return list(rows)
    matches = []
    for row in rows:
        text = " ".join(row.get(key, "") for key in FIELDNAMES).lower()
        if all(term in text for term in terms): matches.append(row)
    return matches

def external_api_authorized():
    """Require a configured bearer token for integrations outside the DOGGS UI."""
    authorization = request.headers.get("Authorization", "")
    return bool(EXTERNAL_API_TOKEN) and authorization == f"Bearer {EXTERNAL_API_TOKEN}"

def smb_url_for_row(row):
    share_url = read_settings()["external_api"]["smb_share_url"]
    if not share_url or row.get("location") != "archive": return ""
    return urljoin(share_url + "/", quote(row.get("stored_path", ""), safe="/"))

def document_web_urls(row):
    """Absolute links on the host that served the request: the document opened in the DOGGS web UI, and the existing /preview route."""
    base, row_id = request.host_url.rstrip("/"), quote(row.get("id", ""), safe="")
    years = quote(str(row.get("year", "")), safe="")
    return {"view_url": f"{base}/?years={years}&document={row_id}", "preview_url": f"{base}/preview?id={row_id}"}

def external_document(row):
    """Return the intentionally limited document representation for external LLMs."""
    return {"id": row.get("id", ""), "name": Path(row.get("stored_path", "")).name, "date": row.get("date", ""), "year": row.get("year", ""), "category": row.get("category", ""), "classification": row.get("classification", ""), "tags": document_tags(row), "summary": row.get("summary", ""), "smb_url": smb_url_for_row(row), **document_web_urls(row)}

def duplicate_group_id(row):
    return (row.get("is_duplicate") and row.get("duplicate_of")) or row.get("id")

def duplicate_counts_by_original(rows):
    """Map each duplicate group's original id to how many other copies exist in the index.

    Counts only rows that exist, so a duplicate whose original is no longer indexed is not reported as a pair."""
    sizes = Counter(duplicate_group_id(row) for row in rows)
    return {group_id: size - 1 for group_id, size in sizes.items() if size > 1}

AUTOMATIC_TITLE_DATE = re.compile(r"\d{4}(-\d{2}(-\d{2})?)?")  # titles of the former date-only automatic form

def automatic_title(row):
    """`<Beschreibung> <Datum>`: the classification's description (the filename term, hyphens as spaces) and the date. "" when either is missing."""
    description = str(row.get("slug") or "").replace("-", " ").strip()
    document_date = parse_any_date(row.get("date"))
    if not description or not document_date: return ""
    return f"{description[:1].upper()}{description[1:]} {document_date.isoformat()}"

def set_automatic_title(row):
    title = automatic_title(row)
    if title: row["display_title"], row["title_source"] = title, "auto"
    return row

def title_is_automatic(row):
    """True when the display title may follow the classification: source "auto", or no source yet and an empty, date-only or previous automatic title."""
    if row.get("title_source"): return row["title_source"] == "auto"
    title = str(row.get("display_title") or "").strip()
    return not title or bool(AUTOMATIC_TITLE_DATE.fullmatch(title)) or title == automatic_title(row)

def document_title(row):
    """A user-owned title, with a readable fallback for documents not yet named."""
    title = str(row.get("display_title") or "").strip()
    if title: return title
    metadata_title = re.sub(r"\s+", " ", row.get("pdf_title") or "").strip()
    if metadata_title and metadata_title.lower() not in {"untitled", "unknown", "document", "pdf", "scan", "scanner", "microsoft word", "microsoft print to pdf"}:
        return metadata_title
    summary = re.sub(r"\s+", " ", row.get("summary") or "").strip()
    if summary:
        sentence = re.split(r"(?<=[.!?])\s+", summary, maxsplit=1)[0]
        if len(sentence) <= 100: return sentence
        return sentence[:97].rsplit(" ", 1)[0].rstrip(".,;:") + "…"
    stem = Path(row.get("stored_path") or row.get("original_name") or "").stem
    stem = re.sub(r"^\d{4}-\d{2}-\d{2}[_ -]*", "", stem)
    return re.sub(r"[_-]+", " ", stem).strip() or "Untitled document"

def serialize_row(row, duplicate_counts=None, settings=None, include_text=True):
    duplicate_count = (duplicate_counts or {}).get(duplicate_group_id(row), 0)
    document_type = Path(row.get("stored_path", row.get("original_name", ""))).suffix.lower().removeprefix(".") or "unknown"
    row_id = quote(row.get('id', ''))
    thumb_url = f"/thumb?id={row_id}&v={quote(row.get('file_hash', '')[:16])}" if f".{document_type}" in THUMBNAIL_FORMATS else ""
    if f".{document_type}" in OFFICE_FORMATS: thumb_url += f"&render={OFFICE_PREVIEWS.generation}"
    preview_url = f"/file?id={row_id}" if f".{document_type}" in BROWSER_VIEWABLE else f"/preview?id={row_id}"
    data = row if include_text else {key: value for key, value in row.items() if key != "ocr_text"}
    return {**data, "title": document_title(row), "name": Path(row.get("stored_path", "")).name, "type": document_type, "document_tags": document_tags(row, settings), "url": f"/file?id={row_id}", "preview_url": preview_url, "thumb_url": thumb_url, "duplicate_count": duplicate_count, "full_scan": FULL_SCAN_STATE.get(row.get("id"), {}), "ocr_scan": OCR_SCAN_STATE.get(row.get("id"), {}), "normal_scan": NORMAL_SCAN_STATE.get(row.get("id"), {}), "extraction_status": "new" if extraction_is_current(row) else "old"}

def demo_document_rows():
    """Return screenshot-friendly sample records without writing to the real archive."""
    documents = [
        ("travel", "2026-03-08", "Travel Expense Summary - Q1", "2026-03-08_travel-expenses-q1.pdf", "receipt", "Fictional travel expenses for a March client visit.", "expenses travel hamburg", 2),
        ("invoice", "2025-11-18", "Office Supply Invoice - November", "2025-11-18_northstar-office-supplies.pdf", "invoice", "Fictional office supply invoice from Northstar Office.", "invoice northstar berlin", 3),
        ("utility", "2025-06-02", "Electricity Contract Renewal", "2025-06-02_electricity-contract-renewal.pdf", "utility", "Fictional confirmation of an annual electricity contract renewal.", "utility electricity renewal", 0),
        ("insurance", "2024-09-12", "Health Insurance Notice", "2024-09-12_health-insurance-notice.pdf", "insurance", "Fictional insurance notice covering the new contribution period.", "insurance health contribution", 4),
        ("bank", "2024-04-30", "Bank Statement - April", "2024-04-30_bank-statement-april.pdf", "bank", "Fictional monthly bank statement for the April account period.", "bank statement april", 0),
        ("tax", "2023-02-15", "Annual Tax Assessment", "2023-02-15_tax-assessment-2022.pdf", "tax", "Fictional annual tax assessment for the previous year.", "tax assessment annual", 2),
    ]
    rows = []
    for key, document_date, title, filename, classification, summary, tokens, copies in documents:
        year = document_date[:4]
        original = {"id": f"demo-{key}", "file_hash": f"demo-hash-{key}", "original_name": filename, "stored_path": f"{year}/{filename}", "location": "archive", "date": document_date, "year": year, "slug": slugify(title), "classification": classification, "summary": summary, "tokens": tokens, "removed_tags": "", "tags": "sample", "ocr_text": "This is a fictional document for a DOGGS screenshot.", "is_duplicate": "", "duplicate_of": "", "pdf_title": title, "pdf_author": "DOGGS Demo Office", "pdf_subject": "Sample document", "pdf_keywords": tokens, "pdf_creator": "DOGGS", "pdf_producer": "DOGGS", "source": "demo", "created_at": f"{document_date}T09:30:00+00:00"}
        rows.append(original)
        for copy_number in range(2, copies + 1):
            copy_filename = filename.removesuffix(".pdf") + f"-copy-{copy_number}.pdf"
            rows.append({**original, "id": f"demo-{key}-copy-{copy_number}", "original_name": copy_filename, "stored_path": copy_filename, "location": "duplicates", "is_duplicate": "1", "duplicate_of": original["id"], "created_at": f"{document_date}T09:{30 + copy_number}:00+00:00"})
    return rows

def serialize_demo_row(row, duplicate_counts, **kwargs):
    data = serialize_row(row, duplicate_counts, **kwargs)
    data["url"] = "/demo-document.pdf"
    data["thumb_url"] = "/thumb?id=demo"
    return data

def asset_version(filename):
    try: return int((BASE_DIR / "static" / filename).stat().st_mtime)
    except OSError: return 0


@app.context_processor
def inject_asset_version(): return {"asset_version": asset_version}


@app.route("/")
def index(): return render_template("index.html")

@app.route("/demo-document.pdf")
def demo_document_pdf():
    return send_file(BytesIO(demo_pdf_bytes()), mimetype="application/pdf", download_name="doggs-demo-document.pdf")

def demo_pdf_bytes():
    document = fitz.open()
    try:
        page = document.new_page(width=595, height=842)
        page.draw_rect(fitz.Rect(0, 0, 595, 92), color=(0.10, 0.28, 0.44), fill=(0.10, 0.28, 0.44))
        page.insert_text((46, 47), "NORTHSTAR OFFICE", fontsize=20, fontname="hebo", color=(1, 1, 1))
        page.insert_text((46, 70), "Fictional business document", fontsize=10, color=(0.86, 0.92, 0.97))
        page.insert_text((46, 144), "Document summary", fontsize=21, fontname="hebo", color=(0.12, 0.18, 0.24))
        page.insert_text((46, 178), "Date: 18 November 2025", fontsize=11, color=(0.28, 0.35, 0.42))
        page.draw_line((46, 198), (549, 198), color=(0.78, 0.83, 0.88), width=0.8)
        page.insert_textbox(fitz.Rect(46, 224, 520, 350), "This is a fictional PDF used only for the DOGGS demo view. It provides a consistent preview for every sample document and duplicate record.", fontsize=12, lineheight=1.5, color=(0.12, 0.18, 0.24))
        return document.tobytes(garbage=4, deflate=True)
    finally:
        document.close()

@app.get("/api/tags")
def api_tags():
    """Tag suggestions across the whole archive: prefix matches first, then substring matches, by usage."""
    settings = read_settings()
    needle = canonical_tag(request.args.get("q", "").strip().lower(), settings["tag_aliases"]).lower()
    counts = Counter(tag for row in read_rows() for tag in row_tags(row, settings))
    favorites = set(settings["favorite_tags"])
    for tag in favorites: counts.setdefault(tag, 0)
    matches = [(tag, count) for tag, count in counts.items() if not needle or needle in tag.lower()]
    matches.sort(key=lambda item: (not item[0].lower().startswith(needle), item[0] not in favorites, -item[1], item[0]))
    return jsonify({"tags": [{"value": tag, "count": count, "favorite": tag in favorites} for tag, count in matches[:12]]})

@app.route("/api/index")
def api_index():
    query = request.args.get("q", "").strip()
    years = set(filter(None, request.args.get("years", "").split(",")))
    categories = set(filter(None, request.args.get("categories", "").split(",")))
    types = set(filter(None, request.args.get("types", "").lower().split(",")))
    duplicates = request.args.get("duplicates") == "1"
    missing_ocr = request.args.get("missing_ocr") == "1"  # only documents without stored OCR text
    stale = request.args.get("stale") == "1"  # only documents classified with an older classification version
    demo = request.args.get("demo") == "true"
    rows = demo_document_rows() if demo else read_rows()
    settings = read_settings()
    current_version = settings["classification_version"]
    try:
        limit = int(request.args.get("limit", "60"))
        offset = int(request.args.get("offset", "0"))
    except ValueError:
        abort(400, "limit and offset must be integers")
    if not 1 <= limit <= 200 or offset < 0:
        abort(400, "limit must be 1–200 and offset must be nonnegative")
    revision = hashlib.sha256(json.dumps([
        "demo" if demo else [index_signature(), INDEX_CACHE.get("content_hash")], settings,
        FULL_SCAN_STATE, OCR_SCAN_STATE, NORMAL_SCAN_STATE, OFFICE_PREVIEWS.generation,
    ], sort_keys=True).encode()).hexdigest()
    if request.args.get("revision") and request.args["revision"] != revision:
        return jsonify({"error": "The document list changed; reload the first page."}), 409
    etag = hashlib.sha256(json.dumps([revision, request.args.to_dict(flat=False)], sort_keys=True).encode()).hexdigest()
    if request.if_none_match.contains(etag):
        response = app.response_class(status=304)
        response.set_etag(etag)
        return response
    # Resolve old names against one consistent settings snapshot for the request.
    tokens = {canonical_tag(token, settings["tag_aliases"]) for token in filter(None, request.args.get("tokens", "").split(","))}
    selected_id = request.args.get("document", "").strip()
    duplicate_hashes = {value for value, count in Counter(row.get("file_hash") for row in rows if row.get("file_hash")).items() if count > 1}
    files = []
    year_counts, category_counts, type_counts, tag_counts = Counter(), Counter(), Counter(), Counter()
    for row in search_rows(rows, query):
        if duplicates and row.get("file_hash") not in duplicate_hashes: continue
        if missing_ocr and (row.get("ocr_text") or "").strip(): continue
        if stale and not classification_is_stale(row, current_version): continue
        document_type = Path(row.get("stored_path", row.get("original_name", ""))).suffix.lower().removeprefix(".") or "unknown"
        tags = row_tags(row, settings)
        if tokens and not tokens.issubset(tags): continue
        year_matches = not years or row.get("year") in years
        category_matches = not categories or row.get("category") in categories
        type_matches = not types or document_type in types
        # Each facet excludes its own filter so alternative values stay available.
        if category_matches and type_matches and row.get("year"):
            year_counts[row["year"]] += 1
        if year_matches and type_matches and row.get("category"):
            category_counts[row["category"]] += 1
        if year_matches and category_matches:
            type_counts[document_type] += 1
            if type_matches:
                tag_counts.update(tags)
                files.append(row)
    files.sort(key=lambda row: (row.get("year") or "unknown", row.get("date", ""), row.get("stored_path", "")), reverse=True)
    # Collapse duplicates before pagination, including originals on another page.
    matching_ids = {row.get("id") for row in files}
    files = [row for row in files if not (row.get("is_duplicate") and row.get("duplicate_of") in matching_ids)]
    total = len(files)
    group_counts = Counter(row.get("year") or "unknown" for row in files)
    page = files[offset:offset + limit]
    selected_row = next((row for row in rows if row.get("id") == selected_id), None)
    duplicate_counts = duplicate_counts_by_original(rows)
    serializer = serialize_demo_row if demo else serialize_row
    category_values = list(dict.fromkeys(settings["categories"] + sorted(category_counts)))
    # OCR text is fetched from /details for the selected document, not for every card.
    def serialize(row):
        return serializer(row, duplicate_counts, settings=settings, include_text=False)
    response = jsonify({
        "years": [{"value": value, "count": count, "selected": value in years} for value, count in sorted(year_counts.items(), reverse=True)],
        "categories": [{"value": value, "count": category_counts[value], "selected": value in categories} for value in category_values],
        "types": [{"value": value, "count": count, "selected": value in types} for value, count in sorted(type_counts.items(), key=lambda item: (-item[1], item[0]))],
        "tags": [{"value": value, "count": count, "selected": value in tokens} for value, count in tag_counts.most_common(MAX_TOKEN_FACETS)],
        "duplicates_count": len(duplicate_hashes),
        "stale_count": sum(1 for row in rows if row.get("location") == "archive" and not row.get("is_duplicate") and classification_is_stale(row, current_version)),
        "classification_version": current_version,
        "missing_ocr_count": sum(1 for row in rows if row.get("location") != "duplicates" and not (row.get("ocr_text") or "").strip()),
        "favorite_tags": settings["favorite_tags"],
        "recent_tags": settings["recent_tags"],
        "files": [serialize(row) for row in page],
        "selected_file": serialize(selected_row) if selected_row else None,
        "revision": revision,
        "pagination": {"offset": offset, "limit": limit, "total": total,
                       "next_offset": offset + len(page) if offset + len(page) < total else None,
                       "year_counts": group_counts},
    })
    response.set_etag(etag)
    response.headers["Cache-Control"] = "private, no-cache"
    return response

@app.post("/api/documents/exists")
def api_documents_exist():
    """Tell the browser which remembered document ids still exist, so a restored selection can drop stale ones. Read-only."""
    payload = request.get_json(silent=True) or {}
    ids = [str(value) for value in payload.get("ids", []) if value][:5000] if isinstance(payload.get("ids"), list) else []
    rows = demo_document_rows() if payload.get("demo") is True else read_rows()
    known = {row.get("id") for row in rows}
    return jsonify({"existing": [value for value in dict.fromkeys(ids) if value in known]})

@app.get("/api/external/v1/catalog")
def external_catalog():
    """List filter vocabularies for an authorized external document-search client."""
    if not external_api_authorized(): abort(401)
    rows = [row for row in read_rows() if row.get("location") == "archive"]
    tag_counts = Counter(tag for row in rows for tag in row_tags(row))
    category_counts = Counter(row.get("category") for row in rows if row.get("category"))
    categories = list(dict.fromkeys(read_settings()["categories"] + sorted(category_counts)))
    return jsonify({"years": sorted({row.get("year") for row in rows if row.get("year")}, reverse=True), "categories": [{"value": value, "count": category_counts[value]} for value in categories], "tags": [{"value": value, "count": count} for value, count in tag_counts.most_common(MAX_TOKEN_FACETS)], "smb_share_configured": bool(read_settings()["external_api"]["smb_share_url"])})

@app.get("/api/external/v1/documents")
def external_documents():
    """Search indexed archive documents for an authorized external LLM integration."""
    if not external_api_authorized(): abort(401)
    query = request.args.get("q", "").strip()
    years = set(filter(None, request.args.get("years", "").split(",")))
    categories = set(filter(None, request.args.get("categories", "").split(",")))
    aliases = tag_aliases()
    tags = {canonical_tag(tag, aliases) for tag in filter(None, request.args.get("tags", "").split(","))}
    try: limit = max(1, min(100, int(request.args.get("limit", "25"))))
    except ValueError: abort(400, "limit must be a number between 1 and 100.")
    rows = [row for row in search_rows(read_rows(), query) if row.get("location") == "archive" and (not years or row.get("year") in years) and (not categories or row.get("category") in categories) and (not tags or tags.issubset(row_tags(row)))]
    rows.sort(key=lambda row: (row.get("date", ""), row.get("stored_path", "")), reverse=True)
    return jsonify({"count": len(rows), "documents": [external_document(row) for row in rows[:limit]]})

@app.get("/api/external/v1/documents/<row_id>")
def external_document_by_id(row_id):
    if not external_api_authorized(): abort(401)
    row = next((item for item in read_rows() if item.get("id") == row_id and item.get("location") == "archive"), None)
    if not row: abort(404)
    return jsonify(external_document(row))

def external_filters(args):
    """Archive rows matching the optional years / categories / tags filters (comma-separated strings or lists)."""
    def values(key):
        value = args.get(key) or []
        return [str(item).strip() for item in (value.split(",") if isinstance(value, str) else value) if str(item).strip()]
    years, categories = set(values("years")), set(values("categories"))
    aliases = tag_aliases()
    tags = {canonical_tag(tag, aliases) for tag in values("tags")}
    return {row["id"]: row for row in read_rows() if row.get("location") == "archive" and (not years or row.get("year") in years) and (not categories or row.get("category") in categories) and (not tags or tags.issubset(row_tags(row)))}

def run_external_search(args):
    query = str(args.get("q") or args.get("query") or "").strip()
    mode = str(args.get("mode") or "hybrid").strip().lower()
    if mode not in {"hybrid", "keyword", "semantic"}: raise ValueError("mode must be hybrid, keyword, or semantic.")
    try: limit = max(1, min(100, int(args.get("limit") or 10)))
    except (TypeError, ValueError): raise ValueError("limit must be a number between 1 and 100.")
    rows = external_filters(args)
    if not query:
        ordered = sorted(rows.values(), key=lambda row: (row.get("date", ""), row.get("stored_path", "")), reverse=True)
        return {"query": "", "mode": mode, "count": len(ordered), "documents": [external_document(row) for row in ordered[:limit]]}
    hits = SEARCH.search(query, set(rows), limit, mode)
    return {"query": query, "mode": mode, "count": len(hits), "documents": [{**external_document(rows[hit.pop("id")]), **hit} for hit in hits]}

def external_document_text(row_id, offset=0, limit=20000):
    row = next((item for item in read_rows() if item.get("id") == row_id and item.get("location") == "archive"), None)
    if not row: return None
    text = SEARCH.text(row_id)
    if text is None: text = full_text_for_row(row)
    offset, limit = max(0, int(offset or 0)), max(1, min(100000, int(limit or 20000)))
    part = text[offset:offset + limit]
    return {"id": row_id, "name": Path(row.get("stored_path", "")).name, "offset": offset, "length": len(part), "total_length": len(text), "next_offset": offset + len(part) if offset + len(part) < len(text) else None, "text": part}

@app.get("/api/external/v1/search")
def external_search():
    """Hybrid full-text + semantic search over the content of archived documents."""
    if not external_api_authorized(): abort(401)
    try: return jsonify(run_external_search(request.args))
    except ValueError as error: abort(400, str(error))
    except requests.RequestException: abort(503, "Semantic search is unavailable (Ollama embedding model not reachable).")

@app.get("/api/external/v1/documents/<row_id>/text")
def external_document_text_route(row_id):
    """Extracted plain text of one document, paginated with offset/limit (characters)."""
    if not external_api_authorized(): abort(401)
    try: result = external_document_text(row_id, request.args.get("offset", 0), request.args.get("limit", 20000))
    except ValueError: abort(400, "offset and limit must be numbers.")
    if not result: abort(404)
    return jsonify(result)

@app.get("/api/external/v1/search/status")
def external_search_status():
    if not external_api_authorized(): abort(401)
    return jsonify(SEARCH.stats())

# ---------- MCP (Model Context Protocol, Streamable HTTP transport, stateless JSON responses) ----------

MCP_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MCP_FILTER_SCHEMA = {
    "years": {"type": "array", "items": {"type": "string"}, "description": "Only documents from these years, e.g. [\"2023\", \"2024\"]."},
    "categories": {"type": "array", "items": {"type": "string"}, "description": "Only these categories (see list_catalog)."},
    "tags": {"type": "array", "items": {"type": "string"}, "description": "Documents must carry all of these tags (see list_catalog)."},
}
MCP_TOOLS = [
    {"name": "search_documents", "title": "Search documents",
     "description": "Search the personal document archive (mostly German letters, invoices, contracts, insurance, tax and bank documents) by meaning and keywords across the full document text. Returns matching documents with metadata, summary, the best matching passages, and view_url (the document in the DOGGS web UI) and preview_url (inline view) links. Query in German for best results; use get_document_text to read a full document.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "description": "What to look for, in natural language or keywords."}, "mode": {"type": "string", "enum": ["hybrid", "keyword", "semantic"], "default": "hybrid"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}, **MCP_FILTER_SCHEMA}, "required": ["query"]},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "list_documents", "title": "List documents",
     "description": "List archived documents (newest first) matching year/category/tag filters, without a text query. Each document includes view_url and preview_url links.",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25}, **MCP_FILTER_SCHEMA}},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "get_document", "title": "Get document", "description": "Metadata, summary, view_url (the document in the DOGGS web UI) and preview_url (inline view) of one document by id.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "get_document_text", "title": "Read document text",
     "description": "Full extracted text of one document. Long documents are paginated: call again with offset=next_offset.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}, "offset": {"type": "integer", "minimum": 0, "default": 0}, "max_chars": {"type": "integer", "minimum": 500, "maximum": 50000, "default": 20000}}, "required": ["id"]},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "list_catalog", "title": "List years, categories and tags", "description": "Valid filter values (years, categories, most common tags) with document counts.",
     "inputSchema": {"type": "object", "properties": {}}, "annotations": {"readOnlyHint": True, "openWorldHint": False}},
]
MCP_INSTRUCTIONS = "DOGGS is a read-only personal document archive, mostly in German. Use search_documents first (German queries work best), then get_document_text to read a document before answering questions about its contents. Cite document names and dates. Each document has a view_url (the document in the DOGGS web UI) and a preview_url (inline view); when you refer the user to a document, give them view_url as a clickable link."

def external_catalog_payload():
    rows = [row for row in read_rows() if row.get("location") == "archive"]
    tag_counts = Counter(tag for row in rows for tag in row_tags(row))
    category_counts = Counter(row.get("category") for row in rows if row.get("category"))
    return {"years": [{"value": year, "count": count} for year, count in sorted(Counter(row.get("year") for row in rows if row.get("year")).items(), reverse=True)], "categories": [{"value": value, "count": count} for value, count in category_counts.most_common()], "tags": [{"value": value, "count": count} for value, count in tag_counts.most_common(MAX_TOKEN_FACETS)]}

def mcp_call_tool(name, args):
    if name == "search_documents": return run_external_search({**args, "limit": min(50, int(args.get("limit") or 10))})
    if name == "list_documents": return run_external_search({**args, "query": ""})
    if name == "list_catalog": return external_catalog_payload()
    if name in {"get_document", "get_document_text"}:
        row_id = str(args.get("id") or "").strip()
        if name == "get_document_text": result = external_document_text(row_id, args.get("offset", 0), args.get("max_chars", 20000))
        else: result = next((external_document(row) for row in read_rows() if row.get("id") == row_id and row.get("location") == "archive"), None)
        if not result: raise ValueError(f"No archived document with id {row_id!r}.")
        return result
    raise LookupError(name)

def mcp_handle(message):
    """Answer one JSON-RPC message; returns None for notifications."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0": return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method, params, request_id = message.get("method"), message.get("params") or {}, message.get("id")
    if "id" not in message or method is None: return None  # notification or client response
    def result(value): return {"jsonrpc": "2.0", "id": request_id, "result": value}
    def error(code, text): return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": text}}
    if method == "initialize":
        requested = params.get("protocolVersion")
        return result({"protocolVersion": requested if requested in MCP_PROTOCOL_VERSIONS else MCP_PROTOCOL_VERSIONS[0], "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "doggs", "title": "DOGGS document archive", "version": "1.0"}, "instructions": MCP_INSTRUCTIONS})
    if method == "ping": return result({})
    if method == "tools/list": return result({"tools": MCP_TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        try: payload = mcp_call_tool(name, args)
        except LookupError: return error(-32602, f"Unknown tool: {name}")
        except (ValueError, TypeError) as problem: return result({"content": [{"type": "text", "text": str(problem)}], "isError": True})
        except requests.RequestException: return result({"content": [{"type": "text", "text": "Semantic search is unavailable right now; retry with mode=keyword."}], "isError": True})
        return result({"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "structuredContent": payload})
    return error(-32601, f"Method not found: {method}")

@app.route("/api/external/v1/mcp", methods=["GET", "POST", "DELETE"])
def external_mcp():
    """MCP server endpoint for LLM clients (Claude Code, Claude Desktop via mcp_stdio.py, …)."""
    if not external_api_authorized():
        return jsonify({"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "Unauthorized: send Authorization: Bearer <EXTERNAL_API_TOKEN>."}}), 401
    if request.method != "POST": return "", 405, {"Allow": "POST"}  # stateless server: no SSE stream, no sessions
    body = request.get_json(silent=True)
    if body is None: return jsonify({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}), 400
    responses = [response for response in map(mcp_handle, body if isinstance(body, list) else [body]) if response]
    if not responses: return "", 202
    return jsonify(responses if isinstance(body, list) else responses[0])

@app.route("/api/file/<row_id>/duplicates")
def file_duplicates(row_id):
    """Return the original document plus every duplicate copy sharing its file hash."""
    demo = row_id.startswith("demo-"); rows = demo_document_rows() if demo else read_rows(); row = next((item for item in rows if item.get("id") == row_id), None)
    if not row: abort(404)
    original_id = row.get("duplicate_of") or row.get("id")
    group = [item for item in rows if item.get("id") == original_id or item.get("duplicate_of") == original_id]
    group.sort(key=lambda item: item.get("created_at", ""))
    duplicate_counts = duplicate_counts_by_original(rows)
    serializer = serialize_demo_row if demo else serialize_row
    return jsonify({"documents": [serializer(item, duplicate_counts) for item in group]})

@app.post("/api/file/<row_id>")
@index_transaction
def update_file(row_id):
    payload = request.get_json(silent=True) or {}; rows = read_rows(); row = next((item for item in rows if item.get("id") == row_id), None)
    if not row: abort(404)
    if "tags" in payload:
        row["tags"] = " ".join(dict.fromkeys(slugify(tag) for tag in re.split(r"[\s,]+", str(payload["tags"])) if tag and slugify(tag) != "document"))
    if "category" in payload:
        category = str(payload["category"] or "").strip()
        if category and category != row.get("category") and category not in read_settings()["categories"]: abort(400, "Unknown category.")
        if category != row.get("category"): row["category_source"] = "manual" if category else ""
        row["category"] = category
    if "title" in payload: row["pdf_title"] = re.sub(r"\s+", " ", str(payload["title"])).strip()[:500]
    if "display_title" in payload:
        title = re.sub(r"\s+", " ", str(payload["display_title"] or "")).strip()[:500]
        if title != row.get("display_title", ""): row["title_source"] = "manual" if title else "auto"
        row["display_title"] = title
    if "summary" in payload: row["summary"] = str(payload["summary"]).strip()[:4000]
    if "year" in payload or "filename" in payload:
        current_path = file_path_for_row(row)
        filename = Path(str(payload.get("filename", current_path.name))).name.strip()
        if not filename or filename in {".", ".."}: abort(400, "Filename cannot be empty.")
        if not Path(filename).suffix: filename += current_path.suffix
        if row.get("location") == "duplicates":
            destination = DUPLICATE_DIR / filename
        else:
            year = str(payload.get("year", row.get("year", ""))).strip()
            if not re.fullmatch(r"\d{4}", year): abort(400, "Year must contain four digits.")
            destination = ARCHIVE_DIR / year / filename
            row["year"] = year
        if current_path != destination.resolve():
            destination = unique_path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if current_path != destination.resolve():
            shutil.move(str(current_path), destination)
        base = DUPLICATE_DIR if row.get("location") == "duplicates" else ARCHIVE_DIR
        row["stored_path"] = destination.relative_to(base).as_posix()
    write_rows(rows)
    return jsonify({"ok": True, "tags": row["tags"], "summary": row["summary"], "year": row["year"], "name": Path(row["stored_path"]).name})

@app.delete("/api/file/<row_id>")
@index_transaction
def delete_file(row_id):
    rows = read_rows(); row = next((item for item in rows if item.get("id") == row_id), None)
    if not row: abort(404)
    path = file_path_for_row(row)
    if path.is_file():
        try: move_to_side_dir(path, TRASH_DIR)
        except OSError: log.exception("Could not move %s to trash", path)
    rows = [item for item in rows if item.get("id") != row_id]
    promote_orphaned_duplicates(rows)
    write_rows(rows)
    STATUS_CACHE["payload"] = None
    return jsonify({"ok": True})

@app.post("/api/duplicates/clean")
@index_transaction
def clean_duplicates():
    """Remove every flagged duplicate copy, keeping only the original document in each group."""
    rows = read_rows()
    duplicate_rows = [row for row in rows if row.get("is_duplicate") == "1"]
    for row in duplicate_rows:
        path = file_path_for_row(row)
        if path.is_file():
            try: move_to_side_dir(path, TRASH_DIR)
            except OSError: log.exception("Could not move %s to trash", path)
    write_rows([row for row in rows if row.get("is_duplicate") != "1"])
    STATUS_CACHE["payload"] = None
    return jsonify({"ok": True, "removed": len(duplicate_rows)})

@app.route("/api/file/<row_id>/details", methods=["GET", "POST"])
def file_details(row_id):
    if request.method == "POST":
        text = str((request.get_json(silent=True) or {}).get("ocr_text", ""))[:MAX_FULL_TEXT_CHARS]
        row = mutate_row(row_id, lambda item: item.update(ocr_text=text))
    else:
        row = next((item for item in read_rows() if item.get("id") == row_id), None)
    if not row: abort(404)
    metadata = {key.removeprefix("pdf_"): row.get(key, "") for key in ("pdf_title", "pdf_author", "pdf_subject", "pdf_keywords", "pdf_creator", "pdf_producer") if row.get(key)}
    return jsonify({"ocr_text": row.get("ocr_text", ""), "full_path": str(file_path_for_row(row)), "metadata": metadata, "rule_name": row.get("rule_name", ""), "rule_reason": row.get("rule_reason", ""), "classification_version": row.get("classification_version", ""), "ocr_scan": OCR_SCAN_STATE.get(row_id, {}), "normal_scan": NORMAL_SCAN_STATE.get(row_id, {})})

@app.post("/api/file/<row_id>/ocr")
def ocr_file(row_id):
    if OCR_SCAN_STATE.get(row_id, {}).get("state") == "running": return jsonify({"started": False, "message": "OCR is already running."}), 409
    if not any(row.get("id") == row_id for row in read_rows()): abort(404)
    all_pages = bool((request.get_json(silent=True) or {}).get("all_pages", False))
    threading.Thread(target=run_ocr, args=(row_id, all_pages), daemon=True).start()
    return jsonify({"started": True})

@app.post("/api/file/<row_id>/tags")
@index_transaction
def add_file_tag(row_id):
    tag = slugify(str((request.get_json(silent=True) or {}).get("tag", "")))
    if tag == "document": abort(400, "Enter a tag.")
    rows = read_rows(); row = next((item for item in rows if item.get("id") == row_id), None)
    if not row: abort(404)
    row["tags"] = " ".join(dict.fromkeys(custom_tags(row) + [tag]))
    write_rows(rows)
    remember_recent_tags([tag])
    return jsonify({"ok": True, "tags": document_tags(row)})

@app.post("/api/tags/<tag>/favorite")
def set_favorite_tag(tag):
    tag = canonical_tag(slugify(tag))
    if tag == "document": abort(400, "Enter a tag.")
    favorite = bool((request.get_json(silent=True) or {}).get("favorite", True))
    settings = read_settings()
    settings["favorite_tags"] = [value for value in settings["favorite_tags"] if value != tag] + ([tag] if favorite else [])
    write_settings(settings)
    return jsonify({"ok": True, "favorite_tags": settings["favorite_tags"]})

@app.delete("/api/tags/<tag>/quick")
def remove_quick_tag(tag):
    settings = read_settings()
    tag = canonical_tag(slugify(tag), settings["tag_aliases"])
    for key in ("favorite_tags", "recent_tags"):
        settings[key] = [value for value in settings[key] if value != tag]
    write_settings(settings)
    return jsonify({"favorite_tags": settings["favorite_tags"], "recent_tags": settings["recent_tags"]})

@app.post("/api/files/bulk")
@index_transaction
def bulk_update_files():
    """Apply one change (add a tag and/or set the category) to several documents, e.g. after a drag and drop."""
    payload = request.get_json(silent=True) or {}
    ids = {str(value) for value in payload.get("ids", []) if value}
    tag = slugify(str(payload["tag"])) if payload.get("tag") else ""
    category = str(payload.get("category") or "").strip()
    if not ids or not (tag or category) or tag == "document": abort(400, "Choose documents and a tag or category.")
    if category and category not in read_settings()["categories"]: abort(400, "Unknown category.")
    rows = read_rows(); changed = [row for row in rows if row.get("id") in ids]
    if not changed: abort(404)
    for row in changed:
        if tag: row["tags"] = " ".join(dict.fromkeys(custom_tags(row) + [tag]))
        if category: row["category"], row["category_source"] = category, "manual"
    write_rows(rows)
    if tag: remember_recent_tags([tag])
    STATUS_CACHE["payload"] = None
    return jsonify({"ok": True, "updated": len(changed)})

@app.delete("/api/file/<row_id>/tags/<tag>")
@index_transaction
def remove_file_tag(row_id, tag):
    tag = canonical_tag(slugify(tag)); rows = read_rows(); row = next((item for item in rows if item.get("id") == row_id), None)
    if not row: abort(404)
    kind = request.args.get("kind")
    if kind in {"custom", "all"}:
        row["tags"] = " ".join(value for value in custom_tags(row) if value != tag)
    if kind != "custom":
        row["removed_tags"] = " ".join(dict.fromkeys(tag_values(row.get("removed_tags", "")) + [tag]))
    write_rows(rows)
    return jsonify({"ok": True, "tags": document_tags(row)})

@app.post("/api/file/<row_id>/full-scan")
def full_scan_file(row_id):
    if FULL_SCAN_STATE.get(row_id, {}).get("state") == "running": return jsonify({"started": False, "message": "Full scan already running."}), 409
    if not any(row.get("id") == row_id for row in read_rows()): abort(404)
    threading.Thread(target=run_full_scan, args=(row_id,), daemon=True).start()
    return jsonify({"started": True})

@app.post("/api/file/<row_id>/rerun-pipeline")
def rerun_file_pipeline(row_id):
    if NORMAL_SCAN_STATE.get(row_id, {}).get("state") in {"queued", "running"}: return jsonify({"started": False, "message": "Pipeline is already running."}), 409
    if not any(row.get("id") == row_id for row in read_rows()): abort(404)
    if (request.get_json(silent=True) or {}).get("confirm") is not True: return jsonify({"started": False, "message": "Confirmation required.", "budget": claude_status()}), 400
    if CLASSIFY_BACKEND == "claude" and not shutil.which(llm_claude.settings_from_env()["bin"]): return jsonify({"started": False, "message": "Claude CLI not found (CLAUDE_BIN)."}), 503
    NORMAL_SCAN_STATE[row_id] = {"state": "queued", "error": ""}
    threading.Thread(target=run_normal_pipeline, args=(row_id,), daemon=True).start()
    return jsonify({"started": True})

CLASSIFY_BACKEND_LABELS = {"claude": "Claude Haiku", "ollama": "Local LLM (Ollama)", "heuristic": "Heuristics only"}

def live_status_fields():
    """Fields that must never come from the 15 s status cache: the active classifier and what Ollama is used for."""
    return {"claude": claude_status(), "classify_backend": CLASSIFY_BACKEND, "classify_backend_label": CLASSIFY_BACKEND_LABELS.get(CLASSIFY_BACKEND, CLASSIFY_BACKEND),
            "document_count": len(read_rows()), "embeddings_enabled": AI_MODE == "ollama", "ollama_enabled": AI_MODE == "ollama" or CLASSIFY_BACKEND == "ollama"}

@app.route("/api/status")
def api_status():
    """Report local service configuration without making Ollama a dependency."""
    now = time.monotonic()
    if STATUS_CACHE["payload"] and now - STATUS_CACHE["checked_at"] < 15 and RESCAN_STATE["state"] not in {"queued", "running"} and not reclassify_running():
        return jsonify({**STATUS_CACHE["payload"], **live_status_fields()})

    available, error = [], ""
    connected = False
    if AI_MODE == "ollama" or CLASSIFY_BACKEND == "ollama":
        try:
            response = requests.get(f"{OLLAMA_URL.rstrip('/')}/api/tags", timeout=2)
            response.raise_for_status()
            available = [model.get("name", "") for model in response.json().get("models", [])]
            connected = True
        except requests.RequestException:
            error = "Ollama unavailable"
    else:
        error = "Heuristic mode enabled"

    try:
        ocr_languages = pytesseract.get_languages(config="")
    except Exception:
        ocr_languages = []
    waiting = []
    listed, unsupported = incoming_files(pack=False)
    current_name = PIPELINE_STATE["processing"]
    for path in sorted(listed, key=safe_mtime):
        try: size = path.stat().st_size
        except OSError: continue  # Moved by the pipeline while listing.
        waiting.append({"name": path.name, "path": str(path), "size": size, "state": "processing" if path.name == current_name else "waiting"})
    # Processing view: two lists, manual (the user's re-classify requests) first, then automatic (inbox, re-scan, archive
    # documents waiting for the night run). One row per document with its stage and full path.
    rows = read_rows()
    manual = manual_backlog(rows)
    backlog = manual + automatic_backlog(listed, rows, {item["path"] for item in manual})
    table = pipeline_table(backlog, unsupported, rows)  # the footer's single table: backlog, unsupported files, history
    payload = {
        **live_status_fields(),
        "ollama_connected": connected,
        "ollama_url": OLLAMA_URL,
        "model": AI_MODEL,
        "ocr_auto": OCR_AUTO,
        "model_available": AI_MODEL in available,
        "error": error,
        "ocr_language": OCR_LANG,
        "ocr_available": all(language in ocr_languages for language in OCR_LANGS),
        "pipeline": {"waiting": waiting, "waiting_count": len(waiting), "backlog": backlog, "table": table, "schedule": read_settings()["schedule"], **PIPELINE_STATE, "unsupported": unsupported, "unsupported_count": len(unsupported)},
        "reclassify": reclassify_snapshot(),
        "rescan": RESCAN_STATE,
    }
    STATUS_CACHE.update(checked_at=now, payload=payload)
    return jsonify(payload)

@app.post("/api/scan")
def api_scan():
    if SCAN_LOCK.locked():
        return jsonify({"started": False, "message": "A scan is already in progress."}), 409
    STATUS_CACHE["payload"] = None
    threading.Thread(target=scan_incoming, daemon=True).start()
    return jsonify({"started": True})

@app.post("/api/rescan")
def api_rescan():
    if RESCAN_STATE["state"] in {"queued", "running"}: return jsonify({"started": False, "message": "A re-scan is already in progress."}), 409
    rows = read_rows()
    payload = request.get_json(silent=True) or {}
    ids = payload.get("ids")
    if ids is not None:  # Selected documents only; the whole archive is re-scanned only when no ids are passed.
        if not isinstance(ids, list) or not ids: return jsonify({"started": False, "message": "No documents selected."}), 400
        wanted = {str(item) for item in ids}
        rows = [row for row in rows if row["id"] in wanted]
        if not rows: return jsonify({"started": False, "message": "None of the selected documents exist."}), 404
    row_ids = [row["id"] for row in rows]
    RESCAN_STATE.update(state="queued", current=0, total=len(row_ids), processing="", queue=[Path(row["stored_path"]).name for row in rows], queue_paths=[str(file_path_for_row(row)) for row in rows], stop_requested=False, error="")
    STATUS_CACHE["payload"] = None
    threading.Thread(target=run_bulk_rescan, args=(row_ids,), daemon=True).start()
    return jsonify({"started": True})

@app.post("/api/rescan/stop")
def stop_rescan():
    if RESCAN_STATE["state"] not in {"queued", "running"}: return jsonify({"stopped": False, "message": "No re-scan is in progress."}), 409
    RESCAN_STATE["stop_requested"] = True
    STATUS_CACHE["payload"] = None
    return jsonify({"stopped": True})

@app.post("/api/pipeline/pause")
def toggle_pipeline_pause():
    PIPELINE_STATE["paused"] = not PIPELINE_STATE["paused"]
    STATUS_CACHE["payload"] = None
    return jsonify({"paused": PIPELINE_STATE["paused"]})

@app.route("/api/settings", methods=["GET", "POST"])
def settings():
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        current = read_settings(); current["ignored_tags"] = sorted(set(tag_values(payload.get("ignored_tags", current["ignored_tags"]))))
        if "categories" in payload:
            current["categories"] = list(dict.fromkeys(tag_values(payload["categories"]))) or list(DEFAULT_CATEGORIES)
        if "rules" in payload and isinstance(payload["rules"], list):
            current["rules"] = [normalize_rule(rule) for rule in payload["rules"] if isinstance(rule, dict)]
        external_api_payload = payload.get("external_api")
        if isinstance(external_api_payload, dict):
            share_url = str(external_api_payload.get("smb_share_url", "")).strip().rstrip("/")
            if share_url and not re.fullmatch(r"smb://[^/\s]+/.+", share_url): abort(400, "SMB share URL must use smb://host/share.")
            current["external_api"] = {"smb_share_url": share_url}
        general_payload = payload.get("general")
        if isinstance(general_payload, dict):
            locked = general_locked_fields()
            current["general"] = {**current["general"], **{key: value for key, value in general_payload.items() if key in GENERAL_ENV_MAP and key not in locked}}
        apply_general_settings(current["general"])
        if "classification_version" in payload:
            current["classification_version"] = parse_classification_version(payload["classification_version"], current["classification_version"])
        prompts = payload.get("prompts", {})
        if isinstance(prompts, dict):
            # Stored empty when unchanged or blank, so the built-in German default applies. Old keys in the payload are ignored.
            for key, default in (("claude_metadata", llm_claude.DEFAULT_METADATA_PROMPT), ("review", llm_claude.DEFAULT_REVIEW_PROMPT)):
                if key in prompts:
                    text = str(prompts[key] or "").strip()
                    current["prompts"][key] = "" if text in ("", default) else text
        schedule = payload.get("schedule", {})
        if isinstance(schedule, dict):
            current["schedule"]["mode"] = "daily" if schedule.get("mode") == "daily" else "interval"
            try: current["schedule"]["interval_minutes"] = max(1, min(10080, int(schedule.get("interval_minutes", current["schedule"]["interval_minutes"]))))
            except (TypeError, ValueError): pass
            values = schedule.get("daily_times", current["schedule"]["daily_times"])
            if isinstance(values, str): values = re.split(r"[\s,]+", values)
            if isinstance(values, list): current["schedule"]["daily_times"] = sorted(set(value for value in values if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(value))))
        write_settings(current); STATUS_CACHE["payload"] = None
    return jsonify({**read_settings(), "prompt_defaults": {"claude_metadata": llm_claude.DEFAULT_METADATA_PROMPT, "review": llm_claude.DEFAULT_REVIEW_PROMPT}})

@app.get("/api/settings/diagnostics")
def settings_diagnostics():
    """Live checks for the settings dialog: Ollama reachability and models, OCR languages, search index, MCP address."""
    url = (request.args.get("ollama_url") or OLLAMA_URL).strip().rstrip("/")
    ollama = {"url": url, "connected": False, "version": "", "models": [], "error": ""}
    if not re.fullmatch(r"https?://[^\s/]+(/\S*)?", url): ollama["error"] = "Enter an http:// or https:// URL."
    else:
        try:
            response = requests.get(f"{url}/api/tags", timeout=3); response.raise_for_status()
            ollama["models"] = sorted(({"name": model.get("name", ""), "size": model.get("size", 0), "family": (model.get("details") or {}).get("family", "")} for model in response.json().get("models", [])), key=lambda model: model["name"])
            ollama["connected"] = True
            try: ollama["version"] = requests.get(f"{url}/api/version", timeout=2).json().get("version", "")
            except (requests.RequestException, ValueError): pass
        except (requests.RequestException, ValueError) as error: ollama["error"] = f"Not reachable: {type(error).__name__}"
    try: ocr_languages = sorted(language for language in pytesseract.get_languages(config="") if language != "osd")
    except Exception: ocr_languages = []
    base = request.host_url.rstrip("/")
    return jsonify({"ollama": ollama, "ocr_languages": ocr_languages, "search": SEARCH.stats(), "external_api": {"token_configured": bool(EXTERNAL_API_TOKEN), "base_url": f"{base}/api/external/v1", "mcp_url": f"{base}/api/external/v1/mcp"}})

@app.post("/api/rules/test")
def test_rule():
    """Preview an unsaved rule's matches against the archive before it is written to settings."""
    payload = request.get_json(silent=True) or {}
    matches, truncated = test_rule_matches(payload.get("rule") or {})
    return jsonify({"matches": matches, "truncated": truncated})

@app.post("/api/tags/<tag>/ignore")
def ignore_tag(tag):
    save_ignored_tags(list(ignored_tags()) + [tag])
    return jsonify({"ignored_tags": sorted(ignored_tags())})

@app.post("/api/tags/<tag>/rename")
def rename_tag(tag):
    """Rename a tag to a canonical value everywhere; renaming two tags to the same value merges them."""
    canonical = str((request.get_json(silent=True) or {}).get("canonical", "")).strip()
    if not slugify(canonical): abort(400, "Enter a valid tag name.")
    save_tag_alias(tag, canonical)
    return jsonify({"tag_aliases": tag_aliases()})

@app.delete("/api/tags/<tag>/alias")
def delete_tag_alias(tag):
    """Undo a rename/merge so the tag is shown under its original name again."""
    settings = read_settings(); settings["tag_aliases"].pop(slugify(tag), None); write_settings(settings)
    return jsonify({"tag_aliases": settings["tag_aliases"]})

def tag_counts():
    settings = read_settings()
    return Counter(tag for row in read_rows() for tag in row_tags(row, settings))

@app.get("/api/tags/review")
def tag_review_info():
    """How many tags a review covers and how many Claude calls it takes. Calls nothing."""
    n = len(tag_counts())
    return jsonify({"tags": n, "calls": -(-n // llm_claude.REVIEW_BATCH), "batch": llm_claude.REVIEW_BATCH, "budget": claude_status()})

@app.post("/api/tags/review")
def tag_review_run():
    """Claude suggests KEEP or DROP for every tag. Review only: nothing is changed (see /api/tags/review/apply)."""
    if (request.get_json(silent=True) or {}).get("confirm") is not True: return jsonify({"message": "Confirmation required.", "budget": claude_status()}), 400
    cfg = claude_cfg()
    if not shutil.which(cfg["bin"]): return jsonify({"message": "Claude CLI not found (CLAUDE_BIN)."}), 503
    counts = tag_counts()
    try:
        with claude_usage.run(CLAUDE_USAGE_PATH, "tag_review", now=current_time()): entries = llm_claude.review_tags(counts, cfg, runner=metered_runner)
    except llm_claude.ClaudeError as error: return jsonify({"message": f"Review failed: {error}"}), 502
    return jsonify({"entries": entries, "reviewed": len(entries), "tags": len(counts), "budget": claude_status()})

@app.post("/api/tags/review/apply")
@index_transaction
def tag_review_apply():
    """Owner-confirmed removal of the given tags: hidden everywhere (ignored tags, undoable in settings) and removed from custom tags."""
    payload = request.get_json(silent=True) or {}
    tags = list(dict.fromkeys(tag_values(payload.get("tags", []))))
    if payload.get("confirm") is not True or payload.get("expected_count") != len(tags) or not tags: return jsonify({"applied": 0, "message": "Confirmation with the tag count required."}), 400
    rows, drop = read_rows(), set(tags)
    for row in rows:
        if drop & set(custom_tags(row)): row["tags"] = " ".join(t for t in custom_tags(row) if t not in drop)
    write_rows(rows)
    save_ignored_tags(list(ignored_tags()) + tags)
    return jsonify({"applied": len(tags)})

@app.get("/api/claude/budget")
def claude_budget_route():
    """Window and local budget estimate, shown before every manual Claude action."""
    return jsonify(claude_status())

@app.get("/api/claude/usage")
def claude_usage_route():
    """Read-only token usage from cache/claude_usage.jsonl: `day` (YYYY-MM-DD, default today in Europe/Berlin) and optional `run_id`.
    With a run_id and no day, the run is reported across all days."""
    run_id = request.args.get("run_id", "").strip()
    day = request.args.get("day", "").strip() or ("" if run_id else current_time().date().isoformat())
    if day and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day): return jsonify({"error": "day must be YYYY-MM-DD"}), 400
    return jsonify(claude_usage.usage_report(CLAUDE_USAGE_PATH, day or None, run_id or None))

def reclassify_filters(source):
    """Filters from query string or JSON: the list view's q/categories/types/tokens plus a free `years` field."""
    def values(key):
        raw = source.get(key, "")
        return [v for v in (raw if isinstance(raw, list) else str(raw).split(",")) if str(v).strip()]
    return {"query": str(source.get("q", "")).strip(), "years": parse_years(source.get("years", "")), "categories": values("categories"), "types": values("types"), "tokens": values("tokens")}

def reclassify_estimate_payload(count):
    try:
        estimate = llm_claude.estimate_cost(count, claude_cfg())
        estimate["eur"] = round(estimate["usd"] * float(os.environ.get("CLAUDE_USD_TO_EUR", claude_budget.DEFAULT_USD_PER_EUR)), 4)
    except Exception as exc:
        log.warning("Cost estimate failed: %s", exc); estimate = {"documents": count, "usd": None, "eur": None, "input_tokens": None, "output_tokens": None, "model": ""}
    return {**estimate, "budget": claude_status()}

@app.get("/api/reclassify/candidates")
def reclassify_candidates_route():
    """The filtered set for the dialog: every id (for select-all), a capped preview list, and the cost estimate for all of them."""
    rows = reclassify_candidates(read_rows(), read_settings(), **reclassify_filters(request.args))
    return jsonify({"total": len(rows), "ids": [row["id"] for row in rows], "list_limit": RECLASSIFY_LIST_LIMIT,
                    "items": [{"id": row["id"], "name": Path(row.get("stored_path", "")).name, "year": row.get("year", ""), "category": row.get("category", "")} for row in rows[:RECLASSIFY_LIST_LIMIT]],
                    "estimate": reclassify_estimate_payload(len(rows)), "running": reclassify_running()})

@app.post("/api/reclassify/estimate")
def reclassify_estimate_route():
    ids = resolve_reclassify_ids(read_rows(), (request.get_json(silent=True) or {}).get("ids", []))
    return jsonify({"count": len(ids), "estimate": reclassify_estimate_payload(len(ids))})

@app.post("/api/reclassify")
def reclassify_route():
    """Queue the selected documents for manual re-classification. Needs `confirm: true` and the count the user saw (`expected_count`).
    Never refused because another run is going: the documents join the manual queue (`queued: true`)."""
    payload = request.get_json(silent=True) or {}
    rows = read_rows()
    ids = resolve_reclassify_ids(rows, payload.get("ids", []))
    if payload.get("confirm") is not True: return jsonify({"started": False, "message": "Confirmation required."}), 400
    if not ids: return jsonify({"started": False, "message": "No matching documents."}), 400
    if payload.get("expected_count") != len(ids): return jsonify({"started": False, "message": f"Selection changed: {len(ids)} documents instead of {payload.get('expected_count')}. Reopen the dialog."}), 409
    if CLASSIFY_BACKEND == "claude" and not shutil.which(llm_claude.settings_from_env()["bin"]): return jsonify({"started": False, "message": "Claude CLI not found (CLAUDE_BIN)."}), 503
    queued = enqueue_manual(ids, {row["id"]: row for row in rows})
    return jsonify({"started": True, "queued": queued, "count": len(ids), "budget": claude_status()})

@app.post("/api/reclassify/stop")
def reclassify_stop_route():
    RECLASSIFY_STATE["stop_requested"] = True
    return jsonify({"ok": True})

@app.route("/file")
def serve_file():
    row = next((item for item in read_rows() if item.get("id") == request.args.get("id", "")), None)
    if not row: abort(404)
    full_path = file_path_for_row(row); base = DUPLICATE_DIR if row.get("location") == "duplicates" else ARCHIVE_DIR
    if not is_within(base, full_path): abort(403)
    if not full_path.is_file(): abort(404)
    return send_file(full_path, mimetype=mimetypes.guess_type(full_path.name)[0])

PREVIEW_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="color-scheme" content="light dark">
<title>{title}</title><style>
body{{margin:0;font:14px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif;background:Canvas;color:CanvasText}}
header{{position:sticky;top:0;padding:10px 18px;background:color-mix(in srgb,Canvas 92%,CanvasText);border-bottom:1px solid color-mix(in srgb,Canvas 80%,CanvasText);font-size:12px;opacity:.95}}
header a{{color:inherit;font-weight:600}} main{{padding:18px;max-width:900px;margin:auto}}
img{{display:block;max-width:100%;margin:0 auto 18px;box-shadow:0 1px 6px #0003}}
pre{{white-space:pre-wrap;word-wrap:break-word;font:13px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace;margin:0}}
.empty{{opacity:.7;font-style:italic}} h2{{font-size:15px;margin:22px 0 8px}} section:first-child h2{{margin-top:0}}
.note{{font-size:12px;opacity:.7;margin:0 0 6px}} .table-wrap{{overflow:auto;max-height:70vh;border:1px solid color-mix(in srgb,Canvas 80%,CanvasText);border-radius:6px}}
table{{border-collapse:collapse;font-size:13px}} td{{padding:4px 9px;border-bottom:1px solid color-mix(in srgb,Canvas 88%,CanvasText);white-space:nowrap;vertical-align:top}}
tr:nth-child(even) td{{background:color-mix(in srgb,Canvas 95%,CanvasText)}}</style></head><body>
<header>Text preview of <b>{title}</b> &middot; this format cannot be shown by the browser. <a href="{url}" download>Download original</a></header>
<main>{image}{body}</main></body></html>"""

def render_table_preview(path):
    """Native HTML tables for .xlsx/.xlsm (first 5 sheets) and .csv/.tsv; at most 300 rows and 40 columns per sheet. None if unreadable."""
    suffix = path.suffix.lower()
    if suffix not in {".xlsx", ".xlsm", ".csv", ".tsv"}: return None

    def table(name, rows):
        kept, total, width = [], 0, 0
        for row in rows:
            total += 1; width = max(width, len(row))
            if len(kept) < 300:
                cells = "".join(f"<td>{html.escape('' if value is None else str(value))}</td>" for value in list(row)[:40])
                kept.append(f"<tr>{cells}</tr>")
        notes = []
        if total > len(kept): notes.append(f"showing first {len(kept)} of {total} rows")
        if width > 40: notes.append(f"showing first 40 of {width} columns")
        note = f'<p class="note">{html.escape("; ".join(notes))}</p>' if notes else ""
        grid = f'<div class="table-wrap"><table>{"".join(kept)}</table></div>' if kept else '<p class="empty">Empty sheet.</p>'
        return f"<section><h2>{html.escape(name)}</h2>{note}{grid}</section>"

    try:
        if suffix in {".xlsx", ".xlsm"}:
            workbook = load_workbook(path, read_only=True, data_only=True)
            try: parts = [table(ws.title, ws.iter_rows(values_only=True)) for ws in workbook.worksheets[:5]]
            finally: workbook.close()
        else:
            raw = path.read_bytes()
            try: text = raw.decode("utf-8-sig")
            except UnicodeDecodeError: text = raw.decode("cp1252")
            if suffix == ".tsv": delimiter = "\t"
            else:
                try: delimiter = csv.Sniffer().sniff(text[:65536], delimiters=",;\t|").delimiter
                except csv.Error: delimiter = ","
            parts = [table(path.name, csv.reader(StringIO(text), delimiter=delimiter))]
    except Exception:
        log.warning("Could not render table preview for %s", path)
        return None
    return "".join(parts) if parts else None

@app.route("/preview")
def serve_preview():
    """Inline preview for formats browsers cannot display: embedded preview image (if any) plus the extracted text."""
    row = next((item for item in read_rows() if item.get("id") == request.args.get("id", "")), None)
    if not row: abort(404)
    full_path = file_path_for_row(row); base = DUPLICATE_DIR if row.get("location") == "duplicates" else ARCHIVE_DIR
    if not is_within(base, full_path): abort(403)
    if not full_path.is_file(): abort(404)
    suffix, row_id = full_path.suffix.lower(), quote(row.get("id", ""))
    if suffix in BROWSER_VIEWABLE: return redirect(f"/file?id={row_id}")
    table = render_table_preview(full_path)
    if table is not None:
        return PREVIEW_PAGE.format(title=html.escape(full_path.name), url=f"/file?id={row_id}", image="", body=table)
    preview_note = ""
    if suffix in OFFICE_FORMATS:
        state, pdf = OFFICE_PREVIEWS.request(full_path)
        if state == "ready":
            return send_file(pdf, mimetype="application/pdf", download_name=full_path.stem + ".pdf", max_age=0)
        if state in {"queued", "rendering", "busy"}:
            page = '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="2"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Preparing preview</title></head><body style="font:15px system-ui;padding:32px;color:#475569"><h2>Preparing document preview…</h2><p>The preview will appear here when it is ready.</p><p><a href="/file?id=' + row_id + '" download>Download original</a></p></body></html>'
            response = app.response_class(page, mimetype="text/html")
            response.headers["Cache-Control"] = "no-store"
            return response
        preview_note = '<p class="empty">Visual preview is unavailable. Showing extracted text instead.</p>'
    image = f'<img alt="" src="/thumb?id={row_id}&size=large">' if suffix in THUMBNAIL_FORMATS else ""
    text = ""
    if suffix not in IMAGE_FORMATS:
        try: text = read_document_text(full_path, ocr=False)[0] if suffix != ".pdf" else ""
        except Exception: log.warning("Could not read text for preview of %s", full_path)
        text = re.sub(r"\n{3,}", "\n\n", text.strip())[:200_000]
    body = f"<pre>{html.escape(text)}</pre>" if text else ("" if image else '<p class="empty">No readable text found in this document.</p>')
    return PREVIEW_PAGE.format(title=html.escape(full_path.name), url=f"/file?id={row_id}", image=image, body=preview_note + body)

def render_thumbnail(open_document, width=THUMB_WIDTH):
    with open_document() as doc:
        if not len(doc): return None
        page = doc.load_page(0); zoom = width / max(page.rect.width, 1)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    buffer = BytesIO(); Image.frombytes("RGB", [pix.width, pix.height], pix.samples).save(buffer, "JPEG", quality=72, optimize=True)
    return buffer.getvalue()

def render_image_thumbnail(path, width=THUMB_WIDTH):
    frame = next(image_pages(path, 1)); frame.thumbnail((width, width * 2))
    buffer = BytesIO(); frame.save(buffer, "JPEG", quality=72, optimize=True)
    return buffer.getvalue()

@app.route("/thumb")
def serve_thumbnail():
    """First-page JPEG preview for the document grid, cached on disk by content hash."""
    row_id = request.args.get("id", "")
    if row_id == "demo":
        data = render_thumbnail(lambda: fitz.open(stream=demo_pdf_bytes(), filetype="pdf"))
        return send_file(BytesIO(data), mimetype="image/jpeg", max_age=86400)
    row = next((item for item in read_rows() if item.get("id") == row_id), None)
    if not row: abort(404)
    full_path = file_path_for_row(row); base = DUPLICATE_DIR if row.get("location") == "duplicates" else ARCHIVE_DIR
    if not is_within(base, full_path): abort(403)
    suffix = full_path.suffix.lower()
    if not full_path.is_file() or suffix not in THUMBNAIL_FORMATS: abort(404)
    width = 1400 if request.args.get("size") == "large" else THUMB_WIDTH
    office_pdf = OFFICE_PREVIEWS.cached(full_path) if suffix in OFFICE_FORMATS else None
    cache_key = re.sub(r"[^0-9a-f]", "", row.get("file_hash", "").lower()) or hashlib.sha256(str(full_path).encode()).hexdigest()
    if office_pdf: cache_key += "-rendered"
    cache_path = THUMB_DIR / f"{cache_key}-{width}.jpg"
    if not cache_path.is_file():
        try:
            if suffix in IWORK_FORMATS:
                preview = formats.iwork_preview_image(full_path)
                data = render_image_thumbnail(BytesIO(preview), width) if preview else None
            elif suffix in IMAGE_FORMATS: data = render_image_thumbnail(full_path, width)
            elif suffix in OFFICE_FORMATS:
                if office_pdf:
                    data = render_thumbnail(lambda: fitz.open(office_pdf), width)
                else:
                    preview = formats.office_preview_image(full_path)
                    data = render_image_thumbnail(BytesIO(preview), width) if preview else None
            else: data = render_thumbnail(lambda: fitz.open(full_path), width)
        except Exception:
            log.warning("Could not render thumbnail for %s", full_path); abort(404)
        if not data: abort(404)
        THUMB_DIR.mkdir(parents=True, exist_ok=True)
        temp_path = cache_path.with_suffix(f".{secrets.token_hex(4)}.tmp"); temp_path.write_bytes(data); temp_path.replace(cache_path)
    return send_file(cache_path, mimetype="image/jpeg", max_age=31536000)

if __name__ == "__main__":
    apply_general_settings(read_settings()["general"]); ensure_dirs(); start_worker(); log.info("DOGGS running at http://%s:%s", HOST, PORT); app.run(host=HOST, port=PORT, threaded=True)
