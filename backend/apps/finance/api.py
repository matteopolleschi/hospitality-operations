import datetime as dt
import hashlib
import hmac
import json
import time
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.api import TenantRelatedField, TenantViewSet
from apps.access.roles import Role
from apps.contracts.models import Contract
from apps.core import audit
from apps.core.db import lock_row
from apps.core.errors import DomainError, ErrorCode
from apps.core.idempotency import idempotent
from apps.core.schema import OpenApiTypes, extend_schema
from apps.core.versioning import require_version
from apps.crm.models import Client, Site
from apps.orders.models import ServiceOrder

from . import billing, costing, payroll, reports
from .models import (
    CashItem,
    CostEntry,
    Invoice,
    InvoiceLine,
    Payment,
    PaymentAllocation,
    PayrollBatch,
    PayrollRuleSet,
    ProviderWebhookEvent,
    TaxRule,
)
from .providers import Result

FIN = {Role.ADMIN, Role.FINANCE}
HR = {Role.HR}
CONSULTANT = {Role.PAYROLL_CONSULTANT}
CENT = Decimal("0.01")


class ReferenceInput(serializers.Serializer):
    validation_reference = serializers.CharField(max_length=255)


def _validated(row, user, reference):
    if row.validated_at:
        raise DomainError(ErrorCode.INVALID_TRANSITION, "Already validated.", status_code=409)
    row.validated_at, row.validated_by, row.validation_reference = timezone.now(), user, reference


# -------------------------------------------------------------------- costing


class CostEntrySerializer(serializers.ModelSerializer):
    site = TenantRelatedField(model=Site)
    order = TenantRelatedField(model=ServiceOrder, required=False, allow_null=True)
    type = serializers.ChoiceField(choices=["material", "travel", "lodging", "rework"])
    quantity = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=CENT)
    rate_snapshot = serializers.DecimalField(max_digits=12, decimal_places=4)

    class Meta:
        model = CostEntry
        fields = ["id", "type", "site", "order", "service_date", "quantity", "rate_snapshot", "amount", "currency", "note",
                  "source_key"]
        read_only_fields = ["amount", "currency", "source_key"]

    def to_representation(self, obj):
        return {**super().to_representation(obj), "type": obj.type}

    def validate(self, attrs):
        if attrs.get("order") and attrs["order"].site_id != attrs["site"].pk:
            raise serializers.ValidationError({"order": ["belongs to another site"]})
        return attrs


class FixedInput(serializers.Serializer):
    period_start = serializers.DateField()
    period_end = serializers.DateField()
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=CENT)
    driver = serializers.ChoiceField(choices=["revenue", "minutes"])


class CostViewSet(mixins.ListModelMixin, TenantViewSet):
    queryset = CostEntry.objects.all()
    serializer_class = CostEntrySerializer
    action_roles = {"list": FIN, "create": FIN, "allocate_fixed": FIN, "sync_labour": FIN}

    @idempotent("cost.create")
    def create(self, request):
        data = self.body(CostEntrySerializer)
        entry = CostEntry.objects.create(organization=self.actor.organization, source_key=f"manual:{uuid.uuid4()}",
                                         amount=costing.q2(data["quantity"] * data["rate_snapshot"]), **data)
        audit.record("cost.recorded", actor=self.actor, obj=entry, data={"type": entry.type, "amount": str(entry.amount)})
        return Response(self.get_serializer(entry).data, status=201)

    @action(detail=False, methods=["post"], url_path="allocate-fixed")
    def allocate_fixed(self, request):
        entries = costing.allocate_fixed(self.actor, **self.body(FixedInput))
        audit.record("cost.fixed_allocated", actor=self.actor, object_type="finance.CostEntry", data={"sites": len(entries)})
        return Response(self.get_serializer(entries, many=True).data, status=201)

    @action(detail=False, methods=["post"], url_path="sync-labour")
    def sync_labour(self, request):
        """Cost approved hours that had no hourly cost when they were approved."""
        from apps.attendance.models import Timesheet

        rows = Timesheet.objects.filter(organization=self.actor.organization, status="approved", costs__isnull=True)
        return Response({"costed": sum(costing.sync_labour_cost(t) for t in rows)})


# -------------------------------------------------------------------- payroll


