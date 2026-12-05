"""One-time, guarded recovery for the orphaned batch migration state.

Run from backend/: python3 scripts/repair_batch_database.py

This is deliberately limited to the exact orphaned revision observed in the
affected deployment. It creates only the missing batch tables, verifies that
all mapped application tables and columns exist, and only then reconciles the
Alembic marker to the repository's current single head. It never drops or
rewrites patient, encounter, upload, or summary records.
"""
from __future__ import annotations

import sys
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

# Running this file from backend/ makes the application package importable.
BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.db.base import Base  # noqa: E402
from app.db.session import engine  # noqa: E402
import app.models  # noqa: E402,F401  # Register all mapped tables.

ORPHANED_REVISION = "p1q2r3s4t5u6"
EXPECTED_HEAD = "o0p1q2r3s4t5"
BATCH_TABLES = ("patient_batches", "patient_batch_items")


def _fail(message: str) -> None:
    raise RuntimeError(message)


def _verify_mapped_columns(connection) -> None:
    inspector = inspect(connection)
    database_tables = set(inspector.get_table_names(schema="public"))
    missing_tables = sorted(set(Base.metadata.tables) - database_tables)
    if missing_tables:
        _fail(
            "Recovery stopped: expected application tables are missing: "
            + ", ".join(missing_tables)
            + ". No Alembic version change was made."
        )

    missing_columns: list[str] = []
    for table_name, table in Base.metadata.tables.items():
        database_columns = {
            column["name"]
            for column in inspector.get_columns(table_name, schema="public")
        }
        for column in table.columns:
            if column.name not in database_columns:
                missing_columns.append(f"{table_name}.{column.name}")
    if missing_columns:
        _fail(
            "Recovery stopped: the database has additional schema differences: "
            + ", ".join(missing_columns[:30])
            + ". No Alembic version change was made."
        )


def _ensure_batch_rls(connection, table_name: str, policy_name: str) -> None:
    connection.exec_driver_sql(
        f'ALTER TABLE public."{table_name}" ENABLE ROW LEVEL SECURITY'
    )
    policy_exists = connection.execute(
        text(
            """
            SELECT 1
            FROM pg_policies
            WHERE schemaname = 'public'
              AND tablename = :table_name
              AND policyname = :policy_name
            """
        ),
        {"table_name": table_name, "policy_name": policy_name},
    ).first()
    if policy_exists:
        return

    connection.exec_driver_sql(
        f"""
        CREATE POLICY "{policy_name}" ON public."{table_name}"
        FOR ALL
        USING (
            current_setting('myapp.is_platform_admin', true) = 'true'
            OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
        )
        WITH CHECK (
            current_setting('myapp.is_platform_admin', true) = 'true'
            OR current_setting('myapp.tenant_id', true)::uuid = tenant_id
        )
        """
    )


def main() -> int:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    script = ScriptDirectory.from_config(config)
    head = script.get_current_head()
    if head != EXPECTED_HEAD:
        _fail(
            f"Recovery expected Alembic head {EXPECTED_HEAD}, but repository "
            f"head is {head!r}. Review the recovery before running it."
        )

    with engine.begin() as connection:
        revisions = connection.execute(
            text("SELECT version_num FROM public.alembic_version")
        ).scalars().all()
        if revisions != [ORPHANED_REVISION]:
            _fail(
                "Recovery is restricted to a database whose sole Alembic "
                f"revision is {ORPHANED_REVISION!r}; found {revisions!r}. "
                "No schema or version changes were made."
            )

        inspector = inspect(connection)
        existing_tables = set(inspector.get_table_names(schema="public"))
        for table_name in BATCH_TABLES:
            if table_name in existing_tables:
                expected_columns = set(Base.metadata.tables[table_name].columns.keys())
                actual_columns = {
                    column["name"]
                    for column in inspector.get_columns(table_name, schema="public")
                }
                if not expected_columns.issubset(actual_columns):
                    _fail(
                        f"Recovery stopped: {table_name} already exists but is "
                        "missing expected columns. No Alembic version change was made."
                    )

        # Create only missing batch tables from the application's authoritative
        # SQLAlchemy metadata. Existing application data is not modified.
        for table_name in BATCH_TABLES:
            if table_name not in existing_tables:
                Base.metadata.tables[table_name].create(
                    bind=connection,
                    checkfirst=True,
                )

        _ensure_batch_rls(
            connection,
            "patient_batches",
            "patient_batches_tenant_isolation",
        )
        _ensure_batch_rls(
            connection,
            "patient_batch_items",
            "patient_batch_items_tenant_isolation",
        )

        # Do not reconcile Alembic until the full mapped table/column surface
        # matches the application. If this check fails, the transaction rolls
        # back, including the new batch tables and policy changes.
        _verify_mapped_columns(connection)

        result = connection.execute(
            text(
                """
                UPDATE public.alembic_version
                SET version_num = :head
                WHERE version_num = :orphaned
                """
            ),
            {"head": head, "orphaned": ORPHANED_REVISION},
        )
        if result.rowcount != 1:
            _fail("Alembic revision changed during recovery; transaction rolled back.")

    print(
        "Batch database recovery completed. Missing batch tables are present, "
        f"and Alembic is aligned to {head}."
    )
    print("Existing patient, encounter, upload, and discharge-summary rows were not modified.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Batch database recovery failed safely: {exc}", file=sys.stderr)
        raise SystemExit(1)
