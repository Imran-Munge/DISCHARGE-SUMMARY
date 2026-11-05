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

For the simplified Admin/User onboarding, email verification and patient workspace flow, follow [backend/docs/LOCAL_ONBOARDING.md](backend/docs/LOCAL_ONBOARDING.md). The root page opens the Admin/User selector; `/admin` manages users and `/patients` manages each user's private patient records. See [backend/docs/SIMPLE_SYSTEM_DESIGN.md](backend/docs/SIMPLE_SYSTEM_DESIGN.md) for the current architecture.

## Local development

### Frontend

```bash
cd frontend
npm install
npm run dev
```

### Backend

Run these commands from the repository root on Linux/macOS:

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -c "import fastapi; print('FastAPI', fastapi.__version__)"
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

**Important:** Activate `.venv` before starting the API, and use `python -m uvicorn` so Uvicorn runs with the same Python interpreter where the backend dependencies were installed. If you use an IDE, select `backend/.venv/bin/python` as its Python interpreter.

If you see `ModuleNotFoundError: No module named 'fastapi'`, return to the `backend` directory, activate the environment with `source .venv/bin/activate`, and run `python -m pip install -r requirements.txt` again.

The frontend runs on http://localhost:3000 and the API on http://localhost:8000.


## Authentication and onboarding

- Platform owner: verified Google account configured by `PLATFORM_ADMIN_EMAIL` (currently `blackmintlabs@gmail.com`).
- Users: provisioned by the platform owner with username, initial password, email and mobile number; email OTP verification is required before login.
- Each user receives an isolated workspace and can create and manage their own patient records.
- Production email setup and local testing instructions: [backend/docs/LOCAL_ONBOARDING.md](backend/docs/LOCAL_ONBOARDING.md).
