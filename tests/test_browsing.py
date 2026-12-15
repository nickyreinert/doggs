"""Browsing regressions, using temporary storage and no background workers."""
import csv
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch


class BrowsingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory(prefix="doggs-tests-")
        root = Path(cls.storage.name)
        env = {key: str(root / key.lower()) for key in (
            "INCOMING_DIR", "ARCHIVE_DIR", "DATA_DIR", "ERROR_DIR",
            "DUPLICATE_DIR", "TRASH_DIR", "THUMB_DIR",
        )}
        env.update(CSV_PATH=str(root / "index.csv"), SETTINGS_PATH=str(root / "settings.json"),
                   SEARCH_DB_PATH=str(root / "search.sqlite"), AI_MODE="heuristic")
        with patch.dict(os.environ, env):
            import app
        cls.doggs = app

    @classmethod
    def tearDownClass(cls):
        cls.storage.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=self.storage.name)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        paths = patch.multiple(self.doggs, CSV_PATH=root / "index.csv", SETTINGS_PATH=root / "settings.json")
        paths.start()
        self.addCleanup(paths.stop)
        cache = patch.dict(self.doggs.INDEX_CACHE, {"signature": None, "rows": (), "loaded_at": 0.0}, clear=True)
        cache.start()
        self.addCleanup(cache.stop)
        self.client = self.doggs.app.test_client()
        self.doggs.write_settings({"tag_aliases": {"bank": "banking"}, "ignored_tags": ["tax"]})

    def row(self, row_id="a", **values):
        row = dict.fromkeys(self.doggs.FIELDNAMES, "")
        row.update(id=row_id, stored_path="2025/invoice.pdf", location="archive", year="2025",
                   date="2025-01-01", category="rechnung", tokens="bank,tax", ocr_text="searchable content")
        row.update(values)
        return row

    def external_write(self, rows, path=None):
        with (path or self.doggs.CSV_PATH).open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=self.doggs.FIELDNAMES)
            writer.writeheader()
            writer.writerows(rows)

    def test_cached_reads_do_not_parse_csv_and_return_independent_rows(self):
        self.doggs.write_rows([self.row()])
        rows = self.doggs.read_rows()
        rows[0]["summary"] = "unsaved edit"
        rows.clear()
        with patch.object(csv, "DictReader", side_effect=AssertionError("unexpected CSV parse")):
            self.assertEqual(self.doggs.read_rows()[0]["summary"], "")

    def test_writes_and_mutations_invalidate_snapshot(self):
        self.doggs.write_rows([self.row()])
        self.doggs.read_rows()
        self.doggs.write_rows([self.row(summary="saved")])
        self.assertEqual(self.doggs.read_rows()[0]["summary"], "saved")
        self.doggs.mutate_row("a", lambda row: row.update(summary="mutated"))
        self.assertEqual(self.doggs.read_rows()[0]["summary"], "mutated")

    def test_external_edits_and_atomic_replacement_invalidate_snapshot(self):
        self.doggs.write_rows([self.row(summary="before")])
        self.doggs.read_rows()
        previous = self.doggs.CSV_PATH.stat()
        self.external_write([self.row(summary="edited")])
        os.utime(self.doggs.CSV_PATH, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1_000_000_000))
        self.assertEqual(self.doggs.read_rows()[0]["summary"], "edited")
        stat = self.doggs.CSV_PATH.stat()
        replacement = self.doggs.CSV_PATH.with_suffix(".replacement")
        self.external_write([self.row(summary="newest")], replacement)
        os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        replacement.replace(self.doggs.CSV_PATH)
        self.assertEqual(self.doggs.read_rows()[0]["summary"], "newest")

    def test_cache_expires_when_filesystem_timestamps_hide_an_edit(self):
        self.doggs.write_rows([self.row(summary="before")])
        self.doggs.read_rows()
        signature = self.doggs.index_signature()
        self.external_write([self.row(summary="edited")])
        expired = self.doggs.INDEX_CACHE["loaded_at"] + self.doggs.INDEX_CACHE_SECONDS + 1
        with patch.object(self.doggs, "index_signature", return_value=signature), patch.object(self.doggs.time, "monotonic", return_value=expired):
            self.assertEqual(self.doggs.read_rows()[0]["summary"], "edited")

    def test_deleted_index_is_recreated_without_cached_documents(self):
        self.doggs.write_rows([self.row()])
        self.doggs.read_rows()
        self.doggs.CSV_PATH.unlink()
        self.assertEqual(self.doggs.read_rows(), [])

    def test_mutations_preserve_external_edits_even_with_unchanged_signature(self):
        self.doggs.write_rows([self.row(summary="before")])
        self.doggs.read_rows()
        signature = self.doggs.index_signature()
        self.external_write([self.row(summary="edited")])
        with patch.object(self.doggs, "index_signature", return_value=signature):
            self.doggs.mutate_row("a", lambda row: row.update(category="vertrag"))
        row = self.doggs.read_rows()[0]
        self.assertEqual(row["summary"], "edited")
        self.assertEqual(row["category"], "vertrag")

    def test_ui_transactions_preserve_external_edits_with_unchanged_signature(self):
        self.doggs.write_rows([self.row(summary="before")])
        self.doggs.read_rows()
        signature = self.doggs.index_signature()
        self.external_write([self.row(summary="edited")])
        with patch.object(self.doggs, "index_signature", return_value=signature):
            response = self.client.post("/api/file/a/details", json={"ocr_text": "new OCR"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.doggs.read_rows()[0]["summary"], "edited")

    def test_storage_path_change_does_not_reuse_snapshot(self):
        self.doggs.write_rows([self.row()])
        self.doggs.read_rows()
        with patch.object(self.doggs, "CSV_PATH", Path(self.tmp.name) / "other.csv"):
            self.assertEqual(self.doggs.read_rows(), [])
        self.assertEqual(self.doggs.read_rows()[0]["id"], "a")

    def test_old_csv_schema_is_migrated(self):
        self.doggs.CSV_PATH.write_text("id,summary\na,old value\n", encoding="utf-8")
        self.assertEqual(self.doggs.read_rows()[0], dict.fromkeys(self.doggs.FIELDNAMES, "") | {"id": "a", "summary": "old value"})
        with self.doggs.CSV_PATH.open() as stream:
            self.assertEqual(next(csv.reader(stream)), self.doggs.FIELDNAMES)

    def test_concurrent_mutations_preserve_all_updates(self):
        self.doggs.write_rows([self.row(summary="0")])
        def increment(_):
            self.doggs.mutate_row("a", lambda row: row.update(summary=str(int(row["summary"]) + 1)))
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(increment, range(20)))
        self.assertEqual(self.doggs.read_rows()[0]["summary"], "20")

    def test_facets_exclude_their_own_filter_and_resolve_aliases(self):
        self.doggs.write_rows([
            self.row("a"), self.row("b", year="2024", category="vertrag", stored_path="2024/contract.txt"),
            self.row("c", category="vertrag", stored_path="2025/contract.txt"),
            self.row("d", year="2024", stored_path="2024/invoice.pdf"),
        ])
        data = self.client.get("/api/index?years=2025&categories=rechnung&types=pdf&tokens=bank&document=b").json
        self.assertEqual([row["id"] for row in data["files"]], ["a"])
        self.assertEqual({item["value"]: item["count"] for item in data["years"]}, {"2025": 1, "2024": 1})
        self.assertEqual({item["value"]: item["count"] for item in data["categories"]}["vertrag"], 0)
        self.assertEqual(data["types"], [{"value": "pdf", "count": 1, "selected": True}])
        self.assertEqual(data["tags"], [{"value": "banking", "count": 1, "selected": True}])
        self.assertEqual(data["selected_file"]["id"], "b")

    def test_type_facet_lists_present_types_by_count_and_filters_csv(self):
        self.doggs.write_rows([
            self.row("a", stored_path="2025/invoice.pdf"),
            self.row("b", stored_path="2025/export.CSV", category="sonstiges"),
            self.row("c", stored_path="2025/sales.csv", category="sonstiges"),
            self.row("d", stored_path="2025/notes.pdf", category="sonstiges"),
            self.row("e", stored_path="2025/scan.pdf", category="sonstiges"),
        ])
        data = self.client.get("/api/index").json
        self.assertEqual(data["types"], [
            {"value": "pdf", "count": 3, "selected": False},
            {"value": "csv", "count": 2, "selected": False},
        ])
        filtered = self.client.get("/api/index?types=csv").json
        self.assertEqual(sorted(row["id"] for row in filtered["files"]), ["b", "c"])
        self.assertEqual(filtered["types"], [{"value": "pdf", "count": 3, "selected": False}, {"value": "csv", "count": 2, "selected": True}])

    def test_browse_omits_ocr_payload_but_search_and_details_keep_text(self):
        self.doggs.write_rows([self.row()])
        with patch.object(self.doggs, "read_settings", wraps=self.doggs.read_settings) as settings:
            data = self.client.get("/api/index?q=searchable%20content&document=a").json
        self.assertEqual(settings.call_count, 1)
        self.assertEqual(len(data["files"]), 1)
        self.assertNotIn("ocr_text", data["files"][0])
        self.assertNotIn("ocr_text", data["selected_file"])
        self.assertEqual(self.client.get("/api/file/a/details").json["ocr_text"], "searchable content")
        self.assertEqual(self.client.get("/api/index?q=absent").json["files"], [])

    def test_settings_edits_apply_on_next_request(self):
        self.doggs.write_rows([self.row(tags="tax")])
        before = self.client.get("/api/index").json["files"][0]["document_tags"]
        self.assertEqual(before, [{"value": "banking", "kind": "inferred"}, {"value": "tax", "kind": "custom"}])
        self.doggs.write_settings({"tag_aliases": {"bank": "finance"}, "ignored_tags": ["tax"]})
        after = self.client.get("/api/index").json["files"][0]["document_tags"]
        self.assertEqual(after, [{"value": "finance", "kind": "inferred"}, {"value": "tax", "kind": "custom"}])

    def test_duplicate_counts_include_copies_hidden_by_filters(self):
        self.doggs.write_rows([
            self.row("a", file_hash="same"),
            self.row("b", file_hash="same", year="2024", is_duplicate="1", duplicate_of="a"),
            self.row("c", file_hash="other"),
        ])
        data = self.client.get("/api/index?duplicates=1&years=2025").json
        self.assertEqual([row["id"] for row in data["files"]], ["a"])
        self.assertEqual(data["duplicates_count"], 1)
        self.assertEqual(data["files"][0]["duplicate_count"], 1)

    def test_missing_ocr_filter_and_count(self):
        self.doggs.write_rows([
            self.row("a", ocr_text="has text"),
            self.row("b", ocr_text=""),
            self.row("c", ocr_text="  \f \n"),
        ])
        everything = self.client.get("/api/index").json
        self.assertEqual({row["id"] for row in everything["files"]}, {"a", "b", "c"})
        self.assertEqual(everything["missing_ocr_count"], 2)
        data = self.client.get("/api/index?missing_ocr=1").json
        self.assertEqual({row["id"] for row in data["files"]}, {"b", "c"})
        self.assertEqual(data["pagination"]["total"], 2)
        # Other values do not switch the filter on, and it combines with the other filters.
        self.assertEqual(len(self.client.get("/api/index?missing_ocr=0").json["files"]), 3)
        self.assertEqual(self.client.get("/api/index?missing_ocr=1&q=nothing-matches").json["files"], [])

    def test_selection_hooks_are_in_page_assets(self):
        html = self.client.get("/").get_data(as_text=True)
        for hook in ('id="selectionBar"', 'id="selectionCount"', 'id="files"'):
            self.assertIn(hook, html)
        js = self.client.get("/static/js/app.js").get_data(as_text=True)
        css = self.client.get("/static/css/app.css").get_data(as_text=True)
        self.assertIn("classList.toggle('multi'", js)
        self.assertIn("' multi'", js)  # rows are rendered with the class, so re-render/view switch/load more keep it
        for selector in (".view-list .file.multi", ".view-columns .file.multi"):
            self.assertIn(selector, css)

    def test_persistent_ui_state_hooks_and_clear_reset_remove_keys(self):
        import re
        js = self.client.get("/static/js/app.js").get_data(as_text=True)
        for key in ("doggs-selection", "doggs-active", "doggs-filters", "doggs-view", "doggs-density"):
            self.assertIn("'" + key + "'", js)
        self.assertIn("store.remove", js)
        self.assertIn("JSON.stringify([...multi])", js)  # selection is stored as a JSON array of ids
        # Restore happens before the first list render, and the existing "N selected (K hidden)" text is reused.
        self.assertRegex(js, r"restoreSelection\(\)\.finally\(\(\) => refresh\(\)\)")
        self.assertLess(js.index("hydrateUrlFromStorage();"), js.index("restoreSelection().finally"))
        self.assertIn("selectionCount", js)
        # Clear and Reset drop the stored values.
        clear = js[js.index("function clearMulti()"):]
        self.assertIn("store.remove(SELECTION_KEY)", clear[:clear.index("\n}\n")])
        reset = js[js.index("$('resetFilters').onclick"):]
        reset = reset[:reset.index("\n};\n")]
        self.assertIn("store.remove(SELECTION_KEY)", reset)
        self.assertIn("store.remove(FILTERS_KEY)", reset)

    def test_documents_exist_endpoint_filters_unknown_ids(self):
        self.doggs.write_rows([self.row("a"), self.row("b")])
        data = self.client.post("/api/documents/exists", json={"ids": ["a", "gone", "b", "a"]}).json
        self.assertEqual(data["existing"], ["a", "b"])
        self.assertEqual(self.client.post("/api/documents/exists", json={"ids": "a"}).json["existing"], [])
        self.assertEqual(self.client.post("/api/documents/exists", json={}).json["existing"], [])

    def test_page_has_new_controls_and_no_save_ocr_action(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("saveOcr", html)
        self.assertNotIn("Save OCR text", html)
        self.assertNotIn("OCR-Text speichern", html)
        self.assertNotIn('id="allPages"', html)
        for text in ("Missing OCR", 'id="missingOcr"', "Run OCR", "OCR all pages", "Re-scan all", "Re-classify this document", "Re-classify", "Duplicates", "Stop", "Pause", "js/i18n.js",
                     'id="viewIcons"', 'id="viewList"', 'id="viewColumns"', "js/tooltip.js"):
            self.assertIn(text, html)
        # "Re-classify selected" lives in the footer next to the Claude status, not in the top bar.
        footer = html.index('<footer class="statusbar">')
        self.assertLess(html.index('id="classifyStatus"'), html.index('id="reclassifyButton"'))
        self.assertGreater(html.index('id="reclassifyButton"'), footer)
        self.assertGreater(html.index('id="reclassifyButton"'), html.index('id="footerActions"'))
        self.assertGreater(html.index('id="missingOcr"'), html.index('id="duplicates"'))
        # Tooltips are custom (data-tip); only the preview iframe keeps a native title for accessibility.
        import re
        self.assertEqual(re.findall(r'<(\w+)[^>]*\stitle="', html.split("<body>")[1].split("<dialog")[0]), ["iframe"])

    def test_view_switch_has_three_modes(self):
        import re
        html = self.client.get("/").get_data(as_text=True)
        switch = html[html.index('class="view-switch"'):]
        switch = switch[:switch.index("</div>")]
        self.assertEqual(re.findall(r'data-view="(\w+)"[^>]*>(\w+)</button>', switch), [("icons", "Icons"), ("list", "List"), ("columns", "Columns")])
        for old in ("Kompakt", "Spalten", "viewCompact", "view-compact"):
            self.assertNotIn(old, html)
        js = self.client.get("/static/js/app.js").get_data(as_text=True)
        css = self.client.get("/static/css/app.css").get_data(as_text=True)
        self.assertIn("['icons', 'list', 'columns']", js); self.assertIn("VIEW_KEY = 'doggs-view'", js); self.assertNotIn("view-compact", js + css)
        self.assertIn("'view-' +", html)  # restored before first paint from localStorage doggs-view
        self.assertRegex(css, r"\.view-list \.file,\s*\.view-columns \.file \{[^}]*height: var\(--d-row-h\)")
        self.assertRegex(css, r"\.view-columns \.year-items \{[^}]*grid-template-columns: repeat\(auto-fill")
        self.assertNotRegex(css, r"\.view-icons")  # Icons is the base card grid, sized by the density variables
        self.assertIn("minmax(var(--d-card-min), 1fr)", css)

    def test_density_switch_markup_variables_and_persistence(self):
        import re
        html = self.client.get("/").get_data(as_text=True)
        header = html[html.index('<header class="topbar"'):html.index("</header>")]
        self.assertIn('class="view-switch"', header)  # both switches live in the header
        switch = header[header.index('id="densitySwitch"'):]
        switch = switch[:switch.index("</div>")]
        self.assertEqual(re.findall(r'data-density="(\w+)"[^>]*>(\w+)</button>', switch), [("compact", "Compact"), ("normal", "Normal"), ("comfortable", "Comfortable")])
        self.assertIn('aria-label="Display density"', switch)
        self.assertIn("localStorage.getItem('doggs-density')", html)  # restored before first paint, default compact
        self.assertIn("'density-' +", html)
        js = self.client.get("/static/js/app.js").get_data(as_text=True)
        css = self.client.get("/static/css/app.css").get_data(as_text=True)
        self.assertIn("DENSITY_KEY = 'doggs-density'", js); self.assertIn("applyDensity(store.get(DENSITY_KEY))", js)
        for variable in ("--d-fs", "--d-row-h", "--d-card-min", "--d-col-min", "--d-gap", "--d-pad"):
            self.assertIn(variable + ":", css)
        self.assertIn("html.density-normal {", css); self.assertIn("html.density-comfortable {", css)
        self.assertRegex(css, r"--d-fs: 1[2-9]px")  # body text never below 12px
        self.assertIn("--d-card-min: 118px", css)  # >= 8 cards per row on 1440px
        self.assertIn("font: var(--d-fs)/1.4", css)

    def test_extraction_mark_and_filter_markup(self):
        html = self.client.get("/").get_data(as_text=True)
        sidebar = html[html.index('id="sidebar"'):html.index('class="sidebar-scrim"')]
        for text in ('id="extractionFilter"', 'data-extraction=', 'id="extractionLabel"', "Extraction"):
            self.assertNotIn(text, sidebar)
        self.assertIn('id="stale"', sidebar)  # the Stale classification toggle is the only classification-state control
        self.assertIn('id="processingTab"', html[html.index('<footer class="statusbar">'):])
        js = self.client.get("/static/js/app.js").get_data(as_text=True)
        css = self.client.get("/static/css/app.css").get_data(as_text=True)
        self.assertIn("if (state.stale) p.set('stale', '1');", js)  # sent by browseParams and syncUrl
        for text in ("state.extraction", "extractionFilter", "applyExtractionFilter", "data-extraction"): self.assertNotIn(text, js)
        self.assertNotIn(".extraction-filter", css)
        self.assertIn("uiText('processingLabel'", js)  # footer shows the backlog count instead of the selection's new/old counts
        # The rows carry no extraction mark any more (no trailing "new/old" label); the footer status remains.
        self.assertNotIn("ext-mark", js); self.assertNotIn(".ext-mark", css)

    def test_extraction_columns_default_old_and_old_csv_loads(self):
        self.assertEqual(self.doggs.FIELDNAMES[-3:], ["extraction_method", "extracted_at", "classification_version"])
        legacy = [name for name in self.doggs.FIELDNAMES if name not in ("extraction_method", "extracted_at", "classification_version")]
        with self.doggs.CSV_PATH.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=legacy); writer.writeheader()
            writer.writerow({**dict.fromkeys(legacy, ""), "id": "old1", "stored_path": "2025/x.pdf", "location": "archive", "year": "2025"})
        row = self.doggs.read_rows()[0]
        self.assertEqual((row["extraction_method"], row["extracted_at"]), ("", ""))
        data = self.client.get("/api/index").json
        self.assertEqual(data["files"][0]["extraction_status"], "old")
        self.assertNotIn("extraction_counts", data)

    def test_classification_version_setting_stale_filter_and_marking(self):
        self.assertEqual(self.client.get("/api/settings").json["classification_version"], 1)
        self.assertEqual(self.client.post("/api/settings", json={"classification_version": "3"}).json["classification_version"], 3)
        self.assertEqual(self.client.post("/api/settings", json={"classification_version": "junk"}).json["classification_version"], 3)
        self.assertEqual(self.client.post("/api/settings", json={"classification_version": 0}).json["classification_version"], 1)
        self.client.post("/api/settings", json={"classification_version": 3})
        self.doggs.write_rows([self.row("cur", classification_version="3"), self.row("old", classification_version="2"), self.row("none")])
        data = self.client.get("/api/index?stale=1").json
        self.assertEqual({f["id"] for f in data["files"]}, {"old", "none"})
        self.assertEqual((data["stale_count"], data["classification_version"]), (2, 3))
        self.assertEqual({f["id"] for f in self.client.get("/api/index").json["files"]}, {"cur", "old", "none"})
        self.assertEqual(self.client.get("/api/file/old/details").json["classification_version"], "2")
        classified = self.doggs.mark_extraction({}, "claude-haiku-4-5"); self.assertEqual(classified["classification_version"], "3")
        scanned = self.doggs.mark_extraction({"classification_version": "2"}, "heuristic"); self.assertEqual(scanned["classification_version"], "2")

    def test_extraction_status_per_document_without_filter(self):
        method = self.doggs.current_extraction_method()
        self.doggs.write_rows([
            self.row("n1", extraction_method=method, extracted_at="2026-12-12T10:00:00+01:00"),
            self.row("n2", extraction_method=method, extracted_at="2026-12-12T10:01:00+01:00", year="2024"),
            self.row("o1", extraction_method="heuristic", extracted_at="2026-01-01T10:00:00+01:00"),
            self.row("o2"),
        ])
        ids = lambda query: {row["id"] for row in self.client.get("/api/index" + query).json["files"]}
        # The extraction control is gone: the old parameter no longer filters the list.
        self.assertEqual(ids(""), {"n1", "n2", "o1", "o2"})
        self.assertEqual(ids("?extraction=new"), {"n1", "n2", "o1", "o2"})
        self.assertEqual(ids("?extraction=old&years=2025"), {"n1", "o1", "o2"})
        everything = self.client.get("/api/index").json
        self.assertNotIn("extraction_counts", everything)
        self.assertEqual({row["id"]: row["extraction_status"] for row in everything["files"]}, {"n1": "new", "n2": "new", "o1": "old", "o2": "old"})
        with patch.object(self.doggs, "CLASSIFY_BACKEND", "heuristic"):  # method changed: Claude rows become old, heuristic rows new
            self.assertEqual({row["id"]: row["extraction_status"] for row in self.client.get("/api/index").json["files"]}["n1"], "old")

    def test_mark_extraction_sets_method_and_timezone_timestamp(self):
        from datetime import datetime
        row = self.doggs.mark_extraction({}, "heuristic")
        self.assertEqual(row["extraction_method"], "heuristic")
        self.assertIsNotNone(datetime.fromisoformat(row["extracted_at"]).tzinfo)
        with patch.object(self.doggs, "CLASSIFY_BACKEND", "ollama"): self.assertEqual(self.doggs.mark_extraction({})["extraction_method"], "ollama")
        with patch.object(self.doggs, "CLASSIFY_BACKEND", "claude"): self.assertEqual(self.doggs.current_extraction_method(), self.doggs.llm_claude.settings_from_env()["model"])

    def test_footer_is_compact_and_labels_are_short(self):
        css = self.client.get("/static/css/app.css").get_data(as_text=True)
        self.assertRegex(css, r"\.footer-bar \{[^}]*height: 32px")
        self.assertIn(".status-item[hidden] { display: none; }", css)  # display:inline-flex would otherwise defeat the hidden attribute
        i18n = self.client.get("/static/js/i18n.js").get_data(as_text=True)
        for text in ("classifyLabel: ({ label }) => `Classify: ${label}`", "pausePipeline: 'Pause'", "rescanLabelAll: 'Re-scan all'"):
            self.assertIn(text, i18n)
        js = self.client.get("/static/js/app.js").get_data(as_text=True)
        self.assertNotIn("'Pipeline · '", js); self.assertIn("uiText('processingLabel'", js)

    def test_footer_has_status_group_then_actions_group(self):
        html = self.client.get("/").get_data(as_text=True)
        footer = html[html.index('<footer class="statusbar">'):]
        status, actions = footer.index('class="footer-status"'), footer.index('class="footer-actions"')
        self.assertLess(status, actions)
        status_html, actions_html = footer[status:actions], footer[actions:footer.index('class="pipeline"')]
        for ident in ("ollamaItem", "classifyStatus", "processingTab", "unsupportedTab"):
            self.assertIn(f'id="{ident}"', status_html)
        for ident in ("pausePipeline", "scanNow", "reclassifyButton"):
            self.assertIn(f'id="{ident}"', actions_html); self.assertNotIn(f'id="{ident}"', status_html)
        order = [actions_html.index(f'id="{i}"') for i in ("pausePipeline", "scanNow", "reclassifyButton")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(actions_html.count('class="button'), 6)  # Pause, re-scan, stop, re-classify stop, tag review, re-classify

    def test_footer_title_is_the_only_toggle_and_has_no_section_jumps(self):
        html = self.client.get("/").get_data(as_text=True)
        footer = html[html.index('<footer class="statusbar">'):html.index('</footer>')]
        title = footer[footer.index('id="footerTitle"'):footer.index('class="footer-actions"')]
        self.assertNotIn("<button", title)  # the counters are plain text: one click on the footer title toggles the footer
        self.assertNotIn("data-tab", footer); self.assertNotIn("status-tab", html)
        js = self.client.get("/static/js/app.js").get_data(as_text=True)
        self.assertIn("$('footerTitle').onclick = () => togglePipeline();", js)
        self.assertIn("$('pipelineToggle').onclick = togglePipeline;", js)
        for name in ("selectPipelineTab", "pipelineTab", "tabProcessing", "tabUnsupported", "pipelineList"): self.assertNotIn(name, js)
        self.assertIn("tr.onclick = () => openPipelineDocument(r.id);", js)
        self.assertIn("setPipelineOpen(false);\n  const f = files.find", js)  # a row click closes the footer

    def test_js_has_no_global_t_and_first_run_check_fails_soft(self):
        import re
        root = Path(__file__).resolve().parents[1] / "static" / "js"
        i18n = (root / "i18n.js").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"^(?:const|let|var|function)\s+t\b", i18n, re.M))
        self.assertIn("window.uiText", i18n)
        for name in ("app.js", "reclassify.js"):
            self.assertIsNone(re.search(r"(?<![\w.$'\"])t\(", (root / name).read_text(encoding="utf-8")), name)
        app = (root / "app.js").read_text(encoding="utf-8")
        self.assertIn("setupStatusUnavailable", app)
        self.assertIn("AbortSignal.timeout", app)

    def test_pagination_bounds_payload_and_covers_all_documents(self):
        self.doggs.write_rows([self.row(str(i), stored_path=f"2025/doc-{i:04}.txt") for i in range(145)])
        first = self.client.get("/api/index").json
        self.assertEqual(len(first["files"]), 60)
        self.assertEqual(first["pagination"]["total"], 145)
        self.assertEqual(first["pagination"]["year_counts"], {"2025": 145})
        self.assertEqual(first["pagination"]["next_offset"], 60)
        all_ids = [row["id"] for row in first["files"]]
        offset = first["pagination"]["next_offset"]
        while offset is not None:
            page = self.client.get("/api/index", query_string={"offset": offset, "revision": first["revision"]}).json
            self.assertEqual(page["years"], first["years"])
            all_ids.extend(row["id"] for row in page["files"])
            offset = page["pagination"]["next_offset"]
        self.assertEqual(len(all_ids), 145)
        self.assertEqual(len(set(all_ids)), 145)
        self.assertEqual(all_ids[0], "144")
        self.assertEqual(all_ids[-1], "0")

    def test_pagination_collapses_duplicates_before_slicing(self):
        self.doggs.write_rows([
            self.row("copy", stored_path="2025/z-copy.pdf", file_hash="same", is_duplicate="1", duplicate_of="original"),
            self.row("other", stored_path="2025/m-other.pdf", file_hash="other"),
            self.row("original", stored_path="2025/a-original.pdf", file_hash="same"),
        ])
        first = self.client.get("/api/index?limit=1").json
        second = self.client.get("/api/index?limit=1&offset=1").json
        self.assertEqual(first["pagination"]["total"], 2)
        self.assertEqual(first["files"][0]["id"], "other")
        self.assertEqual(second["files"][0]["id"], "original")
        self.assertEqual(second["files"][0]["duplicate_count"], 1)
        self.assertIsNone(second["pagination"]["next_offset"])

    def test_selected_document_remains_available_outside_page(self):
        self.doggs.write_rows([self.row(str(i), stored_path=f"2025/doc-{i:04}.txt") for i in range(70)])
        data = self.client.get("/api/index?document=0").json
        self.assertNotIn("0", [row["id"] for row in data["files"]])
        self.assertEqual(data["selected_file"]["id"], "0")

    def test_unchanged_poll_avoids_filtering_and_response_payload(self):
        self.doggs.write_rows([self.row()])
        first = self.client.get("/api/index")
        with patch.object(self.doggs, "search_rows", side_effect=AssertionError("unexpected filtering")):
            poll = self.client.get("/api/index", headers={"If-None-Match": first.headers["ETag"]})
        self.assertEqual(poll.status_code, 304)
        self.assertEqual(poll.data, b"")
        self.doggs.write_rows([self.row(summary="changed")])
        changed = self.client.get("/api/index", headers={"If-None-Match": first.headers["ETag"]})
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed.headers["ETag"], first.headers["ETag"])

    def test_revision_rejects_paging_after_archive_or_settings_change(self):
        self.doggs.write_rows([self.row()])
        revision = self.client.get("/api/index").json["revision"]
        self.doggs.write_settings({"ignored_tags": ["bank"]})
        self.assertEqual(self.client.get("/api/index", query_string={"revision": revision, "offset": 60}).status_code, 409)

    def test_invalid_page_parameters_are_rejected(self):
        self.doggs.write_rows([])
        for query in ("limit=0", "limit=201", "limit=bad", "offset=-1", "offset=bad"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get("/api/index?" + query).status_code, 400)
        data = self.client.get("/api/index?offset=100").json
        self.assertEqual(data["files"], [])
        self.assertIsNone(data["pagination"]["next_offset"])

    def test_display_title_is_independent_of_filename_and_pdf_metadata(self):
        original = self.row(pdf_title="Embedded PDF title", summary="Existing summary")
        self.doggs.write_rows([original])
        response = self.client.post("/api/file/a", json={"display_title": "  Household\n electricity   bill  "})
        self.assertEqual(response.status_code, 200)
        saved = self.doggs.read_rows()[0]
        self.assertEqual(saved["display_title"], "Household electricity bill")
        for key in ("stored_path", "original_name", "file_hash", "pdf_title", "summary"):
            self.assertEqual(saved[key], original[key])
        document = self.client.get("/api/index?q=household").json["files"][0]
        self.assertEqual(document["title"], "Household electricity bill")
        self.assertEqual(document["name"], "invoice.pdf")
        self.assertIn("Household electricity bill", self.doggs.search_description(saved)[0])

    def test_clear_display_title_restores_automatic_title(self):
        self.doggs.write_rows([self.row(display_title="My title", pdf_title="Original title")])
        self.assertEqual(self.client.post("/api/file/a", json={"display_title": ""}).status_code, 200)
        self.assertEqual(self.client.get("/api/index").json["files"][0]["title"], "Original title")

    def test_automatic_title_uses_summary_before_unhelpful_filename(self):
        row = self.row(pdf_title="Untitled", stored_path="2025/scan-0001.pdf", summary="Electricity bill for February. Pay by March 1.")
        self.assertEqual(self.doggs.document_title(row), "Electricity bill for February.")
        row["summary"] = "A useful description " * 30
        self.assertLessEqual(len(self.doggs.document_title(row)), 100)
        row["summary"] = ""
        self.assertEqual(self.doggs.document_title(row), "scan 0001")

    def test_reextraction_preserves_custom_title(self):
        row = self.row(display_title="My permanent title", pdf_title="Embedded title")
        heuristic = {"classification": "document", "summary": "New extracted summary", "slug": "new", "tags": []}
        with patch.object(self.doggs, "choose_category", return_value=("rechnung", "manual")), patch.object(self.doggs, "match_rule", return_value=(None, [])):
            self.doggs.replace_extracted_result(row, heuristic, {}, "Document content", "scan.pdf")
        self.assertEqual(row["display_title"], "My permanent title")
        self.assertEqual(row["pdf_title"], "Embedded title")
        self.assertEqual(row["summary"], "New extracted summary")

    def test_title_schema_migration_keeps_existing_metadata(self):
        original = self.row(pdf_title="Original PDF title", summary="Original summary")
        fields = [key for key in self.doggs.FIELDNAMES if key != "display_title"]
        with self.doggs.CSV_PATH.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerow(original)
        saved = self.doggs.read_rows()[0]
        self.assertEqual(saved, original)
        self.assertEqual(saved["display_title"], "")

    def test_remove_quick_tag_keeps_document_tags_and_other_shortcuts(self):
        self.doggs.write_rows([self.row(tags="household")])
        self.doggs.write_settings({"favorite_tags": ["household", "bank"], "recent_tags": ["household", "tax"]})
        self.assertEqual(self.client.delete("/api/tags/household/quick").status_code, 200)
        settings = self.doggs.read_settings()
        self.assertEqual(settings["favorite_tags"], ["bank"])
        self.assertEqual(settings["recent_tags"], ["tax"])
        self.assertEqual(self.doggs.read_rows()[0]["tags"], "household")

    def test_renaming_quick_tag_updates_favorites_and_recent_aliases(self):
        self.doggs.write_settings({"favorite_tags": ["bank"], "recent_tags": ["bank", "tax"]})
        self.assertEqual(self.client.post("/api/tags/bank/rename", json={"canonical": "banking"}).status_code, 200)
        settings = self.doggs.read_settings()
        self.assertEqual(settings["favorite_tags"], ["banking"])
        self.assertEqual(settings["recent_tags"], ["banking", "tax"])
        self.assertEqual(self.client.delete("/api/tags/bank/quick").status_code, 200)
        self.assertEqual(self.doggs.read_settings()["favorite_tags"], [])

    def test_office_preview_returns_loading_then_pdf(self):
        root = Path(self.tmp.name)
        (root / "slide.pptx").write_bytes(b"synthetic Office document")
        self.doggs.write_rows([self.row(stored_path="slide.pptx")])
        with patch.object(self.doggs, "ARCHIVE_DIR", root), patch.object(self.doggs.OFFICE_PREVIEWS, "request", return_value=("rendering", None)):
            response = self.client.get("/preview?id=a")
            self.assertIn(b"Preparing document preview", response.data)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        pdf = root / "converted.pdf"
        with self.doggs.fitz.open() as doc:
            doc.new_page()
            doc.save(pdf)
        with patch.object(self.doggs, "ARCHIVE_DIR", root), patch.object(self.doggs.OFFICE_PREVIEWS, "request", return_value=("ready", pdf)):
            response = self.client.get("/preview?id=a")
            self.assertEqual(response.mimetype, "application/pdf")
            response.close()

    def test_office_thumbnail_never_starts_background_conversion(self):
        root = Path(self.tmp.name)
        (root / "slide.pptx").write_bytes(b"synthetic Office document")
        self.doggs.write_rows([self.row(stored_path="slide.pptx")])
        with patch.object(self.doggs, "ARCHIVE_DIR", root), patch.object(self.doggs, "THUMB_DIR", root / "thumbs"), patch.object(self.doggs.OFFICE_PREVIEWS, "cached", return_value=None), patch.object(self.doggs.OFFICE_PREVIEWS, "request", side_effect=AssertionError("Conversion must be on demand")):
            self.assertEqual(self.client.get("/thumb?id=a").status_code, 404)

    def test_office_conversion_failure_keeps_text_preview(self):
        root = Path(self.tmp.name)
        (root / "slide.pptx").write_bytes(b"synthetic Office document")
        self.doggs.write_rows([self.row(stored_path="slide.pptx")])
        with patch.object(self.doggs, "ARCHIVE_DIR", root), patch.object(self.doggs.OFFICE_PREVIEWS, "request", return_value=("failed", None)), patch.object(self.doggs, "read_document_text", return_value=("Fallback slide text", "")):
            response = self.client.get("/preview?id=a")
            self.assertIn(b"Fallback slide text", response.data)
            self.assertIn(b"Visual preview is unavailable", response.data)

    def test_remove_quick_tag_from_document_removes_custom_and_inferred_copies(self):
        self.doggs.write_rows([self.row(tokens="household bank", tags="household")])
        response = self.client.delete("/api/file/a/tags/household?kind=all")
        self.assertEqual(response.status_code, 200)
        tags = response.json["tags"]
        self.assertNotIn("household", [entry["value"] for entry in tags])
        self.assertIn("banking", [entry["value"] for entry in tags])


if __name__ == "__main__":
    unittest.main()
