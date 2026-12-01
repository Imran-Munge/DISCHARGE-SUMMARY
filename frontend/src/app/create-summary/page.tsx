"use client";

import { DragEvent, FormEvent, Fragment, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";
import { ToastProvider, useToast } from "../lib/Toast";
import { createImagePreview, createPdfPreview, removeDocumentSelection, revokeDocumentPreview, uploadDocumentFile } from "../lib/document-upload-flow";
import { createFinishRunner, isReviewablePersistedDraft, processingTimeline } from "../lib/create-summary-finish";
import {
  SourceReferencesDisclosure,
  StructuredSectionContent,
  ValidationFindingsPanel,
  formatSectionTitle,
} from "../lib/draft-presentation";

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
  summary: { id: string; status: string } | null;
  updated_at: string;
};

type StoredUpload = {
  upload_id: string;
  encounter_id: string;
  original_filename: string;
  content_type: string;
  expected_bytes: number;
  status: "pending_upload" | "ready" | "quarantined" | "clean" | "rejected";
  processing_eligible: boolean;
  scan_job_status?: "queued" | "running" | "clean" | "rejected" | "failed" | null;
  scan_error_code?: string | null;
  created_at: string;
};

type FileKind = "document";
type QueuedFile = {
  id: string;
  file: File;
  kind: FileKind;
  state: "ready" | "uploading" | "failed" | "uploaded";
  progress: number;
  error?: string;
  previewUrl?: string;
  uploadId?: string;
};

type ValidationIssue = {
  severity: "info" | "warning" | "error" | "critical";
  field: string;
  description: string;
  source_references: string[];
  section: string | null;
};

type DraftSection = {
  text: string;
  source_references: string[];
  evidence_references?: unknown[];
  missing_information: string[];
  conflicts: string[];
};

type AiSummaryResponse = {
  encounter_id: string;
  execution_id: string | null;
  status: "success" | "partial" | "empty" | "error";
  draft: {
    status: "draft";
    sections: Record<string, DraftSection>;
    requires_clinician_review: true;
  } | null;
  validation_issues: ValidationIssue[];
  validation_can_proceed_to_review: boolean;
  warnings: string[];
  errors: string[];
  stage_statuses: Record<string, string>;
  provider_modes: Record<string, string>;
};

type PipelineStatus = {
  encounter_id: string;
  overall_status: "success" | "partial" | "empty" | "error" | "queued" | "running" | "not_started";
  job_status: "queued" | "running" | "completed" | "failed" | "cancelled" | null;
  execution_id: string | null;
  stage_statuses: Record<string, string>;
  provider_modes: Record<string, string>;
  validation_issues: ValidationIssue[];
  validation_can_proceed_to_review: boolean;
  warnings: string[];
  errors: string[];
  draft_exists: boolean;
  draft_version_id: string | null;
  draft_version_number: number | null;
  draft_status: "draft" | "in_review" | "approved" | "superseded" | "finalized" | null;
  can_proceed_to_doctor_review: boolean;
  can_finalize: boolean;
  doctor_review_completed: boolean;
  pdf_eligible: boolean;
};

type DraftDetails = {
  encounter_id: string;
  draft_version_id: string;
  execution_id: string | null;
  summary_status: string;
  version_number: number;
  sections: Record<string, DraftSection>;
  validation_issues: ValidationIssue[];
  warnings: string[];
  missing_information: string[];
  conflicts: string[];
  requires_clinician_review: boolean;
};

const DOCUMENT_TYPES: Record<string, string> = {
  pdf: "application/pdf",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  tif: "image/tiff",
  tiff: "image/tiff",
  webp: "image/webp",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
};
function fileContentType(file: File, kind: FileKind): string | null {
  const allowed = DOCUMENT_TYPES;
  const extension = file.name.split(".").pop()?.toLowerCase() || "";
  const inferred = allowed[extension];
  if (file.type && Object.values(allowed).includes(file.type)) return file.type;
  if (inferred) return inferred;
  return null;
}

function formatSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function statusText(status: StoredUpload["status"], scanStatus?: "clean" | "rejected" | "failed" | null, scanningEnabled = false): string {
  if (status === "ready") return "Ready for processing";
  if (status === "clean") return "Available";
  if (status === "quarantined") {
    // When scanning is enabled, show scan in progress; when disabled, generic message
    if (scanningEnabled) {
      if (scanStatus === "clean") return "Awaiting scan confirmation";
      if (scanStatus === "rejected") return "Rejected by malware scan";
      if (scanStatus === "failed" || scanStatus === null) return "Scan failed or unavailable";
      return "Scanning in progress";
    }
    return "Ready for processing";
  }
  if (status === "rejected") return "Rejected by file validation";
  return "Upload not confirmed";
}

async function errorMessage(response: Response, fallback: string): Promise<string> {
  const data = await response.json().catch(() => null);
  const detail = data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const messages = detail.map((entry) => entry?.message || entry?.msg).filter(Boolean);
    if (messages.length) return messages.join(" ");
  }
  return fallback;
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
  if (!response.ok) {
    const err = new Error(await errorMessage(response, "The request could not be completed."));
    (err as Error & { status?: number }).status = response.status;
    throw err;
  }
  return response.json() as Promise<T>;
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
  if (!response.ok) {
    const err = new Error(await errorMessage(response, "The request could not be completed."));
    (err as Error & { status?: number }).status = response.status;
    throw err;
  }
}

function checksumBase64(file: File): Promise<string> {
  return file.arrayBuffer().then(async (buffer) => {
    const digest = await crypto.subtle.digest("SHA-256", buffer);
    return btoa(String.fromCharCode(...new Uint8Array(digest)));
  });
}

type InlineReviewSectionProps = {
  aiResponse: AiSummaryResponse | null;
  draftDetails: DraftDetails | null;
  canFinalize: boolean;
  busy: boolean;
  onEditSection: (sectionKey: string, text: string) => void;
  onGeneratePdf: () => void;
};

function InlineReviewSection({
  aiResponse,
  draftDetails,
  canFinalize,
  busy,
  onEditSection,
  onGeneratePdf,
}: InlineReviewSectionProps) {
  const { addToast } = useToast();
  const [editSectionKey, setEditSectionKey] = useState<string | null>(null);
  const [editText, setEditText] = useState("");

  const sections = aiResponse?.draft?.sections ?? draftDetails?.sections ?? {};
  const validationIssues = aiResponse?.validation_issues ?? draftDetails?.validation_issues ?? [];
  const versionNumber = draftDetails?.version_number ?? 0;
  const summaryStatus = draftDetails?.summary_status ?? "draft";
  const requiresClinicianReview = draftDetails?.requires_clinician_review ?? aiResponse?.draft?.requires_clinician_review ?? false;

  const showErrorToast = (message: string) => addToast(message, "error");

  const SECTION_LABELS: Record<string, string> = {
    patient_and_encounter_details: "Patient & Encounter Details",
    admission_details: "Admission Details",
    clinical_history: "Clinical History",
    examination_findings: "Examination Findings",
    investigations: "Investigations",
    final_diagnosis: "Final & Provisional Diagnoses",
    procedures_and_treatment: "Procedures & Treatment",
    discharge_medications: "Discharge Medications",
    follow_up_instructions: "Follow-up Instructions",
  };

  const getSectionText = (key: string): string => {
    const section = sections[key];
    return section && typeof section !== "string" ? section.text || "" : "";
  };

  const getSectionMissingInfo = (key: string): string[] => {
    const section = sections[key];
    return section && typeof section !== "string" ? section.missing_information || [] : [];
  };

  const getSectionConflicts = (key: string): string[] => {
    const section = sections[key];
    return section && typeof section !== "string" ? section.conflicts || [] : [];
  };

  const getSectionSourceReferences = (key: string): string[] => {
    const section = sections[key];
    return section && typeof section !== "string" ? section.source_references || [] : [];
  };

  const updateSection = (sectionKey: string, newText: string) => {
    onEditSection(sectionKey, newText);
    setEditSectionKey(null);
    setEditText("");
  };

  const draftSections = aiResponse?.draft?.sections ?? draftDetails?.sections ?? {};
  const hasDraft = Boolean(
    aiResponse?.draft ||
      (draftDetails && Object.keys(draftSections).length > 0),
  );

  let disableReason: string | null = null;
  if (busy) {
    disableReason = "Finalizing the draft and generating the PDF. Please wait.";
  } else if (!canFinalize) {
    disableReason = "The backend has not yet confirmed that this draft is eligible for finalization.";
  } else if (summaryStatus === "approved" || summaryStatus === "finalized") {
    disableReason = "This draft has already been finalized and cannot be regenerated.";
  } else if (!hasDraft) {
    disableReason = "No draft is available to finalize.";
  }

  const buttonDisabled =
    busy ||
    !canFinalize ||
    summaryStatus === "approved" ||
    summaryStatus === "finalized" ||
    !hasDraft;

  return (
    <div className="inline-review-section">
      {/* A. Draft information */}
      <div className="inline-draft-info">
        <div className="info-row">
          <strong>Version:</strong> {versionNumber}
        </div>
        <div className="info-row">
          <strong>Status:</strong> {summaryStatus}
        </div>
        {requiresClinicianReview && (
          <div className="info-row">
            <strong>Clinician review required</strong>
          </div>
        )}
      </div>

      {/* B. Clinical attention flags */}
      <ValidationFindingsPanel
        issues={validationIssues}
        title="Clinical attention flags:"
        subtitle="These findings remain visible for doctor review. Edit the draft to resolve them where supported by the source record."
      />

      {/* C. Editable discharge-summary sections */}
      <div className="inline-sections-editor">
        <h3>Draft Sections</h3>
        {Object.entries(sections).map(([sectionKey, sectionData]) => {
          const label = SECTION_LABELS[sectionKey] || formatSectionTitle(sectionKey);
          const sectionText = getSectionText(sectionKey);
          const sectionMissing = getSectionMissingInfo(sectionKey);
          const sectionConflicts = getSectionConflicts(sectionKey);
          const sectionSourceRefs = getSectionSourceReferences(sectionKey);
          const isEditing = editSectionKey === sectionKey;

          return (
            <article key={sectionKey} className="draft-section-card">
              <div className="draft-section-header">
                <h3 className="draft-section-title">{label}</h3>
                {isEditing ? (
                  <>
                    <button className="secondary-button" type="button" onClick={() => setEditSectionKey(null)} disabled={busy}>
                      Cancel
                    </button>
                    <button className="primary-button" type="button" onClick={() => updateSection(sectionKey, editText)} disabled={busy}>
                      Save
                    </button>
                  </>
                ) : (
                  <button
                    className="secondary-button"
                    type="button"
                    onClick={() => {
                      setEditText(getSectionText(sectionKey));
                      setEditSectionKey(sectionKey);
                    }}
                    disabled={busy || summaryStatus === "approved" || summaryStatus === "finalized"}
                  >
                    Edit
                  </button>
                )}
              </div>
              {isEditing && (
                <textarea
                  className="draft-section-edit"
                  value={editText}
                  onChange={(event) => setEditText(event.target.value)}
                  rows={4}
                  disabled={busy}
                  placeholder="Section text…"
                />
              )}
              {sectionText && (
                <div className="draft-section-body">
                  <StructuredSectionContent sectionKey={sectionKey} text={sectionText} />
                  {sectionMissing.length > 0 && (
                    <div className="draft-section-missing">
                      <strong>Missing:</strong> {sectionMissing.join(", ")}
                    </div>
                  )}
                  {sectionConflicts.length > 0 && (
                    <div className="draft-section-conflicts">
                      <strong>Conflicts:</strong> {sectionConflicts.join(", ")}
                    </div>
                  )}
                  <SourceReferencesDisclosure sourceReferences={sectionSourceRefs} />
                </div>
              )}
            </article>
          );
        })}
      </div>

      {/* D. Finalize and generate PDF action */}
      <div className="approval-action">
        <button
          className="primary-button approve-button"
          type="button"
          onClick={() => void onGeneratePdf()}
          disabled={buttonDisabled}
          aria-disabled={buttonDisabled || undefined}
          title={disableReason ?? undefined}
        >
          <Icon name="file-text" size={16} />
          {busy ? "Generating PDF…" : "Generate PDF"}
        </button>
        {buttonDisabled && disableReason && (
          <p className="approval-hint">{disableReason}</p>
        )}
      </div>
    </div>
  );
}

