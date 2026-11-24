from django.contrib import admin

from .models import Membership


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "organization", "role", "client", "active")
    list_filter = ("role", "active", "organization")
    filter_horizontal = ("sites",)
