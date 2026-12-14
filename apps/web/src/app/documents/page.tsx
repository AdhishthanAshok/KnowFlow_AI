"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Clock,
  Eye,
  FileText,
  Loader2,
  RefreshCw,
  Search,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { AppShell } from "@/components/app-shell";
import {
  ApiError,
  DocumentDetailResponse,
  DocumentListItem,
  documentsApi,
  DocumentStatus,
} from "@/lib/api";
import { useAuth } from "@/lib/auth-context";

const ALLOWED_EXTENSIONS = [".pdf", ".docx", ".md", ".txt"] as const;
const MAX_FILE_SIZE_BYTES = 25 * 1024 * 1024; // 25 MB
const POLL_INTERVAL_MS = 3000;

type StatusFilter = "ALL" | DocumentStatus;

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatTimestamp(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

interface ParsedBackendError {
  errorCode: string;
  message: string;
  requestId: string | null;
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

function StructuredErrorAlert({
  error,
  style,
}: {
  error: ParsedBackendError;
  style?: React.CSSProperties;
}) {
  return (
    <div
      className="kf-alert kf-alert-error"
      role="alert"
      style={{
        flexDirection: "column",
        alignItems: "flex-start",
        gap: 4,
        ...style,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 600 }}>
        <AlertCircle size={15} strokeWidth={1.75} />
        <span>{error.errorCode}</span>
      </div>
      <div>{error.message}</div>
      {error.requestId && (
        <div className="kf-mono" style={{ fontSize: 11, opacity: 0.85 }}>
          request_id: {error.requestId}
        </div>
      )}
    </div>
  );
}

function isActiveStatus(status: DocumentStatus): boolean {
  return status === "PENDING" || status === "PROCESSING";
}

function StatusBadge({ status }: { status: DocumentStatus }) {
  const styles: Record<
    DocumentStatus,
    { bg: string; text: string; border: string; icon: React.ReactNode }
  > = {
    COMPLETED: {
      bg: "var(--status-success-bg)",
      text: "var(--status-success-text)",
      border: "var(--status-success-border)",
      icon: <CheckCircle2 size={12} strokeWidth={2} />,
    },
    PENDING: {
      bg: "var(--status-warning-bg)",
      text: "var(--status-warning-text)",
      border: "var(--status-warning-border)",
      icon: <Clock size={12} strokeWidth={2} />,
    },
    PROCESSING: {
      bg: "var(--status-warning-bg)",
      text: "var(--status-warning-text)",
      border: "var(--status-warning-border)",
      icon: <Loader2 size={12} strokeWidth={2} className="kf-spin" />,
    },
    FAILED: {
      bg: "var(--status-error-bg)",
      text: "var(--status-error-text)",
      border: "var(--status-error-border)",
      icon: <AlertCircle size={12} strokeWidth={2} />,
    },
  };

  const current = styles[status];
  return (
    <span
      className="kf-badge"
      style={{
        backgroundColor: current.bg,
        color: current.text,
        borderColor: current.border,
        gap: 5,
      }}
    >
      {current.icon}
      {status}
    </span>
  );
}

export default function DocumentsPage() {
  const { user } = useAuth();
  const canMutate = user?.role === "admin" || user?.role === "member";

  const [documents, setDocuments] = useState<DocumentListItem[]>([]);
  const [total, setTotal] = useState<number>(0);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isRefreshing, setIsRefreshing] = useState<boolean>(false);
  const [listError, setListError] = useState<ParsedBackendError | null>(null);

  const [searchQuery, setSearchQuery] = useState<string>("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("ALL");

  // Upload modal state
  const [isUploadOpen, setIsUploadOpen] = useState<boolean>(false);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [uploadTitle, setUploadTitle] = useState<string>("");
  const [isUploading, setIsUploading] = useState<boolean>(false);
  const [uploadError, setUploadError] = useState<ParsedBackendError | null>(null);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // Inspect drawer/modal state
  const [inspectDoc, setInspectDoc] = useState<DocumentDetailResponse | null>(null);
  const [isInspectLoading, setIsInspectLoading] = useState<boolean>(false);
  const [inspectError, setInspectError] = useState<ParsedBackendError | null>(null);

  // Delete confirmation state
  const [deleteTarget, setDeleteTarget] = useState<DocumentListItem | null>(null);
  const [isDeleting, setIsDeleting] = useState<boolean>(false);
  const [deleteError, setDeleteError] = useState<ParsedBackendError | null>(null);

  const fetchDocuments = useCallback(
    async (options?: { silent?: boolean }) => {
      if (!options?.silent) {
        setIsRefreshing(true);
      }
      try {
        const res = await documentsApi.list({
          limit: 50,
          offset: 0,
          status: statusFilter === "ALL" ? undefined : statusFilter,
        });
        setDocuments(res.items);
        setTotal(res.total);
        setListError(null);
      } catch (err) {
        setListError(toParsedError(err, "Failed to load documents."));
      } finally {
        setIsLoading(false);
        setIsRefreshing(false);
      }
    },
    [statusFilter]
  );

  useEffect(() => {
    if (!user) return;
    setIsLoading(true);
    void fetchDocuments();
  }, [user, fetchDocuments]);

  const hasActiveJobs = useMemo(
    () => documents.some((doc) => isActiveStatus(doc.status)),
    [documents]
  );

  // Auto-poll while any document is PENDING or PROCESSING
  useEffect(() => {
    if (!user || !hasActiveJobs) return;
    const timer = window.setInterval(() => {
      void fetchDocuments({ silent: true });
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [user, hasActiveJobs, fetchDocuments]);

  // Also refresh open inspect drawer if its job is active
  const inspectDocId = inspectDoc?.id ?? null;
  const inspectDocStatus = inspectDoc?.status ?? null;
  useEffect(() => {
    if (!inspectDocId || !inspectDocStatus || !isActiveStatus(inspectDocStatus)) return;
    const timer = window.setInterval(async () => {
      try {
        const updated = await documentsApi.get(inspectDocId);
        setInspectDoc(updated);
      } catch {
        // Ignore transient polling errors in detail drawer
      }
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [inspectDocId, inspectDocStatus]);

  const filteredDocuments = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return documents;
    return documents.filter(
      (doc) =>
        doc.title.toLowerCase().includes(q) ||
        doc.filename.toLowerCase().includes(q)
    );
  }, [documents, searchQuery]);

  const validateFile = (file: File): string | null => {
    const lowerName = file.name.toLowerCase();
    const hasAllowedExt = ALLOWED_EXTENSIONS.some((ext) =>
      lowerName.endsWith(ext)
    );
    if (!hasAllowedExt) {
      return `Unsupported file type. Allowed formats: ${ALLOWED_EXTENSIONS.join(", ")}.`;
    }
    if (file.size === 0) {
      return "Selected file is empty.";
    }
    if (file.size > MAX_FILE_SIZE_BYTES) {
      return "File exceeds the 25 MB upload limit.";
    }
    return null;
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0] ?? null;
    setUploadError(null);
    if (!file) {
      setSelectedFile(null);
      return;
    }
    const validationError = validateFile(file);
    if (validationError) {
      setUploadError({
        errorCode: "VALIDATION_ERROR",
        message: validationError,
        requestId: null,
      });
      setSelectedFile(null);
      return;
    }
    setSelectedFile(file);
  };

  const handleUploadSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedFile) {
      setUploadError({
        errorCode: "VALIDATION_ERROR",
        message: "Please select a file to upload.",
        requestId: null,
      });
      return;
    }
    const validationError = validateFile(selectedFile);
    if (validationError) {
      setUploadError({
        errorCode: "VALIDATION_ERROR",
        message: validationError,
        requestId: null,
      });
      return;
    }

    setIsUploading(true);
    setUploadError(null);
    setUploadNotice(null);

    try {
      const res = await documentsApi.upload(selectedFile, uploadTitle);
      setIsUploadOpen(false);
      setSelectedFile(null);
      setUploadTitle("");
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      setUploadNotice(
        res.duplicate
          ? `Document already exists (idempotent hit). Current status: ${res.status}.`
          : `Upload accepted (202). Ingestion job queued with status ${res.status}.`
      );
      await fetchDocuments({ silent: true });
    } catch (err) {
      setUploadError(toParsedError(err, "Failed to upload document."));
    } finally {
      setIsUploading(false);
    }
  };

  const handleInspect = async (documentId: string) => {
    setIsInspectLoading(true);
    setInspectError(null);
    try {
      const detail = await documentsApi.get(documentId);
      setInspectDoc(detail);
    } catch (err) {
      setInspectError(toParsedError(err, "Failed to load document details."));
    } finally {
      setIsInspectLoading(false);
    }
  };

  const handleDeleteConfirm = async () => {
    if (!deleteTarget) return;
    setIsDeleting(true);
    setDeleteError(null);
    try {
      await documentsApi.delete(deleteTarget.id);
      if (inspectDoc?.id === deleteTarget.id) {
        setInspectDoc(null);
      }
      setDeleteTarget(null);
      await fetchDocuments({ silent: true });
    } catch (err) {
      setDeleteError(toParsedError(err, "Failed to delete document."));
    } finally {
      setIsDeleting(false);
    }
  };

  return (
    <AppShell title="Documents" breadcrumb="Workspace / Documents">
      <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
        {/* Header & Action Bar */}
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
          }}
        >
          <div>
            <h1 className="kf-h1" style={{ marginBottom: 4 }}>
              Documents
            </h1>
            <p className="kf-muted" style={{ margin: 0, fontSize: 13 }}>
              Upload and monitor tenant-isolated knowledge documents ({total} total).
            </p>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button
              type="button"
              className="kf-btn kf-btn-secondary"
              onClick={() => void fetchDocuments()}
              disabled={isRefreshing}
              title="Refresh document list"
            >
              <RefreshCw size={14} strokeWidth={1.75} />
              Refresh
            </button>

            {canMutate && (
              <button
                type="button"
                className="kf-btn kf-btn-primary"
                onClick={() => {
                  setUploadError(null);
                  setIsUploadOpen(true);
                }}
              >
                <Upload size={14} strokeWidth={1.75} />
                Upload Document
              </button>
            )}
          </div>
        </div>

        {/* Upload Notice */}
        {uploadNotice && (
          <div
            className="kf-alert"
            style={{
              backgroundColor: "var(--status-success-bg)",
              borderColor: "var(--status-success-border)",
              color: "var(--status-success-text)",
              justifyContent: "space-between",
              alignItems: "center",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <CheckCircle2 size={16} strokeWidth={1.75} />
              <span>{uploadNotice}</span>
            </div>
            <button
              type="button"
              className="kf-btn-ghost"
              style={{
                border: "none",
                padding: 4,
                borderRadius: "var(--radius-sm)",
                cursor: "pointer",
              }}
              onClick={() => setUploadNotice(null)}
              aria-label="Dismiss notice"
            >
              <X size={14} />
            </button>
          </div>
        )}

        {/* List Error */}
        {listError && <StructuredErrorAlert error={listError} />}

        {/* Search & Status Filter Bar */}
        <section
          className="kf-card"
          style={{
            padding: "12px 16px",
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
          }}
        >
          <div
            style={{
              position: "relative",
              flex: "1 1 240px",
              maxWidth: 360,
            }}
          >
            <Search
              size={14}
              strokeWidth={1.75}
              style={{
                position: "absolute",
                left: 12,
                top: "50%",
                transform: "translateY(-50%)",
                color: "var(--text-secondary)",
                pointerEvents: "none",
              }}
            />
            <input
              type="search"
              className="kf-input"
              placeholder="Filter by title or filename..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{ paddingLeft: 34, height: 34, fontSize: 13 }}
              aria-label="Filter documents"
            />
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <label
              htmlFor="status-filter"
              className="kf-muted"
              style={{ fontSize: 12, fontWeight: 500 }}
            >
              Status:
            </label>
            <select
              id="status-filter"
              className="kf-input"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as StatusFilter)}
              style={{ width: 150, height: 34, fontSize: 13 }}
            >
              <option value="ALL">All statuses</option>
              <option value="PENDING">PENDING</option>
              <option value="PROCESSING">PROCESSING</option>
              <option value="COMPLETED">COMPLETED</option>
              <option value="FAILED">FAILED</option>
            </select>

            {hasActiveJobs && (
              <span
                className="kf-badge"
                style={{
                  backgroundColor: "var(--status-warning-bg)",
                  color: "var(--status-warning-text)",
                  borderColor: "var(--status-warning-border)",
                }}
              >
                Auto-polling
              </span>
            )}
          </div>
        </section>

        {/* Documents Table / Loading / Empty State */}
        {isLoading ? (
          <section className="kf-card kf-card-pad" aria-busy="true">
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {[1, 2, 3].map((row) => (
                <div
                  key={row}
                  style={{
                    height: 44,
                    borderRadius: "var(--radius-sm)",
                    backgroundColor: "var(--bg-rail)",
                    opacity: 0.65,
                  }}
                />
              ))}
            </div>
          </section>
        ) : filteredDocuments.length === 0 ? (
          <section
            className="kf-card kf-card-pad"
            style={{
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              textAlign: "center",
              padding: "48px 24px",
              gap: 12,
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
              <FileText size={20} strokeWidth={1.75} />
            </div>
            <h2 className="kf-h2">
              {documents.length === 0
                ? "No documents uploaded yet"
                : "No matching documents"}
            </h2>
            <p
              className="kf-muted"
              style={{ margin: 0, maxWidth: 420, fontSize: 13 }}
            >
              {documents.length === 0
                ? canMutate
                  ? "Upload a .pdf, .docx, .md, or .txt file to start asynchronous ingestion."
                  : "No documents have been ingested into this tenant yet."
                : "Try clearing your search query or selecting a different status filter."}
            </p>
            {documents.length === 0 && canMutate && (
              <button
                type="button"
                className="kf-btn kf-btn-primary"
                style={{ marginTop: 4 }}
                onClick={() => {
                  setUploadError(null);
                  setIsUploadOpen(true);
                }}
              >
                <Upload size={14} strokeWidth={1.75} />
                Upload Document
              </button>
            )}
          </section>
        ) : (
          <section className="kf-card" style={{ overflowX: "auto" }}>
            <table
              style={{
                width: "100%",
                borderCollapse: "collapse",
                textAlign: "left",
                fontSize: 13,
              }}
            >
              <thead>
                <tr
                  style={{
                    borderBottom: "1px solid var(--border-subtle)",
                    backgroundColor: "var(--bg-rail)",
                    color: "var(--text-secondary)",
                    fontSize: 12,
                    fontWeight: 500,
                  }}
                >
                  <th style={{ padding: "10px 16px" }}>Document</th>
                  <th style={{ padding: "10px 16px" }}>Status</th>
                  <th style={{ padding: "10px 16px" }}>Chunks</th>
                  <th style={{ padding: "10px 16px" }}>Size</th>
                  <th style={{ padding: "10px 16px" }}>Updated</th>
                  <th style={{ padding: "10px 16px", textAlign: "right" }}>
                    Actions
                  </th>
                </tr>
              </thead>
              <tbody>
                {filteredDocuments.map((doc) => (
                  <tr
                    key={doc.id}
                    style={{
                      borderBottom: "1px solid var(--border-subtle)",
                    }}
                  >
                    <td style={{ padding: "12px 16px" }}>
                      <div style={{ fontWeight: 500, color: "var(--text-primary)" }}>
                        {doc.title}
                      </div>
                      <div className="kf-muted kf-mono" style={{ fontSize: 11 }}>
                        {doc.filename}
                      </div>
                    </td>
                    <td style={{ padding: "12px 16px" }}>
                      <StatusBadge status={doc.status} />
                    </td>
                    <td style={{ padding: "12px 16px" }} className="kf-mono">
                      {doc.chunk_count}
                    </td>
                    <td style={{ padding: "12px 16px" }} className="kf-muted">
                      {formatBytes(doc.size_bytes)}
                    </td>
                    <td style={{ padding: "12px 16px" }} className="kf-muted">
                      {formatTimestamp(doc.updated_at)}
                    </td>
                    <td style={{ padding: "12px 16px", textAlign: "right" }}>
                      <div
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 6,
                        }}
                      >
                        <button
                          type="button"
                          className="kf-btn kf-btn-secondary"
                          style={{ height: 30, padding: "0 10px", fontSize: 12 }}
                          onClick={() => void handleInspect(doc.id)}
                        >
                          <Eye size={13} strokeWidth={1.75} />
                          Inspect
                        </button>
                        {canMutate && (
                          <button
                            type="button"
                            className="kf-btn kf-btn-ghost"
                            style={{
                              height: 30,
                              padding: "0 10px",
                              fontSize: 12,
                              color: "var(--status-error-text)",
                            }}
                            onClick={() => {
                              setDeleteError(null);
                              setDeleteTarget(doc);
                            }}
                          >
                            <Trash2 size={13} strokeWidth={1.75} />
                            Delete
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        )}
      </div>

      {/* Upload Modal */}
      {isUploadOpen && canMutate && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Upload document"
          style={{
            position: "fixed",
            inset: 0,
            backgroundColor: "rgba(48, 49, 46, 0.35)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 16,
            zIndex: 50,
          }}
        >
          <div
            className="kf-card kf-card-pad"
            style={{ width: "100%", maxWidth: 460 }}
          >
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                marginBottom: 16,
              }}
            >
              <h2 className="kf-h2">Upload Document</h2>
              <button
                type="button"
                className="kf-btn kf-btn-ghost"
                style={{ height: 30, padding: "0 8px" }}
                onClick={() => setIsUploadOpen(false)}
                aria-label="Close upload dialog"
              >
                <X size={16} />
              </button>
            </div>

            <form
              onSubmit={handleUploadSubmit}
              style={{ display: "flex", flexDirection: "column", gap: 16 }}
            >
              {uploadError && <StructuredErrorAlert error={uploadError} />}

              <div className="kf-field">
                <label htmlFor="doc-file" className="kf-label">
                  File (.pdf, .docx, .md, .txt — max 25 MB)
                </label>
                <input
                  ref={fileInputRef}
                  id="doc-file"
                  type="file"
                  accept=".pdf,.docx,.md,.txt"
                  onChange={handleFileChange}
                  className="kf-input"
                  style={{ paddingTop: 6 }}
                />
                {selectedFile && (
                  <span className="kf-muted" style={{ fontSize: 12 }}>
                    Selected: {selectedFile.name} ({formatBytes(selectedFile.size)})
                  </span>
                )}
              </div>

              <div className="kf-field">
                <label htmlFor="doc-title" className="kf-label">
                  Title (optional)
                </label>
                <input
                  id="doc-title"
                  type="text"
                  className="kf-input"
                  placeholder="Defaults to filename if omitted"
                  value={uploadTitle}
                  onChange={(e) => setUploadTitle(e.target.value)}
                  maxLength={255}
                />
              </div>

              <div
                style={{
                  display: "flex",
                  justifyContent: "flex-end",
                  gap: 8,
                  marginTop: 4,
                }}
              >
                <button
                  type="button"
                  className="kf-btn kf-btn-secondary"
                  onClick={() => setIsUploadOpen(false)}
                  disabled={isUploading}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="kf-btn kf-btn-primary"
                  disabled={isUploading || !selectedFile}
                >
                  {isUploading ? "Uploading..." : "Start Ingestion"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Inspect Detail Modal */}
      {(inspectDoc || isInspectLoading || inspectError) && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Document details"
          style={{
            position: "fixed",
            inset: 0,
            backgroundColor: "rgba(48, 49, 46, 0.35)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 16,
            zIndex: 50,
          }}
        >
          <div
            className="kf-card kf-card-pad"
            style={{ width: "100%", maxWidth: 540, maxHeight: "85vh", overflowY: "auto" }}
          >
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                marginBottom: 16,
              }}
            >
              <h2 className="kf-h2">Document &amp; Ingestion Details</h2>
              <button
                type="button"
                className="kf-btn kf-btn-ghost"
                style={{ height: 30, padding: "0 8px" }}
                onClick={() => {
                  setInspectDoc(null);
                  setInspectError(null);
                }}
                aria-label="Close detail dialog"
              >
                <X size={16} />
              </button>
            </div>

            {isInspectLoading ? (
              <p className="kf-muted">Loading document metadata...</p>
            ) : inspectError ? (
              <StructuredErrorAlert error={inspectError} />
            ) : inspectDoc ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
                <div
                  style={{
                    display: "grid",
                    gridTemplateColumns: "130px 1fr",
                    gap: "8px 12px",
                    fontSize: 13,
                  }}
                >
                  <span className="kf-muted">Title</span>
                  <span style={{ fontWeight: 500 }}>{inspectDoc.title}</span>

                  <span className="kf-muted">Filename</span>
                  <span className="kf-mono">{inspectDoc.filename}</span>

                  <span className="kf-muted">Status</span>
                  <div>
                    <StatusBadge status={inspectDoc.status} />
                  </div>

                  <span className="kf-muted">Chunks</span>
                  <span className="kf-mono">{inspectDoc.chunk_count}</span>

                  <span className="kf-muted">Size</span>
                  <span>{formatBytes(inspectDoc.size_bytes)}</span>

                  <span className="kf-muted">SHA-256</span>
                  <span className="kf-mono" style={{ wordBreak: "break-all" }}>
                    {inspectDoc.file_sha256}
                  </span>
                </div>

                {inspectDoc.latest_job && (
                  <div
                    style={{
                      borderTop: "1px solid var(--border-subtle)",
                      paddingTop: 14,
                    }}
                  >
                    <h3
                      style={{
                        margin: "0 0 10px 0",
                        fontSize: 13,
                        fontWeight: 600,
                      }}
                    >
                      Latest Ingestion Job
                    </h3>
                    <div
                      style={{
                        display: "grid",
                        gridTemplateColumns: "130px 1fr",
                        gap: "6px 12px",
                        fontSize: 12,
                      }}
                    >
                      <span className="kf-muted">Job ID</span>
                      <span className="kf-mono">{inspectDoc.latest_job.id}</span>

                      <span className="kf-muted">Attempts</span>
                      <span className="kf-mono">
                        {inspectDoc.latest_job.attempt_count}
                      </span>

                      <span className="kf-muted">Tokens Used</span>
                      <span className="kf-mono">
                        {inspectDoc.latest_job.tokens_used}
                      </span>

                      <span className="kf-muted">Latency</span>
                      <span className="kf-mono">
                        {inspectDoc.latest_job.latency_ms} ms
                      </span>

                      <span className="kf-muted">Est. Cost</span>
                      <span className="kf-mono">
                        ${String(inspectDoc.latest_job.estimated_cost_usd)}
                      </span>
                    </div>

                    {inspectDoc.latest_job.error_message && (
                      <div
                        className="kf-alert kf-alert-error"
                        style={{ marginTop: 12 }}
                        role="alert"
                      >
                        <AlertCircle size={15} />
                        <span>
                          {inspectDoc.latest_job.error_code
                            ? `[${inspectDoc.latest_job.error_code}] `
                            : ""}
                          {inspectDoc.latest_job.error_message}
                        </span>
                      </div>
                    )}
                  </div>
                )}
              </div>
            ) : null}
          </div>
        </div>
      )}

      {/* Delete Confirmation Modal */}
      {deleteTarget && canMutate && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Confirm document deletion"
          style={{
            position: "fixed",
            inset: 0,
            backgroundColor: "rgba(48, 49, 46, 0.35)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 16,
            zIndex: 50,
          }}
        >
          <div
            className="kf-card kf-card-pad"
            style={{ width: "100%", maxWidth: 420 }}
          >
            <h2 className="kf-h2" style={{ marginBottom: 8 }}>
              Delete document?
            </h2>
            <p className="kf-muted" style={{ margin: "0 0 16px 0", fontSize: 13 }}>
              This will permanently remove{" "}
              <strong style={{ color: "var(--text-primary)" }}>
                {deleteTarget.title}
              </strong>{" "}
              and all indexed chunks from this tenant.
            </p>

            {deleteError && (
              <StructuredErrorAlert
                error={deleteError}
                style={{ marginBottom: 12 }}
              />
            )}

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                type="button"
                className="kf-btn kf-btn-secondary"
                onClick={() => setDeleteTarget(null)}
                disabled={isDeleting}
              >
                Cancel
              </button>
              <button
                type="button"
                className="kf-btn"
                style={{
                  backgroundColor: "var(--status-error-text)",
                  color: "var(--bg-surface)",
                }}
                onClick={() => void handleDeleteConfirm()}
                disabled={isDeleting}
              >
                {isDeleting ? "Deleting..." : "Delete"}
              </button>
            </div>
          </div>
        </div>
      )}
    </AppShell>
  );
}
