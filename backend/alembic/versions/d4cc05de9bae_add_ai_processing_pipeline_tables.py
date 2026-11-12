"""add AI processing pipeline tables

Revision ID: d4cc05de9bae
Revises: 3f1e4d5a2b7c
Create Date: 2026-11-06
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "d4cc05de9bae"
down_revision: Union[str, Sequence[str], None] = "3f1e4d5a2b7c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # Document extraction and OCR
    # ------------------------------------------------------------------
    op.create_table(
        "document_extractions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("upload_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("full_text", sa.Text(), nullable=True),
        sa.Column("warnings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("errors", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("ocr_applied_pages", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["upload_id"],
            ["upload_objects.id"],
            ondelete="CASCADE",
            name="fk_document_extractions_upload_tenant",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('success', 'empty', 'corrupted', 'unsupported', 'error')",
            name="ck_document_extractions_status",
        ),
    )
    op.create_index("ix_document_extractions_upload", "document_extractions", ["upload_id"])
    op.create_index("ix_document_extractions_tenant_created", "document_extractions", ["tenant_id", "created_at"])

    op.create_table(
        "extraction_pages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("extraction_id", sa.Uuid(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_reference", sa.String(length=255), nullable=False),
        sa.Column("ocr_applied", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(
            ["extraction_id"],
            ["document_extractions.id"],
            ondelete="CASCADE",
            name="fk_extraction_pages_extraction",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_extraction_pages_extraction_page", "extraction_pages", ["extraction_id", "page_number"])

    # ------------------------------------------------------------------
    # Audio transcription
    # ------------------------------------------------------------------
    op.create_table(
        "audio_transcriptions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("upload_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("language", sa.String(length=16), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("confidence", sa.Integer(), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("warnings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("errors", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    sa.ForeignKeyConstraint(
        ["upload_id"],
        ["upload_objects.id"],
        ondelete="CASCADE",
        name="fk_audio_transcriptions_upload_tenant",
    ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('success', 'empty', 'unsupported', 'error', 'timeout')",
            name="ck_audio_transcriptions_status",
        ),
    )
    op.create_index("ix_audio_transcriptions_upload", "audio_transcriptions", ["upload_id"])
    op.create_index("ix_audio_transcriptions_tenant_created", "audio_transcriptions", ["tenant_id", "created_at"])

    op.create_table(
        "transcription_segments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("transcription_id", sa.Uuid(), nullable=False),
        sa.Column("start_time", sa.Integer(), nullable=False),
        sa.Column("end_time", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(
            ["transcription_id"],
            ["audio_transcriptions.id"],
            ondelete="CASCADE",
            name="fk_transcription_segments_transcription",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_transcription_segments_transcription_start", "transcription_segments", ["transcription_id", "start_time"])

    # ------------------------------------------------------------------
    # Clinical normalization
    # ------------------------------------------------------------------
    op.create_table(
        "normalization_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("encounter_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("normalized_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("missing_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("conflicting_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("source_references", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("warnings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("errors", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            ondelete="CASCADE",
            name="fk_normalization_runs_encounter_tenant",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('success', 'partial', 'empty', 'error')",
            name="ck_normalization_runs_status",
        ),
    )
    op.create_index("ix_normalization_runs_encounter", "normalization_runs", ["encounter_id"])
    op.create_index("ix_normalization_runs_tenant_created", "normalization_runs", ["tenant_id", "created_at"])

    # ------------------------------------------------------------------
    # Discharge-summary generation
    # ------------------------------------------------------------------
    op.create_table(
        "generation_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("encounter_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("draft_sections", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("global_warnings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("input_artifact_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            ondelete="CASCADE",
            name="fk_generation_runs_encounter_tenant",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('success', 'partial', 'empty', 'error')",
            name="ck_generation_runs_status",
        ),
    )
    op.create_index("ix_generation_runs_encounter", "generation_runs", ["encounter_id"])
    op.create_index("ix_generation_runs_tenant_created", "generation_runs", ["tenant_id", "created_at"])

    op.create_table(
        "draft_sections",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("generation_id", sa.Uuid(), nullable=False),
        sa.Column("section_key", sa.String(length=64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_references", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("missing_information", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("conflicts", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(
            ["generation_id"],
            ["generation_runs.id"],
            ondelete="CASCADE",
            name="fk_draft_sections_generation",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_draft_sections_generation_section", "draft_sections", ["generation_id", "section_key"])

    op.create_table(
        "draft_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("encounter_id", sa.Uuid(), nullable=False),
        sa.Column("generation_id", sa.Uuid(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="draft"),
        sa.Column("content", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("source_references", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("approved_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_comments", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            ondelete="CASCADE",
            name="fk_draft_versions_encounter_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["generation_id"],
            ["generation_runs.id"],
            ondelete="CASCADE",
            name="fk_draft_versions_generation",
        ),
        sa.ForeignKeyConstraint(
            ["approved_by_user_id"],
            ["users.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('draft', 'in_review', 'approved', 'superseded')",
            name="ck_draft_versions_status",
        ),
    )
    op.create_index("ix_draft_versions_generation", "draft_versions", ["generation_id"])
    op.create_index("ix_draft_versions_encounter_status", "draft_versions", ["encounter_id", "status"])

    # ------------------------------------------------------------------
    # Clinical validation
    # ------------------------------------------------------------------
    op.create_table(
        "validation_results",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("encounter_id", sa.Uuid(), nullable=False),
        sa.Column("generation_run_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("can_proceed_to_review", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("issues", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            ondelete="CASCADE",
            name="fk_validation_results_encounter_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["generation_run_id"],
            ["generation_runs.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('valid', 'info_only', 'warnings', 'errors', 'critical')",
            name="ck_validation_results_status",
        ),
    )
    op.create_index("ix_validation_results_encounter", "validation_results", ["encounter_id"])
    op.create_index("ix_validation_results_tenant_created", "validation_results", ["tenant_id", "created_at"])

    op.create_table(
        "validation_issues",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("validation_result_id", sa.Uuid(), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("field", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source_references", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("section", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(
            ["validation_result_id"],
            ["validation_results.id"],
            ondelete="CASCADE",
            name="fk_validation_issues_result",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "severity IN ('info', 'warning', 'error', 'critical')",
            name="ck_validation_issues_severity",
        ),
    )
    op.create_index("ix_validation_issues_result_severity", "validation_issues", ["validation_result_id", "severity"])

    # ------------------------------------------------------------------
    # Doctor review and approval
    # ------------------------------------------------------------------
    op.create_table(
        "doctor_reviews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("encounter_id", sa.Uuid(), nullable=False),
        sa.Column("draft_version_id", sa.Uuid(), nullable=False),
        sa.Column("reviewer_user_id", sa.Uuid(), nullable=False),
        sa.Column("decision", sa.String(length=24), nullable=False),
        sa.Column("comments", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "encounter_id"],
            ["encounters.tenant_id", "encounters.id"],
            ondelete="CASCADE",
            name="fk_doctor_reviews_encounter_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["draft_version_id"],
            ["draft_versions.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reviewer_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "decision IN ('approved', 'rejected', 'requested_changes')",
            name="ck_doctor_reviews_decision",
        ),
    )
    op.create_index("ix_doctor_reviews_encounter", "doctor_reviews", ["encounter_id"])
    op.create_index("ix_doctor_reviews_reviewer", "doctor_reviews", ["reviewer_user_id"])
    op.create_index("ix_doctor_reviews_decision", "doctor_reviews", ["decision"])

    # ------------------------------------------------------------------
    # Processing operations
    # ------------------------------------------------------------------
    op.create_table(
        "processing_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="queued"),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("failure_details", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_processing_jobs_status",
        ),
        sa.CheckConstraint("retry_count >= 0", name="ck_processing_jobs_retry_count"),
    )
    op.create_index("ix_processing_jobs_status_created", "processing_jobs", ["status", "created_at"])
    op.create_index("ix_processing_jobs_type_status", "processing_jobs", ["job_type", "status"])


def downgrade() -> None:
    op.drop_index("ix_processing_jobs_type_status", table_name="processing_jobs")
    op.drop_index("ix_processing_jobs_status_created", table_name="processing_jobs")
    op.drop_table("processing_jobs")

    op.drop_index("ix_doctor_reviews_decision", table_name="doctor_reviews")
    op.drop_index("ix_doctor_reviews_reviewer", table_name="doctor_reviews")
    op.drop_index("ix_doctor_reviews_encounter", table_name="doctor_reviews")
    op.drop_table("doctor_reviews")

    op.drop_index("ix_validation_issues_result_severity", table_name="validation_issues")
    op.drop_table("validation_issues")

    op.drop_index("ix_validation_results_tenant_created", table_name="validation_results")
    op.drop_index("ix_validation_results_encounter", table_name="validation_results")
    op.drop_table("validation_results")

    op.drop_index("ix_draft_versions_encounter_status", table_name="draft_versions")
    op.drop_index("ix_draft_versions_generation", table_name="draft_versions")
    op.drop_table("draft_versions")

    op.drop_index("ix_draft_sections_generation_section", table_name="draft_sections")
    op.drop_table("draft_sections")

    op.drop_index("ix_generation_runs_tenant_created", table_name="generation_runs")
    op.drop_index("ix_generation_runs_encounter", table_name="generation_runs")
    op.drop_table("generation_runs")

    op.drop_index("ix_normalization_runs_tenant_created", table_name="normalization_runs")
    op.drop_index("ix_normalization_runs_encounter", table_name="normalization_runs")
    op.drop_table("normalization_runs")

    op.drop_index("ix_transcription_segments_transcription_start", table_name="transcription_segments")
    op.drop_table("transcription_segments")

    op.drop_index("ix_audio_transcriptions_tenant_created", table_name="audio_transcriptions")
    op.drop_index("ix_audio_transcriptions_upload", table_name="audio_transcriptions")
    op.drop_table("audio_transcriptions")

    op.drop_index("ix_extraction_pages_extraction_page", table_name="extraction_pages")
    op.drop_table("extraction_pages")

    op.drop_index("ix_document_extractions_tenant_created", table_name="document_extractions")
    op.drop_index("ix_document_extractions_upload", table_name="document_extractions")
    op.drop_table("document_extractions")
