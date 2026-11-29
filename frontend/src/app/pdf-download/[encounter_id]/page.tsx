"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Icon } from "../../lib/Icon";
import { WorkspaceHeader } from "../../lib/WorkspaceHeader";
import { ToastProvider, useToast } from "../../lib/Toast";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

type Encounter = {
  id: string;
  tenant_id: string;
  encounter_number: string;
  patient: { id: string; patient_code: string; name: string };
  summary: { id: string; status: string } | null;
  updated_at: string;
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
  missing_information: string[];
  conflicts: string[];
  requires_clinician_review: boolean;
};

type PdfDownloadResponse = { download_url: string; expires_in_seconds: number };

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

function PdfDownloadPageInner() {
  const router = useRouter();
  const { addToast } = useToast();
  const params = useParams<{ encounter_id: string }>();
  const encounterId = params.encounter_id;
  const [encounter, setEncounter] = useState<Encounter | null>(null);
  const [draft, setDraft] = useState<DraftDetails | null>(null);
  const [downloadUrl, setDownloadUrl] = useState<string | null>(null);
  const [pdfStatus, setPdfStatus] = useState<"idle" | "checking" | "ready" | "failed">("idle");
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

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
        const [enc, draftRow] = await Promise.all([
          requestJson<Encounter>(`/v1/encounters/${encodeURIComponent(encounterId)}`),
          requestJson<DraftDetails>(`/v1/encounters/${encodeURIComponent(encounterId)}/draft`),
        ]);
        if (cancelled) return;
        setEncounter(enc);
        setDraft(draftRow);
        try {
          const pdf = await requestJson<PdfDownloadResponse>(
            `/v1/encounters/${encodeURIComponent(encounterId)}/pdf/download`,
          );
          setDownloadUrl(pdf.download_url);
          setPdfStatus("ready");
        } catch (pdfError) {
          const message = pdfError instanceof Error ? pdfError.message : "Unable to load PDF download.";
          if (enc.summary?.status === "approved") {
            setPdfStatus("failed");
            setLoadError(message);
          } else {
            setPdfStatus("failed");
            setLoadError("No completed PDF is available for this encounter yet.");
          }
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
  }, [encounterId]);

  async function handleDownload() {
    if (!downloadUrl || downloadBusy) return;
    setDownloadBusy(true);
    try {
      const result = await requestJson<PdfDownloadResponse>(
        `/v1/encounters/${encodeURIComponent(encounterId!)}/pdf/download`,
      );
      window.location.href = result.download_url;
      showSuccessToast("PDF download started.");
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "PDF download failed.");
    } finally {
      setDownloadBusy(false);
    }
  }

  const patient = encounter?.patient;
  const encounterNumber = encounter?.encounter_number;
  const version = draft?.version_number ?? null;

  if (pdfStatus === "checking") {
    return (
      <main className="patient-workspace pdf-download-page">
        <WorkspaceHeader active="drafts" />
        <div className="patient-workspace-content">
          <div className="create-summary-redesign">
            <div className="create-summary-header">
              <Link href="/drafts" className="create-summary-back secondary-button">
                <Icon name="chevron-left" size={16} /> Back to drafts
              </Link>
              <h1>Discharge Summary Generated Successfully</h1>
            </div>
            <div className="intake-feedback" role="status">Preparing your PDF download…</div>
          </div>
        </div>
      </main>
    );
  }

  return (
    <main className="patient-workspace pdf-download-page">
      <WorkspaceHeader active="drafts" />
      <div className="patient-workspace-content">
        <div className="create-summary-redesign">
          <div className="create-summary-header">
            <Link href="/drafts" className="create-summary-back secondary-button">
              <Icon name="chevron-left" size={16} /> Back to drafts
            </Link>
            <div>
              <p className="eyebrow">DISCHARGE SUMMARY</p>
              <h1>Discharge Summary Generated Successfully<span>.</span></h1>
              {encounterNumber && (
                <p className="patient-workspace-lead">
                  {patient?.name} &bull; Encounter {encounterNumber}{version !== null ? ` &bull; Version ${version}` : ""}
                </p>
              )}
            </div>
          </div>

          {loadError && (
            <div className="intake-feedback intake-feedback-error" role="alert">
              {loadError}
              <button className="secondary-button" type="button" onClick={() => window.location.reload()}>
                <Icon name="refresh-ccw" size={14} /> Retry
              </button>
            </div>
          )}

          <section className="pdf-result">
            <header className="pdf-result-header">
              <h2>Your discharge summary PDF</h2>
              <p className="pdf-result-subtitle">
                The PDF was generated from the approved draft through the backend pipeline and is stored privately.
                Use the button below to download the actual document via a secure, short-lived download link.
              </p>
            </header>
            <div className="pdf-result-status">
              <span className={`pdf-status-pill ${pdfStatus}`}>
                {pdfStatus === "ready" ? <Icon name="shield-check" size={14} /> : <Icon name="shield-alert" size={14} />}
                {pdfStatus === "ready" ? "PDF ready for download" : "PDF unavailable"}
              </span>
              {draft && (
                <span className="pdf-status-pill pdf-status-pill-muted">
                  <Icon name="file-text" size={14} /> {draft.requires_clinician_review ? "Clinician review required" : "Review complete"}
                </span>
              )}
            </div>

            <div className="pdf-result-actions">
              {pdfStatus === "ready" && downloadUrl ? (
                <button
                  className="primary-button download-button"
                  type="button"
                  onClick={() => void handleDownload()}
                  disabled={downloadBusy}
                >
                  <Icon name="file-text" size={16} /> {downloadBusy ? "Preparing download…" : "Download PDF"}
                </button>
              ) : (
                <button className="primary-button download-button" type="button" disabled>
                  <Icon name="file-text" size={16} /> Download PDF
                </button>
              )}
              <p className="download-hint">
                The link is short-lived and authorized for your tenant only. If it expires, refresh this page to request a new one.
              </p>
            </div>
          </section>

          <div className="create-actions">
            <button className="secondary-button" type="button" onClick={() => router.push("/drafts")}>
              <Icon name="chevron-left" size={14} /> Back to drafts
            </button>
          </div>
        </div>
      </div>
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
