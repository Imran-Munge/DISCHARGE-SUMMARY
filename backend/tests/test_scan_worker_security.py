"""Security tests for the malware scanner worker database architecture.

These tests use real PostgreSQL connections to verify RLS policies, role
privileges, SECURITY DEFINER function behavior, and cross-tenant isolation.
SQLite or mocked sessions are NOT used for database security assertions.

A dedicated isolated PostgreSQL test database is required. Set
SCANNER_SECURITY_TEST_ENABLED=true and configure DATABASE_URL and
UPLOAD_SCAN_DATABASE_URL to point to an isolated test database with the
upload_scan_worker role and RLS policies before running these tests.
"""
from __future__ import annotations

import os
import threading
import time
import unittest
from uuid import UUID, uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.config import settings



def _is_postgresql_url(url: str) -> bool:
    return url.startswith(("postgresql://", "postgresql+"))


# These integration tests require both a PostgreSQL superuser connection and
# the separately provisioned least-privilege worker login. Keep ordinary
# SQLite test discovery safe; CI runs this module again against PostgreSQL.
#
# SCANNER_SECURITY_TEST_ENABLED must be explicitly set to "true" to opt in.
# Without a dedicated isolated PostgreSQL test database, these tests are
# skipped rather than run against a shared/production database.
POSTGRES_SECURITY_TESTS_ENABLED = (
    _is_postgresql_url(settings.DATABASE_URL)
    and _is_postgresql_url(settings.UPLOAD_SCAN_DATABASE_URL)
    and os.environ.get("SCANNER_SECURITY_TEST_ENABLED", "").lower() == "true"
)

if POSTGRES_SECURITY_TESTS_ENABLED:
    SUPERUSER_ENGINE = create_engine(settings.DATABASE_URL, pool_pre_ping=True)
    WORKER_ENGINE = create_engine(settings.UPLOAD_SCAN_DATABASE_URL, pool_pre_ping=True)
else:
    SUPERUSER_ENGINE = None
    WORKER_ENGINE = None

def _is_postgresql_url(url: str | None) -> bool:
    """Return True if the URL is a non-empty PostgreSQL connection string."""
    return bool(url) and url.startswith(("postgresql://", "postgresql+"))
 


# These security tests require a real PostgreSQL database (RLS policies,
# dedicated roles, SECURITY DEFINER functions) and cannot run against
# SQLite or an empty connection string. The flag is set at import time
# without creating any SQLAlchemy engine, so a missing or empty
# UPLOAD_SCAN_DATABASE_URL does not crash module import.
_HAS_POSTGRES = _is_postgresql_url(settings.UPLOAD_SCAN_DATABASE_URL)

_SKIP_REASON = (
    "UPLOAD_SCAN_DATABASE_URL is not configured as a PostgreSQL URL. "
    "These security tests require a real PostgreSQL database with the "
    "upload_scan_worker role and associated grants. Set UPLOAD_SCAN_DATABASE_URL "
    "to a postgresql:// URL to enable them."
)


def _superuser_db() -> Session:
    """Return a Session bound to the superuser (app) database engine.

    The engine is created lazily on each call so that module import does
    not depend on a configured database URL.
    """
    return Session(create_engine(settings.DATABASE_URL, pool_pre_ping=True))


def _worker_db() -> Session:
    """Return a Session bound to the upload_scan_worker database engine.

    The engine is created lazily on each call so that module import does
    not depend on a configured database URL.
    """
    return Session(create_engine(settings.UPLOAD_SCAN_DATABASE_URL, pool_pre_ping=True))


