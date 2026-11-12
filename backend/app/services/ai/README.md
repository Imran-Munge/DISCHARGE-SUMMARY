# AI generation foundation (provider-agnostic)

This is scaffolding only. It makes no network calls and does not process file bytes.

## Current flow
1. Build an encounter context scoped to the authenticated tenant and requested encounter.
2. Include only uploads marked clean; classify supported document and audio MIME types separately.
3. Keep audio transcription and structured draft generation behind provider interfaces.
4. Use the mock generator to test wiring without producing clinical content.

## Next stages
- Private storage reader that rechecks tenant, encounter, and clean status before reading bytes.
- PDF/DOCX extraction with page-level source references; OCR for scanned pages.
- Audio transcription job and clinician transcript correction.
- Persistent generation jobs, retry/idempotency, audit events, and cost telemetry.
- Backend-only real provider adapter and configuration.
- Evidence mapping, missing/conflict validation, clinician approval, deterministic PDF rendering.

Do not send real patient information to a provider until privacy, security, contractual, and regulatory review is complete. Never expose provider credentials to the frontend.
