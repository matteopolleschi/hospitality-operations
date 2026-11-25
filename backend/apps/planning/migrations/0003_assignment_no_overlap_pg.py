from django.db import migrations

ACTIVE = "('draft','offered','confirmed','started','completed','approved','payroll_exported')"
FORWARD = [
    "CREATE EXTENSION IF NOT EXISTS btree_gist",
    "ALTER TABLE planning_assignment ADD CONSTRAINT assignment_no_worker_overlap EXCLUDE USING gist "
    f"(worker_id WITH =, tstzrange(starts_at, ends_at, '[)') WITH &&) WHERE (status IN {ACTIVE})",
]
BACKWARD = ["ALTER TABLE planning_assignment DROP CONSTRAINT IF EXISTS assignment_no_worker_overlap"]


def forward(apps, schema_editor):
    # PostgreSQL only. On SQLite/D1 overlaps are prevented by the per-worker
    # ScheduleLock (compare-and-swap) in apps.planning.scheduling.
    if schema_editor.connection.vendor == "postgresql":
        for sql in FORWARD:
            schema_editor.execute(sql)


def backward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        for sql in BACKWARD:
            schema_editor.execute(sql)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("planning", "0002_initial")]
    operations = [migrations.RunPython(forward, backward)]
