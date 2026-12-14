"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  Check,
  Copy,
  Eye,
  EyeOff,
  KeyRound,
  RefreshCw,
  Shield,
  Trash2,
  UserPlus,
  Users,
  X,
} from "lucide-react";
import { AppShell } from "@/components/app-shell";
import {
  ApiError,
  MemberResponse,
  RoleType,
  tenantsApi,
} from "@/lib/api";
import { useAuth } from "@/lib/auth-context";

interface ProvisionedCredentials {
  fullName: string;
  email: string;
  password: string;
  role: RoleType;
  tenantName: string;
  tenantSlug: string;
}

const ROLE_OPTIONS: { value: RoleType; label: string; description: string }[] = [
  {
    value: "member",
    label: "Member",
    description: "Upload documents, run Q&A, and trigger workflows.",
  },
  {
    value: "viewer",
    label: "Viewer",
    description: "Read-only access to documents, Q&A, and workflow runs.",
  },
  {
    value: "admin",
    label: "Admin",
    description: "Full workspace control including team and approvals.",
  },
];

function formatJoinedDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  }).format(date);
}

function generateTempPassword(): string {
  const chars = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%";
  let result = "Kf!";
  for (let i = 0; i < 11; i += 1) {
    result += chars.charAt(Math.floor(Math.random() * chars.length));
  }
  return result;
}

