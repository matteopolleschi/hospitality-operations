from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.access.auth_views import (
    CsrfView,
    LoginView,
    LogoutView,
    MfaSetupView,
    MfaVerifyView,
    SessionView,
)
from apps.access.users_api import UserViewSet
from apps.access.views import me
from apps.attendance.api import (
    AttendanceEventViewSet,
    CheckinCodeViewSet,
    TimesheetViewSet,
)
from apps.catalog.views import ServiceViewSet
from apps.contracts.views import (
    ContractVersionViewSet,
    ContractViewSet,
    RateCardLineViewSet,
)
from apps.core.views import AuditEventViewSet, DocumentViewSet
from apps.crm.views import ClientViewSet, LeadViewSet, QuoteViewSet, SiteViewSet
from apps.finance.api import (
    BillingBatchViewSet,
    CashItemViewSet,
    CostViewSet,
    InvoiceViewSet,
    PaymentViewSet,
    PayrollBatchViewSet,
    PayrollRuleSetViewSet,
    ReportViewSet,
    TaxRuleViewSet,
    WebhookView,
)
from apps.notifications.api import NotificationViewSet
from apps.orders.recurring import RecurringOrderViewSet
from apps.orders.views import ChangeRequestViewSet, ServiceOrderViewSet
from apps.planning.api import (
    AssignmentViewSet,
    MeViewSet,
    PlanningRunViewSet,
    ReplacementTaskViewSet,
    ShiftViewSet,
)
from apps.planning.views import CapacityEstimateViewSet
from apps.quality.api import (
    ChecklistTemplateViewSet,
    DeliveryViewSet,
    DisputeViewSet,
    IncidentViewSet,
    OrderLineViewSet,
    WorkUnitViewSet,
)
from apps.workforce.views import (
    AbsenceViewSet,
    AvailabilityViewSet,
    EmploymentContractViewSet,
    QualificationViewSet,
    RuleCheckViewSet,
    RuleDerogationViewSet,
    SiteTravelTimeViewSet,
    WorkerCostVersionViewSet,
    WorkerViewSet,
    WorkRuleSetViewSet,
)

router = DefaultRouter(trailing_slash=False)
for prefix, viewset in {
    "recurring-orders": RecurringOrderViewSet,
    "attendance/events": AttendanceEventViewSet,
    "attendance/site-codes": CheckinCodeViewSet,
    "timesheets": TimesheetViewSet,
    "checklists": ChecklistTemplateViewSet,
    "work-units": WorkUnitViewSet,
    "deliveries": DeliveryViewSet,
    "order-lines": OrderLineViewSet,
    "disputes": DisputeViewSet,
    "incidents": IncidentViewSet,
    "costs": CostViewSet,
    "payroll-rulesets": PayrollRuleSetViewSet,
    "payroll-batches": PayrollBatchViewSet,
    "tax-rules": TaxRuleViewSet,
    "billing-batches": BillingBatchViewSet,
    "invoices": InvoiceViewSet,
    "payments": PaymentViewSet,
    "cash-items": CashItemViewSet,
    "reports": ReportViewSet,
    "notifications": NotificationViewSet,
    "site-travel-times": SiteTravelTimeViewSet,
}.items():
    router.register(prefix, viewset, basename=prefix.replace("/", "-"))
router.register("clients", ClientViewSet, basename="client")
router.register("sites", SiteViewSet, basename="site")
router.register("leads", LeadViewSet, basename="lead")
router.register("quotes", QuoteViewSet, basename="quote")
router.register("services", ServiceViewSet, basename="service")
router.register("contracts", ContractViewSet, basename="contract")
router.register("contract-versions", ContractVersionViewSet, basename="contract-version")
router.register("rate-lines", RateCardLineViewSet, basename="rate-line")
router.register("orders", ServiceOrderViewSet, basename="order")
router.register("change-requests", ChangeRequestViewSet, basename="change-request")
router.register("planning/capacity-estimates", CapacityEstimateViewSet, basename="capacity-estimate")
router.register("planning/runs", PlanningRunViewSet, basename="planning-run")
router.register("shifts", ShiftViewSet, basename="shift")
router.register("assignments", AssignmentViewSet, basename="assignment")
router.register("replacement-tasks", ReplacementTaskViewSet, basename="replacement-task")
router.register("workers", WorkerViewSet, basename="worker")
router.register("qualifications", QualificationViewSet, basename="qualification")
router.register("employment-contracts", EmploymentContractViewSet, basename="employment-contract")
router.register("worker-costs", WorkerCostVersionViewSet, basename="worker-cost")
router.register("work-rulesets", WorkRuleSetViewSet, basename="work-ruleset")
router.register("rule-derogations", RuleDerogationViewSet, basename="rule-derogation")
router.register("availabilities", AvailabilityViewSet, basename="availability")
router.register("absences", AbsenceViewSet, basename="absence")
router.register("rule-checks", RuleCheckViewSet, basename="rule-check")
router.register("me", MeViewSet, basename="me-worker")
router.register("users", UserViewSet, basename="user")
router.register("documents", DocumentViewSet, basename="document")
router.register("audit-events", AuditEventViewSet, basename="audit-event")

urlpatterns = [
    path("me", me, name="me"),
    path("auth/csrf", CsrfView.as_view(), name="auth-csrf"),
    path("auth/login", LoginView.as_view(), name="auth-login"),
    path("auth/logout", LogoutView.as_view(), name="auth-logout"),
    path("auth/session", SessionView.as_view(), name="auth-session"),
    path("auth/mfa/setup", MfaSetupView.as_view(), name="mfa-setup"),
    path("auth/mfa/verify", MfaVerifyView.as_view(), name="mfa-verify"),
    path("integrations/invoicing/webhook", WebhookView.as_view(), name="invoicing-webhook"),
    *router.urls,
]
