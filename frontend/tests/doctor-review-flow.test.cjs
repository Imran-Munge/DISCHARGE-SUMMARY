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
  assert.match(page, /draft\.summary_status === "in_review" && isDoctor && reviewReady/);
});

test("review-page refresh uses existing in-review state without another initiation POST", () => {
  const inReviewBranch = page.indexOf('if (draft.summary_status === "in_review")');
  const nextBranch = page.indexOf('if (draft.summary_status !== "draft"', inReviewBranch);
  assert.ok(inReviewBranch >= 0 && nextBranch > inReviewBranch);
  assert.match(page.slice(inReviewBranch, nextBranch), /reviewReadyRef\.current = true/);
  assert.doesNotMatch(page.slice(inReviewBranch, nextBranch), /method: "POST"/);
});

test("review decisions only show success after the backend confirms the expected state", () => {
  const decisionStart = page.indexOf("async function decideReview");
  const success = page.indexOf("showSuccessToast(`Summary ${decision} successfully`)", decisionStart);
  const confirmation = page.indexOf("result.summary?.status !== expectedStatus", decisionStart);
  assert.ok(decisionStart >= 0 && confirmation > decisionStart && success > confirmation);
  assert.match(page.slice(decisionStart, success), /method: "PATCH"/);
  assert.match(page.slice(decisionStart, success), /acknowledge_unresolved_findings: decision === "approve" && acknowledgeFindings/);
});

test("unresolved validation findings stay visible and require explicit approval acknowledgment", () => {
  assert.match(page, /Clinical attention flags:/);
  assert.match(page, /I reviewed the unresolved clinical findings above and acknowledge them for this approval\./);
  assert.match(page, /confirmDecision === "approve" && hasValidationFindings && !acknowledgeFindings/);
});

test("PDF generation and download are scoped to the reviewed draft version", () => {
  assert.match(page, /pdf\/generate\?draft_version_id=\$\{encodeURIComponent\(draft!\.draft_version_id\)\}/);
  assert.match(page, /pdf\/download\?draft_version_id=\$\{encodeURIComponent\(draft!\.draft_version_id\)\}/);
});
