"""Operations endpoints for runtimes without a shell (Cloudflare Workers).

They require ``Authorization: Bearer <OPS_TOKEN>`` and are disabled (404) when
OPS_TOKEN is not configured. They are POST-only and can be repeated safely.
"""

import hmac
import io
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.http import Http404, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import audit


@require_GET
def pwa_view(request, path="", app="worker"):
    from pathlib import Path

    from django.views.static import serve

    root = Path(settings.CONSOLE_ROOT if app == "console" else settings.PWA_ROOT)
    if not root.is_dir():
        raise Http404("Frontend not built (npm run build in its folder)")
    if not path or path.endswith("/"):
        path += "index.html"
    response = serve(request, path, document_root=str(root))
    if path.endswith("sw.js"):
        response["Cache-Control"] = "no-cache"
    return response


@require_GET
def health_view(request):
    return JsonResponse({"ok": True, "runtime": settings.RUNTIME})


def _authorized(request) -> bool:
    token = settings.OPS_TOKEN
    if not token:
        raise Http404()
    supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    return hmac.compare_digest(supplied.encode(), token.encode())


def _forbidden():
    return JsonResponse({"code": "FORBIDDEN", "detail": "Invalid operations token."}, status=403)


# D1 caps the queries of one Worker invocation, and a new installation needs
# over 1000: stop starting migrations after this many and ask for another call.
MIGRATE_QUERY_BUDGET = 400


def _migrate_some() -> dict:
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    queries = 0

    def count(execute, sql, params, many, context):
        nonlocal queries
        queries += 1
        return execute(sql, params, many, context)

    applied: list[str] = []
    with connection.execute_wrapper(count):
        executor = MigrationExecutor(connection)
        plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
        if plan:
            executor.recorder.ensure_schema()
            state = executor._create_project_state(with_applied_migrations=True)
            for migration, _ in plan:
                if queries >= MIGRATE_QUERY_BUDGET:
                    break
                state = executor.apply_migration(state, migration)
                applied.append(str(migration))
            # Permissions and content types are created by a last call of their own.
            return {"status": "partial", "applied": applied, "remaining": len(plan) - len(applied)}
        call_command("migrate", interactive=False, verbosity=0)
    return {"status": "ok", "applied": [], "remaining": 0}


@csrf_exempt
@require_POST
def migrate_view(request):
    """Apply pending migrations in batches. Repeat while the status is "partial"."""
    if not _authorized(request):
        return _forbidden()
    result = _migrate_some()
    if result["status"] == "ok":
        audit.record("ops.migrate")
    return JsonResponse(result)


@csrf_exempt
@require_POST
def bootstrap_view(request):
    """Create the operating organization and its first admin (once).

    Body: {"organization": "...", "tax_id": "...", "username": "...", "password": "..."}
    """
    from apps.access.models import Membership
    from apps.access.roles import Role
    from apps.core.models import Organization

    if not _authorized(request):
        return _forbidden()
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"code": "VALIDATION_ERROR", "detail": "Invalid JSON."}, status=400)
    missing = [k for k in ("organization", "username", "password") if not body.get(k)]
    if missing:
        return JsonResponse({"code": "VALIDATION_ERROR", "fields": {k: ["required"] for k in missing}}, status=400)
    if Membership.objects.filter(role=Role.ADMIN).exists():
        return JsonResponse({"code": "ALREADY_BOOTSTRAPPED", "detail": "An admin already exists."}, status=409)

    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError

    try:
        validate_password(body["password"])
    except ValidationError as exc:
        return JsonResponse({"code": "VALIDATION_ERROR", "fields": {"password": exc.messages}}, status=400)
    org, _ = Organization.objects.get_or_create(legal_name=body["organization"], defaults={"tax_id": body.get("tax_id", "")})
    user = get_user_model().objects.create_superuser(body["username"], body.get("email", ""), body["password"])
    Membership.objects.create(user=user, organization=org, role=Role.ADMIN)
    audit.record("ops.bootstrap", organization_id=org.pk, user=user)
    return JsonResponse({"status": "ok", "organization_id": str(org.pk), "username": user.username}, status=201)


@csrf_exempt
@require_POST
def jobs_view(request):
    """Run the periodic jobs (called by the Worker cron trigger)."""
    if not _authorized(request):
        return _forbidden()
    from apps.notifications.jobs import run_all

    result = run_all()
    return JsonResponse(result, status=500 if "failed" in result.values() else 200)


@csrf_exempt
@require_POST
def seed_view(request):
    """Load the demo data. Body: {"password": "..."} for the demo_* users."""
    if not _authorized(request):
        return _forbidden()
    if not settings.ALLOW_DEMO_SEED:
        raise Http404()
    try:
        password = json.loads(request.body or b"{}").get("password", "")
    except (ValueError, AttributeError):
        password = ""
    if len(password) < 12:
        return JsonResponse({"code": "VALIDATION_ERROR", "fields": {"password": ["at least 12 characters"]}}, status=400)
    out = io.StringIO()
    call_command("seed_demo", password=password, stdout=out)
    audit.record("ops.seed_demo")
    return JsonResponse({"status": "ok"})
