import ast
from pathlib import Path
import unittest

from app.models import PatientBatch, PatientBatchItem


ROOT = Path(__file__).parents[1]
MIGRATION = ROOT / "alembic" / "versions" / "m7n8o9p0q1r2_add_patient_batches.py"
RLS_SQL = ROOT / "alembic" / "rls_policies.sql"


class PatientBatchMigrationContractTests(unittest.TestCase):
    def test_migration_follows_current_mainline_head_and_creates_both_tables(self):
        source = MIGRATION.read_text()
        tree = ast.parse(source)
        values = {}
        for node in tree.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                values[node.target.id] = ast.literal_eval(node.value)

        self.assertEqual(values["revision"], "m7n8o9p0q1r2")
        self.assertEqual(values["down_revision"], "l6m7n8o9p0q1")
        self.assertIn('"patient_batches"', source)
        self.assertIn('"patient_batch_items"', source)
        self.assertIn("def downgrade()", source)

    def test_batch_models_enforce_tenant_consistent_parent_relationships(self):
        batch_unique = {
            tuple(column.name for column in constraint.columns)
            for constraint in PatientBatch.__table__.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        self.assertIn(("tenant_id", "id"), batch_unique)

        item_foreign_keys = {
            constraint.name: tuple(element.parent.name for element in constraint.elements)
            for constraint in PatientBatchItem.__table__.foreign_key_constraints
        }
        self.assertEqual(
            item_foreign_keys["fk_patient_batch_items_batch_tenant"],
            ("tenant_id", "batch_id"),
        )
        self.assertEqual(
            item_foreign_keys["fk_patient_batch_items_patient_tenant"],
            ("tenant_id", "patient_id"),
        )
        self.assertEqual(
            item_foreign_keys["fk_patient_batch_items_encounter_tenant_patient"],
            ("tenant_id", "patient_id", "encounter_id"),
        )

    def test_static_rls_bootstrap_includes_both_batch_tables(self):
        source = RLS_SQL.read_text()
        self.assertIn("ALTER TABLE patient_batches ENABLE ROW LEVEL SECURITY", source)
        self.assertIn("ALTER TABLE patient_batch_items ENABLE ROW LEVEL SECURITY", source)
        self.assertIn("CREATE POLICY patient_batches_tenant_isolation", source)
        self.assertIn("CREATE POLICY patient_batch_items_tenant_isolation", source)


if __name__ == "__main__":
    unittest.main()
