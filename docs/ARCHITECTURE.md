# Initial Architecture

## System context

```text
Browser
  |
  v
Next.js frontend (frontend/)
  |  HTTPS / JSON API
  v
FastAPI backend (backend/)
  |---- PostgreSQL (planned)
  |---- Private object storage (planned)
  |---- Background worker + queue (planned)
  |---- Document parsers / OCR adapters (planned)
  |---- AI provider adapter (later milestone)
  |---- Deterministic PDF renderer (later milestone)
```

## Responsibilities

### Frontend
- Present dashboard, patient and encounter workflows.
- Upload documents through authenticated API endpoints once backend storage is ready.
- Display processing state, extracted facts, evidence, warnings, and review status.
- Never make authorization decisions or access-control assumptions on its own.

### Backend
- Own authentication, sessions, tenant membership, and role authorization.
- Validate every patient, encounter, document, and summary request against the active hospital tenant.
- Own upload validation, file metadata, processing jobs, clinical data versions, approvals, and audit events.
- Keep secrets and AI provider credentials server-side.

### Planned data boundaries
- Hospital tenant
- User and hospital membership
- Patient
- Encounter
- Source document and processing job
- Extracted clinical fact with evidence reference
- Discharge summary draft and version
- Doctor approval
- Audit event
- Hospital template and template version

## Security requirements
- Deny access by default; check tenant membership on every backend request.
- Store uploaded clinical documents in private storage, never public buckets.
- Do not put patient details or document contents in application logs.
- Encrypt traffic in transit and use managed encryption at rest.
- Use least-privilege roles and short-lived sessions.
- Record access, edits, exports, and approvals in an audit trail.
- Define retention and deletion rules with the hospital before production use.

## Clinical safety requirements
- AI output is always a draft.
- Every extracted fact should retain a source reference where available (document, page, table, cell, or timestamp).
- Missing values and conflicting sources must be surfaced, not guessed.
- Medication details require a dedicated verification step.
- Only an authorized doctor can approve a specific summary version.
- Any clinical edit after approval creates a new version and requires reapproval.
- Export final PDFs only from approved versions.

## API conventions (initial)
- Prefix: `/api/v1`
- JSON request/response bodies
- Stable resource IDs
- Explicit status values for asynchronous document processing
- Structured error responses without leaking sensitive source content

## Open architecture decisions
- Hospital identity and single-sign-on requirements
- PostgreSQL hosting and migration tool
- Private object storage provider and region
- Background queue/worker technology
- OCR provider and supported languages
- AI provider(s), data-processing terms, and retention controls
- Hospital template format and approval process
