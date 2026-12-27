"""Managed document uploads, OCR extraction, and reviewed search keywords."""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import shutil
import sqlite3
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import dedupe, skills, storage

LOGGER = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
DOCUMENTS_DIR = Path(os.environ.get("JOB_RADAR_DOCUMENTS_PATH", "data/documents"))
ALLOWED_TYPES = {
    ".pdf": "application/pdf",
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ),
    ".md": "text/markdown",
    ".txt": "text/plain",
}
# Docling converters keyed by the Tesseract command (None means OCR disabled).
_DOCUMENT_CONVERTERS: dict[str | None, Any] = {}
_KEYWORD_MODEL: Any | None = None
# A PDF text layer with at least this many real words skips Docling and OCR.
MIN_TEXT_LAYER_WORDS = 30
MAX_SKILL_KEYWORDS = 20
MAX_MODEL_KEYWORDS = 10
MAX_EXTRACTED_KEYWORDS = 25
SKILL_KEYWORD_SCORE = 1.0
# Generic resume filler that KeyBERT tends to surface as "key" phrases.
KEYWORD_FILLER_WORDS = frozenset(
    {
        "based",
        "experience",
        "faster",
        "helped",
        "improved",
        "including",
        "internal",
        "manual",
        "multiple",
        "reliably",
        "responsible",
        "sped",
        "teammate",
        "teammates",
        "used",
        "using",
        "various",
        "work",
        "worked",
        "working",
        "years",
    }
)
# Real nouns ending in "ly" that the adverb filter must keep.
_LY_NOUNS = frozenset({"anomaly", "apply", "assembly", "family", "reply", "supply"})
_REAL_WORD = re.compile(r"[A-Za-z][A-Za-z+#.\-]+")
_NUMERIC_TOKEN = re.compile(r"[\d.,%+\-/]+")

ERROR_SCANNED_PDF_NO_OCR = (
    "This PDF has no selectable text and OCR is not installed. Export a "
    "text-based PDF, or install Tesseract (brew install tesseract) and retry."
)
ERROR_NO_TEXT = (
    "No readable text was found in this document. Upload a text-based file "
    "and retry."
)
ERROR_TESSERACT_SETTING = (
    "The configured Tesseract path does not work. Fix "
    "JOB_RADAR_TESSERACT_CMD or remove it, then retry."
)
ERROR_CONVERTER_MISSING = (
    "Document conversion is not installed. Reinstall the project "
    "requirements, then retry."
)
ERROR_GENERIC = (
    "This document could not be processed. Check that the file opens "
    "correctly, then retry."
)


ERROR_LEGACY = (
    "This document failed with an older version of Job Radar. Try again: PDFs "
    "with selectable text no longer need OCR."
)
_FRIENDLY_ERRORS = {
    ERROR_SCANNED_PDF_NO_OCR, ERROR_NO_TEXT, ERROR_TESSERACT_SETTING,
    ERROR_CONVERTER_MISSING, ERROR_GENERIC,
}


def _public_error(error: Any) -> str | None:
    """Return a stored error safe to show, hiding legacy technical messages."""
    if not error:
        return None
    return str(error) if str(error) in _FRIENDLY_ERRORS else ERROR_LEGACY


class DocumentProcessingError(RuntimeError):
    """A processing failure whose message is safe to show to the user."""
