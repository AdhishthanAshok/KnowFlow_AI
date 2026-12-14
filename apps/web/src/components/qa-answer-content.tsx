"use client";

import React from "react";
import { QACitation } from "@/lib/api";

interface QAAnswerContentProps {
  answer: string;
  citations: QACitation[];
  selectedCitationId: string | null;
  drawerOpen: boolean;
  onSelectCitation: (chunkId: string) => void;
}

const UUID_CITATION_REGEX =
  /\[(?:doc_id\s*=\s*)?([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(?:\s*[:|,]\s*|\s+)(?:chunk_id\s*=\s*)?([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\]/g;

const BOLD_REGEX = /\*\*([^*]+)\*\*/g;

function buildCitationMap(citations: QACitation[]): Map<string, { index: number; citation: QACitation }> {
  const map = new Map<string, { index: number; citation: QACitation }>();
  citations.forEach((citation, idx) => {
    const key = `${citation.document_id.toLowerCase()}:${citation.chunk_id.toLowerCase()}`;
    map.set(key, { index: idx + 1, citation });
  });
  return map;
}

function renderInlineSegments(
  text: string,
  citationMap: Map<string, { index: number; citation: QACitation }>,
  selectedCitationId: string | null,
  drawerOpen: boolean,
  onSelectCitation: (chunkId: string) => void,
  keyPrefix: string
): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  // First pass: split by [document_id:chunk_id]
  UUID_CITATION_REGEX.lastIndex = 0;
  while ((match = UUID_CITATION_REGEX.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(
        ...renderBoldSegments(
          text.slice(lastIndex, match.index),
          `${keyPrefix}-txt-${lastIndex}`
        )
      );
    }

    const docId = match[1].toLowerCase();
    const chunkId = match[2].toLowerCase();
    const found = citationMap.get(`${docId}:${chunkId}`);

    if (found) {
      const isSelected = drawerOpen && selectedCitationId === found.citation.chunk_id;
      nodes.push(
        <button
          key={`${keyPrefix}-cit-${match.index}`}
          type="button"
          onClick={() => onSelectCitation(found.citation.chunk_id)}
          title={`${found.citation.document_title} (chunk #${found.citation.chunk_index})`}
          style={{
            display: "inline-flex",
            alignItems: "center",
            justifyContent: "center",
            padding: "1px 6px",
            margin: "0 2px",
            borderRadius: "6px",
            border: isSelected ? "1px solid #78856A" : "1px solid #D8D3C6",
            backgroundColor: isSelected ? "#78856A" : "#EAE6DC",
            color: isSelected ? "#FBFAF6" : "#4E5744",
            fontSize: "11.5px",
            fontWeight: 600,
            lineHeight: 1.4,
            verticalAlign: "baseline",
            cursor: "pointer",
            transition: "background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease",
          }}
        >
          [{found.index}]
        </button>
      );
    }
    // Unmatched UUID brackets are intentionally stripped so raw UUIDs never appear.
    lastIndex = UUID_CITATION_REGEX.lastIndex;
  }

  if (lastIndex < text.length) {
    nodes.push(
      ...renderBoldSegments(text.slice(lastIndex), `${keyPrefix}-txt-${lastIndex}`)
    );
  }

  return nodes;
}

function renderBoldSegments(text: string, keyPrefix: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  BOLD_REGEX.lastIndex = 0;
  while ((match = BOLD_REGEX.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index));
    }
    nodes.push(
      <strong
        key={`${keyPrefix}-b-${match.index}`}
        style={{ fontWeight: 600, color: "#30312E" }}
      >
        {match[1]}
      </strong>
    );
    lastIndex = BOLD_REGEX.lastIndex;
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex));
  }

  return nodes;
}

export function QAAnswerContent({
  answer,
  citations,
  selectedCitationId,
  drawerOpen,
  onSelectCitation,
}: QAAnswerContentProps) {
  const citationMap = React.useMemo(() => buildCitationMap(citations), [citations]);

  // Split into blocks separated by blank lines, then parse lists & paragraphs safely
  const lines = answer.split(/\r?\n/);
  const blocks: React.ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Skip empty lines
    if (line.trim() === "") {
      i++;
      continue;
    }

    // Bullet list (- item or * item)
    if (/^\s*[-*]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*]\s+/, ""));
        i++;
      }
      blocks.push(
        <ul
          key={`ul-${i}`}
          style={{
            margin: 0,
            paddingLeft: 20,
            display: "flex",
            flexDirection: "column",
            gap: 4,
          }}
        >
          {items.map((item, idx) => (
            <li key={`li-${i}-${idx}`} style={{ lineHeight: 1.6 }}>
              {renderInlineSegments(
                item,
                citationMap,
                selectedCitationId,
                drawerOpen,
                onSelectCitation,
                `ul-${i}-${idx}`
              )}
            </li>
          ))}
        </ul>
      );
      continue;
    }

    // Numbered list (1. item)
    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, ""));
        i++;
      }
      blocks.push(
        <ol
          key={`ol-${i}`}
          style={{
            margin: 0,
            paddingLeft: 20,
            display: "flex",
            flexDirection: "column",
            gap: 4,
          }}
        >
          {items.map((item, idx) => (
            <li key={`oli-${i}-${idx}`} style={{ lineHeight: 1.6 }}>
              {renderInlineSegments(
                item,
                citationMap,
                selectedCitationId,
                drawerOpen,
                onSelectCitation,
                `ol-${i}-${idx}`
              )}
            </li>
          ))}
        </ol>
      );
      continue;
    }

    // Paragraph: collect consecutive non-empty, non-list lines
    const paraLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !/^\s*[-*]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i])
    ) {
      paraLines.push(lines[i]);
      i++;
    }

    blocks.push(
      <p key={`p-${i}`} style={{ margin: 0, lineHeight: 1.6 }}>
        {paraLines.map((pLine, idx) => (
          <React.Fragment key={`pl-${i}-${idx}`}>
            {idx > 0 && <br />}
            {renderInlineSegments(
              pLine,
              citationMap,
              selectedCitationId,
              drawerOpen,
              onSelectCitation,
              `p-${i}-${idx}`
            )}
          </React.Fragment>
        ))}
      </p>
    );
  }

  return (
    <div
      style={{
        fontSize: 14,
        lineHeight: 1.6,
        color: "var(--text-primary)",
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      {blocks}
    </div>
  );
}
