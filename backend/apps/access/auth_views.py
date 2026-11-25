"""JSON session authentication for the PWA/portals (same-origin, CSRF-protected).

MFA/OIDC for privileged roles is still open (see README); these endpoints
are the password step only.
"""

from django.contrib.auth import authenticate, login, logout
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from rest_framework import serializers
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core import audit
from apps.core.errors import DomainError, ErrorCode
from apps.core.schema import OpenApiTypes, extend_schema

from .models import Membership


def _me(user):
    roles = sorted(Membership.objects.filter(user=user, active=True).values_list("role", flat=True).distinct())
    profile = getattr(user, "worker_profile", None)
    return {"username": user.username, "roles": roles,
            "worker": {"id": str(profile.pk), "display_name": profile.display_name} if profile else None}


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request):
        return Response({"ok": True})


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(max_length=256, trim_whitespace=False)


@method_decorator(csrf_protect, name="dispatch")
class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    @extend_schema(request=LoginSerializer, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        data = LoginSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        user = authenticate(request, **data.validated_data)
        if user is None or not user.is_active:
            audit.record("auth.login_failed", data={"path": request.path})
            raise DomainError(ErrorCode.NOT_AUTHENTICATED, "Credenziali non valide.", status_code=401)
        login(request, user)
        audit.record("auth.login", user=user)
        return Response(_me(user))


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        audit.record("auth.logout", user=request.user)
        logout(request)
        return Response({"ok": True})


class SessionView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request):
        return Response(_me(request.user))
