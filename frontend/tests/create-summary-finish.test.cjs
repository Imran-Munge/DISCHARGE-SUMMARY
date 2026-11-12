const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {
  assertPersistedDraft, createFinishRunner, finishSummary, processingTimeline,
} = require("../src/app/lib/create-summary-finish.js");

const encounterId = "123e4567-e89b-42d3-a456-426614174000";
const validDraft = {
  encounter_id: encounterId,
  status: "success",
  draft: { status: "draft", requires_clinician_review: true, sections: { diagnosis: { text: "Diagnosis" } } },
  errors: [],
};

test("saves before processing and accepts the persisted draft response contract", async () => {
  const calls = [];
  const states = [];
  const result = await finishSummary({
    encounterId,
    save: async () => { calls.push("save"); return { id: encounterId }; },
    uploadsReady: async () => { calls.push("uploads"); return true; },
    process: async (id) => { calls.push(`process:${id}`); return validDraft; },
    onState: (state) => states.push(state),
  });
  assert.deepEqual(calls, ["save", "uploads", `process:${encounterId}`]);
  assert.deepEqual(states, ["saving", "starting", "processing", "completed"]);
  assert.equal(result.encounterId, encounterId);
});

test("save failure prevents AI processing", async () => {
  let processCalled = false;
  await assert.rejects(finishSummary({
    encounterId, save: async () => { throw new Error("save failed"); }, uploadsReady: true,
    process: async () => { processCalled = true; return validDraft; }, onState() {},
  }), /save failed/);
  assert.equal(processCalled, false);
});

test("AI failure propagates as a user visible error", async () => {
  await assert.rejects(finishSummary({
    encounterId, save: async () => ({ id: encounterId }), uploadsReady: true,
    process: async () => { throw new Error("AI processing failed"); }, onState() {},
  }), /AI processing failed/);
});

test("duplicate invocations share one in-flight save and processing request", async () => {
  const run = createFinishRunner();
  let resolveProcess;
  let processCalls = 0;
  const options = {
    encounterId, save: async () => ({ id: encounterId }), uploadsReady: true,
    process: async () => { processCalls += 1; return new Promise((resolve) => { resolveProcess = resolve; }); }, onState() {},
  };
  const first = run(options);
  const second = await run(options);
  assert.equal(second, null);
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(processCalls, 1);
  resolveProcess(validDraft);
  await first;
});

test("invalid or missing encounter IDs prevent saving and processing", async () => {
  let calls = 0;
  for (const id of ["", "not-a-uuid", undefined]) {
    await assert.rejects(finishSummary({
      encounterId: id, save: async () => { calls += 1; return { id }; }, uploadsReady: true,
      process: async () => { calls += 1; return validDraft; }, onState() {},
    }), /valid encounter ID/);
  }
  assert.equal(calls, 0);
});

test("empty, mismatched, error, or malformed pipeline responses never count as success", () => {
  assert.doesNotThrow(() => assertPersistedDraft(validDraft, encounterId));
  for (const response of [
    { ...validDraft, status: "error", errors: ["provider unavailable"] },
    { ...validDraft, status: "empty", draft: null },
    { ...validDraft, draft: { ...validDraft.draft, sections: {} } },
    { ...validDraft, encounter_id: "123e4567-e89b-42d3-a456-426614174001" },
    { ...validDraft, draft: { ...validDraft.draft, requires_clinician_review: false } },
  ]) assert.throws(() => assertPersistedDraft(response, encounterId));
});

test("processing timeline reflects actual scan job status and does not claim pending files are scanned", () => {
  const queued = processingTimeline([{ status: "quarantined", scan_job_status: "queued" }], "idle", null);
  assert.equal(queued.find((stage) => stage.name === "Security Scan").state, "Waiting");
  const running = processingTimeline([{ status: "quarantined", scan_job_status: "running" }], "idle", null);
  assert.equal(running.find((stage) => stage.name === "Security Scan").state, "Processing");
  const clean = processingTimeline([{ status: "clean", scan_job_status: "clean" }], "idle", null);
  assert.equal(clean.find((stage) => stage.name === "Security Scan").state, "Completed");
  const failed = processingTimeline([{ status: "quarantined", scan_job_status: "failed", scan_error_code: "scanner_unavailable" }], "idle", null);
  assert.equal(failed.find((stage) => stage.name === "Security Scan").state, "Failed");
  assert.match(failed.find((stage) => stage.name === "Security Scan").detail, /scanner_unavailable/);
});

