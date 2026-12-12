"""iWork package folders with an Index.zip (Pages 2013+ layout): packing, text extraction, zip safety and the status view.
Only synthetic fixtures built in a temp dir are used; OCR and the Claude CLI are never started."""
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

XML = "<document><p>Mietvertrag Musterstrasse 5</p><p>Kaution 1500 Euro</p></document>"


def index_zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items(): archive.writestr(name, data)
    return buffer.getvalue()


class IWorkBundleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory(prefix="doggs-iwork-tests-")
        root = Path(cls.storage.name)
        env = {key: str(root / key.lower()) for key in ("INCOMING_DIR", "ARCHIVE_DIR", "DATA_DIR", "ERROR_DIR", "DUPLICATE_DIR", "TRASH_DIR", "THUMB_DIR")}
        env.update(CSV_PATH=str(root / "index.csv"), SETTINGS_PATH=str(root / "settings.json"), SEARCH_DB_PATH=str(root / "search.sqlite"), AI_MODE="heuristic")
        with patch.dict(os.environ, env):
            import app
        cls.doggs = app

    @classmethod
    def tearDownClass(cls): cls.storage.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=self.storage.name)
        self.addCleanup(self.tmp.cleanup)
        self.incoming = Path(self.tmp.name) / "incoming"; self.incoming.mkdir()
        patcher = patch.multiple(self.doggs, INCOMING_DIR=self.incoming, ARCHIVE_DIR=Path(self.tmp.name) / "archive")
        patcher.start(); self.addCleanup(patcher.stop)

    def bundle(self, name="Vertrag.pages", index=None, extra=True):
        folder = self.incoming / name; folder.mkdir()
        if index is not None: (folder / "Index.zip").write_bytes(index)
        if extra:
            (folder / "Metadata").mkdir(); (folder / "Metadata" / "Properties.plist").write_bytes(b"plist")
            (folder / "Data").mkdir(); (folder / "Data" / "image.png").write_bytes(b"png")
            (folder / "preview.jpg").write_bytes(b"jpg")
        return folder

    def test_index_zip_bundle_is_packed_and_text_extracted(self):
        folder = self.bundle(index=index_zip({"index.xml": XML}))
        files, unsupported = self.doggs.incoming_files()
        self.assertEqual((files, unsupported), ([folder], []))
        self.assertTrue(folder.is_file() and zipfile.is_zipfile(folder))
        with zipfile.ZipFile(folder) as archive: self.assertIn("Index.zip", archive.namelist()); self.assertIn("preview.jpg", archive.namelist())
        text = self.doggs.formats.iwork_text(folder)
        self.assertIn("Kaution 1500 Euro", text); self.assertIn("Musterstrasse 5", text)
        self.assertEqual(self.doggs.formats.iwork_preview_image(folder), b"jpg")

    def test_status_listing_matches_scan_for_valid_bundle(self):
        folder = self.bundle(index=index_zip({"index.xml": XML}))
        files, unsupported = self.doggs.incoming_files(pack=False)
        self.assertEqual((files, unsupported), ([folder], []))
        self.assertTrue(folder.is_dir())  # listing never modifies the inbox

    def test_path_traversal_index_zip_is_rejected(self):
        for bad in ("../evil.txt", "/abs/evil.txt", "a/../../evil.txt", "C:/evil.txt", "a\\..\\evil.txt"):
            with self.subTest(name=bad):
                folder = self.bundle(index=index_zip({"index.xml": XML, bad: "x"}))
                files, unsupported = self.doggs.incoming_files()
                self.assertEqual(files, []); self.assertTrue(folder.is_dir())  # left untouched, not packed
                self.assertEqual(len(unsupported), 1); self.assertIn("unsafe path", unsupported[0])
                import shutil; shutil.rmtree(folder)
        # And formats.iwork_text refuses an already packed file carrying such an Index.zip.
        packed = Path(self.tmp.name) / "evil.pages"
        with zipfile.ZipFile(packed, "w") as archive: archive.writestr("Index.zip", index_zip({"../evil.txt": "x"}))
        with self.assertRaises(ValueError): self.doggs.formats.iwork_text(packed)
        self.assertFalse((Path(self.tmp.name) / "evil.txt").exists())

    def test_corrupt_index_zip_is_unsupported(self):
        self.bundle(index=b"not a zip")
        files, unsupported = self.doggs.incoming_files(pack=False)
        self.assertEqual(files, []); self.assertIn("Index.zip is not a valid zip file", unsupported[0])

    def test_unsupported_folder_is_not_waiting_in_status(self):
        self.bundle("Leer.pages", extra=False)  # empty
        self.bundle("Fremd.numbers", index=None)  # no Index.zip / Index / index.xml
        valid = self.bundle("Gut.pages", index=index_zip({"index.xml": XML}))
        response = self.doggs.app.test_client().get("/api/status")
        pipeline = response.get_json()["pipeline"]
        self.assertEqual([item["name"] for item in pipeline["waiting"]], ["Gut.pages"]); self.assertEqual(pipeline["waiting_count"], 1)
        self.assertEqual(pipeline["unsupported_count"], 2)
        self.assertEqual(len(pipeline["unsupported"]), 2)
        self.assertTrue(any("Leer.pages" in item and "empty iWork package folder" in item for item in pipeline["unsupported"]))
        self.assertTrue(any("Fremd.numbers" in item and "no Index.zip" in item for item in pipeline["unsupported"]))
        # The real scan agrees with the status view.
        files, skipped = self.doggs.incoming_files()
        self.assertEqual(files, [valid]); self.assertEqual(len(skipped), 2)


if __name__ == "__main__": unittest.main()
