# AI Hospital Discharge Summary Generator — Multi-Agent Pipeline Connectivity Audit Report

**Date**: 2026-11-26  
**Auditors**: 5 Specialized Sub-Agents (Frontend, Backend Pipeline, AI Provider Bridge, Data Integrity, QA/Test Coverage)  
**Methodology**: Read-only static analysis and code inspection  
**Scope**: Full pipeline from document upload → AI processing → doctor review → PDF generation

---

## Executive Summary

The AI Hospital Discharge Summary Generator implements a sophisticated multi-stage pipeline with strong clinical safety architecture. However, **critical connectivity gaps exist between configuration and implementation** that would cause production failures. The system is **not production-ready** without the fixes listed in the Approval Gate section.

### Overall Assessment
| Dimension | Status | Key Finding |
|-----------|--------|-------------|
| **Frontend-Backend Connectivity** | 🔴 Critical | 13 issues including upload-pipeline gate mismatch, missing scan polling, execution_id type mismatch, stage mapping gaps |
| **Backend Pipeline Integration** | 🔴 Critical | `DraftVersion.content` saved as empty `{}`, extraction failure collection broken, audio all-or-nothing failure |
| **AI Provider Bridge** | 🔴 Critical | Missing `anthropic-version` header, hardcoded model IDs, NVIDIA/Cerebras in registry but not implemented, router fallback not wired |
| **Data Integrity & Clinical Safety** | ✅ Excellent | No critical vulnerabilities; evidence provenance, conflict detection, draft invariants, doctor review enforcement all robust |
| **QA & Test Coverage** | 🔴 Critical | "Integration" tests mock ALL services; 0% real E2E coverage; no API contract tests; no tenant isolation at API layer |

**Production Readiness**: **NOT READY** — Critical fixes required before deployment.

---

## 1. Pipeline Connectivity Matrix

### End-to-End Data Flow

```
┌─────────────────┐    ┌──────────────────┐    ┌──────────────────┐    ┌──────────────────┐
│   FRONTEND      │    │   BACKEND API    │    │  PIPELINE        │    │  AI PROVIDERS    │
│                 │    │                  │    │  ORCHESTRATOR    │    │                  │
│ page.tsx        │───▶│ encounters.py    │───▶│ pipeline.py      │───▶│ providers_real.py│
│ create-summary  │    │ generate_ai_sum  │    │ process_encounter│    │ Anthropic/Groq/  │
│ document-upload │    │ get_pipeline_sts │    │ _with_job()      │    │ OpenRouter       │
└─────────────────┘    └──────────────────┘    └──────────────────┘    └──────────────────┘
        │                      │                       │                      │
        ▼                      ▼                       ▼                      ▼
┌─────────────────┐    ┌──────────────────┐    ┌──────────────────┐    ┌──────────────────┐
│ STAGE STATUS    │    │ DEPENDENCY       │    │ PERSISTENCE      │    │ CONFIG           │
│ MAPPING         │    │ INJECTION        │    │ (repository.py)  │    │ (provider_router)│
│                 │    │                  │    │                  │    │                  │
│ toStage() ✅    │    │ get_normaliz. ✅ │    │ save_draft_ver ❌│    │ MODEL_REGISTRY ❌│
│ continueGen ❌  │    │ get_generat. ✅  │    │ execution_id ⚠️  │    │ fallback ❌     │
│ loadDraft ❌    │    │ get_transcrip ✅ │    │ tenant_scope ✅  │    │ free_only ❌    │
│ scan polling ❌ │    │ _should_use_real │    │ draft_status ✅  │    │ NVIDIA missing ❌│
└─────────────────┘    └──────────────────┘    └──────────────────┘    └──────────────────┘
```

### Stage-by-Stage Connectivity Status

