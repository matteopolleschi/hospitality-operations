"""drf-spectacular helpers that degrade to no-ops when it is not installed (Python Worker bundle)."""

try:
    from drf_spectacular.types import OpenApiTypes
    from drf_spectacular.utils import extend_schema, extend_schema_field
except ImportError:  # pragma: no cover - exercised only in the Worker runtime
    class OpenApiTypes:  # noqa: D101
        OBJECT = BINARY = None

    def extend_schema(*args, **kwargs):
        return lambda fn: fn

    def extend_schema_field(*args, **kwargs):
        return lambda fn: fn

__all__ = ["OpenApiTypes", "extend_schema", "extend_schema_field"]
