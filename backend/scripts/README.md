# One-time batch database recovery

The batch workspace migration recovery is intentionally limited to the exact
orphaned Alembic revision observed in the affected database.

From the repository's `backend/` directory, after pulling the latest `main`:

```bash
source .venv/bin/activate
python3 scripts/repair_batch_database.py
```

The recovery:

- Refuses to run unless the database has exactly the orphaned revision
  `p1q2r3s4t5u6` and the repository migration head is
  `o0p1q2r3s4t5`.
- Creates only missing `patient_batches` and `patient_batch_items` tables
  from the application's SQLAlchemy metadata.
- Enables tenant row-level security on those two tables and creates their
  tenant isolation policies if absent.
- Verifies that every mapped application table and mapped column exists
  before reconciling the Alembic version marker.
- Runs in one database transaction. Any failed guard rolls back the schema
  changes and leaves the Alembic marker unchanged.

It does not drop tables or modify patient, encounter, upload, or summary rows.
If a guard fails, stop and inspect the reported schema difference; do not
manually edit `alembic_version` or stamp the database.
