import hmac
import logging
from typing import Optional
from fastapi import Request, HTTPException, Security, WebSocket, status
from fastapi.requests import HTTPConnection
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


def apply_default_rate_limit(connection: HTTPConnection) -> None:
    """
    App-wide dependency: RATE_LIMIT_PER_MINUTE for every HTTP route without its own @limiter.limit
    or @limiter.exempt. Not SlowAPIMiddleware: it runs before routing and can't see routes that
    live inside included routers, so it skips them.
    """
    endpoint = connection.scope["endpoint"]
    if connection.scope["type"] == "http" and f"{endpoint.__module__}.{endpoint.__name__}" not in limiter._route_limits:
        limiter._check_request_limit(Request(connection.scope), endpoint, in_middleware=True)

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
    # Check header or fallback query param (?api_key=...)
    if not api_key_matches(api_key or request.query_params.get("api_key")):
        logger.warning(f"Unauthorized API request from IP {get_remote_address(request)}: Invalid or missing API key.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Missing or invalid 'X-API-Key' header."
        )

    return True


def api_key_matches(provided_key: Optional[str]) -> bool:
    """True when API_KEY is not configured (open access) or provided_key equals it."""
    expected_key = (settings.API_KEY or "").strip()
    if not expected_key:
        return True
    return hmac.compare_digest((provided_key or "").encode(), expected_key.encode())


async def accept_authorized_websocket(websocket: WebSocket) -> bool:
    """
    Accepts the socket. Browsers can't set headers on a WebSocket, so the key may come as ?api_key=.
    Without a valid key it closes with 4401 before sending anything and returns False.
    """
    await websocket.accept()
    if api_key_matches(websocket.headers.get("x-api-key") or websocket.query_params.get("api_key")):
        return True
    logger.warning(f"Unauthorized WebSocket from {websocket.client.host if websocket.client else 'unknown'}.")
    await websocket.close(code=4401)
    return False
