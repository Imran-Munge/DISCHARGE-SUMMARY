# Patient batch processing worker

Patient batch processing runs in a separate background process. The API only
validates and enqueues each patient's job; it does not run OCR or summary
generation inside the upload or HTTP request.

## Render deployment

Create one **Background Worker** service for this repository in the Render
dashboard. Use the same branch, backend root directory, build command, runtime
image, and environment group as the existing FastAPI backend service.

**Start command**

```bash
python -m app.services.batch_processing_worker
```

Use the same production `DATABASE_URL` as the FastAPI application. The worker
needs normal application database permissions because it reads private upload
records and persists extraction, normalization, generation, validation, and
processing-job state. Do not use `UPLOAD_SCAN_DATABASE_URL`; that URL is for
the restricted malware scanner database role only.

The worker also needs the same private Cloudflare R2 environment variables and
the same local OCR runtime as the API (including Tesseract). Reuse the existing
environment group instead of copying secrets into source control or a new
configuration file.

This process does not need an inbound HTTP port. Configure it as a background
worker, not as another web service.

## Initial operating limits

The default configuration is (concurrency starts at one because a safe two-worker OCR capacity has not yet been benchmarked):

| Setting | Default | Purpose |
|---|---:|---|
| `BATCH_PROCESSING_MAX_CONCURRENCY` | `1` | Patients processed concurrently by each worker instance |
| `BATCH_PROCESSING_WORKER_POLL_SECONDS` | `2` | Queue idle polling interval |
| `BATCH_PROCESSING_LEASE_SECONDS` | `600` | Lease expiry if a worker dies |
| `BATCH_PROCESSING_MAX_ATTEMPTS` | `4` | Maximum attempts per patient, including the first attempt |
| `BATCH_PROCESSING_RETRY_BASE_SECONDS` | `15` | First automatic retry delay |
| `BATCH_PROCESSING_RETRY_MAX_SECONDS` | `900` | Maximum automatic retry delay |

Keep one worker instance initially. The concurrency limit applies per worker
instance; adding replicas increases total concurrent OCR jobs. Increase concurrency
only after measuring memory, CPU, OCR duration, database connections, R2 latency,
and failure rates on representative synthetic hospital documents.

## Queue and restart behavior

- Queue rows and patient processing state are persisted in PostgreSQL.
- A patient is claimed with a row lock and `SKIP LOCKED`, so concurrent worker
  instances do not own the same due item.
- A lease heartbeat is renewed while the pipeline runs.
- If a worker exits unexpectedly, the item's lease expires and the next worker
  reconciles the existing `ProcessingJob` before retrying or marking failure.
- Recoverable failures use bounded exponential backoff. Provider-authentication,
  quota, and unavailable-model failures are not automatically retried.
- A failed patient can be manually retried without re-queuing other patients.
- Each generated summary remains a draft. Doctor review and finalization are
  still separate steps.

The queue is database-backed; no Redis instance or external AI inference
service is used by this batch worker.
