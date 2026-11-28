"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { BrandLogo } from "../lib/BrandLogo";
import { Icon } from "../lib/Icon";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");
type Hospital = { id: string; name: string; status: string; timezone: string };
type CreatedHospital = { tenant_id: string; name: string; username: string; status: string };
type WorkspaceAdminAccount = { user_id: string; username: string; email: string | null };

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
    throw new Error(typeof detail === "string" ? detail : "Request failed. Please try again.");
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
  const [selectedHospital, setSelectedHospital] = useState<Hospital | null>(null);
  const [confirmationName, setConfirmationName] = useState("");
  const [statusBusy, setStatusBusy] = useState(false);
  const [passwordHospital, setPasswordHospital] = useState<Hospital | null>(null);
  const [passwordAccounts, setPasswordAccounts] = useState<WorkspaceAdminAccount[]>([]);
  const [passwordAccountId, setPasswordAccountId] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showNewPassword, setShowNewPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [passwordBusy, setPasswordBusy] = useState(false);
  const [passwordSuccess, setPasswordSuccess] = useState(false);
  const [passwordError, setPasswordError] = useState("");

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

  function closeStatusDialog() {
    if (statusBusy) return;
    setSelectedHospital(null);
    setConfirmationName("");
  }

  async function updateHospitalStatus() {
    if (!selectedHospital || statusBusy || confirmationName.trim() !== selectedHospital.name) return;
    const nextStatus = selectedHospital.status === "suspended" ? "active" : "suspended";
    setStatusBusy(true);
    setNotice("");
    try {
      const updated = await request<Hospital>(`/v1/tenants/${selectedHospital.id}/status`, {
        method: "PATCH",
        body: JSON.stringify({ status: nextStatus }),
      });
      setHospitals((current) => current.map((hospital) => hospital.id === updated.id ? updated : hospital));
      setNotice(nextStatus === "suspended"
        ? `${selectedHospital.name} has been deactivated. Its records have been retained.`
        : `${selectedHospital.name} has been reactivated.`);
      setSelectedHospital(null);
      setConfirmationName("");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not update hospital status.");
    } finally {
      setStatusBusy(false);
    }
  }

  async function openPasswordDialog(hospital: Hospital) {
    setPasswordHospital(hospital);
    setPasswordAccounts([]);
    setPasswordAccountId("");
    setNewPassword("");
    setConfirmPassword("");
    setPasswordSuccess(false);
    setPasswordError("");
    try {
      const accounts = await request<WorkspaceAdminAccount[]>(`/v1/tenants/${hospital.id}/admin-accounts`);
      setPasswordAccounts(accounts);
      if (accounts.length === 1) setPasswordAccountId(accounts[0].user_id);
    } catch (error) {
      setPasswordError(error instanceof Error ? error.message : "Could not load workspace administrator accounts.");
    }
  }

  function closePasswordDialog() {
    if (passwordBusy) return;
    setPasswordHospital(null);
    setPasswordAccounts([]);
    setPasswordAccountId("");
    setNewPassword("");
    setConfirmPassword("");
    setPasswordSuccess(false);
    setPasswordError("");
  }

  async function changeWorkspacePassword(event: FormEvent) {
    event.preventDefault();
    if (!passwordHospital || !passwordAccountId || passwordBusy || newPassword.length < 10 || newPassword.length > 72 || newPassword !== confirmPassword) return;
    setPasswordBusy(true);
    setPasswordError("");
    try {
      await request<void>(`/v1/tenants/${passwordHospital.id}/admin-accounts/${passwordAccountId}/password`, {
        method: "PUT",
        body: JSON.stringify({ password: newPassword }),
      });
      setPasswordSuccess(true);
      setNewPassword("");
      setConfirmPassword("");
    } catch (error) {
      setPasswordError(error instanceof Error ? error.message : "Could not change this password.");
    } finally {
      setPasswordBusy(false);
    }
  }

  if (allowed === null) return <main className="management-page"><section className="management-card">Loading admin workspace…</section></main>;
  if (!allowed) return <main className="management-page"><section className="management-card"><h1>Admin access required</h1><p>Sign in with the authorised platform-owner Google account to manage hospital workspaces.</p><Link className="management-primary" href="/login">Return to login</Link></section></main>;

  const isDeactivation = selectedHospital?.status !== "suspended";
  const confirmationMatches = !!selectedHospital && confirmationName.trim() === selectedHospital.name;

  return (
    <main className="management-page admin-users-page">
      <header className="management-header">
        <Link className="brand" href="/admin" aria-label="Discharge Summary admin home"><BrandLogo /></Link>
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
                    {hospital.status === "active" ? <><Icon name="check" size={13}/> Active</> : hospital.status === "suspended" ? <><Icon name="pause-circle" size={13}/> Suspended</> : hospital.status}
                  </span>
                  <button type="button" className="management-secondary admin-password-action" onClick={() => void openPasswordDialog(hospital)}>
                    Change password
                  </button>
                  <button
                    type="button"
                    className={"admin-hospital-action " + (hospital.status === "suspended" ? "restore" : "deactivate")}
                    onClick={() => { setSelectedHospital(hospital); setConfirmationName(""); }}
                    aria-label={hospital.status === "suspended" ? `Reactivate ${hospital.name}` : `Deactivate ${hospital.name}`}
                    title={hospital.status === "suspended" ? "Reactivate workspace" : "Deactivate workspace"}
                  >
                    <Icon name={hospital.status === "suspended" ? "rotate-ccw" : "trash-2"} size={17}/>
                  </button>
                </div>
              ))}
            </div>
          )}
          <p className="admin-retention-note"><Icon name="shield-check" size={15}/> Deactivation blocks hospital access. Patient records and audit history are retained.</p>
        </section>

      </div>

      {selectedHospital && (
        <div className="admin-confirm-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) closeStatusDialog(); }}>
          <section className="admin-confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="admin-confirm-title" aria-describedby="admin-confirm-description">
            <div className={"admin-confirm-icon " + (isDeactivation ? "danger" : "safe")}>
              <Icon name={isDeactivation ? "shield-alert" : "refresh-ccw"} size={22}/>
            </div>
            <button type="button" className="admin-confirm-close" onClick={closeStatusDialog} disabled={statusBusy} aria-label="Close confirmation">
              <Icon name="x" size={18}/>
            </button>
            <p className="eyebrow">{isDeactivation ? "WORKSPACE DEACTIVATION" : "WORKSPACE RESTORATION"}</p>
            <h2 id="admin-confirm-title">{isDeactivation ? "Deactivate this hospital?" : "Reactivate this hospital?"}</h2>
            <p id="admin-confirm-description">
              {isDeactivation
                ? <> <strong>{selectedHospital.name}</strong> will immediately lose access to its workspace. This does not permanently delete the hospital or its clinical data.</>
                : <> <strong>{selectedHospital.name}</strong> will regain access to its existing workspace and retained records.</>}
            </p>
            {isDeactivation && (
              <div className="admin-confirm-warning"><Icon name="info" size={16}/> Patient records, uploaded documents, summaries, and audit history will be preserved.</div>
            )}
            <label className="admin-confirm-field">
              To confirm, type <strong>{selectedHospital.name}</strong>
              <input autoFocus value={confirmationName} onChange={event => setConfirmationName(event.target.value)} placeholder="Enter the hospital name exactly" />
            </label>
            <div className="admin-confirm-actions">
              <button type="button" className="management-secondary" onClick={closeStatusDialog} disabled={statusBusy}>Cancel</button>
              <button type="button" className={isDeactivation ? "admin-confirm-danger" : "management-primary"} onClick={updateHospitalStatus} disabled={!confirmationMatches || statusBusy}>
                {statusBusy ? "Please wait…" : isDeactivation ? <><Icon name="trash-2" size={16}/> Deactivate hospital</> : <><Icon name="rotate-ccw" size={16}/> Reactivate hospital</>}
              </button>
            </div>
          </section>
        </div>
      )}
      {passwordHospital && (
        <div className="admin-confirm-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) closePasswordDialog(); }}>
          <section className="admin-confirm-dialog admin-password-dialog" role="dialog" aria-modal="true" aria-labelledby="admin-password-title">
            <button type="button" className="admin-confirm-close" onClick={closePasswordDialog} disabled={passwordBusy} aria-label="Close password dialog"><Icon name="x" size={18}/></button>
            <p className="eyebrow">WORKSPACE SECURITY</p>
            <h2 id="admin-password-title">Change administrator password</h2>
            <p>Set a new password for an administrator in <strong>{passwordHospital.name}</strong>. Existing sessions for that account will be signed out.</p>
            {passwordError && <p className="admin-password-error" role="alert">{passwordError}</p>}
            {passwordSuccess ? (
              <div className="admin-password-success" role="status">
                <Icon name="check" size={18}/><span>Password changed successfully. The new password can now be used to sign in.</span>
                <button type="button" className="management-primary" onClick={closePasswordDialog}>Done</button>
              </div>
            ) : (
              <form className="admin-password-form" onSubmit={changeWorkspacePassword}>
                <label className="admin-confirm-field">Workspace administrator
                  <select required value={passwordAccountId} onChange={event => setPasswordAccountId(event.target.value)} disabled={passwordBusy || passwordAccounts.length === 0}>
                    <option value="">{passwordAccounts.length ? "Select an administrator" : "No active administrator accounts"}</option>
                    {passwordAccounts.map(account => <option key={account.user_id} value={account.user_id}>{account.username}{account.email ? ` · ${account.email}` : ""}</option>)}
                  </select>
                </label>
                <label className="admin-confirm-field">New password (10–72 characters)
                  <span className="admin-password-input"><input required type={showNewPassword ? "text" : "password"} autoComplete="new-password" minLength={10} maxLength={72} value={newPassword} onChange={event => setNewPassword(event.target.value)} /><button type="button" onClick={() => setShowNewPassword(value => !value)} aria-label={showNewPassword ? "Hide new password" : "Show new password"}>{showNewPassword ? "Hide" : "Show"}</button></span>
                </label>
                <label className="admin-confirm-field">Confirm new password
                  <span className="admin-password-input"><input required type={showConfirmPassword ? "text" : "password"} autoComplete="new-password" minLength={10} maxLength={72} value={confirmPassword} onChange={event => setConfirmPassword(event.target.value)} /></span>
                </label>
                {confirmPassword && newPassword !== confirmPassword && <p className="admin-password-error" role="alert">Passwords do not match.</p>}
                <div className="admin-confirm-actions">
                  <button type="button" className="management-secondary" onClick={closePasswordDialog} disabled={passwordBusy}>Cancel</button>
                  <button type="submit" className="management-primary" disabled={passwordBusy || !passwordAccountId || newPassword.length < 10 || newPassword.length > 72 || newPassword !== confirmPassword}>
                    {passwordBusy ? "Changing…" : "Change password"}
                  </button>
                </div>
              </form>
            )}
          </section>
        </div>
      )}
    </main>
  );
}
