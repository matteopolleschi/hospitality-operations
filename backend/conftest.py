import datetime as dt
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.access.models import Membership
from apps.access.roles import Role
from apps.catalog.models import Service, ServiceVariant
from apps.contracts.models import (
    Contract,
    ContractAttachment,
    ContractVersion,
    RateCardLine,
)
from apps.core.models import Document, Organization
from apps.crm.models import Client, Site

User = get_user_model()


class World:
    """Small fixture graph: Daphne org with two hotel clients, each with an active contract."""

    def __init__(self):
        self.org = Organization.objects.create(legal_name="Daphne Solutions S.r.l.", tax_id="IT00000000001")
        self.users = {}
        for role in [Role.ADMIN, Role.SALES, Role.COORDINATOR, Role.FINANCE, Role.HR, Role.WORKER]:
            self.user(role.value, role)

        self.checkout = Service.objects.create(organization=self.org, code="ROOM_CHECKOUT", name="Camera checkout",
                                               standard_minutes=40)
        self.stayover = Service.objects.create(organization=self.org, code="ROOM_STAYOVER", name="Camera fermata",
                                               standard_minutes=25)
        for s in (self.checkout, self.stayover):
            ServiceVariant.objects.create(organization=self.org, service=s, code="STANDARD", name="Standard")
        ServiceVariant.objects.create(organization=self.org, service=self.checkout, code="SUITE", standard_minutes=70)

        self.client_a, self.site_a, self.cv_a = self.hotel("Hotel Aurora S.p.A.", "IT11111111111", "Aurora Roma")
        self.client_b, self.site_b, self.cv_b = self.hotel("Hotel Borgo S.r.l.", "IT22222222222", "Borgo Firenze")
        self.hotel_a = self.user("hotel_a", Role.HOTEL, client=self.client_a)
        self.hotel_b = self.user("hotel_b", Role.HOTEL, client=self.client_b)

    def user(self, username, role, client=None, org=None):
        user = User.objects.create_user(username=username, password="x" * 16)
        Membership.objects.create(user=user, organization=org or self.org, role=role, client=client)
        self.users[username] = user
        return user

    def hotel(self, name, tax_id, site_name, *, cutoff_hours=24, penalty=Decimal("50")):
        client = Client.objects.create(organization=self.org, legal_name=name, tax_id=tax_id)
        site = Site.objects.create(organization=self.org, client=client, name=site_name)
        contract = Contract.objects.create(organization=self.org, client=client, site=site, reference=f"CTR-{tax_id}")
        cv = ContractVersion.objects.create(
            organization=self.org, contract=contract, number=1, status=ContractVersion.Status.ACTIVE,
            valid_from=timezone.localdate() - dt.timedelta(days=30), owner=self.users["admin"],
            cutoff_hours=cutoff_hours, late_change_penalty_pct=penalty,
        )
        RateCardLine.objects.create(organization=self.org, contract_version=cv, service=self.checkout, variant="",
                                    amount=Decimal("18.50"), vat_rule="IVA22")
        RateCardLine.objects.create(organization=self.org, contract_version=cv, service=self.stayover, variant="",
                                    amount=Decimal("11.00"), vat_rule="IVA22")
        doc = Document.objects.create(organization=self.org, storage_key=f"k/{tax_id}", filename="sla.pdf")
        ContractAttachment.objects.create(organization=self.org, contract_version=cv, document=doc,
                                          kind=ContractAttachment.Kind.SLA)
        return client, site, cv

    def api(self, username) -> APIClient:
        client = APIClient()
        client.force_authenticate(self.users[username])
        return client


@pytest.fixture(autouse=True)
def _memory_document_storage(settings):
    settings.STORAGES = {**settings.STORAGES, "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}}
    settings.DOCUMENT_STORAGE = "memory"


@pytest.fixture
def world(db):
    return World()


@pytest.fixture
def future_date():
    return timezone.localdate() + dt.timedelta(days=30)


def order_payload(site, service_date, **extra):
    payload = {
        "site_id": str(site.pk),
        "service_date": service_date.isoformat(),
        "lines": [
            {"service_code": "ROOM_CHECKOUT", "quantity": 20, "window_start": "09:00", "window_end": "14:00",
             "variant": "STANDARD"},
        ],
        "external_reference": f"HOTEL-{service_date:%Y%m%d}",
    }
    payload.update(extra)
    return payload
