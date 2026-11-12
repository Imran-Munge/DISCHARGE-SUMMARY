"""Fix enqueue_backfill and transfer SECURITY DEFINER function ownership.

Revision ID: g1h2i3j4k5l6
Revises: e9f0a1b2c3d4
Create Date: 2026-11-12 09:45:00.000000

Security corrections:
- Fixes enqueue_backfill to include id = gen_random_uuid() in INSERT statements
  (audit_events.id and upload_scan_jobs.id are NOT NULL with no default)
- Transfers ownership of all five SECURITY DEFINER scanner functions from
  postgres to upload_scan_function_owner (NOLOGIN, NOSUPERUSER, NOBYPASSRLS)
  using SET ROLE so functions are created already owned by the function-owner
  role, avoiding ALTER FUNCTION ... OWNER TO which requires the new owner to
  hold CREATE privilege on the function's schema.
- Keeps safe search_path = 'pg_catalog, public, pg_temp'
- Re-asserts EXECUTE grants: worker only, no PUBLIC/anon/authenticated/service_role

Deployment prerequisite (Supabase):
The migration execution role must be a member of upload_scan_function_owner
so it can SET ROLE to that role when creating functions. This is a one-time
role membership grant, not a permanent privilege escalation. The function-owner
role itself remains NOLOGIN, NOSUPERUSER, NOBYPASSRLS with no role memberships
in the final state.

Downgrade is not supported (would restore postgres ownership and broken function).
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'g1h2i3j4k5l6'
down_revision: Union[str, Sequence[str], None] = 'e9f0a1b2c3d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Trusted security-sensitive configuration values (hardcoded, not readable
# via worker-controlled current_setting()). These match backend/.env.example.
LEASE_SECONDS = 600
MAX_ATTEMPTS = 8
RETRY_BASE_SECONDS = 15
RETRY_MAX_SECONDS = 1800


def _create_functions_as_owner() -> None:
    """Create all 5 SECURITY DEFINER functions owned by upload_scan_function_owner.

    Uses SET ROLE upload_scan_function_owner so functions are created already
    owned by the function-owner role. This avoids ALTER FUNCTION ... OWNER TO
    which requires the new owner role to hold CREATE privilege on the function's
    schema (a bootstrap problem in Supabase where public schema is owned by
    pg_database_owner and the function-owner role has only USAGE).

    The execution role must be a member of upload_scan_function_owner to use
    SET ROLE. The function-owner role is temporarily granted CREATE on the
    public schema so it can create functions there; this grant is revoked
    immediately after function creation. The function-owner role itself remains
    NOLOGIN, NOSUPERUSER, NOBYPASSRLS with no permanent CREATE privilege.

    Deployment prerequisite:
    The migration execution role (e.g., postgres) must be a member of
    upload_scan_function_owner so it can SET ROLE to that role.
    """
    # Temporary bootstrap: function-owner needs CREATE on public schema to
    # create functions there. Revoked immediately after function creation.
    op.execute("GRANT CREATE ON SCHEMA public TO upload_scan_function_owner")

    # Transfer ownership of the existing functions while still running as
    # their current owner (the migration role). CREATE OR REPLACE cannot
    # replace a function owned by another role, even after SET ROLE.
    op.execute("ALTER FUNCTION public.claim_scan_job() OWNER TO upload_scan_function_owner")
    op.execute("ALTER FUNCTION public.renew_scan_job_lease(uuid, uuid) OWNER TO upload_scan_function_owner")
    op.execute("ALTER FUNCTION public.get_upload_for_scan(uuid, uuid) OWNER TO upload_scan_function_owner")
    op.execute("ALTER FUNCTION public.finish_scan_job(uuid, uuid, text, text) OWNER TO upload_scan_function_owner")
    op.execute("ALTER FUNCTION public.enqueue_backfill(int) OWNER TO upload_scan_function_owner")

    op.execute("SET ROLE upload_scan_function_owner")
    try:
        op.execute(f"""
            CREATE OR REPLACE FUNCTION public.claim_scan_job()
            RETURNS TABLE (job_id uuid, tenant_id uuid, token uuid)
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = 'pg_catalog, public, pg_temp'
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
            SET search_path = 'pg_catalog, public, pg_temp'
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
            SET search_path = 'pg_catalog, public, pg_temp'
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
            SET search_path = 'pg_catalog, public, pg_temp'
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
            SET search_path = 'pg_catalog, public, pg_temp'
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
                    INSERT INTO public.upload_scan_jobs (id, tenant_id, upload_id, status, max_attempts)
                    VALUES (gen_random_uuid(), v_rec.tenant_id, v_rec.upload_id, 'queued', {MAX_ATTEMPTS})
                    ON CONFLICT (upload_id) DO NOTHING;

                    IF FOUND THEN
                        INSERT INTO public.audit_events (
                            id, tenant_id, actor_user_id, actor_type, action, resource_type,
                            resource_id, outcome, previous_status, new_status
                        ) VALUES (
                            gen_random_uuid(), v_rec.tenant_id, NULL, 'system', 'upload.scan_queued', 'upload',
                            v_rec.upload_id, 'success', 'quarantined', 'scan_queued'
                        );
                        v_count := v_count + 1;
                    END IF;
                END LOOP;

                RETURN v_count;
            END;
            $$;
        """)
    finally:
        op.execute("RESET ROLE")
        # Revoke the temporary bootstrap CREATE grant
        op.execute("REVOKE CREATE ON SCHEMA public FROM upload_scan_function_owner")


def _reassert_execute_grants() -> None:
    """Re-assert EXECUTE grants: worker only, revoke from all others."""
    for role in ("PUBLIC", "anon", "authenticated", "service_role"):
        op.execute(f"REVOKE EXECUTE ON FUNCTION public.claim_scan_job() FROM {role}")
        op.execute(f"REVOKE EXECUTE ON FUNCTION public.renew_scan_job_lease(uuid, uuid) FROM {role}")
        op.execute(f"REVOKE EXECUTE ON FUNCTION public.get_upload_for_scan(uuid, uuid) FROM {role}")
        op.execute(f"REVOKE EXECUTE ON FUNCTION public.finish_scan_job(uuid, uuid, text, text) FROM {role}")
        op.execute(f"REVOKE EXECUTE ON FUNCTION public.enqueue_backfill(int) FROM {role}")

    op.execute("GRANT EXECUTE ON FUNCTION public.claim_scan_job() TO upload_scan_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.renew_scan_job_lease(uuid, uuid) TO upload_scan_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.get_upload_for_scan(uuid, uuid) TO upload_scan_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.finish_scan_job(uuid, uuid, text, text) TO upload_scan_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.enqueue_backfill(int) TO upload_scan_worker")


def upgrade() -> None:
    """Fix enqueue_backfill and transfer function ownership."""
    # 1. Replace all 5 functions with corrected definitions owned by
    #    upload_scan_function_owner (via SET ROLE) and safe search_path
    _create_functions_as_owner()

    # 2. Re-assert EXECUTE grants (worker only)
    _reassert_execute_grants()


def downgrade() -> None:
    """Downgrade is NOT supported for this security migration.

    Reverting would restore postgres ownership of SECURITY DEFINER functions
    and the broken enqueue_backfill, which are security regressions.
    """
    raise NotImplementedError(
        "Downgrade is not supported for g1h2i3j4k5l6. "
        "Restoring postgres ownership of SECURITY DEFINER functions would "
        "grant them superuser-level authority. Use a forward-fix instead."
    )
