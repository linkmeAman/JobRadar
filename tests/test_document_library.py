"""Tests for managed document uploads and reviewed keywords."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from job_radar import dedupe, document_library, storage


class DocumentLibraryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        root = Path(self.temporary_directory.name)
        self.original_database_path = dedupe.DATABASE_PATH
        self.original_documents_dir = document_library.DOCUMENTS_DIR
        dedupe.DATABASE_PATH = root / "jobs.db"
        document_library.DOCUMENTS_DIR = root / "documents"
        document_library._DOCUMENT_CONVERTER = None

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_database_path
        document_library.DOCUMENTS_DIR = self.original_documents_dir
        document_library._DOCUMENT_CONVERTER = None
        self.temporary_directory.cleanup()

    def test_schema_migration_creates_document_tables(self) -> None:
        connection = storage.connect(dedupe.DATABASE_PATH)
        try:
            names = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            version = connection.execute(
                "SELECT MAX(version) FROM schema_version"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertIn("documents", names)
        self.assertIn("document_keywords", names)
        self.assertEqual(version, storage.SCHEMA_VERSION)

    def test_process_review_and_active_keyword_priority(self) -> None:
        document = document_library.create_document(
            "profile.txt", b"Python Kubernetes backend"
        )
        self.assertEqual(document["status"], "queued")
        self.assertFalse(document["use_for_scraping"])

        with patch(
            "job_radar.document_library._convert_document",
            return_value="Python Kubernetes backend",
        ), patch(
            "job_radar.document_library._extract_keywords",
            return_value=[("python", 0.9), ("backend systems", 0.7)],
        ):
            document_library.process_document(document["document_id"])

        ready = document_library.get_document(document["document_id"])
        self.assertEqual(ready["status"], "ready")
        self.assertFalse(ready["keywords"][0]["enabled"])
        extracted = ready["keywords"][0]
        document_library.update_keyword(
            document["document_id"], extracted["keyword_id"], enabled=True
        )
        document_library.add_keyword(
            document["document_id"], "  Kubernetes  ", enabled=True
        )
        document_library.set_document_enabled(document["document_id"], True)

        self.assertEqual(
            document_library.active_keywords(), ["kubernetes", "python"]
        )

    def test_pdf_converter_uses_discovered_tesseract_command(self) -> None:
        result = MagicMock()
        result.document.export_to_markdown.return_value = "Python backend"
        with patch(
            "docling.document_converter.DocumentConverter",
            return_value=MagicMock(convert=MagicMock(return_value=result)),
        ) as converter, patch(
            "job_radar.document_library.shutil.which",
            return_value="/opt/homebrew/bin/tesseract",
        ):
            text = document_library._convert_document(Path("profile.pdf"))

        self.assertEqual(text, "Python backend")
        options = converter.call_args.kwargs["format_options"]
        pdf_options = next(iter(options.values())).pipeline_options
        self.assertTrue(pdf_options.do_ocr)
        self.assertEqual(pdf_options.ocr_options.lang, ["eng"])
        self.assertEqual(
            pdf_options.ocr_options.tesseract_cmd,
            "/opt/homebrew/bin/tesseract",
        )

    def test_text_pdf_does_not_require_tesseract(self) -> None:
        result = MagicMock()
        result.document.export_to_markdown.return_value = "Python backend"
        with patch(
            "docling.document_converter.DocumentConverter",
            return_value=MagicMock(convert=MagicMock(return_value=result)),
        ) as converter, patch(
            "job_radar.document_library.shutil.which",
            return_value=None,
        ):
            text = document_library._convert_document(Path("profile.pdf"))

        self.assertEqual(text, "Python backend")
        options = converter.call_args.kwargs["format_options"]
        pdf_options = next(iter(options.values())).pipeline_options
        self.assertFalse(pdf_options.do_ocr)

    def test_scanned_pdf_without_tesseract_has_actionable_error(self) -> None:
        result = MagicMock()
        result.document.export_to_markdown.return_value = ""
        with patch(
            "docling.document_converter.DocumentConverter",
            return_value=MagicMock(convert=MagicMock(return_value=result)),
        ), patch(
            "job_radar.document_library.shutil.which",
            return_value=None,
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Tesseract OCR is unavailable",
            ):
                document_library._convert_document(Path("scan.pdf"))

    def test_processing_failure_is_visible_and_safe(self) -> None:
        document = document_library.create_document("notes.md", b"# Notes")
        with patch(
            "job_radar.document_library._convert_document",
            side_effect=RuntimeError("OCR unavailable"),
        ):
            document_library.process_document(document["document_id"])
        failed = document_library.get_document(document["document_id"])
        self.assertEqual(failed["status"], "failed")
        self.assertIn("OCR unavailable", failed["error"])
        self.assertEqual(document_library.active_keywords(), [])

    def test_validation_rejects_unsupported_and_mismatched_files(self) -> None:
        with self.assertRaisesRegex(ValueError, "supported document types"):
            document_library.create_document("resume.doc", b"legacy")
        with self.assertRaisesRegex(ValueError, "valid PDF"):
            document_library.create_document("resume.pdf", b"not a pdf")
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            document_library.create_document("notes.txt", b"\xff\xfe")

    def test_delete_removes_file_and_keyword_rows(self) -> None:
        document = document_library.create_document("notes.txt", b"backend")
        stored_files = list(document_library.DOCUMENTS_DIR.iterdir())
        self.assertEqual(len(stored_files), 1)
        document_library.add_keyword(document["document_id"], "backend")
        document_library.delete_document(document["document_id"])
        self.assertFalse(stored_files[0].exists())
        with self.assertRaisesRegex(ValueError, "document not found"):
            document_library.get_document(document["document_id"])
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            count = connection.execute(
                "SELECT COUNT(*) FROM document_keywords"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
