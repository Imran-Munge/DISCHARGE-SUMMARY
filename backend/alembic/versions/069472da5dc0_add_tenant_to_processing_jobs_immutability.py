"""add tenant_id to processing_jobs, immutability triggers, draft version constraints

Revision ID: 069472da5dc0
Revises: d4cc05de9bae
Create Date: 2026-11-06
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "069472da5dc0"
down_revision: Union[str, Sequence[str], None] = "d4cc05de9bae"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# ---------------------------------------------------------------------------
# Immutable trigger functions (PostgreSQL plpgsql)
# ---------------------------------------------------------------------------

IMMUTABLE_TRIGGER_FUNCTIONS = """
CREATE OR REPLACE FUNCTION prevent_audit_event_mutation()
RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_events are append-only: UPDATE/DELETE not permitted';
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION prevent_approved_draft_version_mutation()
RETURNS trigger AS $$
BEGIN
    IF NEW.status = 'approved' AND OLD.status = 'approved' THEN
        IF OLD.content IS DISTINCT FROM NEW.content
           OR OLD.source_references IS DISTINCT FROM NEW.source_references
           OR OLD.review_comments IS DISTINCT FROM NEW.review_comments THEN
            RAISE EXCEPTION 'approved draft versions are immutable';
        END IF;
    END IF;
    -- Prevent transitioning FROM approved TO anything else
    IF OLD.status = 'approved' AND NEW.status IS DISTINCT FROM OLD.status THEN
        RAISE EXCEPTION 'approved draft versions cannot be transitioned away from approved';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION prevent_doctor_review_mutation()
RETURNS trigger AS $$
BEGIN
    -- Doctor review decisions are historical; once written they must not change
    IF OLD.decision IS DISTINCT FROM NEW.decision
       OR OLD.comments IS DISTINCT FROM NEW.comments
       OR OLD.reviewed_at IS DISTINCT FROM NEW.reviewed_at THEN
        RAISE EXCEPTION 'doctor reviews are immutable once recorded';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

# ---------------------------------------------------------------------------
# Upgrade
# ---------------------------------------------------------------------------

def upgrade() -> None:
    # 1. Add tenant_id to processing_jobs for tenant isolation
    op.add_column(
        "processing_jobs",
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
    )
    op.create_index("ix_processing_jobs_tenant", "processing_jobs", ["tenant_id"])
    op.create_foreign_key(
        "fk_processing_jobs_tenant",
        "processing_jobs",
        "tenants",
        ["tenant_id"],
        ["id"],
        ondelete="CASCADE",
    )

    # 2. Create immutable trigger functions
    op.execute(IMMUTABLE_TRIGGER_FUNCTIONS)

    # 3. Attach immutability triggers
    # audit_events: append-only (no UPDATE/DELETE ever)
    op.execute("""
    CREATE TRIGGER audit_events_append_only
    BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW
    EXECUTE FUNCTION prevent_audit_event_mutation();
    """)

    # draft_versions: approved rows are immutable
    op.execute("""
    CREATE TRIGGER draft_versions_approved_immutable
    BEFORE UPDATE ON draft_versions
    FOR EACH ROW
    EXECUTE FUNCTION prevent_approved_draft_version_mutation();
    """)

    # doctor_reviews: decisions are historical
    op.execute("""
    CREATE TRIGGER doctor_reviews_immutable
    BEFORE UPDATE OR DELETE ON doctor_reviews
    FOR EACH ROW
    EXECUTE FUNCTION prevent_doctor_review_mutation();
    """)

    # 4. Unique constraint: one version number per encounter
    op.create_unique_constraint(
        "uq_draft_versions_encounter_version",
        "draft_versions",
        ["encounter_id", "version_number"],
    )

    # 5. Partial unique index: at most one approved version per encounter
    op.execute("""
    CREATE UNIQUE INDEX uq_draft_versions_one_approved_per_encounter
    ON draft_versions (encounter_id)
    WHERE status = 'approved';
    """)


# ---------------------------------------------------------------------------
# Downgrade
# ---------------------------------------------------------------------------

def downgrade() -> None:
    # Drop partial unique index first
    op.execute("DROP INDEX IF EXISTS uq_draft_versions_one_approved_per_encounter")

    # Drop unique constraint
    op.drop_constraint("uq_draft_versions_encounter_version", "draft_versions", type_="unique")

    # Drop triggers
    op.execute("DROP TRIGGER IF EXISTS doctor_reviews_immutable ON doctor_reviews")
    op.execute("DROP TRIGGER IF EXISTS draft_versions_approved_immutable ON draft_versions")
    op.execute("DROP TRIGGER IF EXISTS audit_events_append_only ON audit_events")

    # Drop trigger functions
    op.execute("DROP FUNCTION IF EXISTS prevent_doctor_review_mutation()")
    op.execute("DROP FUNCTION IF EXISTS prevent_approved_draft_version_mutation()")
    op.execute("DROP FUNCTION IF EXISTS prevent_audit_event_mutation()")

    # Remove tenant_id from processing_jobs
    op.drop_constraint("fk_processing_jobs_tenant", "processing_jobs", type_="foreignkey")
    op.drop_index("ix_processing_jobs_tenant", table_name="processing_jobs")
    op.drop_column("processing_jobs", "tenant_id")
