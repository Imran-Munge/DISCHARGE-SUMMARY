const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const page = fs.readFileSync(
  path.join(__dirname, "../src/app/batches/progress/page.tsx"),
  "utf8",
);
const signOut = fs.readFileSync(
  path.join(__dirname, "../src/app/lib/SignOutButton.tsx"),
  "utf8",
);

test("batch deletion uses the same confirmation dialog pattern as sign out", () => {
  for (const className of [
    "confirm-backdrop",
    "confirm-dialog",
    "confirm-icon danger",
    "confirm-close",
    "confirm-warning",
    "confirm-actions",
    "confirm-danger",
  ]) {
    assert.ok(page.includes(className), `batch confirmation is missing ${className}`);
    assert.ok(signOut.includes(className), `sign-out confirmation is missing ${className}`);
  }
  assert.match(page, /role="dialog"/);
  assert.match(page, /aria-modal="true"/);
  assert.match(page, /Are you sure you want to delete this batch\?/);
  assert.doesNotMatch(page, /window\.confirm\(/);
});

test("batch deletion requires an explicit confirmation and supports cancel, Escape, and backdrop dismissal", () => {
  assert.match(page, /setConfirmingBatch\(batch\)/);
  assert.match(page, /onClick=\{\(\) => void deleteBatch\(confirmingBatch\)\}/);
  assert.match(page, /onClick=\{closeDeleteDialog\}/);
  assert.match(page, /event\.key === "Escape"/);
  assert.match(page, /onClick=\{\(event\) => event\.stopPropagation\(\)\}/);
  assert.match(page, /onClick=\{closeDeleteDialog\} disabled=\{deletingBatch !== null\}>Cancel/);
});

test("batch confirmation explains what is deleted and what patient data is preserved", () => {
  assert.match(page, /patient-to-batch links/);
  assert.match(page, /Queued jobs will be cancelled/);
  assert.match(page, /Patient records, encounters, uploaded documents, summaries, and generated PDFs will be preserved/);
  assert.match(page, /A batch cannot be deleted while a patient is actively processing/);
});
