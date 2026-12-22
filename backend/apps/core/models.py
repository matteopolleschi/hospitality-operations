import uuid

from django.db import models


class TimeStampedModel(models.Model):
    """UUID primary key with UTC created/updated timestamps."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Organization(TimeStampedModel):
    """A tenant. Every domain entity carries organization_id."""

    legal_name = models.CharField(max_length=255)
    tax_id = models.CharField(max_length=32, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["legal_name"]

    def __str__(self):
        return self.legal_name


class TenantModel(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")

    class Meta:
        abstract = True


class VersionedModel(TenantModel):
    """Tenant model with an optimistic-concurrency counter (If-Match / version)."""

    version = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True

    def bump_version(self):
        # Already claimed via compare-and-swap (D1) with this increment: absorb it.
        if getattr(self, "_cas_absorb", False) and getattr(self, "_cas_claimed_version", None) == self.version:
            self._cas_absorb = False
            return
        self.version += 1

    def save(self, *args, **kwargs):
        from .db import claim

        if getattr(self, "_cas_version", None) is not None:
            claim(self)
        super().save(*args, **kwargs)


# --------------------------------------------------------------------------- audit


class ImmutableRecordError(RuntimeError):
    pass


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ImmutableRecordError("Audit events are append-only")

    def delete(self):
        raise ImmutableRecordError("Audit events are append-only")

    def bulk_update(self, *args, **kwargs):
        raise ImmutableRecordError("Audit events are append-only")


class AuditEvent(models.Model):
    """Append-only audit trail (AUD-01).

    References are stored as plain values (no FK) so that the record survives
    independently of the audited objects. A database trigger (PostgreSQL)
    rejects UPDATE/DELETE as a second layer of protection.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)
    organization_id = models.UUIDField(null=True, blank=True, db_index=True)
    actor_user_id = models.BigIntegerField(null=True, blank=True)
    actor_repr = models.CharField(max_length=255, blank=True)
    actor_roles = models.JSONField(default=list, blank=True)
    event = models.CharField(max_length=100, db_index=True)
    object_type = models.CharField(max_length=100, blank=True)
    object_id = models.CharField(max_length=64, blank=True, db_index=True)
    reason = models.TextField(blank=True)
    correlation_id = models.CharField(max_length=64, blank=True, db_index=True)
    data = models.JSONField(default=dict, blank=True)

    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        ordering = ["-occurred_at"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ImmutableRecordError("Audit events are append-only")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ImmutableRecordError("Audit events are append-only")


# -------------------------------------------------------------------------- outbox


class OutboxEvent(TenantModel):
    """Transactional outbox: written in the same transaction as the state change."""

    class Status(models.TextChoices):
        PENDING = "pending"
        PROCESSING = "processing"  # leased by a worker until available_at
        DONE = "done"
        FAILED = "failed"

    event_type = models.CharField(max_length=100, db_index=True)
    aggregate_type = models.CharField(max_length=100)
    aggregate_id = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    idempotency_key = models.CharField(max_length=200, unique=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
    retry_count = models.PositiveIntegerField(default=0)
    available_at = models.DateTimeField(db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    correlation_id = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ["available_at"]


# --------------------------------------------------------------------- idempotency


class IdempotencyRecord(TenantModel):
    user_id = models.BigIntegerField()
    key = models.CharField(max_length=128)
    scope = models.CharField(max_length=200)
    request_hash = models.CharField(max_length=64)
    status_code = models.PositiveSmallIntegerField(default=0)
    response_body = models.JSONField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "user_id", "key", "scope"], name="uniq_idempotency_key"),
        ]


# ----------------------------------------------------------------------- documents


class Document(TenantModel):
    """Private document metadata. Binary content lives in S3-compatible storage."""

    class Classification(models.TextChoices):
        INTERNAL = "internal"
        CONFIDENTIAL = "confidential"
        RESTRICTED = "restricted"
        FISCAL = "fiscal"

    storage_key = models.CharField(max_length=512, unique=True)
    filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100, blank=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    classification = models.CharField(max_length=16, choices=Classification.choices, default=Classification.INTERNAL)
    retention_category = models.CharField(max_length=64, blank=True)
    uploaded_by_id = models.BigIntegerField(null=True, blank=True)

    def __str__(self):
        return self.filename


# --------------------------------------------------------------------------- locks


class NamedLock(TenantModel):
    """Serialises batch jobs (billing, payroll, payments). See apps.core.locks."""

    name = models.CharField(max_length=120)
    holder = models.UUIDField(null=True, blank=True)
    held_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "name"], name="uniq_named_lock")]