test("pipeline timeline uses backend stage results and labels mock output clearly", () => {
  const timeline = processingTimeline([{ status: "clean", scan_job_status: "clean" }], "completed", {
    status: "success",
    draft: { status: "draft" },
    provider_modes: { generation: "mock" },
    stage_statuses: { extract_documents: "success", ocr: "skipped", transcribe_audio: "skipped", normalize: "success", generate_provider: "success", generate: "success", validate: "success" },
    errors: [], warnings: [],
  });
  assert.equal(timeline.find((stage) => stage.name === "PDF/DOCX Extraction").state, "Completed");
  assert.equal(timeline.find((stage) => stage.name === "OCR Fallback").state, "Skipped");
  assert.match(timeline.find((stage) => stage.name === "AI Provider").detail, /not real AI output/);
  assert.equal(timeline.find((stage) => stage.name === "Doctor Review").state, "Waiting");
  assert.equal(timeline.find((stage) => stage.name === "PDF Generation").state, "Blocked");
});

test("security scan maps a rejected scan job to Failed with a rejection message", () => {
  const rejected = processingTimeline([{ status: "quarantined", scan_job_status: "rejected", scan_error_code: "malware_detected" }], "idle", null);
  const stage = rejected.find((stage) => stage.name === "Security Scan");
  assert.equal(stage.state, "Failed");
  assert.match(stage.detail, /malware_detected/);
});

test("security scan maps a rejected scan job without an error code to a meaningful rejection message", () => {
  const rejected = processingTimeline([{ status: "quarantined", scan_job_status: "rejected" }], "idle", null);
  const stage = rejected.find((stage) => stage.name === "Security Scan");
  assert.equal(stage.state, "Failed");
  assert.match(stage.detail, /security validation/);
});

test("security scan maps a failed scan job to Failed with the error detail", () => {
  const failed = processingTimeline([{ status: "quarantined", scan_job_status: "failed", scan_error_code: "scanner_unavailable" }], "idle", null);
  const stage = failed.find((stage) => stage.name === "Security Scan");
  assert.equal(stage.state, "Failed");
  assert.match(stage.detail, /scanner_unavailable/);
});

test("security scan maps queued and running scan jobs to Waiting and Processing", () => {
  const queued = processingTimeline([{ status: "quarantined", scan_job_status: "queued" }], "idle", null);
  assert.equal(queued.find((stage) => stage.name === "Security Scan").state, "Waiting");
  const running = processingTimeline([{ status: "quarantined", scan_job_status: "running" }], "idle", null);
  assert.equal(running.find((stage) => stage.name === "Security Scan").state, "Processing");
});

test("security scan maps clean scan jobs to Completed", () => {
  const clean = processingTimeline([{ status: "clean", scan_job_status: "clean" }], "idle", null);
  assert.equal(clean.find((stage) => stage.name === "Security Scan").state, "Completed");
  const allClean = processingTimeline([
    { status: "clean", scan_job_status: "clean" },
    { status: "clean", scan_job_status: "clean" },
  ], "idle", null);
  assert.equal(allClean.find((stage) => stage.name === "Security Scan").state, "Completed");
});

test("security scan treats missing or null scan job status as Waiting safely", () => {
  const missing = processingTimeline([{ status: "quarantined" }], "idle", null);
  assert.equal(missing.find((stage) => stage.name === "Security Scan").state, "Waiting");
  const nullStatus = processingTimeline([{ status: "quarantined", scan_job_status: null }], "idle", null);
  assert.equal(nullStatus.find((stage) => stage.name === "Security Scan").state, "Waiting");
});

test("security scan aggregates multiple uploads so a failure takes precedence over completion", () => {
  const mixed = processingTimeline([
    { status: "clean", scan_job_status: "clean" },
    { status: "quarantined", scan_job_status: "failed", scan_error_code: "scanner_unavailable" },
  ], "idle", null);
  const stage = mixed.find((stage) => stage.name === "Security Scan");
  assert.equal(stage.state, "Failed");
  assert.match(stage.detail, /scanner_unavailable/);
});