def _setup_tenants_and_uploads() -> None:
    """Create two tenants and quarantined uploads for cross-tenant testing."""
    global TENANT_A, TENANT_B, UPLOAD_A, UPLOAD_B, USER_A_ID, USER_B_ID
    with _superuser_db() as db:
        # Clean up previous test uploads and scan jobs (audit_events are append-only)
        db.execute(text("DELETE FROM upload_scan_jobs"))
        db.execute(text("DELETE FROM upload_objects WHERE storage_key LIKE 'sec-test-%'"))
        db.execute(text("DELETE FROM tenants WHERE name LIKE 'Sec Test Tenant %'"))
        db.commit()

        ta_id = uuid4()
        tb_id = uuid4()
        user_a_id = uuid4()
        user_b_id = uuid4()
        TENANT_A, TENANT_B = ta_id, tb_id
        USER_A_ID, USER_B_ID = user_a_id, user_b_id
        suffix = str(uuid4())[:8]
        db.execute(
            text("INSERT INTO tenants (id, name, status, timezone) VALUES (:a, 'Sec Test Tenant A', 'active', 'Asia/Kolkata'), (:b, 'Sec Test Tenant B', 'active', 'Asia/Kolkata')"),
            {"a": ta_id, "b": tb_id},
        )
        db.execute(
            text(f"INSERT INTO users (id, email, status, email_verified) VALUES (:ua, 'sec-test-a-{suffix}@example.invalid', 'active', true), (:ub, 'sec-test-b-{suffix}@example.invalid', 'active', true)"),
            {"ua": user_a_id, "ub": user_b_id},
        )
        db.execute(
            text("INSERT INTO tenant_memberships (id, user_id, tenant_id, role, status) VALUES (:ma, :ua, :ta, 'medical_staff', 'active'), (:mb, :ub, :tb, 'medical_staff', 'active')"),
            {"ma": uuid4(), "ua": user_a_id, "ta": ta_id, "mb": uuid4(), "ub": user_b_id, "tb": tb_id},
        )
        ua_id = uuid4()
        ub_id = uuid4()
        db.execute(
            text("""
                INSERT INTO upload_objects (id, tenant_id, uploaded_by_user_id, storage_key, content_type, expected_bytes, checksum_sha256, status)
                VALUES (:ua, :ta, :user_a, 'sec-test-upload-a', 'application/pdf', 10, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'quarantined'),
                       (:ub, :tb, :user_b, 'sec-test-upload-b', 'application/pdf', 10, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'quarantined')
            """),
            {"ua": ua_id, "ub": ub_id, "ta": ta_id, "tb": tb_id, "user_a": user_a_id, "user_b": user_b_id},
        )
        db.commit()
        TENANT_A, TENANT_B = ta_id, tb_id
        UPLOAD_A, UPLOAD_B = ua_id, ub_id


def _create_scan_job(upload_id: UUID, tenant_id: UUID, status: str = "queued") -> UUID:
    """Create a scan job directly (as superuser) for testing."""
    job_id = uuid4()
    with _superuser_db() as db:
        # Reset upload to quarantined so tests can reuse them
        db.execute(
            text("UPDATE upload_objects SET status = 'quarantined' WHERE id = :uid"),
            {"uid": upload_id},
        )
        # Delete any existing job for this upload first
        db.execute(text("DELETE FROM upload_scan_jobs WHERE upload_id = :uid"), {"uid": upload_id})
        db.execute(
            text("""
                INSERT INTO upload_scan_jobs (id, tenant_id, upload_id, status, attempt_count, max_attempts, next_attempt_at)
                VALUES (:jid, :tid, :uid, :status, 0, 8, now())
            """),
            {"jid": job_id, "tid": tenant_id, "uid": upload_id, "status": status},
        )
        db.commit()
    return job_id


