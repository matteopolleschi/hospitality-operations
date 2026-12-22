"""Admin-only user and membership management (needed where Django admin is
limited, e.g. on D1)."""

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.pagination import CursorPagination
from rest_framework.response import Response

from apps.core import audit
from apps.crm.models import Client, Site

from .api import TenantRelatedField, TenantViewSet
from .models import Membership, MfaDevice
from .roles import Role

User = get_user_model()


class MembershipSerializer(serializers.ModelSerializer):
    client = TenantRelatedField(model=Client, required=False, allow_null=True)
    sites = TenantRelatedField(model=Site, many=True, required=False)

    class Meta:
        model = Membership
        fields = ["id", "role", "client", "sites", "active"]

    def validate(self, attrs):
        if attrs.get("role") == Role.HOTEL and not attrs.get("client"):
            raise serializers.ValidationError({"client": ["required for hotel users"]})
        if attrs.get("role") != Role.HOTEL and (attrs.get("client") or attrs.get("sites")):
            raise serializers.ValidationError({"client": ["only hotel users are bound to a client"]})
        return attrs


class UserSerializer(serializers.ModelSerializer):
    memberships = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "username", "email", "is_active", "memberships"]

    def get_memberships(self, obj) -> list:
        org = self.context["actor"].organization
        return MembershipSerializer(obj.memberships.filter(organization=org), many=True, context=self.context).data


class UserCreateSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField(required=False, allow_blank=True, default="")
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    memberships = MembershipSerializer(many=True)

    def validate_username(self, value):
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError("already taken")
        return value

    def validate(self, attrs):
        try:
            validate_password(attrs["password"], User(username=attrs["username"], email=attrs["email"]))
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": exc.messages})
        if not attrs["memberships"]:
            raise serializers.ValidationError({"memberships": ["at least one role is required"]})
        return attrs


class UserPagination(CursorPagination):
    ordering = "username"
    page_size = 100


class UserViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    serializer_class = UserSerializer
    pagination_class = UserPagination
    queryset = User.objects.none()
    action_roles = {k: {Role.ADMIN} for k in ("list", "retrieve", "create", "memberships", "deactivate", "reset_mfa")}

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return User.objects.none()
        return User.objects.filter(memberships__organization=self.actor.organization).distinct().order_by("username")

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        s = UserCreateSerializer(data=request.data, context=self.get_serializer_context())
        s.is_valid(raise_exception=True)
        d = s.validated_data
        user = User.objects.create_user(d["username"], d["email"], d["password"])
        for m in d["memberships"]:
            sites = m.pop("sites", [])
            membership = Membership.objects.create(user=user, organization=self.actor.organization, **m)
            membership.sites.set(sites)
        audit.record("access.user_created", actor=self.actor, object_type="auth.User", object_id=str(user.pk),
                     data={"roles": [m["role"] for m in d["memberships"]]})
        return Response(UserSerializer(user, context=self.get_serializer_context()).data, status=201)

    @action(detail=True, methods=["post"])
    def memberships(self, request, pk=None):
        user = self.get_object()
        s = MembershipSerializer(data=request.data, context=self.get_serializer_context())
        s.is_valid(raise_exception=True)
        sites = s.validated_data.pop("sites", [])
        m, _ = Membership.objects.update_or_create(user=user, organization=self.actor.organization,
                                                   role=s.validated_data["role"], defaults=s.validated_data)
        m.sites.set(sites)
        audit.record("access.membership_granted", actor=self.actor, object_type="auth.User", object_id=str(user.pk),
                     data={"role": m.role, "active": m.active})
        return Response(UserSerializer(user, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"])
    def deactivate(self, request, pk=None):
        user = self.get_object()
        Membership.objects.filter(user=user, organization=self.actor.organization).update(active=False)
        audit.record("access.user_deactivated", actor=self.actor, object_type="auth.User", object_id=str(user.pk))
        return Response(UserSerializer(user, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"], url_path="reset-mfa")
    def reset_mfa(self, request, pk=None):
        """For a lost phone: the user enrols again at the next login."""
        user = self.get_object()
        MfaDevice.objects.filter(user=user).delete()
        audit.record("access.mfa_reset", actor=self.actor, object_type="auth.User", object_id=str(user.pk))
        return Response(UserSerializer(user, context=self.get_serializer_context()).data)
