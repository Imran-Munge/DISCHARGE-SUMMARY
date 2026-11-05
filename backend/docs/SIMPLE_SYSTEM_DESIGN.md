# Simple system design — Discharge Summary

## Product entry
The root route redirects to `/login`, which presents two large role choices:
- **Admin** — Google authentication restricted to the verified `PLATFORM_ADMIN_EMAIL` (currently `blackmintlabs@gmail.com`).
- **User** — username and password authentication.

## Admin lifecycle
1. The platform owner signs in with Google.
2. The admin opens `/admin`.
3. Admin creates a user with username, initial password, email and mobile number.
4. The backend creates a pending user and a dedicated tenant/workspace, stores only a password hash, and creates an email-verification OTP hash with a ten-minute expiry and five-attempt limit.
5. Resend delivers the OTP. In local/test mode only, the OTP is returned in the response for testing.
6. The admin enters the code. Successful verification activates the user and membership.
7. The admin can view users and disable an account.

## User lifecycle
1. The user selects **User** and signs in with username and password.
2. Email verification and active membership are required before a session is issued.
3. The user opens `/patients`, creates a patient with name, mobile and optional email.
4. Patient records are stored in PostgreSQL and scoped by both the authenticated owner ID and that user's tenant.
5. Selecting a patient opens `/create-summary?patient_id=<id>`; the intake screen loads only the signed-in user's patients.

## Main data model
- `User`: email, username, phone, password hash, email verification state, account status.
- `PlatformAdmin`: platform-owner privilege; owner email is checked against server configuration.
- `Tenant`: one private workspace per provisioned user.
- `TenantMembership`: binds the user to their workspace.
- `Patient`: tenant ID + owner user ID + patient code + name + phone + email.
- `AuthSession`: server-side session; browser cookie is HttpOnly.

## API surface
- `POST /v1/admin/users` — platform admin provisions a user and sends email OTP.
- `POST /v1/admin/users/verify-email` — platform admin verifies the OTP and activates the user.
- `GET /v1/admin/users` — list accounts for the platform admin.
- `POST /v1/admin/users/{id}/disable` — disable an account.
- `POST /v1/auth/password/login` — username/password sign-in.
- `GET /v1/patients` / `POST /v1/patients` — list/create the signed-in user's patient records.
- `GET /v1/patients/{id}` — retrieve only a record owned by the signed-in user.

## Security boundaries
- The platform-owner email is server-configured; the browser cannot grant admin privileges.
- Passwords are hashed; OTP values are hashed, expire, and have a bounded attempt count.
- Sessions are HttpOnly cookies.
- Patient APIs derive owner and tenant from the authenticated session; clients cannot submit an owner ID.
- User accounts are isolated into individual tenant workspaces.
- Do not use real patient information until deployment security, privacy, access-control and clinical-safety review is complete.

## Current scope boundary
Patient creation and listing are now persistent. The existing discharge-summary intake UI is connected to the selected patient, but file uploads, transcription, AI extraction, saved summary drafts, clinician approval/signature and PDF export remain separate implementation milestones. The intake page must not be represented as a completed clinical workflow yet.
