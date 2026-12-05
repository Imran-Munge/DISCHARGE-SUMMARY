const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {
  createPdfPreview, createImagePreview, replacePdfPreview, revokeDocumentPreview,
  replaceDocumentSelection, removeDocumentSelection, ensureDocumentCanBeReplaced,
  UPLOAD_VALIDATION_MAX_POLLS, pendingUploadValidationIds,
  shouldRefreshUploadValidation, shouldContinueUploadValidationPolling,
  uploadValidationDetails, requestUploadScanRetry, uploadDocumentFile,
} = require("../src/app/lib/document-upload-flow.js");

test("upload validation refresh continues for late persisted records and pending scans, then stops at a terminal state", () => {
  assert.equal(shouldRefreshUploadValidation([], ["upload-1"]), true);
  assert.equal(shouldRefreshUploadValidation([
    { upload_id: "upload-1", status: "quarantined", processing_eligible: false, scan_job_status: "running" },
  ], ["upload-1"]), true);
  assert.equal(shouldRefreshUploadValidation([
    { upload_id: "upload-1", status: "clean", processing_eligible: true, scan_job_status: "clean" },
  ], ["upload-1"]), false);
  assert.equal(shouldRefreshUploadValidation([
    { upload_id: "upload-1", status: "quarantined", processing_eligible: false, scan_job_status: "failed" },
  ], ["upload-1"]), false);
});

test("upload validation polling is bounded and returns the unresolved persisted upload IDs", () => {
  const pending = [
    { upload_id: "upload-1", status: "quarantined", processing_eligible: false, scan_job_status: "running" },
  ];
  assert.deepEqual(pendingUploadValidationIds(pending, ["upload-2"]), ["upload-2", "upload-1"]);
  assert.equal(shouldContinueUploadValidationPolling(pending, [], UPLOAD_VALIDATION_MAX_POLLS - 1), true);
  assert.equal(shouldContinueUploadValidationPolling(pending, [], UPLOAD_VALIDATION_MAX_POLLS), false);
  assert.equal(shouldContinueUploadValidationPolling([
    { upload_id: "upload-1", status: "clean", processing_eligible: true, scan_job_status: "clean" },
  ], [], 1), false);
});

test("validation details expose backend state and safe scanner metadata", () => {
  assert.equal(
    uploadValidationDetails({
      status: "quarantined",
      scan_job_status: "failed",
      scan_error_code: "SCANNER_UNAVAILABLE",
      scan_attempt_count: 3,
      scan_max_attempts: 3,
    }),
    "Upload status: quarantined; scan job: failed; error code: SCANNER_UNAVAILABLE; attempts: 3/3",
  );
});

test("scan retry calls the existing authenticated retry route without re-uploading file data", async () => {
  const calls = [];
  await requestUploadScanRetry({
    tenantId: "tenant/id",
    uploadId: "upload id",
    api: async (...args) => { calls.push(args); },
  });
  assert.deepEqual(calls, [[
    "/v1/tenants/tenant%2Fid/uploads/upload%20id/scan/retry",
    { method: "POST" },
  ]]);
});

