"""Invoicing adapters (FIN-03). No real provider has been verified yet (§14).

* ``manual``  – default: Finance issues the document in the fiscal system and
  records its outcome and number here.
* ``sandbox`` – in-process fake, refused outside DEBUG/tests.

A real adapter implements the same methods. ``submit`` must pass ``key`` to the
provider as its idempotency key and raise ``ProviderTimeout`` when the outcome
is unknown; ``find`` looks a submission up by that key.
"""

from dataclasses import dataclass

from django.conf import settings

from apps.core.errors import DomainError


class ProviderTimeout(Exception):
    """Outcome unknown: reconcile, never resend blindly."""


@dataclass
class Result:
    status: str  # "pending" | "accepted" | "rejected"
    external_id: str = ""
    fiscal_number: str = ""
    message: str = ""


class ManualProvider:
    name = "manual"

    def submit(self, document: dict, key: str) -> Result:
        return Result("pending", message="Issue the document in the fiscal system, then record its outcome.")

    def find(self, key: str) -> Result | None:
        return Result("pending")


class SandboxProvider:
    name = "sandbox"
    issued: dict = {}
    timeout_next = False

    def submit(self, document: dict, key: str) -> Result:
        if key not in self.issued:
            n = len(self.issued) + 1
            self.issued[key] = Result("accepted", external_id=f"SBX-{key[:8]}", fiscal_number=f"SANDBOX/{n}-{key[:4]}")
        if SandboxProvider.timeout_next:
            SandboxProvider.timeout_next = False
            raise ProviderTimeout
        return self.issued[key]

    def find(self, key: str) -> Result | None:
        return self.issued.get(key)


def get_provider():
    if settings.INVOICING_PROVIDER == "manual":
        return ManualProvider()
    if settings.INVOICING_PROVIDER == "sandbox" and settings.ALLOW_SANDBOX_INVOICING:
        return SandboxProvider()
    raise DomainError("PROVIDER_NOT_CONFIGURED", "The invoicing provider is not configured.", status_code=503)
