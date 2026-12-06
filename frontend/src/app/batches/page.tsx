"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";
import { formatSectionTitle, SourceReferencesDisclosure, ValidationFindingsPanel } from "../lib/draft-presentation";
import styles from "./batch.module.css";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");
const MAX_PATIENTS = 5;
const MAX_ACTIVE_BATCHES = 3;
const ACTIVE_BATCH_STATUSES = new Set(["created", "queued", "processing", "partially_failed"]);
const PIPELINE_STAGE_LABELS = [
  ["build_context", "Prepare patient context"],
  ["extract_documents", "Extract documents"],
  ["ocr", "Read scanned pages (OCR)"],
  ["transcribe_audio", "Transcribe audio"],
  ["normalize", "Normalize clinical data"],
  ["generate_provider", "Prepare summary engine"],
  ["generate", "Generate discharge summary"],
  ["validate", "Validate clinical summary"],
] as const;

function pipelineStageLabel(status: string, stageKey?: string, isFinalized = false): string {
  if (stageKey === "validate") {
    if (isFinalized && ["valid", "info_only", "warnings", "errors", "critical"].includes(status)) {
      return status === "valid" || status === "info_only" ? "Passed" : "Completed";
    }
    const validationLabels: Record<string, string> = {
      valid: "Passed",
      info_only: "Passed",
      warnings: "Passed with warnings",
      errors: "Completed — review findings",
      critical: "Completed — review findings",
      running: "In progress",
      pending: "Waiting",
      waiting: "Waiting",
      queued: "Queued",
      not_started: "Validation unavailable",
      not_applicable: "Validation unavailable",
      skipped: "Validation unavailable",
      not_verified: "Validation unavailable",
      blocked: "Waiting on earlier step",
      failed: "Validation failed",
      error: "Validation failed",
    };
    return validationLabels[status] || "Validation unavailable";
  }
  const labels: Record<string, string> = {
    success: "Completed", valid: "Passed", info_only: "Passed",
    warnings: "Passed with warnings", critical: "Completed — review findings", errors: "Completed — review findings",
    running: "In progress", pending: "Waiting", waiting: "Waiting",
    queued: "Queued", not_started: "Waiting", not_applicable: "Not needed",
    skipped: "Not needed", not_verified: "Not verified", blocked: "Waiting on earlier step",
    failed: "Failed", error: "Failed",
  };
  return labels[status] || status.replace(/_/g, " ");
}

const MAX_FILE_BYTES = 20 * 1024 * 1024;
const ALLOWED_TYPES = new Set([
  "application/pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "image/png",
  "image/jpeg",
  "image/tiff",
  "image/webp",
]);

type Patient = {
  id: string;
  patient_code: string;
  name: string;
  phone: string;
  email: string | null;
  archived_at?: string | null;
};
type BatchItem = {
  id: string;
  patient: { id: string; patient_code: string; name: string };
  encounter: { id: string; tenant_id: string; encounter_number: string; status: string };
  encounter_created: boolean;
  status: "selected" | "queued" | "processing" | "completed" | "failed" | "cancelled";
  processing_job_id?: string | null;
  attempt_count: number;
  max_attempts: number;
  next_attempt_at?: string | null;
  last_error_code?: string | null;
  finished_at?: string | null;
  finalized_pdf_available?: boolean;
  finalized_draft_version_id?: string | null;
  summary_status?: string | null;
  pdf_status?: "none" | "pending" | "completed" | "failed";
  pdf_failure_reason?: string | null;
  pdf_draft_version_id?: string | null;
};
type PatientBatch = {
  id: string;
  status: string;
  patient_count: number;
  queued_count: number;
  processing_count: number;
  completed_count: number;
  failed_count: number;
  items: BatchItem[];
};
type UploadRecord = {
  upload_id: string;
  original_filename: string;
  status: string;
  processing_eligible: boolean;
};
type PipelineStatus = {
  encounter_id?: string;
  draft_exists: boolean;
  job_status: string | null;
  draft_version_id?: string | null;
  draft_status?: string | null;
  validation_status?: string | null;
  validation_is_current?: boolean;
  errors: string[];
  stage_statuses?: Record<string, string>;
};
type DraftSection = {
  section_key: string;
  text: string;
  source_references: string[];
  missing_information: string[];
  conflicts: string[];
};
type DraftDetails = {
  encounter_id: string;
  draft_version_id: string;
  execution_id: string | null;
  summary_status: string;
  version_number: number;
  content_revision: number;
  sections: Record<string, DraftSection>;
  validation_issues: Array<{ severity: string; field: string; description: string; source_references: string[]; section: string | null }>;
  validation_status?: string | null;
  validation_summary?: string | null;
  validation_is_current?: boolean;
  missing_information: string[];
  conflicts: string[];
};
type PdfState = {
  status: "idle" | "generating" | "completed" | "failed";
  failureReason?: string | null;
  draftVersionId?: string | null;
};
type QueuedFile = {
  key: string;
  file: File;
  status: "ready" | "uploading" | "uploaded" | "failed";
  progress: number;
  uploadId?: string;
  error?: string;
};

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
        : Array.isArray(detail)
          ? detail.map((entry: { msg?: string; message?: string }) => entry.message || entry.msg).filter(Boolean).join(" ")
          : "The request could not be completed.";
    throw new Error(message);
  }
  return data as T;
}

function clinicalValidationInfo(
  draft?: DraftDetails,
  pipeline?: PipelineStatus,
): { label: string; tone: "passed" | "warnings" | "review" | "blocked" | "unavailable"; isCurrent: boolean } {
  const status = draft?.validation_status || pipeline?.validation_status || null;
  if (!status) {
    return { label: "Validation unavailable", tone: "unavailable", isCurrent: false };
  }
  const isCurrent = draft ? draft.validation_is_current !== false : pipeline?.validation_is_current !== false;
  if (!isCurrent) {
    return { label: "Needs review", tone: "review", isCurrent: false };
  }
  const isFinalized = draft?.summary_status === "approved" || draft?.summary_status === "finalized";
  if (isFinalized && ["valid", "info_only", "warnings", "errors", "critical"].includes(status)) {
    return {
      label: status === "valid" || status === "info_only" ? "Passed" : "Reviewed & approved",
      tone: "passed",
      isCurrent: true,
    };
  }
  if (status === "critical") return { label: "Attention needed", tone: "review", isCurrent: true };
  if (status === "errors") return { label: "Needs review", tone: "review", isCurrent: true };
  if (status === "warnings") return { label: "Passed with warnings", tone: "warnings", isCurrent: true };
  if (status === "valid" || status === "info_only") return { label: "Passed", tone: "passed", isCurrent: true };
  return { label: "Validation unavailable", tone: "unavailable", isCurrent: false };
}

function currentProcessingStageLabel(item: BatchItem, pipeline?: PipelineStatus): string {
  if (item.status === "selected") return "Awaiting documents";
  if (item.status === "queued" || pipeline?.job_status === "queued") return "Queued for processing";
  if (item.status === "cancelled") return "Cancelled";
  if (pipeline?.stage_statuses) {
    const running = PIPELINE_STAGE_LABELS.find(([key]) => pipeline.stage_statuses?.[key] === "running");
    if (running) return running[1];
    const failed = PIPELINE_STAGE_LABELS.find(([key]) => ["error", "failed"].includes(pipeline.stage_statuses?.[key] || ""));
    if (failed) return `Failed at ${failed[1]}`;
  }
  if (item.status === "failed") return "Processing failed";
  if (item.status === "completed") return pipeline?.validation_status ? "Summary & validation ready" : "Summary generated";
  return "In progress";
}

function pdfAvailabilityInfo(
  item: BatchItem,
  pdfState?: PdfState,
): { label: string; tone: "ready" | "generating" | "failed" | "none"; failureReason: string | null } {
  if (pdfState?.status === "generating" || item.pdf_status === "pending") {
    return { label: "Generating PDF", tone: "generating", failureReason: null };
  }
  if (item.finalized_pdf_available || pdfState?.status === "completed" || item.pdf_status === "completed") {
    return { label: "PDF ready", tone: "ready", failureReason: null };
  }
  if (pdfState?.status === "failed" || item.pdf_status === "failed") {
    return {
      label: "PDF generation failed",
      tone: "failed",
      failureReason: pdfState?.failureReason || item.pdf_failure_reason || "PDF generation or storage failed.",
    };
  }
  return { label: "Not ready", tone: "none", failureReason: null };
}

