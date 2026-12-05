"use client";

import { useCallback } from "react";
import { Icon } from "@/app/lib/Icon";
import { useToast } from "@/app/lib/Toast";
import type { StoredUpload, FileKind, FileItem } from "../types";

// Local formatSize to avoid type issues
function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

interface Step2DocumentsProps {
  encounter: { id: string; tenant_id: string; patient: { name: string; patient_code: string } } | null;
  step: number;
  setStep: (step: number) => void;
  busy: boolean;
  addFiles: (files: FileList | null, kind: FileKind) => Promise<void>;
  removeQueued: (id: string) => void;
  replaceQueued: (id: string, file: File | undefined) => Promise<void>;
  documentQueue: FileItem[];
  storedUploads: StoredUpload[];
  uploadQueued: (kind: FileKind) => Promise<void>;
  canContinueFromDocuments: boolean;
  documents: StoredUpload[];
  onDrop: (event: React.DragEvent) => void;
  fileInputRef: React.RefObject<HTMLInputElement | null>;
  replaceInputRef: React.RefObject<HTMLInputElement | null>;
  validationTimedOutUploadIds: string[];
  validationRetryingUploadIds: string[];
  validationRetryErrors: Record<string, string>;
  validationRefreshError: string;
  onRetryValidation: (uploadId: string) => Promise<void>;
  replaceTargetId: string | null;
  setReplaceTargetId: (id: string | null) => void;
  notice: string;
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

export function Step2Documents({
  encounter,
  step,
  setStep,
  busy,
  addFiles,
  removeQueued,
  replaceQueued,
  documentQueue,
  storedUploads,
  uploadQueued,
  canContinueFromDocuments,
  documents,
  onDrop,
  fileInputRef,
  replaceInputRef,
  validationTimedOutUploadIds,
  validationRetryingUploadIds,
  validationRetryErrors,
  validationRefreshError,
  onRetryValidation,
  replaceTargetId,
  setReplaceTargetId,
  notice,
}: Step2DocumentsProps) {
  const { addToast } = useToast();

  const showSuccessToast = useCallback((message: string) => addToast(message, "success"), [addToast]);
  const showErrorToast = useCallback((message: string) => addToast(message, "error"), [addToast]);

  const openFilePicker = () => {
    const input = fileInputRef.current;
    if (!input || input.disabled) return;
    if (typeof input.showPicker === "function") {
      try {
        input.showPicker();
        return;
      } catch {
        // Fall back to click for browsers that expose but cannot use showPicker here.
      }
    }
    input.click();
  };

  if (step !== 2 || !encounter) return null;

  return (
    <div>
      <header className="summary-panel-header">
        <div className="summary-panel-title">
          <p className="summary-panel-eyebrow eyebrow">STEP 2 · DOCUMENTS</p>
          <h2>Upload patient documents</h2>
          <p className="summary-panel-subtitle">Documents are uploaded privately and validated before processing.</p>
        </div>
        <span className="summary-panel-patient-tag">{encounter.patient.name}</span>
      </header>
      <div className="summary-panel-body">
        <div className={`summary-upload-zone ${documentQueue.length ? "has-selection" : ""}`} aria-busy={documentQueue.some((item) => item.state === "uploading")} onDragOver={(event) => {
          if (event.dataTransfer.types.includes("Files")) event.preventDefault();
        }} onDrop={(event) => {
          if (event.dataTransfer.files.length) onDrop(event);
        }}>
          <input ref={fileInputRef} type="file" multiple disabled={busy} accept=".pdf,.docx,.xlsx,.png,.jpg,.jpeg,.tif,.tiff,.webp,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,image/png,image/jpeg,image/tiff,image/webp" onChange={(event) => {
            const input = event.currentTarget;
            void addFiles(input.files, "document").finally(() => { input.value = ""; });
          }} />
          {documentQueue.length === 0 ? (
            <div className="summary-upload-empty-state">
              <span className="summary-upload-icon"><Icon name="upload" size={22} /></span>
              <strong>Drop documents here</strong>
              <span>or choose files from your device</span>
              <button className="secondary-button" type="button" onClick={openFilePicker} disabled={busy}>Browse files</button>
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
                    {item.state === "uploading" && <progress aria-label={`Uploading ${item.file.name}`} value={item.progress} max={100} />}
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
              <Icon name="file-text" size={18} />
              <div className="summary-file-main">
                <strong>{upload.original_filename}</strong>
                <small>{upload.content_type.split("/").pop()?.toUpperCase()} · {formatSize(upload.expected_bytes)}</small>
                {validationRetryErrors[upload.upload_id] && <small className="form-error" role="alert">{validationRetryErrors[upload.upload_id]}</small>}
              </div>
              <span className={`summary-file-status ${upload.status}`}>{statusText(upload.status, upload.scan_job_status as "clean" | "rejected" | "failed" | null, true)}</span>
              {(validationTimedOutUploadIds.includes(upload.upload_id) || upload.scan_job_status === "failed") && upload.status === "quarantined" && (
                <button
                  type="button"
                  className="secondary-button"
                  disabled={busy || validationRetryingUploadIds.includes(upload.upload_id)}
                  onClick={() => void onRetryValidation(upload.upload_id)}
                >
                  {validationRetryingUploadIds.includes(upload.upload_id) ? "Retrying…" : "Retry Validation"}
                </button>
              )}
            </div>
          ))}
          {!documents.length && !documentQueue.length && <p className="summary-empty-files">No documents uploaded yet.</p>}
        </div>
        {validationRefreshError && <p className="summary-upload-guidance" role="alert">{validationRefreshError}</p>}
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
        {notice && <div className="intake-feedback" role="status">{notice}</div>}
      </div>
    </div>
  );
}
