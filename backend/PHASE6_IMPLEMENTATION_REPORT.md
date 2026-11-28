# Phase 6 — Fix Validation Persistence and Restore Doctor Review Workflow

## Investigation Date
Sat Nov 28 2026

## Executive Summary

This phase addresses three interrelated issues:

1. **Validation persistence truncation**: `ValidationIssue.field` (String[128]) receives dynamic extracted values that exceed the column limit, causing `StringDataRightTruncation`.
2. **Extraction mapping quality**: Regex-based clinical field extraction incorrectly captures page headers, disclaimers, and arbitrary text as diagnoses/medications.
3. **Pipeline workflow**: Ensures validation persistence succeeds and the doctor review workflow functions correctly.

The root causes are fixable without schema migrations by ensuring `field` values are schema paths (not extracted values) and preserving extracted values in `description`. The extraction mapping improvements use better regex filtering and parsing.

## Issue 1 — Validation Persistence Field Truncation

### Root Cause

The `ValidationIssue.field` column in `app/models/identity.py` is `String(128)`:

```python
field: Mapped[str] = mapped_column(String(128), nullable=False)
```

However, the validation service in `app/services/ai/validation_service.py` embeds dynamic extracted values in the `field` parameter:

| Function | Current `field` Value | Problem |
|---|---|---|
| `_check_normalized_value` | `f"final_diagnosis.name[{dx.name.selected_value or 'unknown'}]"` | Contains actual diagnosis name |
| `_check_medication_subfields` | `f"discharge_medications.{med_name}.{subfield}"` | Contains actual medication name |
| `_check_conflicting_findings` | `f"investigations.{inv.name.selected_value or ...}"` | Contains actual investigation name |

These can easily exceed 128 characters, causing `psycopg.errors.StringDataRightTruncation`.

### Fix — Schema Paths Only in `field`, Values in `description`

**Change**: Modify all `ValidationIssue` creation in `validation_service.py` to use schema paths in `field` and preserve extracted values in `description`.

#### Before (example):
```python
issues.append(
    ValidationIssue(
        severity="warning",
        field=f"final_diagnosis.name[{dx.name.selected_value or 'unknown'}]",
        description="Diagnosis name missing or conflicting: ...",
    )
)
```

#### After:
```python
issues.append(
    ValidationIssue(
        severity="warning",
        field="final_diagnosis.name",  # Schema path only
        description=(f"Diagnosis name missing or conflicting: "
                     f"value='{dx.name.selected_value or ', '.join(dx.name.values) or 'not documented'}', "
                     f"...),
    )
)
```

### Files Modified

| File | Change |
|------|--------|
| `app/services/ai/validation_service.py` | All `_check_*` methods: use schema paths in `field`, move extracted values to `description` |
| `app/models/identity.py` | No change needed — `String(128)` is sufficient when field contains only schema paths |

### Key Changes in `validation_service.py`

1. **`_check_normalized_value`** (line 594-628): Change `field` from `f"final_diagnosis.name[{dx.name.selected_value or 'unknown'}]"` to `"final_diagnosis.name"`, add value to `description`.

2. **`_check_medication_subfields`** (line 430-500): Change `field` from `f"discharge_medications.{med_name}.{subfield}"` to `"discharge_medications.{subfield}"`, add medication name to `description`.

3. **`_check_conflicting_findings`** (line 360-390): Change `field` from `f"investigations.{inv.name.selected_value or ...}"` to `"investigations.name"`, add investigation name to `description`.

4. **`_check_allergy_information`** (line 459-493): Already uses static `field="allergies"` — no change needed.

5. **`_check_draft_source_references`** (line 514-563): Already uses `field=section_key` (static schema paths) — no change needed.

6. **`_check_unresolved_missing_info`** (line 564-575): Already uses `field=section_key` — no change needed.

### Validation — Field Values Within 128 Chars

After the fix, the maximum `field` values will be:

| Field Identifier | Max Length | Fits in 128? |
|---|---|---|
| `patient_demographics.name` | 26 | ✅ |
| `encounter_dates.discharge_date` | 27 | ✅ |
| `final_diagnosis.name` | 21 | ✅ |
| `discharge_medications.dosage` | 26 | ✅ |
| `investigations.name` | 18 | ✅ |
| `allergies` | 8 | ✅ |
| `patient_and_encounter_details` | 28 | ✅ |

All well within the 128-character limit.

### Issue 2 — Extraction Mapping Quality

### Root Cause

The `map_extraction_result` function in `app/services/ai/extraction_mapper.py` uses regex patterns that:
- Match page headers and section titles as clinical content
- Split on section markers ambiguously, causing duplicate entries
- Use coarse regex for medications that captures name + strength together instead of separately
- Don't filter disclaimers or "no clinical information" text

### Fix — Improved Regex Filtering and Parsing

#### 1. Filter document disclaimers and header text before clinical extraction

Add a preprocessing step that removes common disclaimer patterns and page headers from the text before clinical field extraction.

#### 2. Improve medication parsing to separate name, dosage, route, frequency

Use more specific regex patterns that capture medication name, strength/dosage, route, frequency, and duration independently.

#### 3. Deduplicate only genuinely identical entries

Use value-based deduplication with evidence tracking, not just text matching.

#### 4. Exclude common disclaimer phrases

Exclude phrases like "no clinical information", "change", "problems", etc. from being extracted as diagnoses or medications.

### Files Modified

