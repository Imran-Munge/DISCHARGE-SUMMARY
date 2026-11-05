"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
type AdminUser = { user_id: string; username: string; email: string; phone: string; status: string; email_verified: boolean; verification_code?: string; email_sent?: boolean };

type FieldErrors = Record<string, string>;
type RequestError = Error & { fieldErrors?: FieldErrors };

function errorFromResponse(detail: unknown): RequestError {
  const fieldErrors: FieldErrors = {};
  if (Array.isArray(detail)) {
    for (const item of detail) {
      if (item && typeof item === "object" && "field" in item && "message" in item) {
        fieldErrors[String(item.field)] = String(item.message);
      }
    }
  } else if (detail && typeof detail === "object" && "field" in detail && "message" in detail) {
    fieldErrors[String(detail.field)] = String(detail.message);
  }
  const message = Object.keys(fieldErrors).length
    ? Object.entries(fieldErrors).map(([field, text]) => `${field}: ${text}`).join(" · ")
    : typeof detail === "string" ? detail : "Request failed. Check your details and try again.";
  const error = new Error(message) as RequestError;
  error.fieldErrors = fieldErrors;
  return error;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(API + path, { ...init, credentials: "include", headers: { "Content-Type": "application/json", ...(init.headers || {}) } });
  } catch {
    throw new Error("Unable to reach the server. Check your connection and try again.");
  }
  const body = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) throw errorFromResponse(body?.detail);
  return body as T;
}

