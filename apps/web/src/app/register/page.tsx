"use client";

import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertCircle, ArrowRight } from "lucide-react";
import { ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";

interface FieldErrors {
  tenantName?: string;
  fullName?: string;
  email?: string;
  password?: string;
}

function toSlugPreview(name: string): string {
  return name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 80);
}

export default function RegisterPage() {
  const router = useRouter();
  const { register, isAuthenticated, isLoading } = useAuth();

  const [tenantName, setTenantName] = useState("");
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const slugPreview = useMemo(() => toSlugPreview(tenantName), [tenantName]);

  useEffect(() => {
    if (!isLoading && isAuthenticated) {
      router.replace("/documents");
    }
  }, [isAuthenticated, isLoading, router]);

  function validate(): boolean {
    const nextErrors: FieldErrors = {};
    const cleanOrg = tenantName.trim();
    const cleanName = fullName.trim();
    const cleanEmail = email.trim().toLowerCase();

    if (cleanOrg.length < 2) {
      nextErrors.tenantName = "Organization name must be at least 2 characters.";
    }
    if (!cleanName) {
      nextErrors.fullName = "Full name is required.";
    }
    if (!cleanEmail || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(cleanEmail)) {
      nextErrors.email = "Enter a valid work email address.";
    }
    if (password.length < 8) {
      nextErrors.password = "Password must be at least 8 characters.";
    }

    setFieldErrors(nextErrors);
    return Object.keys(nextErrors).length === 0;
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);
    if (!validate()) {
      return;
    }

    setSubmitting(true);
    try {
      await register({
        tenant_name: tenantName.trim(),
        full_name: fullName.trim(),
        email: email.trim().toLowerCase(),
        password,
      });
      router.replace("/documents");
    } catch (err) {
      if (err instanceof ApiError) {
        const ref = err.requestId ? ` (ref: ${err.requestId})` : "";
        setFormError(`[${err.errorCode}] ${err.message}${ref}`);
      } else {
        setFormError(
          "Unable to create workspace. Check your connection and try again."
        );
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="kf-auth-shell">
      <section
        className="kf-card kf-auth-card"
        aria-labelledby="register-heading"
      >
        <div style={{ marginBottom: 24 }}>
          <div
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 8,
              marginBottom: 16,
            }}
          >
            <span
              style={{
                width: 24,
                height: 24,
                borderRadius: 6,
                backgroundColor: "var(--accent)",
                color: "var(--accent-contrast)",
                display: "inline-flex",
                alignItems: "center",
                justifyContent: "center",
                fontSize: 12,
                fontWeight: 600,
              }}
            >
              K
            </span>
            <span style={{ fontWeight: 600, fontSize: 14 }}>KnowFlow AI</span>
          </div>

          <h1
            id="register-heading"
            className="kf-h1"
            style={{ marginBottom: 4 }}
          >
            Create your workspace
          </h1>
          <p className="kf-muted" style={{ margin: 0, fontSize: 13 }}>
            Provision an isolated tenant and administrator account.
          </p>
        </div>

        {formError && (
          <div
            className="kf-alert kf-alert-error"
            role="alert"
            style={{ marginBottom: 16 }}
          >
            <AlertCircle
              size={16}
              strokeWidth={1.75}
              style={{ flexShrink: 0, marginTop: 1 }}
            />
            <span>{formError}</span>
          </div>
        )}

        <form
          onSubmit={handleSubmit}
          noValidate
          style={{ display: "flex", flexDirection: "column", gap: 16 }}
        >
          <div className="kf-field">
            <label htmlFor="tenant_name" className="kf-label">
              Organization name
            </label>
            <input
              id="tenant_name"
              name="tenant_name"
              type="text"
              autoComplete="organization"
              placeholder="Acme Corp"
              className="kf-input"
              value={tenantName}
              onChange={(e) => setTenantName(e.target.value)}
              aria-invalid={Boolean(fieldErrors.tenantName)}
            />
            {slugPreview && !fieldErrors.tenantName && (
              <p className="kf-muted" style={{ margin: 0, fontSize: 12 }}>
                Workspace slug: <span className="kf-mono">{slugPreview}</span>
              </p>
            )}
            {fieldErrors.tenantName && (
              <p className="kf-field-error">{fieldErrors.tenantName}</p>
            )}
          </div>

          <div className="kf-field">
            <label htmlFor="full_name" className="kf-label">
              Full name
            </label>
            <input
              id="full_name"
              name="full_name"
              type="text"
              autoComplete="name"
              placeholder="Alex Rivera"
              className="kf-input"
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              aria-invalid={Boolean(fieldErrors.fullName)}
            />
            {fieldErrors.fullName && (
              <p className="kf-field-error">{fieldErrors.fullName}</p>
            )}
          </div>

          <div className="kf-field">
            <label htmlFor="email" className="kf-label">
              Work email
            </label>
            <input
              id="email"
              name="email"
              type="email"
              autoComplete="email"
              placeholder="alex@acme.com"
              className="kf-input"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              aria-invalid={Boolean(fieldErrors.email)}
            />
            {fieldErrors.email && (
              <p className="kf-field-error">{fieldErrors.email}</p>
            )}
          </div>

          <div className="kf-field">
            <label htmlFor="password" className="kf-label">
              Password
            </label>
            <input
              id="password"
              name="password"
              type="password"
              autoComplete="new-password"
              placeholder="Minimum 8 characters"
              className="kf-input"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              aria-invalid={Boolean(fieldErrors.password)}
            />
            {fieldErrors.password && (
              <p className="kf-field-error">{fieldErrors.password}</p>
            )}
          </div>

          <button
            type="submit"
            className="kf-btn kf-btn-primary"
            disabled={submitting}
            style={{ width: "100%", marginTop: 4 }}
          >
            <span>{submitting ? "Creating workspace..." : "Create workspace"}</span>
            {!submitting && <ArrowRight size={15} strokeWidth={1.75} />}
          </button>
        </form>

        <p
          className="kf-muted"
          style={{
            marginTop: 20,
            marginBottom: 0,
            fontSize: 13,
            textAlign: "center",
          }}
        >
          Already have an account?{" "}
          <Link
            href="/login"
            style={{
              color: "var(--accent)",
              fontWeight: 500,
              textDecoration: "underline",
              textUnderlineOffset: 3,
            }}
          >
            Sign in
          </Link>
        </p>
      </section>
    </main>
  );
}
