import datetime as dt
from collections import defaultdict

from django.db import transaction
from django.utils import timezone

from apps.core import audit, outbox
from apps.core.db import claim, lock_row
from apps.core.errors import DomainError, ErrorCode
from apps.core.state import StateMachine

from .models import Contract, ContractAttachment, ContractVersion, RateCardLine

S = ContractVersion.Status
VERSION_MACHINE = StateMachine(
    "contract_version",
    {
        S.DRAFT: {S.APPROVED},
        S.APPROVED: {S.ACTIVE, S.DRAFT},
        S.ACTIVE: {S.SUSPENDED, S.ENDED},
        S.SUSPENDED: {S.ACTIVE, S.ENDED},
    },
)

_MIN = dt.date.min
_MAX = dt.date.max


def _overlaps(a_from, a_to, b_from, b_to) -> bool:
    return (a_from or _MIN) <= (b_to or _MAX) and (b_from or _MIN) <= (a_to or _MAX)


def ensure_editable(version: ContractVersion):
    if version.status not in ContractVersion.EDITABLE:
        raise DomainError(
            ErrorCode.CONTRACT_IMMUTABLE,
            f"Contract version is {version.status}; changes require an amendment.",
            status_code=409,
        )


# ----------------------------------------------------------------- rate lines


def find_rate_overlaps(version: ContractVersion, candidate: RateCardLine | None = None) -> list[tuple]:
    lines = list(version.rate_lines.select_related("service"))
    if candidate is not None:
        lines = [l for l in lines if l.pk != candidate.pk] + [candidate]
    groups = defaultdict(list)
    for line in lines:
        line.contract_version = version
        groups[(line.service_id, line.variant)].append(line)
    conflicts = []
    for group in groups.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if _overlaps(*a.effective_range(), *b.effective_range()):
                    conflicts.append((a, b))
    return conflicts


def _check_line_within_version(version, line):
    lf, lt = (line.valid_from or version.valid_from, line.valid_to or version.valid_to)
    if version.valid_from and lf and lf < version.valid_from or version.valid_to and lt and lt > version.valid_to:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Rate validity must fall within the contract version.",
                          fields={"valid_from": ["outside contract validity"]})


@transaction.atomic
def save_rate_line(actor, version: ContractVersion, line: RateCardLine) -> RateCardLine:
    version = lock_row(ContractVersion, version.pk)  # serialises concurrent edits
    ensure_editable(version)
    line.contract_version = version
    line.organization_id = version.organization_id
    _check_line_within_version(version, line)
    conflicts = find_rate_overlaps(version, line)
    if conflicts:
        raise DomainError(
            ErrorCode.RATE_OVERLAP,
            "Another rate for the same service/variant overlaps this validity period.",
            fields={"valid_from": ["overlapping rate"], "conflicts_with": [str(b.pk if a is line else a.pk) for a, b in conflicts]},
            status_code=409,
        )
    created = line._state.adding
    claim(version)
    line.save()
    version.bump_version()
    version.save(update_fields=["version", "updated_at"])
    audit.record("contract.rate_line_saved" if not created else "contract.rate_line_added", actor=actor, obj=version,
                 data={"rate_line_id": str(line.pk), "service": line.service.code, "variant": line.variant,
                       "amount": str(line.amount)})
    return line


@transaction.atomic
def delete_rate_line(actor, line: RateCardLine) -> None:
    version = lock_row(ContractVersion, line.contract_version_id)
    ensure_editable(version)
    claim(version)
    audit.record("contract.rate_line_deleted", actor=actor, obj=version, data={"rate_line_id": str(line.pk)})
    line.delete()
    version.bump_version()
    version.save(update_fields=["version", "updated_at"])


def resolve_rate(organization, site, service, variant: str, on_date: dt.date):
    """Return (contract_version, rate_line) in force for a site/service at a date (CTR-02)."""
    version = (
        ContractVersion.objects.filter(
            organization=organization, contract__site=site, status=S.ACTIVE, valid_from__lte=on_date,
        )
        .exclude(valid_to__lt=on_date)
        .select_related("contract")
        .order_by("-valid_from")
        .first()
    )
    if version is None:
        raise DomainError(ErrorCode.CONTRACT_INACTIVE, f"No active contract for this site on {on_date}.",
                          status_code=422)
    for variant_code in ([variant, ""] if variant else [""]):
        for line in version.rate_lines.filter(service=service, variant=variant_code):
            line.contract_version = version
            lf, lt = line.effective_range()
            if (lf or _MIN) <= on_date <= (lt or _MAX):
                return version, line
    raise DomainError(ErrorCode.RATE_NOT_FOUND, f"No rate for {service.code}/{variant or '-'} on {on_date}.",
                      fields={"service_code": [service.code]}, status_code=422)


