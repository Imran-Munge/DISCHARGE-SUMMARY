# SMS OTP Authentication API

The OTP flow uses only the backend. SMS provider credentials and OTP configuration are not exposed to the frontend.

## Configuration

For local development and automated tests:

```env
SMS_PROVIDER=test
OTP_HASH_SALT=<high-entropy-secret>
AUTH_SESSION_TTL_SECONDS=2592000
```

The `test` sender does not deliver SMS messages and is not for production.

For AWS SNS:

```env
SMS_PROVIDER=aws_sns
SMS_REGION=ap-south-1
SMS_SENDER_ID=
SMS_TRANSACTIONAL_TYPE=Transactional
OTP_HASH_SALT=<high-entropy-secret>
```

Use AWS workload or IAM credentials. Long-lived AWS credentials may be supplied through the AWS standard credential environment variables, but are not required when a workload role is attached.

## Send OTP

```http
POST /v1/auth/otp/send
Content-Type: application/json
Origin: http://localhost:3000

{"phone":"+919876543210"}
```

The response is generic:

```json
{
  "status": "accepted",
  "challenge_id": null,
  "retry_after_seconds": 0
}
```

For an eligible phone, delivery may return `otp_sent`, the challenge ID, and resend cooldown. The API intentionally uses the same acceptance outcome for ineligible users.

The phone is normalized to E.164. A challenge lasts five minutes and expires even if another challenge is issued.

Limits:

- Maximum five sends per normalized phone per rolling hour.
- Maximum ten sends per client IP per rolling hour.
- Resend after at least 60 seconds.
- Maximum five verification attempts per challenge.

## Verify OTP

```http
POST /v1/auth/otp/verify
Content-Type: application/json
Origin: http://localhost:3000

{
  "challenge_id": "uuid",
  "phone": "+919876543210",
  "code": "123456",
  "invitation_code": "optional"
}
```

A successful response contains the current user and creates the existing HTTP-only, database-backed session cookie:

```json
{
  "status": "authenticated",
  "user": {
    "user_id": "uuid",
    "email": null,
    "memberships": [],
    "is_platform_admin": false
  }
}
```

The session expires after 30 days and can be revoked through logout. All session and OTP requests require credentials to be included by the client.

## Access requirements

OTP authentication is restricted to:

- an active existing user with an active hospital membership; or
- a platform administrator; or
- an unaccepted, unexpired invitation whose normalized phone matches the supplied phone.

An invitation phone must be supplied when the invitation is created. OTP login does not create public or unrestricted accounts.

## Security behavior

- Only OTP hashes are persisted.
- Challenge replay and verification after expiry are rejected.
- Five incorrect attempts exhaust a challenge.
- Failed attempts and rate-limit decisions are audited without OTP values, tokens, or full phone numbers.
- SMS delivery failures return `503` and are audited without provider response bodies.