function checksumBase64(file: File): Promise<string> {
  return file.arrayBuffer().then(async (buffer) => {
    const digest = await crypto.subtle.digest("SHA-256", buffer);
    return btoa(String.fromCharCode(...new Uint8Array(digest)));
  });
}

export default function PatientBatchesPage() {
  const router = useRouter();
  const [patients, setPatients] = useState<Patient[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [batch, setBatch] = useState<PatientBatch | null>(null);
  const [queuedFiles, setQueuedFiles] = useState<Record<string, QueuedFile[]>>({});
  const [uploadsByItem, setUploadsByItem] = useState<Record<string, UploadRecord[]>>({});
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [uploadingItems, setUploadingItems] = useState<Record<string, boolean>>({});
  const [processing, setProcessing] = useState(false);
  const [retryingItems, setRetryingItems] = useState<Record<string, boolean>>({});
  const [error, setError] = useState("");
  const [itemErrors, setItemErrors] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState("");
  const [patientQuery, setPatientQuery] = useState("");
  const [activeBatchCount, setActiveBatchCount] = useState<number | null>(null);
  const [pipelineByItem, setPipelineByItem] = useState<Record<string, PipelineStatus>>({});
  const [draftByItem, setDraftByItem] = useState<Record<string, DraftDetails>>({});
  const [workflowBusy, setWorkflowBusy] = useState<Record<string, string>>({});
  const [approvalStepByItem, setApprovalStepByItem] = useState<Record<string, "validating" | "finalizing" | "generating_pdf">>({});
  const [expandedItems, setExpandedItems] = useState<Record<string, boolean>>({});
  const [unsavedEditsByItem, setUnsavedEditsByItem] = useState<Record<string, { sectionKey: string; text: string }>>({});
  const [pdfStateByItem, setPdfStateByItem] = useState<Record<string, PdfState>>({});

  useEffect(() => {
    let cancelled = false;
    requestJson<Patient[]>("/v1/patients")
      .then((rows) => { if (!cancelled) setPatients(rows.filter((patient) => !patient.archived_at)); })
      .catch((cause) => { if (!cancelled) setError(cause instanceof Error ? cause.message : "Unable to load patients."); })
      .finally(() => { if (!cancelled) setLoading(false); });
    const redirectToLogin = () => { window.location.href = "/login"; };
    window.addEventListener("summary-auth-required", redirectToLogin);
    return () => {
      cancelled = true;
      window.removeEventListener("summary-auth-required", redirectToLogin);
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    requestJson<PatientBatch[]>(`/v1/batches?limit=100`)
      .then((rows) => {
        if (!cancelled) {
          setActiveBatchCount(rows.filter((entry) => ACTIVE_BATCH_STATUSES.has(entry.status)).length);
        }
      })
      .catch(() => {
        // The API enforces the limit; this count is only an early UI hint.
      });
    return () => { cancelled = true; };
  }, []);

  async function createBatch() {
    if (creating || !selectedIds.length) return;
    if (activeBatchCount !== null && activeBatchCount >= MAX_ACTIVE_BATCHES) {
      setError(`This hospital already has ${MAX_ACTIVE_BATCHES} active batches. Complete or delete one before creating another.`);
      return;
    }
    setError("");
    setNotice("");
    setCreating(true);
    try {
      const created = await requestJson<PatientBatch>("/v1/batches", {
        method: "POST",
        body: JSON.stringify({
          patients: selectedIds.map((patientId) => ({ patient_id: patientId })),
        }),
      });
      setBatch(created);
      setActiveBatchCount((current) => current === null ? null : current + 1);
      router.replace(`/batches?batch_id=${encodeURIComponent(created.id)}`);
      setNotice("Batch created. A separate new summary workspace is ready for each patient.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The batch could not be created.");
    } finally {
      setCreating(false);
    }
  }

  const loadBatchUploads = useCallback(async (currentBatch: PatientBatch) => {
    const entries = await Promise.all(currentBatch.items.map(async (item) => {
      const rows = await requestJson<UploadRecord[]>(
        `/v1/tenants/${encodeURIComponent(item.encounter.tenant_id)}/uploads?encounter_id=${encodeURIComponent(item.encounter.id)}`
      );
      return [item.id, rows] as const;
    }));
    setUploadsByItem(Object.fromEntries(entries));
  }, []);

  const refreshPatientWorkflow = useCallback(async (item: BatchItem) => {
    const status = await requestJson<PipelineStatus>(
      `/v1/encounters/${encodeURIComponent(item.encounter.id)}/pipeline-status`
    );
    if (status.encounter_id && status.encounter_id !== item.encounter.id) {
      throw new Error("The pipeline status did not match this patient encounter.");
    }
    setPipelineByItem((current) => ({ ...current, [item.id]: status }));
    if (status.draft_exists) {
      const draft = await requestJson<DraftDetails>(
        `/v1/encounters/${encodeURIComponent(item.encounter.id)}/draft`
      );
      if (draft.encounter_id !== item.encounter.id || !draft.draft_version_id) {
        throw new Error("The generated draft did not match this patient encounter.");
      }
      setDraftByItem((current) => ({ ...current, [item.id]: draft }));
    }
  }, []);

  useEffect(() => {
    if (batch) return;
    const batchId = new URLSearchParams(window.location.search).get("batch_id");
    if (!batchId) return;
    let cancelled = false;
    requestJson<PatientBatch>(`/v1/batches/${encodeURIComponent(batchId)}`)
      .then(async (loaded) => {
        if (cancelled) return;
        setBatch(loaded);
        const results = await Promise.allSettled([
          loadBatchUploads(loaded),
          ...loaded.items.map((item) => refreshPatientWorkflow(item)),
        ]);
        if (!cancelled && results.some((result) => result.status === "rejected")) {
          setNotice("Batch state was restored. Some upload or summary details could not be refreshed; use Refresh patient status to retry.");
        }
      })
      .catch((cause) => { if (!cancelled) setError(cause instanceof Error ? cause.message : "Batch could not be loaded."); });
    return () => { cancelled = true; };
  }, [batch, loadBatchUploads, refreshPatientWorkflow]);

  const pollingBatchId = batch?.id;
  const pollingBatchStatus = batch?.status;
  const hasPendingUploadScans = !!batch && batch.status === "created" && batch.items.some((item) => {
    const records = uploadsByItem[item.id] || [];
    return records.some((record) => !record.processing_eligible && record.status !== "rejected");
  });
  const hasPendingPdfs = !!batch && batch.items.some((item) =>
    item.pdf_status === "pending" || pdfStateByItem[item.id]?.status === "generating"
  );

  useEffect(() => {
    if (!pollingBatchId || !hasPendingUploadScans) return;
    let active = true;
    let inFlight = false;
    const pollUploads = async () => {
      if (inFlight || !batch) return;
      inFlight = true;
      try {
        await loadBatchUploads(batch);
      } catch {
        // Keep last known upload state on transient network errors.
      } finally {
        inFlight = false;
      }
    };
    const intervalId = window.setInterval(() => { if (active) void pollUploads(); }, 2500);
    return () => {
      active = false;
      window.clearInterval(intervalId);
    };
  }, [batch, hasPendingUploadScans, loadBatchUploads, pollingBatchId]);

  useEffect(() => {
    if (!pollingBatchId || (!["queued", "processing"].includes(pollingBatchStatus || "") && !hasPendingPdfs)) return;
    let active = true;
    let inFlight = false;
    const poll = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const refreshed = await requestJson<PatientBatch>(
          `/v1/batches/${encodeURIComponent(pollingBatchId)}`
        );
        if (active) {
          setBatch(refreshed);
          await Promise.allSettled(refreshed.items.map((item) => refreshPatientWorkflow(item)));
        }
      } catch {
        // The persisted worker state is authoritative. A temporary polling
        // failure must not overwrite the last known batch progress.
      } finally {
        inFlight = false;
      }
    };
    const intervalId = window.setInterval(() => { void poll(); }, 1500);
    return () => {
      active = false;
      window.clearInterval(intervalId);
    };
  }, [hasPendingPdfs, pollingBatchId, pollingBatchStatus, refreshPatientWorkflow]);

  async function startBatchProcessing() {
    if (!batch || processing || batch.status !== "created") return;
    setError("");
    setNotice("");
    const missingPatientDocuments = batch.items.some((item) => {
      const records = uploadsByItem[item.id] || [];
      const pendingLocalFiles = (queuedFiles[item.id] || []).some((file) =>
        file.status === "ready" || file.status === "failed" || file.status === "uploading"
      );
      const hasEligibleUpload = records.some((record) => record.processing_eligible);
      const pendingValidation = records.some((record) =>
        !record.processing_eligible && record.status !== "rejected"
      );
      return !hasEligibleUpload || pendingValidation || pendingLocalFiles;
    });
    if (missingPatientDocuments) {
      setError("Each patient needs at least one document with completed security validation. Resolve pending uploads before starting; rejected files are excluded.");
      return;
    }
    setProcessing(true);
    try {
      const queued = await requestJson<PatientBatch>(
        `/v1/batches/${encodeURIComponent(batch.id)}/process`,
        { method: "POST" }
      );
      setBatch(queued);
      await Promise.allSettled(queued.items.map((item) => refreshPatientWorkflow(item)));
      setNotice("Batch processing started. This workspace will update each patient's progress and generated draft independently.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The batch could not be queued.");
    } finally {
      setProcessing(false);
    }
  }

  function workflowRequestQuery(draft: DraftDetails): string {
    const query = new URLSearchParams({ draft_version_id: draft.draft_version_id });
    if (draft.execution_id) query.set("execution_id", draft.execution_id);
    return `?${query.toString()}`;
  }

  async function withWorkflowAction(itemId: string, action: string, operation: () => Promise<void>) {
    if (workflowBusy[itemId]) return;
    setError("");
    setItemErrors((current) => {
      if (!current[itemId]) return current;
      const next = { ...current };
      delete next[itemId];
      return next;
    });
    setWorkflowBusy((current) => ({ ...current, [itemId]: action }));
    try { await operation(); }
    catch (cause) {
      const message = cause instanceof Error ? cause.message : "The patient workflow action failed.";
      setError(message);
      setItemErrors((current) => ({ ...current, [itemId]: message }));
    }
    finally { setWorkflowBusy((current) => { const next = { ...current }; delete next[itemId]; return next; }); }
  }

  async function savePatientSection(item: BatchItem) {
    const editTarget = unsavedEditsByItem[item.id];
    if (!editTarget) return;
    const draft = draftByItem[item.id];
    if (!draft) return;
    await withWorkflowAction(item.id, "save", async () => {
      const saved = await requestJson<{ encounter_id: string; draft_version_id: string; content_revision: number; section_key: string; text: string; source_references: string[]; missing_information: string[]; conflicts: string[] }>(
        `/v1/encounters/${encodeURIComponent(item.encounter.id)}/draft/sections/${encodeURIComponent(editTarget.sectionKey)}`,
        { method: "PATCH", body: JSON.stringify({ draft_version_id: draft.draft_version_id, expected_content_revision: draft.content_revision, text: editTarget.text }) },
      );
      if (saved.encounter_id !== item.encounter.id || saved.draft_version_id !== draft.draft_version_id || saved.content_revision !== draft.content_revision + 1) {
        throw new Error("The server did not confirm the section update for this patient.");
      }
      setDraftByItem((current) => ({
        ...current,
        [item.id]: {
          ...draft,
          content_revision: saved.content_revision,
          validation_is_current: false,
          sections: {
            ...draft.sections,
            [editTarget.sectionKey]: { ...draft.sections[editTarget.sectionKey], text: saved.text, source_references: saved.source_references, missing_information: saved.missing_information, conflicts: saved.conflicts },
          },
        },
      }));
      setUnsavedEditsByItem((current) => {
        const next = { ...current };
        delete next[item.id];
        return next;
      });
      setNotice(`${item.patient.name}'s summary section was saved. Recheck clinical validation before approval if needed.`);
    });
  }

  async function runClinicalValidation(item: BatchItem, force = false) {
    const draft = draftByItem[item.id];
    if (!draft) return;
    await withWorkflowAction(item.id, "validate", async () => {
      const query = workflowRequestQuery(draft) + (force ? "&force=true" : "");
      const result = await requestJson<{
        encounter_id: string;
        draft_version_id: string;
        content_revision: number;
        status: string;
        executed: boolean;
        already_current: boolean;
      }>(
        `/v1/encounters/${encodeURIComponent(item.encounter.id)}/validate${query}`,
        { method: "POST" },
      );
      if (result.encounter_id !== item.encounter.id || result.draft_version_id !== draft.draft_version_id) {
        throw new Error("The validation response did not match this patient's draft.");
      }
      await refreshPatientWorkflow(item);
      if (result.already_current) {
        setNotice(`Clinical validation is already current for ${item.patient.name}'s draft (revision ${result.content_revision}).`);
      } else {
        setNotice(`Clinical validation completed for ${item.patient.name}: ${pipelineStageLabel(result.status, "validate")}.`);
      }
    });
  }

  async function approveAndGeneratePdf(item: BatchItem) {
    const draft = draftByItem[item.id];
    if (!draft) return;
    if (unsavedEditsByItem[item.id]) {
      const msg = "Save or cancel your active section edit before approving.";
      setError(msg);
      setItemErrors((current) => ({ ...current, [item.id]: msg }));
      return;
    }
    await withWorkflowAction(item.id, "approve_pdf", async () => {
      try {
        // 1. Validate summary against the current draft revision
        setApprovalStepByItem((current) => ({ ...current, [item.id]: "validating" }));
        const valResult = await requestJson<{
          encounter_id: string;
          draft_version_id: string;
          content_revision: number;
          status: string;
          issues: Array<{ severity: string; field: string; description: string; source_references: string[]; section: string | null }>;
        }>(
          `/v1/encounters/${encodeURIComponent(item.encounter.id)}/validate${workflowRequestQuery(draft)}`,
          { method: "POST" },
        );
        if (valResult.encounter_id !== item.encounter.id || valResult.draft_version_id !== draft.draft_version_id) {
          throw new Error("The validation response did not match this patient's draft.");
        }

        // 2. Save approval / finalize directly (accessible to any authorized hospital user)
        setApprovalStepByItem((current) => ({ ...current, [item.id]: "finalizing" }));
        const issuesToCheck = valResult.issues || draft.validation_issues || [];
        const hasBlocking = issuesToCheck.some((issue) => ["error", "critical"].includes(issue.severity.toLowerCase()));
        const finalizeResult = await requestJson<{ id: string; draft_version_id: string; summary: { status: string } | null }>(
          `/v1/encounters/${encodeURIComponent(item.encounter.id)}/finalize`,
          {
            method: "POST",
            body: JSON.stringify({
              draft_version_id: draft.draft_version_id,
              expected_content_revision: draft.content_revision,
              acknowledge_unresolved_findings: hasBlocking,
            }),
          },
        );
        if (
          finalizeResult.id !== item.encounter.id
          || finalizeResult.draft_version_id !== draft.draft_version_id
          || finalizeResult.summary?.status !== "finalized"
        ) {
          throw new Error("The server did not confirm approval for this patient's summary.");
        }
        setDraftByItem((current) => ({
          ...current,
          [item.id]: current[item.id] ? { ...current[item.id], summary_status: "finalized" } : current[item.id],
        }));

        // 3. Generate and persist PDF in storage
        setApprovalStepByItem((current) => ({ ...current, [item.id]: "generating_pdf" }));
        await generatePatientPdf(item, draft.draft_version_id, false);
        await refreshPatientWorkflow(item);
        setNotice(`${item.patient.name}'s summary is approved and the PDF is ready to download.`);
      } finally {
        setApprovalStepByItem((current) => {
          const next = { ...current };
          delete next[item.id];
          return next;
        });
      }
    });
  }

  async function generatePatientPdf(item: BatchItem, draftVersionId?: string, autoDownload = false) {
    const version = draftVersionId || draftByItem[item.id]?.draft_version_id || item.finalized_draft_version_id || item.pdf_draft_version_id;
    if (!version) throw new Error("No persisted draft version is available for this patient.");
    setPdfStateByItem((current) => ({ ...current, [item.id]: { status: "generating", failureReason: null, draftVersionId: version } }));
    try {
      const result = await requestJson<{ encounter_id: string; draft_version_id: string; status: string; download_url: string | null; failure_reason: string | null }>(
        `/v1/encounters/${encodeURIComponent(item.encounter.id)}/pdf/generate?draft_version_id=${encodeURIComponent(version)}`,
        { method: "POST" },
      );
      if (result.encounter_id !== item.encounter.id || result.draft_version_id !== version) {
        throw new Error("The PDF response did not match this patient's encounter and draft.");
      }
      if (result.status === "failed") {
        const reason = result.failure_reason || "PDF generation failed.";
        setPdfStateByItem((current) => ({ ...current, [item.id]: { status: "failed", failureReason: reason, draftVersionId: version } }));
        if (batch) {
          const refreshedBatch = await requestJson<PatientBatch>(`/v1/batches/${encodeURIComponent(batch.id)}`);
          setBatch(refreshedBatch);
        }
        throw new Error(reason);
      }
      if (result.status !== "completed") {
        setPdfStateByItem((current) => ({ ...current, [item.id]: { status: "generating", failureReason: null, draftVersionId: version } }));
        setNotice(`${item.patient.name}'s PDF generation is in progress.`);
        return;
      }
      setPdfStateByItem((current) => ({ ...current, [item.id]: { status: "completed", failureReason: null, draftVersionId: version } }));
      if (batch) {
        const refreshedBatch = await requestJson<PatientBatch>(`/v1/batches/${encodeURIComponent(batch.id)}`);
        setBatch(refreshedBatch);
      }
      if (autoDownload) {
        await downloadExistingPatientPdf(item, version);
      }
    } catch (cause) {
      const reason = cause instanceof Error ? cause.message : "PDF generation failed.";
      setPdfStateByItem((current) => {
        if (current[item.id]?.status === "completed") return current;
        return { ...current, [item.id]: { status: "failed", failureReason: reason, draftVersionId: version } };
      });
      throw cause;
    }
  }

  async function downloadExistingPatientPdf(item: BatchItem, draftVersionId?: string) {
    const version = draftVersionId || item.finalized_draft_version_id || draftByItem[item.id]?.draft_version_id;
    if (!version) throw new Error("No approved draft version is available for PDF download.");
    const download = await requestJson<{ encounter_id: string; draft_version_id: string; download_url: string }>(
      `/v1/encounters/${encodeURIComponent(item.encounter.id)}/pdf/download?draft_version_id=${encodeURIComponent(version)}`,
    );
    if (download.encounter_id !== item.encounter.id || download.draft_version_id !== version) {
      throw new Error("The download did not match this patient's finalized summary.");
    }
    const link = document.createElement("a");
    link.href = download.download_url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    document.body.appendChild(link);
    link.click();
    link.remove();
    setNotice(`${item.patient.name}'s approved PDF is ready.`);
  }

  async function downloadAllPatientPdfs() {
    if (!batch) return;
    await withWorkflowAction("__batch__", "zip", async () => {
      const response = await fetch(`${API}/v1/batches/${encodeURIComponent(batch.id)}/pdfs.zip`, { credentials: "include", cache: "no-store" });
      if (response.status === 401) { window.dispatchEvent(new Event("summary-auth-required")); throw new Error("Your session has expired. Sign in again to continue."); }
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        throw new Error(typeof data?.detail === "string" ? data.detail : "Completed PDFs could not be prepared.");
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `batch-${batch.id.slice(0, 8)}-approved-pdfs.zip`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }

  async function retryBatchItem(itemId: string) {
    if (!batch || retryingItems[itemId]) return;
    setError("");
    setItemErrors((current) => {
      if (!current[itemId]) return current;
      const next = { ...current };
      delete next[itemId];
      return next;
    });
    setRetryingItems((current) => ({ ...current, [itemId]: true }));
    try {
      const updated = await requestJson<PatientBatch>(
        `/v1/batches/${encodeURIComponent(batch.id)}/items/${encodeURIComponent(itemId)}/retry`,
        { method: "POST" }
      );
      setBatch(updated);
      setNotice("The selected patient's job was queued for an individual retry.");
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "The patient could not be re-queued.";
      setError(message);
      setItemErrors((current) => ({ ...current, [itemId]: message }));
    } finally {
      setRetryingItems((current) => {
        const next = { ...current };
        delete next[itemId];
        return next;
      });
    }
  }

  function batchStatusLabel(status: string): string {
    switch (status) {
      case "created": return "Ready for processing";
      case "queued": return "Queued";
      case "processing": return "Processing";
      case "completed": return "Completed";
      case "partially_failed": return "Partially completed";
      case "failed": return "Failed";
      case "cancelled": return "Cancelled";
      default: return status;
    }
  }

  function itemStatusLabel(status: string): string {
    switch (status) {
      case "selected": return "Selected";
      case "queued": return "Queued";
      case "processing": return "Processing";
      case "completed": return "Completed";
      case "failed": return "Failed";
      case "cancelled": return "Cancelled";
      default: return status;
    }
  }

  function addFiles(itemId: string, fileList: FileList | null) {
    if (!fileList) return;
    const incoming: QueuedFile[] = [];
    const validationErrors: string[] = [];
    for (const file of Array.from(fileList)) {
      if (!ALLOWED_TYPES.has(file.type)) {
        validationErrors.push(`${file.name}: Unsupported file type. Use PDF, DOCX, XLSX, PNG, JPEG, TIFF, or WebP.`);
        continue;
      }
      if (file.size <= 0 || file.size > MAX_FILE_BYTES) {
        validationErrors.push(`${file.name}: File must be larger than 0 bytes and no more than 20 MB.`);
        continue;
      }
      incoming.push({
        key: `${file.name}:${file.size}:${file.lastModified}`,
        file,
        status: "ready",
        progress: 0,
      });
    }
    setQueuedFiles((current) => {
      const existing = current[itemId] || [];
      const known = new Set(existing.map((entry) => entry.key));
      const additions = incoming.filter((entry) => !known.has(entry.key));
      return { ...current, [itemId]: [...existing, ...additions] };
    });
    setError(validationErrors.join(" "));
  }

  function updateQueued(itemId: string, key: string, patch: Partial<QueuedFile>) {
    setQueuedFiles((current) => ({
      ...current,
      [itemId]: (current[itemId] || []).map((entry) => entry.key === key ? { ...entry, ...patch } : entry),
    }));
  }

  async function uploadPatientFiles(item: BatchItem) {
    if (!batch || uploadingItems[item.id]) return;
    const pending = (queuedFiles[item.id] || []).filter((entry) => entry.status === "ready" || entry.status === "failed");
    if (!pending.length) return;
    setError("");
    setItemErrors((current) => {
      if (!current[item.id]) return current;
      const next = { ...current };
      delete next[item.id];
      return next;
    });
    setUploadingItems((current) => ({ ...current, [item.id]: true }));
    try {
      const { uploadDocumentFile } = await import("../lib/document-upload-flow.js");
      for (const entry of pending) {
        updateQueued(item.id, entry.key, { status: "uploading", progress: 0, error: undefined });
        try {
          const contentType = entry.file.type;
          const checksum = await checksumBase64(entry.file);
          await uploadDocumentFile({
            item: {
              uploadId: entry.uploadId,
              file: entry.file,
              contentType,
              checksum,
              apiBase: API,
            },
            tenantId: item.encounter.tenant_id,
            encounterId: item.encounter.id,
            batchId: batch.id,
            batchItemId: item.id,
            api: requestJson,
            onUploadId: (uploadId: string) => updateQueued(item.id, entry.key, { uploadId }),
            onProgress: (progress: number) => updateQueued(item.id, entry.key, { progress }),
            onUnauthorized: () => window.dispatchEvent(new Event("summary-auth-required")),
          });
          updateQueued(item.id, entry.key, { status: "uploaded", progress: 100 });
        } catch (cause) {
          updateQueued(item.id, entry.key, {
            status: "failed",
            error: cause instanceof Error ? cause.message : "Upload failed.",
          });
        }
      }
      await loadBatchUploads(batch);
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "Upload status could not be refreshed.";
      setError(message);
      setItemErrors((current) => ({ ...current, [item.id]: message }));
    } finally {
      setUploadingItems((current) => {
        const next = { ...current };
        delete next[item.id];
        return next;
      });
    }
  }

  function startAnotherBatch() {
    setBatch(null);
    setSelectedIds([]);
    setQueuedFiles({});
    setUploadsByItem({});
    setError("");
    setNotice("");
    router.replace("/batches");
  }

  const visiblePatients = patients.filter((patient) => {
    const query = patientQuery.trim().toLowerCase();
    return !query || [patient.name, patient.patient_code, patient.phone, patient.email || ""]
      .some((value) => value.toLowerCase().includes(query));
  });

  const uploadedCount = Object.entries(uploadsByItem).reduce((total, [itemId, records]) => {
    const persistedIds = new Set(records.map((record) => record.upload_id));
    const pendingLocalUploads = (queuedFiles[itemId] || []).filter((entry) =>
      entry.status === "uploaded" && (!entry.uploadId || !persistedIds.has(entry.uploadId))
    ).length;
    return total + records.length + pendingLocalUploads;
  }, 0);
  const readyPatientsCount = batch?.items.filter((item) => {
    const records = uploadsByItem[item.id] || [];
    const pendingLocalFiles = (queuedFiles[item.id] || []).some((file) =>
      file.status === "ready" || file.status === "failed" || file.status === "uploading"
    );
    return records.some((record) => record.processing_eligible)
      && !records.some((record) => !record.processing_eligible && record.status !== "rejected")
      && !pendingLocalFiles;
  }).length ?? 0;
  const anyUploading = Object.keys(uploadingItems).length > 0;
  const canStartBatch = !!batch && batch.status === "created"
    && batch.items.length > 0 && readyPatientsCount === batch.items.length
    && !anyUploading;

  return (
    <main className={styles.page}>
      <WorkspaceHeader active="batches" />
      <section className={styles.content}>
        <div className={styles.heading}>
          <div>
            <p className={styles.eyebrow}>HOSPITAL WORKSPACE</p>
            <h1>{batch ? (batch.status === "created" ? "Prepare patient documents" : "Batch patient workflows") : "Create a patient batch"}</h1>
            <p className={styles.lead}>{batch
              ? (batch.status === "created"
                ? "Upload documents for each patient. Once every file passes security checks, start processing here."
                : "Each patient has a separate AI pipeline, clinical review, and PDF. Track and complete every patient's workflow on this page.")
              : "Choose up to five patients. Each patient will have a separate, secure document and summary workflow."}</p>
          </div>
          <div className={styles.headingActions}>
            <Link href="/batches/progress" className={styles.secondaryButton}>Batch progress <Icon name="activity" size={15} /></Link>
            {batch && <button type="button" className={styles.secondaryButton} onClick={startAnotherBatch}>Create another batch</button>}
          </div>
        </div>

        {error && <p className={styles.error} role="alert">{error}</p>}
        {notice && <p className={styles.notice} role="status">{notice}</p>}

        {!batch ? (
          <>
            <section className={styles.selectionWorkspace} aria-labelledby="patient-selection-title">
              <div className={styles.selectionTopline}>
                <div>
                  <p className={styles.stepLabel}>STEP 1 OF 2 · PATIENTS</p>
                  <h2 id="patient-selection-title">Choose patients for this batch</h2>
                  <p>Select up to five patients. Each patient gets a new, independent discharge-summary workflow.</p>
                  <p className={styles.directoryCount}>
                    {activeBatchCount === null
                      ? `Maximum ${MAX_ACTIVE_BATCHES} active batches per hospital.`
                      : `${activeBatchCount} of ${MAX_ACTIVE_BATCHES} active batches in use.`}
                  </p>
                </div>
                <div className={styles.selectionCounter} aria-live="polite">
                  <strong>{selectedIds.length}<span> / {MAX_PATIENTS}</span></strong>
                  <small>patients selected</small>
                </div>
              </div>
              <div className={styles.patientToolbar}>
                <label className={styles.patientSearch}>
                  <Icon name="search" size={17} />
                  <input type="search" value={patientQuery} onChange={(event) => setPatientQuery(event.target.value)} placeholder="Search by patient name, ID, phone or email" aria-label="Search patients" />
                </label>
                <span className={styles.directoryCount}>{visiblePatients.length} of {patients.length} patients</span>
              </div>
              {loading ? (
                <div className={styles.directoryMessage}>Loading patient directory…</div>
              ) : patients.length === 0 ? (
                <div className={styles.directoryMessage}>No active patient records are available. Add patients from the Patient Directory first.</div>
              ) : visiblePatients.length === 0 ? (
                <div className={styles.directoryMessage}>No patients match “{patientQuery}”. Try another search.</div>
              ) : (
                <div className={styles.patientList}>
                  {visiblePatients.map((patient) => {
                    const checked = selectedIds.includes(patient.id);
                    const selectionDisabled = !checked && selectedIds.length >= MAX_PATIENTS;
                    return (
                      <label key={patient.id} className={`${styles.patientRow} ${checked ? styles.patientSelected : ""} ${selectionDisabled ? styles.patientDisabled : ""}`}>
                        <input type="checkbox" checked={checked} disabled={selectionDisabled} onChange={(event) => {
                          setError("");
                          const nextIds = event.target.checked ? [...selectedIds, patient.id] : selectedIds.filter((id) => id !== patient.id);
                          setSelectedIds(nextIds);
                        }} />
                        <span className={styles.patientAvatar} aria-hidden="true">{patient.name.trim().charAt(0).toUpperCase()}</span>
                        <span className={styles.patientIdentity}><strong>{patient.name}</strong><small>{patient.patient_code}</small></span>
                        <span className={styles.patientContact}><span>{patient.phone || "No phone recorded"}</span><small>{patient.email || "No email recorded"}</small></span>
                        <span className={checked ? styles.selectedTag : styles.selectTag}>
                          {checked ? <><Icon name="check" size={13} /> Selected</> : "Select patient"}
                        </span>
                      </label>
                    );
                  })}
                </div>
              )}
              <div className={styles.selectionFootnote}>
                <span><Icon name="info" size={14} /> A maximum of five patients can be included in one batch.</span>
                <span>{selectedIds.length ? `${MAX_PATIENTS - selectedIds.length} selection slots remaining` : "No patients selected yet"}</span>
              </div>
            </section>
            <div className={styles.footer}>
              <span className={styles.muted}>Each patient receives a fresh, independent summary and document collection.</span>
              <button
                type="button"
                className={styles.primaryButton}
                disabled={creating || loading || selectedIds.length === 0 || (activeBatchCount !== null && activeBatchCount >= MAX_ACTIVE_BATCHES)}
                onClick={() => void createBatch()}
              >
                {creating ? "Creating batch…" : "Create batch and continue"} <Icon name="arrow-right" size={16} />
              </button>
            </div>
          </>
        ) : (
          <>
            <div className={styles.batchSummary}>
              <div><span>Batch reference</span><strong>BATCH · {batch.id.slice(0, 8).toUpperCase()}</strong></div>
              <div><span>Patients</span><strong>{batch.patient_count} selected</strong></div>
              <div><span>Documents uploaded</span><strong>{uploadedCount}</strong></div>
            </div>
            <section className={styles.uploadOverview} aria-live="polite">
              <div className={styles.uploadOverviewTop}>
                <div>
                  <p className={styles.eyebrow}>{batch.status === "created" ? "STEP 2 OF 2 · DOCUMENTS" : "BATCH PROCESSING"}</p>
                  <h2>{batch.status === "created" ? "Add documents for each patient" : batchStatusLabel(batch.status)}</h2>
                  <p>{batch.status === "created"
                    ? "Work through the patient list below. Add files to each patient separately, upload them, and wait until the security check is complete."
                    : "Each patient is processed independently. Track progress and review each summary below."}</p>
                </div>
                <div className={styles.uploadReadiness}>
                  <strong>{batch.status === "created" ? `${readyPatientsCount}/${batch.items.length}` : `${batch.completed_count || 0}/${batch.items.length}`}</strong>
                  <span>{batch.status === "created" ? "patients ready" : "completed"}</span>
                </div>
              </div>
              {batch.status === "created" ? null : (
                <>
                  <div className={styles.processingActions}>
                    {batch.items.some((item) => item.finalized_pdf_available) && (
                      <button type="button" className={styles.secondaryButton} disabled={!!workflowBusy.__batch__} onClick={() => void downloadAllPatientPdfs()}>
                        {workflowBusy.__batch__ === "zip" ? "Preparing ZIP…" : "Download all available PDFs"}
                      </button>
                    )}
                    {["queued", "processing"].includes(batch.status) && (
                      <span className={styles.processingNotice}>Progress updates automatically</span>
                    )}
                  </div>
                  <div className={styles.progressCounts} role="group" aria-label="Batch processing progress">
                    <div><strong>{batch.completed_count || 0}</strong><span>Completed</span></div>
                    <div><strong>{batch.processing_count || 0}</strong><span>Processing</span></div>
                    <div><strong>{batch.queued_count || 0}</strong><span>Queued</span></div>
                    <div><strong>{batch.failed_count || 0}</strong><span>Failed</span></div>
                  </div>
                  <div className={styles.overallProgress}>
                    <div><span>Overall patient workflow progress</span><strong>{batch.items.length ? Math.round((batch.items.filter((item) => item.status === "completed").length / batch.items.length) * 100) : 0}%</strong></div>
                    <span className={styles.overallProgressTrack}><span style={{ width: `${batch.items.length ? (batch.items.filter((item) => item.status === "completed").length / batch.items.length) * 100 : 0}%` }} /></span>
                  </div>
                </>
              )}
            </section>
            <div className={styles.patientAccordionList}>
              {batch.items.map((item, patientIndex) => {
                const files = queuedFiles[item.id] || [];
                const records = uploadsByItem[item.id] || [];
                const readyCount = records.filter((record) => record.processing_eligible).length;
                const pendingFileCount = files.filter((entry) => entry.status === "ready" || entry.status === "failed").length;
                const hasPendingValidation = records.some((record) => !record.processing_eligible && record.status !== "rejected");
                const patientUploadLabel = readyCount > 0 && !pendingFileCount && !hasPendingValidation
                  ? "Documents verified"
                  : hasPendingValidation ? "Security check pending"
                    : pendingFileCount > 0 ? "Ready to upload"
                      : records.some((record) => record.status === "rejected") ? "Replace rejected file"
                        : files.length > 0 ? "Uploaded — checking" : "Needs documents";
                const pipeline = pipelineByItem[item.id];
                const draft = draftByItem[item.id];
                const patientStages = PIPELINE_STAGE_LABELS.map(([stage]) => pipeline?.stage_statuses?.[stage] || "waiting");
                // Optional stages (such as audio transcription for a
                // document-only batch) must not inflate visible progress.
                const applicableStages = patientStages.filter((status) => status !== "not_applicable");
                const finishedStages = applicableStages.filter((status) => ["success", "valid", "info_only", "warnings", "errors", "critical", "skipped"].includes(status)).length;
                const activeStages = applicableStages.filter((status) => status === "running").length;
                const stageCount = Math.max(1, applicableStages.length);
                const itemProgress = item.status === "completed" && draft ? 100
                  : item.status === "queued" ? 0
                    : item.status === "failed" ? Math.max(5, Math.round((finishedStages / stageCount) * 100))
                      : Math.round(((finishedStages + activeStages * 0.5) / stageCount) * 100);
                const editable = !!draft && ["draft", "in_review"].includes(draft.summary_status);
                const activeEdit = unsavedEditsByItem[item.id] || null;
                const editingThisPatient = activeEdit !== null;
                const hasExplicitExpandState = Object.keys(expandedItems).length > 0;
                const isExpanded = hasExplicitExpandState ? !!expandedItems[item.id] : patientIndex === 0;
                const validationInfo = clinicalValidationInfo(draft, pipeline);
                const stageLabel = batch.status === "created" ? patientUploadLabel : currentProcessingStageLabel(item, pipeline);
                const pdfInfo = pdfAvailabilityInfo(item, pdfStateByItem[item.id]);
                const effectiveSummaryStatus = draft?.summary_status || item.summary_status;
                const isApprovedOrFinalized = effectiveSummaryStatus === "approved" || effectiveSummaryStatus === "finalized";
                const clinicalReviewLabel = batch.status === "created"
                  ? patientUploadLabel
                  : pdfInfo.tone === "ready"
                    ? "Completed"
                    : isApprovedOrFinalized
                      ? "Approved"
                      : item.status === "completed" && draft
                        ? "Ready to approve"
                        : validationInfo.label;
                const approvalStep = approvalStepByItem[item.id];
                const isUploadingThisPatient = !!uploadingItems[item.id];
                const isRetryingThisPatient = !!retryingItems[item.id];
                const itemError = itemErrors[item.id];

                return (
                  <section className={`${styles.patientUpload} ${isExpanded ? styles.patientExpanded : styles.patientCollapsed}`} key={item.id}>
                    <button
                      type="button"
                      className={styles.patientRowTrigger}
                      aria-expanded={isExpanded}
                      onClick={() => setExpandedItems((current) => {
                        const base = Object.keys(current).length > 0
                          ? current
                          : Object.fromEntries(batch.items.map((entry, idx) => [entry.id, idx === 0]));
                        return { ...base, [item.id]: !isExpanded };
                      })}
                    >
                      <div className={styles.patientRowIdentity}>
                        <span className={styles.patientStep}>PATIENT {patientIndex + 1} OF {batch.items.length}</span>
                        <strong>{item.patient.name}</strong>
                        <span className={styles.patientIdentifier}>{item.patient.patient_code} · {item.encounter.encounter_number}</span>
                      </div>
                      <div className={styles.patientRowMeta}>
                        <div className={styles.rowMetric}>
                          <span>Status</span>
                          <strong className={styles.rowStatusPill}>{itemStatusLabel(item.status)}</strong>
                        </div>
                        <div className={styles.rowMetric}>
                          <span>Progress</span>
                          <strong>{batch.status === "created" ? (readyCount > 0 ? "100%" : "0%") : `${itemProgress}%`}</strong>
                        </div>
                        <div className={styles.rowMetric}>
                          <span>Stage</span>
                          <strong>{stageLabel}</strong>
                        </div>
                        <div className={styles.rowMetric}>
                          <span>Next action</span>
                          <strong className={`${styles.validationTone} ${styles[`tone_${pdfInfo.tone === "ready" ? "passed" : validationInfo.tone}`]}`}>{clinicalReviewLabel}</strong>
                        </div>
                        <div className={styles.rowMetric}>
                          <span>PDF</span>
                          <strong className={`${styles.pdfTone} ${styles[`pdf_${pdfInfo.tone}`]}`}>{pdfInfo.label}</strong>
                        </div>
                      </div>
                      <span className={styles.accordionChevron}>{isExpanded ? "Hide details" : "Open workspace"}</span>
                    </button>

                    {isExpanded && (
                      <div className={styles.patientAccordionBody}>
                        {itemError && <p className={styles.error} role="alert">{itemError}</p>}
                        {batch.status !== "created" && item.status === "failed" && (
                          <div className={styles.itemProcessingRow}>
                            <div>
                              <span className={styles.itemStatus}>{itemStatusLabel(item.status)}</span>
                              <small>Attempt {item.attempt_count} of {item.max_attempts}</small>
                              {item.last_error_code && <small className={styles.itemErrorCode}>Issue: {item.last_error_code.replace(/_/g, " ")}</small>}
                            </div>
                            {item.attempt_count < item.max_attempts && (
                              <button
                                type="button"
                                className={styles.secondaryButton}
                                disabled={isRetryingThisPatient}
                                onClick={() => void retryBatchItem(item.id)}
                              >
                                {isRetryingThisPatient ? "Queueing retry…" : "Retry this patient"}
                              </button>
                            )}
                          </div>
                        )}
                        {batch.status !== "created" && (
                          <div className={styles.patientProgress} aria-label={`${item.patient.name} processing progress`}>
                            <div className={styles.patientProgressMeta}><strong>{itemProgress}%</strong><span>{stageLabel}</span></div>
                            <span className={styles.patientProgressTrack}><span style={{ width: `${itemProgress}%` }} /></span>
                          </div>
                        )}

                        {batch.status === "created" && (
                          <>
                            <p className={styles.patientInstruction}>Add clinical documents for {item.patient.name}.</p>
                            <label
                              className={styles.filePicker}
                              onDragOver={(event) => { if (!isUploadingThisPatient) event.preventDefault(); }}
                              onDrop={(event) => {
                                if (isUploadingThisPatient) return;
                                event.preventDefault();
                                addFiles(item.id, event.dataTransfer.files);
                              }}
                            >
                              <span className={styles.filePickerIcon}><Icon name="upload" size={24} /></span>
                              <span className={styles.filePickerText}>
                                <strong>Choose documents or drag them here</strong>
                                <small>PDF, DOCX, XLSX, PNG, JPG, TIFF or WebP · Maximum 20 MB per file</small>
                              </span>
                              <input
                                type="file"
                                multiple
                                accept=".pdf,.docx,.xlsx,.png,.jpg,.jpeg,.tif,.tiff,.webp"
                                onChange={(event) => { addFiles(item.id, event.target.files); event.target.value = ""; }}
                                disabled={isUploadingThisPatient}
                              />
                            </label>
                          </>
                        )}

                        {files.length > 0 && (
                          <div className={styles.fileQueue}>
                            <div className={styles.fileQueueHeading}><strong>Selected files</strong><span>{files.length} {files.length === 1 ? "file" : "files"}</span></div>
                            <ul className={styles.fileList}>
                              {files.map((entry) => (
                                <li key={entry.key}>
                                  <span className={styles.fileName}><Icon name="file-text" size={15} />{entry.file.name}</span>
                                  <span className={styles.fileStatus} aria-live="polite">
                                    {entry.status === "uploading" ? `Uploading ${Math.round(entry.progress)}%` :
                                      entry.status === "uploaded" ? "Transferred" :
                                        entry.status === "failed" ? entry.error || "Failed" : "Ready"}
                                  </span>
                                  {entry.status !== "uploading" && entry.status !== "uploaded" && (
                                    <button type="button" className={styles.removeFile} onClick={() => setQueuedFiles((current) => ({ ...current, [item.id]: (current[item.id] || []).filter((file) => file.key !== entry.key) }))}>Remove</button>
                                  )}
                                  {entry.status === "uploading" && (
                                    <span
                                      className={styles.progressTrack}
                                      role="progressbar"
                                      aria-label={`Uploading ${entry.file.name}`}
                                      aria-valuemin={0}
                                      aria-valuemax={100}
                                      aria-valuenow={Math.round(entry.progress)}
                                    >
                                      <span style={{ width: `${entry.progress}%` }} />
                                    </span>
                                  )}
                                </li>
                              ))}
                            </ul>
                          </div>
                        )}

                        {records.length > 0 && (
                          <div className={styles.validationSummary}>
                            <strong>Document security check · {readyCount} of {records.length} documents ready</strong>
                            {records.map((record) => (
                              <div key={record.upload_id}>
                                <span>{record.original_filename}</span>
                                <span className={record.processing_eligible ? styles.readyStatus : styles.pendingStatus}>
                                  {record.processing_eligible ? "Ready" : record.status === "rejected" ? "Rejected" : "Security validation pending"}
                                </span>
                              </div>
                            ))}
                          </div>
                        )}

                        {batch.status === "created" && (
                          <div className={styles.uploadFooter}>
                            <span>{readyCount} verified · {records.length} received by server</span>
                            <div className={styles.uploadActions}>
                              <button
                                type="button"
                                className={styles.secondaryButton}
                                disabled={isUploadingThisPatient}
                                onClick={() => void loadBatchUploads(batch).catch((cause) => {
                                  const msg = cause instanceof Error ? cause.message : "Security check status could not be refreshed.";
                                  setError(msg);
                                  setItemErrors((current) => ({ ...current, [item.id]: msg }));
                                })}
                              >
                                Refresh security check
                              </button>
                              <button
                                type="button"
                                className={styles.primaryButton}
                                disabled={isUploadingThisPatient || !files.some((entry) => entry.status === "ready" || entry.status === "failed")}
                                onClick={() => void uploadPatientFiles(item)}
                              >
                                {isUploadingThisPatient ? "Uploading files…" : pendingFileCount > 0 ? "Upload " + pendingFileCount + " selected " + (pendingFileCount === 1 ? "file" : "files") : "Upload selected files"}
                              </button>
                            </div>
                          </div>
                        )}

                        {item.status !== "selected" && (
                          <section className={styles.workflowSection} aria-label={`${item.patient.name} summary workflow`}>
                            <div className={styles.workflowHeading}>
                              <div><p className={styles.eyebrow}>SUMMARY GENERATION & REVIEW</p><h3>{item.patient.name} · Clinical workflow</h3></div>
                              <div className={styles.workflowHeaderActions}>
                                {draft && editable && (
                                  <button
                                    type="button"
                                    className={styles.secondaryButton}
                                    disabled={!!workflowBusy[item.id]}
                                    onClick={() => void runClinicalValidation(item, !validationInfo.isCurrent)}
                                  >
                                    {workflowBusy[item.id] === "validate"
                                      ? "Validating…"
                                      : validationInfo.tone === "unavailable"
                                        ? "Run clinical validation"
                                        : "Recheck clinical validation"}
                                  </button>
                                )}
                                <button type="button" className={styles.secondaryButton} disabled={!!workflowBusy[item.id]} onClick={() => void withWorkflowAction(item.id, "refresh", async () => {
                                  await refreshPatientWorkflow(item);
                                  const refreshed = await requestJson<PatientBatch>(`/v1/batches/${encodeURIComponent(batch.id)}`);
                                  setBatch(refreshed);
                                })}>
                                  {workflowBusy[item.id] === "refresh" ? "Refreshing…" : "Refresh patient status"}
                                </button>
                              </div>
                            </div>
                            {!pipeline && <p className={styles.workflowMessage}>Waiting for the processing worker to report this patient&apos;s status.</p>}
                            {pipeline?.job_status === "queued" && <p className={styles.workflowMessage}>Queued for processing. The background batch worker must be running to start this patient&apos;s pipeline.</p>}
                            {pipeline?.job_status === "running" && <p className={styles.workflowMessage}>AI processing is running for this patient. The other patients continue independently.</p>}
                            {pipeline?.errors?.length ? <ul className={styles.workflowErrors}>{pipeline.errors.map((message, index) => <li key={`${message}-${index}`}>{message}</li>)}</ul> : null}
                            {pipeline?.stage_statuses && (
                              <ol className={styles.pipelineStages} aria-label={`${item.patient.name} AI processing pipeline`}>
                                {PIPELINE_STAGE_LABELS.map(([stage, label]) => {
                                  const status = pipeline.stage_statuses?.[stage] || "waiting";
                                  const completed = stage === "validate"
                                    ? (isApprovedOrFinalized
                                      ? ["valid", "info_only", "warnings", "errors", "critical"].includes(status)
                                      : ["valid", "info_only", "warnings"].includes(status))
                                    : ["success", "valid", "info_only"].includes(status);
                                  const needsReviewFlag = stage === "validate" && !isApprovedOrFinalized && ["errors", "critical"].includes(status);
                                  const failed = ["error", "failed"].includes(status) || (stage !== "validate" && status === "critical");
                                  const optional = stage === "validate" ? false : ["skipped", "not_applicable"].includes(status);
                                  const stageClass = completed ? styles.stageSuccess : failed ? styles.stageFailed : (optional || needsReviewFlag) ? styles.stageOptional : status === "running" ? styles.stageRunning : styles.stageWaiting;
                                  return (
                                    <li key={stage} className={`${styles.pipelineStage} ${stageClass}`}>
                                      <span className={styles.stageMarker} aria-hidden="true">{completed ? "✓" : failed ? "!" : needsReviewFlag ? "·" : optional ? "–" : status === "running" ? "●" : "○"}</span>
                                      <span className={styles.stageCopy}><strong>{label}</strong><small>{pipelineStageLabel(status, stage, isApprovedOrFinalized)}</small></span>
                                    </li>
                                  );
                                })}
                              </ol>
                            )}
                            {draft ? (
                              <>
                                <div className={styles.clinicalValidationBar}>
                                  <div>
                                    <span className={`${styles.validationTone} ${styles[`tone_${validationInfo.tone}`]}`}>{validationInfo.label}</span>
                                    <span>
                                      Draft version {draft.version_number} · Revision {draft.content_revision} · Status: <strong>{draft.summary_status.replace(/_/g, " ")}</strong>
                                      {!validationInfo.isCurrent && validationInfo.tone !== "unavailable" ? " · Draft edited since last validation" : ""}
                                    </span>
                                  </div>
                                  {draft.validation_summary && <p className={styles.validationSummaryText}>{draft.validation_summary}</p>}
                                </div>
                                <ValidationFindingsPanel issues={draft.validation_issues} title="Clinical validation findings" subtitle="Review these findings before approving the patient's summary." />
                                <div className={styles.draftSections}>
                                  {Object.entries(draft.sections).map(([sectionKey, section]) => {
                                    const isEditingSection = activeEdit?.sectionKey === sectionKey;
                                    return (
                                      <article className={styles.draftSection} key={sectionKey}>
                                        <div className={styles.draftSectionHeader}>
                                          <h4>{formatSectionTitle(sectionKey)}</h4>
                                          {editable && !isEditingSection && (
                                            <button
                                              type="button"
                                              className={styles.textButton}
                                              disabled={!!workflowBusy[item.id]}
                                              onClick={() => setUnsavedEditsByItem((current) => ({ ...current, [item.id]: { sectionKey, text: section.text } }))}
                                            >
                                              Edit section
                                            </button>
                                          )}
                                        </div>
                                        {isEditingSection ? (
                                          <>
                                            <textarea
                                              className={styles.sectionEditor}
                                              value={activeEdit.text}
                                              onChange={(event) => setUnsavedEditsByItem((current) => ({ ...current, [item.id]: { sectionKey, text: event.target.value } }))}
                                              aria-label={`Edit ${formatSectionTitle(sectionKey)} for ${item.patient.name}`}
                                            />
                                            <div className={styles.sectionActions}>
                                              <button
                                                type="button"
                                                className={styles.secondaryButton}
                                                onClick={() => setUnsavedEditsByItem((current) => {
                                                  const next = { ...current };
                                                  delete next[item.id];
                                                  return next;
                                                })}
                                              >
                                                Cancel
                                              </button>
                                              <button type="button" className={styles.primaryButton} disabled={!!workflowBusy[item.id]} onClick={() => void savePatientSection(item)}>
                                                {workflowBusy[item.id] === "save" ? "Saving…" : "Save section"}
                                              </button>
                                            </div>
                                          </>
                                        ) : (
                                          <p className={styles.sectionText}>{section.text || "No content generated for this section."}</p>
                                        )}
                                        {section.missing_information?.length > 0 && <p className={styles.evidenceNote}><strong>Missing information:</strong> {section.missing_information.join(" · ")}</p>}
                                        {section.conflicts?.length > 0 && <p className={styles.evidenceNote}><strong>Conflicts:</strong> {section.conflicts.join(" · ")}</p>}
                                        <SourceReferencesDisclosure sourceReferences={section.source_references} />
                                      </article>
                                    );
                                  })}
                                </div>
                                {editable && (
                                  <div className={styles.approvalPanel}>
                                    {editingThisPatient && (
                                      <p className={styles.workflowMessage}>Save or cancel your active section edit before approving.</p>
                                    )}
                                    {approvalStep && (
                                      <p className={styles.workflowMessage} role="status">
                                        {approvalStep === "validating"
                                          ? "Step 1 of 3: Validating clinical summary…"
                                          : approvalStep === "finalizing"
                                            ? "Step 2 of 3: Saving approval…"
                                            : "Step 3 of 3: Generating and storing PDF…"}
                                      </p>
                                    )}
                                    <div className={styles.sectionActions}>
                                      <button
                                        type="button"
                                        className={styles.primaryButton}
                                        disabled={!!workflowBusy[item.id] || editingThisPatient}
                                        onClick={() => void approveAndGeneratePdf(item)}
                                      >
                                        {approvalStep === "validating"
                                          ? "Validating summary…"
                                          : approvalStep === "finalizing"
                                            ? "Saving approval…"
                                            : approvalStep === "generating_pdf"
                                              ? "Generating PDF…"
                                              : "Approve and Generate PDF"}
                                      </button>
                                    </div>
                                  </div>
                                )}
                                {isApprovedOrFinalized && (
                                  <div className={styles.pdfStatusCard}>
                                    <div className={styles.pdfStatusCopy}>
                                      <span className={`${styles.pdfTone} ${styles[`pdf_${pdfInfo.tone}`]}`}>
                                        {pdfInfo.tone === "ready" ? "✓ Approved & PDF ready" : pdfInfo.label}
                                      </span>
                                      {pdfInfo.tone === "failed" && pdfInfo.failureReason && (
                                        <p className={styles.pdfFailureText}>{pdfInfo.failureReason}</p>
                                      )}
                                      {pdfInfo.tone === "generating" && (
                                        <p className={styles.workflowMessage}>Generating PDF and storing it in private storage…</p>
                                      )}
                                    </div>
                                    <div className={styles.pdfActions}>
                                      {pdfInfo.tone === "ready" ? (
                                        <>
                                          <button type="button" className={styles.primaryButton} disabled={!!workflowBusy[item.id]} onClick={() => void withWorkflowAction(item.id, "pdf", () => downloadExistingPatientPdf(item))}>
                                            {workflowBusy[item.id] === "pdf" ? "Preparing download…" : "Download PDF"}
                                          </button>
                                          <Link
                                            href={`/pdf-download/${encodeURIComponent(item.encounter.id)}?draft_version_id=${encodeURIComponent(item.finalized_draft_version_id || draft.draft_version_id)}&batch_id=${encodeURIComponent(batch.id)}&batch_item_id=${encodeURIComponent(item.id)}`}
                                            className={styles.secondaryButton}
                                          >
                                            Open download page
                                          </Link>
                                        </>
                                      ) : (
                                        <button type="button" className={styles.primaryButton} disabled={!!workflowBusy[item.id] || pdfInfo.tone === "generating"} onClick={() => void withWorkflowAction(item.id, "pdf", () => generatePatientPdf(item))}>
                                          {workflowBusy[item.id] === "pdf" || pdfInfo.tone === "generating" ? "Generating PDF…" : pdfInfo.tone === "failed" ? "Retry PDF generation" : "Generate PDF"}
                                        </button>
                                      )}
                                    </div>
                                  </div>
                                )}
                              </>
                            ) : item.status === "completed" ? <p className={styles.workflowMessage}>Processing completed. Loading the persisted draft and validation results…</p> : null}
                          </section>
                        )}
                      </div>
                    )}
                  </section>
                );
              })}
            </div>
            {batch.status === "created" && (
              <div className={styles.startProcessingBar}>
                <div>
                  <strong>{readyPatientsCount} of {batch.items.length} patients ready</strong>
                  <span>{canStartBatch
                    ? "All documents have passed security checks. You can start batch processing."
                    : "Upload at least one document for every patient and wait for each security check to finish."}</span>
                </div>
                <button
                  type="button"
                  className={styles.primaryButton}
                  disabled={!canStartBatch || processing}
                  onClick={() => void startBatchProcessing()}
                >
                  {processing ? "Starting…" : "Start batch processing"} <Icon name="arrow-right" size={17} />
                </button>
              </div>
            )}
            <div style={{ marginBottom: "24px" }} />
          </>
        )}
      </section>
    </main>
  );
}