# ------------------------------------------------------------------ lifecycle


def next_reference(organization) -> str:
    year = timezone.localdate().year
    count = Contract.objects.filter(organization=organization, reference__startswith=f"CTR-{year}-").count()
    return f"CTR-{year}-{count + 1:04d}"


@transaction.atomic
def create_contract(actor, *, client, site, reference: str | None = None, source_quote=None, **version_fields):
    contract = Contract.objects.create(
        organization=actor.organization, client=client, site=site,
        reference=reference or next_reference(actor.organization), source_quote=source_quote,
    )
    version = ContractVersion.objects.create(organization=actor.organization, contract=contract, number=1,
                                             **version_fields)
    audit.record("contract.created", actor=actor, obj=contract, data={"version_id": str(version.pk)})
    return contract


def create_contract_from_quote(actor, quote):
    contract = create_contract(actor, client=quote.client, site=quote.site, source_quote=quote)
    version = contract.versions.get()
    for line in quote.lines.all():
        RateCardLine.objects.create(
            organization=quote.organization, contract_version=version, service=line.service,
            variant=line.variant, amount=line.unit_price,
        )
    return contract


@transaction.atomic
def approve_version(actor, version: ContractVersion, *, expected_version: int) -> ContractVersion:
    version = lock_row(ContractVersion, version.pk, expected_version=expected_version)
    VERSION_MACHINE.assert_can(version.status, S.APPROVED)
    version.status = S.APPROVED
    version.approved_by = actor.user
    version.approved_at = timezone.now()
    version.bump_version()
    version.save()
    audit.record("contract.version_approved", actor=actor, obj=version)
    return version


def activation_problems(version: ContractVersion) -> dict:
    problems: dict[str, list[str]] = {}
    if version.status != S.APPROVED:
        problems["status"] = ["version must be approved before activation"]
    if version.valid_from is None:
        problems["valid_from"] = ["start date required"]
    if version.owner_id is None:
        problems["owner"] = ["Daphne owner required"]
    if not version.rate_lines.exists():
        problems["rate_lines"] = ["price list required"]
    if not version.attachments.filter(kind=ContractAttachment.Kind.SLA).exists():
        problems["attachments"] = ["SLA attachment required"]
    if find_rate_overlaps(version):
        problems.setdefault("rate_lines", []).append("overlapping rates")
    return problems


@transaction.atomic
def activate_version(actor, version: ContractVersion, *, expected_version: int) -> ContractVersion:
    version = lock_row(ContractVersion, version.pk, expected_version=expected_version, select_related=("contract",))
    problems = activation_problems(version)
    if problems:
        raise DomainError(ErrorCode.CONTRACT_PREREQUISITES_MISSING, "Contract cannot be activated.",
                          fields=problems, status_code=422)
    VERSION_MACHINE.assert_can(version.status, S.ACTIVE)

    # Serialise activations per site (row lock on PostgreSQL, CAS on D1).
    from apps.crm.models import Site

    site = lock_row(Site, version.contract.site_id)

    # 1) Validate everything first: D1 cannot roll back partial writes.
    predecessor = None
    new_predecessor_end = None
    if version.amends_id:
        predecessor = ContractVersion.objects.get(pk=version.amends_id)
        if predecessor.status in ContractVersion.IN_FORCE:
            if version.valid_from <= predecessor.valid_from:
                raise DomainError(ErrorCode.VALIDATION_ERROR, "Amendment must start after the amended version.",
                                  fields={"valid_from": ["must be after predecessor start"]})
            if predecessor.valid_to is None or predecessor.valid_to >= version.valid_from:
                new_predecessor_end = version.valid_from - dt.timedelta(days=1)

    # No other version in force for the same site may overlap (one tariff per service/site and date).
    others = (
        ContractVersion.objects
        .filter(organization=version.organization, contract__site_id=version.contract.site_id,
                status__in=ContractVersion.IN_FORCE)
        .exclude(pk=version.pk)
    )
    clashing = []
    for other in others:
        other_to = new_predecessor_end if predecessor and other.pk == predecessor.pk and new_predecessor_end else other.valid_to
        if _overlaps(other.valid_from, other_to, version.valid_from, version.valid_to):
            clashing.append(other)
    if clashing:
        raise DomainError(ErrorCode.CONTRACT_OVERLAP, "Another contract is in force for this site in the period.",
                          fields={"conflicts_with": [str(o.pk) for o in clashing]}, status_code=409)

    # 2) Writes. Claim the site (serialises activations) and the version first.
    claim(site)
    claim(version)
    if new_predecessor_end is not None:
        predecessor = lock_row(ContractVersion, predecessor.pk)
        predecessor.valid_to = new_predecessor_end
        predecessor.bump_version()
        predecessor.save()
        audit.record("contract.version_closed_by_amendment", actor=actor, obj=predecessor,
                     data={"valid_to": predecessor.valid_to.isoformat(), "amendment_id": str(version.pk)})

    version.status = S.ACTIVE
    version.activated_at = timezone.now()
    version.bump_version()
    version.save()
    audit.record("contract.version_activated", actor=actor, obj=version)
    outbox.emit("contract.activated", aggregate=version, payload={"contract_id": str(version.contract_id)})
    return version


