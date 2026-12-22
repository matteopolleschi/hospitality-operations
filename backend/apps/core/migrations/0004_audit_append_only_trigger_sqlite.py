from django.conf import settings
from django.db import migrations

# SQLite / Cloudflare D1 variant of 0002. Note: SQLite table rebuilds (some
# ALTER TABLE operations on core_auditevent) drop triggers; any future
# migration that rebuilds that table must recreate them.
TRIGGERS = [
    "CREATE TRIGGER IF NOT EXISTS core_auditevent_no_update BEFORE UPDATE ON core_auditevent "
    "BEGIN SELECT RAISE(ABORT, 'core_auditevent is append-only: UPDATE'); END",
    "CREATE TRIGGER IF NOT EXISTS core_auditevent_no_delete BEFORE DELETE ON core_auditevent "
    "BEGIN SELECT RAISE(ABORT, 'core_auditevent is append-only: DELETE'); END",
]
DROP = ["DROP TRIGGER IF EXISTS core_auditevent_no_update", "DROP TRIGGER IF EXISTS core_auditevent_no_delete"]


def _applies(schema_editor):
    return schema_editor.connection.vendor in {"sqlite", "cloudflare_d1"} and getattr(settings, "AUDIT_DB_TRIGGER", True)


def forward(apps, schema_editor):
    if _applies(schema_editor):
        for sql in TRIGGERS:
            schema_editor.execute(sql)


def backward(apps, schema_editor):
    if _applies(schema_editor):
        for sql in DROP:
            schema_editor.execute(sql)


class Migration(migrations.Migration):
    atomic = False  # DDL via RunPython: required on D1 (no transactional DDL)
    dependencies = [("core", "0003_outbox_processing_status")]
    operations = [migrations.RunPython(forward, backward)]
