"""Row-level scoping helpers. Internal staff see their whole organization;
hotel users see only their client (and optionally a subset of sites)."""

from django.db.models import QuerySet

from .actor import Actor


def scope(qs: QuerySet, actor: Actor, *, client_field: str | None, site_field: str | None = None) -> QuerySet:
    qs = qs.filter(organization=actor.organization)
    if actor.is_internal:
        return qs
    if actor.is_hotel and client_field:
        qs = qs.filter(**{client_field: actor.hotel_client_id})
        if actor.hotel_site_ids and site_field:
            qs = qs.filter(**{f"{site_field}__in": actor.hotel_site_ids})
        return qs
    return qs.none()
