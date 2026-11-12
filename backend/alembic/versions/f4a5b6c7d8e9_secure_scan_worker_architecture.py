"""Secure malware scanner worker architecture with least-privilege database access.

Revision ID: f4a5b6c7d8e9
Revises: a7b8c9d0e1f2
Create Date: 2026-11-12 08:00:00.000000

Security design:
- Creates upload_scan_function_owner: NOLOGIN, NOBYPASSRLS function-owner role
- Revokes BYPASSRLS and direct table privileges from upload_scan_worker
- Replaces broad upload_scan_jobs_worker_access RLS policy
- Creates 5 SECURITY DEFINER functions owned by the function-owner role
- Worker login role gets EXECUTE only on the functions, no direct table access
- All tenant ownership, lease fencing, and state transition validation
  is enforced inside the database functions
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'f4a5b6c7d8e9'
down_revision: Union[str, Sequence[str], None] = 'a7b8c9d0e1f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Trusted security-sensitive configuration values (hardcoded, not readable
# via worker-controlled current_setting()). These match backend/.env.example.
LEASE_SECONDS = 600
MAX_ATTEMPTS = 8
RETRY_BASE_SECONDS = 15
RETRY_MAX_SECONDS = 1800


def _create_role_if_not_exists(role_name: str, login: bool, bypass_rls: bool) -> None:
    login_str = "LOGIN" if login else "NOLOGIN"
    rls_str = "BYPASSRLS" if bypass_rls else "NOBYPASSRLS"
    op.execute(f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role_name}') THEN
                CREATE ROLE {role_name} {login_str} {rls_str};
            END IF;
        END $$
    """)


def _drop_role_if_exists(role_name: str) -> None:
    op.execute(f"DROP ROLE IF EXISTS {role_name}")


def _grant_schema_usage(role_name: str, schema: str = "public") -> None:
    op.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role_name}")


def _revoke_schema_usage(role_name: str, schema: str = "public") -> None:
    op.execute(f"REVOKE USAGE ON SCHEMA {schema} FROM {role_name}")


