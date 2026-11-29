const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const page = fs.readFileSync(path.join(__dirname, "../src/app/review/[encounter_id]/page.tsx"), "utf8");

test("doctor review POST precedes decision actions and confirms the same persisted draft", () => {
  assert.match(page, /\/doctor-review\$\{reviewQuery\(draft!\)\}["`],[\s\S]{0,100}\{ method: "POST" \}/);
  assert.match(page, /refreshed\.draft_version_id !== draft!\.draft_version_id/);
  assert.match(page, /refreshed\.execution_id !== draft!\.execution_id/);
  assert.match(page, /refreshed\.summary_status !== "in_review"/);
  assert.match(page, /draft\.summary_status === "in_review" && isDoctor/);
});

test("review-page refresh uses existing in-review state without another initiation POST", () => {
  const inReviewBranch = page.indexOf('if (draft.summary_status === "in_review")');
  const nextBranch = page.indexOf('if (draft.summary_status !== "draft"', inReviewBranch);
  assert.ok(inReviewBranch >= 0 && nextBranch > inReviewBranch);
  assert.match(page.slice(inReviewBranch, nextBranch), /reviewReadyRef\.current = true/);
  assert.doesNotMatch(page.slice(inReviewBranch, nextBranch), /method: "POST"/);
});

test("one-click Approve and Generate PDF records explicit approval and triggers PDF generation", () => {
  const approveStart = page.indexOf("async function approveAndGeneratePdf");
  const approveEnd = page.indexOf("async function downloadPDF", approveStart);
  assert.ok(approveStart >= 0 && approveEnd > approveStart);
  const block = page.slice(approveStart, approveEnd);
  assert.match(block, /method: "PATCH"/);
  assert.match(block, /decision: "approved"/);
  // acknowledge_unresolved_findings is sent conditionally based on blocking findings
  assert.match(block, /acknowledge_unresolved_findings:/);
  assert.match(block, /result\.summary\?\.status !== "approved"/);
  assert.match(block, /runPdfGeneration\(draft\.draft_version_id\)/);
  assert.match(page, /Approve and Generate PDF/);
});

test("review decisions only show success after the backend confirms the expected state", () => {
  const decisionStart = page.indexOf("async function decideReview");
  const success = page.indexOf("showSuccessToast(`Summary ${decision} successfully`)", decisionStart);
  const confirmation = page.indexOf("result.summary?.status !== expectedStatus", decisionStart);
  assert.ok(decisionStart >= 0 && confirmation > decisionStart && success > confirmation);
  assert.match(page.slice(decisionStart, success), /method: "PATCH"/);
});

test("unresolved validation findings stay visible without an extra approval checkbox", () => {
  assert.match(page, /Clinical attention flags:/);
  assert.doesNotMatch(page, /I reviewed the unresolved clinical findings above and acknowledge them for this approval\./);
});

test("PDF generation and download are scoped to the reviewed draft version", () => {
  assert.match(page, /pdf\/generate\?draft_version_id=\$\{encodeURIComponent\(draftVersionId\)\}/);
  assert.match(page, /pdf\/download\?draft_version_id=\$\{encodeURIComponent\(draft!\.draft_version_id\)\}/);
});
