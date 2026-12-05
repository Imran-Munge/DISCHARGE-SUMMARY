"use client";

import React, { useCallback, useEffect, useRef, useState, Suspense, lazy } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Icon } from "@/app/lib/Icon";
import { WorkspaceHeader } from "@/app/lib/WorkspaceHeader";
import { ToastProvider, useToast } from "@/app/lib/Toast";
import { createPatientWithOptionalPhoto } from "@/app/lib/patient-photo-flow.js";
import {
  UPLOAD_VALIDATION_MAX_POLLS,
  pendingUploadValidationIds,
  requestUploadScanRetry,
  shouldContinueUploadValidationPolling,
} from "@/app/lib/document-upload-flow.js";
import { createFinishRunner, isReviewablePersistedDraft } from "@/app/lib/create-summary-finish.js";
import { Step1PatientSelection } from "./steps/Step1PatientSelection";
import type {
  Patient,
  Encounter,
  StoredUpload,
  FileKind,
  FileItem,
  AiSummaryResponse,
  PipelineStatus,
  DraftDetails,
  FinishState,
  PdfStatus,
  SummaryGenerationState,
} from "./types";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

class ApiResponseError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "ApiResponseError";
  }
}

type DoctorReviewCheckpoint = {
  encounter_id: string;
  normalized_status: string;
  has_clinical_data: boolean;
  normalization_available: boolean;
  source_references: string[];
  warnings: string[];
  errors: string[];
};

// Lazy load step components for code splitting
const Step2Documents = lazy(() => import("./steps/Step2Documents").then((mod) => ({ default: mod.Step2Documents })));
const Step3SummaryGeneration = lazy(() => import("./steps/Step3SummaryGeneration").then((mod) => ({ default: mod.Step3SummaryGeneration })));
const Step4DoctorApproval = lazy(() => import("./steps/Step4DoctorApproval").then((mod) => ({ default: mod.Step4DoctorApproval })));
const Step5DownloadPDF = lazy(() => import("./steps/Step5DownloadPDF").then((mod) => ({ default: mod.Step5DownloadPDF })));

// Fallback component for lazy loading
function StepLoadingFallback({ stepName }: { stepName: string }) {
  return (
    <div className="summary-panel-body" style={{ padding: "2rem", textAlign: "center" }}>
      <div className="loading-spinner" style={{ margin: "0 auto 1rem" }} />
      <p>Loading {stepName}…</p>
    </div>
  );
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
  if (!response.ok) throw new ApiResponseError(message, response.status);
  return data as T;
}

async function requestJsonOrNullOn404<T>(path: string): Promise<T | null> {
  try {
    return await requestJson<T>(path);
  } catch (error) {
    if (error instanceof ApiResponseError && error.status === 404) return null;
    throw error;
  }
}

