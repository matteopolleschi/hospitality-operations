"""TOTP second factor (RFC 6238) for privileged roles.

Only a random salt is stored: the shared secret is derived from it with
MFA_KEY, so a database leak alone does not reveal it. Changing MFA_KEY
invalidates every enrolment.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from django.conf import settings
from django.db.models import Q

from apps.core.db import changed

STEP = 30
SESSION_KEY = "mfa_user"


def secret_for(device) -> bytes:
    return hmac.new(settings.MFA_KEY.encode(), f"totp:{device.user_id}:{device.salt}".encode(), hashlib.sha256).digest()[:20]


def code_at(secret: bytes, step: int) -> str:
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def provisioning(device) -> dict:
    secret = base64.b32encode(secret_for(device)).decode()
    label = quote(f"Daphne:{device.user.username}")
    return {"secret": secret, "otpauth_url": f"otpauth://totp/{label}?" + urlencode({"secret": secret, "issuer": "Daphne"})}


def verify(device, code: str) -> bool:
    """Accepts one step of clock drift; each code works once."""
    now, secret = int(time.time()) // STEP, secret_for(device)
    for step in (now - 1, now, now + 1):
        if hmac.compare_digest(code_at(secret, step).encode(), code.encode()):
            used = type(device).objects.filter(pk=device.pk).filter(Q(last_step__isnull=True) | Q(last_step__lt=step))
            return changed(used.update(last_step=step))
    return False


def _hash(code: str) -> str:
    return hmac.new(settings.MFA_KEY.encode(), f"recovery:{code}".encode(), hashlib.sha256).hexdigest()


def new_recovery_codes(device) -> list[str]:
    codes = [secrets.token_hex(5) for _ in range(8)]
    device.recovery_hashes = [_hash(c) for c in codes]
    return codes


def use_recovery_code(device, code: str) -> bool:
    digest = _hash(code.strip().lower())
    if digest not in device.recovery_hashes:
        return False
    left = [h for h in device.recovery_hashes if h != digest]
    same = type(device).objects.filter(pk=device.pk, recovery_hashes=device.recovery_hashes)
    return changed(same.update(recovery_hashes=left))


def is_verified(request) -> bool:
    session = getattr(request, "session", None)
    return session is not None and session.get(SESSION_KEY) == request.user.pk
