from django.contrib import admin

from .models import Contract, ContractAttachment, ContractVersion, RateCardLine


class RateInline(admin.TabularInline):
    model = RateCardLine
    extra = 0


@admin.register(ContractVersion)
class ContractVersionAdmin(admin.ModelAdmin):
    list_display = ("contract", "number", "status", "valid_from", "valid_to")
    list_filter = ("status",)
    inlines = [RateInline]


admin.site.register(Contract)
admin.site.register(ContractAttachment)
