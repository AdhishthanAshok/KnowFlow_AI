"""Deterministic, token-aware recursive text chunker with overlap and tiny-chunk merging."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from apps.worker.ingestion.parser import ParsedDocument, ParsedSection

DEFAULT_TARGET_TOKENS = 500
DEFAULT_OVERLAP_TOKENS = 50
DEFAULT_MIN_TOKENS = 40

_TOKEN_RE = re.compile(r"\w+|[^\w\s]")
_SEPARATORS: tuple[str, ...] = ("\n\n", "\n", ". ", " ")


def count_tokens(text: str) -> int:
    """Deterministically count word and punctuation tokens without network access."""
    if not text:
        return 0
    return len(_TOKEN_RE.findall(text))


class TextChunk(BaseModel):
    """A single chunk ready for embedding and persistence in document_chunks."""

    chunk_index: int = Field(ge=0)
    content: str
    token_count: int = Field(ge=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


def _split_by_separator(text: str, sep: str) -> list[str]:
    """Split text on separator while keeping sentence punctuation attached where appropriate."""
    if sep == ". ":
        parts = text.split(". ")
        result: list[str] = []
        for idx, part in enumerate(parts):
            piece = f"{part}." if idx < len(parts) - 1 and not part.endswith(".") else part
            if piece.strip():
                result.append(piece.strip())
        return result
    return [part.strip() for part in text.split(sep) if part.strip()]


def _split_recursive(
    text: str,
    *,
    target_tokens: int,
    token_counter: Callable[[str], int],
    sep_index: int = 0,
) -> list[str]:
    """Recursively split text into segments each fitting within target_tokens."""
    stripped = text.strip()
    if not stripped:
        return []
    if token_counter(stripped) <= target_tokens:
        return [stripped]

    if sep_index >= len(_SEPARATORS):
        # Fallback: split by individual token spans if no separator worked.
        matches = list(_TOKEN_RE.finditer(stripped))
        if len(matches) <= target_tokens:
            return [stripped]
        pieces: list[str] = []
        for start_idx in range(0, len(matches), target_tokens):
            end_idx = min(start_idx + target_tokens, len(matches))
            char_start = matches[start_idx].start()
            char_end = matches[end_idx - 1].end()
            piece = stripped[char_start:char_end].strip()
            if piece:
                pieces.append(piece)
        return pieces

    sep = _SEPARATORS[sep_index]
    parts = _split_by_separator(stripped, sep)
    if len(parts) <= 1:
        return _split_recursive(
            stripped,
            target_tokens=target_tokens,
            token_counter=token_counter,
            sep_index=sep_index + 1,
        )

    segments: list[str] = []
    for part in parts:
        if token_counter(part) <= target_tokens:
            segments.append(part)
        else:
            segments.extend(
                _split_recursive(
                    part,
                    target_tokens=target_tokens,
                    token_counter=token_counter,
                    sep_index=sep_index + 1,
                )
            )
    return segments


def _tail_overlap_text(
    text: str,
    *,
    overlap_tokens: int,
    token_counter: Callable[[str], int],
) -> str:
    """Extract a trailing slice of at most overlap_tokens from text."""
    if overlap_tokens <= 0 or not text:
        return ""
    words = text.split()
    if not words:
        return ""
    selected: list[str] = []
    for word in reversed(words):
        candidate = " ".join([word, *selected])
        if token_counter(candidate) > overlap_tokens and selected:
            break
        selected.insert(0, word)
        if token_counter(candidate) >= overlap_tokens:
            break
    return " ".join(selected).strip()


def _pack_section_chunks(
    section: ParsedSection,
    *,
    target_tokens: int,
    overlap_tokens: int,
    token_counter: Callable[[str], int],
) -> list[tuple[str, int, int]]:
    """Pack a section's recursive segments into overlapping chunks with char offsets."""
    segments = _split_recursive(
        section.text,
        target_tokens=target_tokens,
        token_counter=token_counter,
    )
    if not segments:
        return []

    raw_chunks: list[str] = []
    current_parts: list[str] = []

    for seg in segments:
        candidate = "\n\n".join([*current_parts, seg]) if current_parts else seg
        if current_parts and token_counter(candidate) > target_tokens:
            completed = "\n\n".join(current_parts).strip()
            raw_chunks.append(completed)
            overlap = _tail_overlap_text(
                completed,
                overlap_tokens=overlap_tokens,
                token_counter=token_counter,
            )
            if overlap and token_counter(f"{overlap}\n\n{seg}") <= target_tokens:
                current_parts = [overlap, seg]
            else:
                current_parts = [seg]
        else:
            current_parts.append(seg)

    if current_parts:
        raw_chunks.append("\n\n".join(current_parts).strip())

    # Compute deterministic character offsets within section.text.
    results: list[tuple[str, int, int]] = []
    search_from = 0
    for chunk_text in raw_chunks:
        anchor = chunk_text[: min(40, len(chunk_text))]
        idx = section.text.find(anchor, max(0, search_from - 200))
        if idx == -1:
            idx = max(0, search_from)
        char_end = min(len(section.text), idx + len(chunk_text))
        results.append((chunk_text, idx, char_end))
        search_from = char_end
    return results


