# DISCHARGE-SUMMARY: Cloudinary → Cloudflare R2 Migration Report

## Consolidated Architecture Report

### 1. Current Cloudinary Architecture

**Two Primary Storage Services:**
- `CloudinaryUploadStorage` (`app/services/cloudinary_upload_storage.py`) — Documents, audio, PDFs
- `CloudinaryPatientPhotoStorage` (`app/services/patient_photo_storage.py`) — Patient photos with 512x512 transformations

**Cloudinary SDK Methods Used:**
| Method | Purpose |
|--------|---------|
| `cloudinary.config()` | Initialize SDK with credentials |
| `cloudinary.uploader.upload()` | Store files (raw/video/image) |
| `cloudinary.api.resource_by_asset_id()` | Fetch asset metadata by immutable asset_id |
| `cloudinary.utils.private_download_url()` | Generate time-limited signed download URLs |
| `cloudinary.uploader.destroy()` | Delete single authenticated resource |
| `cloudinary.api.delete_resources_by_asset_ids()` | Batch delete by asset_ids |
| `cloudinary.utils.cloudinary_url()` | Generate signed URL for PDF download |

**Resource Types & Public ID Patterns:**
- **Documents/PDFs**: `resource_type="raw"`, `public_id="discharge-uploads/{tenant_id}/{upload_id}"`
- **Audio**: `resource_type="video"`, `public_id="discharge-uploads/{tenant_id}/{upload_id}"`
- **Patient Photos**: `resource_type="image"`, `public_id="patient-photos/{tenant_id}/{patient_id}/{uuid}"`, with transformation: 512x512, crop:limit, quality:auto:good
- **All**: `type="authenticated"` (never public)

**Environment Variables (Required):**
```bash
CLOUDINARY_CLOUD_NAME=
CLOUDINARY_API_KEY=
CLOUDINARY_API_SECRET=
```

---

### 2. Complete Cloudinary Dependency Inventory

**Core Storage Services (2 files):**
- `app/services/cloudinary_upload_storage.py` — 109 lines
- `app/services/patient_photo_storage.py` — 121 lines

**API Endpoints Using Storage (3 files):**
- `app/api/uploads.py` — 6 endpoints (create, content, complete, download, delete, scan retry)
- `app/api/patients.py` — 3 endpoints (upload, view, delete photo)
- `app/api/encounters.py` — PDF generation/download (referenced in imports)

**Background Workers (2 files):**
- `app/services/upload_scan_worker.py` — Malware scanning
- `app/services/pdf.py` — PDF generation & download URL

**AI Pipeline (2 files):**
- `app/services/ai/context.py` — Builds encounter context, reads audio for transcription
- `app/services/ai/pipeline.py` — Document extraction with retry logic

**Database Models (1 file):**
- `app/models/identity.py` — 4 models with storage columns

**Tests (3 files):**
- `tests/test_cloudinary_upload_storage.py` — 4 tests
- `tests/test_patient_photos.py` — 11 tests
- `tests/test_encounters.py` — 2 Cloudinary-specific tests

---

### 3. Every Affected File and Function

| File | Functions/Classes | Migration Priority |
|------|-------------------|-------------------|
| `app/services/cloudinary_upload_storage.py` | `CloudinaryUploadStorage` (store, read_private_object, delete, validate) | **CRITICAL** |
| `app/services/patient_photo_storage.py` | `CloudinaryPatientPhotoStorage` (store_patient_photo, read_private_object, delete_private_object, validate_patient_photo) | **CRITICAL** |
| `app/services/storage.py` | `PrivateS3Storage` (create_upload_grant, verify_uploaded_object, create_download_url) | **HIGH** (extend for R2) |
| `app/api/uploads.py` | 6 endpoint functions | **HIGH** |
| `app/api/patients.py` | 3 endpoint functions | **HIGH** |
| `app/services/pdf.py` | `generate_discharge_summary_pdf`, `get_pdf_download_url` | **HIGH** |
| `app/services/upload_scan_worker.py` | `process_one`, `main` | **HIGH** |
| `app/services/ai/context.py` | `build_encounter_context` | **MEDIUM** |
| `app/services/ai/pipeline.py` | `_read_storage_with_retry`, `PipelineOrchestrator.process_encounter` | **MEDIUM** |
| `app/core/config.py` | Settings (add R2 env vars) | **HIGH** |
| `app/models/identity.py` | 4 model classes | **NONE** (compatible) |

---

### 4. Current Patient-Document Lifecycle

