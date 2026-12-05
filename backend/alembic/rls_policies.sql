-- =============================================================================
-- Supabase Row Level Security (RLS) Policies
-- =============================================================================
--
-- PURPOSE:
--   Enforce tenant-level row visibility at the database layer so that no row
--   belonging to one tenant can be read or written by another tenant's
--   application context.
--
-- ARCHITECTURE:
--   The FastAPI backend establishes tenant context per transaction by executing
--   `SET LOCAL myapp.tenant_id = '<tenant_uuid>'` immediately after
--   authentication and before any tenant-scoped query. RLS policies below read
--   that setting via `current_setting()` and compare it against each row's
--   `tenant_id` column.
--
--   Platform administrators set `myapp.is_platform_admin = 'true'` to bypass
--   tenant-level restrictions and access all tenants' data.
--
--   No Supabase Auth is assumed. The backend retains full control of
--   authentication and authorization; RLS is a defense-in-depth layer only.
--
-- APPLICATION REQUIREMENTS:
--   1. After authenticating the user and resolving their active tenant,
--      execute:
--        SELECT set_config('myapp.user_id', '<uuid>', true);
--        SELECT set_config('myapp.tenant_id', '<uuid>', true);
--      (Use set_config(..., true) so the setting is transaction-local and
--       rolls back with the transaction.)
--   2. Platform administrators also set:
--        SELECT set_config('myapp.is_platform_admin', 'true', true);
--   3. The application must never allow end-user-supplied values to set
--      myapp.tenant_id, myapp.user_id, or myapp.is_platform_admin. They must
--      come from the authenticated session's tenant membership and admin flag.
--   4. RLS policies are enforced only for roles that are not the table owner
--      and not superusers. The FastAPI service connection must NOT be a table
--      owner or superuser. Use a dedicated non-owner role (e.g. `app_user`)
--      granted only SELECT/INSERT/UPDATE/DELETE on the tables it needs.
--   5. Every tenant-scoped route must use a dependency that establishes
--      tenant context (get_tenant_db or get_tenant_db_for_tenant) before
--      executing tenant-scoped queries.
--   6. Platform administration routes must set myapp.user_id and
--      myapp.is_platform_admin before accessing tenant-owned tables.
--
-- =============================================================================

-- ---------------------------------------------------------------------------
-- 1. Enable RLS on all tenant-owned tables
-- ---------------------------------------------------------------------------

ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE hospital_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_invitations ENABLE ROW LEVEL SECURITY;
ALTER TABLE upload_objects ENABLE ROW LEVEL SECURITY;
ALTER TABLE upload_scan_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE patients ENABLE ROW LEVEL SECURITY;
ALTER TABLE encounters ENABLE ROW LEVEL SECURITY;
ALTER TABLE discharge_summaries ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_extractions ENABLE ROW LEVEL SECURITY;
ALTER TABLE extraction_pages ENABLE ROW LEVEL SECURITY;
ALTER TABLE audio_transcriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE transcription_segments ENABLE ROW LEVEL SECURITY;
ALTER TABLE normalization_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE generation_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE draft_sections ENABLE ROW LEVEL SECURITY;
ALTER TABLE draft_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE validation_results ENABLE ROW LEVEL SECURITY;
ALTER TABLE validation_issues ENABLE ROW LEVEL SECURITY;
ALTER TABLE doctor_reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE processing_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE patient_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE patient_batch_items ENABLE ROW LEVEL SECURITY;

-- ---------------------------------------------------------------------------
-- 2. RLS policies — SELECT (tenant-scoped)
-- ---------------------------------------------------------------------------

-- tenants: readable by platform admins (any tenant) or members (own tenant only)
DROP POLICY IF EXISTS tenants_tenant_isolation ON tenants;
CREATE POLICY tenants_tenant_isolation ON tenants
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR (
            current_setting('myapp.user_id', true) IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM tenant_memberships tm
                WHERE tm.tenant_id = tenants.id
                  AND tm.user_id = current_setting('myapp.user_id', true)::uuid
                  AND tm.status = 'active'
            )
        )
    );