def chunk_document(
    parsed: ParsedDocument,
    *,
    target_tokens: int = DEFAULT_TARGET_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
    min_tokens: int = DEFAULT_MIN_TOKENS,
    base_metadata: dict[str, Any] | None = None,
    token_counter: Callable[[str], int] = count_tokens,
) -> list[TextChunk]:
    """Chunk a ParsedDocument deterministically while preserving and merging metadata."""
    if target_tokens <= 0:
        raise ValueError("target_tokens must be positive.")
    if overlap_tokens < 0 or overlap_tokens >= target_tokens:
        raise ValueError("overlap_tokens must be >= 0 and < target_tokens.")
    if min_tokens < 0 or min_tokens > target_tokens:
        raise ValueError("min_tokens must be between 0 and target_tokens.")

    base = dict(base_metadata) if base_metadata is not None else {}

    pending: list[dict[str, Any]] = []
    for section in parsed.sections:
        packed = _pack_section_chunks(
            section,
            target_tokens=target_tokens,
            overlap_tokens=overlap_tokens,
            token_counter=token_counter,
        )
        for content, char_start, char_end in packed:
            meta: dict[str, Any] = {
                **base,
                "source_filename": parsed.filename,
                "char_start": char_start,
                "char_end": char_end,
            }
            if parsed.content_type is not None:
                meta["content_type"] = parsed.content_type
            if section.page_number is not None:
                meta["page_number"] = section.page_number
            if section.section_heading is not None:
                meta["section"] = section.section_heading
                meta["section_heading"] = section.section_heading

            pending.append(
                {
                    "content": content,
                    "token_count": max(1, token_counter(content)),
                    "metadata": meta,
                }
            )

    if not pending:
        return []

    # Merge tiny chunks (< min_tokens) into an adjacent chunk.
    merged: list[dict[str, Any]] = []
    max_merged_tokens = target_tokens + min_tokens
    idx = 0
    while idx < len(pending):
        item = pending[idx]
        if item["token_count"] < min_tokens:
            if merged and merged[-1]["token_count"] + item["token_count"] <= max_merged_tokens:
                prev = merged[-1]
                combined_text = f"{prev['content']}\n\n{item['content']}".strip()
                prev["content"] = combined_text
                prev["token_count"] = max(1, token_counter(combined_text))
                if (
                    item["metadata"].get("section") == prev["metadata"].get("section")
                    and item["metadata"].get("page_number") == prev["metadata"].get("page_number")
                ):
                    prev["metadata"]["char_end"] = max(
                        prev["metadata"]["char_end"],
                        item["metadata"]["char_end"],
                    )
                idx += 1
                continue
            if idx + 1 < len(pending):
                nxt = pending[idx + 1]
                combined_text = f"{item['content']}\n\n{nxt['content']}".strip()
                nxt["content"] = combined_text
                nxt["token_count"] = max(1, token_counter(combined_text))
                nxt["metadata"]["char_start"] = item["metadata"]["char_start"]
                idx += 1
                continue
        merged.append(item)
        idx += 1

    return [
        TextChunk(
            chunk_index=chunk_idx,
            content=entry["content"],
            token_count=entry["token_count"],
            metadata=entry["metadata"],
        )
        for chunk_idx, entry in enumerate(merged)
    ]
