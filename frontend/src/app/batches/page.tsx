"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Icon } from "../lib/Icon";
import { WorkspaceHeader } from "../lib/WorkspaceHeader";
import styles from "./batch.module.css";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");
const MAX_PATIENTS = 5;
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
type Encounter = {
  id: string;
  encounter_number: string;
  status: string;
  summary: { status: string } | null;
};
type BatchItem = {
  id: string;
  patient: { id: string; patient_code: string; name: string };
  encounter: { id: string; tenant_id: string; encounter_number: string; status: string };
  encounter_created: boolean;
  status: string;
};
type PatientBatch = {
  id: string;
  status: string;
  patient_count: number;
  items: BatchItem[];
};
type UploadRecord = {
  upload_id: string;
  original_filename: string;
  status: string;
  processing_eligible: boolean;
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

function checksumBase64(file: File): Promise<string> {
  return file.arrayBuffer().then(async (buffer) => {
    const digest = await crypto.subtle.digest("SHA-256", buffer);
    return btoa(String.fromCharCode(...new Uint8Array(digest)));
  });
}

function activeEncounters(encounters: Encounter[]): Encounter[] {
  return encounters.filter((encounter) =>
    ["draft", "in_progress"].includes(encounter.status)
  );
}

function isReusableEncounter(encounter: Encounter): boolean {
  return !["in_review", "approved", "finalized"].includes(encounter.summary?.status || "");
}

export default function PatientBatchesPage() {
  const router = useRouter();
  const [patients, setPatients] = useState<Patient[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [encountersByPatient, setEncountersByPatient] = useState<Record<string, Encounter[]>>({});
  const [encounterLoading, setEncounterLoading] = useState(false);
  const [encounterChoices, setEncounterChoices] = useState<Record<string, string>>({});
  const [batch, setBatch] = useState<PatientBatch | null>(null);
  const [queuedFiles, setQueuedFiles] = useState<Record<string, QueuedFile[]>>({});
  const [uploadsByItem, setUploadsByItem] = useState<Record<string, UploadRecord[]>>({});
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [uploadingItemId, setUploadingItemId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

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

  const selectedIdsKey = selectedIds.join(",");
  useEffect(() => {
    const ids = selectedIdsKey ? selectedIdsKey.split(",") : [];
    if (!ids.length || batch) return;
    let cancelled = false;
    Promise.all(ids.map(async (patientId) => {
      const rows = await requestJson<Encounter[]>(`/v1/patients/${encodeURIComponent(patientId)}/encounters`);
      return [patientId, rows] as const;
    }))
      .then((entries) => {
        if (cancelled) return;
        setEncountersByPatient(Object.fromEntries(entries));
      })
      .catch((cause) => {
        if (!cancelled) setError(cause instanceof Error ? cause.message : "Unable to load active encounters.");
      })
      .finally(() => { if (!cancelled) setEncounterLoading(false); });
    return () => { cancelled = true; };
  }, [selectedIdsKey, batch]);

  async function createBatch() {
    if (creating || !selectedIds.length || encounterLoading) return;
    setError("");
    setNotice("");
    const selections = selectedIds.map((patientId) => {
      const active = activeEncounters(encountersByPatient[patientId] || []);
      const encounterId = encounterChoices[patientId];
      return { patient_id: patientId, ...(active.length && encounterId ? { encounter_id: encounterId } : {}) };
    });
    const unresolved = selectedIds.filter((patientId) => {
      const active = activeEncounters(encountersByPatient[patientId] || []);
      return active.length > 0 && !encounterChoices[patientId];
    });
    const blocked = selectedIds.filter((patientId) => {
      const active = activeEncounters(encountersByPatient[patientId] || []);
      return active.length > 0 && active.every((encounter) => !isReusableEncounter(encounter));
    });
    if (unresolved.length) {
      setError("Choose the correct active encounter for every selected patient before continuing.");
      return;
    }
    if (blocked.length) {
      setError("At least one selected patient has an encounter already under clinical review or finalized. Resolve that encounter before adding the patient to a new batch.");
      return;
    }
    setCreating(true);
    try {
      const created = await requestJson<PatientBatch>("/v1/batches", {
        method: "POST",
        body: JSON.stringify({ patients: selections }),
      });
      setBatch(created);
      router.replace(`/batches?batch_id=${encodeURIComponent(created.id)}`);
      setNotice("Batch created. Upload documents in the matching patient section below.");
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

  useEffect(() => {
    if (batch) return;
    const batchId = new URLSearchParams(window.location.search).get("batch_id");
    if (!batchId) return;
    let cancelled = false;
    requestJson<PatientBatch>(`/v1/batches/${encodeURIComponent(batchId)}`)
      .then(async (loaded) => {
        if (cancelled) return;
        setBatch(loaded);
        try { await loadBatchUploads(loaded); } catch { if (!cancelled) setNotice("Batch loaded, but current upload validation status could not be refreshed."); }
      })
      .catch((cause) => { if (!cancelled) setError(cause instanceof Error ? cause.message : "Batch could not be loaded."); });
    return () => { cancelled = true; };
  }, [batch, loadBatchUploads]);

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
    if (!batch || uploadingItemId) return;
    const pending = (queuedFiles[item.id] || []).filter((entry) => entry.status === "ready" || entry.status === "failed");
    if (!pending.length) return;
    setError("");
    setUploadingItemId(item.id);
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
      setError(cause instanceof Error ? cause.message : "Upload status could not be refreshed.");
    } finally {
      setUploadingItemId(null);
    }
  }

  function startAnotherBatch() {
    setBatch(null);
    setSelectedIds([]);
    setEncounterChoices({});
    setEncountersByPatient({});
    setQueuedFiles({});
    setUploadsByItem({});
    setError("");
    setNotice("");
    router.replace("/batches");
  }

  const uploadedCount = Object.values(queuedFiles).flat().filter((entry) => entry.status === "uploaded").length;

  return (
    <main className={styles.page}>
      <WorkspaceHeader active="patients" />
      <section className={styles.content}>
        <div className={styles.heading}>
          <div>
            <p className={styles.eyebrow}>HOSPITAL WORKSPACE</p>
            <h1>Multi-patient batch</h1>
            <p className={styles.lead}>Select up to five existing patients, confirm each encounter, then upload documents into the matching patient record.</p>
          </div>
          {batch && <button type="button" className={styles.secondaryButton} onClick={startAnotherBatch}>Create another batch</button>}
        </div>

        {error && <p className={styles.error} role="alert">{error}</p>}
        {notice && <p className={styles.notice} role="status">{notice}</p>}

        {!batch ? (
          <>
            <div className={styles.selectionHeader}>
              <div><strong>Select patients</strong><span>{selectedIds.length} of {MAX_PATIENTS} selected</span></div>
              <p>Only active patient records in this hospital workspace are listed.</p>
            </div>
            {loading ? <p className={styles.muted}>Loading patient directory…</p> : patients.length === 0 ? (
              <p className={styles.muted}>No active patient records are available. Add patients from the Patient Directory first.</p>
            ) : (
              <div className={styles.patientList}>
                {patients.map((patient) => {
                  const checked = selectedIds.includes(patient.id);
                  return (
                    <label key={patient.id} className={`${styles.patientRow} ${checked ? styles.patientSelected : ""}`}>
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={!checked && selectedIds.length >= MAX_PATIENTS}
                        onChange={(event) => {
                          setError("");
                          const nextIds = event.target.checked
                            ? [...selectedIds, patient.id]
                            : selectedIds.filter((id) => id !== patient.id);
                          setEncounterLoading(nextIds.length > 0);
                          setSelectedIds(nextIds);
                          setEncounterChoices((current) => {
                            if (event.target.checked) return current;
                            const next = { ...current };
                            delete next[patient.id];
                            return next;
                          });
                        }}
                      />
                      <span className={styles.patientIdentity}>
                        <strong>{patient.name}</strong>
                        <small>{patient.patient_code} · {patient.phone}</small>
                      </span>
                      <span className={styles.patientEmail}>{patient.email || "No email recorded"}</span>
                    </label>
                  );
                })}
              </div>
            )}

            {selectedIds.length > 0 && (
              <section className={styles.encounterSection}>
                <div className={styles.selectionHeader}>
                  <div><strong>Confirm encounters</strong><span>Required before batch creation</span></div>
                  <p>Existing active encounters are never selected automatically.</p>
                </div>
                {encounterLoading ? <p className={styles.muted}>Checking encounters…</p> : selectedIds.map((patientId) => {
                  const patient = patients.find((entry) => entry.id === patientId);
                  const active = activeEncounters(encountersByPatient[patientId] || []);
                  const reusable = active.filter(isReusableEncounter);
                  return (
                    <div className={styles.encounterRow} key={patientId}>
                      <div><strong>{patient?.name || "Selected patient"}</strong><small>{patient?.patient_code}</small></div>
                      {active.length === 0 ? (
                        <span className={styles.newEncounter}>A new encounter will be created</span>
                      ) : reusable.length === 0 ? (
                        <span className={styles.blockedEncounter}>Active encounter is already under clinical review or finalized</span>
                      ) : (
                        <select
                          value={encounterChoices[patientId] || ""}
                          onChange={(event) => setEncounterChoices((current) => ({ ...current, [patientId]: event.target.value }))}
                          aria-label={`Choose active encounter for ${patient?.name || "patient"}`}
                        >
                          <option value="">Choose active encounter…</option>
                          {reusable.map((encounter) => (
                            <option key={encounter.id} value={encounter.id}>
                              {encounter.encounter_number} · {encounter.status}
                            </option>
                          ))}
                        </select>
                      )}
                    </div>
                  );
                })}
              </section>
            )}

            <div className={styles.footer}>
              <span className={styles.muted}>Each patient will keep an independent encounter and document collection.</span>
              <button
                type="button"
                className={styles.primaryButton}
                disabled={creating || loading || encounterLoading || selectedIds.length === 0 || selectedIds.some((id) => {
                  const active = activeEncounters(encountersByPatient[id] || []);
                  return active.length > 0 && (!encounterChoices[id] || active.every((encounter) => !isReusableEncounter(encounter)));
                })}
                onClick={() => void createBatch()}
              >
                {creating ? "Creating batch…" : "Create batch and continue"} <Icon name="arrow-right" size={16} />
              </button>
            </div>
          </>
        ) : (
          <>
            <div className={styles.batchSummary}>
              <div><span>Batch reference</span><strong>{batch.id}</strong></div>
              <div><span>Patients</span><strong>{batch.patient_count} / {MAX_PATIENTS}</strong></div>
              <div><span>Files uploaded in this session</span><strong>{uploadedCount}</strong></div>
            </div>
            <div className={styles.patientUploads}>
              {batch.items.map((item) => {
                const files = queuedFiles[item.id] || [];
                const records = uploadsByItem[item.id] || [];
                const readyCount = records.filter((record) => record.processing_eligible).length;
                return (
                  <section className={styles.patientUpload} key={item.id}>
                    <div className={styles.patientUploadHeader}>
                      <div>
                        <p className={styles.eyebrow}>PATIENT DOCUMENTS</p>
                        <h2>{item.patient.name}</h2>
                        <p>{item.patient.patient_code} · Encounter {item.encounter.encounter_number}</p>
                      </div>
                      <span className={styles.encounterTag}>{item.encounter_created ? "New encounter" : "Existing encounter confirmed"}</span>
                    </div>
                    <label className={styles.filePicker}>
                      <Icon name="upload" size={19} />
                      <span><strong>Add documents</strong><small>PDF, DOCX, XLSX, PNG, JPEG, TIFF, WebP · up to 20 MB each</small></span>
                      <input
                        type="file"
                        multiple
                        accept=".pdf,.docx,.xlsx,.png,.jpg,.jpeg,.tif,.tiff,.webp"
                        onChange={(event) => { addFiles(item.id, event.target.files); event.target.value = ""; }}
                        disabled={uploadingItemId === item.id}
                      />
                    </label>
                    {files.length > 0 && (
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
                    )}
                    {records.length > 0 && (
                      <div className={styles.validationSummary}>
                        <strong>{readyCount} of {records.length} documents cleared for processing</strong>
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
                    <div className={styles.uploadFooter}>
                      <span>{files.filter((entry) => entry.status === "uploaded").length} transferred · {records.length} saved on server</span>
                      <div className={styles.uploadActions}>
                        <button
                          type="button"
                          className={styles.secondaryButton}
                          disabled={uploadingItemId !== null}
                          onClick={() => void loadBatchUploads(batch).catch((cause) => setError(cause instanceof Error ? cause.message : "Validation status could not be refreshed."))}
                        >
                          Refresh validation
                        </button>
                        <button
                          type="button"
                          className={styles.primaryButton}
                        disabled={uploadingItemId !== null || !files.some((entry) => entry.status === "ready" || entry.status === "failed")}
                          onClick={() => void uploadPatientFiles(item)}
                        >
                          {uploadingItemId === item.id ? "Uploading…" : "Upload for this patient"}
                        </button>
                      </div>
                    </div>
                  </section>
                );
              })}
            </div>
            <p className={styles.mappingNotice}>Document assignment is enforced by the API: each upload must reference this batch item and its exact encounter. Uploaded documents remain subject to the existing security validation process.</p>
          </>
        )}
      </section>
    </main>
  );
}
