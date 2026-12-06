<!--
  Discharge Summary AI — repository documentation
  Keep this README aligned with the implementation and deployment configuration.
-->

<div align="center">

# Discharge Summary AI

### A secure, multi-tenant workspace for hospital discharge documentation.

<p>
  <img src="https://img.shields.io/badge/Next.js-16-black?logo=next.js&logoColor=white" alt="Next.js 16" />
  <img src="https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white" alt="React 19" />
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/FastAPI-API-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/PostgreSQL-Database-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL" />
  <img src="https://img.shields.io/badge/Cloudflare_R2-Private_storage-F38020?logo=cloudflare&logoColor=white" alt="Cloudflare R2" />
  <img src="https://img.shields.io/badge/TypeScript-Frontend-3178C6?logo=typescript&logoColor=white" alt="TypeScript" />
</p>

**From source documents to a clinician-reviewed, versioned discharge record.**

[Architecture](#-architecture) · [Workflow](#-the-clinical-workflow) · [Getting started](#-getting-started) · [Configuration](#-configuration-reference) · [Security](#-security-and-clinical-safety)

</div>

---

> [!IMPORTANT]
> **Clinical safety boundary:** This application assists with preparing discharge documentation. Generated or extracted content is a draft, not medical advice and not a substitute for clinician judgement. A qualified, authorized clinician must verify the patient, source evidence, diagnoses, medication details and final document before clinical use. Use synthetic or otherwise explicitly authorized data in development and testing.

## ✦ What this application does

Discharge Summary AI is a hospital-facing web application for organizing patient encounters, receiving clinical source documents, extracting structured information, preparing discharge-summary drafts, validating the draft, recording clinician review/finalization, and delivering generated documents.

The product is designed around four principles:

1. **One patient, one encounter context.** Documents and generated outputs remain associated with the correct patient and encounter.
2. **Evidence before assumptions.** Missing or conflicting clinical information should be surfaced instead of silently invented.
3. **The backend owns the truth.** Authentication, tenant authorization, workflow state, processing jobs, versions and file eligibility are enforced server-side.
4. **A generated file is not an approval.** Processing, clinical approval/finalization and PDF availability are distinct states.

### Product capabilities

| Area | Capability |
|---|---|
| Hospital workspaces | Tenant-scoped patient and encounter operations |
| User access | Platform administration and hospital-user authentication flows |
| Patient records | Patient directory, patient profiles and encounter association |
| Document intake | Secure document upload and file validation |
| Document processing | PDF/DOCX/image extraction, OCR for scanned pages and processing status |
| Clinical data | Structured clinical sections, source references, missing information and conflicts |
| Draft lifecycle | Persisted draft versions, edits, validation and review checkpoints |
| Patient batches | Multi-patient batch creation with independent patient processing and retry state |
| Background work | PostgreSQL-backed durable batch queue and worker execution |
| Private storage | Cloudflare R2 for private source files and generated documents |
| Upload safety | Quarantine and ClamAV scanning workflow |
| Document output | Generated PDF and editable Word document delivery paths |
| Audit and access | Tenant checks, authorization boundaries and recorded workflow actions |

> Exact capabilities available to a user depend on their active hospital membership, backend configuration, database migrations, worker availability and storage/scanner configuration.

## ◈ Architecture

The application is split into a browser-facing Next.js frontend and a Python/FastAPI backend. PostgreSQL is the source of truth for application records and durable workflow state. Private objects are stored in Cloudflare R2 and accessed through backend-controlled storage adapters.

```mermaid
flowchart TB
    U[Hospital user] --> FE[Next.js 16 / React 19]
    FE -->|HTTPS JSON API| API[FastAPI backend]
    API --> AUTH[Authentication and tenant authorization]
    API --> DB[(Supabase PostgreSQL)]
    API --> OBJ[(Private Cloudflare R2)]
    API --> Q[(Durable processing records)]
    Q --> BW[Batch processing worker]
    BW --> DB
    BW --> OBJ
    BW --> PIPE[Document and clinical pipeline]
    PIPE --> EX[PDF / DOCX / image extraction]
    PIPE --> OCR[Tesseract OCR]
    PIPE --> N[Normalization and validation]
    N --> D[Versioned discharge draft]
    D --> REV[Clinician review and finalization]
    REV --> OUT[PDF / Word generation]
    OUT --> OBJ
    OUT --> FE
    SCAN[ClamAV scanner] <--> SW[Upload scan worker]
    SW --> DB
    SW --> OBJ
```

### Technology stack

| Layer | Technology | Responsibility |
|---|---|---|
| Web application | Next.js 16, React 19, TypeScript | Screens, forms, workflow state and API communication |
| Styling | CSS Modules and application styles | Responsive product UI |
| API | FastAPI | Authenticated application and workflow endpoints |
| Data validation | Pydantic | Request, response and configuration validation |
| ORM / database | SQLAlchemy 2.x, psycopg | PostgreSQL persistence |
| Schema changes | Alembic | Versioned database migrations |
| Database hosting | Supabase PostgreSQL | Managed PostgreSQL; backend connects using `DATABASE_URL` |
| Object storage | Cloudflare R2, S3-compatible API | Private source files and generated artifacts |
| PDF extraction | pypdf and PDF rendering tools | Native-text extraction and page processing |
| OCR | Tesseract, pytesseract, pdf2image, Pillow | Scanned document and image text extraction |
| Word documents | python-docx | DOCX generation and handling |
| PDF output | ReportLab | PDF document rendering |
| Malware scanning | ClamAV `clamd` | Scanning quarantined uploads |
| Frontend checks | Node test runner, ESLint, Next build | Frontend tests, lint and production compilation |
| Backend checks | pytest | Backend unit and integration tests |

**Important distinction:** Supabase is used as the managed PostgreSQL host. The application uses its own FastAPI authentication and authorization flows; do not assume Supabase Auth or Supabase Storage is handling hospital-user sign-in or private clinical files.

## ⇢ The clinical workflow

### Single-patient workflow

```mermaid
flowchart TD
    A[Select or create patient] --> B[Create or select encounter]
    B --> C[Upload source documents]
    C --> D{Upload validation and scan}
    D -->|Rejected / scan issue| E[Show issue and retry or replace]
    E --> C
    D -->|Clean and eligible| F[Extract text and OCR scanned pages]
    F --> G[Normalize clinical information]
    G --> H[Generate and persist draft]
    H --> I[Validate draft and evidence]
    I --> J[Clinician reviews and edits]
    J --> K{Clinician decision}
    K -->|Needs changes| J
    K -->|Approved / finalized| L[Generate document output]
    L --> M[PDF / Word available]
```

### Multi-patient batch workflow

A batch groups multiple existing patients into one workspace. Each selected patient is associated with an encounter and has independent upload, processing, retry, review and output state.

```mermaid
flowchart TB
    A[Create batch] --> B[Select 1–5 patients]
    B --> C[Create patient-specific encounters]
    C --> D1[Patient 1 documents]
    C --> D2[Patient 2 documents]
    C --> D3[Patient N documents]
    D1 --> P1[Independent processing job]
    D2 --> P2[Independent processing job]
    D3 --> P3[Independent processing job]
    P1 --> R1[Draft / validation / review]
    P2 --> R2[Draft / validation / review]
    P3 --> R3[Draft / validation / review]
    R1 --> O1[Eligible PDF]
    R2 --> O2[Eligible PDF]
    R3 --> O3[Eligible PDF]
    O1 --> Z[Batch completion and eligible downloads]
    O2 --> Z
    O3 --> Z
```

**Batch design details**

- A batch contains one to five existing patients.
- Each patient is represented by a separate batch item and encounter.
- Documents are uploaded against that patient's encounter; files are not shared between batch items.
- Processing jobs are persisted independently. A failure or retry for one patient should not change another patient's state.
- The queue uses PostgreSQL-backed claims and leases so concurrent workers can claim distinct items safely.
- The API can start an embedded batch consumer when `BATCH_PROCESSING_WORKER_ENABLED=true`. A separate worker process can also be run; deployment must avoid resource oversubscription.
- The batch progress API is polled by the frontend for active batch state. The database remains authoritative; browser state is a view of server state.
- A completed processing job alone does **not** mean that the patient has an approved/finalized summary or a downloadable PDF.

### PDF eligibility

A batch PDF is not considered available just because document processing completed. The backend checks that the encounter and batch item belong to the requesting tenant, the correct draft version is finalized, the required finalization metadata and audit event exist, and a completed PDF record exists for that exact version.

The batch ZIP endpoint includes only eligible finalized PDFs. Patients still processing, failed, awaiting review, not finalized, or missing a completed PDF are excluded. The backend reads the private objects through tenant-scoped storage access.

See [Patient Batch Processing](docs/BATCH_PROCESSING.md) for the detailed eligibility and download contract.

## ▣ Document intake and processing

### Supported intake formats

The current frontend upload allowlist includes:

- PDF — `application/pdf`
- Microsoft Word — `.docx`
- Microsoft Excel — `.xlsx`
- JPEG — `.jpg`, `.jpeg`
- PNG — `.png`
- TIFF — `.tif`, `.tiff`
- WebP — `.webp`

The backend performs its own validation; a browser file picker allowlist is not a security boundary. Upload size is configurable through `UPLOAD_MAX_BYTES` (the example configuration uses 20 MiB).

### Extraction and OCR

The processing pipeline can combine:

- Native text extraction from supported document formats.
- PDF page rendering for scanned or image-based pages.
- Tesseract OCR for image and scanned-page text.
- Image preprocessing such as grayscale/contrast handling, noise reduction, deskew, thresholding, resolution normalization, shadow removal and orientation detection.
- Structured extraction results with page/source references and OCR metadata.
- Normalization and validation stages that retain missing information and conflicts for review.

Tesseract and Poppler are operating-system dependencies; installing Python packages alone does not install their executables or language data.

### Upload security lifecycle

The upload scan workflow is designed to fail closed:

1. The backend validates the upload and stores it in private R2.
2. A completed upload is quarantined and a durable scan job is recorded.
3. The upload-scan worker retrieves the private object and checks configured size, checksum and file signature.
4. The worker sends bounded chunks to ClamAV using `INSTREAM`.
5. Only an explicit clean scanner response clears quarantine.
6. Infected files are rejected. Scanner/network errors and timeouts remain quarantined and are retried according to the configured policy.
7. Exhausted attempts do not make a file trusted; the file remains quarantined.

See [Upload Malware Scanning Deployment](backend/docs/UPLOAD_MALWARE_SCANNING.md) before deploying the scanner.

## ◫ Summary lifecycle and generated documents

A summary is a versioned clinical artifact associated with an encounter. Draft editing and validation must remain tied to the exact version being reviewed.

Expected lifecycle concepts include:

- **Draft:** persisted summary content exists and can be edited.
- **Validation:** checks whether the current draft version has been validated and whether findings remain.
- **Review:** an authorized hospital user performs the review action supported by the backend's current authorization policy.
- **Finalization:** the final content and responsible user/time are persisted.
- **Generated output:** PDF or Word output is generated for the appropriate finalized version and stored privately.
- **Download:** the backend checks tenant ownership and output eligibility before returning a short-lived private download URL.

Clinical content must never be auto-approved merely because processing completed. Changes after approval/finalization must follow the versioning and re-review rules implemented by the backend.

## ◇ Identity, workspaces and access

The product has two entry paths:

- **Platform administration:** Google sign-in for the verified platform-admin identity configured by `PLATFORM_ADMIN_EMAIL`.
- **Hospital user:** username/password provisioned by platform administration, with email OTP verification during activation.

Hospital access is based on active tenant membership. The backend validates tenant scope for patient, encounter, document, batch, summary and download operations. The frontend may hide or disable controls for usability, but it is not the security boundary.

The exact actions available to a hospital user are determined by backend authorization checks and the user's active membership/role. Do not grant access by changing only frontend state.

See [Local Onboarding and Email Setup](backend/docs/LOCAL_ONBOARDING.md).

## ▤ Repository map

```text
DISCHARGE-SUMMARY/
├── frontend/
│   ├── src/app/
│   │   ├── admin/                 # Platform administration
│   │   ├── batches/               # Multi-patient batch workspace and progress
│   │   ├── create-summary/        # Single-patient summary workflow
│   │   ├── patients/              # Patient directory and patient views
│   │   ├── encounters/             # Encounter-related screens
│   │   └── lib/                    # Shared UI, API and workflow helpers
│   ├── tests/                      # Frontend workflow and utility tests
│   └── package.json
├── backend/
│   ├── app/
│   │   ├── api/                    # FastAPI routers and endpoint contracts
│   │   ├── core/                   # Settings, authentication and authorization
│   │   ├── db/                     # SQLAlchemy session and database setup
│   │   ├── models/                 # Persistent domain models
│   │   ├── schemas/                # Pydantic request/response schemas
│   │   ├── services/               # Processing, storage, validation and output
│   │   └── main.py                 # FastAPI application and lifespan
│   ├── alembic/                    # Database migrations and RLS SQL
│   ├── docs/                       # Backend operations documentation
│   ├── tests/                      # Backend tests
│   ├── requirements.txt
│   └── .env.example
├── docs/
│   ├── ARCHITECTURE.md
│   ├── BATCH_PROCESSING.md
│   └── PROJECT_PLAN.md
└── README.md
```

## ⚡ Getting started

### 1. Prerequisites

- Git
- Node.js 20+ and npm
- Python 3.12+
- A Supabase project with PostgreSQL access
- Google OAuth client credentials for platform-admin sign-in
- Tesseract OCR and Poppler utilities for scanned PDFs and image processing

Ubuntu / Debian system packages:

```bash
sudo apt-get update
sudo apt-get install -y tesseract-ocr poppler-utils
```

Install additional Tesseract language packs only when those languages are required and available on the host.

### 2. Clone the repository

```bash
git clone https://github.com/Imran-Munge/DISCHARGE-SUMMARY.git
cd DISCHARGE-SUMMARY
```

### 3. Configure the backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env
```

Edit `backend/.env` and configure at least:

```env
APP_ENV=development
DATABASE_URL=postgresql+psycopg://<USER>:<PASSWORD>@<HOST>:5432/<DATABASE>?sslmode=require
SUPABASE_PROJECT_ID=<YOUR_PROJECT_REF>
OTP_HASH_SALT=<LONG_RANDOM_SECRET>
FRONTEND_ORIGINS=http://localhost:3000
GOOGLE_CLIENT_IDS=<GOOGLE_OAUTH_CLIENT_ID>
EMAIL_PROVIDER=test
SMS_PROVIDER=test
```

Generate an OTP salt:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Use the PostgreSQL connection details from your own Supabase project's **Connect** panel. Prefer a direct or session-pooler connection suitable for persistent application sessions and migrations. URL-encode special characters in the password. Never paste real credentials into source files or commit `.env`.

### 4. Apply database migrations

Run from `backend/` with the virtual environment active:

```bash
python -m alembic upgrade head
python -m alembic current
```

Confirm that `DATABASE_URL` points to the intended development database before applying migrations. Do not run local test fixtures or development migrations against production patient data.

### 5. Start the backend API

```bash
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Useful local endpoints:

| Endpoint | Purpose |
|---|---|
| `http://localhost:8000/` | API root |
| `http://localhost:8000/docs` | Interactive OpenAPI / Swagger documentation |
| `http://localhost:8000/health/live` | Liveness check |
| `http://localhost:8000/health/ready` | Readiness and database check |

### 6. Configure and start the frontend

Open a second terminal from the repository root:

```bash
cd frontend
npm ci
```

Create `frontend/.env.local`:

```env
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
NEXT_PUBLIC_GOOGLE_CLIENT_ID=<GOOGLE_OAUTH_CLIENT_ID>
```

The Google client ID must match the backend configuration. Add `http://localhost:3000` as an authorized JavaScript origin in the Google OAuth client.

Start the frontend:

```bash
npm run dev
```

Open [http://localhost:3000](http://localhost:3000).

> Never place database URLs, R2 credentials, email provider keys, private OAuth secrets, or other server-side credentials in `NEXT_PUBLIC_*` variables. Those values are exposed to the browser.

## ⚙ Configuration reference

The canonical template is [backend/.env.example](backend/.env.example). This table summarizes the main groups; it is not a replacement for the complete template or validation performed by application settings.

| Group | Variables | Purpose |
|---|---|---|
| Runtime | `APP_ENV` | Development, test or production behavior |
| Database | `DATABASE_URL`, `SUPABASE_PROJECT_ID` | PostgreSQL connection and project identity |
| Authentication | `GOOGLE_CLIENT_IDS`, `PLATFORM_ADMIN_EMAIL`, `AUTH_*` | OAuth identity, admin identity and session-cookie behavior |
| OTP / messaging | `OTP_*`, `EMAIL_PROVIDER`, `SMS_PROVIDER`, `RESEND_API_KEY` | Verification and account communications |
| Private storage | `CLOUDFLARE_R2_ACCOUNT_ID`, `CLOUDFLARE_R2_ACCESS_KEY_ID`, `CLOUDFLARE_R2_SECRET_ACCESS_KEY`, `CLOUDFLARE_R2_BUCKET_NAME`, `CLOUDFLARE_R2_ENDPOINT_URL` | Cloudflare R2 access |
| Upload limits | `UPLOAD_MAX_BYTES`, `UPLOAD_URL_TTL_SECONDS` | Upload constraints and URL lifetime |
| Malware scanning | `MALWARE_SCANNER_HOST`, `MALWARE_SCANNER_PORT`, `UPLOAD_SCAN_DATABASE_URL`, `MALWARE_SCAN_*` | ClamAV worker and durable scan queue |
| Batch processing | `BATCH_PROCESSING_WORKER_ENABLED`, `BATCH_PROCESSING_MAX_CONCURRENCY`, `BATCH_PROCESSING_*SECONDS` | Durable patient jobs, leases, polling and retries |
| OCR | `OCR_*`, `MAX_PDF_*` | OCR languages, preprocessing and extraction limits |
| AI providers | `AI_PROVIDER`, `AI_*_PROVIDER`, `AI_ENABLE_REAL_PROVIDERS`, provider keys | Provider selection and external-provider activation |

### AI provider safety

Provider selection is controlled by backend settings. Development defaults in the Python settings use mock providers and real-provider activation is disabled by default. The checked-in `.env.example` contains provider examples and comments; review the actual environment and `APP_ENV` behavior before deployment. Do not assume a production environment is using mock processing simply because a development machine is.

If the deployment requirement is fully local/deterministic processing with no external AI requests, explicitly configure and verify that policy in the deployed environment and inspect provider settings before processing any patient information.

## ⚙ Background workers and operations

### Batch processing worker

The API starts the PostgreSQL-backed batch consumer when `BATCH_PROCESSING_WORKER_ENABLED=true` (except in test mode). A dedicated worker can also be run from `backend/`:

```bash
source .venv/bin/activate
python -m app.services.batch_processing_worker
```

The queue uses database-backed claims, leases, retries and per-item execution. If the API and a dedicated worker run at the same time, the database claim mechanism is intended to prevent the same item from being claimed concurrently. Size worker concurrency and database connection pools for the actual deployment; the configured batch concurrency is capped at five.

### Upload malware-scan worker

The upload scanner is a separate long-running process:

```bash
source .venv/bin/activate
python -m app.services.upload_scan_worker
```

It requires a private ClamAV service, R2 access and a dedicated least-privilege PostgreSQL role through `UPLOAD_SCAN_DATABASE_URL`. The worker refuses to start when its required restricted connection is missing or invalid. Do not expose the ClamAV TCP port to the public internet.

### Production deployment checklist

- [ ] Deploy frontend and backend from reviewed commits.
- [ ] Configure HTTPS and production cookie settings.
- [ ] Inject database, OAuth, email, R2 and worker credentials through the hosting secret manager.
- [ ] Apply Alembic migrations through a controlled release process.
- [ ] Verify database connectivity and readiness checks.
- [ ] Verify private R2 read/write access using non-sensitive test objects.
- [ ] Deploy and monitor the batch processing worker or verify the API embedded worker is enabled.
- [ ] Deploy the upload-scan worker with a restricted database role and private ClamAV connectivity.
- [ ] Confirm ClamAV signatures are current and scanner failures fail closed.
- [ ] Verify tenant isolation, authorization, audit events and finalized-version download checks.
- [ ] Configure backups, retention, alerting, log redaction and incident response.
- [ ] Complete hospital privacy, security, clinical-safety and operational reviews before handling real patient records.

This repository does not define a universal hosting configuration for every environment. Use the actual hosting platform's service and secret configuration; do not infer that a worker is deployed merely because its code exists.

## ✓ Development checks

Run backend checks from `backend/`:

```bash
source .venv/bin/activate
python -m pytest
```

Run frontend checks from `frontend/`:

```bash
npm test
npm run lint
npm run build
```

Tests that need PostgreSQL must use a dedicated test database or isolated test schema. Never point destructive test fixtures at a production database.

## ◉ Troubleshooting

| Symptom | Check |
|---|---|
| Frontend cannot reach the API | Verify `NEXT_PUBLIC_API_BASE_URL`, backend availability and CORS `FRONTEND_ORIGINS`. |
| Sign-in fails | Verify Google client IDs, authorized origins, `PLATFORM_ADMIN_EMAIL`, cookie settings and backend session configuration. |
| Database connection fails | Check the Supabase host, port, username, password URL encoding, TLS requirement and pooler mode. |
| API reports incomplete schema | Confirm the intended database and run the reviewed Alembic migrations. |
| Scanned PDF or image has no text | Confirm Tesseract, Poppler and the required Tesseract language data are installed. |
| Upload remains quarantined | Check the scan worker, private ClamAV connectivity, current signatures, R2 credentials and restricted worker database role. Do not manually mark it clean. |
| Batch remains queued | Check the API embedded worker setting or the dedicated batch worker process, database connectivity and worker logs. |
| One patient fails in a batch | Inspect that patient's processing status and error code; retry only after resolving the underlying cause. |
| PDF is not downloadable | Confirm the correct draft version is finalized and the matching generated-PDF record is completed; check tenant scope and R2 availability. |

Avoid logging patient names, phone numbers, document contents, access tokens, signed URLs, database URLs or provider credentials while troubleshooting.

## ◇ Documentation

| Document | Contents |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | System boundaries, responsibilities and security principles |
| [Batch Processing](docs/BATCH_PROCESSING.md) | Batch lifecycle, per-patient processing, PDF eligibility and ZIP delivery |
| [Upload Malware Scanning](backend/docs/UPLOAD_MALWARE_SCANNING.md) | Quarantine, ClamAV worker, least-privilege database role and deployment sequence |
| [Local Onboarding](backend/docs/LOCAL_ONBOARDING.md) | Platform admin, hospital-user activation and email configuration |
| [Project Plan](docs/PROJECT_PLAN.md) | Product goals and delivery milestones |
| [Backend API docs](http://localhost:8000/docs) | Runtime OpenAPI documentation when the backend is running |

## Security disclosure

If you discover a security vulnerability, do not publish patient data, credentials, signed object URLs or a working exploit in a public issue. Report it privately to the repository maintainers and include the affected component, impact and reproducible details using synthetic data.

---

<div align="center">

**Built for careful clinical documentation workflows.**

<sub>Reliable software supports clinical work. It does not replace clinical responsibility.</sub>

</div>
