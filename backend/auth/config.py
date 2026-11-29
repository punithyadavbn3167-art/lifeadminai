"""Environment-driven authentication and cookie security configuration."""

import os
from dotenv import load_dotenv

load_dotenv()

APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
IS_PRODUCTION = APP_ENV == "production"

_DEV_FALLBACK_SECRET = "lifeadmin-local-dev-secret-change-in-production-2026"
_PLACEHOLDER_PREFIXES = ("replace-with", "change-me", "your-")

AUTH_SECRET_KEY = os.getenv("AUTH_SECRET_KEY", "").strip()
if not AUTH_SECRET_KEY:
    if IS_PRODUCTION:
        raise RuntimeError(
            "AUTH_SECRET_KEY environment variable must be configured in production."
        )
    AUTH_SECRET_KEY = _DEV_FALLBACK_SECRET
elif IS_PRODUCTION and (
    len(AUTH_SECRET_KEY) < 32
    or AUTH_SECRET_KEY.startswith(_PLACEHOLDER_PREFIXES)
):
    raise RuntimeError(
        "AUTH_SECRET_KEY must be a strong non-placeholder secret (>= 32 characters) in production."
    )

REQUIRE_HTTPS = (
    True
    if IS_PRODUCTION and os.getenv("ALLOW_HTTP_IN_PRODUCTION", "false").strip().lower() != "true"
    else os.getenv("REQUIRE_HTTPS", "false").strip().lower() == "true"
)

SESSION_COOKIE_NAME = os.getenv("SESSION_COOKIE_NAME", "lifeadmin_session").strip()
SESSION_COOKIE_SECURE = (
    True
    if IS_PRODUCTION or REQUIRE_HTTPS
    else os.getenv("SESSION_COOKIE_SECURE", "false").strip().lower() == "true"
)
SESSION_COOKIE_SAMESITE = os.getenv("SESSION_COOKIE_SAMESITE", "lax").strip().lower()
if SESSION_COOKIE_SAMESITE not in {"lax", "strict", "none"}:
    SESSION_COOKIE_SAMESITE = "lax"

SESSION_TTL_HOURS = max(1, int(os.getenv("SESSION_TTL_HOURS", "168")))
SESSION_TTL_SECONDS = SESSION_TTL_HOURS * 3600

SCRYPT_N = max(1024, int(os.getenv("AUTH_SCRYPT_N", "16384")))
SCRYPT_R = max(1, int(os.getenv("AUTH_SCRYPT_R", "8")))
SCRYPT_P = max(1, int(os.getenv("AUTH_SCRYPT_P", "1")))

ALLOW_USER_REGISTRATION = (
    os.getenv("ALLOW_USER_REGISTRATION", "true").strip().lower() == "true"
)

_DEFAULT_DEV_CORS_ORIGINS = [
    "http://localhost:8501",
    "http://127.0.0.1:8501",
]


def get_cors_allow_origins() -> list[str]:
    """
    Parse explicit CORS allowed origins from CORS_ALLOW_ORIGINS (and optional STREAMLIT_APP_URL).

    Rejects wildcard '*' because LifeAdmin sends credentialed / Authorization requests.
    """
    raw = os.getenv("CORS_ALLOW_ORIGINS", "").strip()
    origins: list[str] = []

    if raw:
        for part in raw.split(","):
            origin = part.strip().rstrip("/")
            if origin and origin != "*" and origin not in origins:
                origins.append(origin)

    streamlit_origin = os.getenv("STREAMLIT_APP_URL", "").strip().rstrip("/")
    if streamlit_origin and streamlit_origin != "*" and streamlit_origin not in origins:
        origins.append(streamlit_origin)

    if not origins and not IS_PRODUCTION:
        origins.extend(_DEFAULT_DEV_CORS_ORIGINS)

    return origins


CORS_ALLOW_ORIGIN_REGEX = os.getenv("CORS_ALLOW_ORIGIN_REGEX", "").strip() or None
