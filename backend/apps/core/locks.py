"""Named, per-organization mutual exclusion for batch jobs.

PostgreSQL: the block is one transaction holding a row lock, so a failure
rolls everything back. D1: a lease taken with one atomic UPDATE. There,
batches must be written in a 'building' state and call ``lease.check()``
before being published, and unfinished ones are removed by the next holder.
"""

import uuid
from contextlib import contextmanager
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .db import changed, lock_queryset, supports_transactions
from .errors import DomainError
from .models import NamedLock

LEASE = timedelta(minutes=2)


class _Lease:
    def __init__(self, qs=None):
        self._qs = qs

    def check(self) -> None:
        if self._qs is not None and not changed(
                self._qs.filter(held_until__gt=timezone.now()).update(held_until=timezone.now() + LEASE)):
            raise DomainError("BUSY", "The operation took too long and was abandoned; retry.", status_code=409)


@contextmanager
def named_lock(organization, name: str):
    NamedLock.objects.get_or_create(organization=organization, name=name)
    row = NamedLock.objects.filter(organization=organization, name=name)
    if supports_transactions():
        with transaction.atomic():
            lock_queryset(row).get()
            yield _Lease()
        return
    token, now = uuid.uuid4(), timezone.now()
    free = row.filter(Q(held_until__isnull=True) | Q(held_until__lt=now))
    if not changed(free.update(holder=token, held_until=now + LEASE)):
        raise DomainError("BUSY", "Another operation of this kind is running; retry.", status_code=409)
    mine = row.filter(holder=token)
    try:
        yield _Lease(mine)
    finally:
        mine.update(holder=None, held_until=None)