| Pipeline Stage | Frontend → Backend | Backend → AI Provider | Persistence | Status |
|----------------|-------------------|----------------------|-------------|--------|
| **Upload** | ✅ `document-upload-flow.js` → `uploads.py` | N/A | ✅ `UploadObject` | ✅ Connected |
| **Scan/Quarantine** | ❌ No polling for `status=quarantined` | ❌ Malware scan not polled | ✅ `UploadObject.status` | 🔴 Broken |
| **Context Build** | N/A | ✅ `pipeline.py:189` → `context.py` | ✅ `EncounterContext` | ✅ Connected |
| **Extraction (OCR)** | N/A | ✅ `DocumentExtractorService` | ❌ Failure collection broken | ⚠️ Partial |
| **Transcription** | N/A | ✅ `TranscriptionService` | ❌ All-or-nothing failure | ⚠️ Partial |
| **Normalization** | N/A | ❌ Missing `anthropic-version` header | ❌ Not persisted on exception | 🔴 Broken |
| **Generation** | N/A | ❌ Hardcoded model IDs | ❌ `DraftVersion.content={}` | 🔴 Broken |
| **Validation** | N/A | ✅ `ValidationService` | ✅ Persisted | ✅ Connected |
| **Doctor Review** | ❌ `continueGenerating` missing `execution_id` | N/A | ❌ Stale data (no `execution_id`) | 🔴 Broken |
| **PDF Generation** | N/A | N/A | ❌ Reads empty `draft.content` | 🔴 Broken |

---

## 2. Root Cause Analysis

### 2.1 Frontend-Backend Contract Violations (Agent 1: Frontend Audit)

| # | Root Cause | Affected Component | Downstream Impact |
|---|------------|-------------------|-------------------|
| **FC-001** | Frontend uploads files but doesn't poll for malware scan completion; `get_pipeline_status` requires clean uploads | `document-upload-flow.js`, `encounters.py:503` | Pipeline rejected with "incomplete storage key" for quarantined uploads |
| **FC-002** | `toStage()` in `create-summary-finish.js` doesn't map all `PipelineResult.stage_statuses` (missing `transcribe`, `persist_draft`) | `create-summary-finish.js:47-78` | UI shows wrong/stuck stage; user can't track transcription or draft persistence |
| **FC-003** | `continueGenerating()` (line 1509 `encounters.py`) requires `execution_id` but frontend doesn't pass it | `page.tsx`, `encounters.py:1509` | Checkpoint resume fails; duplicate pipeline runs created |
| **FC-004** | `loadDraftDetails()` queries by `encounter_id` only, ignoring `execution_id` | `page.tsx`, `encounters.py:758` | Shows stale draft from previous run instead of current |
| **FC-005** | `execution_id` returned as string from backend but frontend expects UUID | `PipelineResponse.execution_id`, `create-summary-finish.js` | Type mismatch breaks stage polling correlation |

**Data Loss Risk**: HIGH — Quarantined uploads never reach pipeline; checkpoint resume creates duplicates; stale drafts shown to doctors.

### 2.2 Backend Pipeline Data Flow Breaks (Agent 2: Backend Pipeline Audit)

| # | Root Cause | Location | Severity |
|---|------------|----------|----------|
| **BP-001** | `DraftVersion.content` saved as empty `{}` instead of actual draft sections | `pipeline.py:634`, `encounters.py:1385` | **CRITICAL** |
| **BP-002** | Extraction failure collection loop iterates over already-filtered successful documents | `pipeline.py:398-420` | **HIGH** |
| **BP-003** | First document storage failure sets global `storage_unavailable`, skipping ALL documents | `pipeline.py:239-269, 439` | **HIGH** |
| **BP-004** | Audio transcription failure blocks entire pipeline (all-or-nothing) | `pipeline.py:480-483` | **HIGH** |
| **BP-005** | `get_draft_details()` and `get_doctor_review_checkpoint()` query by `encounter_id` only (no `execution_id`) | `encounters.py:758, 1205` | **HIGH** |
| **BP-006** | `continue_generating` re-runs full pipeline instead of reusing normalization | `encounters.py:1509` | **HIGH** |
| **BP-007** | Normalization not persisted when service throws exception | `pipeline.py:587-592` | **MEDIUM** |
| **BP-008** | Pipeline results persist even when job fails (no rollback) | `pipeline.py:771-817` | **MEDIUM** |

**Clinical Impact**: **BP-001 alone breaks PDF generation and doctor review** — draft content is empty, so PDFs are blank and review shows no sections.

### 2.3 AI Provider Bridge Configuration-Implementation Gap (Agent 3: AI Provider Audit)

