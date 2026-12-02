"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";
import { ToastProvider, useToast } from "../lib/Toast";
import { isReviewablePersistedDraft } from "../lib/create-summary-finish.js";
import type { DraftDetails, PipelineStatus } from "../create-summary/types";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

type Patient = {
  id: string;
  patient_code: string;
  name: string;
  phone: string;
  email: string | null;
  created_at: string;
  photo_url?: string | null;
};

type Encounter = {
  id: string;
  tenant_id: string;
  encounter_number: string;
  patient: Pick<Patient, "id" | "patient_code" | "name">;
  status: string;
  summary: { id: string; status: string; clinical_notes: string | null } | null;
  updated_at: string;
  draft_version_id?: string;
};

type ResumableEncounter = Encounter & { draft_version_id: string };

function canDeleteDraft(encounter: Encounter) {
  return encounter.summary?.status === "draft" || encounter.summary?.status === "in_review";
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API}${path}`, {
      ...init,
      credentials: "include",
      cache: "no-store",
      headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    });
  } catch {
    throw new Error("Unable to reach the server. Check your connection and try again.");
  }
  if (response.status === 401) {
    window.dispatchEvent(new Event("summary-auth-required"));
    throw new Error("Your session has expired. Sign in again to continue.");
  }
  const data = await response.json().catch(() => null);
  const detail = data?.detail;
  let message = "The request could not be completed.";
  if (typeof detail === "string") message = detail;
  else if (Array.isArray(detail)) {
    const messages = detail.map((entry) => entry?.message || entry?.msg).filter(Boolean);
    if (messages.length) message = messages.join(" ");
  }
  if (!response.ok) throw new Error(message);
  return data as T;
}

async function requestNoContent(path: string, init?: RequestInit): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${API}${path}`, {
      ...init, credentials: "include", cache: "no-store",
      headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    });
  } catch {
    throw new Error("Unable to reach the server. Check your connection and try again.");
  }
  if (response.status === 401) {
    window.dispatchEvent(new Event("summary-auth-required"));
    throw new Error("Your session has expired. Sign in again to continue.");
  }
  const data = await response.json().catch(() => null);
  const detail = data?.detail;
  let message = "The request could not be completed.";
  if (typeof detail === "string") message = detail;
  else if (Array.isArray(detail)) {
    const messages = detail.map((entry) => entry?.message || entry?.msg).filter(Boolean);
    if (messages.length) message = messages.join(" ");
  }
  if (!response.ok) throw new Error(message);
}

