"""Shared integration error types, status helpers, and privacy redaction utilities."""

from __future__ import annotations

import re
from typing import Any


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)(lifeadmin_session\s*=\s*)[^\s;]+"), r"\1[REDACTED]"),
    (
        re.compile(
            r"(?i)\b(GEMINI_API_KEY|OPENAI_API_KEY|AUTH_SECRET_KEY|GOOGLE_CLIENT_SECRET|RAZORPAY_KEY_SECRET|password|passcode|token|api[_-]?key)\b\s*[:=]\s*['\"]?[^\s,;'\"]+"
        ),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
)


class IntegrationProviderError(RuntimeError):
    """Structured non-secret error raised by external integration providers."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        error_code: str,
        http_status: int = 502,
        retryable: bool = False,
    ) -> None:
        clean_msg = redact_sensitive_text(message)
        super().__init__(clean_msg)
        self.message = clean_msg
        self.provider = provider
        self.error_code = error_code
        self.http_status = http_status
        self.retryable = retryable

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "error_code": self.error_code,
            "message": self.message,
            "retryable": self.retryable,
        }


def redact_sensitive_text(text: str) -> str:
    """Redact credentials, passwords, cookies, and session tokens from outbound/logged text."""
    if not isinstance(text, str) or not text:
        return ""
    sanitized = text
    for pattern, replacement in _SECRET_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


def sanitize_conversation_history(
    history: list[dict[str, Any]] | None,
    max_messages: int = 20,
) -> list[dict[str, str]]:
    """Keep only role and redacted message text before sending context to an external AI model."""
    if not history:
        return []
    cleaned: list[dict[str, str]] = []
    for msg in history[-max_messages:]:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role", "unknown")).strip().lower()
        if role not in {"user", "assistant", "system"}:
            role = "user"
        content = redact_sensitive_text(str(msg.get("content", "")).strip())
        if content:
            cleaned.append({"role": role, "content": content})
    return cleaned
