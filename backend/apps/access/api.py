from functools import cached_property

from rest_framework import serializers, viewsets
from rest_framework.permissions import IsAuthenticated

from .actor import Actor, resolve_actor
from .permissions import ActionRolePermission
from .scoping import scope


class TenantViewSet(viewsets.GenericViewSet):
    """Base viewset: authenticated, role-per-action, tenant + hotel scoping."""

    permission_classes = [IsAuthenticated, ActionRolePermission]
    action_roles: dict[str, set] = {}
    client_field: str | None = None
    site_field: str | None = None

    @cached_property
    def actor(self) -> Actor:
        return resolve_actor(self.request)

    def body(self, serializer_class) -> dict:
        """Validate the request body with ``serializer_class`` and return the clean data."""
        serializer = serializer_class(data=self.request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        return dict(serializer.validated_data)

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):  # OpenAPI introspection, no request user
            return self.queryset.none()
        return scope(self.queryset.all(), self.actor, client_field=self.client_field, site_field=self.site_field)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if getattr(self.request, "user", None) and self.request.user.is_authenticated:
            context["actor"] = self.actor
        return context


class TenantRelatedField(serializers.PrimaryKeyRelatedField):
    """PK field restricted to the actor's organization (and hotel scope)."""

    def __init__(self, model=None, client_field=None, site_field=None, **kwargs):
        self.model = model
        self.client_field = client_field
        self.site_field = site_field
        super().__init__(**kwargs)

    def get_queryset(self):
        actor = self.context["actor"]
        return scope(self.model.objects.all(), actor, client_field=self.client_field, site_field=self.site_field)