function DraftsPageInner() {
  const router = useRouter();
  const { addToast } = useToast();
  const [drafts, setDrafts] = useState<Encounter[]>([]);
  const [loading, setLoading] = useState(true);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [clearingAll, setClearingAll] = useState(false);
  const [confirmDraftId, setConfirmDraftId] = useState<string | null>(null);
  const [confirmAll, setConfirmAll] = useState(false);
  const [confirmAllText, setConfirmAllText] = useState("");
  const deletableDrafts = drafts.filter(canDeleteDraft);

  const showSuccessToast = useCallback((message: string) => addToast(message, "success"), [addToast]);
  const showErrorToast = useCallback((message: string) => addToast(message, "error"), [addToast]);

  useEffect(() => {
    const redirectToLogin = () => router.push("/login");
    window.addEventListener("summary-auth-required", redirectToLogin);
    return () => window.removeEventListener("summary-auth-required", redirectToLogin);
  }, [router]);

  useEffect(() => {
    let cancelled = false;
    async function loadDrafts() {
      setLoading(true);
      try {
        const rows = await requestJson<Encounter[]>("/v1/encounters/drafts");
        if (cancelled) return;
        const resumableRows: Array<ResumableEncounter | null> = await Promise.all(rows.map(async (row) => {
          try {
            const status = await requestJson<PipelineStatus>(
              `/v1/encounters/${encodeURIComponent(row.id)}/pipeline-status`
            );
            if (status.job_status !== "completed" || !status.draft_exists || !status.draft_version_id) return null;
            const draftQuery = new URLSearchParams({ draft_version_id: status.draft_version_id });
            if (status.execution_id) draftQuery.set("execution_id", status.execution_id);
            const draft = await requestJson<DraftDetails>(
              `/v1/encounters/${encodeURIComponent(row.id)}/draft?${draftQuery.toString()}`
            );
            return draft.draft_version_id && isReviewablePersistedDraft(status, draft, row.id)
              ? { ...row, draft_version_id: draft.draft_version_id }
              : null;
          } catch {
            return null;
          }
        }));
        if (!cancelled) setDrafts(resumableRows.filter((row): row is ResumableEncounter => row !== null));
      } catch (error) {
        if (!cancelled) showErrorToast(error instanceof Error ? error.message : "Unable to load drafts.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void loadDrafts();
    return () => { cancelled = true; };
  }, [showErrorToast]);

  async function handleContinue(draft: Encounter) {
    if (!draft.draft_version_id) {
      showErrorToast("The saved draft version could not be confirmed. Refresh the list and try again.");
      return;
    }
    const query = new URLSearchParams({
      draft_id: draft.id,
      draft_version_id: draft.draft_version_id,
    });
    router.push(`/create-summary?${query.toString()}`);
  }

  function openConfirmDelete(draftId: string) {
    setConfirmDraftId(draftId);
  }

  function closeConfirmDelete() {
    setConfirmDraftId(null);
  }

  async function confirmDeleteDraft() {
    if (!confirmDraftId || deletingId) return;
    setDeletingId(confirmDraftId);
    try {
      await requestNoContent(`/v1/encounters/${confirmDraftId}`, { method: "DELETE" });
      setDrafts((current) => current.filter((d) => d.id !== confirmDraftId));
      showSuccessToast("Draft deleted successfully");
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "Draft could not be deleted.");
    } finally {
      setDeletingId(null);
      closeConfirmDelete();
    }
  }

  function openConfirmClearAll() {
    setConfirmAll(true);
    setConfirmAllText("");
  }

  function closeConfirmClearAll() {
    setConfirmAll(false);
    setConfirmAllText("");
  }

  async function confirmClearAllDrafts() {
    if (confirmAllText !== "CLEAR ALL" || clearingAll) return;
    setClearingAll(true);
    try {
      const result = await requestJson<{ deleted_count: number }>("/v1/encounters/drafts", { method: "DELETE" });
      setDrafts((current) => current.filter((draft) => !canDeleteDraft(draft)));
      if (result.deleted_count > 0) {
        showSuccessToast(`Deleted ${result.deleted_count} draft${result.deleted_count === 1 ? "" : "s"} successfully`);
      } else {
        showSuccessToast("No drafts to delete");
      }
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "Drafts could not be deleted.");
      // Refresh list to show actual state
      try {
        const rows = await requestJson<Encounter[]>("/v1/encounters/drafts");
        setDrafts(rows);
      } catch { /* keep stale list if refresh also fails */ }
    } finally {
      setClearingAll(false);
      closeConfirmClearAll();
    }
  }

  function formatDraftTimestamp(dateString: string): { day: string; date: string; time: string } {
    const date = new Date(dateString);
    // Handle null, undefined, or empty timestamps gracefully
    if (!dateString || isNaN(date.getTime())) {
      return { day: "Unknown", date: "—", time: "—" };
    }
    // DAY: full weekday name only, e.g. "Sunday"
    const day = date.toLocaleDateString("en-GB", {
      weekday: "long",
      timeZone: "Asia/Kolkata",
    });
    // DATE: full date without weekday, e.g. "29 November 2026"
    const dateOnly = date.toLocaleDateString("en-GB", {
      year: "numeric",
      month: "long",
      day: "numeric",
      timeZone: "Asia/Kolkata",
    });
    // TIME: 24-hour HH:mm:ss, Asia/Kolkata timezone (IST suffix removed per Phase 4.6.1.4)
    const time = date.toLocaleTimeString("en-GB", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
      timeZone: "Asia/Kolkata",
    });
    return { day, date: dateOnly, time };
  }

  function getStatusBadge(status: string) {
    const label = status === "draft" ? "Draft" : status === "in_review" ? "In review" : status;
    return (
      <span className={`status-badge ${status === "approved" ? "green" : status === "in_review" ? "amber" : "slate"}`}>
        {label}
      </span>
    );
  }

  return (
    <main className="patient-workspace drafts-page">
      <WorkspaceHeader active="drafts" />
      <section className="patient-workspace-content">
        <p className="eyebrow">CLINICAL DOCUMENTATION</p>
        <div className="patient-workspace-toolbar drafts-heading">
          <div>
            <h1>Saved Drafts<span>.</span></h1>
            <p className="patient-workspace-lead">
          {drafts.length === 0
                ? "No saved drafts yet."
                : `${drafts.length} ${drafts.length === 1 ? "summary" : "summaries"} awaiting completion or PDF availability.`}
            </p>
          </div>
          {deletableDrafts.length > 0 && (
            <button
              className="secondary-button drafts-clear-all"
              type="button"
              onClick={openConfirmClearAll}
              disabled={clearingAll}
            >
              <Icon name="trash-2" size={16} /> Clear all drafts
            </button>
          )}
        </div>

        {loading ? (
          <div className="drafts-loading" role="status"><span className="loading-spinner" /> Loading saved drafts…</div>
        ) : drafts.length === 0 ? (
          <div className="drafts-empty">
            <div className="drafts-empty-icon"><Icon name="file-text" size={48} /></div>
            <h2>No saved drafts</h2>
            <p>Drafts appear here when you start a discharge summary but don&apos;t complete it.</p>
            <Link href="/create-summary" className="primary-button"><Icon name="plus" size={16} /> Create a new summary</Link>
          </div>
        ) : (
          <div className="drafts-table-wrap">
            <table className="drafts-table">
              <thead>
                <tr>
                  <th scope="col" style={{ width: '20%' }}>Patient</th>
                  <th scope="col" style={{ width: '19%' }}>Encounter</th>
                  <th scope="col" style={{ width: '11%' }}>DAY</th>
                  <th scope="col" style={{ width: '17%' }}>DATE</th>
                  <th scope="col" style={{ width: '12%' }}>TIME</th>
                  <th scope="col"></th>
                </tr>
              </thead>
              <tbody>
                {drafts.map((draft) => (
                  <tr key={draft.id}>
                    <td>
                      <div className="draft-patient-cell">
                        <strong>{draft.patient.name}</strong>
                        <small>{draft.patient.patient_code}</small>
                      </div>
                    </td>
                    <td><strong>{draft.encounter_number}</strong></td>
                    <td>{formatDraftTimestamp(draft.updated_at).day}</td>
                    <td>{formatDraftTimestamp(draft.updated_at).date}</td>
                    <td>{formatDraftTimestamp(draft.updated_at).time}</td>
                    <td>
                      <div className="draft-actions">
                        {canDeleteDraft(draft) && <button
                          className="secondary-button draft-action-clear"
                          type="button"
                          onClick={() => openConfirmDelete(draft.id)}
                          disabled={deletingId === draft.id}
                          aria-label={`Delete draft ${draft.encounter_number} for ${draft.patient.name}`}
                        >
                          <Icon name="trash-2" size={14} /> Clear
                        </button>}
                        <button
                          className="secondary-button draft-action-continue"
                          type="button"
                          onClick={() => handleContinue(draft)}
                          disabled={deletingId === draft.id}
                        >
                          Continue <Icon name="arrow-right" size={14} />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {/* Confirmation dialog for individual draft deletion */}
        {confirmDraftId && (
          <div className="confirm-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) closeConfirmDelete(); }}>
            <section className="confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="confirm-title" aria-describedby="confirm-description">
              <div className="confirm-icon danger"><Icon name="shield-alert" size={22} /></div>
              <button type="button" className="confirm-close" onClick={closeConfirmDelete} disabled={deletingId === confirmDraftId} aria-label="Close confirmation">
                <Icon name="x" size={18} />
              </button>
              <p className="eyebrow">DELETE DRAFT</p>
              <h2 id="confirm-title">Delete this draft?</h2>
              <p id="confirm-description">
                <strong>{drafts.find((d) => d.id === confirmDraftId)?.patient.name}</strong> — {drafts.find((d) => d.id === confirmDraftId)?.encounter_number}
              </p>
              <p className="confirm-warning">
                <Icon name="info" size={16} /> This will permanently delete this draft and its associated documents. This cannot be undone.
              </p>
              <div className="confirm-actions">
                <button type="button" className="secondary-button" onClick={closeConfirmDelete} disabled={deletingId === confirmDraftId}>Cancel</button>
                <button type="button" className="confirm-danger" onClick={confirmDeleteDraft} disabled={deletingId === confirmDraftId}>
                  {deletingId === confirmDraftId ? "Deleting…" : <><Icon name="trash-2" size={16} /> Delete draft</>}
                </button>
              </div>
            </section>
          </div>
        )}

        {/* Confirmation dialog for clear all drafts */}
        {confirmAll && (
          <div className="confirm-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) closeConfirmClearAll(); }}>
            <section className="confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="confirm-all-title" aria-describedby="confirm-all-description">
              <div className="confirm-icon danger"><Icon name="shield-alert" size={22} /></div>
              <button type="button" className="confirm-close" onClick={closeConfirmClearAll} disabled={clearingAll} aria-label="Close confirmation">
                <Icon name="x" size={18} />
              </button>
              <p className="eyebrow">CLEAR ALL DRAFTS</p>
              <h2 id="confirm-all-title">Delete {deletableDrafts.length} draft{deletableDrafts.length === 1 ? "" : "s"}?</h2>
              <p id="confirm-all-description">
                This permanently deletes the saved draft records that are eligible for removal and their associated documents. Approved and finalized summaries remain here until finalization and PDF generation are both complete.
              </p>
              <p className="confirm-warning">
                <Icon name="info" size={16} /> This action cannot be undone. Finalized summaries and approved encounters are not affected.
              </p>
              <label className="confirm-field">
                To confirm, type <strong>CLEAR ALL</strong>
                <input
                  autoFocus
                  value={confirmAllText}
                  onChange={(event) => setConfirmAllText(event.target.value)}
                  placeholder="Enter CLEAR ALL exactly"
                  disabled={clearingAll}
                />
              </label>
              <div className="confirm-actions">
                <button type="button" className="secondary-button" onClick={closeConfirmClearAll} disabled={clearingAll}>Cancel</button>
                <button type="button" className="confirm-danger" onClick={confirmClearAllDrafts} disabled={confirmAllText !== "CLEAR ALL" || clearingAll}>
                  {clearingAll ? "Deleting…" : <><Icon name="trash-2" size={16} /> Delete all drafts</>}
                </button>
              </div>
            </section>
          </div>
        )}
      </section>
    </main>
  );
}

export default function DraftsPage() {
  return (
    <ToastProvider>
      <DraftsPageInner />
    </ToastProvider>
  );
}