class PayrollRuleSetSerializer(serializers.ModelSerializer):
    codes = serializers.DictField(child=serializers.CharField(max_length=32))
    holidays = serializers.ListField(child=serializers.DateField(), required=False)

    class Meta:
        model = PayrollRuleSet
        fields = ["id", "name", "daily_overtime_after", "night_start", "night_end", "sunday_is_holiday", "holidays",
                  "codes", "validated_at", "validation_reference"]
        read_only_fields = ["validated_at", "validation_reference"]

    def validate_codes(self, value):
        if set(value) - set(PayrollRuleSet.KINDS):
            raise serializers.ValidationError(f"allowed: {', '.join(PayrollRuleSet.KINDS)}")
        return value

    def validate_holidays(self, value):
        return [d.isoformat() for d in value]


class PayrollRuleSetViewSet(mixins.ListModelMixin, TenantViewSet):
    queryset = PayrollRuleSet.objects.all()
    serializer_class = PayrollRuleSetSerializer
    action_roles = {"list": HR, "create": HR, "validate": HR}

    def create(self, request):
        row = PayrollRuleSet.objects.create(organization=self.actor.organization, **self.body(PayrollRuleSetSerializer))
        audit.record("payroll.ruleset_created", actor=self.actor, obj=row)
        return Response(self.get_serializer(row).data, status=201)

    @action(detail=True, methods=["post"])
    def validate(self, request, pk=None):
        reference = self.body(ReferenceInput)["validation_reference"]
        with transaction.atomic():
            row = lock_row(PayrollRuleSet, self.get_object().pk)
            _validated(row, request.user, reference)
            row.save()
        audit.record("payroll.ruleset_validated", actor=self.actor, obj=row, reason=reference)
        return Response(self.get_serializer(row).data)


class PayrollBatchSerializer(serializers.ModelSerializer):
    line_count = serializers.IntegerField(source="lines.count", read_only=True)

    class Meta:
        model = PayrollBatch
        fields = ["id", "period_start", "period_end", "number", "ruleset", "status", "export_hash", "external_ref",
                  "line_count", "version", "created_at"]


class PayrollInput(serializers.Serializer):
    period_start = serializers.DateField()
    period_end = serializers.DateField()
    ruleset = TenantRelatedField(model=PayrollRuleSet)


class AckInput(serializers.Serializer):
    external_ref = serializers.CharField(max_length=128)


class PayrollBatchViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = PayrollBatch.objects.exclude(status=PayrollBatch.Status.BUILDING)
    serializer_class = PayrollBatchSerializer
    action_roles = {"list": HR | CONSULTANT, "retrieve": HR | CONSULTANT, "create": HR, "approve": HR,
                    "export": HR | CONSULTANT, "acknowledge": HR | CONSULTANT}

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return self.queryset.none()
        qs = self.queryset.filter(organization=self.actor.organization)
        if not self.actor.has(Role.HR):  # the consultant only sees approved exports (§2)
            qs = qs.filter(status__in=["approved", "acknowledged"])
        return qs

    @idempotent("payroll.generate")
    def create(self, request):
        return Response(self.get_serializer(payroll.generate(self.actor, **self.body(PayrollInput))).data, status=201)

    def _advance(self, request, target, **kw):
        batch = payroll.advance(self.actor, self.get_object(), expected_version=require_version(request), target=target, **kw)
        return Response(self.get_serializer(batch).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        return self._advance(request, PayrollBatch.Status.APPROVED)

    @action(detail=True, methods=["post"])
    def acknowledge(self, request, pk=None):
        return self._advance(request, PayrollBatch.Status.ACKNOWLEDGED, **self.body(AckInput))

    @extend_schema(responses=OpenApiTypes.BINARY)
    @action(detail=True, methods=["get"])
    def export(self, request, pk=None):
        batch = self.get_object()
        content = payroll.render_csv(batch)
        if hashlib.sha256(content.encode()).hexdigest() != batch.export_hash:
            raise DomainError("EXPORT_CHANGED", "The export no longer matches its recorded hash.", status_code=409)
        audit.record("payroll.downloaded", actor=self.actor, obj=batch)
        response = HttpResponse(content, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="presenze_{batch.period_start}_{batch.period_end}_v{batch.number}.csv"')
        response["Cache-Control"] = "private, no-store"
        return response


# -------------------------------------------------------------------- billing


class TaxRuleSerializer(serializers.ModelSerializer):
    rate = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100"))

    class Meta:
        model = TaxRule
        fields = ["id", "code", "purpose", "description", "rate", "nature", "validated_at", "validation_reference"]
        read_only_fields = ["validated_at", "validation_reference"]

    def validate(self, attrs):
        if not attrs["rate"] and not attrs.get("nature"):
            raise serializers.ValidationError({"nature": ["required when the rate is 0"]})
        org = self.context["actor"].organization
        if TaxRule.objects.filter(organization=org, code=attrs["code"]).exists():
            raise serializers.ValidationError({"code": ["already exists"]})
        return attrs


class TaxRuleViewSet(mixins.ListModelMixin, TenantViewSet):
    queryset = TaxRule.objects.all()
    serializer_class = TaxRuleSerializer
    action_roles = {"list": FIN, "create": FIN, "validate": FIN}

    def create(self, request):
        row = TaxRule.objects.create(organization=self.actor.organization, **self.body(TaxRuleSerializer))
        audit.record("tax_rule.created", actor=self.actor, obj=row)
        return Response(self.get_serializer(row).data, status=201)

    @action(detail=True, methods=["post"])
    def validate(self, request, pk=None):
        reference = self.body(ReferenceInput)["validation_reference"]
        row = self.get_object()
        _validated(row, request.user, reference)
        row.save()
        audit.record("tax_rule.validated", actor=self.actor, obj=row, reason=reference)
        return Response(self.get_serializer(row).data)


class InvoiceLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceLine
        fields = ["id", "kind", "description", "order_line", "quantity", "unit_price", "net", "tax_code", "tax_rate", "tax_nature"]


class InvoiceSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source="client.legal_name", read_only=True)
    lines = InvoiceLineSerializer(many=True, read_only=True)
    balance = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = ["id", "kind", "client", "client_name", "contract", "original", "period_start", "period_end", "status",
                  "payment_status", "net", "tax", "total", "balance", "currency", "issue_date", "due_date",
                  "fiscal_number", "external_id", "provider", "provider_message", "reason", "lines", "version", "created_at"]

    def get_balance(self, obj) -> str | None:
        return str(billing.balance(obj)) if obj.kind == "invoice" and obj.status in Invoice.ISSUED else None

    def to_representation(self, obj):
        data = super().to_representation(obj)
        if self.context["actor"].is_hotel:
            for field in ("external_id", "provider", "provider_message"):
                data.pop(field)
        return data


class BillingInput(serializers.Serializer):
    contract = TenantRelatedField(model=Contract)
    period_start = serializers.DateField()
    period_end = serializers.DateField()
    include_minimum = serializers.BooleanField(default=False)


class BillingBatchViewSet(TenantViewSet):
    queryset = Invoice.objects.none()
    serializer_class = InvoiceSerializer
    action_roles = {"create": FIN}

    @idempotent("billing.batch")
    def create(self, request):
        return Response(self.get_serializer(billing.create_batch(self.actor, **self.body(BillingInput))).data, status=201)


class ReasonInput(serializers.Serializer):
    reason = serializers.CharField(max_length=2000)


class CreditRow(serializers.Serializer):
    line_id = serializers.UUIDField()
    quantity = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=CENT)


class CreditInput(ReasonInput):
    lines = CreditRow(many=True, allow_empty=False)
    release_for_rebilling = serializers.BooleanField(default=False)


class OutcomeInput(serializers.Serializer):
    status = serializers.ChoiceField(choices=["accepted", "rejected"])
    external_id = serializers.CharField(required=False, allow_blank=True, default="", max_length=128)
    fiscal_number = serializers.CharField(required=False, allow_blank=True, default="", max_length=64)
    message = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)


class InvoiceViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = Invoice.objects.exclude(status="building").select_related("client").prefetch_related("lines")
    serializer_class = InvoiceSerializer
    client_field = "client"
    action_roles = {k: FIN for k in ("approve", "discard", "submit", "reconcile", "outcome", "sent", "retry", "credit_notes")} | {
        "list": FIN | {Role.HOTEL}, "retrieve": FIN | {Role.HOTEL}}

    def get_queryset(self):
        qs = super().get_queryset()
        if not getattr(self, "swagger_fake_view", False) and self.actor.is_hotel:
            if self.actor.hotel_site_ids:
                qs = qs.filter(contract__site__in=self.actor.hotel_site_ids)
            qs = qs.filter(status__in=Invoice.ISSUED)
        for param in ("status", "payment_status", "client"):
            if self.request.query_params.get(param):
                qs = qs.filter(**{param: self.request.query_params[param]})
        return qs

    def _out(self, invoice, status=200):
        return Response(self.get_serializer(Invoice.objects.get(pk=invoice.pk)).data, status=status)

    def _run(self, request, fn, **kw):
        return self._out(fn(self.actor, self.get_object(), expected_version=require_version(request), **kw))

    @action(detail=True, methods=["post"])
    @idempotent("invoice.approve")
    def approve(self, request, pk=None):
        return self._run(request, billing.approve)

    @action(detail=True, methods=["post"])
    def discard(self, request, pk=None):
        return self._run(request, billing.discard, **self.body(ReasonInput))

    # Not wrapped in @idempotent: the invoice state itself prevents a second
    # submission, and it must be saved before the provider is called.
    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        return self._run(request, billing.submit)

    @action(detail=True, methods=["post"])
    def reconcile(self, request, pk=None):
        return self._out(billing.reconcile(self.actor, self.get_object()))

    @action(detail=True, methods=["post"])
    def outcome(self, request, pk=None):
        """Manual provider: record what the fiscal system answered."""
        invoice = self.get_object()
        if invoice.provider != "manual" or invoice.status != Invoice.Status.SUBMITTED:
            raise DomainError(ErrorCode.INVALID_TRANSITION, "Only for documents submitted manually.", status_code=409)
        data = self.body(OutcomeInput)
        data["external_id"] = data["external_id"] or data["fiscal_number"]
        return self._out(billing.apply_result(self.actor, invoice, Result(**data)))

    @action(detail=True, methods=["post"])
    def sent(self, request, pk=None):
        return self._run(request, billing.mark_sent)

    @action(detail=True, methods=["post"])
    def retry(self, request, pk=None):
        return self._run(request, billing.resume_rejected)

    @action(detail=True, methods=["post"], url_path="credit-notes")
    @idempotent("invoice.credit")
    def credit_notes(self, request, pk=None):
        return self._out(billing.create_credit_note(self.actor, self.get_object(), **self.body(CreditInput)), 201)


class WebhookView(APIView):
    """Signed provider callback. ``X-Signature`` = HMAC-SHA256(secret, "<timestamp>.<body>")."""

    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(request=OpenApiTypes.OBJECT, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        secret = settings.INVOICING_WEBHOOK_SECRET
        if not secret:
            raise DomainError(ErrorCode.NOT_FOUND, "Not found.", status_code=404)
        stamp, raw = request.headers.get("X-Timestamp", ""), request.body
        expected = hmac.new(secret.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
        fresh = stamp.isdigit() and abs(time.time() - int(stamp)) <= 300
        if not fresh or not hmac.compare_digest(expected.encode(), request.headers.get("X-Signature", "").encode()):
            raise DomainError(ErrorCode.FORBIDDEN, "Invalid signature.", status_code=403)
        try:
            body = json.loads(raw)
            event_id, key = str(body["event_id"])[:128], str(body["submission_key"])
            result = Result(body["status"], str(body.get("external_id", "")), str(body.get("fiscal_number", "")),
                            str(body.get("message", ""))[:2000])
            invoice = Invoice.objects.filter(submission_key=key).first()
        except (ValueError, KeyError, TypeError, DjangoValidationError) as exc:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Malformed event.") from exc
        if invoice is None or result.status not in ("accepted", "rejected"):
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Unknown document or status.")
        if ProviderWebhookEvent.objects.filter(pk=event_id).exists():
            return Response({"status": "duplicate"})
        from apps.access.actor import Actor

        billing.apply_result(Actor(user=None, organization=invoice.organization, roles=frozenset({"provider"})), invoice, result)
        try:
            with transaction.atomic():
                ProviderWebhookEvent.objects.create(event_id=event_id)
        except IntegrityError:
            pass
        return Response({"status": "ok"})


# ------------------------------------------------------------------- payments


class PaymentAllocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentAllocation
        fields = ["invoice", "amount"]


class PaymentSerializer(serializers.ModelSerializer):
    allocations = PaymentAllocationSerializer(many=True, read_only=True)

    class Meta:
        model = Payment
        fields = ["id", "client", "bank_ref", "amount", "date", "description", "allocations"]


class PaymentRow(serializers.Serializer):
    bank_ref = serializers.CharField(max_length=128)
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=CENT)
    date = serializers.DateField()
    client = TenantRelatedField(model=Client, required=False, allow_null=True)
    description = serializers.CharField(required=False, allow_blank=True, default="", max_length=500)


class PaymentImport(serializers.Serializer):
    movements = PaymentRow(many=True, allow_empty=False, max_length=1000)


class AllocateInput(serializers.Serializer):
    invoice = TenantRelatedField(model=Invoice)
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=CENT)


