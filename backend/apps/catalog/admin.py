from django.contrib import admin

from .models import SLA, Service, ServiceVariant


class VariantInline(admin.TabularInline):
    model = ServiceVariant
    extra = 0


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "category", "unit", "standard_minutes", "active")
    list_filter = ("category", "active")
    inlines = [VariantInline]


admin.site.register(SLA)
