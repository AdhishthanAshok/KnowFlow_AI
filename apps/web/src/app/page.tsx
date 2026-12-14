"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth-context";

export default function HomePage() {
  const router = useRouter();
  const { isAuthenticated, isLoading } = useAuth();

  useEffect(() => {
    if (isLoading) {
      return;
    }
    if (isAuthenticated) {
      router.replace("/documents");
    } else {
      router.replace("/login");
    }
  }, [isAuthenticated, isLoading, router]);

  return (
    <main className="kf-auth-shell">
      <div
        className="kf-card kf-card-pad"
        style={{ minWidth: 280, textAlign: "center" }}
      >
        <p className="kf-h2" style={{ marginBottom: 4 }}>
          KnowFlow AI
        </p>
        <p className="kf-muted" style={{ margin: 0, fontSize: 13 }}>
          Checking workspace session...
        </p>
      </div>
    </main>
  );
}
