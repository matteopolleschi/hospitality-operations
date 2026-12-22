from django.contrib import admin

from .models import AuditEvent, Document, Organization, OutboxEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ("occurred_at", "event", "actor_repr", "object_type", "object_id")
    list_filter = ("event",)
    search_fields = ("object_id", "correlation_id")

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False


@admin.register(OutboxEvent)
class OutboxEventAdmin(admin.ModelAdmin):
    list_display = ("event_type", "status", "retry_count", "available_at")
    list_filter = ("status", "event_type")


admin.site.register(Organization)
admin.site.register(Document)
