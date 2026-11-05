"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { Icon } from "../lib/Icon";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
type Hospital = { id: string; name: string; status: string; timezone: string };
type CreatedHospital = { tenant_id: string; name: string; username: string; status: string };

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
  if (!response.ok) {
    const detail = body?.detail;
    throw new Error(typeof detail === "string" ? detail : "Request failed. Check the hospital name and try again.");
  }
  return body as T;
}

export default function AdminUsersPage() {
  const [hospitals, setHospitals] = useState<Hospital[]>([]);
  const [hospitalName, setHospitalName] = useState("");
  const [hospitalUsername, setHospitalUsername] = useState("");
  const [hospitalPassword, setHospitalPassword] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [allowed, setAllowed] = useState<boolean | null>(null);

  async function loadHospitals() {
    const list = await request<Hospital[]>("/v1/tenants");
    setHospitals(list);
  }

  useEffect(() => {
    async function load() {
      try {
        const me = await request<{ is_platform_admin: boolean }>("/v1/auth/me");
        setAllowed(me.is_platform_admin);
        if (me.is_platform_admin) await loadHospitals();
      } catch {
        setAllowed(false);
      }
    }
    void load();
  }, []);

  async function createHospital(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setNotice("");
    try {
      const created = await request<CreatedHospital>("/v1/tenants", {
        method: "POST",
        body: JSON.stringify({ name: hospitalName.trim(), username: hospitalUsername.trim().toLowerCase(), password: hospitalPassword, timezone: "Asia/Kolkata" }),
      });
      setHospitalName("");
      setHospitalUsername("");
      setHospitalPassword("");
      await loadHospitals();
      setNotice(`${created.name} created. Hospital login username: ${created.username}. Save the password you set securely.`);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not create hospital workspace.");
    } finally {
      setBusy(false);
    }
  }

  if (allowed === null) return <main className="management-page"><section className="management-card">Loading admin workspace…</section></main>;
  if (!allowed) return <main className="management-page"><section className="management-card"><h1>Admin access required</h1><p>Sign in with the authorised platform-owner Google account to manage hospital workspaces.</p><Link className="management-primary" href="/login">Return to login</Link></section></main>;

  return (
    <main className="management-page admin-users-page">
      <header className="management-header">
        <Link className="brand" href="/admin"><span className="brand-mark"><span/><span/><span/><span/></span><span className="brand-name">discharge<span>summary</span></span></Link>
        <button type="button" className="management-back" onClick={async () => { try { await request<void>("/v1/auth/logout", { method: "POST" }); } catch { /* Continue to sign-in if the network is unavailable. */ } window.location.assign("/login"); }}><Icon name="log-out" size={16}/> Sign out</button>
      </header>

      <div className="management-content">
        <div className="management-intro">
          <p className="eyebrow">PLATFORM ADMINISTRATION</p>
          <h1>Hospital <em>workspaces.</em></h1>
          <p>Create and manage hospital workspaces. Each hospital has its own completely separate patients, uploads, and discharge summaries.</p>
        </div>

        <section className="management-card">
          <div className="management-card-head">
            <span className="management-icon"><Icon name="hospital" size={20}/></span>
            <div><h2>Create a hospital</h2><p>Each new hospital starts with an independent, empty workspace.</p></div>
          </div>
          <form className="management-form" onSubmit={createHospital}>
            <label>Hospital name
              <input required minLength={2} maxLength={200} value={hospitalName} onChange={event => setHospitalName(event.target.value)} placeholder="e.g. City Care Hospital" />
            </label>
            <label>Hospital login username
              <input required minLength={3} maxLength={48} pattern="[A-Za-z0-9_.-]+" autoComplete="off" value={hospitalUsername} onChange={event => setHospitalUsername(event.target.value)} placeholder="e.g. citycare.hospital" />
            </label>
            <label>Hospital login password
              <input required type="password" minLength={10} maxLength={72} autoComplete="new-password" value={hospitalPassword} onChange={event => setHospitalPassword(event.target.value)} placeholder="At least 10 characters" />
            </label>
            <button className="management-primary" disabled={busy || hospitalName.trim().length < 2 || hospitalUsername.trim().length < 3 || hospitalPassword.length < 10}>
              {busy ? "Creating…" : <><Icon name="plus" size={17}/> Create hospital workspace</>}
            </button>
            {notice && <p className="management-notice" role="status" aria-live="polite">{notice}</p>}
          </form>
        </section>

        <section className="management-card admin-users-list">
          <div className="management-card-head">
            <div><h2>Registered hospitals</h2><p>{hospitals.length} hospital {hospitals.length === 1 ? "workspace" : "workspaces"}</p></div>
          </div>
          {hospitals.length === 0 ? (
            <p className="management-notice">No hospitals created yet. Use the form above to create the first workspace.</p>
          ) : (
            <div className="admin-user-rows">
              {hospitals.map(hospital => (
                <div className="admin-user-row" key={hospital.id}>
                  <div>
                    <strong><Icon name="hospital" size={17}/> {hospital.name}</strong>
                    <span>Hospital workspace · {hospital.timezone}</span>
                    <span>Patient records and discharge summaries are isolated to this hospital.</span>
                  </div>
                  <span className={"admin-user-status " + (hospital.status === "active" ? "verified" : "pending")}>
                    {hospital.status === "active" ? <><Icon name="check" size={13}/> Active</> : hospital.status}
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </main>
  );
}
