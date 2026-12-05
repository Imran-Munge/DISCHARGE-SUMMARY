/* eslint-disable */
"use client";

import React from "react";
import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Icon } from "../../lib/Icon";
import { BrandLogo } from "../../lib/BrandLogo";
import { WorkspaceHeader } from "../../lib/WorkspaceHeader";
import { ToastProvider, useToast } from "../../lib/Toast";
import { authApi } from "../../lib/auth-api";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

type Encounter = {
  id: string;
  tenant_id: string;
  encounter_number: string;
  patient: { id: string; patient_code: string; name: string };
  summary: { id: string; status: string } | null;
  updated_at: string;
  admission_date: string | null;
  discharge_date: string | null;
};

type DraftDetails = {
  encounter_id: string;
  draft_version_id: string;
  execution_id: string | null;
  summary_status: string;
  version_number: number;
  sections: Record<string, unknown>;
  validation_issues: unknown[];
  warnings: string[];
  conflicts: string[];
  requires_clinician_review: boolean;
};

type PdfDownloadResponse = {
  encounter_id: string;
  draft_version_id: string;
  download_url: string;
  expires_in_seconds: number;
};

type WordDownloadResponse = PdfDownloadResponse;

type BatchWorkflowResponse = {
  items: Array<{
    id: string;
    patient: { name: string };
    encounter: { id: string };
    status: string;
  }>;
};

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