-- hospital_profiles: tied to tenant
DROP POLICY IF EXISTS hospital_profiles_tenant_isolation ON hospital_profiles;
CREATE POLICY hospital_profiles_tenant_isolation ON hospital_profiles
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- tenant_memberships: readable by platform admins or the membership's own user
DROP POLICY IF EXISTS tenant_memberships_tenant_isolation ON tenant_memberships;
CREATE POLICY tenant_memberships_tenant_isolation ON tenant_memberships
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR (
            current_setting('myapp.user_id', true) IS NOT NULL
            AND current_setting('myapp.user_id', true)::uuid = user_id
        )
    );

-- tenant_invitations: visible within tenant (platform admin or member)
DROP POLICY IF EXISTS tenant_invitations_tenant_isolation ON tenant_invitations;
CREATE POLICY tenant_invitations_tenant_isolation ON tenant_invitations
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- upload_objects: visible within tenant
DROP POLICY IF EXISTS upload_objects_tenant_isolation ON upload_objects;
CREATE POLICY upload_objects_tenant_isolation ON upload_objects
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- The dedicated NO BYPASSRLS worker may inspect only quarantined upload
-- metadata. Its database grants restrict it to the scanner-required columns.
DROP POLICY IF EXISTS upload_objects_scan_worker_select ON upload_objects;
CREATE POLICY upload_objects_scan_worker_select ON upload_objects
    FOR SELECT
    USING (current_user = 'upload_scan_worker' AND status = 'quarantined');

DROP POLICY IF EXISTS upload_objects_scan_worker_update ON upload_objects;
CREATE POLICY upload_objects_scan_worker_update ON upload_objects
    FOR UPDATE
    USING (current_user = 'upload_scan_worker' AND status = 'quarantined')
    WITH CHECK (current_user = 'upload_scan_worker' AND status IN ('clean', 'rejected'));

-- Scan job access is tenant-scoped for application requests. The worker role
-- has access only to this queue plus scanner metadata and restricted audit inserts.
DROP POLICY IF EXISTS upload_scan_jobs_tenant_isolation ON upload_scan_jobs;
CREATE POLICY upload_scan_jobs_tenant_isolation ON upload_scan_jobs
    FOR ALL
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true) = tenant_id::text
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true) = tenant_id::text
    );

DROP POLICY IF EXISTS upload_scan_jobs_worker_access ON upload_scan_jobs;
CREATE POLICY upload_scan_jobs_worker_access ON upload_scan_jobs
    FOR ALL
    USING (current_user = 'upload_scan_worker')
    WITH CHECK (current_user = 'upload_scan_worker');

-- audit_events: tenant users see only their tenant's events; platform admins see all.
--   tenant_id IS NULL rows are system/bootstrap events and are NOT visible to
--   ordinary tenants. Platform admins see all rows including system events.
DROP POLICY IF EXISTS audit_events_tenant_isolation ON audit_events;
CREATE POLICY audit_events_tenant_isolation ON audit_events
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR (
            tenant_id IS NOT NULL
            AND current_setting('myapp.tenant_id', true)::uuid = tenant_id
        )
    );

-- patients: visible within tenant
DROP POLICY IF EXISTS patients_tenant_isolation ON patients;
CREATE POLICY patients_tenant_isolation ON patients
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- encounters: visible within tenant
DROP POLICY IF EXISTS encounters_tenant_isolation ON encounters;
CREATE POLICY encounters_tenant_isolation ON encounters
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- discharge_summaries: visible within tenant
DROP POLICY IF EXISTS discharge_summaries_tenant_isolation ON discharge_summaries;
CREATE POLICY discharge_summaries_tenant_isolation ON discharge_summaries
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- document_extractions: visible within tenant
DROP POLICY IF EXISTS document_extractions_tenant_isolation ON document_extractions;
CREATE POLICY document_extractions_tenant_isolation ON document_extractions
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- extraction_pages: reachable only through document_extractions (parent RLS)
DROP POLICY IF EXISTS extraction_pages_tenant_isolation ON extraction_pages;
CREATE POLICY extraction_pages_tenant_isolation ON extraction_pages
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR EXISTS (
            SELECT 1 FROM document_extractions de
            WHERE de.id = extraction_pages.extraction_id
              AND de.tenant_id = current_setting('myapp.tenant_id', true)::uuid
        )
    );

