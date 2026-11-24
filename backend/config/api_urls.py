from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.access.views import me
from apps.catalog.views import ServiceViewSet
from apps.contracts.views import (
    ContractVersionViewSet,
    ContractViewSet,
    RateCardLineViewSet,
)
from apps.core.views import AuditEventViewSet, DocumentViewSet
from apps.crm.views import ClientViewSet, LeadViewSet, QuoteViewSet, SiteViewSet
from apps.orders.views import ChangeRequestViewSet, ServiceOrderViewSet
from apps.planning.views import CapacityEstimateViewSet

router = DefaultRouter(trailing_slash=False)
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
router.register("documents", DocumentViewSet, basename="document")
router.register("audit-events", AuditEventViewSet, basename="audit-event")

urlpatterns = [path("me", me, name="me"), *router.urls]