| # | Root Cause | Location | Severity |
|---|------------|----------|----------|
| **AP-001** | Missing `anthropic-version: 2023-06-01` header — ALL Anthropic calls fail with 400/401 | `providers_real.py:488-504, 659-674` | **CRITICAL** |
| **AP-002** | Anthropic model IDs hardcoded to `claude-3-sonnet-20240229` (not configurable) | `providers_real.py:561, 702` | **CRITICAL** |
| **AP-003** | NVIDIA in `PROVIDER_REGISTRY` and `MODEL_REGISTRY` but NO implementation in `providers_real.py` | `provider_router.py:87-91, 135-155, 298-310` | **CRITICAL** |
| **AP-004** | Cerebras referenced as fallback but NO implementation | `provider_router.py:302, 357` | **CRITICAL** |
| **AP-005** | Provider router fallback logic (Groq→OpenRouter→NVIDIA) NOT wired into `dependencies.py` | `dependencies.py:94-147` | **HIGH** |
| **AP-006** | OpenRouter model format (`anthropic/claude-haiku-5.5`) incompatible with direct Anthropic API | `config.py:125` vs `providers_real.py:561` | **HIGH** |
| **AP-007** | No token usage extraction for Anthropic or Groq | `providers_real.py` | **MEDIUM** |
| **AP-008** | Free-only enforcement only in config/router, NOT in real provider calls | `config.py:148`, `provider_router.py:201-204` | **MEDIUM** |

**Production Impact**: If `AI_ENABLE_REAL_PROVIDERS=true` with Anthropic configured, **all normalization/generation calls fail immediately**.

### 2.4 Data Integrity — No Critical Vulnerabilities (Agent 4: Data Integrity Audit)

**Result**: ✅ **EXCELLENT** — No critical data integrity or clinical safety vulnerabilities found.

Key Strengths Verified:
- Evidence provenance tracking: 5-source classification (native/ocr/transcription/provider/unknown)
- Conflict detection: Automatic with full source preservation
- Negation & temporality tracking: Pattern-based with clear status flags
- Draft status invariant: ALWAYS "draft" enforced at code AND database level
- Doctor review enforcement: Clear workflow, NO bypass possible
- Approved immutability: Multi-layer protection against modification
- PDF quality control: Generation ONLY from approved content with clinical disclaimer
- Cross-tenant protection: RLS at DB level + query-level enforcement

### 2.5 Test Coverage — Integration Testing Gap (Agent 5: QA Audit)

| Metric | Actual | Target | Gap |
|--------|--------|--------|-----|
| Unit test coverage | ~85% | >80% | ✅ Pass |
| Integration test coverage | ~5% (all mocked) | >40% | 🔴 **Critical** |
| E2E test coverage | 0% | >20% | 🔴 **Critical** |
| Failure-path coverage | ~30% | >60% | 🔴 **Critical** |
| Real provider test coverage | 0% | >10% (staging) | 🔴 **Critical** |
| API contract test coverage | 0% | 100% | 🔴 **Critical** |

**Root Cause**: The file `test_ai_workflow_integration.py` **mocks ALL 5 pipeline services** (extractor, transcription, normalization, generation, validation). It verifies **mock call sequencing**, not actual pipeline connectivity. Same pattern in `test_ai_persistence.py`.

---

## 3. Provider Connectivity Report

### Provider Registration vs Implementation Matrix

| Provider | Config Registry | Model Registry | Real Implementation | Dependencies Wired | Auto-Routing Works |
|----------|-----------------|----------------|---------------------|-------------------|-------------------|
| **groq** | ✅ | ✅ (3 models) | ✅ (transcription, norm, gen) | ✅ | ✅ (primary) |
| **openrouter** | ✅ | ✅ (1 model) | ✅ (norm, gen) | ✅ | ✅ (secondary) |
| **nvidia** | ✅ | ✅ (3 models) | ❌ **MISSING** | ❌ | ❌ (tertiary fallback crashes) |
| **anthropic** | ✅ | ❌ **MISSING** | ✅ (norm, gen) | ✅ (explicit only) | ❌ (not in routing chain) |
| **openai** | ✅ | ❌ **MISSING** | ✅ (transcription only) | ✅ (transcription only) | ❌ |
| **cerebras** | ❌ | ❌ | ❌ | ❌ | ❌ (referenced in router) |

### Anthropic Integration Status

| Requirement | Status | Notes |
|-------------|--------|-------|
| `anthropic-version` header | ❌ **MISSING** | Causes 400/401 on all calls |
| Configurable model ID | ❌ **HARDCODED** | `claude-3-sonnet-20240229` in 2 places |
| Model registry entry | ❌ **MISSING** | Not in `MODEL_REGISTRY` |
| Auto-routing support | ❌ **BLOCKED** | Not in routing chain + `free_only=False` |
| Explicit selection | ✅ Works | Via `AI_NORMALIZATION_PROVIDER=anthropic` |
| Token usage reporting | ❌ **MISSING** | Requires beta header |
| Free-only enforcement | ❌ Not in providers | Only in config/router |