@unittest.skipUnless(
    POSTGRES_SECURITY_TESTS_ENABLED,
    "requires PostgreSQL and a separately provisioned upload_scan_worker role",
)
@unittest.skipIf(
    not _HAS_POSTGRES,
    _SKIP_REASON,
)
class WorkerPrivilegeTests(unittest.TestCase):
    """Tests that the upload_scan_worker role has no direct table access."""

    @classmethod
    def setUpClass(cls):
        _setup_tenants_and_uploads()

    def test_1_worker_has_nobypassrls(self):
        with _superuser_db() as db:
            result = db.execute(
                text("SELECT rolbypassrls FROM pg_roles WHERE rolname = 'upload_scan_worker'")
            ).scalar()
        self.assertFalse(result, "upload_scan_worker must not have BYPASSRLS")

    def test_2_worker_cannot_select_upload_objects(self):
        with _worker_db() as db:
            with self.assertRaises(Exception):
                db.execute(text("SELECT count(*) FROM upload_objects")).scalar()
            db.rollback()

    def test_3_worker_cannot_update_upload_objects(self):
        with _worker_db() as db:
            with self.assertRaises(Exception):
                db.execute(
                    text("UPDATE upload_objects SET status = 'clean' WHERE id = :uid"),
                    {"uid": UPLOAD_A},
                )
            db.rollback()

    def test_4_worker_cannot_select_scan_jobs(self):
        with _worker_db() as db:
            with self.assertRaises(Exception):
                db.execute(text("SELECT count(*) FROM upload_scan_jobs")).scalar()
            db.rollback()

    def test_5_worker_cannot_update_scan_jobs(self):
        with _worker_db() as db:
            with self.assertRaises(Exception):
                db.execute(
                    text("UPDATE upload_scan_jobs SET status = 'clean' WHERE id = :jid"),
                    {"jid": uuid4()},
                )
            db.rollback()

    def test_6_worker_cannot_select_audit_events(self):
        with _worker_db() as db:
            with self.assertRaises(Exception):
                db.execute(text("SELECT count(*) FROM audit_events")).scalar()
            db.rollback()

    def test_7_worker_cannot_modify_audit_events(self):
        with _worker_db() as db:
            with self.assertRaises(Exception):
                db.execute(
                    text("INSERT INTO audit_events (id, tenant_id, actor_type, action, resource_type, outcome) VALUES (:id, :tid, 'system', 'upload.test', 'upload', 'success')"),
                    {"id": uuid4(), "tid": TENANT_A},
                )
            db.rollback()

    def test_8_worker_cannot_access_patient_or_encounter_tables(self):
        with _worker_db() as db:
            for table in ("patients", "encounters", "users", "tenants"):
                with self.assertRaises(Exception):
                    db.execute(text(f"SELECT count(*) FROM {table}")).scalar()
                db.rollback()

    def test_9_worker_cannot_assume_function_owner_role(self):
        with _worker_db() as db:
            with self.assertRaises(Exception):
                db.execute(text("SET ROLE upload_scan_function_owner"))
            db.rollback()

    def test_10_unauthorized_roles_cannot_execute_scanner_functions(self):
        # anon, authenticated, service_role should not have EXECUTE
        with _superuser_db() as db:
            for role in ("anon", "authenticated", "service_role"):
                count = db.execute(
                    text("""
                        SELECT count(*) FROM information_schema.routine_privileges
                        WHERE routine_name = 'claim_scan_job' AND grantee = :role
                    """),
                    {"role": role},
                ).scalar()
                self.assertEqual(count, 0, f"{role} should not have EXECUTE on claim_scan_job")


