const test = require("node:test");
const assert = require("node:assert/strict");
const { summarizeBatch, matchesBatchFilter } = require("../src/app/lib/batch-progress.js");

function batch(status, itemStatuses) {
  return {
    id: "batch-123",
    status,
    items: itemStatuses.map((itemStatus, index) => ({
      status: itemStatus,
      patient: { name: `Patient ${index + 1}`, patient_code: `PT-${index + 1}` },
      encounter: { encounter_number: `ENC-${index + 1}` },
    })),
  };
}

test("summarizes independent patient progress without counting queued as completed", () => {
  assert.deepEqual(
    summarizeBatch(batch("processing", ["completed", "processing", "queued", "failed"])),
    {
      total: 4,
      completed: 1,
      processing: 1,
      queued: 1,
      failed: 1,
      cancelled: 0,
      percent: 25,
      active: true,
      needsAttention: true,
    }
  );
});

test("handles empty batches without division by zero", () => {
  assert.equal(summarizeBatch(batch("created", [])).percent, 0);
  assert.equal(summarizeBatch(batch("created", [])).total, 0);
});

test("filters active, ready, completed and attention batches", () => {
  const active = batch("processing", ["processing"]);
  const ready = batch("created", ["selected"]);
  const completed = batch("completed", ["completed"]);
  const attention = batch("partially_failed", ["completed", "failed"]);

  assert.equal(matchesBatchFilter(active, "active"), true);
  assert.equal(matchesBatchFilter(ready, "ready"), true);
  assert.equal(matchesBatchFilter(completed, "completed"), true);
  assert.equal(matchesBatchFilter(attention, "attention"), true);
  assert.equal(matchesBatchFilter(active, "completed"), false);
});

test("searches batch reference, patient name and patient code without exposing encounter numbers", () => {
  const record = batch("processing", ["processing"]);
  assert.equal(matchesBatchFilter(record, "all", "batch-123"), true);
  assert.equal(matchesBatchFilter(record, "all", "patient 1"), true);
  assert.equal(matchesBatchFilter(record, "all", "pt-1"), true);
  assert.equal(matchesBatchFilter(record, "all", "enc-1"), false);
  assert.equal(matchesBatchFilter(record, "all", "not-present"), false);
});

test("cancelled patients are not counted as completed", () => {
  const summary = summarizeBatch(batch("cancelled", ["completed", "cancelled"]));
  assert.equal(summary.completed, 1);
  assert.equal(summary.cancelled, 1);
  assert.equal(summary.percent, 50);
});
