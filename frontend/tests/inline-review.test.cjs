const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
const downloadPage = fs.readFileSync(path.join(__dirname, "../src/app/pdf-download/[encounter_id]/page.tsx"), "utf8");

test("create-summary no longer references the removed DetailsSummary/SectionsEditor components", () => {
  assert.doesNotMatch(page, /DetailsSummary/);
  assert.doesNotMatch(page, /SectionsEditor/);
});

test("create-summary renders the inline review section below the pipeline", () => {
  assert.match(page, /InlineReviewSection/);
  assert.match(page, /Clinical attention flags:/);
  assert.match(page, /Clinician review required/);
  assert.match(page, /Patient & Encounter Details/);
  assert.match(page, /Admission Details/);
  assert.match(page, /Clinical History/);
  assert.match(page, /Examination Findings/);
  assert.match(page, /Investigations/);
  assert.match(page, /Final & Provisional Diagnoses/);
  assert.match(page, /Procedures & Treatment/);
  assert.match(page, /Discharge Medications/);
  assert.match(page, /Follow-up Instructions/);
});

test("create-summary has exactly one prominent Generate PDF button that drives finalization and PDF generation", () => {
  const genMatches = page.match(/Generate PDF/g);
  assert.ok(genMatches, "Generate PDF button label present");
  assert.strictEqual(genMatches.length, 1, "exactly one Generate PDF button");
  assert.match(page, /inline-draft-info/);
  assert.match(page, /inline-sections-editor/);
  assert.match(page, /approval-action/);
  assert.doesNotMatch(page, /Only an authorized doctor can approve/);
});

test("no doctor-only gating remains on the Generate PDF button", () => {
  assert.doesNotMatch(page, /isDoctor/);
  assert.doesNotMatch(page, /!isDoctor/);
  assert.match(page, /!canFinalize/);
  assert.match(page, /summaryStatus === "finalized"/);
});

test("no automatic redirect or navigation button to the separate review page remains", () => {
  const withoutComments = page.replace(/\/\/.*$/gm, "").replace(/\/\*[\s\S]*?\*\//g, "");
  assert.doesNotMatch(withoutComments, /router\.push\(`\/review\//);
  assert.doesNotMatch(withoutComments, /router\.push\("\/review\//);
  assert.doesNotMatch(withoutComments, /router\.replace\(`\/review\//);
  assert.doesNotMatch(withoutComments, /router\.replace\("\/review\//);
  assert.doesNotMatch(withoutComments, /Review Generated Summary/);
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
  // PDF generated from the finalized draft.
  assert.match(block, /pdf\/generate/);
  // Navigation to the dedicated download page.
  assert.match(block, /router\.push\("\/pdf-download\//);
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