_COMMON_TESSERACT_COMMANDS = (
    "/opt/homebrew/bin/tesseract",
    "/usr/local/bin/tesseract",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connection(*, read_only: bool = False) -> sqlite3.Connection:
    return storage.connect(dedupe.DATABASE_PATH, read_only=read_only)


def normalize_keyword(value: str) -> str:
    """Return the stable comparison form for a user-visible keyword."""
    normalized = " ".join(str(value).strip().lower().split())
    if not normalized:
        raise ValueError("keyword must not be empty")
    if len(normalized) > 80:
        raise ValueError("keyword must be 80 characters or fewer")
    return normalized


def _validate_document(filename: str, content: bytes) -> tuple[str, str]:
    safe_name = Path(filename).name.strip()
    if not safe_name or safe_name in {".", ".."}:
        raise ValueError("a valid filename is required")
    suffix = Path(safe_name).suffix.lower()
    if suffix not in ALLOWED_TYPES:
        raise ValueError("supported document types are PDF, DOCX, MD, and TXT")
    if not content:
        raise ValueError("document is empty")
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("document exceeds the 25 MiB upload limit")
    if suffix == ".pdf" and not content.startswith(b"%PDF-"):
        raise ValueError("uploaded file is not a valid PDF")
    if suffix == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                names = set(archive.namelist())
                uncompressed_size = sum(item.file_size for item in archive.infolist())
        except (zipfile.BadZipFile, OSError) as exc:
            raise ValueError("uploaded file is not a valid DOCX") from exc
        if "[Content_Types].xml" not in names or "word/document.xml" not in names:
            raise ValueError("uploaded file is not a valid DOCX")
        if uncompressed_size > MAX_DOCX_UNCOMPRESSED_BYTES:
            raise ValueError("DOCX expands beyond the safe processing limit")
    if suffix in {".md", ".txt"}:
        try:
            content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("Markdown and text documents must use UTF-8") from exc
    return safe_name, suffix


def create_document(filename: str, content: bytes) -> dict[str, Any]:
    """Validate and persist an upload in the queued state."""
    original_name, suffix = _validate_document(filename, content)
    document_id = uuid.uuid4().hex
    stored_name = f"{document_id}{suffix}"
    DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)
    target = DOCUMENTS_DIR / stored_name
    target.write_bytes(content)
    now = _now()
    connection = _connection()
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO documents(
                    document_id, original_name, stored_name, media_type,
                    content_hash, size_bytes, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (
                    document_id,
                    original_name,
                    stored_name,
                    ALLOWED_TYPES[suffix],
                    hashlib.sha256(content).hexdigest(),
                    len(content),
                    now,
                    now,
                ),
            )
    except Exception:
        target.unlink(missing_ok=True)
        raise
    finally:
        connection.close()
    return get_document(document_id)


def _tesseract_command() -> str | None:
    configured = os.environ.get("JOB_RADAR_TESSERACT_CMD", "").strip()
    commands = (configured,) if configured else (
        "tesseract",
        *_COMMON_TESSERACT_COMMANDS,
    )
    for command in commands:
        if resolved := shutil.which(command):
            return resolved
    if configured:
        LOGGER.warning("JOB_RADAR_TESSERACT_CMD is not an executable command")
        raise DocumentProcessingError(ERROR_TESSERACT_SETTING)
    return None


def _word_count(text: str) -> int:
    return len(_REAL_WORD.findall(text))


