from django.contrib import admin

from .models import ChangeRequest, OrderLine, ServiceOrder


class LineInline(admin.TabularInline):
    model = OrderLine
    extra = 0


@admin.register(ServiceOrder)
class ServiceOrderAdmin(admin.ModelAdmin):
    list_display = ("id", "site", "service_date", "status", "external_reference")
    list_filter = ("status", "service_date")
    inlines = [LineInline]


admin.site.register(ChangeRequest)
