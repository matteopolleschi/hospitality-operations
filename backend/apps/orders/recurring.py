"""Recurring orders (ORD-01): each due day becomes a normal submitted order."""

import datetime as dt

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.access.actor import Actor
from apps.access.api import TenantRelatedField, TenantViewSet
from apps.access.roles import Role
from apps.core import audit
from apps.core.db import lock_row
from apps.core.errors import DomainError
from apps.core.versioning import require_version
from apps.crm.models import Site

from . import services
from .models import Priority, RecurringOrder, ServiceOrder
from .serializers import OrderLineInputSerializer

HORIZON_DAYS = 14


def _system_actor(template) -> Actor:
    return Actor(user=template.created_by, organization=template.organization, roles=frozenset({"system"}))


def due_dates(template, until: dt.date):
    day = max(template.start_date, timezone.localdate() + dt.timedelta(days=1))
    last = min(until, template.end_date) if template.end_date else until
    while day <= last:
        if day.weekday() in template.weekdays and day.isoformat() not in template.skip_dates:
            yield day
        day += dt.timedelta(days=1)


def generate(template, *, horizon_days=HORIZON_DAYS) -> list[ServiceOrder]:
    """Idempotent: the reference is unique per site, so a day is ordered once,
    and a cancelled day is not created again."""
    actor = _system_actor(template)
    created, errors = [], []
    for day in due_dates(template, timezone.localdate() + dt.timedelta(days=horizon_days)):
        reference = f"REC-{template.pk}-{day:%Y%m%d}"
        if ServiceOrder.objects.filter(site=template.site, external_reference=reference).exists():
            continue
        try:
            s = OrderLineInputSerializer(data=template.lines, many=True, context={"actor": actor})
            s.is_valid(raise_exception=True)
            with transaction.atomic():
                created.append(services.create_order(
                    actor, site=template.site, service_date=day, lines=[dict(x) for x in s.validated_data],
                    external_reference=reference, priority=template.priority, notes=template.notes))
        except IntegrityError:
            continue  # generated concurrently
        except (DomainError, serializers.ValidationError) as exc:
            errors.append(f"{day}: {getattr(exc, 'code', None) or 'VALIDATION_ERROR'} {exc.detail}")
    RecurringOrder.objects.filter(pk=template.pk).update(last_error="\n".join(errors)[:2000])
    template.last_error = "\n".join(errors)[:2000]
    return created


def generate_all() -> int:
    templates = RecurringOrder.objects.filter(active=True).select_related("organization", "site__client", "created_by")
    return sum(len(generate(t)) for t in templates)


class RecurringOrderSerializer(serializers.ModelSerializer):
    site = TenantRelatedField(model=Site, client_field="client", site_field="id")
    weekdays = serializers.ListField(child=serializers.IntegerField(min_value=0, max_value=6), allow_empty=False)
    skip_dates = serializers.ListField(child=serializers.DateField(), required=False)
    lines = serializers.ListField(child=serializers.DictField(), allow_empty=False)
    priority = serializers.ChoiceField(choices=Priority.choices, default=Priority.NORMAL)

    class Meta:
        model = RecurringOrder
        fields = ["id", "site", "weekdays", "start_date", "end_date", "skip_dates", "lines", "priority", "notes",
                  "active", "last_error", "version"]
        read_only_fields = ["active", "last_error", "version"]

    def validate_lines(self, value):
        OrderLineInputSerializer(data=value, many=True, context=self.context).is_valid(raise_exception=True)
        return value

    def validate(self, attrs):
        if attrs.get("end_date") and attrs["end_date"] < attrs["start_date"]:
            raise serializers.ValidationError({"end_date": ["must be on or after start_date"]})
        attrs["weekdays"] = sorted(set(attrs["weekdays"]))
        attrs["skip_dates"] = [d.isoformat() for d in attrs.get("skip_dates", [])]
        return attrs


class RecurringOrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = RecurringOrder.objects.select_related("site__client", "organization", "created_by")
    serializer_class = RecurringOrderSerializer
    client_field, site_field = "site__client", "site"
    WRITERS = {Role.ADMIN, Role.COORDINATOR, Role.HOTEL}
    action_roles = {"list": WRITERS, "retrieve": WRITERS, "create": WRITERS, "stop": WRITERS}

    def create(self, request):
        services.reject_forbidden_keys(request.data)
        template = RecurringOrder.objects.create(organization=self.actor.organization, created_by=request.user,
                                                 **self.body(RecurringOrderSerializer))
        audit.record("recurring_order.created", actor=self.actor, obj=template)
        orders = generate(template)
        body = self.get_serializer(template).data
        body["created_orders"] = [str(o.pk) for o in orders]
        return Response(body, status=201)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def stop(self, request, pk=None):
        """Stops new orders; those already created are cancelled one by one, under the cutoff rules."""
        template = lock_row(RecurringOrder, self.get_object().pk, expected_version=require_version(request))
        template.active = False
        template.bump_version()
        template.save()
        audit.record("recurring_order.stopped", actor=self.actor, obj=template)
        return Response(self.get_serializer(template).data)
