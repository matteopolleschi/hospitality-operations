"""Create a demo tenant: Daphne org, one user per role, a hotel with an active contract."""

import datetime as dt
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.access.models import Membership
from apps.access.roles import Role
from apps.catalog.models import SLA, Service, ServiceVariant
from apps.contracts.models import (
    Contract,
    ContractAttachment,
    ContractVersion,
    RateCardLine,
)
from apps.core.models import Document, Organization
from apps.crm.models import Client, Site

DEMO_PASSWORD = "demo-password-change-me"


class Command(BaseCommand):
    help = "Seed demo data for local development (never run in production)."

    def add_arguments(self, parser):
        parser.add_argument("--password", default=DEMO_PASSWORD, help="Password of new demo_* users")

    @transaction.atomic
    def handle(self, *args, **options):
        User = get_user_model()
        org, _ = Organization.objects.get_or_create(legal_name="Daphne Solutions S.r.l.")
        client, _ = Client.objects.get_or_create(organization=org, legal_name="Hotel Demo Roma S.p.A.",
                                                 defaults={"tax_id": "IT12345678901"})
        site, _ = Site.objects.get_or_create(organization=org, client=client, name="Hotel Demo Roma",
                                             defaults={"address": "Via Example 1, Roma"})
        for role in Role:
            user, created = User.objects.get_or_create(username=f"demo_{role.value}")
            if created:
                user.set_password(options["password"])
                user.is_staff = role == Role.ADMIN
                user.is_superuser = role == Role.ADMIN
                user.save()
            Membership.objects.get_or_create(user=user, organization=org, role=role,
                                             defaults={"client": client if role == Role.HOTEL else None})
        admin = User.objects.get(username="demo_admin")

        services = {}
        for code, name, minutes in [("ROOM_CHECKOUT", "Camera in partenza", 40),
                                    ("ROOM_STAYOVER", "Camera in fermata", 25),
                                    ("COMMON_AREAS_HOUR", "Aree comuni (ora)", 60)]:
            unit = Service.Unit.HOUR if code.endswith("HOUR") else Service.Unit.ROOM
            category = Service.Category.COMMON_AREAS if code.startswith("COMMON") else Service.Category.HOUSEKEEPING
            services[code], _ = Service.objects.get_or_create(
                organization=org, code=code,
                defaults={"name": name, "standard_minutes": minutes, "unit": unit, "category": category},
            )
            ServiceVariant.objects.get_or_create(organization=org, service=services[code], code="STANDARD")
            SLA.objects.get_or_create(organization=org, service=services[code], name=f"SLA {code}")

        contract, created = Contract.objects.get_or_create(organization=org, reference="CTR-DEMO-0001",
                                                           defaults={"client": client, "site": site})
        if created:
            cv = ContractVersion.objects.create(
                organization=org, contract=contract, number=1, status=ContractVersion.Status.ACTIVE,
                valid_from=timezone.localdate() - dt.timedelta(days=1), owner=admin, approved_by=admin,
                approved_at=timezone.now(), activated_at=timezone.now(), cutoff_hours=24,
                late_change_penalty_pct=Decimal("50"), minimum_charge=Decimal("1500"),
            )
            for code, amount in [("ROOM_CHECKOUT", "18.50"), ("ROOM_STAYOVER", "11.00"), ("COMMON_AREAS_HOUR", "24.00")]:
                RateCardLine.objects.create(organization=org, contract_version=cv, service=services[code],
                                            amount=Decimal(amount), vat_rule="TO_VALIDATE")
            doc = Document.objects.create(organization=org, storage_key=f"org/{org.pk}/demo/sla.pdf",
                                          filename="sla.pdf", classification=Document.Classification.CONFIDENTIAL)
            ContractAttachment.objects.create(organization=org, contract_version=cv, document=doc,
                                              kind=ContractAttachment.Kind.SLA)
        self._seed_workforce(org, site, admin)
        self._seed_commercial(org, client, site, services)
        self.stdout.write(self.style.SUCCESS(
            f"Demo data ready. Users demo_<role> / password '{options['password']}'. Organization id: {org.pk}"
        ))

    def _seed_workforce(self, org, site, admin):
        from apps.planning import scheduling
        from apps.planning.models import Shift
        from apps.workforce.models import (
            EmploymentContract,
            Qualification,
            Worker,
            WorkerCostVersion,
            WorkerQualification,
            WorkRuleSet,
        )

        User = get_user_model()
        ruleset, _ = WorkRuleSet.objects.get_or_create(
            organization=org, name="CCNL Turismo — DEMO (da validare con consulente)",
            defaults={"status": WorkRuleSet.Status.VALIDATED, "validated_by": User.objects.get(username="demo_hr"),
                      "validated_at": timezone.now(), "validation_reference": "DEMO ONLY - not a professional opinion",
                      "derogable_rules": ["MAX_DAILY_MINUTES"]},
        )
        safety, _ = Qualification.objects.get_or_create(organization=org, code="SAFETY_BASE",
                                                        defaults={"name": "Formazione sicurezza generale"})
        specs = [("demo_worker", "D001", "Giulia", "Bianchi", "intermittent"),
                 (None, "D002", "Luca", "Verdi", "permanent"), (None, "D003", "Sara", "Neri", "permanent"),
                 (None, "D004", "Marco", "Gallo", "permanent"), (None, "D005", "Elena", "Riva", "permanent"),
                 (None, "D006", "Paolo", "Conti", "permanent")]  # D006 has expired training
        workers = []
        for username, code, first, last, ctype in specs:
            worker, created = Worker.objects.get_or_create(
                organization=org, hr_code=code, defaults={"first_name": first, "last_name": last,
                                                          "user": User.objects.get(username=username) if username else None})
            if created:
                intermittent = ctype == "intermittent"
                EmploymentContract.objects.create(
                    organization=org, worker=worker, contract_type=ctype, employer_name=org.legal_name, ccnl="Turismo",
                    start_date=timezone.localdate() - dt.timedelta(days=90), ruleset=ruleset,
                    requires_worker_confirmation=intermittent, call_notice_required=intermittent,
                    availability_obligation=not intermittent)
                WorkerQualification.objects.create(organization=org, worker=worker, qualification=safety,
                                                   expires_on=timezone.localdate() + dt.timedelta(days=-5 if code == "D006" else 300))
                WorkerCostVersion.objects.create(organization=org, worker=worker, hourly_cost=Decimal("19.50"),
                                                 valid_from=timezone.localdate() - dt.timedelta(days=90), source_ref="DEMO")
            workers.append(worker)

        class Actor:  # seed runs as the demo coordinator
            user = User.objects.get(username="demo_coordinator")
            organization = org
            roles = frozenset({Role.COORDINATOR})

        tomorrow = timezone.localdate() + dt.timedelta(days=1)
        from apps.core.timeutils import local_datetime

        if not Shift.objects.filter(site=site, service_date=tomorrow).exists():
            for worker, (start, end) in zip(workers[:3], [("09:00", "13:00"), ("09:00", "15:00"), ("10:00", "16:00")], strict=True):
                shift = scheduling.create_shift(
                    Actor, site=site, starts_at=local_datetime(tomorrow, dt.time(*map(int, start.split(":"))), site.timezone),
                    ends_at=local_datetime(tomorrow, dt.time(*map(int, end.split(":"))), site.timezone))
                scheduling.assign_worker(Actor, shift, worker, context="seed")

    def _seed_commercial(self, org, client, site, services):
        """Orders for the next week, a lead, a sent quote, a checklist and a VAT rule."""
        from apps.crm.models import Lead, Quote, QuoteLine
        from apps.finance.models import TaxRule
        from apps.orders import services as order_services
        from apps.orders.models import ServiceOrder
        from apps.quality.models import ChecklistTemplate
        from apps.workforce.models import Qualification

        class Coordinator:
            user = get_user_model().objects.get(username="demo_coordinator")
            organization = org
            roles = frozenset({Role.COORDINATOR})

        for code in ("ROOM_CHECKOUT", "ROOM_STAYOVER"):
            services[code].required_qualifications.add(Qualification.objects.get(organization=org, code="SAFETY_BASE"))
        today = timezone.localdate()
        for n in range(2, 9):
            day = today + dt.timedelta(days=n)
            reference = f"DEMO-{day:%Y%m%d}"
            if ServiceOrder.objects.filter(site=site, external_reference=reference).exists():
                continue
            lines = [{"service": services["ROOM_CHECKOUT"], "variant": "STANDARD", "quantity": Decimal(12 + n),
                      "window_start": dt.time(9), "window_end": dt.time(15)},
                     {"service": services["ROOM_STAYOVER"], "variant": "STANDARD", "quantity": Decimal(20 - n),
                      "window_start": dt.time(9), "window_end": dt.time(16)}]
            order = order_services.create_order(Coordinator, site=site, service_date=day, lines=lines,
                                                external_reference=reference)
            if n <= 5:
                order_services.accept_order(Coordinator, order, expected_version=order.version)
        Lead.objects.get_or_create(organization=org, company_name="Hotel Laguna Venezia",
                                   defaults={"stage": Lead.Stage.CONTACTED, "source": "demo"})
        quote, created = Quote.objects.get_or_create(
            organization=org, client=client, site=site, notes="DEMO",
            defaults={"status": Quote.Status.SENT, "sent_at": timezone.now(), "valid_until": today + dt.timedelta(days=30)})
        if created:
            QuoteLine.objects.create(organization=org, quote=quote, service=services["COMMON_AREAS_HOUR"],
                                     expected_qty=40, unit_price=Decimal("23.00"), estimated_unit_cost=Decimal("17.50"),
                                     standard_minutes=60)
        ChecklistTemplate.objects.get_or_create(
            organization=org, code="CHECKOUT", number=1,
            defaults={"name": "Camera in partenza", "service": services["ROOM_CHECKOUT"], "items": [
                {"key": key, "label": label, "required": True} for key, label in [
                    ("bed", "Letto rifatto"), ("bath", "Bagno pulito"), ("floor", "Pavimento"), ("amenities", "Linea cortesia")]]})
        # Left unvalidated on purpose: only the fiscal advisor can confirm VAT (§14).
        TaxRule.objects.get_or_create(organization=org, code="TO_VALIDATE",
                                      defaults={"description": "DEMO - da validare", "rate": Decimal("22")})