```
1. UPLOAD CREATION
   POST /v1/tenants/{tenant_id}/uploads
   → Creates UploadObject with storage_key="pending/{tenant_id}/{upload_id}"
   → Status: "pending_upload"

2. CONTENT UPLOAD
   PUT /v1/tenants/{tenant_id}/uploads/{upload_id}/content
   → CloudinaryUploadStorage.store() → Cloudinary authenticated upload
   → Returns asset_id → stored in UploadObject.storage_key
   → Status: "pending_upload"

3. UPLOAD COMPLETION
   POST /v1/tenants/{tenant_id}/uploads/{upload_id}/complete
   → CloudinaryUploadStorage.read_private_object() → verify via signed URL
   → CloudinaryUploadStorage.validate() → checksum, signature, size
   → If MALWARE_SCANNING_ENABLED: status="quarantined", enqueue scan job
   → Else: status="ready"

4. MALWARE SCANNING (background worker)
   → Claim scan job → CloudinaryUploadStorage.read_private_object()
   → ClamAV INSTREAM scan
   → Result: status="clean" or status="rejected"

5. DOWNLOAD (clean uploads only)
   GET /v1/tenants/{tenant_id}/uploads/{upload_id}/download
   → CloudinaryUploadStorage.read_private_object() → signed URL (60s)
   → Stream file to client

6. PDF GENERATION (separate flow)
   POST /v1/encounters/{id}/pdf/generate
   → Generate PDF bytes → CloudinaryUploadStorage.store()
   → Store asset_id in GeneratedPDF.storage_key
   GET /v1/encounters/{id}/pdf/download
   → cloudinary.utils.cloudinary_url(sign_url=True, expires_in=300)

7. PATIENT PHOTOS (separate flow)
   POST /v1/patients/{id}/photo → CloudinaryPatientPhotoStorage.store_patient_photo()
   GET /v1/patients/{id}/photo → CloudinaryPatientPhotoStorage.read_private_object()
   DELETE /v1/patients/{id}/photo → CloudinaryPatientPhotoStorage.delete_private_object()
```

---

### 5. Database Storage-Reference Structure

| Table | Column | Type | Format | Migration Needed? |
|-------|--------|------|--------|-------------------|
| `upload_objects` | `storage_key` | String(1024) | Cloudinary asset_id | **NO** |
| `patients` | `photo_asset_id` (col: `photo_storage_key`) | String(1024) | Cloudinary asset_id | **NO** |
| `generated_pdfs` | `storage_key` | String(512) | Cloudinary asset_id | **NO** |
| `hospital_profiles` | `logo_storage_key` | String(1024) | Cloudinary asset_id | **NO** |

**All columns store immutable Cloudinary asset_ids** — no database migrations required.

---

### 6. Frontend Compatibility Requirements

**Zero frontend changes required** — all file access proxied through API:

| Frontend Action | API Endpoint | Returns |
|----------------|--------------|---------|
| Patient photo upload | `POST /v1/patients/{id}/photo` | `photo_url: "/v1/patients/{id}/photo"` |
| Patient photo view | `GET /v1/patients/{id}/photo` | Image bytes (ETag cached) |
| Document upload | `PUT /v1/.../uploads/{id}/content` | `{upload_id, status}` |
| Document download | `GET /v1/.../uploads/{id}/download` | File bytes |
| PDF download URL | `GET /v1/encounters/{id}/pdf/download` | `{download_url, expires_in_seconds: 300}` |

**Frontend never receives Cloudinary URLs directly.**

---

### 7. Security Implications

**Current Strengths:**
- ✅ Tenant isolation at app layer (explicit WHERE clauses)
- ✅ PostgreSQL RLS on all 73 tenant-owned tables
- ✅ Storage keys embed tenant_id: `discharge-uploads/{tenant_id}/{upload_id}`
- ✅ Authenticated type only — never public
- ✅ Short-lived signed URLs (60s reads, 300s PDFs)
- ✅ Defense-in-depth file validation (MIME, signatures, size, ZIP bomb protection)
- ✅ Fail-closed malware scanning (ClamAV INSTREAM)
- ✅ Audit logging for all operations

**Gaps to Address in R2 Migration:**
- ❌ No tenant verification on Cloudinary read/delete operations
- ❌ PDF download URL 5-min expiry (should be 60s)
- ❌ Worker reads full 20MB files into memory for scanning
- ❌ ClamD connection unencrypted/unauthenticated
- ❌ No automated cleanup for stale `pending_upload` records
- ❌ No rate limiting on upload endpoints

