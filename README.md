# AI Hospital Discharge Summary Generator

A multi-tenant hospital workspace for managing patients, discharge encounters, clinical source documents and AI-assisted discharge-summary workflows.

> **Clinical safety:** AI-generated content is a draft only. An authorized clinician must review and approve clinical content before it is used. Use synthetic patient data for local development and testing.

## Stack and service boundaries

- **Frontend:** Next.js 16, React 19 and TypeScript
- **Backend:** FastAPI and Python
- **Database:** Supabase-hosted PostgreSQL, accessed by the backend through SQLAlchemy and psycopg; schema changes are managed by Alembic
- **Authentication:** the application's FastAPI authentication flows (Google sign-in for platform admin and username/password for hospital users)
- **Private file storage:** Cloudflare R2 (S3-compatible), accessed only by the backend
- **AI:** backend-side provider adapters; mock providers are available for local development
- **Tests:** pytest (backend), Node test runner and ESLint (frontend)

**Supabase is the managed PostgreSQL host in this setup.** The backend connects to its PostgreSQL endpoint using `DATABASE_URL`; the app does not need a separately installed local PostgreSQL server. The current application does not use Supabase Auth or Supabase Storage for its sign-in or patient-image flows. Do not put a Supabase database password, service-role key or other private credential in a `NEXT_PUBLIC_*` variable.

## Repository layout

```text
frontend/       Next.js application
backend/        FastAPI API, database models, migrations and tests
docs/           Product and architecture documentation
```

## Prerequisites

- Git
- Node.js 20 or newer and npm
- Python 3.12 or newer
- A Supabase project with its PostgreSQL database available
- Google OAuth client credentials for the Admin sign-in flow

Document-processing tools:

- Tesseract OCR is required for scanned PDFs and image uploads. Install language packs such as `tesseract-ocr-hin` if Hindi OCR is required.
- Poppler utilities are required to render scanned PDF pages for OCR.

On Ubuntu or Debian, install both with:

```bash
sudo apt-get update
sudo apt-get install -y tesseract-ocr poppler-utils
```

Without Tesseract, selectable-text PDFs and DOCX files can still be extracted, but scanned PDFs and images cannot be processed.

You do **not** need to install PostgreSQL locally for the normal development setup.

## 1. Get the code

For a new checkout:

```bash
git clone https://github.com/Imran-Munge/DISCHARGE-SUMMARY.git
cd DISCHARGE-SUMMARY
```

For an existing checkout:

```bash
git pull
```

## 2. Prepare Supabase PostgreSQL

