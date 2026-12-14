"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  CheckSquare,
  Clock,
  Loader2,
  Play,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { AppShell } from "@/components/app-shell";
import { TriggerWorkflowModal } from "@/components/trigger-workflow-modal";
import { PendingActionSummary, WorkflowRunOutput } from "@/components/workflow-run-output";
import {
  ApiError,
  WorkflowRunResponse,
  WorkflowRunStatus,
  workflowsApi,
} from "@/lib/api";
import { useAuth } from "@/lib/auth-context";

const STATUS_OPTIONS: Array<{ value: WorkflowRunStatus | "ALL"; label: string }> = [
  { value: "ALL", label: "All statuses" },
  { value: "AWAITING_APPROVAL", label: "Awaiting Approval" },
  { value: "PENDING", label: "Pending" },
  { value: "PROCESSING", label: "Processing" },
  { value: "COMPLETED", label: "Completed" },
  { value: "FAILED", label: "Failed" },
  { value: "REJECTED", label: "Rejected" },
];

function getStatusBadgeStyle(status: WorkflowRunStatus | string): React.CSSProperties {
  switch (status) {
    case "COMPLETED":
      return {
        backgroundColor: "var(--status-success-bg)",
        color: "var(--status-success-text)",
        borderColor: "var(--status-success-border)",
      };
    case "AWAITING_APPROVAL":
    case "PENDING":
    case "PROCESSING":
      return {
        backgroundColor: "var(--status-warning-bg)",
        color: "var(--status-warning-text)",
        borderColor: "var(--status-warning-border)",
      };
    case "FAILED":
    case "REJECTED":
      return {
        backgroundColor: "var(--status-error-bg)",
        color: "var(--status-error-text)",
        borderColor: "var(--status-error-border)",
      };
    default:
      return {
        backgroundColor: "var(--bg-rail)",
        color: "var(--text-secondary)",
        borderColor: "var(--border-subtle)",
      };
  }
}

