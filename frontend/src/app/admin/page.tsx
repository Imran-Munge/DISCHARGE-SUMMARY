"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { Icon } from "../lib/Icon";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
type Hospital = { id: string; name: string; status: string; timezone: string };
type CreatedHospital = { tenant_id: string; name: string; username: string; status: string };
type WorkspaceMembership = { tenant_id: string; hospital_name: string; role: string; membership_status: string; workspace_status: string };
type WorkspaceUser = { user_id: string; username: string | null; email: string | null; account_status: string; created_at: string; memberships: WorkspaceMembership[] };
type WorkspaceUserDirectory = {
  items: WorkspaceUser[];
  total: number;
  page: number;
  page_size: number;
  summary: { total_users: number; active_users: number; inactive_users: number; hospital_admins: number; doctors: number; medical_staff: number };
};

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
  const [directory, setDirectory] = useState<WorkspaceUserDirectory | null>(null);
  const [directorySearch, setDirectorySearch] = useState("");
  const [directoryRole, setDirectoryRole] = useState("");
  const [directoryTenantId, setDirectoryTenantId] = useState("");
  const [directoryAccountStatus, setDirectoryAccountStatus] = useState("");
  const [directoryWorkspaceStatus, setDirectoryWorkspaceStatus] = useState("");
  const [directoryPage, setDirectoryPage] = useState(1);
  const [directoryLoading, setDirectoryLoading] = useState(false);
  const [directoryError, setDirectoryError] = useState("");
  const [directoryRefresh, setDirectoryRefresh] = useState(0);
  const [selectedWorkspaceUser, setSelectedWorkspaceUser] = useState<WorkspaceUser | null>(null);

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

  useEffect(() => {
    if (allowed !== true) return;
    let cancelled = false;
    const params = new URLSearchParams({ page: String(directoryPage), page_size: "20" });
    if (directorySearch.trim()) params.set("search", directorySearch.trim());
    if (directoryRole) params.set("role", directoryRole);
    if (directoryTenantId) params.set("tenant_id", directoryTenantId);
    if (directoryAccountStatus) params.set("account_status", directoryAccountStatus);
    if (directoryWorkspaceStatus) params.set("workspace_status", directoryWorkspaceStatus);
    setDirectoryLoading(true);
    setDirectoryError("");
    request<WorkspaceUserDirectory>(`/v1/admin/users/workspace-directory?${params.toString()}`)
      .then(data => { if (!cancelled) setDirectory(data); })
      .catch(error => { if (!cancelled) setDirectoryError(error instanceof Error ? error.message : "Could not load workspace users."); })
      .finally(() => { if (!cancelled) setDirectoryLoading(false); });
    return () => { cancelled = true; };
  }, [allowed, directorySearch, directoryRole, directoryTenantId, directoryAccountStatus, directoryWorkspaceStatus, directoryPage, directoryRefresh]);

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
      setDirectoryRefresh(value => value + 1);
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

  if (allowed === null) return <main className="management-page"><section className="management-card">Loading admin workspace…</section></main>;
  if (!allowed) return <main className="management-page"><section className="management-card"><h1>Admin access required</h1><p>Sign in with the authorised platform-owner Google account to manage hospital workspaces.</p><Link className="management-primary" href="/login">Return to login</Link></section></main>;

  const isDeactivation = selectedHospital?.status !== "suspended";
  const confirmationMatches = !!selectedHospital && confirmationName.trim() === selectedHospital.name;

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
                    {hospital.status === "active" ? <><Icon name="check" size={13}/> Active</> : hospital.status === "suspended" ? <><Icon name="pause-circle" size={13}/> Suspended</> : hospital.status}
                  </span>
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

        <section className="management-card workspace-directory-card">
          <div className="management-card-head workspace-directory-heading">
            <span className="management-icon"><Icon name="users" size={20}/></span>
            <div><h2>Workspace users</h2><p>Registered email accounts and the hospital workspaces they can access.</p></div>
          </div>

          {directory?.summary && (
            <div className="workspace-user-stats">
              <div><span>Total accounts</span><strong>{directory.summary.total_users}</strong></div>
              <div><span>Active accounts</span><strong>{directory.summary.active_users}</strong></div>
              <div><span>Inactive accounts</span><strong>{directory.summary.inactive_users}</strong></div>
              <div><span>Hospital admins</span><strong>{directory.summary.hospital_admins}</strong></div>
              <div><span>Doctors</span><strong>{directory.summary.doctors}</strong></div>
              <div><span>Medical staff</span><strong>{directory.summary.medical_staff}</strong></div>
            </div>
          )}

          <div className="workspace-user-filters">
            <label className="workspace-user-search"><Icon name="mail" size={16}/><input aria-label="Search by email or username" value={directorySearch} onChange={event => { setDirectorySearch(event.target.value); setDirectoryPage(1); }} placeholder="Search email or username"/></label>
            <select aria-label="Filter by hospital" value={directoryTenantId} onChange={event => { setDirectoryTenantId(event.target.value); setDirectoryPage(1); }}><option value="">All hospitals</option>{hospitals.map(hospital => <option key={hospital.id} value={hospital.id}>{hospital.name}</option>)}</select>
            <select aria-label="Filter by role" value={directoryRole} onChange={event => { setDirectoryRole(event.target.value); setDirectoryPage(1); }}>
              <option value="">All roles</option><option value="hospital_admin">Hospital admin</option><option value="doctor">Doctor</option><option value="medical_staff">Medical staff</option>
            </select>
            <select aria-label="Filter by account status" value={directoryAccountStatus} onChange={event => { setDirectoryAccountStatus(event.target.value); setDirectoryPage(1); }}>
              <option value="">All account statuses</option><option value="active">Active</option><option value="invited">Invited</option><option value="disabled">Disabled</option>
            </select>
            <select aria-label="Filter by workspace status" value={directoryWorkspaceStatus} onChange={event => { setDirectoryWorkspaceStatus(event.target.value); setDirectoryPage(1); }}>
              <option value="">All workspace statuses</option><option value="active">Active workspace</option><option value="suspended">Suspended workspace</option><option value="pending">Pending workspace</option>
            </select>
          </div>

          {directoryError && <p className="management-notice workspace-directory-error" role="alert">{directoryError}</p>}
          {directoryLoading && !directory ? <p className="workspace-directory-empty">Loading registered accounts…</p> : directoryError && !directory ? null : directory && directory.items.length > 0 ? (
            <>
              <div className="workspace-user-table-wrap">
                <table className="workspace-user-table">
                  <thead><tr><th>Account</th><th>Registered email</th><th>Hospital workspaces & roles</th><th>Account status</th><th>Joined</th><th></th></tr></thead>
                  <tbody>
                    {directory.items.map(user => (
                      <tr key={user.user_id}>
                        <td><strong>{user.username || "User account"}</strong><span className="workspace-user-id">{user.user_id.slice(0, 8)}</span></td>
                        <td className="workspace-user-email">{user.email || <span className="workspace-no-email">No email linked</span>}</td>
                        <td><div className="workspace-membership-list">{user.memberships.map(membership => (
                          <div className="workspace-membership" key={membership.tenant_id}>
                            <strong>{membership.hospital_name}</strong>
                            <span>{membership.role.replaceAll("_", " ")} · {membership.membership_status}</span>
                            <span className={"workspace-status-dot " + membership.workspace_status}>{membership.workspace_status}</span>
                          </div>
                        ))}</div></td>
                        <td><span className={"workspace-account-badge " + user.account_status}>{user.account_status}</span></td>
                        <td>{new Date(user.created_at).toLocaleDateString()}</td>
                        <td><button type="button" className="workspace-user-view" onClick={() => setSelectedWorkspaceUser(user)}>View</button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="workspace-directory-footer">
                <span>Showing {(directory.page - 1) * directory.page_size + 1}–{Math.min(directory.page * directory.page_size, directory.total)} of {directory.total} accounts</span>
                <div><button type="button" className="management-secondary" disabled={directoryPage <= 1 || directoryLoading} onClick={() => setDirectoryPage(page => Math.max(1, page - 1))}>Previous</button><span>Page {directory.page}</span><button type="button" className="management-secondary" disabled={directoryPage * directory.page_size >= directory.total || directoryLoading} onClick={() => setDirectoryPage(page => page + 1)}>Next</button></div>
              </div>
            </>
          ) : !directoryLoading ? <p className="workspace-directory-empty">No registered workspace accounts match these filters.</p> : <p className="workspace-directory-empty">Updating account list…</p>}
          <p className="admin-retention-note"><Icon name="shield-check" size={15}/> Email addresses and workspace memberships are read from the database. Passwords, session tokens, and patient information are never displayed.</p>
        </section>
      </div>

      {selectedWorkspaceUser && (
        <div className="admin-confirm-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) setSelectedWorkspaceUser(null); }}>
          <section className="admin-confirm-dialog workspace-user-detail" role="dialog" aria-modal="true" aria-labelledby="workspace-user-detail-title">
            <button type="button" className="admin-confirm-close" onClick={() => setSelectedWorkspaceUser(null)} aria-label="Close user details"><Icon name="x" size={18}/></button>
            <p className="eyebrow">REGISTERED WORKSPACE ACCOUNT</p>
            <h2 id="workspace-user-detail-title">{selectedWorkspaceUser.username || "User account"}</h2>
            <p className="workspace-detail-email">{selectedWorkspaceUser.email || "No email linked to this account"}</p>
            <div className="workspace-detail-meta"><span>Account status</span><strong>{selectedWorkspaceUser.account_status}</strong><span>Joined</span><strong>{new Date(selectedWorkspaceUser.created_at).toLocaleString()}</strong></div>
            <h3>Hospital memberships</h3>
            <div className="workspace-detail-memberships">{selectedWorkspaceUser.memberships.map(membership => (
              <div key={membership.tenant_id}><strong>{membership.hospital_name}</strong><span>{membership.role.replaceAll("_", " ")}</span><span>Membership: {membership.membership_status}</span><span>Workspace: {membership.workspace_status}</span></div>
            ))}</div>
            <div className="admin-confirm-actions"><button type="button" className="management-secondary" onClick={() => setSelectedWorkspaceUser(null)}>Close</button></div>
          </section>
        </div>
      )}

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
    </main>
  );
}
