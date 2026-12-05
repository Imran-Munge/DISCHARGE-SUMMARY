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
