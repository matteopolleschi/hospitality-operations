"""JSON session authentication for the PWA/portals (same-origin, CSRF-protected).

Privileged roles also need a TOTP code (apps.access.mfa): until it is verified
in the session, every tenant endpoint answers 403 MFA_REQUIRED.
"""

import secrets

from django.conf import settings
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

from . import mfa
from .models import Membership, MfaDevice
from .roles import PRIVILEGED_ROLES


def _me(user, request):
    roles = sorted(Membership.objects.filter(user=user, active=True).values_list("role", flat=True).distinct())
    profile = getattr(user, "worker_profile", None)
    needed = settings.MFA_ENFORCED and bool(PRIVILEGED_ROLES & set(roles)) and not mfa.is_verified(request)
    enrolled = MfaDevice.objects.filter(user=user, confirmed=True).exists()
    return {"username": user.username, "roles": roles, "mfa": ("verify" if enrolled else "setup") if needed else "ok",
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
        return Response(_me(user, request))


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
        return Response(_me(request.user, request))


class CodeSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=20)


class _MfaView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "mfa"


class MfaSetupView(_MfaView):
    """Start (or restart) an enrolment that has not been confirmed yet."""

    @extend_schema(request=None, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        device, _ = MfaDevice.objects.get_or_create(user=request.user, defaults={"salt": secrets.token_hex(16)})
        if device.confirmed:
            raise DomainError("MFA_ALREADY_ENABLED", "Ask an administrator to reset it.", status_code=409)
        return Response(mfa.provisioning(device))


class MfaVerifyView(_MfaView):
    """Confirms the enrolment the first time, then unlocks each new session."""

    @extend_schema(request=CodeSerializer, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        s = CodeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        code = s.validated_data["code"].replace(" ", "")
        device = MfaDevice.objects.filter(user=request.user).first()
        recovery = device is not None and device.confirmed and mfa.use_recovery_code(device, code)
        if device is None or not (recovery or mfa.verify(device, code)):
            audit.record("auth.mfa_failed", user=request.user)
            raise DomainError("MFA_INVALID", "Codice non valido.", status_code=400)
        body = {}
        if not device.confirmed:
            body["recovery_codes"] = mfa.new_recovery_codes(device)
            MfaDevice.objects.filter(pk=device.pk).update(confirmed=True, recovery_hashes=device.recovery_hashes)
            audit.record("auth.mfa_enabled", user=request.user)
        request.session.cycle_key()
        request.session[mfa.SESSION_KEY] = request.user.pk
        audit.record("auth.mfa_verified", user=request.user, data={"recovery": recovery})
        return Response({**_me(request.user, request), **body})
