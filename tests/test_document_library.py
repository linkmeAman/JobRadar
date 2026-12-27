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
        document_library._DOCUMENT_CONVERTERS.clear()

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_database_path
        document_library.DOCUMENTS_DIR = self.original_documents_dir
        document_library._DOCUMENT_CONVERTERS.clear()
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

    def _converter_patch(self, *texts: str, error: Exception | None = None):
        converters = []
        for index, text in enumerate(texts):
            result = MagicMock()
            result.document.export_to_markdown.return_value = text
            convert = MagicMock(return_value=result)
            if error is not None and index == 0:
                convert.side_effect = error
            converters.append(MagicMock(convert=convert))
        return patch(
            "docling.document_converter.DocumentConverter",
            side_effect=converters,
        )

    @staticmethod
    def _pdf_options(converter: MagicMock, call: int = -1) -> object:
        options = converter.call_args_list[call].kwargs["format_options"]
        return next(iter(options.values())).pipeline_options

    def test_pdf_converter_uses_discovered_tesseract_command(self) -> None:
        with self._converter_patch("Python backend") as converter, patch(
            "job_radar.document_library._pdf_text_layer", return_value=""
        ), patch(
            "job_radar.document_library.shutil.which",
            return_value="/opt/homebrew/bin/tesseract",
        ):
            text = document_library._convert_document(Path("profile.pdf"))

        self.assertEqual(text, "Python backend")
        pdf_options = self._pdf_options(converter)
        self.assertTrue(pdf_options.do_ocr)
        self.assertEqual(pdf_options.ocr_options.lang, ["eng"])
        self.assertEqual(
            pdf_options.ocr_options.tesseract_cmd,
            "/opt/homebrew/bin/tesseract",
        )

    def test_text_pdf_does_not_require_tesseract(self) -> None:
        with self._converter_patch("Python backend") as converter, patch(
            "job_radar.document_library._pdf_text_layer", return_value=""
        ), patch(
            "job_radar.document_library.shutil.which",
            return_value=None,
        ):
            text = document_library._convert_document(Path("profile.pdf"))

        self.assertEqual(text, "Python backend")
        self.assertFalse(self._pdf_options(converter).do_ocr)

    def test_pdf_text_layer_skips_docling_and_ocr(self) -> None:
        layer = " ".join(["Python backend engineer building services"] * 8)
        with self._converter_patch("unused") as converter, patch(
            "job_radar.document_library._pdf_text_layer", return_value=layer
        ), patch(
            "job_radar.document_library.shutil.which", return_value=None
        ) as which:
            text = document_library._convert_document(Path("resume.pdf"))

        self.assertEqual(text, layer)
        converter.assert_not_called()
        which.assert_not_called()

    def test_pdf_text_layer_is_read_with_pypdf(self) -> None:
        page = MagicMock()
        page.extract_text.return_value = "Python backend"
        with patch("pypdf.PdfReader", return_value=MagicMock(pages=[page])):
            text = document_library._pdf_text_layer(Path("resume.pdf"))
        self.assertEqual(text, "Python backend")
        with patch("pypdf.PdfReader", side_effect=ValueError("broken")):
            self.assertEqual(
                document_library._pdf_text_layer(Path("resume.pdf")), ""
            )

    def test_short_text_layer_is_fallback_when_docling_finds_nothing(self) -> None:
        with self._converter_patch(""), patch(
            "job_radar.document_library._pdf_text_layer",
            return_value="Python backend",
        ), patch("job_radar.document_library.shutil.which", return_value=None):
            text = document_library._convert_document(Path("resume.pdf"))
        self.assertEqual(text, "Python backend")

    def test_ocr_failure_retries_without_ocr(self) -> None:
        error = RuntimeError(
            "Tesseract is not available, aborting: [Errno 2] No such file "
            "pipeline_options.ocr_options.tesseract_cmd"
        )
        with self._converter_patch(
            "", "Python backend", error=error
        ) as converter, patch(
            "job_radar.document_library._pdf_text_layer", return_value=""
        ), patch(
            "job_radar.document_library.shutil.which",
            return_value="/usr/local/bin/tesseract",
        ):
            text = document_library._convert_document(Path("resume.pdf"))

        self.assertEqual(text, "Python backend")
        self.assertEqual(converter.call_count, 2)
        self.assertTrue(self._pdf_options(converter, 0).do_ocr)
        self.assertFalse(self._pdf_options(converter, 1).do_ocr)

    def test_scanned_pdf_without_tesseract_has_actionable_error(self) -> None:
        with self._converter_patch(""), patch(
            "job_radar.document_library._pdf_text_layer", return_value=""
        ), patch(
            "job_radar.document_library.shutil.which",
            return_value=None,
        ):
            with self.assertRaises(document_library.DocumentProcessingError) as raised:
                document_library._convert_document(Path("scan.pdf"))
        self.assertEqual(
            str(raised.exception), document_library.ERROR_SCANNED_PDF_NO_OCR
        )

    def test_tesseract_failure_is_stored_as_friendly_error(self) -> None:
        document = document_library.create_document(
            "resume.pdf", b"%PDF-1.4 placeholder"
        )
        error = RuntimeError(
            "Tesseract is not available, aborting: [Errno 2] "
            "pipeline_options.ocr_options.tesseract_cmd"
        )
        with self._converter_patch("", error=error), patch(
            "job_radar.document_library._pdf_text_layer", return_value=""
        ), patch(
            "job_radar.document_library.shutil.which", return_value=None
        ), self.assertLogs("job_radar.document_library", level="WARNING"):
            document_library.process_document(document["document_id"])

        failed = document_library.get_document(document["document_id"])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(
            failed["error"], document_library.ERROR_SCANNED_PDF_NO_OCR
        )
        self.assertNotIn("pipeline_options", failed["error"])
        self.assertNotIn("RuntimeError", failed["error"])

    def test_processing_failure_is_visible_and_safe(self) -> None:
        document = document_library.create_document("notes.md", b"# Notes")
        with patch(
            "job_radar.document_library._convert_document",
            side_effect=RuntimeError("internal option detail"),
        ), self.assertLogs("job_radar.document_library", level="WARNING") as logs:
            document_library.process_document(document["document_id"])
        failed = document_library.get_document(document["document_id"])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error"], document_library.ERROR_GENERIC)
        self.assertIn("internal option detail", "\n".join(logs.output))
        self.assertEqual(document_library.active_keywords(), [])

    def test_retry_requeues_failed_document(self) -> None:
        document = document_library.create_document("notes.txt", b"Python")
        document_id = document["document_id"]
        with self.assertRaisesRegex(ValueError, "only failed or ready documents"):
            document_library.retry_document(document_id)  # still queued
        with patch(
            "job_radar.document_library._convert_document",
            side_effect=document_library.DocumentProcessingError("nope"),
        ), self.assertLogs("job_radar.document_library", level="WARNING"):
            document_library.process_document(document_id)

        retried = document_library.retry_document(document_id)
        self.assertEqual(retried["status"], "queued")
        self.assertIsNone(retried["error"])
        self.assertIn(document_id, document_library.pending_document_ids())
        with self.assertRaisesRegex(ValueError, "only failed or ready documents"):
            document_library.retry_document(document_id)
        with self.assertRaisesRegex(ValueError, "document not found"):
            document_library.retry_document("missing")

        with patch(
            "job_radar.document_library._extract_keywords",
            return_value=[("python", 1.0)],
        ):
            document_library.process_document(document_id)
        self.assertEqual(
            document_library.get_document(document_id)["status"], "ready"
        )

    def test_refreshing_a_ready_document_keeps_enabled_and_manual_keywords(self) -> None:
        document = document_library.create_document("notes.txt", b"Python")
        document_id = document["document_id"]
        with patch(
            "job_radar.document_library._extract_keywords",
            return_value=[("python", 1.0), ("noisy phrase", 0.4)],
        ):
            document_library.process_document(document_id)
        python = next(
            item for item in document_library.get_document(document_id)["keywords"]
            if item["keyword"] == "python"
        )
        document_library.update_keyword(document_id, python["keyword_id"], enabled=True)
        document_library.add_keyword(document_id, "platform engineering")

        self.assertEqual(document_library.retry_document(document_id)["status"], "queued")
        with patch(
            "job_radar.document_library._extract_keywords",
            return_value=[("python", 1.0), ("fastapi", 1.0)],
        ):
            document_library.process_document(document_id)

        keywords = {
            item["keyword"]: item
            for item in document_library.get_document(document_id)["keywords"]
        }
        self.assertEqual(set(keywords), {"python", "platform engineering", "fastapi"})
        self.assertTrue(keywords["python"]["enabled"])
        self.assertFalse(keywords["fastapi"]["enabled"])

    def test_reprocessing_skips_keywords_already_added_manually(self) -> None:
        document = document_library.create_document("notes.txt", b"Python")
        document_library.add_keyword(document["document_id"], "python")
        with patch(
            "job_radar.document_library._extract_keywords",
            return_value=[("python", 1.0), ("fastapi", 1.0)],
        ):
            document_library.process_document(document["document_id"])
        ready = document_library.get_document(document["document_id"])
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(
            [(item["keyword"], item["source"]) for item in ready["keywords"]],
            [("python", "manual"), ("fastapi", "extracted")],
        )

    def test_keyword_candidates_rank_skills_and_filter_noise(self) -> None:
        text = (
            "Built Python services on PostgreSQL and Kubernetes for "
            "distributed systems; integrated an LLM provider. Reliably sped "
            "database queries for the observability team in 2023."
        )
        model_output = [
            ("reliably sped database", 0.71),
            ("teammate internal llm", 0.69),
            ("sped database", 0.68),
            ("faster queries manual", 0.66),
            ("systems dbms", 0.65),
            ("work llm provider", 0.64),
            ("distributed systems dbms", 0.63),
            ("postgres tuning", 0.62),
            ("2023", 0.61),
            ("query optimization", 0.6),
            ("query planner", 0.58),
            ("anomaly detection", 0.55),
            ("query optimization", 0.5),
        ]
        with patch(
            "job_radar.document_library._model_candidates",
            return_value=model_output,
        ):
            keywords = document_library._extract_keywords(text)

        names = [name for name, _score in keywords]
        self.assertEqual(
            names,
            [
                "python",
                "postgresql",
                "kubernetes",
                "distributed systems",
                "observability",
                "llms",
                "query optimization",
                "anomaly detection",
            ],
        )
        scores = [score for _name, score in keywords]
        self.assertTrue(all(score == 1.0 for score in scores[:6]))
        self.assertTrue(all(score < 1.0 for score in scores[6:]))

    def test_keyword_candidates_are_capped(self) -> None:
        model_output = [(f"topic{index} area{index}", 0.5) for index in range(40)]
        with patch(
            "job_radar.document_library._model_candidates",
            return_value=model_output,
        ):
            keywords = document_library._extract_keywords("plain prose")
        self.assertEqual(len(keywords), document_library.MAX_MODEL_KEYWORDS)

    def test_keybert_uses_bigrams_and_mmr(self) -> None:
        model = MagicMock()
        model.extract_keywords.return_value = [("event sourcing", 0.4)]
        with patch.object(document_library, "_KEYWORD_MODEL", model):
            keywords = document_library._extract_keywords("Event sourcing")
        kwargs = model.extract_keywords.call_args.kwargs
        self.assertEqual(kwargs["keyphrase_ngram_range"], (1, 2))
        self.assertTrue(kwargs["use_mmr"])
        self.assertGreaterEqual(kwargs["diversity"], 0.5)
        self.assertIn(("event sourcing", 0.4), keywords)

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


class PublicErrorTests(unittest.TestCase):
    def test_legacy_technical_errors_are_not_shown(self) -> None:
        raw = "RuntimeError: Tesseract is not available, aborting: [Errno 2] ..."
        self.assertEqual(document_library._public_error(raw), document_library.ERROR_LEGACY)
        self.assertEqual(
            document_library._public_error(document_library.ERROR_NO_TEXT),
            document_library.ERROR_NO_TEXT,
        )
        self.assertIsNone(document_library._public_error(None))
