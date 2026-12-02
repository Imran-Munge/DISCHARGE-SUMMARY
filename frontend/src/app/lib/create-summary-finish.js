const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function isValidEncounterId(value) {
  return typeof value === "string" && UUID_PATTERN.test(value);
}

function assertPersistedDraft(result, encounterId) {
  if (!result || result.encounter_id !== encounterId) {
    throw new Error("The processing response did not match this encounter. The draft was not opened.");
  }
  if (!["success", "partial"].includes(result.status) || result.draft?.status !== "draft" || result.draft?.requires_clinician_review !== true) {
    const details = Array.isArray(result.errors) ? result.errors.filter(Boolean).join(" ") : "";
    throw new Error(details || `AI processing did not produce a reviewable draft (status: ${result.status || "unknown"}).`);
  }
  const sections = result.draft.sections;
  if (!sections || typeof sections !== "object" || !Object.values(sections).some((section) => typeof section?.text === "string" && section.text.trim())) {
    throw new Error("AI processing returned an empty draft. No review page was opened.");
  }
}

function isReviewablePersistedDraft(status, draft, encounterId) {
  return Boolean(
    status && status.job_status === "completed" && ["success", "partial"].includes(status.overall_status) &&
    status.draft_exists && status.draft_version_id && status.can_proceed_to_doctor_review &&
    draft && draft.encounter_id === encounterId &&
    draft.draft_version_id === status.draft_version_id &&
    (!status.execution_id || draft.execution_id === status.execution_id) &&
    draft.summary_status === "draft" && draft.requires_clinician_review === true && draft.sections &&
    Object.values(draft.sections).some((section) => typeof section?.text === "string" && section.text.trim()),
  );
}

async function finishSummary({ encounterId, save, uploadsReady, process, onState }) {
  if (!isValidEncounterId(encounterId)) throw new Error("A valid encounter ID is required before AI processing can start.");
  onState("saving");
  const saved = await save();
  const savedId = saved?.id || encounterId;
  if (!isValidEncounterId(savedId)) throw new Error("A valid encounter ID is required before AI processing can start.");
  const ready = typeof uploadsReady === "function" ? await uploadsReady(savedId) : uploadsReady;
  if (ready !== true) throw new Error("Finish uploading the document before processing.");
  onState("starting");
  await new Promise((resolve) => setTimeout(resolve, 0));
  const result = await process(savedId);
  onState("processing");
  assertPersistedDraft(result, savedId);
  onState("completed");
  return { encounterId: savedId, result };
}

function createFinishRunner() {
  let inFlight = false;
  return async function run(options) {
    if (inFlight) return null;
    inFlight = true;
    try { return await finishSummary(options); }
    finally { inFlight = false; }
  };
}

function detailEligibility(uploads, response) {
  const failedUpload = uploads.find((upload) => upload.status === "rejected");
  if (failedUpload) return "Upload validation rejected this file.";
  // Check scan status from response stage_statuses or upload scan_job_status
  const scanStatuses = response?.stage_statuses || {};
  const extractionState = scanStatuses.extract_documents;
  // If malware scanning is part of the pipeline, check its state
  if (extractionState === "blocked" || extractionState === "Waiting") {
    return "Document eligibility awaiting malware scan completion.";
  }
  // Check individual upload scan statuses
  const uploadsWithScans = uploads.filter((u) => u.scan_job_status !== undefined && u.scan_job_status !== null);
  if (uploadsWithScans.length > 0) {
    const allClean = uploadsWithScans.every((u) => u.scan_job_status === "clean");
    const anyRejected = uploadsWithScans.some((u) => u.scan_job_status === "rejected");
    if (anyRejected) return "One or more files were rejected by malware scan.";
    if (!allClean) return "Documents awaiting malware scan completion.";
    return "All documents cleared by malware scan.";
  }
  // No scan data available (scanning disabled or not yet run)
  return "Private upload validation succeeded; scanning completed or disabled.";
}