@transaction.atomic
def change_status(actor, version: ContractVersion, target: str, *, expected_version: int, reason: str,
                  end_date: dt.date | None = None) -> ContractVersion:
    version = lock_row(ContractVersion, version.pk, expected_version=expected_version)
    if not reason:
        raise DomainError(ErrorCode.REASON_REQUIRED, "A reason is required.", fields={"reason": ["required"]})
    VERSION_MACHINE.assert_can(version.status, target)
    previous = version.status
    version.status = target
    version.status_reason = reason
    if target == S.ENDED:
        end = end_date or timezone.localdate()
        if version.valid_from and end < version.valid_from:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "End date before start.", fields={"end_date": ["invalid"]})
        if version.valid_to is None or end < version.valid_to:
            version.valid_to = end
    version.bump_version()
    version.save()
    audit.record(f"contract.version_{target}", actor=actor, obj=version, reason=reason,
                 data={"from": previous, "to": target})
    return version


@transaction.atomic
def create_amendment(actor, contract: Contract) -> ContractVersion:
    contract = lock_row(Contract, contract.pk)
    base = contract.versions.order_by("-number").first()
    if base.status not in ContractVersion.IN_FORCE:
        raise DomainError(ErrorCode.INVALID_TRANSITION, "Only a version in force can be amended.", status_code=409)
    claim(contract)
    new = ContractVersion.objects.create(
        organization=contract.organization, contract=contract, number=base.number + 1, amends=base,
        owner=base.owner, valid_from=None, valid_to=base.valid_to, minimum_charge=base.minimum_charge,
        payment_terms_days=base.payment_terms_days, cutoff_hours=base.cutoff_hours,
        late_change_penalty_pct=base.late_change_penalty_pct,
    )
    for line in base.rate_lines.all():
        RateCardLine.objects.create(
            organization=contract.organization, contract_version=new, service=line.service, variant=line.variant,
            valid_from=None, valid_to=None, amount=line.amount, vat_rule=line.vat_rule,
        )
    for att in base.attachments.all():
        ContractAttachment.objects.create(organization=contract.organization, contract_version=new,
                                          document=att.document, kind=att.kind)
    audit.record("contract.amendment_created", actor=actor, obj=contract,
                 data={"base_version_id": str(base.pk), "new_version_id": str(new.pk)})
    return new


@transaction.atomic
def attach_document(actor, version: ContractVersion, document, kind: str) -> ContractAttachment:
    version = lock_row(ContractVersion, version.pk)
    ensure_editable(version)
    claim(version)
    att = ContractAttachment.objects.create(organization=version.organization, contract_version=version,
                                            document=document, kind=kind)
    version.bump_version()
    version.save(update_fields=["version", "updated_at"])
    audit.record("contract.attachment_added", actor=actor, obj=version, data={"document_id": str(document.pk), "kind": kind})
    return att
