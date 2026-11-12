# Project Plan

## Product goal
Build a safe, auditable workflow that helps hospital staff prepare discharge-summary drafts from encounter documents. A doctor remains responsible for reviewing and approving the final clinical content.

## Delivery principles
1. Establish the real hospital workflow and template before automating it.
2. Use synthetic records during development.
3. Preserve source-document references for extracted facts.
4. Never silently invent missing clinical values; show missing data and conflicts.
5. Generate a final PDF only from a doctor-approved, immutable version.
6. Enforce hospital tenant isolation on the backend, not only in the UI.

## Milestones

| Milestone | Focus | Exit condition |
|---|---|---|
| 0 | Hospital discovery | Workflow, users, template, privacy needs, and acceptance criteria confirmed |
| 1 | UI/UX and architecture | Core journeys, schema, API contracts, and architecture agreed |
| 2 | Backend and security | Authentication, roles, tenant isolation, patient/encounter APIs, audit foundation |
| 3 | Document ingestion | Secure uploads, validation, parsing/OCR, async status, source locations |
| 4 | AI extraction | Versioned clinical schema, evidence links, medication verification, evaluation |
| 5 | Templates and PDF | Hospital template configuration and deterministic PDF output |
| 6 | Doctor review | Editable draft, evidence viewer, warnings, doctor-only approval, immutable versions |
| 7 | Validation | Security, privacy, clinical evaluation, monitoring, retention, backups |
| 8 | Controlled pilot | Hospital-approved workflow tested with synthetic or appropriately authorized records |

## First implementation sequence
- [ ] Confirm the actual discharge-summary template and required sections with the hospital.
- [ ] Confirm staff roles and who uploads, edits, reviews, and approves.
- [ ] Design dashboard, patient/encounter, upload, and doctor-review screens.
- [ ] Agree on the clinical data schema and API contracts.
- [ ] Create synthetic patient and encounter fixtures.
- [ ] Validate document parsing and PDF layout before selecting/connecting an AI provider.

## Initial UI routes
- `/` — workflow dashboard
- `/patients` — patient directory (synthetic data only initially)
- `/patients/[id]` — patient and encounter overview
- `/encounters/[id]/documents` — document upload and processing status
- `/encounters/[id]/summary` — structured draft and review workspace
- `/admin` — hospital configuration and template management (later milestone)

## Out of scope for the first scaffold
Authentication, real patient data, production storage, OCR, AI extraction, medication recommendations, clinical decision support, and final approved PDF generation. These require separate design, validation, and security work.