function formatDate(iso: string): string {
  try {
    return new Date(iso).toLocaleString([], {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

export default function ApprovalsPage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const canTrigger = user?.role === "admin" || user?.role === "member";
  const [triggerModalOpen, setTriggerModalOpen] = useState(false);

  const [statusFilter, setStatusFilter] = useState<WorkflowRunStatus | "ALL">("ALL");
  const [runs, setRuns] = useState<WorkflowRunResponse[]>([]);
  const [isLoadingList, setIsLoadingList] = useState(true);
  const [listError, setListError] = useState<{
    errorCode: string;
    message: string;
    requestId: string | null;
  } | null>(null);

  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [selectedRun, setSelectedRun] = useState<WorkflowRunResponse | null>(null);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);

  const [actionNote, setActionNote] = useState("");
  const [isSubmittingAction, setIsSubmittingAction] = useState(false);
  const [actionFeedback, setActionFeedback] = useState<{
    type: "success" | "error";
    errorCode?: string;
    message: string;
    requestId?: string | null;
  } | null>(null);

  const fetchRuns = useCallback(async () => {
    setIsLoadingList(true);
    setListError(null);
    try {
      const data = await workflowsApi.list({
        limit: 50,
        offset: 0,
        status: statusFilter === "ALL" ? undefined : statusFilter,
      });
      setRuns(data.items);
      if (data.items.length > 0 && !selectedRunId) {
        setSelectedRunId(data.items[0].id);
      }
    } catch (err) {
      if (err instanceof ApiError) {
        setListError({
          errorCode: err.errorCode,
          message: err.message,
          requestId: err.requestId,
        });
      } else {
        setListError({
          errorCode: "UNKNOWN_ERROR",
          message:
            err instanceof Error ? err.message : "Failed to load workflow runs.",
          requestId: null,
        });
      }
    } finally {
      setIsLoadingList(false);
    }
  }, [statusFilter, selectedRunId]);

  const fetchRunDetail = useCallback(async (runId: string) => {
    setIsLoadingDetail(true);
    try {
      const detail = await workflowsApi.get(runId);
      setSelectedRun(detail);
    } catch (err) {
      if (err instanceof ApiError) {
        setActionFeedback({
          type: "error",
          errorCode: err.errorCode,
          message: err.message,
          requestId: err.requestId,
        });
      } else {
        setActionFeedback({
          type: "error",
          errorCode: "UNKNOWN_ERROR",
          message:
            err instanceof Error ? err.message : "Failed to load workflow run details.",
          requestId: null,
        });
      }
    } finally {
      setIsLoadingDetail(false);
    }
  }, []);

  useEffect(() => {
    void fetchRuns();
  }, [fetchRuns]);

  useEffect(() => {
    if (selectedRunId) {
      setActionFeedback(null);
      setActionNote("");
      void fetchRunDetail(selectedRunId);
    } else {
      setSelectedRun(null);
    }
  }, [selectedRunId, fetchRunDetail]);

  // Poll selected run while PENDING or PROCESSING
  useEffect(() => {
    if (
      !selectedRun ||
      (selectedRun.status !== "PENDING" && selectedRun.status !== "PROCESSING")
    ) {
      return;
    }

    const runId = selectedRun.id;
    const interval = setInterval(() => {
      void (async () => {
        try {
          const updated = await workflowsApi.get(runId);
          setSelectedRun(updated);
          setRuns((prev) =>
            prev.map((item) => (item.id === updated.id ? updated : item))
          );
        } catch {
          // Ignore transient polling errors
        }
      })();
    }, 2000);

    return () => clearInterval(interval);
  }, [selectedRun?.id, selectedRun?.status]);

  async function handleApprove() {
    if (!selectedRun || !isAdmin || isSubmittingAction) {
      return;
    }
    setIsSubmittingAction(true);
    setActionFeedback(null);
    try {
      const res = await workflowsApi.approve(selectedRun.id, {
        note: actionNote.trim() || null,
      });
      setActionFeedback({
        type: "success",
        message: `Run approved (${res.status}). Worker resume job enqueued.`,
      });
      setActionNote("");
      await Promise.all([fetchRuns(), fetchRunDetail(selectedRun.id)]);
    } catch (err) {
      if (err instanceof ApiError) {
        setActionFeedback({
          type: "error",
          errorCode: err.errorCode,
          message: err.message,
          requestId: err.requestId,
        });
      } else {
        setActionFeedback({
          type: "error",
          errorCode: "UNKNOWN_ERROR",
          message:
            err instanceof Error ? err.message : "Failed to approve workflow run.",
        });
      }
    } finally {
      setIsSubmittingAction(false);
    }
  }

  async function handleReject() {
    if (!selectedRun || !isAdmin || isSubmittingAction) {
      return;
    }
    setIsSubmittingAction(true);
    setActionFeedback(null);
    try {
      const res = await workflowsApi.reject(selectedRun.id, {
        reason: actionNote.trim() || null,
      });
      setActionFeedback({
        type: "success",
        message: `Run rejected (${res.status}).`,
      });
      setActionNote("");
      await Promise.all([fetchRuns(), fetchRunDetail(selectedRun.id)]);
    } catch (err) {
      if (err instanceof ApiError) {
        setActionFeedback({
          type: "error",
          errorCode: err.errorCode,
          message: err.message,
          requestId: err.requestId,
        });
      } else {
        setActionFeedback({
          type: "error",
          errorCode: "UNKNOWN_ERROR",
          message:
            err instanceof Error ? err.message : "Failed to reject workflow run.",
        });
      }
    } finally {
      setIsSubmittingAction(false);
    }
  }

  return (
    <AppShell title="Approvals" breadcrumb="Workflows">
      <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
        {/* Header & Filter Bar */}
        <div
          style={{
            display: "flex",
            alignItems: "flex-end",
            justifyContent: "space-between",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          <div>
            <h1 className="kf-h1" style={{ marginBottom: 4 }}>
              Workflow Approvals
            </h1>
            <p className="kf-muted" style={{ margin: 0, fontSize: 13 }}>
              Inspect tenant workflow runs and authorize gated outbound actions.
            </p>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <select
              aria-label="Filter workflow runs by status"
              className="kf-input"
              value={statusFilter}
              onChange={(e) => {
                setSelectedRunId(null);
                setStatusFilter(e.target.value as WorkflowRunStatus | "ALL");
              }}
              style={{ width: 180, padding: "6px 10px", fontSize: 13 }}
            >
              {STATUS_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>

            <button
              type="button"
              className="kf-btn kf-btn-secondary"
              onClick={() => void fetchRuns()}
              disabled={isLoadingList}
            >
              <RefreshCw size={14} className={isLoadingList ? "kf-spin" : ""} />
              Refresh
            </button>

            {canTrigger && (
              <button
                type="button"
                className="kf-btn kf-btn-primary"
                onClick={() => setTriggerModalOpen(true)}
              >
                <Play size={14} strokeWidth={1.75} />
                Trigger Workflow
              </button>
            )}
          </div>
        </div>

        {/* List Error */}
        {listError && (
          <div
            role="alert"
            style={{
              backgroundColor: "var(--status-error-bg)",
              border: "1px solid var(--status-error-border)",
              color: "var(--status-error-text)",
              borderRadius: "var(--radius-md)",
              padding: "12px 14px",
              fontSize: 13,
              display: "flex",
              flexDirection: "column",
              gap: 4,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 600 }}>
              <ShieldAlert size={15} />
              <span>{listError.errorCode}</span>
            </div>
            <div>{listError.message}</div>
            {listError.requestId && (
              <div className="kf-mono" style={{ fontSize: 11 }}>
                request_id: {listError.requestId}
              </div>
            )}
          </div>
        )}

        {/* Loading or Empty State */}
        {isLoadingList && runs.length === 0 ? (
          <section
            className="kf-card kf-card-pad"
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              padding: "48px 24px",
              gap: 10,
            }}
          >
            <Loader2 size={18} className="kf-spin" />
            <span className="kf-muted" style={{ fontSize: 13 }}>
              Loading workflow runs...
            </span>
          </section>
        ) : runs.length === 0 ? (
          <section
            className="kf-card kf-card-pad"
            style={{
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              textAlign: "center",
              padding: "48px 24px",
              gap: 10,
            }}
          >
            <div
              style={{
                width: 40,
                height: 40,
                borderRadius: "var(--radius-md)",
                backgroundColor: "var(--bg-rail)",
                color: "var(--text-secondary)",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
              }}
            >
              <CheckSquare size={20} strokeWidth={1.75} />
            </div>
            <h2 className="kf-h2">No workflow runs found</h2>
            <p className="kf-muted" style={{ margin: 0, maxWidth: 420, fontSize: 13 }}>
              {statusFilter === "ALL"
                ? "No workflow runs have been triggered in this workspace yet."
                : `No workflow runs currently match status "${statusFilter}".`}
            </p>
          </section>
        ) : (
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "minmax(280px, 360px) minmax(0, 1fr)",
              gap: 16,
              alignItems: "start",
            }}
          >
            {/* Left Column: Runs List */}
            <div
              className="kf-card"
              style={{
                display: "flex",
                flexDirection: "column",
                overflow: "hidden",
              }}
            >
              <div
                style={{
                  padding: "10px 14px",
                  borderBottom: "1px solid var(--border-subtle)",
                  backgroundColor: "var(--bg-rail)",
                  fontSize: 12,
                  fontWeight: 600,
                  color: "var(--text-secondary)",
                }}
              >
                Workflow Runs ({runs.length})
              </div>

              <div style={{ display: "flex", flexDirection: "column" }}>
                {runs.map((run) => {
                  const isSelected = run.id === selectedRunId;
                  return (
                    <button
                      key={run.id}
                      type="button"
                      onClick={() => setSelectedRunId(run.id)}
                      style={{
                        textAlign: "left",
                        padding: "12px 14px",
                        border: "none",
                        borderBottom: "1px solid var(--border-subtle)",
                        backgroundColor: isSelected
                          ? "var(--accent-soft)"
                          : "var(--bg-surface)",
                        cursor: "pointer",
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
                        <span
                          className="kf-mono"
                          style={{ fontSize: 12, fontWeight: 600 }}
                        >
                          {run.workflow_type}
                        </span>
                        <span
                          style={{
                            fontSize: 11,
                            fontWeight: 600,
                            padding: "2px 7px",
                            borderRadius: "var(--radius-sm)",
                            border: "1px solid",
                            ...getStatusBadgeStyle(run.status),
                          }}
                        >
                          {run.status}
                        </span>
                      </div>

                      <div
                        className="kf-muted kf-mono"
                        style={{ fontSize: 11, wordBreak: "break-all" }}
                      >
                        {run.id}
                      </div>

                      <div
                        className="kf-muted"
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          fontSize: 11,
                        }}
                      >
                        <span>
                          step {run.current_step}/{run.max_steps}
                        </span>
                        <span>{formatDate(run.created_at)}</span>
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Right Column: Run Detail & Approval Actions */}
            <div className="kf-card kf-card-pad" style={{ minWidth: 0 }}>
              {isLoadingDetail && !selectedRun ? (
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    padding: "40px 16px",
                    gap: 8,
                  }}
                >
                  <Loader2 size={16} className="kf-spin" />
                  <span className="kf-muted" style={{ fontSize: 13 }}>
                    Loading run details...
                  </span>
                </div>
              ) : !selectedRun ? (
                <div className="kf-muted" style={{ fontSize: 13, padding: 16 }}>
                  Select a workflow run from the list to inspect its steps and payload.
                </div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
                  {/* Run Header */}
                  <div
                    style={{
                      display: "flex",
                      alignItems: "flex-start",
                      justifyContent: "space-between",
                      gap: 12,
                      flexWrap: "wrap",
                      paddingBottom: 12,
                      borderBottom: "1px solid var(--border-subtle)",
                    }}
                  >
                    <div>
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <h2 className="kf-h2 kf-mono" style={{ fontSize: 15 }}>
                          {selectedRun.workflow_type}
                        </h2>
                        <span
                          style={{
                            fontSize: 11,
                            fontWeight: 600,
                            padding: "2px 8px",
                            borderRadius: "var(--radius-sm)",
                            border: "1px solid",
                            ...getStatusBadgeStyle(selectedRun.status),
                          }}
                        >
                          {selectedRun.status}
                        </span>
                      </div>
                      <div className="kf-muted kf-mono" style={{ fontSize: 11, marginTop: 4 }}>
                        run_id: {selectedRun.id}
                      </div>
                    </div>

                    <div
                      className="kf-muted kf-mono"
                      style={{ fontSize: 11, textAlign: "right" }}
                    >
                      <div>
                        {selectedRun.total_tokens} tok · {selectedRun.total_latency_ms} ms
                      </div>
                      <div>est. cost: ${String(selectedRun.estimated_cost_usd)}</div>
                    </div>
                  </div>

                  {/* Action Feedback */}
                  {actionFeedback && (
                    <div
                      role={actionFeedback.type === "error" ? "alert" : "status"}
                      style={{
                        backgroundColor:
                          actionFeedback.type === "error"
                            ? "var(--status-error-bg)"
                            : "var(--status-success-bg)",
                        border: `1px solid ${
                          actionFeedback.type === "error"
                            ? "var(--status-error-border)"
                            : "var(--status-success-border)"
                        }`,
                        color:
                          actionFeedback.type === "error"
                            ? "var(--status-error-text)"
                            : "var(--status-success-text)",
                        borderRadius: "var(--radius-md)",
                        padding: "10px 12px",
                        fontSize: 13,
                        display: "flex",
                        flexDirection: "column",
                        gap: 4,
                      }}
                    >
                      {actionFeedback.errorCode && (
                        <div style={{ fontWeight: 600 }}>{actionFeedback.errorCode}</div>
                      )}
                      <div>{actionFeedback.message}</div>
                      {actionFeedback.requestId && (
                        <div className="kf-mono" style={{ fontSize: 11 }}>
                          request_id: {actionFeedback.requestId}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Error Banner if Run Failed */}
                  {selectedRun.error_message && (
                    <div
                      style={{
                        backgroundColor: "var(--status-error-bg)",
                        border: "1px solid var(--status-error-border)",
                        color: "var(--status-error-text)",
                        borderRadius: "var(--radius-md)",
                        padding: "10px 12px",
                        fontSize: 13,
                      }}
                    >
                      <div style={{ fontWeight: 600 }}>
                        {selectedRun.error_code || "WORKFLOW_ERROR"}
                      </div>
                      <div>{selectedRun.error_message}</div>
                    </div>
                  )}

                  {/* Pending Action Payload & Approval Controls */}
                  {selectedRun.pending_action_payload && (
                    <div
                      style={{
                        border: "1px solid var(--status-warning-border)",
                        backgroundColor: "var(--status-warning-bg)",
                        borderRadius: "var(--radius-md)",
                        padding: 14,
                        display: "flex",
                        flexDirection: "column",
                        gap: 10,
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 6,
                          fontWeight: 600,
                          fontSize: 13,
                          color: "var(--status-warning-text)",
                        }}
                      >
                        <Clock size={15} />
                        <span>Pending Outbound Action</span>
                      </div>

                      <PendingActionSummary payload={selectedRun.pending_action_payload} />

                      {selectedRun.status === "AWAITING_APPROVAL" && (
                        isAdmin ? (
                          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                            <input
                              type="text"
                              className="kf-input"
                              value={actionNote}
                              onChange={(e) => setActionNote(e.target.value)}
                              placeholder="Optional approval note or rejection reason..."
                              disabled={isSubmittingAction}
                              style={{ backgroundColor: "var(--bg-surface)" }}
                            />
                            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                              <button
                                type="button"
                                className="kf-btn kf-btn-primary"
                                onClick={() => void handleApprove()}
                                disabled={isSubmittingAction}
                              >
                                {isSubmittingAction ? (
                                  <Loader2 size={14} className="kf-spin" />
                                ) : (
                                  <CheckCircle2 size={14} />
                                )}
                                Approve &amp; Execute
                              </button>
                              <button
                                type="button"
                                className="kf-btn kf-btn-secondary"
                                onClick={() => void handleReject()}
                                disabled={isSubmittingAction}
                                style={{
                                  color: "var(--status-error-text)",
                                  borderColor: "var(--status-error-border)",
                                }}
                              >
                                <XCircle size={14} />
                                Reject
                              </button>
                            </div>
                          </div>
                        ) : (
                          <div
                            className="kf-muted"
                            style={{ fontSize: 12, fontStyle: "italic" }}
                          >
                            Only workspace admins can approve or reject pending actions.
                          </div>
                        )
                      )}
                    </div>
                  )}

                  {/* Workflow Output / Compliance Report */}
                  <WorkflowRunOutput run={selectedRun} />

                  {/* Workflow Steps */}
                  <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    <h3
                      style={{
                        margin: 0,
                        fontSize: 13,
                        fontWeight: 600,
                        color: "var(--text-secondary)",
                      }}
                    >
                      Execution Steps ({selectedRun.steps.length})
                    </h3>

                    {selectedRun.steps.length === 0 ? (
                      <div className="kf-muted" style={{ fontSize: 12 }}>
                        No steps recorded yet.
                      </div>
                    ) : (
                      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                        {selectedRun.steps.map((step) => (
                          <div
                            key={step.id}
                            style={{
                              padding: 10,
                              borderRadius: "var(--radius-md)",
                              border: "1px solid var(--border-subtle)",
                              backgroundColor: "var(--bg-canvas)",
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
                              <span className="kf-mono" style={{ fontSize: 12, fontWeight: 600 }}>
                                {step.step_index + 1}. {step.step_name}
                              </span>
                              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                                <span className="kf-muted kf-mono" style={{ fontSize: 11 }}>
                                  {step.tokens_used} tok · {step.duration_ms} ms
                                </span>
                                <span
                                  style={{
                                    fontSize: 11,
                                    fontWeight: 600,
                                    padding: "1px 6px",
                                    borderRadius: "var(--radius-sm)",
                                    border: "1px solid",
                                    ...getStatusBadgeStyle(step.status),
                                  }}
                                >
                                  {step.status}
                                </span>
                              </div>
                            </div>

                            {step.error_message && (
                              <div
                                style={{
                                  fontSize: 12,
                                  color: "var(--status-error-text)",
                                }}
                              >
                                {step.error_message}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      <TriggerWorkflowModal
        open={triggerModalOpen}
        onClose={() => setTriggerModalOpen(false)}
        onCreated={(runId) => {
          setSelectedRunId(runId);
          void fetchRuns();
        }}
      />
    </AppShell>
  );
}
