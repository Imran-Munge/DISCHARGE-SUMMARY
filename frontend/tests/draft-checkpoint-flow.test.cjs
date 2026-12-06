const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

async function loadHelper() {
  return import("../src/app/lib/draft-checkpoint-flow.js");
}

test("saveDraftCheckpoint confirms a valid 200 OK checkpoint response", async () => {
  const { saveDraftCheckpoint } = await loadHelper();
  const calls = [];
  const result = await saveDraftCheckpoint({
    apiBase: "http://127.0.0.1:8000",
    encounterId: "enc-123",
    fetchFn: async (url, init) => {
      calls.push({ url, init });
      return new Response(
        JSON.stringify({
          encounter_id: "enc-123",
          normalized_status: "success",
          has_clinical_data: true,
          normalization_available: true,
          source_references: ["doc-1#p1"],
          warnings: ["Minor omission"],
          errors: [],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    },
  });

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "http://127.0.0.1:8000/v1/encounters/enc-123/doctor-review/draft");
  assert.equal(calls[0].init.method, "POST");
  assert.equal(calls[0].init.credentials, "include");
  assert.equal(result.ok, true);
  assert.equal(result.checkpoint.encounter_id, "enc-123");
  assert.equal(result.checkpoint.normalized_status, "success");
  assert.equal(result.checkpoint.has_clinical_data, true);
  assert.deepEqual(result.checkpoint.source_references, ["doc-1#p1"]);
  assert.equal(result.message, "Draft saved successfully.");
});

test("saveDraftCheckpoint does not confirm success when response encounter_id mismatches", async () => {
  const { saveDraftCheckpoint } = await loadHelper();
  const result = await saveDraftCheckpoint({
    apiBase: "http://127.0.0.1:8000",
    encounterId: "enc-123",
    fetchFn: async () =>
      new Response(
        JSON.stringify({
          encounter_id: "enc-other",
          normalized_status: "success",
          has_clinical_data: true,
          normalization_available: true,
          source_references: [],
          warnings: [],
          errors: [],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      ),
  });

  assert.equal(result.ok, false);
  assert.match(result.message, /did not match this encounter/);
});

test("saveDraftCheckpoint surfaces backend HTTP error detail instead of a misleading connection error", async () => {
  const { saveDraftCheckpoint } = await loadHelper();
  const result = await saveDraftCheckpoint({
    apiBase: "http://127.0.0.1:8000",
    encounterId: "enc-123",
    fetchFn: async () =>
      new Response(
        JSON.stringify({ detail: "Cannot save as draft: clinical normalization failed." }),
        { status: 400, headers: { "Content-Type": "application/json" } }
      ),
  });

  assert.equal(result.ok, false);
  assert.equal(result.message, "Cannot save as draft: clinical normalization failed.");
  assert.doesNotMatch(result.message, /Check your connection/);
});

test("saveDraftCheckpoint reports connection failure only on network rejection and handles 401", async () => {
  const { saveDraftCheckpoint } = await loadHelper();

  const networkResult = await saveDraftCheckpoint({
    apiBase: "http://127.0.0.1:8000",
    encounterId: "enc-123",
    fetchFn: async () => {
      throw new TypeError("Failed to fetch");
    },
  });
  assert.equal(networkResult.ok, false);
  assert.match(networkResult.message, /Check your connection and try again/);

  let unauthorizedCalled = false;
  const authResult = await saveDraftCheckpoint({
    apiBase: "http://127.0.0.1:8000",
    encounterId: "enc-123",
    onUnauthorized: () => {
      unauthorizedCalled = true;
    },
    fetchFn: async () => new Response(null, { status: 401 }),
  });
  assert.equal(authResult.ok, false);
  assert.equal(authResult.unauthorized, true);
  assert.equal(unauthorizedCalled, true);
});

test("CreateSummaryClient saveDraft delegates to saveDraftCheckpoint and gates success state on result.ok", () => {
  const clientPath = path.join(__dirname, "../src/app/create-summary/CreateSummaryClient.tsx");
  const source = fs.readFileSync(clientPath, "utf8");
  assert.match(source, /import\s+\{\s*saveDraftCheckpoint\s*\}\s+from\s+"@\/app\/lib\/draft-checkpoint-flow\.js"/);
  assert.match(source, /const result = await saveDraftCheckpoint\(/);
  assert.match(source, /if \(!result\.ok\) \{\s*setNotice\(result\.message\);\s*return;\s*\}/);
  assert.match(source, /showSuccessToast\("Draft saved successfully\."\)/);
});
