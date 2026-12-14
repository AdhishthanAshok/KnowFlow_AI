"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Bell,
  Building2,
  CheckSquare,
  ChevronDown,
  FileText,
  LogOut,
  type LucideIcon,
  Menu,
  MessageSquareText,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  Users,
  X,
} from "lucide-react";
import { ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";

interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
}

const NAV_ITEMS: NavItem[] = [
  { href: "/documents", label: "Documents", icon: FileText },
  { href: "/qa", label: "Grounded Q&A", icon: MessageSquareText },
  { href: "/approvals", label: "Approvals", icon: CheckSquare },
  { href: "/team", label: "Team", icon: Users },
];

interface AppShellProps {
  title: string;
  breadcrumb?: string;
  children: React.ReactNode;
}

export function AppShell({ title, breadcrumb, children }: AppShellProps) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, isLoading, logout, switchTenant } = useAuth();

  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [accountMenuOpen, setAccountMenuOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [switchingWorkspace, setSwitchingWorkspace] = useState(false);
  const [switchError, setSwitchError] = useState<string | null>(null);

  async function handleWorkspaceSwitch(nextTenantId: string) {
    if (!user || nextTenantId === user.tenant_id || switchingWorkspace) {
      return;
    }
    setSwitchError(null);
    setSwitchingWorkspace(true);
    try {
      await switchTenant({ tenant_id: nextTenantId });
      router.refresh();
    } catch (err) {
      if (err instanceof ApiError) {
        setSwitchError(err.message);
      } else {
        setSwitchError("Unable to switch workspace.");
      }
    } finally {
      setSwitchingWorkspace(false);
    }
  }

  useEffect(() => {
    if (!isLoading && !user) {
      router.replace("/login");
    }
  }, [isLoading, user, router]);

  useEffect(() => {
    setMobileOpen(false);
    setAccountMenuOpen(false);
  }, [pathname]);

  if (isLoading || !user) {
    return (
      <main className="kf-auth-shell">
        <div
          className="kf-card kf-card-pad"
          style={{ minWidth: 300, textAlign: "center" }}
        >
          <p className="kf-h2" style={{ marginBottom: 4 }}>
            Loading workspace
          </p>
          <p className="kf-muted" style={{ margin: 0, fontSize: 13 }}>
            Verifying tenant session...
          </p>
        </div>
      </main>
    );
  }

  return (
    <div className="kf-app-frame">
      <div
        className="kf-sidebar-backdrop"
        data-open={mobileOpen}
        onClick={() => setMobileOpen(false)}
        aria-hidden="true"
      />

      <aside
        className="kf-sidebar"
        data-collapsed={collapsed}
        data-mobile-open={mobileOpen}
        aria-label="Workspace navigation"
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          {/* Brand + Collapse Toggle */}
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: collapsed ? "center" : "space-between",
              padding: "4px 6px",
              minHeight: 36,
            }}
          >
            {!collapsed && (
              <Link
                href="/documents"
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  fontWeight: 600,
                  fontSize: 15,
                  letterSpacing: "-0.015em",
                }}
              >
                <img
                  src="/logo.png"
                  alt="KnowFlow"
                  width={24}
                  height={24}
                  style={{
                    borderRadius: 6,
                    objectFit: "cover",
                    display: "block",
                  }}
                />
                <span>KnowFlow</span>
              </Link>
            )}

            <button
              type="button"
              className="kf-btn kf-btn-ghost"
              onClick={() => setCollapsed((prev) => !prev)}
              aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
              title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
              style={{ width: 30, height: 30, padding: 0 }}
            >
              {collapsed ? (
                <PanelLeftOpen size={16} strokeWidth={1.75} />
              ) : (
                <PanelLeftClose size={16} strokeWidth={1.75} />
              )}
            </button>
          </div>

          {/* Primary Navigation */}
          <nav style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const isActive =
                pathname === item.href || pathname.startsWith(`${item.href}/`);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className="kf-nav-item"
                  data-active={isActive}
                  title={collapsed ? item.label : undefined}
                  style={{
                    justifyContent: collapsed ? "center" : "flex-start",
                    padding: collapsed ? "0" : "0 12px",
                  }}
                >
                  <Icon size={17} strokeWidth={1.75} />
                  {!collapsed && <span>{item.label}</span>}
                </Link>
              );
            })}
          </nav>
        </div>

        {/* Active Tenant & Role Badge */}
        <div
          style={{
            borderTop: "1px solid var(--border-subtle)",
            paddingTop: 12,
          }}
        >
          {collapsed ? (
            <div
              style={{
                display: "flex",
                justifyContent: "center",
                padding: "6px 0",
              }}
              title={`${user.tenant_slug} (${user.role})`}
            >
              <Building2 size={16} strokeWidth={1.75} />
            </div>
          ) : (
            <div
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 6,
                padding: "8px 10px",
                borderRadius: "var(--radius-md)",
                backgroundColor: "var(--bg-surface)",
                border: "1px solid var(--border-subtle)",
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
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                    fontSize: 12,
                    fontWeight: 500,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                  title={`${user.tenant_name} (${user.tenant_slug})`}
                >
                  <Building2 size={14} strokeWidth={1.75} />
                  {user.tenant_name || user.tenant_slug}
                </span>
                <span className="kf-badge kf-badge-accent">{user.role}</span>
              </div>
              {user.memberships.length > 1 ? (
                <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  <select
                    aria-label="Switch active workspace"
                    className="kf-input"
                    value={user.tenant_id}
                    disabled={switchingWorkspace}
                    onChange={(e) => void handleWorkspaceSwitch(e.target.value)}
                    style={{
                      height: 28,
                      fontSize: 12,
                      padding: "0 8px",
                    }}
                  >
                    {user.memberships.map((membership) => (
                      <option
                        key={membership.tenant_id}
                        value={membership.tenant_id}
                      >
                        {membership.tenant_name} ({membership.role})
                      </option>
                    ))}
                  </select>
                  {switchError && (
                    <span
                      style={{
                        fontSize: 11,
                        color: "var(--status-error-text)",
                      }}
                    >
                      {switchError}
                    </span>
                  )}
                </div>
              ) : (
                <span
                  className="kf-muted"
                  style={{
                    fontSize: 11,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  Tenant isolation active
                </span>
              )}
            </div>
          )}
        </div>
      </aside>

      {/* Main Column */}
      <div className="kf-main-column">
        <header className="kf-topbar">
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <button
              type="button"
              className="kf-btn kf-btn-ghost kf-mobile-menu-btn"
              onClick={() => setMobileOpen((prev) => !prev)}
              aria-label="Toggle navigation menu"
              style={{ width: 32, height: 32, padding: 0 }}
            >
              {mobileOpen ? (
                <X size={18} strokeWidth={1.75} />
              ) : (
                <Menu size={18} strokeWidth={1.75} />
              )}
            </button>

            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span className="kf-muted" style={{ fontSize: 13 }}>
                {breadcrumb ?? "Workspace"}
              </span>
              <span className="kf-muted" style={{ fontSize: 13 }}>
                /
              </span>
              <span style={{ fontSize: 14, fontWeight: 600 }}>{title}</span>
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            {/* Global Search Placeholder */}
            <div
              style={{
                position: "relative",
                display: "flex",
                alignItems: "center",
              }}
            >
              <Search
                size={14}
                strokeWidth={1.75}
                style={{
                  position: "absolute",
                  left: 10,
                  color: "var(--text-secondary)",
                  pointerEvents: "none",
                }}
              />
              <input
                type="search"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search workspace..."
                aria-label="Search workspace"
                className="kf-input"
                style={{
                  width: 210,
                  height: 32,
                  paddingLeft: 30,
                  fontSize: 13,
                }}
              />
            </div>

            {/* Notifications Indicator */}
            <button
              type="button"
              className="kf-btn kf-btn-ghost"
              aria-label="Notifications"
              title="No new notifications"
              style={{ width: 32, height: 32, padding: 0 }}
            >
              <Bell size={16} strokeWidth={1.75} />
            </button>

            {/* User Account Menu */}
            <div style={{ position: "relative" }}>
              <button
                type="button"
                className="kf-btn kf-btn-secondary"
                onClick={() => setAccountMenuOpen((prev) => !prev)}
                aria-expanded={accountMenuOpen}
                style={{
                  height: 32,
                  padding: "0 10px",
                  fontSize: 13,
                  gap: 6,
                }}
              >
                <span
                  style={{
                    maxWidth: 130,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {user.full_name}
                </span>
                <ChevronDown size={14} strokeWidth={1.75} />
              </button>

              {accountMenuOpen && (
                <div
                  className="kf-card"
                  role="menu"
                  style={{
                    position: "absolute",
                    right: 0,
                    top: "calc(100% + 6px)",
                    width: 240,
                    padding: 12,
                    zIndex: 50,
                    display: "flex",
                    flexDirection: "column",
                    gap: 10,
                  }}
                >
                  <div
                    style={{
                      display: "flex",
                      flexDirection: "column",
                      gap: 2,
                      paddingBottom: 8,
                      borderBottom: "1px solid var(--border-subtle)",
                    }}
                  >
                    <span style={{ fontWeight: 600, fontSize: 13 }}>
                      {user.full_name}
                    </span>
                    <span className="kf-muted" style={{ fontSize: 12 }}>
                      {user.email}
                    </span>
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        marginTop: 4,
                      }}
                    >
                      <span className="kf-badge">{user.tenant_slug}</span>
                      <span className="kf-badge kf-badge-accent">
                        {user.role}
                      </span>
                    </div>
                  </div>

                  <button
                    type="button"
                    className="kf-btn kf-btn-ghost"
                    onClick={logout}
                    style={{
                      justifyContent: "flex-start",
                      height: 34,
                      padding: "0 8px",
                      color: "var(--status-error-text)",
                    }}
                  >
                    <LogOut size={15} strokeWidth={1.75} />
                    <span>Sign out</span>
                  </button>
                </div>
              )}
            </div>
          </div>
        </header>

        <main className="kf-main-content">{children}</main>
      </div>
    </div>
  );
}