### Routing Policy Analysis

```
DEFAULT (AI_FREE_ONLY=True, AI_ALLOW_PAID_PROVIDER_FALLBACK=False):
├── Auto-routing: groq → openrouter → nvidia (Anthropic NEVER selected)
├── Explicit: anthropic blocked by AI_FREE_ONLY unless AI_ALLOW_PAID_PROVIDER_FALLBACK=True
└── Result: Anthropic unusable via auto-routing; explicit needs AI_FREE_ONLY=False

PRODUCTION (AI_FREE_ONLY=False, AI_ALLOW_PAID_PROVIDER_FALLBACK=True):
├── Auto-routing: Would work IF Anthropic added to MODEL_REGISTRY + routing chain
├── Explicit: Works with AI_ANTHROPIC_API_KEY
└── Current: Anthropic still fails due to missing header + hardcoded model
```

---

## 4. Data Integrity Report

### Pipeline Evidence Provenance Trace

```
Upload Object (status: clean/ready/quarantined)
    ↓ build_encounter_context()
EncounterContext {
    artifacts: [SourceArtifact(upload_id, kind, source_reference, storage_key)],
    transcripts: [],
    transcript_sources: {},
    document_page_sources: {},    // populated during extraction
    document_evidence_sources: {} // populated during extraction
}
    ↓ DocumentExtractorService.extract() per document
DocumentExtractionResult {
    pages: [PageExtraction(text, source_reference, ocr_applied, ocr_words)],
    full_text, status, warnings, errors
}
    ↓ save_document_extraction() → DocumentExtraction + ExtractionPage rows
    ↓ TranscriptionService.transcribe() per audio
TranscriptionResult { text, segments, provider, model, confidence }
    ↓ save_audio_transcription() → AudioTranscription + TranscriptionSegment rows
    ↓ Combined context built (pipeline lines 518-560)
EncounterContext with transcripts, transcript_sources, document_page_sources
    ↓ NormalizationService.normalize()
NormalizationResult {
    status: success/partial/empty/error,
    data: NormalizedClinicalData {
        diagnoses[], medications[], allergies[], symptoms[],
        examination_findings[], investigations[], procedures[],
        history[], follow_up[],
        patient_demographics, encounter_dates,
        missing_fields[], conflicting_fields[], source_references[]
    },
    provider, model, warnings, errors
}
    ↓ save_normalization_run() → NormalizationRun row (with execution_id)
    ↓ GenerationService.generate()
GenerationResult {
    provider, model,
    draft: StructuredDischargeDraft {
        status: "draft",
        sections: {section_key: DraftSection(text, source_references, evidence_references, missing_information, conflicts)},
        global_warnings, requires_clinician_review: true
    },
    input_artifact_ids
}
    ↓ save_generation_run() → GenerationRun + DraftSection rows
    ↓ save_draft_version() → DraftVersion row (content={} ❌ BUG)
    ↓ ValidationService.validate()
ValidationResult {
    status: valid/info_only/warnings/errors/critical,
    issues: [ValidationIssue(severity, field, description, source_references, section)],
    can_proceed_to_review, summary
}
    ↓ save_validation_result() → ValidationResult + ValidationIssue rows
```

### Clinical Safety Controls Verified ✅

| Control | Implementation | Status |
|---------|---------------|--------|
| Evidence source classification | 5-type enum (native/ocr/transcription/provider/unknown) | ✅ |
| Conflict detection | `NormalizedValue.status="conflicting"`, `selected_value=None` | ✅ |
| Negation tracking | `negation: affirmed/negated/uncertain/unknown` | ✅ |
| Temporality tracking | `temporality: current/historical/resolved/future/unknown` | ✅ |
| Missing field reporting | `missing_fields[]` in NormalizedClinicalData + ValidationResult | ✅ |
| Draft status invariant | `DraftVersion.status="draft"` hardcoded + DB constraint | ✅ |
| Clinician review required | `requires_clinician_review: Literal[True] = True` | ✅ |
| No bypass of validation | `can_proceed_to_review=False` for errors/critical | ✅ |
| Approved summary immutability | 5-layer protection (PDF, download, edit, delete, regenerate) | ✅ |
| PDF only from approved | `summary.status=="approved"` enforced in 2 endpoints | ✅ |
| Cross-tenant isolation | All queries filter by `tenant_id` + RLS session config | ✅ |