function processingTimeline(uploads, finishState, response, pdfStatus, doctorReviewCompleted, canProceedToDoctorReview, pdfEligible, uploadScanData, scanStageStatuses) {
  pdfStatus = pdfStatus ?? "idle";
  doctorReviewCompleted = doctorReviewCompleted ?? false;
  canProceedToDoctorReview = canProceedToDoctorReview ?? false;
  pdfEligible = pdfEligible ?? false;
  const failedUpload = uploads.find((upload) => upload.status === "rejected");
  const statuses = response?.stage_statuses || {};
  const toStage = (key) => {
    const value = statuses[key];
    if (value === "success") return "Completed";
    if (value === "running" || value === "pending" || value === "queued") return "Processing";
    if (value === "failed" || value === "error") return "Failed";
    if (value === "blocked") return "Blocked";
    if (value === "skipped") return "Skipped";
    if (value === "not_started") return "Waiting";
    return "Waiting";
  };
  const errorDetail = response?.errors?.[0];
  const extractionDetail = statuses.extract_documents === "failed" ? response?.warnings?.[0] || errorDetail : undefined;
  const generationState = toStage("generate");
  const providerState = toStage("generate_provider");
  const mode = response?.provider_modes?.generation;

  // Determine scan status from uploads
  const uploadsWithScans = uploads.filter((u) => u.scan_job_status !== undefined && u.scan_job_status !== null);
  let scanStageState = "Waiting";
  let scanStageDetail = "Private upload validation succeeded; scanning completed or disabled.";
  if (uploadsWithScans.length > 0) {
    const anyRejected = uploadsWithScans.some((u) => u.scan_job_status === "rejected");
    const anyRunning = uploadsWithScans.some((u) => u.scan_job_status === "running" || u.scan_job_status === "queued");
    const allClean = uploadsWithScans.every((u) => u.scan_job_status === "clean");
    if (anyRejected) {
      scanStageState = "Failed";
      scanStageDetail = "One or more files were rejected by malware scan.";
    } else if (anyRunning) {
      scanStageState = "Processing";
      scanStageDetail = "Documents awaiting malware scan completion.";
    } else if (allClean) {
      scanStageState = "Completed";
      scanStageDetail = "All documents cleared by malware scan.";
    } else {
      scanStageState = "Waiting";
      scanStageDetail = "Documents awaiting malware scan completion.";
    }
  } else if (uploads.length > 0) {
    // Uploads exist but no scan data (scanning disabled)
    scanStageState = "Completed";
    scanStageDetail = "Private upload validation succeeded; scanning disabled.";
  } else {
    scanStageState = "Waiting";
    scanStageDetail = "No documents uploaded yet.";
  }

  const doctorApprovalState = doctorReviewCompleted ? "Completed"
    : canProceedToDoctorReview ? "Waiting"
    : response?.draft && ["success", "partial"].includes(response.status)
      ? "Waiting"
      : response?.status === "approved" || response?.status === "completed" ? "Completed" : "Blocked";

  const pdfState = pdfStatus === "ready" ? "Completed"
    : pdfStatus === "generating" ? "Processing"
    : pdfStatus === "failed" ? "Failed"
    : pdfEligible ? "Waiting" : "Blocked";

  return [
    { name: "Document Upload", state: failedUpload ? "Failed" : uploads.length ? "Completed" : "Waiting", detail: failedUpload ? "Upload validation rejected this file." : detailEligibility(uploads, response) },
    { name: "Malware Scan", state: scanStageState, detail: scanStageDetail },
    { name: "Document Extraction", state: toStage("extract_documents"), detail: extractionDetail },
    { name: "OCR Fallback", state: toStage("ocr"), detail: statuses.ocr === "skipped" ? "Not needed for selectable-text documents" : undefined },
    { name: "Clinical Normalization", state: toStage("normalize"), detail: statuses.normalize === "error" ? errorDetail : undefined },
    { name: "AI Provider", state: providerState, detail: mode === "mock" ? "Mock provider; this is not real AI output" : mode ? `Provider: ${mode}` : providerState === "Failed" ? errorDetail : undefined },
    { name: "Summary Generation", state: generationState, detail: generationState === "Failed" ? errorDetail : undefined },
    { name: "Validation", state: toStage("validate"), detail: statuses.validate === "error" ? errorDetail : undefined },
    { name: "Draft Persistence", state: toStage("persist_draft"), detail: statuses.persist_draft === "error" ? errorDetail : undefined },
    { name: "Doctor Approval", state: doctorApprovalState, detail: doctorApprovalState === "Waiting" ? "Clinician approval is required" : undefined },
    { name: "PDF Generation", state: pdfState, detail: pdfState === "Blocked" ? "Available after clinician approval" : undefined },
  ];
}

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

module.exports = { isValidEncounterId, assertPersistedDraft, isReviewablePersistedDraft, finishSummary, createFinishRunner, processingTimeline, formatSize };
