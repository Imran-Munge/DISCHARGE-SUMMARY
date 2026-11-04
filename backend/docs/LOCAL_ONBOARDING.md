# First platform administrator and hospital onboarding

This is the operator-led, first-run setup for a new deployment. Use synthetic data until security, privacy, and clinical workflows have been independently reviewed.

## 1. Configure the deployment

Set these values in your deployment secret manager (not in Git):

- `APP_ENV=production`
- `DATABASE_URL` for the production PostgreSQL database
- `GOOGLE_CLIENT_IDS` with the exact registered Google OAuth web client ID
- `PLATFORM_ADMIN_BOOTSTRAP_TOKEN` with a cryptographically random value of at least 32 bytes
- `FRONTEND_ORIGINS` with the exact HTTPS origin of the deployed frontend
- `AUTH_COOKIE_SECURE=true`
- `AUTH_COOKIE_SAMESITE=lax`
- `NEXT_PUBLIC_GOOGLE_CLIENT_ID` with the same Google web client ID
- `NEXT_PUBLIC_API_BASE_URL` with the HTTPS API origin

Generate a setup key in a trusted operator environment:

```sh
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Store the generated key only in the backend secret manager and provide it through a separate secure channel to the designated platform owner. Never put it in a URL, source control, logs, or chat.

The one-time bootstrap is allowed only while the database has no platform administrator and no bootstrap claim. The backend stores the claim in the database, verifies the Google identity, and compares the supplied key in constant time. Once claimed, the key cannot create another first administrator.

## 2. First platform administrator

1. Run database migrations as part of deployment: `alembic upgrade head`.
2. Open the deployed `/login` page.
3. Expand **First-time platform administrator setup**.
4. Enter the one-time setup key and continue with Google using the designated platform owner's account.
5. The backend creates the first platform administrator and the browser redirects to the workspace.
6. Open **Platform administration** from the workspace navigation.

Immediately remove `PLATFORM_ADMIN_BOOTSTRAP_TOKEN` from the backend secret manager and restart/redeploy the API after the first successful claim. The database bootstrap claim remains and prevents reuse.

For additional platform administrators, use a controlled operator process to provision their verified provider identity; do not share the first-run setup key.

## 3. Create a hospital and its first administrator

1. In **Platform administration**, enter the hospital name, first administrator's work email, and timezone.
2. Select **Create hospital workspace**.
3. Copy the one-time invitation link and deliver it to the named administrator through an approved secure channel.
4. The hospital administrator opens the link and continues with Google using the exact invited, verified email.
5. The invitation is single-use and expires after seven days.

## 4. Invite doctors and staff

1. The hospital administrator opens **Invite team**.
2. Selects their hospital workspace and enters the colleague's work email.
3. Assigns one of the available roles:
   - `doctor`: clinical review and approval permissions, subject to hospital policy.
   - `medical_staff`: prepare and edit drafts; cannot approve/sign.
   - `hospital_admin`: manage the hospital team and workspace.
4. Copies and securely sends the invitation link.
5. The invitee accepts with the exact verified email address.

## 5. Verify onboarding in the interface

- Sign in as the platform administrator and confirm **Platform administration** is available.
- Create a synthetic hospital and provision its first administrator.
- Sign in as that administrator and confirm **Invite team** is available.
- Invite a doctor and a medical staff member using separate test accounts.
- Confirm an uninvited account cannot enter the hospital.
- Confirm invitations cannot be reused or accepted by a different email.
- Confirm hospital administrators cannot access platform-level administration.
- Confirm medical staff cannot perform clinician sign-off.

## Operational security notes

- Use HTTPS in production and keep session cookies secure and HTTP-only.
- Keep the bootstrap key and all provider/database credentials in a secret manager.
- Configure Amazon SES with a verified sender identity and workload IAM permissions to send invitations automatically. If SES is not configured or delivery fails, the administrator can copy and securely deliver the generated invitation link.
- Do not use real patient information for onboarding tests.
- Complete security, privacy, backup/restore, audit-retention, and clinical-safety reviews before production patient use.
