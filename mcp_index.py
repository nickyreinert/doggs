#!/usr/bin/env python3
"""Local, read-only MCP server (stdio) over the DOGGS index CSV. No DOGGS service, no token, no network.

Tools: search_index, get_document_meta, list_index_catalog. None of them writes, renames, deletes or classifies anything;
the index file is opened for reading only. Paths come from CSV_PATH (or DATA_DIR) and ARCHIVE_DIR in the environment or the
repo's .env.

Register with Claude Code:
    claude mcp add doggs-index -- /mnt/data/projects/doggs/.venv/bin/python /mnt/data/projects/doggs/mcp_index.py
"""
import json
import sys

import index_search

TOOLS = [
    {"name": "search_index", "title": "Search the document index",
     "description": "Search archived documents by words in summary, filename, tags and category; optional year, category and tag filters. Newest first. Query in German for best results.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "year": {"type": "string", "description": "One year, or several separated by commas, e.g. 2025,2026"},
                     "category": {"type": "string"}, "tag": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": index_search.MAX_LIMIT, "default": 10}}},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "get_document_meta", "title": "Get document metadata", "description": "Path, filename, date, category, tags and summary of one document by id.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}, "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "list_index_catalog", "title": "List years and categories", "description": "Document counts per year and category.",
     "inputSchema": {"type": "object", "properties": {}}, "annotations": {"readOnlyHint": True, "openWorldHint": False}},
]


def call_tool(name, args, rows, archive_dir):
    if name == "search_index":
        return index_search.search(rows, args.get("query", ""), str(args.get("year", "")).split(","), args.get("category", ""), args.get("tag", ""), args.get("limit", 10), archive_dir)
    if name == "get_document_meta":
        result = index_search.get_document(rows, args.get("id", ""), archive_dir)
        if not result: raise ValueError("No archived document with that id.")
        return result
    if name == "list_index_catalog": return index_search.catalog(rows)
    raise LookupError(name)


def handle(message, load):
    """One JSON-RPC message in, response (or None for notifications) out. `load()` returns (rows, archive_dir)."""
    if not isinstance(message, dict) or "method" not in message: return None
    method, request_id = message["method"], message.get("id")
    if request_id is None: return None
    def result(value): return {"jsonrpc": "2.0", "id": request_id, "result": value}
    def error(code, text): return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": text}}
    if method == "initialize":
        return result({"protocolVersion": (message.get("params") or {}).get("protocolVersion", "2025-03-26"), "capabilities": {"tools": {}},
                       "serverInfo": {"name": "doggs-index", "version": "1.0"}, "instructions": "Read-only search over a personal German document index."})
    if method == "ping": return result({})
    if method == "tools/list": return result({"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params") or {}
        try:
            rows, archive_dir = load()
            payload = call_tool(params.get("name"), params.get("arguments") or {}, rows, archive_dir)
            return result({"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "isError": False})
        except LookupError: return error(-32602, f"Unknown tool {params.get('name')!r}")
        except Exception as exc: return result({"content": [{"type": "text", "text": str(exc)}], "isError": True})
    return error(-32601, "Method not found")


def main():
    csv_path, archive_dir = index_search.locations()
    if not csv_path or not csv_path.is_file():
        sys.stderr.write("Index CSV not found; set CSV_PATH (or DATA_DIR) and ARCHIVE_DIR.\n"); sys.exit(1)
    cache = {"mtime": None, "rows": []}
    def load():
        mtime = csv_path.stat().st_mtime_ns
        if cache["mtime"] != mtime: cache.update(mtime=mtime, rows=index_search.load_rows(csv_path))
        return cache["rows"], archive_dir
    for line in sys.stdin:
        if not line.strip(): continue
        try: response = handle(json.loads(line), load)
        except ValueError: response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if response is not None: print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
