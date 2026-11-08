"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Icon } from "@/app/lib/Icon";
import { WorkspaceHeader } from "@/app/lib/WorkspaceHeader";
import { authApi, type CurrentUser } from "@/app/lib/auth-api";
import { AuthNotice } from "@/app/lib/AuthNotice";
import { SignOutButton } from "@/app/lib/SignOutButton";

export default function SettingsPage() {
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [account, setAccount] = useState<CurrentUser | null>(null);
  const [legal, setLegal] = useState<{
    terms_accepted_at: string | null;
    terms_version: string | null;
    privacy_accepted_at: string | null;
    privacy_version: string | null;
  } | null>(null);

  useEffect(() => {
    authApi.me().then(setAccount).catch(() => setNotice("Unable to load account details."));
    async function loadAcceptance() {
      try {
        const res = await fetch(`${process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000"}/v1/auth/me/legal-acceptance`, {
          method: "GET",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
        });
        if (!res.ok) throw new Error("Unable to load legal acceptance status.");
        setLegal(await res.json());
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
          <p className="settings-kicker">ACCOUNT &amp; SECURITY</p>
          <h1>Settings</h1>
          <p className="settings-subtitle">Manage your hospital workspace, legal preferences, and session.</p>
        </div>

        <AuthNotice message={notice} />

        <div className="settings-grid">
          <section className="settings-account-card" aria-label="Account and workspace">
            <span className="settings-account-icon"><Icon name="hospital" size={21}/></span>
            <div>
              <p>Hospital workspace</p>
              <strong>{account?.memberships[0]?.tenant_name || "Loading workspace…"}</strong>
            </div>
            <div className="settings-account-email">
              <p>Signed in as</p>
              <strong>{account?.email || "Loading account…"}</strong>
            </div>
          </section>
          <section className="settings-card">
            <header className="settings-card-header">
              <span className="settings-card-icon"><Icon name="shield" size={17} /></span>
              <div><h2>Privacy &amp; Security</h2><p>Your legal preferences and active session.</p></div>
            </header>
            <div className="settings-card-body">
              <div className="settings-group">
                <div className="settings-group-heading">
                  <div><h3>Legal agreements</h3><p>Acceptance is securely recorded and remains linked to your account.</p></div>
                  <span className="settings-group-label">REQUIRED</span>
                </div>
                {legal ? (
                  <div className="settings-legal-list">
                    <div className="settings-legal-item">
                      <span className="settings-legal-label">Terms &amp; Conditions</span>
                      <span className="settings-legal-value">
                        {legal.terms_version ? `Accepted v${legal.terms_version} ${new Date(legal.terms_accepted_at || 0).toLocaleDateString()}` : "Not accepted"}
                      </span>
                      <Link href="/terms">Review</Link>
                    </div>
                    <div className="settings-legal-item">
                      <span className="settings-legal-label">Privacy Policy</span>
                      <span className="settings-legal-value">
                        {legal.privacy_version ? `Accepted v${legal.privacy_version} ${new Date(legal.privacy_accepted_at || 0).toLocaleDateString()}` : "Not accepted"}
                      </span>
                      <Link href="/privacy-policy">Review</Link>
                    </div>
                  </div>
                ) : (
                  <div className="settings-legal-loading">Loading acceptance status…</div>
                )}
                <button
                  className="settings-button primary-button"
                  type="button"
                  onClick={() => saveAcceptance("1.0")}
                  disabled={busy}
                >
                  {busy ? "Saving…" : "Accept Current Versions"}
                </button>
              </div>

              <div className="settings-group">
                <div className="settings-group-heading">
                  <div><h3>Session</h3><p>Sign out to end access on this device. Saved records are not affected.</p></div>
                </div>
                <div className="settings-session-item">
                  <span className="settings-session-status"><i/> Active session</span>
                  <span className="settings-session-value">Protected hospital access</span>
                </div>
                <SignOutButton className="settings-signout-button" />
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