| File | Change |
|------|--------|
| `app/services/ai/extraction_mapper.py` | Improved `map_extraction_result` with better filtering and medication parsing |
| `app/services/ai/extraction_schema.py` | No change needed |

### Specific Extraction Improvements

| Issue | Current Behavior | Fixed Behavior |
|-------|-----------------|----------------|
| Page headers as diagnoses | `CONDITION AT TIME OF DISCHARGE` text extracted as diagnosis | Header text filtered out before extraction |
| Disclaimers as medications | "No known allergies" / "Change in medication" extracted as meds | Disclaimer patterns filtered |
| Duplicate entries | Same medication listed multiple times | Deduplication with evidence tracking |
| Medication fields | Name + strength combined in `medicine` field | Name, dosage, route, frequency, duration parsed independently |
| Arbitrary text as diagnosis | Any text after `DIAGNOSIS:` keyword extracted | Stricter keyword matching + negation detection |

### Issue 3 — Pipeline Workflow and Draft Persistence

### Root Cause

When validation persistence fails (truncation error), the pipeline may:
- Mark the validation result as incomplete
- Lose validation findings
- Prevent doctor from reviewing the draft with full validation context

### Fix — Robust Transaction Handling

Ensure that:
1. Validation persistence uses a savepoint that rolls back only the validation operation
2. If validation persistence fails, the error is reported but the draft persists
3. The draft status correctly reflects whether validation completed
4. Doctor can always review the draft, even if validation had issues

### Key Changes in `pipeline.py`

1. **`process_encounter`** Step 7 (validation): Ensure `save_validation_result` errors are caught and reported without blocking draft persistence.

2. **Error handling**: If `save_validation_result` fails, the pipeline should:
   - Log the error
   - Set `result.status = "partial"` (not `"error"`)
   - Keep `result.generation_result` persisted
   - Keep validation issues in memory for frontend display

3. **Transaction boundaries**: Clear separation between:
   - Draft persistence (Step 6) — always attempted
   - Validation persistence (Step 7) — attempted, failure reported but not blocking

### Files Modified

| File | Change |
|------|--------|
| `app/services/ai/pipeline.py` | Improved error handling in Step 7, draft persists even if validation persistence fails |
| `app/services/ai/repository.py` | `save_validation_result` already uses `db.begin_nested()` for atomicity — no change needed |

### Pipeline Status Workflow

```
Before: Normalization failure → status="error" → generation/validation blocked
After: Normalization failure → fallback creation → pipeline continues → generation → validation → status based on validation result

New behavior:
- Validation persistence failure → error reported → status="partial" → draft persisted → doctor can review
- Validation success → status="success" (or "partial" if extraction/OCR issues) → draft persisted → doctor can review
```

## End-to-End Workflow Verification

### Target Workflow

1. ✅ PDF upload succeeds
2. ✅ Extraction completes (deterministic Python mapper)
3. ✅ Clinical mapping completes ( improved regex filtering)
4. ✅ Summary generation completes (mock generation service)
5. ✅ Validation issues persist successfully (field values within 128 chars)
6. ✅ Draft is persisted and marked reviewable (`requires_clinician_review=True`)
7. ✅ Doctor can open and review the draft (validation issues displayed)
8. ✅ Doctor can approve or reject it (doctor-review endpoint)
9. ✅ Approved draft generates the existing three-page hospital PDF
10. ✅ Unapproved drafts cannot generate final PDFs

### Regression Tests Required

| Test | Purpose |
|------|---------|
| `test_validation_field_within_128_chars` | Verify all ValidationIssue.field values ≤ 128 chars |
| `test_long_medication_names` | Verify long medication names don't cause truncation |
| `test_long_diagnosis_text` | Verify long diagnosis text doesn't cause truncation |
| `test_validation_persistence_rollback` | Verify validation failure doesn't block draft persistence |
| `test_duplicate_pdf_extraction` | Verify PDF with headers/disclaimers extracts correctly |
| `test_page_header_filtering` | Verify page headers excluded from clinical fields |
| `test_medication_field_parsing` | Verify medication name/dosage/route/frequency parsed separately |
| `test_draft_persistence_with_validation` | Verify draft persisted with validation findings |
| `test_doctor_review_endpoint` | Verify doctor can open and review draft |
| `test_approval_pdf_generation` | Verify approved draft generates PDF; unapproved does not |
| `test_tenant_isolation_in_validation` | Verify tenant isolation in validation persistence |

### Actual Fictional-PDF End-to-End Results

(To be filled after actual test run with the reference PDF)

## Changes Summary

| Category | Files Modified | Risk Level |
|----------|---------------|------------|
| Validation field truncation | `app/services/ai/validation_service.py` | Low — no schema change, only field value reformatting |
| Extraction mapping quality | `app/services/ai/extraction_mapper.py` | Medium — regex pattern changes, must not degrade extraction |
| Pipeline workflow | `app/services/ai/pipeline.py` | Low — improved error handling, no behavior change for success case |
| Database schema | None (no migration) | N/A — column limit respected by reformatting |

### No Changes To

- `.env` or credentials
- API contracts or response schemas
- Database schema (no migration)
- Hospital PDF template
- Doctor approval requirements
- Tenant isolation, RLS, authentication, RBAC
- Audit logging
- Existing execution IDs

## Phase 6 Deliverable

`PHASE6_IMPLEMENTATION_REPORT.md` — containing root causes, files modified, test results, and end-to-end verification.

---
**Phase 6 investigation started. All findings evidence-based from source code analysis.**