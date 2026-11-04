"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { apiErrorMessage } from "../lib/api-error.js";
import { invitationActivationUrl, invitationShareMessage } from "../lib/invitation-flow.js";
import { authNoticeKind, authNoticeRole } from "../lib/auth-notice";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

export default function PlatformPage() {
  const [me, setMe] = useState<{ email: string | null; is_platform_admin: boolean } | null>(null);
  const [loading, setLoading] = useState(true);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [timezone, setTimezone] = useState("Asia/Kolkata");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [created, setCreated] = useState<{ tenant_id: string; invitation_pin: string | null; invitation_pin_expires_at: string | null } | null>(null);
  const [createdEmail, setCreatedEmail] = useState("");

  useEffect(() => {
    fetch(`${API}/v1/auth/me`, { credentials: "include" })
      .then(async response => {
        if (!response.ok) throw new Error(await apiErrorMessage(response, response.status === 401 ? "Please sign in to continue." : "Unable to load your account."));
        return response.json();
      })
      .then(setMe)
      .catch(error => setNotice(error instanceof Error ? error.message : "Unable to load your account."))
      .finally(() => setLoading(false));
  }, []);

  async function createHospital(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    setCreated(null);
    try {
      const response = await fetch(`${API}/v1/tenants`, { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: name.trim(), timezone, initial_admin_email: email.trim() }) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Hospital workspace could not be created.");
      setCreated(data);
      setCreatedEmail(email.trim());
      setName("");
      setEmail("");
      setNotice("Hospital created. Share the invitation link and code with the first administrator.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Unable to create the hospital workspace.");
    } finally {
      setBusy(false);
    }
  }

  if (loading) return <main className="management-page"><section className="management-card"><p role="status">Loading account…</p></section></main>;
  if (!me) return <main className="management-page"><section className="management-card"><h1>Sign in required</h1><p>{notice || "Please sign in to continue."}</p><Link className="management-primary" href="/login?next=%2Fplatform">Go to sign in</Link></section></main>;
  if (!me.is_platform_admin) return <main className="management-page"><section className="management-card"><h1>Platform admin access required</h1><p>This account does not have platform-level permissions.</p><Link className="management-secondary" href="/hospital">Return to hospital workspace</Link></section></main>;

  const invitationUrl = created ? invitationActivationUrl(typeof window === "undefined" ? "" : window.location.origin, createdEmail) : "";
  return (
    <main className="management-page">
      <header className="management-header"><Link className="brand" href="/"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link><Link href="/hospital" className="management-back">Hospital workspace</Link></header>
      <div className="management-content">
        <div className="management-intro"><p className="eyebrow">PLATFORM CONTROL CENTRE</p><h1>Hospitals, <em>under one roof.</em></h1><p>Create and provision isolated hospital workspaces.</p></div>
        <div className="management-grid">
          <section className="management-card">
            <div className="management-card-head"><span className="management-icon">＋</span><div><h2>Register a hospital</h2><p>Create a tenant and invite its first administrator.</p></div></div>
            <form className="management-form" onSubmit={createHospital}>
              <label>Hospital / organisation name<input required maxLength={200} value={name} onChange={event => setName(event.target.value)} /></label>
              <label>First administrator&apos;s work email<input required type="email" value={email} onChange={event => setEmail(event.target.value)} /></label>
              <label>Default timezone<select value={timezone} onChange={event => setTimezone(event.target.value)}><option value="Asia/Kolkata">India — Asia/Kolkata</option><option value="UTC">UTC</option><option value="Asia/Dubai">UAE — Asia/Dubai</option><option value="Europe/London">UK — Europe/London</option><option value="America/New_York">US Eastern — America/New_York</option></select></label>
              <button className="management-primary" disabled={busy}>{busy ? "Creating workspace…" : "Create hospital workspace"} <span>↗</span></button>
            </form>
            {notice && <p className={`management-notice management-notice-${authNoticeKind(notice)}`} role={authNoticeRole(notice)}>{notice}</p>}
            {created && <div className="management-invite"><strong>First hospital-admin invitation</strong><div className="management-copy-row"><input readOnly value={`${invitationUrl} Invitation code: ${created.invitation_pin || ""}`} /><button type="button" onClick={() => navigator.clipboard.writeText(invitationShareMessage(invitationUrl, created.invitation_pin || ""))}>Copy invitation link/code</button></div><Link href={invitationUrl}>Open invitation activation</Link></div>}
          </section>
          <aside className="management-side"><div className="management-side-mark">✳</div><h2>Secure by design.</h2><ul><li>Hospital workspaces remain isolated.</li><li>Invitations are email-bound, expiring, and single-use.</li></ul><div className="management-side-foot">Signed in as <strong>{me.email}</strong></div></aside>
        </div>
      </div>
    </main>
  );
}
