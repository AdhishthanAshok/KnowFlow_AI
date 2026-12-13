"""Unit tests for document parsing, whitespace normalization, and token-aware chunking."""

from __future__ import annotations

import io
import uuid

import pytest
from docx import Document as DocxDocument
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from apps.worker.ingestion.chunker import chunk_document, count_tokens
from apps.worker.ingestion.parser import ParseError, normalize_text, parse_document


def _build_pdf_bytes(pages_text: list[str]) -> bytes:
    """Create a valid multi-page PDF in memory with extractable text streams."""
    writer = PdfWriter()
    for text in pages_text:
        page = writer.add_blank_page(width=612, height=792)
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font_dict)
        resources = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        page[NameObject("/Resources")] = resources

        safe_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({safe_text}) Tj ET".encode("ascii"))
        stream_ref = writer._add_object(stream)
        page[NameObject("/Contents")] = stream_ref

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_docx_bytes() -> bytes:
    """Create a valid DOCX in memory with headings, paragraphs, and a table."""
    doc = DocxDocument()
    doc.add_heading("Access Control Policy", level=1)
    doc.add_paragraph("All production systems require multi-factor authentication.")
    doc.add_heading("Data Retention", level=2)
    doc.add_paragraph("Customer audit logs are retained for 90 days.")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Log Type"
    table.rows[0].cells[1].text = "Retention"

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_normalize_text_collapses_whitespace_and_strips_control_bytes() -> None:
    raw = "Hello   world\x00!\r\n\r\n\r\nSecond\t\tparagraph.\x07"
    normalized = normalize_text(raw)
    assert normalized == "Hello world!\n\nSecond paragraph."


def test_parse_pdf_preserves_page_numbers() -> None:
    pdf_bytes = _build_pdf_bytes(["First page policy", "Second page retention"])
    parsed = parse_document(
        pdf_bytes,
        filename="policy.pdf",
        content_type="application/pdf",
    )
    assert parsed.filename == "policy.pdf"
    assert len(parsed.sections) == 2
    assert parsed.sections[0].page_number == 1
    assert "First page policy" in parsed.sections[0].text
    assert parsed.sections[1].page_number == 2
    assert "Second page retention" in parsed.sections[1].text


def test_parse_docx_preserves_section_headings_and_tables() -> None:
    docx_bytes = _build_docx_bytes()
    parsed = parse_document(
        docx_bytes,
        filename="security.docx",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert len(parsed.sections) == 2
    assert parsed.sections[0].section_heading == "Access Control Policy"
    assert "multi-factor authentication" in parsed.sections[0].text
    assert parsed.sections[1].section_heading == "Data Retention"
    assert "90 days" in parsed.sections[1].text
    assert "Log Type | Retention" in parsed.sections[1].text


def test_parse_markdown_and_txt_preserve_sections_and_normalize() -> None:
    md_bytes = (
        b"# Overview\n\nKnowFlow AI   supports\n\n\n\nmulti-tenant RAG.\n"
        b"## Security\nStrict isolation."
    )
    parsed_md = parse_document(md_bytes, filename="readme.md", content_type="text/markdown")
    assert len(parsed_md.sections) == 2
    assert parsed_md.sections[0].section_heading == "Overview"
    assert "KnowFlow AI supports" in parsed_md.sections[0].text
    assert parsed_md.sections[1].section_heading == "Security"
    assert "Strict isolation." in parsed_md.sections[1].text

    txt_bytes = b"Line one.\r\n\r\nLine two   with   spaces."
    parsed_txt = parse_document(txt_bytes, filename="notes.txt", content_type="text/plain")
    assert len(parsed_txt.sections) == 1
    assert parsed_txt.sections[0].text == "Line one.\n\nLine two with spaces."


def test_parse_corrupt_empty_and_unsupported_files_raise_parse_error() -> None:
    with pytest.raises(ParseError):
        parse_document(b"", filename="empty.txt")

    with pytest.raises(ParseError) as pdf_exc:
        parse_document(b"%PDF-corrupt-binary-\x80\xff\xfe", filename="broken.pdf")
    assert "\\x80" not in str(pdf_exc.value)

    with pytest.raises(ParseError):
        parse_document(b"not-a-zip-docx", filename="broken.docx")

    with pytest.raises(ParseError):
        parse_document(b"\xff\xfe\x00\x00", filename="binary.txt")

    with pytest.raises(ParseError) as fmt_exc:
        parse_document(b"hello", filename="archive.zip")
    assert fmt_exc.value.error_code == "UNSUPPORTED_FORMAT"


def test_chunk_document_respects_token_bounds_overlap_tiny_merge_and_determinism() -> None:
    # Build ~1150 tokens of prose followed by a short 15-token trailing section.
    sentences = [
        f"Sentence {i} describes tenant isolation and audit logging policies."
        for i in range(115)
    ]
    long_section_text = " ".join(sentences)
    md_content = (
        f"# Main Policy\n\n{long_section_text}\n\n"
        "# Addendum\n\nShort trailing note with fifteen tokens total for merge verification."
    ).encode()

    parsed = parse_document(md_content, filename="long_policy.md", content_type="text/markdown")
    doc_id = str(uuid.uuid4())
    base_meta = {"document_id": doc_id}

    chunks_run1 = chunk_document(
        parsed,
        target_tokens=500,
        overlap_tokens=50,
        min_tokens=40,
        base_metadata=base_meta,
    )
    chunks_run2 = chunk_document(
        parsed,
        target_tokens=500,
        overlap_tokens=50,
        min_tokens=40,
        base_metadata=base_meta,
    )

    assert chunks_run1 == chunks_run2
    assert base_meta == {"document_id": doc_id}
    assert len(chunks_run1) >= 3

    for idx, chunk in enumerate(chunks_run1):
        assert chunk.chunk_index == idx
        assert chunk.token_count >= 40
        assert chunk.token_count <= 540
        assert chunk.metadata["document_id"] == doc_id
        assert chunk.metadata["source_filename"] == "long_policy.md"
        assert "section" in chunk.metadata
        assert chunk.metadata["char_end"] > chunk.metadata["char_start"]

    # Verify overlap between first two chunks
    first_tail_words = chunks_run1[0].content.split()[-10:]
    assert any(word in chunks_run1[1].content for word in first_tail_words)

    # Verify trailing short section was merged rather than left as < 40 token chunk
    assert "Short trailing note" in chunks_run1[-1].content
    assert count_tokens(chunks_run1[-1].content) >= 40