**R2-Specific Requirements:**
- Private bucket (no public access)
- Presigned URLs with tenant_id prefix conditions
- Per-tenant or shared KMS encryption
- VPC endpoint for R2 access
- S3 Object Lock for compliance
- Lifecycle rules for pending/quarantine cleanup

---

### 8. Historical Cloudinary File Migration Requirements

**Current State:**
- Existing records store asset_ids in DB
- All Cloudinary assets are `type="authenticated"`
- No migration needed if using same Cloudinary account

**If New R2 Bucket (No Cloudinary):**
1. One-time migration utility required:
   - Iterate all `upload_objects`, `patients`, `generated_pdfs`, `hospital_profiles`
   - Download each file from Cloudinary via asset_id
   - Upload to R2 with same key pattern
   - Update DB asset_id → R2 object key
   - Verify integrity (checksum match)
   - **Never auto-delete Cloudinary originals**

2. Dual-provider read support during transition:
   - Try R2 first, fallback to Cloudinary if not found
   - Or run migration before cutover

---

### 9. Recommended R2 Architecture

**New Environment Variables:**
```bash
CLOUDFLARE_R2_ACCOUNT_ID=
CLOUDFLARE_R2_ACCESS_KEY_ID=
CLOUDFLARE_R2_SECRET_ACCESS_KEY=
CLOUDFLARE_R2_BUCKET_NAME=
CLOUDFLARE_R2_ENDPOINT_URL=  # https://<account_id>.r2.cloudflarestorage.com
CLOUDFLARE_R2_REGION=auto
```

**Storage Abstraction Design:**
```
app/services/
├── storage.py                    # Base exceptions, interfaces
├── r2_storage.py                 # NEW: R2StorageAdapter implementing interface
├── cloudinary_upload_storage.py  # LEGACY: keep for migration/dual-read
├── patient_photo_storage.py      # LEGACY: keep for migration/dual-read
├── storage_factory.py            # NEW: Factory selecting backend by config
```

**Key Interface (to implement in `r2_storage.py`):**
```python
class R2StorageAdapter:
    # For documents/audio/PDFs
    def store(self, tenant_id: UUID, upload_id: UUID, content_type: str,
              expected_size: int, expected_checksum: str, body: bytes) -> str:
        """Returns R2 object key"""
    
    def read_private_object(self, object_key: str, content_type: str) -> bytes:
        """Returns file bytes via presigned GET URL"""
    
    def delete(self, object_key: str, content_type: str) -> None:
        """Deletes object from R2"""
    
    @staticmethod
    def validate(content_type: str, expected_size: int, expected_checksum: str, body: bytes) -> None:
        """Validates file signature, size, checksum"""
    
    # For patient photos (with transformation)
    def store_patient_photo(self, tenant_id: UUID, patient_id: UUID,
                            content_type: str, body: bytes) -> str:
        """Returns R2 object key; applies 512x512 resize"""
    
    def read_private_object_photo(self, object_key: str) -> tuple[bytes, str]:
        """Returns (bytes, content_type)"""
    
    def delete_private_object_photo(self, object_key: str) -> None:
        """Deletes photo from R2"""
    
    @staticmethod
    def validate_patient_photo(content_type: str, body: bytes) -> None:
        """Validates image signature, size (5MB max)"""
    
    # URL generation
    def create_download_url(self, object_key: str, expires_in: int = 60) -> str:
        """Generates presigned GET URL"""
    
    def create_pdf_download_url(self, object_key: str, expires_in: int = 60) -> str:
        """Generates presigned GET URL for PDFs"""
```

**R2 Object Key Patterns:**
- Documents: `discharge-uploads/{tenant_id}/{upload_id}`
- Patient Photos: `patient-photos/{tenant_id}/{patient_id}/{uuid}`
- PDFs: `generated-pdfs/{tenant_id}/{encounter_id}/{version}`

---

### 10. Exact Implementation Plan

#### Phase 2A: Configuration & Foundation (Week 1)
1. **Add R2 environment variables** to `app/core/config.py`
2. **Update `.env.example`** with R2 placeholders
3. **Create `app/services/r2_storage.py`** implementing full interface
4. **Create `app/services/storage_factory.py`** for backend selection
5. **Add boto3 to requirements.txt** (if not present)

#### Phase 2B: Core Storage Adapters (Week 1-2)
1. **Implement `R2UploadStorage`** in `r2_storage.py`:
   - Upload with SSE-KMS encryption
   - Presigned GET URLs with 60s expiry
   - Delete with verification
   - Same validation logic as Cloudinary
   