class PaymentViewSet(mixins.ListModelMixin, TenantViewSet):
    queryset = Payment.objects.prefetch_related("allocations")
    serializer_class = PaymentSerializer
    action_roles = {"list": FIN, "import_movements": FIN, "allocate": FIN}

    @action(detail=False, methods=["post"], url_path="import")
    @idempotent("payments.import")
    def import_movements(self, request):
        return Response(billing.import_payments(self.actor, self.body(PaymentImport)["movements"]), status=201)

    @action(detail=True, methods=["post"])
    @idempotent("payment.allocate")
    def allocate(self, request, pk=None):
        payment = self.get_object()
        billing.allocate_payment(self.actor, payment, **self.body(AllocateInput))
        return Response(self.get_serializer(Payment.objects.get(pk=payment.pk)).data, status=201)


class CashItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = CashItem
        fields = ["id", "kind", "due_date", "amount", "description"]


class CashItemViewSet(mixins.ListModelMixin, mixins.DestroyModelMixin, TenantViewSet):
    queryset = CashItem.objects.all()
    serializer_class = CashItemSerializer
    action_roles = {"list": FIN, "create": FIN, "destroy": FIN}

    def create(self, request):
        item = CashItem.objects.create(organization=self.actor.organization, **self.body(CashItemSerializer))
        audit.record("cash_item.created", actor=self.actor, obj=item)
        return Response(self.get_serializer(item).data, status=201)

    def perform_destroy(self, instance):
        audit.record("cash_item.deleted", actor=self.actor, obj=instance, data={"amount": str(instance.amount)})
        instance.delete()


# -------------------------------------------------------------------- reports


class PeriodQuery(serializers.Serializer):
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    site = TenantRelatedField(model=Site, required=False)
    credit_loss_pct = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0"),
                                               max_value=Decimal("100"), default=Decimal("0"))


class CashQuery(serializers.Serializer):
    opening_cash = serializers.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    payroll_day = serializers.IntegerField(min_value=1, max_value=28, default=10)
    contributions_pct = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0"),
                                                 max_value=Decimal("100"), default=Decimal("30"))
    vat_day = serializers.IntegerField(min_value=1, max_value=28, default=16)


@extend_schema(responses=OpenApiTypes.OBJECT)
class ReportViewSet(TenantViewSet):
    queryset = Invoice.objects.none()
    serializer_class = PeriodQuery
    action_roles = {"site_profitability": FIN, "cash_forecast": FIN, "aging": FIN,
                    "dashboard": FIN | {Role.COORDINATOR, Role.TEAM_LEAD, Role.SALES, Role.HR}}

    def _query(self, cls):
        s = cls(data=self.request.query_params, context=self.get_serializer_context())
        s.is_valid(raise_exception=True)
        return dict(s.validated_data)

    @action(detail=False, methods=["get"], url_path="site-profitability")
    def site_profitability(self, request):
        q, today = self._query(PeriodQuery), timezone.localdate()
        start, end = q.get("date_from", today.replace(day=1)), q.get("date_to", today)
        if end < start or end - start > dt.timedelta(days=731):
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Choose a period of at most two years.", fields={"date_to": ["invalid"]})
        return Response(reports.site_profitability(self.actor.organization, start=start, end=end, site=q.get("site"),
                                                   credit_loss_pct=q["credit_loss_pct"]))

    @action(detail=False, methods=["get"], url_path="cash-forecast")
    def cash_forecast(self, request):
        return Response(reports.cash_forecast(self.actor.organization, **self._query(CashQuery)))

    @action(detail=False, methods=["get"])
    def aging(self, request):
        return Response(reports.aging(self.actor.organization))

    @action(detail=False, methods=["get"])
    def dashboard(self, request):
        return Response(reports.dashboard(self.actor.organization))