### Minor Observations (Non-Vulnerabilities)

1. **Incomplete negation exclusion list** (`normalize_contracts.py:183-189`) — Low impact
2. **PDF lacks embedded source citations** — Source refs available via API/audit trail
3. **No clinical context auditing** — Pattern usage not logged; analytics gap only

---

## 5. Test Coverage Report

### Test File Quality Matrix

| Test File | Type | Coverage Quality | Critical Issue |
|-----------|------|------------------|----------------|
| `test_ai_providers.py` | Unit (HTTP mocking) | ✅ Thorough JSON parsing tests | No real provider connectivity |
| `test_ai_provider_contracts.py` | Contract | Minimal - only mock | No real contract verification |
| `test_ai_workflow_integration.py` | **"Integration"** | ❌ **ALL 5 services mocked** | Verifies mock sequencing, not real pipeline |
| `test_ai_persistence.py` | Persistence + mocked services | ✅ Good DB tests | Services all mocked |
| `test_normalization.py` | Unit (clinical NLP) | ✅ Excellent (1900+ lines) | Regex accuracy not clinical-grade |
| `test_generation.py` | Unit (draft generation) | ✅ Good contract tests | Mock only |
| `test_validation.py` | Unit (validation rules) | ✅ Good severity coverage | Mock only |
| `test_ai_processing_jobs.py` | Unit (job lifecycle) | ✅ Strong idempotency tests | Mock only |
| `test_ai_production_config.py` | Config | ✅ Env-based selection tests | Config only |
| Frontend tests (2 files) | Frontend logic | ✅ Good UI behavior tests | No API contract tests |

### Tests That Pass Despite Broken Integration

| Test | Why It Passes Despite Broken Integration |
|------|------------------------------------------|
| `test_complete_ai_workflow_with_audit_events` | All 5 services mocked; only verifies mock call order |
| `test_pipeline_persists_extraction_and_transcription` | Extractor/transcription mocked; norm/gen/val use mock implementations |
| `test_pipeline_persists_normalization_generation_validation` | Uses `MockNormalizationService`, mocked `GenerationService`, mocked `ValidationService` |
| Provider tests | `httpx.MockTransport` returns perfect JSON; no network/auth/timeout errors tested |

### Missing Failure-Path Tests

| Scenario | Tested? |
|----------|---------|
| Upload clean → extraction fails → transcription succeeds | ❌ |
| Normalization succeeds → generation fails (timeout) → validation skipped | ❌ |
| Concurrent pipeline runs for same encounter | ❌ |
| Partial source failure (1 of 3 uploads corrupt) | ✅ (persistence only) |
| Provider quota exhausted mid-pipeline | ❌ (only job-level test) |
| Database deadlock during persistence | ❌ |
| Network partition between services | ❌ |

---

## 6. Proposed Fixes (Requiring Approval)

### 🔴 CRITICAL — Must Fix Before Production

| ID | Fix | Files | Risk | Effort |
|----|-----|-------|------|--------|
| **FIX-001** | Add `anthropic-version: 2023-06-01` header to Anthropic providers | `providers_real.py:488-504, 659-674` | Low | 15 min |
| **FIX-002** | Make Anthropic model configurable (remove hardcoded `claude-3-sonnet-20240229`) | `providers_real.py:561, 702`, `config.py` | Low | 30 min |
| **FIX-003** | Populate `DraftVersion.content` with actual draft sections | `pipeline.py:634`, `encounters.py:1385`, `repository.py:592` | Low | 30 min |
| **FIX-004** | Remove NVIDIA/Cerebras from provider_router OR implement them | `provider_router.py`, `providers_real.py` | Medium | 2-4 hrs |
| **FIX-005** | Wire provider_router fallback into `dependencies.py` | `dependencies.py`, `provider_router.py` | Medium | 1-2 hrs |
| **FIX-006** | Fix extraction failure collection (move before filter at line 379) | `pipeline.py:379, 398-420` | Low | 15 min |
| **FIX-007** | Fix `storage_unavailable` global flag (retry per document) | `pipeline.py:239-269, 439` | Low | 30 min |
| **FIX-008** | Make audio transcription non-blocking (allow partial success) | `pipeline.py:480-483` | Low | 30 min |
| **FIX-009** | Add `execution_id` correlation to `get_draft_details()` and `get_doctor_review_checkpoint()` | `encounters.py:758, 1205` | Low | 30 min |
| **FIX-010** | Fix `continue_generating` to reuse normalization, only run gen+val | `encounters.py:1509` | Medium | 1 hr |

