"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertCircle, ArrowRight } from "lucide-react";
import { ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";

interface FieldErrors {
  tenantSlug?: string;
  email?: string;
  password?: string;
}

export default function LoginPage() {
  const router = useRouter();
  const { login, isAuthenticated, isLoading } = useAuth();

  const [tenantSlug, setTenantSlug] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!isLoading && isAuthenticated) {
      router.replace("/documents");
    }
  }, [isAuthenticated, isLoading, router]);

  function validate(): boolean {
    const nextErrors: FieldErrors = {};
    const cleanSlug = tenantSlug.trim().toLowerCase();
    const cleanEmail = email.trim().toLowerCase();

    if (!cleanSlug) {
      nextErrors.tenantSlug = "Organization slug is required.";
    }
    if (!cleanEmail || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(cleanEmail)) {
      nextErrors.email = "Enter a valid work email address.";
    }
    if (!password) {
      nextErrors.password = "Password is required.";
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
      await login({
        tenant_slug: tenantSlug.trim().toLowerCase(),
        email: email.trim().toLowerCase(),
        password,
      });
      router.replace("/documents");
    } catch (err) {
      if (err instanceof ApiError) {
        const ref = err.requestId ? ` (ref: ${err.requestId})` : "";
        setFormError(`${err.message}${ref}`);
      } else {
        setFormError("Unable to sign in. Check your connection and try again.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="kf-auth-shell">
      <section className="kf-card kf-auth-card" aria-labelledby="login-heading">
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

          <h1 id="login-heading" className="kf-h1" style={{ marginBottom: 4 }}>
            Sign in to your workspace
          </h1>
          <p className="kf-muted" style={{ margin: 0, fontSize: 13 }}>
            Access your organization&apos;s knowledge base and approval workflows.
          </p>
        </div>

        {formError && (
          <div
            className="kf-alert kf-alert-error"
            role="alert"
            style={{ marginBottom: 16 }}
          >
            <AlertCircle size={16} strokeWidth={1.75} style={{ flexShrink: 0, marginTop: 1 }} />
            <span>{formError}</span>
          </div>
        )}

        <form
          onSubmit={handleSubmit}
          noValidate
          style={{ display: "flex", flexDirection: "column", gap: 16 }}
        >
          <div className="kf-field">
            <label htmlFor="tenant_slug" className="kf-label">
              Organization slug
            </label>
            <input
              id="tenant_slug"
              name="tenant_slug"
              type="text"
              autoComplete="organization"
              placeholder="acme-corp"
              className="kf-input"
              value={tenantSlug}
              onChange={(e) => setTenantSlug(e.target.value)}
              aria-invalid={Boolean(fieldErrors.tenantSlug)}
            />
            {fieldErrors.tenantSlug && (
              <p className="kf-field-error">{fieldErrors.tenantSlug}</p>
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
              autoComplete="current-password"
              placeholder="Enter your password"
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
            <span>{submitting ? "Signing in..." : "Sign in"}</span>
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
          New organization?{" "}
          <Link
            href="/register"
            style={{
              color: "var(--accent)",
              fontWeight: 500,
              textDecoration: "underline",
              textUnderlineOffset: 3,
            }}
          >
            Create a workspace
          </Link>
        </p>
      </section>
    </main>
  );
}