2. **Implement `R2PatientPhotoStorage`** in `r2_storage.py`:
   - Upload with server-side transformation (or client-side via Pillow)
   - Presigned GET URLs
   - Delete with verification
   
3. **Add PDF download URL generation** for R2 (60s expiry, not 300s)

#### Phase 2C: API Integration (Week 2)
1. **Update `app/api/uploads.py`** to use storage factory
2. **Update `app/api/patients.py`** to use storage factory
3. **Update `app/services/pdf.py`** to use storage factory
4. **Update `app/services/upload_scan_worker.py`** to use storage factory

#### Phase 2D: AI Pipeline Integration (Week 2-3)
1. **Update `app/services/ai/context.py`** to use storage factory
2. **Update `app/services/ai/pipeline.py`** to use storage factory
3. **Ensure `_read_storage_with_retry` works with R2**

#### Phase 2E: Configuration & Testing (Week 3)
1. **Add factory configuration** based on env vars
2. **Update tests** to mock R2 client (not Cloudinary)
3. **Run full test suite**
4. **Verify all API contracts preserved**

#### Phase 2F: Security Hardening (Week 3)
1. **Add tenant_id verification** on all read/delete operations
2. **Implement R2 bucket policy** enforcement at init
3. **Add KMS key validation**
4. **Reduce PDF download TTL to 60s**
5. **Add streaming to ClamAV** (don't load full file in memory)

#### Phase 2G: Migration & Cleanup (Week 3-4)
1. **Write historical migration utility** (optional, for new R2 bucket)
2. **Add dual-read support** during transition (optional)
3. **Remove Cloudinary SDK** from requirements after verification
4. **Update deployment documentation**

---

### File Ownership Assignment

| Owner | Files |
|-------|-------|
| **Lead Agent** | `r2_storage.py`, `storage_factory.py`, `config.py`, `.env.example`, PDF URL generation, integration testing |
| **Agent 1 (Storage)** | `r2_storage.py` core implementation, unit tests |
| **Agent 2 (Backend)** | `uploads.py`, `pdf.py`, `upload_scan_worker.py`, AI pipeline integration |
| **Agent 3 (Security)** | Security hardening, tenant verification, R2 bucket policy, presigned URL conditions |
| **Agent 4 (Compatibility)** | `patients.py`, test updates, migration utility, frontend verification |

---

### Verification Checklist

**Storage Operations:**
- [ ] R2 upload documents/audio/PDFs
- [ ] R2 download with presigned URLs (60s)
- [ ] R2 delete with verification
- [ ] R2 patient photo upload with 512x512 transform
- [ ] R2 patient photo download
- [ ] R2 patient photo delete
- [ ] PDF download URL generation (60s expiry)

**Security:**
- [ ] Private bucket verified at init
- [ ] Tenant_id verified on all read/delete
- [ ] Presigned URLs include tenant prefix condition
- [ ] SSE-KMS encryption with key validation
- [ ] No credentials in logs
- [ ] Streaming to ClamAV (no full file in memory)

**Workflow Integration:**
- [ ] Upload → Complete → Scan → Clean/Reject
- [ ] PDF generation and download
- [ ] Patient photo upload/view/delete
- [ ] AI document extraction
- [ ] AI audio transcription

**Tests:**
- [ ] All existing tests pass with R2 mock
- [ ] New R2-specific tests added
- [ ] Security regression tests pass
- [ ] Frontend integration tests pass

**Deployment:**
- [ ] `.env.example` updated
- [ ] Documentation updated
- [ ] Cloudinary SDK removed
- [ ] Migration utility documented (if needed)

---

## Definition of Done

The migration is complete only when:

1. ✅ Cloudflare R2 integrated through centralized storage implementation
2. ✅ Existing application workflows remain functional
3. ✅ Existing API contracts preserved
4. ✅ Patient documents remain private (R2 private bucket)
5. ✅ Tenant isolation remains intact (verified at storage layer)
6. ✅ Malware scanning and file validation remain functional
7. ✅ Automated tests pass (backend + frontend)
8. ✅ Frontend integration remains compatible (no changes)
9. ✅ Deployment configuration documented
10. ✅ Historical Cloudinary references have safe migration strategy

**Expected Final Workflow:**
1. Create Cloudflare R2 bucket
2. Generate bucket-scoped R2 API credentials
3. Add credentials to backend deployment environment
4. Restart/redeploy backend
5. Use existing hospital application normally

No further source-code changes required to connect R2 account.