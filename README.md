# AI Hospital Discharge Summary Generator

A multi-tenant hospital workspace for managing patients, discharge encounters, clinical source documents and AI-assisted discharge-summary workflows.

> **Clinical safety:** AI output is a draft only. An authorized clinician must review and approve clinical content before it is used. Use synthetic patient data for local development and testing.

## Stack

- **Frontend:** Next.js 16, React 19, TypeScript
- **Backend:** FastAPI, Python
- **Database:** PostgreSQL with SQLAlchemy and Alembic
- **Uploads:** private Cloudinary storage
- **AI providers:** configurable backend-side provider adapters (mock mode for local development)
- **Tests:** pytest (backend), Node test runner and ESLint (frontend)

## Repository layout

```text
frontend/       Next.js application
backend/        FastAPI API, database models, migrations and tests
docs/           Product and architecture documentation
```

## Prerequisites

Install:

- Node.js 20 or newer and npm
- Python 3.12 or newer
- PostgreSQL 15 or newer
- Git

Optional document-processing tools, depending on the files you test:

- Tesseract OCR (and language packs such as `tesseract-ocr-hin` for Hindi)
- Poppler utilities (used by `pdf2image`)

## 1. Get the code

```bash
git clone https://github.com/Imran-Munge/DISCHARGE-SUMMARY.git
cd DISCHARGE-SUMMARY
```

If you already have the repository:

```bash
git pull
```

## 2. Create the local PostgreSQL database

Make sure PostgreSQL is running. On Ubuntu:

```bash
sudo systemctl enable --now postgresql
sudo -u postgres psql
```

At the PostgreSQL prompt, create a local role and database (choose your own password):

```sql
CREATE ROLE discharge_user WITH LOGIN PASSWORD 'change_this_local_password';
CREATE DATABASE discharge_summary OWNER discharge_user;
\q
```

If you already have a PostgreSQL role/database for this project, reuse those instead of creating duplicates.

## 3. Configure and start the backend

Run from the repository root:

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env
```

Edit `backend/.env`. At minimum, set a working local database URL and a unique OTP salt:

```env
APP_ENV=development
DATABASE_URL=postgresql+psycopg://discharge_user:change_this_local_password@localhost:5432/discharge_summary
OTP_HASH_SALT=replace_with_a_long_random_secret
FRONTEND_ORIGINS=http://localhost:3000,http://127.0.0.1:3000
EMAIL_PROVIDER=test
SMS_PROVIDER=test
```

Generate a random OTP salt with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Copy the generated value into `OTP_HASH_SALT`. Keep `.env` private; never commit real credentials or patient data.

Apply database migrations and start the API:

```bash
python -m alembic upgrade head
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Keep this terminal open. The API is available at:

- API root: http://localhost:8000/
- Swagger docs: http://localhost:8000/docs
- Liveness probe: http://localhost:8000/health/live
- Readiness / database probe: http://localhost:8000/health/ready

Run backend commands from the `backend/` directory with its virtual environment activated. Prefer `python -m ...` so commands use the same interpreter where dependencies were installed.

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

The Google client ID is needed for the Admin Google sign-in flow. Configure the matching local origin in the Google OAuth client. Do not put private API keys, database credentials, Resend keys or AI provider keys in `NEXT_PUBLIC_*` variables.

Start the frontend:

```bash
npm run dev
```

Open http://localhost:3000.

## 5. Local sign-in and onboarding

- The Admin flow uses the Google account configured by backend `PLATFORM_ADMIN_EMAIL` and the registered Google client ID.
- Hospital users sign in with the username and password provisioned by the platform admin.
- With `EMAIL_PROVIDER=test`, local email verification can be completed using the development OTP returned by the local-only flow. Do not use test providers in production.
- The current onboarding and environment details are documented in [backend/docs/LOCAL_ONBOARDING.md](backend/docs/LOCAL_ONBOARDING.md).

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

## 7. Optional upload-scanning worker

The upload scanner is a separate backend process. Run it only when the database scan-worker role/connection, private storage credentials and a reachable ClamAV daemon have been configured. Set the scanner-related values in `backend/.env` (including `MALWARE_SCANNER_HOST`, `MALWARE_SCANNER_PORT`, and the restricted `UPLOAD_SCAN_DATABASE_URL` where required).

From `backend/` with `.venv` active, start it in its own terminal:

```bash
python -m app.services.upload_scan_worker
```

Do not treat an upload as safe merely because it was accepted by the API. Keep the quarantine/scan workflow enabled and do not bypass scan status checks.

## Useful commands

| Task | Command | Run from |
|---|---|---|
| Start API | `python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000` | `backend/` |
| Apply migrations | `python -m alembic upgrade head` | `backend/` |
| Migration status | `python -m alembic current` | `backend/` |
| Backend tests | `python -m pytest` | `backend/` |
| Start frontend | `npm run dev` | `frontend/` |
| Frontend tests | `npm test` | `frontend/` |
| Frontend lint | `npm run lint` | `frontend/` |
| Production frontend build | `npm run build` | `frontend/` |

## More documentation

- [Local onboarding and email setup](backend/docs/LOCAL_ONBOARDING.md)
- [Project plan](docs/PROJECT_PLAN.md)
- [Architecture](docs/ARCHITECTURE.md)

## Security and production notes

- Keep database, OAuth, email, Cloudinary and AI credentials in backend environment secrets, not in source control or browser-visible variables.
- Use HTTPS, secure cookies, production OAuth origins and a production email/SMS provider when deploying.
- Preserve tenant scoping, upload quarantine and malware-scan checks, and clinician review/approval boundaries.
- Do not use real patient information in development or send it to external AI providers until privacy, security, contractual and regulatory reviews are complete.
