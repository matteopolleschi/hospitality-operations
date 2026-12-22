from django.utils import timezone
from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.access.api import TenantViewSet
from apps.access.roles import Role

from .models import Notification


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ["id", "kind", "title", "body", "read_at", "created_at"]


class NotificationViewSet(mixins.ListModelMixin, TenantViewSet):
    """Each user sees only their own notifications."""

    queryset = Notification.objects.all()
    serializer_class = NotificationSerializer
    action_roles = {"list": set(Role), "read_all": set(Role)}

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Notification.objects.none()
        return Notification.objects.filter(organization=self.actor.organization, user=self.request.user)

    @action(detail=False, methods=["post"], url_path="read-all")
    def read_all(self, request):
        unread = self.get_queryset().filter(read_at__isnull=True)
        count = unread.count()
        unread.update(read_at=timezone.now())
        return Response({"read": count})