test("PDF selection creates a local preview URL; replacement and removal revoke the old URL", () => {
  const created = [];
  const revoked = [];
  const urls = {
    createObjectURL(file) { const url = `blob:${file.name}`; created.push(url); return url; },
    revokeObjectURL(url) { revoked.push(url); },
  };
  const first = createPdfPreview({ name: "first.pdf", type: "application/pdf" }, urls);
  const second = replacePdfPreview({ previewUrl: first }, { name: "second.pdf", type: "application/pdf" }, urls);
  revokeDocumentPreview({ previewUrl: second }, urls);
  assert.deepEqual(created, ["blob:first.pdf", "blob:second.pdf"]);
  assert.deepEqual(revoked, created);
  assert.equal(createPdfPreview({ type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" }, urls), undefined);
});

test("supported raster images receive a local preview and unsupported formats do not", () => {
  const created = [];
  const urls = { createObjectURL(file) { const url = `blob:${file.name}`; created.push(url); return url; } };
  assert.equal(createImagePreview({ name: "scan.png", type: "image/png" }, urls), "blob:scan.png");
  assert.equal(createImagePreview({ name: "photo.jpeg", type: "" }, urls), "blob:photo.jpeg");
  assert.equal(createImagePreview({ name: "scan.tiff", type: "image/tiff" }, urls), "blob:scan.tiff");
  assert.equal(createImagePreview({ name: "photo.webp", type: "image/webp" }, urls), "blob:photo.webp");
  assert.equal(createImagePreview({ name: "notes.docx", type: "" }, urls), undefined);
  assert.deepEqual(created, ["blob:scan.png", "blob:photo.jpeg", "blob:scan.tiff", "blob:photo.webp"]);
});

test("a second supported document replaces the current selection; remove leaves other queue items alone", () => {
  const first = { id: "first", kind: "document", file: { name: "first.pdf" } };
  const second = { id: "second", kind: "document", file: { name: "second.docx" } };
  const selection = replaceDocumentSelection([first], second);
  assert.deepEqual(selection.map((item) => item.id), ["second"]);
  assert.deepEqual(removeDocumentSelection(selection, "second"), []);
  assert.deepEqual(removeDocumentSelection([second], "second"), []);
});

test("empty and selected states render inside the same dropzone without a second preview card", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/steps/Step2Documents.tsx"), "utf8");
  const start = page.indexOf("className={`summary-upload-zone");
  const end = page.indexOf("{documentQueue.some((item) => item.state !== \"uploaded\")", start);
  const dropzone = page.slice(start, end);
  assert.ok(start >= 0 && end > start, "dropzone and upload action should be present");
  // Check for the ternary pattern (may be multiline)
  assert.match(dropzone, /documentQueue\.length === 0\s*\?\s*\(?\s*<div className="summary-upload-empty-state"/);
  assert.match(dropzone, /Drop documents here/);
  assert.match(dropzone, /Browse files/);
  assert.match(dropzone, /summary-selected-document/);
  assert.match(dropzone, /summary-pdf-preview"><iframe/);
  assert.match(dropzone, /summary-document-action-replace/);
  assert.match(dropzone, /refresh-ccw/);
  assert.match(dropzone, /summary-document-action-remove/);
  assert.match(dropzone, /trash-2/);
  assert.doesNotMatch(page.slice(end), /summary-selected-document/, "there must not be another preview card below the dropzone");
});

test("picker and file drops use the shared validated multi-file queue", () => {
  const step = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/steps/Step2Documents.tsx"), "utf8");
  const client = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/CreateSummaryClient.tsx"), "utf8");
  assert.match(step, /const openFilePicker = \(\) =>/);
  assert.match(step, /typeof input\.showPicker === "function"[\s\S]*?input\.showPicker\(\)/);
  assert.match(step, /onClick=\{openFilePicker\}/);
  assert.match(step, /type="file" multiple disabled=\{busy\}/);
  assert.match(step, /void addFiles\(input\.files, "document"\)\.finally\(\(\) => \{ input\.value = ""; \}\)/);
  assert.match(step, /dataTransfer\.types\.includes\("Files"\)[\s\S]*?event\.preventDefault\(\)/);
  assert.match(step, /if \(event\.dataTransfer\.files\.length\) onDrop\(event\)/);
  assert.match(client, /function onDrop\(event: React\.DragEvent\) \{\s*event\.preventDefault\(\);\s*addFiles\(event\.dataTransfer\.files, "document"\);/);
  assert.match(client, /if \(queuedKeys\.has\(fileKey\)\) continue/);
  assert.match(client, /if \(!contentType\) \{\s*showErrorToast/);
});

test("replacing a reserved document deletes only its reservation and blocks replacement while uploading", async () => {
  const deleted = [];
  await ensureDocumentCanBeReplaced({ state: "uploaded", uploadId: "selected-upload" }, async (id) => deleted.push(id));
  assert.deepEqual(deleted, ["selected-upload"]);
  await assert.rejects(ensureDocumentCanBeReplaced({ state: "uploading", uploadId: "busy-upload" }, async () => {}), /Wait for the current document upload/);
});

test("PDF preview styles constrain width and height and clip viewer overflow", () => {
  const css = fs.readFileSync(path.join(__dirname, "../src/app/globals.css"), "utf8");
  const container = css.match(/\.summary-pdf-preview \{([^}]*)\}/)?.[1] || "";
  const viewer = css.match(/\.summary-pdf-preview iframe \{([^}]*)\}/)?.[1] || "";
  assert.match(container, /max-width:\s*100%/);
  assert.match(container, /max-height:\s*280px/);
  assert.match(container, /overflow:\s*hidden/);
  assert.match(viewer, /width:\s*100%/);
  assert.match(viewer, /height:\s*100%/);
});

test("upload success reserves, uploads, then completes", async () => {
  const calls = [];
  const item = { file: { name: "note.pdf", size: 12 }, contentType: "application/pdf", checksum: "hash", apiBase: "https://api.test" };
  const id = await uploadDocumentFile({
    item, tenantId: "tenant", encounterId: "encounter",
    api: async (path, init) => { calls.push([path, init]); return { upload_id: "upload-id" }; },
    fetcher: async (url, init) => { calls.push([url, init]); return { ok: true, status: 200 }; },
    onUploadId() {}, onProgress() {},
  });
  assert.equal(id, "upload-id");
  assert.equal(calls.length, 3);
  assert.match(calls[1][0], /\/upload-id\/content$/);
  assert.equal(calls[1][1].method, "PUT");
  assert.match(calls[2][0], /\/upload-id\/complete$/);
});

test("batch uploads bind the reservation to the selected batch item and encounter", async () => {
  const calls = [];
  await uploadDocumentFile({
    item: { file: { name: "patient-a.pdf", size: 12 }, contentType: "application/pdf", checksum: "hash", apiBase: "https://api.test" },
    tenantId: "tenant-a",
    encounterId: "encounter-a",
    batchId: "batch-a",
    batchItemId: "batch-item-a",
    api: async (path, init) => {
      calls.push([path, init]);
      return { upload_id: "batch-upload-a" };
    },
    fetcher: async () => ({ ok: true, status: 200 }),
    onUploadId() {},
    onProgress() {},
  });
  const reservation = JSON.parse(calls[0][1].body);
  assert.equal(reservation.batch_id, "batch-a");
  assert.equal(reservation.batch_item_id, "batch-item-a");
  assert.equal(reservation.encounter_id, "encounter-a");
});

test("failed upload keeps the reservation so retry does not create a duplicate", async () => {
  let reservationCount = 0;
  let uploadedId;
  let fail = true;
  const item = { file: { name: "note.pdf", size: 12 }, contentType: "application/pdf", checksum: "hash", apiBase: "https://api.test" };
  const options = {
    item, tenantId: "tenant", encounterId: "encounter",
    api: async (path, init) => {
      if (init?.method === "POST" && path.endsWith("/uploads")) reservationCount += 1;
      return { upload_id: "upload-id" };
    },
    fetcher: async () => fail ? { ok: false, status: 503, json: async () => ({ detail: "Storage unavailable" }) } : { ok: true, status: 200 },
    onUploadId(id) { uploadedId = id; }, onProgress() {},
  };
  await assert.rejects(uploadDocumentFile(options), /Storage unavailable/);
  assert.equal(uploadedId, "upload-id");
  fail = false;
  await uploadDocumentFile({ ...options, item: { ...item, uploadId: uploadedId } });
  assert.equal(reservationCount, 1);
});

test("browser upload reports byte progress and does not reach 100 before completion", async () => {
  const progress = [];
  let xhrInstance;
  let progressAtCompletion;
  const id = await uploadDocumentFile({
    item: { file: { name: "large.pdf", size: 100 }, contentType: "application/pdf", checksum: "hash", apiBase: "https://api.test" },
    tenantId: "tenant", encounterId: "encounter",
    api: async (path) => {
      if (path.endsWith("/uploads")) return { upload_id: "upload-id" };
      progressAtCompletion = [...progress];
      return { status: "quarantined" };
    },
    xhrFactory: () => {
      xhrInstance = {
        upload: {}, status: 0, responseText: "", headers: {},
        open(method, url) { this.method = method; this.url = url; },
        setRequestHeader(name, value) { this.headers[name] = value; },
        send(file) {
          this.file = file;
          this.upload.onprogress({ lengthComputable: true, loaded: 47, total: 100 });
          this.status = 200;
          this.onload();
        },
      };
      return xhrInstance;
    },
    onUploadId() {}, onProgress: (value) => progress.push(value),
  });
  assert.equal(id, "upload-id");
  assert.deepEqual(progress, [47, 100]);
  assert.deepEqual(progressAtCompletion, [47]);
  assert.equal(xhrInstance.withCredentials, true);
  assert.equal(xhrInstance.file.name, "large.pdf");
});

test("XHR network failure reports retryable failure and keeps upload reservation", async () => {
  let reservationCount = 0;
  let assignedId;
  await assert.rejects(uploadDocumentFile({
    item: { file: { name: "scan.pdf", size: 8 }, contentType: "application/pdf", checksum: "hash", apiBase: "https://api.test" },
    tenantId: "tenant", encounterId: "encounter",
    api: async (path) => {
      if (path.endsWith("/uploads")) reservationCount += 1;
      return { upload_id: "stable-upload-id" };
    },
    xhrFactory: () => ({
      upload: {}, open() {}, setRequestHeader() {}, send() { this.onerror(); },
    }),
    onUploadId: (id) => { assignedId = id; }, onProgress() {},
  }), /Network interrupted/);
  assert.equal(reservationCount, 1);
  assert.equal(assignedId, "stable-upload-id");
});

test("Create Summary keeps the five-step top navigation with correct order", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/CreateSummaryClient.tsx"), "utf8") + fs.readFileSync(path.join(__dirname, "../src/app/create-summary/steps/Step2Documents.tsx"), "utf8");
  // Verify the corrected workflow order: Patient & Encounter → Documents → Summary Generation → Doctor Approval → Download PDF
  assert.match(page, /const steps = \["Patient & Encounter", "Documents", "Summary Generation", "Doctor Approval", "Download PDF"\]/);
  assert.match(page, /steps\.map\(\(label, index\) =>/);
  assert.match(page, /Continue to Summary Generation/);
  assert.match(page, /disabled={!canContinueFromDocuments}/);
  assert.match(page, /Retry Validation/);
  assert.match(page, /requestUploadScanRetry/);
  assert.match(page, /documentsStepComplete = storedUploads\.length > 0 && storedUploads\.every\(\(u\) => u\.processing_eligible\)/);
  assert.doesNotMatch(page, /Additional notes|setNotes|clinical_notes|summary-notes-field/);
  assert.doesNotMatch(page, /Audio & Notes|audioInputRef|MediaRecorder|audioQueue|audioUploads|<audio/i);
});

test("Progress panel lists five steps and tracks Summary Generation state", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/CreateSummaryClient.tsx"), "utf8") + fs.readFileSync(path.join(__dirname, "../src/app/create-summary/steps/Step2Documents.tsx"), "utf8");
  const css = fs.readFileSync(path.join(__dirname, "../src/app/globals.css"), "utf8");
  assert.match(page, /const progressSteps = steps/);
  assert.match(page, /Step \{progressStep\} of \{progressSteps\.length\}/);
  assert.match(page, /summaryGenerationState === "in_progress" \? "In progress/);
  assert.match(page, /summaryGenerationState === "completed" \? "Completed · persisted draft is ready"/);
  assert.match(page, /summaryFailed \? finishError/);
  assert.match(css, /\.summary-details-checklist li\.failed \.check-icon/);
});

test("Doctor Review navigation requires a completed pipeline and a valid persisted draft", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/CreateSummaryClient.tsx"), "utf8");
  assert.match(page, /status\.job_status !== "completed"/);
  assert.match(page, /!status\.draft_exists \|\| !status\.draft_version_id/);
  assert.match(page, /isReviewablePersistedDraft\(status, draft, encounter\.id\)/);
  assert.match(page, /setStep\(4\)/);
});

test("Progress checklist wraps labels and descriptions without stale fourth-step text", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/CreateSummaryClient.tsx"), "utf8") + fs.readFileSync(path.join(__dirname, "../src/app/create-summary/steps/Step2Documents.tsx"), "utf8");
  const css = fs.readFileSync(path.join(__dirname, "../src/app/globals.css"), "utf8");
  assert.match(page, /steps\.map\(\(label, index\) =>/);
  assert.doesNotMatch(page, /Step 4 of 4|Audio & notes|Review and save draft/);
  assert.match(css, /\.summary-details-checklist li \.step-text\s*\{[^}]*flex-direction:\s*column;[\s\S]*?overflow-wrap:\s*anywhere;/);
  assert.match(css, /\.summary-details-checklist li \.step-text em\s*\{[^}]*line-height:\s*1\.45;/);
});

test("Multiple files are queued together with per-file thumbnail, progress, status and remove", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/CreateSummaryClient.tsx"), "utf8") + fs.readFileSync(path.join(__dirname, "../src/app/create-summary/steps/Step2Documents.tsx"), "utf8");
  // The one-file-at-a-time restriction is removed: every selected file is queued.
  assert.doesNotMatch(page, /Choose one document at a time/);
  assert.match(page, /Array\.from\(files\)/);
  assert.match(page, /setDocumentQueue\(\(current\) => \[\.\.\.current, newItem\]\)/);
  // Duplicate prevention by file identity fields.
  assert.match(page, /queuedKeys\.has\(fileKey\)/);
  assert.match(page, /queuedKeys\.add\(fileKey\)/);
  // Every queued file renders its own card with thumbnail, filename, progress, status and remove.
  assert.match(page, /summary-selected-document/);
  assert.match(page, /summary-image-preview/);
  assert.match(page, /<img src=\{item\.previewUrl\}/);
  assert.match(page, /<strong>\{item\.file\.name\}<\/strong>/);
  assert.match(page, /<progress aria-label=\{`Uploading \$\{item\.file\.name\}`\} value=\{item\.progress\}/);
  assert.match(page, /summary-file-status/);
  assert.match(page, /aria-label={`Remove \$\{item\.file\.name\}`}/);
  // Per-item replace targets the clicked item, not always the first.
  assert.match(page, /setReplaceTargetId\(item\.id\)/);
  assert.match(page, /replaceQueued\(replaceTargetId \|\| "", event\.target\.files\?\.\[0\]\)/);
});

test("Image preview covers JPEG, PNG, TIFF and WEBP and falls back for documents", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/CreateSummaryClient.tsx"), "utf8") + fs.readFileSync(path.join(__dirname, "../src/app/create-summary/steps/Step2Documents.tsx"), "utf8");
  assert.match(page, /image\/tiff/);
  assert.match(page, /image\/webp/);
  assert.match(page, /accept=".pdf,.docx,.xlsx,.png,.jpg,.jpeg,.tif,.tiff,.webp/);
});
