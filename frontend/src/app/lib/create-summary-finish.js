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
  onState("processing");
  const result = await process(savedId);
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

function processingTimeline(uploads, finishState, response) {
  const rejected = uploads.find((upload) => upload.status === "rejected");
  const quarantined = uploads.filter((upload) => upload.status === "quarantined");
  const queued = quarantined.some((upload) => upload.scan_job_status === "queued" || upload.scan_job_status == null);
  const scanning = quarantined.some((upload) => upload.scan_job_status === "running");
  const scanFailed = quarantined.find((upload) => upload.scan_job_status === "failed");
  const scanState = rejected || scanFailed ? "Failed"
    : scanning ? "Running" : queued ? "Waiting"
    : uploads.length > 0 && uploads.every((upload) => upload.status === "clean") ? "Completed" : "Waiting";
  const pipelineActive = finishState === "processing" && !response;
  const statuses = response?.stage_statuses || {};
  const toStage = (key) => {
    const value = statuses[key];
    if (value === "success") return "Completed";
    if (value === "running") return "Running";
    if (value === "failed" || value === "error") return "Failed";
    if (value === "blocked") return "Blocked";
    if (value === "skipped") return "Completed";
    return "Waiting";
  };
  const errorDetail = response?.errors?.[0];
  const extractionDetail = statuses.extract_documents === "failed" ? response?.warnings?.[0] || errorDetail : undefined;
  const generationState = toStage("generate");
  const providerState = toStage("generate_provider");
  const mode = response?.provider_modes?.generation;
  return [
    { name: "Security scan", state: scanState, detail: scanFailed?.scan_error_code ? `Scanner error: ${scanFailed.scan_error_code}` : rejected ? "File rejected by security validation" : undefined },
    { name: "PDF/DOCX extraction", state: toStage("extract_documents"), detail: extractionDetail },
    { name: "OCR fallback", state: toStage("ocr"), detail: statuses.ocr === "skipped" ? "Not needed for selectable-text documents" : undefined },
    { name: "Audio transcription", state: toStage("transcribe_audio"), detail: statuses.transcribe_audio === "skipped" ? "No audio supplied" : undefined },
    { name: "Clinical normalization", state: toStage("normalize"), detail: statuses.normalize === "error" ? errorDetail : undefined },
    { name: "AI provider", state: providerState, detail: mode === "mock" ? "Mock provider; this is not real AI output" : mode ? `Provider: ${mode}` : providerState === "Failed" ? errorDetail : pipelineActive ? "Backend pipeline request is running; phase detail is returned when it finishes" : undefined },
    { name: "Summary generation", state: generationState, detail: generationState === "Failed" ? errorDetail : undefined },
    { name: "Validation", state: toStage("validate"), detail: statuses.validate === "error" ? errorDetail : undefined },
    { name: "Doctor review", state: response?.draft && ["success", "partial"].includes(response.status) ? "Waiting" : "Blocked", detail: response?.draft && ["success", "partial"].includes(response.status) ? "Clinician review and approval are required" : undefined },
    { name: "PDF generation", state: "Blocked", detail: "Available after clinician approval" },
    ...(pipelineActive ? [{ name: "Backend pipeline", state: "Running", detail: "The authenticated AI processing request is in progress" }] : []),
  ];
}

module.exports = { isValidEncounterId, assertPersistedDraft, finishSummary, createFinishRunner, processingTimeline };