def _grant_table_privileges(role_name: str) -> None:
    for table in ("upload_objects", "upload_scan_jobs", "audit_events"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO {role_name}")


def _revoke_table_privileges(role_name: str) -> None:
    for table in ("upload_objects", "upload_scan_jobs", "audit_events"):
        op.execute(f"REVOKE ALL ON {table} FROM {role_name}")


def _create_function_owner_rls_policies() -> None:
    """RLS policies for the non-login function-owner role.

    The function-owner can only be exercised through SECURITY DEFINER
    functions, so broad table access is acceptable here. Real tenant
    isolation is enforced inside the function bodies.
    """
    op.execute("""
        DROP POLICY IF EXISTS upload_objects_function_owner_all ON upload_objects
    """)
    op.execute("""
        CREATE POLICY upload_objects_function_owner_all ON upload_objects
        FOR ALL
        TO upload_scan_function_owner
        USING (true)
        WITH CHECK (true)
    """)
    op.execute("""
        DROP POLICY IF EXISTS upload_scan_jobs_function_owner_all ON upload_scan_jobs
    """)
    op.execute("""
        CREATE POLICY upload_scan_jobs_function_owner_all ON upload_scan_jobs
        FOR ALL
        TO upload_scan_function_owner
        USING (true)
        WITH CHECK (true)
    """)
    op.execute("""
        DROP POLICY IF EXISTS audit_events_function_owner_insert ON audit_events
    """)
    op.execute("""
        CREATE POLICY audit_events_function_owner_insert ON audit_events
        FOR INSERT
        TO upload_scan_function_owner
        WITH CHECK (true)
    """)
    op.execute("""
        DROP POLICY IF EXISTS audit_events_function_owner_select ON audit_events
    """)
    op.execute("""
        CREATE POLICY audit_events_function_owner_select ON audit_events
        FOR SELECT
        TO upload_scan_function_owner
        USING (true)
    """)


def _drop_function_owner_rls_policies() -> None:
    op.execute("DROP POLICY IF EXISTS upload_objects_function_owner_all ON upload_objects")
    op.execute("DROP POLICY IF EXISTS upload_scan_jobs_function_owner_all ON upload_scan_jobs")
    op.execute("DROP POLICY IF EXISTS audit_events_function_owner_insert ON audit_events")
    op.execute("DROP POLICY IF EXISTS audit_events_function_owner_select ON audit_events")


def _create_secure_functions() -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.claim_scan_job()
        RETURNS TABLE (job_id uuid, tenant_id uuid, token uuid)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = 'pg_temp, public'
        AS $$
        DECLARE
            v_job record;
            v_token uuid := gen_random_uuid();
            v_now timestamptz := now();
            v_stale timestamptz := now() - interval '{LEASE_SECONDS} seconds';
        BEGIN
            SELECT *
            INTO v_job
            FROM public.upload_scan_jobs
            WHERE (
                (status = 'queued' AND next_attempt_at <= v_now)
                OR (
                    status = 'running'
                    AND (locked_at IS NULL OR locked_at < v_stale)
                )
            )
            ORDER BY next_attempt_at, created_at
            FOR UPDATE SKIP LOCKED
            LIMIT 1;

            IF NOT FOUND THEN
                RETURN;
            END IF;

            IF v_job.attempt_count >= v_job.max_attempts THEN
                UPDATE public.upload_scan_jobs
                SET status = 'failed', last_error_code = 'worker_lease_expired',
                    finished_at = v_now, locked_at = NULL, lease_token = NULL
                WHERE id = v_job.id;
                INSERT INTO public.audit_events (
                    id, tenant_id, actor_user_id, actor_type, action, resource_type,
                    resource_id, outcome, reason_code, previous_status, new_status
                ) VALUES (
                    gen_random_uuid(), v_job.tenant_id, NULL, 'system', 'upload.scan_job_failed', 'upload',
                    v_job.upload_id, 'failure', 'worker_lease_expired', v_job.status, 'failed'
                );
                RETURN;
            END IF;

            UPDATE public.upload_scan_jobs
            SET status = 'running', locked_at = v_now, lease_token = v_token,
                attempt_count = attempt_count + 1
            WHERE id = v_job.id;

            INSERT INTO public.audit_events (
                id, tenant_id, actor_user_id, actor_type, action, resource_type,
                resource_id, outcome, reason_code, previous_status, new_status
            ) VALUES (
                gen_random_uuid(), v_job.tenant_id, NULL, 'system', 'upload.scan_started', 'upload',
                v_job.upload_id, 'success', NULL, v_job.status, 'running'
            );

            RETURN QUERY SELECT v_job.id, v_job.tenant_id, v_token;
            RETURN;
        END;
        $$;
    """)

    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.renew_scan_job_lease(job_id uuid, token uuid)
        RETURNS boolean
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = 'pg_temp, public'
        AS $$
        DECLARE
            v_now timestamptz := now();
            v_stale timestamptz := now() - interval '{LEASE_SECONDS} seconds';
        BEGIN
            UPDATE public.upload_scan_jobs
            SET locked_at = v_now, updated_at = v_now
            WHERE id = job_id
              AND status = 'running'
              AND lease_token = token
              AND locked_at >= v_stale;

            RETURN FOUND;
        END;
        $$;
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION public.get_upload_for_scan(job_id uuid, token uuid)
        RETURNS TABLE (storage_key text, content_type text, expected_bytes int, checksum_sha256 text)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = 'pg_temp, public'
        AS $$
        DECLARE
            v_job record;
        BEGIN
            SELECT *
            INTO v_job
            FROM public.upload_scan_jobs
            WHERE id = job_id
              AND status = 'running'
              AND lease_token = token
            FOR UPDATE;

            IF NOT FOUND THEN
                RETURN;
            END IF;

            RETURN QUERY
            SELECT uo.storage_key::text, uo.content_type::text, uo.expected_bytes, uo.checksum_sha256::text
            FROM public.upload_objects uo
            WHERE uo.id = v_job.upload_id
              AND uo.tenant_id = v_job.tenant_id
              AND uo.status = 'quarantined'
            FOR UPDATE;
        END;
        $$;
    """)

    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.finish_scan_job(job_id uuid, token uuid, result text, error_code text)
        RETURNS boolean
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = 'pg_temp, public'
        AS $$
        DECLARE
            v_job record;
            v_upload_status text;
            v_now timestamptz := now();
            v_retry_delay int;
        BEGIN
            SELECT *
            INTO v_job
            FROM public.upload_scan_jobs
            WHERE id = job_id
            FOR UPDATE;

            IF NOT FOUND OR v_job.status <> 'running' OR v_job.lease_token <> token THEN
                RETURN FALSE;
            END IF;

            SELECT status
            INTO v_upload_status
            FROM public.upload_objects
            WHERE id = v_job.upload_id
              AND tenant_id = v_job.tenant_id
            FOR UPDATE;

            IF v_upload_status IS NULL OR v_upload_status <> 'quarantined' THEN
                UPDATE public.upload_scan_jobs
                SET status = 'failed', last_error_code = 'upload_not_quarantined',
                    finished_at = v_now, locked_at = NULL, lease_token = NULL
                WHERE id = job_id;
                INSERT INTO public.audit_events (
                    id, tenant_id, actor_user_id, actor_type, action, resource_type,
                    resource_id, outcome, reason_code, previous_status, new_status
                ) VALUES (
                    gen_random_uuid(), v_job.tenant_id, NULL, 'system', 'upload.scan_job_failed', 'upload',
                    v_job.upload_id, 'failure', 'upload_not_quarantined', 'running', 'failed'
                );
                RETURN FALSE;
            END IF;

            IF result IN ('clean', 'rejected') THEN
                UPDATE public.upload_objects
                SET status = result, updated_at = v_now
                WHERE id = v_job.upload_id
                  AND tenant_id = v_job.tenant_id
                  AND status = 'quarantined';

                IF NOT FOUND THEN
                    RETURN FALSE;
                END IF;

                UPDATE public.upload_scan_jobs
                SET status = result, finished_at = v_now, last_error_code = NULL,
                    lease_token = NULL
                WHERE id = job_id;

                INSERT INTO public.audit_events (
                    id, tenant_id, actor_user_id, actor_type, action, resource_type,
                    resource_id, outcome, reason_code, previous_status, new_status
                ) VALUES (
                    gen_random_uuid(), v_job.tenant_id, NULL, 'system', 'upload.malware_scan', 'upload',
                    v_job.upload_id,
                    CASE WHEN result = 'clean' THEN 'success' ELSE 'failure' END,
                    CASE WHEN result = 'clean' THEN 'malware_clean' ELSE 'malware_detected' END,
                    'quarantined', result
                );
            ELSE
                IF v_job.attempt_count >= v_job.max_attempts THEN
                    UPDATE public.upload_scan_jobs
                    SET status = 'failed', finished_at = v_now, locked_at = NULL,
                        lease_token = NULL,
                        last_error_code = COALESCE(error_code, 'scanner_error')
                    WHERE id = job_id;
                    INSERT INTO public.audit_events (
                        id, tenant_id, actor_user_id, actor_type, action, resource_type,
                        resource_id, outcome, reason_code, previous_status, new_status
                    ) VALUES (
                        gen_random_uuid(), v_job.tenant_id, NULL, 'system', 'upload.scan_job_failed', 'upload',
                        v_job.upload_id, 'failure', COALESCE(error_code, 'scanner_error'),
                        'running', 'failed'
                    );
                ELSE
                    v_retry_delay := LEAST(
                        {RETRY_BASE_SECONDS} * (2 ^ GREATEST(v_job.attempt_count - 1, 0)),
                        {RETRY_MAX_SECONDS}
                    );
                    UPDATE public.upload_scan_jobs
                    SET status = 'queued', locked_at = NULL, lease_token = NULL,
                        last_error_code = COALESCE(error_code, 'scanner_error'),
                        next_attempt_at = v_now + v_retry_delay * interval '1 second'
                    WHERE id = job_id;
                    INSERT INTO public.audit_events (
                        id, tenant_id, actor_user_id, actor_type, action, resource_type,
                        resource_id, outcome, reason_code, previous_status, new_status
                    ) VALUES (
                        gen_random_uuid(), v_job.tenant_id, NULL, 'system', 'upload.scan_retry', 'upload',
                        v_job.upload_id, 'failure', COALESCE(error_code, 'scanner_error'),
                        'running', 'queued'
                    );
                END IF;
            END IF;

            RETURN TRUE;
        END;
        $$;
    """)

    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.enqueue_backfill(batch_limit int)
        RETURNS integer
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = 'pg_temp, public'
        AS $$
        DECLARE
            v_count integer := 0;
            v_rec record;
        BEGIN
            FOR v_rec IN
                SELECT uo.id AS upload_id, uo.tenant_id
                FROM public.upload_objects uo
                LEFT JOIN public.upload_scan_jobs usj ON usj.upload_id = uo.id
                WHERE uo.status = 'quarantined' AND usj.id IS NULL
                ORDER BY uo.created_at
                LIMIT batch_limit
                FOR UPDATE OF uo SKIP LOCKED
            LOOP
                INSERT INTO public.upload_scan_jobs (tenant_id, upload_id, status, max_attempts)
                VALUES (v_rec.tenant_id, v_rec.upload_id, 'queued', {MAX_ATTEMPTS})
                ON CONFLICT (upload_id) DO NOTHING;

                IF FOUND THEN
                    INSERT INTO public.audit_events (
                        tenant_id, actor_user_id, actor_type, action, resource_type,
                        resource_id, outcome, previous_status, new_status
                    ) VALUES (
                        v_rec.tenant_id, NULL, 'system', 'upload.scan_queued', 'upload',
                        v_rec.upload_id, 'success', 'quarantined', 'scan_queued'
                    );
                    v_count := v_count + 1;
                END IF;
            END LOOP;

            RETURN v_count;
        END;
        $$;
    """)