function CreateSummaryPageInner() {
  const router = useRouter();
  const { addToast } = useToast();
  const [patients, setPatients] = useState<Patient[]>([]);
  const [, setDrafts] = useState<Encounter[]>([]);
  const [patientId, setPatientId] = useState("");
  const [encounter, setEncounter] = useState<Encounter | null>(null);
  const [storedUploads, setStoredUploads] = useState<StoredUpload[]>([]);
  const [queuedFiles, setQueuedFiles] = useState<QueuedFile[]>([]);
  const [step, setStep] = useState(1);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [patientError, setPatientError] = useState("");
  const [notice, setNotice] = useState("");
  const [lastSaved, setLastSaved] = useState<Date | null>(null);
  const [newPatientOpen, setNewPatientOpen] = useState(false);
  const [newPatientName, setNewPatientName] = useState("");
  const [newPatientPhone, setNewPatientPhone] = useState("");
  const [newPatientEmail, setNewPatientEmail] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [normalizedStatus, setNormalizedStatus] = useState("empty");
  const [hasClinicalData, setHasClinicalData] = useState(false);
  const [normalizationAvailable, setNormalizationAvailable] = useState(false);
  const [sourceReferences, setSourceReferences] = useState<string[]>([]);
  const [checkpointWarnings, setCheckpointWarnings] = useState<string[]>([]);
  const [checkpointErrors, setCheckpointErrors] = useState<string[]>([]);

  // Fetch doctor review checkpoint when encounter loads
  useEffect(() => {
    let cancelled = false;
    if (encounter) {
      (async () => {
        try {
          const response = await fetch(`${API}/v1/encounters/${encounter.id}/doctor-review/checkpoint`, {
            credentials: "include",
            headers: { "Content-Type": "application/json" },
          });
          if (cancelled) return;
          if (!response.ok) {
            const text = await response.text();
            throw new Error(`Checkpoint failed: ${response.status}`);
          }
          const data = await response.json();
          if (!cancelled) {
            setNormalizedStatus(data.normalized_status || "empty");
            setHasClinicalData(data.has_clinical_data || false);
            setNormalizationAvailable(data.normalization_available || false);
            setSourceReferences(data.source_references || []);
            setCheckpointWarnings(data.warnings || []);
            setCheckpointErrors(data.errors || []);
          }
        } catch {
          if (!cancelled) {
            setCheckpointErrors(["Unable to load checkpoint data"]);
            setNormalizedStatus("empty");
            setHasClinicalData(false);
            setNormalizationAvailable(false);
          }
        }
      })();
    }
    return () => { cancelled = true; };
  }, [encounter?.id]);

  // Doctor review checkpoint state
  const [isSavingDraft, setIsSavingDraft] = useState(false);
  const [isGenerating, setIsGenerating] = useState(false);
  const replaceInputRef = useRef<HTMLInputElement>(null);
  const queuedFilesRef = useRef<QueuedFile[]>([]);
  const [replaceTargetId, setReplaceTargetId] = useState<string | null>(null);

  const showSuccessToast = (message: string) => addToast(message, "success");
  const showErrorToast = (message: string) => addToast(message, "error");


  // Draft editing state
  const [draftDetails, setDraftDetails] = useState<DraftDetails | null>(null);
  const [editSectionKey, setEditSectionKey] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [pdfStatus, setPdfStatus] = useState<"idle" | "generating" | "ready" | "failed">("idle");
  const [pdfUrl, setPdfUrl] = useState<string | null>(null);
  const [finishState, setFinishState] = useState<"idle" | "awaiting_scan" | "scan_complete" | "saving" | "starting" | "processing_accepted" | "processing" | "completed" | "failed" | "review">("idle");
  const [summaryGenerationState, setSummaryGenerationState] = useState<"pending" | "in_progress" | "completed" | "failed">("pending");
  const [aiResponse, setAiResponse] = useState<AiSummaryResponse | null>(null);
  const [pipelineStatus, setPipelineStatus] = useState<PipelineStatus | null>(null);
  const [pipelineLoading, setPipelineLoading] = useState(false);
  const [finishError, setFinishError] = useState("");
  const finishRunnerRef = useRef(createFinishRunner());
  const pipelineRequestRef = useRef(0);
  const [generationCompleted, setGenerationCompleted] = useState(false);
  const [approving, setApproving] = useState(false);

  async function loadDraftDetails(forExecutionId?: string | null): Promise<DraftDetails | null> {
    if (!encounter) return null;
    try {
      const executionQuery = forExecutionId ? `?execution_id=${encodeURIComponent(forExecutionId)}` : "";
      const data = await requestJson<DraftDetails>('/v1/encounters/' + encounter.id + '/draft' + executionQuery);
      setDraftDetails(data);
      return data;
    } catch (error) {
      // Silently handle 404 or missing draft without triggering a full page crash/overlay
      const err = error as Error & { status?: number };
      if (err.status === 404) {
        setDraftDetails(null);
      } else {
        console.error('Failed to load draft details:', error);
      }
      return null;
    }
  }

  async function loadPipelineStatus(encounterId: string): Promise<PipelineStatus | null> {
    const requestId = ++pipelineRequestRef.current;
    setPipelineLoading(true);
    try {
      const data = await requestJson<PipelineStatus>(`/v1/encounters/${encounterId}/pipeline-status`);
      // Stale response protection: ignore responses from superseded requests.
      if (requestId !== pipelineRequestRef.current) return null;
      setPipelineStatus(data);
      if (data.draft_exists && data.job_status === "completed") {
        setFinishState("completed");
        try {
          const executionQuery = data.execution_id ? `?execution_id=${encodeURIComponent(data.execution_id)}` : "";
          const draft = await requestJson<DraftDetails>(`/v1/encounters/${encounterId}/draft${executionQuery}`);
          if (!isReviewablePersistedDraft(data, draft, encounterId)) {
            throw new Error("The persisted draft is missing or incomplete.");
          }
          setDraftDetails(draft);
          setSummaryGenerationState("completed");
        } catch (error) {
          setFinishState("failed");
          setSummaryGenerationState("failed");
          setFinishError(error instanceof Error ? error.message : "The persisted draft could not be confirmed.");
        }
      } else if (data.job_status === "failed" || data.overall_status === "error" || data.job_status === "completed") {
        setFinishState("failed");
        setSummaryGenerationState("failed");
        setFinishError(data.errors.length > 0 ? data.errors.join(" ") : data.job_status === "completed" ? "AI processing completed without a persisted draft." : "AI processing failed.");
      } else if (data.job_status === "queued" || data.job_status === "running") {
        setFinishState("processing");
        setSummaryGenerationState("in_progress");
      }
      return data;
    } catch (error) {
      // Stale response protection: ignore errors from superseded requests.
      if (requestId !== pipelineRequestRef.current) return null;
      const err = error as Error & { status?: number };
      if (err.status === 404) {
        // No pipeline activity yet for this encounter; not an error.
        setPipelineStatus(null);
      } else if (err.status !== 401) {
        console.error("Failed to load pipeline status:", error);
      }
      return null;
    } finally {
      // Stale response protection: only clear loading for the latest request.
      if (requestId === pipelineRequestRef.current) {
        setPipelineLoading(false);
      }
    }
  }

  async function navigateToPersistedDraft(status: PipelineStatus | null, forExecutionId?: string | null) {
    if (!encounter || !status || status.job_status !== "completed" || !["success", "partial"].includes(status.overall_status) || !status.draft_exists || !status.draft_version_id) {
      throw new Error("Processing has not completed with a persisted draft. You can retry from this page.");
    }
    const executionId = forExecutionId || status.execution_id;
    const draft = await loadDraftDetails(executionId);
    if (!draft || !isReviewablePersistedDraft(status, draft, encounter.id)) {
      throw new Error("A valid persisted draft could not be confirmed. You can retry from this page.");
    }
    setDraftDetails(draft);
    // Rehydrate the AI response from the persisted draft so the inline draft
    // and the primary action button render without depending on aiResponse being
    // set by a fresh generation run.
    setAiResponse({
      encounter_id: draft.encounter_id,
      execution_id: draft.execution_id,
      status: "success",
      draft: {
        status: "draft",
        sections: draft.sections,
        requires_clinician_review: draft.requires_clinician_review as true,
      },
      validation_issues: draft.validation_issues,
      validation_can_proceed_to_review: true,
      warnings: draft.warnings,
      errors: [],
      stage_statuses: {},
      provider_modes: {},
    });
    setSummaryGenerationState("completed");
    // Do NOT auto-navigate to review page - navigation is handled by
    // the intentional "Review Generated Summary" button click.
    // router.push(`/review/${encounter.id}${executionQuery}`);
  }

  async function editSection(sectionKey: string, text: string) {
    if (busy || !encounter) return;
    setBusy(true);
    try {
      const updated = await requestJson<{ section_key: string; text: string; source_references: string[]; missing_information: string[]; conflicts: string[] }>(
        '/v1/encounters/' + encounter.id + '/draft/sections/' + sectionKey,
        { method: 'PATCH', body: JSON.stringify({ text }) },
      );
      setDraftDetails((current) => {
        if (!current) return current;
        return {
          ...current,
          sections: {
            ...current.sections,
            [sectionKey]: {
              ...current.sections[sectionKey],
              text: updated.text,
              source_references: updated.source_references,
              missing_information: updated.missing_information,
              conflicts: updated.conflicts,
            },
          },
        };
      });
      setEditSectionKey(null);
      setEditText('');
      showSuccessToast('Section updated successfully');
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : 'Section could not be updated.');
    } finally {
      setBusy(false);
    }
  }

  async function finalizeAndGeneratePdf() {
    if (approving || busy || !encounter || !aiResponse?.draft) return;
    setApproving(true);
    setBusy(true);
    try {
      // Finalize the persisted draft through the backend. Finalization is
      // distinct from doctor approval: it records that an authorized hospital
      // user has confirmed the draft and requested PDF generation. Blocking
      // ERROR/CRITICAL findings require explicit acknowledgment.
      const blockingFindings = (aiResponse.validation_issues || []).filter(
        (issue) => issue.severity === "error" || issue.severity === "critical",
      );
      const needsAcknowledgment = blockingFindings.length > 0;

      const result = await requestJson<{ id: string; summary: { status: string } | null }>(
        '/v1/encounters/' + encounter.id + '/finalize',
        {
          method: "POST",
          body: JSON.stringify({
            acknowledge_unresolved_findings: needsAcknowledgment,
          }),
        },
      );
      if (result.id !== encounter.id || result.summary?.status !== "finalized") {
        throw new Error("The server did not confirm the requested finalization.");
      }
      setDraftDetails((current) => (current ? { ...current, summary_status: "finalized" } : current));
      showSuccessToast("Draft finalized.");

      // Generate the PDF from the finalized, persisted draft version.
      setPdfStatus("generating");
      const pdfResult = await requestJson<{
        encounter_id: string;
        status: string;
        generation_date: string | null;
        download_url: string | null;
        failure_reason: string | null;
      }>('/v1/encounters/' + encounter.id + '/pdf/generate', { method: "POST" });
      if (pdfResult.status === "completed" && pdfResult.download_url) {
        setPdfStatus("ready");
        setPdfUrl(pdfResult.download_url);
        showSuccessToast("PDF generated successfully.");
        router.push(`/pdf-download/${encounter.id}`);
        // PDF Download navigation happens after explicit approval in step 4
      } else if (pdfResult.status === "failed") {
        setPdfStatus("failed");
        showErrorToast(pdfResult.failure_reason || "PDF generation failed.");
      } else {
        setPdfStatus("generating");
        showSuccessToast("PDF generation started.");
      }
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "Finalization could not be recorded.");
    } finally {
      setApproving(false);
      setBusy(false);
    }
  }

  const selectedPatient = patients.find((patient) => patient.id === patientId) || null;
