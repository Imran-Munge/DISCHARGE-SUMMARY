# AI Hospital Discharge Summary Generator

A workflow-first platform for preparing structured hospital discharge-summary drafts from patient encounter documents, with evidence traceability and authorized doctor approval.

> **Safety boundary:** This project is a documentation-assistance tool, not a diagnostic system. AI-generated content must remain a draft until reviewed and approved by an authorized clinician. Start development and testing with synthetic data only.

## Product direction

The first release is designed around a private hospital workflow in Mumbai / Navi Mumbai. The platform should be configurable for multiple hospitals, with strict tenant isolation.

## Planned stack

- **Frontend:** Next.js App Router, React, TypeScript
- **Backend:** Python FastAPI
- **Database:** PostgreSQL
- **Document processing:** PDF / DOCX / XLSX parsing, then OCR for scanned files
- **AI:** provider adapter layer, introduced only after ingestion, schema, evidence, and review workflows are established
- **PDF output:** deterministic, versioned hospital templates

## Repository layout

```text
frontend/   Next.js web application
backend/    FastAPI service
docs/       Product, architecture, and delivery documentation
```

## Development status

The backend has a PostgreSQL tenant-core schema and initial security foundation. Google and Apple sign-in verification code is implemented, but provider login has **not** been end-to-end tested with registered provider credentials and live tokens. Private S3 upload metadata and quarantine flows are implemented; uploads remain unavailable until a trusted malware scanner clears them. OCR, AI extraction, summary review/approval, and PDF generation are not implemented yet. Use synthetic data only during development.

## Start here

See [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md) for the step-by-step build sequence and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the initial system boundaries.

For first-time local Google onboarding, follow [backend/docs/LOCAL_ONBOARDING.md](backend/docs/LOCAL_ONBOARDING.md).

## Local development

### Frontend

```bash
cd frontend
npm install
npm run dev
```

### Backend

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

The frontend runs on http://localhost:3000 and the API on http://localhost:8000.