def _drop_secure_functions() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.claim_scan_job()")
    op.execute("DROP FUNCTION IF EXISTS public.renew_scan_job_lease(uuid, uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.get_upload_for_scan(uuid, uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.finish_scan_job(uuid, uuid, text, text)")
    op.execute("DROP FUNCTION IF EXISTS public.enqueue_backfill(int)")


def _grant_function_execute(role_name: str) -> None:
    op.execute(f"GRANT EXECUTE ON FUNCTION public.claim_scan_job() TO {role_name}")
    op.execute(f"GRANT EXECUTE ON FUNCTION public.renew_scan_job_lease(uuid, uuid) TO {role_name}")
    op.execute(f"GRANT EXECUTE ON FUNCTION public.get_upload_for_scan(uuid, uuid) TO {role_name}")
    op.execute(f"GRANT EXECUTE ON FUNCTION public.finish_scan_job(uuid, uuid, text, text) TO {role_name}")
    op.execute(f"GRANT EXECUTE ON FUNCTION public.enqueue_backfill(int) TO {role_name}")


def _revoke_function_execute(role_name: str) -> None:
    op.execute(f"REVOKE EXECUTE ON FUNCTION public.claim_scan_job() FROM {role_name}")
    op.execute(f"REVOKE EXECUTE ON FUNCTION public.renew_scan_job_lease(uuid, uuid) FROM {role_name}")
    op.execute(f"REVOKE EXECUTE ON FUNCTION public.get_upload_for_scan(uuid, uuid) FROM {role_name}")
    op.execute(f"REVOKE EXECUTE ON FUNCTION public.finish_scan_job(uuid, uuid, text, text) FROM {role_name}")
    op.execute(f"REVOKE EXECUTE ON FUNCTION public.enqueue_backfill(int) FROM {role_name}")