const documents = storedUploads;
const acceptedDocumentCount = documents.filter((upload) => upload.processing_eligible).length;
const documentQueue = queuedFiles.filter((item) => item.kind === "document");
const hasUnuploadedDocuments = documentQueue.some((item) => item.state !== "uploaded");
const canContinueFromDocuments = acceptedDocumentCount > 0 && !busy && !hasUnuploadedDocuments;
const canFinalize = Boolean(pipelineStatus?.can_finalize);

const uploadsAllClean = storedUploads.length > 0 && storedUploads.every((upload) => upload.processing_eligible);
const hasFailedUpload = storedUploads.some((upload) => upload.status === "rejected");
const documentsStepComplete = acceptedDocumentCount > 0 && !hasUnuploadedDocuments && !hasFailedUpload;
const canStartProcessing = uploadsAllClean && !hasFailedUpload && !busy;
const processingActive =
  finishState === "processing_accepted" || finishState === "processing" || finishState === "saving" || finishState === "starting";
const pdfReadyForReview =
  Boolean(
    draftDetails?.summary_status === "approved" ||
    draftDetails?.summary_status === "finalized" ||
    pipelineStatus?.pdf_eligible
  );

useEffect(() => { queuedFilesRef.current = queuedFiles; }, [queuedFiles]);
useEffect(() => () => queuedFilesRef.current.forEach((item) => {
  if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
}), []);

useEffect(() => {
  const redirectToLogin = () => router.push("/login");
  window.addEventListener("summary-auth-required", redirectToLogin);
  return () => window.removeEventListener("summary-auth-required", redirectToLogin);
}, [router]);

useEffect(() => {
  let cancelled = false;
  async function loadInitialData() {
    setLoading(true);
    setPatientError("");
    try {
      const [patientRows, draftRows] = await Promise.all([
        requestJson<Patient[]>("/v1/patients"),
        requestJson<Encounter[]>("/v1/encounters/drafts"),
      ]);
      if (cancelled) return;
      setPatients(patientRows);
      setDrafts(draftRows);
      const requestedDraftId = new URLSearchParams(window.location.search).get("draft_id");
      const requestedDraft = requestedDraftId
        ? draftRows.find((draft) => draft.id === requestedDraftId)
        : undefined;
      if (requestedDraft) {
        setEncounter(requestedDraft);
        setStep(2);
        void requestJson<StoredUpload[]>(`/v1/tenants/${requestedDraft.tenant_id}/uploads?encounter_id=${encodeURIComponent(requestedDraft.id)}`)
          .then(setStoredUploads)
          .catch(() => setStoredUploads([]));
        void loadPipelineStatus(requestedDraft.id);
      }
      const requestedId = new URLSearchParams(window.location.search).get("patient_id");
      setPatientId(patientRows.some((patient) => patient.id === requestedId)
        ? requestedId!
        : patientRows[0]?.id || "");
    } catch (error) {
      if (!cancelled) setPatientError(error instanceof Error ? error.message : "Unable to load the summary workspace.");
    } finally {
      if (!cancelled) setLoading(false);
    }
  }
  void loadInitialData();


  return () => { cancelled = true; };
}, []);

useEffect(() => {
  let pollTimer: ReturnType<typeof setInterval> | null = null;
  let cancelled = false;

  async function pollPipeline() {
    const isProcessing =
      finishState === "processing_accepted" ||
      finishState === "processing";
    if (encounter && isProcessing) {
      await loadPipelineStatus(encounter.id);
    }
    if (!cancelled && isProcessing) {
      pollTimer = setInterval(() => {
        if (!cancelled && (finishState === "processing_accepted" || finishState === "processing")) {
          void loadPipelineStatus(encounter!.id);
        }
      }, 3000);
    }
  }

  void pollPipeline();

  return () => {
    cancelled = true;
    if (pollTimer) clearInterval(pollTimer);
  };
}, [encounter, finishState]);

