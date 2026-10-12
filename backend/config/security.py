import logging
from typing import Optional
from fastapi import Request, HTTPException, Security, status
from fastapi.security import APIKeyHeader
from slowapi import Limiter
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

from backend.config.settings import get_settings

logger = logging.getLogger("backend.config.security")
settings = get_settings()

# ---------------------------------------------------------------------------
# Rate Limiting (slowapi)
# ---------------------------------------------------------------------------
limiter = Limiter(
    key_func=get_remote_address,
    default_limits=[settings.RATE_LIMIT_PER_MINUTE],
    storage_uri="memory://",
    headers_enabled=False
)

# ---------------------------------------------------------------------------
# API Key Authentication
# ---------------------------------------------------------------------------
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


async def verify_api_key(
    request: Request,
    api_key: Optional[str] = Security(api_key_header)
) -> bool:
    """
    Validates incoming request against settings.API_KEY.
    - If API_KEY is not configured in environment, allows request (dev/standalone mode).
    - If API_KEY is configured, enforces valid X-API-Key header.
    """
    expected_key = settings.API_KEY
    if not expected_key or not expected_key.strip():
        # Open access when API_KEY is not configured
        return True

    # Check header or fallback query param (?api_key=...)
    provided_key = api_key or request.query_params.get("api_key")

    if not provided_key or provided_key != expected_key.strip():
        logger.warning(f"Unauthorized API request from IP {get_remote_address(request)}: Invalid or missing API key.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Missing or invalid 'X-API-Key' header."
        )

    return True