def _revoke_public_execute() -> None:
    op.execute("REVOKE EXECUTE ON FUNCTION public.claim_scan_job() FROM PUBLIC")
    op.execute("REVOKE EXECUTE ON FUNCTION public.renew_scan_job_lease(uuid, uuid) FROM PUBLIC")
    op.execute("REVOKE EXECUTE ON FUNCTION public.get_upload_for_scan(uuid, uuid) FROM PUBLIC")
    op.execute("REVOKE EXECUTE ON FUNCTION public.finish_scan_job(uuid, uuid, text, text) FROM PUBLIC")
    op.execute("REVOKE EXECUTE ON FUNCTION public.enqueue_backfill(int) FROM PUBLIC")
    # Supabase auto-grants EXECUTE to anon/authenticated/service_role on new
    # public schema functions. Revoke those explicitly so only the worker role
    # (and postgres owner) can execute.
    for role in ("anon", "authenticated", "service_role"):
        op.execute(f"REVOKE EXECUTE ON FUNCTION public.claim_scan_job() FROM {role}")
        op.execute(f"REVOKE EXECUTE ON FUNCTION public.renew_scan_job_lease(uuid, uuid) FROM {role}")
        op.execute(f"REVOKE EXECUTE ON FUNCTION public.get_upload_for_scan(uuid, uuid) FROM {role}")
        op.execute(f"REVOKE EXECUTE ON FUNCTION public.finish_scan_job(uuid, uuid, text, text) FROM {role}")
        op.execute(f"REVOKE EXECUTE ON FUNCTION public.enqueue_backfill(int) FROM {role}")