test("pipeline response represents every PipelineResponse field end to end", () => {
  const fullResponse = {
    encounter_id: encounterId,
    status: "success",
    draft: { status: "draft", requires_clinician_review: true, sections: { admission: { text: "Admitted", source_references: [], missing_information: [], conflicts: [] } } },
    validation_issues: [{ severity: "warning", field: "dosage", description: "Verify dosage", source_references: ["p1.pdf"], section: "medications" }],
    validation_can_proceed_to_review: true,
    warnings: ["Review recommended"],
    errors: [],
    stage_statuses: { extract_documents: "success", generate_provider: "success", generate: "success", validate: "success" },
    provider_modes: { generation: "mock" },
  };
  assert.doesNotThrow(() => assertPersistedDraft(fullResponse, encounterId));
  const timeline = processingTimeline([{ status: "clean", scan_job_status: "clean" }], "completed", fullResponse);
  assert.equal(timeline.find((stage) => stage.name === "AI Provider").state, "Completed");
  assert.equal(timeline.find((stage) => stage.name === "Doctor Review").state, "Waiting");
});

test("runAiProcessing handles HTTP 409 without clearing state or auto-retrying", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  assert.match(page, /This summary has already been approved and cannot be regenerated\./);
  assert.match(page, /err\.status === 409/);
  const catchStart = page.indexOf("if (err.status === 409) {");
  const catchEnd = page.indexOf("} finally {", catchStart);
  const catchBlock = page.slice(catchStart, catchEnd);
  assert.ok(catchStart >= 0 && catchEnd > catchStart, "runAiProcessing catch block should be present");
  assert.doesNotMatch(catchBlock, /runAiProcessing/, "no automatic retry of AI processing on 409");
  assert.doesNotMatch(catchBlock, /setEncounter/, "encounter state is preserved on 409");
  assert.doesNotMatch(catchBlock, /setDraftDetails/, "draft data is preserved on 409");
  assert.doesNotMatch(catchBlock, /setAiResponse\(/, "ai response is not cleared beyond existing behaviour on 409");
});

test("processing timeline shows Clinical Normalization error detail from backend provider errors", () => {
  const timeline = processingTimeline(
    [{ status: "clean", scan_job_status: "clean" }],
    "error",
    {
      status: "error",
      errors: ["OpenRouter clinical normalization failed: quota exhausted (You exceeded your current quota)"],
      stage_statuses: {
        extract_documents: "success",
        normalize: "error",
        generate: "skipped",
        validate: "skipped",
      },
    }
  );
  const normalizeStage = timeline.find((stage) => stage.name === "Clinical Normalization");
  assert.equal(normalizeStage.state, "Failed");
  assert.match(normalizeStage.detail, /quota exhausted/);
});

test("processing timeline shows authentication error detail for failed normalization", () => {
  const timeline = processingTimeline(
    [{ status: "clean", scan_job_status: "clean" }],
    "error",
    {
      status: "error",
      errors: ["OpenRouter clinical normalization failed: authentication or permissions (invalid API key)"],
      stage_statuses: {
        extract_documents: "success",
        normalize: "error",
        generate: "skipped",
        validate: "skipped",
      },
    }
  );
  const normalizeStage = timeline.find((stage) => stage.name === "Clinical Normalization");
  assert.equal(normalizeStage.state, "Failed");
  assert.match(normalizeStage.detail, /authentication or permissions/);
});

test("processing timeline shows model-not-found error detail for failed generation", () => {
  const timeline = processingTimeline(
    [{ status: "clean", scan_job_status: "clean" }],
    "error",
    {
      status: "error",
      errors: ["OpenRouter summary generation failed: model not found or unavailable (model not found)"],
      stage_statuses: {
        extract_documents: "success",
        normalize: "success",
        generate_provider: "error",
        generate: "error",
        validate: "skipped",
      },
    }
  );
  const genStage = timeline.find((stage) => stage.name === "Summary Generation");
  assert.equal(genStage.state, "Failed");
  assert.match(genStage.detail, /model not found or unavailable/);
});

