-- Run once as the database administrator, after migration e3f7a9c2d640.
-- This role is intentionally NOT a table owner, superuser, or BYPASSRLS role.
-- Set its password interactively with `\password upload_scan_worker` in psql;
-- inject the resulting connection URL via the secret manager.
CREATE ROLE upload_scan_worker LOGIN NOINHERIT NOSUPERUSER NOCREATEDB
    NOCREATEROLE NOREPLICATION NOBYPASSRLS;

REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM upload_scan_worker;
REVOKE ALL PRIVILEGES ON SCHEMA public FROM upload_scan_worker;
GRANT USAGE ON SCHEMA public TO upload_scan_worker;
SELECT format('GRANT CONNECT ON DATABASE %I TO upload_scan_worker', current_database()) \gexec

-- Scan queue operations only. The RLS policy also limits row operations to the
-- upload_scan_worker role; no delete or access to clinical tables is granted.
GRANT SELECT ON public.upload_scan_jobs TO upload_scan_worker;
GRANT INSERT (id, tenant_id, upload_id, status, attempt_count, max_attempts)
    ON public.upload_scan_jobs TO upload_scan_worker;
GRANT UPDATE (status, attempt_count, max_attempts, next_attempt_at, locked_at,
              lease_token, last_error_code, finished_at, updated_at)
    ON public.upload_scan_jobs TO upload_scan_worker;

-- Only fields required to retrieve and verify quarantined assets are visible.
GRANT SELECT (id, tenant_id, status, created_at, storage_key, content_type,
              expected_bytes, checksum_sha256)
    ON public.upload_objects TO upload_scan_worker;
GRANT UPDATE (status, updated_at) ON public.upload_objects TO upload_scan_worker;

-- Append-only scan audit events. RLS restricts this role to scan-specific events.
GRANT INSERT (id, tenant_id, actor_user_id, actor_type, action, resource_type,
              resource_id, outcome, reason_code, previous_status, new_status, request_id)
    ON public.audit_events TO upload_scan_worker;
GRANT SELECT (created_at, actor_user_id, actor_type, resource_type, action)
    ON public.audit_events TO upload_scan_worker;

-- Verify these return false/zero before configuring the worker connection.
SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb
FROM pg_roles WHERE rolname = 'upload_scan_worker';
SELECT count(*) AS inherited_or_settable_role_memberships
FROM pg_auth_members m
JOIN pg_roles r ON r.oid = m.member
WHERE r.rolname = 'upload_scan_worker';
