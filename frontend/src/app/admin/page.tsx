"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
type Hospital = { id: string; name: string; status: string; timezone: string };
type AdminUser = {
  user_id: string;
  tenant_id: string;
  tenant_name: string;
  username: string;
  email: string;
  phone: string;
  role: "hospital_admin" | "medical_staff" | "doctor";
  status: string;
  email_verified: boolean;
};
type FieldErrors = Record<string, string>;
type RequestError = Error & { fieldErrors?: FieldErrors };

function errorFromResponse(detail: unknown): RequestError {
  const fieldErrors: FieldErrors = {};
  if (detail && typeof detail === "object" && "field" in detail && "message" in detail) {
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
    response = await fetch(API + path, {
      ...init,
      credentials: "include",
      cache: "no-store",
      headers: { "Content-Type": "application/json", ...(init.headers || {}) },
    });
  } catch {
    throw new Error("Unable to reach the server. Check your connection and try again.");
  }
  const body = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) throw errorFromResponse(body?.detail);
  return body as T;
}

export default function AdminUsersPage() {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [tenants, setTenants] = useState<Hospital[]>([]);
  const [hospitalName, setHospitalName] = useState("");
  const [form, setForm] = useState({ tenant_id: "", username: "", password: "", email: "", phone: "", role: "medical_staff" as AdminUser["role"] });
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});

  async function load() {
    try {
      const me = await request<{ is_platform_admin: boolean }>("/v1/auth/me");
      setAllowed(me.is_platform_admin);
      if (!me.is_platform_admin) return;
      const [hospitalList, userList] = await Promise.all([
        request<Hospital[]>("/v1/tenants"),
        request<AdminUser[]>("/v1/admin/users"),
      ]);
      setTenants(hospitalList);
      setUsers(userList);
      setForm(current => ({ ...current, tenant_id: current.tenant_id || hospitalList[0]?.id || "" }));
    } catch {
      setAllowed(false);
    }
  }

  useEffect(() => { void load(); }, []);

  async function createHospital(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    try {
      const tenant = await request<Hospital>("/v1/tenants", {
        method: "POST",
        body: JSON.stringify({ name: hospitalName.trim(), timezone: "Asia/Kolkata" }),
      });
      setHospitalName("");
      setNotice("Hospital workspace created. You can now add doctors and staff.");
      await load();
      setForm(current => ({ ...current, tenant_id: tenant.id }));
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not create hospital workspace.");
    } finally {
      setBusy(false);
    }
  }

  async function createUser(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    setFieldErrors({});
    try {
      const created = await request<AdminUser>("/v1/admin/users", {
        method: "POST",
        body: JSON.stringify({ ...form, username: form.username.trim().toLowerCase(), email: form.email.trim().toLowerCase() }),
      });
      setForm(current => ({ ...current, username: "", password: "", email: "", phone: "" }));
      setNotice(`Account created for ${created.username}. Share the username and initial password with the staff member securely.`);
      await load();
    } catch (error) {
      const requestError = error as RequestError;
      setFieldErrors(requestError.fieldErrors || {});
      setNotice(requestError.message || "Could not create account.");
    } finally {
      setBusy(false);
    }
  }

  async function assign(user: AdminUser) {
    if (!form.tenant_id) return;
    const moving = user.tenant_id !== form.tenant_id;
    const message = moving
      ? `Move ${user.username} and their existing patient records into the selected hospital workspace, then activate the account?`
      : `Activate ${user.username} in the selected hospital workspace?`;
    if (!window.confirm(message)) return;
    try {
      await request("/v1/admin/users/" + user.user_id + "/assign", {
        method: "POST",
        body: JSON.stringify({ tenant_id: form.tenant_id, role: user.role }),
      });
      setNotice(`${user.username} is now active in the selected hospital workspace.`);
      await load();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not assign this account.");
    }
  }

  async function disable(user: AdminUser) {
    if (!window.confirm(`Disable ${user.username}? They will be signed out and lose hospital access immediately.`)) return;
    try {
      await request("/v1/admin/users/" + user.user_id + "/disable", { method: "POST" });
      setNotice(`Access disabled for ${user.username}.`);
      await load();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not disable account.");
    }
  }

  const activeTenants = tenants.filter(tenant => tenant.status === "active");

  if (allowed === null) return <main className="management-page"><section className="management-card">Loading admin workspace…</section></main>;
  if (!allowed) return <main className="management-page"><section className="management-card"><h1>Admin access required</h1><p>Sign in with the authorised platform-owner Google account to manage hospital workspaces.</p><Link className="management-primary" href="/login">Return to login</Link></section></main>;

  return (
    <main className="management-page admin-users-page">
      <header className="management-header">
        <Link className="brand" href="/"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link>
        <button type="button" className="management-back" onClick={async () => { await request<void>("/v1/auth/logout", { method: "POST" }); window.location.assign("/login"); }}>Sign out</button>
      </header>
      <div className="management-content">
        <div className="management-intro"><p className="eyebrow">PLATFORM ADMINISTRATION</p><h1>Hospital <em>access.</em></h1><p>Create one shared hospital workspace, then give every doctor and staff member an individual account.</p></div>

        <section className="management-card">
          <div className="management-card-head"><span className="management-icon">＋</span><div><h2>Hospital workspace</h2><p>All authorised staff in this hospital work with the same hospital patient records.</p></div></div>
          {activeTenants.length > 0 ? (
            <div className="management-form">
              <label>Active hospital<select value={form.tenant_id} onChange={event => setForm(current => ({ ...current, tenant_id: event.target.value }))}>{activeTenants.map(tenant => <option key={tenant.id} value={tenant.id}>{tenant.name}</option>)}</select></label>
              <p className="management-notice">Workspace ready. New accounts will be added to the selected hospital.</p>
            </div>
          ) : (
            <form className="management-form" onSubmit={createHospital}>
              <label>Hospital name<input required minLength={2} maxLength={200} value={hospitalName} onChange={event => setHospitalName(event.target.value)} placeholder="e.g. City Care Hospital" /></label>
              <button className="management-primary" disabled={busy}>{busy ? "Creating…" : "＋ Create hospital workspace"}</button>
            </form>
          )}
        </section>

        {activeTenants.length > 0 && (
          <div className="management-grid admin-user-grid">
            <section className="management-card">
              <div className="management-card-head"><span className="management-icon">＋</span><div><h2>Create a staff account</h2><p>Each doctor and staff member gets their own username and password. No invitation PIN or email activation is needed.</p></div></div>
              <form className="management-form" onSubmit={createUser}>
                <label>Username<input required minLength={3} maxLength={48} pattern="[A-Za-z0-9_.-]+" autoComplete="off" aria-invalid={!!fieldErrors.username} value={form.username} onChange={event => { setForm(current => ({ ...current, username: event.target.value })); setFieldErrors(current => ({ ...current, username: "" })); }} placeholder="e.g. dr.rahul" />{fieldErrors.username && <small className="field-error">{fieldErrors.username}</small>}</label>
                <label>Initial password<input required type="password" minLength={10} maxLength={72} autoComplete="new-password" aria-invalid={!!fieldErrors.password} value={form.password} onChange={event => { setForm(current => ({ ...current, password: event.target.value })); setFieldErrors(current => ({ ...current, password: "" })); }} placeholder="At least 10 characters" />{fieldErrors.password && <small className="field-error">{fieldErrors.password}</small>}</label>
                <label>Email address<input required type="email" autoComplete="off" aria-invalid={!!fieldErrors.email} value={form.email} onChange={event => { setForm(current => ({ ...current, email: event.target.value })); setFieldErrors(current => ({ ...current, email: "" })); }} placeholder="doctor@hospital.com" />{fieldErrors.email && <small className="field-error">{fieldErrors.email}</small>}</label>
                <label>Mobile number<input required type="tel" minLength={7} maxLength={32} autoComplete="off" aria-invalid={!!fieldErrors.phone} value={form.phone} onChange={event => { setForm(current => ({ ...current, phone: event.target.value })); setFieldErrors(current => ({ ...current, phone: "" })); }} placeholder="+91 98765 43210" />{fieldErrors.phone && <small className="field-error">{fieldErrors.phone}</small>}</label>
                <label>Role<select value={form.role} onChange={event => setForm(current => ({ ...current, role: event.target.value as AdminUser["role"] }))}><option value="doctor">Doctor</option><option value="medical_staff">Medical staff</option><option value="hospital_admin">Hospital administrator</option></select></label>
                <button className="management-primary" disabled={busy || !form.tenant_id}>{busy ? "Creating…" : "＋ Create account"}</button>
              </form>
              <p className="management-notice" role="status" aria-live="polite">{notice}</p>
            </section>
            <aside className="management-side"><div className="management-side-mark">✳</div><h2>One hospital. Individual accounts.</h2><ul><li>Every team member signs in with their own credentials.</li><li>All authorised team members share the selected hospital workspace.</li><li>Passwords are hashed by the backend and never returned by the API.</li><li>Disabling an account revokes its active sessions.</li></ul></aside>
          </div>
        )}

        <section className="management-card admin-users-list">
          <div className="management-card-head"><div><h2>Hospital team</h2><p>{users.length} staff accounts</p></div></div>
          <div className="admin-user-rows">
            {users.length === 0 ? <p>No staff accounts yet.</p> : users.map(user => (
              <div className="admin-user-row" key={user.user_id}>
                <div><strong>{user.username}</strong><span>{user.email} · {user.phone}</span><span>{user.tenant_name} · {user.role.replace("_", " ")}</span></div>
                <span className={"admin-user-status " + (user.status === "active" ? "verified" : "pending")}>{user.status === "active" ? "Active" : user.status}</span>
                {(user.tenant_id !== form.tenant_id || user.status !== "active" || !user.email_verified) && user.status !== "disabled" && <button type="button" className="management-secondary" disabled={!form.tenant_id} onClick={() => void assign(user)}>{user.status === "active" ? "Move to selected hospital" : "Move & activate"}</button>}{user.status !== "disabled" && <button type="button" className="management-secondary" onClick={() => void disable(user)}>Disable</button>}
              </div>
            ))}
          </div>
        </section>
        {notice && <p className="management-notice" role="status" aria-live="polite">{notice}</p>}
      </div>
    </main>
  );
}