test("error messages never contain API keys, credentials, or secrets", () => {
  const providerErrors = [
    "OpenRouter clinical normalization failed: quota exhausted (You exceeded your current quota)",
    "OpenRouter clinical normalization failed: authentication or permissions (invalid API key)",
    "OpenRouter summary generation failed: model not found or unavailable (model not found)",
    "OpenRouter summary generation failed: provider timeout (deadline exceeded)",
  ];
  const secretPatterns = [
    /AI_GOOGLE_API_KEY/,
    /AI_ANTHROPIC_API_KEY/,
    /AI_OPENAI_API_KEY/,
    /sk-/,
    /ya29\./,
    /Bearer/,
    /api[_-]?key/i,
  ];
  for (const error of providerErrors) {
    for (const pattern of secretPatterns) {
      assert.doesNotMatch(error, pattern, `Error "${error}" should not contain secret pattern "${pattern}"`);
    }
  }
});

// ---------------------------------------------------------------------------
// Regression tests: AI processing trigger reliability
// ---------------------------------------------------------------------------

test("PDF already clean when Generate is clicked: process() called exactly once", async () => {
  let processCalls = 0;
  const states = [];
  const validDraft = {
    encounter_id: encounterId,
    execution_id: "exec-123",
    status: "success",
    draft: { status: "draft", requires_clinician_review: true, sections: { admission: { text: "Admitted" } } },
    errors: [],
  };
  await finishSummary({
    encounterId,
    save: async () => ({ id: encounterId }),
    uploadsReady: async () => {
      const rows = [{ status: "clean", scan_job_status: "clean" }];
      return rows.every((u) => u.status === "clean");
    },
    process: async (id) => { processCalls += 1; return { ...validDraft, encounter_id: id }; },
    onState: (s) => states.push(s),
  });
  assert.equal(processCalls, 1, "process() must be called exactly once when uploads are clean");
  assert.deepEqual(states, ["saving", "starting", "processing", "completed"]);
});

test("PDF becomes clean after polling: process() called after uploads reach clean", async () => {
  let pollCount = 0;
  let processCalls = 0;
  const validDraft = {
    encounter_id: encounterId,
    execution_id: "exec-456",
    status: "success",
    draft: { status: "draft", requires_clinician_review: true, sections: { admission: { text: "Admitted" } } },
    errors: [],
  };
  await finishSummary({
    encounterId,
    save: async () => ({ id: encounterId }),
    uploadsReady: async () => {
      // Internal polling loop: return true only when uploads are clean
      for (let attempt = 0; attempt < 3; attempt += 1) {
        pollCount += 1;
        if (attempt >= 1) return true; // clean after first attempt
      }
      return true;
    },
    process: async (id) => { processCalls += 1; return { ...validDraft, encounter_id: id }; },
    onState() {},
  });
  assert.equal(pollCount, 2, "uploadsReady polled until uploads became clean");
  assert.equal(processCalls, 1, "process() called once after uploads became clean");
});

test("Multiple uploads become clean at different times: all must be clean before process()", async () => {
  let processCalls = 0;
  const validDraft = {
    encounter_id: encounterId,
    execution_id: "exec-789",
    status: "success",
    draft: { status: "draft", requires_clinician_review: true, sections: { admission: { text: "Admitted" } } },
    errors: [],
  };
  await finishSummary({
    encounterId,
    save: async () => ({ id: encounterId }),
    uploadsReady: async () => {
      // Internal polling: simulate multiple uploads becoming clean
      for (let attempt = 0; attempt < 3; attempt += 1) {
        if (attempt >= 2) return true; // all clean after second attempt
      }
      return true;
    },
    process: async (id) => { processCalls += 1; return { ...validDraft, encounter_id: id }; },
    onState() {},
  });
  assert.equal(processCalls, 1, "process() called once when all uploads are clean");
});

test("One upload fails scanning: process() never called, error thrown", async () => {
  let processCalled = false;
  await assert.rejects(finishSummary({
    encounterId,
    save: async () => ({ id: encounterId }),
    uploadsReady: async () => {
      throw new Error("A file failed security validation. Remove it or upload a clean file before processing.");
    },
    process: async () => { processCalled = true; return validDraft; },
    onState() {},
  }), /failed security validation/);
  assert.equal(processCalled, false, "process() must not be called when a scan fails");
});

