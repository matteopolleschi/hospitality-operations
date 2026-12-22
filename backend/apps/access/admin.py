from django.conf import settings
from django.contrib import admin

from . import mfa
from .models import Membership


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "organization", "role", "client", "active")
    list_filter = ("role", "active", "organization")
    filter_horizontal = ("sites",)


_password_only = admin.site.has_permission


def _has_permission(request) -> bool:
    return _password_only(request) and (not settings.MFA_ENFORCED or mfa.is_verified(request))


admin.site.has_permission = _has_permission