export default function TeamPage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";

  const [members, setMembers] = useState<MemberResponse[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [errorBanner, setErrorBanner] = useState<{
    message: string;
    code?: string;
    requestId?: string | null;
  } | null>(null);

  // Add member modal state
  const [modalOpen, setModalOpen] = useState(false);
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [role, setRole] = useState<RoleType>("member");
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  // One-time credential handoff card
  const [provisionedCreds, setProvisionedCreds] =
    useState<ProvisionedCredentials | null>(null);
  const [copiedCreds, setCopiedCreds] = useState(false);
  const [copiedModalPass, setCopiedModalPass] = useState(false);

  // Inline row mutations
  const [updatingUserId, setUpdatingUserId] = useState<string | null>(null);
  const [confirmRemoveMember, setConfirmRemoveMember] =
    useState<MemberResponse | null>(null);
  const [removingUserId, setRemovingUserId] = useState<string | null>(null);

  const loadMembers = useCallback(async () => {
    setLoading(true);
    setErrorBanner(null);
    try {
      const res = await tenantsApi.listMembers();
      setMembers(res.items);
      setTotal(res.total);
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorBanner({
          message: err.message,
          code: err.errorCode,
          requestId: err.requestId,
        });
      } else {
        setErrorBanner({ message: "Failed to load workspace members." });
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (user) {
      void loadMembers();
    }
  }, [user, loadMembers]);

  const adminCount = useMemo(
    () => members.filter((m) => m.role === "admin" && m.is_active).length,
    [members]
  );

  function openAddModal() {
    setFullName("");
    setEmail("");
    setPassword(generateTempPassword());
    setShowPassword(false);
    setRole("member");
    setFormError(null);
    setCopiedModalPass(false);
    setModalOpen(true);
  }

  async function handleCopyModalPassword() {
    if (!password) {
      return;
    }
    try {
      await navigator.clipboard.writeText(password);
      setCopiedModalPass(true);
      setTimeout(() => setCopiedModalPass(false), 2000);
    } catch {
      // Clipboard API may be unavailable in restricted contexts
    }
  }

  async function handleCopyProvisionedCredentials() {
    if (!provisionedCreds) {
      return;
    }
    const text = [
      `KnowFlow AI Workspace Credentials`,
      `Workspace: ${provisionedCreds.tenantName} (${provisionedCreds.tenantSlug})`,
      `Login Email: ${provisionedCreds.email}`,
      `Temporary Password: ${provisionedCreds.password || "(Use existing account password)"}`,
      `Role: ${provisionedCreds.role}`,
    ].join("\n");
    try {
      await navigator.clipboard.writeText(text);
      setCopiedCreds(true);
      setTimeout(() => setCopiedCreds(false), 2500);
    } catch {
      // Ignore clipboard permission errors
    }
  }

  async function handleAddMember(e: React.FormEvent) {
    e.preventDefault();
    if (!user) {
      return;
    }
    setFormError(null);

    const trimmedEmail = email.trim();
    const trimmedName = fullName.trim();
    if (!trimmedEmail) {
      setFormError("Email address is required.");
      return;
    }
    if (password && password.length < 8) {
      setFormError("Temporary password must be at least 8 characters.");
      return;
    }

    setSubmitting(true);
    try {
      const created = await tenantsApi.addMember({
        email: trimmedEmail,
        full_name: trimmedName || undefined,
        password: password || undefined,
        role,
      });

      setProvisionedCreds({
        fullName: created.full_name,
        email: created.email,
        password,
        role: created.role,
        tenantName: user.tenant_name,
        tenantSlug: user.tenant_slug,
      });
      setCopiedCreds(false);
      setModalOpen(false);
      await loadMembers();
    } catch (err) {
      if (err instanceof ApiError) {
        setFormError(
          err.requestId
            ? `${err.message} (${err.errorCode} · ${err.requestId})`
            : `${err.message} (${err.errorCode})`
        );
      } else {
        setFormError("Unable to add team member. Please try again.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function handleRoleChange(member: MemberResponse, nextRole: RoleType) {
    if (member.role === nextRole) {
      return;
    }
    setErrorBanner(null);
    setUpdatingUserId(member.user_id);
    try {
      const updated = await tenantsApi.updateMemberRole(member.user_id, {
        role: nextRole,
      });
      setMembers((prev) =>
        prev.map((m) => (m.user_id === updated.user_id ? updated : m))
      );
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorBanner({
          message: err.message,
          code: err.errorCode,
          requestId: err.requestId,
        });
      } else {
        setErrorBanner({ message: "Failed to update member role." });
      }
    } finally {
      setUpdatingUserId(null);
    }
  }

  async function handleRemoveMember() {
    if (!confirmRemoveMember) {
      return;
    }
    const target = confirmRemoveMember;
    setErrorBanner(null);
    setRemovingUserId(target.user_id);
    try {
      await tenantsApi.removeMember(target.user_id);
      setConfirmRemoveMember(null);
      await loadMembers();
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorBanner({
          message: err.message,
          code: err.errorCode,
          requestId: err.requestId,
        });
      } else {
        setErrorBanner({ message: "Failed to remove team member." });
      }
      setConfirmRemoveMember(null);
    } finally {
      setRemovingUserId(null);
    }
  }

  return (
    <AppShell title="Team & Members" breadcrumb="Workspace">
      <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
        {/* Header Row */}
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
              Team &amp; Members
            </h1>
            <p className="kf-muted" style={{ margin: 0, fontSize: 13 }}>
              Workspace{" "}
              <strong style={{ color: "var(--text-primary)" }}>
                {user?.tenant_name}
              </strong>{" "}
              <span className="kf-mono">({user?.tenant_slug})</span> · {total}{" "}
              {total === 1 ? "member" : "members"} · {adminCount}{" "}
              {adminCount === 1 ? "admin" : "admins"}
            </p>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button
              type="button"
              className="kf-btn kf-btn-secondary"
              onClick={() => void loadMembers()}
              disabled={loading}
            >
              <RefreshCw size={15} strokeWidth={1.75} />
              <span>Refresh</span>
            </button>

            {isAdmin && (
              <button
                type="button"
                className="kf-btn kf-btn-primary"
                onClick={openAddModal}
              >
                <UserPlus size={15} strokeWidth={1.75} />
                <span>Add Team Member</span>
              </button>
            )}
          </div>
        </div>

        {/* Read-only notice for non-admins */}
        {!isAdmin && (
          <div className="kf-alert" style={{ backgroundColor: "var(--bg-surface)" }}>
            <Shield size={16} strokeWidth={1.75} style={{ flexShrink: 0, marginTop: 1 }} />
            <span>
              You are signed in as <strong className="kf-mono">{user?.role}</strong>.
              Team directory is read-only; workspace admins manage member provisioning
              and roles.
            </span>
          </div>
        )}

        {/* Error Banner */}
        {errorBanner && (
          <div className="kf-alert kf-alert-error" role="alert">
            <AlertCircle
              size={16}
              strokeWidth={1.75}
              style={{ flexShrink: 0, marginTop: 2 }}
            />
            <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
              <span>{errorBanner.message}</span>
              {(errorBanner.code || errorBanner.requestId) && (
                <span className="kf-mono" style={{ fontSize: 11, opacity: 0.85 }}>
                  {[errorBanner.code, errorBanner.requestId]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              )}
            </div>
          </div>
        )}

        {/* One-time Share Login Credentials Summary */}
        {provisionedCreds && (
          <div
            className="kf-card kf-card-pad"
            style={{
              borderColor: "var(--status-success-border)",
              backgroundColor: "var(--status-success-bg)",
              display: "flex",
              flexDirection: "column",
              gap: 12,
            }}
          >
            <div
              style={{
                display: "flex",
                alignItems: "flex-start",
                justifyContent: "space-between",
                gap: 12,
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <KeyRound
                  size={18}
                  strokeWidth={1.75}
                  style={{ color: "var(--status-success-text)" }}
                />
                <div>
                  <h2
                    className="kf-h2"
                    style={{ color: "var(--status-success-text)" }}
                  >
                    Share Login Credentials
                  </h2>
                  <p
                    style={{
                      margin: 0,
                      fontSize: 12,
                      color: "var(--status-success-text)",
                    }}
                  >
                    One-time summary for{" "}
                    <strong>{provisionedCreds.fullName}</strong>. Copy and share
                    securely; passwords are never stored in plaintext.
                  </p>
                </div>
              </div>

              <button
                type="button"
                className="kf-btn kf-btn-ghost"
                onClick={() => setProvisionedCreds(null)}
                aria-label="Dismiss credentials summary"
                style={{ width: 30, height: 30, padding: 0 }}
              >
                <X size={15} strokeWidth={1.75} />
              </button>
            </div>

            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))",
                gap: 10,
                padding: 12,
                borderRadius: "var(--radius-md)",
                backgroundColor: "var(--bg-surface)",
                border: "1px solid var(--status-success-border)",
              }}
            >
              <div>
                <div className="kf-muted" style={{ fontSize: 11 }}>
                  Workspace Slug
                </div>
                <div className="kf-mono" style={{ fontWeight: 600 }}>
                  {provisionedCreds.tenantSlug}
                </div>
              </div>
              <div>
                <div className="kf-muted" style={{ fontSize: 11 }}>
                  Email / Login ID
                </div>
                <div className="kf-mono" style={{ fontWeight: 600 }}>
                  {provisionedCreds.email}
                </div>
              </div>
              <div>
                <div className="kf-muted" style={{ fontSize: 11 }}>
                  Temporary Password
                </div>
                <div className="kf-mono" style={{ fontWeight: 600 }}>
                  {provisionedCreds.password || "Existing account password"}
                </div>
              </div>
              <div>
                <div className="kf-muted" style={{ fontSize: 11 }}>
                  Assigned Role
                </div>
                <div>
                  <span className="kf-badge kf-badge-accent">
                    {provisionedCreds.role}
                  </span>
                </div>
              </div>
            </div>

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                type="button"
                className="kf-btn kf-btn-secondary"
                onClick={() => void handleCopyProvisionedCredentials()}
                style={{ height: 34, fontSize: 13 }}
              >
                {copiedCreds ? (
                  <>
                    <Check size={14} strokeWidth={1.75} />
                    <span>Copied</span>
                  </>
                ) : (
                  <>
                    <Copy size={14} strokeWidth={1.75} />
                    <span>Copy Credentials</span>
                  </>
                )}
              </button>
            </div>
          </div>
        )}

        {/* Member Directory Table */}
        <div className="kf-card" style={{ overflow: "hidden" }}>
          <div style={{ overflowX: "auto" }}>
            <table
              style={{
                width: "100%",
                borderCollapse: "collapse",
                fontSize: 13,
              }}
            >
              <thead>
                <tr
                  style={{
                    backgroundColor: "var(--bg-rail)",
                    borderBottom: "1px solid var(--border-subtle)",
                    textAlign: "left",
                  }}
                >
                  <th style={{ padding: "10px 16px", fontWeight: 600 }}>Name</th>
                  <th style={{ padding: "10px 16px", fontWeight: 600 }}>
                    Email / Login ID
                  </th>
                  <th style={{ padding: "10px 16px", fontWeight: 600 }}>Role</th>
                  <th style={{ padding: "10px 16px", fontWeight: 600 }}>Status</th>
                  <th style={{ padding: "10px 16px", fontWeight: 600 }}>Joined</th>
                  {isAdmin && (
                    <th
                      style={{
                        padding: "10px 16px",
                        fontWeight: 600,
                        textAlign: "right",
                      }}
                    >
                      Actions
                    </th>
                  )}
                </tr>
              </thead>
              <tbody>
                {loading ? (
                  <tr>
                    <td
                      colSpan={isAdmin ? 6 : 5}
                      className="kf-muted"
                      style={{ padding: "28px 16px", textAlign: "center" }}
                    >
                      Loading workspace members...
                    </td>
                  </tr>
                ) : members.length === 0 ? (
                  <tr>
                    <td
                      colSpan={isAdmin ? 6 : 5}
                      className="kf-muted"
                      style={{ padding: "32px 16px", textAlign: "center" }}
                    >
                      <Users
                        size={20}
                        strokeWidth={1.5}
                        style={{ marginBottom: 6, opacity: 0.7 }}
                      />
                      <div>No members found in this workspace.</div>
                    </td>
                  </tr>
                ) : (
                  members.map((member) => {
                    const isSelf = member.user_id === user?.user_id;
                    const isUpdating = updatingUserId === member.user_id;

                    return (
                      <tr
                        key={member.user_id}
                        style={{
                          borderBottom: "1px solid var(--border-subtle)",
                        }}
                      >
                        <td style={{ padding: "12px 16px", fontWeight: 500 }}>
                          <div
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: 8,
                            }}
                          >
                            <span>{member.full_name}</span>
                            {isSelf && (
                              <span className="kf-badge" style={{ fontSize: 11 }}>
                                You
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="kf-mono" style={{ padding: "12px 16px" }}>
                          {member.email}
                        </td>
                        <td style={{ padding: "12px 16px" }}>
                          {isAdmin ? (
                            <select
                              aria-label={`Role for ${member.email}`}
                              className="kf-input"
                              value={member.role}
                              disabled={isUpdating}
                              onChange={(e) =>
                                void handleRoleChange(
                                  member,
                                  e.target.value as RoleType
                                )
                              }
                              style={{
                                width: 120,
                                height: 32,
                                fontSize: 13,
                                padding: "0 8px",
                              }}
                            >
                              <option value="admin">admin</option>
                              <option value="member">member</option>
                              <option value="viewer">viewer</option>
                            </select>
                          ) : (
                            <span
                              className={
                                member.role === "admin"
                                  ? "kf-badge kf-badge-accent"
                                  : "kf-badge"
                              }
                            >
                              {member.role}
                            </span>
                          )}
                        </td>
                        <td style={{ padding: "12px 16px" }}>
                          <span
                            className="kf-badge"
                            style={
                              member.is_active
                                ? {
                                    backgroundColor: "var(--status-success-bg)",
                                    borderColor: "var(--status-success-border)",
                                    color: "var(--status-success-text)",
                                  }
                                : {
                                    backgroundColor: "var(--status-error-bg)",
                                    borderColor: "var(--status-error-border)",
                                    color: "var(--status-error-text)",
                                  }
                            }
                          >
                            {member.is_active ? "Active" : "Inactive"}
                          </span>
                        </td>
                        <td className="kf-muted" style={{ padding: "12px 16px" }}>
                          {formatJoinedDate(member.created_at)}
                        </td>
                        {isAdmin && (
                          <td style={{ padding: "12px 16px", textAlign: "right" }}>
                            <button
                              type="button"
                              className="kf-btn kf-btn-ghost"
                              onClick={() => setConfirmRemoveMember(member)}
                              disabled={isUpdating}
                              aria-label={`Remove ${member.email}`}
                              title="Remove from workspace"
                              style={{
                                height: 32,
                                padding: "0 10px",
                                color: "var(--status-error-text)",
                              }}
                            >
                              <Trash2 size={14} strokeWidth={1.75} />
                              <span>Remove</span>
                            </button>
                          </td>
                        )}
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {/* Add Team Member Modal */}
      {modalOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="add-member-title"
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 60,
            backgroundColor: "rgba(48, 49, 46, 0.35)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 16,
          }}
        >
          <div
            className="kf-card kf-card-pad"
            style={{
              width: "100%",
              maxWidth: 460,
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
              }}
            >
              <div>
                <h2 id="add-member-title" className="kf-h2">
                  Add Team Member
                </h2>
                <p className="kf-muted" style={{ margin: 0, fontSize: 12 }}>
                  Provision an employee account in{" "}
                  <strong>{user?.tenant_name}</strong>.
                </p>
              </div>
              <button
                type="button"
                className="kf-btn kf-btn-ghost"
                onClick={() => setModalOpen(false)}
                aria-label="Close modal"
                style={{ width: 32, height: 32, padding: 0 }}
              >
                <X size={16} strokeWidth={1.75} />
              </button>
            </div>

            {formError && (
              <div className="kf-alert kf-alert-error" role="alert">
                <AlertCircle
                  size={15}
                  strokeWidth={1.75}
                  style={{ flexShrink: 0, marginTop: 2 }}
                />
                <span>{formError}</span>
              </div>
            )}

            <form
              onSubmit={(e) => void handleAddMember(e)}
              style={{ display: "flex", flexDirection: "column", gap: 14 }}
            >
              <div className="kf-field">
                <label htmlFor="member-full-name" className="kf-label">
                  Full Name
                </label>
                <input
                  id="member-full-name"
                  type="text"
                  className="kf-input"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Elena Employee"
                  required
                />
              </div>

              <div className="kf-field">
                <label htmlFor="member-email" className="kf-label">
                  Email / Login ID
                </label>
                <input
                  id="member-email"
                  type="email"
                  className="kf-input"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="elena@company.com"
                  required
                />
              </div>

              <div className="kf-field">
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                  }}
                >
                  <label htmlFor="member-password" className="kf-label">
                    Temporary Password (min 8 chars)
                  </label>
                  <button
                    type="button"
                    className="kf-btn kf-btn-ghost"
                    onClick={() => setPassword(generateTempPassword())}
                    style={{ height: 24, padding: "0 6px", fontSize: 12 }}
                  >
                    Regenerate
                  </button>
                </div>

                <div style={{ display: "flex", gap: 6 }}>
                  <div style={{ position: "relative", flex: 1 }}>
                    <input
                      id="member-password"
                      type={showPassword ? "text" : "password"}
                      className="kf-input kf-mono"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      minLength={8}
                      required
                      style={{ paddingRight: 36 }}
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword((prev) => !prev)}
                      aria-label={showPassword ? "Hide password" : "Show password"}
                      style={{
                        position: "absolute",
                        right: 6,
                        top: "50%",
                        transform: "translateY(-50%)",
                        background: "transparent",
                        border: "none",
                        cursor: "pointer",
                        padding: 4,
                        color: "var(--text-secondary)",
                      }}
                    >
                      {showPassword ? <EyeOff size={15} /> : <Eye size={15} />}
                    </button>
                  </div>

                  <button
                    type="button"
                    className="kf-btn kf-btn-secondary"
                    onClick={() => void handleCopyModalPassword()}
                    title="Copy password"
                    style={{ padding: "0 10px" }}
                  >
                    {copiedModalPass ? <Check size={15} /> : <Copy size={15} />}
                  </button>
                </div>
                <span className="kf-muted" style={{ fontSize: 11 }}>
                  If this email already exists in another workspace, their
                  existing password remains active.
                </span>
              </div>

              <div className="kf-field">
                <label htmlFor="member-role" className="kf-label">
                  Workspace Role
                </label>
                <select
                  id="member-role"
                  className="kf-input"
                  value={role}
                  onChange={(e) => setRole(e.target.value as RoleType)}
                >
                  {ROLE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label} — {opt.description}
                    </option>
                  ))}
                </select>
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
                  onClick={() => setModalOpen(false)}
                  disabled={submitting}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="kf-btn kf-btn-primary"
                  disabled={submitting}
                >
                  {submitting ? "Adding..." : "Create Member"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Remove Member Confirmation Modal */}
      {confirmRemoveMember && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="remove-member-title"
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 60,
            backgroundColor: "rgba(48, 49, 46, 0.35)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 16,
          }}
        >
          <div
            className="kf-card kf-card-pad"
            style={{
              width: "100%",
              maxWidth: 420,
              display: "flex",
              flexDirection: "column",
              gap: 14,
            }}
          >
            <h2 id="remove-member-title" className="kf-h2">
              Remove Team Member
            </h2>
            <p className="kf-muted" style={{ margin: 0, fontSize: 13 }}>
              Remove <strong>{confirmRemoveMember.full_name}</strong> (
              <span className="kf-mono">{confirmRemoveMember.email}</span>) from{" "}
              <strong>{user?.tenant_name}</strong>? Their access to this
              workspace will be revoked immediately.
            </p>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                type="button"
                className="kf-btn kf-btn-secondary"
                onClick={() => setConfirmRemoveMember(null)}
                disabled={removingUserId === confirmRemoveMember.user_id}
              >
                Cancel
              </button>
              <button
                type="button"
                className="kf-btn"
                onClick={() => void handleRemoveMember()}
                disabled={removingUserId === confirmRemoveMember.user_id}
                style={{
                  backgroundColor: "var(--status-error-text)",
                  color: "#FBFAF6",
                }}
              >
                {removingUserId === confirmRemoveMember.user_id
                  ? "Removing..."
                  : "Remove Member"}
              </button>
            </div>
          </div>
        </div>
      )}
    </AppShell>
  );
}