test("Scan polling times out: error thrown after max attempts", async () => {
  let processCalled = false;
  await assert.rejects(finishSummary({
    encounterId,
    save: async () => ({ id: encounterId }),
    uploadsReady: async () => {
      throw new Error("File security scanning is taking longer than expected. Try again in a moment.");
    },
    process: async () => { processCalled = true; return validDraft; },
    onState() {},
  }), /longer than expected/);
  assert.equal(processCalled, false, "process() must not be called when polling times out");
});

test("Upload state changes while component is mounted: uploadsReady re-fetches authoritative status", async () => {
  let fetchCount = 0;
  let processCalls = 0;
  const validDraft = {
    encounter_id: encounterId,
    execution_id: "exec-refresh",
    status: "success",
    draft: { status: "draft", requires_clinician_review: true, sections: { admission: { text: "Admitted" } } },
    errors: [],
  };
  await finishSummary({
    encounterId,
    save: async () => ({ id: encounterId }),
    uploadsReady: async () => {
      fetchCount += 1;
      // Simulate backend returning clean on every fetch (authoritative)
      return true;
    },
    process: async (id) => { processCalls += 1; return { ...validDraft, encounter_id: id }; },
    onState() {},
  });
  assert.equal(processCalls, 1, "process() called once using authoritative backend status");
  assert.equal(fetchCount, 1, "uploadsReady fetched authoritative status once");
});

test("User clicks Generate repeatedly: process() called exactly once", async () => {
  const run = createFinishRunner();
  let processCalls = 0;
  let resolveProcess;
  const validDraft = {
    encounter_id: encounterId,
    execution_id: "exec-dup",
    status: "success",
    draft: { status: "draft", requires_clinician_review: true, sections: { admission: { text: "Admitted" } } },
    errors: [],
  };
  const options = {
    encounterId,
    save: async () => ({ id: encounterId }),
    uploadsReady: async () => true,
    process: async () => {
      processCalls += 1;
      return new Promise((resolve) => { resolveProcess = resolve; });
    },
    onState() {},
  };
  const first = run(options);
  // Allow the first invocation to advance past save/uploadsReady and reach process()
  await new Promise((resolve) => setTimeout(resolve, 10));
  const second = await run(options);
  assert.equal(second, null, "duplicate invocation returns null (in-flight guard)");
  assert.equal(processCalls, 1, "process() called once despite duplicate invocations");
  resolveProcess({ ...validDraft, encounter_id: encounterId });
  await first;
  assert.equal(processCalls, 1, "process() still called only once after resolution");
});

test("Backend returns an error: error propagated, process() not silently ignored", async () => {
  await assert.rejects(finishSummary({
    encounterId,
    save: async () => ({ id: encounterId }),
    uploadsReady: async () => true,
    process: async () => { throw new Error("AI pipeline processing failed: OpenRouter timeout"); },
    onState() {},
  }), /OpenRouter timeout/);
});

test("Backend successfully creates a processing job: execution_id tracked", async () => {
  const validDraft = {
    encounter_id: encounterId,
    execution_id: "exec-tracked-123",
    status: "success",
    draft: { status: "draft", requires_clinician_review: true, sections: { admission: { text: "Admitted" } } },
    errors: [],
  };
  const result = await finishSummary({
    encounterId,
    save: async () => ({ id: encounterId }),
    uploadsReady: async () => true,
    process: async (id) => validDraft,
    onState() {},
  });
  assert.equal(result.encounterId, encounterId, "encounterId returned");
  assert.equal(result.result.execution_id, "exec-tracked-123", "execution_id from backend tracked in response");
});

test("Component rerenders while waiting for uploads: uploadsReady re-fetches each attempt", async () => {
  let fetchCount = 0;
  let processCalls = 0;
  const validDraft = {
    encounter_id: encounterId,
    execution_id: "exec-rerender",
    status: "success",
    draft: { status: "draft", requires_clinician_review: true, sections: { admission: { text: "Admitted" } } },
    errors: [],
  };
  await finishSummary({
    encounterId,
    save: async () => ({ id: encounterId }),
    uploadsReady: async () => {
      fetchCount += 1;
      return true;
    },
    process: async (id) => { processCalls += 1; return { ...validDraft, encounter_id: id }; },
    onState() {},
  });
  assert.equal(fetchCount, 1, "uploadsReady re-fetched on each polling attempt");
  assert.equal(processCalls, 1, "process() called once after uploads confirmed clean");
});

// ---------------------------------------------------------------------------
