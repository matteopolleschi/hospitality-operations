from .context import get_correlation_id
from .models import AuditEvent


def record(
    event: str,
    *,
    actor=None,
    organization_id=None,
    user=None,
    roles=None,
    obj=None,
    object_type: str = "",
    object_id: str = "",
    reason: str = "",
    data: dict | None = None,
) -> AuditEvent:
    """Write an audit event. ``actor`` is an ``access.Actor`` (preferred)."""

    if actor is not None:
        user = actor.user
        organization_id = actor.organization.id
        roles = sorted(actor.roles)
    if obj is not None:
        object_type = object_type or obj._meta.label
        object_id = object_id or str(obj.pk)
        organization_id = organization_id or getattr(obj, "organization_id", None)
    return AuditEvent.objects.create(
        event=event,
        organization_id=organization_id,
        actor_user_id=getattr(user, "pk", None),
        actor_repr=str(getattr(user, "username", "") or "system"),
        actor_roles=list(roles or []),
        object_type=object_type,
        object_id=str(object_id),
        reason=reason or "",
        correlation_id=get_correlation_id(),
        data=data or {},
    )
