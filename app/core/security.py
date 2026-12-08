import secrets

from fastapi import Security
from fastapi.security import APIKeyHeader

from app.core.config import get_settings
from app.core.errors import UnauthorizedError

# auto_error=False so a missing key goes through our UnauthorizedError (standard error shape).
_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(api_key: str | None = Security(_api_key_header)) -> None:
    """Router-level dependency: every route except /health needs the admin key."""
    expected = get_settings().admin_api_key.get_secret_value()
    # compare_digest: constant-time, so the key can't be guessed byte by byte from timings.
    if api_key is None or not secrets.compare_digest(api_key.encode(), expected.encode()):
        raise UnauthorizedError("Missing or invalid API key.")
