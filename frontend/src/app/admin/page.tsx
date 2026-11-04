"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

type Me = { user_id: string; email: string | null; memberships: { tenant_id: string; tenant_name: string; role: string }[]; is_platform_admin: boolean };
type Created = { tenant_id: string; invitation_pin: string | null; invitation_email_sent: boolean; invitation_pin_expires_at: string | null; invitation_expires_at: string };
type Tenant = { id: string; name: string; status: string; timezone: string };

export default function PlatformAdminPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [timezone, setTimezone] = useState("Asia/Kolkata");
  const [created, setCreated] = useState<Created | null>(null);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [createdEmail, setCreatedEmail] = useState("");
  const [tenants, setTenants] = useState<Tenant[]>([]);

  useEffect(() => {
    fetch(`${API}/v1/auth/me`, { credentials: "include" })
      .then(async r => { if (!r.ok) throw new Error("Please sign in to continue."); return r.json(); })
      .then(async (data: Me) => { setMe(data); if (data.is_platform_admin) { const response = await fetch(`${API}/v1/tenants`, { credentials: "include" }); if (!response.ok) throw new Error("Unable to load hospital workspaces."); setTenants(await response.json()); } })
      .catch(e => setNotice(e.message || "Unable to load your account."));
  }, []);

  async function createHospital(event: React.FormEvent) {
    event.preventDefault(); setBusy(true); setNotice(""); setCreated(null);
    try {
      const response = await fetch(`${API}/v1/tenants`, {
        method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim(), timezone, initial_admin_email: email.trim() }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Hospital workspace could not be created.");
      setCreated(data);
      setCreatedEmail(email.trim());
      setTenants(current => [...current, { id: data.tenant_id, name: name.trim(), status: "active", timezone }].sort((a,b)=>a.name.localeCompare(b.name)));
      setName(""); setEmail("");
      setNotice(data.invitation_email_sent ? "Hospital created. A setup PIN has been sent to the first administrator." : data.invitation_pin ? "Hospital created. Email is in test mode; use the PIN shown below for local testing." : "Hospital created, but email delivery failed. Check your Resend configuration before inviting the administrator again.");
    } catch (e) { setNotice(e instanceof Error ? e.message : "Something went wrong."); }
    finally { setBusy(false); }
  }

  if (notice.startsWith("Please sign in")) return <main className="management-page"><div className="management-card"><p className="eyebrow">SECURE ADMINISTRATION</p><h1>Sign in required</h1><p>{notice}</p><Link className="management-primary" href="/login">Go to sign in</Link></div></main>;
  if (me && !me.is_platform_admin) return <main className="management-page"><div className="management-card"><p className="eyebrow">ACCESS RESTRICTED</p><h1>Platform admin access required</h1><p>Your account does not have platform-level permissions. Ask an existing platform administrator for access.</p><Link className="management-secondary" href="/">Return to workspace</Link></div></main>;

  return <main className="management-page">
    <header className="management-header"><Link className="brand" href="/"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link><Link href="/" className="management-back">← Workspace</Link></header>
    <div className="management-content">
      <div className="management-intro"><p className="eyebrow">PLATFORM CONTROL CENTRE</p><h1>Hospitals, <em>under one roof.</em></h1><p>Create and provision hospital workspaces. Each hospital operates in its own isolated tenant, with its own administrator and team.</p></div>
      <div className="management-grid">
        <section className="management-card"><div className="management-card-head"><span className="management-icon">＋</span><div><h2>Register a hospital</h2><p>Create a tenant and invite its first administrator.</p></div></div>
          <form onSubmit={createHospital} className="management-form">
            <label>Hospital / organisation name<input required maxLength={200} value={name} onChange={e=>setName(e.target.value)} placeholder="e.g. Silverline Hospital"/></label>
            <label>First administrator's work email<input required type="email" value={email} onChange={e=>setEmail(e.target.value)} placeholder="admin@hospital.com"/></label>
            <label>Default timezone<select value={timezone} onChange={e=>setTimezone(e.target.value)}><option value="Asia/Kolkata">India — Asia/Kolkata</option><option value="UTC">UTC</option><option value="Asia/Dubai">UAE — Asia/Dubai</option><option value="Europe/London">UK — Europe/London</option><option value="America/New_York">US Eastern — America/New_York</option></select></label>
            <button className="management-primary" disabled={busy || !me?.is_platform_admin}>{busy ? "Creating workspace…" : "Create hospital workspace"} <span>↗</span></button>
          </form>
          {notice && <p className="management-notice" role="status">{notice}</p>}
          {created && <div className="management-invite"><strong>Administrator invitation created</strong><p>The one-time PIN was issued to <b>{createdEmail}</b>. The PIN expires {created.invitation_pin_expires_at ? new Date(created.invitation_pin_expires_at).toLocaleString() : "in ten minutes"}.</p>{created.invitation_pin && <div className="management-copy-row"><input readOnly value={created.invitation_pin}/><button type="button" onClick={()=>navigator.clipboard.writeText(created.invitation_pin || "")}>Copy PIN</button></div>}<small>{created.invitation_email_sent ? "Check the invited administrator’s inbox." : created.invitation_pin ? "Local/test mode: share this PIN securely." : "Email delivery failed. Verify Resend configuration."} · Hospital ID: {created.tenant_id}</small></div>}
        </section>
        <aside className="management-side"><div className="management-side-mark">✳</div><h2>Secure by design.</h2><ul><li>Every hospital gets an isolated workspace.</li><li>Invitation PINs are delivered to the invited email address.</li><li>Setup PINs expire after ten minutes and can be used once.</li><li>Hospital administrators manage doctors and staff within their own hospital.</li></ul><div className="management-side-foot">Signed in as <strong>{me?.email || "Loading account…"}</strong></div></aside>
      </div>
      {me?.is_platform_admin && <section className="management-card management-tenant-list"><div className="management-card-head"><span className="management-icon">▦</span><div><h2>Hospital workspaces</h2><p>{tenants.length} registered {tenants.length === 1 ? "workspace" : "workspaces"}</p></div></div>{tenants.length ? <div className="management-tenant-table">{tenants.map(tenant=><div className="management-tenant-row" key={tenant.id}><span><strong>{tenant.name}</strong><small>{tenant.timezone} · {tenant.id}</small></span><em>{tenant.status}</em></div>)}</div> : <p>No hospital workspaces have been created yet.</p>}</section>}
    </div>
  </main>;
}