-- audio_transcriptions: visible within tenant
DROP POLICY IF EXISTS audio_transcriptions_tenant_isolation ON audio_transcriptions;
CREATE POLICY audio_transcriptions_tenant_isolation ON audio_transcriptions
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- transcription_segments: reachable only through audio_transcriptions
DROP POLICY IF EXISTS transcription_segments_tenant_isolation ON transcription_segments;
CREATE POLICY transcription_segments_tenant_isolation ON transcription_segments
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR EXISTS (
            SELECT 1 FROM audio_transcriptions at
            WHERE at.id = transcription_segments.transcription_id
              AND at.tenant_id = current_setting('myapp.tenant_id', true)::uuid
        )
    );

-- normalization_runs: visible within tenant
DROP POLICY IF EXISTS normalization_runs_tenant_isolation ON normalization_runs;
CREATE POLICY normalization_runs_tenant_isolation ON normalization_runs
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- generation_runs: visible within tenant
DROP POLICY IF EXISTS generation_runs_tenant_isolation ON generation_runs;
CREATE POLICY generation_runs_tenant_isolation ON generation_runs
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- draft_sections: reachable only through generation_runs
DROP POLICY IF EXISTS draft_sections_tenant_isolation ON draft_sections;
CREATE POLICY draft_sections_tenant_isolation ON draft_sections
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR EXISTS (
            SELECT 1 FROM generation_runs gr
            WHERE gr.id = draft_sections.generation_id
              AND gr.tenant_id = current_setting('myapp.tenant_id', true)::uuid
        )
    );

-- draft_versions: visible within tenant
DROP POLICY IF EXISTS draft_versions_tenant_isolation ON draft_versions;
CREATE POLICY draft_versions_tenant_isolation ON draft_versions
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- validation_results: visible within tenant
DROP POLICY IF EXISTS validation_results_tenant_isolation ON validation_results;
CREATE POLICY validation_results_tenant_isolation ON validation_results
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- validation_issues: reachable only through validation_results
DROP POLICY IF EXISTS validation_issues_tenant_isolation ON validation_issues;
CREATE POLICY validation_issues_tenant_isolation ON validation_issues
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR EXISTS (
            SELECT 1 FROM validation_results vr
            WHERE vr.id = validation_issues.validation_result_id
              AND vr.tenant_id = current_setting('myapp.tenant_id', true)::uuid
        )
    );

-- doctor_reviews: visible within tenant
DROP POLICY IF EXISTS doctor_reviews_tenant_isolation ON doctor_reviews;
CREATE POLICY doctor_reviews_tenant_isolation ON doctor_reviews
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- processing_jobs: visible within tenant
DROP POLICY IF EXISTS processing_jobs_tenant_isolation ON processing_jobs;
CREATE POLICY processing_jobs_tenant_isolation ON processing_jobs
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- ---------------------------------------------------------------------------
-- 3. INSERT policies — new rows must carry the same tenant_id as context
-- ---------------------------------------------------------------------------