async function loadEncounterUploads(current: Encounter): Promise<StoredUpload[]> {
  const rows = await requestJson<StoredUpload[]>(
    `/v1/tenants/${current.tenant_id}/uploads?encounter_id=${encodeURIComponent(current.id)}`,
  );
  setStoredUploads(rows);
  return rows;
}

async function createPatient(event: FormEvent<HTMLFormElement>) {
  event.preventDefault();
  if (busy) return;
  setBusy(true);
  setNotice("");
  try {
    const patient = await requestJson<Patient>("/v1/patients", {
      method: "POST",
      body: JSON.stringify({
        name: newPatientName.trim(),
        phone: newPatientPhone.trim(),
        email: newPatientEmail.trim() || null,
      }),
    });
    setPatients((current) => [patient, ...current]);
    setPatientId(patient.id);
    setNewPatientName("");
    setNewPatientPhone("");
    setNewPatientEmail("");
    setNewPatientOpen(false);
    setNotice("Patient added. Continue to create the discharge-summary encounter.");
  } catch (error) {
    setNotice(error instanceof Error ? error.message : "Patient could not be added.");
  } finally {
    setBusy(false);
  }
}

async function continueFromPatient() {
  if (!selectedPatient || busy) return;
  setBusy(true);
  setNotice("");
  try {
    let current = encounter;
    if (!current || current.patient.id !== selectedPatient.id) {
      await clearQueuedFiles();
      current = await requestJson<Encounter>("/v1/encounters", {
        method: "POST",
        body: JSON.stringify({ patient_id: selectedPatient.id, template_type: "standard" }),
      });
      setEncounter(current);
      setStoredUploads([]);
      setDrafts((rows) => [current!, ...rows.filter((row) => row.id !== current!.id)]);
    } else if (storedUploads.length === 0) {
      await loadEncounterUploads(current);
    }
    setStep(2);
  } catch (error) {
    setNotice(error instanceof Error ? error.message : "The encounter could not be created.");
  } finally {
    setBusy(false);
  }
}

function addFiles(fileList: FileList | null, kind: FileKind) {
  if (!fileList) return;
  const incoming = Array.from(fileList);
  let hasIssue = false;
  for (const candidate of incoming) {
    if (!fileContentType(candidate, kind)) {
      setNotice(`${candidate.name}: unsupported document type.`);
      hasIssue = true;
      continue;
    }
    if (candidate.size === 0) {
      setNotice(`${candidate.name}: empty files cannot be uploaded.`);
      hasIssue = true;
      continue;
    }
    const duplicate = queuedFilesRef.current.find(
      (item) => item.file.name === candidate.name && item.file.size === candidate.size,
    );
    if (duplicate) {
      setNotice(`${candidate.name}: already queued.`);
      hasIssue = true;
      continue;
    }
    const selected: QueuedFile = {
      id: crypto.randomUUID(), file: candidate, kind, state: "ready", progress: 0,
      previewUrl: createPdfPreview(candidate) || createImagePreview(candidate),
    };
    setQueuedFiles((current) => [...current, selected]);
  }
  if (!hasIssue) setNotice("");
}

function discardQueuedLocally(id: string) {
  const item = queuedFilesRef.current.find((queued) => queued.id === id);
  revokeDocumentPreview(item || {});
  setQueuedFiles((current) => removeDocumentSelection(current, id));
  if (item?.uploadId) setStoredUploads((current) => current.filter((upload) => upload.upload_id !== item.uploadId));
}

async function deleteQueuedReservation(item: QueuedFile) {
  if (!item.uploadId || !encounter) return;
  await requestNoContent(`/v1/tenants/${encounter.tenant_id}/uploads/${item.uploadId}`, { method: "DELETE" });
}

async function removeQueued(id: string) {
  const item = queuedFilesRef.current.find((queued) => queued.id === id);
  if (!item || busy || item.state === "uploading") return;
  setBusy(true);
  try {
    await deleteQueuedReservation(item);
    discardQueuedLocally(id);
    setNotice("");
  } catch (error) {
    setNotice(error instanceof Error ? error.message : "The selected upload could not be removed.");
  } finally {
    setBusy(false);
  }
}

async function clearQueuedFiles() {
  const current = queuedFilesRef.current;
  for (const item of current) {
    if (item.state !== "uploaded") await deleteQueuedReservation(item);
    discardQueuedLocally(item.id);
  }
}

function replaceQueued(id: string, file: File | undefined) {
  if (!file) return;
  if (!fileContentType(file, "document") || file.size === 0) {
    setNotice(`${file.name}: choose a non-empty PDF, DOCX, or XLSX file.`);
    return;
  }
  const item = queuedFilesRef.current.find((queued) => queued.id === id);
  if (item) revokeDocumentPreview(item);
  setQueuedFiles((current) =>
    current.map((queued) =>
      queued.id === id
        ? {
            ...queued,
            file,
            state: "ready",
            progress: 0,
            error: undefined,
            uploadId: undefined,
            previewUrl: createPdfPreview(file) || createImagePreview(file),
          }
        : queued,
    ),
  );
  setReplaceTargetId(null);
  setNotice("");
}

function onDrop(event: DragEvent<HTMLDivElement>) {
  event.preventDefault();
  addFiles(event.dataTransfer.files, "document");
}

function updateQueued(id: string, changes: Partial<QueuedFile>) {
  setQueuedFiles((current) => current.map((item) => item.id === id ? { ...item, ...changes } : item));
}

async function uploadFile(item: QueuedFile) {
  if (!encounter || item.state === "uploading") return;
  updateQueued(item.id, { state: "uploading", progress: 0, error: undefined });
  try {
    const contentType = fileContentType(item.file, item.kind);
    if (!contentType) throw new Error("This file type is not supported by secure upload.");
    const checksum = await checksumBase64(item.file);
    await uploadDocumentFile({
      item: { uploadId: item.uploadId, file: item.file, contentType, checksum, apiBase: API },
      tenantId: encounter.tenant_id, encounterId: encounter.id, api: requestJson,
      onUploadId: (uploadId) => updateQueued(item.id, { uploadId }),
      onProgress: (progress) => updateQueued(item.id, { progress }),
      onUnauthorized: () => window.dispatchEvent(new Event("summary-auth-required")),
    });
    updateQueued(item.id, { state: "uploaded", progress: 100, error: undefined });
    showSuccessToast("Document uploaded successfully");
    await loadEncounterUploads(encounter);
  } catch (error) {
    const message = error instanceof Error ? error.message : "The file was not uploaded.";
    updateQueued(item.id, { state: "failed", error: message });
    setNotice(`${item.file.name}: ${message}`);
    try { await loadEncounterUploads(encounter); } catch { /* Keep the original upload error visible. */ }
  }
}

async function uploadQueued(kind: FileKind) {
  if (busy) return;
  const pending = queuedFiles.filter((item) => item.kind === kind && item.state !== "uploading" && item.state !== "uploaded");
  if (!pending.length) return;
  setBusy(true);
  setNotice("");
  for (const item of pending) await uploadFile(item);
  setBusy(false);
}

async function runAiProcessing() {
  if (!encounter || busy) return;
  if (finishState === "processing_accepted" || finishState === "processing") return;
  if (pipelineStatus?.draft_exists && pipelineStatus.job_status === "completed") {
    try {
      await navigateToPersistedDraft(pipelineStatus);
    } catch (error) {
      setFinishState("failed");
      setSummaryGenerationState("failed");
      setFinishError(error instanceof Error ? error.message : "The persisted draft could not be confirmed.");
    }
    setGenerationCompleted(true);
    return;
  }

  // Authoritative pre-check against backend upload state; scanner state is not
  // part of eligibility while malware scanning is disabled.
  const allUploads = await requestJson<StoredUpload[]>(
    `/v1/tenants/${encounter.tenant_id}/uploads?encounter_id=${encodeURIComponent(encounter.id)}`,
  );
  const failedUpload = allUploads.find(
    (upload) => upload.status === "rejected",
  );
  if (failedUpload) {
    setBusy(true);
    setFinishError(
      `File "${failedUpload.original_filename || failedUpload.upload_id}" failed upload validation. Remove it before processing.`,
    );
    setFinishState("failed");
    setBusy(false);
    return;
  }
  if (allUploads.length === 0 || !allUploads.every((upload) => upload.processing_eligible)) {
    setStoredUploads(allUploads);
    setFinishError("");
    setFinishState(allUploads.some((upload) => upload.status === "rejected")
      ? "failed"
      : "awaiting_scan");
    if (allUploads.some((upload) => upload.status === "rejected")) {
      showErrorToast("A file failed upload validation. Remove it before processing.");
    }
    return;
  }
  setStoredUploads(allUploads);

  setBusy(true);
  setFinishError("");
  setAiResponse(null);
  // Tell the UI the backend has accepted the start request before the
  // synchronous POST blocks, so stages no longer stay "Waiting".
  setFinishState("processing_accepted");
  setSummaryGenerationState("in_progress");
  try {
    const result = await finishRunnerRef.current({
      encounterId: encounter.id,
      save: async () => ({ id: encounter.id }),
      uploadsReady: async () => {
        for (let attempt = 0; attempt < 45; attempt += 1) {
          const rows = await requestJson<StoredUpload[]>(
            `/v1/tenants/${encounter.tenant_id}/uploads?encounter_id=${encodeURIComponent(encounter.id)}`,
          );
          setStoredUploads(rows);
          if (rows.some((upload) => upload.status === "rejected")) {
            throw new Error("A file failed upload validation. Remove it before processing.");
          }
          if (rows.length > 0 && rows.every((upload) => upload.processing_eligible)) return true;
          await new Promise((resolve) => window.setTimeout(resolve, 500));
        }
        throw new Error("Upload completion is taking longer than expected. Try again in a moment.");
      },
      process: async (id) => {
        const response = await requestJson<AiSummaryResponse>(`/v1/encounters/${id}/ai-summary`, { method: "POST" });
        setAiResponse(response);
        return response;
      },
      onState: (state) => {
        // The page owns "processing_accepted". The runner drives
        // "processing" while the synchronous POST is in flight. Completion
        // is set only after the pipeline and persisted draft are verified.
        if (state === "saving" || state === "starting" || state === "completed") return;
        setFinishState(state);
      },
    });
    if (result) {
      const persisted = result.result as AiSummaryResponse;
      setAiResponse(persisted);
      // Refresh the authoritative pipeline status now that generation has
      // completed, so finalization eligibility (canFinalize) reflects the
      // backend immediately instead of waiting for the next poll tick. This
      // keeps the primary action button reliably clickable as soon as the draft
      // is available, without relying on the periodic pipeline poller.
      await loadPipelineStatus(encounter.id);
      setSummaryGenerationState("completed");
      setGenerationCompleted(true);
    }
  } catch (error) {
    const err = (error instanceof Error ? error : new Error(String(error))) as Error & { status?: number };
    if (err.status === 409) {
      setFinishState("failed");
      setSummaryGenerationState("failed");
      setFinishError("This summary has already been approved and cannot be regenerated.");
      showErrorToast("This summary has already been approved and cannot be regenerated.");
    } else {
      setFinishState("failed");
      setSummaryGenerationState("failed");
      setFinishError(err.message || "AI processing could not be completed.");
      showErrorToast(err.message || "AI processing could not be completed.");
    }
  } finally {
    setBusy(false);
  }
}

