"use client";

import { useEffect, useRef, useState } from "react";
import { Icon } from "@/app/lib/Icon";
import { SourceReferencesDisclosure, StructuredSectionContent, ValidationFindingsPanel, formatSectionTitle } from "@/app/lib/draft-presentation";
import type { StoredUpload, AiSummaryResponse, PipelineStatus, DraftDetails, FinishState, PdfStatus, SummaryGenerationState } from "../types";

const API = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

interface Step3SummaryGenerationProps {
  encounter: { id: string; tenant_id: string; patient: { name: string; patient_code: string } } | null;
  step: number;
  setStep: (step: number) => void;
  busy: boolean;
  storedUploads: StoredUpload[];
  setStoredUploads: React.Dispatch<React.SetStateAction<StoredUpload[]>>;
  finishState: FinishState;
  setFinishState: React.Dispatch<React.SetStateAction<FinishState>>;
  finishError: string;
  setFinishError: React.Dispatch<React.SetStateAction<string>>;
  aiResponse: AiSummaryResponse | null;
  setAiResponse: React.Dispatch<React.SetStateAction<AiSummaryResponse | null>>;
  pdfStatus: PdfStatus;
  setPdfStatus: React.Dispatch<React.SetStateAction<PdfStatus>>;
  pdfUrl: string | null;
  setPdfUrl: React.Dispatch<React.SetStateAction<string | null>>;
  pipelineStatus: PipelineStatus | null;
  setPipelineStatus: React.Dispatch<React.SetStateAction<PipelineStatus | null>>;
  draftDetails: DraftDetails | null;
  setDraftDetails: React.Dispatch<React.SetStateAction<DraftDetails | null>>;
  summaryGenerationState: SummaryGenerationState;
  setSummaryGenerationState: React.Dispatch<React.SetStateAction<SummaryGenerationState>>;
  generationCompleted: boolean;
  setGenerationCompleted: React.Dispatch<React.SetStateAction<boolean>>;
  normalizedStatus: string;
  setNormalizedStatus: React.Dispatch<React.SetStateAction<string>>;
  hasClinicalData: boolean;
  setHasClinicalData: React.Dispatch<React.SetStateAction<boolean>>;
  normalizationAvailable: boolean,
  setNormalizationAvailable: React.Dispatch<React.SetStateAction<boolean>>;
  sourceReferences: string[];
  setSourceReferences: React.Dispatch<React.SetStateAction<string[]>>;
  checkpointWarnings: string[];
  setCheckpointWarnings: React.Dispatch<React.SetStateAction<string[]>>;
  checkpointErrors: string[];
  setCheckpointErrors: React.Dispatch<React.SetStateAction<string[]>>;
  lastSaved: Date | null;
  setLastSaved: React.Dispatch<React.SetStateAction<Date | null>>;
  isSavingDraft: boolean;
  setIsSavingDraft: React.Dispatch<React.SetStateAction<boolean>>;
  isGenerating: boolean;
  setIsGenerating: React.Dispatch<React.SetStateAction<boolean>>;
  canStartProcessing: boolean;
  processingActive: boolean;
  pdfReadyForReview: boolean;
  notice: string;
  setNotice: React.Dispatch<React.SetStateAction<string>>;
  runAiProcessing: () => Promise<void>;
  saveDraft: () => Promise<void>;
  continueGenerating: () => Promise<void>;
  finalizeAndGeneratePdf: () => Promise<void>;
  loadPipelineStatus: (encounterId: string) => Promise<PipelineStatus | null>;
  processingTimeline: (storedUploads: StoredUpload[], finishState: string, aiResponse: AiSummaryResponse | null, pdfStatus: string, doctorReviewCompleted: boolean, canProceedToDoctorReview: boolean, pdfReadyForReview: boolean, pipelineStatus: PipelineStatus | null) => Array<{ name: string; state: string; detail?: string }>;
}

export function Step3SummaryGeneration({
  encounter,
  step,
  setStep,
  busy,
  storedUploads,
  setStoredUploads,
  finishState,
  setFinishState,
  finishError,
  setFinishError,
  aiResponse,
  setAiResponse,
  pdfStatus,
  setPdfStatus,
  pdfUrl,
  setPdfUrl,
  pipelineStatus,
  setPipelineStatus,
  draftDetails,
  setDraftDetails,
  summaryGenerationState,
  setSummaryGenerationState,
  generationCompleted,
  setGenerationCompleted,
  normalizedStatus,
  setNormalizedStatus,
  hasClinicalData,
  setHasClinicalData,
  normalizationAvailable,
  setNormalizationAvailable,
  sourceReferences,
  setSourceReferences,
  checkpointWarnings,
  setCheckpointWarnings,
  checkpointErrors,
  setCheckpointErrors,
  lastSaved,
  setLastSaved,
  isSavingDraft,
  setIsSavingDraft,
  isGenerating,
  setIsGenerating,
  canStartProcessing,
  processingActive,
  pdfReadyForReview,
  notice,
  setNotice,
  runAiProcessing,
  saveDraft,
  continueGenerating,
  finalizeAndGeneratePdf,
  loadPipelineStatus,
  processingTimeline,
}: Step3SummaryGenerationProps) {
  if (step !== 3 || !encounter) return null;

  return (
    <div>
      <header className="summary-panel-header">
        <div className="summary-panel-title">
          <p className="summary-panel-eyebrow eyebrow">STEP 3 · SUMMARY GENERATION</p>
          <h2>Generate discharge summary draft</h2>
        </div>
        <span className="summary-panel-patient-tag">{encounter.patient.name}</span>
      </header>
      <div className="summary-panel-body">
        <div className="summary-review-block">
          <span>Patient</span>
          <strong>{encounter.patient.name}</strong>
          <small>{encounter.patient.patient_code} · Encounter {encounter.id}</small>
        </div>
        <div className="summary-review-block">
          <span>Documents</span>
          <strong>{storedUploads.length} file{storedUploads.length === 1 ? "" : "s"}</strong>
          {storedUploads.map((file) => (
            <small key={file.upload_id}>{file.original_filename} · {file.status}</small>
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
                    : storedUploads.some((u) => !["ready", "clean", "policy_exempt", "quarantined", "rejected"].includes(u.status))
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
                    : storedUploads.some((u) => !["ready", "clean", "policy_exempt", "quarantined", "rejected"].includes(u.status))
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
                    : storedUploads.some((u) => !["ready", "clean", "policy_exempt", "quarantined", "rejected"].includes(u.status))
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
                    : storedUploads.some((u) => !["ready", "clean", "policy_exempt", "quarantined", "rejected"].includes(u.status))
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
                    : finishState === "processing" && pipelineStatus?.job_status === "queued"
                    ? "Waiting for local processing worker"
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
                    : finishState === "processing" && pipelineStatus?.job_status === "queued"
                    ? "Your documents are validated. The pipeline will begin when the local background worker picks up this patient's job. This page will update automatically."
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
                pipelineStatus,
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
                  <button className="secondary-button" type="button" onClick={() => void saveDraft()} disabled={busy || isSavingDraft}>
                    {isSavingDraft ? "Saving…" : "Save as Draft"}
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
            {notice && <div className="intake-feedback" role="status">{notice}</div>}
          </>
        )}
      </div>
    </div>
  );
}
