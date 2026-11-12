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

function scanJobState(status) {
  switch (status) {
    case "queued": return "Waiting";
    case "running": return "Processing";
    case "clean": return "Completed";
    case "rejected": return "Failed";
    case "failed": return "Failed";
    default: return "Waiting";
  }
}

function scanDetailFor(failedUpload) {
  if (!failedUpload) return undefined;
  if (failedUpload.scan_error_code) return `Scanner error: ${failedUpload.scan_error_code}`;
  if (failedUpload.scan_job_status === "rejected") return "File rejected by security validation.";
  return "Scan failed.";
}

async function finishSummary({ encounterId, save, uploadsReady, process, onState }) {
  if (!isValidEncounterId(encounterId)) throw new Error("A valid encounter ID is required before AI processing can start.");
  onState("saving");
  const saved = await save();
  const savedId = saved?.id || encounterId;
  if (!isValidEncounterId(savedId)) throw new Error("A valid encounter ID is required before AI processing can start.");
  const ready = typeof uploadsReady === "function" ? await uploadsReady(savedId) : uploadsReady;
  if (ready !== true) throw new Error("Finish uploading files and wait until the document scan is complete before processing.");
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

function processingTimeline(uploads, finishState, response, pdfStatus, doctorReviewCompleted, canProceedToDoctorReview, pdfEligible) {
  const scanStates = uploads.map((upload) => scanJobState(upload.scan_job_status));
  pdfStatus = pdfStatus ?? "idle";
  doctorReviewCompleted = doctorReviewCompleted ?? false;
  canProceedToDoctorReview = canProceedToDoctorReview ?? false;
  pdfEligible = pdfEligible ?? false;
  const failedUpload = uploads.find((upload) => upload.scan_job_status === "rejected" || upload.scan_job_status === "failed");
  const scanState = scanStates.includes("Failed") ? "Failed"
    : scanStates.includes("Processing") ? "Processing"
    : scanStates.includes("Waiting") ? "Waiting"
    : uploads.length > 0 && scanStates.every((state) => state === "Completed") ? "Completed"
    : "Waiting";
  const pipelineActive = (finishState === "processing_accepted" || finishState === "processing") && !response;
  const statuses = response?.stage_statuses || {};
  const toStage = (key) => {
    const value = statuses[key];
    if (value === "success") return "Completed";
    if (value === "running") return "Processing";
    if (value === "failed" || value === "error") return "Failed";
    if (value === "blocked") return "Blocked";
    if (value === "skipped") return "Skipped";
    return "Waiting";
  };
  const errorDetail = response?.errors?.[0];
  const extractionDetail = statuses.extract_documents === "failed" ? response?.warnings?.[0] || errorDetail : undefined;
  const generationState = toStage("generate");
  const providerState = toStage("generate_provider");
  const mode = response?.provider_modes?.generation;

  const doctorReviewState = doctorReviewCompleted ? "Completed"
    : canProceedToDoctorReview ? "Waiting"
    : response?.draft && ["success", "partial"].includes(response.status)
      ? "Waiting"
      : response?.status === "approved" || response?.status === "completed" ? "Completed" : "Blocked";

  const pdfState = pdfStatus === "ready" ? "Completed"
    : pdfStatus === "generating" ? "Processing"
    : pdfStatus === "failed" ? "Failed"
    : pdfEligible ? "Waiting" : "Blocked";

  return [
    { name: "Security Scan", state: scanState, detail: scanDetailFor(failedUpload) },
    { name: "PDF/DOCX Extraction", state: (pipelineActive && scanState === "Completed") ? "Processing" : toStage("extract_documents"), detail: extractionDetail },
    { name: "OCR Fallback", state: toStage("ocr"), detail: statuses.ocr === "skipped" ? "Not needed for selectable-text documents" : undefined },
    { name: "Audio Transcription", state: toStage("transcribe_audio"), detail: statuses.transcribe_audio === "skipped" ? "No audio supplied" : undefined },
    { name: "Clinical Normalization", state: toStage("normalize"), detail: statuses.normalize === "error" ? errorDetail : undefined },
    { name: "AI Provider", state: providerState, detail: mode === "mock" ? "Mock provider; this is not real AI output" : mode ? `Provider: ${mode}` : providerState === "Failed" ? errorDetail : undefined },
    { name: "Summary Generation", state: generationState, detail: generationState === "Failed" ? errorDetail : undefined },
    { name: "Validation", state: toStage("validate"), detail: statuses.validate === "error" ? errorDetail : undefined },
    { name: "Doctor Review", state: doctorReviewState, detail: doctorReviewState === "Waiting" ? "Clinician review and approval are required" : undefined },
    { name: "PDF Generation", state: pdfState, detail: pdfState === "Blocked" ? "Available after clinician approval" : undefined },
  ];
}

module.exports = { isValidEncounterId, assertPersistedDraft, finishSummary, createFinishRunner, processingTimeline };
