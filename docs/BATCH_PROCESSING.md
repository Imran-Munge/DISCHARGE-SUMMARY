# Patient Batch Processing

This document describes the five-phase patient batch workflow implemented in the application.

## Workflow

1. **Batch foundation** — create a tenant-scoped batch containing one to five existing patients. Each patient is associated with exactly one encounter. Existing active encounters must be selected explicitly.
2. **Patient-specific uploads** — documents are uploaded and validated against the matching patient's encounter. A patient's files are never shared with another batch item.
3. **Durable processing** — processing jobs are persisted independently per encounter. Retries and failures are isolated to the affected patient.
4. **Progress dashboard** — `/batches/progress` shows batch and patient status, polls active batches, supports search and filters, and allows an individual failed patient to be retried.
5. **Finalized PDF delivery** — users can download each eligible patient's PDF or download a ZIP containing only eligible finalized PDFs.

## Finalized PDF eligibility

A patient PDF is eligible only when all of the following are true:

- The encounter belongs to the requesting tenant and the selected batch.
- The discharge summary status is `finalized`.
- The current draft version is finalized and has both a finalizing user and timestamp.
- The finalized content contains non-empty clinical sections and retains the clinician-review marker.
- A successful finalization audit event exists for the encounter.
- A completed generated-PDF record exists for that exact finalized draft version.

Processing completion alone does not make a PDF eligible. Approval or finalization is never performed automatically by batch processing.

## Download endpoints

- **Individual PDF:** `GET /v1/encounters/{encounter_id}/pdf/download?draft_version_id={version_id}`
  - Uses the existing authenticated encounter download flow and a short-lived private R2 URL.
  - The progress dashboard shows the action only when the batch API confirms a completed PDF for the current finalized version.
- **Batch ZIP:** `GET /v1/batches/{batch_id}/pdfs.zip`
  - Returns an `application/zip` attachment.
  - Includes only patients that meet every finalized-PDF eligibility check above.
  - Patients still processing, failed, awaiting review, approved but not finalized, or missing a completed PDF are omitted.
  - Returns `409` when no patient in the batch has an eligible finalized PDF and `503` when private PDF storage is unavailable.
  - Reads objects through the tenant-scoped R2 adapter; it does not make the bucket public or expose object keys.

## Access and safety

- Batch reads, retries, and ZIP downloads are tenant-scoped and require an active hospital membership with an allowed application role.
- PDF object reads validate the tenant prefix before accessing R2.
- The ZIP is generated in memory for a maximum of five patient PDFs and is returned with `Cache-Control: no-store`.
- Every ZIP download is recorded in the audit log.
- Batch processing does not bypass upload validation, clinical review, approval, or finalization.

## Operational requirement

The durable queue requires the backend batch-processing worker to be running as a separate process. From `backend/` with the project virtual environment active:

```bash
python -m app.services.batch_processing_worker
```

For hosted environments, deploy this as a background worker using the same backend release and database configuration. A green CI run verifies the code and tests; it does not prove that a hosted worker or production R2 credentials are configured.

## Verification

Run from the repository root:

```bash
cd backend
python -m pytest
cd ../frontend
npm test
npm run lint
npm run build
```
