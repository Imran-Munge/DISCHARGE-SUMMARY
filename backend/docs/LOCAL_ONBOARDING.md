# Local and production onboarding

The platform owner is configured by email. Google sign-in is reserved for the verified Google account:

`blackmintlabs@gmail.com`

No bootstrap password or one-time administrator setup key is required.

## Local development

1. Set `PLATFORM_ADMIN_EMAIL=blackmintlabs@gmail.com` in `backend/.env`.
2. Configure `GOOGLE_CLIENT_IDS` in `backend/.env` and `NEXT_PUBLIC_GOOGLE_CLIENT_ID` in `frontend/.env.local`.
3. Set `OTP_HASH_SALT` to a long random secret. Generate one with:

   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

4. Keep `EMAIL_PROVIDER=test` locally. When you create a hospital or invite a user, the API returns the one-time PIN in development/test mode so you can test the activation flow.
5. Run database migrations:

   ```bash
   cd backend
   alembic upgrade head
   ```

6. Start the API and frontend. Open `/login` and use Continue with Google with `blackmintlabs@gmail.com`.

## Production email with Resend

Use the verified domain `blackmintlabs.com` as the sending domain. The platform owner's Gmail address is an account identity, not the sender address.

Backend secrets:

```env
APP_ENV=production
PLATFORM_ADMIN_EMAIL=blackmintlabs@gmail.com
EMAIL_PROVIDER=resend
RESEND_API_KEY=re_...
EMAIL_FROM=Discharge Summary <noreply@blackmintlabs.com>
OTP_HASH_SALT=YOUR_LONG_RANDOM_SECRET
INVITATION_PIN_TTL_SECONDS=600
INVITATION_PIN_MAX_ATTEMPTS=5
FRONTEND_ORIGINS=https://blackmintlabs.com,https://www.blackmintlabs.com
AUTH_COOKIE_SECURE=true
AUTH_COOKIE_SAMESITE=lax
PASSWORD_RESET_BASE_URL=https://blackmintlabs.com/reset-password
```

In Resend, add `blackmintlabs.com`, publish the DNS records it supplies (SPF, DKIM and any recommended DMARC record), and wait until the domain is verified before sending production invitations. Store the API key only in the backend secret manager. Set the Google OAuth JavaScript origins to `http://localhost:3000`, `https://blackmintlabs.com` and `https://www.blackmintlabs.com`. The deployed frontend and API must also be added to their respective hosting environment settings.

## Account workflow

1. The configured platform owner signs in with Google. The backend verifies the Google token and email; only the configured owner email receives platform-admin privileges.
2. The platform owner creates a hospital and enters the first hospital administrator's email.
3. The system emails a six-digit setup PIN to that address.
4. The invited administrator enters the same email, the PIN and a new password on the sign-in page.
5. Hospital administrators can invite doctors, medical staff and additional hospital administrators. Each invite receives its own one-time PIN.
6. PINs expire after ten minutes, allow at most five attempts and are consumed once.
7. Existing team members sign in with their invited email and personal password. Password reset links are delivered by the configured email provider.

## Clinical and security reminders

- Keep real credentials, database URLs and email API keys out of Git.
- Do not put patient names, diagnoses, discharge summaries or other clinical information in invitation or password-reset emails.
- Use synthetic data until clinical workflows, privacy controls, audit coverage, backup/restore, and clinical-safety validation have been reviewed for production.
- A successful login or invitation flow does not make the AI summary pipeline or clinical approval workflow production-ready.
