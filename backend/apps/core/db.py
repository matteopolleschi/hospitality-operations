"""Database capability helpers.

The platform runs on PostgreSQL (preferred) or on Cloudflare D1. D1 has no
interactive transactions: every statement commits immediately,
``transaction.atomic`` is a no-op and ``SELECT ... FOR UPDATE`` does not exist.
Services must therefore:

* validate everything *before* the first write;
* take exclusive ownership of an aggregate with :func:`lock_row`, which uses
  ``SELECT ... FOR UPDATE`` where transactions exist and an atomic
  compare-and-swap on the ``version`` column otherwise.
"""

from django.db import connection

from .errors import VersionConflict


def supports_transactions(conn=None) -> bool:
    conn = conn or connection
    return bool(conn.features.supports_transactions) and conn.vendor != "cloudflare_d1"


def changed(update_result: int) -> bool:
    """Whether an UPDATE matched a row. Never compare the count with 1: D1
    counts index entries too (one row can report 3), and may report -1 for none."""
    return update_result > 0


def lock_queryset(qs):
    """``select_for_update`` where meaningful, no-op otherwise."""
    if not supports_transactions():
        return qs
    if connection.features.has_select_for_update_of:
        return qs.select_for_update(of=("self",))
    return qs.select_for_update()


def lock_row(model, pk, *, expected_version: int | None = None, select_related=()):
    """Load ``model`` row ``pk`` for exclusive modification.

    * PostgreSQL: ``SELECT ... FOR UPDATE``; the lock lasts until the
      surrounding transaction ends.
    * D1: a plain read. Ownership is taken at the first write by
      :func:`claim` (called implicitly by ``VersionedModel.save``): an atomic
      ``UPDATE ... SET version = v+1 WHERE version = v``. A concurrent writer
      makes it fail with ``VERSION_CONFLICT``. Rejected commands never write,
      so they leave the version untouched.
    """
    qs = model.objects.all()
    if select_related:
        qs = qs.select_related(*select_related)
    obj = lock_queryset(qs).get(pk=pk)
    if expected_version is not None and obj.version != expected_version:
        raise VersionConflict(expected_version, obj.version)
    if not supports_transactions():
        obj._cas_version = obj.version
    return obj


def claim(obj) -> None:
    """Take ownership of a row loaded with :func:`lock_row` before writing
    related rows (no-op on transactional backends or if already claimed)."""
    expected = getattr(obj, "_cas_version", None)
    if expected is None:
        return
    incremented = obj.version <= expected
    if incremented:
        obj.version = expected + 1
    updated = type(obj).objects.filter(pk=obj.pk, version=expected).update(version=obj.version)
    if not changed(updated):
        latest = type(obj).objects.filter(pk=obj.pk).values_list("version", flat=True).first()
        raise VersionConflict(expected, latest)
    obj._cas_version = None
    obj._cas_claimed_version = obj.version
    # If claim() did the increment, absorb the caller's next bump_version().
    obj._cas_absorb = incremented
