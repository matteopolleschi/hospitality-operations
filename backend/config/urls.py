from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from apps.core.ops import bootstrap_view, health_view, migrate_view, pwa_view

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api-auth/", include("rest_framework.urls")),
    path("api/v1/", include("config.api_urls")),
    path("health", health_view, name="health"),
    path("ops/migrate", migrate_view, name="ops-migrate"),
    path("ops/bootstrap", bootstrap_view, name="ops-bootstrap"),
    # Worker PWA (static export). On Cloudflare it is served by Static Assets before reaching Django.
    path("app/", pwa_view, name="pwa"),
    path("app/<path:path>", pwa_view, name="pwa-asset"),
]

if settings.HAS_SPECTACULAR:
    from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

    urlpatterns += [
        path("api/v1/schema/", SpectacularAPIView.as_view(), name="schema"),
        path("api/v1/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
    ]