async function awaitTerminalPipelineStatus(encounterId: string): Promise<PipelineStatus | null> {
  for (let attempt = 0; attempt < 10; attempt += 1) {
    const status = await loadPipelineStatus(encounterId);
    if (status && (status.job_status === "completed" || status.job_status === "failed")) {
      return status;
    }
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
  }
  return null;
}

async function saveDraft() {
  if (!encounter || busy) return;
  setIsSavingDraft(true);
  setNotice("");
  try {
    const response = await fetch(`${API}/v1/encounters/${encounter.id}/doctor-review/draft`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
    });
    if (response.status === 401) {
      window.dispatchEvent(new Event("summary-auth-required"));
      setNotice("Your session has expired. Sign in again to continue.");
      return;
    }
    if (!response.ok) {
      const text = await response.text();
      throw new Error(`Save as draft failed: ${response.status}`);
    }
    const data = await response.json();
    setNormalizedStatus(data.normalized_status || "partial");
    setHasClinicalData(data.has_clinical_data || false);
    setNormalizationAvailable(data.normalization_available || false);
    setSourceReferences(data.source_references || []);
    setCheckpointWarnings(data.warnings || []);
    setCheckpointErrors(data.errors || []);
    setEncounter(data.encounter || encounter);
    setLastSaved(new Date());
    setNotice("Draft saved successfully.");
  } catch (error) {
    setNotice(error instanceof Error ? error.message : "Draft could not be saved.");
    setNormalizedStatus("empty");
    setHasClinicalData(false);
    setNormalizationAvailable(false);
    setSourceReferences([]);
    setCheckpointWarnings([]);
    setCheckpointErrors([]);
  } finally {
    setIsSavingDraft(false);
  }
}


async function continueGenerating() {
  if (!encounter || busy || isGenerating) return;
  setIsGenerating(true);
  setNotice("");
  try {
    const response = await fetch(`${API}/v1/encounters/${encounter.id}/doctor-review/generate`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
    });
    if (response.status === 401) {
      window.dispatchEvent(new Event("summary-auth-required"));
      setNotice("Your session has expired. Sign in again to continue.");
      return;
    }
    if (!response.ok) {
      const text = await response.text();
      throw new Error(`Continue generating failed: ${response.status}`);
    }
    const data = await response.json();
    setNormalizedStatus(data.normalized_status || "partial");
    setHasClinicalData(data.has_clinical_data || false);
    setNormalizationAvailable(data.normalization_available || false);
    setSourceReferences(data.source_references || []);
    setCheckpointWarnings(data.warnings || []);
    setCheckpointErrors(data.errors || []);
    setEncounter(data.encounter || encounter);
    setIsGenerating(false);
    setNotice("Summary generation started.");
    // The processing flow performs authoritative pipeline and persisted-draft
    // checks before it is allowed to navigate to Doctor Review.
  } catch (error) {
    setNotice(error instanceof Error ? error.message : "Could not start generation.");
    setIsGenerating(false);
  }
}

  const steps = ["Patient & Encounter", "Documents", "Summary Generation", "Doctor Approval", "Download PDF"];
  const progressSteps = steps;
  const progressStep = summaryGenerationState === "pending" ? step : Math.min(step + 1, progressSteps.length);