def _pdf_text_layer(path: Path) -> str:
    """Return the embedded PDF text layer, or an empty string when unreadable."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(path)
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as exc:  # noqa: BLE001 - fall back to Docling on any error
        LOGGER.info(
            "PDF text layer unavailable for %s: %s", path.name, type(exc).__name__
        )
        return ""


def _docling_converter(tesseract_command: str | None) -> Any:
    converter = _DOCUMENT_CONVERTERS.get(tesseract_command)
    if converter is not None:
        return converter
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions,
            TesseractCliOcrOptions,
        )
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as exc:
        LOGGER.error("Docling is not importable: %s", exc)
        raise DocumentProcessingError(ERROR_CONVERTER_MISSING) from exc

    options = PdfPipelineOptions()
    options.do_ocr = tesseract_command is not None
    if tesseract_command is not None:
        options.ocr_options = TesseractCliOcrOptions(
            lang=["eng"],
            tesseract_cmd=tesseract_command,
        )
    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )
    _DOCUMENT_CONVERTERS[tesseract_command] = converter
    return converter


def _is_ocr_unavailable(exc: BaseException) -> bool:
    return bool(re.search(r"tesseract|\bocr\b", str(exc), re.IGNORECASE))


def _docling_text(path: Path, tesseract_command: str | None) -> str:
    result = _docling_converter(tesseract_command).convert(path)
    return str(result.document.export_to_markdown())


def _convert_document(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".txt":
        return path.read_text(encoding="utf-8-sig")
    layer_text = ""
    if suffix == ".pdf":
        layer_text = _pdf_text_layer(path)
        if _word_count(layer_text) >= MIN_TEXT_LAYER_WORDS:
            return layer_text

    tesseract_command = _tesseract_command() if suffix == ".pdf" else None
    try:
        text = _docling_text(path, tesseract_command)
    except DocumentProcessingError:
        raise
    except Exception as exc:
        if not _is_ocr_unavailable(exc):
            raise
        if tesseract_command is None:
            raise DocumentProcessingError(ERROR_SCANNED_PDF_NO_OCR) from exc
        LOGGER.warning(
            "OCR failed for %s (%s); retrying without OCR",
            path.name,
            type(exc).__name__,
        )
        tesseract_command = None
        text = _docling_text(path, None)

    if text.strip():
        return text
    if layer_text.strip():
        return layer_text
    if suffix == ".pdf" and tesseract_command is None:
        raise DocumentProcessingError(ERROR_SCANNED_PDF_NO_OCR)
    raise DocumentProcessingError(ERROR_NO_TEXT)


def _phrase_tokens(phrase: str) -> set[str]:
    tokens = set(phrase.split())
    for token in tuple(tokens):
        if canonical := skills.canonical_term(token):
            tokens.add(canonical)
    if canonical := skills.canonical_term(phrase):
        tokens.add(canonical)
    return tokens


def _is_noise_phrase(phrase: str) -> bool:
    for token in phrase.split():
        if token in KEYWORD_FILLER_WORDS:
            return True
        if token.endswith("ly") and len(token) > 4 and token not in _LY_NOUNS:
            return True
        if _NUMERIC_TOKEN.fullmatch(token) or not any(c.isalpha() for c in token):
            return True
    return False


def _skill_keywords(text: str) -> list[tuple[str, float]]:
    result: list[tuple[str, float]] = []
    seen: set[str] = set()
    for term in skills.find_terms(text):
        try:
            keyword = normalize_keyword(skills.display_name(term))
        except ValueError:
            continue
        if keyword not in seen:
            result.append((keyword, SKILL_KEYWORD_SCORE))
            seen.add(keyword)
        if len(result) >= MAX_SKILL_KEYWORDS:
            break
    return result


def _model_candidates(text: str) -> list[tuple[str, float]]:
    global _KEYWORD_MODEL
    try:
        from keybert import KeyBERT
    except ImportError:
        LOGGER.warning("KeyBERT is not importable; using skill keywords only")
        return []
    if _KEYWORD_MODEL is None:
        _KEYWORD_MODEL = KeyBERT(model="all-MiniLM-L6-v2")
    candidates = _KEYWORD_MODEL.extract_keywords(
        text,
        keyphrase_ngram_range=(1, 2),
        stop_words="english",
        use_mmr=True,
        diversity=0.6,
        top_n=MAX_MODEL_KEYWORDS * 3,
    )
    return [(str(value), float(score)) for value, score in candidates]


def _extract_keywords(text: str) -> list[tuple[str, float]]:
    """Return reviewed-later keyword candidates: skills first, then KeyBERT.

    KeyBERT phrases are dropped when they contain filler words, "-ly" adverbs,
    or numbers, or when they share a word (or skill alias) with a phrase that
    was already kept, which removes overlapping n-grams and near-duplicates.
    """
    result = _skill_keywords(text)
    kept_tokens: set[str] = set()
    for keyword, _score in result:
        kept_tokens |= _phrase_tokens(keyword)
    seen = {keyword for keyword, _score in result}
    model_count = 0
    for value, score in _model_candidates(text):
        if model_count >= MAX_MODEL_KEYWORDS:
            break
        try:
            normalized = normalize_keyword(value)
        except ValueError:
            continue
        tokens = _phrase_tokens(normalized)
        if normalized in seen or _is_noise_phrase(normalized) or tokens & kept_tokens:
            continue
        result.append((normalized, min(score, SKILL_KEYWORD_SCORE - 0.01)))
        seen.add(normalized)
        kept_tokens |= tokens
        model_count += 1
    return result[:MAX_EXTRACTED_KEYWORDS]


def _user_error(exc: BaseException) -> str:
    if isinstance(exc, DocumentProcessingError):
        return str(exc)[:500]
    return ERROR_GENERIC


def process_document(document_id: str) -> None:
    """Convert one queued document and replace its unused extracted candidates.

    Keywords the user enabled or added by hand are kept across reprocessing.
    """
    connection = _connection()
    try:
        row = connection.execute(
            "SELECT stored_name FROM documents WHERE document_id = ?",
            (document_id,),
        ).fetchone()
        if not row:
            return
        with connection:
            connection.execute(
                """
                UPDATE documents
                SET status = 'processing', error = NULL, updated_at = ?
                WHERE document_id = ?
                """,
                (_now(), document_id),
            )
    finally:
        connection.close()

    try:
        text = _convert_document(DOCUMENTS_DIR / str(row[0]))
        if not text.strip():
            raise DocumentProcessingError(ERROR_NO_TEXT)
        keywords = _extract_keywords(text)
        now = _now()
        connection = _connection()
        try:
            with connection:
                connection.execute(
                    """
                    DELETE FROM document_keywords
                    WHERE document_id = ? AND source = 'extracted' AND enabled = 0
                    """,
                    (document_id,),
                )
                manual = {
                    str(item[0])
                    for item in connection.execute(
                        """
                        SELECT normalized_keyword FROM document_keywords
                        WHERE document_id = ?
                        """,
                        (document_id,),
                    )
                }
                connection.executemany(
                    """
                    INSERT INTO document_keywords(
                        document_id, keyword, normalized_keyword, source,
                        score, enabled, created_at, updated_at
                    ) VALUES (?, ?, ?, 'extracted', ?, 0, ?, ?)
                    """,
                    [
                        (document_id, keyword, keyword, score, now, now)
                        for keyword, score in keywords
                        if keyword not in manual
                    ],
                )
                connection.execute(
                    """
                    UPDATE documents
                    SET status = 'ready', error = NULL, updated_at = ?,
                        processed_at = ?
                    WHERE document_id = ?
                    """,
                    (now, now, document_id),
                )
        finally:
            connection.close()
    except Exception as exc:
        LOGGER.warning(
            "document %s processing failed: %s: %s",
            document_id,
            type(exc).__name__,
            exc,
            exc_info=not isinstance(exc, DocumentProcessingError),
        )
        connection = _connection()
        try:
            with connection:
                connection.execute(
                    """
                    UPDATE documents
                    SET status = 'failed', error = ?, updated_at = ?
                    WHERE document_id = ?
                    """,
                    (_user_error(exc), _now(), document_id),
                )
        finally:
            connection.close()


def retry_document(document_id: str) -> dict[str, Any]:
    """Re-queue a failed or ready document; the caller schedules processing.

    For a ready document this refreshes its suggestions with the current
    extractor while keeping enabled and manual keywords.
    """
    connection = _connection()
    try:
        with connection:
            cursor = connection.execute(
                """
                UPDATE documents
                SET status = 'queued', error = NULL, updated_at = ?
                WHERE document_id = ? AND status IN ('failed', 'ready')
                """,
                (_now(), document_id),
            )
            if cursor.rowcount != 1:
                exists = connection.execute(
                    "SELECT 1 FROM documents WHERE document_id = ?",
                    (document_id,),
                ).fetchone()
                if not exists:
                    raise ValueError("document not found")
                raise ValueError("only failed or ready documents can be reprocessed")
    finally:
        connection.close()
    return get_document(document_id)


def _keyword_rows(connection: sqlite3.Connection, document_id: str) -> list[dict[str, Any]]:
    cursor = connection.execute(
        """
        SELECT keyword_id, keyword, source, score, enabled, created_at, updated_at
        FROM document_keywords
        WHERE document_id = ?
        ORDER BY CASE source WHEN 'manual' THEN 0 ELSE 1 END,
                 score DESC, keyword_id
        """,
        (document_id,),
    )
    columns = [item[0] for item in cursor.description or []]
    return [
        {**dict(zip(columns, row)), "enabled": bool(row[4])}
        for row in cursor.fetchall()
    ]


def _document_from_row(
    connection: sqlite3.Connection, row: sqlite3.Row | tuple[Any, ...]
) -> dict[str, Any]:
    item = {
        "document_id": row[0],
        "original_name": row[1],
        "media_type": row[2],
        "content_hash": row[3],
        "size_bytes": row[4],
        "status": row[5],
        "error": _public_error(row[6]),
        "use_for_scraping": bool(row[7]),
        "created_at": row[8],
        "updated_at": row[9],
        "processed_at": row[10],
    }
    item["keywords"] = _keyword_rows(connection, str(row[0]))
    return item


_DOCUMENT_SELECT = """
    SELECT document_id, original_name, media_type, content_hash, size_bytes,
           status, error, use_for_scraping, created_at, updated_at, processed_at
    FROM documents