function uploadFinishState(uploads: StoredUpload[]): FinishState {
  if (uploads.length > 0 && uploads.every((upload) => upload.processing_eligible)) return "scan_complete";
  if (uploads.some((upload) => upload.status === "rejected")) return "failed";
  if (uploads.length > 0) return "awaiting_scan";
  return "idle";
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function fileContentType(file: File, kind: FileKind): string | null {
  const allowedDocuments = [
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "image/png",
    "image/jpeg",
    "image/tiff",
    "image/webp",
  ];
  const allowedPhotos = ["image/jpeg", "image/png", "image/webp"];
  const allowed = kind === "photo" ? allowedPhotos : allowedDocuments;
  return allowed.includes(file.type) ? file.type : null;
}

async function checksumBase64(file: File): Promise<string> {
  const buffer = await file.arrayBuffer();
  const hashBuffer = await crypto.subtle.digest("SHA-256", buffer);
  return btoa(String.fromCharCode(...new Uint8Array(hashBuffer)));
}

function statusText(
  status: string,
  scanStatus: "clean" | "rejected" | "failed" | null,
  _isPreview: boolean
): string {
  if (status === "rejected") return "Rejected";
  if (status === "clean" || status === "quarantined" || status === "ready") return "Ready";
  if (scanStatus === "clean") return "Scanned ✓";
  if (scanStatus === "rejected") return "Rejected";
  if (scanStatus === "failed") return "Scan failed";
  return "Pending";
}

function processingTimeline(
  storedUploads: StoredUpload[],
  finishState: string,
  aiResponse: AiSummaryResponse | null,
  pdfStatus: string,
  doctorReviewCompleted: boolean,
  canProceedToDoctorReview: boolean,
  pdfReadyForReview: boolean,
  pipelineStatus: PipelineStatus | null
): Array<{ name: string; state: string; detail?: string }> {
  const stages = [
    { name: "Upload Validation", key: "upload_validation" },
    { name: "Text Extraction & OCR", key: "text_extraction" },
    { name: "Clinical Normalization", key: "clinical_normalization" },
    { name: "Draft Generation", key: "draft_generation" },
    { name: "Validation & Quality Check", key: "validation" },
    { name: "Doctor Review", key: "doctor_review" },
    { name: "PDF Generation", key: "pdf_generation" },
  ];

  const getStageState = (key: string) => {
    if (finishState === "idle" || finishState === "awaiting_scan" || finishState === "scan_complete") {
      if (key === "upload_validation") return storedUploads.some((u) => u.status === "rejected") ? "Failed" : storedUploads.length > 0 && storedUploads.every((u) => u.processing_eligible) ? "Completed" : "Waiting";
      return "Waiting";
    }
    if (finishState === "processing_accepted" || finishState === "processing") {
      if (pipelineStatus?.job_status === "queued") {
        return key === "upload_validation" ? "Completed" : "Waiting";
      }
      if (["upload_validation", "text_extraction", "clinical_normalization", "draft_generation", "validation"].includes(key)) return "Processing";
      return "Waiting";
    }
    if (finishState === "completed" || finishState === "review") {
      if (["upload_validation", "text_extraction", "clinical_normalization", "draft_generation", "validation"].includes(key)) return "Completed";
      if (key === "doctor_review") return finishState === "review" ? "Processing" : "Waiting";
      if (key === "pdf_generation") return "Waiting";
    }
    return "Waiting";
  };

  return stages.map((stage) => ({ name: stage.name, state: getStageState(stage.key) }));
}

export function CreateSummaryPageInner() {
  const router = useRouter();
  const { addToast } = useToast();

  const showSuccessToast = useCallback((message: string) => addToast(message, "success"), [addToast]);
  const showErrorToast = useCallback((message: string) => addToast(message, "error"), [addToast]);

  // State
  const [encounter, setEncounter] = useState<Encounter | null>(null);
  const [patients, setPatients] = useState<Patient[]>([]);
  const [loading, setLoading] = useState(true);
  const [patientId, setPatientId] = useState("");
  const [selectedPatient, setSelectedPatient] = useState<Patient | null>(null);
  const [step, setStep] = useState(1);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [patientError, setPatientError] = useState("");

  // New patient form
  const [newPatientOpen, setNewPatientOpen] = useState(false);
  const [adding, setAdding] = useState(false);
  const [newPatientName, setNewPatientName] = useState("");
  const [newPatientPhone, setNewPatientPhone] = useState("");
  const [newPatientEmail, setNewPatientEmail] = useState("");

  // Document upload
  const [documentQueue, setDocumentQueue] = useState<FileItem[]>([]);
  const [storedUploads, setStoredUploads] = useState<StoredUpload[]>([]);
  const [validationTimedOutUploadIds, setValidationTimedOutUploadIds] = useState<string[]>([]);
  const [validationRetryingUploadIds, setValidationRetryingUploadIds] = useState<string[]>([]);
  const [validationRetryErrors, setValidationRetryErrors] = useState<Record<string, string>>({});
  const [validationRefreshError, setValidationRefreshError] = useState("");
  const [validationPollRevision, setValidationPollRevision] = useState(0);
  const validationRetryInFlightRef = useRef(new Set<string>());
  const shownUploadIdsRef = useRef(new Set<string>());
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const replaceInputRef = useRef<HTMLInputElement | null>(null);
  const [replaceTargetId, setReplaceTargetId] = useState<string | null>(null);

  // AI processing
  const [finishState, setFinishState] = useState<"idle" | "awaiting_scan" | "scan_complete" | "processing_accepted" | "processing" | "completed" | "review" | "failed">("idle");
  const [finishError, setFinishError] = useState("");
  const [aiResponse, setAiResponse] = useState<AiSummaryResponse | null>(null);
  const [pdfStatus, setPdfStatus] = useState<"idle" | "generating" | "ready" | "failed">("idle");
  const [pdfUrl, setPdfUrl] = useState<string | null>(null);
  const [pipelineStatus, setPipelineStatus] = useState<PipelineStatus | null>(null);
  const [draftDetails, setDraftDetails] = useState<DraftDetails | null>(null);
  const [summaryGenerationState, setSummaryGenerationState] = useState<"pending" | "in_progress" | "completed" | "failed">("pending");
  const [generationCompleted, setGenerationCompleted] = useState(false);
  const [normalizedStatus, setNormalizedStatus] = useState("empty");
  const [hasClinicalData, setHasClinicalData] = useState(false);
  const [normalizationAvailable, setNormalizationAvailable] = useState(false);
  const [sourceReferences, setSourceReferences] = useState<string[]>([]);
  const [checkpointWarnings, setCheckpointWarnings] = useState<string[]>([]);
  const [checkpointErrors, setCheckpointErrors] = useState<string[]>([]);
  const [lastSaved, setLastSaved] = useState<Date | null>(null);
  const [isSavingDraft, setIsSavingDraft] = useState(false);
  const [isGenerating, setIsGenerating] = useState(false);
  const [editSectionKey, setEditSectionKey] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [isSavingSection, setIsSavingSection] = useState(false);
  const [sectionSaveState, setSectionSaveState] = useState<"idle" | "saving" | "saved" | "failed">("idle");
  const [sectionSaveKey, setSectionSaveKey] = useState<string | null>(null);
  const finishRunnerRef = useRef(createFinishRunner());
  const sectionSaveInFlightRef = useRef(false);
  const finalizationInFlightRef = useRef(false);
  const restoredEncounterIdRef = useRef<string | null>(null);
  const skipNextEncounterLookupForPatientRef = useRef<string | null>(null);
  const queuedFilesRef = useRef<FileItem[]>([]);
  queuedFilesRef.current = documentQueue;

  useEffect(() => () => {
    queuedFilesRef.current.forEach((item) => {
      if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
    });
  }, []);

  // Derived state
  const documents = storedUploads;
  const documentsStepComplete = storedUploads.length > 0 && storedUploads.every((u) => u.processing_eligible) && !storedUploads.some((u) => u.status === "rejected");
  const acceptedDocumentCount = storedUploads.filter((u) => u.processing_eligible).length;
  const canContinueFromDocuments = documentsStepComplete;
  const canStartProcessing = !busy && finishState !== "processing" && finishState !== "processing_accepted" && generationCompleted !== true && storedUploads.length > 0 && storedUploads.every((u) => u.processing_eligible) && !storedUploads.some((u) => u.status === "rejected");
  const processingActive = finishState === "processing" || finishState === "processing_accepted";
  const pdfReadyForReview = pipelineStatus?.can_proceed_to_doctor_review ?? false;

  // Auth listener
  useEffect(() => {
    const redirectToLogin = () => window.location.href = "/login";
    window.addEventListener("summary-auth-required", redirectToLogin);
    return () => window.removeEventListener("summary-auth-required", redirectToLogin);
  }, []);

  // Load patients
  useEffect(() => {
    let cancelled = false;
    async function loadPatients() {
      setLoading(true);
      try {
        const rows = await requestJson<Patient[]>("/v1/patients");
        if (!cancelled) {
          setPatients(rows);
          // Preserve patient-card navigation without a synchronous state update
          // in a separate effect. The functional updates avoid overwriting a
          // patient restored from a draft while the directory request is pending.
          const urlPatientId = new URLSearchParams(window.location.search).get("patient_id");
          const matchingPatient = urlPatientId ? rows.find((patient) => patient.id === urlPatientId) : undefined;
          if (matchingPatient) {
            setPatientId((current) => current || matchingPatient.id);
            setSelectedPatient((current) => current || matchingPatient);
          }
        }
      } catch (error) {
        if (!cancelled) {
          setPatientError(error instanceof Error ? error.message : "Unable to load patients.");
          showErrorToast(error instanceof Error ? error.message : "Unable to load patients.");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void loadPatients();
    return () => { cancelled = true; };
  }, [showErrorToast]);

  useEffect(() => {
    const searchParams = new URLSearchParams(window.location.search);
    const encounterId = searchParams.get("draft_id");
    const requestedDraftVersionId = searchParams.get("draft_version_id");
    if (!encounterId) return;
    const restoredEncounterId = encounterId;

    let cancelled = false;

    async function restoreDraft() {
      try {
        const restoredEncounter = await requestJson<Encounter>(
          `/v1/encounters/${encodeURIComponent(restoredEncounterId)}`
        );
        const [patient, status, uploads] = await Promise.all([
          requestJson<Patient>(`/v1/patients/${encodeURIComponent(restoredEncounter.patient.id)}`),
          requestJson<PipelineStatus>(
            `/v1/encounters/${encodeURIComponent(restoredEncounter.id)}/pipeline-status`
          ),
          requestJson<StoredUpload[]>(
            `/v1/tenants/${encodeURIComponent(restoredEncounter.tenant_id)}/uploads?encounter_id=${encodeURIComponent(restoredEncounter.id)}`
          ),
        ]);
        const pipelineActive = status.job_status === "queued" || status.job_status === "running";
        if (!status.draft_version_id && !pipelineActive) {
          throw new Error(status.job_status === "failed"
            ? "Processing failed for this patient. Review the pipeline status and retry."
            : "No persisted draft version is available.");
        }
        if (requestedDraftVersionId && status.draft_version_id && requestedDraftVersionId !== status.draft_version_id) {
          throw new Error("The saved draft changed after it was listed. Refresh Saved Drafts and review the current version.");
        }
        let draft: DraftDetails | null = null;
        if (status.draft_version_id) {
          const draftQuery = new URLSearchParams({ draft_version_id: status.draft_version_id });
          if (status.execution_id) draftQuery.set("execution_id", status.execution_id);
          draft = await requestJsonOrNullOn404<DraftDetails>(
            `/v1/encounters/${encodeURIComponent(restoredEncounter.id)}/draft?${draftQuery.toString()}`
          );
        }

        if (draft && draft.encounter_id !== restoredEncounter.id) {
          throw new Error("Draft encounter mismatch.");
        }
        if (patient.id !== restoredEncounter.patient.id) {
          throw new Error("Patient encounter mismatch.");
        }

        const sections = draft?.sections || {};
        const hasSections = Object.values(sections).some(
          (section) => typeof section?.text === "string" && section.text.trim().length > 0
        );
        const reviewableDraft = Boolean(
          hasSections && draft && isReviewablePersistedDraft(status, draft, restoredEncounter.id)
        );
        if (!reviewableDraft && !pipelineActive) {
          throw new Error("This encounter does not have a completed, reviewable persisted summary.");
        }

        let checkpoint: DoctorReviewCheckpoint | null = null;
        if (!hasSections && !pipelineActive) {
          try {
            checkpoint = await requestJson<DoctorReviewCheckpoint>(
              `/v1/encounters/${encodeURIComponent(restoredEncounter.id)}/doctor-review/checkpoint`
            );
            if (checkpoint.encounter_id !== restoredEncounter.id) {
              throw new Error("Checkpoint encounter mismatch.");
            }
          } catch (error) {
            if (!(error instanceof ApiResponseError && error.status === 403)) throw error;
          }
        }

        if (cancelled) return;

        restoredEncounterIdRef.current = restoredEncounter.id;
        skipNextEncounterLookupForPatientRef.current = patient.id;
        setEncounter(restoredEncounter);
        setPatientId(patient.id);
        setSelectedPatient(patient);
        setPatients((current) => [
          patient,
          ...current.filter((item) => item.id !== patient.id),
        ]);
        setStoredUploads(uploads);
        setPipelineStatus(status);
        setDraftDetails(draft);
        setEditSectionKey(null);
        setEditText("");
        setSectionSaveState("idle");
        setSectionSaveKey(null);
        setLastSaved(new Date());

        if (checkpoint) {
          setNormalizedStatus(checkpoint.normalized_status || "empty");
          setHasClinicalData(checkpoint.has_clinical_data);
          setNormalizationAvailable(checkpoint.normalization_available);
          setSourceReferences(checkpoint.source_references || []);
          setCheckpointWarnings(checkpoint.warnings || []);
          setCheckpointErrors(checkpoint.errors || []);
        }

        if (hasSections && draft) {
          setAiResponse({
            encounter_id: draft.encounter_id,
            execution_id: draft.execution_id ?? null,
            status: "success",
            draft: {
              sections,
              requires_clinician_review: draft.requires_clinician_review ?? true,
            },
            validation_issues: draft.validation_issues || [],
            validation_can_proceed_to_review: status.validation_can_proceed_to_review ?? true,
            warnings: draft.warnings || [],
            errors: draft.errors || [],
            stage_statuses: status.stage_statuses || {},
            provider_modes: status.provider_modes || {},
            draft_version_id: draft.draft_version_id,
          });
        }

        if (reviewableDraft && !pipelineActive) {
          setFinishState(draft?.summary_status === "draft" ? "completed" : uploadFinishState(uploads));
          setSummaryGenerationState("completed");
          setGenerationCompleted(true);
          setStep(4);
        } else if (pipelineActive) {
          setFinishState("processing");
          setSummaryGenerationState("in_progress");
          setGenerationCompleted(false);
          setStep(3);
        } else if (status.job_status === "failed") {
          setFinishState("failed");
          setFinishError("Processing did not complete. You can retry from this page.");
          setSummaryGenerationState("failed");
          setGenerationCompleted(false);
          setStep(3);
        } else {
          setFinishState(uploadFinishState(uploads));
          setSummaryGenerationState("pending");
          setGenerationCompleted(false);
          setStep(checkpoint?.normalization_available || hasSections ? 3 : 2);
        }
      } catch {
        if (!cancelled) {
          setNotice("This draft could not be restored. It may be unavailable or access may have changed.");
        }
      } finally {
        if (!cancelled) setBusy(false);
      }
    }

    const restoreTimer = window.setTimeout(() => {
      if (cancelled) return;
      setBusy(true);
      void restoreDraft();
    }, 0);
    return () => {
      cancelled = true;
      window.clearTimeout(restoreTimer);
    };
  }, []);

  function selectPatient(id: string) {
    const changed = id !== patientId;
    setPatientId(id);
    setSelectedPatient(patients.find((item) => item.id === id) || null);
    if (changed) {
      setEncounter(null);
      shownUploadIdsRef.current.clear();
      setStoredUploads([]);
    }
  }

  // Load encounter once for each selected patient.
  useEffect(() => {
    if (!patientId) return;
    if (skipNextEncounterLookupForPatientRef.current === patientId) {
      skipNextEncounterLookupForPatientRef.current = null;
      return;
    }
    let cancelled = false;
    // Determine if we're restoring a saved draft (draft_id in URL) or starting fresh
    const searchParams = new URLSearchParams(window.location.search);
    const draftIdFromUrl = searchParams.get("draft_id");

    async function loadEncounter() {
      try {
        // When starting a new session (no draft_id in URL), start completely fresh
        // without loading any old encounter data or draft content
        if (!draftIdFromUrl) {
          if (!cancelled) {
            setEncounter(null);
            shownUploadIdsRef.current.clear();
            setStoredUploads([]);
            setFinishState("idle");
          }
          return;
        }
        // restoring a saved draft — use original logic
        const encounters = await requestJson<Encounter[]>(
          `/v1/patients/${encodeURIComponent(patientId)}/encounters`
        );
        const enc = encounters[0] || null;
        if (!cancelled) {
          setEncounter(enc);
          if (enc) {
            await loadEncounterUploads(enc);
            await restoreExistingEncounterDraft(enc, () => cancelled);
          }
          else { shownUploadIdsRef.current.clear(); setStoredUploads([]); }
        }
      } catch (error) {
        if (!cancelled) {
          const message = error instanceof Error ? error.message : "Unable to load encounter.";
          setNotice(message);
        }
      }
    }
    void loadEncounter();
    return () => { cancelled = true; };
  }, [patientId]);

  // Load uploads for encounter
  async function loadEncounterUploads(enc: Encounter) {
    try {
      const rows = await requestJson<StoredUpload[]>(
        `/v1/tenants/${enc.tenant_id}/uploads?encounter_id=${encodeURIComponent(enc.id)}`
      );
      setStoredUploads(rows);
      setFinishState(uploadFinishState(rows));
      if (rows.some((u) => u.status === "rejected")) {
        setFinishError("A file failed upload validation. Remove it before processing.");
      }
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Unable to load uploads.");
    }
  }

  // Upload completion may precede the asynchronous malware scan. Keep the
  // Documents step's persisted state current until validation reaches a result.
  const scanEncounterId = encounter?.id;
  const scanTenantId = encounter?.tenant_id;
  const uploadedDocumentIds = documentQueue
    .filter((item) => item.kind === "document" && item.state === "uploaded" && item.uploadId)
    .map((item) => item.uploadId as string);
  const trackedValidationUploadIds = [...new Set([
    ...uploadedDocumentIds,
    ...storedUploads
      .filter((upload) => upload.status === "quarantined" && !upload.processing_eligible)
      .map((upload) => upload.upload_id),
  ])].sort();
  const trackedValidationUploadIdsKey = trackedValidationUploadIds.join("\0");
  const hasPendingUploadScan = storedUploads.some((upload) =>
    upload.status === "quarantined" && !upload.processing_eligible
  );
  useEffect(() => {
    if (!scanEncounterId || !scanTenantId || step !== 2) return;
    let cancelled = false;
    let timeout: number | undefined;
    let pollCount = 0;
    let latestRows: StoredUpload[] = [];
    const expectedUploadIds = trackedValidationUploadIdsKey
      ? trackedValidationUploadIdsKey.split("\0")
      : [];
    const refreshPendingScans = async () => {
      pollCount += 1;
      try {
        const rows = await requestJson<StoredUpload[]>(
          `/v1/tenants/${scanTenantId}/uploads?encounter_id=${encodeURIComponent(scanEncounterId)}`
        );
        if (cancelled) return;
        latestRows = rows;
        setStoredUploads(rows);
        setFinishState(uploadFinishState(rows));
        setValidationRefreshError("");
      } catch {
        if (cancelled) return;
        setValidationRefreshError("The latest document validation status could not be loaded from the server.");
      }
      if (!shouldContinueUploadValidationPolling(latestRows, expectedUploadIds, pollCount)) {
        if (pollCount >= UPLOAD_VALIDATION_MAX_POLLS) {
          const timedOutIds = pendingUploadValidationIds(latestRows, expectedUploadIds);
          if (timedOutIds.length > 0) {
            setValidationTimedOutUploadIds((current) => [...new Set([...current, ...timedOutIds])]);
          }
        }
        return;
      }
      if (!cancelled) timeout = window.setTimeout(() => void refreshPendingScans(), 1000);
    };
    if (trackedValidationUploadIdsKey || hasPendingUploadScan) void refreshPendingScans();
    return () => {
      cancelled = true;
      if (timeout !== undefined) window.clearTimeout(timeout);
    };
  }, [scanEncounterId, scanTenantId, step, trackedValidationUploadIdsKey, hasPendingUploadScan, validationPollRevision]);

  async function retryUploadValidation(uploadId: string) {
    const activeEncounter = encounter;
    const upload = storedUploads.find((storedUpload) => storedUpload.upload_id === uploadId);
    if (
      !activeEncounter ||
      !upload ||
      upload.status !== "quarantined" ||
      upload.processing_eligible ||
      validationRetryInFlightRef.current.has(uploadId)
    ) return;

    validationRetryInFlightRef.current.add(uploadId);
    setValidationRetryingUploadIds((current) => [...new Set([...current, uploadId])]);
    setValidationTimedOutUploadIds((current) => current.filter((id) => id !== uploadId));
    setValidationRetryErrors((current) => {
      const next = { ...current };
      delete next[uploadId];
      return next;
    });
    try {
      await requestUploadScanRetry({
        tenantId: activeEncounter.tenant_id,
        uploadId,
        api: requestJson,
      });
      setValidationPollRevision((revision) => revision + 1);
    } catch {
      setValidationRetryErrors((current) => ({
        ...current,
        [uploadId]: "The validation retry request failed. Check the connection and try again.",
      }));
    } finally {
      validationRetryInFlightRef.current.delete(uploadId);
      setValidationRetryingUploadIds((current) => current.filter((id) => id !== uploadId));
    }
  }

  async function restoreExistingEncounterDraft(enc: Encounter, isCancelled: () => boolean) {
    if (enc.summary?.status !== "draft") return false;

    const status = await requestJson<PipelineStatus>(
      `/v1/encounters/${encodeURIComponent(enc.id)}/pipeline-status`
    );
    if (status.job_status !== "completed" || !status.draft_exists || !status.draft_version_id) {
      return false;
    }

    const draftQuery = new URLSearchParams({ draft_version_id: status.draft_version_id });
    if (status.execution_id) draftQuery.set("execution_id", status.execution_id);
    const draft = await requestJson<DraftDetails>(
      `/v1/encounters/${encodeURIComponent(enc.id)}/draft?${draftQuery.toString()}`
    );
    if (!isReviewablePersistedDraft(status, draft, enc.id) || isCancelled()) return false;

    restoredEncounterIdRef.current = enc.id;
    setPipelineStatus(status);
    setDraftDetails(draft);
    setAiResponse({
      encounter_id: draft.encounter_id,
      execution_id: draft.execution_id ?? status.execution_id ?? null,
      status: "success",
      draft: {
        sections: draft.sections || {},
        requires_clinician_review: draft.requires_clinician_review ?? true,
      },
      validation_issues: draft.validation_issues || status.validation_issues || [],
      validation_can_proceed_to_review: status.validation_can_proceed_to_review ?? true,
      warnings: draft.warnings || status.warnings || [],
      errors: draft.errors || [],
      stage_statuses: status.stage_statuses || {},
      provider_modes: status.provider_modes || {},
      draft_version_id: draft.draft_version_id,
    });
    setEditSectionKey(null);
    setEditText("");
    setSectionSaveState("idle");
    setSectionSaveKey(null);
    setFinishState("completed");
    setSummaryGenerationState("completed");
    setGenerationCompleted(true);
    setStep(4);
    return true;
  }

  // Pipeline status polling
  useEffect(() => {
    if (!encounter || !["processing", "processing_accepted", "completed", "review"].includes(finishState)) return;
    let cancelled = false;
    async function pollPipeline() {
      if (!encounter) return;
      await loadPipelineStatus(encounter.id);
    }
    const interval = window.setInterval(pollPipeline, 3000);
    pollPipeline();
    return () => { cancelled = true; window.clearInterval(interval); };
  }, [encounter, finishState]);

  async function loadPipelineStatus(encounterId: string): Promise<PipelineStatus | null> {
    let fetchedStatus: PipelineStatus | null = null;
    try {
      const status = await requestJson<PipelineStatus>(`/v1/encounters/${encounterId}/pipeline-status`);
      fetchedStatus = status;
      setPipelineStatus(status);
      if (status.draft_exists && status.job_status === "completed") {
        if (!status.draft_version_id) throw new Error("Pipeline status did not identify its persisted draft.");
        const draftQuery = new URLSearchParams({ draft_version_id: status.draft_version_id });
        if (status.execution_id) draftQuery.set("execution_id", status.execution_id);
        const draft = await requestJson<DraftDetails>(
          `/v1/encounters/${encounterId}/draft?${draftQuery.toString()}`
        );
        if (!isReviewablePersistedDraft(status, draft, encounterId)) {
          throw new Error("The persisted draft is missing or incomplete.");
        }
        setDraftDetails(draft);
        setAiResponse({
          encounter_id: draft.encounter_id || encounterId,
          execution_id: draft.execution_id ?? status.execution_id ?? null,
          status: "success",
          draft: {
            sections: draft.sections || {},
            requires_clinician_review: draft.requires_clinician_review ?? true,
          },
          validation_issues: draft.validation_issues || status.validation_issues || [],
          validation_can_proceed_to_review: status.validation_can_proceed_to_review ?? true,
          warnings: draft.warnings || status.warnings || [],
          errors: draft.errors || [],
          stage_statuses: status.stage_statuses || {},
          provider_modes: status.provider_modes || {},
          draft_version_id: draft.draft_version_id || status.draft_version_id || undefined,
        });
        setFinishState("completed");
        setSummaryGenerationState("completed");
        setGenerationCompleted(true);
        setStep(4);
      } else if (status.job_status === "failed" || status.overall_status === "error") {
        setFinishState("failed");
        setSummaryGenerationState("failed");
        setFinishError(status.errors?.join(" ") || "AI processing failed.");
      } else if (status.job_status === "queued" || status.job_status === "running") {
        setFinishState("processing");
        setSummaryGenerationState("in_progress");
      }
      return status;
    } catch (error) {
      if (fetchedStatus?.job_status === "completed") {
        setFinishState("failed");
        setSummaryGenerationState("failed");
        setFinishError(error instanceof Error ? error.message : "The persisted draft could not be confirmed.");
      }
      return null;
    }
  }

  // New patient creation
  async function createPatient() {
    if (busy) return;
    setBusy(true);
    setNotice("");
    try {
      const created = await createPatientWithOptionalPhoto<Patient>(
        API,
        { name: newPatientName.trim(), phone: newPatientPhone.trim(), email: newPatientEmail.trim() || null },
        null
      );
      setPatients((current) => [created, ...current]);
      setPatientId(created.id);
      setSelectedPatient(created);
      setEncounter(null);
      shownUploadIdsRef.current.clear();
      setStoredUploads([]);
      setNotice("Patient created successfully.");
      closeAddPatient(true);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not create patient.");
    } finally {
      setBusy(false);
    }
  }

  function closeAddPatient(successful = false) {
    setNotice("");
    setAdding(false);
    setNewPatientName("");
    setNewPatientPhone("");
    setNewPatientEmail("");
  }

  // Continue from patient selection
  async function continueFromPatient() {
    if (!selectedPatient || busy || loading) return;
    if (
      encounter &&
      encounter.id === restoredEncounterIdRef.current &&
      encounter.patient.id === selectedPatient.id
    ) {
      setStep(2);
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      const enc = await requestJson<Encounter>("/v1/encounters", {
        method: "POST",
        body: JSON.stringify({ patient_id: selectedPatient.id }),
      });
      setEncounter(enc);
      setStep(2);
      await loadEncounterUploads(enc);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not create encounter.");
    } finally {
      setBusy(false);
    }
  }

  // Document upload handlers
  async function addFiles(files: FileList | null, kind: FileKind) {
    if (!files || !files.length) return;
    const { createImagePreview, createPdfPreview } = await import("@/app/lib/document-upload-flow.js");
    const queuedKeys = new Set(documentQueue.map((item) => `${item.file.name}\0${item.file.size}\0${item.file.type}\0${item.file.lastModified}`));
    for (const file of Array.from(files)) {
      const contentType = fileContentType(file, kind);
      if (!contentType) {
        showErrorToast(`${file.name}: This file type is not supported.`);
        continue;
      }
      if (kind === "document" && file.size > 20 * 1024 * 1024) {
        showErrorToast(`${file.name}: File exceeds 20 MB limit.`);
        continue;
      }
      if (kind === "photo" && file.size > 5 * 1024 * 1024) {
        showErrorToast(`${file.name}: Photo exceeds 5 MB limit.`);
        continue;
      }
      const fileKey = `${file.name}\0${file.size}\0${file.type}\0${file.lastModified}`;
      if (queuedKeys.has(fileKey)) continue;
      queuedKeys.add(fileKey);
      const previewUrl = createImagePreview(file) || createPdfPreview(file);
      const newItem: FileItem = {
        id: crypto.randomUUID(),
        file,
        kind,
        state: "ready",
        progress: 0,
        previewUrl,
      };
      setDocumentQueue((current) => [...current, newItem]);
    }
  }

  function onDrop(event: React.DragEvent) {
    event.preventDefault();
    addFiles(event.dataTransfer.files, "document");
  }

  function removeQueued(id: string) {
    const removed = documentQueue.find((item) => item.id === id);
    if (removed?.previewUrl) URL.revokeObjectURL(removed.previewUrl);
    setDocumentQueue((current) => current.filter((item) => item.id !== id));
  }

  async function replaceQueued(id: string, file: File | undefined) {
    if (!file) return;
    const contentType = fileContentType(file, "document");
    if (!contentType) { showErrorToast("This file type is not supported."); return; }
    if (file.size > 20 * 1024 * 1024) { showErrorToast("File exceeds 20 MB limit."); return; }
    const previous = documentQueue.find((item) => item.id === id);
    if (previous?.previewUrl) URL.revokeObjectURL(previous.previewUrl);
    const { createImagePreview, createPdfPreview } = await import("@/app/lib/document-upload-flow.js");
    const previewUrl = createImagePreview(file) || createPdfPreview(file);
    setDocumentQueue((current) =>
      current.map((item) =>
        item.id === id ? { ...item, file, state: "ready", progress: 0, error: undefined, previewUrl } : item
      )
    );
  }

  async function uploadFile(item: FileItem) {
    if (!encounter || item.state === "uploading") return;
    const updateQueued = (id: string, patch: Partial<FileItem>) => {
      setDocumentQueue((current) => current.map((i) => (i.id === id ? { ...i, ...patch } : i)));
    };
    updateQueued(item.id, { state: "uploading", progress: 0, error: undefined });
    try {
      const contentType = fileContentType(item.file, item.kind);
      if (!contentType) throw new Error("This file type is not supported by secure upload.");
      const checksum = await checksumBase64(item.file);
      const { uploadDocumentFile } = await import("@/app/lib/document-upload-flow.js");
      await uploadDocumentFile({
        item: { uploadId: item.uploadId, file: item.file, contentType, checksum, apiBase: API },
        tenantId: encounter.tenant_id,
        encounterId: encounter.id,
        api: requestJson,
        onUploadId: (uploadId) => updateQueued(item.id, { uploadId }),
        onProgress: (progress) => updateQueued(item.id, { progress }),
        onUnauthorized: () => window.dispatchEvent(new Event("summary-auth-required")),
      });
      updateQueued(item.id, { state: "uploaded", progress: 100, error: undefined });
      // Show success toast only once per upload ID to prevent duplicates from
      // polling rerenders or concurrent worker races.
      const uid = item.uploadId || item.id;
      if (!shownUploadIdsRef.current.has(uid)) {
        shownUploadIdsRef.current.add(uid);
        showSuccessToast("Document uploaded successfully");
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : "The file was not uploaded.";
      updateQueued(item.id, { state: "failed", error: message });
      setNotice(`${item.file.name}: ${message}`);
    }
  }

  async function uploadQueued(kind: FileKind) {
    if (!encounter || busy) return;
    const activeEncounter = encounter;
    const pending = documentQueue.filter((item) => item.kind === kind && item.state !== "uploading" && item.state !== "uploaded");
    if (!pending.length) return;
    setBusy(true);
    setNotice("");
    try {
      let next = 0;
      const worker = async () => {
        while (next < pending.length) {
          const item = pending[next++];
          await uploadFile(item);
        }
      };
      await Promise.all(Array.from({ length: Math.min(3, pending.length) }, worker));
      try {
        await loadEncounterUploads(activeEncounter);
      } catch {
        setNotice("Uploads finished, but their latest validation status could not be loaded.");
      }
    } finally {
      setBusy(false);
    }
  }

  // AI processing
  async function runAiProcessing() {
    if (!encounter || busy) return;
    if (finishState === "processing_accepted" || finishState === "processing") return;
    if (!pipelineStatus) {
      setBusy(true);
      try {
        const recoveredStatus = await requestJson<PipelineStatus>(
          `/v1/encounters/${encodeURIComponent(encounter.id)}/pipeline-status`
        );
        setPipelineStatus(recoveredStatus);
        if (recoveredStatus.job_status === "queued" || recoveredStatus.job_status === "running") {
          setFinishError("");
          setFinishState("processing");
          setSummaryGenerationState("in_progress");
          setGenerationCompleted(false);
          return;
        }
        if (recoveredStatus.job_status === "completed" && recoveredStatus.draft_exists) {
          try {
            await navigateToPersistedDraft(recoveredStatus);
          } catch (error) {
            setFinishState("failed");
            setSummaryGenerationState("failed");
            setFinishError(error instanceof Error ? error.message : "The persisted draft could not be confirmed.");
          }
          setGenerationCompleted(true);
          return;
        }
      } catch {
        setFinishState("failed");
        setSummaryGenerationState("failed");
        setFinishError("Unable to verify previous processing status. Try again before starting new processing.");
        return;
      } finally {
        setBusy(false);
      }
    }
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

    // Authoritative pre-check against backend upload state
    const allUploads = await requestJson<StoredUpload[]>(
      `/v1/tenants/${encounter.tenant_id}/uploads?encounter_id=${encodeURIComponent(encounter.id)}`
    );
    const failedUpload = allUploads.find((upload) => upload.status === "rejected");
    if (failedUpload) {
      setBusy(true);
      setFinishError(`File "${failedUpload.original_filename || failedUpload.upload_id}" failed upload validation. Remove it before processing.`);
      setFinishState("failed");
      setBusy(false);
      return;
    }
    if (allUploads.length === 0 || !allUploads.every((upload) => upload.processing_eligible)) {
      setStoredUploads(allUploads);
      setFinishError("");
      setFinishState(allUploads.some((upload) => upload.status === "rejected") ? "failed" : "awaiting_scan");
      if (allUploads.some((upload) => upload.status === "rejected")) {
        showErrorToast("A file failed upload validation. Remove it before processing.");
      }
      return;
    }
    setStoredUploads(allUploads);

    setBusy(true);
    setFinishError("");
    setAiResponse(null);
    setFinishState("processing_accepted");
    setSummaryGenerationState("in_progress");
    try {
      const result = await finishRunnerRef.current({
        encounterId: encounter.id,
        save: async () => ({ id: encounter.id }),
        uploadsReady: async () => {
          for (let attempt = 0; attempt < 45; attempt += 1) {
            const rows = await requestJson<StoredUpload[]>(
              `/v1/tenants/${encounter.tenant_id}/uploads?encounter_id=${encodeURIComponent(encounter.id)}`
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
        process: async (id: string) => {
          const response = await requestJson<AiSummaryResponse>(`/v1/encounters/${id}/ai-summary`, { method: "POST" });
          setAiResponse(response);
          return response;
        },
        onState: (state: string) => {
          if (state === "saving" || state === "starting" || state === "completed") return;
          setFinishState(state as FinishState);
        },
      });
      if (result) {
        const persisted = result.result as AiSummaryResponse;
        setAiResponse(persisted);
        const status = await loadPipelineStatus(encounter.id);
        if (!status && persisted.status === "error") {
          setFinishState("failed");
          setSummaryGenerationState("failed");
          setFinishError(persisted.errors?.join(" ") || "AI processing could not be completed.");
        }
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

  async function navigateToPersistedDraft(status: PipelineStatus) {
    if (!encounter || status.job_status !== "completed" || !status.draft_exists || !status.draft_version_id) {
      throw new Error("Processing has not completed with a persisted draft. You can retry from this page.");
    }
    const draftQuery = new URLSearchParams({ draft_version_id: status.draft_version_id });
    if (status.execution_id) draftQuery.set("execution_id", status.execution_id);
    const draft = await requestJson<DraftDetails>(
      `/v1/encounters/${encounter.id}/draft?${draftQuery.toString()}`
    );
    if (!isReviewablePersistedDraft(status, draft, encounter.id)) {
      throw new Error("A valid persisted draft could not be confirmed. You can retry from this page.");
    }
    setDraftDetails(draft);
    setAiResponse({
      encounter_id: draft.encounter_id || encounter.id,
      execution_id: draft.execution_id ?? status.execution_id ?? null,
      status: "success",
      draft: { sections: draft.sections || {}, requires_clinician_review: draft.requires_clinician_review ?? true },
      validation_issues: draft.validation_issues || status.validation_issues || [],
      validation_can_proceed_to_review: status.validation_can_proceed_to_review ?? true,
      warnings: draft.warnings || status.warnings || [],
      errors: draft.errors || [],
      stage_statuses: status.stage_statuses || {},
      provider_modes: status.provider_modes || {},
      draft_version_id: draft.draft_version_id || status.draft_version_id,
    });
    setFinishState("completed");
    setSummaryGenerationState("completed");
    setGenerationCompleted(true);
    setStep(4);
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
    if (!encounter || busy || isSavingDraft) return;
    setIsSavingDraft(true);
    setNotice("");
    try {
      const response = await fetch(`${API}/v1/encounters/${encounter.id}/doctor-review/draft`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (response.status === 401) {
        window.dispatchEvent(new Event("summary-auth-required"));
        setNotice("Your session has expired. Sign in again to continue.");
        return;
      }
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json() as {
        encounter_id: string;
        normalized_status: string;
        has_clinical_data: boolean;
        normalization_available: boolean;
        source_references: string[];
        warnings: string[];
        errors: string[];
      };
      if (data.encounter_id !== encounter.id) throw new Error("Checkpoint response did not match this encounter.");
      setNormalizedStatus(data.normalized_status || "partial");
      setHasClinicalData(data.has_clinical_data || false);
      setNormalizationAvailable(data.normalization_available || false);
      setSourceReferences(data.source_references || []);
      setCheckpointWarnings(data.warnings || []);
      setCheckpointErrors(data.errors || []);
      setLastSaved(new Date());
      setNotice("Draft checkpoint confirmed. Uncommitted section edits are not saved by this action.");
    } catch {
      setNotice("Draft checkpoint could not be confirmed. Check your connection and try again.");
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
        body: JSON.stringify({}),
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
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not start generation.");
      setIsGenerating(false);
    }
  }

  async function editSection(sectionKey: string, text: string) {
    if (busy || sectionSaveInFlightRef.current || !encounter) return;
    const reviewedVersionId = draftDetails?.draft_version_id;
    const expectedRevision = draftDetails?.content_revision;
    if (
      editSectionKey !== sectionKey ||
      !reviewedVersionId ||
      expectedRevision === undefined ||
      aiResponse?.draft_version_id !== reviewedVersionId
    ) {
      setSectionSaveKey(sectionKey);
      setSectionSaveState("failed");
      showErrorToast("The reviewed draft version could not be confirmed. Reload the draft before saving.");
      return;
    }

    sectionSaveInFlightRef.current = true;
    setSectionSaveKey(sectionKey);
    setSectionSaveState("saving");
    setIsSavingSection(true);
    setBusy(true);
    try {
      const updated = await requestJson<{
        encounter_id: string;
        draft_version_id: string;
        content_revision: number;
        section_key: string;
        text: string;
        source_references: string[];
        missing_information: string[];
        conflicts: string[];
      }>(
        `/v1/encounters/${encodeURIComponent(encounter.id)}/draft/sections/${encodeURIComponent(sectionKey)}`,
        {
          method: "PATCH",
          body: JSON.stringify({
            draft_version_id: reviewedVersionId,
            expected_content_revision: expectedRevision,
            text,
          }),
        },
      );
      if (
        updated.encounter_id !== encounter.id ||
        updated.draft_version_id !== reviewedVersionId ||
        updated.content_revision !== expectedRevision + 1 ||
        updated.section_key !== sectionKey
      ) {
        throw new Error("The server did not confirm the requested section update.");
      }
      setDraftDetails((current) => {
        if (!current || current.draft_version_id !== reviewedVersionId) return current;
        const existingSection = current.sections?.[sectionKey];
        return {
          ...current,
          content_revision: updated.content_revision,
          sections: {
            ...current.sections,
            [sectionKey]: {
              ...(existingSection || {}),
              text: updated.text,
              source_references: updated.source_references,
              missing_information: updated.missing_information,
              conflicts: updated.conflicts,
            },
          },
        };
      });
      setAiResponse((current) => {
        if (!current || !current.draft || current.draft_version_id !== reviewedVersionId) return current;
        return {
          ...current,
          draft: {
            ...current.draft,
            sections: {
              ...current.draft.sections,
              [sectionKey]: {
                ...current.draft.sections[sectionKey],
                text: updated.text,
                source_references: updated.source_references,
                missing_information: updated.missing_information,
                conflicts: updated.conflicts,
              },
            },
          },
        };
      });
      setEditSectionKey(null);
      setEditText("");
      setSectionSaveState("saved");
      setLastSaved(new Date());
      showSuccessToast("Section updated successfully");
    } catch (error) {
      setSectionSaveState("failed");
      showErrorToast(error instanceof Error ? error.message : "Section could not be updated.");
    } finally {
      sectionSaveInFlightRef.current = false;
      setIsSavingSection(false);
      setBusy(false);
    }
  }

  function startSectionEdit(sectionKey: string, text: string) {
    setSectionSaveState("idle");
    setSectionSaveKey(null);
    setEditSectionKey(sectionKey);
    setEditText(text);
  }

  async function runPdfGeneration(draftVersionId: string): Promise<boolean> {
    if (!encounter) return false;
    setPdfStatus("generating");
    try {
      const result = await requestJson<{
        encounter_id: string;
        draft_version_id: string;
        status: string;
        generation_date: string | null;
        download_url: string | null;
        failure_reason: string | null;
      }>(
        `/v1/encounters/${encounter.id}/pdf/generate?draft_version_id=${encodeURIComponent(draftVersionId)}`,
        { method: "POST" },
      );
      if (result.encounter_id !== encounter.id || result.draft_version_id !== draftVersionId) {
        throw new Error("The PDF response did not match the finalized draft version.");
      }
      if (result.status === "completed" && result.download_url) {
        setPdfStatus("ready");
        setPdfUrl(result.download_url);
        return true;
      }
      if (result.status === "failed") {
        setPdfStatus("failed");
        showErrorToast(result.failure_reason || "PDF generation failed.");
        return false;
      }
      setPdfStatus("generating");
      setNotice("PDF generation is still in progress. The finalized draft was not redirected to a download yet.");
      return false;
    } catch (error) {
      setPdfStatus("failed");
      showErrorToast(error instanceof Error ? error.message : "PDF generation failed.");
      return false;
    }
  }

  async function generatePDF() {
    const draftVersionId = draftDetails?.draft_version_id;
    if (busy || !encounter || !draftVersionId || aiResponse?.draft_version_id !== draftVersionId) return;
    setBusy(true);
    try {
      const ok = await runPdfGeneration(draftVersionId);
      if (ok) showSuccessToast("PDF generated successfully");
    } finally {
      setBusy(false);
    }
  }

  async function finalizeAndGeneratePdf() {
    if (editSectionKey || isSavingSection || sectionSaveInFlightRef.current) {
      setNotice("Save or cancel the active section edit before finalizing.");
      return;
    }
    if (finalizationInFlightRef.current || busy || !encounter) return;
    const reviewedVersionId = draftDetails?.draft_version_id;
    const expectedRevision = draftDetails?.content_revision;
    if (
      !reviewedVersionId ||
      expectedRevision === undefined ||
      aiResponse?.draft_version_id !== reviewedVersionId
    ) {
      showErrorToast("The reviewed draft version could not be confirmed. Reload the draft before finalizing.");
      return;
    }
    finalizationInFlightRef.current = true;
    setBusy(true);
    try {
      const blockingFindings = (aiResponse.validation_issues || [])
        .filter((issue) => issue.severity === "error" || issue.severity === "critical");
      const needsAcknowledgment = blockingFindings.length > 0;

      const result = await requestJson<{
        id: string;
        draft_version_id: string;
        summary: { status: string } | null;
      }>(
        `/v1/encounters/${encounter.id}/finalize`,
        {
          method: "POST",
          body: JSON.stringify({
            draft_version_id: reviewedVersionId,
            expected_content_revision: expectedRevision,
            acknowledge_unresolved_findings: needsAcknowledgment,
          }),
        },
      );
      if (
        result.id !== encounter.id ||
        result.draft_version_id !== reviewedVersionId ||
        result.summary?.status !== "finalized"
      ) {
        throw new Error("The server did not confirm the requested finalization.");
      }
      setDraftDetails((current) => (current ? { ...current, summary_status: "finalized" } : current));
      const generated = await runPdfGeneration(result.draft_version_id);
      if (generated) {
        showSuccessToast("Draft finalized and PDF generated.");
        const downloadParams = new URLSearchParams({ draft_version_id: result.draft_version_id });
        const batchParams = new URLSearchParams(window.location.search);
        const batchId = batchParams.get("batch_id");
        const batchItemId = batchParams.get("batch_item_id");
        if (batchId && batchItemId) {
          downloadParams.set("batch_id", batchId);
          downloadParams.set("batch_item_id", batchItemId);
        }
        router.push(`/pdf-download/${encounter.id}?${downloadParams.toString()}`);
      } else {
        setNotice("The draft was finalized, but PDF generation was not confirmed. You can retry document generation.");
      }
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "Approval could not be recorded.");
    } finally {
      finalizationInFlightRef.current = false;
      setBusy(false);
    }
  }

  async function downloadPDF() {
    const draftVersionId = draftDetails?.draft_version_id;
    if (!pdfUrl || !encounter || !draftVersionId || aiResponse?.draft_version_id !== draftVersionId) return;
    try {
      const result = await requestJson<{ encounter_id: string; draft_version_id: string; download_url: string; expires_in_seconds: number }>(
        `/v1/encounters/${encounter.id}/pdf/download?draft_version_id=${encodeURIComponent(draftVersionId)}`,
      );
      if (result.encounter_id !== encounter.id || result.draft_version_id !== draftVersionId) {
        throw new Error("The PDF download did not match the finalized draft version.");
      }
      window.location.href = result.download_url;
      showSuccessToast("PDF download started.");
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "PDF download failed.");
    }
  }

  async function downloadWord() {
    const draftVersionId = draftDetails?.draft_version_id;
    if (!encounter || !draftVersionId || aiResponse?.draft_version_id !== draftVersionId) return;
    try {
      const result = await requestJson<{
        encounter_id: string;
        draft_version_id: string;
        download_url: string;
        expires_in_seconds: number;
      }>(
        `/v1/encounters/${encounter.id}/word/download?draft_version_id=${encodeURIComponent(draftVersionId)}`
      );
      if (result.encounter_id !== encounter.id || result.draft_version_id !== draftVersionId) {
        throw new Error("The Word download did not match the finalized draft version.");
      }
      window.location.href = result.download_url;
      showSuccessToast("Word download started.");
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "Word download failed.");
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
                <small>{lastSaved ? `Server state confirmed ${lastSaved.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : "Server state not confirmed yet"}</small>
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
              <React.Fragment key={label}>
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
              </React.Fragment>
            ))}
          </nav>

          {/* Main content panel */}
          <div className="create-summary-workspace-grid">
          <section className="summary-panel">
            <Suspense fallback={<StepLoadingFallback stepName={steps[step - 1]} />}>
              {step === 1 && (
                <Step1PatientSelection
                  patientId={patientId}
                  setPatientId={selectPatient}
                  selectedPatient={selectedPatient}
                  encounter={encounter}
                  step={step}
                  setStep={setStep}
                  busy={busy}
                  loading={loading}
                  patients={patients}
                  newPatientOpen={newPatientOpen}
                  setNewPatientOpen={setNewPatientOpen}
                  newPatientName={newPatientName}
                  setNewPatientName={setNewPatientName}
                  newPatientPhone={newPatientPhone}
                  setNewPatientPhone={setNewPatientPhone}
                  newPatientEmail={newPatientEmail}
                  setNewPatientEmail={setNewPatientEmail}
                  createPatient={createPatient}
                  continueFromPatient={continueFromPatient}
                  notice={notice}
                  setNotice={setNotice}
                />
              )}
              {step === 2 && (
                <Step2Documents
                  encounter={encounter}
                  step={step}
                  setStep={setStep}
                  busy={busy}
                  addFiles={addFiles}
                  removeQueued={removeQueued}
                  replaceQueued={replaceQueued}
                  documentQueue={documentQueue}
                  storedUploads={storedUploads}
                  uploadQueued={uploadQueued}
                  canContinueFromDocuments={canContinueFromDocuments}
                  documents={documents}
                  validationTimedOutUploadIds={validationTimedOutUploadIds}
                  validationRetryingUploadIds={validationRetryingUploadIds}
                  validationRetryErrors={validationRetryErrors}
                  validationRefreshError={validationRefreshError}
                  onRetryValidation={retryUploadValidation}
                  onDrop={onDrop}
                  fileInputRef={fileInputRef}
                  replaceInputRef={replaceInputRef}
                  replaceTargetId={replaceTargetId}
                  setReplaceTargetId={setReplaceTargetId}
                  notice={notice}
                />
              )}
              {step === 3 && (
                <Step3SummaryGeneration
                  encounter={encounter}
                  step={step}
                  setStep={setStep}
                  busy={busy}
                  storedUploads={storedUploads}
                  setStoredUploads={setStoredUploads}
                  finishState={finishState}
                  setFinishState={setFinishState}
                  finishError={finishError}
                  setFinishError={setFinishError}
                  aiResponse={aiResponse}
                  setAiResponse={setAiResponse}
                  pdfStatus={pdfStatus}
                  setPdfStatus={setPdfStatus}
                  pdfUrl={pdfUrl}
                  setPdfUrl={setPdfUrl}
                  pipelineStatus={pipelineStatus}
                  setPipelineStatus={setPipelineStatus}
                  draftDetails={draftDetails}
                  setDraftDetails={setDraftDetails}
                  summaryGenerationState={summaryGenerationState}
                  setSummaryGenerationState={setSummaryGenerationState}
                  generationCompleted={generationCompleted}
                  setGenerationCompleted={setGenerationCompleted}
                  normalizedStatus={normalizedStatus}
                  setNormalizedStatus={setNormalizedStatus}
                  hasClinicalData={hasClinicalData}
                  setHasClinicalData={setHasClinicalData}
                  normalizationAvailable={normalizationAvailable}
                  setNormalizationAvailable={setNormalizationAvailable}
                  sourceReferences={sourceReferences}
                  setSourceReferences={setSourceReferences}
                  checkpointWarnings={checkpointWarnings}
                  setCheckpointWarnings={setCheckpointWarnings}
                  checkpointErrors={checkpointErrors}
                  setCheckpointErrors={setCheckpointErrors}
                  lastSaved={lastSaved}
                  setLastSaved={setLastSaved}
                  isSavingDraft={isSavingDraft}
                  setIsSavingDraft={setIsSavingDraft}
                  isGenerating={isGenerating}
                  setIsGenerating={setIsGenerating}
                  canStartProcessing={canStartProcessing}
                  processingActive={processingActive}
                  pdfReadyForReview={pdfReadyForReview}
                  notice={notice}
                  setNotice={setNotice}
                  runAiProcessing={runAiProcessing}
                  saveDraft={saveDraft}
                  continueGenerating={continueGenerating}
                  finalizeAndGeneratePdf={finalizeAndGeneratePdf}
                  loadPipelineStatus={loadPipelineStatus}
                  processingTimeline={processingTimeline}
                />
              )}
              {step === 4 && (
                <Step4DoctorApproval
                  encounter={encounter}
                  step={step}
                  setStep={setStep}
                  busy={busy}
                  aiResponse={aiResponse}
                  draftDetails={draftDetails}
                  setDraftDetails={setDraftDetails}
                  editSectionKey={editSectionKey}
                  setEditSectionKey={setEditSectionKey}
                  editText={editText}
                  setEditText={setEditText}
                  isSavingSection={isSavingSection}
                  sectionSaveState={sectionSaveState}
                  sectionSaveKey={sectionSaveKey}
                  startSectionEdit={startSectionEdit}
                  notice={notice}
                  setNotice={setNotice}
                  saveDraft={saveDraft}
                  isSavingDraft={isSavingDraft}
                  editSection={editSection}
                  finalizeAndGeneratePdf={finalizeAndGeneratePdf}
                />
              )}
              {step === 5 && (
                <Step5DownloadPDF
                  encounter={encounter}
                  step={step}
                  setStep={setStep}
                  busy={busy}
                  pipelineStatus={pipelineStatus}
                  pdfStatus={pdfStatus}
                  setPdfStatus={setPdfStatus}
                  pdfUrl={pdfUrl}
                  setPdfUrl={setPdfUrl}
                  aiResponse={aiResponse?.draft_version_id ? { draft_version_id: aiResponse.draft_version_id } : null}
                  runPdfGeneration={runPdfGeneration}
                  downloadPDF={downloadPDF}
                  downloadWord={downloadWord}
                />
              )}
            </Suspense>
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
