"""Document parser for PDF, DOCX, Markdown, and plain text files."""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

from docx import Document as DocxDocument
from docx.opc.exceptions import PackageNotFoundError
from pydantic import BaseModel, Field
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from apps.api.core.exceptions import AppError

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HORIZONTAL_WS_RE = re.compile(r"[ \t]+")
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


class ParseError(AppError):
    """Raised when a document is corrupt, unreadable, unsupported, or empty."""

    error_code = "PARSE_ERROR"
    status_code = 422
    message = "Failed to parse document content."


class ParsedSection(BaseModel):
    """A normalized structural text unit extracted from a document."""

    text: str
    page_number: int | None = None
    section_heading: str | None = None
    order: int = 0


class ParsedDocument(BaseModel):
    """Structured output of parsing a raw document."""

    filename: str
    content_type: str | None = None
    sections: list[ParsedSection] = Field(default_factory=list)


def normalize_text(raw: str) -> str:
    """Strip null/control bytes and normalize whitespace while preserving paragraphs."""
    cleaned = raw.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _CONTROL_CHAR_RE.sub("", cleaned)
    lines = [_HORIZONTAL_WS_RE.sub(" ", line).strip() for line in cleaned.split("\n")]
    joined = "\n".join(lines)
    joined = _EXCESS_NEWLINES_RE.sub("\n\n", joined)
    return joined.strip()


def _decode_utf8(raw_bytes: bytes) -> str:
    """Strictly decode UTF-8 (with optional BOM) without leaking raw bytes on error."""
    if b"\x00" in raw_bytes:
        raise ParseError("Text document contains null bytes and appears to be binary.")
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError("Document is not valid UTF-8 text.") from exc


def _parse_pdf(raw_bytes: bytes) -> list[ParsedSection]:
    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        if reader.is_encrypted and reader.decrypt("") == 0:
            raise ParseError("Encrypted PDF documents are not supported.")
        sections: list[ParsedSection] = []
        for page_num, page in enumerate(reader.pages, start=1):
            extracted = normalize_text(page.extract_text() or "")
            if extracted:
                sections.append(
                    ParsedSection(
                        text=extracted,
                        page_number=page_num,
                        order=len(sections),
                    )
                )
    except ParseError:
        raise
    except (PdfReadError, ValueError, EOFError, OSError, TypeError, KeyError) as exc:
        raise ParseError("Unable to parse PDF document.") from exc

    if not sections:
        raise ParseError("PDF document contains no extractable text.")
    return sections


def _parse_docx(raw_bytes: bytes) -> list[ParsedSection]:
    try:
        doc = DocxDocument(io.BytesIO(raw_bytes))
    except (PackageNotFoundError, zipfile.BadZipFile, ValueError, KeyError, OSError) as exc:
        raise ParseError("Unable to parse DOCX document.") from exc
    except Exception as exc:
        raise ParseError("Unable to parse DOCX document.") from exc

    sections: list[ParsedSection] = []
    current_heading: str | None = None
    buffer: list[str] = []

    def _flush() -> None:
        nonlocal buffer
        if not buffer:
            return
        combined = normalize_text("\n\n".join(buffer))
        buffer = []
        if combined:
            sections.append(
                ParsedSection(
                    text=combined,
                    section_heading=current_heading,
                    order=len(sections),
                )
            )

    for para in doc.paragraphs:
        text = normalize_text(para.text or "")
        if not text:
            continue
        style_name = (para.style.name if para.style is not None else "") or ""
        lowered_style = style_name.lower()
        if lowered_style.startswith("heading") or lowered_style == "title":
            _flush()
            current_heading = text
            buffer.append(text)
        else:
            buffer.append(text)

    for table in doc.tables:
        for row in table.rows:
            row_cells = [normalize_text(cell.text or "") for cell in row.cells]
            row_line = " | ".join(cell for cell in row_cells if cell)
            if row_line:
                buffer.append(row_line)

    _flush()

    if not sections:
        raise ParseError("DOCX document contains no extractable text.")
    return sections


def _parse_markdown(raw_bytes: bytes) -> list[ParsedSection]:
    decoded = _decode_utf8(raw_bytes)
    normalized = normalize_text(decoded)
    if not normalized:
        raise ParseError("Markdown document contains no extractable text.")

    sections: list[ParsedSection] = []
    current_heading: str | None = None
    buffer: list[str] = []

    def _flush() -> None:
        nonlocal buffer
        if not buffer:
            return
        combined = normalize_text("\n".join(buffer))
        buffer = []
        if combined:
            sections.append(
                ParsedSection(
                    text=combined,
                    section_heading=current_heading,
                    order=len(sections),
                )
            )

    for line in normalized.split("\n"):
        match = _MD_HEADING_RE.match(line)
        if match:
            _flush()
            current_heading = match.group(2).strip()
            buffer.append(line)
        else:
            buffer.append(line)

    _flush()

    if not sections:
        raise ParseError("Markdown document contains no extractable text.")
    return sections


def _parse_txt(raw_bytes: bytes) -> list[ParsedSection]:
    decoded = _decode_utf8(raw_bytes)
    normalized = normalize_text(decoded)
    if not normalized:
        raise ParseError("Text document contains no extractable text.")
    return [ParsedSection(text=normalized, order=0)]


def parse_document(
    raw_bytes: bytes,
    *,
    filename: str,
    content_type: str | None = None,
) -> ParsedDocument:
    """Parse raw document bytes into normalized structural sections."""
    if not raw_bytes:
        raise ParseError("Document is empty.")

    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        sections = _parse_pdf(raw_bytes)
    elif ext == ".docx":
        sections = _parse_docx(raw_bytes)
    elif ext == ".md":
        sections = _parse_markdown(raw_bytes)
    elif ext == ".txt":
        sections = _parse_txt(raw_bytes)
    else:
        raise ParseError(
            f"Unsupported document format '{ext or '<none>'}'.",
            error_code="UNSUPPORTED_FORMAT",
        )

    return ParsedDocument(
        filename=filename,
        content_type=content_type,
        sections=sections,
    )
