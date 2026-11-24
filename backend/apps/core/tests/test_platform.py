import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from django.db import connection

from apps.core.audit import record
from apps.core.models import AuditEvent, ImmutableRecordError
from apps.core.timeutils import duration_minutes, local_datetime


def test_audit_events_are_append_only(db):
    event = record("test.event", reason="because")
    event.reason = "changed"
    with pytest.raises(ImmutableRecordError):
        event.save()
    with pytest.raises(ImmutableRecordError):
        AuditEvent.objects.filter(pk=event.pk).update(reason="x")
    with pytest.raises(ImmutableRecordError):
        event.delete()


def test_audit_trigger_blocks_raw_sql_updates(db):
    if connection.vendor != "postgresql":
        pytest.skip("trigger is PostgreSQL-only")
    event = record("test.event")
    with pytest.raises(Exception, match="append-only"):
        with connection.cursor() as cur:
            cur.execute("UPDATE core_auditevent SET reason = 'tampered' WHERE id = %s", [event.pk])


def test_dst_duration_computed_on_utc():
    # Night of 2027-03-28: Europe/Rome jumps from 02:00 to 03:00.
    start = local_datetime(dt.date(2027, 3, 27), dt.time(22, 0), "Europe/Rome")
    end = local_datetime(dt.date(2027, 3, 28), dt.time(6, 0), "Europe/Rome")
    assert duration_minutes(start, end) == 7 * 60
    # Autumn: 2027-10-31 03:00 → 02:00, a 22:00–06:00 night lasts 9 hours.
    start = local_datetime(dt.date(2027, 10, 30), dt.time(22, 0), "Europe/Rome")
    end = local_datetime(dt.date(2027, 10, 31), dt.time(6, 0), "Europe/Rome")
    assert duration_minutes(start, end) == 9 * 60
    assert end.astimezone(ZoneInfo("UTC")).hour == 5


def test_error_contract_and_correlation_id(world):
    api = world.api("admin")
    res = api.get("/api/v1/orders/00000000-0000-0000-0000-000000000000", HTTP_X_CORRELATION_ID="req-123")
    assert res.status_code == 404
    assert res.json() == {"code": "NOT_FOUND", "detail": res.json()["detail"], "fields": {}, "correlation_id": "req-123"}
    assert res["X-Correlation-ID"] == "req-123"


def test_unauthenticated_requests_are_rejected(db):
    from rest_framework.test import APIClient

    res = APIClient().get("/api/v1/orders")
    assert res.status_code in (401, 403)
    assert res.json()["code"] in ("NOT_AUTHENTICATED", "FORBIDDEN")


def test_openapi_schema_builds(world):
    res = world.api("admin").get("/api/v1/schema/")
    assert res.status_code == 200
