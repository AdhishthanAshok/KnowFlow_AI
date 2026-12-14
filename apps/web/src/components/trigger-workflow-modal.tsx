"use client";

import React, { useState } from "react";
import { Loader2, Play, ShieldAlert, X } from "lucide-react";
import { ApiError, WorkflowType, workflowsApi } from "@/lib/api";

interface TriggerWorkflowModalProps {
  open: boolean;
  onClose: () => void;
  onCreated: (runId: string) => void;
}

function generateIdempotencyKey(workflowType: WorkflowType): string {
  const rand =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().slice(0, 8)
      : Math.random().toString(36).slice(2, 10);
  return `${workflowType}-${Date.now()}-${rand}`;
}

export function TriggerWorkflowModal({
  open,
  onClose,
  onCreated,
}: TriggerWorkflowModalProps) {
  const [workflowType, setWorkflowType] = useState<WorkflowType>("policy_triage");
  const [idempotencyKey, setIdempotencyKey] = useState(() =>
    generateIdempotencyKey("policy_triage")
  );

  // policy_triage fields
  const [subject, setSubject] = useState("");
  const [submissionText, setSubmissionText] = useState("");
  const [policyCategory, setPolicyCategory] = useState("");

  // knowledge_to_action fields
  const [goal, setGoal] = useState("");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [urgency, setUrgency] = useState<"low" | "medium" | "high">("medium");

  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<{
    errorCode: string;
    message: string;
    requestId?: string | null;
  } | null>(null);

  if (!open) {
    return null;
  }

  function handleTypeChange(nextType: WorkflowType) {
    setWorkflowType(nextType);
    setIdempotencyKey(generateIdempotencyKey(nextType));
    setError(null);
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (isSubmitting) return;

    const key = idempotencyKey.trim() || generateIdempotencyKey(workflowType);
    let inputPayload: Record<string, unknown>;

    if (workflowType === "policy_triage") {
      if (!subject.trim() || !submissionText.trim()) {
        setError({
          errorCode: "VALIDATION_ERROR",
          message: "Subject and submission text are required for policy_triage.",
        });
        return;
      }
      inputPayload = {
        subject: subject.trim(),
        submission_text: submissionText.trim(),
        ...(policyCategory.trim() ? { policy_category: policyCategory.trim() } : {}),
      };
    } else {
      if (!goal.trim() || !webhookUrl.trim()) {
        setError({
          errorCode: "VALIDATION_ERROR",
          message: "Goal and target webhook URL are required for knowledge_to_action.",
        });
        return;
      }
      inputPayload = {
        goal: goal.trim(),
        target_webhook_url: webhookUrl.trim(),
        urgency,
      };
    }

    setIsSubmitting(true);
    setError(null);

    try {
      const res = await workflowsApi.create({
        workflow_type: workflowType,
        idempotency_key: key,
        input_payload: inputPayload,
      });
      onCreated(res.run_id);
      onClose();
    } catch (err) {
      if (err instanceof ApiError) {
        setError({
          errorCode: err.errorCode,
          message: err.message,
          requestId: err.requestId,
        });
      } else {
        setError({
          errorCode: "UNKNOWN_ERROR",
          message:
            err instanceof Error ? err.message : "Failed to trigger workflow run.",
        });
      }
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="trigger-workflow-title"
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 50,
        backgroundColor: "rgba(48, 49, 46, 0.35)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: 16,
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget && !isSubmitting) {
          onClose();
        }
      }}
    >
      <div
        className="kf-card"
        style={{
          width: "100%",
          maxWidth: 540,
          maxHeight: "90vh",
          overflowY: "auto",
          backgroundColor: "#FBFAF6",
          border: "1px solid #DDDAD0",
          borderRadius: 10,
          padding: 20,
          display: "flex",
          flexDirection: "column",
          gap: 16,
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            paddingBottom: 12,
            borderBottom: "1px solid #DDDAD0",
          }}
        >
          <div>
            <h2 id="trigger-workflow-title" className="kf-h2" style={{ margin: 0 }}>
              Trigger Workflow
            </h2>
            <p className="kf-muted" style={{ margin: "2px 0 0", fontSize: 12 }}>
              Enqueue a tenant-scoped background workflow run.
            </p>
          </div>
          <button
            type="button"
            aria-label="Close modal"
            onClick={onClose}
            disabled={isSubmitting}
            style={{
              border: "none",
              background: "transparent",
              cursor: "pointer",
              padding: 4,
              borderRadius: 6,
              color: "#77766F",
              display: "flex",
            }}
          >
            <X size={16} />
          </button>
        </div>

        {error && (
          <div
            role="alert"
            style={{
              backgroundColor: "var(--status-error-bg)",
              border: "1px solid var(--status-error-border)",
              color: "var(--status-error-text)",
              borderRadius: 8,
              padding: "10px 12px",
              fontSize: 12.5,
              display: "flex",
              flexDirection: "column",
              gap: 4,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 600 }}>
              <ShieldAlert size={14} />
              <span>{error.errorCode}</span>
            </div>
            <div>{error.message}</div>
            {error.requestId && (
              <div className="kf-mono" style={{ fontSize: 11 }}>
                request_id: {error.requestId}
              </div>
            )}
          </div>
        )}

        <form onSubmit={handleSubmit} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <label htmlFor="wf-type" style={{ fontSize: 12, fontWeight: 600, color: "#30312E" }}>
              Workflow Type
            </label>
            <select
              id="wf-type"
              className="kf-input"
              value={workflowType}
              onChange={(e) => handleTypeChange(e.target.value as WorkflowType)}
              disabled={isSubmitting}
              style={{ padding: "8px 10px", fontSize: 13 }}
            >
              <option value="policy_triage">policy_triage (Compliance Evaluation)</option>
              <option value="knowledge_to_action">
                knowledge_to_action (Approval-Gated Webhook)
              </option>
            </select>
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <label
              htmlFor="wf-idempotency"
              style={{ fontSize: 12, fontWeight: 600, color: "#30312E" }}
            >
              Idempotency Key
            </label>
            <input
              id="wf-idempotency"
              type="text"
              className="kf-input kf-mono"
              value={idempotencyKey}
              onChange={(e) => setIdempotencyKey(e.target.value)}
              disabled={isSubmitting}
              style={{ padding: "8px 10px", fontSize: 12 }}
            />
          </div>

          {workflowType === "policy_triage" ? (
            <>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <label
                  htmlFor="wf-subject"
                  style={{ fontSize: 12, fontWeight: 600, color: "#30312E" }}
                >
                  Subject *
                </label>
                <input
                  id="wf-subject"
                  type="text"
                  className="kf-input"
                  value={subject}
                  onChange={(e) => setSubject(e.target.value)}
                  placeholder="e.g., Q4 Customer Data Export Request"
                  disabled={isSubmitting}
                  required
                  style={{ padding: "8px 10px", fontSize: 13 }}
                />
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <label
                  htmlFor="wf-submission"
                  style={{ fontSize: 12, fontWeight: 600, color: "#30312E" }}
                >
                  Submission Text *
                </label>
                <textarea
                  id="wf-submission"
                  className="kf-input"
                  rows={4}
                  value={submissionText}
                  onChange={(e) => setSubmissionText(e.target.value)}
                  placeholder="Paste the proposal, policy exception, or text to evaluate..."
                  disabled={isSubmitting}
                  required
                  style={{ padding: "8px 10px", fontSize: 13, resize: "vertical" }}
                />
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <label
                  htmlFor="wf-category"
                  style={{ fontSize: 12, fontWeight: 600, color: "#30312E" }}
                >
                  Policy Category (optional)
                </label>
                <input
                  id="wf-category"
                  type="text"
                  className="kf-input"
                  value={policyCategory}
                  onChange={(e) => setPolicyCategory(e.target.value)}
                  placeholder="e.g., data_retention"
                  disabled={isSubmitting}
                  style={{ padding: "8px 10px", fontSize: 13 }}
                />
              </div>
            </>
          ) : (
            <>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <label
                  htmlFor="wf-goal"
                  style={{ fontSize: 12, fontWeight: 600, color: "#30312E" }}
                >
                  Goal *
                </label>
                <textarea
                  id="wf-goal"
                  className="kf-input"
                  rows={3}
                  value={goal}
                  onChange={(e) => setGoal(e.target.value)}
                  placeholder="e.g., Summarize our incident escalation SLA and notify the on-call webhook."
                  disabled={isSubmitting}
                  required
                  style={{ padding: "8px 10px", fontSize: 13, resize: "vertical" }}
                />
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <label
                  htmlFor="wf-webhook"
                  style={{ fontSize: 12, fontWeight: 600, color: "#30312E" }}
                >
                  Target Webhook URL *
                </label>
                <input
                  id="wf-webhook"
                  type="url"
                  className="kf-input kf-mono"
                  value={webhookUrl}
                  onChange={(e) => setWebhookUrl(e.target.value)}
                  placeholder="https://example.com/webhooks/knowflow"
                  disabled={isSubmitting}
                  required
                  style={{ padding: "8px 10px", fontSize: 12.5 }}
                />
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <label
                  htmlFor="wf-urgency"
                  style={{ fontSize: 12, fontWeight: 600, color: "#30312E" }}
                >
                  Urgency
                </label>
                <select
                  id="wf-urgency"
                  className="kf-input"
                  value={urgency}
                  onChange={(e) => setUrgency(e.target.value as "low" | "medium" | "high")}
                  disabled={isSubmitting}
                  style={{ padding: "8px 10px", fontSize: 13 }}
                >
                  <option value="low">low</option>
                  <option value="medium">medium</option>
                  <option value="high">high</option>
                </select>
              </div>
            </>
          )}

          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "flex-end",
              gap: 8,
              paddingTop: 8,
              borderTop: "1px solid #DDDAD0",
            }}
          >
            <button
              type="button"
              className="kf-btn kf-btn-secondary"
              onClick={onClose}
              disabled={isSubmitting}
            >
              Cancel
            </button>
            <button type="submit" className="kf-btn kf-btn-primary" disabled={isSubmitting}>
              {isSubmitting ? (
                <>
                  <Loader2 size={14} className="kf-spin" />
                  Triggering...
                </>
              ) : (
                <>
                  <Play size={14} strokeWidth={1.75} />
                  Trigger Run
                </>
              )}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
