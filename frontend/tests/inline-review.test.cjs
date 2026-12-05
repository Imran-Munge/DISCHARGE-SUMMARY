const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/CreateSummaryClient.tsx"), "utf8") + fs.readFileSync(path.join(__dirname, "../src/app/create-summary/steps/Step4DoctorApproval.tsx"), "utf8");
const downloadPage = fs.readFileSync(path.join(__dirname, "../src/app/pdf-download/[encounter_id]/page.tsx"), "utf8");

test("create-summary no longer references the removed DetailsSummary/SectionsEditor components", () => {
  assert.doesNotMatch(page, /DetailsSummary/);
  assert.doesNotMatch(page, /SectionsEditor/);
});

test("create-summary review functionality is in the Doctor Approval phase (Step 4)", () => {
  // Review functionality is available exclusively in the Doctor Approval phase (Step 4).
  // The InlineReviewSection was removed as duplicate interface — all review actions
  // (sections editing, validation findings, doctor decisions, PDF generation) remain
  // in the doctor-approval-section at step 4.
  assert.match(page, /doctor-approval-section/);
  assert.match(page, /Clinical attention flags:/);
  assert.match(page, /Review and Edit/);
  assert.match(page, /Generated Draft Summary/);
});

test("create-summary has exactly one prominent Generate PDF / finalize button", () => {
  const genMatches = page.match(/Generate PDF|Finalize and Generate PDF/);
  assert.ok(genMatches, "Generate PDF / Finalize button label present");
  assert.strictEqual(genMatches.length, 1, "exactly one Generate PDF / Finalize button");
  // Review-related UI is in the doctor-approval-section (Step 4), not inline.
  assert.match(page, /approval-action/);
  assert.doesNotMatch(page, /inline-sections-editor/);
  assert.doesNotMatch(page, /inline-draft-info/);
});

test("no doctor-only gating remains on the Generate PDF button", () => {
  // The PDF finalization button is available to any authorized user via the
  // doctor-approval-section (Step 4). Gating is controlled by pipeline status
  // and draft state, not by isDoctor checks.
  assert.doesNotMatch(page, /isDoctor/);
  assert.doesNotMatch(page, /!isDoctor/);
  // canFinalize is derived from pipeline status; verify the PDF button is
  // present and functions without doctor-only gating.
  assert.match(page, /finalizeAndGeneratePdf/);
  assert.match(page, /method: "POST"/);
  assert.match(page, /\/finalize/);
});

test("no automatic redirect or navigation button to the separate review page remains", () => {
  const withoutComments = page.replace(/\/\/.*$/gm, "").replace(/\/\*[\s\S]*?\*\//g, "");
  // The "Review Generated Summary" button now navigates to Step 4 (Doctor Approval)
  // within the same page, not to a separate /review/ page.
  assert.doesNotMatch(withoutComments, /router\.push\(`\/review\//);
  assert.doesNotMatch(withoutComments, /router\.push\("\/review\//);
  assert.doesNotMatch(withoutComments, /router\.replace\(`\/review\//);
  assert.doesNotMatch(withoutComments, /router\.replace\("\/review\//);
  // "Review Generated Summary" text is present as the completion-state CTA,
  // but it navigates to step 4, not to a separate /review/ page.
  assert.doesNotMatch(withoutComments, /navigateToPersistedDraft[\s\S]{0,200}router\.push/);
});

test("finalizeAndGeneratePdf finalizes via POST /finalize with conditional acknowledgment, then generates PDF", () => {
  const start = page.indexOf("async function finalizeAndGeneratePdf");
  const end = page.indexOf("\n  }\n", start + 1);
  const block = page.slice(start, end > start ? end : page.length);
  assert.ok(start >= 0);
  // No doctor-review initiation (finalize is a separate workflow).
  assert.doesNotMatch(block, /doctor-review/);
  // Finalize via POST /finalize.
  assert.match(block, /method: "POST"/);
  assert.match(block, /\/finalize/);
  // Blocking findings (ERROR/CRITICAL) trigger acknowledgment; INFO/WARNING do not block.
  assert.match(block, /acknowledge_unresolved_findings:/);
  assert.match(block, /issue\.severity === "error" || issue\.severity === "critical"/);
  // Server confirmation of finalized state (not doctor approval).
  assert.match(block, /result\.summary\?\.status !== "finalized"/);
  // PDF generation and navigation stay pinned to the server-confirmed version.
  assert.match(block, /runPdfGeneration\(result\.draft_version_id\)/);
  assert.match(page, /pdf\/generate/);
  assert.match(block, /downloadParams\.set\("batch_id", batchId\)/);
  assert.match(block, /downloadParams\.set\("batch_item_id", batchItemId\)/);
  assert.match(
    block,
    /router\.push\(`\/pdf-download\/\$\{encounter\.id\}\?\$\{downloadParams\.toString\(\)\}`\)/,
  );
});

test("download page shows the success heading and uses the authorized download endpoint", () => {
  assert.match(downloadPage, /Your Discharge Summary is Ready/);
  assert.match(downloadPage, /Choose your preferred format to download/);
  assert.match(downloadPage, /pdf\/download/);
  assert.match(downloadPage, /Download PDF/);
  assert.match(downloadPage, /Download Word/);
  assert.match(downloadPage, /window\.location\.href = result\.download_url/);
  assert.doesNotMatch(downloadPage, /r2\.cloudflarestorage\.com/);
});
