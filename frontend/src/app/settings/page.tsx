"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Icon } from "@/app/lib/Icon";
import { WorkspaceHeader } from "@/app/lib/WorkspaceHeader";
import { authApi } from "@/app/lib/auth-api";
import { AuthNotice } from "@/app/lib/AuthNotice";

export default function SettingsPage() {
  const router = useRouter();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [legal, setLegal] = useState<{
    terms_accepted_at: string | null;
    terms_version: string | null;
    privacy_accepted_at: string | null;
    privacy_version: string | null;
  } | null>(null);

  useEffect(() => {
    async function loadAcceptance() {
      try {
        const res = await fetch(`${process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000"}/v1/auth/me/legal-acceptance`, {
          method: "GET",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
        });
        if (res.ok) {
          setLegal(await res.json());
        }
      } catch {
        setNotice("Unable to load legal acceptance status.");
      }
    }
    loadAcceptance();
  }, []);

  async function saveAcceptance(version: string) {
    setBusy(true);
    setNotice("");
    try {
      const res = await fetch(`${process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000"}/v1/auth/legal-acceptance`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ terms_version: version, privacy_version: version }),
      });
      if (res.ok) {
        const data = await res.json();
        setLegal(data);
        setNotice("Legal acceptance saved.");
      } else {
        setNotice("Failed to save legal acceptance.");
      }
    } catch {
      setNotice("Failed to save legal acceptance.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="patient-workspace settings-page">
      <WorkspaceHeader active="settings" />
      <section className="patient-workspace-content">
        <div className="settings-header">
          <Link href="/patients" className="settings-back secondary-button">
            <Icon name="chevron-left" size={16} /> Back
          </Link>
          <h1>Settings</h1>
          <p className="settings-subtitle">Manage your account and privacy preferences.</p>
        </div>

        <AuthNotice message={notice} />

        <div className="settings-grid">
          <section className="settings-card">
            <header className="settings-card-header">
              <Icon name="shield" size={16} />
              <h2>Privacy &amp; Security</h2>
            </header>
            <div className="settings-card-body">
              <div className="settings-group">
                <div className="settings-group-title">Legal Acceptance</div>
                {legal ? (
                  <div className="settings-legal-list">
                    <div className="settings-legal-item">
                      <span className="settings-legal-label">Terms &amp; Conditions</span>
                      <span className="settings-legal-value">
                        {legal.terms_version ? `Accepted v${legal.terms_version} ${new Date(legal.terms_accepted_at || 0).toLocaleDateString()}` : "Not accepted"}
                      </span>
                    </div>
                    <div className="settings-legal-item">
                      <span className="settings-legal-label">Privacy Policy</span>
                      <span className="settings-legal-value">
                        {legal.privacy_version ? `Accepted v${legal.privacy_version} ${new Date(legal.privacy_accepted_at || 0).toLocaleDateString()}` : "Not accepted"}
                      </span>
                    </div>
                  </div>
                ) : (
                  <div className="settings-legal-loading">Loading acceptance status…</div>
                )}
                <button
                  className="settings-button secondary-button"
                  type="button"
                  onClick={() => saveAcceptance("1.0")}
                  disabled={busy}
                >
                  {busy ? "Saving…" : "Accept Current Versions"}
                </button>
                <p className="settings-legal-note">
                  Accepting the Terms &amp; Conditions and Privacy Policy is required to use the application.
                  Acceptance is recorded on the server and persists across sessions.
                </p>
              </div>

              <div className="settings-group">
                <div className="settings-group-title">Session</div>
                <div className="settings-session-item">
                  <span className="settings-session-label">Authentication cookie</span>
                  <span className="settings-session-value">discharge_session (HttpOnly, SameSite=Lax)</span>
                </div>
                <button className="settings-button secondary-button" type="button" onClick={async () => {
                  try {
                    await authApi.logout();
                  } catch {
                    // Continue to login if the session has already expired.
                  }
                  router.push("/login");
                }}>
                  Sign Out
                </button>
              </div>
            </div>
          </section>
        </div>

        <footer className="settings-footer">
          <Link href="/privacy-policy">Privacy Policy</Link>
          <Link href="/terms">Terms &amp; Conditions</Link>
        </footer>
      </section>
    </main>
  );
}