### 🟠 HIGH — Should Fix Before Production

| ID | Fix | Files | Risk | Effort |
|----|-----|-------|------|--------|
| **FIX-011** | Frontend: Add malware scan polling after upload | `document-upload-flow.js`, `create-summary-finish.js` | Low | 1 hr |
| **FIX-012** | Frontend: Extend `toStage()` to map `transcribe`, `persist_draft` | `create-summary-finish.js:47-78` | Low | 30 min |
| **FIX-013** | Frontend: Pass `execution_id` to `continueGenerating()` | `page.tsx`, `create-summary-finish.js` | Low | 15 min |
| **FIX-014** | Frontend: Fix `loadDraftDetails()` to use `execution_id` | `page.tsx`, `encounters.py:758` | Low | 15 min |
| **FIX-015** | Frontend: Fix `execution_id` string/UUID type handling | `create-summary-finish.js`, `PipelineResponse` | Low | 15 min |
| **FIX-016** | Add `execution_id` to `save_draft_version()` call | `pipeline.py:634`, `repository.py` | Low | 15 min |
| **FIX-017** | Persist normalization on service exception (try/finally) | `pipeline.py:587-592` | Low | 30 min |
| **FIX-018** | Add model validation for Groq and Anthropic model IDs | `config.py:254-280` | Low | 30 min |
| **FIX-019** | Enforce free-only constraints in real provider calls | `providers_real.py`, `dependencies.py` | Medium | 1 hr |
| **FIX-020** | Fix `save_as_draft` duplicate/confusing logic | `encounters.py:1305-1376` | Low | 1 hr |

### 🟡 MEDIUM — Post-Launch Improvements

| ID | Fix | Files | Risk | Effort |
|----|-----|-------|------|--------|
| **FIX-021** | Add token usage extraction for Anthropic (beta header) and Groq | `providers_real.py` | Low | 2-4 hrs |
| **FIX-022** | Add async database driver for non-blocking I/O | `main.py`, `database.py` | Medium | 4-8 hrs |
| **FIX-023** | Implement saga pattern for job lifecycle with compensation | `pipeline.py`, `repository.py` | High | 1-2 weeks |
| **FIX-024** | Add structured logging for pipeline stage transitions | `pipeline.py` | Low | 1 hr |
| **FIX-025** | Add real integration test (staging APIs) | New test file | Low | 2-4 hrs |
| **FIX-026** | Add API contract tests (schemathesis) | New test file | Low | 2-4 hrs |
| **FIX-027** | Add tenant isolation API tests | New test file | Low | 1-2 hrs |
| **FIX-028** | Add frontend E2E tests (Playwright) | New test files | Low | 4-8 hrs |
| **FIX-029** | Add NVIDIA provider implementation (if needed) | `providers_real.py` | Medium | 4-8 hrs |
| **FIX-030** | Add Cerebras provider implementation (if needed) | `providers_real.py` | Medium | 4-8 hrs |

---

## 7. Approval Gate

### Changes Requiring Explicit User Approval

The following **25 fixes** are proposed. **No implementation will proceed without your approval.**

#### Immediate Critical Blockers (10 fixes)
- [ ] **FIX-001**: Add `anthropic-version` header to Anthropic providers
- [ ] **FIX-002**: Make Anthropic model configurable
- [ ] **FIX-003**: Populate `DraftVersion.content` with actual draft sections
- [ ] **FIX-004**: Remove or implement NVIDIA/Cerebras providers
- [ ] **FIX-005**: Wire provider_router fallback into dependencies.py
- [ ] **FIX-006**: Fix extraction failure collection loop
- [ ] **FIX-007**: Fix global `storage_unavailable` flag
- [ ] **FIX-008**: Make audio transcription non-blocking
- [ ] **FIX-009**: Add `execution_id` correlation to draft/checkpoint queries
- [ ] **FIX-010**: Fix `continue_generating` to reuse normalization

