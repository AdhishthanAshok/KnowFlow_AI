"use client";

import React from "react";
import { AlertTriangle, CheckCircle2, FileText, Globe, ShieldAlert } from "lucide-react";
import { WorkflowRunResponse } from "@/lib/api";

interface ComplianceFinding {
  document_id?: string;
  chunk_id?: string;
  severity?: string;
  rationale?: string;
  claim?: string | null;
}

interface ComplianceReportPayload {
  status?: string;
  summary?: string;
  findings?: ComplianceFinding[];
}

function getVerdictStyle(verdict: string): React.CSSProperties {
  switch (verdict) {
    case "PASS":
      return {
        backgroundColor: "var(--status-success-bg)",
        color: "var(--status-success-text)",
        borderColor: "var(--status-success-border)",
      };
    case "NEEDS_REVIEW":
      return {
        backgroundColor: "var(--status-warning-bg)",
        color: "var(--status-warning-text)",
        borderColor: "var(--status-warning-border)",
      };
    case "VIOLATION":
      return {
        backgroundColor: "var(--status-error-bg)",
        color: "var(--status-error-text)",
        borderColor: "var(--status-error-border)",
      };
    default:
      return {
        backgroundColor: "#EAE6DC",
        color: "#30312E",
        borderColor: "#DDDAD0",
      };
  }
}

function getSeverityStyle(severity: string): React.CSSProperties {
  const s = severity.toLowerCase();
  if (s === "critical" || s === "high") {
    return {
      backgroundColor: "var(--status-error-bg)",
      color: "var(--status-error-text)",
      borderColor: "var(--status-error-border)",
    };
  }
  if (s === "medium") {
    return {
      backgroundColor: "var(--status-warning-bg)",
      color: "var(--status-warning-text)",
      borderColor: "var(--status-warning-border)",
    };
  }
  return {
    backgroundColor: "#EAE6DC",
    color: "#30312E",
    borderColor: "#DDDAD0",
  };
}

export function WorkflowRunOutput({ run }: { run: WorkflowRunResponse }) {
  const output = run.output_payload;

  if (!output && !run.pending_action_payload) {
    return null;
  }

  // Render policy_triage compliance report if output_payload has status/findings
  if (run.workflow_type === "policy_triage" && output) {
    const report = output as ComplianceReportPayload;
    const verdict = typeof report.status === "string" ? report.status : null;
    const summary = typeof report.summary === "string" ? report.summary : null;
    const findings = Array.isArray(report.findings) ? report.findings : [];

    if (verdict || summary || findings.length > 0) {
      return (
        <div
          style={{
            border: "1px solid #DDDAD0",
            backgroundColor: "#F5F2EA",
            borderRadius: 8,
            padding: 14,
            display: "flex",
            flexDirection: "column",
            gap: 12,
          }}
        >
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              flexWrap: "wrap",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 600, fontSize: 13 }}>
              {verdict === "PASS" ? (
                <CheckCircle2 size={15} style={{ color: "var(--status-success-text)" }} />
              ) : verdict === "VIOLATION" ? (
                <ShieldAlert size={15} style={{ color: "var(--status-error-text)" }} />
              ) : (
                <AlertTriangle size={15} style={{ color: "var(--status-warning-text)" }} />
              )}
              <span>Compliance Report</span>
            </div>

            {verdict && (
              <span
                style={{
                  ...getVerdictStyle(verdict),
                  border: "1px solid",
                  borderRadius: 6,
                  padding: "2px 8px",
                  fontSize: 11.5,
                  fontWeight: 600,
                }}
              >
                {verdict}
              </span>
            )}
          </div>

          {summary && (
            <p style={{ margin: 0, fontSize: 13, lineHeight: 1.55, color: "#30312E" }}>
              {summary}
            </p>
          )}

          {findings.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <div style={{ fontSize: 12, fontWeight: 600, color: "#77766F" }}>
                Findings ({findings.length})
              </div>
              {findings.map((finding, idx) => (
                <div
                  key={`${finding.chunk_id ?? "finding"}-${idx}`}
                  style={{
                    backgroundColor: "#FBFAF6",
                    border: "1px solid #DDDAD0",
                    borderRadius: 6,
                    padding: 10,
                    display: "flex",
                    flexDirection: "column",
                    gap: 6,
                  }}
                >
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 8,
                    }}
                  >
                    <span className="kf-mono" style={{ fontSize: 11, color: "#77766F" }}>
                      doc: {finding.document_id ?? "—"} · chunk: {finding.chunk_id ?? "—"}
                    </span>
                    {finding.severity && (
                      <span
                        style={{
                          ...getSeverityStyle(finding.severity),
                          border: "1px solid",
                          borderRadius: 6,
                          padding: "1px 6px",
                          fontSize: 11,
                          fontWeight: 600,
                          textTransform: "uppercase",
                        }}
                      >
                        {finding.severity}
                      </span>
                    )}
                  </div>
                  {finding.claim && (
                    <div style={{ fontSize: 12, color: "#77766F" }}>
                      Claim: {finding.claim}
                    </div>
                  )}
                  {finding.rationale && (
                    <div style={{ fontSize: 13, color: "#30312E", lineHeight: 1.5 }}>
                      {finding.rationale}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      );
    }
  }

  // Render knowledge_to_action output_payload if present
  if (output) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <div style={{ fontSize: 13, fontWeight: 600, color: "#30312E" }}>
          Workflow Output
        </div>
        <pre
          className="kf-mono"
          style={{
            margin: 0,
            padding: 12,
            borderRadius: 8,
            backgroundColor: "#F5F2EA",
            border: "1px solid #DDDAD0",
            fontSize: 12,
            overflowX: "auto",
          }}
        >
          {JSON.stringify(output, null, 2)}
        </pre>
      </div>
    );
  }

  return null;
}