@unittest.skipUnless(
    POSTGRES_SECURITY_TESTS_ENABLED,
    "requires PostgreSQL and a separately provisioned upload_scan_worker role",
)
@unittest.skipIf(
    not _HAS_POSTGRES,
    _SKIP_REASON,
)
class JobAuthorizationTests(unittest.TestCase):
    """Tests for job claiming, leasing, fencing, and state transitions."""

    @classmethod
    def setUpClass(cls):
        _setup_tenants_and_uploads()

    def test_11_worker_cannot_complete_unclaimed_job(self):
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.finish_scan_job(:jid, :tok, 'clean', NULL)"),
                {"jid": uuid4(), "tok": uuid4()},
            ).scalar()
            db.commit()
        self.assertFalse(result, "finish_scan_job on unclaimed job must return False")

    def test_12_worker_cannot_complete_another_workers_job(self):
        # Claim job A as worker, then try to finish with a different token
        job_id = _create_scan_job(UPLOAD_A, TENANT_A)
        with _worker_db() as db:
            claim = db.execute(text("SELECT * FROM public.claim_scan_job()")).fetchone()
            db.commit()
        self.assertIsNotNone(claim, "claim_scan_job should return a job")
        claimed_job_id, claimed_tenant, claimed_token = claim
        # Try to finish with a wrong token
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.finish_scan_job(:jid, :tok, 'clean', NULL)"),
                {"jid": claimed_job_id, "tok": uuid4()},
            ).scalar()
            db.commit()
        self.assertFalse(result, "finish_scan_job with wrong token must return False")

    def test_13_expired_lease_cannot_retrieve_metadata(self):
        job_id = _create_scan_job(UPLOAD_A, TENANT_A, status="running")
        # Set locked_at to expired
        with _superuser_db() as db:
            db.execute(
                text("UPDATE upload_scan_jobs SET locked_at = now() - interval '700 seconds', lease_token = :tok WHERE id = :jid"),
                {"tok": uuid4(), "jid": job_id},
            )
            db.commit()
        with _worker_db() as db:
            result = db.execute(
                text("SELECT * FROM public.get_upload_for_scan(:jid, :tok)"),
                {"jid": job_id, "tok": uuid4()},
            ).fetchone()
            db.commit()
        self.assertIsNone(result, "Expired lease cannot retrieve upload metadata")

    def test_14_finish_scan_job_transitions_quarantined_to_clean(self):
        # Positive test: valid running job + valid token transitions upload to clean
        job_id = _create_scan_job(UPLOAD_A, TENANT_A, status="running")
        with _superuser_db() as db:
            tok = db.execute(text("SELECT lease_token FROM upload_scan_jobs WHERE id = :jid"), {"jid": job_id}).scalar()
            before_status = db.execute(
                text("SELECT status FROM upload_objects WHERE id = :uid"),
                {"uid": UPLOAD_A},
            ).scalar()
        self.assertEqual(before_status, "quarantined")
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.finish_scan_job(:jid, :tok, 'clean', NULL)"),
                {"jid": job_id, "tok": tok},
            ).scalar()
            db.commit()
        self.assertTrue(result, "Valid finish_scan_job should return True")
        with _superuser_db() as db:
            after_status = db.execute(
                text("SELECT status FROM upload_objects WHERE id = :uid"),
                {"uid": UPLOAD_A},
            ).scalar()
        self.assertEqual(after_status, "clean", "Upload must transition to clean")

    def test_15_expired_lease_cannot_be_renewed(self):
        job_id = _create_scan_job(UPLOAD_A, TENANT_A, status="running")
        with _superuser_db() as db:
            db.execute(
                text("UPDATE upload_scan_jobs SET locked_at = now() - interval '700 seconds', lease_token = :tok WHERE id = :jid"),
                {"tok": uuid4(), "jid": job_id},
            )
            db.commit()
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.renew_scan_job_lease(:jid, :tok)"),
                {"jid": job_id, "tok": uuid4()},
            ).scalar()
            db.commit()
        self.assertFalse(result, "Expired lease cannot be renewed")

    def test_16_reclaimed_job_rejects_old_fencing_token(self):
        job_id = _create_scan_job(UPLOAD_A, TENANT_A)
        # Claim the job (gets token1)
        with _worker_db() as db:
            claim1 = db.execute(text("SELECT * FROM public.claim_scan_job()")).fetchone()
            db.commit()
        self.assertIsNotNone(claim1)
        # The job is now running with token1. Try to claim again - should get a different job or None.
        # Then try to finish the original job with token1 after it's been reclaimed.
        # Reclaim: set lease to expired
        with _superuser_db() as db:
            db.execute(
                text("UPDATE upload_scan_jobs SET locked_at = now() - interval '700 seconds' WHERE id = :jid"),
                {"jid": claim1[0]},
            )
            db.commit()
        # Claim again (gets token2 for the same job)
        with _worker_db() as db:
            claim2 = db.execute(text("SELECT * FROM public.claim_scan_job()")).fetchone()
            db.commit()
        self.assertIsNotNone(claim2)
        # Try to finish with token1 (old) on job claimed with token2
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.finish_scan_job(:jid, :tok, 'clean', NULL)"),
                {"jid": claim2[0], "tok": claim1[2]},
            ).scalar()
            db.commit()
        self.assertFalse(result, "Old fencing token cannot finish a reclaimed job")

    def test_17_cross_tenant_job_upload_association_rejected(self):
        # The composite FK fk_upload_scan_jobs_upload_tenant on
        # upload_scan_jobs(tenant_id, upload_id) references
        # upload_objects(tenant_id, id), preventing cross-tenant associations
        # at the database level.
        job_id = uuid4()
        with _superuser_db() as db:
            with self.assertRaises(Exception):
                db.execute(
                    text("""
                        INSERT INTO upload_scan_jobs (id, tenant_id, upload_id, status, attempt_count, max_attempts, next_attempt_at, lease_token)
                        VALUES (:jid, :ta, :ub, 'running', 0, 8, now(), gen_random_uuid())
                    """),
                    {"jid": job_id, "ta": TENANT_A, "ub": UPLOAD_B},
                )
            db.rollback()

    def test_18_non_quarantined_upload_cannot_be_scanned(self):
        clean_upload_id = uuid4()
        job_id = uuid4()
        with _superuser_db() as db:
            db.execute(
                text("""
                    INSERT INTO upload_objects (id, tenant_id, uploaded_by_user_id, storage_key, content_type, expected_bytes, checksum_sha256, status)
                    VALUES (:uid, :tid, :user_a, 'sec-test-clean', 'application/pdf', 10, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'clean')
                """),
                {"uid": clean_upload_id, "tid": TENANT_A, "user_a": USER_A_ID},
            )
            db.execute(
                text("""
                    INSERT INTO upload_scan_jobs (id, tenant_id, upload_id, status, attempt_count, max_attempts, next_attempt_at, lease_token)
                    VALUES (:jid, :tid, :uid, 'running', 0, 8, now(), gen_random_uuid())
                """),
                {"jid": job_id, "tid": TENANT_A, "uid": clean_upload_id},
            )
            db.commit()
            tok = db.execute(text("SELECT lease_token FROM upload_scan_jobs WHERE id = :jid"), {"jid": job_id}).scalar()
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.finish_scan_job(:jid, :tok, 'clean', NULL)"),
                {"jid": job_id, "tok": tok},
            ).scalar()
            db.commit()
        self.assertFalse(result, "Non-quarantined upload cannot be scanned as clean")

    def test_19_retryable_errors_cannot_mark_upload_clean(self):
        # This is enforced by the application logic (result='retry' never leads to 'clean')
        # and by finish_scan_job only accepting 'clean' or 'rejected' as final states
        job_id = _create_scan_job(UPLOAD_A, TENANT_A, status="running")
        with _superuser_db() as db:
            tok = db.execute(text("SELECT lease_token FROM upload_scan_jobs WHERE id = :jid"), {"jid": job_id}).scalar()
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.finish_scan_job(:jid, :tok, 'retry', 'scanner_error')"),
                {"jid": job_id, "tok": tok},
            ).scalar()
            db.commit()
        self.assertTrue(result, "finish_scan_job with retry should return True")
        # Upload should still be quarantined
        with _superuser_db() as db:
            status = db.execute(
                text("SELECT status FROM upload_objects WHERE id = :uid"),
                {"uid": UPLOAD_A},
            ).scalar()
        self.assertEqual(status, "quarantined", "Retryable error must not mark upload clean")

    def test_20_exhausted_retries_leave_upload_quarantined(self):
        job_id = _create_scan_job(UPLOAD_A, TENANT_A, status="running")
        with _superuser_db() as db:
            db.execute(
                text("UPDATE upload_scan_jobs SET attempt_count = 8, max_attempts = 8, lease_token = :tok WHERE id = :jid"),
                {"tok": uuid4(), "jid": job_id},
            )
            db.commit()
            tok = db.execute(text("SELECT lease_token FROM upload_scan_jobs WHERE id = :jid"), {"jid": job_id}).scalar()
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.finish_scan_job(:jid, :tok, 'retry', 'scanner_error')"),
                {"jid": job_id, "tok": tok},
            ).scalar()
            db.commit()
        self.assertTrue(result, "Exhausted retry should return True")
        with _superuser_db() as db:
            status = db.execute(
                text("SELECT status FROM upload_objects WHERE id = :uid"),
                {"uid": UPLOAD_A},
            ).scalar()
            job_status = db.execute(
                text("SELECT status FROM upload_scan_jobs WHERE id = :jid"),
                {"jid": job_id},
            ).scalar()
        self.assertEqual(status, "quarantined", "Upload must remain quarantined after exhausted retries")
        self.assertEqual(job_status, "failed", "Job must be failed after exhausted retries")

    def test_21_infected_upload_becomes_rejected(self):
        # Simulate a malware detection: finish with result='rejected'
        job_id = _create_scan_job(UPLOAD_B, TENANT_B, status="running")
        with _superuser_db() as db:
            tok = db.execute(text("SELECT lease_token FROM upload_scan_jobs WHERE id = :jid"), {"jid": job_id}).scalar()
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.finish_scan_job(:jid, :tok, 'rejected', NULL)"),
                {"jid": job_id, "tok": tok},
            ).scalar()
            db.commit()
        self.assertTrue(result, "Infected upload should be rejected")
        with _superuser_db() as db:
            status = db.execute(text("SELECT status FROM upload_objects WHERE id = :uid"), {"uid": UPLOAD_B}).scalar()
        self.assertEqual(status, "rejected")

    def test_22_concurrent_workers_cannot_claim_same_job(self):
        job_id = _create_scan_job(UPLOAD_A, TENANT_A)
        results = []
        errors = []

        def claim_worker():
            try:
                eng = create_engine(settings.UPLOAD_SCAN_DATABASE_URL, pool_pre_ping=True)
                with Session(eng) as db:
                    claim = db.execute(text("SELECT * FROM public.claim_scan_job()")).fetchone()
                    db.commit()
                    results.append(claim)
            except Exception as e:
                errors.append(str(e))

        threads = [threading.Thread(target=claim_worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        successful_claims = [r for r in results if r is not None]
        self.assertEqual(len(successful_claims), 1, "Only one worker should claim the job")
        self.assertEqual(len(errors), 0, "No errors expected from concurrent claims")


@unittest.skipUnless(
    POSTGRES_SECURITY_TESTS_ENABLED,
    "requires PostgreSQL and a separately provisioned upload_scan_worker role",
)
@unittest.skipIf(
    not _HAS_POSTGRES,
    _SKIP_REASON,
)
class AuditAndStateIntegrityTests(unittest.TestCase):
    """Tests for audit atomicity and state integrity."""

    @classmethod
    def setUpClass(cls):
        _setup_tenants_and_uploads()

    def test_23_audit_records_atomic_with_state_transitions(self):
        job_id = _create_scan_job(UPLOAD_A, TENANT_A, status="running")
        with _superuser_db() as db:
            tok = db.execute(text("SELECT lease_token FROM upload_scan_jobs WHERE id = :jid"), {"jid": job_id}).scalar()
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.finish_scan_job(:jid, :tok, 'clean', NULL)"),
                {"jid": job_id, "tok": tok},
            ).scalar()
            db.commit()
        self.assertTrue(result)
        with _superuser_db() as db:
            audit = db.execute(
                text("""
                    SELECT action, outcome, reason_code, previous_status, new_status
                    FROM audit_events
                    WHERE resource_id = :uid AND action = 'upload.malware_scan'
                    ORDER BY created_at DESC LIMIT 1
                """),
                {"uid": UPLOAD_A},
            ).fetchone()
        self.assertIsNotNone(audit)
        self.assertEqual(audit[0], "upload.malware_scan")
        self.assertEqual(audit[1], "success")
        self.assertEqual(audit[3], "quarantined")
        self.assertEqual(audit[4], "clean")

    def test_24_failed_operations_do_not_leave_partial_state(self):
        job_id = _create_scan_job(UPLOAD_A, TENANT_A, status="running")
        with _superuser_db() as db:
            db.execute(
                text("UPDATE upload_scan_jobs SET lease_token = gen_random_uuid() WHERE id = :jid"),
                {"jid": job_id},
            )
            db.commit()
            tok = db.execute(text("SELECT lease_token FROM upload_scan_jobs WHERE id = :jid"), {"jid": job_id}).scalar()
            before_status = db.execute(
                text("SELECT status FROM upload_objects WHERE id = :uid"),
                {"uid": UPLOAD_A},
            ).scalar()
        wrong_token = __import__("uuid").UUID(int=0)
        with _worker_db() as db:
            result = db.execute(
                text("SELECT public.finish_scan_job(:jid, :tok, 'clean', NULL)"),
                {"jid": job_id, "tok": wrong_token},
            ).scalar()
            db.commit()
        self.assertFalse(result)
        with _superuser_db() as db:
            after_status = db.execute(
                text("SELECT status FROM upload_objects WHERE id = :uid"),
                {"uid": UPLOAD_A},
            ).scalar()
        self.assertEqual(before_status, after_status)

    def test_25_worker_cannot_create_arbitrary_audit_records(self):
        with _worker_db() as db:
            with self.assertRaises(Exception):
                db.execute(
                    text("INSERT INTO audit_events (id, tenant_id, actor_type, action, resource_type, outcome) VALUES (:id, :tid, 'system', 'upload.fake', 'upload', 'success')"),
                    {"id": uuid4(), "tid": TENANT_A},
                )
            db.rollback()

    def test_26_audit_append_only_behavior_intact(self):
        with _superuser_db() as db:
            result = db.execute(
                text("SELECT id FROM audit_events WHERE action = 'upload.malware_scan' LIMIT 1")
            ).scalar()
        if result is not None:
            with _superuser_db() as db:
                with self.assertRaises(Exception):
                    db.execute(
                        text("UPDATE audit_events SET outcome = 'failure' WHERE id = :aid"),
                        {"aid": result},
                    )
                db.rollback()


if __name__ == "__main__":
    unittest.main()
