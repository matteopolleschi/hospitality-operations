"""Capacity forecast (PLN-01): standard minutes × quantity + buffer + transfers.

The result is *theoretical* coverage: it does not prove that every service
window is feasible (that is the job of the scheduler in Sprint 2).
"""

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal


@dataclass(frozen=True)
class DemandItem:
    service_code: str
    variant: str
    quantity: Decimal
    standard_minutes: int

    @property
    def minutes(self) -> Decimal:
        return self.quantity * self.standard_minutes


@dataclass
class CapacityEstimate:
    base_minutes: int
    buffer_pct: Decimal
    buffer_minutes: int
    transfer_minutes: int
    required_minutes: int
    available_minutes: int
    gap_minutes: int
    surplus_minutes: int
    coverage_pct: Decimal
    by_service: list[dict] = field(default_factory=list)

    @property
    def has_gap(self) -> bool:
        return self.gap_minutes > 0


def _ceil(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def estimate(demand: list[DemandItem], *, buffer_pct, transfer_minutes: int = 0,
             available_minutes: list[int] | int = 0) -> CapacityEstimate:
    buffer_pct = Decimal(str(buffer_pct))
    base = _ceil(sum((d.minutes for d in demand), Decimal(0)))
    buffer = _ceil(Decimal(base) * buffer_pct / 100)
    required = base + buffer + int(transfer_minutes)
    available = sum(available_minutes) if isinstance(available_minutes, (list, tuple)) else int(available_minutes)
    coverage = (Decimal(available) / required * 100).quantize(Decimal("0.1")) if required else Decimal("100.0")
    by_service: dict[tuple, dict] = {}
    for d in demand:
        row = by_service.setdefault((d.service_code, d.variant), {
            "service_code": d.service_code, "variant": d.variant, "quantity": Decimal(0), "minutes": Decimal(0),
        })
        row["quantity"] += d.quantity
        row["minutes"] += d.minutes
    return CapacityEstimate(
        base_minutes=base, buffer_pct=buffer_pct, buffer_minutes=buffer, transfer_minutes=int(transfer_minutes),
        required_minutes=required, available_minutes=available, gap_minutes=max(0, required - available),
        surplus_minutes=max(0, available - required), coverage_pct=coverage,
        by_service=[{**r, "quantity": str(r["quantity"]), "minutes": str(r["minutes"])} for r in by_service.values()],
    )
