"""Cloudflare Python Worker entrypoint.

Runs the Django app through django-cf's WSGI bridge with:
  * D1 (binding ``DB``) as database      -> django_cf.db.backends.d1
  * R2 (binding ``DOCUMENTS``) for files -> django_cf.storage.R2Storage
Static files are served by Workers Static Assets (see wrangler.jsonc).
"""

import os

# Heavy imports at module level so they end up in the Worker's startup snapshot.
import django  # noqa: F401
from django.core.handlers.wsgi import WSGIHandler  # noqa: F401
from django_cf import DjangoCF
from workers import Request, WorkerEntrypoint

# Plain-text vars and secrets copied from the Worker env into os.environ for settings.py.
ENV_KEYS = (
    "DJANGO_SECRET_KEY", "DJANGO_ALLOWED_HOSTS", "DJANGO_CSRF_TRUSTED_ORIGINS", "DJANGO_DEBUG",
    "OPS_TOKEN", "D1_BINDING", "R2_BINDING", "DOCUMENT_MAX_BYTES", "LOG_LEVEL", "ALLOW_DEMO_SEED",
    "MFA_ENFORCED", "MFA_KEY", "INVOICING_PROVIDER", "INVOICING_WEBHOOK_SECRET", "PUBLIC_URL",
)

_application = None


def _load_env(env) -> None:
    for key in ENV_KEYS:
        try:
            value = getattr(env, key)
        except AttributeError:
            continue
        if value is not None and not callable(value):
            os.environ.setdefault(key, str(value))
    os.environ.setdefault("HOSPITALITY_RUNTIME", "cloudflare")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")


class Default(DjangoCF, WorkerEntrypoint):
    def get_app(self):
        global _application
        if _application is None:
            _load_env(self.env)
            from django.core.wsgi import get_wsgi_application

            _application = get_wsgi_application()
        return _application

    async def scheduled(self, controller, env=None, ctx=None):
        """Cron trigger: run the periodic jobs through the token-protected endpoint."""
        token = getattr(self.env, "OPS_TOKEN", None)
        if not token:
            print("OPS_TOKEN is not set: scheduled jobs are disabled")
            return
        host = str(self.env.DJANGO_ALLOWED_HOSTS).split(",")[0]
        response = await self.fetch(Request(f"https://{host}/ops/jobs", method="POST",
                                            headers={"Authorization": f"Bearer {token}"}))
        if response.status != 200:
            raise RuntimeError(f"Scheduled jobs failed with status {response.status}")
