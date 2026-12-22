from django.contrib import admin

from .models import Client, Lead, LeadStageChange, Quote, QuoteLine, Site


class SiteInline(admin.TabularInline):
    model = Site
    extra = 0
    fields = ("name", "timezone", "active")


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("legal_name", "tax_id", "active", "organization")
    search_fields = ("legal_name", "tax_id")
    inlines = [SiteInline]


class QuoteLineInline(admin.TabularInline):
    model = QuoteLine
    extra = 0


@admin.register(Quote)
class QuoteAdmin(admin.ModelAdmin):
    list_display = ("id", "client", "site", "revision", "status", "valid_until")
    list_filter = ("status",)
    inlines = [QuoteLineInline]


admin.site.register(Site)
admin.site.register(Lead)
admin.site.register(LeadStageChange)