"""


def list_documents() -> list[dict[str, Any]]:
    connection = _connection()
    try:
        rows = connection.execute(
            f"{_DOCUMENT_SELECT} ORDER BY created_at DESC"
        ).fetchall()
        return [_document_from_row(connection, row) for row in rows]
    finally:
        connection.close()


def get_document(document_id: str) -> dict[str, Any]:
    connection = _connection()
    try:
        row = connection.execute(
            f"{_DOCUMENT_SELECT} WHERE document_id = ?", (document_id,)
        ).fetchone()
        if not row:
            raise ValueError("document not found")
        return _document_from_row(connection, row)
    finally:
        connection.close()


def set_document_enabled(document_id: str, enabled: bool) -> dict[str, Any]:
    connection = _connection()
    try:
        with connection:
            cursor = connection.execute(
                """
                UPDATE documents SET use_for_scraping = ?, updated_at = ?
                WHERE document_id = ?
                """,
                (int(enabled), _now(), document_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("document not found")
    finally:
        connection.close()
    return get_document(document_id)


def add_keyword(document_id: str, keyword: str, *, enabled: bool = True) -> dict[str, Any]:
    normalized = normalize_keyword(keyword)
    now = _now()
    connection = _connection()
    try:
        with connection:
            if not connection.execute(
                "SELECT 1 FROM documents WHERE document_id = ?", (document_id,)
            ).fetchone():
                raise ValueError("document not found")
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO document_keywords(
                        document_id, keyword, normalized_keyword, source,
                        score, enabled, created_at, updated_at
                    ) VALUES (?, ?, ?, 'manual', NULL, ?, ?, ?)
                    """,
                    (document_id, normalized, normalized, int(enabled), now, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("keyword already exists for this document") from exc
            if cursor.lastrowid is None:
                raise RuntimeError("keyword insert did not return an identifier")
            keyword_id = int(cursor.lastrowid)
    finally:
        connection.close()
    return get_keyword(document_id, keyword_id)


def get_keyword(document_id: str, keyword_id: int) -> dict[str, Any]:
    document = get_document(document_id)
    for keyword in document["keywords"]:
        if keyword["keyword_id"] == keyword_id:
            return keyword
    raise ValueError("keyword not found")


def update_keyword(
    document_id: str,
    keyword_id: int,
    *,
    keyword: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    updates: list[str] = []
    values: list[Any] = []
    if keyword is not None:
        normalized = normalize_keyword(keyword)
        updates.extend(("keyword = ?", "normalized_keyword = ?"))
        values.extend((normalized, normalized))
    if enabled is not None:
        updates.append("enabled = ?")
        values.append(int(enabled))
    if not updates:
        raise ValueError("provide keyword or enabled")
    updates.append("updated_at = ?")
    values.append(_now())
    values.extend((document_id, keyword_id))
    connection = _connection()
    try:
        with connection:
            try:
                cursor = connection.execute(
                    f"""
                    UPDATE document_keywords SET {', '.join(updates)}
                    WHERE document_id = ? AND keyword_id = ?
                    """,
                    values,
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("keyword already exists for this document") from exc
            if cursor.rowcount != 1:
                raise ValueError("keyword not found")
            connection.execute(
                "UPDATE documents SET updated_at = ? WHERE document_id = ?",
                (_now(), document_id),
            )
    finally:
        connection.close()
    return get_keyword(document_id, keyword_id)


def delete_keyword(document_id: str, keyword_id: int) -> None:
    connection = _connection()
    try:
        with connection:
            cursor = connection.execute(
                """
                DELETE FROM document_keywords
                WHERE document_id = ? AND keyword_id = ?
                """,
                (document_id, keyword_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("keyword not found")
            connection.execute(
                "UPDATE documents SET updated_at = ? WHERE document_id = ?",
                (_now(), document_id),
            )
    finally:
        connection.close()


def delete_document(document_id: str) -> None:
    connection = _connection()
    try:
        row = connection.execute(
            "SELECT stored_name FROM documents WHERE document_id = ?", (document_id,)
        ).fetchone()
        if not row:
            raise ValueError("document not found")
        with connection:
            connection.execute(
                "DELETE FROM documents WHERE document_id = ?", (document_id,)
            )
    finally:
        connection.close()
    (DOCUMENTS_DIR / str(row[0])).unlink(missing_ok=True)


def active_keywords() -> list[str]:
    """Return reviewed keywords in query-priority order without mutating state."""
    if not dedupe.DATABASE_PATH.is_file():
        return []
    try:
        connection = _connection(read_only=True)
        try:
            rows = connection.execute(
                """
                SELECT k.keyword, k.normalized_keyword
                FROM document_keywords k
                JOIN documents d ON d.document_id = k.document_id
                WHERE d.status = 'ready' AND d.use_for_scraping = 1
                  AND k.enabled = 1
                ORDER BY CASE k.source WHEN 'manual' THEN 0 ELSE 1 END,
                         k.score DESC, k.keyword_id
                """
            ).fetchall()
        finally:
            connection.close()
    except sqlite3.OperationalError:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for keyword, normalized in rows:
        if normalized not in seen:
            result.append(str(keyword))
            seen.add(str(normalized))
    return result


def pending_document_ids() -> list[str]:
    """Reset interrupted work and return documents that need processing."""
    connection = _connection()
    try:
        with connection:
            connection.execute(
                """
                UPDATE documents SET status = 'queued', updated_at = ?
                WHERE status = 'processing'
                """,
                (_now(),),
            )
            return [
                str(row[0])
                for row in connection.execute(
                    "SELECT document_id FROM documents WHERE status = 'queued' "
                    "ORDER BY created_at"
                ).fetchall()
            ]
    finally:
        connection.close()