export function PendingActionSummary({
  payload,
}: {
  payload: Record<string, unknown>;
}) {
  const targetUrl =
    typeof payload.target_webhook_url === "string"
      ? payload.target_webhook_url
      : typeof payload.webhook_url === "string"
      ? payload.webhook_url
      : null;
  const summary =
    typeof payload.action_summary === "string"
      ? payload.action_summary
      : typeof payload.summary === "string"
      ? payload.summary
      : null;
  const citations = Array.isArray(payload.citations) ? payload.citations : [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      {targetUrl && (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 6,
            fontSize: 12.5,
            color: "#30312E",
          }}
        >
          <Globe size={14} style={{ color: "#78856A", flexShrink: 0 }} />
          <span style={{ fontWeight: 600 }}>Target URL:</span>
          <span className="kf-mono" style={{ wordBreak: "break-all" }}>
            {targetUrl}
          </span>
        </div>
      )}

      {summary && (
        <div style={{ fontSize: 13, color: "#30312E", lineHeight: 1.5 }}>{summary}</div>
      )}

      {citations.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <div style={{ fontSize: 12, fontWeight: 600, color: "#77766F" }}>
            Grounded Citations ({citations.length})
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
            {citations.map((cit, idx) => {
              const c = cit as Record<string, unknown>;
              return (
                <span
                  key={idx}
                  className="kf-mono"
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 4,
                    padding: "2px 8px",
                    borderRadius: 6,
                    backgroundColor: "#FBFAF6",
                    border: "1px solid #DDDAD0",
                    fontSize: 11,
                    color: "#30312E",
                  }}
                >
                  <FileText size={11} />
                  {String(c.document_title ?? c.document_id ?? "doc")} #
                  {String(c.chunk_index ?? c.chunk_id ?? idx)}
                </span>
              );
            })}
          </div>
        </div>
      )}

      <pre
        className="kf-mono"
        style={{
          margin: 0,
          padding: 10,
          borderRadius: 6,
          backgroundColor: "var(--bg-surface)",
          border: "1px solid var(--border-subtle)",
          fontSize: 12,
          overflowX: "auto",
        }}
      >
        {JSON.stringify(payload, null, 2)}
      </pre>
    </div>
  );
}
