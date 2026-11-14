"use client";

import { DragEvent, FormEvent, Fragment, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";
import { ToastProvider, useToast } from "../lib/Toast";
import { createImagePreview, createPdfPreview, ensureDocumentCanBeReplaced, removeDocumentSelection, replaceDocumentSelection, revokeDocumentPreview, uploadDocumentFile } from "../lib/document-upload-flow";
import { createFinishRunner, processingTimeline } from "../lib/create-summary-finish";
import { authApi } from "../lib/auth-api";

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

type FileKind = "document" | "audio";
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
  draft_status: "draft" | "in_review" | "approved" | "superseded" | null;
  can_proceed_to_doctor_review: boolean;
  doctor_review_completed: boolean;
  pdf_eligible: boolean;
};

type DraftDetails = {
  encounter_id: string;
  summary_status: string;
  version_number: number;
  sections: Record<string, DraftSection>;
  validation_issues: ValidationIssue[];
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
const AUDIO_TYPES: Record<string, string> = {
  mp3: "audio/mpeg",
  wav: "audio/wav",
  m4a: "audio/mp4",
  mp4: "audio/mp4",
  webm: "audio/webm",
  ogg: "audio/ogg",
};

function fileContentType(file: File, kind: FileKind): string | null {
  const allowed = kind === "document" ? DOCUMENT_TYPES : AUDIO_TYPES;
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


function statusText(status: StoredUpload["status"]): string {
  if (status === "ready") return "Ready for processing";
  if (status === "clean") return "Available";
  if (status === "quarantined") return "Ready for processing";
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

function CreateSummaryPageInner() {
  const router = useRouter();
  const { addToast } = useToast();
  const [patients, setPatients] = useState<Patient[]>([]);
  const [, setDrafts] = useState<Encounter[]>([]);
  const [patientId, setPatientId] = useState("");
  const [encounter, setEncounter] = useState<Encounter | null>(null);
  const [storedUploads, setStoredUploads] = useState<StoredUpload[]>([]);
  const [queuedFiles, setQueuedFiles] = useState<QueuedFile[]>([]);
  const [notes, setNotes] = useState("");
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
  const [recording, setRecording] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [normalizedStatus, setNormalizedStatus] = useState("empty");
  const [hasClinicalData, setHasClinicalData] = useState(false);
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
            setSourceReferences(data.source_references || []);
            setCheckpointWarnings(data.warnings || []);
            setCheckpointErrors(data.errors || []);
          }
        } catch {
          if (!cancelled) {
            setCheckpointErrors(["Unable to load checkpoint data"]);
            setNormalizedStatus("empty");
            setHasClinicalData(false);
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
  const documentSelectionLockRef = useRef(false);
  const audioInputRef = useRef<HTMLInputElement>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const recordingChunks = useRef<Blob[]>([]);
  const audioElementsRef = useRef<Map<string, HTMLAudioElement>>(new Map());
  const [playingAudioId, setPlayingAudioId] = useState<string | null>(null);

  const showSuccessToast = (message: string) => addToast(message, "success");
  const showErrorToast = (message: string) => addToast(message, "error");

  // Audio deletion confirmation state
  const [confirmAudioId, setConfirmAudioId] = useState<string | null>(null);
  const [confirmAudioType, setConfirmAudioType] = useState<"queued" | "uploaded" | null>(null);
  const [deletingAudioId, setDeletingAudioId] = useState<string | null>(null);

  // Draft editing state
  const [draftDetails, setDraftDetails] = useState<DraftDetails | null>(null);
  const [editSectionKey, setEditSectionKey] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [confirmDecision, setConfirmDecision] = useState<"approve" | "reject" | "request_changes" | null>(null);
  const [pdfStatus, setPdfStatus] = useState<"idle" | "generating" | "ready" | "failed">("idle");
  const [pdfUrl, setPdfUrl] = useState<string | null>(null);
  const [finishState, setFinishState] = useState<"idle" | "awaiting_scan" | "scan_complete" | "saving" | "starting" | "processing_accepted" | "processing" | "completed" | "failed" | "review">("idle");
  const [aiResponse, setAiResponse] = useState<AiSummaryResponse | null>(null);
  const [pipelineStatus, setPipelineStatus] = useState<PipelineStatus | null>(null);
  const [pipelineLoading, setPipelineLoading] = useState(false);
  const [finishError, setFinishError] = useState("");
  const [executionId, setExecutionId] = useState<string | null>(null);
  const [currentUser, setCurrentUser] = useState<{ memberships: { tenant_id: string; tenant_name: string; role: string }[] } | null>(null);
  const finishRunnerRef = useRef(createFinishRunner());
  const pipelineRequestRef = useRef(0);

  function openConfirmRemoveAudio(id: string, type: "queued" | "uploaded") {
    if (busy) return;
    setConfirmAudioId(id);
    setConfirmAudioType(type);
  }

  function closeConfirmRemoveAudio() {
    if (deletingAudioId) return;
    setConfirmAudioId(null);
    setConfirmAudioType(null);
  }

  async function confirmRemoveAudio() {
    if (!confirmAudioId || !confirmAudioType || deletingAudioId || !encounter) return;
    setDeletingAudioId(confirmAudioId);
    try {
      if (confirmAudioType === "queued") {
        const item = queuedFilesRef.current.find((queued) => queued.id === confirmAudioId);
        if (item) {
          await deleteQueuedReservation(item);
          discardQueuedLocally(confirmAudioId);
          showSuccessToast("Audio recording removed successfully");
        }
      } else {
        await requestNoContent(`/v1/tenants/${encounter.tenant_id}/uploads/${confirmAudioId}`, { method: "DELETE" });
        if (playingAudioId === confirmAudioId) setPlayingAudioId(null);
        const audioEl = audioElementsRef.current.get(confirmAudioId);
        if (audioEl) {
          audioEl.pause();
          audioEl.src = "";
          audioElementsRef.current.delete(confirmAudioId);
        }
        setStoredUploads((current) => current.filter((upload) => upload.upload_id !== confirmAudioId));
        showSuccessToast("Audio recording removed successfully");
      }
      closeConfirmRemoveAudio();
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : "Audio could not be removed.");
    } finally {
      setDeletingAudioId(null);
    }
  }

  async function loadDraftDetails(forExecutionId?: string | null) {
    if (!encounter) return;
    try {
      const executionQuery = forExecutionId ? `?execution_id=${encodeURIComponent(forExecutionId)}` : "";
      const data = await requestJson<DraftDetails>('/v1/encounters/' + encounter.id + '/draft' + executionQuery);
      setDraftDetails(data);
      if (data.sections) {
        const clinicalNotes = Object.values(data.sections)
          .map((s) => s.text)
          .filter(Boolean)
          .join('\n\n');
        if (clinicalNotes.trim()) setNotes(clinicalNotes);
      }
    } catch (error) {
      // Silently handle 404 or missing draft without triggering a full page crash/overlay
      const err = error as Error & { status?: number };
      if (err.status === 404) {
        setDraftDetails(null);
      } else {
        console.error('Failed to load draft details:', error);
      }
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
      if (data.draft_exists) {
        // Only set finished/completed and fetch draft details if draft_exists is true
        setFinishState("completed");
        if (!aiResponse) {
          void loadDraftDetails();
        }
      } else if (data.job_status === "queued" || data.job_status === "running") {
        setFinishState("processing");
      } else if (data.job_status === "failed" || data.overall_status === "error") {
        setFinishState("failed");
        setFinishError(data.errors.length > 0 ? data.errors.join(" ") : "AI processing failed.");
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

  async function generatePDF() {
    if (busy || !encounter) return;
    setBusy(true);
    setPdfStatus('generating');
    try {
      const result = await requestJson<{ encounter_id: string; status: string; generation_date: string | null; download_url: string | null; failure_reason: string | null }>(
        '/v1/encounters/' + encounter.id + '/pdf/generate',
        { method: 'POST' },
      );
      if (result.status === 'completed' && result.download_url) {
        setPdfStatus('ready');
        setPdfUrl(result.download_url);
        showSuccessToast('PDF generated successfully');
      } else if (result.status === 'failed') {
        setPdfStatus('failed');
        showErrorToast(result.failure_reason || 'PDF generation failed.');
      } else {
        setPdfStatus('idle');
        showSuccessToast('PDF generation started.');
      }
    } catch (error) {
      setPdfStatus('failed');
      showErrorToast(error instanceof Error ? error.message : 'PDF generation failed.');
    } finally {
      setBusy(false);
    }
  }

  async function downloadPDF() {
    if (!pdfUrl || !encounter) return;
    try {
      const result = await requestJson<{ download_url: string; expires_in_seconds: number }>(
        '/v1/encounters/' + encounter.id + '/pdf/download',
      );
      window.location.href = result.download_url;
      showSuccessToast('PDF download started.');
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : 'PDF download failed.');
    }
  }

  async function decideReview(decision: 'approve' | 'reject' | 'request_changes') {
    if (!encounter || busy) return;
    setBusy(true);
    try {
      const apiDecision = decision === 'approve' ? 'approved' : decision === 'reject' ? 'rejected' : 'requested_changes';
      await requestNoContent('/v1/encounters/' + encounter.id + '/doctor-review', {
        method: 'PATCH',
        body: JSON.stringify({ decision: apiDecision }),
      });
      setDraftDetails((current) => {
        if (!current) return current;
        return { ...current, summary_status: decision === 'reject' ? 'rejected' : decision === 'approve' ? 'approved' : 'draft' };
      });
      setConfirmDecision(null);
      showSuccessToast('Summary ' + decision + ' successfully');
    } catch (error) {
      showErrorToast(error instanceof Error ? error.message : 'Review decision could not be recorded.');
    } finally {
      setBusy(false);
    }
  }

  const selectedPatient = patients.find((patient) => patient.id === patientId) || null;
const documents = storedUploads.filter((upload) => !upload.content_type.startsWith("audio/"));
const audioUploads = storedUploads.filter((upload) => upload.content_type.startsWith("audio/"));
const acceptedDocumentCount = documents.filter((upload) => upload.processing_eligible).length;
const documentQueue = queuedFiles.filter((item) => item.kind === "document");
const audioQueue = queuedFiles.filter((item) => item.kind === "audio");
const hasUnuploadedDocuments = documentQueue.some((item) => item.state !== "uploaded");
const canContinueFromDocuments = acceptedDocumentCount > 0 && !busy && !hasUnuploadedDocuments;
const isDoctor = currentUser?.memberships.some((m) => m.role === "doctor") ?? false;

const uploadsAllClean = storedUploads.length > 0 && storedUploads.every((upload) => upload.processing_eligible);
const hasFailedUpload = storedUploads.some((upload) => upload.status === "rejected");
const documentsStepComplete = acceptedDocumentCount > 0 && !hasUnuploadedDocuments && !hasFailedUpload;
const canStartProcessing = uploadsAllClean && !hasFailedUpload && !busy;
const processingActive =
  finishState === "processing_accepted" || finishState === "processing" || finishState === "saving" || finishState === "starting";
const canDoctorReview =
  finishState === "completed" &&
  Boolean(aiResponse?.draft) &&
  Boolean(pipelineStatus?.can_proceed_to_doctor_review ?? aiResponse?.draft);
const pdfReadyForReview =
  Boolean(draftDetails?.summary_status === "approved" || pipelineStatus?.pdf_eligible);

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
  async function loadCurrentUser() {
    try {
      const user = await authApi.me();
      if (!cancelled) setCurrentUser(user);
    } catch {
      // Non-fatal: role-based gating will simply hide doctor actions.
    }
  }
  void loadCurrentUser();
  return () => { cancelled = true; };
}, []);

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
        setNotes(requestedDraft.summary?.clinical_notes || "");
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
      setNotes(current.summary?.clinical_notes || "");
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
  if (!fileList) return;    const incoming = Array.from(fileList);
  if (kind === "document") {
    const candidate = incoming[0];
    if (incoming.length > 1) setNotice("Choose one document at a time. The first selected file will be used.");
    if (!candidate) return;
    if (!fileContentType(candidate, kind)) {
      setNotice(`${candidate.name}: unsupported document type.`);
      return;
    }
    if (candidate.size === 0) {
      setNotice(`${candidate.name}: empty files cannot be uploaded.`);
      return;
    }
    void selectDocument(candidate);
    return;
  }
  const errors: string[] = [];
  incoming.forEach((file) => {
    if (!fileContentType(file, kind)) {
      errors.push(`${file.name}: unsupported audio type.`);
    } else if (file.size === 0) {
      errors.push(`${file.name}: empty files cannot be uploaded.`);
    } else {
      const id = crypto.randomUUID();
      const previewUrl = createAudioPreview(file);
      setQueuedFiles((current) => [...current, { id, file, kind, state: "ready", progress: 0, previewUrl }]);
    }
  });
  setNotice(errors.join(" "));
}

function createAudioPreview(file: File): string {
  return URL.createObjectURL(file);
}

function revokeAudioPreview(item: { previewUrl?: string } | null | undefined) {
  if (item?.previewUrl) URL.revokeObjectURL(item.previewUrl);
}

function discardQueuedLocally(id: string) {
  const item = queuedFilesRef.current.find((queued) => queued.id === id);
  if (item?.kind === "audio") {
    revokeAudioPreview(item);
    // Clean up audio element if exists
    const audioEl = audioElementsRef.current.get(id);
    if (audioEl) {
      audioEl.pause();
      audioEl.src = "";
      audioElementsRef.current.delete(id);
    }
  } else {
    revokeDocumentPreview(item || {});
  }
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
  // Clean up any remaining audio elements
  audioElementsRef.current.forEach((audioEl) => {
    audioEl.pause();
    audioEl.src = "";
  });
  audioElementsRef.current.clear();
}

async function selectDocument(file: File) {
  const current = queuedFilesRef.current.find((item) => item.kind === "document");
  if (documentSelectionLockRef.current || busy || current?.state === "uploading") {
    setNotice("Wait for the current document upload to finish before replacing it.");
    return;
  }
  documentSelectionLockRef.current = true;
  setBusy(true);
  try {
    await ensureDocumentCanBeReplaced(current, (uploadId) => requestNoContent(`/v1/tenants/${encounter?.tenant_id}/uploads/${uploadId}`, { method: "DELETE" }));
    if (current) discardQueuedLocally(current.id);
    const selected: QueuedFile = {
      id: crypto.randomUUID(), file, kind: "document", state: "ready", progress: 0,
      previewUrl: createPdfPreview(file) || createImagePreview(file),
    };
    setQueuedFiles((rows) => replaceDocumentSelection(rows, selected));
    setNotice("");
  } catch (error) {
    setNotice(error instanceof Error ? error.message : "The previous upload could not be replaced.");
  } finally {
    documentSelectionLockRef.current = false;
    setBusy(false);
  }
}

function replaceQueued(_id: string, file: File | undefined) {
  if (!file) return;
  if (!fileContentType(file, "document") || file.size === 0) {
    setNotice(`${file.name}: choose a non-empty PDF, DOCX, or XLSX file.`);
    return;
  }
  void selectDocument(file);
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
    if (item.kind === "document") {
      updateQueued(item.id, { state: "uploaded", progress: 100, error: undefined });
      showSuccessToast("Document uploaded successfully");
    } else {
      discardQueuedLocally(item.id);
      showSuccessToast("Audio uploaded successfully");
    }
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

function getAudioElement(id: string, src: string): HTMLAudioElement {
  let audioEl = audioElementsRef.current.get(id);
  if (!audioEl) {
    audioEl = new Audio(src);
    audioEl.preload = "metadata";
    audioElementsRef.current.set(id, audioEl);
  }
  return audioEl;
}

function handleAudioPlay(itemId: string, src: string) {
  const audioEl = getAudioElement(itemId, src);
  if (audioEl.paused) {
    // Pause any currently playing audio
    audioElementsRef.current.forEach((el, id) => {
      if (id !== itemId && !el.paused) {
        el.pause();
      }
    });
    // Set up event listeners once
    if (!audioEl.dataset.listenersAdded) {
      audioEl.addEventListener("ended", () => handleAudioEnded(itemId));
      audioEl.addEventListener("error", () => handleAudioError(itemId));
      audioEl.dataset.listenersAdded = "true";
    }
    audioEl.play().catch((error) => {
      setNotice(`Unable to play audio: ${error.message}`);
      setPlayingAudioId(null);
    });
    setPlayingAudioId(itemId);
  } else {
    audioEl.pause();
    setPlayingAudioId(null);
  }
}

function handleAudioEnded(itemId: string) {
  const audioEl = audioElementsRef.current.get(itemId);
  if (audioEl) {
    audioEl.currentTime = 0;
  }
  setPlayingAudioId(null);
}

function handleAudioError(itemId: string) {
  const audioEl = audioElementsRef.current.get(itemId);
  if (audioEl) {
    audioEl.src = "";
  }
  audioElementsRef.current.delete(itemId);
  setNotice("Audio playback failed. The file may be unavailable.");
  setPlayingAudioId(null);
}

// Clean up audio elements on unmount
useEffect(() => {
  return () => {
    audioElementsRef.current.forEach((audioEl) => {
      audioEl.pause();
      audioEl.src = "";
    });
    audioElementsRef.current.clear();
  };
}, []);

async function startRecording() {
  setNotice("");
  try {
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      throw new Error("Audio recording is not supported by this browser. You can upload an audio file instead.");
    }
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const preferredType = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"]
      .find((type) => MediaRecorder.isTypeSupported(type));
    const recorder = preferredType
      ? new MediaRecorder(stream, { mimeType: preferredType })
      : new MediaRecorder(stream);
    streamRef.current = stream;
    recordingChunks.current = [];
    recorder.ondataavailable = (event) => { if (event.data.size) recordingChunks.current.push(event.data); };
    recorder.onstop = () => {
      const recordedType = recorder.mimeType || preferredType || "audio/webm";
      const mimeType = recordedType.startsWith("audio/mp4") ? "audio/mp4" : "audio/webm";
      const extension = mimeType === "audio/mp4" ? "m4a" : "webm";
      const blob = new Blob(recordingChunks.current, { type: mimeType });
      const file = new File([blob], `voice-note-${new Date().toISOString().replaceAll(":", "-")}.${extension}`, { type: mimeType });
      if (file.size) {
        const previewUrl = createAudioPreview(file);
        setQueuedFiles((current) => [...current, { id: crypto.randomUUID(), file, kind: "audio", state: "ready", progress: 0, previewUrl }]);
      } else {
        setNotice("The recording was empty and was not added.");
      }
      streamRef.current?.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
      setRecording(false);
    };
    recorderRef.current = recorder;
    recorder.start();
    setRecording(true);
  } catch (error) {
    setNotice(error instanceof Error ? error.message : "Microphone access was not available.");
  }
}

function stopRecording() {
  if (recorderRef.current?.state === "recording") recorderRef.current.stop();
}

async function saveNotesAndReview() {
  if (!encounter || busy) return;
  if (audioQueue.length) {
    setNotice("Upload or remove the queued audio files before continuing. Audio itself is optional.");
    return;
  }
  setBusy(true);
  setNotice("");
  try {
    const updated = await requestJson<Encounter>(`/v1/encounters/${encounter.id}`, {
      method: "PATCH",
      body: JSON.stringify({ clinical_notes: notes.trim() || null }),
    });
    setEncounter(updated);
    setDrafts((rows) => rows.map((row) => row.id === updated.id ? updated : row));
    await loadEncounterUploads(updated);
    setStep(4);
  } catch (error) {
    setNotice(error instanceof Error ? error.message : "Notes could not be saved.");
  } finally {
    setBusy(false);
  }
}

async function runAiProcessing() {
  if (!encounter || busy) return;
  if (finishState === "processing_accepted" || finishState === "processing") return;
  if (pipelineStatus?.draft_exists && pipelineStatus.job_status === "completed") {
    // A draft already exists from a previous run; restore instead of reprocessing.
    setFinishError("");
    setFinishState("completed");
    await loadDraftDetails();
    showSuccessToast("Existing draft restored. A clinician must review it before approval.");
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
  setExecutionId(null);
  // Tell the UI the backend has accepted the start request before the
  // synchronous POST blocks, so stages no longer stay "Waiting".
  setFinishState("processing_accepted");
  try {
    const result = await finishRunnerRef.current({
      encounterId: encounter.id,
      save: async () => {
        const updated = await requestJson<Encounter>(`/v1/encounters/${encounter.id}`, {
          method: "PATCH",
          body: JSON.stringify({ clinical_notes: notes.trim() || null }),
        });
        setEncounter(updated);
        setDrafts((rows) => rows.map((row) => row.id === updated.id ? updated : row));
        return { id: updated.id };
      },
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
        if (response.execution_id) setExecutionId(response.execution_id);
        return response;
      },
      onState: (state) => {
        // The page owns "processing_accepted". The runner drives
        // "processing" while the synchronous POST is in flight and
        // "completed" once the persisted draft is confirmed.
        if (state === "saving" || state === "starting") return;
        setFinishState(state);
      },
    });
    if (result) {
      const persisted = result.result as AiSummaryResponse;
      setAiResponse(persisted);
      if (persisted.execution_id) {
        setExecutionId(persisted.execution_id);
      }
      // Poll the authoritative pipeline status until the job reaches a
      // terminal state so the UI (and any backend error messages) reflect
      // the real result of the synchronous POST.
      const terminalStatus = await awaitTerminalPipelineStatus(encounter.id);
      if (terminalStatus?.job_status === "failed" || terminalStatus?.overall_status === "error") {
        // loadPipelineStatus already surfaced the backend error details.
        showErrorToast(finishError || "AI processing failed.");
      } else {
        setFinishState("completed");
        await loadDraftDetails(persisted.execution_id);
        showSuccessToast("AI draft generated. A clinician must review it before approval.");
      }
    }
  } catch (error) {
    const err = (error instanceof Error ? error : new Error(String(error))) as Error & { status?: number };
    if (err.status === 409) {
      setFinishState("failed");
      setFinishError("This summary has already been approved and cannot be regenerated.");
      showErrorToast("This summary has already been approved and cannot be regenerated.");
    } else {
      setFinishState("failed");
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

async function markComplete() {
  if (!encounter || busy || finishState !== "completed" || !aiResponse?.draft) return;
  setBusy(true);
  try {
    const updated = await requestJson<Encounter>(`/v1/encounters/${encounter.id}/doctor-review`, { method: "POST" });
    setEncounter(updated);
    setFinishState("review");
    showSuccessToast("Summary sent for clinician review.");
    void router.push(`/review/${encounter.id}${executionId ? `?execution_id=${encodeURIComponent(executionId)}` : ""}`);
  } catch (error) {
    showErrorToast(error instanceof Error ? error.message : "The summary could not be sent for review.");
  } finally {
    setBusy(false);
  }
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
    setSourceReferences(data.source_references || []);
    setCheckpointWarnings(data.warnings || []);
    setCheckpointErrors(data.errors || []);
    setEncounter(data.encounter || encounter);
    setIsGenerating(false);
    setNotice("Summary generation started.");
    // Navigate to review page with execution_id
    const executionId = data.execution_id || data.generation_id;
    if (executionId) {
      void router.push(`/review/${encounter.id}?execution_id=${encodeURIComponent(executionId)}`);
    }
  } catch (error) {
    setNotice(error instanceof Error ? error.message : "Could not start generation.");
    setIsGenerating(false);
  }
}

const steps = ["Patient", "Documents", "Audio & Notes", "Review"];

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
          <p className="patient-workspace-lead">Start with the patient&apos;s documents. Audio and notes are optional.</p>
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

        {/* 4-step workflow stepper */}
        <nav className="workflow-stepper" aria-label="Discharge summary workflow" role="tablist">
          {steps.map((label, index) => (
            <Fragment key={label}>
              <div
                className={`workflow-step ${
                  index === 0 && step === 1
                    || index === 1 && step === 2
                    || index === 2 && step === 3
                    || index === 3 && step === 4
                      ? "current"
                    : index === 0 && step > 1
                    || index === 1 && step > 2
                    || index === 2 && step > 3
                      ? "complete" : ""
                }`}
                key={label}
                role="tab"
                aria-selected={step === index + 1}
                aria-current={step === index + 1 ? "step" : undefined}
              >
                <span className="workflow-step-indicator">
                  {(index === 0 && step > 1) || (index === 1 && step > 2) || (index === 2 && step > 3) ? <Icon name="check" size={14} /> : index + 1}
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
                    <small>PDF, DOCX or XLSX · up to 20 MB per file</small>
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
                            {item.state === "uploading" ? "Uploading…" : item.state === "failed" ? "Upload failed" : item.state === "uploaded" ? statusText(uploaded?.status || "pending_upload") : "Ready to upload"}
                          </span>
                          <button className="summary-document-action summary-document-action-replace" type="button" disabled={busy || item.state === "uploading"} onClick={() => replaceInputRef.current?.click()}><Icon name="refresh-ccw" size={14} /> Replace</button>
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
                <input ref={replaceInputRef} className="visually-hidden" type="file" disabled={busy} accept=".pdf,.docx,.xlsx,.png,.jpg,.jpeg,.tif,.tiff,.webp,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,image/png,image/jpeg,image/tiff,image/webp" onChange={(event) => { replaceQueued(documentQueue[0]?.id || "", event.target.files?.[0]); event.target.value = ""; }} />
              </div>
              {documentQueue.some((item) => item.state !== "uploaded") && (
                <button className="primary-button summary-upload-button" type="button" onClick={() => void uploadQueued("document")} disabled={busy || documentQueue.some((item) => item.state === "uploading")}>
                  {busy ? <><span className="summary-loading-spinner" aria-hidden="true" /> Uploading document…</> : documentQueue.some((item) => item.state === "failed") ? "Retry upload" : "Upload document"} {!busy && <Icon name="upload" size={16} />}
                </button>
              )}
              <div className="summary-file-list">
                {storedUploads.filter((upload) => !upload.content_type.startsWith("audio/") && upload.upload_id !== documentQueue[0]?.uploadId).map((upload) => (
                  <div className="summary-file-row" key={upload.upload_id}>
                    <Icon name="file-text" size={18} /><div className="summary-file-main"><strong>{upload.original_filename}</strong><small>{upload.content_type.split("/").pop()?.toUpperCase()} · {formatSize(upload.expected_bytes)}</small></div><span className={`summary-file-status ${upload.status}`}>{statusText(upload.status)}</span>
                  </div>
                ))}
                {!documents.length && !documentQueue.length && <p className="summary-empty-files">No documents uploaded yet.</p>}
              </div>
              <p className="summary-help">Each file is uploaded privately and checked for file type, size, and checksum. Malware scanning is disabled.</p>
              <div className="create-actions">
                <button className="secondary-button" type="button" onClick={() => setStep(1)}>Back</button>
                <button className="primary-button" type="button" disabled={!canContinueFromDocuments} onClick={() => setStep(3)}>
                  Continue to audio & notes <Icon name="arrow-right" size={16} />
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
                    : "Upload at least one document to continue. Audio and notes are optional."}
                </p>
              )}
            </div>
          </div>
        )}

        {step === 3 && encounter && (
          <div>
            <header className="summary-panel-header">
              <div className="summary-panel-title">
                <p className="summary-panel-eyebrow eyebrow">STEP 3 · AUDIO & NOTES</p>
                <h2>Audio recording and clinical notes</h2>
                <p className="summary-panel-subtitle">Both sections are optional. Continue without either when you are ready.</p>
              </div>
              <span className="summary-panel-patient-tag">{selectedPatient?.name || encounter.patient.name}</span>
            </header>
            <div className="summary-panel-body">
              <section className="summary-optional-section">
                <div className="summary-optional-heading">
                  <div>
                    <h3>Audio recording or file</h3>
                    <p>Optional · recordings are stored privately and validated before processing.</p>
                  </div>
                  <Icon name="mic" size={20} />
                </div>
                <div className="summary-audio-actions">
                  <button className="secondary-button" type="button" onClick={() => void startRecording()} disabled={recording || busy}>
                    <Icon name="mic" size={16} /> {recording ? "Recording…" : "Start recording"}
                  </button>
                  {recording && <button className="secondary-button" type="button" onClick={stopRecording}>Stop recording</button>}
                  <button className="secondary-button" type="button" onClick={() => audioInputRef.current?.click()} disabled={busy}>Upload audio file</button>
                  <input ref={audioInputRef} className="visually-hidden" type="file" accept=".mp3,.wav,.m4a,.mp4,.webm,.ogg,audio/mpeg,audio/wav,audio/mp4,audio/webm,audio/ogg" multiple onChange={(event) => { addFiles(event.target.files, "audio"); event.target.value = ""; }} />
                </div>
                <div className="summary-file-list">
                  {audioUploads.map((upload) => {
                    const isPlaying = playingAudioId === upload.upload_id;
                    const downloadUrl = `${API}/v1/tenants/${encounter.tenant_id}/uploads/${upload.upload_id}/download`;
                    return (
                      <div className="summary-audio-row" key={upload.upload_id}>
                        <div className="summary-audio-player">
                          <div className="audio-player-controls">
                            <button
                              type="button"
                              className="audio-play-button"
                              onClick={() => handleAudioPlay(upload.upload_id, downloadUrl)}
                              aria-label={isPlaying ? `Pause ${upload.original_filename}` : `Play ${upload.original_filename}`}
                              aria-pressed={isPlaying}
                              disabled={!(upload.processing_eligible)}
                            >
                              <Icon name={isPlaying ? "pause" : "play"} size={20} />
                            </button>
                            <span className="audio-player-info">
                              <strong>{upload.original_filename}</strong>
                              <span className="audio-player-meta">
                                <small>{formatSize(upload.expected_bytes)}</small>
                              </span>
                            </span>
                          </div>
                          <span className={`summary-file-status ${upload.status}`}>{statusText(upload.status)}</span>
                          {!(upload.processing_eligible) && (
                            <span className="audio-playback-unavailable" title="Audio is available after upload validation">
                              <Icon name="shield-alert" size={16} />
                            </span>
                          )}
                          <button
                            type="button"
                            className="summary-remove-audio"
                            onClick={() => openConfirmRemoveAudio(upload.upload_id, "uploaded")}
                            aria-label={`Remove audio: ${upload.original_filename}`}
                            disabled={busy || deletingAudioId !== null}
                          >
                            <Icon name="trash-2" size={18} />
                          </button>
                        </div>
                      </div>
                    );
                  })}
                  {audioQueue.map((item) => {
                    const isPlaying = playingAudioId === item.id;
                    const audioSrc = item.previewUrl;
                    return (
                      <div className="summary-audio-row" key={item.id}>
                        <div className="summary-audio-player">
                          {audioSrc && (
                            <div className="audio-player-controls">
                              <button
                                type="button"
                                className="audio-play-button"
                                onClick={() => handleAudioPlay(item.id, audioSrc)}
                                aria-label={isPlaying ? `Pause ${item.file.name}` : `Play ${item.file.name}`}
                                aria-pressed={isPlaying}
                                disabled={item.state === "uploading"}
                              >
                                <Icon name={isPlaying ? "pause" : "play"} size={20} />
                              </button>
                              <span className="audio-player-info">
                                <strong className="audio-filename-queued" title="Click to preview before upload">
                                  {item.file.name}
                                </strong>
                                <span className="audio-player-meta">
                                  <small>{formatSize(item.file.size)}</small>
                                  {item.error && <em>{item.error}</em>}
                                </span>
                              </span>
                            </div>
                          )}
                          <span className={`summary-file-status ${item.state}`}>
                            {item.state === "failed" ? "Upload failed" : item.state === "uploading" ? `Uploading ${item.progress}%` : "Ready to upload"}
                          </span>
                        </div>
                        {item.state !== "uploading" && (
                          <button
                            type="button"
                            className="summary-remove-audio"
                            onClick={() => openConfirmRemoveAudio(item.id, "queued")}
                            aria-label={`Remove audio: ${item.file.name}`}
                            disabled={busy || deletingAudioId !== null}
                          >
                            <Icon name="trash-2" size={18} />
                          </button>
                        )}
                      </div>
                    );
                  })}
                  {!audioUploads.length && !audioQueue.length && <p className="summary-empty-files">No audio added. That is fine.</p>}
                </div>
                {audioQueue.some((item) => item.state !== "uploading") && (
                  <button className="secondary-button summary-upload-button" type="button" onClick={() => void uploadQueued("audio")} disabled={busy}>Upload selected audio</button>
                )}
              </section>
              <label className="create-field summary-notes-field">
                Additional notes <span>Optional</span>
                <textarea rows={5} maxLength={100000} value={notes} onChange={(event) => setNotes(event.target.value)} placeholder="Add context for the clinician reviewing this discharge summary." />
                <small>Notes are saved to this encounter. Do not add unverified clinical information.</small>
              </label>
              <div className="create-actions">
                <button className="secondary-button" type="button" onClick={() => setStep(2)}>Back</button>
                <button className="primary-button" type="button" onClick={() => void saveNotesAndReview()} disabled={busy || audioQueue.length > 0}>
                  {busy ? "Saving…" : "Continue to review"} <Icon name="arrow-right" size={16} />
                </button>
              </div>
              {audioQueue.length > 0 && <p className="summary-inline-error">Upload or remove selected audio before continuing, or remove it to skip audio.</p>}
            </div>
            {/* Confirmation dialog for audio deletion */}
            {confirmAudioId && (
              <div className="confirm-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) closeConfirmRemoveAudio(); }}>
                <section className="confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="confirm-audio-title" aria-describedby="confirm-audio-desc">
                  <div className="confirm-icon danger"><Icon name="shield-alert" size={22} /></div>
                  <button type="button" className="confirm-close" onClick={closeConfirmRemoveAudio} disabled={deletingAudioId !== null} aria-label="Close confirmation">
                    <Icon name="x" size={18} />
                  </button>
                  <p className="eyebrow">REMOVE AUDIO RECORDING</p>
                  <h2 id="confirm-audio-title">Remove this audio recording?</h2>
                  <p id="confirm-audio-desc">
                    <strong>
                      {confirmAudioType === "queued"
                        ? queuedFiles.find((q) => q.id === confirmAudioId)?.file.name
                        : audioUploads.find((u) => u.upload_id === confirmAudioId)?.original_filename}
                    </strong>
                  </p>
                  <p className="confirm-warning">
                    <Icon name="info" size={16} />
                    {confirmAudioType === "queued"
                      ? "This audio file will be removed from this encounter before upload. This cannot be undone."
                      : "This stored audio attachment will be permanently removed from this encounter. This cannot be undone."}
                  </p>
                  <div className="confirm-actions">
                    <button type="button" className="secondary-button" onClick={closeConfirmRemoveAudio} disabled={deletingAudioId !== null}>Cancel</button>
                    <button type="button" className="confirm-danger" onClick={() => void confirmRemoveAudio()} disabled={deletingAudioId !== null}>
                      {deletingAudioId !== null ? "Removing…" : <><Icon name="trash-2" size={16} /> Remove audio</>}
                    </button>
                  </div>
                  </section>
              </div>
            )}            </div>
        )}

        {step === 4 && encounter && (
          <div>
            <header className="summary-panel-header">
              <div className="summary-panel-title">
                <p className="summary-panel-eyebrow eyebrow">STEP 4 · REVIEW</p>
                <h2>Review your intake</h2>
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
                  <small key={file.upload_id}>{file.original_filename} · {statusText(file.status)}</small>
                ))}
              </div>
              <div className="summary-review-block">
                <span>Audio</span>
                <strong>{audioUploads.length ? `${audioUploads.length} file${audioUploads.length === 1 ? "" : "s"}` : "Not added · optional"}</strong>
                {audioUploads.map((file) => (
                  <small key={file.upload_id}>{file.original_filename} · {statusText(file.status)}</small>
                ))}
              </div>
              <div className="summary-review-block">
                <span>Additional notes</span>
                <strong>{notes.trim() ? "Added" : "Not added · optional"}</strong>
                {notes.trim() && <p>{notes}</p>}
              </div>
              <div className="summary-review-actions">
                <button className="secondary-button" type="button" onClick={() => setStep(2)}>Change documents</button>
                <button className="secondary-button" type="button" onClick={() => setStep(3)}>Change audio or notes</button>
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
                          : "We will extract text from uploaded PDFs and documents, run OCR when needed, transcribe optional audio with the configured speech provider (such as Whisper), normalize clinical information, generate a draft and validate it. Actual backend stage results will be shown below."}
                      </p>
                    </div>
                  </div>
                  <div className="create-actions">
                    <button className="secondary-button" type="button" onClick={() => setStep(3)} disabled={busy}>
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
                        : "Agree and Continue"}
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
                  {aiResponse?.draft?.sections && (
                    <section className="summary-review-block">
                      <span>Generated draft preview</span>
                      {Object.entries(aiResponse.draft.sections).map(([key, section]) => (
                        <div key={key}>
                          <strong>{key.replaceAll("_", " ")}</strong>
                          <p>{section?.text || "No content generated for this section."}</p>
                        </div>
                      ))}
                      {aiResponse.draft.requires_clinician_review && <small>AI-generated content is a draft only. Verify every clinical fact, medication and instruction against the source record.</small>}
                    </section>
                  )}
                  {Boolean(aiResponse?.warnings?.length) && <div className="intake-feedback">{aiResponse?.warnings?.join(" ")}</div>}
                  {Boolean(aiResponse?.errors?.length) && <div className="intake-feedback intake-feedback-error">{aiResponse?.errors?.join(" ")}</div>}
                  <div className="create-actions">
                    <button className="secondary-button" type="button" onClick={() => void saveDraft()} disabled={busy}>
                      Save as Draft
                    </button>
                    {normalizedStatus !== "empty" && hasClinicalData && (
                      <button className="secondary-button" type="button" onClick={() => void continueGenerating()} disabled={isGenerating}>
                        Continue Generating
                      </button>
                    )}
                    {finishState === "completed" ? (
                      <>
                        {isDoctor ? (
                          <button
                            className="primary-button"
                            type="button"
                            onClick={() => void markComplete()}
                            disabled={busy || !aiResponse?.draft || !canDoctorReview}
                          >
                            Send for Doctor Review
                          </button>
                        ) : (
                          <button className="primary-button" type="button" disabled>
                            Doctor review required · contact an authorized clinician
                          </button>
                        )}
                        {pdfReadyForReview && (
                          <button
                            className="primary-button"
                            type="button"
                            onClick={() => void generatePDF()}
                            disabled={busy || pdfStatus === "generating"}
                          >
                            {pdfStatus === "generating" ? "Generating PDF…" : "Generate PDF"}
                          </button>
                        )}
                        {pdfStatus === "ready" && (
                          <button
                            className="secondary-button"
                            type="button"
                            onClick={() => void downloadPDF()}
                            disabled={!pdfUrl}
                          >
                            Download PDF
                          </button>
                        )}
                      </>
                    ) : (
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
                          : "Agree and Continue"}
                        <Icon name="file-plus" size={16} />
                      </button>
                    )}
                  </div>
                </>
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
                <small>{step === 4 ? "Step 4 of 4 (Review)" : step === 3 ? "Step 3 of 4 (Audio & Notes)" : step === 2 ? "Step 2 of 4 (Documents)" : "Step 1 of 4 (Patient)"}</small>
              </div>
            </header>
            <div className="summary-progress-track">
              <span style={{ width: `${step === 4 ? 100 : step === 3 ? 75 : step === 2 ? 50 : 25}%` }} />
            </div>
            <ol className="summary-details-checklist">
              <li className={`step-item ${step >= 2 ? "complete" : step === 1 ? "current" : "pending"}`}>
                <span className="check-icon">{step >= 2 ? <Icon name="check" size={12} /> : 1}</span>
                <div className="step-text"><strong>Patient selected</strong><em>Chosen and encounter created</em></div>
              </li>
              <li className={`step-item ${documentsStepComplete ? "complete" : step === 2 ? "current" : "pending"}`}>
                <span className="check-icon">{documentsStepComplete ? <Icon name="check" size={12} /> : 2}</span>
                <div className="step-text">
                  <strong>Documents</strong>
                  <em>{documentQueue.some((item) => item.state === "uploading")
                    ? "Uploading document…"
                    : documentQueue.some((item) => item.state === "failed")
                    ? "Upload failed · retry needed"
                    : documentQueue.some((item) => item.state === "ready")
                    ? "Selected · upload required"
                    : documents.some((upload) => upload.status === "rejected")
                    ? "Validation failed"
                    : documentsStepComplete
                    ? `${acceptedDocumentCount} document${acceptedDocumentCount === 1 ? "" : "s"} ready`
                    : documents.length > 0
                    ? "Validating upload…"
                    : "No document uploaded"}</em>
                </div>
              </li>
              <li className={`step-item ${step >= 4 ? "complete" : step === 3 ? "current" : "pending"}`}>
                <span className="check-icon">{step >= 4 ? <Icon name="check" size={12} /> : 3}</span>
                <div className="step-text"><strong>Audio & notes</strong><em>Recording and clinical context added</em></div>
              </li>
              <li className={`step-item ${step === 4 ? "current" : "pending"}`}>
                <span className="check-icon">4</span>
                <div className="step-text"><strong>Review and save draft</strong><em>Final check before submission</em></div>
              </li>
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
