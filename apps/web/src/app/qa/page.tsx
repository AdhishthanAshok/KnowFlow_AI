"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  Check,
  FileText,
  Loader2,
  MessageSquarePlus,
  MessageSquareText,
  Pencil,
  Send,
  ShieldAlert,
  Trash2,
  X,
} from "lucide-react";
import { AppShell } from "@/components/app-shell";
import { QAAnswerContent } from "@/components/qa-answer-content";
import {
  ApiError,
  ChatMessageResponse,
  ChatThreadSummary,
  qaApi,
  QACitation,
  QAQueryResponse,
} from "@/lib/api";
import { useAuth } from "@/lib/auth-context";

interface ParsedBackendError {
  errorCode: string;
  message: string;
  requestId: string | null;
}

interface QAMessage {
  id: string;
  question: string;
  response?: QAQueryResponse;
  error?: ParsedBackendError;
  createdAt: string;
}

function formatScore(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "—";
  }
  return value.toFixed(3);
}

function formatTimestamp(isoOrTime: string): string {
  const date = new Date(isoOrTime);
  if (Number.isNaN(date.getTime())) {
    return isoOrTime;
  }
  return date.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatThreadDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  return date.toLocaleDateString([], {
    month: "short",
    day: "numeric",
  });
}

function toParsedError(err: unknown, fallback: string): ParsedBackendError {
  if (err instanceof ApiError) {
    return {
      errorCode: err.errorCode,
      message: err.message,
      requestId: err.requestId,
    };
  }
  return {
    errorCode: "UNKNOWN_ERROR",
    message: err instanceof Error ? err.message : fallback,
    requestId: null,
  };
}

function pairThreadMessages(messages: ChatMessageResponse[]): QAMessage[] {
  const paired: QAMessage[] = [];
  for (let i = 0; i < messages.length; i += 1) {
    const current = messages[i];
    if (current.role !== "user") {
      continue;
    }
    const next = messages[i + 1];
    const assistant = next && next.role === "assistant" ? next : null;
    if (assistant) {
      i += 1;
    }

    paired.push({
      id: current.id,
      question: current.content,
      createdAt: formatTimestamp(current.created_at),
      response: assistant
        ? {
            answer: assistant.content,
            grounded: Boolean(assistant.grounded),
            refusal_reason: assistant.refusal_reason ?? null,
            citations: assistant.citations ?? [],
            thread_id: assistant.thread_id,
            telemetry: {
              tokens_used: assistant.tokens_used,
              latency_ms: assistant.latency_ms,
              estimated_cost_usd: assistant.estimated_cost_usd,
              embedding_tokens: 0,
              llm_tokens: 0,
              retrieved_count: assistant.citations?.length ?? 0,
              top_score: assistant.citations?.[0]?.score ?? 0,
            },
          }
        : undefined,
    });
  }
  return paired;
}