1. Open your project in the [Supabase Dashboard](https://supabase.com/dashboard).
2. Open **Connect** and copy the PostgreSQL connection string. Prefer the **Session pooler** connection for a local backend when a direct connection is not reachable from your network (for example, on IPv4-only networks). The direct connection is also suitable when your environment supports it.
3. Use the connection details supplied by your own Supabase project. Do not copy credentials from screenshots, examples or another project.
4. Use the same project consistently for the API and migrations. Prefer a separate Supabase project for development rather than running development migrations against production data.

For the API and Alembic, use the direct or session-pooler connection string, not the transaction-pooler endpoint. Migrations need a normal persistent PostgreSQL session.

The backend uses SQLAlchemy's psycopg driver. Supabase may show a URI beginning with `postgresql://`; set the SQLAlchemy scheme to `postgresql+psycopg://` while keeping the host, port, username, password and database from the Supabase connection details. Require TLS with `sslmode=require`.

Example shape only — replace every placeholder with the values from **your** Supabase project's Connect panel:

```env
DATABASE_URL=postgresql+psycopg://postgres.<PROJECT_REF>:<DATABASE_PASSWORD>@<SESSION_POOLER_HOST>:5432/postgres?sslmode=require
```

If you use the direct connection, use its exact host, port and username instead. URL-encode special characters in the database password before putting it in the URI. Keep this URL private.

## 3. Configure and start the backend

From the repository root:

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env
```

Edit `backend/.env`. Set at least the following values:

```env
APP_ENV=development
DATABASE_URL=postgresql+psycopg://postgres.<PROJECT_REF>:<DATABASE_PASSWORD>@<SESSION_POOLER_HOST>:5432/postgres?sslmode=require
OTP_HASH_SALT=replace_with_a_long_random_secret
FRONTEND_ORIGINS=http://localhost:3000,http://127.0.0.1:3000
GOOGLE_CLIENT_IDS=your_google_oauth_client_id
EMAIL_PROVIDER=test
SMS_PROVIDER=test
SUPABASE_PROJECT_ID=your_supabase_project_ref
```

Generate a random OTP salt:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Copy the generated value into `OTP_HASH_SALT`. Configure the remaining provider settings only when you need those integrations. Keep `.env` private and never commit real credentials or patient data.

### Apply database migrations

Run migrations from the `backend/` directory with the virtual environment active:

```bash
python -m alembic upgrade head
python -m alembic current
```

Alembic applies the repository's schema migrations to the database selected by `DATABASE_URL`. Confirm that this points to your development Supabase project before running migrations. Do not manually create a second local database or edit the schema directly to work around a failed migration.

### Start the API

```bash
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Keep this terminal open. The API is available at:

- API root: http://localhost:8000/
- Swagger docs: http://localhost:8000/docs
- Liveness probe: http://localhost:8000/health/live
- Readiness/database probe: http://localhost:8000/health/ready

Run backend commands from `backend/` with `.venv` activated. Prefer `python -m ...` so commands use the interpreter where the dependencies were installed.

## 4. Configure and start the frontend

Open a second terminal from the repository root:

```bash
cd frontend
npm ci
```

Create `frontend/.env.local`:

```env
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
NEXT_PUBLIC_GOOGLE_CLIENT_ID=your_google_oauth_client_id
```

The Google client ID must match the one configured in the backend's `GOOGLE_CLIENT_IDS`. Add `http://localhost:3000` as an authorized JavaScript origin in the Google OAuth client.

Start the frontend:

```bash
npm run dev
```

Open http://localhost:3000.

Never add a database URL, Supabase service-role key, Resend key, R2 credential or AI provider key to `NEXT_PUBLIC_*` variables. Those are server-side secrets.

## 5. Local sign-in and onboarding

- The Admin flow uses Google sign-in. The verified admin email is controlled by backend `PLATFORM_ADMIN_EMAIL`.
- Hospital users sign in with the username and password provisioned by the platform admin.
- With `EMAIL_PROVIDER=test`, the local-only verification flow can return a development OTP. Do not use test providers in production.
- See [Local onboarding and email setup](backend/docs/LOCAL_ONBOARDING.md) for the current onboarding flow and production email configuration.

## 6. Run tests and checks

Backend (from `backend/`, with `.venv` active):

```bash
python -m pytest
```

Frontend (from `frontend/`):

```bash
npm test
npm run lint
npm run build
```

Tests that require a database must use a dedicated test database/project or isolated test schema. Do not point destructive test fixtures at a production Supabase project.

## 7. Optional upload-scanning worker

The upload scanner is a separate backend process. It requires a reachable ClamAV daemon and a restricted scanner database connection. Configure `MALWARE_SCANNER_HOST` and `MALWARE_SCANNER_PORT` for your local/container network.

Where the worker uses `UPLOAD_SCAN_DATABASE_URL`, configure it with the restricted database role and connection details for the same Supabase project. Do not give the worker the database owner's credentials. The example in `.env.example` is a template; provision the role and grants required by the worker before starting it.

From `backend/` with `.venv` active, run it in its own terminal:

```bash
python -m app.services.upload_scan_worker
```

Do not treat an upload as safe merely because the API accepted it. Keep quarantine and scan-status checks enabled; do not bypass them.

## Useful commands

| Task | Command | Run from |
|---|---|---|
| Start API | `python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000` | `backend/` |
| Apply Supabase schema migrations | `python -m alembic upgrade head` | `backend/` |
| Check migration version | `python -m alembic current` | `backend/` |
| Backend tests | `python -m pytest` | `backend/` |
| Start frontend | `npm run dev` | `frontend/` |
| Frontend tests | `npm test` | `frontend/` |
| Frontend lint | `npm run lint` | `frontend/` |
| Production frontend build | `npm run build` | `frontend/` |

## More documentation

- [Local onboarding and email setup](backend/docs/LOCAL_ONBOARDING.md)
- [Project plan](docs/PROJECT_PLAN.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Patient batch processing and finalized PDF delivery](docs/BATCH_PROCESSING.md)

## Security and production notes

- Keep Supabase database credentials, OAuth credentials, email keys, R2 credentials and AI provider keys in backend environment secrets, never in source control or browser-visible variables.
- Use a separate Supabase project for development, staging and production where practical. Back up production before applying schema migrations.
- The backend connects to PostgreSQL using its database credentials; do not assume Supabase Row Level Security is automatically applied to SQLAlchemy connections. Preserve and test the application's backend tenant-scoping and authorization checks.
- Use HTTPS, secure cookies, production OAuth origins and production email/SMS providers when deploying.
- Preserve tenant scoping, upload quarantine/malware-scan checks and clinician review/approval boundaries.
- Do not use real patient information in development or send it to external AI providers until privacy, security, contractual and regulatory reviews are complete.
