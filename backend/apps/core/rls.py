"""PostgreSQL row-level security: a second barrier behind the ORM scoping (§11).

While a request acts for an organization, ``app.org_id`` is set and the policy
hides every other organization's rows, even from a query that forgot its
filter. Without it (login, migrations, jobs) rows are visible, because those
run before or across tenants. Superusers bypass RLS: use a normal role.
"""

import logging

from django.apps import apps as django_apps
from django.db import connection

logger = logging.getLogger(__name__)
POLICY = "tenant_isolation"


def set_organization(org_id) -> None:
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cur:
        cur.execute("SELECT set_config('app.org_id', %s, false)", [str(org_id)])
    connection._rls_active = True


def clear() -> None:
    if not getattr(connection, "_rls_active", False):
        return
    connection._rls_active = False
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT set_config('app.org_id', '', false)")
    except Exception:  # noqa: BLE001 - never hand a scoped connection to the next request
        logger.exception("Could not reset the tenant context; closing the connection")
        connection.close()


def install_policies(**kwargs) -> None:
    """Idempotent; runs after every migrate, so that new tables are covered."""
    from .models import TenantModel

    if connection.vendor != "postgresql":
        return
    tables = {m._meta.db_table for m in django_apps.get_models() if issubclass(m, TenantModel)}
    with connection.cursor() as cur:
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
        present = {r[0] for r in cur.fetchall()}
        cur.execute("SELECT tablename FROM pg_policies WHERE policyname = %s", [POLICY])
        done = {r[0] for r in cur.fetchall()}
        condition = ("COALESCE(current_setting('app.org_id', true), '') = '' "
                     "OR organization_id = NULLIF(current_setting('app.org_id', true), '')::uuid")
        for table in sorted((tables & present) - done):
            name = connection.ops.quote_name(table)
            cur.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
            cur.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
            cur.execute(f"CREATE POLICY {POLICY} ON {name} USING ({condition}) WITH CHECK ({condition})")
