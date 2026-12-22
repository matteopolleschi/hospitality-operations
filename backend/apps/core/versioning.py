from .errors import DomainError, ErrorCode, VersionConflict


def expected_version(request) -> int | None:
    header = request.headers.get("If-Match")
    raw = header if header else (request.data.get("version") if hasattr(request.data, "get") else None)
    if raw is None or raw == "":
        return None
    raw = str(raw).strip()
    if raw.startswith("W/"):
        raw = raw[2:]
    raw = raw.strip('"')
    try:
        return int(raw)
    except ValueError:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Invalid version.", fields={"version": ["must be an integer"]})


def require_version(request) -> int:
    value = expected_version(request)
    if value is None:
        raise DomainError(
            ErrorCode.VERSION_REQUIRED,
            "This mutation requires an If-Match header or a 'version' field.",
            status_code=428,
        )
    return value


def check_version(obj, expected: int | None) -> None:
    if expected is not None and obj.version != expected:
        raise VersionConflict(expected, obj.version)
