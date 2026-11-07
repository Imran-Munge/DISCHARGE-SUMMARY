"""secure scan worker database access and tenant-consistent upload FK

Revision ID: e3f7a9c2d640
Revises: d9a4f6e2c810
Create Date: 2026-11-08
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e3f7a9c2d640"
down_revision: Union[str, Sequence[str], None] = "d9a4f6e2c810"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM upload_scan_jobs AS job
                JOIN upload_objects AS upload ON upload.id = job.upload_id
                WHERE job.tenant_id <> upload.tenant_id
            ) THEN
                RAISE EXCEPTION 'upload_scan_jobs contains tenant/upload mismatches';
            END IF;
        END $$
    """)
    # UploadObject.id is globally unique already. This additional unique key
    # allows the scan-job FK to enforce that its tenant matches its upload.
    op.create_unique_constraint(
        "uq_upload_objects_tenant_id_id", "upload_objects", ["tenant_id", "id"]
    )
    op.drop_constraint("fk_upload_scan_jobs_tenant", "upload_scan_jobs", type_="foreignkey")
    op.drop_constraint("fk_upload_scan_jobs_upload", "upload_scan_jobs", type_="foreignkey")
    op.create_foreign_key(
        "fk_upload_scan_jobs_upload_tenant",
        "upload_scan_jobs",
        "upload_objects",
        ["tenant_id", "upload_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
    )

    op.execute("ALTER TABLE upload_scan_jobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE upload_objects ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS upload_scan_jobs_tenant_isolation ON upload_scan_jobs")
    op.execute("""
        CREATE POLICY upload_scan_jobs_tenant_isolation ON upload_scan_jobs
        FOR ALL
        USING (
            current_setting('myapp.is_platform_admin', true) = 'true'
            OR current_setting('myapp.tenant_id', true) = tenant_id::text
        )
        WITH CHECK (
            current_setting('myapp.is_platform_admin', true) = 'true'
            OR current_setting('myapp.tenant_id', true) = tenant_id::text
        )
    """)
    op.execute("DROP POLICY IF EXISTS upload_scan_jobs_worker_access ON upload_scan_jobs")
    op.execute("""
        CREATE POLICY upload_scan_jobs_worker_access ON upload_scan_jobs
        FOR ALL
        USING (current_user = 'upload_scan_worker')
        WITH CHECK (current_user = 'upload_scan_worker')
    """)
    op.execute("DROP POLICY IF EXISTS upload_objects_scan_worker_select ON upload_objects")
    op.execute("""
        CREATE POLICY upload_objects_scan_worker_select ON upload_objects
        FOR SELECT
        USING (current_user = 'upload_scan_worker' AND status = 'quarantined')
    """)
    op.execute("DROP POLICY IF EXISTS upload_objects_scan_worker_update ON upload_objects")
    op.execute("""
        CREATE POLICY upload_objects_scan_worker_update ON upload_objects
        FOR UPDATE
        USING (current_user = 'upload_scan_worker' AND status = 'quarantined')
        WITH CHECK (current_user = 'upload_scan_worker' AND status IN ('clean', 'rejected'))
    """)
    op.execute("DROP POLICY IF EXISTS audit_events_scan_worker_insert ON audit_events")
    op.execute("""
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
        )
    """)
    op.execute("DROP POLICY IF EXISTS audit_events_scan_worker_select ON audit_events")
    op.execute("""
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
        )
    """)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS audit_events_scan_worker_select ON audit_events")
    op.execute("DROP POLICY IF EXISTS audit_events_scan_worker_insert ON audit_events")
    op.execute("DROP POLICY IF EXISTS upload_objects_scan_worker_update ON upload_objects")
    op.execute("DROP POLICY IF EXISTS upload_objects_scan_worker_select ON upload_objects")
    op.execute("DROP POLICY IF EXISTS upload_scan_jobs_worker_access ON upload_scan_jobs")
    op.execute("DROP POLICY IF EXISTS upload_scan_jobs_tenant_isolation ON upload_scan_jobs")
    op.drop_constraint("fk_upload_scan_jobs_upload_tenant", "upload_scan_jobs", type_="foreignkey")
    op.create_foreign_key(
        "fk_upload_scan_jobs_tenant", "upload_scan_jobs", "tenants",
        ["tenant_id"], ["id"], ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_upload_scan_jobs_upload", "upload_scan_jobs", "upload_objects",
        ["upload_id"], ["id"], ondelete="CASCADE",
    )
    op.drop_constraint("uq_upload_objects_tenant_id_id", "upload_objects", type_="unique")
