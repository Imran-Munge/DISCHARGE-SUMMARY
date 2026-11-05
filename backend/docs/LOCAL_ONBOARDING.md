# Local and production onboarding

The product now has a simple role-first entry point:

- **Admin:** Google sign-in for the verified account configured in `PLATFORM_ADMIN_EMAIL` (currently `blackmintlabs@gmail.com`).
- **User:** username and password issued by the platform admin. The account becomes active only after its email OTP is verified.

## Local setup

1. Configure `backend/.env`:

   ```env
   APP_ENV=development
   PLATFORM_ADMIN_EMAIL=blackmintlabs@gmail.com
   GOOGLE_CLIENT_IDS=YOUR_GOOGLE_CLIENT_ID
   EMAIL_PROVIDER=test
   OTP_HASH_SALT=YOUR_LONG_RANDOM_SECRET
   FRONTEND_ORIGINS=http://localhost:3000,http://127.0.0.1:3000
   ```

2. Generate the local OTP hash salt:

   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

3. Configure `frontend/.env.local`:

   ```env
   NEXT_PUBLIC_GOOGLE_CLIENT_ID=YOUR_GOOGLE_CLIENT_ID
   NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
   ```

4. Apply migrations:

   ```bash
   cd backend
   source .venv/bin/activate
   alembic upgrade head
   ```

5. Start the backend and frontend, then open `http://localhost:3000`.

With `EMAIL_PROVIDER=test` in development, the user-creation response includes a local-only OTP so you can complete the verification flow without sending email. Never enable this behavior in production.

## Admin and user flow

1. Choose **Admin** and continue with Google using `blackmintlabs@gmail.com`.
2. On `/admin`, create a user with username, initial password, email and mobile number.
3. The backend creates a separate workspace for that account and sends a six-digit email verification code.
4. Enter the OTP in the admin panel. The account and its workspace membership become active only after successful verification.
5. The new user chooses **User** on the first screen and signs in with their username and password.
6. The user creates patients on `/patients`. Patient records are stored in PostgreSQL and scoped to that user.
7. Opening a patient card loads that patient into the existing summary intake flow.

The platform owner can list users and disable accounts from `/admin`.

## Production email with Resend

Verify `blackmintlabs.com` in Resend and publish the exact SPF/DKIM DNS records shown by Resend before enabling sending.

Backend secrets:

```env
APP_ENV=production
PLATFORM_ADMIN_EMAIL=blackmintlabs@gmail.com
GOOGLE_CLIENT_IDS=YOUR_GOOGLE_CLIENT_ID
EMAIL_PROVIDER=resend
RESEND_API_KEY=re_...
EMAIL_FROM="Discharge Summary <noreply@blackmintlabs.com>"
OTP_HASH_SALT=YOUR_LONG_RANDOM_SECRET
FRONTEND_ORIGINS=https://blackmintlabs.com,https://www.blackmintlabs.com
AUTH_COOKIE_SECURE=true
AUTH_COOKIE_SAMESITE=lax
PASSWORD_RESET_BASE_URL=https://blackmintlabs.com/reset-password
```

Frontend production variables:

```env
NEXT_PUBLIC_GOOGLE_CLIENT_ID=YOUR_GOOGLE_CLIENT_ID
NEXT_PUBLIC_API_BASE_URL=https://YOUR_API_HOST
```

Add `http://localhost:3000`, `https://blackmintlabs.com` and `https://www.blackmintlabs.com` to Google OAuth authorized JavaScript origins as appropriate. Configure the production frontend and backend domains in their hosting platforms. Keep Resend keys, database URLs, Google secrets and OTP salts in the backend secret manager, never in Git or a `NEXT_PUBLIC_` variable.

## Important scope boundary

Patient creation and owner-scoped patient listing are persistent. The existing summary intake screen now loads the selected patient, but it still stages notes/files in the browser. Secure file upload, transcription, AI extraction, saved summary drafts, clinician approval/signature and final PDF export are not yet implemented end-to-end. Use synthetic patient data until security, privacy and clinical-safety reviews are complete.
