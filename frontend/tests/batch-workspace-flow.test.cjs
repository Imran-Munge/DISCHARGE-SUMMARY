const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const page = fs.readFileSync(path.join(__dirname, "../src/app/batches/page.tsx"), "utf8");

test("starting batch processing remains on the batch workspace", () => {
  const start = page.indexOf("async function startBatchProcessing");
  const end = page.indexOf("async function retryBatchItem", start);
  const handler = page.slice(start, end);
  assert.ok(start >= 0 && end > start);
  assert.match(handler, /\/v1\/batches\/\$\{encodeURIComponent\(batch\.id\)\}\/process/);
  assert.match(handler, /setBatch\(queued\)/);
  assert.doesNotMatch(handler, /router\.(push|replace)\(/);
  assert.doesNotMatch(handler, /create-summary/);
});

test("batch page restores persisted processing and draft data for every patient", () => {
  assert.match(page, /pipeline-status/);
  assert.match(page, /Promise\.allSettled\(refreshed\.items\.map/);
  assert.match(page, /\/v1\/encounters\/\$\{encodeURIComponent\(item\.encounter\.id\)\}\/draft/);
  assert.match(page, /Refresh patient status/);
});

test("each patient has its own review, section edit, approval, and PDF workflow", () => {
  assert.match(page, /draftByItem\[item\.id\]/);
  assert.match(page, /draft\/sections\/\$\{encodeURIComponent\(editTarget\.sectionKey\)\}/);
  assert.match(page, /doctor-review/);
  assert.match(page, /expected_content_revision: draft\.content_revision/);
  assert.match(page, /acknowledge_unresolved_findings:/);
  assert.match(page, /pdf\/generate\?draft_version_id=/);
  assert.match(page, /pdf\/download\?draft_version_id=/);
});

test("the batch workspace provides the existing authorized ZIP download", () => {
  assert.match(page, /\/v1\/batches\/\$\{encodeURIComponent\(batch\.id\)\}\/pdfs\.zip/);
  assert.match(page, /Download all available PDFs/);
});

test("batch upload screen presents a clear patient-by-patient checklist", () => {
  assert.match(page, /Prepare patient documents/);
  assert.match(page, /Add documents for each patient/);
  assert.match(page, /PATIENT \{patientIndex \+ 1\} OF \{batch\.items\.length\}/);
  assert.match(page, /Choose documents or drag them here/);
  assert.match(page, /Security check/);
  assert.match(page, /patients ready/);
  assert.match(page, /Start batch processing/);
  assert.match(page, /disabled=\{!canStartBatch \|\| processing\}/);
});

test("each patient's documents remain isolated and uploads are confirmed before processing", () => {
  assert.match(page, /batchId: batch\.id/);
  assert.match(page, /batchItemId: item\.id/);
  assert.match(page, /encounterId: item\.encounter\.id/);
  assert.match(page, /await loadBatchUploads\(batch\)/);
  assert.match(page, /processing_eligible/);
  assert.match(page, /uploadPatientFiles\(item\)/);
  assert.match(page, /Upload selected files/);
});


test("batch patient AI pipeline renders readable ordered stages in the batch workspace", () => {
  assert.match(page, /PIPELINE_STAGE_LABELS/);
  assert.match(page, /Prepare patient context/);
  assert.match(page, /Extract documents/);
  assert.match(page, /Normalize clinical data/);
  assert.match(page, /Generate discharge summary/);
  assert.match(page, /Validate clinical summary/);
  assert.match(page, /pipelineStages/);
  assert.doesNotMatch(page, /router\\.push\\(.*create-summary/);
});
