"""FastAPI dependencies for authenticating requests and deriving user identity."""

from typing import Any

from fastapi import Header, HTTPException, Request

from auth.config import SESSION_COOKIE_NAME
from auth.store import verify_session_token


def extract_session_token(
    request: Request,
    authorization: str | None = Header(default=None),
) -> str | None:
    """Extract bearer token from Authorization header or signed session cookie."""
    if authorization and authorization.strip():
        parts = authorization.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_val and cookie_val.strip():
        return cookie_val.strip()
    return None


def get_current_user(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """Authenticate caller from verified session token; reject unauthenticated access."""
    token = extract_session_token(request=request, authorization=authorization)
    user = verify_session_token(token)
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Please log in.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user