DROP POLICY IF EXISTS upload_objects_insert_tenant ON upload_objects;
CREATE POLICY upload_objects_insert_tenant ON upload_objects
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS patients_insert_tenant ON patients;
CREATE POLICY patients_insert_tenant ON patients
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS encounters_insert_tenant ON encounters;
CREATE POLICY encounters_insert_tenant ON encounters
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS discharge_summaries_insert_tenant ON discharge_summaries;
CREATE POLICY discharge_summaries_insert_tenant ON discharge_summaries
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS document_extractions_insert_tenant ON document_extractions;
CREATE POLICY document_extractions_insert_tenant ON document_extractions
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS audio_transcriptions_insert_tenant ON audio_transcriptions;
CREATE POLICY audio_transcriptions_insert_tenant ON audio_transcriptions
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS normalization_runs_insert_tenant ON normalization_runs;
CREATE POLICY normalization_runs_insert_tenant ON normalization_runs
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS generation_runs_insert_tenant ON generation_runs;
CREATE POLICY generation_runs_insert_tenant ON generation_runs
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS draft_versions_insert_tenant ON draft_versions;
CREATE POLICY draft_versions_insert_tenant ON draft_versions
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS validation_results_insert_tenant ON validation_results;
CREATE POLICY validation_results_insert_tenant ON validation_results
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS doctor_reviews_insert_tenant ON doctor_reviews;
CREATE POLICY doctor_reviews_insert_tenant ON doctor_reviews
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS processing_jobs_insert_tenant ON processing_jobs;
CREATE POLICY processing_jobs_insert_tenant ON processing_jobs
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- Platform admin: can insert tenants, tenant_memberships, tenant_invitations
DROP POLICY IF EXISTS tenants_insert_platform_admin ON tenants;
CREATE POLICY tenants_insert_platform_admin ON tenants
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
    );

DROP POLICY IF EXISTS tenant_memberships_insert_platform_admin ON tenant_memberships;
CREATE POLICY tenant_memberships_insert_platform_admin ON tenant_memberships
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
    );

DROP POLICY IF EXISTS tenant_invitations_insert_platform_admin ON tenant_invitations;
CREATE POLICY tenant_invitations_insert_platform_admin ON tenant_invitations
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
    );

-- audit_events: system events (tenant_id IS NULL, no tenant context) or
-- tenant-scoped events (tenant_id matches context) or platform admin inserts.
--   - tenant_id IS NULL AND myapp.tenant_id IS NULL: system/bootstrap events
--   - tenant_id matches current_setting('myapp.tenant_id'): tenant-scoped events
--   - myapp.is_platform_admin = 'true': platform admin inserts any event
DROP POLICY IF EXISTS audit_events_insert_tenant ON audit_events;
CREATE POLICY audit_events_insert_tenant ON audit_events
    WITH CHECK (
        (tenant_id IS NULL AND current_setting('myapp.tenant_id', true) IS NULL)
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
        OR current_setting('myapp.is_platform_admin', true) = 'true'
    );

DROP POLICY IF EXISTS audit_events_scan_worker_insert ON audit_events;
CREATE POLICY audit_events_scan_worker_insert ON audit_events
    FOR INSERT
    WITH CHECK (
        current_user = 'upload_scan_worker'
        AND tenant_id IS NOT NULL
        AND actor_user_id IS NULL
        AND actor_type = 'system'
        AND resource_type = 'upload'
        AND action IN (
            'upload.scan_queued', 'upload.scan_started', 'upload.scan_retry',
            'upload.scan_requeued', 'upload.scan_job_failed', 'upload.malware_scan'
        )
    );

DROP POLICY IF EXISTS audit_events_scan_worker_select ON audit_events;
CREATE POLICY audit_events_scan_worker_select ON audit_events
    FOR SELECT
    USING (
        current_user = 'upload_scan_worker'
        AND actor_type = 'system'
        AND actor_user_id IS NULL
        AND resource_type = 'upload'
        AND action IN (
            'upload.scan_queued', 'upload.scan_started', 'upload.scan_retry',
            'upload.scan_requeued', 'upload.scan_job_failed', 'upload.malware_scan'
        )
    );

-- ---------------------------------------------------------------------------
-- 4. UPDATE policies — tenant may not be changed; row must belong to context
-- ---------------------------------------------------------------------------