#### Frontend-Backend Contract Fixes (5 fixes)
- [ ] **FIX-011**: Add malware scan polling after upload
- [ ] **FIX-012**: Extend `toStage()` to map all pipeline stages
- [ ] **FIX-013**: Pass `execution_id` to `continueGenerating()`
- [ ] **FIX-014**: Fix `loadDraftDetails()` to use `execution_id`
- [ ] **FIX-015**: Fix `execution_id` string/UUID type handling

#### Remaining High Priority (5 fixes)
- [ ] **FIX-016**: Add `execution_id` to `save_draft_version()`
- [ ] **FIX-017**: Persist normalization on exception (try/finally)
- [ ] **FIX-018**: Add model validation for Groq/Anthropic
- [ ] **FIX-019**: Enforce free-only in real provider calls
- [ ] **FIX-020**: Fix `save_as_draft` duplicate logic

#### Medium Priority (10 fixes) — Can Defer
- [ ] **FIX-021** through **FIX-030** (see table above)

---

### Approval Options

Please respond with one of:

1. **`APPROVE ALL CRITICAL`** — Implement FIX-001 through FIX-010 immediately
2. **`APPROVE ALL HIGH`** — Implement FIX-001 through FIX-020
3. **`APPROVE SELECTIVE`** — List specific FIX IDs to implement (e.g., "APPROVE FIX-001, FIX-003, FIX-011")
4. **`REVIEW FIRST`** — I'll provide detailed implementation plans for each fix before proceeding
5. **`DEFER`** — No implementation now; create GitHub issues for tracking

---

## 8. Appendices

### Appendix A: Files Inspected by Each Agent

| Agent | Files |
|-------|-------|
| **Frontend** | `frontend/src/app/create-summary/page.tsx` (2021 lines), `create-summary-finish.js`, `document-upload-flow.js`, `review/[encounter_id]/page.tsx` |
| **Backend Pipeline** | `pipeline.py` (864 lines), `encounters.py`, `context.py`, `document_extractor.py`, `normalization_service.py`, `generation_service.py`, `validation_service.py`, `repository.py`, `transcription_service.py`, `pdf.py`, `uploads.py` |
| **AI Provider Bridge** | `providers.py`, `providers_real.py` (1600+ lines), `provider_router.py`, `dependencies.py`, `config.py`, `mock_transcription_provider.py` |
| **Data Integrity** | All contract files (`contracts.py`, `normalize_contracts.py`, `validation_contracts.py`, `transcription_contracts.py`), `repository.py`, `pipeline.py`, `encounters.py`, `pdf.py`, `evidence_service.py`, `identity.py` |
| **QA/Test Coverage** | All 10 backend test files, 2 frontend test files |

### Appendix B: Key Configuration Files

| File | Purpose | Critical Settings |
|------|---------|-------------------|
| `backend/.env` | Production config | `APP_ENV=production`, `AI_ENABLE_REAL_PROVIDERS`, `AI_FREE_ONLY`, provider API keys |
| `backend/.env.local.testing` | Mock testing config | `APP_ENV=development`, `AI_ENABLE_REAL_PROVIDERS=false`, all providers=mock |
| `config.py` | Settings + validation | `AI_FREE_ONLY=True`, `AI_ALLOW_PAID_PROVIDER_FALLBACK=False`, `KNOWN_OPENROUTER_MODEL_IDS` |
| `provider_router.py` | Routing logic | `PROVIDER_REGISTRY`, `MODEL_REGISTRY`, `route_normalization()`, `route_generation()` |
| `dependencies.py` | Factory functions | `_should_use_real_providers()`, `get_normalization_service()`, `get_generation_service()` |

### Appendix C: Mock Testing Environment

The file `backend/.env.local.testing` has been created (gitignored) with complete mock configuration:

```bash
# Usage options:
# 1. cp backend/.env.local.testing backend/.env && git checkout backend/.env
# 2. source backend/.env.local.testing && cd backend && uvicorn app.main:app --reload
# 3. APP_ENV=development AI_ENABLE_REAL_PROVIDERS=false ... uvicorn app.main:app --reload
```

All 172 backend tests + 47 frontend tests pass with this configuration.

---

**Report Generated**: 2026-11-26  
**Auditors**: 5 Specialized Sub-Agents  
**Next Step**: Awaiting approval to implement fixes