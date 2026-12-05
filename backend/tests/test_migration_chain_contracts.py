import ast
from pathlib import Path
import unittest

from app.models import GeneratedPDF, PatientBatchItem, UploadObject, UploadScanJob


VERSIONS = Path(__file__).parents[1] / "alembic" / "versions"


def calls_for(source: str, method: str) -> list[ast.Call]:
    tree = ast.parse(source)
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "op"
        and node.func.attr == method
    ]


class MigrationChainContractTests(unittest.TestCase):
    def test_pending_revision_order_has_no_missing_links(self):
        revisions = {}
        for path in VERSIONS.glob("*.py"):
            tree = ast.parse(path.read_text())
            values = {}
            for node in tree.body:
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    try:
                        values[node.target.id] = ast.literal_eval(node.value)
                    except (ValueError, TypeError):
                        continue
            if "revision" in values:
                revisions[values["revision"]] = values.get("down_revision")

        expected = [
            "069472da5dc0", "3ba63edd8fd5", "7c9d3e2f1a4b", "8e9f0a1b2c3d",
            "9f1e2a3b4c5d", "a1b2c3d4e5f6", "b2c3d4e5f6a7", "c7d8e9f0a1b2",
            "d9a4f6e2c810", "e3f7a9c2d640",
        ]
        self.assertEqual(revisions[expected[0]], "d4cc05de9bae")
        for parent, child in zip(expected, expected[1:]):
            self.assertEqual(revisions.get(child), parent, f"{child} must follow {parent}")

    def test_parent_migration_owns_encounter_version_constraint(self):
        source = (VERSIONS / "069472da5dc0_add_tenant_to_processing_jobs_immutability.py").read_text()
        matching = [
            call for call in calls_for(source, "create_unique_constraint")
            if call.args and isinstance(call.args[0], ast.Constant)
            and call.args[0].value == "uq_draft_versions_encounter_version"
        ]
        self.assertEqual(len(matching), 1)

    def test_followup_revision_is_noop_and_preserves_its_parent(self):
        source = (VERSIONS / "a1b2c3d4e5f6_add_unique_constraint_draft_versions_encounter_version.py").read_text()
        tree = ast.parse(source)
        assignments = {
            target.id: ast.literal_eval(node.value)
            for node in tree.body if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            for target in [node.target]
        }
        self.assertEqual(assignments["revision"], "a1b2c3d4e5f6")
        self.assertEqual(assignments["down_revision"], "9f1e2a3b4c5d")
        self.assertEqual(calls_for(source, "create_unique_constraint"), [])
        self.assertEqual(calls_for(source, "drop_constraint"), [])

    def test_generated_pdf_foreign_keys_match_migration_and_orm(self):
        migration = (VERSIONS / "b2c3d4e5f6a7_add_generated_pdfs_table.py").read_text()
        tree = ast.parse(migration)
        fk_calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "ForeignKeyConstraint"
        ]
        migration_fks = {}
        for call in fk_calls:
            columns = ast.literal_eval(call.args[0])
            name = next(ast.literal_eval(keyword.value) for keyword in call.keywords if keyword.arg == "name")
            ondelete = next(ast.literal_eval(keyword.value) for keyword in call.keywords if keyword.arg == "ondelete")
            migration_fks[name] = (columns, ondelete)

        self.assertEqual(
            migration_fks["fk_generated_pdfs_draft_version"],
            (["draft_version_id"], "RESTRICT"),
        )
        self.assertEqual(
            migration_fks["fk_generated_pdfs_encounter_tenant"],
            (["tenant_id", "encounter_id"], "CASCADE"),
        )

        draft_fks = [
            constraint for constraint in GeneratedPDF.__table__.foreign_key_constraints
            if [element.parent.name for element in constraint.elements] == ["draft_version_id"]
        ]
        encounter_fks = [
            constraint for constraint in GeneratedPDF.__table__.foreign_key_constraints
            if [element.parent.name for element in constraint.elements] == ["tenant_id", "encounter_id"]
        ]
        self.assertEqual(len(draft_fks), 1)
        self.assertEqual(draft_fks[0].name, "fk_generated_pdfs_draft_version")
        self.assertEqual(draft_fks[0].ondelete, "RESTRICT")
        self.assertEqual(len(encounter_fks), 1)
        self.assertEqual(encounter_fks[0].ondelete, "CASCADE")

        self.assertEqual(len(calls_for(migration, "create_table")), 1)
        self.assertEqual(len(calls_for(migration, "drop_table")), 1)
        self.assertEqual(len(calls_for(migration, "drop_index")), 2)

    def test_scan_job_migration_matches_tenant_scoped_orm(self):
        migration = (VERSIONS / "d9a4f6e2c810_add_upload_scan_jobs.py").read_text()
        self.assertIn('"upload_scan_jobs"', migration)
        self.assertIn('["tenant_id"], ["tenants.id"]', migration)
        self.assertIn('["upload_id"], ["upload_objects.id"]', migration)
        self.assertIn('"uq_upload_scan_jobs_upload_id"', migration)
        self.assertIn("def downgrade()", migration)
        self.assertEqual(UploadScanJob.__table__.constraints.__len__() >= 5, True)

    def test_worker_security_migration_and_bootstrap_are_restricted(self):
        migration = (VERSIONS / "e3f7a9c2d640_secure_upload_scan_worker_access.py").read_text()
        role_sql = (VERSIONS.parent / "upload_scan_worker_role.sql").read_text()
        self.assertIn('down_revision: Union[str, Sequence[str], None] = "d9a4f6e2c810"', migration)
        self.assertIn("CREATE POLICY upload_scan_jobs_tenant_isolation", migration)
        self.assertIn("CREATE POLICY upload_scan_jobs_worker_access", migration)
        self.assertIn("CREATE POLICY upload_objects_scan_worker_update", migration)
        self.assertIn("CREATE POLICY audit_events_scan_worker_insert", migration)
        self.assertIn("NOBYPASSRLS", role_sql)
        self.assertIn("NOSUPERUSER", role_sql)
        self.assertNotIn("GRANT BYPASSRLS", role_sql)

    def test_scan_job_composite_tenant_upload_foreign_key_matches_orm(self):
        migration = (VERSIONS / "e3f7a9c2d640_secure_upload_scan_worker_access.py").read_text()
        job_fks = [
            constraint for constraint in UploadScanJob.__table__.foreign_key_constraints
            if [element.parent.name for element in constraint.elements] == ["tenant_id", "upload_id"]
        ]
        self.assertEqual(len(job_fks), 1)
        self.assertEqual(job_fks[0].name, "fk_upload_scan_jobs_upload_tenant")
        self.assertIn('["tenant_id", "upload_id"]', migration)
        self.assertIn('["tenant_id", "id"]', migration)
        self.assertIn('"uq_upload_objects_tenant_id_id"', migration)
        self.assertIn("upload_scan_jobs contains tenant/upload mismatches", migration)

    def test_ready_upload_status_migration_preserves_legacy_constraint(self):
        migration = (VERSIONS / "h2i3j4k5l6m7_add_ready_upload_status.py").read_text()
        tree = ast.parse(migration)
        assignments = {
            target.id: ast.literal_eval(node.value)
            for node in tree.body if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            for target in [node.target]
        }
        self.assertEqual(assignments["revision"], "h2i3j4k5l6m7")
        self.assertEqual(assignments["down_revision"], "g1h2i3j4k5l6")
        legacy_sql = "status IN ('pending_upload', 'ready', 'quarantined', 'clean', 'rejected')"
        check_calls = [
            call for call in calls_for(migration, "create_check_constraint")
            if call.args and isinstance(call.args[0], ast.Constant)
            and call.args[0].value == "ck_upload_objects_status"
            and ast.literal_eval(call.args[2]) == legacy_sql
        ]
        self.assertEqual(len(check_calls), 1)
        self.assertIn("UPDATE upload_objects SET status = 'quarantined' WHERE status = 'ready'", migration)

    def test_batch_processing_queue_migration_matches_batch_item_model(self):
        migration = (VERSIONS / "o0p1q2r3s4t5_add_batch_processing_queue.py").read_text()
        tree = ast.parse(migration)
        assignments = {
            target.id: ast.literal_eval(node.value)
            for node in tree.body if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            for target in [node.target]
        }
        self.assertEqual(assignments["revision"], "o0p1q2r3s4t5")
        self.assertEqual(assignments["down_revision"], "n8o9p0q1r2s3")

        for column in (
            "processing_job_id",
            "attempt_count",
            "max_attempts",
            "next_attempt_at",
            "locked_at",
            "lease_token",
            "last_error_code",
            "finished_at",
        ):
            self.assertIn(column, PatientBatchItem.__table__.columns)

        processing_job_fk = next(
            constraint for constraint in PatientBatchItem.__table__.foreign_key_constraints
            if constraint.name == "fk_patient_batch_items_processing_job"
        )
        self.assertEqual(processing_job_fk.ondelete, "SET NULL")
        self.assertIn(
            "ix_patient_batch_items_queue",
            {index.name for index in PatientBatchItem.__table__.indexes},
        )
        self.assertIn("uq_patient_batch_items_processing_job", {
            constraint.name for constraint in PatientBatchItem.__table__.constraints
        })
        self.assertIn("ix_patient_batch_items_queue", migration)
        self.assertIn('ondelete="SET NULL"', migration)

    def test_policy_exempt_upload_status_migration_matches_current_orm_constraint(self):
        migration = (VERSIONS / "n8o9p0q1r2s3_add_policy_exempt_upload_status.py").read_text()
        tree = ast.parse(migration)
        assignments = {
            target.id: ast.literal_eval(node.value)
            for node in tree.body if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            for target in [node.target]
        }
        self.assertEqual(assignments["revision"], "n8o9p0q1r2s3")
        self.assertEqual(assignments["down_revision"], "m7n8o9p0q1r2")

        orm_constraint = next(
            constraint for constraint in UploadObject.__table__.constraints
            if constraint.name == "ck_upload_objects_status"
        )
        check_calls = [
            call for call in calls_for(migration, "create_check_constraint")
            if call.args and isinstance(call.args[0], ast.Constant)
            and call.args[0].value == "ck_upload_objects_status"
            and ast.literal_eval(call.args[2]) == str(orm_constraint.sqltext)
        ]
        self.assertEqual(len(check_calls), 1)
        self.assertIn(
            "UPDATE upload_objects SET status = 'quarantined' WHERE status = 'policy_exempt'",
            migration,
        )


if __name__ == "__main__":
    unittest.main()