DROP POLICY IF EXISTS upload_objects_update_tenant ON upload_objects;
CREATE POLICY upload_objects_update_tenant ON upload_objects
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS patients_update_tenant ON patients;
CREATE POLICY patients_update_tenant ON patients
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS encounters_update_tenant ON encounters;
CREATE POLICY encounters_update_tenant ON encounters
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS discharge_summaries_update_tenant ON discharge_summaries;
CREATE POLICY discharge_summaries_update_tenant ON discharge_summaries
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS draft_versions_update_tenant ON draft_versions;
CREATE POLICY draft_versions_update_tenant ON draft_versions
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS validation_results_update_tenant ON validation_results;
CREATE POLICY validation_results_update_tenant ON validation_results
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS doctor_reviews_update_tenant ON doctor_reviews;
CREATE POLICY doctor_reviews_update_tenant ON doctor_reviews
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS processing_jobs_update_tenant ON processing_jobs;
CREATE POLICY processing_jobs_update_tenant ON processing_jobs
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- Platform admin: can update tenants, tenant_memberships, tenant_invitations
DROP POLICY IF EXISTS tenants_update_platform_admin ON tenants;
CREATE POLICY tenants_update_platform_admin ON tenants
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
    );

DROP POLICY IF EXISTS tenant_memberships_update_platform_admin ON tenant_memberships;
CREATE POLICY tenant_memberships_update_platform_admin ON tenant_memberships
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
    );

DROP POLICY IF EXISTS tenant_invitations_update_platform_admin ON tenant_invitations;
CREATE POLICY tenant_invitations_update_platform_admin ON tenant_invitations
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
    );

-- ---------------------------------------------------------------------------
-- 5. DELETE policies — tenant-scoped deletion only
-- ---------------------------------------------------------------------------

DROP POLICY IF EXISTS upload_objects_delete_tenant ON upload_objects;
CREATE POLICY upload_objects_delete_tenant ON upload_objects
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS encounters_delete_tenant ON encounters;
CREATE POLICY encounters_delete_tenant ON encounters
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

DROP POLICY IF EXISTS discharge_summaries_delete_tenant ON discharge_summaries;
CREATE POLICY discharge_summaries_delete_tenant ON discharge_summaries
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );


-- patient_batches: visible and writable only within the owning tenant.
DROP POLICY IF EXISTS patient_batches_tenant_isolation ON patient_batches;
CREATE POLICY patient_batches_tenant_isolation ON patient_batches
    FOR ALL
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- patient_batch_items: tenant scope is explicit on every item row.
DROP POLICY IF EXISTS patient_batch_items_tenant_isolation ON patient_batch_items;
CREATE POLICY patient_batch_items_tenant_isolation ON patient_batch_items
    FOR ALL
    USING (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    )
    WITH CHECK (
        current_setting('myapp.is_platform_admin', true) = 'true'
        OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
    );

-- ---------------------------------------------------------------------------
-- 6. Notes for backend engineers
-- ---------------------------------------------------------------------------
--
-- Connection setup (per request/transaction):
--   BEGIN;
--   SELECT set_config('myapp.user_id', '<uuid>', true);
--   SELECT set_config('myapp.tenant_id', '<uuid>', true);
--   [Optional: SELECT set_config('myapp.is_platform_admin', 'true', true);]
--   ... application queries ...
--   COMMIT;
--
-- The `set_config(..., true)` call marks the setting as transaction-local, so
-- it is automatically reverted when the transaction ends. An explicit reset
-- is also issued by the FastAPI dependency as defense-in-depth against
-- connection pool reuse.
--
-- If `myapp.tenant_id` is NULL or unset, policies on tenants and
-- tenant_memberships allow reads only when `myapp.user_id` is set and matches
-- (bootstrap phase for discovering tenant membership). Policies on all other
-- tenant-owned tables evaluate to FALSE (no rows visible). This is the safe
-- default.
--
-- Table owners and superusers bypass RLS. The FastAPI service connection must
-- NOT be granted table ownership or superuser privileges. Use a dedicated
-- non-owner role (e.g. `app_user`) granted only SELECT/INSERT/UPDATE/DELETE on
-- the tables it needs.
--
-- These policies enforce SELECT visibility. INSERT/UPDATE WITH CHECK clauses
-- prevent a tenant from writing rows belonging to another tenant.
-- DELETE policies control row deletion within the tenant.
--
-- Platform administrators set myapp.is_platform_admin = 'true' to bypass
-- tenant-level restrictions and access all tenants' data.
--