function formatDate(isoString: string | null): string {
  if (!isoString) return "—";
  const date = new Date(isoString);
  return date.toLocaleDateString("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

function PdfDownloadPageInner() {
  const router = useRouter();
  const { addToast } = useToast();
  const params = useParams<{ encounter_id: string }>();
  const searchParams = useSearchParams();
  const encounterId = params.encounter_id;
  const draftVersionId = searchParams.get("draft_version_id");
  const [encounter, setEncounter] = useState<Encounter | null>(null);
  const [draft, setDraft] = useState<DraftDetails | null>(null);
  const [workspaceName, setWorkspaceName] = useState<string | null>(null);
  const [downloadUrl, setDownloadUrl] = useState<string | null>(null);
  const [pdfStatus, setPdfStatus] = useState<"idle" | "checking" | "ready" | "failed">("idle");
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [wordDownloadBusy, setWordDownloadBusy] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const batchId = searchParams.get("batch_id");
  const batchItemId = searchParams.get("batch_item_id");
  const [nextBatchPatient, setNextBatchPatient] = useState<BatchWorkflowResponse["items"][number] | null>(null);

  const showSuccessToast = (message: string) => addToast(message, "success");
  const showErrorToast = (message: string) => addToast(message, "error");

  useEffect(() => {
    const redirectToLogin = () => router.push("/login");
    window.addEventListener("summary-auth-required", redirectToLogin);
    return () => window.removeEventListener("summary-auth-required", redirectToLogin);
  }, [router]);

  useEffect(() => {
    let cancelled = false;
    async function loadResult() {
      if (!encounterId) return;
      setPdfStatus("checking");
      setLoadError(null);
      try {
        if (!draftVersionId) {
          throw new Error("The finalized draft version was not specified.");
        }
        const [enc, draftRow] = await Promise.all([
          requestJson<Encounter>(`/v1/encounters/${encodeURIComponent(encounterId)}`),
          requestJson<DraftDetails>(
            `/v1/encounters/${encodeURIComponent(encounterId)}/draft?draft_version_id=${encodeURIComponent(draftVersionId)}`
          ),
        ]);
        if (cancelled) return;
        if (
          draftRow.encounter_id !== encounterId ||
          draftRow.draft_version_id !== draftVersionId ||
          enc.summary?.status !== draftRow.summary_status ||
          !["finalized", "approved"].includes(draftRow.summary_status)
        ) {
          throw new Error("The selected document version is not a finalized draft for this encounter.");
        }
        setEncounter(enc);
        setDraft(draftRow);
        try {
          const pdf = await requestJson<PdfDownloadResponse>(
            `/v1/encounters/${encodeURIComponent(encounterId)}/pdf/download?draft_version_id=${encodeURIComponent(draftVersionId)}`,
          );
          if (pdf.encounter_id !== encounterId || pdf.draft_version_id !== draftVersionId) {
            throw new Error("The PDF does not match the finalized draft version.");
          }
          setDownloadUrl(pdf.download_url);
          setPdfStatus("ready");
        } catch (pdfError) {
          const message = pdfError instanceof Error ? pdfError.message : "Unable to load PDF download.";
          setPdfStatus("failed");
          setLoadError(message);
        }
      } catch (error) {
        if (!cancelled) {
          setLoadError(error instanceof Error ? error.message : "Unable to load the discharge summary result.");
          setPdfStatus("failed");
        }
      }
    }
    if (encounterId) void loadResult();
    return () => { cancelled = true; };
  }, [encounterId, draftVersionId]);

  useEffect(() => {
    if (!batchId || !batchItemId) return;
    let cancelled = false;
    requestJson<BatchWorkflowResponse>(`/v1/batches/${encodeURIComponent(batchId)}`)
      .then((batch) => {
        if (cancelled) return;
        const currentIndex = batch.items.findIndex((item) => item.id === batchItemId);
        setNextBatchPatient(currentIndex >= 0 ? batch.items[currentIndex + 1] || null : null);
      })
      .catch(() => {
        if (!cancelled) setNextBatchPatient(null);
      });
    return () => { cancelled = true; };
  }, [batchId, batchItemId]);

  useEffect(() => {
    let cancelled = false;
    authApi.me().then((user) => {
      if (cancelled) return;
      setWorkspaceName(user.memberships[0]?.tenant_name || null);
    }).catch(() => {
      if (cancelled) setWorkspaceName(null);
    });
    return () => { cancelled = true; };
  }, []);

  async function handleDownload() {
    if (!downloadUrl || downloadBusy || !draftVersionId || !encounter) return;
    setDownloadBusy(true);
    try {
      const result = await requestJson<PdfDownloadResponse>(
        `/v1/encounters/${encodeURIComponent(encounter.id)}/pdf/download?draft_version_id=${encodeURIComponent(draftVersionId)}`,
      );
      if (result.encounter_id !== encounter.id || result.draft_version_id !== draftVersionId) {
        throw new Error("The PDF does not match the finalized draft version.");
      }
      window.location.href = result.download_url;
      showSuccessToast("PDF download started.");
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "PDF download failed.");
    } finally {
      setDownloadBusy(false);
    }
  }

  async function handleDownloadWord() {
    if (wordDownloadBusy || !draftVersionId || !encounter) return;
    setWordDownloadBusy(true);
    try {
      const result = await requestJson<WordDownloadResponse>(
        `/v1/encounters/${encodeURIComponent(encounter.id)}/word/download?draft_version_id=${encodeURIComponent(draftVersionId)}`,
      );
      if (result.encounter_id !== encounter.id || result.draft_version_id !== draftVersionId) {
        throw new Error("The Word document does not match the finalized draft version.");
      }
      window.location.href = result.download_url;
      showSuccessToast("Word download started.");
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "Word download failed.");
    } finally {
      setWordDownloadBusy(false);
    }
  }

  const patient = encounter?.patient;
  const encounterNumber = encounter?.encounter_number;
  const requiresClinicianReview = draft?.requires_clinician_review ?? false;

  const isFinalized = encounter?.summary?.status === "finalized";
  const isApproved = encounter?.summary?.status === "approved";
  const pdfReady = pdfStatus === "ready" && downloadUrl !== null;
  const canDownload = pdfReady || (isFinalized && downloadUrl !== null);
  const wordReady = isFinalized || isApproved;
  const canDownloadWord = wordReady;
  const isLoading = pdfStatus === "idle" || pdfStatus === "checking";

  let statusLabel: string;
  let statusClass: string;

  if (pdfReady || (isFinalized && downloadUrl !== null)) {
    statusLabel = "Ready";
    statusClass = "ready";
  } else if (isFinalized) {
    statusLabel = "Finalized";
    statusClass = "finalized";
  } else if (isApproved) {
    statusLabel = "Unavailable";
    statusClass = "unavailable";
  } else if (requiresClinicianReview) {
    statusLabel = "Pending review";
    statusClass = "pending-review";
  } else if (pdfStatus === "failed") {
    statusLabel = "Unavailable";
    statusClass = "unavailable";
  } else {
    statusLabel = "Loading…";
    statusClass = "unavailable";
  }

  const downloadButtons = isLoading ? (
    <div className="dl-loading">
      <span className="loading-spinner" role="status" />
      <span>Checking availability…</span>
    </div>
  ) : canDownload || canDownloadWord ? (
    <div className="dl-buttons">
      {canDownload && (
        <button
          className="dl-btn dl-btn-pdf"
          type="button"
          onClick={() => void handleDownload()}
          disabled={downloadBusy}
          aria-busy={downloadBusy}
        >
          <Icon name="file-text" size={20} />
          <div className="dl-btn-text">
            <span className="dl-btn-title">
              {downloadBusy ? "Preparing…" : "Download PDF"}
            </span>
            <span className="dl-btn-sub">
              Get the summary as a PDF file
            </span>
            <span className="dl-btn-note">
              Recommended for sharing, printing, and maintaining the approved document layout.
            </span>
          </div>
          <span className="dl-arrow">→</span>
        </button>
      )}
      {canDownloadWord && (
        <button
          className="dl-btn dl-btn-word"
          type="button"
          onClick={() => void handleDownloadWord()}
          disabled={wordDownloadBusy}
          aria-busy={wordDownloadBusy}
        >
          <div className="dl-word-icon">W</div>
          <div className="dl-btn-text">
            <span className="dl-btn-title">
              {wordDownloadBusy ? "Preparing…" : "Download Word"}
            </span>
            <span className="dl-btn-sub">
              Get the summary as an editable Word file
            </span>
            <span className="dl-btn-note">
              Editable format. Some formatting may differ from the PDF.
            </span>
          </div>
          <span className="dl-arrow">→</span>
        </button>
      )}
    </div>
  ) : (
    <div className="dl-unavailable">
      <p className="dl-unavailable-label">
        {(pdfStatus === "failed") && loadError
          ? loadError
          : "No document is available for this encounter yet."}
      </p>
    </div>
  );

  const steps = ["Patient & Encounter", "Documents", "Summary Generation", "Doctor Approval", "Download PDF"];

  return (
    <main className="patient-workspace create-summary-page pdf-download-page">
      <WorkspaceHeader active="create" />
      <section className="patient-workspace-content">
        <div className="create-summary-redesign">
          {/* Phase 5 workflow progress indicator */}
          <nav className="workflow-stepper" aria-label="Discharge summary workflow" role="tablist">
            {steps.map((label, index) => {
              const stepNum = index + 1;
              const isComplete = stepNum < 5;
              const isCurrent = stepNum === 5;
              const showConnector = index < steps.length - 1;
              return (
                <React.Fragment key={label}>
                  <div
                    className={`workflow-step ${isComplete ? "complete" : isCurrent ? "current" : ""}`}
                    role="tab"
                    aria-selected={isCurrent}
                    aria-current={isCurrent ? "step" : undefined}
                  >
                    <span className="workflow-step-indicator">
                      {isComplete ? <Icon name="check" size={14} /> : stepNum}
                    </span>
                    <span className="workflow-step-label">{label}</span>
                  </div>
                  {showConnector && (
                    <div className={`workflow-connector ${isComplete ? "connected" : ""}`} />
                  )}
                </React.Fragment>
              );
            })}
          </nav>

          {/* Page header */}
          <header className="dl-header">
            <div className="dl-brand">
              <BrandLogo className="dl-brand-logo" tagline="CLINICAL WORKSPACE" />
            </div>
            <div className="dl-header-right">
              <span className="dl-workspace-name">{workspaceName || "Workspace"}</span>
              <span className={`dl-status-badge ${statusClass}`}>
                <Icon name="shield-check" size={13} />
                {statusLabel}
              </span>
            </div>
          </header>

          {/* Patient Details */}
          {(patient || encounterNumber || encounter?.admission_date) && (
            <section className="dl-patient">
              <div className="dl-patient-title">
                <Icon name="user-round" size={16} />
                <span>Patient Details</span>
              </div>
              <dl className="dl-patient-grid">
                {patient && (
                  <>
                    <dt>Patient Name</dt>
                    <dd>{patient.name}</dd>
                  </>
                )}
                {encounterNumber && (
                  <>
                    <dt>Encounter ID</dt>
                    <dd>{encounterNumber}</dd>
                  </>
                )}
                {encounter?.admission_date && (
                  <>
                    <dt>Admission Date</dt>
                    <dd>{formatDate(encounter.admission_date)}</dd>
                  </>
                )}
              </dl>
            </section>
          )}

          {/* Download section */}
          <section className="dl-download">
            {downloadUrl ? (
              <>
                <div className="dl-checkmark-wrapper">
                  <div className="dl-checkmark-circle">
                    <Icon name="check" size={28} />
                  </div>
                </div>
                <h1 className="dl-heading">Your Discharge Summary is Ready</h1>
                <p className="dl-subtitle">Choose your preferred format to download.</p>
                {downloadButtons}
                <div className="dl-divider" />
                {nextBatchPatient && batchId && (
                  <Link
                    className="dl-back-btn"
                    href={`/create-summary?${new URLSearchParams({
                      draft_id: nextBatchPatient.encounter.id,
                      batch_id: batchId,
                      batch_item_id: nextBatchPatient.id,
                    }).toString()}`}
                  >
                    <Icon name="arrow-right" size={15} />
                    Continue to {nextBatchPatient.patient.name}
                  </Link>
                )}
                <button
                  className="dl-back-btn"
                  type="button"
                  onClick={() => router.push(batchId ? "/batches/progress" : "/drafts")}
                >
                  <Icon name="chevron-left" size={15} />
                  {batchId ? "Back to Batch Progress" : "Back to Dashboard"}
                </button>
              </>
            ) : (
              <>
                {downloadButtons}
              </>
            )}
          </section>
        </div>
      </section>
    </main>
  );
}

export default function PdfDownloadPage() {
  return (
    <ToastProvider>
      <PdfDownloadPageInner />
    </ToastProvider>
  );
}
