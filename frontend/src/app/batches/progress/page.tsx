"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { Icon } from "../../lib/Icon";
import { WorkspaceHeader } from "../../lib/WorkspaceHeader";
import { summarizeBatch, matchesBatchFilter } from "../../lib/batch-progress";
import type { BatchProgressRecord } from "../../lib/batch-progress";
import styles from "./progress.module.css";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

type BatchItem = {
  id: string;
  patient: { id: string; patient_code: string; name: string };
  encounter: { id: string; encounter_number: string; status: string };
  status: string;
  attempt_count: number;
  max_attempts: number;
  last_error_code?: string | null;
  finalized_pdf_available: boolean;
  finalized_draft_version_id?: string | null;
};

type PatientBatch = BatchProgressRecord & {
  patient_count: number;
  queued_count: number;
  processing_count: number;
  completed_count: number;
  failed_count: number;
  created_at: string;
  updated_at: string;
  items: BatchItem[];
};

type Filter = "all" | "active" | "ready" | "attention" | "completed";

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(API + path, {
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
  if (!response.ok) {
    const detail = data?.detail;
    const message = typeof detail === "string"
      ? detail
      : typeof detail?.message === "string"
        ? detail.message
        : response.status === 503
          ? "The batch service is temporarily unavailable. Try again after the database setup is repaired."
          : "The request could not be completed.";
    throw new Error(message);
  }
  return data as T;
}

function statusLabel(status: string): string {
  const labels: Record<string, string> = {
    created: "Ready to process",
    queued: "Queued",
    processing: "Processing",
    completed: "Completed",
    partially_failed: "Partially completed",
    failed: "Failed",
    cancelled: "Cancelled",
    selected: "Selected",
  };
  return labels[status] || status.replace(/_/g, " ");
}

function formatDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Date unavailable";
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

export default function BatchProgressPage() {
  const [batches, setBatches] = useState<PatientBatch[]>([]);
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [retryingItems, setRetryingItems] = useState<Record<string, boolean>>({});
  const [downloadingItems, setDownloadingItems] = useState<Record<string, boolean>>({});
  const [deletingBatch, setDeletingBatch] = useState<string | null>(null);
  const [confirmingBatch, setConfirmingBatch] = useState<PatientBatch | null>(null);
  const [showPDFViewer, setShowPDFViewer] = useState(false);
  const [showPDFEditor, setShowPDFEditor] = useState(false);
  const [editingItemId, setEditingItemId] = useState<string | null>(null);
  const [editingDraftVersionId, setEditingDraftVersionId] = useState<string | null>(null);
  const [editSectionKey, setEditSectionKey] = useState<string | null>("patient_and_encounter_details");
  const [editSectionText, setEditSectionText] = useState("");
  const [hasUnsavedChanges, setHasUnsavedChanges] = useState(false);
  const [pendingEdit, setPendingEdit] = useState<{ sectionKey: string; draftVersionId: string; text: string } | null>(null);
  const [selectedBatchForPDF, setSelectedBatchForPDF] = useState<{ batchId: string; itemId: string; item: BatchItem } | null>(null);
  const [pdfPreviewUrl, setPdfPreviewUrl] = useState<string | null>(null);
  const [pdfPreviewLoading, setPdfPreviewLoading] = useState(false);
  const [pdfPreviewError, setPdfPreviewError] = useState<string | null>(null);
  const previewRequestIdRef = useRef(0);
  const deleteButtonRef = useRef<HTMLButtonElement>(null);
  const [error, setError] = useState("");
  const [lastUpdated, setLastUpdated] = useState<string | null>(null);

  const loadBatches = useCallback(async (quiet = false) => {
    if (!quiet) setRefreshing(true);
    try {
      const rows = await requestJson<PatientBatch[]>("/v1/batches?limit=100");
      setBatches(rows);
      setLastUpdated(new Date().toISOString());
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to load batch progress.");
    } finally {
      setLoading(false);
      if (!quiet) setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    const initialLoad = window.setTimeout(() => {
      void loadBatches(true);
    }, 0);
    const redirectToLogin = () => { window.location.href = "/login"; };
    window.addEventListener("summary-auth-required", redirectToLogin);
    return () => {
      window.clearTimeout(initialLoad);
      window.removeEventListener("summary-auth-required", redirectToLogin);
    };
  }, [loadBatches]);

  const hasActiveBatches = batches.some((batch) => summarizeBatch(batch).active);
  useEffect(() => {
    if (!hasActiveBatches) return;
    let active = true;
    let inFlight = false;
    const poll = async () => {
      if (!active || inFlight) return;
      inFlight = true;
      try {
        const rows = await requestJson<PatientBatch[]>("/v1/batches?limit=100");
        if (active) {
          setBatches(rows);
          setLastUpdated(new Date().toISOString());
        }
      } catch {
        // Keep the last successfully loaded progress visible during a temporary network issue.
      } finally {
        inFlight = false;
      }
    };
    const timer = window.setInterval(() => { void poll(); }, 4000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [hasActiveBatches]);

  const filteredBatches = useMemo(
    () => batches.filter((batch) => matchesBatchFilter(batch, filter, query)),
    [batches, filter, query]
  );

  const totals = useMemo(() => batches.reduce((result, batch) => {
    const summary = summarizeBatch(batch);
    result.batches += 1;
    result.patients += summary.total;
    result.completed += summary.completed;
    result.processing += summary.processing;
    result.queued += summary.queued;
    result.failed += summary.failed;
    result.active += summary.active ? 1 : 0;
    return result;
  }, { batches: 0, patients: 0, completed: 0, processing: 0, queued: 0, failed: 0, active: 0 }), [batches]);

  async function retryPatient(batchId: string, itemId: string) {
    if (retryingItems[itemId]) return;
    setRetryingItems((current) => ({ ...current, [itemId]: true }));
    setError("");
    try {
      await requestJson<PatientBatch>(
        `/v1/batches/${encodeURIComponent(batchId)}/items/${encodeURIComponent(itemId)}/retry`,
        { method: "POST" }
      );
      await loadBatches(true);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The patient could not be queued for retry.");
    } finally {
      setRetryingItems((current) => {
        const next = { ...current };
        delete next[itemId];
        return next;
      });
    }
  }

  const closeDeleteDialog = useCallback(() => {
    setConfirmingBatch(null);
    window.setTimeout(() => deleteButtonRef.current?.focus(), 0);
  }, []);

  useEffect(() => {
    if (!confirmingBatch) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") closeDeleteDialog();
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [closeDeleteDialog, confirmingBatch]);

  const anyDownloading = Object.keys(downloadingItems).length > 0;
  const anyRetrying = Object.keys(retryingItems).length > 0;

  async function deleteBatch(batch: PatientBatch) {
    if (deletingBatch || anyDownloading || anyRetrying) return;
    setConfirmingBatch(null);
    setDeletingBatch(batch.id);
    setError("");
    try {
      await requestJson<void>(`/v1/batches/${encodeURIComponent(batch.id)}`, { method: "DELETE" });
      setBatches((current) => current.filter((entry) => entry.id !== batch.id));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The batch could not be deleted.");
    } finally {
      setDeletingBatch(null);
    }
  }

  async function downloadPatientPdf(item: BatchItem) {
    if (!item.finalized_pdf_available || !item.finalized_draft_version_id || downloadingItems[item.id]) return;
    setDownloadingItems((current) => ({ ...current, [item.id]: true }));
    setError("");
    try {
      const result = await requestJson<{ download_url: string }>(
        `/v1/encounters/${encodeURIComponent(item.encounter.id)}/pdf/download?draft_version_id=${encodeURIComponent(item.finalized_draft_version_id)}`
      );
      window.location.assign(result.download_url);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The finalized PDF could not be downloaded.");
    } finally {
      setDownloadingItems((current) => {
        const next = { ...current };
        delete next[item.id];
        return next;
      });
    }
  }

  async function downloadBatchZip(batchId: string) {
    if (downloadingItems[batchId]) return;
    setDownloadingItems((current) => ({ ...current, [batchId]: true }));
    setError("");
    try {
      const response = await fetch(
        `${API}/v1/batches/${encodeURIComponent(batchId)}/pdfs.zip`,
        { credentials: "include", cache: "no-store" }
      );
      if (response.status === 401) {
        window.dispatchEvent(new Event("summary-auth-required"));
        throw new Error("Your session has expired. Sign in again to continue.");
      }
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        throw new Error(typeof data?.detail === "string" ? data.detail : "The ZIP could not be prepared.");
      }
      const blob = await response.blob();
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = `batch-${batchId.slice(0, 8)}-finalized-pdfs.zip`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The ZIP could not be downloaded.");
    } finally {
      setDownloadingItems((current) => {
        const next = { ...current };
        delete next[batchId];
        return next;
      });
    }
  }

  // Preview Summary (inline PDF) action
  const viewPDF = useCallback(async (item: BatchItem, batchId: string) => {
    const requestId = previewRequestIdRef.current + 1;
    previewRequestIdRef.current = requestId;
    setSelectedBatchForPDF({ batchId, itemId: item.id, item });
    setShowPDFViewer(true);
    setPdfPreviewUrl(null);
    setPdfPreviewError(null);

    if (!item.finalized_pdf_available || !item.finalized_draft_version_id) {
      setPdfPreviewLoading(false);
      setPdfPreviewError("The finalized PDF is not available for this patient encounter.");
      return;
    }

    setPdfPreviewLoading(true);
    try {
      const result = await requestJson<{
        encounter_id: string;
        draft_version_id: string;
        download_url: string;
      }>(
        `/v1/encounters/${encodeURIComponent(item.encounter.id)}/pdf/download?draft_version_id=${encodeURIComponent(item.finalized_draft_version_id)}&inline=true`
      );
      if (previewRequestIdRef.current !== requestId) return;
      if (result.encounter_id !== item.encounter.id || !result.download_url) {
        throw new Error("The preview response did not match the selected patient encounter.");
      }
      setPdfPreviewUrl(result.download_url);
    } catch (cause) {
      if (previewRequestIdRef.current !== requestId) return;
      setPdfPreviewError(
        cause instanceof Error
          ? cause.message
          : "The discharge summary PDF could not be loaded for preview."
      );
    } finally {
      if (previewRequestIdRef.current === requestId) {
        setPdfPreviewLoading(false);
      }
    }
  }, []);

  // Close PDF viewer
  const closePDFViewer = useCallback(() => {
    previewRequestIdRef.current += 1;
    setShowPDFViewer(false);
    setSelectedBatchForPDF(null);
    setPdfPreviewUrl(null);
    setPdfPreviewLoading(false);
    setPdfPreviewError(null);
  }, []);

  useEffect(() => {
    if (!showPDFViewer) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") closePDFViewer();
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [closePDFViewer, showPDFViewer]);

  // Edit PDF action
  const editPDF = useCallback(async (item: BatchItem) => {
    setEditingItemId(item.id);
    setEditingDraftVersionId(item.finalized_draft_version_id || null);
    setEditSectionText("");
    setHasUnsavedChanges(false);

    try {
      const draftVersionId = item.finalized_draft_version_id;
      if (!draftVersionId) {
        setError("No draft version available for editing.");
        return;
      }

      await requestJson<unknown>(
        `/v1/encounters/${encodeURIComponent(item.encounter.id)}/draft/content`
      );

      setHasUnsavedChanges(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load draft for editing.");
    }
  }, []);

  const closePDFEditor = useCallback(() => {
    setShowPDFEditor(false);
    setEditingItemId(null);
    setEditingDraftVersionId(null);
    setEditSectionText("");
    setHasUnsavedChanges(false);
  }, []);

  const handleSectionTextChange = useCallback((text: string) => {
    setEditSectionText(text);
    setHasUnsavedChanges(true);
  }, []);

  const saveSectionEdit = useCallback(async (sectionKey: string, draftVersionId: string, text: string) => {
    if (!text.trim()) {
      setError("Section text cannot be empty.");
      return;
    }
    setHasUnsavedChanges(false);
    setPendingEdit({ sectionKey, draftVersionId, text });
    try {
      await requestJson<unknown>(
        `/v1/encounters/${encodeURIComponent(editingItemId!)}/draft/sections/${sectionKey}`,
        {
          method: "PATCH",
          body: JSON.stringify({
            draft_version_id: draftVersionId,
            expected_content_revision: 1,
            text,
          }),
          credentials: "include",
        }
      );
      await loadBatches(true);
      closePDFEditor();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not save section edit.");
      setHasUnsavedChanges(true);
    } finally {
      setPendingEdit(null);
    }
  }, [editingItemId]);

  const discardSectionEdit = useCallback(() => {
    setEditSectionText("");
    setHasUnsavedChanges(false);
    setPendingEdit(null);
  }, []);

  const filteredBatchesCount = useMemo(() => filteredBatches.length, [filteredBatches]);

  return (
    <main className={styles.page}>
      <WorkspaceHeader active="batches" />
      <section className={styles.content}>
        <header className={styles.heading}>
          <div>
            <p className={styles.eyebrow}>HOSPITAL WORKSPACE</p>
            <h1 className="text-page-title">Batch progress</h1>
            <p className={styles.lead}>Monitor each patient independently, retry failures, and download approved or finalized PDFs individually or as a ZIP.</p>
          </div>
          <div className={styles.headingActions}>
            <button type="button" className={styles.secondaryButton} onClick={() => void loadBatches()} disabled={refreshing}>
              <Icon name="refresh-ccw" size={16} /> {refreshing ? "Refreshing…" : "Refresh"}
            </button>
            <Link href="/batches" className={styles.primaryButton}>
              <Icon name="plus" size={16} /> Create batch
            </Link>
          </div>
        </header>

        {error && <p className={styles.error} role="alert">{error}</p>}

        <section className={styles.metrics} aria-label="Batch totals">
          <div><span>Total batches</span><strong>{loading ? "—" : totals.batches}</strong></div>
          <div><span>Patients tracked</span><strong>{loading ? "—" : totals.patients}</strong></div>
          <div><span>Currently active</span><strong>{loading ? "—" : totals.active}</strong></div>
          <div><span>Completed patients</span><strong>{loading ? "—" : totals.completed}</strong></div>
          <div><span>Needs attention</span><strong className={totals.failed > 0 ? styles.warningValue : ""}>{loading ? "—" : totals.failed}</strong></div>
        </section>

        <section className={styles.toolbar} aria-label="Filter batches">
          <label className={styles.search}>
            <Icon name="search" size={17} />
            <input
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Search patient or batch reference"
              aria-label="Search batches"
            />
          </label>
          <div className={styles.filters} role="group" aria-label="Batch status filter">
            {([
              ["all", "All batches"],
              ["active", "Active"],
              ["ready", "Ready"],
              ["attention", "Needs attention"],
              ["completed", "Finished"],
            ] as [Filter, string][]).map(([value, label]) => (
              <button
                key={value}
                type="button"
                className={filter === value ? styles.filterActive : styles.filter}
                aria-pressed={filter === value}
                onClick={() => setFilter(value)}
              >
                {label}
              </button>
            ))}
          </div>
        </section>

        <div className={styles.listHeading}>
          <div>
            <h2 className="text-section-heading">Patient batches</h2>
            <p>{filteredBatches.length} of {batches.length} batches</p>
          </div>
          <span className={styles.updated}>{lastUpdated ? `Updated ${formatDate(lastUpdated)}` : "Waiting for data"}</span>
        </div>

        {loading ? (
          <p className={styles.empty}>Loading batch progress…</p>
        ) : filteredBatches.length === 0 ? (
          <div className={styles.emptyState}>
            <Icon name="activity" size={24} />
            <strong>{batches.length ? "No batches match these filters" : "No batches yet"}</strong>
            <p>{batches.length ? "Change the search or status filter to see other batches." : "Create a batch to process documents for up to five patients independently."}</p>
            {!batches.length && <Link href="/batches" className={styles.primaryButton}>Create your first batch</Link>}
          </div>
        ) : (
          <div className={styles.batchList}>
            {filteredBatches.map((batch) => {
              const summary = summarizeBatch(batch);
              return (
                <article className={styles.batch} key={batch.id}>
                  <div className={styles.batchHeader}>
                    <div className={styles.batchIdentity}>
                      <span className={styles.batchReference}>BATCH · {batch.id.slice(0, 8).toUpperCase()}</span>
                      <strong>{statusLabel(batch.status)}</strong>
                      <small>Created {formatDate(batch.created_at)} · {batch.patient_count} patients</small>
                    </div>
                    <span className={summary.needsAttention ? styles.statusWarning : summary.active ? styles.statusActive : styles.statusNeutral}>
                      {summary.needsAttention ? "Attention required" : summary.active ? "Live updates" : "Status saved"}
                    </span>
                  </div>

                  <div className={styles.progressMeta}>
                    <span>Patient completion</span>
                    <strong>{summary.completed} / {summary.total} · {summary.percent}%</strong>
                  </div>
                  <div className={styles.progressTrack} role="progressbar" aria-label={`Batch ${batch.id} completion`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={summary.percent}>
                    <span style={{ width: `${summary.percent}%` }} />
                  </div>
                  <div className={styles.counts}>
                    <span><i className={styles.dotCompleted} />{summary.completed} completed</span>
                    <span><i className={styles.dotProcessing} />{summary.processing} processing</span>
                    <span><i className={styles.dotQueued} />{summary.queued} queued</span>
                    <span><i className={styles.dotFailed} />{summary.failed} failed</span>
                  </div>

                  <div className={styles.patientTiles}>
                    {batch.items.map((item) => (
                      <div className={styles.patientTile} key={item.id}>
                        <div className={styles.patientIdentity}>
                          <strong>{item.patient.name}</strong>
                          <small>{item.patient.patient_code}</small>
                        </div>
                        <div className={styles.patientStatus}>
                          <span className={item.status === "failed" ? styles.patientFailed : item.status === "completed" ? styles.patientCompleted : styles.patientDefault}>
                            {statusLabel(item.status)}
                          </span>
                          {item.status !== "selected" && <small>Attempt {item.attempt_count} of {item.max_attempts}</small>}
                          {item.last_error_code && <small className={styles.errorCode}>{item.last_error_code.replace(/_/g, " ")}</small>}
                        </div>
                        <div className={styles.patientActions}>
                          {/* Preview Summary action */}
                          {item.finalized_pdf_available && (
                            <button
                              type="button"
                              className={styles.actionButton}
                              title="Preview Summary"
                              aria-label={`Preview summary for ${item.patient.name}`}
                              onClick={() => void viewPDF(item, batch.id)}
                            >
                              <Icon name="eye" size={18} />
                            </button>
                          )}

                          {/* Edit PDF action - available for draft/in-review versions */}
                          {item.status !== "failed" && item.status !== "completed" && item.finalized_draft_version_id && (
                            <button
                              type="button"
                              className={styles.actionButton}
                              title="Edit PDF"
                              onClick={() => editPDF(item)}
                            >
                              <Icon name="more-horizontal" size={18} />
                            </button>
                          )}

                          {/* Download PDF action */}
                          {item.finalized_pdf_available && (
                            <button
                              type="button"
                              className={styles.actionButton}
                              title="Download PDF"
                              aria-label={`Download PDF for ${item.patient.name}`}
                              onClick={() => downloadPatientPdf(item)}
                            >
                              <Icon name="download" size={18} />
                            </button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>

                  <footer className={styles.batchFooter}>
                    <span>Last activity {formatDate(batch.updated_at)}</span>
                    {batch.items.some((item) => item.finalized_pdf_available) && (
                      <button
                        type="button"
                        className={styles.secondaryButton}
                        disabled={!!downloadingItems[batch.id]}
                        onClick={() => void downloadBatchZip(batch.id)}
                      >
                        {downloadingItems[batch.id] ? "Preparing ZIP…" : `Download approved PDFs (${batch.items.filter((item) => item.finalized_pdf_available).length})`}
                      </button>
                    )}
                    <Link href={`/batches?batch_id=${encodeURIComponent(batch.id)}`} className={styles.textLink}>
                      Open batch details <Icon name="arrow-up-right" size={16} />
                    </Link>
                    <button
                      type="button"
                      className={styles.deleteButton}
                      disabled={deletingBatch !== null || anyDownloading || anyRetrying}
                      onClick={(event) => { deleteButtonRef.current = event.currentTarget; setConfirmingBatch(batch); }}
                      aria-label={`Delete batch ${batch.id.slice(0, 8)}`}
                    >
                      <Icon name="trash-2" size={16} />
                      {deletingBatch === batch.id ? "Deleting…" : "Delete batch"}
                    </button>
                  </footer>
                </article>
              );
            })}
          </div>
        )}
      </section>
      {confirmingBatch && typeof document !== "undefined" && createPortal(
        <div className="confirm-backdrop" onClick={closeDeleteDialog}>
          <section
            className="confirm-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="confirm-delete-batch-title"
            aria-describedby="confirm-delete-batch-desc"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="confirm-icon danger"><Icon name="trash-2" size={22} /></div>
            <button type="button" className="confirm-close" onClick={closeDeleteDialog} disabled={deletingBatch !== null} aria-label="Close confirmation">
              <Icon name="x" size={18} />
            </button>
            <p className="eyebrow">DELETE BATCH</p>
            <h2 id="confirm-delete-batch-title">Are you sure you want to delete this batch?</h2>
            <p id="confirm-delete-batch-desc">This will remove batch {confirmingBatch.id.slice(0, 8).toUpperCase()} and its patient-to-batch links. This action cannot be undone.</p>
            <p className="confirm-warning">
              <Icon name="info" size={16} /> Queued jobs will be cancelled. Patient records, encounters, uploaded documents, summaries, and generated PDFs will be preserved. A batch cannot be deleted while a patient is actively processing.
            </p>
            <div className="confirm-actions">
              <button type="button" className="secondary-button" onClick={closeDeleteDialog} disabled={deletingBatch !== null}>Cancel</button>
              <button type="button" className="confirm-danger" onClick={() => void deleteBatch(confirmingBatch)} disabled={deletingBatch !== null}>
                {deletingBatch === confirmingBatch.id ? "Deleting…" : <><Icon name="trash-2" size={16} /> Delete batch</>}
              </button>
            </div>
          </section>
        </div>,
        document.body,
      )}
      {/* PDF Viewer Modal */}
      {showPDFViewer && typeof document !== "undefined" && createPortal(
        <div className="pdf-viewer-backdrop" onClick={closePDFViewer}>
          <div className="pdf-viewer-modal" onClick={(e) => e.stopPropagation()}>
            <button type="button" className="pdf-viewer-close" onClick={closePDFViewer} aria-label="Close PDF viewer">
              <Icon name="x" size={24} />
            </button>
            <div className="pdf-viewer-header">
              <h2>PDF Preview</h2>
              {selectedBatchForPDF && selectedBatchForPDF.itemId && (
                <div>
                  <p className="pdf-viewer-patient">Patient: {selectedBatchForPDF.item.patient.name}</p>
                  <p className="pdf-viewer-reference">Reference: {selectedBatchForPDF.item.patient.patient_code}</p>
                  <p className="pdf-viewer-batch">Batch: {selectedBatchForPDF.batchId.slice(0, 8)}</p>
                </div>
              )}
            </div>
            <div className="pdf-viewer-container">
              {!selectedBatchForPDF ? (
                <div className="pdf-viewer-placeholder">
                  <p>Select a completed patient to preview the discharge summary.</p>
                </div>
              ) : pdfPreviewLoading ? (
                <div className="pdf-viewer-placeholder" role="status">
                  <p>Loading discharge summary preview for {selectedBatchForPDF.item.patient.name}…</p>
                </div>
              ) : pdfPreviewError ? (
                <div className="pdf-viewer-error" role="alert">
                  <strong>Preview unavailable</strong>
                  <p>{pdfPreviewError}</p>
                </div>
              ) : pdfPreviewUrl ? (
                <iframe
                  key={`${selectedBatchForPDF.item.encounter.id}:${selectedBatchForPDF.item.finalized_draft_version_id || ""}`}
                  className="pdf-viewer-frame"
                  src={pdfPreviewUrl}
                  title={`Discharge summary preview for ${selectedBatchForPDF.item.patient.name}`}
                />
              ) : (
                <div className="pdf-viewer-error" role="alert">
                  <strong>Preview unavailable</strong>
                  <p>No finalized PDF is available for this encounter.</p>
                </div>
              )}
            </div>
            <div className="pdf-viewer-toolbar">
              {selectedBatchForPDF && (
                <button type="button" className={styles.primaryButton} onClick={() => downloadPatientPdf(selectedBatchForPDF.item)}>
                  <Icon name="download" size={16} /> Download
                </button>
              )}
              <button type="button" className={styles.secondaryButton} onClick={closePDFViewer}>
                Close
              </button>
            </div>
          </div>
        </div>,
        document.body,
      )}
      {/* PDF Editor Modal */}
      {showPDFEditor && typeof document !== "undefined" && createPortal(
        <div className="pdf-editor-backdrop" onClick={closePDFEditor}>
          <div className="pdf-editor-modal" onClick={(e) => e.stopPropagation()}>
            <button type="button" className="pdf-editor-close" onClick={closePDFEditor} aria-label="Close PDF editor">
              <Icon name="x" size={24} />
            </button>
            <div className="pdf-editor-header">
              <h2>Edit Discharge Summary</h2>
              {editingItemId && (
                <div>
                  <p className="pdf-editor-patient">Patient: Loading…</p>
                  <p className="pdf-editor-reference">Reference: Loading…</p>
                  <p className="pdf-editor-batch">Batch: Loading…</p>
                </div>
              )}
            </div>
            <div className="pdf-editor-panels">
              {/* Left panel: editable sections */}
              <div className="pdf-editor-left-panel">
                <div className="pdf-editor-section">
                  <h3>Patient Information</h3>
                  <div className="pdf-editor-field">
                    <strong>Patient Name</strong>
                    <textarea
                      readOnly={!hasUnsavedChanges}
                      onChange={(e) => handleSectionTextChange(e.target.value)}
                      value={editSectionText || ""}
                      placeholder="Enter patient name…"
                      rows={1}
                    />
                  </div>
                  <div className="pdf-editor-field">
                    <strong>Patient Reference ID</strong>
                    <textarea
                      readOnly={!hasUnsavedChanges}
                      onChange={(e) => handleSectionTextChange(e.target.value)}
                      value={editSectionText || ""}
                      placeholder="Enter patient reference ID…"
                      rows={1}
                    />
                  </div>
                </div>
                <div className="pdf-editor-section">
                  <h3>Admission Details</h3>
                  <div className="pdf-editor-field">
                    <strong>Admission Date</strong>
                    <textarea
                      readOnly={!hasUnsavedChanges}
                      onChange={(e) => handleSectionTextChange(e.target.value)}
                      value={editSectionText || ""}
                      placeholder="Enter admission date…"
                      rows={1}
                    />
                  </div>
                  <div className="pdf-editor-field">
                    <strong>Discharge Date</strong>
                    <textarea
                      readOnly={!hasUnsavedChanges}
                      onChange={(e) => handleSectionTextChange(e.target.value)}
                      value={editSectionText || ""}
                      placeholder="Enter discharge date…"
                      rows={1}
                    />
                  </div>
                </div>
                <div className="pdf-editor-section">
                  <h3>Chief Complaints</h3>
                  <div className="pdf-editor-field">
                    <textarea
                      readOnly={!hasUnsavedChanges}
                      onChange={(e) => handleSectionTextChange(e.target.value)}
                      value={editSectionText || ""}
                      placeholder="Enter chief complaints…"
                      rows={3}
                    />
                  </div>
                </div>
                <div className="pdf-editor-section">
                  <h3>Diagnosis</h3>
                  <div className="pdf-editor-field">
                    <textarea
                      readOnly={!hasUnsavedChanges}
                      onChange={(e) => handleSectionTextChange(e.target.value)}
                      value={editSectionText || ""}
                      placeholder="Enter diagnosis…"
                      rows={3}
                    />
                  </div>
                </div>
                <div className="pdf-editor-section">
                  <h3>Medical History</h3>
                  <div className="pdf-editor-field">
                    <textarea
                      readOnly={!hasUnsavedChanges}
                      onChange={(e) => handleSectionTextChange(e.target.value)}
                      value={editSectionText || ""}
                      placeholder="Enter medical history…"
                      rows={3}
                    />
                  </div>
                </div>
                <div className="pdf-editor-section">
                  <h3>Examination Findings</h3>
                  <div className="pdf-editor-field">
                    <textarea
                      readOnly={!hasUnsavedChanges}
                      onChange={(e) => handleSectionTextChange(e.target.value)}
                      value={editSectionText || ""}
                      placeholder="Enter examination findings…"
                      rows={3}
                    />
                  </div>
                </div>
                <div className="pdf-editor-section">
                  <h3>Investigations</h3>
                  <div className="pdf-editor-field">
                    <textarea
                      readOnly={!hasUnsavedChanges}
                      onChange={(e) => handleSectionTextChange(e.target.value)}
                      value={editSectionText || ""}
                      placeholder="Enter investigations…"
                      rows={3}
                    />
                  </div>
                </div>
              </div>

              {/* Right panel: PDF preview */}
              <div className="pdf-editor-right-panel">
                <div className="pdf-editor-preview-header">
                  <h3>Live PDF Preview</h3>
                  <p>Changes will appear here as you edit</p>
                </div>
                <div className="pdf-editor-preview-container">
                  <div className="pdf-editor-placeholder">
                    <p>PDF preview will appear here</p>
                    <p>Editing sections on the left will update the preview on the right</p>
                  </div>
                </div>
                <div className="pdf-editor-preview-controls">
                  <button type="button" className={styles.secondaryButton} onClick={() => window.open(`/v1/encounters/${editingItemId}/pdf/download?draft_version_id=${editingDraftVersionId}`, '_blank')}>
                    Preview PDF
                  </button>
                </div>
              </div>
            </div>
            <div className="pdf-editor-toolbar">
              <button type="button" className={styles.secondaryButton} onClick={discardSectionEdit} disabled={!hasUnsavedChanges}>
                Discard Changes
              </button>
              <button type="button" className={styles.primaryButton} onClick={() => saveSectionEdit(editSectionKey!, editingDraftVersionId!, editSectionText)} disabled={!hasUnsavedChanges || !pendingEdit}>
                Save Draft
              </button>
              <button type="button" className={styles.secondaryButton} onClick={closePDFEditor} disabled={!hasUnsavedChanges}>
                Preview Changes
              </button>
            </div>
          </div>
        </div>,
        document.body,
      )}
    </main>
  );
}