return (
  <main className="patient-workspace create-summary-page">
    <WorkspaceHeader active="create" />
    <section className="patient-workspace-content">
      <div className="create-summary-redesign">
        <div className="create-summary-header">
          <Link href="/patients" className="create-summary-back secondary-button">
            <Icon name="chevron-left" size={16} /> Patient directory
          </Link>
          <p className="eyebrow">CLINICAL DOCUMENTATION</p>
          <h1>Create Discharge Summary<span>.</span></h1>
          <p className="patient-workspace-lead">Start with the patient&apos;s documents.</p>
          {encounter && (
            <div className="create-summary-save-status">
              <button className="secondary-button" type="button" onClick={() => void saveDraft()} disabled={busy}>
                <Icon name="check" size={15} /> {busy ? "Saving…" : "Save Draft"}</button>
              <small>{lastSaved ? `Last saved ${lastSaved.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : "Saved draft available"}</small>
              {normalizedStatus !== "empty" && (
                <div className="checkpoint-status" style={{ marginLeft: "1em", fontSize: "0.8em" }}>
                  <strong>Checkpoint:</strong> {normalizedStatus}{" "}{hasClinicalData ? "• clinical data available" : "• no clinical data"}
                  {sourceReferences.length > 0 && <span>• {sourceReferences.length} source reference{sourceReferences.length === 1 ? "" : "s"}</span>}
                  {checkpointWarnings.length > 0 && <span style={{ color: "orange" }}>• {checkpointWarnings.join(", ")}</span>}
                  {checkpointErrors.length > 0 && <span style={{ color: "red" }}>• {checkpointErrors.join(", ")}</span>}
                </div>
              )}
            </div>
          )}
        </div>
        {notice && <div className="intake-feedback" role="status">{notice}</div>}
        {patientError && <div className="intake-feedback intake-feedback-error" role="alert"><span>{patientError}</span><button className="secondary-button" type="button" onClick={() => window.location.reload()}>Retry</button></div>}

        {/* Three-step workflow stepper */}
        <nav className="workflow-stepper" aria-label="Discharge summary workflow" role="tablist">
          {steps.map((label, index) => (
            <Fragment key={label}>
              <div
                className={`workflow-step ${step === index + 1 ? "current" : step > index + 1 ? "complete" : ""}`}
                key={label}
                role="tab"
                aria-selected={step === index + 1}
                aria-current={step === index + 1 ? "step" : undefined}
              >
                <span className="workflow-step-indicator">
                  {step > index + 1 ? <Icon name="check" size={14} /> : index + 1}
                </span>
                <span className="workflow-step-label">{label}</span>
              </div>
              {index < steps.length - 1 && <div className={`workflow-connector ${step > index + 1 ? "connected" : ""}`} />}
            </Fragment>
          ))}
        </nav>

        {/* Main content panel */}
        <div className="create-summary-workspace-grid">
        <section className="summary-panel">
          {step === 1 && (
            <div>
              <header className="summary-panel-header">
                <div className="summary-panel-title">
                  <p className="summary-panel-eyebrow eyebrow">STEP 1 · PATIENT</p>
                  <h2>Select a patient</h2>
                </div>
              </header>
              <div className="summary-panel-body">
                {loading ? (
                  <p>Loading your patients…</p>
                ) : patients.length > 0 ? (
                  <>
                    <label className="create-field">
                      Patient
                      <select value={patientId} onChange={(event) => setPatientId(event.target.value)}>
                        <option value="">Choose a patient</option>
                        {patients.map((patient) => (
                          <option key={patient.id} value={patient.id}>
                            {patient.name} — {patient.patient_code}
                          </option>
                        ))}
                      </select>
                    </label>
                    {selectedPatient && (
                      <div className="selected-patient-card">
                        <div className="selected-patient-avatar">
                          {selectedPatient.photo_url ? (
                            <img src={API + selectedPatient.photo_url} alt={selectedPatient.name + " patient photo"} />
                          ) : (
                            selectedPatient.name.split(" ").map((part) => part[0]).slice(0, 2).join("")
                          )}
                        </div>
                        <div className="selected-patient-info">
                          <strong>{selectedPatient.name}</strong>
                          <p>{selectedPatient.patient_code}</p>
                          <small>{selectedPatient.phone}</small>
                        </div>
                        <span className="selected-patient-check"><Icon name="check" size={16} /></span>
                      </div>
                    )}
                  </>
                ) : (
                  <div className="intake-feedback">No patients are available yet. Add a patient to begin.</div>
                )}

                <button className="secondary-button add-patient-button" type="button" onClick={() => setNewPatientOpen((open) => !open)}>
                  <Icon name="plus" size={16} /> {newPatientOpen ? "Close new patient form" : "Add a new patient"}
                </button>
                {newPatientOpen && (
                  <form className="summary-new-patient" onSubmit={createPatient}>
                    <label className="create-field">Patient name<input required minLength={2} maxLength={200} value={newPatientName} onChange={(event) => setNewPatientName(event.target.value)} /></label>
                    <label className="create-field">Phone number<input required minLength={7} maxLength={32} value={newPatientPhone} onChange={(event) => setNewPatientPhone(event.target.value)} placeholder="Include country code" /></label>
                    <label className="create-field">Email <span>Optional</span><input type="email" value={newPatientEmail} onChange={(event) => setNewPatientEmail(event.target.value)} /></label>
                    <button className="primary-button" type="submit" disabled={busy}>{busy ? "Saving…" : "Save patient"}</button>
                  </form>
                )}
                <div className="create-actions">
                  <button className="primary-button" type="button" onClick={() => void continueFromPatient()} disabled={!selectedPatient || busy || loading}>
                    {busy ? "Preparing encounter…" : "Continue to documents"} <Icon name="arrow-right" size={16} />
                  </button>
                </div>
                {encounter && patientId !== encounter.patient.id && (
                  <p className="summary-help">Changing the patient starts a separate encounter. The existing draft and its files remain with {encounter.patient.name}.</p>
                )}
              </div>
            </div>
          )}

        {step === 2 && encounter && (
          <div>
            <header className="summary-panel-header">
              <div className="summary-panel-title">
                <p className="summary-panel-eyebrow eyebrow">STEP 2 · DOCUMENTS</p>
                <h2>Upload patient documents</h2>
                <p className="summary-panel-subtitle">Documents are uploaded privately and validated before processing.</p>
              </div>
              <span className="summary-panel-patient-tag">{selectedPatient?.name || encounter.patient.name}</span>
            </header>
            <div className="summary-panel-body">
              <div className={`summary-upload-zone ${documentQueue.length ? "has-selection" : ""}`} aria-busy={documentQueue.some((item) => item.state === "uploading")} onDragOver={(event) => event.preventDefault()} onDrop={onDrop}>
                <input ref={fileInputRef} type="file" disabled={busy} accept=".pdf,.docx,.xlsx,.png,.jpg,.jpeg,.tif,.tiff,.webp,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,image/png,image/jpeg,image/tiff,image/webp" onChange={(event) => { addFiles(event.target.files, "document"); event.target.value = ""; }} />
                {documentQueue.length === 0 ? (
                  <div className="summary-upload-empty-state">
                    <span className="summary-upload-icon"><Icon name="upload" size={22} /></span>
                    <strong>Drop documents here</strong>
                    <span>or choose files from your device</span>
                    <button className="secondary-button" type="button" onClick={() => fileInputRef.current?.click()} disabled={busy}>Browse files</button>
                    <small>PDF, DOCX, XLSX or images (JPEG, PNG, TIFF, WEBP) · up to 20 MB per file</small>
                  </div>
                ) : (
                  documentQueue.map((item) => {
                    const uploaded = item.uploadId ? storedUploads.find((upload) => upload.upload_id === item.uploadId) : undefined;
                    const kindLabel = fileContentType(item.file, "document") === "application/pdf" ? "PDF" : item.file.name.split(".").pop()?.toUpperCase() || "Document";
                    return (
                      <article className="summary-selected-document" key={item.id}>
                        <div className="summary-selected-document-header">
                          <Icon name="file-text" size={20} />
                          <div className="summary-selected-document-info">
                            <strong>{item.file.name}</strong>
                            <small>{kindLabel} · {formatSize(item.file.size)}</small>
                            {item.error && <em>{item.error}</em>}
                            {item.state === "uploading" && <progress aria-label={`Uploading ${item.file.name}`} />}
                          </div>
                          <span className={`summary-file-status ${item.state}`}>
                            {item.state === "uploading" ? "Uploading…" : item.state === "failed" ? "Upload failed" : item.state === "uploaded" ? statusText(uploaded?.status || "pending_upload", uploaded?.scan_job_status as "clean" | "rejected" | "failed" | null, true) : "Ready to upload"}
                          </span>
                          <button className="summary-document-action summary-document-action-replace" type="button" disabled={busy || item.state === "uploading"} onClick={() => { setReplaceTargetId(item.id); replaceInputRef.current?.click(); }}><Icon name="refresh-ccw" size={14} /> Replace</button>
                          <button className="summary-document-action summary-document-action-remove" type="button" disabled={busy || item.state === "uploading"} onClick={() => void removeQueued(item.id)} aria-label={`Remove ${item.file.name}`}><Icon name="trash-2" size={14} /> Remove</button>
                        </div>
                        {item.previewUrl && fileContentType(item.file, "document")?.startsWith("image/") ? (
                          <div className="summary-image-preview"><img src={item.previewUrl} alt={`Preview of ${item.file.name}`} /></div>
                        ) : item.previewUrl ? (
                          <div className="summary-pdf-preview"><iframe src={item.previewUrl} title={`Preview of ${item.file.name}`} /></div>
                        ) : (
                          <div className="summary-document-type-preview"><Icon name="file-text" size={24} /><span>{kindLabel} document selected</span><small>Preview is not available for this file type.</small></div>
                        )}
                      </article>
                    );
                  })
                )}
                <input ref={replaceInputRef} className="visually-hidden" type="file" disabled={busy} accept=".pdf,.docx,.xlsx,.png,.jpg,.jpeg,.tif,.tiff,.webp,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,image/png,image/jpeg,image/tiff,image/webp" onChange={(event) => { replaceQueued(replaceTargetId || "", event.target.files?.[0]); event.target.value = ""; setReplaceTargetId(null); }} />
              </div>
              {documentQueue.some((item) => item.state !== "uploaded") && (
                <button className="primary-button summary-upload-button" type="button" onClick={() => void uploadQueued("document")} disabled={busy || documentQueue.some((item) => item.state === "uploading")}>
                  {busy ? <><span className="summary-loading-spinner" aria-hidden="true" /> Uploading document…</> : documentQueue.some((item) => item.state === "failed") ? "Retry upload" : "Upload document"} {!busy && <Icon name="upload" size={16} />}
                </button>
              )}
              <div className="summary-file-list">
                {storedUploads.filter((upload) => upload.upload_id !== documentQueue[0]?.uploadId).map((upload) => (
                  <div className="summary-file-row" key={upload.upload_id}>
                    <Icon name="file-text" size={18} /><div className="summary-file-main"><strong>{upload.original_filename}</strong><small>{upload.content_type.split("/").pop()?.toUpperCase()} · {formatSize(upload.expected_bytes)}</small></div><span className={`summary-file-status ${upload.status}`}>{statusText(upload.status, upload.scan_job_status as "clean" | "rejected" | "failed" | null, true)}</span>
                  </div>
                ))}
                {!documents.length && !documentQueue.length && <p className="summary-empty-files">No documents uploaded yet.</p>}
              </div>
              <p className="summary-help">Each file is uploaded privately and checked for file type, size, and checksum. Scanning for malware is performed before processing. Clean files proceed to AI processing; infected files are rejected.</p>
              <div className="create-actions">
                <button className="secondary-button" type="button" onClick={() => setStep(1)}>Back</button>
                <button className="primary-button" type="button" disabled={!canContinueFromDocuments} onClick={() => setStep(3)}>
                  Continue to Summary Generation <Icon name="arrow-right" size={16} />
                </button>
              </div>
              {!canContinueFromDocuments && (
                <p className="summary-upload-guidance" role="status" aria-live="polite">
                  {documents.some((upload) => upload.status === "rejected")
                    ? "A document was rejected. Remove or replace it before continuing."
                    : documentQueue.some((item) => item.state === "failed")
                    ? "The upload failed. Retry the upload or replace the document."
                    : documentQueue.some((item) => item.state === "ready")
                    ? "Upload the selected document to continue."
                    : documentQueue.some((item) => item.state === "uploading")
                    ? "Your document is uploading. You can continue when the upload finishes."
                    : documents.length > 0
                    ? "The upload is complete. Wait for validation to finish before continuing."
                    : "Upload at least one document to continue."}
                </p>
              )}
            </div>
          </div>
        )}

        {step === 3 && encounter && (
          <div>
            <header className="summary-panel-header">
              <div className="summary-panel-title">
                <p className="summary-panel-eyebrow eyebrow">STEP 3 · SUMMARY GENERATION</p>
                <h2>Generate discharge summary draft</h2>
              </div>
              <span className="summary-panel-patient-tag">{selectedPatient?.name || encounter.patient.name}</span>
            </header>
            <div className="summary-panel-body">
              <div className="summary-review-block">
                <span>Patient</span>
                <strong>{selectedPatient?.name || encounter.patient.name}</strong>
                <small>{selectedPatient?.patient_code || encounter.patient.patient_code} · Encounter {encounter.encounter_number}</small>
              </div>
              <div className="summary-review-block">
                <span>Documents</span>
                <strong>{documents.length} file{documents.length === 1 ? "" : "s"}</strong>
                {documents.map((file) => (
                  <small key={file.upload_id}>{file.original_filename} · {statusText(file.status, file.scan_job_status as "clean" | "rejected" | "failed" | null, true)}</small>
                ))}
              </div>
              <div className="summary-review-actions">
                <button className="secondary-button" type="button" onClick={() => setStep(2)}>Change documents</button>
              </div>
              {finishState === "idle" || finishState === "failed" || finishState === "awaiting_scan" || finishState === "scan_complete" ? (
                <>
                  <div className="summary-generation-notice">
                    <Icon
                      name={
                        finishState === "failed"
                          ? "shield-alert"
                          : storedUploads.some((u) => u.status === "rejected")
                          ? "shield-alert"
                          : storedUploads.some((u) => !["ready", "clean", "quarantined", "rejected"].includes(u.status))
                          ? "clock"
                          : "shield-check"
                      }
                      size={20}
                    />
                    <div>
                      <strong>
                        {finishState === "failed" && storedUploads.some((u) => u.status === "rejected")
                          ? "A file failed upload validation."
                          : finishState === "failed"
                          ? "Processing needs attention."
                          : storedUploads.some((u) => u.status === "rejected")
                          ? "A file failed upload validation."
                          : storedUploads.some((u) => !["ready", "clean", "quarantined", "rejected"].includes(u.status))
                          ? "Waiting for upload validation to complete."
                          : finishState === "scan_complete"
                          ? "Document ready for processing."
                          : "Ready to generate the discharge-summary draft."}
                      </strong>
                      <p>
                        {finishState === "failed" && storedUploads.some((u) => u.status === "rejected")
                          ? "Remove the rejected file before processing."
                          : finishState === "failed"
                          ? finishError || "AI processing could not be completed."
                          : storedUploads.some((u) => u.status === "rejected")
                          ? "Remove the rejected file before processing."
                          : storedUploads.some((u) => !["ready", "clean", "quarantined", "rejected"].includes(u.status))
                          ? "Wait for upload validation to finish before processing."
                          : finishState === "scan_complete"
                          ? "Generate the discharge-summary draft from your verified documents."
                          : "We will extract text from your documents, run OCR when needed, normalize clinical information, generate a draft and validate it. Actual backend stage results will be shown below."}
                      </p>
                    </div>
                  </div>
                  <div className="create-actions">
                    <button className="secondary-button" type="button" onClick={() => setStep(2)} disabled={busy}>
                      Back
                    </button>
                      <button
                        className="primary-button"
                        type="button"
                        onClick={() => void runAiProcessing()}
                        disabled={busy || !(storedUploads.length > 0 && storedUploads.every((u) => u.processing_eligible)) || storedUploads.some((u) => u.status === "rejected")}
                      >
                        {busy
                          ? "Preparing…"
                          : finishState === "failed"
                          ? "Retry AI Processing"
                          : storedUploads.some((u) => !["ready", "clean", "quarantined", "rejected"].includes(u.status))
                          ? "Waiting for upload…"
                          : storedUploads.some((u) => u.status === "rejected")
                          ? "Remove rejected file"
                          : "Generate Discharge Summary"}
                        <Icon name="file-plus" size={16} />
                      </button>
                  </div>
                </>
              ) : (
                <>
                  <div className="summary-generation-notice">
                    <Icon
                      name={
                        finishState === "completed" || finishState === "review"
                          ? "shield-check"
                          : finishState === "processing_accepted"
                          ? "activity"
                          : "activity"
                      }
                      size={20}
                    />
                    <div>
                      <strong>
                        {finishState === "review"
                          ? "Sent for clinician review"
                          : finishState === "completed"
                          ? "AI draft generated"
                          : finishState === "processing_accepted"
                          ? "AI processing accepted"
                          : finishState === "processing"
                          ? "Processing in progress"
                          : "Generating your discharge summary…"}
                      </strong>
                      <p>
                        {finishState === "review"
                          ? "The draft is now in the clinician review queue. PDF download becomes available after clinician approval."
                          : finishState === "completed"
                          ? "The draft awaits clinician review and approval before a PDF can be generated."
                          : finishState === "processing_accepted"
                          ? "The backend has accepted the processing request. Results will appear below as each stage completes."
                          : finishState === "processing"
                          ? "Pipeline stages are running. Keep this page open while processing is running."
                          : "This page reflects the backend pipeline response. Keep this page open while processing is running."}
                      </p>
                    </div>
                  </div>
                  <div className="finish-fade" key={`pipeline-${finishState}`}>
                    <ol className="summary-pipeline-timeline" aria-label="AI processing stages">
                    {processingTimeline(
                      storedUploads,
                      finishState,
                      aiResponse,
                      pdfStatus,
                      pipelineStatus?.doctor_review_completed ?? false,
                      pipelineStatus?.can_proceed_to_doctor_review ?? false,
                      pdfReadyForReview,
                    ).map((stage: { name: string; state: string; detail?: string }, idx: number) => {
                      const isCompleted = stage.state === "Completed";
                      const isProcessing = stage.state === "Processing" || stage.state === "Running";
                      const isFailed = stage.state === "Failed";
                      const isBlocked = stage.state === "Blocked";
                      const isSkipped = stage.state === "Skipped";
                      const isWaiting = stage.state === "Waiting";
                      const num = String(idx + 1).padStart(2, "0");

                      return (
                        <li className="step-item" key={stage.name}>
                          <span className="step-number">{num}</span>
                          <div className="step-content">
                            <div className="step-row">
                              <span className="step-name">{stage.name}</span>
                              <span className={`step-status ${isCompleted ? "complete" : isProcessing ? "processing" : isFailed ? "failed" : isBlocked ? "blocked" : isSkipped ? "skipped" : "waiting"}`}>
                                {isCompleted && "✓ "}
                                {stage.state}
                              </span>
                            </div>
                            {stage.detail && <p className="step-detail">{stage.detail}</p>}
                          </div>
                        </li>
                      );
                    })}
                  </ol>
                  </div>
                  {generationCompleted && encounter && (aiResponse?.draft || draftDetails) ? (
                    <>
                      {/* AI generation completed - draft persisted, show completion state and transition button */}
                      <div className="summary-generation-completed">
                        <Icon name="shield-check" size={20} />
                        <div>
                          <strong>AI draft generated</strong>
                          <p>The discharge summary draft has been generated and persisted. Click below to review.</p>
                        </div>
                        <div className="summary-generation-actions">
                          <button
                            className="primary-button"
                            type="button"
                            onClick={() => setStep(4)}
                            disabled={busy}
                          >
                            Review Generated Summary
                          </button>
                        </div>
                      </div>
                    </>
                  ) : (
                    <>
                      {aiResponse?.draft?.sections && (
                        <section className="summary-review-block">
                          <span className="summary-review-eyebrow">Generated draft preview</span>
                          <div className="summary-review-sections">
                            {Object.entries(aiResponse.draft.sections).map(([key, section]) => (
                              <div key={key} className="summary-review-section-item">
                                <h4>{formatSectionTitle(key)}</h4>
                                <StructuredSectionContent sectionKey={key} text={section?.text || ""} />
                                <SourceReferencesDisclosure sourceReferences={section?.source_references} />
                              </div>
                            ))}
                          </div>
                          {aiResponse.draft.requires_clinician_review && (
                            <small className="summary-review-disclaimer">
                              AI-generated content is a draft only. Verify every clinical fact, medication and instruction against the source record.
                            </small>
                          )}
                        </section>
                      )}
                      {Boolean(aiResponse?.validation_issues?.length) && (
                        <ValidationFindingsPanel issues={aiResponse!.validation_issues} />
                      )}
                      {Boolean(aiResponse?.warnings?.length) && <div className="intake-feedback">{aiResponse?.warnings?.join(" ")}</div>}
                      {Boolean(aiResponse?.errors?.length) && <div className="intake-feedback intake-feedback-error">{aiResponse?.errors?.join(" ")}</div>}
                      <div className="create-actions">
                        <button className="secondary-button" type="button" onClick={() => void saveDraft()} disabled={busy}>
                          Save as Draft
                        </button>
                        {normalizationAvailable && normalizedStatus !== "error" && (
                          <button className="secondary-button" type="button" onClick={() => void continueGenerating()} disabled={isGenerating}>
                            Continue Generating
                          </button>
                        )}
                        <button
                          className="primary-button"
                          type="button"
                          onClick={() => void runAiProcessing()}
                          disabled={!canStartProcessing}
                        >
                          {busy
                            ? "Preparing…"
                            : processingActive
                            ? "Processing…"
                            : "Generate Discharge Summary"}
                          <Icon name="file-plus" size={16} />
                        </button>
                      </div>
                    </>
                  )}
                </>
              )}
            </div>
          </div>
        )}
        {step === 4 && encounter && (
        <div>
          <header className="summary-panel-header">
            <div className="summary-panel-title">
              <p className="summary-panel-eyebrow eyebrow">STEP 4 · DOCTOR APPROVAL</p>
              <h2>Review and approve discharge summary</h2>
            </div>
          </header>
          <div className="summary-panel-body">
            {/* Show generated draft if available */}
            {aiResponse?.draft ? (
              <div className="doctor-approval-section">
                <span className="doctor-approval-eyebrow">Generated Draft Summary</span>
                <p className="doctor-approval-intro">
                  The AI-generated draft is ready for your review. Please verify all clinical facts,
                  medications, and instructions against the source record.
                </p>
                <ValidationFindingsPanel
                  issues={aiResponse.validation_issues}
                  title="Clinical attention flags:"
                  subtitle="These findings do not prevent review. Edit the draft to resolve them where supported by the source record."
                />
                <div className="summary-panel">
                  <header className="summary-panel-title">
                    <p className="summary-panel-eyebrow eyebrow">DRAFT SECTIONS</p>
                    <h2>Review and Edit</h2>
                  </header>
                  <div className="summary-panel-body">
                    {Object.entries(aiResponse.draft.sections).map(([sectionKey, section]) => (
                      <article key={sectionKey} className="draft-section-card">
                        <div className="draft-section-header">
                          <h3 className="draft-section-title">{formatSectionTitle(sectionKey)}</h3>
                          <div className="draft-section-actions">
                            <button className="secondary-button" type="button" onClick={() => setEditSectionKey(sectionKey)} disabled={busy}>
                              Edit
                            </button>
                          </div>
                        </div>
                        <div className="draft-section-body">
                          <StructuredSectionContent sectionKey={sectionKey} text={section.text} />
                        </div>
                        {section.missing_information.length > 0 && (
                          <div className="draft-section-missing">
                            <strong>Missing:</strong> {section.missing_information.join(", ")}
                          </div>
                        )}
                        {section.conflicts.length > 0 && (
                          <div className="draft-section-conflicts">
                            <strong>Conflicts:</strong> {section.conflicts.join(", ")}
                          </div>
                        )}
                        <SourceReferencesDisclosure sourceReferences={section.source_references} />
                      </article>
                    ))}
                  </div>
                </div>
                  <div className="create-actions">
                    {draftDetails && (
                      <div className="doctor-approval-actions">
                        <p>Doctor Decision</p>
                        <div className="decision-buttons">
                          <button
                            className="primary-button approve-button"
                            type="button"
                            onClick={() => void finalizeAndGeneratePdf()}
                            disabled={busy}
                          >
                            <Icon name="check" size={16} /> {busy ? "Finalizing & Generating PDF…" : "Finalize and Generate PDF"}
                          </button>
                          <button
                            className="secondary-button"
                            type="button"
                            onClick={() => {
                              if (window.confirm("Reject this summary and return it to draft status for edits?")) {
                                setDraftDetails((current) => (current ? { ...current, summary_status: "draft" } : current));
                              }
                            }}
                            disabled={busy}
                          >
                            <Icon name="x" size={16} /> Reject Summary
                          </button>
                          <button
                            className="secondary-button"
                            type="button"
                            onClick={() => {
                              if (window.confirm("Request changes for this summary and return it to draft status for edits?")) {
                                setDraftDetails((current) => (current ? { ...current, summary_status: "draft" } : current));
                              }
                            }}
                            disabled={busy}
                          >
                            <Icon name="refresh-ccw" size={16} /> Request Changes
                          </button>
                        </div>
                        <button
                          className="secondary-button"
                          type="button"
                          onClick={() => setStep(3)}
                          disabled={busy}
                        >
                          Back to Summary Generation
                        </button>
                      </div>
                    )}
                    {!draftDetails || draftDetails.summary_status !== "draft" && draftDetails.summary_status !== "approved" && draftDetails.summary_status !== "finalized" && (
                      <button
                        className="primary-button"
                        type="button"
                        onClick={() => void finalizeAndGeneratePdf()}
                        disabled={busy}
                      >
                        {busy ? "Processing…" : "Finalize and Generate PDF"}
                        <Icon name="check" size={16} />
                      </button>
                    )}
                  </div>
              </div>
            ) : (
              <div className="intake-feedback">
                No generated draft available. The AI processing may still be running or the draft could not be persisted.
              </div>
            )}
          </div>
        </div>
      )}
      </section>
      {encounter && (
        <aside className="create-summary-details" aria-label="Patient and workflow details">
          <section className="summary-details-card">
            <header>
              <Icon name="user-round" size={16} />
              <h3>Patient Details</h3>
            </header>
            <div className="summary-details-body">
              <div className="summary-details-patient">
                <span className="summary-details-patient-avatar">
                  {selectedPatient?.photo_url ? (
                    <img src={API + selectedPatient.photo_url} alt="" />
                  ) : (
                    (selectedPatient?.name || encounter.patient.name).split(/\s+/).map(part => part[0]).slice(0, 2).join("").toUpperCase()
                  )}
                </span>
                <div className="summary-details-patient-info">
                  <strong>{selectedPatient?.name || encounter.patient.name}</strong>
                  <small>{selectedPatient?.patient_code || encounter.patient.patient_code}</small>
                </div>
              </div>
              <div className="summary-details-fields">
                <div className="summary-details-row">
                  <span className="summary-details-row-icon"><Icon name="clock" size={14} /></span>
                  <div className="summary-details-row-content">
                    <span className="summary-details-row-label">Phone</span>
                    <span className="summary-details-row-value">{selectedPatient?.phone || "Not provided"}</span>
                  </div>
                </div>
                <div className="summary-details-row">
                  <span className="summary-details-row-icon"><Icon name="mail" size={14} /></span>
                  <div className="summary-details-row-content">
                    <span className="summary-details-row-label">Email</span>
                    <span className="summary-details-row-value">{selectedPatient?.email || "Not provided"}</span>
                  </div>
                </div>
                <div className="summary-details-row">
                  <span className="summary-details-row-icon"><Icon name="file-text" size={14} /></span>
                  <div className="summary-details-row-content">
                    <span className="summary-details-row-label">Encounter</span>
                    <span className="summary-details-row-value">{encounter.encounter_number}</span>
                  </div>
                </div>
              </div>
            </div>
          </section>
          <section className="summary-details-card summary-details-progress">
            <header>
              <div>
                <Icon name="activity" size={16} />
                <h3>Progress</h3>
                <small>Step {progressStep} of {progressSteps.length} ({progressSteps[progressStep - 1]})</small>
              </div>
            </header>
            <div className="summary-progress-track">
              <span style={{ width: `${(progressStep / progressSteps.length) * 100}%` }} />
            </div>
            <ol className="summary-details-checklist">
              {progressSteps.map((label, index) => {
                const currentStep = index + 1;
                const documentFailed = index === 1 && (documentQueue.some((item) => item.state === "failed") || documents.some((upload) => upload.status === "rejected"));
                const doctorApprovalComplete = index === 3 && Boolean(pipelineStatus?.doctor_review_completed);
                const summaryFailed = index === 2 && summaryGenerationState === "failed";
                const pdfDownloadComplete = index === 4 && pdfStatus === "ready";
                const complete = index === 0 ? step > 1
                  : index === 1 ? documentsStepComplete
                  : index === 2 ? summaryGenerationState === "completed"
                  : index === 3 ? doctorApprovalComplete
                  : pdfDownloadComplete;
                const inProgress = index === 1
                  ? documentQueue.some((item) => item.state === "uploading")
                  : index === 2
                  ? summaryGenerationState === "in_progress"
                  : index === 3
                  ? finishState === "review" && !doctorApprovalComplete
                  : index === 4
                  ? pdfStatus === "generating"
                  : false;
                const failed = documentFailed || summaryFailed;
                const current = !complete && !failed && !inProgress && currentStep === step && index < 4;
                const state = complete ? "complete" : failed ? "failed" : inProgress || current ? "current" : "pending";
                const description = index === 0
                  ? "Completed · patient selected and encounter created"
                  : index === 1
                  ? documentFailed ? "Failed · upload validation needs attention"
                    : documentQueue.some((item) => item.state === "uploading") ? "In progress · uploading document…"
                    : documentQueue.some((item) => item.state === "ready") ? "Pending · selected document needs upload"
                    : documentsStepComplete ? `Completed · ${acceptedDocumentCount} document${acceptedDocumentCount === 1 ? "" : "s"} ready`
                    : documents.length > 0 ? "Pending · upload validation in progress" : "Pending · no document uploaded"
                  : index === 2
                  ? summaryFailed ? finishError || pipelineStatus?.errors.join(" ") || "Failed · processing needs attention"
                    : summaryGenerationState === "in_progress" ? "In progress · generating and validating draft"
                    : summaryGenerationState === "completed" ? "Completed · persisted draft is ready"
                    : "Pending · ready to generate the draft"
                  : index === 3
                  ? doctorApprovalComplete ? "Completed · clinician approval recorded"
                    : finishState === "review" ? "In progress · awaiting clinician approval"
                    : summaryGenerationState === "completed" ? "Pending · clinician approval required"
                    : "Pending · waiting for draft generation"
                  : pdfDownloadComplete ? "Completed · PDF available for download"
                    : pdfStatus === "generating" ? "In progress · generating PDF"
                    : pdfReadyForReview ? "Pending · approved draft ready for PDF generation"
                    : "Pending · waiting for doctor approval";
                return (
                  <li className={`step-item ${state}`} key={label}>
                    <span className="check-icon">{complete ? <Icon name="check" size={12} /> : failed ? "!" : currentStep}</span>
                    <div className="step-text"><strong>{label}</strong><em>{description}</em></div>
                  </li>
                );
              })}
            </ol>
          </section>
        </aside>
      )}
      </div>
    </div>
    </section>
  </main>
);
}

export default function CreateSummaryPage() {
  return (
    <ToastProvider>
      <CreateSummaryPageInner />
    </ToastProvider>
  );

}