export default function AdminUsersPage() {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [form, setForm] = useState({ username: "", password: "", email: "", phone: "" });
  const [created, setCreated] = useState<AdminUser | null>(null);
  const [code, setCode] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});

  async function load() {
    try { const me = await request<{ is_platform_admin: boolean }>("/v1/auth/me"); setAllowed(me.is_platform_admin); if (me.is_platform_admin) setUsers(await request<AdminUser[]>("/v1/admin/users")); }
    catch { setAllowed(false); }
  }
  useEffect(() => { void load(); }, []);

  async function create(event: FormEvent) {
    event.preventDefault(); setBusy(true); setNotice(""); setCreated(null); setFieldErrors({});
    try {
      const user = await request<AdminUser>("/v1/admin/users", { method: "POST", body: JSON.stringify(form) });
      setCreated(user); setCode(user.verification_code || ""); setForm({ username: "", password: "", email: "", phone: "" });
      setNotice(user.verification_code ? "User created. Use the local verification code below to verify their email." : user.email_sent ? "User created. A verification code has been emailed to the user." : "User created, but email delivery failed. Check Resend configuration before trying again.");
      await load();
    } catch (e) {
      const error = e as RequestError;
      setFieldErrors(error.fieldErrors || {});
      setNotice(error.message || "Could not create user. Check the highlighted fields.");
    }
    finally { setBusy(false); }
  }

  async function verify(event: FormEvent) {
    event.preventDefault(); if (!created) return; setBusy(true); setNotice("");
    try {
      await request("/v1/admin/users/verify-email", { method: "POST", body: JSON.stringify({ email: created.email, code }) });
      setCreated(null); setCode(""); setNotice("Email verified. User account is now active."); await load();
    } catch (e) { setNotice(e instanceof Error ? e.message : "Verification failed."); }
    finally { setBusy(false); }
  }

  async function resend(user: AdminUser) {
    try {
      const result = await request<AdminUser>("/v1/admin/users/" + user.user_id + "/resend-verification", { method: "POST" });
      setCreated(result); setCode(result.verification_code || "");
      setNotice(result.verification_code ? "New local verification code generated." : result.email_sent ? "A new verification code has been emailed." : "Email delivery failed. Check Resend configuration.");
    } catch (e) { setNotice(e instanceof Error ? e.message : "Could not resend verification code."); }
  }

  async function disable(user: AdminUser) {
    if (!window.confirm("Disable this user account?")) return;
    try { await request("/v1/admin/users/" + user.user_id + "/disable", { method: "POST" }); await load(); }
    catch (e) { setNotice(e instanceof Error ? e.message : "Could not disable account."); }
  }

  if (allowed === null) return <main className="management-page"><section className="management-card">Loading admin workspace…</section></main>;
  if (!allowed) return <main className="management-page"><section className="management-card"><h1>Admin access required</h1><p>Sign in with blackmintlabs@gmail.com to manage users.</p><Link className="management-primary" href="/login">Return to login</Link></section></main>;

  return <main className="management-page admin-users-page">
    <header className="management-header"><Link className="brand" href="/"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link><button type="button" className="management-back" onClick={async()=>{await fetch(API+"/v1/auth/logout",{method:"POST",credentials:"include"});window.location.assign("/login");}}>Sign out</button></header>
    <div className="management-content">
      <div className="management-intro"><p className="eyebrow">PLATFORM ADMINISTRATION</p><h1>Manage <em>users.</em></h1><p>Create a private workspace for each user and verify their email before access is enabled.</p></div>
      <div className="management-grid admin-user-grid">
        <section className="management-card">
          <div className="management-card-head"><span className="management-icon">＋</span><div><h2>Create a user</h2><p>Set their login details and contact information.</p></div></div>
          <form className="management-form" onSubmit={create}>
            <label>Username<input required minLength={3} maxLength={48} pattern="[A-Za-z0-9_.-]+" aria-invalid={!!fieldErrors.username} aria-describedby={fieldErrors.username ? "username-error" : undefined} value={form.username} onChange={e=>{setForm({...form,username:e.target.value});setFieldErrors(v=>({...v,username:""}));}} placeholder="e.g. dr.rahul"/>{fieldErrors.username && <small id="username-error" className="field-error">{fieldErrors.username}</small>}</label>
            <label>Temporary password<input required type="password" minLength={10} maxLength={72} aria-invalid={!!fieldErrors.password} aria-describedby={fieldErrors.password ? "password-error" : undefined} value={form.password} onChange={e=>{setForm({...form,password:e.target.value});setFieldErrors(v=>({...v,password:""}));}} placeholder="At least 10 characters"/>{fieldErrors.password && <small id="password-error" className="field-error">{fieldErrors.password}</small>}</label>
            <label>Email address<input required type="email" aria-invalid={!!fieldErrors.email} aria-describedby={fieldErrors.email ? "email-error" : undefined} value={form.email} onChange={e=>{setForm({...form,email:e.target.value});setFieldErrors(v=>({...v,email:""}));}} placeholder="user@hospital.com"/>{fieldErrors.email && <small id="email-error" className="field-error">{fieldErrors.email}</small>}</label>
            <label>Mobile number<input required type="tel" minLength={7} maxLength={32} aria-invalid={!!fieldErrors.phone} aria-describedby={fieldErrors.phone ? "phone-error" : undefined} value={form.phone} onChange={e=>{setForm({...form,phone:e.target.value});setFieldErrors(v=>({...v,phone:""}));}} placeholder="+91 98765 43210"/>{fieldErrors.phone && <small id="phone-error" className="field-error">{fieldErrors.phone}</small>}</label>
            <button className="management-primary" disabled={busy}>{busy ? "Creating…" : "＋ Create user"}</button>
          </form>
          {created && <form className="management-invite" onSubmit={verify}><strong>Verify {created.email}</strong><p>Enter the six-digit code sent to the user's email.</p><input required inputMode="numeric" pattern="[0-9]{6}" maxLength={6} value={code} onChange={e=>setCode(e.target.value.replace(/\D/g,"").slice(0,6))} placeholder="000000"/><button className="management-primary" disabled={busy}>Verify email and activate</button></form>}
          {notice && <p className="management-notice" role={fieldErrors && Object.keys(fieldErrors).length ? "alert" : "status"} aria-live="polite">{notice}</p>}
        </section>
        <aside className="management-side"><div className="management-side-mark">✳</div><h2>One user, one workspace.</h2><ul><li>Users can access only their own patient records.</li><li>Email must be verified before login is enabled.</li><li>Disable access immediately when needed.</li></ul></aside>
      </div>
      <section className="management-card admin-users-list"><div className="management-card-head"><div><h2>Users</h2><p>{users.length} accounts created</p></div></div>
        <div className="admin-user-rows">{users.map(user=><div className="admin-user-row" key={user.user_id}><div><strong>{user.username}</strong><span>{user.email} · {user.phone}</span></div><span className={"admin-user-status " + (user.email_verified && user.status === "active" ? "verified" : "pending")}>{user.email_verified && user.status === "active" ? "Active" : user.status}</span>{!user.email_verified && user.status !== "disabled" && <button type="button" className="management-secondary" onClick={()=>void resend(user)}>Resend OTP</button>}{user.status !== "disabled" && <button type="button" className="management-secondary" onClick={()=>void disable(user)}>Disable</button>}</div>)}</div>
      </section>
    </div>
  </main>;
}
