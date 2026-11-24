from django.db import models


class Role(models.TextChoices):
    ADMIN = "admin", "Admin Daphne"
    SALES = "sales", "Commerciale"
    HR = "hr", "HR"
    COORDINATOR = "coordinator", "Coordinatore"
    TEAM_LEAD = "team_lead", "Caposquadra"
    WORKER = "worker", "Lavoratore"
    HOTEL = "hotel", "Hotel"
    FINANCE = "finance", "Finance"
    PAYROLL_CONSULTANT = "payroll_consultant", "Consulente paghe"


# Daphne staff with back-office visibility across clients of their organization.
INTERNAL_ROLES = frozenset({Role.ADMIN, Role.SALES, Role.HR, Role.COORDINATOR, Role.TEAM_LEAD, Role.FINANCE})
# Roles for which MFA must be enforced at the identity provider / login flow.
PRIVILEGED_ROLES = frozenset({Role.ADMIN, Role.FINANCE, Role.HR})