export default function QAPage() {
  const { user } = useAuth();
  const activeTenantId = user?.tenant_id ?? null;

  const [threads, setThreads] = useState<ChatThreadSummary[]>([]);
  const [threadsLoading, setThreadsLoading] = useState(false);
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [threadMessagesLoading, setThreadMessagesLoading] = useState(false);
  const [threadError, setThreadError] = useState<ParsedBackendError | null>(null);

  const [editingThreadId, setEditingThreadId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState("");
  const [busyThreadId, setBusyThreadId] = useState<string | null>(null);

  const [question, setQuestion] = useState("");
  const [topK, setTopK] = useState<number>(5);
  const [messages, setMessages] = useState<QAMessage[]>([]);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [activeCitations, setActiveCitations] = useState<QACitation[]>([]);
  const [selectedCitationId, setSelectedCitationId] = useState<string | null>(null);

  const selectedCitation =
    activeCitations.find((c) => c.chunk_id === selectedCitationId) ??
    activeCitations[0] ??
    null;

  const loadThreadDetail = useCallback(async (threadId: string) => {
    setThreadMessagesLoading(true);
    setThreadError(null);
    setActiveThreadId(threadId);
    setDrawerOpen(false);
    setActiveCitations([]);
    setSelectedCitationId(null);

    try {
      const detail = await qaApi.getThread(threadId);
      setMessages(pairThreadMessages(detail.messages));
    } catch (err) {
      setThreadError(toParsedError(err, "Failed to load conversation history."));
    } finally {
      setThreadMessagesLoading(false);
    }
  }, []);

  const refreshThreads = useCallback(async () => {
    const res = await qaApi.listThreads({ limit: 50, offset: 0 });
    setThreads(res.items);
    return res.items;
  }, []);

  useEffect(() => {
    if (!activeTenantId) {
      return;
    }

    let cancelled = false;
    setThreads([]);
    setActiveThreadId(null);
    setMessages([]);
    setDrawerOpen(false);
    setActiveCitations([]);
    setSelectedCitationId(null);
    setThreadError(null);
    setThreadsLoading(true);

    void (async () => {
      try {
        const items = await refreshThreads();
        if (cancelled) {
          return;
        }
        if (items.length > 0) {
          await loadThreadDetail(items[0].id);
        }
      } catch (err) {
        if (!cancelled) {
          setThreadError(toParsedError(err, "Failed to load chat threads."));
        }
      } finally {
        if (!cancelled) {
          setThreadsLoading(false);
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [activeTenantId, loadThreadDetail, refreshThreads]);

  function handleNewChat() {
    setActiveThreadId(null);
    setMessages([]);
    setDrawerOpen(false);
    setActiveCitations([]);
    setSelectedCitationId(null);
    setThreadError(null);
  }

  function startRename(thread: ChatThreadSummary, event: React.MouseEvent) {
    event.stopPropagation();
    setEditingThreadId(thread.id);
    setEditingTitle(thread.title);
    setThreadError(null);
  }

  async function submitRename(threadId: string) {
    const trimmed = editingTitle.trim();
    if (!trimmed) {
      setEditingThreadId(null);
      return;
    }
    setBusyThreadId(threadId);
    setThreadError(null);
    try {
      const updated = await qaApi.renameThread(threadId, { title: trimmed });
      setThreads((prev) =>
        prev.map((t) => (t.id === threadId ? updated : t))
      );
      setEditingThreadId(null);
    } catch (err) {
      setThreadError(toParsedError(err, "Failed to rename thread."));
    } finally {
      setBusyThreadId(null);
    }
  }

  async function handleDeleteThread(threadId: string, event: React.MouseEvent) {
    event.stopPropagation();
    setBusyThreadId(threadId);
    setThreadError(null);
    try {
      await qaApi.deleteThread(threadId);
      const remaining = threads.filter((t) => t.id !== threadId);
      setThreads(remaining);
      if (activeThreadId === threadId) {
        if (remaining.length > 0) {
          await loadThreadDetail(remaining[0].id);
        } else {
          handleNewChat();
        }
      }
    } catch (err) {
      setThreadError(toParsedError(err, "Failed to delete thread."));
    } finally {
      setBusyThreadId(null);
    }
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    const trimmed = question.trim();
    if (!trimmed || isSubmitting) {
      return;
    }

    const messageId = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    setQuestion("");
    setIsSubmitting(true);
    setThreadError(null);

    setMessages((prev) => [
      ...prev,
      {
        id: messageId,
        question: trimmed,
        createdAt: new Date().toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
        }),
      },
    ]);

    try {
      let targetThreadId = activeThreadId;
      if (!targetThreadId) {
        const created = await qaApi.createThread();
        targetThreadId = created.id;
        setActiveThreadId(created.id);
        setThreads((prev) => [created, ...prev]);
      }

      const response = await qaApi.query({
        question: trimmed,
        top_k: topK,
        thread_id: targetThreadId,
      });

      setMessages((prev) =>
        prev.map((msg) =>
          msg.id === messageId ? { ...msg, response } : msg
        )
      );

      if (response.citations.length > 0) {
        setActiveCitations(response.citations);
        setSelectedCitationId(response.citations[0].chunk_id);
        setDrawerOpen(true);
      }

      try {
        await refreshThreads();
      } catch {
        // Non-fatal: thread list refresh failure shouldn't hide the Q&A response
      }
    } catch (err) {
      const parsedError = toParsedError(err, "Failed to query knowledge base.");
      setMessages((prev) =>
        prev.map((msg) =>
          msg.id === messageId ? { ...msg, error: parsedError } : msg
        )
      );
    } finally {
      setIsSubmitting(false);
    }
  }

  function openCitationsDrawer(citations: QACitation[], focusChunkId?: string) {
    setActiveCitations(citations);
    setSelectedCitationId(focusChunkId ?? citations[0]?.chunk_id ?? null);
    setDrawerOpen(true);
  }

  return (
    <AppShell title="Grounded Q&A" breadcrumb="Retrieval">
      <div
        style={{
          display: "grid",
          gridTemplateColumns: drawerOpen
            ? "260px minmax(0, 1fr) 360px"
            : "260px minmax(0, 1fr)",
          gap: 20,
          alignItems: "start",
        }}
      >
        {/* Left Thread History Rail */}
        <aside
          className="kf-card"
          aria-label="Chat Thread History"
          style={{
            position: "sticky",
            top: 20,
            backgroundColor: "var(--bg-rail)",
            display: "flex",
            flexDirection: "column",
            maxHeight: "calc(100vh - 104px)",
            overflow: "hidden",
          }}
        >
          <div
            style={{
              padding: "12px 12px 10px",
              borderBottom: "1px solid var(--border-subtle)",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
            }}
          >
            <span
              style={{
                fontSize: 12,
                fontWeight: 600,
                color: "var(--text-secondary)",
                letterSpacing: "0.02em",
                textTransform: "uppercase",
              }}
            >
              History
            </span>
            <button
              type="button"
              className="kf-btn kf-btn-primary"
              onClick={handleNewChat}
              disabled={isSubmitting}
              style={{ padding: "5px 10px", fontSize: 12 }}
            >
              <MessageSquarePlus size={14} strokeWidth={1.75} />
              New Chat
            </button>
          </div>

          <div
            style={{
              padding: 8,
              overflowY: "auto",
              display: "flex",
              flexDirection: "column",
              gap: 4,
            }}
          >
            {threadsLoading ? (
              <div
                className="kf-muted"
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  padding: "16px 8px",
                  fontSize: 12,
                }}
              >
                <Loader2 size={14} className="kf-spin" />
                Loading threads...
              </div>
            ) : threads.length === 0 ? (
              <div
                className="kf-muted"
                style={{
                  padding: "16px 8px",
                  fontSize: 12,
                  lineHeight: 1.5,
                  textAlign: "center",
                }}
              >
                No saved conversations yet. Ask a question to start a persistent thread.
              </div>
            ) : (
              threads.map((thread) => {
                const isActive = activeThreadId === thread.id;
                const isEditing = editingThreadId === thread.id;
                const isBusy = busyThreadId === thread.id;

                return (
                  <div
                    key={thread.id}
                    onClick={() => {
                      if (!isEditing && !isBusy && activeThreadId !== thread.id) {
                        void loadThreadDetail(thread.id);
                      }
                    }}
                    style={{
                      padding: "8px 10px",
                      borderRadius: "var(--radius-md)",
                      border: isActive
                        ? "1px solid var(--accent)"
                        : "1px solid transparent",
                      backgroundColor: isActive
                        ? "var(--bg-surface)"
                        : "transparent",
                      cursor: isEditing ? "default" : "pointer",
                      display: "flex",
                      flexDirection: "column",
                      gap: 4,
                      transition: "background-color 0.15s ease, border-color 0.15s ease",
                    }}
                  >
                    {isEditing ? (
                      <div
                        style={{ display: "flex", alignItems: "center", gap: 4 }}
                        onClick={(e) => e.stopPropagation()}
                      >
                        <input
                          type="text"
                          className="kf-input"
                          value={editingTitle}
                          onChange={(e) => setEditingTitle(e.target.value)}
                          maxLength={200}
                          autoFocus
                          style={{
                            padding: "4px 6px",
                            fontSize: 12,
                            flex: 1,
                            minWidth: 0,
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") {
                              e.preventDefault();
                              void submitRename(thread.id);
                            } else if (e.key === "Escape") {
                              setEditingThreadId(null);
                            }
                          }}
                        />
                        <button
                          type="button"
                          aria-label="Save thread title"
                          onClick={() => void submitRename(thread.id)}
                          disabled={isBusy}
                          style={{
                            border: "none",
                            background: "transparent",
                            cursor: "pointer",
                            padding: 3,
                            color: "var(--accent)",
                            display: "flex",
                          }}
                        >
                          <Check size={14} />
                        </button>
                        <button
                          type="button"
                          aria-label="Cancel rename"
                          onClick={() => setEditingThreadId(null)}
                          style={{
                            border: "none",
                            background: "transparent",
                            cursor: "pointer",
                            padding: 3,
                            color: "var(--text-secondary)",
                            display: "flex",
                          }}
                        >
                          <X size={14} />
                        </button>
                      </div>
                    ) : (
                      <div
                        style={{
                          display: "flex",
                          alignItems: "flex-start",
                          justifyContent: "space-between",
                          gap: 6,
                        }}
                      >
                        <div style={{ minWidth: 0, flex: 1 }}>
                          <div
                            style={{
                              fontSize: 12.5,
                              fontWeight: isActive ? 600 : 500,
                              color: "var(--text-primary)",
                              overflow: "hidden",
                              textOverflow: "ellipsis",
                              whiteSpace: "nowrap",
                            }}
                            title={thread.title}
                          >
                            {thread.title}
                          </div>
                          <div className="kf-muted" style={{ fontSize: 11 }}>
                            {formatThreadDate(thread.updated_at)}
                          </div>
                        </div>

                        <div
                          style={{
                            display: "flex",
                            alignItems: "center",
                            gap: 2,
                            flexShrink: 0,
                          }}
                        >
                          <button
                            type="button"
                            aria-label={`Rename ${thread.title}`}
                            title="Rename thread"
                            onClick={(e) => startRename(thread, e)}
                            disabled={isBusy}
                            style={{
                              border: "none",
                              background: "transparent",
                              cursor: "pointer",
                              padding: 3,
                              borderRadius: "var(--radius-sm)",
                              color: "var(--text-secondary)",
                              display: "flex",
                            }}
                          >
                            <Pencil size={12} />
                          </button>
                          <button
                            type="button"
                            aria-label={`Delete ${thread.title}`}
                            title="Delete thread"
                            onClick={(e) => void handleDeleteThread(thread.id, e)}
                            disabled={isBusy}
                            style={{
                              border: "none",
                              background: "transparent",
                              cursor: "pointer",
                              padding: 3,
                              borderRadius: "var(--radius-sm)",
                              color: "var(--text-secondary)",
                              display: "flex",
                            }}
                          >
                            {isBusy ? (
                              <Loader2 size={12} className="kf-spin" />
                            ) : (
                              <Trash2 size={12} />
                            )}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </aside>

        {/* Main Q&A Column */}
        <div style={{ display: "flex", flexDirection: "column", gap: 16, minWidth: 0 }}>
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
                Grounded Q&amp;A
              </h1>
              <p className="kf-muted" style={{ margin: 0, fontSize: 13 }}>
                Ask questions answered strictly from your organization&apos;s indexed documents.
              </p>
            </div>

            {activeCitations.length > 0 && !drawerOpen && (
              <button
                type="button"
                className="kf-btn kf-btn-secondary"
                onClick={() => setDrawerOpen(true)}
                style={{ fontSize: 13 }}
              >
                <BookOpen size={15} strokeWidth={1.75} />
                View Citations ({activeCitations.length})
              </button>
            )}
          </div>

          {threadError && (
            <div
              role="alert"
              style={{
                backgroundColor: "var(--status-error-bg)",
                border: "1px solid var(--status-error-border)",
                color: "var(--status-error-text)",
                borderRadius: "var(--radius-md)",
                padding: "10px 12px",
                fontSize: 13,
                display: "flex",
                flexDirection: "column",
                gap: 4,
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 600 }}>
                <ShieldAlert size={15} />
                <span>{threadError.errorCode}</span>
              </div>
              <div>{threadError.message}</div>
              {threadError.requestId && (
                <div className="kf-mono" style={{ fontSize: 11, opacity: 0.85 }}>
                  request_id: {threadError.requestId}
                </div>
              )}
            </div>
          )}

          {/* Question Input Card */}
          <form
            onSubmit={handleSubmit}
            className="kf-card kf-card-pad"
            style={{ display: "flex", flexDirection: "column", gap: 12 }}
          >
            <label
              htmlFor="qa-question-input"
              style={{ fontSize: 12, fontWeight: 500, color: "var(--text-secondary)" }}
            >
              Ask a question
            </label>
            <textarea
              id="qa-question-input"
              className="kf-input"
              rows={3}
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="e.g., What is our data retention policy for customer logs?"
              disabled={isSubmitting}
              style={{
                resize: "vertical",
                minHeight: 76,
                padding: "10px 12px",
                lineHeight: 1.5,
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
                  e.preventDefault();
                  void handleSubmit(e);
                }
              }}
            />

            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 12,
                flexWrap: "wrap",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <label
                  htmlFor="qa-top-k"
                  className="kf-muted"
                  style={{ fontSize: 12 }}
                >
                  Sources (top_k):
                </label>
                <select
                  id="qa-top-k"
                  className="kf-input"
                  value={topK}
                  onChange={(e) => setTopK(Number(e.target.value))}
                  disabled={isSubmitting}
                  style={{ width: 72, padding: "4px 8px", fontSize: 12 }}
                >
                  {[3, 5, 8, 10].map((k) => (
                    <option key={k} value={k}>
                      {k}
                    </option>
                  ))}
                </select>
                <span className="kf-muted" style={{ fontSize: 12 }}>
                  Ctrl/Cmd + Enter to send
                </span>
              </div>

              <button
                type="submit"
                className="kf-btn kf-btn-primary"
                disabled={isSubmitting || question.trim().length === 0}
              >
                {isSubmitting ? (
                  <>
                    <Loader2 size={15} className="kf-spin" />
                    Searching...
                  </>
                ) : (
                  <>
                    <Send size={15} strokeWidth={1.75} />
                    Ask Question
                  </>
                )}
              </button>
            </div>
          </form>

          {/* Chat Stream or Empty / Loading State */}
          {threadMessagesLoading ? (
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
                Loading saved conversation...
              </span>
            </section>
          ) : messages.length === 0 ? (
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
                <MessageSquareText size={20} strokeWidth={1.75} />
              </div>
              <h2 className="kf-h2">No questions asked yet</h2>
              <p
                className="kf-muted"
                style={{ margin: 0, maxWidth: 440, fontSize: 13 }}
              >
                Submit a question above to retrieve relevant chunks from your tenant&apos;s
                indexed documents and inspect verified citations.
              </p>
            </section>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
              {messages.map((msg) => (
                <article
                  key={msg.id}
                  className="kf-card kf-card-pad"
                  style={{ display: "flex", flexDirection: "column", gap: 12 }}
                >
                  {/* User Question */}
                  <div
                    style={{
                      display: "flex",
                      alignItems: "flex-start",
                      justifyContent: "space-between",
                      gap: 12,
                      paddingBottom: 10,
                      borderBottom: "1px solid var(--border-subtle)",
                    }}
                  >
                    <div style={{ fontWeight: 600, fontSize: 14, color: "var(--text-primary)" }}>
                      {msg.question}
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                      {msg.response && (
                        <span
                          className="kf-badge"
                          style={{
                            fontSize: 11,
                            backgroundColor: msg.response.grounded
                              ? "var(--status-success-bg)"
                              : "var(--status-warning-bg)",
                            color: msg.response.grounded
                              ? "var(--status-success-text)"
                              : "var(--status-warning-text)",
                            borderColor: msg.response.grounded
                              ? "var(--status-success-border)"
                              : "var(--status-warning-border)",
                          }}
                        >
                          {msg.response.grounded ? "GROUNDED" : "INSUFFICIENT_CONTEXT"}
                        </span>
                      )}
                      <span className="kf-muted" style={{ fontSize: 11 }}>
                        {msg.createdAt}
                      </span>
                    </div>
                  </div>

                  {/* Loading State */}
                  {!msg.response && !msg.error && (
                    <div
                      className="kf-muted"
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 8,
                        fontSize: 13,
                        padding: "6px 0",
                      }}
                    >
                      <Loader2 size={15} className="kf-spin" />
                      Retrieving tenant-scoped context and verifying citations...
                    </div>
                  )}

                  {/* Structured Backend Error */}
                  {msg.error && (
                    <div
                      role="alert"
                      style={{
                        backgroundColor: "var(--status-error-bg)",
                        border: "1px solid var(--status-error-border)",
                        color: "var(--status-error-text)",
                        borderRadius: "var(--radius-md)",
                        padding: "10px 12px",
                        fontSize: 13,
                        display: "flex",
                        flexDirection: "column",
                        gap: 4,
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 600 }}>
                        <ShieldAlert size={15} />
                        <span>{msg.error.errorCode}</span>
                      </div>
                      <div>{msg.error.message}</div>
                      {msg.error.requestId && (
                        <div className="kf-mono" style={{ fontSize: 11, opacity: 0.85 }}>
                          request_id: {msg.error.requestId}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Grounded / Refusal Response */}
                  {msg.response && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                      {!msg.response.grounded && (
                        <div
                          role="status"
                          style={{
                            backgroundColor: "var(--status-warning-bg)",
                            border: "1px solid var(--status-warning-border)",
                            color: "var(--status-warning-text)",
                            borderRadius: "var(--radius-md)",
                            padding: "10px 12px",
                            fontSize: 13,
                            display: "flex",
                            alignItems: "flex-start",
                            gap: 8,
                          }}
                        >
                          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                            <span style={{ fontWeight: 600 }}>
                              INSUFFICIENT_CONTEXT
                            </span>
                            <span>
                              {msg.response.refusal_reason ||
                                "The retrieved documents do not contain enough grounded evidence to answer this question."}
                            </span>
                          </div>
                        </div>
                      )}

                      <QAAnswerContent
                        answer={msg.response.answer}
                        citations={msg.response.citations}
                        selectedCitationId={selectedCitation?.chunk_id ?? null}
                        drawerOpen={drawerOpen}
                        onSelectCitation={(chunkId) =>
                          openCitationsDrawer(msg.response!.citations, chunkId)
                        }
                      />

                      {/* Citations & Telemetry Footer */}
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 10,
                          flexWrap: "wrap",
                          paddingTop: 8,
                          borderTop: "1px solid var(--border-subtle)",
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          {msg.response.citations.length > 0 ? (
                            msg.response.citations.map((citation, idx) => (
                              <button
                                key={citation.chunk_id}
                                type="button"
                                onClick={() =>
                                  openCitationsDrawer(
                                    msg.response!.citations,
                                    citation.chunk_id
                                  )
                                }
                                style={{
                                  display: "inline-flex",
                                  alignItems: "center",
                                  gap: 5,
                                  padding: "4px 8px",
                                  borderRadius: "var(--radius-sm)",
                                  border: "1px solid var(--border-subtle)",
                                  backgroundColor:
                                    drawerOpen && selectedCitation?.chunk_id === citation.chunk_id
                                      ? "var(--accent-soft)"
                                      : "var(--bg-canvas)",
                                  color: "var(--text-primary)",
                                  fontSize: 12,
                                  cursor: "pointer",
                                }}
                              >
                                <FileText size={12} strokeWidth={1.75} />
                                <span>
                                  [{idx + 1}] {citation.document_title}
                                </span>
                                <span className="kf-muted kf-mono" style={{ fontSize: 11 }}>
                                  #{citation.chunk_index}
                                </span>
                              </button>
                            ))
                          ) : (
                            <span className="kf-muted" style={{ fontSize: 12 }}>
                              No citations returned
                            </span>
                          )}
                        </div>

                        {msg.response.telemetry && (
                          <div className="kf-muted kf-mono" style={{ fontSize: 11 }}>
                            {msg.response.telemetry.tokens_used} tok ·{" "}
                            {msg.response.telemetry.latency_ms} ms
                          </div>
                        )}
                      </div>
                    </div>
                  )}
                </article>
              ))}
            </div>
          )}
        </div>

        {/* Citation Drawer */}
        {drawerOpen && (
          <aside
            className="kf-card"
            aria-label="Citation Drawer"
            style={{
              position: "sticky",
              top: 20,
              display: "flex",
              flexDirection: "column",
              maxHeight: "calc(100vh - 104px)",
              overflow: "hidden",
            }}
          >
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                padding: "12px 16px",
                borderBottom: "1px solid var(--border-subtle)",
                backgroundColor: "var(--bg-rail)",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <BookOpen size={16} strokeWidth={1.75} />
                <span style={{ fontWeight: 600, fontSize: 13 }}>
                  Source Citations ({activeCitations.length})
                </span>
              </div>
              <button
                type="button"
                aria-label="Close citation drawer"
                onClick={() => setDrawerOpen(false)}
                style={{
                  border: "none",
                  background: "transparent",
                  cursor: "pointer",
                  padding: 4,
                  borderRadius: "var(--radius-sm)",
                  color: "var(--text-secondary)",
                  display: "flex",
                }}
              >
                <X size={16} />
              </button>
            </div>

            <div
              style={{
                padding: 14,
                overflowY: "auto",
                display: "flex",
                flexDirection: "column",
                gap: 12,
              }}
            >
              {activeCitations.map((citation, idx) => {
                const isSelected = selectedCitation?.chunk_id === citation.chunk_id;
                return (
                  <div
                    key={citation.chunk_id}
                    onClick={() => setSelectedCitationId(citation.chunk_id)}
                    style={{
                      padding: 12,
                      borderRadius: "var(--radius-md)",
                      border: isSelected
                        ? "1px solid var(--accent)"
                        : "1px solid var(--border-subtle)",
                      backgroundColor: isSelected
                        ? "var(--accent-soft)"
                        : "var(--bg-canvas)",
                      cursor: "pointer",
                      display: "flex",
                      flexDirection: "column",
                      gap: 8,
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        alignItems: "flex-start",
                        justifyContent: "space-between",
                        gap: 8,
                      }}
                    >
                      <div style={{ fontWeight: 600, fontSize: 13 }}>
                        [{idx + 1}] {citation.document_title}
                      </div>
                      <span
                        className="kf-mono"
                        style={{
                          fontSize: 11,
                          padding: "2px 6px",
                          borderRadius: "var(--radius-sm)",
                          backgroundColor: "var(--bg-surface)",
                          border: "1px solid var(--border-subtle)",
                          flexShrink: 0,
                        }}
                      >
                        score {formatScore(citation.score)}
                      </span>
                    </div>

                    <div
                      className="kf-muted kf-mono"
                      style={{ fontSize: 11, wordBreak: "break-all" }}
                    >
                      doc: {citation.document_id} · chunk #{citation.chunk_index} ({citation.chunk_id})
                    </div>

                    <p
                      style={{
                        margin: 0,
                        fontSize: 12.5,
                        lineHeight: 1.55,
                        color: "var(--text-primary)",
                        backgroundColor: "var(--bg-surface)",
                        padding: "8px 10px",
                        borderRadius: "var(--radius-sm)",
                        border: "1px solid var(--border-subtle)",
                        whiteSpace: "pre-wrap",
                      }}
                    >
                      {citation.snippet}
                    </p>

                    {(citation.semantic_score !== null &&
                      citation.semantic_score !== undefined) ||
                    (citation.keyword_score !== null &&
                      citation.keyword_score !== undefined) ? (
                      <div className="kf-muted kf-mono" style={{ fontSize: 11 }}>
                        semantic: {formatScore(citation.semantic_score)} · keyword:{" "}
                        {formatScore(citation.keyword_score)}
                      </div>
                    ) : null}
                  </div>
                );
              })}
            </div>
          </aside>
        )}
      </div>
    </AppShell>
  );
}