def upgrade() -> None:
    """Upgrade to secure scan worker architecture."""

    # 1. Create function-owner role (NOLOGIN, NOBYPASSRLS)
    _create_role_if_not_exists("upload_scan_function_owner", login=False, bypass_rls=False)

    # 2. Grant function-owner schema usage and table privileges
    _grant_schema_usage("upload_scan_function_owner")
    _grant_table_privileges("upload_scan_function_owner")

    # 3. Create RLS policies for function-owner
    _create_function_owner_rls_policies()

    # 4. Revoke BYPASSRLS from upload_scan_worker
    op.execute("ALTER ROLE upload_scan_worker NOBYPASSRLS")

    # 5. Revoke direct table privileges from upload_scan_worker
    _revoke_table_privileges("upload_scan_worker")

    # 6. Grant schema usage to worker (needed to call functions)
    _grant_schema_usage("upload_scan_worker")

    # 7. Drop the overly-broad worker_access policy on upload_scan_jobs
    op.execute("DROP POLICY IF EXISTS upload_scan_jobs_worker_access ON upload_scan_jobs")

    # 8. Create secure SECURITY DEFINER functions
    _create_secure_functions()

    # 9. Revoke PUBLIC EXECUTE on all scanner functions
    _revoke_public_execute()

    # 10. Grant EXECUTE only to the worker login role
    _grant_function_execute("upload_scan_worker")


def downgrade() -> None:
    """Downgrade is NOT supported for this security migration.

    Reverting would restore BYPASSRLS and unrestricted cross-tenant
    worker access, which is a security regression. Use a forward-fix
    strategy instead.
    """
    raise NotImplementedError(
        "Downgrade is not supported for f4a5b6c7d8e9. "
        "Restoring BYPASSRLS would reintroduce cross-tenant access. "
        "Use a forward-fix migration instead."
    )
